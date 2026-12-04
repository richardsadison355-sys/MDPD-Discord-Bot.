import os, sys, json, re, secrets, subprocess, threading, queue, webbrowser
from pathlib import Path
import tkinter as tk
from tkinter import ttk, messagebox, filedialog
from urllib.request import Request, build_opener, HTTPRedirectHandler
from urllib.error import HTTPError
from mdpd_discord import PORTAL, RANKS, API_PATH

ROOT = Path(__file__).resolve().parent
FIELDS = ('DISCORD_BOT_TOKEN','DISCORD_GUILD_ID','DISCORD_ADMIN_ROLE_ID','MDPD_DISCORD_SYNC_SECRET')
class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs): return None

def fetch(url, auth):
    with build_opener(NoRedirect()).open(Request(url, headers={'Authorization':auth,'User-Agent':'MDPD-Setup/1.0'}), timeout=15) as response:
        return json.loads(response.read(4_000_000))

def validate(values):
    if not values[FIELDS[0]]: raise ValueError('Enter the bot token.')
    for key in FIELDS[1:3]:
        if not re.fullmatch(r'[0-9]{15,22}', values[key]): raise ValueError('Enter a valid '+key+' (numeric ID).')
    if len(values[FIELDS[3]]) < 32 or not values[FIELDS[3]].isascii() or any(c.isspace() for c in values[FIELDS[3]]): raise ValueError('Integration secret must be at least 32 ASCII characters with no whitespace.')

def verify_roster(data):
    if data.get('version') != 1 or data.get('role_levels') != RANKS or not isinstance(data.get('members'),list): raise ValueError('Website API schema/ranks do not match the bot.')
    ids=set()
    for row in data['members']:
        did,rank,level=row['discord_id'],row['rank'],row['level']
        if not isinstance(did,str) or not re.fullmatch(r'[0-9]{15,22}',did) or did in ids or rank not in RANKS or RANKS[rank]!=level: raise ValueError('Invalid or duplicate roster entry.')
        ids.add(did)
    return len(ids)

def patch_source(folder):
    import shutil, ast
    folder=Path(folder); app=folder/'app.py'; dest=folder/'mdpd_discord.py'
    source=app.read_text(encoding='utf-8')
    if 'mdpd_discord.handle(' in source: raise ValueError('Bridge hook already present. Review existing integration before replacing files.')
    if dest.exists(): raise ValueError('mdpd_discord.py already exists; review existing integration first.')
    anchor='        path=urlparse(self.path).path\n'
    if source.count(anchor)!=1 or not all(x in source for x in ('def handle_request','ROLE_LEVELS','def db(')): raise ValueError('Website source differs from supported archive. No files changed.')
    updated=source.replace(anchor,anchor+'        import mdpd_discord\n        if mdpd_discord.handle(self, method, path, db, ROLE_LEVELS):\n            return\n',1)
    ast.parse(updated)
    backup=folder/'app.py.before-discord.bak'
    if backup.exists(): raise ValueError('Backup already exists; no changes made.')
    shutil.copy2(app,backup); shutil.copy2(ROOT/'mdpd_discord.py',dest)
    try: app.write_text(updated,encoding='utf-8')
    except Exception:
        shutil.copy2(backup,app); dest.unlink(); raise

class App:
    def __init__(self,root):
        self.root=root; self.proc=None; self.q=queue.Queue(); self.busy=False; self.ready=False; self.redactions=[]
        root.title('MDPD | Discord Integration Center'); root.geometry('780x740'); root.minsize(680,650)
        style=ttk.Style(); style.theme_use('clam'); style.configure('TButton',padding=7); style.configure('Header.TLabel',font=('Segoe UI',20,'bold')); style.configure('Sub.TLabel',foreground='#43566c')
        frame=ttk.Frame(root,padding=20); frame.pack(fill='both',expand=True)
        ttk.Label(frame,text='MDPD Integration Center',style='Header.TLabel').pack(anchor='w')
        ttk.Label(frame,text='ATLANTIC COAST ROLEPLAY  /  DISCORD & PERSONNEL PORTAL',style='Sub.TLabel').pack(anchor='w',pady=(0,12))
        ttk.Label(frame,text=PORTAL).pack(anchor='w')
        form=ttk.LabelFrame(frame,text='01  •  Credentials',padding=12); form.pack(fill='x',pady=8); form.columnconfigure(1,weight=1)
        self.vars={}; self.entries={}
        for i,(key,label) in enumerate(zip(FIELDS,('Discord bot token','Discord server ID','Admin role ID','Website integration secret'))):
            ttk.Label(form,text=label).grid(row=i,column=0,sticky='w',pady=5,padx=(0,12)); v=tk.StringVar(value=os.environ.get(key,'')); self.vars[key]=v
            e=ttk.Entry(form,textvariable=v,show='*' if i in (0,3) else ''); e.grid(row=i,column=1,sticky='ew',pady=5); self.entries[key]=e
        self.show=tk.BooleanVar(); ttk.Checkbutton(form,text='Show credentials',variable=self.show,command=self.toggle).grid(row=4,column=0,sticky='w')
        ttk.Button(form,text='Generate secret',command=self.generate).grid(row=4,column=1,sticky='w'); ttk.Button(form,text='Copy secret',command=self.copy).grid(row=4,column=2,padx=5)
        ttk.Label(form,text='Credentials remain in memory; paste the same secret into Railway Variables.').grid(row=5,column=0,columnspan=3,sticky='w',pady=4)
        links=ttk.Frame(frame); links.pack(fill='x');
        for label,url in [('Discord developer portal','https://discord.com/developers/applications'),('Railway dashboard','https://railway.com/dashboard'),('Open website',PORTAL)]: ttk.Button(links,text=label,command=lambda u=url:webbrowser.open(u)).pack(side='left',padx=(0,5))
        actions=ttk.LabelFrame(frame,text='02  •  Connection & control',padding=10); actions.pack(fill='x',pady=8)
        for i,(label,fn) in enumerate([('Test connections',self.test),('Start bot',self.start),('Stop bot',self.stop),('Create roles & channels',lambda:self.send('setup')),('Sync roles now',lambda:self.send('sync')),('Install bridge into local source',self.patch)]): ttk.Button(actions,text=label,command=fn).grid(row=i//3,column=i%3,sticky='ew',padx=3,pady=3)
        for i in range(3): actions.columnconfigure(i,weight=1)
        self.status=tk.StringVar(value='Bot stopped'); ttk.Label(frame,textvariable=self.status,style='Sub.TLabel').pack(anchor='w',pady=5)
        ttk.Label(frame,text='03  •  Activity log').pack(anchor='w')
        self.log=tk.Text(frame,height=12,bg='#112238',fg='#e1ebf6',font=('Consolas',10),wrap='word',state='disabled'); self.log.pack(fill='both',expand=True)
        root.after(100,self.drain); root.protocol('WM_DELETE_WINDOW',self.close)
    def values(self):
        v={k:x.get().strip() for k,x in self.vars.items()}; validate(v); self.redactions.extend(v[k] for k in (FIELDS[0],FIELDS[3]) if v[k]); return v
    def toggle(self):
        for k in (FIELDS[0],FIELDS[3]): self.entries[k].configure(show='' if self.show.get() else '*')
    def generate(self):
        if self.vars[FIELDS[3]].get() and not messagebox.askyesno('Replace secret?','Replacing the secret requires updating Railway too. Continue?'): return
        self.vars[FIELDS[3]].set(secrets.token_urlsafe(48))
    def copy(self):
        self.root.clipboard_clear(); self.root.clipboard_append(self.vars[FIELDS[3]].get()); self.q.put(('log','Secret copied. Clear clipboard after use.'))
    def test(self):
        if self.busy: return
        try: v=self.values()
        except ValueError as e: messagebox.showerror('Configuration',str(e)); return
        self.busy=True
        def task():
            for label,fn in [('Discord',lambda:fetch('https://discord.com/api/v10/guilds/'+v[FIELDS[1]],'Bot '+v[FIELDS[0]])),('Website',lambda:fetch(PORTAL+API_PATH+'roster','Bearer '+v[FIELDS[3]]))]:
                try:
                    data=fn()
                    if label=='Website': msg=f'Website connected: {verify_roster(data)} linked accounts.'
                    else:
                        roles=data.get('roles',[]); admin=next((r for r in roles if r['id']==v[FIELDS[2]]),None)
                        msg='Discord connected. '+('Admin role found.' if admin and admin['id']!=v[FIELDS[1]] and admin['name'] not in ['MDPD | '+r for r in RANKS] else 'Admin role missing or unsafe; check ID.')
                    self.q.put(('log',msg))
                except HTTPError as e: self.q.put(('log',f'{label}: HTTP {e.code}. '+({401:'Check credentials/secret.',403:'Check bot access.',404:'Check server ID or install website bridge.',503:'Check Railway secret and logs.'}.get(e.code,'Check service logs.'))))
                except Exception as e: self.q.put(('log',f'{label}: {type(e).__name__}: {e}'))
            self.q.put(('done',None))
        threading.Thread(target=task,daemon=True).start()
    def start(self):
        if self.proc and self.proc.poll() is None: return
        try: v=self.values()
        except ValueError as e: messagebox.showerror('Configuration',str(e)); return
        env={**os.environ,**v,'MDPD_LOCAL_CONTROL':'1','PYTHONUNBUFFERED':'1'}
        self.ready=False
        try: self.proc=subprocess.Popen([sys.executable,'-u',str(ROOT/'mdpd_discord.py')],cwd=ROOT,env=env,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,encoding='utf-8',errors='replace',creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        except OSError as e: messagebox.showerror('Start failed',str(e)); return
        p=self.proc; self.status.set('Connecting…')
        def reader():
            for line in p.stdout: self.q.put(('process',(p,line.rstrip())))
            self.q.put(('exit',p.wait()))
        threading.Thread(target=reader,daemon=True).start()
    def send(self,action):
        if not self.proc or self.proc.poll() is not None or not self.ready: messagebox.showinfo('Bot not ready','Start bot and wait for Bot connected.'); return
        if action=='setup' and not messagebox.askyesno('Configure server','Create or update MDPD-prefixed roles and channel permissions? Existing matching channel overwrites will be replaced.'): return
        try: self.proc.stdin.write(action+'\n'); self.proc.stdin.flush(); self.q.put(('log',f'Requested {action}. See results below.'))
        except OSError: self.q.put(('log','Bot is no longer running.'))
    def stop(self):
        if self.proc and self.proc.poll() is None: self.proc.terminate()
        self.ready=False; self.status.set('Bot stopped')
    def patch(self):
        folder=filedialog.askdirectory(title='Select local website source folder containing app.py')
        if not folder: return
        if not messagebox.askyesno('Install local bridge','Modify local app.py and make a backup? You must review and deploy the changes to Railway separately.'): return
        try: patch_source(folder); self.q.put(('log','Local website bridge installed. Review changes and redeploy website.'))
        except Exception as e: messagebox.showerror('Bridge installation',str(e))
    def drain(self):
        while True:
            try: kind,val=self.q.get_nowait()
            except queue.Empty: break
            if kind=='done': self.busy=False; continue
            if kind=='exit':
                if self.proc and self.proc.poll() is not None: self.ready=False; self.status.set('Bot stopped')
                val=f'Bot exited ({val}).'
            if kind=='process':
                p,val=val
                if p is self.proc and 'Bot connected:' in val: self.ready=True; self.status.set('Bot online • automatic sync every 60 seconds')
            for secret in self.redactions: val=val.replace(secret,'[REDACTED]')
            self.log.configure(state='normal'); self.log.insert('end',val+'\n'); self.log.see('end'); self.log.configure(state='disabled')
        self.root.after(100,self.drain)
    def close(self): self.stop(); self.root.destroy()

if __name__=='__main__':
    root=tk.Tk(); App(root); root.mainloop()
