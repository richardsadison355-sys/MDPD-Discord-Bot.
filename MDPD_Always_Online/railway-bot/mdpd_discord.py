"""MDPD Bot Control Center: one Discord worker and a mobile web console."""
import asyncio, os, time, secrets, hashlib, hmac, logging, json, re
from html import escape
from datetime import timedelta
from contextvars import ContextVar
PROFILE=ContextVar('dashboard_profile',default=None)
from discord import app_commands
from pathlib import Path
from urllib.parse import urlencode
import aiohttp
from aiohttp import web
import discord
from discord.ext import commands, tasks

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
LOG=logging.getLogger("mdpd")
PORTAL="https://mdpd-production.up.railway.app"
BRAND_LOGO=""
DPD_DM_BADGE=PORTAL+"/dpd-badge-approved.png?v=dpd-dm-20261210"
DPD_DM_BANNER=PORTAL+"/mdpd-homepage-banner.jpg?v=dpd-dm-20261210"
def dpd_dm_brand(embed,author="Dallas Police Department"):
    embed.set_author(name=author,icon_url=DPD_DM_BADGE)
    embed.set_thumbnail(url=DPD_DM_BADGE)
    embed.set_image(url=DPD_DM_BANNER)
    return embed
RANKS={"Cadet":0,"Probie":1,"Officer":2,"Senior Police Officer":2,"Police Corporal":2,"Sergeant":3,"LT":4,"Captain":5,"Police Commander":6,"Deputy Chief":6,"Assistant Chief of Police":7,"Chief":7}
PREFIX="MDPD | "
CHANNELS={
"Verification":[("verify-account",-1,-1)],
"Information":[("portal-access",0,5),("announcements",0,5),("department-sop",0,5),("personnel-chat",0,0)],
"Academy":[("academy-information",0,5),("training-requests",0,0),("academy-chat",0,0)],
"Patrol":[("patrol-chat",2,2),("report-writing",2,2),("radio-information",2,5)],
"Supervisors":[("supervisor-chat",3,3),("lieutenant-office",4,4)],
"Command":[("command-chat",5,5),("personnel-administration",5,5),("executive-command",6,6),("chief-office",7,7)]}
COMMANDS=[("setup","Admin","Create department channels using existing roles"),("mdpd-setup","Admin","Alias for setup"),("mdpd-status","Admin","Test portal authentication"),("mdpd-sync","Admin","Verify linked personnel roles"),("dashboard","Admin","Open the control center with a private login code"),("mdpd-link","Personnel","Generate a private portal linking code"),("mdpd-rank","Personnel","View your linked rank"),("website","Everyone","Open the personnel portal"),("mdpd-portal","Everyone","Open the personnel portal"),("help","Everyone","Show command directory"),("purge","Manage Messages","Remove up to 100 recent messages, excluding pinned messages"),("ticket","Everyone","Open a private numbered support ticket"),("claim","Support staff","Claim the current ticket"),("close","Support staff","Close, archive and delete the current ticket"),("ban","Ban Members","Ban a member"),("kick","Kick Members","Kick a member"),("timeout","Moderate Members","Set or clear a timeout"),("role","Captain+ or Administrator","Assign an existing role"),("unrole","Captain+ or Administrator","Remove an existing role"),("say","Captain+ or Administrator","Send a message or colored embed"),("access-level","Personnel","Check website access level"),("dm","Captain+ or Administrator","Send a branded direct message to a member"),("strike","Captain+","Issue a website strike and privately notify the member"),("remove-strike","Commander+","Remove one website strike and privately notify the member"),("announcement","Captain+","Publish an official announcement to the personnel website")]
SETTINGS_PATH=Path(os.getenv("BOT_SETTINGS_PATH","/tmp/mdpd-settings.json"))
def defaults():return {"enabled":True,"interval":60,"presence":"⭐️Ran by DPD"}
def load_settings():
    try:
        d=json.loads(SETTINGS_PATH.read_text())
        if type(d["enabled"]) is bool and type(d["interval"]) is int and 30<=d["interval"]<=900 and isinstance(d["presence"],str) and 1<=len(d["presence"])<=80:
            if d["presence"].casefold() in ("mdpd | atlantic coast rp","powered by kite.onl","powered by acrp","fivem (dpd)"):d["presence"]="⭐️Ran by DPD"
            return d
    except (OSError,ValueError,KeyError,TypeError):pass
    return defaults()
def save_settings(d):
    SETTINGS_PATH.parent.mkdir(parents=True,exist_ok=True)
    tmp=SETTINGS_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(d));tmp.replace(SETTINGS_PATH)
SESSION_AGE=30*24*3600
SESSION_PATH=Path(os.getenv("RAILWAY_VOLUME_MOUNT_PATH","/tmp"))/"mdpd-sessions.json"
def load_sessions():
    try:
        d=json.loads(SESSION_PATH.read_text())
        return {k:tuple(v) for k,v in d.items() if isinstance(v,list) and len(v)==3 and isinstance(v[1],(int,float)) and v[1]>time.time()}
    except (OSError,ValueError,TypeError,AttributeError):return {}
def digest(v):return hashlib.sha256(v.encode()).hexdigest()
def generated_name(name):return name in {PREFIX+rank for rank in RANKS}
def rank_name(name):
    n=" ".join(name.casefold().split())
    if n.startswith("★》") and n.endswith("《★"):
        n=n[2:-2].strip()
        if n.startswith("mdpd "):n=n[5:].strip()
    aliases={"police officer":"Officer","lieutenant":"LT","police lieutenant":"LT","police sergeant":"Sergeant","police captain":"Captain","commander":"Police Commander","assistant chief":"Assistant Chief of Police","chief of police":"Chief","corporal":"Police Corporal","senior officer":"Senior Police Officer","probationary officer":"Probie","police cadet":"Cadet","police corporal":"Police Corporal","police commander":"Police Commander","deputy chief of police":"Deputy Chief"}
    return aliases.get(n,next((rank for rank in RANKS if rank.casefold()==n),None))
def existing_rank_roles(roles,bound):
    eligible={str(r.id):r for r in roles if not r.managed and not r.is_default() and not generated_name(r.name)}
    fixed={rank:eligible[rid] for rank,rid in bound.items() if rid in eligible and rank in RANKS}
    used={str(r.id) for r in fixed.values()}
    for rank in RANKS:
        if rank in fixed:continue
        candidates=[r for rid,r in eligible.items() if rid not in used and rank_name(r.name)==rank]
        if len(candidates)==1:fixed[rank]=candidates[0];used.add(str(candidates[0].id))
    return fixed
def validate(data):
    if not isinstance(data,dict) or data.get("version")!=1 or data.get("role_levels")!=RANKS or not isinstance(data.get("members"),list):
        raise RuntimeError("Portal rank schema mismatch; no roles changed")
    out={}
    for r in data["members"]:
        if not isinstance(r,dict):raise RuntimeError("Invalid roster")
        uid=r.get("discord_id");rank=r.get("rank");level=r.get("level")
        if not isinstance(uid,str) or not re.fullmatch(r"[0-9]{15,22}",uid) or not isinstance(rank,str) or rank not in RANKS or type(level) is not int or RANKS[rank]!=level or int(uid) in out:raise RuntimeError("Invalid roster; no roles changed")
        out[int(uid)]=rank
    return out
def validate_flow(raw):
    if not isinstance(raw,dict):raise RuntimeError("Invalid workflow")
    nodes=raw.get("nodes");edges=raw.get("edges")
    if not isinstance(nodes,list) or not isinstance(edges,list) or not 2<=len(nodes)<=25 or len(edges)>48:raise RuntimeError("Add at least one action; maximum 24 blocks")
    out={};links={};types={"trigger","reply","embed","wait","set","condition","dm","channel","ticket","ban","kick","timeout","role","unrole","has_role","member_info","website","stop"}
    for n in nodes:
        if not isinstance(n,dict):raise RuntimeError("Invalid block")
        ident=n.get("id");kind=n.get("type")
        if not isinstance(ident,str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,32}",ident) or ident in out or kind not in types or (ident=="start")!=(kind=="trigger"):raise RuntimeError("Invalid block ID or type")
        q={"id":ident,"type":kind}
        for k in ("x","y"):
            v=n.get(k,0)
            if type(v) not in (int,float) or not 0<=v<=4000:raise RuntimeError("Invalid block position")
            q[k]=int(v)
        if kind in ("reply","embed","dm","channel","ticket"):
            msg=n.get("text","")
            if not isinstance(msg,str) or not 1<=len(msg.strip())<=1800:raise RuntimeError("Enter a message in every reply block")
            q["text"]=msg
            color=n.get("color","d4af52")
            if not isinstance(color,str) or not re.fullmatch(r"[a-fA-F0-9]{6}",color):raise RuntimeError("Invalid embed color")
            q["color"]=color
        if kind=="channel":
            cid=n.get("channel","")
            if not isinstance(cid,str) or not re.fullmatch(r"[0-9]{15,22}",cid):raise RuntimeError("Choose a destination channel")
            q["channel"]=cid
        if kind in ("ban","kick","timeout"):
            reason=n.get("reason","")
            if not isinstance(reason,str) or len(reason)>300:raise RuntimeError("Invalid moderation reason")
            q["reason"]=reason
            if kind=="timeout":
                minutes=n.get("minutes",5)
                if type(minutes) is not int or not 0<=minutes<=40320:raise RuntimeError("Timeout must be 0–40320 minutes")
                q["minutes"]=minutes
        if kind in ("role","unrole","has_role"):
            rid=n.get("role","")
            if not isinstance(rid,str) or not re.fullmatch(r"[0-9]{15,22}",rid):raise RuntimeError("Choose a server role")
            q["role"]=rid
        if kind=="wait":
            v=n.get("seconds",1)
            if type(v) is not int or not 1<=v<=5:raise RuntimeError("Wait blocks must be 1–5 seconds")
            q["seconds"]=v
        elif kind in ("set","condition"):
            key=n.get("key","")
            value=n.get("value","")
            if not isinstance(key,str) or not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]{0,31}",key) or not isinstance(value,str) or len(value)>300:raise RuntimeError("Invalid variable name or value")
            if kind=="set" and key in ("user","server","user_id"):raise RuntimeError("Built-in variables cannot be overwritten")
            q.update(key=key,value=value)
        out[ident]=q
    if "start" not in out:raise RuntimeError("Missing command trigger")
    for e in edges:
        if not isinstance(e,dict):raise RuntimeError("Invalid connection")
        f=e.get("from");p=e.get("port");t=e.get("to")
        if not all(isinstance(v,str) for v in (f,p,t)) or f not in out or t not in out or t=="start" or p not in (("true","false") if out[f]["type"] in ("condition","has_role") else (() if out[f]["type"]=="stop" else ("next",))) or (f,p) in links:raise RuntimeError("Invalid connection")
        links[f,p]=t
    seen=set();stack=set()
    def visit(n):
        if n in stack:raise RuntimeError("Loops are not supported")
        if n in seen:return
        stack.add(n)
        for (f,p),t in links.items():
            if f==n:visit(t)
        stack.remove(n);seen.add(n)
    visit("start")
    if len(seen)!=len(out):raise RuntimeError("Connect all blocks to the trigger")
    if not any(n["type"] in ("reply","embed","dm","channel","ticket","ban","kick","timeout","role","unrole","member_info","website") for n in out.values()):raise RuntimeError("Add at least one executable action")
    return {"nodes":list(out.values()),"edges":[{"from":f,"port":p,"to":t} for (f,p),t in links.items()]}
def flow_for(spec):
    if "flow" in spec:return spec["flow"]
    return {"nodes":[{"id":"start","type":"trigger","x":300,"y":50},{"id":"legacy","type":"embed" if spec.get("embed") else "reply","x":300,"y":210,"text":spec.get("message",""),"color":spec.get("color","d4af52")}],"edges":[{"from":"start","port":"next","to":"legacy"}]}
def selftest():
    assert validate({"version":1,"role_levels":RANKS,"members":[{"discord_id":"123456789012345678","rank":"Cadet","level":0}]})=={123456789012345678:"Cadet"}
    try:validate({"version":1,"role_levels":{},"members":[]})
    except RuntimeError:pass
    else:raise AssertionError("Invalid schema accepted")
    assert len(RANKS)==12 and sum(map(len,CHANNELS.values()))==17
    assert len(digest("test"))==64
    assert len(validate_flow(flow_for({"message":"hello"}))["nodes"])==2
    ticket_flow={"nodes":[{"id":"start","type":"trigger"},{"id":"support","type":"ticket","text":"Help"}],"edges":[{"from":"start","port":"next","to":"support"}]}
    assert "channel" not in validate_flow(ticket_flow)["nodes"][1]
    try:validate_flow({"nodes":[{"id":"start","type":"trigger"}],"edges":[]})
    except RuntimeError:pass
    else:raise AssertionError("Empty workflow published")
    assert generated_name("MDPD | Cadet") and not generated_name("Cadet")
    assert rank_name("Police Officer")=="Officer" and rank_name("MDPD | Officer") is None

CSS="""
:root{color-scheme:dark;--bg:#081426;--card:#122642;--line:#344b69;--text:#f5f1e6;--muted:#b6c7df;--accent:#e3c66f}*{box-sizing:border-box}body{margin:0;background:radial-gradient(ellipse at top,#1d3e70 0,transparent 55%),var(--bg);color:var(--text);font:15px/1.55 system-ui,sans-serif}main{max-width:1060px;margin:auto;padding:24px 20px 64px}header{display:flex;align-items:center;justify-content:space-between;gap:14px;flex-wrap:wrap;margin-bottom:38px}.brand{display:flex;align-items:center;gap:12px;font-weight:800;letter-spacing:.06em}.mark{display:grid;place-items:center;width:76px;height:76px;flex:0 0 76px;border:1px solid #d4af52;border-radius:16px;background:#102b4d;color:#f3e6bf;overflow:hidden}.mark img{width:100%;height:100%;object-fit:contain}.brand strong{display:block;letter-spacing:.04em;font-size:17px}.brand small{display:block;font-weight:500;letter-spacing:0}.card{box-shadow:0 8px 25px #0002}header{padding-bottom:20px;border-bottom:1px solid var(--line)}small,.muted{color:var(--muted)}h1{font-size:clamp(30px,6vw,48px);line-height:1.12;margin:10px 0}h2{font-size:20px;margin:0 0 14px}p{margin:8px 0 16px}a{color:var(--accent)}.eyebrow{font-size:11px;font-weight:800;letter-spacing:.15em;color:var(--accent)}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:14px;margin:22px 0}.card{background:var(--card);border:1px solid var(--line);border-radius:18px;padding:22px;margin-bottom:16px}.metric{font-size:24px;font-weight:800;margin-top:6px}.ok{color:#83e6b3}.warn{color:#ffcc84}.actions{display:flex;gap:10px;flex-wrap:wrap}button,.btn{display:inline-flex;justify-content:center;align-items:center;min-height:46px;padding:12px 17px;border:1px solid #526c90;border-radius:10px;font:inherit;font-weight:700;background:#234674;color:var(--text);text-decoration:none;cursor:pointer}.primary{background:#d4af52;color:#14243c;border-color:#d4af52}input,select,textarea{width:100%;min-height:46px;border:1px solid #4a6285;border-radius:10px;background:#0b1c34;color:var(--text);padding:10px 12px;font:inherit;margin:5px 0 14px}textarea{min-height:140px;resize:vertical}label{display:block;font-weight:600}.cmd{display:flex;justify-content:space-between;gap:12px;align-items:start;padding:13px 0;border-bottom:1px solid var(--line)}.cmd:last-child{border:0}code{color:#f3e6bf;overflow-wrap:anywhere}.tag{font-size:11px;color:var(--muted);border:1px solid var(--line);border-radius:20px;padding:3px 9px;white-space:nowrap}.notice{border-left:3px solid var(--accent);padding:12px;background:#1b365c;margin:16px 0;overflow-wrap:anywhere}footer{margin-top:30px;color:var(--muted);font-size:12px}@media(max-width:520px){main{padding:18px 14px 40px}.card{padding:17px}.actions>*{flex:1 1 100%}.grid{grid-template-columns:1fr;gap:0}header{margin-bottom:25px}.cmd{gap:7px}}

main{max-width:1280px;padding:28px 28px 64px}header{margin-bottom:16px}.brand strong{color:#f6d785}.dashboard-nav{padding:10px;background:#10213b;border:1px solid var(--line);border-radius:14px;margin-bottom:20px;gap:8px}.dashboard-nav .btn{background:transparent;border-color:transparent}.dashboard-nav .btn:hover,.dashboard-nav .btn:focus-visible{background:#244875;border-color:#d4af52}.department-banner{position:relative;overflow:hidden;border:1px solid #b99749;border-radius:18px;margin:0 0 30px;background:#102b4d;min-height:100px}.department-banner img{display:block;width:100%;aspect-ratio:3.5;object-fit:contain;background:#102b4d}.banner-label{display:flex;justify-content:space-between;gap:10px;flex-wrap:wrap;padding:10px 18px;background:#0b1c34;color:#f2d184;font-size:11px;font-weight:800;letter-spacing:.12em}.banner-label span{color:#c6d6ed}.card{background:linear-gradient(145deg,#172e4f,#10213b);border-radius:14px}.feature{text-decoration:none;display:block;color:var(--text);margin:0}.feature h2{margin:10px 0;color:#f1d184}.feature p{color:var(--muted);margin:0}.feature:hover,.feature:focus-visible{border-color:#d4af52}.feature-grid{grid-template-columns:repeat(auto-fit,minmax(240px,1fr))}.metric{overflow-wrap:anywhere}.btn:hover,button:hover{filter:brightness(1.12)}:focus-visible{outline:2px solid #f1d184;outline-offset:3px}footer{border-top:1px solid var(--line);padding-top:18px}@media(max-width:520px){main{padding:14px 12px 36px}.dashboard-nav>*{flex:1 1 42%}.department-banner img{aspect-ratio:2.5}.banner-label{font-size:9px}.feature-grid{gap:10px}.brand strong{font-size:14px}}

.dashboard-menu{position:relative;margin-bottom:20px;z-index:5}.dashboard-menu summary{display:flex;align-items:center;gap:12px;min-height:48px;width:max-content;max-width:100%;padding:10px 17px;border:1px solid #b99749;border-radius:10px;background:#142e50;color:#f2d184;font-weight:800;cursor:pointer;list-style:none}.dashboard-menu summary::-webkit-details-marker{display:none}.hamburger{display:grid;gap:4px;width:22px}.hamburger i{height:2px;background:currentColor;border-radius:2px}.menu-chevron{margin-left:8px}.dashboard-menu[open] .menu-chevron{transform:rotate(180deg)}.dashboard-menu .dashboard-nav{position:absolute;top:calc(100% + 8px);left:0;display:flex;flex-direction:column;align-items:stretch;min-width:250px;max-width:calc(100vw - 24px);margin:0;padding:8px;box-shadow:0 16px 40px #0008;border-color:#b99749}.dashboard-menu .dashboard-nav .btn{justify-content:flex-start;flex:none;text-align:left}.dashboard-menu:not([open]) .dashboard-nav{display:none}@media(max-width:520px){.dashboard-menu .dashboard-nav{width:min(300px,calc(100vw - 24px));min-width:0}}

.public-nav{display:flex;flex-wrap:wrap;gap:10px;margin-bottom:20px}.landing-hero{padding:clamp(22px,5vw,58px);background:linear-gradient(135deg,#17365d,#0b1c34);border:1px solid #b99749;border-radius:18px;margin-bottom:28px}.landing-hero h1{max-width:850px}.landing-hero p{max-width:680px;color:var(--muted);font-size:17px}.landing-support{scroll-margin-top:20px}.landing-support .card{margin:0}.landing-support .grid{margin-bottom:0}@media(max-width:520px){.public-nav .btn{flex:1 1 auto;font-size:13px}.landing-hero{padding:22px}}

.ticket-disclosure summary{cursor:pointer;color:#f2d184;font-weight:800;padding:12px 16px;border:1px solid #b99749;border-radius:10px;background:#142e50}.ticket-disclosure[open] summary{margin-bottom:18px}.ticket-disclosure form{margin-top:16px}.ticket-disclosure:target{outline:2px solid #d4af52;scroll-margin-top:20px}
"""
def render(body,title="DPD | Discord Operations Center"):
    logo=escape(DPD_DM_BADGE,quote=True)
    mark="<img src='"+logo+"' alt='Dallas Police Department badge' width='76' height='76'>" if logo else "DPD"
    favicon="<link rel='icon' href='"+logo+"'>" if logo else ""
    profile=PROFILE.get()
    account="<a class='btn primary' href='/discord/login'>Sign in with Discord</a>"
    if profile:
        member,csrf=profile
        role="Server owner" if member.id==member.guild.owner_id else member.top_role.name
        account="<div style='display:flex;align-items:center;gap:10px;flex-wrap:wrap'><img src='"+escape(str(member.display_avatar.with_size(64)),quote=True)+"' width='44' height='44' style='border-radius:50%' alt='Discord avatar'><div><strong>"+escape(member.display_name)+"</strong><small style='display:block'>"+escape(role)+"</small></div><form method='post' action='/tools'><input type='hidden' name='csrf' value='"+escape(csrf,quote=True)+"'><button name='action' value='signout'>Sign out</button></form></div>"
    navigation="<details class='dashboard-menu'><summary><span class='hamburger' aria-hidden='true'><i></i><i></i><i></i></span><span>Menu</span><span class='menu-chevron' aria-hidden='true'>⌄</span></summary><nav class='actions dashboard-nav' aria-label='Dashboard navigation'><a class='btn' href='/'>Dashboard</a><a class='btn' href='/tools?tab=roles'>Role Bindings</a><a class='btn' href='/tools?tab=tickets'>Support Tickets</a><a class='btn' href='/tools?tab=commands'>Command Builder</a><a class='btn' href='/tools?tab=settings'>Settings</a></nav></details>" if profile else "<nav class='public-nav' aria-label='Public navigation'><a class='btn' href='/'>Home</a><a class='btn' href='/#support'>Support Tickets</a><a class='btn' href='"+PORTAL+"/api/mdpd-contact'>Website Help Desk</a></nav>"
    return "<!doctype html><html lang='en'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width, initial-scale=1'><title>"+escape(title)+"</title>"+favicon+"<style>"+CSS+"</style></head><body><main><header><div class='brand'><div class='mark'>"+mark+"</div><div><strong>DALLAS POLICE DEPARTMENT</strong><small>Heart of Texas Roleplay · Discord Operations</small></div></div>"+account+"</header>"+navigation+"<section class='department-banner' aria-label='Dallas Police Department banner'><img src='"+escape(PORTAL+"/dpd-discord-banner.jpg",quote=True)+"' alt='Dallas Police Department — Heart of Texas Roleplay'><div class='banner-label'>HEART OF TEXAS ROLEPLAY <span>DISCORD OPERATIONS CENTER</span></div></section>"+body+"<footer>DPD · Heart of Texas Roleplay · Discord Operations Center · Roleplay community, not a government service</footer></main></body></html>"
def response(body,status=200):
    return web.Response(text=render(body),content_type="text/html",status=status)
class Control(commands.Bot):
    def __init__(self):
        intents=discord.Intents.default();intents.members=True
        super().__init__(command_prefix="!",intents=intents,help_command=None,allowed_mentions=discord.AllowedMentions.none())
        self.guild_id=int(os.getenv("DISCORD_GUILD_ID","0") or "0");self.admin_id=int(os.getenv("DISCORD_ADMIN_ROLE_ID","0") or "0")
        self.ref=discord.Object(id=self.guild_id);self.settings=load_settings()
        self.lock=asyncio.Lock();self.codes={};self.sessions=load_sessions();self.attempts=[];self.oauth_flows={}
        self.last="Not checked";self.last_sync="Never";self.count=None;self.runner=None;self.portal_http=None
        self.install_commands()
        self.custom={name:spec for name,spec in self.settings.get('custom',{}).items() if name not in {x[0] for x in COMMANDS}}
        self.ticket_lock=asyncio.Lock();self.ticket_times={};self.last_ticket_number=0
        self.custom_lock=asyncio.Lock()
        for name,spec in self.custom.items():self.install_custom(name,spec)
    async def start_web(self):
        self.portal_http=aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15))
        app=web.Application(client_max_size=262144,middlewares=[self.security])
        app.add_routes([web.get("/",self.home),web.get("/health",self.health),web.get("/builder.js",self.builder_script),web.get("/tools",self.tools_page),web.post("/tools",self.tools_action),web.get("/discord/login",self.oauth_start),web.get("/discord/callback",self.oauth_callback),web.post("/login",self.dashboard_login),web.post("/admin",self.action)])
        self.runner=web.AppRunner(app,access_log=None);await self.runner.setup()
        await web.TCPSite(self.runner,"0.0.0.0",int(os.getenv("PORT","8080"))).start()
        LOG.info("Control center HTTP listener started")
    async def setup_hook(self):
        self.add_view(self.ticket_panel_view())
        self.add_view(self.ticket_manage_view())
        try:
            registered=await self.tree.sync(guild=self.ref)
            LOG.info("Registered %d guild slash commands",len(registered))
        except discord.HTTPException as exc:
            self.last="Command registration failed: HTTP "+str(exc.status)
            LOG.warning("%s",self.last)
        self.periodic.change_interval(seconds=self.settings["interval"]);self.periodic.start()
    async def close(self):
        self.periodic.cancel()
        if self.portal_http:await self.portal_http.close()
        await super().close()
    async def on_ready(self):
        global BRAND_LOGO
        if self.user and self.user.avatar:
            BRAND_LOGO=str(self.user.avatar.with_size(256).with_format("png"))
        await self.change_presence(activity=discord.CustomActivity(name=self.settings["presence"]))
        LOG.info("Discord connected")
        try:
            roles=await self.guild().fetch_roles()
            LOG.info("Original role catalog: %s",json.dumps([{"id":str(r.id),"name":r.name,"position":r.position} for r in sorted(roles,reverse=True) if not r.managed and not r.is_default() and not generated_name(r.name)],ensure_ascii=True))
            data=await self.binding_data()
            LOG.info("Website effective role bindings: %s",json.dumps(data["roles"],ensure_ascii=True))
        except (RuntimeError,discord.HTTPException,KeyError) as exc:LOG.warning("Role mapping verification unavailable: %s",type(exc).__name__)
        try:
            if not getattr(self,"ticket_release_announced",False):
                target=await self.guild().fetch_channel(1579030847477121064)
                matches=[target] if isinstance(target,discord.TextChannel) else []
                if len(matches)!=1:
                    LOG.warning("Ticket release announcement skipped: found %s matching bot update channels",len(matches))
                else:
                    channel=matches[0]
                    marker="DPD Support Services | Release 2026-12-10-ticket-pdf"
                    found=False
                    async for message in channel.history(limit=None):
                        if message.author.id==self.user.id and any(e.footer.text==marker for e in message.embeds):
                            found=True
                            break
                    if not found:
                        e=discord.Embed(title="DPD Bot Update | Support Ticket System",description="**New support ticket improvements**\n\n• Two-step departmental incident report with seven required fields and severity validation.\n• Private support channels with Claim Ticket and Close Ticket buttons, plus /claim and /close.\n• Modern DPD PDF transcripts containing incident details, claimed-by information and actual ticket conversation.\n• Automated bot messages and raw embed data removed from transcripts.\n• Private closure DMs with View Ticket Logs for the requester and responsible staff.\n• Ticket channels are deleted after successful transcript delivery.\n• Improved PDF image handling and safe fallback if branding images fail.\n\nPlease complete all incident details when opening a ticket. Report any remaining issues through the support panel.",color=0x102743)
                        e.set_author(name="Dallas Police Department",icon_url=DPD_DM_BADGE)
                        e.set_thumbnail(url=DPD_DM_BADGE)
                        e.set_image(url=DPD_DM_BANNER)
                        e.set_footer(text=marker)
                        await channel.send(embed=e,allowed_mentions=discord.AllowedMentions.none())
                    self.ticket_release_announced=True
                    LOG.info("Ticket release announcement present in channel %s",channel.id)
        except Exception:
            LOG.exception("Ticket release announcement failed")
        try:
            if not getattr(self,"welcome_test_sent",False):
                g=self.guild()
                members=await g.query_members(query="adison6",limit=100)
                matches=[m for m in members if m.name.lower()=="adison6"]
                if len(matches)!=1:
                    LOG.warning("Welcome test skipped: exact username adison6 not uniquely found")
                else:
                    member=matches[0]
                    channel=await g.fetch_channel(1577449479714373762)
                    marker="DPD Welcome Test | 2026-12-10"
                    found=False
                    async for message in channel.history(limit=None):
                        if message.author.id==self.user.id:
                            for embed in message.embeds:
                                if embed.footer.text==marker:
                                    if embed.color!=discord.Colour(0xD4AF37):
                                        embed.color=discord.Colour(0xD4AF37)
                                        await message.edit(embed=embed,allowed_mentions=discord.AllowedMentions.none())
                                        LOG.info("Existing welcome test recolored gold: %s",message.id)
                                    found=True
                                    break
                        if found:break
                    if not found:
                        e=discord.Embed(title="Welcome to Dallas Police Department!",description="Welcome to HTRP | Dallas Police Department Official Server, "+member.mention+"! We are glad to have you here.\n\n*This is a test welcome message.*",color=0xD4AF37)
                        e.set_thumbnail(url=DPD_DM_BADGE)
                        e.set_image(url=DPD_DM_BANNER)
                        e.set_footer(text=marker)
                        await channel.send(content=member.mention,embed=e,allowed_mentions=discord.AllowedMentions(everyone=False,roles=False,users=[member],replied_user=False))
                    self.welcome_test_sent=True
                    LOG.info("Welcome test present in channel %s",channel.id)
        except Exception:
            LOG.exception("Welcome test failed")
    async def on_member_join(self,member):
        if member.guild.id!=self.guild_id:return
        try:
            channel=member.guild.get_channel(1577449479714373762) or await member.guild.fetch_channel(1577449479714373762)
            if not isinstance(channel,discord.TextChannel) or channel.guild.id!=self.guild_id:
                LOG.warning("Welcome channel is not a text channel in the configured server")
                return
            await channel.send("Welcome to HTRP | Dallas Police Department Official Server, "+member.mention+"!",allowed_mentions=discord.AllowedMentions(everyone=False,roles=False,users=[member],replied_user=False))
            LOG.info("Welcome message sent")
        except discord.HTTPException as exc:LOG.warning("Welcome message failed: HTTP %s",exc.status)
    @web.middleware
    async def security(self,request,handler):
        token=PROFILE.set(None)
        try:
            if request.path not in ("/health","/builder.js","/discord/callback","/discord/login"):
                s=await self.session(request,False)
                if s:PROFILE.set((request["verified_member"],s[2]))
            r=await handler(request)
        except web.HTTPException as e:r=e
        except Exception:
            LOG.exception("Dashboard request failed");r=response("<h1>Request failed</h1><p>Try again or check Railway logs.</p>",500)
        finally:PROFILE.reset(token)
        r.headers.update({"Cache-Control":"no-store","X-Content-Type-Options":"nosniff","Referrer-Policy":"no-referrer","Content-Security-Policy":"default-src 'none'; img-src https://cdn.discordapp.com https://media.discordapp.net https://mdpd-production.up.railway.app; style-src 'unsafe-inline'; script-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'","X-Frame-Options":"DENY"})
        return r
    def guild(self):
        g=self.get_guild(self.guild_id)
        if not self.is_ready() or g is None:raise RuntimeError("Bot is not connected to the configured server")
        return g
    def admin(self,m):
        return isinstance(m,discord.Member) and m.guild.id==self.guild_id and (m.id==m.guild.owner_id or m.guild_permissions.administrator or any(r.id==self.admin_id and not r.is_default() and not r.name.startswith(PREFIX) for r in m.roles))
    async def api(self,endpoint,data=None):
        key=os.getenv("MDPD_DISCORD_SYNC_SECRET","").strip()
        if len(key)<32:raise RuntimeError("Website integration secret must contain at least 32 characters")
        try:
            async with self.portal_http.request("POST" if data is not None else "GET",PORTAL+"/api/discord-sync/"+endpoint,headers={"Authorization":"Bearer "+key},json=data,allow_redirects=False) as r:
                if r.status!=200:
                    if endpoint in ("discipline","announcement"):
                        try: detail=(await r.json()).get("error")
                        except (ValueError,aiohttp.ClientError,AttributeError): detail=None
                        if isinstance(detail,str) and 0<len(detail)<=1000:raise RuntimeError(detail)
                    raise RuntimeError("Portal HTTP "+str(r.status)+": "+{401:"Authentication rejected",403:"Access denied",404:"Bridge not installed",503:"Bridge unavailable"}.get(r.status,"Check portal"))
                return await r.json()
        except (aiohttp.ClientError,asyncio.TimeoutError,ValueError):raise RuntimeError("Portal connection or response failed") from None
    async def snapshot(self):
        try:
            d=validate(await self.api("roster"));self.count=len(d);self.last="Connected";return d
        except RuntimeError as e:self.last=str(e);raise
    async def binding_data(self):
        data=await self.api("bindings")
        if data.get("version")!=1 or data.get("guild_id")!=str(self.guild_id) or data.get("role_levels")!=RANKS or not isinstance(data.get("bindings"),dict):raise RuntimeError("Portal role binding schema mismatch")
        out=data["bindings"]
        if any(rank not in RANKS or not isinstance(rid,str) or not re.fullmatch(r"[0-9]{15,22}",rid) for rank,rid in out.items()) or len(set(out.values()))!=len(out):raise RuntimeError("Invalid role bindings")
        if not isinstance(data.get("roles"),list) or not isinstance(data.get("effective_bindings"),dict):raise RuntimeError("Website role verification endpoint is not updated")
        return data
    async def bindings(self):
        return (await self.binding_data())["bindings"]
    def role_map(self,g,required=True,bound=None):
        return existing_rank_roles(g.roles,bound or {})
    async def setup(self):
        async with self.lock:
            g=self.guild()
            if not g.me.guild_permissions.manage_roles or not g.me.guild_permissions.manage_channels:raise RuntimeError("Bot requires Manage Roles and Manage Channels")
            bound=await self.bindings();roles=self.role_map(g,False,bound)
            if not roles:raise RuntimeError("Bind existing server rank roles before setting up channels. No duplicate roles will be created.")
            made=0
            for category,channels in CHANNELS.items():
                matches=[c for c in g.categories if c.name==PREFIX+category]
                if len(matches)>1:raise RuntimeError("Duplicate category: "+category)
                cat=matches[0] if matches else await g.create_category(PREFIX+category,overwrites={g.default_role:discord.PermissionOverwrite(view_channel=False),g.me:discord.PermissionOverwrite(view_channel=True,send_messages=True)},reason="MDPD bot setup")
                for name,read,write in channels:
                    existing=[c for c in cat.text_channels if c.name==name]
                    if len(existing)>1:raise RuntimeError("Duplicate channel: "+name)
                    if existing:continue
                    perms={g.default_role:discord.PermissionOverwrite(view_channel=read<0,send_messages=False),g.me:discord.PermissionOverwrite(view_channel=True,send_messages=True)}
                    for rank,r in roles.items():
                        if RANKS[rank]>=read:perms[r]=discord.PermissionOverwrite(view_channel=True,send_messages=RANKS[rank]>=write)
                    if read<0:perms[g.default_role]=discord.PermissionOverwrite(view_channel=True,send_messages=True)
                    await g.create_text_channel(name,category=cat,overwrites=perms,reason="MDPD bot setup");made+=1
            return "Setup complete. "+str(made)+" new channels; existing channels preserved."
    async def sync(self):
        # The server's existing roles are authoritative for verification.
        # Do not add or remove anyone's pre-existing Discord roles.
        async with self.lock:
            g=self.guild();desired=await self.snapshot();bound=await self.bindings();roles=self.role_map(g,False,bound)
            checked=matched=missing=0
            for uid,rank in desired.items():
                try:m=await g.fetch_member(uid)
                except discord.NotFound:missing+=1;continue
                checked+=1
                if roles.get(rank) in m.roles:matched+=1
            self.last_sync=f"{checked} checked, {matched} matching, {checked-matched} rank mismatches, {missing} absent; no Discord roles changed"
            return self.last_sync
    async def duplicate_cleanup(self,actor,apply=False):
        async with self.lock:
            g=self.guild()
            if actor!=g.owner_id:raise RuntimeError("Only the Discord server owner may remove generated duplicate roles")
            if not g.me.guild_permissions.manage_roles:raise RuntimeError("Bot requires Manage Roles")
            bound=await self.bindings()
            # Bindings and role catalog come from the live server.
            roles=await g.fetch_roles();replacement=existing_rank_roles(roles,bound)
            members=[m async for m in g.fetch_members(limit=None)]
            channels=await g.fetch_channels()
            lines=[]
            for role in roles:
                if not generated_name(role.name):continue
                rank=role.name[len(PREFIX):];target=replacement.get(rank)
                if role.managed or role.is_default() or role>=g.me.top_role or role.permissions.value:
                    lines.append(role.name+": skipped; role has permissions or cannot be managed");continue
                if target is None:
                    lines.append(role.name+": skipped; bind a unique existing replacement first");continue
                if any(role in m.roles and target not in m.roles for m in members):
                    lines.append(role.name+": skipped; members still need the existing replacement role");continue
                # Never erase a channel permission that the replacement does not already have.
                if any(role in ch.overwrites and (target not in ch.overwrites or ch.overwrites[role]!=ch.overwrites[target]) for ch in channels):
                    lines.append(role.name+": skipped; channel permissions still reference the duplicate");continue
                if not apply:lines.append(role.name+" → "+target.name+": ready to remove");continue
                try:
                    await role.delete(reason="Owner-approved duplicate MDPD rank cleanup")
                    lines.append(role.name+": removed")
                except discord.HTTPException:lines.append(role.name+": deletion rejected by Discord")
            return "\n".join(lines) or "No generated MDPD rank roles found."
    @tasks.loop(seconds=60)
    async def periodic(self):
        if not self.is_ready() or not self.settings["enabled"]:return
        try:await self.sync()
        except Exception as e:
            self.last_sync=str(e) if isinstance(e,RuntimeError) else type(e).__name__;LOG.warning("Periodic sync: %s",self.last_sync)
    @periodic.before_loop
    async def before_periodic(self):await self.wait_until_ready()
    def dashboard_url(self):
        render_url=os.getenv("RENDER_EXTERNAL_URL","").strip()
        if re.fullmatch(r"https://[a-zA-Z0-9.-]+",render_url):return render_url
        d=os.getenv("RAILWAY_PUBLIC_DOMAIN","").strip()
        return "https://"+d if re.fullmatch(r"[a-zA-Z0-9.-]+",d) else ""
    def clean(self):
        now=time.monotonic()
        self.codes={k:v for k,v in self.codes.items() if v[1]>now}
        self.sessions={k:v for k,v in self.sessions.items() if v[1]>time.time()}
        self.attempts=[t for t in self.attempts if t>now-60]
    def persist_sessions(self):
        SESSION_PATH.parent.mkdir(parents=True,exist_ok=True)
        tmp=SESSION_PATH.with_suffix(".tmp");tmp.write_text(json.dumps(self.sessions));tmp.chmod(0o600);tmp.replace(SESSION_PATH)
    async def session(self,request,admin=True):
        self.clean();s=self.sessions.get(digest(request.cookies.get("mdpd_control","")))
        if not s:return None
        try:
            m=request.get("verified_member") or await self.guild().fetch_member(s[0])
            if m.id!=s[0] or m.bot or m.pending:return None
            request["verified_member"]=m
            return s if (self.admin(m) if admin else True) else None
        except (discord.HTTPException,RuntimeError):return None
    async def health(self,request):
        return web.json_response({"service":"mdpd-bot","discord_ready":self.is_ready() and self.get_guild(self.guild_id) is not None},headers={"Access-Control-Allow-Origin":"*"},status=200)
    async def binding_panel(self,csrf,actor):
        try:
            g=self.guild();data=await self.binding_data();bound=data["bindings"];editable=actor==g.owner_id
            live=await g.fetch_roles()
            eligible=[r for r in live if not r.is_default() and not r.managed and not generated_name(r.name)]
            by_id={str(r.id):r for r in eligible}
            resolved={rank:by_id[rid] for rank,rid in data["effective_bindings"].items() if rank in RANKS and rid in by_id}
            cadet=resolved.get("Cadet")
            # A Discord role position (not a guessed rank list) defines the display order.
            ordered=sorted((r for r in eligible if cadet is None or r>=cadet),reverse=True)
            reverse_map={int(x["id"]):x["rank"] for x in data["roles"] if x.get("rank") in RANKS}
            body="<section class='card'><h2>Original Discord role hierarchy</h2><p class='muted'>Live server roles, highest at the top and Cadet at the bottom. Generated MDPD | rank duplicates and managed integration roles are hidden. Existing Discord permissions are unchanged.</p>"
            if cadet is None:body+="<p class='notice'>Cadet was not uniquely identified. All eligible original roles are displayed until the server owner binds the correct Cadet role.</p>"
            body+="<p>"+str(len(ordered))+" original roles displayed.</p>"
            for r in ordered:
                rank=reverse_map.get(r.id)
                saved=bool(rank and bound.get(rank)==str(r.id))
                perm=", ".join(k.replace("_"," ") for k,v in r.permissions if v) or "No guild permissions"
                body+="<div class='cmd'><div><strong>"+escape(r.name)+"</strong><div class='muted'>Discord role ID "+str(r.id)+" · Position "+str(r.position)+"</div><div class='muted'>"+escape(("Website: "+rank+" · Level "+str(RANKS[rank])+(" · Saved binding" if saved else " · Automatic")) if rank else "Website: Not bound")+"</div><details><summary>Discord permissions</summary><p>"+escape(perm)+"</p></details></div></div>"
                if editable:
                    opts="<option value=''>Choose website rank</option>"
                    for name,level in RANKS.items():
                        if name in resolved and resolved[name].id!=r.id:continue
                        opts+="<option value='"+escape(name,quote=True)+"'"+(" selected" if name==rank else "")+">"+escape(name+" · Level "+str(level))+"</option>"
                    body+="<form method='post' action='/admin'>"+csrf+"<input type='hidden' name='role_id' value='"+str(r.id)+"'><label>Website rank<select name='rank' required>"+opts+"</select></label><button name='action' value='bind'>Bind existing role</button></form>"
                    if saved:body+="<form method='post' action='/admin'>"+csrf+"<input type='hidden' name='rank' value='"+escape(rank,quote=True)+"'><input type='hidden' name='role_id' value=''><button name='action' value='bind'>Remove saved binding</button></form>"
            if not ordered:body+="<p>No eligible existing Discord roles found.</p>"
            if editable:
                # Allow correcting a stale or incorrect Cadet boundary or replacing a saved binding.
                body+="<details><summary>Advanced binding correction</summary><p>Choose any existing server role to replace a website rank mapping, including roles below the current Cadet boundary.</p><form method='post' action='/admin'>"+csrf+"<label>Website rank<select name='rank' required>"+"".join("<option value='"+escape(rank,quote=True)+"'>"+escape(rank)+"</option>" for rank in RANKS)+"</select></label><label>Original Discord role<select name='role_id'><option value=''>Remove saved binding</option>"+"".join("<option value='"+str(r.id)+"'>"+escape(r.name)+"</option>" for r in sorted(eligible,reverse=True))+"</select></label><button name='action' value='bind'>Save binding correction</button></form></details>"
                body+="<h3>Remove generated rank duplicates</h3><p>Preview first. Only eligible duplicate rank roles are removed; roles still needed for member or channel access are skipped.</p><form method='post' action='/admin'>"+csrf+"<button name='action' value='preview_cleanup'>Preview cleanup</button><label>Type REMOVE to delete eligible duplicates<input name='confirm' autocomplete='off'></label><button name='action' value='cleanup'>Remove eligible duplicates</button></form>"
            return body+"</section>"
        except (RuntimeError,discord.HTTPException):return "<section class='card'><h2>Original Discord role hierarchy</h2><p>Cannot load live server roles or portal bindings. Check both services are online.</p></section>"
    async def home(self,request):
        s=await self.session(request)
        member_session=await self.session(request,False) if not s else s
        if not member_session:
            return response("<section class='landing-hero'><div class='eyebrow'>HEART OF TEXAS ROLEPLAY / DIGITAL SERVICES</div><h1>Welcome to the DPD Discord Operations Center</h1><p>Access your departmental Discord dashboard, personnel services and technical assistance in one place.</p><div class='actions'><a class='btn primary' href='/discord/login'>Sign in with Discord</a><a class='btn' href='#support'>Get support</a></div></section><section id='support' class='card landing-support'><div class='eyebrow'>DEPARTMENT SUPPORT</div><h2>Support Ticket Center</h2><p>Submit a website help desk request, track an existing ticket or sign in to open a private Discord support channel.</p><div class='grid feature-grid'><article class='card'><h2>Website Help Desk</h2><p>Open or track a request in the existing DPD website support system. Website support staff receive these tickets.</p><a class='btn primary' href='"+PORTAL+"/api/mdpd-contact'>Open website help desk</a></article><article class='card'><h2>Discord Support</h2><p>Sign in with your Discord account, then select Support Tickets to create a private server support channel.</p><a class='btn' href='/discord/login'>Sign in to Discord</a></article></div></section><section class='card'><h2>Personnel portal</h2><p>Visit the departmental website for personnel resources and services.</p><a class='btn' href='"+PORTAL+"'>Visit DPD website</a></section>")
        online=self.is_ready() and self.get_guild(self.guild_id) is not None
        invite=""
        client_id=self.application_id or os.getenv("DISCORD_CLIENT_ID","")
        if client_id and str(client_id).isdigit():
            url="https://discord.com/oauth2/authorize?"+urlencode({"client_id":client_id,"scope":"bot applications.commands","permissions":str(discord.Permissions(manage_roles=True,manage_channels=True,view_channel=True,send_messages=True,read_message_history=True).value),"guild_id":self.guild_id,"disable_guild_select":"true"})
            invite="<a class='btn primary' href='"+escape(url,quote=True)+"'>Invite bot to Discord</a>"
        body="<div class='eyebrow'>DPD / DIGITAL OPERATIONS</div><h1>Discord Operations Center</h1><p class='muted'>Your central hub for Dallas Police Department Discord administration, personnel access, support and website integration.</p><div class='actions'>"+invite+"<a class='btn' href='"+PORTAL+"'>Personnel portal</a></div><div class='grid'><section class='card'><small>DISCORD CONNECTION</small><div class='metric "+("ok" if online else "warn")+"'>"+("Online" if online else "Offline / connecting")+"</div></section><section class='card'><small>SLASH COMMANDS</small><div class='metric'>"+str(len(COMMANDS))+"</div></section><section class='card'><small>ROLE SOURCE</small><div class='metric'>Live Discord</div></section><section class='card'><small>BOT ACTIVITY</small><div class='metric'>"+escape(self.settings['presence'])+"</div></section></div><div class='eyebrow'>OPERATIONS DIRECTORY</div><div class='grid feature-grid'><a class='card feature' href='/tools?tab=roles'><small>01 / ADMINISTRATION</small><h2>Role management</h2><p>Review Discord role mappings and personnel rank verification.</p></a><a class='card feature' href='/tools?tab=tickets'><small>02 / MEMBER SERVICES</small><h2>Support desk</h2><p>Create private support requests and get departmental assistance.</p></a><a class='card feature' href='/tools?tab=commands'><small>03 / AUTOMATION</small><h2>Command studio</h2><p>Build and manage authorized custom Discord workflows.</p></a><a class='card feature' href='/tools?tab=settings'><small>04 / CONFIGURATION</small><h2>Bot settings</h2><p>Manage activity, synchronization and integration controls.</p></a></div>"
        if not online:
            body+="<p class=\'notice\'>"+escape(self.last if self.last.startswith(("Discord startup","Command registration")) else "Discord connection not ready. Check bot token, server membership and Server Members Intent.")+"</p>"
        if s:
            csrf="<input type='hidden' name='csrf' value='"+escape(s[2],quote=True)+"'>"
            selected=lambda v:" selected" if self.settings["enabled"]==v else ""
            body+="<section class='card'><h2>Administrator controls</h2><p>Portal: "+escape(self.last)+" · Linked personnel: "+escape(str(self.count) if self.count is not None else "Not checked")+"</p><p>Last sync: "+escape(self.last_sync)+"</p><form method='post' action='/admin'>"+csrf+"<label>Automatic rank verification<select name='enabled'><option value='yes'"+selected(True)+">Enabled</option><option value='no'"+selected(False)+">Paused</option></select></label><label>Sync interval (seconds)<input name='interval' type='number' min='30' max='900' required value='"+str(self.settings["interval"])+"'></label><label>Bot activity<input name='presence' maxlength='80' required value='"+escape(self.settings["presence"],quote=True)+"'></label><button class='primary' name='action' value='save'>Save settings</button></form><p class='muted'>Settings persist during this deployment; a new container resets them unless persistent storage is attached.</p><form method='post' action='/admin' class='actions'>"+csrf+"<button name='action' value='test'>Test portal</button><button name='action' value='sync'>Verify roles now</button><button name='action' value='setup'>Create missing channels</button><button name='action' value='logout'>Sign out</button></form></section>"
            body+=await self.binding_panel(csrf,s[0])
        elif member_session:
            body+="<section class='card'><h2>Member dashboard</h2><a class='btn primary' href='/tools?tab=tickets'>Create support ticket</a></section>"
        else:
            body+="<p class='notice'>Sign in using the Discord button at the top to access your dashboard.</p>"
        body+="<section class='card'><div class='eyebrow'>DISCORD REFERENCE</div><h2>Command directory</h2><p class='muted'>Available built-in slash commands and required access levels. Existing command names are retained for compatibility.</p>"+''.join("<div class='cmd'><div><code>/"+n+"</code><div class='muted'>"+escape(d)+"</div></div><span class='tag'>"+a+"</span></div>" for n,a,d in COMMANDS)+"</section><section class='card'><div class='eyebrow'>PERSONNEL SERVICES</div><h2>Link your DPD personnel account</h2><p>Run <code>/mdpd-link</code>, sign into the personnel portal and enter your private verification code.</p><a class='btn' href='"+PORTAL+"/discord-link'>Link account</a></section>"
        return response(body)
    def oauth_config(self):
        return (os.getenv("DISCORD_CLIENT_ID","").strip() or str(self.application_id or ""),os.getenv("DISCORD_CLIENT_SECRET","").strip(),"https://mdpd-discord-bot-production.up.railway.app/discord/callback")
    async def oauth_start(self,request):
        if await self.session(request,False):return web.HTTPSeeOther("/")
        cid,secret,uri=self.oauth_config()
        if not cid.isdigit() or not secret:return response("<h1>Discord OAuth setup required</h1><p>Configure the client ID and secret on the bot service.</p>",503)
        now=time.monotonic()
        self.oauth_flows={k:v for k,v in self.oauth_flows.items() if v>now}
        if len(self.oauth_flows)>=2000:return response("<h1>Try again later</h1>",429)
        state=secrets.token_urlsafe(32);self.oauth_flows[digest(state)]=now+600
        r=web.HTTPFound("https://discord.com/oauth2/authorize?"+urlencode({"client_id":cid,"redirect_uri":uri,"response_type":"code","scope":"identify","state":state}))
        r.set_cookie("__Host-mdpd-oauth-"+digest(state)[:24],state,max_age=600,secure=True,httponly=True,samesite="Lax",path="/")
        return r
    async def oauth_callback(self,request):
        state=request.query.get("state","");code=request.query.get("code","")
        if not re.fullmatch(r"[A-Za-z0-9_-]{43}",state):return response("<h1>Invalid login state</h1><a href='/'>Retry</a>",403)
        name="__Host-mdpd-oauth-"+digest(state)[:24]
        if not hmac.compare_digest(request.cookies.get(name,""),state) or self.oauth_flows.pop(digest(state),0)<time.monotonic() or not code:return response("<h1>Expired or invalid Discord login</h1><a href='/'>Retry</a>",403)
        cid,secret,uri=self.oauth_config()
        try:
            async with self.portal_http.post("https://discord.com/api/v10/oauth2/token",data={"client_id":cid,"client_secret":secret,"grant_type":"authorization_code","code":code,"redirect_uri":uri},allow_redirects=False) as r:
                if r.status!=200:return response("<h1>Discord token exchange failed</h1><a href='/'>Retry</a>",403)
                access=(await r.json())["access_token"]
            async with self.portal_http.get("https://discord.com/api/v10/users/@me",headers={"Authorization":"Bearer "+access},allow_redirects=False) as r:
                if r.status!=200:return response("<h1>Discord identity verification failed</h1>",403)
                uid=int((await r.json())["id"])
            m=await self.guild().fetch_member(uid)
            if m.bot or m.pending:return response("<h1>Complete server membership first</h1>",403)
        except (aiohttp.ClientError,asyncio.TimeoutError,discord.HTTPException,RuntimeError,KeyError,ValueError):return response("<h1>Discord verification failed</h1><a href='/'>Retry</a>",403)
        token=secrets.token_urlsafe(32);self.clean();self.sessions[digest(token)]=(m.id,time.time()+SESSION_AGE,secrets.token_urlsafe(24))
        self.persist_sessions()
        r=web.HTTPSeeOther("/");r.set_cookie("mdpd_control",token,max_age=SESSION_AGE,secure=True,httponly=True,samesite="Lax",path="/");r.del_cookie(name,path="/",secure=True,httponly=True,samesite="Lax");return r
    async def dashboard_login(self,request):
        self.clean()
        if len(self.attempts)>=30:return response("<h1>Try again in one minute</h1>",429)
        self.attempts.append(time.monotonic())
        d=await request.post();code=str(d.get("code","")).strip()
        v=self.codes.pop(digest(code),None)
        if not v:return response("<h1>Invalid or expired code</h1><p>Run /dashboard again in Discord.</p><a href='/'>Return</a>",403)
        try:m=await self.guild().fetch_member(v[0])
        except (discord.HTTPException,RuntimeError):return response("<h1>Discord verification unavailable</h1>",503)
        if not self.admin(m):return response("<h1>Access denied</h1>",403)
        token=secrets.token_urlsafe(32);self.sessions[digest(token)]=(m.id,time.time()+SESSION_AGE,secrets.token_urlsafe(24))
        self.persist_sessions()
        r=web.HTTPSeeOther("/");r.set_cookie("mdpd_control",token,max_age=SESSION_AGE,httponly=True,secure=True,samesite="Strict",path="/");return r
    async def action(self,request):
        s=await self.session(request)
        if not s:return response("<h1>Sign in required</h1><a href='/'>Return</a>",403)
        d=await request.post()
        if not hmac.compare_digest(str(d.get("csrf","")).encode(),s[2].encode()):return response("<h1>Invalid session</h1>",403)
        action=d.get("action")
        try:
            if action=="logout":
                self.sessions.pop(digest(request.cookies.get("mdpd_control","")),None);self.persist_sessions();r=web.HTTPSeeOther("/");r.del_cookie("mdpd_control",path="/");return r
            if action=="save":
                interval=int(d.get("interval","0"));presence=str(d.get("presence","")).strip()
                if not 30<=interval<=900 or not 1<=len(presence)<=80 or d.get("enabled") not in ("yes","no"):raise RuntimeError("Invalid settings")
                new={**self.settings,"enabled":d["enabled"]=="yes","interval":interval,"presence":presence};save_settings(new);self.settings=new
                self.periodic.change_interval(seconds=interval);await self.change_presence(activity=discord.CustomActivity(name=presence));message="Settings saved."
            elif action=="test":message=f"Portal connected. {len(await self.snapshot())} linked personnel."
            elif action=="sync":message=await self.sync()
            elif action=="setup":message=await self.setup()
            elif action in ("preview_cleanup","cleanup"):
                if action=="cleanup" and d.get("confirm")!="REMOVE":raise RuntimeError("Type REMOVE to confirm deleting eligible duplicate roles")
                message=await self.duplicate_cleanup(s[0],action=="cleanup")
            elif action=="bind":
                g=self.guild()
                if s[0]!=g.owner_id:raise RuntimeError("Only the Discord server owner may change role bindings")
                rank=str(d.get("rank",""));rid=str(d.get("role_id",""))
                if rank not in RANKS:raise RuntimeError("Invalid website rank")
                if rid:
                    if not re.fullmatch(r"[0-9]{15,22}",rid):raise RuntimeError("Invalid Discord role")
                    r=g.get_role(int(rid))
                    if not r or r.managed or r.is_default() or generated_name(r.name):raise RuntimeError("Select an existing server role, not a generated MDPD rank")
                async with self.lock:
                    await self.api("bindings",{"rank":rank,"role_id":rid,"actor":str(s[0]),"guild_id":str(self.guild_id)})
                message="Role binding saved. Website permissions use the selected rank; Discord permissions were not modified."
            else:raise RuntimeError("Unknown action")
        except (RuntimeError,ValueError,discord.HTTPException) as e:
            message=str(e) if isinstance(e,RuntimeError) else "Action failed; check settings and bot permissions."
        LOG.info("Dashboard action %s by authorized administrator",action)
        return response("<section class='card'><h1>Operation result</h1><p class='notice'>" +escape(message).replace('\n','<br>')+"</p><a class='btn primary' href='/'>Return to dashboard</a></section>")
    async def ticket_channels(self,guild):
        # Discord can introduce channel types before discord.py supports them.
        # The gateway cache retains supported channels without rejecting the entire list.
        try:
            return await guild.fetch_channels()
        except discord.InvalidData:
            LOG.warning("Using supported cached channels for ticket routing in guild %s",guild.id)
            return list(guild.channels)
    async def ticket_transcript_pdf(self,ticket,lines):
        import io
        from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Image, KeepTogether
        from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
        from reportlab.lib import colors
        from reportlab.lib.utils import ImageReader
        from xml.sax.saxutils import escape as xml_escape
        assets={}
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=12)) as session:
            for key,url in (("badge",DPD_DM_BADGE),("banner",DPD_DM_BANNER)):
                try:
                    async with session.get(url) as response:
                        response.raise_for_status()
                        raw=bytearray()
                        async for chunk in response.content.iter_chunked(65536):
                            raw.extend(chunk)
                            if len(raw)>5*1024*1024:raise ValueError("Image too large")
                        from PIL import Image as PILImage
                        with PILImage.open(io.BytesIO(raw)) as source:
                            source.load()
                            source.thumbnail((1600,800))
                            normalized=io.BytesIO()
                            source.convert("RGBA").save(normalized,format="PNG")
                        data=normalized.getvalue()
                        ImageReader(io.BytesIO(data)).getRGBData()
                        assets[key]=data
                except Exception as exc:LOG.warning("Transcript branding %s unavailable: %s",key,type(exc).__name__)
        def render():
            out=io.BytesIO()
            navy=colors.HexColor("#102743")
            gold=colors.HexColor("#B89A53")
            styles=getSampleStyleSheet()
            body=ParagraphStyle("TranscriptBody",fontName="Helvetica",fontSize=9,leading=14,textColor=navy,spaceAfter=7,splitLongWords=True)
            heading=ParagraphStyle("TranscriptHeading",fontName="Helvetica-Bold",fontSize=22,leading=27,textColor=navy,spaceAfter=10)
            meta=ParagraphStyle("TranscriptMeta",parent=body,fontSize=10,leading=15)
            def clean(value):
                return xml_escape("".join(c for c in str(value) if ord(c)>=32 or c in "\n\t")).replace("\n","<br/>")
            def page(canvas,doc):
                w,h=doc.pagesize
                canvas.setFillColor(navy);canvas.rect(0,h-76,w,76,fill=1,stroke=0)
                canvas.setFillColor(gold);canvas.rect(0,h-79,w,3,fill=1,stroke=0)
                if "badge" in assets:
                    canvas.drawImage(ImageReader(io.BytesIO(assets["badge"])),38,h-65,50,50,preserveAspectRatio=True,mask="auto")
                canvas.setFillColor(colors.white);canvas.setFont("Helvetica-Bold",15);canvas.drawString(100,h-34,"DALLAS POLICE DEPARTMENT")
                canvas.setFont("Helvetica",9);canvas.drawString(100,h-51,"HTRP  |  OFFICE OF SUPPORT SERVICES")
                canvas.setStrokeColor(gold);canvas.line(40,43,w-40,43)
                canvas.setFillColor(navy);canvas.setFont("Helvetica",8);canvas.drawString(40,29,"PRIVATE ROLEPLAY SUPPORT RECORD  |  #"+ticket)
                canvas.drawRightString(w-40,29,"Page "+str(doc.page))
            doc=SimpleDocTemplate(out,pagesize=(612,792),leftMargin=42,rightMargin=42,topMargin=96,bottomMargin=58,title="DPD Support Ticket "+ticket,author="Dallas Police Department | HTRP")
            story=[]
            if "banner" in assets:
                raw=assets["banner"];iw,ih=ImageReader(io.BytesIO(raw)).getSize()
                scale=min(528/iw,140/ih)
                story.extend([Image(io.BytesIO(raw),width=iw*scale,height=ih*scale),Spacer(1,14)])
            story.append(Paragraph("Support Ticket Transcript",heading))
            for line in lines[:3]:story.append(Paragraph(clean(line),meta))
            story.append(Spacer(1,12))
            story.append(Paragraph("<b>Incident details</b>",meta))
            for line in lines[4:]:
                if line=="__DPD_CONVERSATION_SECTION__":
                    story.append(Spacer(1,12))
                    story.append(Paragraph("<b>Ticket conversation</b>",meta))
                    continue
                if not line:continue
                story.append(Paragraph(clean(line),body))
            doc.build(story,onFirstPage=page,onLaterPages=page)
            return out.getvalue()
        try:
            return await asyncio.to_thread(render)
        except Exception:
            LOG.exception("Branded PDF rendering failed; retrying without images")
            assets.clear()
            return await asyncio.to_thread(render)
    def ticket_manage_view(self):
        view=discord.ui.View(timeout=None)
        for action,label,style in (("claim","Claim Ticket",discord.ButtonStyle.primary),("close","Close Ticket",discord.ButtonStyle.danger)):
            button=discord.ui.Button(label=label,style=style,custom_id="dpd:ticket:"+action+":v1")
            async def callback(i,action=action):
                await self.manage_ticket(i,action)
            button.callback=callback
            view.add_item(button)
        return view
    async def manage_ticket(self,i,action):
        await i.response.defer(ephemeral=True,thinking=True)
        try:
            if i.guild_id!=self.guild_id or not isinstance(i.user,discord.Member) or not isinstance(i.channel,discord.TextChannel):
                raise RuntimeError("Use this inside a support ticket.")
            async with self.ticket_lock:
                ch=await i.guild.fetch_channel(i.channel.id)
                match=re.fullmatch(r"dpd-support-owner:([0-9]+); ticket:([0-9]+)(?:; claimed:([0-9]+))?(; closed)?",ch.topic or "")
                if not match:raise RuntimeError("This is not a support ticket channel.")
                owner,ticket,claimed,closed=match.groups()
                support=str(self.settings.get("ticket_config",{}).get("role") or os.getenv("DISCORD_SUPPORT_ROLE_ID","")).strip()
                staff=self.admin(i.user) or any(str(r.id)==support and not r.is_default() and not r.managed for r in i.user.roles)
                if not staff:raise RuntimeError("Only authorized support staff can claim or close tickets.")
                if closed:raise RuntimeError("This ticket is already closed.")
                if action=="claim":
                    if claimed:raise RuntimeError("This ticket has already been claimed.")
                    await ch.edit(topic=ch.topic+"; claimed:"+str(i.user.id))
                    await ch.send(embed=discord.Embed(title="Ticket claimed",description="Assigned to "+i.user.mention,color=0x3498db),allowed_mentions=discord.AllowedMentions.none())
                    await i.followup.send("Ticket claimed.",ephemeral=True)
                else:
                    import io
                    requester=await self.fetch_user(int(owner))
                    recipients={requester.id:requester,i.user.id:i.user}
                    if claimed and int(claimed) not in recipients:
                        recipients[int(claimed)]=await self.fetch_user(int(claimed))
                    claimant=recipients.get(int(claimed)) if claimed else None
                    lines=["DPD Support Ticket #"+ticket,"Claimed by: "+(str(claimant) if claimant else "Unclaimed"),"",""]
                    incident=[]
                    conversation=[]
                    async for message in ch.history(limit=None,oldest_first=True):
                        if message.author.id==self.user.id:
                            for embed in message.embeds:
                                if embed.title=="DPD Support Ticket #"+ticket:
                                    details=embed.description or ""
                                    for attachment in message.attachments:
                                        if attachment.filename=="ticket-"+ticket+".txt":
                                            details=(await attachment.read()).decode("utf-8",errors="replace")
                                            break
                                    incident.append(details.replace("**",""))
                            continue
                        if message.author.bot or message.webhook_id:continue
                        if message.content:
                            conversation.append("["+message.created_at.strftime("%m/%d/%Y %H:%M UTC")+"] "+str(message.author)+": "+message.content)
                        for attachment in message.attachments:
                            conversation.append(str(message.author)+": [Attachment: "+attachment.filename+"]")
                    lines.extend(incident or ["Incident details unavailable."])
                    lines.append("__DPD_CONVERSATION_SECTION__")
                    lines.extend(conversation or ["No conversation messages recorded."])
                    try:
                        transcript=await self.ticket_transcript_pdf(ticket,lines)
                    except Exception:
                        LOG.exception("Ticket PDF generation failed")
                        raise RuntimeError("Unable to generate PDF transcript. Ticket retained; contact an administrator.")
                    if len(transcript)>8*1024*1024:raise RuntimeError("Transcript exceeds archive limit. Ticket retained.")
                    for recipient in recipients.values():
                        try:
                            archive=await recipient.send("Private ticket transcript #"+ticket,file=discord.File(io.BytesIO(transcript),filename="DPD-Ticket-"+ticket+".pdf"),allowed_mentions=discord.AllowedMentions.none())
                            notice=discord.Embed(title="DPD | Support Ticket Closure",description="Ticket #"+ticket+" has been closed by "+str(i.user)+". Your private transcript is available below.",color=0x747f8d)
                            notice.set_thumbnail(url=DPD_DM_BADGE)
                            notice.set_image(url=DPD_DM_BANNER)
                            view=discord.ui.View()
                            view.add_item(discord.ui.Button(label="View Ticket Logs",url=archive.jump_url))
                            await recipient.send(embed=notice,view=view,allowed_mentions=discord.AllowedMentions.none())
                        except discord.HTTPException:
                            raise RuntimeError("Could not deliver private logs to all recipients. Ticket retained; enable DMs and retry.")
                    await i.followup.send("PDF transcripts delivered. Deleting ticket channel now.",ephemeral=True)
                    await ch.delete(reason="Support ticket closed and transcripts delivered by "+str(i.user))
        except (RuntimeError,discord.HTTPException) as exc:
            await i.followup.send(str(exc) if isinstance(exc,RuntimeError) else "Ticket action failed. Check bot permissions.",ephemeral=True)
    def ticket_panel_view(self):
        view=discord.ui.View(timeout=None)
        button=discord.ui.Button(label="Open Support Ticket",style=discord.ButtonStyle.primary,custom_id="dpd:open-support:v1")
        async def open_ticket(i):
            if i.guild_id!=self.guild_id or not isinstance(i.user,discord.Member):
                return await i.response.send_message("Use the support panel in the server.",ephemeral=True)
            expected=str(self.settings.get("ticket_config",{}).get("destination") or "1580594355281076254")
            if str(i.channel_id)!=expected:
                return await i.response.send_message("Use the current support announcement channel.",ephemeral=True)
            bot=self
            class IncidentDetails(discord.ui.Modal,title="Bug Report — Incident Details"):
                incident_date=discord.ui.TextInput(label="Date of Incident",placeholder="MM/DD/YYYY",max_length=30)
                incident_time=discord.ui.TextInput(label="Time & Time Zone",placeholder="Example: 8:30 PM EST",max_length=60)
                feature=discord.ui.TextInput(label="Affected Command or Feature",style=discord.TextStyle.paragraph,max_length=1000)
                severity=discord.ui.TextInput(label="Bug Severity",placeholder="Low / Moderate / High / Critical",max_length=20)
                def __init__(self,identity,owner_id):
                    super().__init__()
                    self.identity=identity
                    self.owner_id=owner_id
                async def on_submit(self,interaction):
                    if interaction.user.id!=self.owner_id:
                        return await interaction.response.send_message("This form belongs to another member.",ephemeral=True)
                    severity=self.severity.value.strip().title()
                    if severity not in ("Low","Moderate","High","Critical"):
                        retry=discord.ui.View(timeout=300)
                        button=discord.ui.Button(label="Correct Incident Details",style=discord.ButtonStyle.primary)
                        async def correct(j):
                            if j.user.id!=self.owner_id:return await j.response.send_message("This form belongs to another member.",ephemeral=True)
                            modal=IncidentDetails(self.identity,self.owner_id)
                            modal.incident_date.default=self.incident_date.value
                            modal.incident_time.default=self.incident_time.value
                            modal.feature.default=self.feature.value
                            modal.severity.default=self.severity.value
                            await j.response.send_modal(modal)
                        button.callback=correct
                        retry.add_item(button)
                        return await interaction.response.send_message("Select Low, Moderate, High or Critical.",view=retry,ephemeral=True)
                    await interaction.response.defer(ephemeral=True,thinking=True)
                    try:
                        report=self.identity+"\n\n**Date of Incident:** "+self.incident_date.value+"\n**Time & Time Zone:** "+self.incident_time.value+"\n**Affected Command or Feature:** "+self.feature.value+"\n**Bug Severity:** "+severity
                        ref,ch,_=await bot.create_support_ticket(interaction.user,"Bug report — "+severity,report,"Bug report")
                        await interaction.followup.send("Thank you for completing the report. Your ticket is ready: "+ch.mention,ephemeral=True)
                    except (RuntimeError,discord.HTTPException) as exc:
                        await interaction.followup.send(str(exc) if isinstance(exc,RuntimeError) else "Unable to open ticket. Contact support staff.",ephemeral=True)
            class SupportRequest(discord.ui.Modal,title="Bug Report — Personnel Details"):
                username=discord.ui.TextInput(label="Discord Username",max_length=100)
                rank=discord.ui.TextInput(label="Departmental Rank",max_length=100)
                callsign=discord.ui.TextInput(label="Assigned Callsign",max_length=50)
                async def on_submit(self,interaction):
                    identity="**Discord Username:** "+self.username.value+"\n**Departmental Rank:** "+self.rank.value+"\n**Assigned Callsign:** "+self.callsign.value
                    owner_id=interaction.user.id
                    view=discord.ui.View(timeout=300)
                    next_button=discord.ui.Button(label="Continue to Incident Details",style=discord.ButtonStyle.primary)
                    async def next_step(j):
                        if j.user.id!=owner_id:return await j.response.send_message("This form belongs to another member.",ephemeral=True)
                        await j.response.send_modal(IncidentDetails(identity,owner_id))
                    next_button.callback=next_step
                    view.add_item(next_button)
                    await interaction.response.send_message("Step 1 of 2 completed. Continue to fill out the incident details so we can better assist you.",view=view,ephemeral=True)
            modal=SupportRequest()
            modal.username.default=str(i.user)
            await i.response.send_modal(modal)
        button.callback=open_ticket
        view.add_item(button)
        return view
    async def publish_ticket_panel(self):
        g=self.guild()
        cid=int(self.settings.get("ticket_config",{}).get("destination") or "1580594355281076254")
        ch=g.get_channel(cid) or await g.fetch_channel(cid)
        if not isinstance(ch,discord.TextChannel) or ch.guild.id!=g.id or not ch.category_id:raise RuntimeError("Support announcement channel must be inside a category.")
        config=self.settings.get("ticket_config",{})
        e=discord.Embed(title=config.get("title") or "Dallas Police Department | Support Center",description=config.get("description") or "Need assistance or want to report a bug? Click **Open Support Ticket** below. Please complete the support request format before submitting. This helps our team better understand and resolve your issue. A private channel will then be created for you and authorized support staff.",color=int(config.get("color","d4af52"),16))
        e.set_footer(text="HTRP | DPD Support Services • Ticket panel")
        async for msg in ch.history(limit=None):
            if msg.author.id==self.user.id and any(x.footer.text=="HTRP | DPD Support Services • Ticket panel" for x in msg.embeds):
                await msg.edit(embed=e,view=self.ticket_panel_view())
                return
        await ch.send(embed=e,view=self.ticket_panel_view(),allowed_mentions=discord.AllowedMentions.none())
    async def create_support_ticket(self,member,subject,details,category="General support",color=0xd4af52):
        g=self.guild()
        if not isinstance(member,discord.Member) or member.guild.id!=g.id or member.bot or member.pending:
            raise RuntimeError("Complete server membership before creating a ticket.")
        subject=subject.strip()
        details=details.strip()
        if not subject:raise RuntimeError("Enter a ticket subject.")
        if len(subject)>120:raise RuntimeError("Ticket subject must be 120 characters or fewer.")
        if not details:raise RuntimeError("Enter the ticket details.")
        if len(details)>50000:raise RuntimeError("Ticket details exceed 50,000 characters. Please split the report into separate tickets.")
        categories=("General support","Technical issue","Personnel assistance","Report an issue","Bug report")
        category_key=str(category or "General support").strip().casefold()
        category=next((c for c in categories if c.casefold()==category_key),None)
        if category is None:raise RuntimeError("Select a valid ticket category: "+", ".join(categories)+".")
        if not g.me:
            raise RuntimeError("The bot is not ready.")
        async with self.ticket_lock:
            now=time.monotonic()
            self.ticket_times={uid:t for uid,t in self.ticket_times.items() if now-t<60}
            if member.id in self.ticket_times:
                raise RuntimeError("Wait one minute before sending another ticket.")
            channels=await self.ticket_channels(g)
            roles=await g.fetch_roles()
            staff_ids={self.admin_id}
            config=self.settings.get("ticket_config",{})
            support_id=str(config.get("role") or os.getenv("DISCORD_SUPPORT_ROLE_ID","")).strip()
            if support_id:
                if not support_id.isdecimal():raise RuntimeError("Invalid support role configuration.")
                staff_ids.add(int(support_id))
            staff_roles=[r for r in roles if r.id in staff_ids and not r.is_default() and not r.managed and not r.name.startswith(PREFIX)]
            if support_id and not any(r.id==int(support_id) for r in staff_roles):
                raise RuntimeError("Configured support role is unavailable.")
            destination_id=str(config.get("destination") or "1580594355281076254")
            channel=next((ch for ch in channels if isinstance(ch,discord.TextChannel) and str(ch.id)==destination_id),None)
            if channel is None:raise RuntimeError("Configured ticket destination is unavailable.")
            if not channel.category_id:raise RuntimeError("Support announcement channel must be inside a category.")
            parent=next((c for c in channels if isinstance(c,discord.CategoryChannel) and c.id==channel.category_id),None)
            if not parent:raise RuntimeError("Support category unavailable.")
            if not parent.permissions_for(g.me).manage_channels:raise RuntimeError("Bot needs Manage Channels in the support category.")
            if any(isinstance(c,discord.TextChannel) and c.topic and c.topic.startswith("dpd-support-owner:"+str(member.id)+";") and not c.topic.endswith("; closed") for c in channels):
                raise RuntimeError("You already have an open support ticket.")
            number=max(time.time_ns()//1_000_000,self.last_ticket_number+1)
            self.last_ticket_number=number
            ticket=str(number)
            access=discord.PermissionOverwrite(view_channel=True,send_messages=True,read_message_history=True,attach_files=True,embed_links=True)
            overwrites={g.default_role:discord.PermissionOverwrite(view_channel=False),member:access,g.me:discord.PermissionOverwrite(view_channel=True,send_messages=True,read_message_history=True,attach_files=True,embed_links=True,manage_channels=True)}
            for role in staff_roles:overwrites[role]=access
            channel=await g.create_text_channel("support-ticket-"+ticket,category=parent,overwrites=overwrites,topic="dpd-support-owner:"+str(member.id)+"; ticket:"+ticket,reason="Support ticket opened")
            e=discord.Embed(title="DPD Support Ticket #"+ticket,description=details[:3500]+("\n\nFull report attached." if len(details)>3500 else ""),color=int(config.get("color",format(color,"06x")),16),timestamp=discord.utils.utcnow())
            e.add_field(name="Subject",value=subject,inline=False)
            e.add_field(name="Category",value=category)
            e.add_field(name="Submitted by",value=str(member)+" ("+str(member.id)+")",inline=False)
            e.set_author(name="Dallas Police Department",icon_url=DPD_DM_BADGE)
            e.add_field(name="Status",value="Open • Awaiting support")
            e.add_field(name="Support staff",value=" ".join(r.mention for r in staff_roles) or "Discord administrators",inline=False)
            e.set_footer(text="HTRP | DPD Support Services")
            if len(details)>3500:
                import io
                msg=await channel.send(embed=e,file=discord.File(io.BytesIO(details.encode("utf-8")),filename="ticket-"+ticket+".txt"),view=self.ticket_manage_view(),allowed_mentions=discord.AllowedMentions.none())
            else:
                msg=await channel.send(embed=e,view=self.ticket_manage_view(),allowed_mentions=discord.AllowedMentions.none())
            self.ticket_times[member.id]=time.monotonic()
            LOG.info("Support ticket %s created channel=%s requester=%s",ticket,channel.id,member.id)
            return ticket,channel,msg
    def install_custom(self,name,spec):
        flow=flow_for(spec)
        requires_target=any(n["type"] in ("ban","kick","timeout","role","unrole") for n in flow["nodes"])
        async def run(i:discord.Interaction,target:discord.Member=None,input_text:str=""):
            if i.guild_id!=self.guild_id or not isinstance(i.user,discord.Member):
                return await i.response.send_message("Use this command in the server.",ephemeral=True)
            if spec["staff"] and not self.admin(i.user):
                return await i.response.send_message("Staff access required.",ephemeral=True)
            if not i.channel or not i.channel.permissions_for(i.user).send_messages:
                return await i.response.send_message("You cannot send messages here.",ephemeral=True)
            if requires_target and (target is None or not self.admin(i.user)):
                return await i.response.send_message("Administrator access and a target member are required.",ephemeral=True)
            nodes={n["id"]:n for n in flow["nodes"]};links={(e["from"],e["port"]):e["to"] for e in flow["edges"]}
            env={"user":i.user.display_name,"user_id":str(i.user.id),"server":i.guild.name,"input":input_text[:1000]}
            def expand(s):return re.sub(r"\{([a-zA-Z][a-zA-Z0-9_]{0,31})\}",lambda m:str(env.get(m.group(1),m.group(0))),s)[:1800]
            await i.response.defer(ephemeral=spec["private"],thinking=True)
            node="start";sent=0;waited=0
            try:
                for _ in range(25):
                    if not node:break
                    n=nodes[node];kind=n["type"];port="next"
                    if kind in ("reply","embed"):
                        msg=expand(n["text"]) or " "
                        if kind=="embed":await i.followup.send(embed=discord.Embed(description=msg,color=int(n["color"],16)),ephemeral=spec["private"],allowed_mentions=discord.AllowedMentions.none())
                        else:await i.followup.send(msg,ephemeral=spec["private"],allowed_mentions=discord.AllowedMentions.none())
                        sent+=1
                    elif kind=="dm":
                        await i.user.send(embed=dpd_dm_brand(discord.Embed(description=expand(n["text"]),color=0x102b4d)),allowed_mentions=discord.AllowedMentions.none())
                    elif kind=="ticket":
                        actor=await self.guild().fetch_member(i.user.id)
                        ref,channel,_=await self.create_support_ticket(actor,"Support request /"+name,expand(n["text"]),color=int(n["color"],16))
                        await i.followup.send("Support ticket #"+ref+" submitted to support staff.",ephemeral=True)
                        sent+=1
                    elif kind=="channel":
                        g=self.guild();c=g.get_channel(int(n["channel"]));actor=await g.fetch_member(i.user.id)
                        if not isinstance(c,discord.TextChannel) or not c.permissions_for(actor).view_channel or not c.permissions_for(actor).send_messages or not c.permissions_for(g.me).view_channel or not c.permissions_for(g.me).send_messages:raise RuntimeError("Destination access denied")
                        await c.send(expand(n["text"]),allowed_mentions=discord.AllowedMentions.none())
                    elif kind in ("ban","kick","timeout","role","unrole"):
                        g=self.guild();target=await g.fetch_member(target.id);actor=await g.fetch_member(i.user.id)
                        if not self.admin(actor):raise RuntimeError("Administrator access required")
                        permission={"ban":"ban_members","kick":"kick_members","timeout":"moderate_members","role":"manage_roles","unrole":"manage_roles"}[kind]
                        from types import SimpleNamespace
                        role=g.get_role(int(n["role"])) if kind in ("role","unrole") else None
                        if kind in ("role","unrole") and not role:raise RuntimeError("Role unavailable")
                        self.moderation_guard(SimpleNamespace(user=actor,guild_id=g.id),permission,target,role)
                        reason=("Workflow by "+str(actor.id)+": "+n.get("reason",""))[:500]
                        if kind=="ban":await target.ban(reason=reason,delete_message_seconds=0)
                        elif kind=="kick":await target.kick(reason=reason)
                        elif kind=="timeout":await target.timeout(timedelta(minutes=n["minutes"]) if n["minutes"] else None,reason=reason)
                        elif kind=="role":await target.add_roles(role,reason=reason)
                        else:await target.remove_roles(role,reason=reason)
                    elif kind=="has_role":
                        actor=await self.guild().fetch_member(i.user.id);port="true" if any(str(r.id)==n["role"] for r in actor.roles) else "false"
                    elif kind=="member_info":
                        await i.followup.send("User: "+i.user.display_name+"\nDiscord ID: "+str(i.user.id)+"\nHighest role: "+i.user.top_role.name,ephemeral=spec["private"],allowed_mentions=discord.AllowedMentions.none());sent+=1
                    elif kind=="website":
                        await i.followup.send(PORTAL,ephemeral=spec["private"]);sent+=1
                    elif kind=="stop":break
                    elif kind=="wait":
                        waited+=n["seconds"]
                        if waited>20:raise RuntimeError("Workflow wait limit reached")
                        await asyncio.sleep(n["seconds"])
                    elif kind=="set":env[n["key"]]=expand(n["value"])[:300]
                    elif kind=="condition":port="true" if str(env.get(n["key"],""))==expand(n["value"]) else "false"
                    node=links.get((node,port))
                if not sent:await i.followup.send("Workflow completed.",ephemeral=True)
            except (discord.HTTPException,RuntimeError,KeyError,ValueError):
                await i.followup.send("Workflow stopped. Contact an administrator.",ephemeral=True)
        self.tree.add_command(app_commands.Command(name=name,description=spec["description"],callback=run),guild=self.ref)
    async def tools_page(self,request):
        s=await self.session(request,False)
        if not s:return response("<h1>Sign in required</h1><p>Use the Discord login at the top.</p>",403)
        m=await self.guild().fetch_member(s[0]);admin=self.admin(m)
        csrf="<input type='hidden' name='csrf' value='"+escape(s[2],quote=True)+"'>"
        tab=request.query.get("tab","tickets")
        if tab=="roles" and admin:return response(await self.binding_panel(csrf,s[0]))
        if tab=="settings" and admin:return web.HTTPFound("/")
        if tab=="ticket-settings":return web.HTTPSeeOther("/tools?tab=tickets#ticket-configuration")
        if tab=="tickets":
            configuration="<p class='notice'>Ticket configuration saved.</p>" if admin and request.query.get("saved")=="1" else ""
            if admin:
                config={"destination":"1580594355281076254",**self.settings.get("ticket_config",{})}
                channels=await self.ticket_channels(m.guild);roles=await m.guild.fetch_roles()
                def options(items,key,default):
                    return "<option value=''>"+default+"</option>"+"".join("<option value='"+str(x.id)+"'"+(" selected" if str(x.id)==config.get(key) else "")+">"+escape(x.name)+"</option>" for x in items)
                configuration+="<details class='card ticket-disclosure' id='ticket-configuration'><summary>Ticket Configuration</summary><p>Ticket Announcement Channel: publish the Open Support Ticket button here. Private tickets are created in the same category.</p><form method='post' action='/tools'>"+csrf+"<label>Ticket announcement channel<select name='destination' required>"+options([x for x in channels if isinstance(x,discord.TextChannel) and x.permissions_for(m).view_channel],"destination","Select an announcement channel")+"</select></label><label>Support staff role<select name='role'>"+options([x for x in roles if not x.is_default() and not x.managed and not x.name.startswith(PREFIX)],"role","Environment default / administrators")+"</select></label><label>Embed color<input name='color' type='color' value='#"+escape(config.get("color","d4af52"),quote=True)+"'></label><label>Announcement title<input name='title' maxlength='256' value='"+escape(config.get("title","Dallas Police Department | Support Center"),quote=True)+"' required></label><label>Announcement description<textarea name='description' maxlength='4096' required>"+escape(config.get("description","Need assistance or want to report a bug? Click Open Support Ticket below."))+"</textarea></label><p>Button label: Open Support Ticket. Tickets use the announcement channel category.</p><button class='primary' name='action' value='ticket-config'>Save Configuration</button> <button name='action' value='ticket-publish'>Publish / Update Announcement</button></form><p class='muted'>Saving does not send a Discord message. Publish / Update explicitly posts or edits the panel. Settings reset on a new container unless persistent storage is attached.</p></details>"
            return response("<h1>Support Tickets</h1><section class='card'><h2>Website Help Desk</h2><p>For website support or to track an existing website ticket, use the departmental help desk.</p><a class='btn primary' href='"+PORTAL+"/api/mdpd-contact'>Open website help desk</a></section><section class='card'><h2>Discord support channel</h2><p>Each request creates a private channel under the support announcement category.</p><details class='ticket-disclosure'><summary>Create Ticket</summary><form method='post' action='/tools'>"+csrf+"<label>Category<select name='category'><option>General support</option><option>Technical issue</option><option>Personnel assistance</option><option>Report an issue</option><option>Bug report</option></select></label><label>Subject<input name='subject' maxlength='120' required></label><label>Details<textarea name='details' maxlength='50000' required></textarea></label><button class='primary' name='action' value='ticket'>Send ticket</button></form></details></section>"+configuration)
        if tab!="commands" or not admin:return response("<h1>Administrator access required</h1>",403)
        editing=request.query.get("edit","")
        spec=self.custom.get(editing,{})
        flow=flow_for(spec) if spec else {"nodes":[{"id":"start","type":"trigger","x":330,"y":60}],"edges":[]}
        data=escape(json.dumps(flow),quote=True)
        catalog=escape(json.dumps({'roles':[{'id':str(r.id),'name':r.name} for r in m.guild.roles if not r.managed and not r.is_default()],'channels':[{'id':str(c.id),'name':c.name} for c in m.guild.text_channels if c.permissions_for(m).view_channel and c.permissions_for(m).send_messages]}),quote=True)
        body="<style>.studio{display:grid;grid-template-columns:220px minmax(400px,1fr) 240px;min-height:650px;border:1px solid var(--line);border-radius:12px;overflow:hidden;background:#0b1a30}.studio aside{padding:14px;background:#132b4a}.studio button{min-height:34px;font-size:13px;padding:7px 10px}.studio label{font-size:12px}.studio input,.studio select{min-height:34px}.studio textarea{min-height:100px}.stage{overflow:auto;position:relative;height:650px;background:#0b1a30}.world{position:relative;width:4200px;height:4200px;background-image:radial-gradient(#45638a 0.65px,transparent .65px);background-size:20px 20px}.wires{position:absolute;inset:0;width:100%;height:100%;pointer-events:none}.node{position:absolute;width:206px;border:1px solid #637da2;border-radius:9px;background:#1c385e;box-shadow:0 8px 20px #0005;z-index:2}.node.selected{outline:2px solid #d4af52}.nodehead{padding:12px;cursor:grab;touch-action:none;font-weight:700}.nodebody{padding:0 12px 10px;font-size:12px;overflow:hidden;max-height:64px}.ports{display:flex;justify-content:space-around;padding:5px;gap:3px}.ports button{min-height:26px;padding:4px 8px;border-radius:14px;font-size:11px}.block{width:100%;text-align:left;justify-content:flex-start;margin:5px 0}.studio .muted{font-size:12px}main:has(.studio){max-width:1600px}.studio input,.studio textarea{width:100%}@media(max-width:850px){.studio{grid-template-columns:160px minmax(300px,1fr)}.inspector{grid-column:1/-1}}@media(max-width:550px){.studio{display:block}.stage{height:460px}.studio aside{padding:10px}.library{display:flex;flex-wrap:wrap;gap:4px}.block{width:auto}}</style>"
        body+="<div class='actions' style='justify-content:space-between;align-items:center'><div><h1>Command Builder</h1><p class='muted'>Visual workflow studio · "+("Editing /"+escape(editing) if spec else "New blank command")+"</p></div><a class='btn' href='/tools?tab=commands'>New command</a></div>"
        body+="<form id='workflow-form' method='post' action='/tools'>"+csrf+"<input type='hidden' name='action' value='workflow'><input type='hidden' name='editing' value='"+escape(editing if spec else "",quote=True)+"'><input type='hidden' name='flow' id='flow' value='"+data+"'><input type='hidden' id='catalog' value='"+catalog+"'><div class='grid'><label>Command name<input name='name' required maxlength='32' placeholder='my-command' value='"+escape(editing if spec else "",quote=True)+"'"+(" readonly" if spec else "")+"></label><label>Description<input name='description' maxlength='100' required value='"+escape(spec.get("description",""),quote=True)+"'></label><label>Access<select name='staff'><option value='yes'>Administrators</option><option value='no'"+(" selected" if spec and not spec.get("staff") else "")+">Everyone</option></select></label><label>Response visibility<select name='private'><option value='yes'>Private</option><option value='no'"+(" selected" if spec and not spec.get("private") else "")+">Public</option></select></label></div>"
        body+="<div class='actions' style='margin-bottom:12px'><button type='button' id='undo'>Undo</button><button type='button' id='redo'>Redo</button><button type='button' id='reset-view'>Reset view</button><button type='button' id='validate'>Check workflow</button><span id='status' role='status' class='muted'>Start by adding an action</span><button class='primary' type='submit'>Save &amp; publish command</button></div>"
        body+="<div class='studio'><aside><h2>Blocks</h2><p class='muted'>Drag a block onto the canvas or tap to add. Connect an output to another block's input.</p><input id='block-search' placeholder='Search blocks' aria-label='Search blocks'><div class='library' id='library'><small>Actions</small><button class='block' type='button' data-type='reply' draggable='true'>Text reply</button><button class='block' type='button' data-type='embed' draggable='true'>Embed reply</button><button class='block' type='button' data-type='wait' draggable='true'>Wait</button><button class='block' type='button' data-type='set' draggable='true'>Set variable</button><small>Conditions</small><button class='block' type='button' data-type='condition' draggable='true'>If / else</button><small>Messaging</small><button class='block' type='button' data-type='dm' draggable='true'>DM invoking user</button><button class='block' type='button' data-type='channel' draggable='true'>Send channel message</button><small>Moderation</small><button class='block' type='button' data-type='ban' draggable='true'>Ban member</button><button class='block' type='button' data-type='kick' draggable='true'>Kick member</button><button class='block' type='button' data-type='timeout' draggable='true'>Timeout / clear</button><button class='block' type='button' data-type='role' draggable='true'>Add role</button><button class='block' type='button' data-type='unrole' draggable='true'>Remove role</button><small>Support</small><button class='block' type='button' data-type='ticket' draggable='true'>Send support ticket</button><button class='block' type='button' data-type='website' draggable='true'>Website link</button><button class='block' type='button' data-type='member_info' draggable='true'>Member information</button><small>Flow</small><button class='block' type='button' data-type='has_role' draggable='true'>Has role?</button><button class='block' type='button' data-type='stop' draggable='true'>Stop workflow</button></div></aside><div class='stage' id='stage'><div class='world' id='world'><svg class='wires' id='wires' xmlns='http://www.w3.org/2000/svg'></svg><div id='nodes'></div></div></div><aside class='inspector'><h2>Properties</h2><div id='properties'><p class='muted'>Select a block to edit it.</p></div><p class='muted'>Variables: {user}, {user_id}, {server}, {input}</p><p class='muted'>Moderation requires a target member and administrator permission. DM sends only to the command invoker.</p></aside></div></form><section class='card' style='margin-top:20px'><h2>Published commands</h2>"
        for name,item in sorted(self.custom.items()):
            body+="<div class='cmd'><div><strong>/"+escape(name)+"</strong><p>"+escape(item["description"])+"</p></div><div class='actions'><a class='btn' href='/tools?tab=commands&amp;edit="+escape(name,quote=True)+"'>Edit flow</a><form method='post' action='/tools'>"+csrf+"<input type='hidden' name='name' value='"+escape(name,quote=True)+"'><button name='action' value='delete'>Delete</button></form></div></div>"
        return response(body+"</section><script src='/builder.js' defer></script>")
    async def builder_script(self,request):
        return web.Response(text=Path(__file__).with_name("builder.js").read_text(),content_type="application/javascript")
    async def tools_action(self,request):
        s=await self.session(request,False)
        if not s:return response("<h1>Sign in required</h1>",403)
        d=await request.post()
        if not hmac.compare_digest(str(d.get("csrf","")).encode(),s[2].encode()):return response("<h1>Invalid session</h1>",403)
        try:
            g=self.guild();m=await g.fetch_member(s[0]);action=d.get("action")
            if action=="signout":
                self.sessions.pop(digest(request.cookies.get("mdpd_control","")),None);self.persist_sessions()
                r=web.HTTPSeeOther("/");r.del_cookie("mdpd_control",path="/");return r
            if action=="ticket":
                subject=str(d.get("subject","")).strip();details=str(d.get("details","")).strip();category=str(d.get("category",""))
                ticket,channel,msg=await self.create_support_ticket(m,subject,details,category)
                return response("<h1>Ticket created</h1><section class='card'><p>Reference #"+ticket+"</p><p>Your request has been submitted. Support staff will review your request.</p><a class='btn' href='/tools?tab=tickets'>Back to Support Tickets</a></section>")
            if not self.admin(m):raise RuntimeError("Administrator access required")
            if action in ("ticket-config","ticket-publish"):
                channels=await self.ticket_channels(g);roles=await g.fetch_roles()
                config={k:str(d.get(k,"")).strip() for k in ("destination","role")}
                config["title"]=str(d.get("title","")).strip()
                config["description"]=str(d.get("description","")).strip()
                if not 1<=len(config["title"])<=256 or not 1<=len(config["description"])<=4096:raise RuntimeError("Enter a valid announcement title and description.")
                config["color"]=str(d.get("color","")).lstrip("#")
                if not re.fullmatch(r"[0-9a-fA-F]{6}",config["color"]):raise RuntimeError("Invalid embed color")
                destination=next((x for x in channels if str(x.id)==config["destination"] and isinstance(x,discord.TextChannel)),None)
                if not destination or not destination.permissions_for(m).view_channel or not all(getattr(destination.permissions_for(g.me),p) for p in ("view_channel","send_messages","embed_links")) or not destination.category_id:
                    raise RuntimeError("Select an announcement channel inside a category with bot send and embed permissions.")
                if config["role"] and not any(str(x.id)==config["role"] and not x.is_default() and not x.managed and not x.name.startswith(PREFIX) for x in roles):raise RuntimeError("Invalid support role")
                new={**self.settings,"ticket_config":config};save_settings(new);self.settings=new
                if action=="ticket-publish":await self.publish_ticket_panel()
                return web.HTTPSeeOther("/tools?tab=tickets&saved=1#ticket-configuration")
            name=str(d.get("name","")).strip().lower()
            if not re.fullmatch(r"[a-z0-9_-]{1,32}",name) or name in {x[0] for x in COMMANDS}:raise RuntimeError("Invalid or reserved command name")
            async with self.custom_lock:
                previous=dict(self.custom)
                if action=="workflow":
                    editing=str(d.get("editing",""))
                    if (name in self.custom and editing!=name) or (name not in self.custom and (editing or len(self.custom)>=50)):raise RuntimeError("Command exists or limit reached")
                    description=str(d.get("description","")).strip()
                    if not 1<=len(description)<=100:raise RuntimeError("Enter a command description")
                    flow=validate_flow(json.loads(str(d.get("flow",""))))
                    spec={"description":description,"flow":flow,"staff":d.get("staff")!="no" or any(n["type"] in ("ban","kick","timeout","role","unrole") for n in flow["nodes"]),"private":d.get("private")!="no"}
                    if name in self.custom:self.tree.remove_command(name,guild=self.ref)
                    self.install_custom(name,spec);self.custom[name]=spec
                elif action=="publish":
                    if name in self.custom or len(self.custom)>=50:raise RuntimeError("Command already exists or limit reached")
                    description=str(d.get("description","")).strip();message=str(d.get("message","")).strip();color=str(d.get("color","")).lstrip("#")
                    if not 1<=len(description)<=100 or not 1<=len(message)<=1800 or not re.fullmatch(r"[0-9a-fA-F]{6}",color):raise RuntimeError("Invalid command fields")
                    spec={"description":description,"message":message,"color":color,"embed":d.get("embed")=="yes","staff":d.get("staff")!="no","private":d.get("private")!="no"}
                    self.install_custom(name,spec);self.custom[name]=spec
                elif action=="delete" and name in self.custom:
                    self.tree.remove_command(name,guild=self.ref);del self.custom[name]
                else:raise RuntimeError("Unknown command action")
                try:
                    await self.tree.sync(guild=self.ref)
                    new={**self.settings,"custom":self.custom};save_settings(new);self.settings=new
                except Exception:
                    self.tree.remove_command(name,guild=self.ref);self.custom=previous
                    if name in previous:self.install_custom(name,previous[name])
                    try:await self.tree.sync(guild=self.ref)
                    except discord.HTTPException:LOG.warning("Custom command rollback sync failed")
                    raise RuntimeError("Command update failed")
            return web.HTTPSeeOther("/tools?tab=commands")
        except (RuntimeError,ValueError,discord.HTTPException) as e:
            return response("<h1>Operation failed</h1><p>"+escape(str(e) if isinstance(e,RuntimeError) else "Check channel access and bot permissions.")+"</p><a href='/tools'>Return</a>",400)
    async def captain_actor(self,i,allow_administrator=False):
        g=self.guild()
        if i.guild_id!=g.id or not isinstance(i.user,discord.Member):raise RuntimeError("Use this command in the MDPD server.")
        try:
            actor=await g.fetch_member(i.user.id)
            if actor.bot or actor.pending:raise RuntimeError("Server membership must be complete.")
            if allow_administrator and actor.guild_permissions.administrator:return actor
            roles=await g.fetch_roles()
            captain=next((r for r in roles if r.id==1577444651990777916 and not r.managed and not r.is_default()),None)
            if captain is None:raise RuntimeError("Captain role is missing.")
            ids={r.id for r in actor.roles}
            permitted=any(r.id in ids and not r.managed and not r.is_default() and r>=captain for r in roles)
        except (discord.HTTPException,RuntimeError,KeyError,TypeError,ValueError):
            raise RuntimeError("Unable to verify your department rank. Try again later.") from None
        if not permitted:raise RuntimeError("Captain+ or Discord Administrator is required." if allow_administrator else "Captain or higher is required to use this command.")
        return actor
    def moderation_guard(self,i,permission,user=None,role=None,captain_actor=None):
        g=self.guild();actor=captain_actor or i.user
        if i.guild_id!=g.id or not isinstance(actor,discord.Member):raise RuntimeError("Use this command in the MDPD server.")
        if captain_actor is None and not getattr(actor.guild_permissions,permission,False):raise RuntimeError("You need "+permission.replace("_"," ")+".")
        if (captain_actor is None or permission!="manage_messages") and not getattr(g.me.guild_permissions,permission,False):raise RuntimeError("The bot is missing "+permission.replace("_"," ")+".")
        if user is not None:
            if user.guild.id!=g.id or user.id in (g.owner_id,actor.id,g.me.id):raise RuntimeError("This member is protected.")
            if actor.id!=g.owner_id and user.top_role>=actor.top_role:raise RuntimeError("Target is at or above your highest role.")
            if user.top_role>=g.me.top_role:raise RuntimeError("Target is at or above the bot's highest role.")
            if permission=="moderate_members" and (user.guild_permissions.administrator or user.bot):raise RuntimeError("Administrators and bots cannot be timed out.")
        if role is not None:
            if role.guild.id!=g.id or role.is_default() or role.managed or role>=g.me.top_role:raise RuntimeError("This role is protected or above the bot.")
            if actor.id!=g.owner_id and role>=actor.top_role:raise RuntimeError("Role is at or above your highest role.")
            if actor.id!=g.owner_id and role.permissions.value & ~actor.guild_permissions.value:raise RuntimeError("You cannot delegate permissions you do not have.")
        return g
    async def moderation_action(self,i,permission,action,user=None,role=None,captain=False):
        await i.response.defer(ephemeral=True,thinking=True)
        try:
            actor=await self.captain_actor(i,allow_administrator=True) if captain else None
            if captain and user is not None:
                user=await self.guild().fetch_member(user.id)
            if captain and role is not None:
                role=next((r for r in await self.guild().fetch_roles() if r.id==role.id),None)
                if role is None:raise RuntimeError("Role no longer exists.")
            self.moderation_guard(i,permission,user,role,captain_actor=actor)
            result=await action()
            LOG.info("Moderation command %s actor=%s target=%s role=%s",i.command.name,i.user.id,getattr(user,"id",None),getattr(role,"id",None))
            await i.followup.send(result,ephemeral=True)
        except (discord.HTTPException,RuntimeError,ValueError) as e:
            await i.followup.send(str(e) if isinstance(e,RuntimeError) else "Discord rejected the action. Check permissions and hierarchy.",ephemeral=True)
    def install_commands(self):
        async def admin_action(i,fn):
            if not self.admin(i.user):await i.response.send_message("Admin access required.",ephemeral=True);return
            await i.response.defer(ephemeral=True,thinking=True)
            try:msg=await fn()
            except Exception as e:msg=str(e) if isinstance(e,RuntimeError) else "Operation failed: "+type(e).__name__;LOG.warning("Command failed: %s",msg)
            await i.followup.send(msg,ephemeral=True)
        async def setup_cmd(i:discord.Interaction):await admin_action(i,self.setup)
        self.tree.command(name="setup",description="Create missing department roles and channels",guild=self.ref)(setup_cmd)
        async def setup_alias(i:discord.Interaction):await admin_action(i,self.setup)
        self.tree.command(name="mdpd-setup",description="Set up department roles and channels",guild=self.ref)(setup_alias)
        @self.tree.command(name="mdpd-status",description="Test the website bridge",guild=self.ref)
        async def status(i:discord.Interaction):
            async def check():return f"Website API connected. {len(await self.snapshot())} linked personnel."
            await admin_action(i,check)
        @self.tree.command(name="mdpd-sync",description="Synchronize portal ranks",guild=self.ref)
        async def sync(i:discord.Interaction):await admin_action(i,self.sync)
        @self.tree.command(name="dashboard",description="Get a private dashboard login code",guild=self.ref)
        async def dashboard(i:discord.Interaction):
            if not self.admin(i.user):await i.response.send_message("Admin access required.",ephemeral=True);return
            self.clean()
            self.codes={k:v for k,v in self.codes.items() if v[0]!=i.user.id}
            code=secrets.token_urlsafe(24);self.codes[digest(code)]=(i.user.id,time.monotonic()+300)
            await i.response.send_message("Control center: "+(self.dashboard_url() or "Open the Railway bot domain")+"\nPrivate login code: "+code+"\nExpires in 5 minutes. Never share this code.",ephemeral=True)
        @self.tree.command(name="mdpd-link",description="Link your Discord and personnel accounts",guild=self.ref)
        async def link(i:discord.Interaction):
            await i.response.defer(ephemeral=True,thinking=True)
            try:
                d=await self.api("code",{"discord_id":str(i.user.id)});code=d["code"]
                if not isinstance(code,str) or not re.fullmatch(r"[A-Za-z0-9_-]{24}",code):raise RuntimeError("Invalid code response")
                msg="Sign in at "+PORTAL+"/discord-link and enter this private code: "+code+". Expires in 10 minutes."
            except Exception as e:msg=str(e) if isinstance(e,RuntimeError) else "Unable to generate code"
            await i.followup.send(msg,ephemeral=True)
        @self.tree.command(name="mdpd-rank",description="View your linked personnel rank",guild=self.ref)
        async def rank(i:discord.Interaction):
            await i.response.defer(ephemeral=True,thinking=True)
            try:msg=(await self.snapshot()).get(i.user.id,"No linked personnel account")
            except RuntimeError as e:msg=str(e)
            await i.followup.send(msg,ephemeral=True)
        @self.tree.command(name="website",description="Open the personnel portal",guild=self.ref)
        async def website(i:discord.Interaction):await i.response.send_message(PORTAL,ephemeral=True)
        @self.tree.command(name="mdpd-portal",description="Open the personnel portal",guild=self.ref)
        async def portal(i:discord.Interaction):await i.response.send_message(PORTAL,ephemeral=True)
        async def discipline_command(i,user,reason,action,record_id=None):
            await i.response.defer(ephemeral=True,thinking=True)
            try:
                if i.guild_id!=self.guild_id or user.bot:
                    raise RuntimeError("Select a personnel member in the department server.")
                reason=reason.strip()
                if not 1<=len(reason)<=500:raise RuntimeError("Enter a reason between 1 and 500 characters.")
                payload={"guild_id":str(i.guild_id),"actor":str(i.user.id),"member":str(user.id),"interaction":str(i.id),"action":action,"reason":reason}
                if record_id is not None:payload["record_id"]=record_id
                result=await self.api("discipline",payload)
                sid=result["record_id"];count=result["active_strikes"]
                issued=action=="strike"
                title="Disciplinary strike issued" if issued else "Disciplinary strike removed"
                if result.get("self_test"):title="Official self-test strike issued" if issued else "Official self-test strike removed"
                if not result.get("duplicate"):
                    embed=discord.Embed(title=title,description="Dallas Police Department · Heart of Texas Roleplay\nOffice of Command Staff",color=0xa62632 if issued else 0x236b50)
                    embed.add_field(name="Record",value=f"DISC-{sid}",inline=True)
                    embed.add_field(name="Active strikes",value=str(count),inline=True)
                    embed.add_field(name="Reason",value=reason,inline=False)
                    if result.get("self_test"):embed.add_field(name="Test record",value="Official integration test. This is an active test strike until cleared with /remove-strike.",inline=False) if issued else embed.add_field(name="Test record",value="Official integration test cleared.",inline=False)
                    embed.add_field(name="Command member",value=i.user.display_name,inline=False)
                    embed.add_field(name="Personnel portal",value=PORTAL,inline=False)
                    embed.set_footer(text="Roleplay personnel record • "+("Active strikes block promotions." if count else "No active strike restriction; other requirements apply."))
                    try:
                        await user.send(embed=dpd_dm_brand(embed),allowed_mentions=discord.AllowedMentions.none())
                        dm="Member notified by DM."
                    except discord.HTTPException:
                        dm="Website updated, but Discord could not deliver the DM."
                else:dm="This command was already recorded; no duplicate action or DM was sent."
                await i.followup.send(f"{title}: DISC-{sid}. Website updated. Active strikes: {count}. {dm}",ephemeral=True)
            except (RuntimeError,discord.HTTPException,KeyError,TypeError,ValueError) as e:
                await i.followup.send(str(e) if isinstance(e,RuntimeError) else "The discipline command could not be confirmed. Check the website before retrying.",ephemeral=True)
        @self.tree.command(name="strike",description="Issue a personnel strike and notify the member privately",guild=self.ref)
        @app_commands.describe(user="Linked department member",reason="Reason for the disciplinary strike")
        async def strike(i:discord.Interaction,user:discord.Member,reason:str):
            await discipline_command(i,user,reason,"strike")
        @self.tree.command(name="remove-strike",description="Remove an active personnel strike and notify the member",guild=self.ref)
        @app_commands.describe(user="Linked department member",reason="Reason for clearing the strike",record_id="DISC number if the member has multiple active strikes")
        async def remove_strike(i:discord.Interaction,user:discord.Member,reason:str,record_id:app_commands.Range[int,1,2147483647]=None):
            await discipline_command(i,user,reason,"remove",record_id)
        @self.tree.command(name="announcement",description="Publish a Command Staff announcement to the personnel website",guild=self.ref)
        @app_commands.describe(title="Announcement title (up to 100 characters)",message="Announcement body (up to 1500 characters)")
        async def announcement(i:discord.Interaction,title:str,message:str):
            try:
                await i.response.defer(ephemeral=True,thinking=True)
            except discord.NotFound:
                return
            try:
                if i.guild_id!=self.guild_id:raise RuntimeError("Use this command in the department server.")
                title,message=title.strip(),message.strip()
                if not 1<=len(title)<=100 or not 1<=len(message)<=1500:raise RuntimeError("Enter a title (1–100 characters) and message (1–1500 characters).")
                result=await self.api("announcement",{"guild_id":str(i.guild_id),"actor":str(i.user.id),"interaction":str(i.id),"title":title,"message":message})
                aid=result["announcement_id"]
                status="Already published; no duplicate created." if result.get("duplicate") else "Published to the website successfully."
                notice=discord.Embed(title="Website announcement",description=status,color=0x102b4d)
                notice.add_field(name="Title",value=title,inline=False)
                notice.add_field(name="Announcement ID",value=str(aid),inline=True)
                notice.add_field(name="Location",value="[Personnel portal]("+PORTAL+") → Announcements",inline=False)
                notice.set_footer(text="Dallas Police Department · Heart of Texas Roleplay")
                await i.followup.send(embed=dpd_dm_brand(notice),ephemeral=True,allowed_mentions=discord.AllowedMentions.none())
            except (RuntimeError,discord.HTTPException,KeyError,TypeError,ValueError) as e:
                await i.followup.send(str(e) if isinstance(e,RuntimeError) else "Publishing could not be confirmed. Check the website before retrying.",ephemeral=True,allowed_mentions=discord.AllowedMentions.none())
        @self.tree.command(name="purge",description="Remove up to 100 recent messages in this channel, skipping pinned messages",guild=self.ref)
        @app_commands.default_permissions(manage_messages=True)
        @app_commands.describe(amount="Number of recent messages to check (1–100)")
        async def purge(i:discord.Interaction,amount:app_commands.Range[int,1,100]):
            await i.response.defer(ephemeral=True,thinking=True)
            try:
                g=self.guild();c=i.channel
                if i.guild_id!=g.id or not isinstance(i.user,discord.Member) or not isinstance(c,discord.TextChannel):
                    raise RuntimeError("Use this command in a server text channel.")
                actor=await g.fetch_member(i.user.id)
                for member,label in ((actor,"You"),(g.me,"The bot")):
                    perms=c.permissions_for(member)
                    if not (perms.view_channel and perms.manage_messages and perms.read_message_history):
                        raise RuntimeError(label+" need View Channel, Manage Messages and Read Message History.")
                removed=await c.purge(limit=amount,check=lambda message:not message.pinned,reason="MDPD purge by "+str(actor.id))
                LOG.info("Purge actor=%s channel=%s count=%s",actor.id,c.id,len(removed))
                await i.followup.send("Deleted "+str(len(removed))+" message(s). Pinned messages were skipped.",ephemeral=True)
            except (RuntimeError,discord.HTTPException) as exc:
                await i.followup.send(str(exc) if isinstance(exc,RuntimeError) else "Discord rejected or interrupted the purge; check permissions and channel history.",ephemeral=True)
        @self.tree.command(name="ticket",description="Open a numbered private support channel",guild=self.ref)
        @app_commands.choices(category=[app_commands.Choice(name=c,value=c) for c in ("General support","Technical issue","Personnel assistance","Report an issue","Bug report")])
        async def ticket_cmd(i:discord.Interaction,subject:str,details:str,category:str="General support"):
            await i.response.defer(ephemeral=True,thinking=True)
            try:
                g=self.guild()
                if i.guild_id!=g.id or not isinstance(i.user,discord.Member):raise RuntimeError("Use this command in the MDPD server.")
                actor=await g.fetch_member(i.user.id)
                ref,channel,_=await self.create_support_ticket(actor,subject.strip(),details.strip(),category)
                await i.followup.send("Ticket #"+ref+" submitted to support staff.",ephemeral=True)
            except (RuntimeError,discord.HTTPException) as exc:
                await i.followup.send(str(exc) if isinstance(exc,RuntimeError) else "Could not create the ticket. Check bot permissions or contact an administrator.",ephemeral=True)
        @self.tree.command(name="claim",description="Claim the current support ticket",guild=self.ref)
        async def claim_ticket(i:discord.Interaction):
            await self.manage_ticket(i,"claim")
        @self.tree.command(name="close",description="Close the current support ticket",guild=self.ref)
        async def close_ticket(i:discord.Interaction):
            await self.manage_ticket(i,"close")
        @self.tree.command(name="ban",description="Ban a server member",guild=self.ref)
        @app_commands.default_permissions(ban_members=True)
        async def ban(i:discord.Interaction,user:discord.Member,reason:str="No reason provided"):
            async def run():
                await user.ban(reason=("By "+str(i.user.id)+": "+reason)[:500],delete_message_seconds=0)
                return "Member banned: "+str(user.id)
            await self.moderation_action(i,"ban_members",run,user)
        @self.tree.command(name="kick",description="Kick a server member",guild=self.ref)
        @app_commands.default_permissions(kick_members=True)
        async def kick(i:discord.Interaction,user:discord.Member,reason:str="No reason provided"):
            async def run():
                await user.kick(reason=("By "+str(i.user.id)+": "+reason)[:500])
                return "Member kicked: "+str(user.id)
            await self.moderation_action(i,"kick_members",run,user)
        @self.tree.command(name="timeout",description="Timeout a member; 0 minutes clears timeout",guild=self.ref)
        @app_commands.default_permissions(moderate_members=True)
        async def timeout(i:discord.Interaction,user:discord.Member,minutes:app_commands.Range[int,0,40320],reason:str="No reason provided"):
            async def run():
                await user.timeout(timedelta(minutes=minutes) if minutes else None,reason=("By "+str(i.user.id)+": "+reason)[:500])
                return "Timeout applied for "+str(minutes)+" minutes." if minutes else "Timeout removed."
            await self.moderation_action(i,"moderate_members",run,user)
        @self.tree.command(name="role",description="Assign an existing server role",guild=self.ref)
        async def role_cmd(i:discord.Interaction,user:discord.Member,role:discord.Role):
            async def run():
                await user.add_roles(role,reason="Role assigned by "+str(i.user.id))
                return "Role assigned: "+role.name
            await self.moderation_action(i,"manage_roles",run,user,role,captain=True)
        @self.tree.command(name="unrole",description="Remove an existing server role",guild=self.ref)
        async def unrole(i:discord.Interaction,user:discord.Member,role:discord.Role):
            async def run():
                await user.remove_roles(role,reason="Role removed by "+str(i.user.id))
                return "Role removed: "+role.name
            await self.moderation_action(i,"manage_roles",run,user,role,captain=True)
        @self.tree.command(name="say",description="Send a plain message or colored embed",guild=self.ref)
        @app_commands.choices(color=[app_commands.Choice(name=n,value=v) for n,v in [("DPD navy","102b4d"),("Gold","d4af52"),("Blue","3498db"),("Red","e74c3c"),("Orange","e67e22"),("Purple","9b59b6"),("Black","202225"),("White","ffffff")]])
        async def say(i:discord.Interaction,message:str,embed:bool=False,color:str="23573d"):
            async def run():
                if not i.channel or not isinstance(i.user,discord.Member):raise RuntimeError("Use a server text channel.")
                perms=i.channel.permissions_for(i.user);bot_perms=i.channel.permissions_for(i.guild.me)
                if not perms.view_channel or not bot_perms.view_channel:raise RuntimeError("Channel access required.")
                if isinstance(i.channel,discord.Thread):
                    if not perms.send_messages_in_threads or not bot_perms.send_messages_in_threads:raise RuntimeError("Thread send permission required.")
                elif not perms.send_messages or not bot_perms.send_messages:raise RuntimeError("Send Messages permission required.")
                if embed and (not perms.embed_links or not bot_perms.embed_links):raise RuntimeError("Embed Links permission required.")
                if not message.strip() or len(message)>(4096 if embed else 2000):raise RuntimeError("Message is empty or too long.")
                if not re.fullmatch(r"[0-9a-fA-F]{6}",color):raise RuntimeError("Invalid color.")
                if embed:
                    announcement=discord.Embed(description=message,color=int(color,16))
                    announcement.set_author(name="Dallas Police Department",icon_url=DPD_DM_BADGE)
                    await i.channel.send(embed=announcement,allowed_mentions=discord.AllowedMentions.none())
                else:await i.channel.send(message,allowed_mentions=discord.AllowedMentions.none())
                return "Message sent."
            await self.moderation_action(i,"manage_messages",run,captain=True)
        @self.tree.command(name="dm",description="Send a branded direct message to a server member",guild=self.ref)
        @app_commands.choices(color=[app_commands.Choice(name=n,value=v) for n,v in [("DPD navy","102b4d"),("Gold","d4af52"),("Blue","3498db"),("Red","e74c3c"),("Orange","e67e22"),("Purple","9b59b6"),("Black","202225"),("White","ffffff")]])
        @app_commands.choices(author=[app_commands.Choice(name=label,value=key) for key,label in {"self":"Post as yourself","command":"Office of Command Staff","chief":"Office of the Chief of Police","ia":"Internal Affairs Division","hr":"Human Resources Division","training":"Training & Academy Division","fto":"Field Training Division","patrol":"Patrol Division","support":"Technical Support","admin":"Department Administration"}.items()])
        async def dm(i:discord.Interaction,user:discord.Member,message:str,embed:bool=False,color:str="102b4d",author:str="self"):
            authors={"self":"Post as yourself","command":"Office of Command Staff","chief":"Office of the Chief of Police","ia":"Internal Affairs Division","hr":"Human Resources Division","training":"Training & Academy Division","fto":"Field Training Division","patrol":"Patrol Division","support":"Technical Support","admin":"Department Administration"}
            if author not in authors:return await i.response.send_message("Invalid author selection.",ephemeral=True)
            await i.response.defer(ephemeral=True,thinking=True)
            try:
                await self.captain_actor(i,allow_administrator=True)
                g=self.guild()
                if user.guild.id!=g.id or user.bot:raise RuntimeError("Select a human member of this server.")
                if not message.strip() or len(message)>(3900 if embed else 1800):raise RuntimeError("Message is empty or too long.")
                if not re.fullmatch(r"[0-9a-fA-F]{6}",color):raise RuntimeError("Invalid color.")
            except RuntimeError as exc:
                return await i.followup.send(str(exc),ephemeral=True)
            if not hasattr(self,"dm_times"):self.dm_times={}
            now=time.monotonic()
            self.dm_times={k:v for k,v in self.dm_times.items() if now-v<60}
            if any(k in self.dm_times for k in (("sender",i.user.id),("recipient",user.id))):
                return await i.followup.send("Please wait one minute before sending another direct message to or from this account.",ephemeral=True)
            self.dm_times[("sender",i.user.id)]=now;self.dm_times[("recipient",user.id)]=now
            try:
                brand=discord.Embed(color=int(color,16) if embed else 0x102b4d)
                author_label=i.user.display_name if author=="self" else authors[author]
                dpd_dm_brand(brand,author_label)
                brand.set_footer(text="Dallas Police Department · Heart of Texas Roleplay")
                if embed:
                    brand.description=message
                    await user.send(embed=brand,allowed_mentions=discord.AllowedMentions.none())
                else:
                    # Discord cannot insert a custom logo inside plain text. Send a separate branded header first.
                    await user.send(embed=brand,allowed_mentions=discord.AllowedMentions.none())
                    await user.send(message,allowed_mentions=discord.AllowedMentions.none())
                LOG.info("Direct message delivered actor=%s recipient=%s author=%s",i.user.id,user.id,author)
                await i.followup.send("Direct message delivered to "+user.display_name+".",ephemeral=True)
            except discord.Forbidden:
                await i.followup.send("Discord blocked delivery. The recipient may have direct messages disabled.",ephemeral=True)
            except discord.HTTPException:
                await i.followup.send("Discord could not complete delivery. In plain-text mode the header may have been delivered separately.",ephemeral=True)
        @self.tree.command(name="access-level",description="Check your MDPD website access level",guild=self.ref)
        async def access_level(i:discord.Interaction,website:bool=True):
            await i.response.defer(ephemeral=True,thinking=True)
            try:
                g=self.guild();m=await g.fetch_member(i.user.id)
                data=await self.binding_data()
                ids={str(r.id) for r in m.roles}
                ranks=[x["rank"] for x in data["roles"] if x.get("id") in ids and x.get("rank") in RANKS]
                if not ranks:msg="No approved website rank verified. Contact command."
                else:
                    order=list(RANKS);rank=max(ranks,key=lambda r:(RANKS[r],order.index(r)))
                    linked=(await self.snapshot()).get(m.id)
                    if linked:
                        effective=min((rank,linked),key=lambda r:(RANKS[r],order.index(r)))
                        msg="Verified Discord rank: "+rank+"\nLinked personnel rank: "+linked+"\nEffective website rank: "+effective+"\nWebsite permission level: "+str(RANKS[effective])
                    else:msg="Verified Discord rank: "+rank+"\nEligible website permission level: "+str(RANKS[rank])+"\nNo eligible linked account found. Contact command or sign in with Discord."
                if website:msg+="\n"+PORTAL+"/api/discord/start"
            except (RuntimeError,discord.HTTPException,KeyError,TypeError):msg="Could not verify website access. Try again or contact command."
            await i.followup.send(msg,ephemeral=True)
        @self.tree.command(name="help",description="View bot commands",guild=self.ref)
        async def help_cmd(i:discord.Interaction):await i.response.send_message("\n".join("/"+n+" — "+d for n,a,d in COMMANDS),ephemeral=True)

if __name__=="__main__":
    import sys
    if "--self-test" in sys.argv:
        selftest()
        os.environ.setdefault("DISCORD_GUILD_ID","123456789012345678")
        instance=Control()
        assert instance.http is not None and instance.portal_http is None
        assert Control.login is commands.Bot.login
        assert len(instance.tree.get_commands(guild=instance.ref))==len(COMMANDS)
        print("Bot self-test passed")
    else:
        async def main():
            bot=Control()
            await bot.start_web()
            try:
                if not os.getenv("DISCORD_BOT_TOKEN") or not bot.guild_id:
                    LOG.info("Setup required: add Discord bot token and guild ID in hosting environment")
                    await asyncio.Event().wait()
                else:
                    await bot.start(os.environ["DISCORD_BOT_TOKEN"])
            except Exception as exc:
                LOG.error("Discord startup failed: %s",type(exc).__name__)
                bot.last="Discord startup failed: "+type(exc).__name__
                # Keep the dashboard reachable for diagnosis; never pretend Discord is online.
                await asyncio.Event().wait()
            finally:
                if bot.runner:await bot.runner.cleanup()
                await bot.close()
        asyncio.run(main())
