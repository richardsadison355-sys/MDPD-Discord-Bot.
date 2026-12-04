"""Local integration test using a small fixture with the archived portal schema."""
import os, tempfile, sqlite3, threading, time, json, unittest
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from urllib.parse import urlencode, urlparse
from mdpd_discord import handle, RANKS

class BridgeTest(unittest.TestCase):
    def test_link_sync_and_revocation(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = tmp + '/test.db'
            key = 'test-secret-' + 'a'*40
            os.environ['MDPD_DISCORD_SYNC_SECRET'] = key
            @contextmanager
            def db():
                c = sqlite3.connect(path)
                c.row_factory = sqlite3.Row
                c.execute('PRAGMA foreign_keys=ON')
                try:
                    yield c
                    c.commit()
                except Exception:
                    c.rollback()
                    raise
                finally:
                    c.close()
            with db() as c:
                c.executescript('''CREATE TABLE users(id INTEGER PRIMARY KEY, username TEXT, rank TEXT, level INTEGER, active INTEGER, deleted INTEGER, must_change INTEGER, must_complete_profile INTEGER);
                CREATE TABLE audit(actor TEXT,action TEXT,detail TEXT,created TEXT);
                INSERT INTO users VALUES(1,'test','Cadet',0,1,0,0,0);
                INSERT INTO users VALUES(2,'test2','Captain',5,1,0,0,0);''')
            class Handler(BaseHTTPRequestHandler):
                def log_message(self,*args): pass
                def reply(self,obj,status=200):
                    b=json.dumps(obj).encode(); self.send_response(status); self.send_header('Content-Length',str(len(b))); self.end_headers(); self.wfile.write(b)
                def session(self,c):
                    ident=self.headers.get('X-Test-User')
                    if ident not in ('1','2'): return None,None
                    u=c.execute('SELECT * FROM users WHERE id=? AND active=1',(ident,)).fetchone()
                    return u, {'csrf':'test-csrf'} if u else None
                def do_GET(self): self.route('GET')
                def do_POST(self): self.route('POST')
                def route(self,method):
                    if not handle(self,method,urlparse(self.path).path,db,RANKS): self.reply({},404)
            server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
            thread=threading.Thread(target=server.serve_forever,daemon=True); thread.start()
            base='http://127.0.0.1:'+str(server.server_port)
            def req(path, data=None, user=None, auth=False, form=False):
                headers={}
                if auth: headers['Authorization']='Bearer '+key
                if user: headers['X-Test-User']=str(user)
                if data is not None:
                    headers['Content-Type']='application/x-www-form-urlencoded' if form else 'application/json'
                    data=(urlencode(data) if form else json.dumps(data)).encode()
                try:
                    with urlopen(Request(base+path,data=data,headers=headers),timeout=5) as r: return r.status,r.read()
                except HTTPError as e: return e.code,e.read()
            try:
                roster='/api/discord-sync/roster'; issue='/api/discord-sync/code'; link='/discord-link'
                self.assertEqual(req(roster)[0],401)
                self.assertEqual(req(link)[0],401)
                self.assertEqual(req('/api/public')[0],404)
                did='123456789012345678'
                status,body=req(issue,{'discord_id':did},auth=True); self.assertEqual(status,200)
                code=json.loads(body)['code']
                self.assertEqual(req(link,user=1)[0],200)
                self.assertEqual(req(link,{'action':'link','csrf':'wrong','code':code},user=1,form=True)[0],403)
                self.assertEqual(req(link,{'action':'link','csrf':'test-csrf','code':code},user=1,form=True)[0],200)
                self.assertEqual(json.loads(req(roster,auth=True)[1])['members'],[{'discord_id':did,'rank':'Cadet','level':0}])
                self.assertEqual(req(link,{'action':'link','csrf':'test-csrf','code':code},user=2,form=True)[0],400)
                code2=json.loads(req(issue,{'discord_id':did},auth=True)[1])['code']
                self.assertEqual(req(link,{'action':'link','csrf':'test-csrf','code':code2},user=2,form=True)[0],409)
                with db() as c: c.execute("UPDATE users SET rank='Captain',level=5 WHERE id=1")
                self.assertEqual(json.loads(req(roster,auth=True)[1])['members'][0]['rank'],'Captain')
                with db() as c: c.execute("UPDATE users SET level=7 WHERE id=1")
                self.assertEqual(json.loads(req(roster,auth=True)[1])['members'],[])
                with db() as c: c.execute("UPDATE users SET level=5,active=0 WHERE id=1")
                self.assertEqual(json.loads(req(roster,auth=True)[1])['members'],[])
                with db() as c: c.execute("UPDATE users SET active=1 WHERE id=1")
                self.assertEqual(req(link,{'action':'unlink','csrf':'test-csrf'},user=1,form=True)[0],200)
                self.assertEqual(json.loads(req(roster,auth=True)[1])['members'],[])
                with db() as c: c.execute('UPDATE discord_sync_codes SET expires=?',(int(time.time())-1,))
                self.assertEqual(req(link,{'action':'link','csrf':'test-csrf','code':code2},user=2,form=True)[0],400)
            finally:
                server.shutdown(); server.server_close(); thread.join()

if __name__=='__main__': unittest.main()
