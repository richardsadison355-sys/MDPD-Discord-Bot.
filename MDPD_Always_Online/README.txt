MDPD INTEGRATION CENTER — WINDOWS
Extract all files. Install Python 3.10+ with Tcl/Tk and Python launcher (python.org).
Double-click Open-MDPD.cmd. First run installs discord.py and aiohttp into .venv.
Stop older bot instances first. Paste bot token, server ID and Admin role ID.
Enable Discord Server Members Intent. Invite bot with Manage Roles, Manage Channels,
View Channels, Send Messages, Read Message History and Use Application Commands;
place its bot role above all MDPD managed roles. Enable Developer Mode to copy IDs.
Use an existing integration secret, or generate one if none exists. Copy it into
Railway website Variables as MDPD_DISCORD_SYNC_SECRET and deploy.
If the website bridge is missing, click Install bridge into local source, select
the website source folder containing app.py (not the bot folder). Review app.py and
mdpd_discord.py, commit those two files and deploy to Railway. Do not commit backups
or secrets. The patch supports the archived Python website structure, refuses
existing hooks/files and incompatible source, and keeps a backup of app.py.
If an older bridge is already installed, review it instead of applying this patch.
Click Test connections, then Start bot. Wait for Bot connected. Click Create roles
& channels (or /setup in Discord). This replaces overwrites on matching MDPD-prefixed
channels/categories. It does not adopt unrelated unprefixed roles. Existing managed
roles must have no global permissions and be below bot; duplicate names are rejected.
Personnel use /mdpd-link, log into website, open /discord-link and enter private code.
Click Sync roles now or use /mdpd-sync. Auto-sync runs every 60 seconds while online.
Website is authoritative; rank and permission level must match the supported rank
mapping. Inactive, deleted, unlinked or mismatched accounts lose managed rank roles
on successful sync. API failure preserves existing roles until next successful sync.
Server owner/Discord Administrator/configured Admin role may use /setup and /mdpd-sync.
Discord Administrator bypasses channel restrictions. Unrelated roles are not removed.
Credentials are session-only (not written to files). Copy secret uses Windows clipboard.
Closing window stops bot; keep computer and app running. Local buttons authorize the
operator holding bot credentials; Discord commands enforce server-side admin checks.
No live service or Windows GUI execution was tested. Local fixture tests and archived
source patch passed. Production website is unchanged until you deploy the bridge.
