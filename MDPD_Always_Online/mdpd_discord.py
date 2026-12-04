"""MDPD ACRP: portal-authoritative Discord role sync (Python 3.10+).
Import handle() in the website; run this file as a separate Discord bot.
The website side uses only the standard library.
"""
import os
import re
import time
import hmac
import hashlib
import secrets
import sqlite3
import logging
from html import escape
from urllib.parse import parse_qs

RANKS = {
    'Cadet': 0, 'Probie': 1, 'Officer': 2, 'Senior Police Officer': 2,
    'Police Corporal': 2, 'Sergeant': 3, 'LT': 4, 'Captain': 5,
    'Police Commander': 6, 'Deputy Chief': 6,
    'Assistant Chief of Police': 7, 'Chief': 7,
}
ROLE_NAMES = {rank: 'MDPD | ' + rank for rank in RANKS}
PORTAL = 'https://mdpd-production.up.railway.app'
LINK_PATH = '/discord-link'
API_PATH = '/api/discord-sync/'
# Each tuple: channel name, minimum level to read, minimum level to write.
CHANNELS = {
    'MDPD | Information': [('portal-access', 0, 5), ('announcements', 0, 5), ('department-sop', 0, 5), ('personnel-chat', 0, 0)],
    'MDPD | Academy': [('academy-information', 0, 5), ('training-requests', 0, 0), ('academy-chat', 0, 0)],
    'MDPD | Patrol': [('patrol-chat', 2, 2), ('report-writing', 2, 2), ('radio-information', 2, 5)],
    'MDPD | Supervisors': [('supervisor-chat', 3, 3), ('lieutenant-office', 4, 4)],
    'MDPD | Command': [('command-chat', 5, 5), ('personnel-administration', 5, 5), ('executive-command', 6, 6), ('chief-office', 7, 7)],
}


def secret():
    value = os.environ.get('MDPD_DISCORD_SYNC_SECRET', '')
    if len(value) < 32:
        raise RuntimeError('Set MDPD_DISCORD_SYNC_SECRET to a random secret of at least 32 characters.')
    return value


def code_hash(code):
    return hashlib.sha256(code.encode('ascii')).hexdigest()


def tables(c):
    c.execute('''CREATE TABLE IF NOT EXISTS discord_sync_links (
        user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
        discord_id TEXT NOT NULL UNIQUE, linked_at INTEGER NOT NULL)''')
    c.execute('''CREATE TABLE IF NOT EXISTS discord_sync_codes (
        discord_id TEXT PRIMARY KEY, code_hash TEXT UNIQUE NOT NULL,
        expires INTEGER NOT NULL)''')


def html_reply(handler, message, csrf=None, linked=False, status=200):
    form = ''
    if csrf is not None:
        if linked:
            form = f'<form method="post"><input type="hidden" name="csrf" value="{escape(csrf, quote=True)}"><button name="action" value="unlink">Unlink Discord</button></form>'
        else:
            form = f'<form method="post"><input type="hidden" name="csrf" value="{escape(csrf, quote=True)}"><label>One-time Discord code<input name="code" required maxlength="64" autocomplete="off"></label><button name="action" value="link">Link account</button></form>'
    body = f'''<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>MDPD Discord Link</title><style>body{{background:#101826;color:#edf3fa;font:16px system-ui;margin:0;padding:32px}}main{{max-width:480px;margin:8vh auto;background:#19273b;border:1px solid #40516a;border-radius:18px;padding:28px}}h1{{font-size:24px}}a{{color:#9dd4ff}}input,button{{display:block;box-sizing:border-box;width:100%;padding:12px;margin:12px 0;border-radius:8px;border:1px solid #66788e;font:inherit}}button{{background:#a8d3ff;color:#102039;font-weight:700;cursor:pointer}}small{{color:#c4d2e2}}</style><main><small>ATLANTIC COAST ROLEPLAY · MDPD</small><h1>Discord account link</h1><p>{escape(message)}</p>{form}<p><a href="/">Return to personnel portal</a></p><small>Never enter your Discord or portal password here.</small></main></html>'''.encode()
    handler.send_response(status)
    handler.send_header('Content-Type', 'text/html; charset=utf-8')
    handler.send_header('Content-Length', str(len(body)))
    handler.send_header('Cache-Control', 'no-store')
    handler.send_header('X-Content-Type-Options', 'nosniff')
    handler.send_header('Referrer-Policy', 'no-referrer')
    handler.send_header('Content-Security-Policy', "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
    handler.end_headers()
    handler.wfile.write(body)


def read_body(handler, limit=4096):
    n = int(handler.headers.get('Content-Length', '0'))
    if not 0 < n <= limit:
        raise ValueError('Invalid body size')
    return handler.rfile.read(n).decode('utf-8')


def handle(handler, method, path, db, role_levels):
    """Website hook. Returns False for every existing non-Discord route."""
    if path != LINK_PATH and not path.startswith(API_PATH):
        return False
    try:
        key = secret()
        if path.startswith(API_PATH):
            import json
            if not hmac.compare_digest(handler.headers.get('Authorization', '').encode(), ('Bearer ' + key).encode()):
                handler.reply({'error': 'Unauthorized'}, 401)
                return True
            if path == API_PATH + 'roster' and method == 'GET':
                with db() as c:
                    tables(c)
                    rows = c.execute('''SELECT l.discord_id,u.rank,u.level FROM discord_sync_links l
                        JOIN users u ON u.id=l.user_id WHERE u.active=1 AND u.deleted=0''').fetchall()
                    # No names, passwords, reports, strikes or other personnel data leave the portal.
                    members = [{'discord_id': r['discord_id'], 'rank': r['rank'], 'level': r['level']}
                               for r in rows if role_levels.get(r['rank']) == r['level']]
                handler.reply({'version': 1, 'role_levels': role_levels, 'members': members})
                return True
            if path == API_PATH + 'code' and method == 'POST':
                if handler.headers.get('Content-Type', '').split(';')[0] != 'application/json':
                    raise ValueError('JSON required')
                data = json.loads(read_body(handler))
                discord_id = str(data.get('discord_id', ''))
                if not re.fullmatch(r'[0-9]{15,22}', discord_id):
                    raise ValueError('Invalid Discord ID')
                code = secrets.token_urlsafe(18)
                now = int(time.time())
                with db() as c:
                    tables(c)
                    c.execute('DELETE FROM discord_sync_codes WHERE expires<=?', (now,))
                    c.execute('INSERT OR REPLACE INTO discord_sync_codes VALUES(?,?,?)', (discord_id, code_hash(code), now + 600))
                handler.reply({'code': code, 'expires_in': 600})
                return True
            handler.reply({'error': 'Not found'}, 404)
            return True
        if method not in ('GET', 'POST'):
            html_reply(handler, 'Method not allowed.', status=405)
            return True
        with db() as c:
            tables(c)
            if method == 'POST':
                c.execute('BEGIN IMMEDIATE')
            user, session = handler.session(c)
            if not user or not session or user['deleted'] or not user['active']:
                html_reply(handler, 'Sign in to the personnel portal first, then reopen this page.', status=401)
                return True
            if user['must_change'] or user['must_complete_profile']:
                html_reply(handler, 'Complete your required password change and profile setup first.', status=403)
                return True
            linked = c.execute('SELECT discord_id FROM discord_sync_links WHERE user_id=?', (user['id'],)).fetchone()
            csrf = session['csrf']
            if method == 'GET':
                html_reply(handler, 'Your Discord account is linked.' if linked else 'Run /mdpd-link in the MDPD Discord server and enter the private code below.', csrf, bool(linked))
                return True
            if handler.headers.get('Content-Type', '').split(';')[0] != 'application/x-www-form-urlencoded':
                raise ValueError('Invalid form')
            form = parse_qs(read_body(handler), max_num_fields=8)
            field = lambda name: form.get(name, [''])[0]
            if not hmac.compare_digest(field('csrf').encode(), csrf.encode()):
                html_reply(handler, 'Session verification failed. Reload the page and try again.', status=403)
                return True
            if field('action') == 'unlink':
                c.execute('DELETE FROM discord_sync_links WHERE user_id=?', (user['id'],))
                c.execute('INSERT INTO audit(actor,action,detail,created) VALUES(?,?,?,datetime(\'now\'))', (user['username'], 'Discord unlinked', 'Personnel account'))
                c.commit()
                html_reply(handler, 'Discord unlinked. Department roles will be removed at the next successful sync.', csrf)
                return True
            if field('action') != 'link' or linked:
                html_reply(handler, 'Unlink the existing Discord account before linking another.', csrf, bool(linked), 409)
                return True
            code = field('code').strip()
            if not re.fullmatch(r'[A-Za-z0-9_-]{24}', code):
                html_reply(handler, 'Invalid or expired code. Run /mdpd-link again.', csrf, status=400)
                return True
            pending = c.execute('SELECT discord_id FROM discord_sync_codes WHERE code_hash=? AND expires>?', (code_hash(code), int(time.time()))).fetchone()
            if not pending:
                html_reply(handler, 'Invalid or expired code. Run /mdpd-link again.', csrf, status=400)
                return True
            if c.execute('SELECT 1 FROM discord_sync_links WHERE discord_id=?', (pending['discord_id'],)).fetchone():
                html_reply(handler, 'This Discord account is already linked to another portal account.', csrf, status=409)
                return True
            c.execute('INSERT INTO discord_sync_links VALUES(?,?,?)', (user['id'], pending['discord_id'], int(time.time())))
            c.execute('DELETE FROM discord_sync_codes WHERE discord_id=?', (pending['discord_id'],))
            c.execute('INSERT INTO audit(actor,action,detail,created) VALUES(?,?,?,datetime(\'now\'))', (user['username'], 'Discord linked', 'Personnel account'))
            c.commit()
            html_reply(handler, 'Discord linked. Your approved MDPD role will appear at the next successful sync.', csrf, True)
            return True
    except (ValueError, TypeError, AttributeError, sqlite3.IntegrityError):
        if path == LINK_PATH:
            html_reply(handler, 'Invalid request or conflicting account link.', status=400)
        else:
            handler.reply({'error': 'Invalid request'}, 400)
    except Exception:
        logging.exception('MDPD Discord bridge failed')
        if path == LINK_PATH:
            html_reply(handler, 'Discord integration is temporarily unavailable.', status=503)
        else:
            handler.reply({'error': 'Integration unavailable'}, 503)
    return True


def run_bot():
    import asyncio
    import aiohttp
    import discord
    from discord.ext import commands, tasks
    from discord import app_commands

    token = os.environ['DISCORD_BOT_TOKEN']
    guild_id = int(os.environ['DISCORD_GUILD_ID'])
    admin_role_id = int(os.environ.get('DISCORD_ADMIN_ROLE_ID') or '0')

    def is_admin(interaction):
        member = interaction.user
        return (member.id == interaction.guild.owner_id or member.guild_permissions.administrator or any(r.id == admin_role_id and not r.is_default() and r.name not in ROLE_NAMES.values() for r in member.roles))
    guild_ref = discord.Object(id=guild_id)
    intents = discord.Intents.default()
    intents.members = True
    lock = asyncio.Lock()

    class Bot(commands.Bot):
        async def setup_hook(self):
            await self.tree.sync(guild=guild_ref)
            periodic.start()

    bot = Bot(command_prefix='!', intents=intents, allowed_mentions=discord.AllowedMentions.none())

    async def api(endpoint, data=None):
        headers = {'Authorization': 'Bearer ' + secret()}
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
            async with session.request('POST' if data is not None else 'GET', PORTAL + API_PATH + endpoint, headers=headers, json=data, allow_redirects=False) as response:
                if response.status != 200:
                    raise RuntimeError(f'Portal bridge HTTP {response.status}: ' + {404: 'Install website bridge', 401: 'Check matching secret', 403: 'Access denied', 503: 'Check website secret and service'}.get(response.status, 'Check Railway logs'))
                return await response.json()

    def roles_for(guild, complete=True):
        found = {}
        for rank, name in ROLE_NAMES.items():
            matches = [role for role in guild.roles if role.name == name]
            if len(matches) > 1:
                raise RuntimeError(f'Duplicate managed role: {name}')
            if not matches:
                if complete:
                    raise RuntimeError('Run /mdpd-setup first')
                continue
            role = matches[0]
            if role.managed or role >= guild.me.top_role or role.permissions.value != 0:
                raise RuntimeError(f'Managed role must be below bot and have no global permissions: {name}')
            found[rank] = role
        return found

    def overwrites(guild, roles, read, write):
        result = {guild.default_role: discord.PermissionOverwrite(view_channel=False),
                  guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True, manage_channels=True)}
        for rank, role in roles.items():
            result[role] = discord.PermissionOverwrite(view_channel=RANKS[rank] >= read,
                read_message_history=RANKS[rank] >= read, send_messages=RANKS[rank] >= write,
                use_application_commands=RANKS[rank] >= read,
                create_public_threads=False, create_private_threads=False, send_messages_in_threads=False)
        return result

    async def setup(guild):
        async with lock:
            if not guild.me.guild_permissions.manage_roles or not guild.me.guild_permissions.manage_channels:
                raise RuntimeError('Bot needs Manage Roles and Manage Channels')
            roles = roles_for(guild, complete=False)
            for rank, name in ROLE_NAMES.items():
                if rank not in roles:
                    roles[rank] = await guild.create_role(name=name, permissions=discord.Permissions.none(), hoist=True, reason='MDPD portal sync setup')
            # Public onboarding only: no personnel data is posted here.
            public = {guild.default_role: discord.PermissionOverwrite(view_channel=True,
                       read_message_history=True, send_messages=True, use_application_commands=True),
                      guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, manage_channels=True)}
            entry = [c for c in guild.categories if c.name == 'MDPD | Verification']
            if len(entry) > 1:
                raise RuntimeError('Duplicate MDPD verification category')
            if entry:
                verification = entry[0]
                await verification.edit(overwrites=public, reason='MDPD portal sync setup')
            else:
                verification = await guild.create_category('MDPD | Verification', overwrites=public)
            entry_channels = [c for c in verification.text_channels if c.name == 'verify-account']
            if len(entry_channels) > 1:
                raise RuntimeError('Duplicate verification channel')
            topic = f'Sign in at {PORTAL}. Run /mdpd-link for a private verification code. Never post passwords or codes here.'
            if entry_channels:
                await entry_channels[0].edit(overwrites=public, topic=topic, reason='MDPD portal sync setup')
            else:
                await guild.create_text_channel('verify-account', category=verification, overwrites=public, topic=topic)
            for category_name, channels in CHANNELS.items():
                matches = [c for c in guild.categories if c.name == category_name]
                if len(matches) > 1:
                    raise RuntimeError(f'Duplicate category: {category_name}')
                category_permissions = overwrites(guild, roles, min(x[1] for x in channels), min(x[2] for x in channels))
                if matches:
                    category = matches[0]
                    await category.edit(overwrites=category_permissions, reason='MDPD portal sync setup')
                else:
                    category = await guild.create_category(category_name, overwrites=category_permissions)
                for name, read, write in channels:
                    matches = [c for c in category.text_channels if c.name == name]
                    if len(matches) > 1:
                        raise RuntimeError(f'Duplicate channel: {name}')
                    perms = overwrites(guild, roles, read, write)
                    topic = f'MDPD ACRP | Portal: {PORTAL} | Use /mdpd-link to verify your account.'
                    if matches:
                        await matches[0].edit(overwrites=perms, topic=topic, reason='MDPD portal sync setup')
                    else:
                        await guild.create_text_channel(name, category=category, overwrites=perms, topic=topic)

    async def snapshot():
        data = await api('roster')
        if data.get('version') != 1 or data.get('role_levels') != RANKS or not isinstance(data.get('members'), list):
            raise RuntimeError('Portal rank schema differs from bot; no Discord roles changed')
        desired = {}
        for row in data['members']:
            did, rank, level = row['discord_id'], row['rank'], row['level']
            if not isinstance(did, str) or not re.fullmatch(r'[0-9]{15,22}', did) or rank not in RANKS or RANKS[rank] != level or int(did) in desired:
                raise RuntimeError('Invalid roster snapshot; no Discord roles changed')
            desired[int(did)] = rank
        return desired

    async def sync(guild):
        async with lock:
            roles = roles_for(guild)
            desired = await snapshot()
            managed_ids = {role.id for role in roles.values()}
            # Fetch complete membership before modifying any roles.
            members = [m async for m in guild.fetch_members(limit=None)]
            changed = failed = 0
            for member in members:
                if member.bot:
                    continue
                target = roles.get(desired.get(member.id))
                remove = [r for r in member.roles if r.id in managed_ids and r != target]
                add = target is not None and target not in member.roles
                if not remove and not add:
                    continue
                try:
                    if remove:
                        await member.remove_roles(*remove, reason='MDPD portal rank synchronization', atomic=True)
                    if add:
                        await member.add_roles(target, reason='MDPD portal rank synchronization', atomic=True)
                    changed += 1
                except discord.HTTPException:
                    failed += 1
                    logging.warning('Discord role update failed for member ID %s', member.id)
            return changed, failed

    # Local setup app owns this subprocess and its private stdin pipe.
    @bot.event
    async def on_ready():
        logging.info('Bot connected: %s', bot.user)
        if getattr(bot, '_local_started', False) or os.environ.get('MDPD_LOCAL_CONTROL') != '1':
            return
        bot._local_started = True
        import sys, threading
        loop = asyncio.get_running_loop()
        async def local_action(action):
            guild = bot.get_guild(guild_id)
            if guild is None:
                logging.error('Configured server not found; invite bot and check server ID')
                return
            try:
                if action == 'setup':
                    await setup(guild)
                    logging.info('Setup complete: MDPD roles and channels configured')
                elif action == 'sync':
                    changed, failed = await sync(guild)
                    logging.info('Manual sync: %s updated, %s failed', changed, failed)
            except Exception as exc:
                logging.error('Local %s failed: %s', action, exc)
        def read_commands():
            for line in sys.stdin:
                action = line.strip()
                if action in ('setup', 'sync') and not loop.is_closed():
                    asyncio.run_coroutine_threadsafe(local_action(action), loop)
        threading.Thread(target=read_commands, daemon=True).start()

    @tasks.loop(seconds=60)
    async def periodic():
        guild = bot.get_guild(guild_id)
        if guild:
            try:
                changed, failed = await sync(guild)
                if changed or failed:
                    logging.info('MDPD sync: %s updated, %s failed', changed, failed)
            except Exception as exc:
                logging.warning('MDPD sync skipped: %s', exc)

    @periodic.before_loop
    async def before_periodic():
        await bot.wait_until_ready()

    @bot.tree.command(name='setup', description='Configure MDPD Discord server', guild=guild_ref)
    async def setup_alias(interaction: discord.Interaction):
        await setup_command.callback(interaction)

    @bot.tree.command(name='mdpd-setup', description='Create MDPD roles and rank-restricted channels', guild=guild_ref)
    async def setup_command(interaction: discord.Interaction):
        if not is_admin(interaction):
            await interaction.response.send_message('Admin role or server owner required.', ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            await setup(interaction.guild)
            await interaction.followup.send('MDPD roles and channels configured. Run /mdpd-sync after linking accounts.', ephemeral=True)
        except Exception as exc:
            logging.warning('Setup failed: %s', exc)
            await interaction.followup.send(f'Setup stopped: {exc if isinstance(exc, RuntimeError) else type(exc).__name__}. Check CMD logs. Some changes may already exist.', ephemeral=True)

    @bot.tree.command(name='mdpd-link', description='Link your existing MDPD portal account', guild=guild_ref)
    @app_commands.checks.cooldown(1, 30.0, key=lambda i: i.user.id)
    async def link_command(interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            data = await api('code', {'discord_id': str(interaction.user.id)})
            await interaction.followup.send(f'**Private one-time code:** `{data["code"]}`\nSign in at {PORTAL}, then open {PORTAL + LINK_PATH} and enter this code. It expires in 10 minutes. Do not share it.', ephemeral=True)
        except Exception as exc:
            logging.warning('Link code request failed: %s', exc)
            await interaction.followup.send(f'Link unavailable: {exc if isinstance(exc, RuntimeError) else type(exc).__name__}. Check CMD logs.', ephemeral=True)

    @bot.tree.command(name='mdpd-rank', description='Check your verified MDPD rank', guild=guild_ref)
    async def rank_command(interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            rank = (await snapshot()).get(interaction.user.id)
            msg = f'**Verified rank:** {rank} | Permission level {RANKS[rank]}' if rank else 'No active matching portal account. Run /mdpd-link or contact command.'
            await interaction.followup.send(msg, ephemeral=True)
        except Exception:
            await interaction.followup.send('Portal rank verification unavailable.', ephemeral=True)

    @bot.tree.command(name='website', description='Open MDPD website', guild=guild_ref)
    async def website_alias(interaction: discord.Interaction):
        await portal_command.callback(interaction)

    @bot.tree.command(name='mdpd-status', description='Check website integration', guild=guild_ref)
    async def status_command(interaction: discord.Interaction):
        if not is_admin(interaction):
            await interaction.response.send_message('Admin access required.', ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            roster = await snapshot()
            await interaction.followup.send(f'Website API connected. {len(roster)} linked personnel.', ephemeral=True)
        except Exception as exc:
            logging.warning('Status failed: %s', exc)
            await interaction.followup.send(f'Website API failed: {exc if isinstance(exc, RuntimeError) else type(exc).__name__}.', ephemeral=True)

    @bot.tree.command(name='mdpd-portal', description='Open the MDPD personnel portal', guild=guild_ref)
    async def portal_command(interaction: discord.Interaction):
        view = discord.ui.View()
        view.add_item(discord.ui.Button(label='Open personnel portal', url=PORTAL + '/'))
        view.add_item(discord.ui.Button(label='Link Discord account', url=PORTAL + LINK_PATH))
        await interaction.response.send_message('MDPD Personnel Management Portal', view=view, ephemeral=True)

    @bot.tree.command(name='mdpd-sync', description='Refresh Discord roles from the portal', guild=guild_ref)
    async def sync_command(interaction: discord.Interaction):
        if not is_admin(interaction):
            await interaction.response.send_message('Admin role or server owner required.', ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            changed, failed = await sync(interaction.guild)
            await interaction.followup.send(f'Sync finished: {changed} updated; {failed} failed. Check bot logs for failures.', ephemeral=True)
        except Exception as exc:
            logging.warning('Manual sync skipped: %s', exc)
            await interaction.followup.send(f'Sync stopped: {exc if isinstance(exc, RuntimeError) else type(exc).__name__}. Check CMD logs.', ephemeral=True)

    @bot.tree.error
    async def command_error(interaction, error):
        msg = 'Please wait before trying again.' if isinstance(error, app_commands.CommandOnCooldown) else 'Command failed. Contact MDPD command.'
        if interaction.response.is_done():
            await interaction.followup.send(msg, ephemeral=True)
        else:
            await interaction.response.send_message(msg, ephemeral=True)

    logging.basicConfig(level=logging.INFO)
    secret()
    bot.run(token)


if __name__ == '__main__':
    run_bot()
