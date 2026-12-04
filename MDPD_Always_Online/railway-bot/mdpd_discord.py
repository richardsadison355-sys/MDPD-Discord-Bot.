"""MDPD Bot Control Center v2 — Discord gateway + secure mobile web console."""
import asyncio, os, re, time, secrets, hashlib, hmac, logging
from html import escape
from urllib.parse import urlencode
import aiohttp
from aiohttp import web
import discord
from discord import app_commands
from discord.ext import commands

logging.basicConfig(level=logging.INFO,format='%(levelname)s %(message)s')
PORTAL='https://mdpd-production.up.railway.app'
GUILD_ID=int(os.environ['DISCORD_GUILD_ID'])
ADMIN_ID=int(os.environ.get('DISCORD_ADMIN_ROLE_ID') or '0')
GUILD=discord.Object(id=GUILD_ID)
RANKS={'Cadet':0,'Probie':1,'Officer':2,'Senior Police Officer':2,'Police Corporal':2,'Sergeant':3,'LT':4,'Captain':5,'Police Commander':6,'Deputy Chief':6,'Assistant Chief of Police':7,'Chief':7}
NAMES={r:'MDPD | '+r for r in RANKS}
LAYOUT={'Verification':[('verify-account',-1,-1)],'Information':[('portal-access',0,5),('announcements',0,5),('department-sop',0,5),('personnel-chat',0,0)],'Academy':[('academy-information',0,5),('training-requests',0,0),('academy-chat',0,0)],'Patrol':[('patrol-chat',2,2),('report-writing',2,2),('radio-information',2,5)],'Supervisors':[('supervisor-chat',3,3),('lieutenant-office',4,4)],'Command':[('command-chat',5,5),('personnel-administration',5,5),('executive-command',6,6),('chief-office',7,7)]}
DIRECTORY=[('setup','Create MDPD roles and channels','Admin'),('mdpd-setup','Configure department roles and channels','Admin'),('mdpd-status','Check authenticated website connection','Admin'),('mdpd-sync','Run verified rank synchronization','Admin'),('mdpd-dashboard','Get private dashboard sign-in code','Admin'),('mdpd-link','Get a private personnel linking code','Personnel'),('mdpd-rank','View your verified portal rank','Personnel'),('mdpd-portal','Open the personnel website','Everyone'),('website','Open the personnel website','Everyone'),('mdpd-help','List bot commands','Everyone')]
state={'bridge':'Not checked','sync':'Not run','auto':False,'interval':60,'presence':'MDPD | Atlantic Coast RP','registered':False}
codes={}; sessions={}; attempts=[]; lock=asyncio.Lock()
def dashboard_url():
    domain=os.environ.get('RAILWAY_PUBLIC_DOMAIN','').strip()
    return 'https://'+domain if re.fullmatch(r'[a-zA-Z0-9.-]+',domain) else ''
def digest(value):return hashlib.sha256(value.encode()).hexdigest()
def admin(member):
    return isinstance(member,discord.Member) and member.guild.id==GUILD_ID and (member.id==member.guild.owner_id or member.guild_permissions.administrator or any(r.id==ADMIN_ID and not r.is_default() and r.name not in NAMES.values() for r in member.roles))
def guild():
    g=bot.get_guild(GUILD_ID)
    if not g or not g.me:raise RuntimeError('Bot is not connected to the configured Discord server.')
    return g
async def api(endpoint,data=None):
    key=os.environ.get('MDPD_DISCORD_SYNC_SECRET','').strip()
    if len(key)<32:raise RuntimeError('Integration secret missing or shorter than 32 characters.')
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as client:
            async with client.request('POST' if data is not None else 'GET',PORTAL+'/api/discord-sync/'+endpoint,headers={'Authorization':'Bearer '+key},json=data,allow_redirects=False) as res:
                if res.status!=200:raise RuntimeError('Portal HTTP '+str(res.status)+': '+{401:'authentication rejected',404:'bridge route missing',403:'access denied',503:'bridge unavailable'}.get(res.status,'request unsuccessful'))
                try:return await res.json()
                except (ValueError,aiohttp.ContentTypeError):raise RuntimeError('Portal did not return JSON.')
    except (aiohttp.ClientError,asyncio.TimeoutError):raise RuntimeError('Portal network request failed.')
async def snapshot():
    try:
        raw=await api('roster')
        if not isinstance(raw,dict) or raw.get('version')!=1 or raw.get('role_levels')!=RANKS or not isinstance(raw.get('members'),list):raise RuntimeError('Portal rank schema mismatch.')
        out={}
        for row in raw['members']:
            if not isinstance(row,dict):raise RuntimeError('Invalid roster.')
            uid=row.get('discord_id');rank=row.get('rank')
            if not isinstance(uid,str) or not re.fullmatch(r'[0-9]{15,22}',uid) or rank not in RANKS or row.get('level')!=RANKS[rank] or int(uid) in out:raise RuntimeError('Invalid roster entry.')
            out[int(uid)]=rank
        state['bridge']='Connected'
        return out
    except Exception as e:
        state['bridge']=str(e) if isinstance(e,RuntimeError) else 'Invalid portal response'
        raise RuntimeError(state['bridge']) from None
def roles_for(g,complete=True):
    out={}
    for rank,name in NAMES.items():
        matches=[r for r in g.roles if r.name==name]
        if len(matches)>1:raise RuntimeError('Duplicate managed role: '+name)
        if not matches:
            if complete:raise RuntimeError('Run /setup first.')
            continue
        role=matches[0]
        if role.managed or role>=g.me.top_role or role.permissions.value!=0:raise RuntimeError('Unsafe role permissions or hierarchy: '+name)
        out[rank]=role
    return out
def perms(g,roles,read,write):
    result={g.default_role:discord.PermissionOverwrite(view_channel=read<0,send_messages=write<0,read_message_history=read<0,use_application_commands=read<0),g.me:discord.PermissionOverwrite(view_channel=True,send_messages=True,read_message_history=True,manage_channels=True)}
    for rank,role in roles.items():
        result[role]=discord.PermissionOverwrite(view_channel=RANKS[rank]>=read,read_message_history=RANKS[rank]>=read,send_messages=RANKS[rank]>=write,use_application_commands=RANKS[rank]>=read,create_public_threads=False,create_private_threads=False,send_messages_in_threads=False)
    return result
async def setup():
    async with lock:
        g=guild()
        if not g.me.guild_permissions.manage_roles or not g.me.guild_permissions.manage_channels:raise RuntimeError('Bot requires Manage Roles and Manage Channels.')
        roles=roles_for(g,False)
        for rank,name in NAMES.items():
            if rank not in roles:roles[rank]=await g.create_role(name=name,permissions=discord.Permissions.none(),hoist=True,reason='MDPD setup')
        created=0
        for section,items in LAYOUT.items():
            title='MDPD | '+section
            cats=[c for c in g.categories if c.name==title]
            if len(cats)>1:raise RuntimeError('Duplicate category: '+title)
            cat=cats[0] if cats else await g.create_category(title,overwrites=perms(g,roles,min(x[1] for x in items),min(x[2] for x in items)))
            for name,read,write in items:
                matches=[c for c in cat.text_channels if c.name==name]
                if len(matches)>1:raise RuntimeError('Duplicate channel: '+name)
                if not matches:
                    await g.create_text_channel(name,category=cat,overwrites=perms(g,roles,read,write),topic='MDPD ACRP | '+PORTAL+' | /mdpd-link for private verification')
                    created+=1
        return '12 rank roles checked; '+str(created)+' channels created. Existing channel permissions preserved.'
async def sync():
    async with lock:
        try:
            g=guild(); roster=await snapshot(); roles=roles_for(g)
            members=[m async for m in g.fetch_members(limit=None)]
            if not roster:raise RuntimeError('No linked personnel; synchronization stopped to protect existing roles.')
            managed=set(roles.values());changed=failed=0
            for member in members:
                if member.bot:continue
                target=roles.get(roster.get(member.id)); remove=[r for r in member.roles if r in managed and r!=target]
                try:
                    if remove:await member.remove_roles(*remove,reason='MDPD portal sync',atomic=True)
                    if target and target not in member.roles:await member.add_roles(target,reason='MDPD portal sync',atomic=True)
                    if remove or (target and target not in member.roles):changed+=1
                except discord.HTTPException:failed+=1
            state['sync']=f'{changed} updated · {failed} failed'
            return state['sync']
        except Exception as e:
            state['sync']=str(e) if isinstance(e,RuntimeError) else type(e).__name__
            raise RuntimeError(state['sync']) from None
class Bot(commands.Bot):
    async def setup_hook(self):
        try:
            await self.tree.sync(guild=GUILD)
            state['registered']=True
        except discord.HTTPException:
            logging.exception('Command registration failed')
        self.background=asyncio.create_task(worker())
intents=discord.Intents.default();intents.members=True
bot=Bot(command_prefix='!',intents=intents,allowed_mentions=discord.AllowedMentions.none())
async def worker():
    await bot.wait_until_ready()
    while not bot.is_closed():
        try:
            if state['auto']:await sync()
            else:await snapshot()
        except Exception as e:logging.warning('Portal check: %s',type(e).__name__)
        await asyncio.sleep(state['interval'])
@bot.event
async def on_ready():
    await bot.change_presence(activity=discord.Game(state['presence']))
    logging.info('MDPD bot gateway ready')
async def respond(i,action,restricted=False):
    if i.guild_id!=GUILD_ID or (restricted and not admin(i.user)):
        await i.response.send_message('Authorized MDPD server or Admin required.',ephemeral=True);return
    await i.response.defer(ephemeral=True,thinking=True)
    try:result=await action()
    except Exception as e:result='Error: '+(str(e) if isinstance(e,RuntimeError) else type(e).__name__)
    await i.followup.send(result,ephemeral=True)
async def check():
    r=await snapshot();return 'Website API connected. '+str(len(r))+' linked personnel.'
@bot.tree.command(name='setup',description='Configure the MDPD Discord server',guild=GUILD)
async def cmd_setup(i:discord.Interaction):await respond(i,setup,True)
@bot.tree.command(name='mdpd-setup',description='Create department ranks and channels',guild=GUILD)
async def cmd_setup2(i:discord.Interaction):await respond(i,setup,True)
@bot.tree.command(name='mdpd-status',description='Test authenticated portal connection',guild=GUILD)
async def cmd_status(i:discord.Interaction):await respond(i,check,True)
@bot.tree.command(name='mdpd-sync',description='Synchronize verified personnel ranks',guild=GUILD)
async def cmd_sync(i:discord.Interaction):await respond(i,sync,True)
@bot.tree.command(name='mdpd-link',description='Get a private personnel verification code',guild=GUILD)
@app_commands.checks.cooldown(1,30,key=lambda i:i.user.id)
async def cmd_link(i:discord.Interaction):
    async def action():
        data=await api('code',{'discord_id':str(i.user.id)})
        code=data.get('code','')
        if not re.fullmatch(r'[A-Za-z0-9_-]{24}',code):raise RuntimeError('Invalid code response.')
        return f'Private code: {code}\nSign into {PORTAL}, then visit {PORTAL}/discord-link. Expires in 10 minutes. Never share this code.'
    await respond(i,action)
@bot.tree.command(name='mdpd-rank',description='View your verified MDPD rank',guild=GUILD)
async def cmd_rank(i:discord.Interaction):
    async def action():return 'Verified rank: '+(await snapshot()).get(i.user.id,'Not linked')
    await respond(i,action)
@bot.tree.command(name='website',description='Open the personnel website',guild=GUILD)
async def cmd_website(i:discord.Interaction):await i.response.send_message(PORTAL,ephemeral=True)
@bot.tree.command(name='mdpd-portal',description='Open the personnel website',guild=GUILD)
async def cmd_portal(i:discord.Interaction):await i.response.send_message(PORTAL,ephemeral=True)
@bot.tree.command(name='mdpd-help',description='View bot commands',guild=GUILD)
async def cmd_help(i:discord.Interaction):await i.response.send_message('\n'.join('/'+n+' — '+d+' ('+a+')' for n,d,a in DIRECTORY),ephemeral=True)
@bot.tree.command(name='mdpd-dashboard',description='Get a private dashboard login code',guild=GUILD)
@app_commands.checks.cooldown(1,10,key=lambda i:i.user.id)
async def cmd_dashboard(i:discord.Interaction):
    if not admin(i.user):return await i.response.send_message('Admin required.',ephemeral=True)
    url=dashboard_url()
    if not url:return await i.response.send_message('Dashboard domain is not configured.',ephemeral=True)
    now=time.monotonic()
    for k,v in list(codes.items()):
        if v[1]<now or v[0]==i.user.id:codes.pop(k,None)
    code=secrets.token_urlsafe(24);codes[digest(code)]=(i.user.id,now+300)
    await i.response.send_message(f'Open {url}/admin and enter this private login code: {code}\nExpires in 5 minutes. Never share it.',ephemeral=True)
CSS="""*{box-sizing:border-box}body{margin:0;background:#0a1220;color:#eaf1fb;font:15px system-ui,sans-serif;line-height:1.5}main{max-width:1000px;margin:auto;padding:24px}header{display:flex;justify-content:space-between;align-items:center;gap:14px;flex-wrap:wrap;margin:10px 0 24px}.brand{font-weight:800;letter-spacing:.08em;color:#93c5fd}h1{font-size:clamp(26px,6vw,42px);line-height:1.1;margin:12px 0}h2{font-size:19px;margin-top:0}p{color:#aebed4}.hero,.card{background:#142237;border:1px solid #293b55;border-radius:17px;padding:22px;margin-bottom:16px}.hero{background:linear-gradient(120deg,#162f4a,#142237)}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:12px}.grid .card{margin:0 0 12px}.metric{font-size:23px;font-weight:750;overflow-wrap:anywhere}.tag{font-size:12px;color:#9bc6fb;text-transform:uppercase;letter-spacing:.07em}.buttons{display:flex;gap:10px;flex-wrap:wrap}.btn,button{font:inherit;font-weight:700;background:#2563eb;color:white;border:0;border-radius:10px;padding:12px 16px;min-height:44px;display:inline-flex;align-items:center;justify-content:center;text-decoration:none;cursor:pointer}.secondary{background:#253952;color:#eaf1fb}a{color:#a7cfff}input,select{display:block;width:100%;max-width:500px;min-height:46px;border:1px solid #435875;background:#0d192c;color:white;padding:12px;border-radius:9px;font:inherit;margin:8px 0 15px}label{font-weight:650}.item{display:flex;justify-content:space-between;gap:12px;border-bottom:1px solid #293b55;padding:14px 0}.item:last-child{border:0}.item code{color:#bcd9ff;font-size:14px}.item p{margin:3px 0;font-size:13px}.access{white-space:nowrap;color:#a3b8d1;font-size:12px}.notice{background:#1b3a42;border:1px solid #37606a;padding:14px;border-radius:10px;margin-bottom:16px;overflow-wrap:anywhere}footer{color:#8da0b9;text-align:center;padding:15px}form.inline{display:inline}small{color:#aebed4}@media(max-width:550px){main{padding:14px}.hero,.card{padding:17px}.buttons>*{flex:1 1 100%}.item{align-items:flex-start}.grid{grid-template-columns:1fr 1fr}.grid .card{padding:13px}.metric{font-size:18px}}"""
def render(title,body):
    return web.Response(text='<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>'+escape(title)+' | MDPD Bot</title><style>'+CSS+'</style></head><body><main><header><div class="brand">MDPD / BOT CENTER</div><a href="/">Dashboard home</a></header>'+body+'<footer>ATLANTIC COAST ROLEPLAY · Independent roleplay project</footer></main></body></html>',content_type='text/html',headers={'Cache-Control':'no-store','Content-Security-Policy':"default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'",'Referrer-Policy':'no-referrer','X-Content-Type-Options':'nosniff'})
def card(label,value):return '<div class="card"><div class="tag">'+escape(label)+'</div><div class="metric">'+escape(str(value))+'</div></div>'
def directory():
    return '<section class="card"><h2>Command directory</h2>'+''.join('<div class="item"><div><code>/'+n+'</code><p>'+escape(d)+'</p></div><span class="access">'+a+'</span></div>' for n,d,a in DIRECTORY)+'</section>'
def invite():
    if not bot.user:return ''
    return 'https://discord.com/oauth2/authorize?'+urlencode({'client_id':str(bot.user.id),'scope':'bot applications.commands','permissions':str(discord.Permissions(view_channel=True,send_messages=True,read_message_history=True,manage_roles=True,manage_channels=True).value),'guild_id':str(GUILD_ID),'disable_guild_select':'true'})
async def home(req):
    link=invite()
    return render('Overview','<section class="hero"><div class="tag">Department operations · v2.0</div><h1>MDPD Bot Control Center</h1><p>Discord management, personnel verification and rank synchronization.</p><div class="buttons">'+('<a class="btn" href="'+escape(link,quote=True)+'">Invite bot to MDPD</a>' if link else '<span>Invite available when the bot connects.</span>')+'<a class="btn secondary" href="/admin">Admin sign in</a><a class="btn secondary" href="'+PORTAL+'">Personnel portal</a></div></section><div class="grid">'+card('Discord gateway','Online' if bot.is_ready() else 'Connecting')+card('Portal bridge','Connected' if state['bridge']=='Connected' else 'Check required')+card('Commands',len(DIRECTORY))+card('Version','2.0')+'</div>'+directory())
def same_origin(req):
    url=dashboard_url()
    return bool(url and req.headers.get('Origin')==url)
async def auth(req):
    token=req.cookies.get('mdpd_admin','')
    if not token or len(token)>128:return None
    session=sessions.get(digest(token))
    if not session or session[1]<time.monotonic():return None
    try:
        member=await guild().fetch_member(session[0])
        return session if admin(member) else None
    except (RuntimeError,discord.HTTPException):return None
async def login(req):
    if req.method=='GET':return render('Admin login','<section class="hero"><h1>Administrator access</h1><p>Run /mdpd-dashboard in the MDPD Discord server. Enter your private one-time code below.</p><form method="post"><label for="code">Login code</label><input id="code" name="code" required maxlength="64" autocomplete="off"><button>Sign in securely</button></form></section>')
    if not same_origin(req):raise web.HTTPForbidden()
    now=time.monotonic();attempts[:]=[t for t in attempts if t>now-60]
    if len(attempts)>=20:raise web.HTTPTooManyRequests()
    attempts.append(now)
    form=await req.post();code=str(form.get('code','')).strip()
    entry=codes.pop(digest(code),None)
    if not entry or entry[1]<now:return render('Login failed','<div class="notice">Invalid or expired code. <a href="/admin">Try again</a></div>')
    try:member=await guild().fetch_member(entry[0])
    except (RuntimeError,discord.HTTPException):raise web.HTTPForbidden()
    if not admin(member):raise web.HTTPForbidden()
    for k,v in list(sessions.items()):
        if v[1]<now or v[0]==entry[0]:sessions.pop(k,None)
    token=secrets.token_urlsafe(32);sessions[digest(token)]=(entry[0],now+3600,secrets.token_urlsafe(24))
    response=web.HTTPSeeOther('/control');response.set_cookie('mdpd_admin',token,max_age=3600,secure=True,httponly=True,samesite='Strict',path='/');return response
def button(csrf,action,label):return '<form class="inline" method="post" action="/control"><input type="hidden" name="csrf" value="'+escape(csrf,quote=True)+'"><button name="action" value="'+action+'">'+label+'</button></form>'
async def control(req):
    session=await auth(req)
    if not session:raise web.HTTPSeeOther('/admin')
    csrf=session[2];msg=''
    if req.method=='POST':
        if not same_origin(req):raise web.HTTPForbidden()
        form=await req.post()
        if not hmac.compare_digest(str(form.get('csrf','')),csrf):raise web.HTTPForbidden()
        action=form.get('action')
        try:
            if action=='test':msg=await check()
            elif action=='sync':msg=await sync()
            elif action=='setup':msg=await setup()
            elif action=='refresh':
                registered=await bot.tree.sync(guild=GUILD);state['registered']=True;msg=str(len(registered))+' commands registered.'
            elif action=='settings':
                presence=str(form.get('presence','')).strip();interval=int(form.get('interval','60'))
                if not 1<=len(presence)<=100 or interval not in (60,120,300):raise RuntimeError('Invalid settings.')
                await bot.change_presence(activity=discord.Game(presence));state.update(presence=presence,interval=interval,auto=form.get('auto')=='yes');msg='Runtime settings saved.'
            elif action=='logout':
                sessions.pop(digest(req.cookies.get('mdpd_admin','')),None);response=web.HTTPSeeOther('/');response.del_cookie('mdpd_admin',path='/');return response
            else:raise web.HTTPBadRequest()
        except (RuntimeError,ValueError,discord.HTTPException) as e:msg=str(e) if isinstance(e,RuntimeError) else 'Action failed: '+type(e).__name__
    note='<div class="notice">'+escape(msg)+'</div>' if msg else ''
    settings='<section class="card"><h2>Bot settings</h2><p>Changes apply immediately and reset when the service restarts.</p><form method="post"><input type="hidden" name="csrf" value="'+csrf+'"><label>Bot activity</label><input name="presence" maxlength="100" required value="'+escape(state['presence'],quote=True)+'"><label>Sync interval</label><select name="interval">'+''.join(f'<option value="{x}" '+('selected' if x==state['interval'] else '')+f'>{x} seconds</option>' for x in (60,120,300))+'</select><label>Automatic rank synchronization</label><select name="auto"><option value="no" '+('selected' if not state['auto'] else '')+'>Paused</option><option value="yes" '+('selected' if state['auto'] else '')+'>Enabled</option></select><button name="action" value="settings">Save settings</button></form></section>'
    actions='<section class="card"><h2>Management actions</h2><p>Setup preserves existing channel permissions. Sync changes only managed MDPD rank roles and stops on an empty or invalid roster.</p><div class="buttons">'+''.join(button(csrf,a,l) for a,l in [('test','Test portal'),('refresh','Refresh commands'),('setup','Create missing roles & channels'),('sync','Sync ranks now'),('logout','Sign out')])+'</div></section>'
    return render('Admin controls','<section class="hero"><div class="tag">Authorized administration</div><h1>Bot management</h1><p>Manage the running Discord bot securely.</p></section>'+note+'<div class="grid">'+card('Gateway','Online' if bot.is_ready() else 'Connecting')+card('Portal API',state['bridge'])+card('Last sync',state['sync'])+card('Commands','Registered' if state['registered'] else 'Check required')+'</div>'+actions+settings+directory())
async def health(req):return web.json_response({'status':'running'},headers={'Cache-Control':'no-store'})
async def main():
    app=web.Application(client_max_size=8192)
    app.router.add_get('/',home);app.router.add_get('/health',health);app.router.add_get('/admin',login);app.router.add_post('/admin',login);app.router.add_get('/control',control);app.router.add_post('/control',control)
    runner=web.AppRunner(app,access_log=None);await runner.setup()
    await web.TCPSite(runner,'0.0.0.0',int(os.environ.get('PORT','8080'))).start()
    try:await bot.start(os.environ['DISCORD_BOT_TOKEN'].strip())
    finally:await runner.cleanup()
if __name__=='__main__':asyncio.run(main())
