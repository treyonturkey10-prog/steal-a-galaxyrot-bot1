import os
import json
import time
import sqlite3
import asyncio
import random
import re
import signal
import logging
from collections import deque
from datetime import datetime, timedelta, timezone

# ---------------------------------------------------------------------------
# VOICE FIX: davey 0.2+ makes discord.py 2.7.x voice completely silent.
# Some hosts keep the newest davey even when `davey==0.1.7` is listed, so the bot
# downgrades it itself on startup and restarts once so the right one is loaded.
# ---------------------------------------------------------------------------
def _fix_davey_version():
    import sys
    import subprocess
    from importlib.metadata import version, PackageNotFoundError
    try:
        dv = version("davey")
    except PackageNotFoundError:
        return
    nums = [int(x) for x in re.findall(r"\d+", dv)[:3]] or [0]
    while len(nums) < 3:
        nums.append(0)
    if tuple(nums) < (0, 2, 0):
        return
    print(f"[voice-fix] davey {dv} is installed and breaks voice. Downgrading to <0.2 ...", flush=True)
    if os.environ.get("GALAXY_DAVEY_FIX_TRIED") == "1":
        print("[voice-fix] Already tried once; not looping. Fix the Packages list manually.", flush=True)
        return
    base = [sys.executable, "-m", "pip", "install", "--no-input", "--force-reinstall", "--no-deps",
            "davey>=0.1.6,<0.2"]
    ok = False
    for extra in ([], ["--user"], ["--break-system-packages"], ["--user", "--break-system-packages"]):
        try:
            res = subprocess.run(base + extra, capture_output=True, text=True, timeout=240)
        except Exception as exc:
            print(f"[voice-fix] pip could not run: {exc}", flush=True)
            continue
        if res.returncode == 0:
            ok = True
            break
        print("[voice-fix] pip failed:", (res.stderr or res.stdout)[-400:], flush=True)
    if not ok:
        print("[voice-fix] Could not downgrade davey automatically.", flush=True)
        return
    try:
        out = subprocess.run(
            [sys.executable, "-c", "from importlib.metadata import version; print(version('davey'))"],
            capture_output=True, text=True, timeout=30,
        ).stdout.strip()
    except Exception:
        out = ""
    print(f"[voice-fix] davey is now {out or '?'}; restarting bot once to load it.", flush=True)
    if out and out.split(".")[:2] != ["0", "2"] and not out.startswith(("0.2", "1.")):
        os.environ["GALAXY_DAVEY_FIX_TRIED"] = "1"
        os.execv(sys.executable, [sys.executable] + sys.argv)


try:
    _fix_davey_version()
except Exception as _exc:  # never stop the bot over this
    print(f"[voice-fix] skipped: {_exc}", flush=True)

import discord
from discord.ext import commands
from dotenv import load_dotenv

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("galaxy_bot")

# ---------------------------------------------------------------------------
# BOT TOKEN — set DISCORD_TOKEN in your host's environment variables or in .env.
# Do not hard-code bot tokens in source files. If a token was exposed, reset it
# in Discord Developer Portal before deploying.
# ---------------------------------------------------------------------------
TOKEN = (os.getenv("DISCORD_TOKEN", "") or "").strip()
PREFIX = os.getenv("PREFIX", "+")
# For multiple servers, optionally set JSON environment variables keyed by
# Discord server ID. Example:
# INVITES_CHANNEL_IDS={"GUILD_ID_1":111111111111111111,"GUILD_ID_2":222222222222222222}
# MOD_LOG_CHANNEL_IDS={"GUILD_ID_1":333333333333333333}
def load_guild_channel_map(variable_name):
    raw = os.getenv(variable_name, "").strip()
    if not raw:
        return {}
    try:
        return {int(guild_id): int(channel_id)
                for guild_id, channel_id in json.loads(raw).items()}
    except (ValueError, TypeError, json.JSONDecodeError):
        raise SystemExit(f"{variable_name} must be valid JSON mapping server IDs to channel IDs.")

INVITES_CHANNEL_IDS = load_guild_channel_map("INVITES_CHANNEL_IDS")
MOD_LOG_CHANNEL_IDS = load_guild_channel_map("MOD_LOG_CHANNEL_IDS")
# Backward-compatible default for the original server only.
DEFAULT_INVITES_CHANNEL_ID = int(os.getenv("INVITES_CHANNEL_ID", "1549961077473808504"))
DEFAULT_MOD_LOG_CHANNEL_ID = int(os.getenv("MOD_LOG_CHANNEL_ID", "1574938206107869296"))
# Staff-strike logs use the permanent channel unless test mode is enabled.
STRIKE_LOG_CHANNEL_ID = 1549959193614753852
# Roles applied based on active staff-strike count (expire with the strikes after 15 days).
STAFF_STRIKE_ONE_ROLE_ID = 1549926282022879244
STAFF_STRIKE_TWO_ROLE_ID = 1549926314998370344
STAFF_STRIKE_THREE_ROLE_ID = 1549926355305758850
STAFF_STRIKE_LEVEL_ROLE_IDS = (
    STAFF_STRIKE_ONE_ROLE_ID,
    STAFF_STRIKE_TWO_ROLE_ID,
    STAFF_STRIKE_THREE_ROLE_ID,
)
STAFF_STRIKE_EXPIRE_DAYS = 15
GIVEAWAY_BOT_ID = 530082442967646230
GIVEAWAY_PING_ROLE_ID = 1549926161054695514
# Staff app form bot posts into this channel — ping managers when it does
STAFF_APP_CHANNEL_ID = 1560306013238857728
STAFF_APP_BOT_USER_ID = 853327905357561948
STAFF_APP_PING_ROLE_ID = 1568324149791694878
# Staff guidelines panel — posts/edits one message in the guidelines channel.
STAFF_GUIDELINES_CHANNEL_ID = 1549959014786269244
STAFF_GUIDELINES_PING_ROLE_ID = 1549922770320629903
MAX_SQLITE_INT = (1 << 63) - 1
JOIN_WINDOW_SECONDS = int(os.getenv("JOIN_WINDOW_SECONDS", "20"))
JOIN_BURST_LIMIT = int(os.getenv("JOIN_BURST_LIMIT", "6"))
GALAXY_GAME_CHANNEL_ID = 1574936058121027604
GALAXY_GAME_INTERVAL_SECONDS = 30 * 60  # New riddle every 30 minutes.
# Secret answer DMs for staff oversight (not posted publicly).
RIDDLE_ANSWER_DM_USER_ID = 1532561566271017009
# Chance (0.0–1.0) that a scheduled/staff riddle pings the riddle role ("dead chat" ping).
RIDDLE_PING_CHANCE = 0.20  # ~20% chance a riddle pings the role
# On join: briefly mention the new member in these channels, then delete the pings.
# Labels are shown in the welcome DM so members know where they were notified.
JOIN_GHOST_PING_CHANNELS = (
    (1549919146949611610, "roles"),
    (1553154365362278512, "our-ad"),
    (1549949873468604438, "chat"),
)
JOIN_GHOST_PING_CHANNEL_IDS = tuple(cid for cid, _ in JOIN_GHOST_PING_CHANNELS)
# Seconds the join ping stays up before it is deleted (so it isn't an instant ghost ping).
JOIN_GHOST_PING_DELETE_DELAY = 3.0
GALAXY_QUESTION_REWARD_MIN = 50
GALAXY_QUESTION_REWARD_MAX = 500
GALAXY_LEADERBOARD_CHANNEL_ID = 1549950104516165682
GALAXY_LEADERBOARD_INTERVAL_SECONDS = 3 * 60 * 60  # Every 3 hours.

# All 20 staff role IDs supplied in the screenshots.
ROLE_IDS = {
    "main_founder": 1575010839700967465,
    "founder": 1574537379803431036,
    "co_owner": 1550545604839735416,
    "dev": 1561622770855706705,
    "axelle": 1571483535565389965,
    "drc": 1564021026839334963,
    "senior_drc": 1550583960512241785,
    "trial_director": 1568319372764647424,
    "head_director": 1575238899922374757,
    "head_manager": 1561457371878916246,
    "assistant_head_manager": 1562142313105330247,
    "manager": 1564013035478188173,
    "staff_manager": 1549921109137424446,
    "server_manager": 1575762674858328144,
    "server_lead": 1577908603421982871,
    "assistant_staff_manager": 1568318227132579942,
    "head_admin": 1568318014955458651,
    "senior_admin": 1568319272554340352,
    "admin": 1549922536115146772,
    "junior_admin": 1568317976141111316,
    "head_moderator": 1549921367913271366,
    "senior_moderator": 1549921724743811183,
    "moderator": 1549922177673994320,
    "trial_moderator": 1558956173397327872,
    "helper": 1576731491554037830,
}

# Six permission levels. Higher levels inherit every general staff command.
PERM_ROLE_IDS = {
    1: {ROLE_IDS["helper"], ROLE_IDS["trial_moderator"], ROLE_IDS["moderator"]},
    2: {ROLE_IDS["senior_moderator"], ROLE_IDS["head_moderator"]},
    3: {ROLE_IDS["admin"]},
    4: {ROLE_IDS["senior_admin"], ROLE_IDS["junior_admin"]},
    5: {
        ROLE_IDS["head_admin"], ROLE_IDS["assistant_staff_manager"],
        ROLE_IDS["staff_manager"], ROLE_IDS["server_manager"], ROLE_IDS["server_lead"], ROLE_IDS["manager"],
        ROLE_IDS["assistant_head_manager"], ROLE_IDS["head_manager"],
        ROLE_IDS["trial_director"], ROLE_IDS["head_director"],
        ROLE_IDS["senior_drc"], ROLE_IDS["drc"], ROLE_IDS["axelle"], ROLE_IDS["dev"],
    },
    6: {ROLE_IDS["main_founder"], ROLE_IDS["founder"], ROLE_IDS["co_owner"]},
}
PERM1_ROLE_IDS = set().union(*PERM_ROLE_IDS.values())
ROLE_RANK = {role_id: level for level, role_ids in PERM_ROLE_IDS.items() for role_id in role_ids}

# Members with this role can use Galaxy Coins, +avatar, and +userinfo only.
MEMBER_ROLE_ID = 1549925555736936468
MEMBER_ALLOWED_COMMANDS = {
    "balance", "bal", "coins", "leaderboard", "topcoins", "richest",
    "daily", "gamble", "coinflip", "cf", "slots", "dice", "roll", "givecoins", "paycoins",
    "tipcoins", "tradecoins", "trade", "avatar", "userinfo", "whois", "riddle",
    "snipe", "editsnipe", "poll", "remind", "remindme", "botinfo", "uptime",
    "membercount", "mc", "help", "ping", "report",
    "poker", "pokerduel", "1v1",
    "deposit", "dep", "withdraw", "with", "rob",
}

# Restored from the previous Galaxy Bot word/scam filter. Perm 5+ staff are exempt.
BLACKLISTED_WORDS = [
    # slurs / hate
    "nigger", "nigga", "faggot", "fag", "tranny", "retard", "retarded",
    "nazi", "hitler", "kike", "chink", "spic", "coon", "beaner",
    "fuck bitch", "fuck you bitch",
    # sexual / crude
    "femboy", "d*ck", "dick", "cock", "pussy", "whore", "slut", "hoe",
    "porn", "nudes", "onlyfans",
    # self-harm / threats
    "kys", "kill yourself", "kill urself", "hang yourself", "go die",
    "neck yourself", "end yourself",
]

# Only Discord server invite URLs are blocked. Other Discord links, .gift links,
# GIF links, image links, and ordinary URLs are not matched by this filter.
DISCORD_GG_INVITE_PATTERN = re.compile(
    r"(?i)(?<![\w.-])(?:https?://)?(?:www\.|ptb\.|canary\.)?(?:discord\.gg|discord(?:app)?\.com/invite)/[A-Za-z0-9-]+(?:\?[^\s]*)?"
)
# Staff (any role from +perms / the staff ladder) may post discord.gg invites
# ONLY in these channels. Everywhere else invites are blocked for everyone.
PARTNERSHIP_INVITE_CHANNEL_IDS = {
    1552650783390965910,  # #partnerships
}
# The bot's status: "Playing <this text>".
BOT_STATUS_TEXT = "Steal a Galacticrot and its hella good omg guys you have to join the discord discord.gg/galacticrot"
# Besides staff, members with this role may also send Discord server invite links (in any channel).
INVITE_LINK_ROLE_ID = 1550536928812605694
# The Manager alert for a blocked Discord invite is posted in this channel (falls back to the channel the invite was sent in).
INVITE_ALERT_CHANNEL_ID = 1549961164262215761

# Blacklisted-word escalation is counted over a rolling 30-day period.
# Flagged messages are deleted and the Manager Team is pinged. 1-3: warn; 4: 30m; 5: 1h; 6: 6h; 7: 12h; 8+: 24h.
WORD_TIMEOUT_MINUTES = {4: 30, 5: 60, 6: 360, 7: 720}
WORD_STRIKE_WINDOW_DAYS = 30

# Restricted commands: ban = Perm 4+, kick = Perm 3+, blacklist = Perm 6.
BAN_ROLE_IDS = set().union(PERM_ROLE_IDS[4], PERM_ROLE_IDS[5], PERM_ROLE_IDS[6])
KICK_ROLE_IDS = set().union(PERM_ROLE_IDS[3], PERM_ROLE_IDS[4], PERM_ROLE_IDS[5], PERM_ROLE_IDS[6])
BLACKLIST_ROLE_IDS = set(PERM_ROLE_IDS[6])
ADMIN_ACTION_ROLE_IDS = set(KICK_ROLE_IDS)
OWNER_ACTION_ROLE_IDS = set(BLACKLIST_ROLE_IDS)


def effective_staff_rank(member):
    """Special users bypass the staff role ladder and receive all command ranks."""
    rank = max((ROLE_RANK.get(role.id, 0) for role in getattr(member, "roles", [])), default=0)
    if getattr(member, "id", None) in SPECIAL_USERS:
        rank = 6
    return rank


def has_staff_rank(member, minimum_rank):
    return effective_staff_rank(member) >= minimum_rank


def require_staff_rank(minimum_rank):
    async def predicate(ctx):
        # Special users, server owners, and Discord administrators bypass the
        # role ladder. Everyone else must meet the exact rank.
        return (
            ctx.author.id in SPECIAL_USERS
            or ctx.author.id == ctx.guild.owner_id
            or ctx.author.guild_permissions.administrator
            or has_staff_rank(ctx.author, minimum_rank)
        )
    return commands.check(predicate)


def require_founder_or_coowner():
    async def predicate(ctx):
        return (ctx.author.id in SPECIAL_USERS or ctx.author.id == ctx.guild.owner_id
                or ctx.author.guild_permissions.administrator
                or has_any_role(ctx.author, OWNER_ACTION_ROLE_IDS))
    return commands.check(predicate)

# Staff strikes remain available to the higher staff group.
STAFF_STRIKE_ROLE_IDS = set(PERM_ROLE_IDS[5]) | set(PERM_ROLE_IDS[6])

# ---------------------------------------------------------------------------
# +strike / +strikes / +removestrike: DRC and above ONLY, by ROLE.
# Discord "Administrator" permission does NOT count. Anyone else is ignored silently
# (the global error handler already stays quiet on check failures).
# Order comes from the ROLE_IDS list: main_founder, founder, co_owner, dev, axelle, drc.
# To add/remove a role, edit this set.
# ---------------------------------------------------------------------------
STRIKE_COMMAND_ROLE_IDS = {
    ROLE_IDS["main_founder"], ROLE_IDS["founder"], ROLE_IDS["co_owner"],
    ROLE_IDS["dev"], ROLE_IDS["axelle"], ROLE_IDS["drc"],
}


def require_strike_access():
    async def predicate(ctx):
        if ctx.guild is None:
            return False
        return (
            ctx.author.id == ctx.guild.owner_id
            or ctx.author.id in SPECIAL_USERS
            or bool(member_role_ids(ctx.author) & STRIKE_COMMAND_ROLE_IDS)
        )
    return commands.check(predicate)


# ---------------------------------------------------------------------------
# +riddles / +riddle (starting a round): Assistant Staff Manager and above ONLY.
# Discord "Administrator" permission, server ownership, and lower staff roles
# (Head Admin and below) do NOT grant access.
# ---------------------------------------------------------------------------
RIDDLE_START_ROLE_IDS = {
    ROLE_IDS["assistant_staff_manager"], ROLE_IDS["staff_manager"],
    ROLE_IDS["server_manager"], ROLE_IDS["manager"],
    ROLE_IDS["assistant_head_manager"], ROLE_IDS["head_manager"],
    ROLE_IDS["trial_director"], ROLE_IDS["head_director"],
    ROLE_IDS["senior_drc"], ROLE_IDS["drc"], ROLE_IDS["axelle"], ROLE_IDS["dev"],
    ROLE_IDS["main_founder"], ROLE_IDS["founder"], ROLE_IDS["co_owner"],
}

# ---------------------------------------------------------------------------
# No-ping protection: these users cannot be pinged except by Director and above.
# Discord "Administrator" permission does NOT bypass this.
# ---------------------------------------------------------------------------
PROTECTED_PING_USER_IDS = {
    1464807318637121618,
    1566616591267930112,
    841710745897009212,
    1504581544042434731,
}
# Extra role allowed to ping the protected users (in addition to Director+ below).
# =====================================================================
# NO-PING BYPASS ROLES  (edit this list whenever you want)
#   - To ADD a role:    paste a new line:  1234567890123456789,  # name
#   - To REMOVE a role: delete its line (or put a # at the start of it)
# Roles listed here can ping the protected users without the message
# being deleted. Director+ roles are always allowed (see below).
# Keep the trailing comma after every ID.
# =====================================================================
PING_BYPASS_EXTRA_ROLE_IDS = {
    1571358776068407486,  # (extra role)
    1576668452482195466,  # marcels friend
    1576731491554037830,  # helper
    1577529178402726049,  # retired staff
    1562589606845620294,  # brawlkas friend
    1576482448211050596,  # spidermans friend
    1576508072774598687,  # fat larpers friend
}
# Director+ roles that can always ping (leave as is unless you want to change them).
PING_BYPASS_STAFF_ROLE_IDS = {
    ROLE_IDS["trial_director"],
    ROLE_IDS["senior_drc"], ROLE_IDS["drc"], ROLE_IDS["axelle"], ROLE_IDS["dev"],
    ROLE_IDS["main_founder"], ROLE_IDS["founder"], ROLE_IDS["co_owner"],
}
# Final combined set used by the bot - don't edit this one.
PING_BYPASS_ROLE_IDS = PING_BYPASS_EXTRA_ROLE_IDS | PING_BYPASS_STAFF_ROLE_IDS

# =====================================================================
# DIRECTOR-ONLY CHANNELS  (edit these whenever you want)
#   Only Director+ may talk in these channels. Anyone else's message is
#   deleted and they get pinged and told to stop talking there.
#   - To ADD a channel:    new line:  1234567890123456789,  # name
#   - To REMOVE a channel: delete its line (or put a # at the start)
# =====================================================================
DIRECTOR_ONLY_CHANNEL_IDS = {
    1549958840198365254,  # director-only channel
}
# Roles counted as "Director+" for the channels above.
DIRECTOR_PLUS_ROLE_IDS = {
    ROLE_IDS["trial_director"], ROLE_IDS["head_director"],
    ROLE_IDS["senior_drc"], ROLE_IDS["drc"], ROLE_IDS["axelle"], ROLE_IDS["dev"],
    ROLE_IDS["main_founder"], ROLE_IDS["founder"], ROLE_IDS["co_owner"],
}
USER_MENTION_PATTERN = re.compile(r"<@!?(\d{15,22})>")


def can_start_riddles(member):
    """Assistant Staff Manager+ by role only (no Administrator-permission bypass)."""
    return bool(member_role_ids(member) & RIDDLE_START_ROLE_IDS)


def can_ping_protected_users(member):
    """Director+ by role only. Protected users themselves may ping each other."""
    if getattr(member, "id", None) in PROTECTED_PING_USER_IDS:
        return True
    return bool(member_role_ids(member) & PING_BYPASS_ROLE_IDS)


def protected_users_pinged(message):
    """IDs of protected users pinged by this message (direct mention or reply ping)."""
    pinged = {u.id for u in message.mentions if u.id in PROTECTED_PING_USER_IDS}
    for raw_id in USER_MENTION_PATTERN.findall(message.content or ""):
        if int(raw_id) in PROTECTED_PING_USER_IDS:
            pinged.add(int(raw_id))
    return pinged


# Special users supplied by the server owner.
# This is a global user-ID registry. It does not automatically grant permissions;
# add a permission check deliberately if these users should receive extra access.
SPECIAL_USERS = {
    1464807318637121618,
    1400805489889120286,
    1566616591267930112,
    1244774065231761458,
    841710745897009212,
    1504581544042434731,
    1532561566271017009,
}
BAN_USER_ALLOWLIST = set()
KICK_USER_ALLOWLIST = set()
BLACKLIST_USER_ALLOWLIST = set()

intents = discord.Intents.default()
intents.members = True
intents.message_content = True
intents.dm_messages = True
intents.guild_messages = True
intents.messages = True

# Galaxy visual identity: midnight plum with a quiet lavender accent.
GALAXY_COLOR = discord.Color.from_rgb(48, 39, 65)
GALAXY_ACCENT = discord.Color.from_rgb(111, 66, 193)
# Staff records keep the Galaxy base theme, with restrained status colors.
STRIKE_ISSUED_COLOR = discord.Color.from_rgb(224, 145, 65)
STRIKE_REMOVED_COLOR = discord.Color.from_rgb(76, 166, 112)
SUCCESS_COLOR = discord.Color.from_rgb(76, 166, 112)
WARN_COLOR = discord.Color.from_rgb(224, 145, 65)
ERROR_COLOR = discord.Color.from_rgb(190, 80, 90)


def _guess_panel_style(text):
    """Pick a soft title + color from the message so panels feel consistent."""
    t = (text or "").strip()
    low = t.casefold()
    if any(k in low for k in ("banned", "blacklist", "kicked", "deleted", "removed", "cleared")):
        return "GALAXY  /  MODERATION", WARN_COLOR
    if any(k in low for k in ("muted", "deafened", "timeout", "slowmode", "locked")):
        return "GALAXY  /  MODERATION", WARN_COLOR
    if any(k in low for k in ("unmuted", "undeafen", "unlocked", "unbanned", "✅", "gave ", "added")):
        return "GALAXY  /  DONE", SUCCESS_COLOR
    if any(k in low for k in ("can’t", "can't", "couldn’t", "couldn't", "invalid", "failed", "don’t", "don't", "need")):
        return "GALAXY  /  NOTICE", ERROR_COLOR
    if any(k in low for k in ("won", "reward", "coins", "daily", "balance")):
        return "GALAXY  /  COINS", GALAXY_ACCENT
    if t.startswith("Usage:") or "example" in low:
        return "GALAXY  /  HELP", GALAXY_COLOR
    return "GALAXY", GALAXY_COLOR


# Galaxy Coins icon (star asset shipped next to the bot file)
GALAXY_COIN_ICON_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "Spacestargalaxy.png")
GALAXY_COIN_ICON_FILENAME = "galaxy_coin.png"


def galaxy_coin_icon_file():
    """Return a discord.File for the Galaxy Coins icon, or None if missing."""
    try:
        if os.path.isfile(GALAXY_COIN_ICON_PATH):
            return discord.File(GALAXY_COIN_ICON_PATH, filename=GALAXY_COIN_ICON_FILENAME)
    except OSError:
        logger.warning("Galaxy coin icon missing at %s", GALAXY_COIN_ICON_PATH)
    return None


def apply_galaxy_coin_icon(embed):
    """Set the Galaxy Coins star as the embed thumbnail when the asset exists.

    Returns a discord.File that MUST be passed as file= on the same send(), or None.
    """
    if embed is None:
        return None
    if os.path.isfile(GALAXY_COIN_ICON_PATH):
        embed.set_thumbnail(url=f"attachment://{GALAXY_COIN_ICON_FILENAME}")
        return galaxy_coin_icon_file()
    return None


def build_galaxy_embed(content=None, *, title=None, color=None, footer="GALAXY  ·  COMMUNITY", coin_icon=False):
    """Build a neat standard panel. Used by ctx.send and log helpers."""
    text = None if content is None else str(content).strip()
    if title is None or color is None:
        guessed_title, guessed_color = _guess_panel_style(text or "")
        title = title or guessed_title
        color = color or guessed_color
    embed = discord.Embed(title=title, color=color, timestamp=discord.utils.utcnow())
    if text:
        embed.description = text
    if footer:
        embed.set_footer(text=footer)
    if coin_icon:
        apply_galaxy_coin_icon(embed)
    return embed


def build_mod_action_embed(
    *,
    action_title,
    member_display,
    reason,
    moderator,
    case_id=None,
    extra_fields=None,
    color=None,
    thumbnail_url=None,
):
    """Staff action panel — warn / kick / ban / timeout / vc / etc."""
    embed = discord.Embed(
        title=action_title,
        color=color or WARN_COLOR,
        timestamp=discord.utils.utcnow(),
    )
    safe_reason = discord.utils.escape_markdown(
        discord.utils.escape_mentions(str(reason or "No reason provided"))
    )
    embed.add_field(name="Member", value=str(member_display), inline=True)
    embed.add_field(name="Staff", value=str(moderator), inline=True)
    if case_id is not None:
        embed.add_field(name="Case", value=f"`#{case_id}`", inline=True)
    embed.add_field(name="Reason", value=safe_reason[:1024], inline=False)
    if extra_fields:
        for name, value, inline in extra_fields:
            embed.add_field(name=name, value=value, inline=inline)
    if thumbnail_url:
        embed.set_thumbnail(url=thumbnail_url)
    embed.set_footer(text="Steal A Galacticrot  ·  moderation")
    return embed


async def send_panel(destination, content=None, *, title=None, color=None, embed=None, **kwargs):
    """Send a Galaxy panel to any channel/messageable (not only ctx)."""
    if destination is None:
        return None
    if embed is None:
        embed = build_galaxy_embed(content, title=title, color=color)
    else:
        if embed.color is None or embed.color.value == 0:
            embed.color = GALAXY_COLOR
        if not embed.footer or not embed.footer.text:
            embed.set_footer(text="GALAXY  ·  COMMUNITY")
        if embed.timestamp is None:
            embed.timestamp = discord.utils.utcnow()
    kwargs.setdefault("allowed_mentions", discord.AllowedMentions.none())
    return await destination.send(embed=embed, **kwargs)


class GalaxyContext(commands.Context):
    """Every reply goes out as a clean Galaxy panel."""
    async def send(self, content=None, **kwargs):
        embed = kwargs.get("embed")
        if embed is None and content is not None:
            embed = build_galaxy_embed(content)
            kwargs.pop("content", None)
            kwargs["embed"] = embed
            content = None
        if embed is not None:
            if embed.color is None or embed.color.value == 0:
                embed.color = GALAXY_COLOR
            if not embed.footer or not embed.footer.text:
                embed.set_footer(text="GALAXY  ·  COMMUNITY")
            if embed.timestamp is None:
                embed.timestamp = discord.utils.utcnow()
            # plain embeds with only a description still get a title so they look like panels
            if not embed.title and embed.description:
                guessed_title, guessed_color = _guess_panel_style(embed.description)
                embed.title = guessed_title
                if embed.color == GALAXY_COLOR:
                    embed.color = guessed_color
        kwargs.setdefault("allowed_mentions", discord.AllowedMentions.none())
        kwargs.pop("reference", None)
        kwargs.pop("mention_author", None)
        return await super().send(content, **kwargs)


bot = commands.Bot(
    command_prefix=PREFIX,
    intents=intents,
    help_command=None,
    cls=GalaxyContext,
    allowed_mentions=discord.AllowedMentions.none(),
)
BOT_STARTED_AT = time.time()

# Users who can NEVER use any bot command (prefix or slash), regardless of roles/admin.
COMMAND_BANNED_USER_IDS = {}


@bot.check
async def _global_command_ban(ctx):
    return ctx.author.id not in COMMAND_BANNED_USER_IDS


# TTS slash commands (/join, /leave, /say, /set ..., /debug ..., /tts ...) are only for staff
# (including the Staff Team and Junior Admin roles) and for members who have the TTS role.
TTS_ACCESS_ROLE_ID = 1550542907893747852
TTS_SLASH_COMMAND_NAMES = {
    "join", "leave", "skip", "clear", "say", "voices", "channel", "settings",
    "help", "queue", "replay", "set", "debug", "tts",
}


def tts_slash_allowed(member) -> bool:
    """Staff (any staff-ladder role, owner, admin, special users) or the TTS role."""
    if member is None or not hasattr(member, "roles"):
        return False
    allowed_role_ids = {TTS_ACCESS_ROLE_ID, STAFF_TEAM_ROLE_ID, ROLE_IDS["junior_admin"]}
    if any(r.id in allowed_role_ids for r in member.roles):
        return True
    return is_staff_member(member)


async def _slash_command_ban_check(interaction: discord.Interaction) -> bool:
    # Silent: no reply at all for banned users.
    if interaction.user.id in COMMAND_BANNED_USER_IDS:
        return False
    cmd = interaction.command
    if cmd is not None:
        root = getattr(cmd, "root_parent", None) or cmd
        if root.name in TTS_SLASH_COMMAND_NAMES and not tts_slash_allowed(interaction.user):
            try:
                await interaction.response.send_message(
                    "You need the TTS role or a staff role to use the TTS commands.",
                    ephemeral=True,
                )
            except Exception:
                pass
            return False
    return True


def _install_view_ban():
    """Make buttons, selects and modals ignore banned users too, even on views
    that define their own interaction_check."""
    def _wrap(orig):
        async def wrapper(self, *args, **kwargs):
            for a in list(args) + list(kwargs.values()):
                if isinstance(a, discord.Interaction):
                    if a.user.id in COMMAND_BANNED_USER_IDS:
                        return
                    break
            return await orig(self, *args, **kwargs)
        return wrapper

    for cls in (discord.ui.View, getattr(discord.ui, "Modal", None)):
        if cls is not None and hasattr(cls, "_scheduled_task"):
            cls._scheduled_task = _wrap(cls._scheduled_task)


_install_view_ban()


bot.tree.interaction_check = _slash_command_ban_check


@bot.tree.error
async def _on_app_command_error(interaction: discord.Interaction, error: Exception):
    """Never let a slash command die with 'The application did not respond'."""
    if isinstance(error, discord.app_commands.CheckFailure):
        return   # a permission check already answered (or banned users get silence)
    logger.exception("App command error: %s", error)
    msg = f"Command failed: `{type(error).__name__}: {error}`"
    try:
        if interaction.response.is_done():
            await interaction.followup.send(msg, ephemeral=True)
        else:
            await interaction.response.send_message(msg, ephemeral=True)
    except Exception:
        pass

active_reminders = {}  # user_id -> list of asyncio.Task
# Coins live in sqlite at /data/raiders.sqlite3 (hardcoded for Railway volumes).
# Mount a volume at /data so this file survives deploys. The bot never wipes balances.
import shutil
import io

def _safe_coin_totals(conn, where="", params=(), include_bank=False):
    """Return (holders, total) summed in Python.

    SQLite's SUM() raises "integer overflow" once balances get huge (they can
    reach the signed 64-bit maximum), which would crash whatever called it.
    """
    cols = "balance, bank" if include_bank else "balance"
    holders = total = 0
    for row in conn.execute(f"SELECT {cols} FROM galaxy_coins {where}", params):
        amount = sum(int(v or 0) for v in row)
        if amount > 0:
            holders += 1
            total += amount
    return holders, total


def _sqlite_coin_total(path):
    """Return total coins stored in a db file, or -1 if the file can't be read."""
    if not path or not os.path.isfile(path):
        return -1
    try:
        conn = sqlite3.connect(path, timeout=5)
        try:
            row = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='galaxy_coins'"
            ).fetchone()
            if not row:
                return 0
            # Count bank coins too, so a database where everything is banked
            # is never mistaken for empty and overwritten by an older copy.
            columns = [c[1] for c in conn.execute("PRAGMA table_info(galaxy_coins)")]
            if "bank" in columns:
                total = _safe_coin_totals(conn, "WHERE balance > 0 OR bank > 0", include_bank=True)[1]
            else:
                total = _safe_coin_totals(conn, "WHERE balance > 0")[1]
            return int(total or 0)
        finally:
            conn.close()
    except Exception:
        return -1


_script_dir = os.path.dirname(os.path.abspath(__file__))
# Always use /data — create it if the volume/host allows.
DATABASE_PATH = (os.getenv("DATABASE_PATH") or "").strip() or "/data/raiders.sqlite3"
try:
    os.makedirs(os.path.dirname(DATABASE_PATH) or "/data", exist_ok=True)
except Exception:
    # /data not writable (no volume yet) — fall back next to the bot so it still runs
    DATABASE_PATH = os.path.join(_script_dir, "raiders.sqlite3")
    try:
        os.makedirs(os.path.dirname(DATABASE_PATH), exist_ok=True)
    except Exception:
        pass

# If the chosen DB is empty, pull coins from any older copy we can still see
_candidates = [
    DATABASE_PATH,
    "/data/raiders.sqlite3",
    "/app/data/raiders.sqlite3",
    os.path.join(_script_dir, "raiders.sqlite3"),
    os.path.join(_script_dir, "data", "raiders.sqlite3"),
    "raiders.sqlite3",
]
_best_path, _best_total = None, -1
for path in _candidates:
    total = _sqlite_coin_total(path)
    logger.info("DB candidate %s → coin total %s", path, total)
    if total > _best_total:
        _best_total = total
        _best_path = path

if (
    _best_path
    and _best_total > 0
    and os.path.abspath(_best_path) != os.path.abspath(DATABASE_PATH)
    and _sqlite_coin_total(DATABASE_PATH) <= 0
):
    try:
        os.makedirs(os.path.dirname(DATABASE_PATH) or ".", exist_ok=True)
        shutil.copy2(_best_path, DATABASE_PATH)
        for suffix in ("-wal", "-shm"):
            side = _best_path + suffix
            if os.path.isfile(side):
                shutil.copy2(side, DATABASE_PATH + suffix)
        logger.warning(
            "Restored coin database from %s → %s (%s total coins)",
            _best_path, DATABASE_PATH, _best_total,
        )
    except Exception:
        logger.exception("Failed to restore coin database from %s", _best_path)
        DATABASE_PATH = _best_path

db = sqlite3.connect(DATABASE_PATH, timeout=30, check_same_thread=False)
db.execute("PRAGMA journal_mode=WAL")
db.execute("PRAGMA synchronous=FULL")
db.execute("PRAGMA foreign_keys=ON")
db.execute("PRAGMA busy_timeout=30000")
logger.info("Coin/strike database in use: %s", os.path.abspath(DATABASE_PATH))
db.execute("""CREATE TABLE IF NOT EXISTS warnings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
    moderator_id INTEGER NOT NULL, reason TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
)""")
db.execute("""CREATE TABLE IF NOT EXISTS settings (
    guild_id INTEGER PRIMARY KEY, antiraid INTEGER DEFAULT 1
)""")
db.execute("""CREATE TABLE IF NOT EXISTS blacklist (
    guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
    moderator_id INTEGER NOT NULL, reason TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (guild_id, user_id)
)""")
db.execute("""CREATE TABLE IF NOT EXISTS sanctions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL, moderator_id INTEGER NOT NULL,
    sanction_type TEXT NOT NULL, reason TEXT NOT NULL,
    details TEXT DEFAULT '', source_warning_id INTEGER,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
)""")
# Bring older warning and blacklist records into the unified sanctions history.
db.execute("""INSERT INTO sanctions
    (guild_id, user_id, moderator_id, sanction_type, reason, source_warning_id, created_at)
    SELECT w.guild_id, w.user_id, w.moderator_id, 'Warn', COALESCE(w.reason, 'No reason provided'),
           w.id, w.created_at
    FROM warnings w
    WHERE NOT EXISTS (
        SELECT 1 FROM sanctions s
        WHERE s.guild_id=w.guild_id AND s.source_warning_id=w.id AND s.sanction_type='Warn'
    )""")
db.execute("""INSERT INTO sanctions
    (guild_id, user_id, moderator_id, sanction_type, reason, created_at)
    SELECT b.guild_id, b.user_id, b.moderator_id, 'Blacklist', COALESCE(b.reason, 'No reason provided'),
           b.created_at
    FROM blacklist b
    WHERE NOT EXISTS (
        SELECT 1 FROM sanctions s
        WHERE s.guild_id=b.guild_id AND s.user_id=b.user_id AND s.sanction_type='Blacklist'
    )""")
db.commit()
db.execute("""CREATE TABLE IF NOT EXISTS staff_strikes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    moderator_id INTEGER NOT NULL,
    reason TEXT NOT NULL,
    response_message_id INTEGER,
    audit_message_id INTEGER,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
)""")
for _col in ("response_message_id INTEGER", "audit_message_id INTEGER"):
    try:
        db.execute(f"ALTER TABLE staff_strikes ADD COLUMN {_col}")
    except sqlite3.OperationalError:
        pass
db.execute("""CREATE TABLE IF NOT EXISTS blacklisted_word_strikes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    matched_word TEXT NOT NULL,
    message_content TEXT NOT NULL,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
)""")
db.execute("CREATE INDEX IF NOT EXISTS idx_word_strikes_lookup ON blacklisted_word_strikes(guild_id, user_id, created_at)")
db.commit()
db.execute("""CREATE TABLE IF NOT EXISTS galaxy_coins (
    guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
    balance INTEGER NOT NULL DEFAULT 0,
    last_daily TEXT,
    PRIMARY KEY (guild_id, user_id)
)""")
# remembers when the last riddle was posted so restarts don't spam a new one
db.execute("""CREATE TABLE IF NOT EXISTS galaxy_meta (
    guild_id INTEGER PRIMARY KEY,
    last_riddle_at REAL,
    leaderboard_message_id INTEGER
)""")
try:
    db.execute("ALTER TABLE galaxy_meta ADD COLUMN leaderboard_message_id INTEGER")
except sqlite3.OperationalError:
    pass  # column already exists on older DBs
try:
    db.execute("ALTER TABLE galaxy_meta ADD COLUMN staff_guidelines_message_id INTEGER")
except sqlite3.OperationalError:
    pass
db.commit()

db.execute("""CREATE TABLE IF NOT EXISTS riddle_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    fingerprint TEXT NOT NULL,
    question TEXT,
    answer TEXT,
    difficulty TEXT,
    used_at REAL NOT NULL
)""")
db.execute("CREATE INDEX IF NOT EXISTS idx_riddle_history_fp ON riddle_history(guild_id, fingerprint)")
db.execute("CREATE INDEX IF NOT EXISTS idx_riddle_history_used ON riddle_history(guild_id, used_at)")
db.commit()



# JSON safety-net for balances. Survives some host mishaps when kept on a volume.
COIN_BACKUP_PATHS = []
for _bp in (
    os.path.join(os.path.dirname(os.path.abspath(DATABASE_PATH)), "galaxy_coins_backup.json"),
    "/data/galaxy_coins_backup.json",
    "/app/data/galaxy_coins_backup.json",
    os.path.join(_script_dir, "galaxy_coins_backup.json"),
):
    # Skip /data and /app/data on hosts that don't have them (e.g. Wispbyte).
    if _bp and os.path.isdir(os.path.dirname(_bp)) and _bp not in COIN_BACKUP_PATHS:
        COIN_BACKUP_PATHS.append(_bp)


def save_coin_backup():
    """Write all balances (wallet + bank) to every reachable backup path."""
    try:
        rows = db.execute(
            "SELECT guild_id, user_id, balance, bank, last_daily FROM galaxy_coins "
            "WHERE balance > 0 OR bank > 0"
        ).fetchall()
        payload = {
            "saved_at": time.time(),
            "rows": [
                {
                    "guild_id": int(g),
                    "user_id": int(u),
                    "balance": int(b),
                    "bank": int(bk),
                    "last_daily": ld,
                }
                for g, u, b, bk, ld in rows
            ],
        }
        text = json.dumps(payload)
        for path in COIN_BACKUP_PATHS:
            try:
                folder = os.path.dirname(path)
                if folder:
                    os.makedirs(folder, exist_ok=True)
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(text)
            except Exception:
                logger.exception("Could not write coin backup to %s", path)
    except Exception:
        logger.exception("save_coin_backup failed")


def restore_coins_from_backup_if_empty():
    """If the live DB has no coins at all (wallet + bank), reload from a JSON backup."""
    try:
        live = _safe_coin_totals(db, "WHERE balance > 0 OR bank > 0", include_bank=True)[1]
        if int(live or 0) > 0:
            return False
        best = None
        best_total = 0
        for path in COIN_BACKUP_PATHS:
            if not os.path.isfile(path):
                continue
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
                rows = data.get("rows") or []
                total = sum(int(r.get("balance") or 0) + int(r.get("bank") or 0) for r in rows)
                if total > best_total:
                    best_total = total
                    best = rows
            except Exception:
                logger.exception("Could not read coin backup %s", path)
        if not best or best_total <= 0:
            return False
        for r in best:
            db.execute(
                "INSERT INTO galaxy_coins(guild_id,user_id,balance,bank,last_daily) VALUES(?,?,?,?,?) "
                "ON CONFLICT(guild_id,user_id) DO UPDATE SET "
                "balance=CASE WHEN excluded.balance > galaxy_coins.balance "
                "THEN excluded.balance ELSE galaxy_coins.balance END, "
                "bank=CASE WHEN excluded.bank > galaxy_coins.bank "
                "THEN excluded.bank ELSE galaxy_coins.bank END, "
                "last_daily=COALESCE(excluded.last_daily, galaxy_coins.last_daily)",
                (
                    int(r["guild_id"]),
                    int(r["user_id"]),
                    int(r.get("balance") or 0),
                    int(r.get("bank") or 0),
                    r.get("last_daily"),
                ),
            )
        db.commit()
        logger.warning(
            "Restored %s coin rows (%s total coins) from JSON backup",
            len(best),
            best_total,
        )
        return True
    except Exception:
        logger.exception("restore_coins_from_backup_if_empty failed")
        return False


try:
    db.execute("ALTER TABLE galaxy_coins ADD COLUMN bank INTEGER NOT NULL DEFAULT 0")
except sqlite3.OperationalError:
    pass  # column already exists
db.execute("""CREATE TABLE IF NOT EXISTS rob_log (
    guild_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    day TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, user_id, day)
)""")
db.commit()

restore_coins_from_backup_if_empty()
save_coin_backup()

recent_joins = {}
invite_cache = {}
active_galaxy_questions = {}  # guild_id -> active question dictionary
# Most recently deleted messages, kept separately for each text channel.
# channel_id -> list of deleted message snapshots (newest last)
sniped_messages = {}
# channel_id -> list of edited message snapshots (newest last)
edited_messages = {}
cleared_message_ids = set()
MAX_SNIPE_CHANNELS = 200
MAX_SNIPE_HISTORY = 15  # how many deletions/edits to keep per channel for arrow navigation
# Active temp roles: (guild_id, user_id, role_id) -> asyncio.Task
temp_role_tasks = {}
# Active VC mute/deafen timers: (guild_id, user_id, "mute"|"deafen") -> asyncio.Task
temp_vc_tasks = {}

def record_sanction(guild_id, user_id, moderator_id, sanction_type, reason,
                    details="", source_warning_id=None):
    cursor = db.execute(
        """INSERT INTO sanctions
           (guild_id, user_id, moderator_id, sanction_type, reason, details, source_warning_id)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (guild_id, user_id, moderator_id, sanction_type, reason, details, source_warning_id),
    )
    db.commit()
    return cursor.lastrowid



def parse_duration_seconds(raw_value):
    """Parse flexible duration strings like '10', '10m', '1h', '7days', '2w', '30s' into seconds."""
    text = str(raw_value).strip().lower()
    if not text:
        raise ValueError("Empty duration")
    if text.isdigit():
        # Plain numbers default to minutes for timeout/tempmute
        return int(text) * 60
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([a-z]+)", text)
    if not match:
        raise ValueError(f"Invalid duration: {raw_value}")
    value = float(match.group(1))
    if not (value == value and abs(value) != float("inf")):
        raise ValueError(f"Invalid duration number: {raw_value}")
    unit = match.group(2)
    multipliers = {
        "s": 1, "sec": 1, "secs": 1, "second": 1, "seconds": 1,
        "m": 60, "min": 60, "mins": 60, "minute": 60, "minutes": 60,
        "h": 3600, "hr": 3600, "hrs": 3600, "hour": 3600, "hours": 3600,
        "d": 86400, "day": 86400, "days": 86400,
        "w": 604800, "wk": 604800, "wks": 604800, "week": 604800, "weeks": 604800,
    }
    if unit not in multipliers:
        raise ValueError(f"Unknown duration unit: {unit}")
    return int(round(value * multipliers[unit]))


def format_duration_label(total_seconds):
    """Return a clean human-readable duration string."""
    if total_seconds % 86400 == 0:
        days = total_seconds // 86400
        return f"{days} day" if days == 1 else f"{days} days"
    if total_seconds % 3600 == 0:
        hours = total_seconds // 3600
        return f"{hours} hour" if hours == 1 else f"{hours} hours"
    if total_seconds % 60 == 0:
        mins = total_seconds // 60
        return f"{mins} minute" if mins == 1 else f"{mins} minutes"
    return f"{total_seconds} seconds"


def parse_vc_duration_arg(duration, reason="No reason provided"):
    """Parse optional VC timer from command args.

    Handles split forms like duration='10' reason='secs spam' -> 10 seconds.
    Returns (seconds_or_None, cleaned_reason).
    """
    if duration is None:
        return None, reason

    reason = reason or "No reason provided"
    candidates = [duration]
    reason_tokens = reason.split() if reason and reason != "No reason provided" else []
    # if they wrote "10 secs" the unit lands in reason — glue it back
    if reason_tokens:
        candidates.insert(0, f"{duration} {reason_tokens[0]}")

    seconds = None
    used_unit_from_reason = False
    for i, cand in enumerate(candidates):
        try:
            seconds = parse_duration_seconds(cand)
            used_unit_from_reason = i == 0 and reason_tokens and cand != duration
            break
        except ValueError:
            continue

    if seconds is None:
        # not a duration at all — treat duration text as part of the reason
        if reason == "No reason provided":
            return None, duration
        return None, f"{duration} {reason}"

    if used_unit_from_reason:
        rest = " ".join(reason_tokens[1:]).strip()
        reason = rest if rest else "No reason provided"

    return seconds, reason


def parse_coin_amount(raw_value, current_balance=None):
    """Parse coin amounts precisely, including huge integers and all/max."""
    text = str(raw_value).strip().lower().replace(",", "")
    if not text:
        raise ValueError("Empty amount")
    if text in {"all", "max"}:
        if current_balance is None:
            raise ValueError("Cannot use all/max here")
        return clamp_coins(current_balance)
    match = re.fullmatch(r"(\d+(?:\.\d+)?)([kmb]?)", text)
    if not match:
        raise ValueError(f"Invalid amount: {raw_value}")
    from decimal import Decimal, InvalidOperation
    try:
        num = Decimal(match.group(1))
    except InvalidOperation:
        raise ValueError(f"Invalid amount number: {raw_value}")
    if not num.is_finite() or num < 0:
        raise ValueError(f"Invalid amount number: {raw_value}")
    mult = {"": 1, "k": 1_000, "m": 1_000_000, "b": 1_000_000_000}[match.group(2)]
    # SQLite INTEGER is signed 64-bit. Saturate rather than overflowing.
    return clamp_coins(int(num * mult))

def clamp_coins(value):
    return max(0, min(MAX_SQLITE_INT, int(value)))

def get_coin_balance(guild_id, user_id):
    row = db.execute("SELECT balance FROM galaxy_coins WHERE guild_id=? AND user_id=?", (guild_id, user_id)).fetchone()
    return int(row[0]) if row else 0

def change_coins(guild_id, user_id, amount):
    current = get_coin_balance(guild_id, user_id)
    new_balance = clamp_coins(current + int(amount))
    db.execute(
        "INSERT INTO galaxy_coins(guild_id,user_id,balance) VALUES(?,?,?) "
        "ON CONFLICT(guild_id,user_id) DO UPDATE SET balance=excluded.balance",
        (guild_id, user_id, new_balance),
    )
    db.commit()
    save_coin_backup()

def set_coin_balance(guild_id, user_id, amount):
    clamped = clamp_coins(amount)
    db.execute(
        "INSERT INTO galaxy_coins(guild_id,user_id,balance) VALUES(?,?,?) "
        "ON CONFLICT(guild_id,user_id) DO UPDATE SET balance=excluded.balance",
        (guild_id, user_id, clamped),
    )
    db.commit()
    save_coin_backup()


def spend_coins(guild_id, user_id, amount):
    """Atomically debit a wager; return (success, current_balance)."""
    if amount <= 0:
        return False, get_coin_balance(guild_id, user_id)
    try:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "INSERT OR IGNORE INTO galaxy_coins(guild_id,user_id,balance) VALUES(?,?,0)",
            (guild_id, user_id),
        )
        debit = db.execute(
            "UPDATE galaxy_coins SET balance=balance-? "
            "WHERE guild_id=? AND user_id=? AND balance>=?",
            (amount, guild_id, user_id, amount),
        )
        if debit.rowcount != 1:
            db.rollback()
            return False, get_coin_balance(guild_id, user_id)
        db.commit()
        save_coin_backup()
        return True, get_coin_balance(guild_id, user_id)
    except Exception:
        db.rollback()
        raise


def transfer_coins(guild_id, sender_id, recipient_id, amount):
    """Atomically transfer coins; return (success, current_sender_balance)."""
    if amount <= 0 or sender_id == recipient_id:
        return False, get_coin_balance(guild_id, sender_id)
    try:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "INSERT OR IGNORE INTO galaxy_coins(guild_id,user_id,balance) VALUES(?,?,0)",
            (guild_id, sender_id),
        )
        debit = db.execute(
            "UPDATE galaxy_coins SET balance=balance-? "
            "WHERE guild_id=? AND user_id=? AND balance>=?",
            (amount, guild_id, sender_id, amount),
        )
        if debit.rowcount != 1:
            db.rollback()
            return False, get_coin_balance(guild_id, sender_id)
        rec_row = db.execute(
            "SELECT balance FROM galaxy_coins WHERE guild_id=? AND user_id=?",
            (guild_id, recipient_id),
        ).fetchone()
        rec_current = int(rec_row[0]) if rec_row else 0
        rec_new = clamp_coins(rec_current + int(amount))
        db.execute(
            "INSERT INTO galaxy_coins(guild_id,user_id,balance) VALUES(?,?,?) "
            "ON CONFLICT(guild_id,user_id) DO UPDATE SET balance=excluded.balance",
            (guild_id, recipient_id, rec_new),
        )
        db.commit()
        save_coin_backup()
        return True, get_coin_balance(guild_id, sender_id)
    except Exception:
        db.rollback()
        raise

ROB_DAILY_LIMIT = 3              # max rob attempts per person per day (resets 00:00 UTC, same as the daily clock)
ROB_SUCCESS_CHANCE = 0.45        # 45% chance a rob works
ROB_STEAL_MIN_PCT = 0.10         # successful rob steals 10%-30% of the victim's WALLET
ROB_STEAL_MAX_PCT = 0.30
ROB_FINE_PCT = 0.15              # failed rob: you pay 15% of your wallet to the victim
ROB_MIN_VICTIM_WALLET = 100      # can't rob someone with less than this in their wallet
ROB_MIN_ROBBER_WALLET = 100      # you need at least this to attempt (so the fine means something)
ROB_UNLIMITED_ROLE_ID = 1575010839700967465   # this role: +rob always succeeds, no daily limit


def get_bank_balance(guild_id, user_id):
    row = db.execute(
        "SELECT bank FROM galaxy_coins WHERE guild_id=? AND user_id=?", (guild_id, user_id)
    ).fetchone()
    return int(row[0]) if row else 0


def _move_wallet_bank(guild_id, user_id, amount, to_bank):
    """Atomically move coins wallet <-> bank. Returns (ok, wallet, bank)."""
    try:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "INSERT OR IGNORE INTO galaxy_coins(guild_id,user_id,balance,bank) VALUES(?,?,0,0)",
            (guild_id, user_id),
        )
        row = db.execute(
            "SELECT balance, bank FROM galaxy_coins WHERE guild_id=? AND user_id=?",
            (guild_id, user_id),
        ).fetchone()
        wallet, bank = int(row[0]), int(row[1])
        source, dest = (wallet, bank) if to_bank else (bank, wallet)
        if amount <= 0 or source < amount or dest + amount > MAX_SQLITE_INT:
            db.rollback()
            return False, wallet, bank
        if to_bank:
            wallet, bank = wallet - amount, bank + amount
        else:
            wallet, bank = wallet + amount, bank - amount
        db.execute(
            "UPDATE galaxy_coins SET balance=?, bank=? WHERE guild_id=? AND user_id=?",
            (wallet, bank, guild_id, user_id),
        )
        db.commit()
        save_coin_backup()
        return True, wallet, bank
    except Exception:
        db.rollback()
        raise


def rob_coins(guild_id, robber_id, victim_id, day, always_win=False):
    """Atomically run one rob attempt. Only the victim's WALLET can be taken.

    Returns a dict with a "status" key:
      limit | robber_poor | victim_poor | success | failed
    """
    try:
        db.execute("BEGIN IMMEDIATE")
        db.execute("DELETE FROM rob_log WHERE day <> ?", (day,))  # old days are irrelevant
        row = db.execute(
            "SELECT attempts FROM rob_log WHERE guild_id=? AND user_id=? AND day=?",
            (guild_id, robber_id, day),
        ).fetchone()
        used = int(row[0]) if row else 0
        if used >= ROB_DAILY_LIMIT and not always_win:
            db.commit()
            return {"status": "limit", "used": used}

        for uid in (robber_id, victim_id):
            db.execute(
                "INSERT OR IGNORE INTO galaxy_coins(guild_id,user_id,balance,bank) VALUES(?,?,0,0)",
                (guild_id, uid),
            )
        r_wallet = int(db.execute(
            "SELECT balance FROM galaxy_coins WHERE guild_id=? AND user_id=?",
            (guild_id, robber_id)).fetchone()[0])
        v_wallet = int(db.execute(
            "SELECT balance FROM galaxy_coins WHERE guild_id=? AND user_id=?",
            (guild_id, victim_id)).fetchone()[0])

        # These checks do NOT use up an attempt.
        if r_wallet < ROB_MIN_ROBBER_WALLET and not always_win:
            db.commit()
            return {"status": "robber_poor", "wallet": r_wallet}
        if v_wallet < ROB_MIN_VICTIM_WALLET:
            db.commit()
            return {"status": "victim_poor", "wallet": v_wallet}

        if not always_win:
            db.execute(
                "INSERT INTO rob_log(guild_id,user_id,day,attempts) VALUES(?,?,?,1) "
                "ON CONFLICT(guild_id,user_id,day) DO UPDATE SET attempts=attempts+1",
                (guild_id, robber_id, day),
            )
            used += 1
        left = None if always_win else ROB_DAILY_LIMIT - used

        if always_win or random.random() < ROB_SUCCESS_CHANCE:
            amount = int(v_wallet * random.uniform(ROB_STEAL_MIN_PCT, ROB_STEAL_MAX_PCT))
            amount = max(1, min(amount, v_wallet))
            db.execute(
                "UPDATE galaxy_coins SET balance=? WHERE guild_id=? AND user_id=?",
                (v_wallet - amount, guild_id, victim_id),
            )
            r_new = clamp_coins(r_wallet + amount)
            db.execute(
                "UPDATE galaxy_coins SET balance=? WHERE guild_id=? AND user_id=?",
                (r_new, guild_id, robber_id),
            )
            result = {"status": "success", "amount": amount, "wallet": r_new, "left": left}
        else:
            fine = max(1, min(int(r_wallet * ROB_FINE_PCT), r_wallet))
            db.execute(
                "UPDATE galaxy_coins SET balance=? WHERE guild_id=? AND user_id=?",
                (r_wallet - fine, guild_id, robber_id),
            )
            v_new = clamp_coins(v_wallet + fine)
            db.execute(
                "UPDATE galaxy_coins SET balance=? WHERE guild_id=? AND user_id=?",
                (v_new, guild_id, victim_id),
            )
            result = {"status": "failed", "amount": fine, "wallet": r_wallet - fine, "left": left}
        db.commit()
        save_coin_backup()
        return result
    except Exception:
        db.rollback()
        raise


GALAXY_QUESTIONS = [
    # ===================== EASY =====================
    {"difficulty": "Easy", "question": "What has keys but cannot open locks?", "answer": "piano", "hints": ["It makes music.", "It can be grand or upright.", "It usually has black and white keys."]},
    {"difficulty": "Easy", "question": "What gets wetter the more it dries?", "answer": "towel", "hints": ["You use it after washing.", "It absorbs water.", "You might hang it in a bathroom."]},
    {"difficulty": "Easy", "question": "What has a face and two hands but no arms or legs?", "answer": "clock", "hints": ["It helps you stay on schedule.", "It can hang on a wall.", "Its hands point to numbers."]},
    {"difficulty": "Easy", "question": "What can travel around the world while staying in one corner?", "answer": "stamp", "hints": ["It is used with mail.", "It goes on an envelope.", "It shows that postage was paid."]},
    {"difficulty": "Easy", "question": "What has one eye but cannot see?", "answer": "needle", "hints": ["It is used for sewing.", "Thread passes through it.", "Its eye is a tiny hole."]},
    {"difficulty": "Easy", "question": "What has many teeth but cannot bite?", "answer": "comb", "hints": ["You might keep it in a bathroom.", "It helps fix your hair.", "Its teeth are in a row."]},
    {"difficulty": "Easy", "question": "What goes up but never comes down?", "answer": "age", "hints": ["Everyone has one.", "It changes every birthday.", "It measures how long you have lived."]},
    {"difficulty": "Easy", "question": "What has a neck but no head?", "answer": "bottle", "hints": ["It can hold a drink.", "It may have a cap.", "You pour liquid from it."]},
    {"difficulty": "Easy", "question": "What can you break without touching it?", "answer": "promise", "hints": ["It involves trust.", "You make one to someone.", "You break it by not keeping your word."]},
    {"difficulty": "Easy", "question": "What has cities but no houses, forests but no trees, and water but no fish?", "answer": "map", "hints": ["It helps you find places.", "It can be folded or digital.", "It shows roads and locations."]},
    {"difficulty": "Easy", "question": "What has to be broken before you can use it?", "answer": "egg", "hints": ["It comes from a bird.", "It is often eaten for breakfast.", "You crack its shell to use it."]},
    {"difficulty": "Easy", "question": "What has four legs but cannot walk?", "answer": "table", "hints": ["It is furniture.", "People often eat or work at it.", "It stands on four legs."]},
    {"difficulty": "Easy", "question": "What building has the most stories?", "answer": "library", "hints": ["Stories can mean floors or tales.", "It is full of books.", "People borrow books from it."]},
    {"difficulty": "Easy", "question": "What runs but never walks?", "answer": "water", "hints": ["It can flow in a stream.", "It is a liquid.", "Rivers do this."]},
    {"difficulty": "Easy", "question": "What has ears but cannot hear?", "answer": "corn", "hints": ["It is a plant.", "You eat its kernels.", "Its 'ears' grow on a stalk."]},

    # ===================== MEDIUM =====================
    {"difficulty": "Medium", "question": "I speak without a mouth and hear without ears. I have no body, but I come alive with wind. What am I?", "answer": "echo", "hints": ["You might hear me in a canyon.", "I repeat what you say.", "I am a reflection of sound."]},
    {"difficulty": "Medium", "question": "The more of this there is, the less you see. What is it?", "answer": "darkness", "hints": ["It fills a room when lights are off.", "It is the opposite of light.", "Night is full of it."]},
    {"difficulty": "Medium", "question": "What has a head, a tail, is brown, and has no legs?", "answer": "penny", "hints": ["It is a coin.", "It is the smallest U.S. denomination.", "Lincoln is on one side."]},
    {"difficulty": "Medium", "question": "What invention lets you look through a wall?", "answer": "window", "hints": ["It is in most buildings.", "It is made of glass.", "You can open or close it."]},
    {"difficulty": "Medium", "question": "I am always in front of you but cannot be seen. What am I?", "answer": "future", "hints": ["It has not happened yet.", "You move toward it every second.", "It is the opposite of the past."]},
    {"difficulty": "Medium", "question": "What can fill a room but takes up no space?", "answer": "light", "hints": ["It helps you see.", "It can come from a bulb or the sun.", "Darkness disappears when it is present."]},
    {"difficulty": "Medium", "question": "What word is spelled incorrectly in every dictionary?", "answer": "incorrectly", "hints": ["Read the question carefully.", "It is a play on the word itself.", "The word 'incorrectly' is always spelled that way."]},
    {"difficulty": "Medium", "question": "What has a bottom at the top?", "answer": "leg", "hints": ["It is part of a person.", "It helps you stand and walk.", "Your leg has a bottom near the foot and a top near the hip."]},
    {"difficulty": "Medium", "question": "Forward I am heavy, but backward I am not. What am I?", "answer": "ton", "hints": ["Think about spelling.", "One direction is a unit of weight.", "Backward it spells 'not'."]},
    {"difficulty": "Medium", "question": "What disappears as soon as you say its name?", "answer": "silence", "hints": ["It exists when no one is talking.", "Making a sound ends it.", "Quiet rooms have it."]},
    {"difficulty": "Medium", "question": "I have branches, but no fruit, trunk, or leaves. What am I?", "answer": "bank", "hints": ["People keep money here.", "It is a business, not a tree.", "It can have many locations."]},
    {"difficulty": "Medium", "question": "What can you hold without ever touching or using your hands?", "answer": "breath", "hints": ["You do it every day.", "You stop doing it when you speak under water.", "You inhale and hold it."]},
    {"difficulty": "Medium", "question": "What has many keys but cannot open a single door?", "answer": "keyboard", "hints": ["You type on it.", "It connects to a computer.", "It has letters and numbers."]},
    {"difficulty": "Medium", "question": "The person who makes it sells it. The person who buys it never uses it. The person who uses it never knows they are using it. What is it?", "answer": "coffin", "hints": ["It is related to funerals.", "It holds someone at the end of life.", "The buyer is usually family of the user."]},
    {"difficulty": "Medium", "question": "What five-letter word becomes shorter when you add two letters to it?", "answer": "short", "hints": ["Think about the word itself.", "Add 'er' to the end.", "Short + er = shorter."]},

    # ===================== HARD (classic / logic) =====================
    {"difficulty": "Hard", "question": "I shave every day, but my beard stays the same. Who am I?", "answer": "barber", "hints": ["I work with other people's hair.", "I use a razor.", "I shave customers, not myself in this riddle."]},
    {"difficulty": "Hard", "question": "What English word retains the same pronunciation even after you take away four of its five letters?", "answer": "queue", "hints": ["It is often formed when people wait.", "It has five letters.", "Remove U, E, U, and E, leaving Q, which sounds like the word."]},
    {"difficulty": "Hard", "question": "Two fathers and two sons go fishing. They catch three fish, and each gets one. How is that possible?", "answer": "three people", "hints": ["There are not four people.", "One person is both a father and a son.", "They are grandfather, father, and son."]},
    {"difficulty": "Hard", "question": "What can be seen once in a minute, twice in a moment, but never in a thousand years?", "answer": "m", "hints": ["Think about spelling, not time itself.", "Look at the words minute and moment.", "The letter M appears once in minute, twice in moment, and not in thousand years."]},
    {"difficulty": "Hard", "question": "I am taken from a mine, shut in a wooden case, and used by almost everyone. What am I?", "answer": "pencil lead", "hints": ["I am a mineral-based material.", "I am encased in wood.", "I write inside pencils; commonly called graphite."]},
    {"difficulty": "Hard", "question": "What number becomes smaller when you turn it upside down?", "answer": "9", "hints": ["It is a single digit.", "It can become another digit when rotated.", "Turn 9 upside down to make 6."]},
    {"difficulty": "Hard", "question": "What can be measured but has no length, width, or height?", "answer": "temperature", "hints": ["It describes how hot or cold something is.", "It is measured with a thermometer.", "It is a physical quantity, not a spatial dimension."]},
    {"difficulty": "Hard", "question": "If you have me, you want to share me. If you share me, you no longer have me. What am I?", "answer": "secret", "hints": ["It is information.", "You may keep it hidden.", "Telling others means it is no longer secret."]},
    {"difficulty": "Hard", "question": "What is so fragile that saying its name breaks it?", "answer": "silence", "hints": ["It can exist in a quiet room.", "A sound interrupts it.", "Speaking breaks it."]},
    {"difficulty": "Hard", "question": "A word has six letters. Remove one and twelve remain. What is it?", "answer": "dozens", "hints": ["Think of a word for a group of twelve.", "It is plural.", "A dozen is twelve; dozens can remain after one is removed."]},
    {"difficulty": "Hard", "question": "I am an odd number. Take away a letter and I become even. What number am I?", "answer": "seven", "hints": ["Spell the number.", "Remove one letter from the word.", "S-E-V-E-N without the S is E-V-E-N."]},
    {"difficulty": "Hard", "question": "What belongs to you but is used more by others?", "answer": "name", "hints": ["People call you by it.", "It is not a physical object.", "Others say it when they address you."]},
    {"difficulty": "Hard", "question": "A man looks at a photograph and says, \"Brothers and sisters I have none, but that man's father is my father's son.\" Who is in the photo?", "answer": "his son", "hints": ["\"My father's son\" with no brothers is the man himself.", "So he is saying \"that man's father is me.\"", "The person in the photo is his son."]},
    {"difficulty": "Hard", "question": "How can you make the number 7 even without addition, subtraction, multiplication, or division?", "answer": "remove s", "hints": ["Think about the word SEVEN.", "Remove one letter.", "S-E-V-E-N without S is EVEN."]},
    {"difficulty": "Hard", "question": "I have cities, but no houses. I have mountains, but no trees. I have water, but no fish. I have roads, but no cars. What am I?", "answer": "map", "hints": ["I represent real places.", "I can be paper or digital.", "Navigators use me."]},
    {"difficulty": "Hard", "question": "What comes once in a minute, twice in a moment, but never in a hundred years?", "answer": "m", "hints": ["Count letters in the words.", "Look at \"minute\" and \"moment\".", "The letter M is the key."]},
    {"difficulty": "Hard", "question": "The more you take, the more you leave behind. What are they?", "answer": "footsteps", "hints": ["You make them when you walk.", "Each step adds one more.", "They mark where you have been."]},
    {"difficulty": "Hard", "question": "What has 13 hearts but no other organs?", "answer": "deck of cards", "hints": ["It is used in games.", "Hearts is a suit.", "A standard pack has 52 cards and four suits."]},
    {"difficulty": "Hard", "question": "I can be cracked, made, told, and played. What am I?", "answer": "joke", "hints": ["People laugh at me.", "You can \"tell\" one.", "A bad one can \"fall flat.\""]},
    {"difficulty": "Hard", "question": "What English word has three consecutive double letters?", "answer": "bookkeeper", "hints": ["It is a job title.", "Think of someone who keeps financial records.", "OO, KK, and EE appear in a row."]},
    {"difficulty": "Hard", "question": "A rooster lays an egg on a barn roof. Which way does it roll?", "answer": "roosters dont lay eggs", "hints": ["Think about biology.", "Only hens lay eggs.", "The premise is impossible."]},
    {"difficulty": "Hard", "question": "What can run but never walks, has a mouth but never talks, has a head but never weeps, has a bed but never sleeps?", "answer": "river", "hints": ["It is a body of water.", "It flows from source to sea.", "It has a riverbed and a river mouth."]},
    {"difficulty": "Hard", "question": "I am not alive, but I grow; I don't have lungs, but I need air; I don't have a mouth, but water kills me. What am I?", "answer": "fire", "hints": ["I consume fuel.", "Oxygen keeps me going.", "Water is used to put me out."]},
    {"difficulty": "Hard", "question": "What is always coming but never arrives?", "answer": "tomorrow", "hints": ["It is a day.", "When it arrives, it is no longer this word.", "It is always one day ahead."]},
    {"difficulty": "Hard", "question": "You see a boat filled with people, yet there is not a single person on board. How is that possible?", "answer": "all married", "hints": ["Think about the word \"single.\"", "It is a word play on relationship status.", "Everyone on board is married."]},
    {"difficulty": "Hard", "question": "What word becomes shorter when you add two letters to it?", "answer": "short", "hints": ["Add letters to the end of the word.", "The resulting word means less long.", "SHORT + ER = SHORTER."]},
    {"difficulty": "Hard", "question": "I have keys but no locks. I have space but no room. You can enter but cannot go outside. What am I?", "answer": "keyboard", "hints": ["You use me with a computer.", "I have letters, numbers, and a space bar.", "Enter is one of my keys."]},
    {"difficulty": "Hard", "question": "What is so light that the strongest person cannot hold it for more than a few minutes?", "answer": "breath", "hints": ["Everyone does this constantly.", "You cannot keep it held forever.", "You inhale and hold it."]},
    {"difficulty": "Hard", "question": "A woman shoots her husband, then holds him underwater for five minutes. Next she hangs him. Later they enjoy dinner together. How?", "answer": "photograph", "hints": ["She is not committing a crime.", "Think about cameras and development.", "She shoots a photo, develops it in liquid, then hangs it to dry."]},
    {"difficulty": "Hard", "question": "What begins with T, ends with T, and has T in it?", "answer": "teapot", "hints": ["It is an object used for drinks.", "It holds hot water and leaves.", "You pour tea from it."]},
    {"difficulty": "Hard", "question": "Before Mount Everest was discovered, what was the highest mountain on Earth?", "answer": "mount everest", "hints": ["Discovery does not change height.", "It was always the tallest.", "People just did not know about it yet."]},
    {"difficulty": "Hard", "question": "What has four letters, sometimes has nine letters, but never has five letters.", "answer": "what", "hints": ["Read the sentence as statements about a word.", "The answer is the first word of the riddle.", "WHAT has 4 letters; SOMETIMES has 9; NEVER has 5."]},
    {"difficulty": "Hard", "question": "I go in dry and come out wet. The longer I'm in, the stronger I get. What am I?", "answer": "tea bag", "hints": ["You put me in a cup.", "Hot water is involved.", "I flavor a drink."]},
    {"difficulty": "Hard", "question": "What is full of holes but still holds water?", "answer": "sponge", "hints": ["It is used for cleaning.", "It absorbs liquid.", "You squeeze it out afterward."]},
    {"difficulty": "Hard", "question": "What has one head, one foot, and four legs?", "answer": "bed", "hints": ["You sleep on it.", "It is furniture.", "Headboard and footboard are parts of it."]},
    {"difficulty": "Hard", "question": "First you throw away the outside and cook the inside. Then you eat the outside and throw away the inside. What did you eat?", "answer": "corn on the cob", "hints": ["It is a vegetable.", "You remove the husk first.", "You eat the kernels and discard the cob."]},
    {"difficulty": "Hard", "question": "What has a ring but no finger?", "answer": "telephone", "hints": ["It can make a sound.", "People used to \"answer\" it.", "Older ones sat on a base with a dial or buttons."]},
    {"difficulty": "Hard", "question": "I fly without wings. I cry without eyes. Wherever I go, darkness follows me. What am I?", "answer": "cloud", "hints": ["I am in the sky.", "I can bring rain.", "I can block the sun."]},
    {"difficulty": "Hard", "question": "What can travel the world while staying in a corner?", "answer": "stamp", "hints": ["It sticks to paper.", "Mail uses it.", "It proves postage was paid."]},
    {"difficulty": "Hard", "question": "How many months have 28 days?", "answer": "all of them", "hints": ["Do not only think of February.", "Every month has at least 28 days.", "The trick is \"at least,\" not \"exactly.\""]},
    {"difficulty": "Hard", "question": "What word is pronounced the same if you remove four of its five letters?", "answer": "queue", "hints": ["It means a line of people.", "Only one letter is spoken as the whole word.", "Q sounds like the full word."]},
    {"difficulty": "Hard", "question": "A man walks into a bar and asks for a glass of water. The bartender pulls out a gun. The man says thank you and leaves. Why?", "answer": "hiccups", "hints": ["The man had a problem the water was meant to fix.", "The bartender used a different cure.", "A sudden scare can stop hiccups."]},
    {"difficulty": "Hard", "question": "What gets bigger the more you take away from it?", "answer": "hole", "hints": ["It is empty space.", "Digging removes material.", "Removing more makes it larger."]},
    {"difficulty": "Hard", "question": "I have no life, but I can die. What am I?", "answer": "battery", "hints": ["I power devices.", "When I am empty, people say I died.", "You might recharge or replace me."]},
    {"difficulty": "Hard", "question": "What has a neck but no head, and wears a cap?", "answer": "bottle", "hints": ["It holds liquid.", "You twist or pop something on top.", "Glass or plastic forms."]},
    {"difficulty": "Hard", "question": "The more you have of it, the less you see. What is it?", "answer": "darkness", "hints": ["Lights remove it.", "Night is full of it.", "It hides objects from view."]},
    {"difficulty": "Hard", "question": "What starts with an E, ends with an E, but only contains one letter?", "answer": "envelope", "hints": ["You put mail inside it.", "It is made of paper.", "The \"one letter\" is the mail inside."]},
    {"difficulty": "Hard", "question": "I am lighter than air, but a hundred people cannot lift me. What am I?", "answer": "bubble", "hints": ["I can float.", "I pop easily.", "Soap and water make me."]},
    {"difficulty": "Hard", "question": "What kind of room has no doors or windows?", "answer": "mushroom", "hints": ["It is a play on words.", "It grows in the ground or on wood.", "It is a fungus."]},
    {"difficulty": "Hard", "question": "What occurs once in a year, twice in a week, but never in a day?", "answer": "e", "hints": ["Look at the spelling of the words.", "Count a specific letter.", "The letter E is in year once, week twice, and day zero times."]},
    {"difficulty": "Hard", "question": "A cowboy rode into town on Friday. He stayed three days and left on Friday. How?", "answer": "horse named friday", "hints": ["Friday is not only a day.", "Think about the horse's name.", "He arrived and left on a horse called Friday."]},
    {"difficulty": "Hard", "question": "What has hands but cannot clap?", "answer": "clock", "hints": ["It tells time.", "Its hands move in circles.", "It hangs on a wall or sits on a desk."]},
    {"difficulty": "Hard", "question": "What can you catch but not throw?", "answer": "cold", "hints": ["It makes you sick.", "People say you \"catch\" it.", "You cannot literally throw it."]},
    {"difficulty": "Hard", "question": "I am always hungry and must always be fed. The finger I touch will soon turn red. What am I?", "answer": "fire", "hints": ["I need fuel.", "Touching me burns.", "I produce heat and light."]},
    {"difficulty": "Hard", "question": "What has a thumb and four fingers but is not alive?", "answer": "glove", "hints": ["You wear it on your hand.", "It keeps you warm.", "It matches the shape of a hand."]},
    {"difficulty": "Hard", "question": "What building has the most stories? (Think carefully beyond the easy answer.)", "answer": "library", "hints": ["Stories means tales here.", "It is full of books.", "You borrow and return items there."]},
    {"difficulty": "Hard", "question": "I turn once, what is out will not get in. I turn again, what is in will not get out. What am I?", "answer": "key", "hints": ["I work with locks.", "Turning me secures or opens something.", "Doors and padlocks use me."]},
    {"difficulty": "Hard", "question": "What is cut on a table but is never eaten?", "answer": "deck of cards", "hints": ["People shuffle me.", "Games use me.", "\"Cutting\" means dividing the stack."]},
    {"difficulty": "Hard", "question": "If there are three apples and you take away two, how many do you have?", "answer": "two", "hints": ["Focus on what YOU took.", "Not how many remain in the pile.", "You have the ones you took away."]},
    {"difficulty": "Hard", "question": "What goes through cities and fields, but never moves?", "answer": "road", "hints": ["Vehicles travel on it.", "It connects places.", "It is paved or dirt."]},
    {"difficulty": "Hard", "question": "I have a golden head and a golden tail, but no body. What am I?", "answer": "coin", "hints": ["It is currency.", "Heads and tails are sides.", "You flip me for decisions."]},
    {"difficulty": "Hard", "question": "What can you keep after giving it to someone?", "answer": "word", "hints": ["You \"give\" it when you speak.", "A promise is related.", "Your word is your bond."]},
    {"difficulty": "Hard", "question": "The more of me you take, the more you leave behind. What am I?", "answer": "footsteps", "hints": ["Walking creates me.", "Each step adds another.", "They show where you walked."]},
    {"difficulty": "Hard", "question": "What has 88 keys but cannot open a single door?", "answer": "piano", "hints": ["It makes music.", "Black and white keys.", "It is an instrument, not a lock opener."]},
    {"difficulty": "Hard", "question": "I am taken from a mine and shut up in a wooden case, from which I am never released, and yet I am used by almost everybody. What am I?", "answer": "pencil lead", "hints": ["Graphite is mined.", "Wood surrounds me.", "Writing uses me."]},
    {"difficulty": "Hard", "question": "What word looks the same upside down and backward?", "answer": "swims", "hints": ["Write it in capital letters.", "Rotate the paper 180 degrees.", "S-W-I-M-S still reads the same."]},
    {"difficulty": "Hard", "question": "A girl has as many brothers as sisters, but each brother has only half as many brothers as sisters. How many brothers and sisters are in the family?", "answer": "4 girls 3 boys", "hints": ["From a girl's view, brothers = sisters.", "From a boy's view, sisters = 2 × brothers.", "Try small numbers: 4 sisters and 3 brothers works."]},
    {"difficulty": "Hard", "question": "What is black when you buy it, red when you use it, and gray when you throw it away?", "answer": "charcoal", "hints": ["It is used in grills or art.", "Heat changes its color.", "Ash is what remains."]},
    {"difficulty": "Hard", "question": "I can be long or short; I can be grown or bought; I can be painted or left bare; I can be round or square. What am I?", "answer": "fingernail", "hints": ["It is part of your body.", "People manicure it.", "It grows at the end of a digit."]},
    {"difficulty": "Hard", "question": "What has a heart that doesn't beat?", "answer": "artichoke", "hints": ["It is a vegetable.", "People eat the \"heart\" of it.", "It is not an animal organ."]},
    {"difficulty": "Hard", "question": "I move without legs, I speak without a mouth, I rise without wings. What am I?", "answer": "smoke", "hints": ["I come from fire.", "I go upward.", "Wind can carry me."]},

    # ===================== HARD — ROBLOX =====================
    {"difficulty": "Hard", "question": "In Adopt Me, which starter pet egg was free for new players for years and hatches into common pets?", "answer": "cracked egg", "hints": ["It looks broken.", "It is the free egg, not a paid one.", "Commons like cats and dogs come from it."]},
    {"difficulty": "Hard", "question": "In Brookhaven, what is the main open-world roleplay town that players live and drive around in called?", "answer": "brookhaven", "hints": ["The game is named after it.", "It is a roleplay city.", "Houses and jobs are there."]},
    {"difficulty": "Hard", "question": "In Blox Fruits, what do you use to reset your fighting style, race, or fruit stats for a price?", "answer": "race reroll", "hints": ["It is related to changing your race.", "NPCs offer this service.", "People often say \"reroll\" for race."]},
    {"difficulty": "Hard", "question": "In Murder Mystery 2, what three roles are assigned each round?", "answer": "murderer sheriff innocent", "hints": ["One kills, one hunts the killer, the rest survive.", "Guns and knives matter.", "Three distinct roles."]},
    {"difficulty": "Hard", "question": "In Tower of Hell, what happens if you fall off a section?", "answer": "restart", "hints": ["There are no checkpoints in classic mode.", "You go back to the beginning.", "The tower is randomized each time."]},
    {"difficulty": "Hard", "question": "In Pet Simulator, what currency do you mainly use to buy eggs and pets in the classic versions?", "answer": "coins", "hints": ["Pets earn them for you.", "They pile up as large numbers.", "Not diamonds in the very first loop."]},
    {"difficulty": "Hard", "question": "In Jailbreak, what vehicle is the classic police car players use to chase criminals?", "answer": "police car", "hints": ["Cops spawn with access to it.", "It has lights and a siren style.", "Criminals prefer other rides."]},
    {"difficulty": "Hard", "question": "In Arsenal, what do you call the final high-kill phase where everyone gets a special weapon?", "answer": "golden knife", "hints": ["It is a melee endgame mode.", "One specific weapon defines it.", "Last players alive often duel with it."]},
    {"difficulty": "Hard", "question": "In Royale High, what campus is known for its castle-like school and trading plaza culture?", "answer": "royale high", "hints": ["It is the name of the game/school.", "Players roleplay as students.", "Trading accessories is huge there."]},
    {"difficulty": "Hard", "question": "In Doors, what entity is famous for rushing down the hallway and forcing you to hide in a closet?", "answer": "rush", "hints": ["Lights flicker before it comes.", "Hiding is the main counter.", "Its name means to move fast."]},
    {"difficulty": "Hard", "question": "In Piggy, what is the name of the main antagonistic pig character players flee from in Book 1?", "answer": "piggy", "hints": ["The game is named after this character.", "She wears a pig mask style design.", "Chapter maps revolve around escaping her."]},
    {"difficulty": "Hard", "question": "In BedWars (Roblox), what resource is primarily mined to buy better gear at the item shop?", "answer": "iron", "hints": ["Generators produce it.", "It is the basic metal currency.", "Emeralds and diamonds come later."]},
    {"difficulty": "Hard", "question": "In Natural Disaster Survival, what is the main goal each round?", "answer": "survive", "hints": ["Disasters hit the island.", "You do not need to fight.", "Stay alive until the round ends."]},
    {"difficulty": "Hard", "question": "In Build a Boat for Treasure, what do you ride down the river toward?", "answer": "treasure", "hints": ["It is in the game's title.", "Your boat carries you there.", "Stages get harder along the way."]},
    {"difficulty": "Hard", "question": "In Bee Swarm Simulator, what do you collect from flowers to progress?", "answer": "pollen", "hints": ["Bees convert it.", "It becomes honey.", "Fields of flowers are full of it."]},
    {"difficulty": "Hard", "question": "In Da Hood, what type of game is it primarily known as?", "answer": "roleplay", "hints": ["Street culture and fighting.", "Players create characters and stories.", "It is an urban open-world experience."]},
    {"difficulty": "Hard", "question": "In Phantom Forces, what genre best describes the gameplay?", "answer": "fps", "hints": ["First-person view.", "Guns and objectives.", "Similar to classic military shooters."]},
    {"difficulty": "Hard", "question": "In Grow a Garden, what do players mainly plant and harvest?", "answer": "crops", "hints": ["It is a farming-style experience.", "Seeds grow over time.", "You sell what you grow."]},
    {"difficulty": "Hard", "question": "In Fisch, what is the core gameplay loop?", "answer": "fishing", "hints": ["You use a rod.", "Different biomes have different catches.", "Rare fish are the goal."]},
    {"difficulty": "Hard", "question": "In Steal a Brainrot, what are players trying to collect or steal?", "answer": "brainrot", "hints": ["It is in the game's title.", "Meme-style collectibles.", "The name is the objective."]},
    {"difficulty": "Hard", "question": "In Anime Fighting Simulator or similar anime fighters, what do players usually train to increase?", "answer": "stats", "hints": ["Strength, durability, speed, etc.", "Training zones raise them.", "Combat depends on them."]},
    {"difficulty": "Hard", "question": "In Brookhaven RP, what do players commonly buy or claim to live in?", "answer": "house", "hints": ["Roleplay homes.", "Some are free, some cost.", "Families and roommates share them."]},
    {"difficulty": "Hard", "question": "In MM2, what weapon does the Sheriff start with?", "answer": "gun", "hints": ["It shoots the Murderer.", "Innocent players can pick it up if the Sheriff dies.", "One shot is the classic rule in many rounds."]},
    {"difficulty": "Hard", "question": "In Tower of Hell, who creates the sections that make up each tower?", "answer": "community", "hints": ["Players submit them.", "The game randomizes a stack of them.", "Not only the developers build every piece."]},
    {"difficulty": "Hard", "question": "In Blox Fruits, fruits are inspired by which famous anime power system?", "answer": "devil fruits", "hints": ["One Piece.", "Eating one gives powers.", "You cannot swim after eating one in the source material."]},
    {"difficulty": "Hard", "question": "In Adopt Me, what flying pet type is generally more valuable than walk-only pets of the same rarity?", "answer": "flyable", "hints": ["It has wings or flight.", "Trading values care about this potion.", "Rideable is the other common potion."]},
    {"difficulty": "Hard", "question": "In Jailbreak, what large crime involves breaking into a vault and escaping with bags?", "answer": "bank robbery", "hints": ["It is a building in the city.", "Police respond quickly.", "One of the classic robberies."]},
    {"difficulty": "Hard", "question": "In Doors, what number of doors are you trying to reach in a standard run?", "answer": "100", "hints": ["It is a round number.", "The hotel has many rooms.", "Door one hundred is the classic goal."]},
    {"difficulty": "Hard", "question": "In Pet Simulator X, what huge endgame currency or area vibe involves \"huge\" pets?", "answer": "huge", "hints": ["Pet size category.", "They are much larger than normal pets.", "Collectors chase them."]},
    {"difficulty": "Hard", "question": "In Roblox overall, what language is used to script most experiences?", "answer": "luau", "hints": ["It started as Lua.", "Roblox's version has a specific name.", "Developers write client and server scripts in it."]},
    {"difficulty": "Hard", "question": "In Pressure (Roblox horror), you descend through what kind of facility while avoiding entities?", "answer": "underwater", "hints": ["It is deep below.", "Hadals and rooms await.", "Think oceanic complex."]},
    {"difficulty": "Hard", "question": "In Blade Ball, what do you do to the ball to avoid being eliminated?", "answer": "deflect", "hints": ["Click or tap at the right time.", "The ball curves toward players.", "Blocking or hitting it away saves you."]},
    {"difficulty": "Hard", "question": "In Livetopia, the game is best described as what genre?", "answer": "roleplay", "hints": ["Jobs, homes, and social play.", "Similar to Brookhaven-style servers.", "Players act out daily life."]},
    {"difficulty": "Hard", "question": "In Muscle Legends, what do players train to increase by lifting and fighting?", "answer": "strength", "hints": ["It is a power-progress game.", "Stats go up into huge numbers.", "Fights depend on this main stat."]},
    {"difficulty": "Hard", "question": "In Work at a Pizza Place, what is the main job location?", "answer": "pizza place", "hints": ["It is in the title.", "You cook and deliver.", "Manager and employee roles exist."]},
    {"difficulty": "Hard", "question": "In Flee the Facility, what are the survivors trying to do before the beast catches them?", "answer": "escape", "hints": ["Hack computers.", "Open exit doors.", "The title tells you the goal."]},
    {"difficulty": "Hard", "question": "In Rainbow Friends, what are the colorful creatures hunting the players?", "answer": "friends", "hints": ["Each has a color and name.", "Blue, Green, Orange, etc.", "The game title names them."]},
    {"difficulty": "Hard", "question": "In Sol's RNG, what do players mainly stand around waiting for?", "answer": "auras", "hints": ["Rare visual rolls.", "RNG is in the title.", "Different rarities pop above your head."]},
    {"difficulty": "Hard", "question": "In Combat Warriors, the combat is primarily what style?", "answer": "melee", "hints": ["Swords and close range.", "Blocking and combos matter.", "Not primarily a gun game."]},
    {"difficulty": "Hard", "question": "In Driving Empire, what do players collect and race?", "answer": "cars", "hints": ["Vehicles are the focus.", "Highways and tracks.", "Tuning and speed matter."]},
]


# ---------------------------------------------------------------------------
# Riddle system: curated bank + procedural generator with >500,000,000 uniques.
# ---------------------------------------------------------------------------
# Theoretical unique space (seeds 0 .. RIDDLE_UNIVERSE_SIZE-1). Each seed maps
# to one deterministic riddle so the same seed never produces two different
# puzzles, and the pool is far larger than a server will ever exhaust.
RIDDLE_UNIVERSE_SIZE = 500_000_000

_RIDDLE_ANIMALS = (
    "cat", "dog", "bird", "fish", "lion", "tiger", "bear", "wolf", "fox", "owl",
    "eagle", "shark", "whale", "frog", "snake", "mouse", "horse", "cow", "pig",
    "sheep", "goat", "duck", "goose", "crab", "seal", "deer", "moose", "hare",
    "crow", "dove", "ant", "bee", "crab", "eel", "bat", "rat", "hen", "ram",
)
_RIDDLE_OBJECTS = (
    "book", "lamp", "coin", "key", "door", "map", "cup", "box", "ring", "clock",
    "chair", "table", "phone", "pen", "bag", "hat", "shoe", "ball", "rope", "mirror",
    "candle", "bottle", "brush", "comb", "spoon", "fork", "plate", "bowl", "towel",
    "pillow", "blanket", "window", "fence", "bridge", "boat", "train", "plane", "bike",
)
_RIDDLE_PLACES = (
    "forest", "river", "ocean", "mountain", "desert", "cave", "island", "valley",
    "city", "village", "castle", "garden", "library", "kitchen", "basement", "attic",
    "beach", "bridge", "tunnel", "station", "market", "tower", "harbor", "meadow",
)
_RIDDLE_COLORS = (
    "red", "blue", "green", "yellow", "black", "white", "purple", "orange", "pink",
    "brown", "silver", "gold", "gray", "cyan", "magenta", "teal", "navy", "crimson",
)
_RIDDLE_BODY = (
    "hand", "foot", "eye", "ear", "nose", "mouth", "head", "arm", "leg", "finger",
    "thumb", "tooth", "tongue", "heart", "back", "knee", "elbow", "shoulder",
)
_RIDDLE_ACTIONS = (
    "run", "jump", "sleep", "eat", "sing", "dance", "fly", "swim", "hide", "climb",
    "write", "read", "cook", "build", "paint", "count", "listen", "watch", "wait",
)
_RIDDLE_LETTERS = "abcdefghijklmnopqrstuvwxyz"

# Curated deck first; procedural fills forever after.
_galaxy_riddle_deck = []
_galaxy_riddle_last = None
_galaxy_riddle_used_seeds = set()


def _riddle_difficulty_from_seed(seed: int) -> str:
    bucket = seed % 10
    if bucket < 4:
        return "Easy"
    if bucket < 8:
        return "Medium"
    return "Hard"


def _generate_procedural_riddle(seed: int) -> dict:
    """Deterministic riddle for a seed in [0, RIDDLE_UNIVERSE_SIZE)."""
    seed = int(seed) % RIDDLE_UNIVERSE_SIZE
    rng = random.Random(seed)
    family = seed % 16
    difficulty = _riddle_difficulty_from_seed(seed)

    if family == 0:
        # Number: double + add
        answer = rng.randint(2, 80)
        add = rng.randint(1, 40)
        result = answer * 2 + add
        q = f"I am a whole number. Double me and add {add}, and you get {result}. What number am I?"
        hints = [
            f"Start from {result} and reverse the steps.",
            f"Subtract {add}, then divide by 2.",
            f"The answer is between {max(1, answer-5)} and {answer+5}.",
        ]
        return {"difficulty": difficulty, "question": q, "answer": str(answer), "hints": hints, "seed": seed}

    if family == 1:
        answer = rng.randint(3, 60)
        mult = rng.choice([3, 4, 5, 6, 7, 8, 9])
        sub = rng.randint(1, 25)
        result = answer * mult - sub
        q = f"I am a whole number. Multiply me by {mult} and subtract {sub}, and you get {result}. What number am I?"
        hints = [
            f"Add {sub} to {result} first.",
            f"Then divide by {mult}.",
            f"The answer is a whole number near {answer}.",
        ]
        return {"difficulty": difficulty, "question": q, "answer": str(answer), "hints": hints, "seed": seed}

    if family == 2:
        a = rng.randint(2, 40)
        b = rng.randint(2, 40)
        if a == b:
            b = a + rng.randint(1, 9)
        op = rng.choice(["sum", "difference", "product"])
        if op == "sum":
            result = a + b
            q = f"Two whole numbers add up to {result}. One of them is {a}. What is the other?"
            answer = b
            hints = [f"Take {result} minus {a}.", "It's simple subtraction.", f"Answer is {b}."]
        elif op == "difference":
            hi, lo = max(a, b), min(a, b)
            result = hi - lo
            q = f"The difference between two whole numbers is {result}. The larger number is {hi}. What is the smaller number?"
            answer = lo
            hints = [f"Subtract {result} from {hi}.", "Larger minus difference.", f"Answer is {lo}."]
        else:
            result = a * b
            q = f"Two whole numbers multiply to {result}. One of them is {a}. What is the other?"
            answer = b
            hints = [f"Divide {result} by {a}.", "It's exact division.", f"Answer is {b}."]
        return {"difficulty": difficulty, "question": q, "answer": str(answer), "hints": hints[:3], "seed": seed}

    if family == 3:
        word = rng.choice(_RIDDLE_OBJECTS + _RIDDLE_ANIMALS)
        letter = rng.choice(list(dict.fromkeys(word)))  # letter that appears in the word
        count = word.count(letter)
        q = f"How many times does the letter **{letter.upper()}** appear in the word **{word.upper()}**?"
        hints = [
            f"Spell it out: {'-'.join(word.upper())}.",
            f"Count only the letter {letter.upper()}.",
            f"The total is {count}.",
        ]
        return {"difficulty": "Easy", "question": q, "answer": str(count), "hints": hints, "seed": seed}

    if family == 4:
        word = rng.choice(_RIDDLE_OBJECTS + _RIDDLE_ANIMALS + _RIDDLE_PLACES)
        q = f"How many letters are in the word **{word.upper()}**?"
        answer = len(word)
        hints = [
            f"Count each letter in {word}.",
            "Don't count spaces — there are none.",
            f"The length is {answer}.",
        ]
        return {"difficulty": "Easy", "question": q, "answer": str(answer), "hints": hints, "seed": seed}

    if family == 5:
        n = rng.randint(2, 12)
        item = rng.choice(_RIDDLE_OBJECTS)
        place = rng.choice(_RIDDLE_PLACES)
        q = (
            f"There are {n} {item}s in a {place}. You take away {max(1, n // 2)}. "
            f"How many {item}s do you have?"
        )
        answer = max(1, n // 2)
        hints = [
            "Read carefully — how many did YOU take?",
            f"You took {answer} of them.",
            f"The answer is {answer}, not what's left behind.",
        ]
        return {"difficulty": difficulty, "question": q, "answer": str(answer), "hints": hints, "seed": seed}

    if family == 6:
        color = rng.choice(_RIDDLE_COLORS)
        animal = rng.choice(_RIDDLE_ANIMALS)
        place = rng.choice(_RIDDLE_PLACES)
        # Classic "what color is the ..." logic joke variants
        variants = [
            (
                f"A {color} {animal} is stuck in a pure white {place} with no windows and only one door painted {color}. "
                f"What color is the {animal}?",
                color,
                [f"It was described as a {color} {animal}.", "Don't overthink the room.", f"The answer is {color}."],
            ),
            (
                f"Everything in a house is {color}. The walls, the carpet, the furniture — all {color}. "
                f"What color is the staircase?",
                color,
                ["Everything in the house is that color.", "Including the staircase.", f"It's {color}."],
            ),
        ]
        q, answer, hints = rng.choice(variants)
        return {"difficulty": difficulty, "question": q, "answer": answer, "hints": hints, "seed": seed}

    if family == 7:
        # Sequence next number
        start = rng.randint(1, 20)
        step = rng.randint(2, 9)
        seq = [start + i * step for i in range(4)]
        answer = start + 4 * step
        q = f"What comes next in this sequence: {', '.join(str(x) for x in seq)}, … ?"
        hints = [
            f"Each step adds the same amount.",
            f"The gap between numbers is {step}.",
            f"Next is {answer}.",
        ]
        return {"difficulty": difficulty, "question": q, "answer": str(answer), "hints": hints, "seed": seed}

    if family == 8:
        # Reverse spelling
        word = rng.choice(_RIDDLE_OBJECTS + _RIDDLE_ANIMALS)
        q = f"What word is **{word[::-1]}** when spelled backward?"
        hints = [
            "Read the scrambled letters from right to left.",
            f"It starts with **{word[0].upper()}**.",
            f"The word is {word}.",
        ]
        return {"difficulty": difficulty, "question": q, "answer": word, "hints": hints, "seed": seed}

    if family == 9:
        a = rng.randint(1, 15)
        b = rng.randint(1, 15)
        c = rng.randint(1, 15)
        result = a + b * c  # order of operations
        q = f"What is {a} + {b} × {c}? (Use normal math order of operations.)"
        hints = [
            "Multiply before you add.",
            f"First compute {b} × {c}.",
            f"The total is {result}.",
        ]
        return {"difficulty": difficulty, "question": q, "answer": str(result), "hints": hints, "seed": seed}

    if family == 10:
        body = rng.choice(_RIDDLE_BODY)
        action = rng.choice(_RIDDLE_ACTIONS)
        obj = rng.choice(_RIDDLE_OBJECTS)
        templates = [
            (
                f"I have a {body} but I never {action}. I am related to a {obj}. What am I?",
                obj,
                [f"Think about a {obj}.", f"It can have a '{body}' in a figurative way.", f"Answer: {obj}."],
            ),
            (
                f"You can {action} with me, and I'm often near a {obj}. What am I?",
                obj,
                [f"Common object: {obj}.", "Everyday item.", f"Answer: {obj}."],
            ),
        ]
        q, answer, hints = templates[seed % len(templates)]
        return {"difficulty": difficulty, "question": q, "answer": answer, "hints": hints, "seed": seed}

    if family == 11:
        # Clock / time arithmetic
        h = rng.randint(1, 11)
        m = rng.choice([0, 15, 30, 45])
        add_h = rng.randint(1, 5)
        total_m = h * 60 + m + add_h * 60
        nh, nm = (total_m // 60) % 12, total_m % 60
        if nh == 0:
            nh = 12
        answer = f"{nh}:{nm:02d}"
        q = f"A clock shows {h}:{m:02d}. What time will it show in {add_h} hour{'s' if add_h != 1 else ''}?"
        hints = [
            f"Add {add_h} hours to {h}:{m:02d}.",
            "Stay on a 12-hour clock face.",
            f"Answer format like {answer}.",
        ]
        return {"difficulty": difficulty, "question": q, "answer": answer, "hints": hints, "seed": seed}

    if family == 12:
        n = rng.randint(5, 30)
        q = f"I am an odd number. Take away one letter and I become even. What number am I?"
        # Classic is SEVEN -> even; keep classic sometimes, else number-word play is hard
        # Use classic with high probability via seed, else "nine" doesn't work. Stick to seven.
        answer = "seven"
        hints = [
            "Think of the spelling of a number.",
            "Remove the letter 's'.",
            "S-E-V-E-N without S is EVEN.",
        ]
        # vary the prompt slightly so seeds differ
        if seed % 3 == 0:
            q = "Which odd number becomes even when you remove one letter from its spelling?"
        return {"difficulty": "Medium", "question": q, "answer": answer, "hints": hints, "seed": seed}

    if family == 13:
        x = rng.randint(2, 20)
        y = rng.randint(2, 20)
        z = x * y
        q = f"If {x} workers can finish a job in {y} hours, how many worker-hours is the job in total?"
        hints = [
            "Multiply workers by hours.",
            f"{x} × {y}.",
            f"Total is {z}.",
        ]
        return {"difficulty": difficulty, "question": q, "answer": str(z), "hints": hints, "seed": seed}

    if family == 14:
        word = rng.choice(_RIDDLE_OBJECTS + _RIDDLE_ANIMALS + _RIDDLE_PLACES)
        first = word[0]
        q = f"I am a common English word for something you know. I start with **{first.upper()}** and I have {len(word)} letters. One correct answer is a {word}. What word am I thinking of?"
        hints = [
            f"It starts with {first.upper()}.",
            f"It has {len(word)} letters.",
            f"The answer is {word}.",
        ]
        return {"difficulty": difficulty, "question": q, "answer": word, "hints": hints, "seed": seed}

    # family 15 — age / relation arithmetic
    child = rng.randint(5, 15)
    parent = child + rng.randint(20, 35)
    q = f"A parent is {parent - child} years older than their child. The child is {child}. How old is the parent?"
    answer = parent
    hints = [
        f"Add {parent - child} to {child}.",
        "Parent age = child age + difference.",
        f"The parent is {parent}.",
    ]
    return {"difficulty": difficulty, "question": q, "answer": str(answer), "hints": hints, "seed": seed}


def _riddle_fingerprint(question: dict) -> str:
    """Stable id for a riddle so the same prompt is not repeated soon."""
    q = str(question.get("question") or "").strip().casefold()
    a = str(question.get("answer") or "").strip().casefold()
    return f"{q}||{a}"


def _riddle_recently_used(guild_id: int, fingerprint: str, *, within_seconds: int = 60 * 60 * 24 * 21) -> bool:
    """True if this riddle was used in this guild within the window (default 21 days)."""
    if guild_id is None:
        return bool(_galaxy_riddle_last and _riddle_fingerprint(_galaxy_riddle_last) == fingerprint)
    cutoff = time.time() - within_seconds
    row = db.execute(
        "SELECT 1 FROM riddle_history WHERE guild_id=? AND fingerprint=? AND used_at>=? LIMIT 1",
        (int(guild_id), fingerprint, cutoff),
    ).fetchone()
    return row is not None


def _mark_riddle_used(guild_id: int, question: dict) -> None:
    fp = _riddle_fingerprint(question)
    try:
        db.execute(
            "INSERT INTO riddle_history(guild_id, fingerprint, question, answer, difficulty, used_at) VALUES(?,?,?,?,?,?)",
            (
                int(guild_id or 0),
                fp,
                str(question.get("question") or "")[:500],
                str(question.get("answer") or "")[:120],
                str(question.get("difficulty") or ""),
                time.time(),
            ),
        )
        # Keep the table from growing forever: drop rows older than 60 days.
        db.execute("DELETE FROM riddle_history WHERE used_at < ?", (time.time() - 60 * 86400,))
        db.commit()
    except Exception:
        logger.exception("Could not record riddle history")


def _draw_galaxy_riddle(guild_id: int = None):
    """Prefer unused curated riddles (hard-heavy), then procedural. Avoid recent repeats."""
    global _galaxy_riddle_deck, _galaxy_riddle_last

    def _accept(q: dict) -> bool:
        if not q:
            return False
        fp = _riddle_fingerprint(q)
        if guild_id is not None and _riddle_recently_used(guild_id, fp):
            return False
        # Also skip exact same as the very last one shown (any guild / process).
        if _galaxy_riddle_last and _riddle_fingerprint(_galaxy_riddle_last) == fp:
            return False
        return True

    # Rebuild deck when empty: shuffle with Hard riddles weighted more often.
    if not _galaxy_riddle_deck:
        hard = [q for q in GALAXY_QUESTIONS if str(q.get("difficulty", "")).lower() == "hard"]
        medium = [q for q in GALAXY_QUESTIONS if str(q.get("difficulty", "")).lower() == "medium"]
        easy = [q for q in GALAXY_QUESTIONS if str(q.get("difficulty", "")).lower() == "easy"]
        # Weight: ~55% hard, 30% medium, 15% easy by repeating hard entries in the pool.
        weighted = hard * 3 + medium * 2 + easy
        random.shuffle(weighted)
        _galaxy_riddle_deck = [dict(q) for q in weighted]

    # Try curated deck first, skipping recently used.
    attempts = len(_galaxy_riddle_deck) + 8
    while _galaxy_riddle_deck and attempts > 0:
        attempts -= 1
        question = _galaxy_riddle_deck.pop()
        if _accept(question):
            _galaxy_riddle_last = question
            if guild_id is not None:
                _mark_riddle_used(guild_id, question)
            return question

    # Deck exhausted or all recent — try a random curated that is still fresh.
    shuffled = list(GALAXY_QUESTIONS)
    random.shuffle(shuffled)
    # Prefer hard when scanning the full bank.
    shuffled.sort(key=lambda q: 0 if str(q.get("difficulty", "")).lower() == "hard" else 1)
    for question in shuffled:
        q = dict(question)
        if _accept(q):
            _galaxy_riddle_last = q
            if guild_id is not None:
                _mark_riddle_used(guild_id, q)
            return q

    # Procedural fallback with unused seeds (harder bias via seed difficulty helper).
    for _ in range(48):
        # Bias seeds toward hard buckets (seed % 10 >= 8 is Hard in the generator).
        if random.random() < 0.55:
            seed = random.randrange(RIDDLE_UNIVERSE_SIZE // 10) * 10 + random.choice([8, 9])
        else:
            seed = random.randrange(RIDDLE_UNIVERSE_SIZE)
        if seed in _galaxy_riddle_used_seeds:
            continue
        _galaxy_riddle_used_seeds.add(seed)
        if len(_galaxy_riddle_used_seeds) > 50000:
            _galaxy_riddle_used_seeds.clear()
        question = _generate_procedural_riddle(seed)
        if _accept(question):
            _galaxy_riddle_last = question
            if guild_id is not None:
                _mark_riddle_used(guild_id, question)
            return question

    # Absolute last resort.
    seed = random.randrange(RIDDLE_UNIVERSE_SIZE)
    question = _generate_procedural_riddle(seed)
    _galaxy_riddle_last = question
    if guild_id is not None:
        _mark_riddle_used(guild_id, question)
    return question




async def _fuzzy_member(guild, text):
    """Find a member by a partial name: exact -> starts with -> contains, over nickname, display
    name and username. Returns one Member, or None if nothing matches. Raises BadArgument when
    several people match equally well (so a mod action never lands on the wrong person)."""
    needle = re.sub(r"^[@]+", "", (text or "").strip()).casefold()
    if not needle or guild is None:
        return None

    def names(m):
        return [n.casefold() for n in (m.nick, m.display_name, m.global_name, m.name) if n]

    pool = [m for m in guild.members if not m.bot or True]
    if len(pool) < 2 or guild.member_count and len(pool) < guild.member_count * 0.5:
        try:  # cache looks incomplete: ask Discord for prefix matches too
            found = await guild.query_members(needle, limit=10, cache=True)
            pool = list({m.id: m for m in list(pool) + list(found)}.values())
        except Exception:
            pass
    for tier in (
        lambda ns: needle in ns,                              # exact
        lambda ns: any(n.startswith(needle) for n in ns),     # starts with
        lambda ns: any(needle in n for n in ns),              # contains
    ):
        hits = [m for m in pool if tier(names(m))]
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            shown = ", ".join(f"{m.display_name} (`{m.id}`)" for m in hits[:5])
            raise commands.BadArgument(f"Multiple members match '{text}': {shown}. Use a mention or ID.")
    return None


async def resolve_member_arg(ctx, raw_value):
    """Resolve a discord.Member from a mention, raw user ID, or display/username string."""
    if isinstance(raw_value, discord.Member):
        return raw_value
    converter = commands.MemberConverter()
    try:
        return await converter.convert(ctx, str(raw_value))
    except commands.BadArgument:
        cleaned = re.sub(r"^[<@!]+|[>]+$", "", str(raw_value).strip())
        if cleaned.isdigit():
            uid = int(cleaned)
            member = ctx.guild.get_member(uid) if ctx.guild else None
            if member is not None:
                return member
            if ctx.guild:
                try:
                    return await ctx.guild.fetch_member(uid)
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    pass
        elif ctx.guild is not None:
            guess = await _fuzzy_member(ctx.guild, str(raw_value))
            if guess is not None:
                return guess
        raise commands.BadArgument(f"Member '{raw_value}' not found.")


async def resolve_user_arg(ctx, raw_value):
    """Resolve a discord.User (or Member) from a mention, raw user ID, or username."""
    if isinstance(raw_value, (discord.Member, discord.User)):
        return raw_value
    converter = commands.UserConverter()
    try:
        return await converter.convert(ctx, str(raw_value))
    except commands.BadArgument:
        cleaned = re.sub(r"^[<@!]+|[>]+$", "", str(raw_value).strip())
        if cleaned.isdigit():
            uid = int(cleaned)
            member = ctx.guild.get_member(uid) if ctx.guild else None
            if member is not None:
                return member
            user = bot.get_user(uid)
            if user is not None:
                return user
            try:
                return await bot.fetch_user(uid)
            except (discord.NotFound, discord.HTTPException):
                pass
        elif ctx.guild is not None:
            guess = await _fuzzy_member(ctx.guild, str(raw_value))
            if guess is not None:
                return guess
        raise commands.BadArgument(f"User '{raw_value}' not found.")


class FlexibleMember(commands.Converter):
    async def convert(self, ctx, argument):
        return await resolve_member_arg(ctx, argument)


class FlexibleUser(commands.Converter):
    async def convert(self, ctx, argument):
        return await resolve_user_arg(ctx, argument)


def member_role_ids(member):
    return {role.id for role in getattr(member, "roles", [])}


def has_any_role(member, role_ids):
    return bool(member_role_ids(member) & role_ids)


def has_perm1(member):
    return (member.id in SPECIAL_USERS or member.guild_permissions.administrator
            or member.id == member.guild.owner_id or has_staff_rank(member, 1))


def has_ban(member):
    # Special users bypass command permission levels; Discord hierarchy and bot
    # permissions still apply to the actual ban operation.
    return (member.id in SPECIAL_USERS or member.guild_permissions.administrator
            or member.id == member.guild.owner_id or has_staff_rank(member, 4)
            or member.id in BAN_USER_ALLOWLIST)


def has_admin_actions(member):
    return (member.id in SPECIAL_USERS or member.guild_permissions.administrator
            or member.id == member.guild.owner_id or has_staff_rank(member, 3)
            or member.id in KICK_USER_ALLOWLIST)


def has_owner_actions(member):
    return (member.id in SPECIAL_USERS or member.guild_permissions.administrator
            or member.id == member.guild.owner_id or has_any_role(member, BLACKLIST_ROLE_IDS)
            or member.id in BLACKLIST_USER_ALLOWLIST)


def require_perm1():
    async def predicate(ctx):
        return has_perm1(ctx.author)
    return commands.check(predicate)


def antiraid_enabled(guild_id):
    row = db.execute("SELECT antiraid FROM settings WHERE guild_id=?", (guild_id,)).fetchone()
    return True if row is None else bool(row[0])


def set_antiraid(guild_id, enabled):
    db.execute(
        "INSERT INTO settings(guild_id, antiraid) VALUES(?, ?) "
        "ON CONFLICT(guild_id) DO UPDATE SET antiraid=excluded.antiraid",
        (guild_id, int(enabled)),
    )
    db.commit()


def configured_guild_channel_id(guild, mapping, fallback_id):
    # A configured channel must belong to this guild; never post into another server.
    return mapping.get(guild.id, fallback_id)


async def fetch_guild_text_channel(guild, channel_id):
    if not channel_id:
        return None
    channel = guild.get_channel(channel_id)
    if channel is not None:
        return channel
    try:
        channel = await guild.fetch_channel(channel_id)
    except (discord.NotFound, discord.Forbidden, discord.HTTPException):
        return None
    return channel if getattr(channel, "guild", None) and channel.guild.id == guild.id else None


async def send_mod_log(guild, text):
    """Send a staff/audit log to the configured logging channel.

    Failures are written to the host console so a missing channel or permission
    is diagnosable instead of silently hiding the problem.
    """
    if guild is None:
        return False
    channel_id = configured_guild_channel_id(
        guild, MOD_LOG_CHANNEL_IDS, DEFAULT_MOD_LOG_CHANNEL_ID
    )
    channel = await fetch_guild_text_channel(guild, channel_id)
    if channel is None or not hasattr(channel, "send"):
        logger.warning("Logging channel %s was not found, is not messageable, or is not in guild %s (%s)",
                       channel_id, guild.name, guild.id)
        return False
    try:
        if isinstance(text, discord.Embed):
            emb = text
            if emb.color is None or emb.color.value == 0:
                emb.color = GALAXY_COLOR
            if not emb.footer or not emb.footer.text:
                emb.set_footer(text="GALAXY  ·  STAFF LOG")
            if emb.timestamp is None:
                emb.timestamp = discord.utils.utcnow()
            await channel.send(embed=emb, allowed_mentions=discord.AllowedMentions.none())
        else:
            emb = build_galaxy_embed(
                text,
                title="GALAXY  /  STAFF LOG",
                color=GALAXY_COLOR,
                footer="GALAXY  ·  STAFF LOG",
            )
            await channel.send(embed=emb, allowed_mentions=discord.AllowedMentions.none())
        return True
    except discord.Forbidden:
        logger.error("Missing permission to send logs in #%s (%s), guild %s",
                     getattr(channel, "name", "unknown"), channel_id, guild.id)
    except discord.HTTPException as exc:
        logger.exception("Discord rejected a log message in channel %s: %s", channel_id, exc)
    return False


async def dm_mod_action(target, *, action, moderator, reason=None, guild=None,
                        case_id=None, duration=None, color=None, note=None):
    """DM a user about a moderation action taken against them.

    Shows what was issued, who issued it and the reason. Never raises: returns
    the sent message on success, or None if their DMs are closed / they can't be
    reached. Callers can delete the returned message if the action then fails.
    """
    try:
        user = target
        if not hasattr(user, "send"):  # discord.Object / raw id
            user = await bot.fetch_user(target.id)
        server_name = getattr(guild, "name", None) or "the server"
        embed = discord.Embed(
            title=f"{action}",
            description=f"A moderation action was taken against you in **{discord.utils.escape_markdown(server_name)}**.",
            color=color or WARN_COLOR,
            timestamp=discord.utils.utcnow(),
        )
        embed.add_field(name="Action", value=f"**{action}**", inline=True)
        if duration:
            embed.add_field(name="Duration", value=f"**{duration}**", inline=True)
        if case_id is not None:
            embed.add_field(name="Case", value=f"`#{case_id}`", inline=True)
        mod_name = getattr(moderator, "display_name", None) or str(moderator)
        mod_id = getattr(moderator, "id", None)
        embed.add_field(
            name="Issued by",
            value=f"{discord.utils.escape_markdown(mod_name)}" + (f" (`{mod_id}`)" if mod_id else ""),
            inline=True,
        )
        safe_reason = discord.utils.escape_markdown(
            discord.utils.escape_mentions(str(reason or "No reason provided"))
        )
        embed.add_field(name="Reason", value=safe_reason[:1024], inline=False)
        if note:
            embed.add_field(name="Note", value=str(note)[:1024], inline=False)
        embed.set_footer(text="Steal A Galacticrot  ·  moderation")
        return await user.send(embed=embed)
    except (discord.Forbidden, discord.HTTPException, discord.NotFound):
        return None
    except Exception:
        logger.exception("Unexpected error while DMing moderation notice")
        return None


def dm_status_field(dm_msg):
    """Extra-field tuple for the staff panel showing whether the DM went out."""
    return ("User notified", "✅ DM sent" if dm_msg else "⚠️ Couldn't DM (DMs closed)", True)


async def _undo_dm(dm_msg):
    """Remove a pre-sent DM when the action it announced ended up failing."""
    if dm_msg:
        try:
            await dm_msg.delete()
        except (discord.HTTPException, discord.Forbidden):
            pass


async def send_strike_log(guild, text):
    """Send staff-strike audit entries to the configured strike-log channel."""
    if guild is None:
        return None
    channel_id = STRIKE_LOG_CHANNEL_ID
    channel = await fetch_guild_text_channel(guild, channel_id)
    if channel is None or not hasattr(channel, "send"):
        logger.warning("Strike logging channel %s is unavailable in guild %s (%s)", channel_id, guild.name, guild.id)
        return None
    try:
        if isinstance(text, discord.Embed):
            emb = text
            if emb.color is None or emb.color.value == 0:
                emb.color = GALAXY_COLOR
            if not emb.footer or not emb.footer.text:
                emb.set_footer(text="GALAXY  ·  STAFF AUDIT")
            if emb.timestamp is None:
                emb.timestamp = discord.utils.utcnow()
            return await channel.send(embed=emb, allowed_mentions=discord.AllowedMentions.none())
        emb = build_galaxy_embed(
            text,
            title="GALAXY  /  STAFF AUDIT",
            color=GALAXY_COLOR,
            footer="GALAXY  ·  STAFF AUDIT",
        )
        return await channel.send(embed=emb, allowed_mentions=discord.AllowedMentions.none())
    except discord.Forbidden:
        logger.error("Missing permission to send strike logs in channel %s", channel_id)
    except discord.HTTPException as exc:
        logger.exception("Discord rejected strike log in channel %s: %s", channel_id, exc)
    return None


@bot.before_invoke
async def log_command_usage(ctx):
    """Send command receipts to the configured staff log channel only."""
    if not ctx.guild:
        return

    command_text = discord.utils.escape_markdown((ctx.message.content or "")[:900])
    panel = discord.Embed(
        title="GALAXY  /  COMMAND",
        description=(
            f"**{discord.utils.escape_markdown(ctx.command.qualified_name if ctx.command else 'command')}** "
            "was run.\n\n"
            f"```{command_text[:900]}```"
        ),
        color=GALAXY_COLOR,
        timestamp=discord.utils.utcnow(),
    )
    panel.add_field(name="Used by", value=f"{ctx.author.mention}  ·  `{ctx.author.id}`", inline=True)
    panel.add_field(name="Channel", value=f"{ctx.channel.mention}", inline=True)
    if ctx.message.reference and ctx.message.reference.message_id:
        panel.add_field(name="Reply target", value=f"`{ctx.message.reference.message_id}`", inline=True)
    panel.set_footer(text="GALAXY  ·  COMMAND RECORD")

    # Dispatch command receipt asynchronously so commands respond instantaneously.
    asyncio.create_task(send_mod_log(ctx.guild, panel))


async def refresh_invites(guild):
    try:
        invite_cache[guild.id] = {inv.code: inv.uses for inv in await guild.invites()}
    except (discord.Forbidden, discord.HTTPException):
        invite_cache[guild.id] = {}


async def get_inviter_text(guild):
    try:
        before = invite_cache.get(guild.id, {})
        current = await guild.invites()
        used = next((inv for inv in current if (inv.uses or 0) > before.get(inv.code, 0)), None)
        invite_cache[guild.id] = {inv.code: inv.uses for inv in current}
        if used and used.inviter:
            return f"Invited by {used.inviter.mention} using `{used.code}`."
        return "Invite could not be determined."
    except (discord.Forbidden, discord.HTTPException):
        return "Invite could not be determined (the bot may need Manage Server to inspect invites)."


# #############################################################################
#  CONSOLE COMMANDS (type these in the Wispbyte console)
#    say <channel_id> <message>   -> bot posts <message> in that channel
#    <channel_id> +<command>      -> runs a bot command (e.g. 123 +snipe) there
#  The message is sent as plain text from the bot only; nothing says who sent it.
#  Type \n inside the message for a new line.
# #############################################################################
async def _console_run_command(raw_channel_id, command_text):
    """<channel_id> +<command>  e.g.  123456789 +snipe
    Runs a normal bot command as if a bot-owner (special user) typed it in that
    channel. The output goes to that channel. The '+' prefix is optional."""
    import copy
    raw_id = raw_channel_id.strip("<#>")
    if not raw_id.isdigit():
        print("Channel ID must be a number. Usage: <channel_id> +<command>", flush=True)
        return
    channel = bot.get_channel(int(raw_id))
    if channel is None or getattr(channel, "guild", None) is None:
        print(f"Can't find server channel {raw_id}.", flush=True)
        return
    guild = channel.guild

    # Pick who the command runs as: first special user in this server, else the owner.
    actor = None
    for uid in [1532561566271017009] + sorted(SPECIAL_USERS):
        if uid in COMMAND_BANNED_USER_IDS:
            continue
        actor = guild.get_member(uid)
        if actor is not None:
            break
    if actor is None:
        actor = guild.get_member(guild.owner_id)
    if actor is None:
        print("Couldn't find a bot-owner member in that server to run it as.", flush=True)
        return

    text = command_text.strip()
    if not text.startswith(PREFIX):
        text = PREFIX + text

    # Borrow the channel's newest message as a template, then swap in our text/author.
    template = None
    try:
        async for m in channel.history(limit=1):
            template = m
    except (discord.Forbidden, discord.HTTPException):
        pass
    if template is None:
        print("The channel needs at least one message in it so I can run a command there.", flush=True)
        return
    fake = copy.copy(template)
    fake.content = text
    fake.author = actor
    # Don't inherit the template message's reply, files or pings.
    fake.reference = None
    fake.attachments = []
    mentioned = [guild.get_member(int(i)) for i in re.findall(r"<@!?(\d+)>", text)]
    fake.mentions = [m for m in mentioned if m is not None]
    fake.role_mentions = []
    try:
        ctx = await bot.get_context(fake)
        if ctx.command is None:
            print(f"No such command: {text}", flush=True)
            return
        await bot.invoke(ctx)
        print(f"Ran {text} in #{getattr(channel, 'name', raw_id)}.", flush=True)
    except Exception as exc:
        logger.exception("Console command failed")
        print(f"Command failed: {exc}", flush=True)


async def _console_command_loop():
    import sys
    import threading
    loop = asyncio.get_running_loop()
    queue = asyncio.Queue()

    # Daemon thread: it must never keep the process alive, otherwise the host
    # can't stop/restart the bot (a blocked non-daemon reader hangs shutdown).
    def _reader():
        try:
            while True:
                text = sys.stdin.readline()
                loop.call_soon_threadsafe(queue.put_nowait, text)
                if text == "":
                    return
        except Exception:
            try:
                loop.call_soon_threadsafe(queue.put_nowait, "")
            except Exception:
                pass

    threading.Thread(target=_reader, daemon=True, name="console-input").start()

    while True:
        line = await queue.get()
        if line == "":          # stdin closed (no console attached)
            return
        line = line.strip()
        if not line:
            continue
        # Some hosts stop a server by typing into the console instead of signalling.
        if line.lower() in ("stop", "^c", "\x03"):
            _exit_now()
        parts = line.split(None, 2)
        first = line.split(None, 1)
        if len(first) == 2 and first[0].strip("<#>").isdigit() and first[1].startswith(PREFIX):
            await _console_run_command(first[0], first[1])
            continue
        if parts[0].lower() not in ("say", "send") or len(parts) < 3:
            print("Usage: say <channel_id> <message>   |   <channel_id> +<command>", flush=True)
            continue
        raw_id = parts[1].strip("<#>")
        if not raw_id.isdigit():
            print("Channel ID must be a number. Usage: say <channel_id> <message>", flush=True)
            continue
        text = parts[2].replace("\\n", "\n")
        channel = bot.get_channel(int(raw_id))
        if channel is None:
            try:
                channel = await bot.fetch_channel(int(raw_id))
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                channel = None
        if channel is None or not hasattr(channel, "send"):
            print(f"Can't find or access channel {raw_id}.", flush=True)
            continue
        try:
            await channel.send(
                text[:2000],
                allowed_mentions=discord.AllowedMentions(users=True, roles=True, everyone=False),
            )
            print(f"Sent to #{getattr(channel, 'name', raw_id)}.", flush=True)
        except (discord.Forbidden, discord.HTTPException) as exc:
            print(f"Couldn't send: {exc}", flush=True)


@bot.event
async def on_ready():
    if not getattr(bot, "_console_loop_started", False):
        bot._console_loop_started = True
        asyncio.create_task(_console_command_loop())
    # Staff strikes expire automatically 15 days after they were issued.
    db.execute(
        f"DELETE FROM staff_strikes WHERE datetime(created_at) <= datetime('now', '-{STAFF_STRIKE_EXPIRE_DAYS} days')"
    )
    db.commit()
    try:
        await bot.change_presence(
            activity=discord.Game(name=BOT_STATUS_TEXT),   # shows as: Playing <BOT_STATUS_TEXT>
            status=discord.Status.online,
        )
    except Exception:
        logger.exception("Could not set bot presence")
    logger.info("Logged in as %s (ID %s) | Prefix: %s | Guilds: %s",
                bot.user, getattr(bot.user, "id", "unknown"), PREFIX, len(bot.guilds))
    # Guild slash sync is instant. Global sync can lag up to ~1 hour and leave
    # old handlers ("application did not respond"). Sync every guild on startup.
    try:
        total = 0
        for g in list(bot.guilds):
            try:
                synced = await bot.tree.sync(guild=g)
                total += len(synced)
                logger.info("Synced %s slash commands to guild %s (%s)", len(synced), g.id, g.name)
            except Exception:
                logger.exception("Guild slash sync failed for %s", getattr(g, "id", "?"))
        # Also push a global copy (propagates slowly; guild sync is what matters)
        try:
            global_synced = await bot.tree.sync()
            logger.info("Global slash sync: %s commands", len(global_synced))
        except Exception:
            logger.exception("Global slash sync failed")
        bot._slash_commands_synced = True
        logger.info("Slash sync done (guild command copies: %s)", total)
    except Exception:
        logger.exception("Could not sync application (slash) commands")
    if not intents.message_content:
        logger.error("Message Content Intent is disabled in code; prefix commands cannot work.")
    logger.info("Prefix commands require Message Content Intent enabled in the Discord Developer Portal.")
    logger.info("Startup diagnostics: discord.py=%s | database=%s | prefix=%r",
                getattr(discord, "__version__", "unknown"), DATABASE_PATH, PREFIX)
    try:
        holders = _safe_coin_totals(db, "WHERE balance > 0")
        logger.info(
            "Galaxy coins intact: %s players holding %s total coins (db=%s)",
            int(holders[0] or 0),
            int(holders[1] or 0),
            os.path.abspath(DATABASE_PATH),
        )
    except Exception:
        logger.exception("Could not read galaxy_coins on startup")
    for guild in bot.guilds:
        await refresh_invites(guild)
        # keep strike roles honest after expiry cleanup
        try:
            user_ids = set()
            for row in db.execute(
                "SELECT DISTINCT user_id FROM staff_strikes WHERE guild_id=?",
                (guild.id,),
            ).fetchall():
                user_ids.add(int(row[0]))
            for role_id in STAFF_STRIKE_LEVEL_ROLE_IDS:
                role = guild.get_role(role_id)
                if role is None:
                    continue
                for m in role.members:
                    user_ids.add(m.id)
            for uid in user_ids:
                await sync_staff_strike_roles(guild, uid)
        except Exception:
            logger.exception("Strike role sync on ready failed for guild %s", guild.id)
        log_channel_id = configured_guild_channel_id(
            guild, MOD_LOG_CHANNEL_IDS, DEFAULT_MOD_LOG_CHANNEL_ID
        )
        log_channel = await fetch_guild_text_channel(guild, log_channel_id)
        if log_channel is None:
            logger.error("Logging channel %s is unavailable in guild %s (%s)",
                          log_channel_id, guild.name, guild.id)
        else:
            perms = log_channel.permissions_for(guild.me)
            if not (perms.view_channel and perms.send_messages):
                logger.error("Bot cannot view/send messages in logging channel %s (%s)",
                             getattr(log_channel, "name", "unknown"), log_channel_id)
            else:
                logger.info("Logging channel ready: #%s (%s) in %s",
                            getattr(log_channel, "name", "unknown"), log_channel_id, guild.name)
    # Staff guidelines panel: post once, then edit in place on later startups.
    if not getattr(bot, "_staff_guidelines_synced", False):
        bot._staff_guidelines_synced = True
        for guild in bot.guilds:
            try:
                await ensure_staff_guidelines_panel(guild)
            except Exception:
                logger.exception("Staff guidelines auto-post failed for guild %s", guild.id)

    if not getattr(bot, "galaxy_game_task", None) or bot.galaxy_game_task.done():
        bot.galaxy_game_task = asyncio.create_task(galaxy_game_scheduler())
    if not getattr(bot, "galaxy_leaderboard_task", None) or bot.galaxy_leaderboard_task.done():
        bot.galaxy_leaderboard_task = asyncio.create_task(galaxy_leaderboard_scheduler())
    if not getattr(bot, "auto_code_task", None) or bot.auto_code_task.done():
        bot.auto_code_task = asyncio.create_task(auto_code_scheduler())
    if not getattr(bot, "tempban_task", None) or bot.tempban_task.done():
        bot.tempban_task = asyncio.create_task(tempban_scheduler())
    # Partnership requirements panel is intentionally not auto-posted on startup.


@bot.event
async def on_guild_join(guild):
    await refresh_invites(guild)


@bot.event
async def on_invite_create(invite):
    await refresh_invites(invite.guild)


@bot.event
async def on_invite_delete(invite):
    await refresh_invites(invite.guild)


async def enforce_blacklist_ban(guild, user, *, event_label="blacklisted user"):
    """Reapply a blacklist ban while its database entry remains active."""
    row = db.execute(
        "SELECT reason FROM blacklist WHERE guild_id=? AND user_id=?",
        (guild.id, user.id),
    ).fetchone()
    if not row:
        return False
    reason = row[0] or "Blacklisted"
    try:
        await guild.ban(discord.Object(id=user.id), reason=f"Persistent blacklist: {reason}")
    except discord.Forbidden:
        logger.error("Missing Ban Members/role hierarchy to re-ban blacklisted user %s", user.id)
        await send_mod_log(guild, f"⚠️ **Blacklist enforcement failed**\nUser ID: `{user.id}`\nThe bot lacks permission or role hierarchy to ban them again.\nReason: {reason}")
        return False
    except discord.HTTPException:
        logger.exception("Failed to re-ban blacklisted user %s", user.id)
        return False
    try:
        await send_mod_log(guild, f"⛔ **Persistent blacklist enforced**\nUser: {user} (`{user.id}`)\nTrigger: {event_label}\nReason: {reason}")
    except Exception:
        logger.exception("Could not send blacklist enforcement log")
    return True


async def _delete_after_delay(msg, delay, member_id=None):
    """Delete a message after `delay` seconds (runs in the background)."""
    try:
        await asyncio.sleep(delay)
        await msg.delete()
    except discord.NotFound:
        pass  # already gone
    except (discord.Forbidden, discord.HTTPException):
        logger.warning("Could not delete join ping %s for member %s", msg.id, member_id)


async def ghost_ping_new_member(member):
    """Mention a new member in key channels so they get notified, then delete
    each ping after JOIN_GHOST_PING_DELETE_DELAY seconds (not instantly).

    Deletes run in the background so the welcome DM isn't held up.
    Returns a list of (channel, label) that were successfully pinged.
    """
    guild = member.guild
    pinged = []
    for channel_id, label in JOIN_GHOST_PING_CHANNELS:
        channel = await fetch_guild_text_channel(guild, channel_id)
        if channel is None or not hasattr(channel, "send"):
            continue
        try:
            msg = await channel.send(
                member.mention,
                allowed_mentions=discord.AllowedMentions(users=[member]),
            )
        except (discord.Forbidden, discord.HTTPException):
            logger.warning(
                "Could not send join ping in channel %s for member %s",
                channel_id, member.id,
            )
            continue
        pinged.append((channel, label))
        asyncio.create_task(_delete_after_delay(msg, JOIN_GHOST_PING_DELETE_DELAY, member.id))
    return pinged


async def dm_join_channel_guide(member, pinged_channels):
    """DM the new member a polished guide of channels they were notified in."""
    guild = member.guild
    server_name = discord.utils.escape_markdown(guild.name)

    if pinged_channels:
        # channel.mention is clickable in DMs for mutual servers
        channel_block = "\n".join(f"› {channel.mention}" for channel, _label in pinged_channels)
        body = (
            f"Welcome to **{server_name}**.\n\n"
            f"I pinged you in a few important places so you can find them fast:\n\n"
            f"{channel_block}\n\n"
            f"Tap a channel above to jump in — or open them from the server list anytime."
        )
        title = "You were pinged in these channels"
    else:
        body = f"Welcome to **{server_name}**. Glad to have you here."
        title = f"Welcome to {server_name}"

    embed = discord.Embed(
        title=title,
        description=body,
        color=GALAXY_ACCENT,
        timestamp=discord.utils.utcnow(),
    )
    embed.set_author(
        name=server_name,
        icon_url=guild.icon.url if guild.icon else (bot.user.display_avatar.url if bot.user else None),
    )
    if guild.icon:
        embed.set_thumbnail(url=guild.icon.url)
    embed.add_field(
        name="Quick tips",
        value=(
            f"• Read the rules & pick roles if needed\n"
            f"• Say hi in chat when you're ready\n"
            f"• Prefix is `{PREFIX}` — try `{PREFIX}help`"
        ),
        inline=False,
    )
    embed.set_footer(text=f"Glad you're here  ·  {server_name}")
    try:
        await member.send(embed=embed)
        logger.info("Sent join DM to %s (%s)", member, member.id)
    except discord.Forbidden:
        logger.warning("Could not DM join guide to %s — their DMs are closed or they blocked the bot", member.id)
    except discord.HTTPException:
        logger.exception("Discord error while DMing join guide to %s", member.id)


@bot.event
async def on_member_join(member):
    guild = member.guild

    # A database blacklist remains active until +unbl removes the record.
    if await enforce_blacklist_ban(guild, member, event_label="member rejoined"):
        return

    # Ghost-ping key channels so the member is notified, without leaving messages,
    # then DM them a clean guide of where they were pinged.
    pinged = []
    try:
        pinged = await ghost_ping_new_member(member)
    except Exception:
        logger.exception("Join ping failed for member %s", member.id)
    # DM is always attempted, even if a ping failed.
    try:
        await dm_join_channel_guide(member, pinged)
    except Exception:
        logger.exception("Welcome DM failed for member %s", member.id)

    # Invite tracking only: welcome messages have intentionally been removed.
    inviter_text = await get_inviter_text(guild)
    invite_channel_id = configured_guild_channel_id(
        guild, INVITES_CHANNEL_IDS, DEFAULT_INVITES_CHANNEL_ID
    )
    channel = await fetch_guild_text_channel(guild, invite_channel_id)
    if channel:
        try:
            await send_panel(
                channel,
                f"📨 **Member joined:** {member.mention} (`{member.id}`). {inviter_text}",
                title="GALAXY  /  JOINS",
            )
        except (discord.Forbidden, discord.HTTPException):
            pass
    await send_mod_log(guild, f"📥 **Member joined**\nMember: {member} (`{member.id}`)\nAccount created: {discord.utils.format_dt(member.created_at, style='R')}\n{inviter_text}")

    now = time.monotonic()
    joins = recent_joins.setdefault(guild.id, deque())
    joins.append((now, member.id))
    while joins and now - joins[0][0] > JOIN_WINDOW_SECONDS:
        joins.popleft()

    if antiraid_enabled(guild.id) and len(joins) >= JOIN_BURST_LIMIT:
        alert = f"⚠️ **Possible join raid:** {len(joins)} members joined within {JOIN_WINDOW_SECONDS} seconds. Staff should review recent joins."
        if channel:
            try:
                await send_panel(channel, alert, title="GALAXY  /  ANTIRAID", color=WARN_COLOR)
            except (discord.Forbidden, discord.HTTPException):
                pass
        await send_mod_log(guild, alert)


@bot.event
async def on_member_ban(guild, user):
    """Log bans that happen outside the bot (Discord UI, other bots, etc.)."""
    # Bot-issued bans are already logged by the command; this catches the rest.
    try:
        entry = None
        async for e in guild.audit_logs(limit=6, action=discord.AuditLogAction.ban):
            if e.target and e.target.id == user.id:
                entry = e
                break
        if entry and bot.user and entry.user and entry.user.id == bot.user.id:
            return  # already logged by +ban / +softban / +bl
        who = f"{entry.user} (`{entry.user.id}`)" if entry and entry.user else "Unknown"
        why = entry.reason if entry and entry.reason else "No reason in audit log"
        await send_mod_log(
            guild,
            f"🔨 **Ban recorded (external)**\nUser: {user} (`{user.id}`)\n"
            f"Moderator: {who}\nReason: {why}",
        )
    except (discord.Forbidden, discord.HTTPException):
        await send_mod_log(
            guild,
            f"🔨 **Ban recorded**\nUser: {user} (`{user.id}`)\n"
            "(Could not read audit log — missing View Audit Log permission.)",
        )


@bot.event
async def on_member_unban(guild, user):
    # If a staff member manually removes the ban, immediately reapply it while the
    # blacklist entry is active. +unbl deletes that entry first, so it is exempt.
    await enforce_blacklist_ban(guild, user, event_label="manual unban detected")


@bot.event
async def on_member_remove(member):
    await send_mod_log(member.guild, f"📤 **Member left**\nMember: {member} (`{member.id}`)")


@bot.event
async def on_guild_channel_create(channel):
    await send_mod_log(channel.guild, f"➕ **Channel created**\nChannel: {channel.name} (`{channel.id}`)\nType: {type(channel).__name__}")


@bot.event
async def on_guild_channel_delete(channel):
    await send_mod_log(channel.guild, f"➖ **Channel deleted**\nChannel: {channel.name} (`{channel.id}`)\nType: {type(channel).__name__}")


@bot.event
async def on_guild_channel_update(before, after):
    changes = []
    if before.name != after.name:
        changes.append(f"Name: `{before.name}` → `{after.name}`")
    if getattr(before, "category_id", None) != getattr(after, "category_id", None):
        changes.append("Category changed")
    if getattr(before, "overwrites", None) != getattr(after, "overwrites", None):
        changes.append("Permission overwrites changed")
    if changes:
        await send_mod_log(after.guild, f"✏️ **Channel updated**\nChannel: {after.mention} (`{after.id}`)\n" + "\n".join(changes))


@bot.event
async def on_guild_role_create(role):
    await send_mod_log(role.guild, f"🎭 **Role created**\nRole: {role.name} (`{role.id}`)")


@bot.event
async def on_guild_role_delete(role):
    await send_mod_log(role.guild, f"🗑️ **Role deleted**\nRole: {role.name} (`{role.id}`)")


@bot.event
async def on_guild_role_update(before, after):
    changes = []
    if before.name != after.name:
        changes.append(f"Name: `{before.name}` → `{after.name}`")
    if before.permissions != after.permissions:
        changes.append("Permissions changed")
    if before.position != after.position:
        changes.append(f"Position: `{before.position}` → `{after.position}`")
    if before.color != after.color:
        changes.append("Color changed")
    if changes:
        await send_mod_log(after.guild, f"🎭 **Role updated**\nRole: {after.name} (`{after.id}`)\n" + "\n".join(changes))


@bot.event
async def on_member_update(before, after):
    # Log timeout changes made directly in Discord as well as through bot commands.
    if before.timed_out_until != after.timed_out_until:
        if after.timed_out_until:
            detail = f"Timeout applied/changed for {after.mention} until {after.timed_out_until}."
        else:
            detail = f"Timeout removed from {after.mention}."
        await send_mod_log(after.guild, f"📝 **Discord audit update:** {detail}")
    before_roles = {role.id for role in before.roles}
    after_roles = {role.id for role in after.roles}
    added = [role for role in after.roles if role.id not in before_roles and role.name != "@everyone"]
    removed = [role for role in before.roles if role.id not in after_roles and role.name != "@everyone"]
    if added or removed:
        detail = []
        if added:
            detail.append("Added: " + ", ".join(f"`{r.name}`" for r in added))
        if removed:
            detail.append("Removed: " + ", ".join(f"`{r.name}`" for r in removed))
        await send_mod_log(after.guild, f"🎭 **Member roles changed**\nMember: {after} (`{after.id}`)\n" + "\n".join(detail))


def contains_blocked_phrase(content, phrase):
    """Match a complete word/phrase, not an accidental substring."""
    pattern = r"(?<!\w)" + re.escape(phrase).replace(r"\ ", r"\s+") + r"(?!\w)"
    return re.search(pattern, content, flags=re.IGNORECASE) is not None


def _prune_channel_map(store):
    """Keep only the most recently touched channels when the map grows too large."""
    if len(store) <= MAX_SNIPE_CHANNELS:
        return
    overflow = len(store) - MAX_SNIPE_CHANNELS
    for key in list(store.keys())[:overflow]:
        store.pop(key, None)


def remember_deleted_message(message):
    """Remember deleted human messages for +snipe (keeps a short history per channel)."""
    if not message.guild or message.author.bot:
        return
    entry = {
        "content": message.content or "",
        "author_name": str(message.author),
        "author_id": message.author.id,
        "avatar_url": message.author.display_avatar.url,
        "created_at": message.created_at,
        "deleted_at": discord.utils.utcnow(),
        "attachments": [attachment.url for attachment in message.attachments[:4]],
        "channel_id": message.channel.id,
        "message_id": message.id,
        # Save resolved mention names so +snipe shows who was pinged, not raw IDs.
        "mentioned_users": [
            f"{u.display_name} ({u.name})" if getattr(u, "display_name", None) != u.name else u.name
            for u in message.mentions
        ],
    }
    history = sniped_messages.setdefault(message.channel.id, [])
    # Avoid duplicate ids if Discord fires delete more than once
    history[:] = [e for e in history if e.get("message_id") != message.id]
    history.append(entry)
    if len(history) > MAX_SNIPE_HISTORY:
        del history[:-MAX_SNIPE_HISTORY]
    _prune_channel_map(sniped_messages)


def remember_edited_message(before, after):
    """Remember text edits for +editsnipe (keeps a short history per channel)."""
    if not after.guild or after.author.bot:
        return
    before_content = (before.content or "").strip()
    after_content = (after.content or "").strip()
    if before_content == after_content:
        return
    entry = {
        "before": before_content,
        "after": after_content,
        "author_name": str(after.author),
        "author_id": after.author.id,
        "avatar_url": after.author.display_avatar.url,
        "edited_at": discord.utils.utcnow(),
        "message_id": after.id,
        "channel_id": after.channel.id,
        "jump_url": after.jump_url,
    }
    history = edited_messages.setdefault(after.channel.id, [])
    history.append(entry)
    if len(history) > MAX_SNIPE_HISTORY:
        del history[:-MAX_SNIPE_HISTORY]
    _prune_channel_map(edited_messages)


def build_snipe_embed(entry, index, total):
    """Build one page of the snipe browser (index is 0-based, newest is total-1)."""
    content = (entry.get("content") or "").strip() or (
        "*No text content (the message may have contained an attachment or embed).*"
    )
    safe_content = discord.utils.escape_mentions(content)
    if len(safe_content) > 3500:
        safe_content = safe_content[:3497] + "..."
    # Show newest as page 1 when listing from newest-first for the user
    page = total - index  # newest = page 1
    panel = discord.Embed(
        title="GALAXY  /  SNIPE  ·  DELETED",
        description=safe_content,
        color=GALAXY_COLOR,
        timestamp=entry.get("deleted_at") or discord.utils.utcnow(),
    )
    panel.set_author(
        name=entry.get("author_name") or "Unknown",
        icon_url=entry.get("avatar_url") or None,
    )
    panel.add_field(name="Channel", value=f"<#{entry.get('channel_id')}>", inline=True)
    panel.add_field(name="Author ID", value=f"`{entry.get('author_id')}`", inline=True)
    mentioned_users = entry.get("mentioned_users") or []
    if mentioned_users:
        panel.add_field(
            name="Pinged",
            value=discord.utils.escape_mentions(", ".join(mentioned_users))[:1024],
            inline=False,
        )
    if entry.get("created_at"):
        panel.add_field(
            name="Originally sent",
            value=discord.utils.format_dt(entry["created_at"], style="R"),
            inline=True,
        )
    if entry.get("attachments"):
        panel.add_field(
            name="Attachments",
            value="\n".join(entry["attachments"][:4]),
            inline=False,
        )
    panel.set_footer(
        text=f"GALAXY  ·  SNIPE  ·  {page}/{total}  ·  left older  ·  right newer"
    )
    return panel


def build_editsnipe_embed(entry, index, total, *, title="GALAXY  /  EDIT SNIPE", label="EDIT SNIPE"):
    before = entry.get("before") or "*empty*"
    after = entry.get("after") or "*empty*"
    safe_before = discord.utils.escape_mentions(before)
    safe_after = discord.utils.escape_mentions(after)
    if len(safe_before) > 900:
        safe_before = safe_before[:897] + "..."
    if len(safe_after) > 900:
        safe_after = safe_after[:897] + "..."
    page = total - index
    panel = discord.Embed(
        title=title,
        color=GALAXY_COLOR,
        timestamp=entry.get("edited_at") or discord.utils.utcnow(),
    )
    panel.set_author(
        name=entry.get("author_name") or "Unknown",
        icon_url=entry.get("avatar_url") or None,
    )
    panel.add_field(name="Before", value=safe_before, inline=False)
    panel.add_field(name="After", value=safe_after, inline=False)
    panel.add_field(name="Channel", value=f"<#{entry.get('channel_id')}>", inline=True)
    panel.add_field(name="Author ID", value=f"`{entry.get('author_id')}`", inline=True)
    if entry.get("jump_url"):
        panel.add_field(name="Jump", value=f"[Open message]({entry['jump_url']})", inline=True)
    panel.set_footer(
        text=f"GALAXY  ·  {label}  ·  {page}/{total}  ·  left older  ·  right newer"
    )
    return panel


# #############################################################################
#  GALAXY ARROWS: the two arrow pictures used on every page-flipping panel.
#  The bot uploads them once as its own application emojis (nothing to do by hand).
# #############################################################################
ARROW_IMAGES = {
    "galaxy_left": (
        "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"
        "dMo7bbzfpb+pd0r5//M7VRVEcvtfFk7+cve119SMbVuxYs3mu8bv3/+0nJ3VXVJ0MejUCEKREKKijKaQCQE4MLxrPvoVDEVKchYk"
        "IYRQRxma67fgyLFN2HB8G3bXH0V5cwU21ZZhXdkBLN+6BF/sWYYPti/Hun1roW87BrvrIPondKBbmgmNLjcSLDr0yoO3uFiQSWE6"
        "ofL/mk7U0er9v9Pazn6/rS+wzb8hQTgxplPecazf1jmZ/pt6p5Q/9d3/Kk1n/F8GgGKifskSIf7222rOsQPqV8tWXTei2bVTdiT2"
        "llwdHqQ4E3mow2WpiyLTkIxsOnebW3xolO2wOPtiUO9zMGXobJw16goM71MEuzMFKm/2EGwBuA0UhWZs2PAm4kE3uuWkQI64sXv/"
        "MmzYuxQrdr2LD5e/go8+fRbrty0WmquOISmGC997Tf316ufV21S/Op9a4AQFmY6TwiQtHWOskppJjA+tUuf/+Y+kx9X5DxSr8x+/"
        "X53/LNOvv6jOf5/0MtPPPqrOf/FBdf7yl9X5nz2pzv/qYXX+TtZZw/z3Wf7Pt6vz32G8+QF1/ma2oT7NtjeSlpKWkD4hHSEdI2l5"
        "r6rz3ay/jnU2so3lpHdYbw2fa5huJdWTKr4hLd3MPr0cSw3jevajcmwq2+kkjkvViGNT2a76e/W36ufqAnWT2u1fAoCJFH4xUf/k"
        "o2rh7l2hNYtX/KzPsdKlcY8rKkG0ICEhCx0BKyzGVHRPy4JRO6d1JCIxIxPhkAXJliGw64ciahgAj74/7f5kzBkzBzPGzkVick9w"
        "w4/S8loIohWpOQPhDjmRkz4UvXPHQjAnIy4AXVJ6o4s1EYVGq2htqMLKDa5LVqw49MQzb737SMNrKMHmE9S8hrFGKxivIm0iLSOt"
        "REnwdZTUbEPJe8vXlry+9KOS7qNQcty3s+SpF24vefT520ruf+G2khfe/l3J+0vuKdm88pmS3cs/Ktn12eslaz99puTT9/9Usuzd"
        "B0uWf7Cw5PPlvyn55P27ShYtebBkyQd/KPn0zbdL8FRzCb5iP5+RtL6fY/wU6R1vyc5XPy9Z9sE7JV98/GTJ6k9eYd1nSzZ+9nLJ"
        "io/fKnly0Zslr3+2omT5x6tK9n6yseTYZ1tL6tccLVm7dF3J6+8uLVm5bEVJy/aykuAH1SWexcdLOtZ3lOx6a0fJ1jc2lix/98uS"
        "Deu3ljy1+LXHtn6MR0PHMPCfDoBi2qS1FP4zD6t9y2s9X7z74RXdy499IdsTCnRQBVhp95VoHLl0zIb2n4GAR4FeoOPGFewN+dE/"
        "sy8GmPMxiIIcb++OvsYu8IXSsNPlQFJSLq6acDGmD5mOtOTuCMRNiMki4qIRfp2AKl8TatqOIKJGYbBlIje7CP6oDzpqjjVf3RXf"
        "sOlReenmu+R5ry2RKzZB3rI1INfXtMlthxvl1rY6ub6pRm7cVic37a6VW3Y2yHu+apH9le1yoV0n5yQ55XSjS86zNct9UqNyP5tf"
        "7hOslXv76+RermpZX7mOdd6TW/Z9IB8/8LZ8+ODbcs2x9+WG44tlb8VSufXQu/KOfU/KRw4+L7+64075scVz5MDe43JrlVdu3dsi"
        "t5S3yt4dbbJn+xfy0v2vyMu2PS3jyHq5YcdKuW7XF3LNruXy9r3vyJv2vibvr/pUXrztEfnVzffI72x9VH5rwx/kiv3vy4nHNshD"
        "2ipk87Gv5YN73pVXbX9VfvK9eWzrGfndTX/qLPvYstvlVw7cGVu89RV572Fa33+mA6AJv5g26fHH1UFHasOrl35xV5432BhPyxlK"
        "h88GvWSmc+aAzKvbJEsyHFE7emQOwYBefdDGi56KUDtaCBIfBRhWAUERkK0zYwKdu97W/jjYloAtrQoczkLMGDYDv5xxMaaecSaG"
        "5/fF0MJJ6MdtXzTQCkEywB1pRHugFi2RIN479AZkb6lOCdVIKfoMqaVhi1RQAKn/QKs0uH+KFMrKlFKH5kjZhblSZm6OlGHqIqUl"
        "ZkljuqVJU3olS9dMGCfNHDBZ2rQ4IjVVmqShAy6TivpfJj0/807pjdnPSzNyp0kOQ6LkNKVIBnOKlOHsJuUn95a6pPWS0m15UndD"
        "HynPWSjlWXtIIx0jpedy75bmD3tKsnYrlFKzHVJq1zQpzZkqOfqkSAk9LpKuK7xC+k3uXGl65gXS4PSp0lVjrpTyCoZJKSl9pGRr"
        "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"
    ),
    "galaxy_right": (
        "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"
        "SH+WOTirgMHFY0kbYASLGFs9g0FlU+mJ51MyaD8MM4vN2xtRgICCotHMnnEm8w6dJ3/gKHq9E+n3TSLHO5Wi0BQS8RAF5RVI0vi9"
        "WYworSTkL6ErmkVeXiWYIXq7+60tm59OL3j+i+M+WBF//bZbnZF1soYz/0UgMFdtoH/Bsnvse9Zem/rxM1fZDyy71X7onZ/az7x7"
        "p33bw5fZL773O3vdyofs4JbX7CkdO+yCLYvtHWsese9b/MOBsr9b8j17wbu32Gvqn7LfWXWv/d6qB+yGFYvs3Stespvff8Fm41tq"
        "6w776TX32L3vvWT3vd9ht21vt9tXtdnt9X12dNVW+8cL5tm/e/9ae+O6X9nvr77Nbl//kN2342m7eesCu2HLI/aGdffbW9feb7et"
        "ftRuW/6w7d35pj2me5c9NrLbHhdrtCdkR+xxJf320OxWu8zfbQ8qzLdH5njsyM5Oe+WrbarTbLd80GjveXe33dTSYLd37LY7Nuyx"
        "mxo67KXLovaOd7Avu3eh/fSS79iL37nVfv3V76Q90uRIf5jqqlp82RUknX4aOjZSH24h4jFIm35FAU2i6QClRSM4bspxnHfEGRQW"
        "VrO8O5dwvJTx/sEcnjOCyQLOpGANEyvG0xePyPnrwWtkE+3NMHXibKrlcGb602TJH8AxyMkb5tm+5SX7ocfOGbG9sfelO292xr/x"
        "hrscOhb/5MvcrwhjRtEoazTjrOLgMKs8f4yVXTDSMrMHWeFAseUceKS1LSvb2t2dtHzJLKumZKSVyfVbbWbCiga8VjS70MqESq32"
        "jj6rKGu4VVw8zho6bJp13qHnWvuXHWsdV3Ga9c3qM60LRp5j5Y063codV2yV5pdYJUNKrZKqXCtr+Ejr8mm3W7+svs6anjvdGpo1"
        "yhqaP9Ia4RtnlWUPtQaXjrFqisZa5fnDLV+w2MrXmHJ9Bdbs6lnWH+b+yvrVnGut2olnWVMnnWW17AxY7yxIWnMmHWWdf8Rh1jFj"
        "iqxDh5dapQWVVnlgsFVRPciqGlltlUwdZMUrK6z9JxZbE/fLsoYNw2prXmoVe8utTLzBsvs2ex5e/wfakjE6o430JPdgWD76o+1M"
        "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"
    ),
}
ARROW_EMOJIS = {}  # name -> emoji, filled in when the bot starts


def arrow_emoji(name):
    """The galaxy arrow, or a plain arrow if it couldn't be uploaded."""
    return ARROW_EMOJIS.get(name) or ("◀️" if name == "galaxy_left" else "▶️")


async def load_arrow_emojis():
    import base64
    try:
        existing = {e.name: e for e in await bot.fetch_application_emojis()}
        for name, data in ARROW_IMAGES.items():
            ARROW_EMOJIS[name] = existing.get(name) or await bot.create_application_emoji(
                name=name, image=base64.b64decode(data)
            )
    except (AttributeError, discord.HTTPException):
        logger.exception("Could not load the galaxy arrow emojis; using plain arrows")


class SnipeBrowser(discord.ui.View):
    """◀ / ▶ through deleted or edited message history in a channel."""

    def __init__(self, entries, *, kind="snipe", author_id=None, timeout=120):
        super().__init__(timeout=timeout)
        # entries: oldest -> newest; start on newest
        self.entries = list(entries)
        self.index = len(self.entries) - 1
        self.kind = kind
        self.author_id = author_id
        self.message = None
        self.older.emoji = arrow_emoji("galaxy_left")
        self.newer.emoji = arrow_emoji("galaxy_right")
        self._sync_buttons()

    def _embed(self):
        entry = self.entries[self.index]
        total = len(self.entries)
        if self.kind == "editsnipe":
            return build_editsnipe_embed(entry, self.index, total)
        if "before" in entry:  # an edited message mixed into the +snipe history
            return build_editsnipe_embed(
                entry, self.index, total,
                title="GALAXY  /  SNIPE  ·  EDITED", label="SNIPE",
            )
        return build_snipe_embed(entry, self.index, total)

    def _sync_buttons(self):
        # index 0 = oldest, last = newest
        for child in self.children:
            if not isinstance(child, discord.ui.Button):
                continue
            if child.custom_id == "snipe_older":
                child.disabled = self.index <= 0
            elif child.custom_id == "snipe_newer":
                child.disabled = self.index >= len(self.entries) - 1

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if self.author_id is None or interaction.user.id == self.author_id:
            return True
        await interaction.response.send_message(
            "Only the person who ran the command can flip through these pages.",
            ephemeral=True,
        )
        return False

    async def on_timeout(self):
        for child in self.children:
            child.disabled = True
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except (discord.NotFound, discord.HTTPException):
                pass

    @discord.ui.button(emoji="◀", style=discord.ButtonStyle.secondary, custom_id="snipe_older")
    async def older(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.index > 0:
            self.index -= 1
        self._sync_buttons()
        await interaction.response.edit_message(embed=self._embed(), view=self)

    @discord.ui.button(emoji="▶", style=discord.ButtonStyle.secondary, custom_id="snipe_newer")
    async def newer(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.index < len(self.entries) - 1:
            self.index += 1
        self._sync_buttons()
        await interaction.response.edit_message(embed=self._embed(), view=self)


def _can_post_invite_links(member, channel_id=None):
    """Only staff (anyone on the +perms ladder, owner, admins, special users) and members with
    INVITE_LINK_ROLE_ID may post Discord server invites. They can post them in any channel."""
    if member is None:
        return False
    if any(role.id == INVITE_LINK_ROLE_ID for role in getattr(member, "roles", [])):
        return True
    return (
        member.id in SPECIAL_USERS
        or member.id == getattr(member.guild, "owner_id", None)
        or getattr(member.guild_permissions, "administrator", False)
        or has_staff_rank(member, 1)  # any role listed in +perms
    )


async def _delete_and_alert_managers(message, reason, alert_channel_id=None):
    """Delete a flagged message, then ping the Manager Team in the same channel."""
    # Keep deleted slurs/invites out of +snipe.
    cleared_message_ids.add(message.id)
    try:
        await message.delete()
        outcome = "The message was deleted."
    except discord.NotFound:
        outcome = "The message was already deleted."
    except discord.HTTPException:
        cleared_message_ids.discard(message.id)
        outcome = "I **couldn't delete** the message. Check my Manage Messages permission."
        logger.exception("Could not delete flagged message %s", message.id)
    alert = discord.Embed(
        title="GALAXY  /  MANAGER ALERT",
        description=(
            f"{message.author.mention} (`{message.author.id}`) {reason} "
            f"in {message.channel.mention}.\n{outcome}"
        ),
        color=ERROR_COLOR,
        timestamp=discord.utils.utcnow(),
    )
    target = message.channel
    if alert_channel_id:
        found = message.guild.get_channel(alert_channel_id)
        if found is None:
            try:
                found = await bot.fetch_channel(alert_channel_id)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                found = None
        if found is not None:
            target = found
        else:
            logger.warning("Alert channel %s not found; using %s instead", alert_channel_id, message.channel.id)
    try:
        await target.send(
            content=f"<@&{MANAGER_TEAM_ROLE_ID}>",
            embed=alert,
            allowed_mentions=discord.AllowedMentions(
                everyone=False, users=False, roles=[discord.Object(id=MANAGER_TEAM_ROLE_ID)]
            ),
        )
    except discord.HTTPException:
        logger.exception("Could not alert the Manager Team in channel %s", getattr(target, "id", "?"))


async def filter_bad_content(message):
    """Delete blocked content, alert managers, record strikes and log."""
    if not message.guild or message.author.bot or not (message.content or "").strip():
        return False

    member = message.guild.get_member(message.author.id)
    if member is None:
        try:
            member = await message.guild.fetch_member(message.author.id)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            member = None

    content = message.content
    lowered = content.lower()

    # Discord server invites: only staff and the INVITE_LINK_ROLE_ID role may post them.
    # Everyone else gets the message deleted and the Manager Team alerted.
    link_match = DISCORD_GG_INVITE_PATTERN.search(content)
    if link_match:
        if _can_post_invite_links(member, message.channel.id):
            # Staff / invite-role member — do not flag.
            return False
        record_sanction(
            message.guild.id, message.author.id, bot.user.id if bot.user else 0,
            "Blacklisted Link", "Discord invite links are not allowed",
            details=f"Matched: {link_match.group(0)} | Original message: {content}",
        )
        await _delete_and_alert_managers(message, "posted a Discord invite link", alert_channel_id=INVITE_ALERT_CHANNEL_ID)
        try:
            where = f"here (only staff and <@&{INVITE_LINK_ROLE_ID}> can)"
            notice = discord.Embed(
                title="GALAXY  /  LINK FILTER",
                description=(
                    f"{message.author.mention} you can't send Discord server links {where}."
                ),
                color=GALAXY_COLOR,
                timestamp=discord.utils.utcnow(),
            )
            notice.set_footer(text="GALAXY  ·  COMMUNITY RULES")
            await message.channel.send(
                embed=notice,
                allowed_mentions=discord.AllowedMentions(users=[message.author], roles=False, everyone=False),
            )
        except discord.HTTPException:
            pass
        await send_mod_log(
            message.guild,
            "🔗 **Blacklisted Discord Invite Link**\n"
            f"User: {message.author} (`{message.author.id}`)\n"
            f"Channel: {message.channel.mention} (`{message.channel.id}`)\n"
            f"Matched link: `{discord.utils.escape_markdown(link_match.group(0))}`\n"
            f"Original message: {content[:1500]}"
        )
        return True

    # Word filter: Perm 5+ staff remain exempt.
    if member and has_staff_rank(member, 5):
        return False

    matched = next((word for word in sorted(BLACKLISTED_WORDS, key=len, reverse=True)
                    if contains_blocked_phrase(lowered, word)), None)
    if not matched:
        return False

    await _delete_and_alert_managers(message, "used a blacklisted word")

    db.execute(
        "INSERT INTO blacklisted_word_strikes(guild_id,user_id,matched_word,message_content) VALUES(?,?,?,?)",
        (message.guild.id, message.author.id, matched, content),
    )
    db.commit()
    cutoff = (datetime.now(timezone.utc) - timedelta(days=WORD_STRIKE_WINDOW_DAYS)).strftime("%Y-%m-%d %H:%M:%S")
    count_row = db.execute(
        "SELECT COUNT(*) FROM blacklisted_word_strikes WHERE guild_id=? AND user_id=? AND created_at >= ?",
        (message.guild.id, message.author.id, cutoff),
    ).fetchone()
    strike_count = int(count_row[0] or 0)

    timeout_minutes = WORD_TIMEOUT_MINUTES.get(strike_count, 1440 if strike_count >= 8 else 0)
    timeout_applied = False
    if timeout_minutes and member is not None:
        try:
            await member.timeout(timedelta(minutes=timeout_minutes),
                                 reason=f"Blacklisted words: strike {strike_count} in {WORD_STRIKE_WINDOW_DAYS} days")
            timeout_applied = True
        except (discord.Forbidden, discord.HTTPException):
            logger.exception("Could not timeout member %s for blacklisted words", message.author.id)

    if timeout_applied:
        action_text = f"Strike **{strike_count}**: timed out for **{timeout_minutes} minutes**."
    elif strike_count >= 4:
        action_text = f"Strike **{strike_count}**: timeout of {timeout_minutes} minutes could not be applied (check bot role and Timeout Members permission)."
    else:
        action_text = f"Warning **{strike_count}/3**. A timeout starts on the 4th violation."

    record_sanction(
        message.guild.id, message.author.id, bot.user.id if bot.user else 0,
        "Blacklisted Word", f"Matched: {matched}",
        details=f"Strike {strike_count}; timeout_minutes={timeout_minutes}; original_message={content}",
    )

    try:
        notice = discord.Embed(
            title="GALAXY  /  WORD FILTER",
            description=(
                f"{message.author.mention} you can't send blacklisted words here.\n"
                f"{action_text}"
            ),
            color=STRIKE_ISSUED_COLOR,
            timestamp=discord.utils.utcnow(),
        )
        notice.set_footer(text="GALAXY  ·  COMMUNITY RULES")
        await message.channel.send(
            embed=notice,
            allowed_mentions=discord.AllowedMentions(users=[message.author], roles=False, everyone=False),
        )
    except discord.HTTPException:
        pass

    await send_mod_log(
        message.guild,
        "🚫 **Blacklisted Word Detected**\n"
        f"User: {message.author} (`{message.author.id}`)\n"
        f"Channel: {message.channel.mention} (`{message.channel.id}`)\n"
        f"Matched word: {matched}\n"
        f"Violation count (rolling {WORD_STRIKE_WINDOW_DAYS} days): **{strike_count}**\n"
        f"Action: {action_text}\n"
        f"Original message (unredacted): {content[:1500]}"
    )
    return True


def is_staff_member(member):
    """Return True for configured staff, special users, the server owner, or administrators."""
    return bool(
        member
        and (
            getattr(member, "id", None) in SPECIAL_USERS
            or (
                getattr(member, "guild_permissions", None)
                and member.guild_permissions.administrator
            )
            or getattr(member, "id", None) == getattr(getattr(member, "guild", None), "owner_id", None)
            or has_any_role(member, PERM1_ROLE_IDS)
        )
    )


def member_command_is_allowed(member, command):
    """Apply the member-role command allowlist without restricting staff."""
    if not has_any_role(member, {MEMBER_ROLE_ID}) or is_staff_member(member):
        return True
    if command is None:
        return True
    if command.name in ("botupdate", "serverupdate") and member.id in UPDATE_ALLOWED_USER_IDS:
        return True
    names = {command.name, *(command.aliases or [])}
    return bool(names & MEMBER_ALLOWED_COMMANDS)


def _giveaway_message_text(message):
    """Flatten GiveawayBot message content + embeds into one string."""
    parts = [message.content or ""]
    for embed in message.embeds:
        if embed.title:
            parts.append(embed.title)
        if embed.description:
            parts.append(embed.description)
        for field in embed.fields:
            parts.append(field.name or "")
            parts.append(field.value or "")
        if embed.footer and embed.footer.text:
            parts.append(embed.footer.text)
        if embed.author and embed.author.name:
            parts.append(embed.author.name)
    return "\n".join(parts)


def is_giveaway_announcement(message):
    if message.author.id != GIVEAWAY_BOT_ID:
        return False
    text = _giveaway_message_text(message).lower()
    if not text.strip():
        return False
    # Ignore giveaway winner/end/reroll announcements
    if "congratulations" in text or "won the" in text or "has ended" in text:
        return False
    return any(marker in text for marker in ("click 🎉", "button to enter", "hosted by:", "ends:", "winners:"))


def is_giveaway_winner_announcement(message):
    """True when GiveawayBot posts a winner / end message."""
    if message.author.id != GIVEAWAY_BOT_ID:
        return False
    text = _giveaway_message_text(message).lower()
    if not text.strip():
        return False
    return (
        "congratulations" in text
        or "won the" in text
        or ("winner" in text and ("giveaway" in text or "prize" in text))
    )


# Channel/message cache: recent giveaway prizes that look like Galaxy Coins.
# Keyed by channel_id -> list of (message_id, amount, raw_prize, expires_at)
_giveaway_coin_prizes = {}
_GIVEAWAY_PRIZE_TTL = 14 * 24 * 3600  # keep for 14 days


def parse_galaxy_coin_amount(text: str):
    """Extract a Galaxy Coin prize amount from giveaway title/description text.

    Accepts forms like:
      1000 galaxy coins / 1,000 GC / 500 coins / **250 galaxy coin**
    Returns int amount or None if this does not look like a coin giveaway.
    """
    if not text:
        return None
    lowered = text.lower().replace(",", "")
    # Must look coin-related (avoid giving coins for nitro/robux/etc. giveaways)
    coinish = any(
        token in lowered
        for token in (
            "galaxy coin", "galaxy coins", "galaxycoin", "galaxycoins",
            " gc", "gc ", "gc\n", "(gc)", "[gc]",
            "coins", "coin",
        )
    )
    if not coinish:
        return None
    # Prefer explicit "galaxy coin(s)" amounts first
    patterns = [
        r"(\d[\d\s]*)\s*(?:x\s*)?galaxy\s*coins?",
        r"galaxy\s*coins?\s*[:=\-]?\s*(\d[\d\s]*)",
        r"(\d[\d\s]*)\s*(?:x\s*)?gc\b",
        r"\bgc\s*[:=\-]?\s*(\d[\d\s]*)",
        r"(\d[\d\s]*)\s*(?:x\s*)?coins?\b",
        r"\bcoins?\s*[:=\-]?\s*(\d[\d\s]*)",
    ]
    for pat in patterns:
        m = re.search(pat, lowered, flags=re.IGNORECASE)
        if m:
            digits = re.sub(r"\D", "", m.group(1))
            if digits:
                try:
                    amount = int(digits)
                except ValueError:
                    continue
                if 1 <= amount <= MAX_SQLITE_INT:
                    return amount
    return None


def remember_giveaway_coin_prize(message, amount: int, raw_prize: str = ""):
    channel_id = message.channel.id
    now = time.time()
    bucket = _giveaway_coin_prizes.setdefault(channel_id, [])
    # drop expired
    bucket[:] = [row for row in bucket if row[3] > now]
    bucket.append((message.id, int(amount), raw_prize[:200], now + _GIVEAWAY_PRIZE_TTL))
    # keep last 30 per channel
    if len(bucket) > 30:
        del bucket[:-30]


def lookup_giveaway_coin_prize(message, text: str):
    """Find coin amount from this winner message or a recent start in the same channel."""
    amount = parse_galaxy_coin_amount(text)
    if amount:
        return amount
    now = time.time()
    bucket = _giveaway_coin_prizes.get(message.channel.id) or []
    # newest first
    for _mid, amt, _raw, exp in reversed(bucket):
        if exp >= now:
            return int(amt)
    return None


def extract_giveaway_winner_ids(message):
    """Winner user IDs from mentions (excluding the giveaway bot itself)."""
    ids = []
    seen = set()
    for user in message.mentions:
        if user.bot:
            continue
        if user.id == GIVEAWAY_BOT_ID:
            continue
        if user.id not in seen:
            seen.add(user.id)
            ids.append(user.id)
    # Also scan raw mention tokens in case mentions weren't resolved
    text = _giveaway_message_text(message)
    for m in re.finditer(r"<@!?(\d+)>", text):
        uid = int(m.group(1))
        if uid == GIVEAWAY_BOT_ID or uid in seen:
            continue
        seen.add(uid)
        ids.append(uid)
    return ids


async def handle_giveaway_coin_winners(message):
    """If this is a Galaxy Coin giveaway win, credit each winner the stated amount."""
    if not message.guild or message.author.id != GIVEAWAY_BOT_ID:
        return False
    if not is_giveaway_winner_announcement(message):
        return False

    text = _giveaway_message_text(message)
    amount = lookup_giveaway_coin_prize(message, text)
    if not amount:
        return False

    winner_ids = extract_giveaway_winner_ids(message)
    if not winner_ids:
        logger.info("Giveaway winner message had coin prize (%s) but no winner mentions", amount)
        return False

    paid = []
    for uid in winner_ids:
        try:
            change_coins(message.guild.id, uid, amount)
            paid.append(uid)
        except Exception:
            logger.exception("Failed to credit giveaway coins to %s", uid)

    if not paid:
        return False

    mentions = ", ".join(f"<@{uid}>" for uid in paid)
    panel = build_galaxy_embed(
        f"🎉 Giveaway payout complete.\n\n"
        f"**Winners:** {mentions}\n"
        f"**Amount each:** **{amount:,}** Galaxy Coins\n"
        f"Coins have been added to their balances automatically.",
        title="GALAXY  /  GIVEAWAY PAYOUT",
        color=SUCCESS_COLOR,
        footer="GALAXY  ·  GIVEAWAY",
    )
    try:
        coin_file = apply_galaxy_coin_icon(panel)
        if coin_file:
            await message.channel.send(embed=panel, file=coin_file, allowed_mentions=discord.AllowedMentions(users=True))
        else:
            await message.channel.send(embed=panel, allowed_mentions=discord.AllowedMentions(users=True))
    except (discord.Forbidden, discord.HTTPException):
        logger.exception("Could not post giveaway payout notice")

    await send_mod_log(
        message.guild,
        "🎁 **Galaxy Coin giveaway payout**\n"
        f"Channel: {message.channel.mention}\n"
        f"Amount each: **{amount:,}**\n"
        f"Winners: {', '.join(str(u) for u in paid)}\n"
        f"Source message: {message.jump_url}",
    )
    logger.info(
        "Paid %s galaxy coins to %s winners from giveaway in guild %s",
        amount, len(paid), message.guild.id,
    )
    return True



# ---------------------------------------------------------------------------
# DM chat — short-term memory + context replies so it feels like a real person.
# ---------------------------------------------------------------------------
_dm_memory = {}  # user_id -> {"history": [(role, text), ...], "last_at": float}
_DM_MEMORY_TTL = 20 * 60  # keep context for 20 minutes
_DM_MEMORY_MAX = 8

_DM_GREETING_WORDS = {
    "yo", "yoo", "yooo", "yoooo", "yooooo", "hey", "heyy", "heyyy", "hi", "hii", "hiii",
    "hello", "helloo", "hiya", "sup", "wsp", "wsg", "wyd", "wassup", "whatsup",
    "gm", "gn", "morning", "night", "howdy", "hola", "hai", "helo", "ayo", "ayy",
}
_DM_THANKS_WORDS = {"thanks", "thank", "thx", "ty", "tysm", "appreciate", "appreciated"}
_DM_BYE_WORDS = {"bye", "cya", "goodbye", "later", "gtg", "gnight", "goodnight", "peace", "sayonara"}


def _normalize_dm_text(text: str) -> str:
    text = (text or "").casefold().strip()
    text = re.sub(r"<@!?\d+>", " ", text)
    text = re.sub(r"[!?.~,]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _dm_get_memory(user_id: int):
    now = time.time()
    mem = _dm_memory.get(user_id)
    if not mem or now - mem.get("last_at", 0) > _DM_MEMORY_TTL:
        mem = {"history": [], "last_at": now}
        _dm_memory[user_id] = mem
    mem["last_at"] = now
    return mem


def _dm_push(user_id: int, role: str, text: str):
    mem = _dm_get_memory(user_id)
    mem["history"].append((role, text[:200]))
    if len(mem["history"]) > _DM_MEMORY_MAX:
        mem["history"] = mem["history"][-_DM_MEMORY_MAX:]


def _dm_pick(options):
    return random.choice(options)


def _dm_craft_reply(content: str, low: str, tokens: list, history: list) -> str:
    """Build a reply that reacts to what they actually said."""
    first = tokens[0] if tokens else ""
    joined = " ".join(tokens)
    prev_user = next((t for role, t in reversed(history) if role == "user"), "")
    prev_bot = next((t for role, t in reversed(history) if role == "bot"), "")

    # --- greetings ---
    if low in _DM_GREETING_WORDS or first in _DM_GREETING_WORDS or low.startswith(
        ("yo ", "hey ", "hi ", "hello ", "sup ", "wsp ", "wsg ", "ayo ", "wyd ")
    ):
        # If we already greeted recently, don't restart the same loop
        if prev_bot and any(g in prev_bot.casefold() for g in ("yo", "hey", "sup", "wsp", "what’s good", "whats good")):
            return _dm_pick([
                "yoo you good?",
                "what’s good with you",
                "you need something or just vibing",
                "i’m here, talk to me",
                "sup, what’s on your mind",
            ])
        return _dm_pick([
            "yo what’s good",
            "yoo",
            "hey, what’s up",
            "sup",
            "wsp",
            "yo, how you been",
            "hey hey",
        ])

    # --- how have you been / how are you ---
    if any(p in low for p in (
        "how have you been", "how you been", "how u been", "how are you", "how r u",
        "how are u", "hru", "how you doing", "you good", "you aight", "hows it going",
        "how's it going", "how you holding up",
    )):
        return _dm_pick([
            "i been solid, just handling server stuff. you though?",
            "pretty good ngl, been busy. how you been?",
            "i’m alright — quiet night on my end. you good?",
            "can’t complain. what’s been up with you",
            "been chillin honestly. you good?",
        ])

    # --- wyd / what you doing ---
    if first in {"wyd", "wydrn", "wubu", "wya"} or low in {"what you doing", "what are you doing", "what u doing", "what you up to", "what u up to"}:
        return _dm_pick([
            "just here, watching the server. you?",
            "not much, on standby. wyd",
            "chillin in the background. you bored or what",
            "same old — making sure nobody’s crashing out. you?",
        ])

    # --- "nothing" / "nm" after we asked what's up ---
    if low in {"nothing", "nth", "nm", "not much", "nun", "nun much", "nth much", "idk", "idk tbh", "bored"}:
        return _dm_pick([
            "fair. i’m just here if you need anything",
            "valid. quiet nights hit different",
            "bet. i’m around if something comes up",
            "i feel that. you good though?",
            "real. wanna rant or you just vibing",
        ])

    # --- short casual affirmations ---
    if low in {"ok", "okay", "k", "kk", "alr", "alright", "bet", "fs", "fr", "ong", "yea", "yeah", "yep", "ye", "nah", "no", "yes", "ig", "lol", "lmao", "haha", "ha", "true", "real", "facts", "ong"}:
        return _dm_pick([
            "bet",
            "fs",
            "alr",
            "cool cool",
            "gotchu",
            "fr",
            "yup",
            "aight",
        ])

    # --- "son" / slang address ---
    if low in {"son", "bro", "bruh", "nigga", "nigga what", "my boy", "g", "gang"}:
        return _dm_pick([
            "yoo what’s up",
            "talk to me",
            "go on",
            "i’m listening",
            "wsp",
        ])

    # --- feelings / status ---
    if any(w in tokens for w in ("tired", "exhausted", "sleepy", "drained")):
        return _dm_pick([
            "get some rest then, server ain’t going nowhere",
            "go sleep fr, you earned it",
            "tired is valid. hydrate and log off a bit",
        ])
    if any(w in tokens for w in ("sad", "down", "depressed", "upset", "mad", "angry", "pissed")):
        return _dm_pick([
            "damn, what happened",
            "that’s rough. you wanna talk about it?",
            "i’m here if you need to vent",
            "take a breath. what went down",
        ])
    if any(w in tokens for w in ("happy", "hype", "excited", "lit", "fire")):
        return _dm_pick([
            "that’s what i like to hear",
            "ayy keep that energy",
            "bet, love that for you",
            "let’s gooo",
        ])
    if any(w in tokens for w in ("bored", "boring")):
        return _dm_pick([
            "go touch the riddle channel or gamble some coins 😭",
            "bored? go bother people in the server (nicely)",
            "same tbh. quiet night",
        ])

    # --- thanks / bye ---
    if first in _DM_THANKS_WORDS or any(w in tokens for w in _DM_THANKS_WORDS):
        return _dm_pick(["np", "you got it", "ofc", "anytime", "fs", "don’t even worry about it"])
    if first in _DM_BYE_WORDS or any(w in tokens for w in _DM_BYE_WORDS):
        return _dm_pick(["cya", "later", "peace", "see ya", "aight, take care", "bye bye"])

    # --- help / identity ---
    if "help" in low or "command" in low or "prefix" in low:
        return _dm_pick([
            f"prefix is `{PREFIX}` — hit `{PREFIX}help` and you’ll see everything",
            f"commands live under `{PREFIX}help` if you need the list",
            f"try `{PREFIX}help` real quick",
        ])
    if low in {"who are you", "what are you", "what do you do", "who r u", "who ru"}:
        return _dm_pick([
            "i run moderation + coins + riddles for the server. in dms i’m just chatting",
            "galaxy bot — staff tools mostly. but i can talk out here too",
            f"mod bot for the server. `{PREFIX}help` if you want the command list",
        ])

    # --- questions ---
    if "?" in content:
        if any(w in low for w in ("ban", "kick", "mute", "timeout", "warn", "strike")):
            return _dm_pick([
                "yeah that stuff’s in the server with the right staff perms",
                f"mod commands only work in the server — `{PREFIX}help` shows what you can run",
                "do that in the server, not in dms",
            ])
        if any(w in low for w in ("coin", "daily", "balance", "gamble", "riddle")):
            return _dm_pick([
                f"coins / daily / riddles are all in the server. `{PREFIX}daily` `{PREFIX}bal` `{PREFIX}riddle`",
                "yeah economy is in-server. go claim daily if you haven’t",
            ])
        return _dm_pick([
            "honestly not sure — staff in the server might know better",
            "good question. i don’t have a perfect answer on that one",
            "couldn’t tell you for sure. what made you ask",
            "idk fr. you thinking about something specific?",
        ])

    # --- follow-up if they keep the convo going ---
    if len(history) >= 2:
        return _dm_pick([
            "yeah i hear you",
            "makes sense",
            "okay okay i got you",
            "then what happened",
            "keep going",
            "and then?",
            "real",
            "damn okay",
            "i feel you",
            "say more",
            "aight so what’s next",
        ])

    # --- default: acknowledge, invite more ---
    return _dm_pick([
        "yo i hear you — what’s going on",
        "aight, talk to me",
        "what’s on your mind",
        "i’m listening",
        "go on",
        "bet, tell me more",
        "wsp, you good?",
        "say less… actually say more",
    ])


async def handle_dm_chat(message):
    """Reply in DMs like a real person — short, contextual, with light memory."""
    try:
        if message.author.bot:
            return

        content = (message.content or "").strip()
        if not content:
            try:
                await message.channel.send(_dm_pick(["yo", "what’s that", "haha"]))
            except Exception:
                logger.exception("DM empty reply failed for %s", message.author.id)
            return

        if content.startswith(PREFIX):
            await bot.process_commands(message)
            return

        low = _normalize_dm_text(content)
        tokens = low.split()
        mem = _dm_get_memory(message.author.id)
        _dm_push(message.author.id, "user", content)

        reply = _dm_craft_reply(content, low, tokens, mem["history"])
        _dm_push(message.author.id, "bot", reply)

        # Typing delay scales a bit with reply length so it feels human
        delay = min(2.2, 0.4 + len(reply) * 0.03) + random.uniform(0.15, 0.55)
        await asyncio.sleep(delay * 0.45)
        try:
            async with message.channel.typing():
                await asyncio.sleep(delay * 0.55)
        except Exception:
            await asyncio.sleep(0.25)

        await message.channel.send(reply)
        logger.info("DM reply to %s (%s): %r -> %r", message.author, message.author.id, content[:80], reply)
    except Exception:
        logger.exception("handle_dm_chat failed for user %s", getattr(message.author, "id", "?"))
        try:
            await message.channel.send("yo my bad, something glitched — say that again")
        except Exception:
            pass


@bot.event
async def on_message(message):
    if message.author.id in COMMAND_BANNED_USER_IDS:
        return  # bot ignores these users completely
    # DMs: no casual chat replies. Application answers are handled by
    # _application_dm_listener; prefix commands in DMs still work via process_commands.
    if message.guild is None:
        if message.author.bot:
            return
        content = (message.content or "").strip()
        # Still allow prefix commands from DMs (e.g. +help) without chatting back
        if content.startswith(PREFIX) and message.author.id not in COMMAND_BANNED_USER_IDS:
            await bot.process_commands(message)
        return
    # Only real commands from staff skip the filter, so "+word" can't dodge it.
    is_staff_command = (
        message.content.startswith(PREFIX)
        and is_staff_member(message.author)
        and (await bot.get_context(message)).command is not None
    )
    if not is_staff_command:
        if await filter_bad_content(message):
            return
    if message.author.id == GIVEAWAY_BOT_ID:
        # Winner / end message → auto-pay Galaxy Coins when the prize is coins
        try:
            if await handle_giveaway_coin_winners(message):
                return
        except Exception:
            logger.exception("Giveaway coin payout handler failed")

        if is_giveaway_announcement(message):
            # Remember coin prizes from the start message so the end message can pay out
            start_text = _giveaway_message_text(message)
            coin_amount = parse_galaxy_coin_amount(start_text)
            if coin_amount:
                remember_giveaway_coin_prize(message, coin_amount, start_text[:200])
                logger.info(
                    "Tracked galaxy-coin giveaway prize %s in channel %s",
                    coin_amount, message.channel.id,
                )

            role = message.guild.get_role(GIVEAWAY_PING_ROLE_ID)
            ping_text = role.mention if role else f"<@&{GIVEAWAY_PING_ROLE_ID}>"
            announcement = discord.Embed(
                title="GALAXY  /  NEW GIVEAWAY",
                description=(
                    f"{ping_text} A new giveaway just started above — make sure to enter before time runs out!\n\n"
                    "May the best of luck be with you guys! 🎉"
                ),
                color=GALAXY_COLOR,
                timestamp=discord.utils.utcnow(),
            )
            announcement.set_footer(text="GALAXY  ·  GIVEAWAY ALERTS")
            try:
                await message.channel.send(
                    content=ping_text,
                    embed=announcement,
                    allowed_mentions=discord.AllowedMentions(roles=True, users=False, everyone=False),
                )
            except (discord.Forbidden, discord.HTTPException):
                logger.exception("Failed to send giveaway ping in channel %s", message.channel.id)
            return

    # staff application form posts into the apps channel — alert the manager team
    if (
        message.channel.id == STAFF_APP_CHANNEL_ID
        and message.author.id == STAFF_APP_BOT_USER_ID
    ):
        ping = f"<@&{STAFF_APP_PING_ROLE_ID}>"
        panel = build_galaxy_embed(
            f"{ping} there's been a new staff application that's been submitted — "
            f"just wanted to let the manager team know.",
            title="GALAXY  /  STAFF APPLICATION",
            color=GALAXY_ACCENT,
            footer="GALAXY  ·  STAFF APPS",
        )
        try:
            await message.channel.send(
                content=ping,
                embed=panel,
                allowed_mentions=discord.AllowedMentions(
                    roles=[discord.Object(id=STAFF_APP_PING_ROLE_ID)],
                    users=False,
                    everyone=False,
                ),
            )
        except (discord.Forbidden, discord.HTTPException):
            logger.exception("Failed to ping managers for staff application in %s", message.channel.id)
        return

    if message.author.bot:
        return
    # Director-only channels: anyone below Director gets deleted and told to stop talking.
    if message.channel.id in DIRECTOR_ONLY_CHANNEL_IDS and not has_any_role(message.author, DIRECTOR_PLUS_ROLE_IDS):
        try:
            await message.delete()
        except (discord.Forbidden, discord.NotFound, discord.HTTPException):
            logger.warning("Could not delete message %s in director-only channel", message.id)
        try:
            await message.channel.send(
                f"{message.author.mention} stop talking in this channel.",
                allowed_mentions=discord.AllowedMentions(users=[message.author], roles=False, everyone=False),
                delete_after=10,
            )
        except (discord.Forbidden, discord.HTTPException):
            logger.exception("Failed to send director-only warning in %s", message.channel.id)
        return
    # No-ping protection: only Director+ may ping the protected users.
    if not can_ping_protected_users(message.author):
        if protected_users_pinged(message):
            try:
                await message.delete()
            except (discord.Forbidden, discord.NotFound, discord.HTTPException):
                logger.warning("Could not delete protected-ping message %s", message.id)
            panel = build_galaxy_embed(
                f"› {message.author.mention} You can't ping this person. I'm very sorry.",
                title="GALAXY  /  NO PING",
                color=WARN_COLOR,
                footer="GALAXY  ·  PING PROTECTION",
            )
            try:
                await message.channel.send(
                    embed=panel,
                    allowed_mentions=discord.AllowedMentions(users=[message.author], roles=False, everyone=False),
                )
            except (discord.Forbidden, discord.HTTPException):
                logger.exception("Failed to send no-ping panel in %s", message.channel.id)
            return
    # Code drops: the first person to type the active code (in any channel) wins coins.
    # Staff +code drops and the bot's automatic drops live in separate slots, so
    # an automatic drop never cancels a staff drop (or the other way around).
    for slot in ("manual", "auto"):
        key = (message.guild.id, slot)
        active_code = active_codes.get(key)
        if not active_code:
            continue
        if time.time() > active_code["expires_at"]:
            active_codes.pop(key, None)
            continue
        # Codes count in ANY channel of the server, not just the one they were dropped in.
        typed = message.content.strip().upper()
        if typed == active_code["code"]:
            # A member can claim this particular code only once, even when its
            # stock allows multiple winners. Reserve the claim before awaiting payout.
            claimed_by = active_code.setdefault("claimed_by", set())
            if message.author.id in claimed_by:
                return
            claimed_by.add(message.author.id)
            active_code["remaining"] = active_code.get("remaining", 1) - 1
            if active_code["remaining"] <= 0:
                active_codes.pop(key, None)
            await _award_code_claim(message, active_code)
            return
        if _strip_invisible(typed) == active_code["code"]:
            # Copy-pasted from the panel (hidden characters came along): not a valid claim.
            try:
                await message.add_reaction("❌")
            except (discord.Forbidden, discord.NotFound, discord.HTTPException):
                pass
            return
    if bot.user and message.content.strip() in (f"<@{bot.user.id}>", f"<@!{bot.user.id}>"):
        mention_embed = discord.Embed(
            title="GALAXY",
            description=f"Need a hand? My prefix is `{PREFIX}` — use `{PREFIX}help` and I’ll show you what I can do.",
            color=discord.Color.from_rgb(111, 66, 193),
        )
        mention_embed.set_footer(text="GALAXY  •  COMMUNITY SYSTEMS")
        await message.channel.send(embed=mention_embed, allowed_mentions=discord.AllowedMentions.none())
        return
    # Riddle guesses work either by replying to the active riddle or by typing
    # directly in its channel (scheduled rounds use the configured game channel;
    # staff-started rounds use the channel in which +riddle was invoked).
    active = active_galaxy_questions.get(message.guild.id)
    if (
        active
        and message.channel.id == active.get("channel_id", GALAXY_GAME_CHANNEL_ID)
        and not message.content.startswith(PREFIX)
        and message.content.strip()
    ):
        is_reply_to_riddle = bool(
            message.reference and message.reference.message_id == active.get("message_id")
        )
        if is_reply_to_riddle or active.get("allow_channel_guesses", True):
            await _handle_riddle_guess(message.channel, message.author, message.content, message=message)
            return

    if not message.content.startswith(PREFIX):
        return

    # Replying to a message can supply the target for any command whose
    # callback accepts a member/user/target/user_id parameter. Explicit targets win.
    if message.reference:
        try:
            replied = message.reference.resolved
            if replied is None and message.reference.message_id:
                replied = await message.channel.fetch_message(message.reference.message_id)
            if replied and getattr(replied, "author", None):
                ctx_for_reply = await bot.get_context(message)
                command = ctx_for_reply.command
                allow_bot_target = command is not None and command.name in {"clear", "purge"}
                if command is not None and (not replied.author.bot or allow_bot_target):
                    import inspect
                    parameters = list(inspect.signature(command.callback).parameters.values())
                    parameters = [p for p in parameters if p.name not in {"ctx", "context"}]
                    target_index = next(
                        (i for i, param in enumerate(parameters)
                         if param.name.lower() in {"member", "user", "target", "user_id"}),
                        None,
                    )
                    if target_index is not None:
                        prefix_and_command, _, tail = message.content[len(PREFIX):].partition(" ")
                        tokens = tail.split()
                        # If a mention or snowflake is already present, never override it.
                        target_text = re.sub(r"<@&\d+>|<#\d+>", "", tail)
                        has_explicit_target = bool(
                            re.search(r"<@!?\d+>", target_text)
                            or re.search(r"(?<![\w])\d{15,22}(?![\w])", target_text)
                        )
                        if not has_explicit_target:
                            target_param = parameters[target_index]
                            target_value = (
                                str(replied.author.id)
                                if target_param.name == "user_id"
                                else f"<@{replied.author.id}>"
                            )
                            tokens.insert(min(target_index, len(tokens)), target_value)
                            message.content = f"{PREFIX}{prefix_and_command}" + (" " + " ".join(tokens) if tokens else "")
        except (discord.NotFound, discord.Forbidden, discord.HTTPException, TypeError, ValueError):
            logger.debug("Could not resolve reply target for command message %s", message.id, exc_info=True)

    # The Member role is limited to the coin economy and profile lookups.
    # Configured staff are exempt from this role-based restriction.
    member = message.guild.get_member(message.author.id)
    if member is None:
        try:
            member = await message.guild.fetch_member(message.author.id)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            member = None
    command_context = await bot.get_context(message)
    if message.author.id in COMMAND_BANNED_USER_IDS and command_context.command is not None:
        return
    if member is not None and not member_command_is_allowed(member, command_context.command):
        return

    row = db.execute(
        "SELECT 1 FROM blacklist WHERE guild_id=? AND user_id=?",
        (message.guild.id, message.author.id),
    ).fetchone()
    if row and not message.content.startswith(PREFIX + "unbl"):
        return

    if command_context.command is not None:
        safe_command = discord.utils.escape_mentions(message.content)
        if len(safe_command) > 700:
            safe_command = safe_command[:697] + "..."
        asyncio.create_task(send_mod_log(
            message.guild,
            f"📌 **Command used**\nMember: {message.author} (`{message.author.id}`)"
            f"\nChannel: {message.channel.mention}\nCommand: `{safe_command}`"
        ))
    await bot.process_commands(message)


@bot.event
async def on_message_delete(message):
    """Keep the latest deleted human message per channel, excluding messages cleared via +clear."""
    cleared = message.id in cleared_message_ids
    if cleared:
        cleared_message_ids.discard(message.id)
    else:
        remember_deleted_message(message)
    try:
        # +clear deletions are saved for +msglogs but not posted (avoids flooding the log channel)
        await log_deleted_message(message, post=not cleared)
    except Exception:
        logger.exception("Message log (delete) failed")


@bot.event
async def on_message_edit(before, after):
    """Track the latest text edit per channel for +editsnipe."""
    if after.author.bot or not after.guild:
        return
    if before.content != after.content and await filter_bad_content(after):
        return
    remember_edited_message(before, after)
    try:
        await log_edited_message(before, after)
    except Exception:
        logger.exception("Message log (edit) failed")


@bot.command(name="snipe")
@commands.guild_only()
async def snipe(ctx):
    """Browse recently deleted AND edited messages in this channel (◀ older / newer ▶).

    Edited messages show the text before and after the edit.
    """
    history = list(sniped_messages.get(ctx.channel.id) or []) + list(edited_messages.get(ctx.channel.id) or [])
    # Oldest -> newest by when the delete/edit happened; the browser opens on the newest.
    history.sort(key=lambda e: e.get("deleted_at") or e.get("edited_at") or discord.utils.utcnow())
    if not history:
        return await ctx.send("There isn’t a recently deleted or edited message saved for this channel.")

    view = SnipeBrowser(history, kind="snipe", author_id=ctx.author.id, timeout=120)
    embed = view._embed()
    # Single entry: still show buttons disabled appropriately via _sync_buttons
    msg = await ctx.send(embed=embed, view=view, allowed_mentions=discord.AllowedMentions.none())
    view.message = msg


@bot.command(name="editsnipe", aliases=["esnipe"])
@commands.guild_only()
async def editsnipe(ctx):
    """Browse recently edited messages in this channel (◀ older / newer ▶)."""
    history = edited_messages.get(ctx.channel.id) or []
    if not history:
        return await ctx.send("There isn’t a recently edited message saved for this channel.")

    view = SnipeBrowser(history, kind="editsnipe", author_id=ctx.author.id, timeout=120)
    embed = view._embed()
    msg = await ctx.send(embed=embed, view=view, allowed_mentions=discord.AllowedMentions.none())
    view.message = msg


def _get_last_riddle_at(guild_id):
    row = db.execute(
        "SELECT last_riddle_at FROM galaxy_meta WHERE guild_id=?",
        (guild_id,),
    ).fetchone()
    return float(row[0]) if row and row[0] is not None else None


def _set_last_riddle_at(guild_id, when=None):
    when = time.time() if when is None else float(when)
    db.execute(
        "INSERT INTO galaxy_meta(guild_id, last_riddle_at) VALUES(?, ?) "
        "ON CONFLICT(guild_id) DO UPDATE SET last_riddle_at=excluded.last_riddle_at",
        (guild_id, when),
    )
    db.commit()


async def _handle_riddle_guess(channel, author, guess_text, message=None):
    """Shared answer checker for reply-guesses and +riddle <answer>."""
    active = active_galaxy_questions.get(channel.guild.id)
    if not active:
        return False
    def _normalize_riddle_answer(value):
        value = (value or "").casefold().strip()
        # Treat common punctuation, separators and spacing as equivalent.
        value = re.sub(r"[^a-z0-9]+", " ", value)
        return re.sub(r"\s+", " ", value).strip()

    def _strip_simple_inflection(value):
        """Singular/plural / light suffix normalization for short English answers."""
        value = (value or "").strip()
        if len(value) <= 2:
            return value
        for suffix in ("ing", "ed", "ies", "es", "s"):
            if value.endswith(suffix) and len(value) - len(suffix) >= 3:
                stem = value[: -len(suffix)]
                if suffix == "ies":
                    stem = stem + "y"
                return stem
        return value

    def _edit_distance(a, b):
        if a == b:
            return 0
        if not a:
            return len(b)
        if not b:
            return len(a)
        # small strings only — riddle answers are short
        if len(a) > 48 or len(b) > 48:
            return 99
        prev = list(range(len(b) + 1))
        for i, ca in enumerate(a, 1):
            curr = [i]
            for j, cb in enumerate(b, 1):
                ins = curr[j - 1] + 1
                delete = prev[j] + 1
                sub = prev[j - 1] + (ca != cb)
                curr.append(min(ins, delete, sub))
            prev = curr
        return prev[-1]

    def _riddle_guess_matches(guess, accepted_set):
        """Lenient match: exact, plural, containment, small typos / extra letters."""
        if not guess:
            return False
        guess_c = re.sub(r"\s+", "", guess)
        accepted_list = [a for a in accepted_set if a]
        accepted_compact = {re.sub(r"\s+", "", a) for a in accepted_list}

        if guess in accepted_set or guess_c in accepted_compact:
            return True

        guess_stem = _strip_simple_inflection(guess_c)
        for a in accepted_list:
            a_c = re.sub(r"\s+", "", a)
            a_stem = _strip_simple_inflection(a_c)
            # glove / gloves / gloving
            if guess_stem and a_stem and guess_stem == a_stem and len(a_stem) >= 3:
                return True
            # extra/missing letters (typos): allow 1 edit for short, 2 for longer
            max_edits = 1 if len(a_c) <= 5 else 2
            if abs(len(guess_c) - len(a_c)) <= max_edits and _edit_distance(guess_c, a_c) <= max_edits:
                return True
            # part of the answer is present (and substantial)
            if len(a_c) >= 4 and len(guess_c) >= 3:
                if a_c in guess_c or guess_c in a_c:
                    # reject tiny accidental substrings of much longer noise
                    if min(len(a_c), len(guess_c)) >= max(3, int(0.6 * max(len(a_c), len(guess_c)))):
                        return True
            # multi-word: all expected tokens appear in the guess (order-free)
            a_tokens = [t for t in a.split() if len(t) > 1]
            g_tokens = set(guess.split())
            if len(a_tokens) >= 2 and all(t in g_tokens or _strip_simple_inflection(t) in {_strip_simple_inflection(x) for x in g_tokens} for t in a_tokens):
                return True
        return False

    cleaned = _normalize_riddle_answer(guess_text)
    expected = _normalize_riddle_answer(active.get("answer", ""))
    # Accept common alternate phrasings / spellings for the riddles in the bank.
    answer_aliases = {
        "stamp": ["postage stamp", "mail stamp"],
        "needle": ["sewing needle"],
        "map": ["a map", "world map"],
        "egg": ["an egg", "eggs"],
        "footsteps": ["steps", "foot prints", "footprints"],
        "book": ["a book"],
        "light": ["sunlight", "lamp light", "lamplight"],
        "name": ["my name", "your name"],
        "bank": ["river bank", "money bank"],
        "river": ["a river"],
        "silence": ["quiet", "being quiet"],
        "coin": ["a coin", "coins"],
        "cold": ["a cold", "common cold"],
        "mailbox": ["postbox", "letterbox"],
        "future": ["the future"],
        "telephone": ["phone", "telephone rings", "a telephone"],
        "leg": ["a leg", "legs"],
        "hole": ["a hole"],
        "deck of cards": ["cards", "a deck of cards", "playing cards", "deck"],
        "fire": ["a fire", "flame", "flames"],
        "his son": ["son", "the son", "his child", "child"],
        "short": ["shorter", "the word short"],
        "keyboard": ["computer keyboard", "a keyboard"],
        "1 2 3": ["123", "1 2 3", "one two three", "one two and three", "1, 2, 3"],
        "barber": ["a barber", "barber shop"],
        "queue": ["q", "the letter q"],
        "three people": ["grandfather father son", "grandfather, father and son", "grandpa dad son", "3 people"],
        "m": ["letter m", "the letter m"],
        "pencil lead": ["graphite", "pencil graphite", "lead", "pencil lead graphite"],
        "9": ["nine", "6 upside down", "six when turned upside down"],
        "temperature": ["heat", "thermometer reading"],
        "secret": ["a secret"],
        "dozens": ["dozen", "12", "twelve"],
        "glove": ["gloves", "a glove"],
        "gloves": ["glove", "a glove"],
        "seven": ["7", "vii"],
        "remove s": ["take away s", "drop the s", "delete s", "remove the s", "seven without s"],
        "all of them": ["all", "every month", "all 12", "all twelve", "12"],
        "all married": ["they are married", "married", "no single people", "everyone is married"],
        "horse named friday": ["friday the horse", "his horse was friday", "horse friday", "a horse named friday"],
        "photograph": ["photo", "picture", "a photograph", "camera photo"],
        "teapot": ["tea pot", "a teapot"],
        "mount everest": ["everest", "mt everest", "mt. everest"],
        "what": ["the word what"],
        "tea bag": ["teabag", "a tea bag"],
        "sponge": ["a sponge"],
        "bed": ["a bed"],
        "corn on the cob": ["corn", "corncob", "corn cob"],
        "cloud": ["a cloud", "clouds"],
        "hiccups": ["hiccup", "he had hiccups"],
        "battery": ["a battery"],
        "bottle": ["a bottle"],
        "envelope": ["an envelope"],
        "bubble": ["a bubble", "soap bubble"],
        "mushroom": ["a mushroom"],
        "e": ["letter e", "the letter e"],
        "charcoal": ["coal", "char coal"],
        "fingernail": ["nail", "finger nail", "nails"],
        "artichoke": ["artichoke heart", "an artichoke"],
        "smoke": ["a smoke"],
        "cracked egg": ["cracked", "free egg", "starter egg"],
        "brookhaven": ["brookhaven rp", "brook haven"],
        "race reroll": ["reroll", "race roll", "reroll race"],
        "murderer sheriff innocent": ["murderer, sheriff, innocent", "sheriff murderer innocent", "innocent murderer sheriff", "murderer innocent sheriff"],
        "restart": ["start over", "go back to start", "reset", "begin again"],
        "coins": ["coin", "pet coins"],
        "police car": ["cop car", "police vehicle"],
        "golden knife": ["gold knife", "knife phase"],
        "royale high": ["rh", "royalehigh"],
        "rush": ["the rush", "rush entity"],
        "piggy": ["piggy character", "mrs piggy"],
        "iron": ["iron ingots", "iron bars"],
        "survive": ["survival", "stay alive"],
        "treasure": ["the treasure"],
        "pollen": ["flower pollen"],
        "roleplay": ["rp", "role play"],
        "fps": ["first person shooter", "first-person shooter", "shooter"],
        "crops": ["plants", "vegetables", "produce"],
        "fishing": ["catch fish", "fish"],
        "brainrot": ["brain rots", "brainrots"],
        "stats": ["stat", "power", "attributes"],
        "house": ["home", "a house", "houses"],
        "gun": ["revolver", "pistol", "sheriff gun"],
        "community": ["players", "user created", "player made"],
        "devil fruits": ["devil fruit", "one piece fruits"],
        "flyable": ["fly", "flying", "fly potion", "flyable pet"],
        "bank robbery": ["bank", "the bank", "rob the bank", "bank heist"],
        "100": ["one hundred", "door 100", "door hundred"],
        "huge": ["huge pets", "huges"],
        "luau": ["lua", "roblox lua"],
        "underwater": ["underwater facility", "ocean facility", "hadal"],
        "deflect": ["parry", "hit the ball", "click"],
        "strength": ["power", "muscle"],
        "pizza place": ["pizza", "the pizza place"],
        "escape": ["flee", "get out"],
        "friends": ["rainbow friends", "the friends"],
        "auras": ["aura", "rolls"],
        "melee": ["sword fighting", "close combat"],
        "cars": ["vehicles", "car"],
    }
    accepted = {_normalize_riddle_answer(expected)}
    accepted.update(_normalize_riddle_answer(x) for x in answer_aliases.get(expected, []))
    # Always allow simple plural/singular of the official answer
    exp_c = re.sub(r"\s+", "", expected)
    if exp_c.endswith("s") and len(exp_c) > 3:
        accepted.add(_normalize_riddle_answer(expected.rstrip("s")))
    else:
        accepted.add(_normalize_riddle_answer(expected + "s"))

    if _riddle_guess_matches(cleaned, accepted):
        reward = random.randint(GALAXY_QUESTION_REWARD_MIN, GALAXY_QUESTION_REWARD_MAX)
        change_coins(channel.guild.id, author.id, reward)
        active_galaxy_questions.pop(channel.guild.id, None)
        result_panel = discord.Embed(
            title="GALAXY  /  CORRECT ANSWER",
            description=(
                f"{author.mention} got it! Random reward: "
                f"**{reward:,} Galaxy Coins**\n"
                f"Balance is now **{get_coin_balance(channel.guild.id, author.id):,}**."
            ),
            color=SUCCESS_COLOR,
            timestamp=discord.utils.utcnow(),
        )
        result_panel.set_footer(text="GALAXY  ·  COMMUNITY GAME")
        coin_file = apply_galaxy_coin_icon(result_panel)
        if coin_file:
            await channel.send(embed=result_panel, file=coin_file, allowed_mentions=discord.AllowedMentions.none())
        else:
            await channel.send(embed=result_panel, allowed_mentions=discord.AllowedMentions.none())
        await send_mod_log(
            channel.guild,
            f"🎁 **Riddle reward**\nWinner: {author} (`{author.id}`)"
            f"\nReward: **{reward:,} Galaxy Coins**\nChannel: <#{channel.id}>",
        )
        return True

    active["wrong_guesses"] = active.get("wrong_guesses", 0) + 1
    hints = active.get("hints", [])
    hints_used = active.get("hints_used", 0)
    hint_limit = min(int(active.get("hint_limit", 3)), len(hints))
    if hints_used < hint_limit:
        hint_number = hints_used + 1
        active["hints_used"] = hint_number
        await send_panel(
            channel,
            f"❌ Nope. **Hint {hint_number}/{hint_limit}:** {hints[hint_number - 1]}",
            title="GALAXY  /  RIDDLE",
        )
    elif message is not None:
        try:
            await message.add_reaction("❌")
        except (discord.Forbidden, discord.HTTPException):
            pass
    else:
        await send_panel(
            channel,
            "❌ Nope — and you're out of hints. Keep trying!",
            title="GALAXY  /  RIDDLE",
        )
    return False


async def _dm_riddle_answer(guild, channel, question, riddle_message=None):
    """DM the configured user the answer whenever a riddle is posted."""
    user_id = RIDDLE_ANSWER_DM_USER_ID
    if not user_id:
        return
    try:
        user = bot.get_user(user_id) or await bot.fetch_user(user_id)
    except (discord.NotFound, discord.HTTPException):
        logger.warning("Could not fetch riddle-answer DM user %s", user_id)
        return
    jump = ""
    if riddle_message is not None:
        jump = f"\n[Jump to riddle]({riddle_message.jump_url})"
    elif guild and channel:
        jump = f"\nChannel: {channel.mention} in **{guild.name}**"
    answer = question.get("answer", "???")
    difficulty = question.get("difficulty", "Medium")
    qtext = question.get("question", "???")
    hints = question.get("hints") or []
    hint_lines = "\n".join(f"• {h}" for h in hints[:3]) if hints else "• (none)"
    embed = discord.Embed(
        title="GALAXY  /  RIDDLE ANSWER (STAFF)",
        description=(
            f"**[{difficulty}]** {qtext}\n\n"
            f"**Answer:** ||{discord.utils.escape_markdown(str(answer))}||\n\n"
            f"**Hints:**\n{hint_lines}{jump}"
        ),
        color=GALAXY_ACCENT,
        timestamp=discord.utils.utcnow(),
    )
    embed.set_footer(text=f"GALAXY  ·  PRIVATE  ·  guild {getattr(guild, 'id', '?')}")
    try:
        await user.send(embed=embed)
    except (discord.Forbidden, discord.HTTPException):
        logger.warning(
            "Could not DM riddle answer to %s — user must share a server and allow DMs from server members",
            user_id,
        )


async def _post_galaxy_riddle(guild, channel, hint_limit=3, ping_role=True):
    RIDDLE_PING_ROLE_ID = 1549925951373058241
    previous = active_galaxy_questions.pop(guild.id, None)
    if previous is not None:
        try:
            await send_panel(channel, f"⌛ Round over. The answer was **{previous['answer']}**.",
                             title="GALAXY  /  RIDDLE")
        except (discord.Forbidden, discord.HTTPException):
            logger.exception("Could not post the previous riddle answer.")

    question = _draw_galaxy_riddle(guild.id)
    hint_limit = max(1, min(int(hint_limit), len(question.get("hints", []))))
    active_galaxy_questions[guild.id] = {
        **question, "hints_used": 0, "wrong_guesses": 0, "message_id": None,
        "channel_id": channel.id, "hint_limit": hint_limit, "allow_channel_guesses": True,
    }
    riddle_msg = None
    try:
        riddle_embed = build_galaxy_embed(
            f"**[{question.get('difficulty', 'Medium')} RIDDLE]**\n**{question['question']}**\n\n"
            f"Guess the riddle for Galaxy Coins!\n"
            f"Reply to this message or type your guess in this channel. Wrong guesses get a hint "
            f"(up to {hint_limit}). First correct answer wins a random "
            f"**{GALAXY_QUESTION_REWARD_MIN}–{GALAXY_QUESTION_REWARD_MAX} Galaxy Coins**!",
            title="GALAXY  /  RIDDLE", color=GALAXY_ACCENT,
            footer="GALAXY  ·  COMMUNITY GAME",
        )
        # Only sometimes ping the riddle / "dead chat" role so it doesn't spam every round.
        do_ping = bool(ping_role) and random.random() < float(RIDDLE_PING_CHANCE)
        content = f"<@&{RIDDLE_PING_ROLE_ID}>" if do_ping else None
        allowed = (
            discord.AllowedMentions(roles=[discord.Object(id=RIDDLE_PING_ROLE_ID)])
            if do_ping
            else discord.AllowedMentions.none()
        )
        riddle_msg = await channel.send(content=content, embed=riddle_embed, allowed_mentions=allowed)
        active_galaxy_questions[guild.id]["message_id"] = riddle_msg.id
        if channel.id == GALAXY_GAME_CHANNEL_ID:
            _set_last_riddle_at(guild.id)
    except (discord.Forbidden, discord.HTTPException):
        active_galaxy_questions.pop(guild.id, None)
        logger.exception("Could not post a new Galaxy riddle.")
        return

    # Always DM the answer to the configured staff user (scheduled + manual +riddle).
    try:
        await _dm_riddle_answer(guild, channel, question, riddle_msg)
    except Exception:
        logger.exception("Riddle answer DM failed")


async def galaxy_game_scheduler():
    # Posts a riddle every 30 minutes.
    # last_riddle_at is saved in sqlite so code updates / restarts do NOT
    # fire a new riddle early — the bot only posts when the full interval is up.
    await bot.wait_until_ready()
    while not bot.is_closed():
        now = time.time()
        sleep_for = GALAXY_GAME_INTERVAL_SECONDS
        for guild in bot.guilds:
            last = _get_last_riddle_at(guild.id)
            if last is None:
                # first boot for this guild — start the 30m clock, don't post yet
                _set_last_riddle_at(guild.id, now)
                remaining = float(GALAXY_GAME_INTERVAL_SECONDS)
                logger.info(
                    "Riddle timer started for guild %s — next post in 30m",
                    guild.id,
                )
            else:
                remaining = float(GALAXY_GAME_INTERVAL_SECONDS) - (now - last)

            if remaining <= 0:
                channel = await fetch_guild_text_channel(guild, GALAXY_GAME_CHANNEL_ID)
                if channel is None or not isinstance(channel, discord.TextChannel):
                    logger.warning(
                        "Riddle channel %s is unavailable in guild %s (%s)",
                        GALAXY_GAME_CHANNEL_ID, guild.name, guild.id
                    )
                    # don't tight-loop if the channel is missing — push the timer forward
                    _set_last_riddle_at(guild.id, now)
                    remaining = float(GALAXY_GAME_INTERVAL_SECONDS)
                else:
                    await _post_galaxy_riddle(guild, channel)
                    remaining = float(GALAXY_GAME_INTERVAL_SECONDS)
            sleep_for = min(sleep_for, max(5.0, remaining))

        await asyncio.sleep(sleep_for)


def _coin_display_name(guild, user_id):
    """Best-effort name for the leaderboard (member nick > username > id)."""
    member = guild.get_member(user_id)
    if member is not None:
        return member.display_name
    user = guild.get_member(user_id) or bot.get_user(user_id)
    if user is not None:
        return getattr(user, "display_name", None) or getattr(user, "name", None) or f"User {user_id}"
    return f"User {user_id}"


def build_coin_leaderboard(guild, viewer_id=None):
    """Top 15 by balance, total economy stats, and the viewer's real rank."""
    rows = db.execute(
        "SELECT user_id, balance FROM galaxy_coins "
        "WHERE guild_id=? AND balance > 0 "
        "ORDER BY balance DESC, user_id ASC LIMIT 15",
        (guild.id,),
    ).fetchall()

    totals = _safe_coin_totals(db, "WHERE guild_id=? AND balance > 0", (guild.id,))
    holders = int(totals[0] or 0)
    total_coins = int(totals[1] or 0)

    embed = discord.Embed(
        title="GALAXY  /  COIN LEADERBOARD",
        color=GALAXY_ACCENT,
        timestamp=discord.utils.utcnow(),
    )

    if not rows:
        embed.description = "No one has Galaxy Coins yet.\nClaim `+daily`, win a riddle, or get trading."
    else:
        medals = {1: "🥇", 2: "🥈", 3: "🥉"}
        lines = []
        for index, (user_id, balance) in enumerate(rows, start=1):
            bal = int(balance or 0)
            name = discord.utils.escape_markdown(_coin_display_name(guild, user_id))
            rank = medals.get(index, f"`#{index}`")
            share = (bal / total_coins * 100) if total_coins > 0 else 0.0
            you = "  ← **you**" if viewer_id and int(user_id) == int(viewer_id) else ""
            lines.append(
                f"{rank} **{name}**{you}\n"
                f"┗ `{bal:,}` coins · `{share:.1f}%` of the economy"
            )
        embed.description = "\n".join(lines)

    # viewer's exact rank if they asked via the command
    if viewer_id is not None:
        viewer_bal = get_coin_balance(guild.id, viewer_id)
        if viewer_bal > 0:
            higher = db.execute(
                "SELECT COUNT(*) FROM galaxy_coins "
                "WHERE guild_id=? AND balance > ?",
                (guild.id, viewer_bal),
            ).fetchone()[0]
            # ties: people with same balance and lower user_id rank above (matches ORDER BY)
            same_ahead = db.execute(
                "SELECT COUNT(*) FROM galaxy_coins "
                "WHERE guild_id=? AND balance=? AND user_id<?",
                (guild.id, viewer_bal, viewer_id),
            ).fetchone()[0]
            rank_num = int(higher or 0) + int(same_ahead or 0) + 1
            embed.add_field(
                name="Your rank",
                value=f"**#{rank_num}** · `{viewer_bal:,}` coins",
                inline=True,
            )
        else:
            embed.add_field(
                name="Your rank",
                value="Unranked · `0` coins",
                inline=True,
            )

    embed.add_field(name="Players", value=f"**{holders:,}** with coins", inline=True)
    embed.add_field(name="Total coins", value=f"**{total_coins:,}**", inline=True)
    embed.set_footer(text="GALAXY  ·  TOP 15  ·  LIVE FROM DATABASE  ·  AUTO EVERY 3H")
    apply_galaxy_coin_icon(embed)
    return embed


async def galaxy_leaderboard_scheduler():
    """Keep one leaderboard message per guild updated instead of spamming new ones."""
    await bot.wait_until_ready()
    while not bot.is_closed():
        for guild in bot.guilds:
            channel = await fetch_guild_text_channel(guild, GALAXY_LEADERBOARD_CHANNEL_ID)
            if channel is None or not isinstance(channel, discord.TextChannel):
                continue
            embed = build_coin_leaderboard(guild)
            row = db.execute(
                "SELECT leaderboard_message_id FROM galaxy_meta WHERE guild_id=?",
                (guild.id,),
            ).fetchone()
            msg_id = int(row[0]) if row and row[0] else None
            sent_or_edited = False
            try:
                existing = None
                if msg_id:
                    try:
                        existing = await channel.fetch_message(msg_id)
                    except discord.NotFound:
                        existing = None
                if existing is None:
                    existing = await _find_own_panel(channel, embed.title)
                    if existing is not None:
                        db.execute(
                            "INSERT INTO galaxy_meta(guild_id, leaderboard_message_id) VALUES(?, ?) "
                            "ON CONFLICT(guild_id) DO UPDATE SET leaderboard_message_id=excluded.leaderboard_message_id",
                            (guild.id, existing.id),
                        )
                        db.commit()
                if existing is not None:
                    await existing.edit(embed=embed, allowed_mentions=discord.AllowedMentions.none())
                    sent_or_edited = True
            except discord.HTTPException:
                # Try again next round instead of posting a duplicate.
                logger.exception("Could not update coin leaderboard in guild %s", guild.id)
                continue
            if not sent_or_edited:
                try:
                    coin_file = galaxy_coin_icon_file()
                    send_kwargs = {"embed": embed, "allowed_mentions": discord.AllowedMentions.none()}
                    if coin_file:
                        send_kwargs["file"] = coin_file
                    new_msg = await channel.send(**send_kwargs)
                    db.execute(
                        "INSERT INTO galaxy_meta(guild_id, leaderboard_message_id) VALUES(?, ?) "
                        "ON CONFLICT(guild_id) DO UPDATE SET leaderboard_message_id=excluded.leaderboard_message_id",
                        (guild.id, new_msg.id),
                    )
                    db.commit()
                except (discord.Forbidden, discord.HTTPException):
                    logger.exception("Could not post coin leaderboard in guild %s", guild.id)
        await asyncio.sleep(GALAXY_LEADERBOARD_INTERVAL_SECONDS)


@bot.command(name="balance", aliases=["bal", "coins"])
async def galaxy_balance(ctx, member: FlexibleMember = None):
    member = member or ctx.author
    balance = get_coin_balance(ctx.guild.id, member.id)
    embed = discord.Embed(
        title="GALAXY  /  BALANCE",
        description=(
            f"{member.mention}\n"
            f"**Wallet:** {balance:,} Galaxy Coins\n"
            f"**Bank:** {get_bank_balance(ctx.guild.id, member.id):,} Galaxy Coins"
        ),
        color=GALAXY_ACCENT,
        timestamp=discord.utils.utcnow(),
    )
    embed.set_author(name=str(member.display_name), icon_url=member.display_avatar.url)
    embed.set_footer(text="GALAXY  ·  COINS")
    coin_file = apply_galaxy_coin_icon(embed)
    if coin_file:
        await ctx.send(embed=embed, file=coin_file)
    else:
        embed.set_thumbnail(url=member.display_avatar.url)
        await ctx.send(embed=embed)

@bot.command(name="tradecoins", aliases=["trade", "givecoins", "paycoins", "tipcoins"])
@commands.cooldown(1, 3, commands.BucketType.user)
async def galaxy_give_coins(ctx, member: FlexibleMember, amount: str):
    """Trade/transfer Galaxy Coins from your balance to another member."""
    if member.bot:
        return await ctx.send("Bots can’t hold or trade coins, so that trade won’t go through.")
    if member.id == ctx.author.id:
        return await ctx.send("You can’t trade coins with yourself.")
    try:
        amount = parse_coin_amount(amount, current_balance=get_coin_balance(ctx.guild.id, ctx.author.id))
    except ValueError:
        return await ctx.send("Enter a valid coin amount (for example: `500`, `2k`, `1.5m`, or `all`).")
    if amount < 1:
        return await ctx.send("Pick an amount of at least **1 Galaxy Coin**.")
    if amount > MAX_SQLITE_INT:
        return await ctx.send("That coin amount is too large.")
    success, sender_balance = transfer_coins(ctx.guild.id, ctx.author.id, member.id, amount)
    if not success:
        return await ctx.send(f"You don’t have enough coins for that trade. Your balance is **{sender_balance:,} Galaxy Coins**.")
    recipient_balance = get_coin_balance(ctx.guild.id, member.id)
    await ctx.send(
        f"🤝 **Coin Trade Complete!** {ctx.author.mention} traded **{amount:,} Galaxy Coins** to {member.mention}.\n"
        f"Your balance: **{sender_balance:,}** · {member.display_name}’s balance: **{recipient_balance:,}**."
    )
    asyncio.create_task(send_mod_log(
        ctx.guild,
        f"🤝 **Galaxy Coins trade**\nFrom: {ctx.author} (`{ctx.author.id}`)\n"
        f"To: {member} (`{member.id}`)\nAmount: **{amount:,}**"
    ))


@bot.command(name="addcoins", aliases=["coinadd"])
@require_staff_rank(5)
async def galaxy_add_coins(ctx, member: FlexibleMember, amount: str, *, reason="Staff adjustment"):
    try:
        amount = parse_coin_amount(amount)
    except ValueError:
        return await ctx.send("Enter a valid coin amount (for example: `500`, `10k`, or `1m`).")
    if amount < 1:
        return await ctx.send("The amount needs to be at least **1**.")
    amount = min(amount, MAX_SQLITE_INT)
    change_coins(ctx.guild.id, member.id, amount)
    await ctx.send(f"➕ Added **{amount:,} Galaxy Coins** to {member.mention}. "
                   f"New balance: **{get_coin_balance(ctx.guild.id, member.id):,}**.")
    asyncio.create_task(send_mod_log(ctx.guild, f"➕ **Galaxy Coins added**\nUser: {member} (`{member.id}`)\n"
                                                f"Amount: **{amount:,}**\nBy: {ctx.author} (`{ctx.author.id}`)\nReason: {reason}"))


@bot.command(name="removecoins", aliases=["coinremove", "takecoins"])
@require_staff_rank(5)
async def galaxy_remove_coins(ctx, member: FlexibleMember, amount: str, *, reason="Staff adjustment"):
    current = get_coin_balance(ctx.guild.id, member.id)
    try:
        amount = parse_coin_amount(amount, current_balance=current)
    except ValueError:
        return await ctx.send("Enter a valid coin amount (for example: `500`, `10k`, or `all`).")
    if amount < 1:
        return await ctx.send("The amount needs to be at least **1**.")
    removed = min(amount, current)
    change_coins(ctx.guild.id, member.id, -removed)
    await ctx.send(f"➖ Removed **{removed:,} Galaxy Coins** from {member.mention}. "
                   f"New balance: **{get_coin_balance(ctx.guild.id, member.id):,}**.")
    asyncio.create_task(send_mod_log(ctx.guild, f"➖ **Galaxy Coins removed**\nUser: {member} (`{member.id}`)\n"
                                                f"Amount: **{removed:,}**\nBy: {ctx.author} (`{ctx.author.id}`)\nReason: {reason}"))


@bot.command(name="setcoins", aliases=["coinset"])
@require_staff_rank(5)
async def galaxy_set_coins(ctx, member: FlexibleMember, amount: str, *, reason="Staff adjustment"):
    try:
        amount = parse_coin_amount(amount)
    except ValueError:
        return await ctx.send("Enter a valid coin amount (for example: `0`, `500`, `10k`, or `1m`).")
    if amount < 0:
        return await ctx.send("I can’t set someone’s balance below zero.")
    amount = min(amount, MAX_SQLITE_INT)
    previous = get_coin_balance(ctx.guild.id, member.id)
    set_coin_balance(ctx.guild.id, member.id, amount)
    await ctx.send(f"⚙️ Set {member.mention}'s balance from **{previous:,}** to **{amount:,}**.")
    asyncio.create_task(send_mod_log(ctx.guild, f"⚙️ **Galaxy Coins balance set**\nUser: {member} (`{member.id}`)\n"
                                                f"Previous: **{previous:,}**\nNew: **{amount:,}**\n"
                                                f"By: {ctx.author} (`{ctx.author.id}`)\nReason: {reason}"))


@bot.command(name="leaderboard", aliases=["topcoins", "richest"])
async def galaxy_coin_leaderboard(ctx):
    embed = build_coin_leaderboard(ctx.guild, viewer_id=ctx.author.id)
    coin_file = galaxy_coin_icon_file()
    if coin_file:
        await ctx.send(embed=embed, file=coin_file)
    else:
        await ctx.send(embed=embed)


@bot.command(name="daily")
@commands.cooldown(1, 5, commands.BucketType.user)
async def galaxy_daily(ctx):
    row = db.execute("SELECT last_daily FROM galaxy_coins WHERE guild_id=? AND user_id=?", (ctx.guild.id, ctx.author.id)).fetchone()
    if row and row[0]:
        from datetime import datetime, timezone
        try:
            raw = str(row[0]).strip().replace(" ", "T", 1)
            # SQLite CURRENT_TIMESTAMP is "YYYY-MM-DD HH:MM:SS" (UTC)
            last = datetime.fromisoformat(raw)
            if last.tzinfo is None:
                last = last.replace(tzinfo=timezone.utc)
            remaining = timedelta(hours=24) - (datetime.now(timezone.utc) - last)
            if remaining.total_seconds() > 0:
                hours = int(remaining.total_seconds() // 3600)
                minutes = int((remaining.total_seconds() % 3600) // 60)
                return await ctx.send(f"You’ve already claimed today’s reward. Come back in **{hours}h {minutes}m**.")
        except (ValueError, TypeError):
            logger.exception("Could not parse last_daily for user %s: %r", ctx.author.id, row[0])
    reward = random.randint(200, 350)
    db.execute("INSERT INTO galaxy_coins(guild_id,user_id,balance,last_daily) VALUES(?,?,?,CURRENT_TIMESTAMP) "
               "ON CONFLICT(guild_id,user_id) DO UPDATE SET balance=balance+excluded.balance,last_daily=CURRENT_TIMESTAMP",
               (ctx.guild.id, ctx.author.id, reward))
    db.commit()
    save_coin_backup()
    bal = get_coin_balance(ctx.guild.id, ctx.author.id)
    daily_embed = build_galaxy_embed(
        f"🎁 {ctx.author.mention} claimed their daily drop!\n\n"
        f"**+{reward:,}** Galaxy Coins\n"
        f"Balance: **{bal:,}**",
        title="GALAXY  /  DAILY",
        color=SUCCESS_COLOR,
        footer="GALAXY  ·  COINS",
    )
    coin_file = apply_galaxy_coin_icon(daily_embed)
    if coin_file:
        await ctx.send(embed=daily_embed, file=coin_file)
    else:
        await ctx.send(embed=daily_embed)

@bot.command(name="riddle", aliases=["riddles"])
@commands.cooldown(1, 3, commands.BucketType.user)
async def galaxy_riddle_cmd(ctx, *, guess: str = None):
    """Staff: +riddle [1-3] starts in this channel. Everyone: +riddle <answer> guesses."""
    active = active_galaxy_questions.get(ctx.guild.id)
    is_staff_creator = can_start_riddles(ctx.author)

    # Staff can start a new round in the channel where they invoke this command.
    if is_staff_creator and (guess is None or guess.strip().isdigit()):
        hint_limit = 3 if not guess else int(guess.strip())
        if not 1 <= hint_limit <= 3:
            return await ctx.send("Hint count must be between **1 and 3**. Example: `+riddle 2`.")
        await _post_galaxy_riddle(ctx.guild, ctx.channel, hint_limit=hint_limit, ping_role=True)
        return

    if guess:
        if not active:
            return await ctx.send(
                embed=build_galaxy_embed(
                    "There’s no active riddle right now. Scheduled riddles post in the riddle channel every **30 minutes**.",
                    title="GALAXY  /  RIDDLE", color=WARN_COLOR, footer="GALAXY  ·  COMMUNITY GAME",
                )
            )
        await _handle_riddle_guess(ctx.channel, ctx.author, guess)
        return

    if active:
        msg_id = active.get("message_id")
        jump = f"\n[Jump to riddle message](https://discord.com/channels/{ctx.guild.id}/{active.get('channel_id', GALAXY_GAME_CHANNEL_ID)}/{msg_id})" if msg_id else ""
        await ctx.send(embed=build_galaxy_embed(
            f"**{active.get('question', '???')}**\n\n"
            f"Reply to the riddle message or type your answer in <#{active.get('channel_id', GALAXY_GAME_CHANNEL_ID)}> / use `{PREFIX}riddle <answer>`.\n"
            f"Hints used: **{active.get('hints_used', 0)}/{active.get('hint_limit', 3)}** · Reward: **{GALAXY_QUESTION_REWARD_MIN}–{GALAXY_QUESTION_REWARD_MAX}** coins{jump}",
            title="GALAXY  /  RIDDLE", color=GALAXY_ACCENT, footer="GALAXY  ·  COMMUNITY GAME",
        ))
        return

    last = _get_last_riddle_at(ctx.guild.id)
    if last is None:
        wait_txt = "about **30 minutes** after the bot starts tracking"
    else:
        remaining = max(0, GALAXY_GAME_INTERVAL_SECONDS - (time.time() - last))
        mins, secs = int(remaining // 60), int(remaining % 60)
        wait_txt = f"**{mins}m {secs}s**" if mins else f"**{secs}s**"
    await ctx.send(embed=build_galaxy_embed(
        f"No riddle is active right now.\nNext scheduled one posts in <#{GALAXY_GAME_CHANNEL_ID}> in {wait_txt}.",
        title="GALAXY  /  RIDDLE", color=GALAXY_COLOR, footer="GALAXY  ·  COMMUNITY GAME",
    ))


@bot.command(name="coinflip", aliases=["cf", "gamble"])
@commands.cooldown(1, 2, commands.BucketType.user)
async def galaxy_gamble(ctx, amount: str, side: str = None):
    """Flip a coin. +cf 500 heads · +cf all t · +cf 2k. No edit-loop animation."""
    try:
        amount = parse_coin_amount(amount, current_balance=get_coin_balance(ctx.guild.id, ctx.author.id))
    except ValueError:
        return await ctx.send(
            f"Enter a valid bet.\n"
            f"Examples: `{PREFIX}cf 100` · `{PREFIX}cf 2k heads` · `{PREFIX}cf all tails`"
        )
    if amount < 1:
        return await ctx.send("Minimum bet is **1 Galaxy Coin**.")

    choice = None
    if side is not None:
        cleaned = side.strip().lower()
        if cleaned in ("heads", "head", "h"):
            choice = "heads"
        elif cleaned in ("tails", "tail", "t"):
            choice = "tails"
        else:
            return await ctx.send(
                f"Side has to be **heads** or **tails** (or leave it blank).\n"
                f"Example: `{PREFIX}cf 250 tails`"
            )

    # Debit first, atomically. No Discord animation/edit loop is used.
    try:
        success, balance = spend_coins(ctx.guild.id, ctx.author.id, amount)
    except Exception:
        logger.exception("Coinflip debit failed for user %s", ctx.author.id)
        return await ctx.send("The bet couldn't safely be processed. Please try again.")
    if not success:
        return await ctx.send(f"You only have **{balance:,} Galaxy Coins**.")

    landed = random.choice(("heads", "tails"))
    won = (choice is None and landed == "heads") or (choice is not None and landed == choice)
    bet_line = f"🪙 {ctx.author.mention} bet **{amount:,}**" + (f" on **{choice}**" if choice else "")

    if won:
        # Award gross payout of 2x the wager; SQLite balances clamp at signed-int max.
        try:
            change_coins(ctx.guild.id, ctx.author.id, amount * 2)
            new_bal = get_coin_balance(ctx.guild.id, ctx.author.id)
            panel = build_galaxy_embed(
                f"``\n  🪙  {landed.upper()}\n``\n"
                f"**It landed on {landed.upper()}!**\n\n"
                f"{ctx.author.mention} **won +{amount:,}** Galaxy Coins\n"
                f"Balance: **{new_bal:,}**",
                title="GALAXY  /  YOU WON", color=SUCCESS_COLOR, footer="GALAXY  ·  CASINO",
            )
        except Exception:
            logger.exception("Coinflip payout failed for user %s bet %s", ctx.author.id, amount)
            # Best-effort return of the original stake if payout processing failed.
            try:
                change_coins(ctx.guild.id, ctx.author.id, amount)
            except Exception:
                logger.exception("Coinflip fallback refund failed for %s", ctx.author.id)
            panel = build_galaxy_embed(
                f"It landed on **{landed.upper()}**.\n\n"
                "The payout encountered a database error; a refund was attempted.",
                title="GALAXY  /  COINFLIP ERROR", color=WARN_COLOR, footer="GALAXY  ·  CASINO",
            )
    else:
        try:
            new_bal = get_coin_balance(ctx.guild.id, ctx.author.id)
        except Exception:
            new_bal = 0
        panel = build_galaxy_embed(
            f"``\n  🪙  {landed.upper()}\n``\n"
            f"**It landed on {landed.upper()}.**\n\n"
            f"{ctx.author.mention} **lost -{amount:,}** Galaxy Coins\n"
            f"Balance: **{new_bal:,}**",
            title="GALAXY  /  YOU LOST", color=ERROR_COLOR, footer="GALAXY  ·  CASINO",
        )

    # One final send only. Avoid message-edit animation, sleeps, and repeated
    # Discord API requests that can make the command appear frozen.
    try:
        await ctx.send(embed=panel)
    except discord.HTTPException:
        logger.exception("Coinflip result message failed for %s", ctx.author.id)
        # Gameplay is finalized even if Discord fails to display the result.


@bot.command(name="slots")
@commands.cooldown(1, 2, commands.BucketType.user)
async def galaxy_slots(ctx, amount: str):
    """Spin the slots. 💎 is rare and pays big."""
    try:
        amount = parse_coin_amount(amount, current_balance=get_coin_balance(ctx.guild.id, ctx.author.id))
    except ValueError:
        return await ctx.send(f"Enter a valid bet (example: `{PREFIX}slots 100`, `{PREFIX}slots 2k`, `{PREFIX}slots all`).")
    if amount < 1:
        return await ctx.send("Minimum bet is **1 Galaxy Coin**.")
    if amount > MAX_SQLITE_INT:
        return await ctx.send("That bet is way too large.")
    success, balance = spend_coins(ctx.guild.id, ctx.author.id, amount)
    if not success:
        return await ctx.send(f"You only have **{balance:,} Galaxy Coins**.")

    # weighted reel — 💎 is the rare one
    reel_pool = (
        ["🌌"] * 30
        + ["⭐"] * 25
        + ["🪐"] * 20
        + ["☄️"] * 15
        + ["💎"] * 10
    )
    show_pool = ["🌌", "⭐", "🪐", "☄️", "💎"]

    result = [random.choice(reel_pool) for _ in range(3)]
    bet_line = f"🎰 {ctx.author.mention} spun for **{amount:,}**"

    spin = await ctx.send(
        embed=build_galaxy_embed(
            f"{bet_line}\n\n『 ❔  │  ❔  │  ❔ 』\n\n*Rolling...*",
            title="GALAXY  /  SLOTS",
            color=GALAXY_ACCENT,
            footer="GALAXY  ·  CASINO",
        )
    )
    # animate a few random reel frames, then lock in the real result
    for _ in range(5):
        await asyncio.sleep(0.32)
        fake = [random.choice(show_pool) for _ in range(3)]
        try:
            await spin.edit(
                embed=build_galaxy_embed(
                    f"{bet_line}\n\n『 {fake[0]}  │  {fake[1]}  │  {fake[2]} 』\n\n*Rolling...*",
                    title="GALAXY  /  SLOTS",
                    color=GALAXY_ACCENT,
                    footer="GALAXY  ·  CASINO",
                )
            )
        except (discord.NotFound, discord.HTTPException):
            break
    await asyncio.sleep(0.35)

    reels = f"『 {result[0]}  │  {result[1]}  │  {result[2]} 』"

    if result[0] == result[1] == result[2]:
        if result[0] == "💎":
            mult, tag = 12, "💎 MEGA JACKPOT"
        elif result[0] == "☄️":
            mult, tag = 8, "☄️ SUPER WIN"
        elif result[0] == "🪐":
            mult, tag = 6, "🪐 JACKPOT"
        else:
            mult, tag = 5, "⭐ TRIPLE"
        payout = amount * mult
        change_coins(ctx.guild.id, ctx.author.id, payout)
        net = payout - amount
        panel = build_galaxy_embed(
            f"{reels}\n\n"
            f"**{tag}** — paid **{mult}x**\n"
            f"{ctx.author.mention} net **+{net:,}** Galaxy Coins\n"
            f"Balance: **{get_coin_balance(ctx.guild.id, ctx.author.id):,}**",
            title="GALAXY  /  JACKPOT",
            color=SUCCESS_COLOR,
            footer="GALAXY  ·  CASINO",
        )
    elif result[0] == result[1] or result[1] == result[2] or result[0] == result[2]:
        change_coins(ctx.guild.id, ctx.author.id, amount * 2)
        panel = build_galaxy_embed(
            f"{reels}\n\n"
            f"**Two match!** — paid **2x**\n"
            f"{ctx.author.mention} net **+{amount:,}** Galaxy Coins\n"
            f"Balance: **{get_coin_balance(ctx.guild.id, ctx.author.id):,}**",
            title="GALAXY  /  NICE HIT",
            color=SUCCESS_COLOR,
            footer="GALAXY  ·  CASINO",
        )
    else:
        panel = build_galaxy_embed(
            f"{reels}\n\n"
            f"**No match.**\n"
            f"{ctx.author.mention} lost **-{amount:,}** Galaxy Coins\n"
            f"Balance: **{get_coin_balance(ctx.guild.id, ctx.author.id):,}**",
            title="GALAXY  /  NO LUCK",
            color=ERROR_COLOR,
            footer="GALAXY  ·  CASINO",
        )
    try:
        await spin.edit(embed=panel)
    except (discord.NotFound, discord.HTTPException):
        await ctx.send(embed=panel)


@bot.command(name="dice", aliases=["roll"])
@commands.cooldown(1, 2, commands.BucketType.user)
async def galaxy_dice(ctx, amount: str):
    """Roll a d6. 4–5 pays 1.5x, 6 pays 3x. 1–3 loses."""
    try:
        amount = parse_coin_amount(amount, current_balance=get_coin_balance(ctx.guild.id, ctx.author.id))
    except ValueError:
        return await ctx.send(f"Enter a valid bet (example: `{PREFIX}dice 100`, `{PREFIX}dice all`).")
    if amount < 1:
        return await ctx.send("Minimum bet is **1 Galaxy Coin**.")
    if amount > MAX_SQLITE_INT:
        return await ctx.send("That bet is way too large.")
    success, balance = spend_coins(ctx.guild.id, ctx.author.id, amount)
    if not success:
        return await ctx.send(f"You only have **{balance:,} Galaxy Coins**.")

    roll = random.randint(1, 6)
    bet_line = f"🎲 {ctx.author.mention} wagered **{amount:,}**"
    spin = await ctx.send(
        embed=build_galaxy_embed(
            f"{bet_line}\n\n🎲 · · ·\n\n*Rolling the die...*",
            title="GALAXY  /  DICE",
            color=GALAXY_ACCENT,
            footer="GALAXY  ·  CASINO",
        )
    )
    for face in (random.randint(1, 6) for _ in range(4)):
        await asyncio.sleep(0.3)
        try:
            await spin.edit(
                embed=build_galaxy_embed(
                    f"{bet_line}\n\n🎲 **{face}**\n\n*Rolling the die...*",
                    title="GALAXY  /  DICE",
                    color=GALAXY_ACCENT,
                    footer="GALAXY  ·  CASINO",
                )
            )
        except (discord.NotFound, discord.HTTPException):
            break
    await asyncio.sleep(0.35)

    if roll == 6:
        payout = int(amount * 3)
        change_coins(ctx.guild.id, ctx.author.id, payout)
        net = payout - amount
        panel = build_galaxy_embed(
            f"🎲 Rolled a **{roll}**!\n\n"
            f"**Critical!** paid **3x**\n"
            f"{ctx.author.mention} net **+{net:,}** Galaxy Coins\n"
            f"Balance: **{get_coin_balance(ctx.guild.id, ctx.author.id):,}**",
            title="GALAXY  /  BIG ROLL",
            color=SUCCESS_COLOR,
            footer="GALAXY  ·  CASINO",
        )
    elif roll >= 4:
        payout = int(amount * 1.5)
        change_coins(ctx.guild.id, ctx.author.id, payout)
        net = payout - amount
        panel = build_galaxy_embed(
            f"🎲 Rolled a **{roll}**!\n\n"
            f"**Win!** paid **1.5x**\n"
            f"{ctx.author.mention} net **+{net:,}** Galaxy Coins\n"
            f"Balance: **{get_coin_balance(ctx.guild.id, ctx.author.id):,}**",
            title="GALAXY  /  YOU HIT",
            color=SUCCESS_COLOR,
            footer="GALAXY  ·  CASINO",
        )
    else:
        panel = build_galaxy_embed(
            f"🎲 Rolled a **{roll}**.\n\n"
            f"**Bust.**\n"
            f"{ctx.author.mention} lost **-{amount:,}** Galaxy Coins\n"
            f"Balance: **{get_coin_balance(ctx.guild.id, ctx.author.id):,}**",
            title="GALAXY  /  BUST",
            color=ERROR_COLOR,
            footer="GALAXY  ·  CASINO",
        )
    try:
        await spin.edit(embed=panel)
    except (discord.NotFound, discord.HTTPException):
        await ctx.send(embed=panel)


@bot.command(name="deposit", aliases=["dep"])
@commands.guild_only()
@commands.cooldown(1, 3, commands.BucketType.user)
async def galaxy_deposit(ctx, amount: str):
    """Move coins from your wallet into your bank (the bank can't be robbed)."""
    wallet_now = get_coin_balance(ctx.guild.id, ctx.author.id)
    try:
        amount = parse_coin_amount(amount, current_balance=wallet_now)
    except ValueError:
        return await ctx.send(f"Enter a valid amount (example: `{PREFIX}deposit 500`, `{PREFIX}deposit all`).")
    if amount < 1:
        return await ctx.send("You need to deposit at least **1 Galaxy Coin**.")
    ok, wallet, bank = _move_wallet_bank(ctx.guild.id, ctx.author.id, amount, to_bank=True)
    if not ok:
        return await ctx.send(f"You only have **{wallet:,}** Galaxy Coins in your wallet.")
    await ctx.send(embed=build_galaxy_embed(
        f"🏦 {ctx.author.mention} deposited **{amount:,}** Galaxy Coins.\n\n"
        f"**Wallet:** {wallet:,}\n**Bank:** {bank:,}\n"
        f"Banked coins can't be robbed.",
        title="GALAXY  /  DEPOSIT", color=SUCCESS_COLOR, footer="GALAXY  ·  BANK",
    ))


@bot.command(name="withdraw", aliases=["with"])
@commands.guild_only()
@commands.cooldown(1, 3, commands.BucketType.user)
async def galaxy_withdraw(ctx, amount: str):
    """Move coins from your bank back to your wallet."""
    bank_now = get_bank_balance(ctx.guild.id, ctx.author.id)
    try:
        amount = parse_coin_amount(amount, current_balance=bank_now)
    except ValueError:
        return await ctx.send(f"Enter a valid amount (example: `{PREFIX}withdraw 500`, `{PREFIX}withdraw all`).")
    if amount < 1:
        return await ctx.send("You need to withdraw at least **1 Galaxy Coin**.")
    ok, wallet, bank = _move_wallet_bank(ctx.guild.id, ctx.author.id, amount, to_bank=False)
    if not ok:
        return await ctx.send(f"You only have **{bank:,}** Galaxy Coins in your bank.")
    await ctx.send(embed=build_galaxy_embed(
        f"🏦 {ctx.author.mention} withdrew **{amount:,}** Galaxy Coins.\n\n"
        f"**Wallet:** {wallet:,}\n**Bank:** {bank:,}",
        title="GALAXY  /  WITHDRAW", color=GALAXY_ACCENT, footer="GALAXY  ·  BANK",
    ))


def _next_utc_midnight_ts():
    """Unix timestamp for the next 00:00 UTC (when daily rob attempts reset)."""
    now = datetime.now(timezone.utc)
    tomorrow = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return int(tomorrow.timestamp())


@bot.command(name="rob")
@commands.guild_only()
@commands.cooldown(1, 5, commands.BucketType.user)
async def galaxy_rob(ctx, member: FlexibleMember):
    """Try to rob another member's WALLET. Limit: 3 attempts per day."""
    if member.bot:
        return await ctx.send(embed=build_galaxy_embed(
            "Bots don't carry coins — there's nothing to take.",
            title="GALAXY  /  ROB", color=WARN_COLOR, footer="GALAXY  ·  CASINO",
        ))
    if member.id == ctx.author.id:
        return await ctx.send(embed=build_galaxy_embed(
            "You can't rob yourself.",
            title="GALAXY  /  ROB", color=WARN_COLOR, footer="GALAXY  ·  CASINO",
        ))

    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    unlimited = ROB_UNLIMITED_ROLE_ID in member_role_ids(ctx.author)
    result = rob_coins(ctx.guild.id, ctx.author.id, member.id, day, always_win=unlimited)
    status = result["status"]

    if status == "limit":
        reset_ts = _next_utc_midnight_ts()
        return await ctx.send(embed=build_galaxy_embed(
            f"{ctx.author.mention} you're out of rob attempts for today.\n\n"
            f"**Used:** {ROB_DAILY_LIMIT}/{ROB_DAILY_LIMIT}\n"
            f"**Resets:** <t:{reset_ts}:R> · <t:{reset_ts}:t> UTC\n\n"
            f"Attempts refresh every day at **00:00 UTC**.",
            title="GALAXY  /  ROB LIMIT", color=WARN_COLOR, footer="GALAXY  ·  CASINO",
        ))
    if status == "robber_poor":
        return await ctx.send(embed=build_galaxy_embed(
            f"You need at least **{ROB_MIN_ROBBER_WALLET:,}** in your wallet to attempt a rob.\n\n"
            f"**Your wallet:** {result['wallet']:,}\n"
            f"This did **not** use an attempt.",
            title="GALAXY  /  ROB", color=WARN_COLOR, footer="GALAXY  ·  CASINO",
        ))
    if status == "victim_poor":
        return await ctx.send(embed=build_galaxy_embed(
            f"{member.mention} doesn't have enough in their wallet.\n\n"
            f"Victims need at least **{ROB_MIN_VICTIM_WALLET:,}** coins on hand.\n"
            f"This did **not** use an attempt.",
            title="GALAXY  /  ROB", color=WARN_COLOR, footer="GALAXY  ·  CASINO",
        ))

    left = result["left"]
    if left is None:
        attempts_text = "**Attempts left:** unlimited"
    else:
        attempts_text = f"**Attempts left:** {left}/{ROB_DAILY_LIMIT}"

    if status == "success":
        panel = build_galaxy_embed(
            f"🦹 {ctx.author.mention} robbed {member.mention} and got away with "
            f"**{result['amount']:,}** Galaxy Coins!\n\n"
            f"**Your wallet:** {result['wallet']:,}\n{attempts_text}",
            title="GALAXY  /  ROB SUCCESS", color=SUCCESS_COLOR, footer="GALAXY  ·  CASINO",
        )
    else:
        panel = build_galaxy_embed(
            f"🚨 {ctx.author.mention} got caught trying to rob {member.mention}.\n"
            f"Fine paid to them: **{result['amount']:,}** Galaxy Coins.\n\n"
            f"**Your wallet:** {result['wallet']:,}\n{attempts_text}",
            title="GALAXY  /  ROB FAILED", color=ERROR_COLOR, footer="GALAXY  ·  CASINO",
        )
    await ctx.send(embed=panel)
    asyncio.create_task(send_mod_log(
        ctx.guild,
        f"🦹 **Rob ({status})**\nRobber: {ctx.author} (`{ctx.author.id}`)\n"
        f"Victim: {member} (`{member.id}`)\nAmount: **{result['amount']:,}**\nAttempts left: {left}",
    ))


RESET_COINS_ROLE_IDS = {
    ROLE_IDS["main_founder"], ROLE_IDS["founder"], ROLE_IDS["co_owner"],
}


def require_coowner_role():
    async def predicate(ctx):
        return ctx.guild is not None and bool(member_role_ids(ctx.author) & RESET_COINS_ROLE_IDS)
    return commands.check(predicate)


@bot.command(name="resetcoins", aliases=["coinreset", "resetbal"])
@commands.guild_only()
@require_coowner_role()
async def galaxy_reset_coins(ctx, target: str = None, *, extra: str = ""):
    """Reset wallet + bank to 0 (Co-Owner+ only). Shows the real error if something breaks."""
    try:
        await _reset_coins_impl(ctx, target, extra)
    except Exception as exc:
        logger.exception("resetcoins failed")
        try:
            db.rollback()
        except Exception:
            pass
        await ctx.send(f"Reset failed: `{type(exc).__name__}: {str(exc)[:300]}`")


async def _reset_coins_impl(ctx, target, extra):
    """Reset wallet + bank to 0.
    +resetcoins @user
    +resetcoins all confirm   (everyone in this server)
    """
    if target is None:
        return await ctx.send(
            f"Usage: `{PREFIX}resetcoins @user` or `{PREFIX}resetcoins all confirm` "
            f"(resets wallet **and** bank)."
        )

    if target.lower() in {"all", "everyone", "server"}:
        if extra.strip().lower() != "confirm":
            return await ctx.send(embed=build_galaxy_embed(
                "This would reset **every member's** wallet and bank in this server to **0**.\n"
                f"If you're sure, run `{PREFIX}resetcoins all confirm`.",
                title="GALAXY  /  CONFIRM RESET", color=WARN_COLOR, footer="GALAXY  ·  COINS",
            ))
        holders, total = _safe_coin_totals(
            db, "WHERE guild_id=? AND (balance > 0 OR bank > 0)", (ctx.guild.id,), include_bank=True)
        db.execute("UPDATE galaxy_coins SET balance=0, bank=0 WHERE guild_id=?", (ctx.guild.id,))
        db.execute("DELETE FROM rob_log WHERE guild_id=?", (ctx.guild.id,))
        db.commit()
        save_coin_backup()
        await ctx.send(embed=build_galaxy_embed(
            f"Reset **{int(holders):,}** players and removed **{int(total):,}** Galaxy Coins in total.",
            title="GALAXY  /  ALL COINS RESET", color=ERROR_COLOR, footer="GALAXY  ·  COINS",
        ))
        asyncio.create_task(send_mod_log(
            ctx.guild,
            f"🧨 **ALL Galaxy Coins reset**\nPlayers: {int(holders):,}\nCoins removed: **{int(total):,}**\n"
            f"By: {ctx.author} (`{ctx.author.id}`)",
        ))
        return

    try:
        user = await resolve_user_arg(ctx, target)
    except commands.BadArgument:
        return await ctx.send("I couldn't find that user. Use a mention or their user ID.")
    row = db.execute(
        "SELECT balance, bank FROM galaxy_coins WHERE guild_id=? AND user_id=?",
        (ctx.guild.id, user.id),
    ).fetchone()
    old_wallet, old_bank = (int(row[0]), int(row[1])) if row else (0, 0)
    db.execute(
        "UPDATE galaxy_coins SET balance=0, bank=0 WHERE guild_id=? AND user_id=?",
        (ctx.guild.id, user.id),
    )
    db.commit()
    save_coin_backup()
    await ctx.send(embed=build_galaxy_embed(
        f"Reset {getattr(user, 'mention', user)} to **0** Galaxy Coins.\n"
        f"Removed **{old_wallet:,}** from their wallet and **{old_bank:,}** from their bank.",
        title="GALAXY  /  COINS RESET", color=WARN_COLOR, footer="GALAXY  ·  COINS",
    ))
    asyncio.create_task(send_mod_log(
        ctx.guild,
        f"🧨 **Galaxy Coins reset**\nUser: {user} (`{user.id}`)\n"
        f"Wallet removed: **{old_wallet:,}** · Bank removed: **{old_bank:,}**\n"
        f"By: {ctx.author} (`{ctx.author.id}`)",
    ))


def require_ban():
    async def predicate(ctx):
        return has_ban(ctx.author)
    return commands.check(predicate)


def require_admin_actions():
    async def predicate(ctx):
        return has_admin_actions(ctx.author)
    return commands.check(predicate)


def require_owner_actions():
    async def predicate(ctx):
        return has_owner_actions(ctx.author)
    return commands.check(predicate)


def require_staff_strike_access():
    async def predicate(ctx):
        return ctx.author.id == ctx.guild.owner_id or ctx.author.id in SPECIAL_USERS or has_staff_rank(ctx.author, 5)
    return commands.check(predicate)


def can_moderate_target(ctx, member):
    """Respect staff ladder + Discord hierarchy. Special users bypass both."""
    # Special users / server owner can run mod commands on anyone, including themselves.
    if ctx.author.id in SPECIAL_USERS or ctx.author.id == ctx.guild.owner_id:
        return True
    if member.id == ctx.author.id:
        return False
    if ctx.author.guild_permissions.administrator and member.id != ctx.guild.owner_id:
        # Admins still can't act on equal/higher Discord roles or equal+ staff ranks
        pass

    # Never allow a moderator to act on someone whose Discord highest role is
    # equal to or above theirs.
    if member.top_role >= ctx.author.top_role:
        return False

    actor_rank = effective_staff_rank(ctx.author)
    target_rank = effective_staff_rank(member)
    # Staff ranks provide an additional safeguard even if the role ordering
    # happens to be misconfigured; equal- and higher-ranked staff remain protected.
    if target_rank:
        return actor_rank > target_rank
    return True


async def sync_staff_strike_roles(guild, member_or_id):
    """Give/remove the strike-1/2/3 roles so they match how many active strikes they have."""
    if guild is None:
        return
    user_id = member_or_id.id if hasattr(member_or_id, "id") else int(member_or_id)
    member = guild.get_member(user_id)
    if member is None:
        try:
            member = await guild.fetch_member(user_id)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            return

    # purge expired first so the count is honest
    db.execute(
        f"DELETE FROM staff_strikes WHERE datetime(created_at) <= datetime('now', '-{STAFF_STRIKE_EXPIRE_DAYS} days')"
    )
    db.commit()
    count = db.execute(
        "SELECT COUNT(*) FROM staff_strikes WHERE guild_id=? AND user_id=?",
        (guild.id, user_id),
    ).fetchone()[0]
    count = int(count or 0)

    wanted = set()
    if count >= 1:
        wanted.add(STAFF_STRIKE_ONE_ROLE_ID)
    if count >= 2:
        wanted.add(STAFF_STRIKE_TWO_ROLE_ID)
    if count >= 3:
        wanted.add(STAFF_STRIKE_THREE_ROLE_ID)

    current = {r.id for r in member.roles}
    to_add = []
    to_remove = []
    for role_id in STAFF_STRIKE_LEVEL_ROLE_IDS:
        role = guild.get_role(role_id)
        if role is None:
            continue
        if role_id in wanted and role_id not in current:
            to_add.append(role)
        elif role_id not in wanted and role_id in current:
            to_remove.append(role)

    try:
        if to_add:
            await member.add_roles(*to_add, reason="Staff strike role sync")
        if to_remove:
            await member.remove_roles(*to_remove, reason="Staff strike role sync")
    except (discord.Forbidden, discord.HTTPException):
        logger.exception("Could not sync strike roles for member %s in guild %s", user_id, guild.id)


async def _strike_role_guard(before, after):
    """If someone removes a strike role they are still supposed to have, put it back.
    Roles removed legitimately (strike expired / +removestrike) are not restored because the
    database already has the lower count by the time the role is taken off."""
    try:
        if after.guild is None or after.bot:
            return
        before_ids = {r.id for r in before.roles}
        after_ids = {r.id for r in after.roles}
        removed = [rid for rid in STAFF_STRIKE_LEVEL_ROLE_IDS if rid in before_ids and rid not in after_ids]
        if not removed:
            return
        count = int(db.execute(
            "SELECT COUNT(*) FROM staff_strikes WHERE guild_id=? AND user_id=? "
            f"AND datetime(created_at) > datetime('now', '-{STAFF_STRIKE_EXPIRE_DAYS} days')",
            (after.guild.id, after.id),
        ).fetchone()[0] or 0)
        wanted = {
            STAFF_STRIKE_ONE_ROLE_ID: count >= 1,
            STAFF_STRIKE_TWO_ROLE_ID: count >= 2,
            STAFF_STRIKE_THREE_ROLE_ID: count >= 3,
        }
        restore = [after.guild.get_role(rid) for rid in removed if wanted.get(rid)]
        restore = [r for r in restore if r is not None]
        if not restore:
            return
        await after.add_roles(*restore, reason="Strike role removed while strike is still active - restored")
        asyncio.create_task(send_mod_log(
            after.guild,
            f"🛡️ **Strike role restored**\nMember: {after} (`{after.id}`)\n"
            f"Roles: {', '.join(r.name for r in restore)}\nA strike role was removed while the strike was still active.",
        ))
    except (discord.Forbidden, discord.HTTPException):
        logger.warning("Could not restore strike role for %s", getattr(after, "id", "?"))
    except Exception:
        logger.exception("strike role guard failed")


bot.add_listener(_strike_role_guard, "on_member_update")


@bot.command()
@require_perm1()
async def perms(ctx):
    """Show the staff ladder and command access."""
    role_order = {
        1: ["helper", "trial_moderator", "moderator"],
        2: ["senior_moderator", "head_moderator"],
        3: ["admin"],
        4: ["senior_admin", "junior_admin"],
        5: ["head_admin", "assistant_staff_manager", "staff_manager", "server_lead", "manager",
            "assistant_head_manager", "head_manager", "trial_director", "head_director",
            "senior_drc", "drc", "axelle", "dev"],
        6: ["main_founder", "founder", "co_owner"],
    }
    labels = {1: "MODERATION", 2: "SENIOR MODERATION", 3: "ADMINISTRATION",
              4: "SENIOR ADMINISTRATION", 5: "LEADERSHIP", 6: "OWNERSHIP"}
    sections = []
    for level in range(1, 7):
        roles = "  ·  ".join(f"<@&{ROLE_IDS[key]}>" for key in role_order[level])
        sections.append(f"**PERMISSION {level}  /  {labels[level]}**\n{roles}")
    embed = discord.Embed(title="Staff permissions", description="\n\n".join(sections), color=GALAXY_COLOR)
    embed.add_field(name="COMMAND ACCESS", value=(
        f"`{PREFIX}sanctions`  Perm 1+\n"
        f"`{PREFIX}del sanction`  Perm 2+\n`{PREFIX}kick`  Perm 3+  ·  `{PREFIX}ban`  Perm 4+\n"
        f"`{PREFIX}bl` / `{PREFIX}blacklist`  Perm 6+"), inline=False)
    embed.add_field(name="STAFF HIERARCHY", value=(
        "Higher ranks inherit lower-rank access. Staff may moderate lower-ranked members only; "
        "equal- and higher-ranked staff are protected."), inline=False)
    embed.set_footer(text="Galaxy Community  ·  Staff reference")
    await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())


@bot.command()
@require_perm1()
async def antiraid(ctx, action: str = "status"):
    action = action.lower()
    if action == "on":
        set_antiraid(ctx.guild.id, True)
        await ctx.send("✅ Anti-raid join monitoring enabled.")
        await send_mod_log(ctx.guild, f"🛡️ Anti-raid monitoring enabled by {ctx.author.mention}.")
    elif action == "off":
        set_antiraid(ctx.guild.id, False)
        await ctx.send("Anti-raid join monitoring disabled.")
        await send_mod_log(ctx.guild, f"🛡️ Anti-raid monitoring disabled by {ctx.author.mention}.")
    elif action == "status":
        await ctx.send(f"Anti-raid join monitoring: **{'ON' if antiraid_enabled(ctx.guild.id) else 'OFF'}**")
    else:
        await ctx.send("Usage: `+antiraid on`, `+antiraid off`, or `+antiraid status`.")


def can_warn_target(ctx, member):
    """+warn only needs the database, so the BOT's role position never matters.
    Normal staff can't warn anyone at/above their own role. Co Owners may warn
    people above them, except Main Founders. Main Founders can warn anyone."""
    if ctx.author.id in SPECIAL_USERS or ctx.author.id == ctx.guild.owner_id:
        return True
    if member.id == ctx.author.id:
        return False
    author_roles = member_role_ids(ctx.author)
    target_roles = member_role_ids(member)
    if ROLE_IDS["main_founder"] in author_roles:
        return True
    if ROLE_IDS["co_owner"] in author_roles:
        return ROLE_IDS["main_founder"] not in target_roles
    return can_moderate_target(ctx, member)


@bot.command()
@require_perm1()
async def warn(ctx, member: FlexibleMember, *, reason="No reason provided"):
    if not can_warn_target(ctx, member):
        return await ctx.send("You can’t warn that member because of role hierarchy.")
    db.execute(
        "INSERT INTO warnings(guild_id,user_id,moderator_id,reason) VALUES(?,?,?,?)",
        (ctx.guild.id, member.id, ctx.author.id, reason),
    )
    db.commit()
    warning_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
    sanction_id = record_sanction(ctx.guild.id, member.id, ctx.author.id, "Warn", reason,
                                  source_warning_id=warning_id)
    warn_count = db.execute(
        "SELECT COUNT(*) FROM warnings WHERE guild_id=? AND user_id=?",
        (ctx.guild.id, member.id),
    ).fetchone()[0]
    dm_msg = await dm_mod_action(member, action="Warning", moderator=ctx.author, reason=reason,
                                 guild=ctx.guild, case_id=sanction_id,
                                 note=f"You now have {warn_count} active warning(s).")
    panel = build_mod_action_embed(
        action_title="Warning issued",
        member_display=f"{member.mention}\n`{member.id}`",
        reason=reason,
        moderator=f"{ctx.author.mention}\n`{ctx.author.id}`",
        case_id=sanction_id,
        extra_fields=[("Active warnings", f"`{warn_count}`", True), dm_status_field(dm_msg)],
        color=WARN_COLOR,
        thumbnail_url=getattr(member.display_avatar, "url", None),
    )
    await ctx.send(embed=panel)
    await send_mod_log(
        ctx.guild,
        f"⚠️ **Warning**\nUser: {member} (`{member.id}`)\n"
        f"Moderator: {ctx.author} (`{ctx.author.id}`)\nReason: {reason}\nCase: #{sanction_id}",
    )


@bot.command()
@require_perm1()
async def warnings(ctx, member: FlexibleMember):
    rows = db.execute(
        "SELECT id, reason, created_at, moderator_id FROM warnings "
        "WHERE guild_id=? AND user_id=? ORDER BY id DESC LIMIT 10",
        (ctx.guild.id, member.id),
    ).fetchall()
    embed = discord.Embed(
        title="GALAXY  /  WARNING HISTORY",
        color=WARN_COLOR,
        timestamp=discord.utils.utcnow(),
    )
    embed.set_author(name="STEAL A GALACTICROT  ·  MODERATION")
    embed.description = f"Records for {member.mention} (`{member.id}`)"
    if not rows:
        embed.add_field(name="Warnings", value="No warnings on record.", inline=False)
    else:
        lines = []
        for row in rows:
            wid, reason, created_at, mod_id = row
            safe = discord.utils.escape_markdown(discord.utils.escape_mentions(reason or "No reason"))
            lines.append(f"`#{wid}` — {safe}\n┗ <@{mod_id}> · {created_at}")
        embed.add_field(name=f"Latest {len(rows)}", value="\n".join(lines)[:1024], inline=False)
    embed.set_footer(text="GALAXY  ·  STAFF ACTION")
    await ctx.send(embed=embed)


@bot.command()
@require_perm1()
async def clearwarns(ctx, member: FlexibleMember):
    # Keep the legacy warnings table and unified sanctions history in sync.
    warning_ids = [
        row[0] for row in db.execute(
            "SELECT id FROM warnings WHERE guild_id=? AND user_id=?",
            (ctx.guild.id, member.id),
        ).fetchall()
    ]
    if warning_ids:
        placeholders = ",".join("?" for _ in warning_ids)
        db.execute(
            f"DELETE FROM sanctions WHERE guild_id=? AND sanction_type='Warn' "
            f"AND source_warning_id IN ({placeholders})",
            (ctx.guild.id, *warning_ids),
        )
    db.execute("DELETE FROM warnings WHERE guild_id=? AND user_id=?", (ctx.guild.id, member.id))
    db.commit()
    dm_msg = await dm_mod_action(member, action="Warnings cleared", moderator=ctx.author,
                                 reason=f"Cleared {len(warning_ids)} warning(s) from your record.",
                                 guild=ctx.guild, color=SUCCESS_COLOR)
    panel = build_mod_action_embed(
        action_title="GALAXY  /  WARNINGS CLEARED",
        member_display=f"{member.mention}\n`{member.id}`",
        reason=f"Cleared {len(warning_ids)} warning(s) and matching sanction history.",
        moderator=f"{ctx.author.mention}\n`{ctx.author.id}`",
        extra_fields=[dm_status_field(dm_msg)],
        color=SUCCESS_COLOR,
    )
    await ctx.send(embed=panel)
    await send_mod_log(ctx.guild, f"🧹 **Warnings cleared**\nUser: {member} (`{member.id}`)\nModerator: {ctx.author} (`{ctx.author.id}`)")


@bot.command(name="strike")
@commands.guild_only()
@require_strike_access()  # DRC and above only; Administrator permission is ignored
async def staff_strike(ctx, member: FlexibleMember, *, reason="No reason provided"):
    """Issue a staff strike and send a compact branded audit panel."""
    db.execute(
        f"DELETE FROM staff_strikes WHERE datetime(created_at) <= datetime('now', '-{STAFF_STRIKE_EXPIRE_DAYS} days')"
    )
    db.commit()
    if not has_any_role(member, set(ROLE_IDS.values())):
        return await ctx.send("That member isn’t on the staff team, so a staff strike doesn’t apply to them.")
    if not can_moderate_target(ctx, member):
        return await ctx.send("You can only issue a strike to a staff member below your permission level.")

    reason = reason.strip()[:900] or "No reason provided"
    cursor = db.execute(
        "INSERT INTO staff_strikes(guild_id,user_id,moderator_id,reason) VALUES(?,?,?,?)",
        (ctx.guild.id, member.id, ctx.author.id, reason),
    )
    db.commit()
    strike_id = cursor.lastrowid
    strike_count = db.execute(
        "SELECT COUNT(*) FROM staff_strikes WHERE guild_id=? AND user_id=?",
        (ctx.guild.id, member.id),
    ).fetchone()[0]
    # apply strike-1 / strike-2 / strike-3 roles to match the new count
    await sync_staff_strike_roles(ctx.guild, member)
    issued_at = discord.utils.utcnow()
    dm_msg = await dm_mod_action(member, action="Staff strike", moderator=ctx.author, reason=reason,
                                 guild=ctx.guild, case_id=strike_id,
                                 note=f"You now have {strike_count} active staff strike(s).")

    response = discord.Embed(
        title="STAFF RECORD  /  STRIKE ISSUED",
        description=f"A staff strike has been recorded for {member.mention}.",
        color=STRIKE_ISSUED_COLOR,
        timestamp=issued_at,
    )
    response.set_author(name="STEAL A GALACTICROT  ·  STAFF MANAGEMENT")
    response.add_field(name="Strike ID", value=f"`#{strike_id}`", inline=True)
    response.add_field(name="Active strikes", value=f"`{strike_count}`", inline=True)
    response.add_field(name="Issued by", value=ctx.author.mention, inline=True)
    response.add_field(name="User notified", value="✅ DM sent" if dm_msg else "⚠️ Couldn’t DM (DMs closed)", inline=True)
    response.add_field(name="Reason", value=discord.utils.escape_markdown(discord.utils.escape_mentions(reason)), inline=False)
    response.add_field(name="Recorded", value=f"<t:{int(issued_at.timestamp())}:F>  ·  <t:{int(issued_at.timestamp())}:R>", inline=False)
    response.set_footer(text="GALAXY  ·  STAFF RECORDS")
    sent_response = await ctx.send(embed=response, allowed_mentions=discord.AllowedMentions.none())
    if sent_response:
        db.execute(
            "UPDATE staff_strikes SET response_message_id=? WHERE guild_id=? AND id=?",
            (sent_response.id, ctx.guild.id, strike_id),
        )
        db.commit()

    audit = discord.Embed(
        title="STAFF AUDIT  /  STRIKE ISSUED",
        description=f"A staff record has been updated for {member.mention}.",
        color=STRIKE_ISSUED_COLOR,
        timestamp=issued_at,
    )
    audit.set_author(name="STEAL A GALACTICROT  ·  OWNER AUDIT")
    audit.add_field(name="Staff member", value=f"{member.mention}\n`{member.id}`", inline=True)
    audit.add_field(name="Issued by", value=f"{ctx.author.mention}\n`{ctx.author.id}`", inline=True)
    audit.add_field(name="Strike record", value=f"`#{strike_id}`  ·  `#{strike_count}` active", inline=False)
    audit.add_field(name="Reason", value=discord.utils.escape_markdown(discord.utils.escape_mentions(reason)), inline=False)
    audit.set_footer(text="GALAXY  ·  PRIVATE STAFF AUDIT")
    audit_msg = await send_strike_log(ctx.guild, audit)
    if audit_msg:
        db.execute(
            "UPDATE staff_strikes SET audit_message_id=? WHERE guild_id=? AND id=?",
            (audit_msg.id, ctx.guild.id, strike_id),
        )
        db.commit()
    else:
        await ctx.send("The strike was saved, but I couldn’t deliver its audit entry. Check the bot’s access to the configured strike-log channel.")


@bot.command(name="strikes", aliases=["staffstrikes"])
@commands.guild_only()
@require_strike_access()  # DRC and above only; Administrator permission is ignored
async def staff_strikes(ctx, member: FlexibleMember):
    db.execute(
        f"DELETE FROM staff_strikes WHERE datetime(created_at) <= datetime('now', '-{STAFF_STRIKE_EXPIRE_DAYS} days')"
    )
    db.commit()
    if not has_any_role(member, set(ROLE_IDS.values())):
        return await ctx.send("I can’t find a staff role on that member. This command only works for configured staff.")
    rows = db.execute(
        "SELECT id, reason, created_at, moderator_id FROM staff_strikes "
        "WHERE guild_id=? AND user_id=? ORDER BY id DESC LIMIT 15",
        (ctx.guild.id, member.id),
    ).fetchall()
    active_count = db.execute(
        "SELECT COUNT(*) FROM staff_strikes WHERE guild_id=? AND user_id=?",
        (ctx.guild.id, member.id),
    ).fetchone()[0]
    history = discord.Embed(
        title="Staff strike history",
        description=f"Records for {member.mention}",
        color=STRIKE_ISSUED_COLOR if active_count else GALAXY_COLOR,
        timestamp=discord.utils.utcnow(),
    )
    history.set_author(name="STEAL A GALACTICROT  ·  STAFF MANAGEMENT")
    history.add_field(name="Active strikes", value=f"`{active_count}`", inline=True)
    history.add_field(name="Retention", value=f"`{STAFF_STRIKE_EXPIRE_DAYS} days`", inline=True)
    if rows:
        lines = []
        for strike_id, reason, created_at, moderator_id in rows:
            safe_reason = discord.utils.escape_mentions(reason or "No reason provided")
            try:
                recorded = datetime.strptime(created_at, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
                recorded_ts = int(recorded.timestamp())
                date_label = f"<t:{recorded_ts}:d> · <t:{recorded_ts}:R>"
            except (TypeError, ValueError):
                date_label = discord.utils.escape_markdown(str(created_at or "Date unavailable"))
            lines.append(f"**`#{strike_id}`** · {safe_reason[:180]}\n{date_label} · by <@{moderator_id}>")
        history.add_field(name="Recent records", value="\n\n".join(lines)[:3900], inline=False)
    else:
        history.description += "\n\nNo active strike records were found."
    history.set_footer(text="GALAXY  ·  STAFF RECORDS  ·  30-DAY RETENTION")
    await ctx.send(embed=history, allowed_mentions=discord.AllowedMentions.none())


@bot.command(name="removestrike", aliases=["unstrike", "delstrike"])
@commands.guild_only()
@require_strike_access()  # DRC and above only; Administrator permission is ignored
async def remove_staff_strike(ctx, identifier: str = None, *, reason="No reason provided"):
    """Remove a staff strike.
    Works with:
      +removestrike <strike_id>
      +removestrike <message_id>
      reply to the strike message with +removestrike
    """
    db.execute(
        f"DELETE FROM staff_strikes WHERE datetime(created_at) <= datetime('now', '-{STAFF_STRIKE_EXPIRE_DAYS} days')"
    )
    db.commit()

    ref_msg = None
    # if they replied to a message, grab that message id + the message itself
    if ctx.message.reference and ctx.message.reference.message_id:
        ref_id = ctx.message.reference.message_id
        if identifier is None:
            identifier = str(ref_id)
        # try to resolve the actual message so we can read the embed
        try:
            ref_msg = ctx.message.reference.resolved
            if ref_msg is None:
                ref_msg = await ctx.channel.fetch_message(ref_id)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            ref_msg = None

    if identifier is None:
        return await ctx.send(
            f"Usage: `{PREFIX}removestrike <strike_id or message_id> [reason]`\n"
            f"Or just reply to the strike message with `{PREFIX}removestrike`."
        )

    # allow pasting a raw snowflake or a full discord message link
    id_match = re.search(r"(\d{15,22})", str(identifier))
    if not id_match:
        return await ctx.send("That doesn’t look like a strike ID or message ID.")
    identifier = int(id_match.group(1))

    row = db.execute(
        "SELECT id, user_id, reason, moderator_id, created_at FROM staff_strikes "
        "WHERE guild_id=? AND (id=? OR response_message_id=? OR audit_message_id=?)",
        (ctx.guild.id, identifier, identifier, identifier),
    ).fetchone()

    # if we still don't have a row, try reading the strike id out of the message embed
    if row is None:
        candidates = []
        if ref_msg is not None:
            candidates.append(ref_msg)
        # also try fetching by the id they gave us (current channel + strike log channel)
        if identifier > 1000000000000000:
            for ch in (ctx.channel, await fetch_guild_text_channel(ctx.guild, STRIKE_LOG_CHANNEL_ID)):
                if ch is None:
                    continue
                try:
                    fetched = await ch.fetch_message(identifier)
                    if fetched and fetched not in candidates:
                        candidates.append(fetched)
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    continue

        for msg in candidates:
            if not msg.embeds:
                continue
            emb = msg.embeds[0]
            embed_blob = " ".join(
                [emb.title or "", emb.description or ""]
                + [f"{f.name} {f.value}" for f in emb.fields]
            )
            # look for "#2" style strike ids (prefer the one next to "Strike ID" / "Strike record")
            m = re.search(r"(?:Strike ID|Strike record|Strike)\s*[`:]?\s*#?(\d+)", embed_blob, re.I)
            if not m:
                m = re.search(r"#(\d+)", embed_blob)
            if m:
                parsed_id = int(m.group(1))
                row = db.execute(
                    "SELECT id, user_id, reason, moderator_id, created_at FROM staff_strikes WHERE guild_id=? AND id=?",
                    (ctx.guild.id, parsed_id),
                ).fetchone()
                if row:
                    break

    if row is None:
        return await ctx.send(
            "Couldn’t find that strike. Reply to the original strike message "
            f"(or the audit one), or use `{PREFIX}removestrike <strike_id>`."
        )
    strike_id, target_user_id, orig_reason, orig_mod_id, orig_created_at = row
    row = (target_user_id, orig_reason, orig_mod_id, orig_created_at)
    db.execute("DELETE FROM staff_strikes WHERE guild_id=? AND id=?", (ctx.guild.id, strike_id))
    db.commit()
    # drop/adjust strike roles to match what's left
    await sync_staff_strike_roles(ctx.guild, target_user_id)
    removed_at = discord.utils.utcnow()
    reason = (reason or "No reason provided").strip()[:900] or "No reason provided"
    remaining_count = db.execute(
        "SELECT COUNT(*) FROM staff_strikes WHERE guild_id=? AND user_id=?",
        (ctx.guild.id, row[0]),
    ).fetchone()[0]
    safe_removal_reason = discord.utils.escape_markdown(discord.utils.escape_mentions(reason))
    response = discord.Embed(
        title="STAFF RECORD  /  STRIKE REMOVED",
        description=f"Strike `#{strike_id}` has been removed from <@{row[0]}>.",
        color=STRIKE_REMOVED_COLOR,
        timestamp=removed_at,
    )
    response.set_author(name="STEAL A GALACTICROT  ·  STAFF MANAGEMENT")
    response.add_field(name="Strike ID", value=f"`#{strike_id}`", inline=True)
    response.add_field(name="Active strikes left", value=f"`{remaining_count}`", inline=True)
    response.add_field(name="Removed by", value=ctx.author.mention, inline=True)
    response.add_field(name="Removal reason", value=safe_removal_reason, inline=False)
    response.set_footer(text="GALAXY  ·  STAFF RECORDS")
    await ctx.send(embed=response, allowed_mentions=discord.AllowedMentions.none())

    audit = discord.Embed(
        title="STAFF AUDIT  /  STRIKE REMOVED",
        description=f"Strike `#{strike_id}` was removed from <@{row[0]}>.",
        color=STRIKE_REMOVED_COLOR,
        timestamp=removed_at,
    )
    audit.set_author(name="STEAL A GALACTICROT  ·  OWNER AUDIT")
    audit.add_field(name="Staff member ID", value=f"`{row[0]}`", inline=True)
    audit.add_field(name="Removed by", value=f"{ctx.author.mention}\n`{ctx.author.id}`", inline=True)
    audit.add_field(name="Active strikes left", value=f"`{remaining_count}`", inline=True)
    audit.add_field(name="Original reason", value=discord.utils.escape_markdown(discord.utils.escape_mentions(row[1] or "No reason provided")), inline=False)
    audit.add_field(name="Originally issued", value=discord.utils.escape_markdown(str(row[3] or "Date unavailable")), inline=True)
    audit.add_field(name="Originally issued by", value=f"<@{row[2]}>  ·  `{row[2]}`", inline=True)
    audit.add_field(name="Removal reason", value=safe_removal_reason, inline=False)
    audit.set_footer(text="GALAXY  ·  PRIVATE STAFF AUDIT")
    if not await send_strike_log(ctx.guild, audit):
        await ctx.send("The strike was removed, but I couldn’t deliver its audit entry. Check the bot’s access to the configured strike-log channel.")


def bot_can_timeout_member(guild, member, allow_admin=False):
    """Preflight Discord's bot-side permission and role-hierarchy requirements."""
    me = guild.me
    if me is None:
        return False, "I couldn't resolve my bot member in this server."
    if not me.guild_permissions.moderate_members:
        return False, "I need the **Timeout Members** permission."
    if member.id == guild.owner_id:
        return False, "Discord does not allow a timeout on the server owner."
    if member.id == me.id:
        return False, "I can't timeout myself."
    if member.top_role >= me.top_role:
        return False, "My highest role must be **above the target's highest role** to timeout them. Move my bot role higher in Server Settings → Roles."
    if member.guild_permissions.administrator and not allow_admin:
        admin_roles = [r.name for r in member.roles if r.permissions.administrator and not r.is_default()]
        via = f" (from **{', '.join(admin_roles[:3])}**)" if admin_roles else ""
        return False, (
            f"That member has the **Administrator** permission{via}. Discord never allows a timeout on anyone with "
            "Administrator, no matter how high my role is or whether I'm an admin. Turn Administrator off on that role "
            "in Server Settings → Roles (give it specific permissions instead) and the timeout will work."
        )
    return True, None


# ---------------------------------------------------------------------------
# Timeouts on members whose roles have Administrator.
# Discord refuses a timeout on anyone with the Administrator permission, so for those members the
# bot temporarily takes off the admin-granting roles, applies the timeout, then gives the roles
# back when the timeout ends (or on +unmute). The roles are saved in the database first, so a bot
# restart cannot lose them.
# ---------------------------------------------------------------------------
db.execute("""CREATE TABLE IF NOT EXISTS timeout_role_strip (
    guild_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    role_ids TEXT NOT NULL,
    restore_at REAL NOT NULL,
    PRIMARY KEY (guild_id, user_id)
)""")
db.commit()


def admin_roles_to_strip(guild, member):
    """(roles, error). Roles granting Administrator that the bot is allowed to take off."""
    me = guild.me
    roles = [r for r in member.roles if r.permissions.administrator and not r.is_default()]
    if member.guild_permissions.administrator and not roles:
        return None, "Administrator comes from the @everyone role, which I can't take off."
    for r in roles:
        if r.managed:
            return None, f"**{r.name}** is a bot/integration role, so I can't remove it."
        if me is None or r.position >= me.top_role.position:
            return None, f"**{r.name}** is at or above my highest role, so I can't remove it. Move my bot role higher."
    return roles, None


async def restore_stripped_roles(guild, user_id, reason="Timeout ended - roles restored"):
    """Give back the roles taken off for a timeout. True when done (or nothing left to do)."""
    row = db.execute("SELECT role_ids FROM timeout_role_strip WHERE guild_id=? AND user_id=?",
                     (guild.id, user_id)).fetchone()
    if not row:
        return True
    member = guild.get_member(user_id)
    if member is None:
        try:
            member = await guild.fetch_member(user_id)
        except discord.NotFound:
            db.execute("DELETE FROM timeout_role_strip WHERE guild_id=? AND user_id=?", (guild.id, user_id))
            db.commit()
            return True
        except (discord.Forbidden, discord.HTTPException):
            return False
    try:
        ids = json.loads(row[0])
    except Exception:
        ids = []
    roles = [guild.get_role(int(i)) for i in ids]
    roles = [r for r in roles if r is not None and r not in member.roles]
    try:
        if roles:
            await member.add_roles(*roles, reason=reason)
    except (discord.Forbidden, discord.HTTPException):
        logger.exception("Could not restore stripped roles for %s in guild %s", user_id, guild.id)
        asyncio.create_task(send_mod_log(
            guild, f"⚠️ **Could not give roles back**\nMember: <@{user_id}> (`{user_id}`)\n"
                   f"Roles: {', '.join(r.name for r in roles)}\nCheck my permissions and role position. I'll keep retrying."))
        return False
    db.execute("DELETE FROM timeout_role_strip WHERE guild_id=? AND user_id=?", (guild.id, user_id))
    db.commit()
    asyncio.create_task(send_mod_log(
        guild, f"♻️ **Roles restored after timeout**\nMember: <@{user_id}> (`{user_id}`)\n"
               f"Roles: {', '.join(r.name for r in roles) or 'none left to restore'}"))
    return True


_strip_loop_started = False


async def _strip_restore_loop():
    while True:
        try:
            now = time.time()
            for guild_id, user_id in db.execute(
                "SELECT guild_id, user_id FROM timeout_role_strip WHERE restore_at <= ?", (now,)
            ).fetchall():
                guild = bot.get_guild(int(guild_id))
                if guild is not None:
                    await restore_stripped_roles(guild, int(user_id))
        except Exception:
            logger.exception("strip restore loop error")
        await asyncio.sleep(20)


async def _strip_restore_on_ready():
    global _strip_loop_started
    if not _strip_loop_started:
        _strip_loop_started = True
        asyncio.create_task(_strip_restore_loop())


bot.add_listener(_strip_restore_on_ready, "on_ready")


@bot.command(name="tempmute", aliases=["timeout"])
@require_perm1()
async def tempmute(ctx, member: FlexibleMember, duration: str, *, reason="No reason provided"):
    if not isinstance(member, discord.Member):
        return await ctx.send("I couldn't find that member in this server. Please mention them or use their server member ID.")
    try:
        total_seconds = parse_duration_seconds(duration)
    except ValueError:
        return await ctx.send(
            "Invalid duration. Examples: `10` (10 minutes), `30m`, `1h`, `7d`, `7days`, `2w` (max **28 days**)."
        )
    if total_seconds < 60 or total_seconds > 28 * 86400:
        return await ctx.send("Timeout length must be between **1 minute and 28 days**.")
    if not can_moderate_target(ctx, member):
        return await ctx.send("You can't timeout that member because of staff-rank protection.")
    bot_ok, bot_error = bot_can_timeout_member(ctx.guild, member, allow_admin=True)
    if not bot_ok:
        return await ctx.send(f"❌ Timeout not applied: {bot_error}")
    duration_label = format_duration_label(total_seconds)
    stripped = []
    if member.guild_permissions.administrator:
        stripped, strip_error = admin_roles_to_strip(ctx.guild, member)
        if strip_error:
            return await ctx.send(f"❌ Timeout not applied: {strip_error}")
        # save first so the roles can never be lost, then take them off
        db.execute("INSERT OR REPLACE INTO timeout_role_strip(guild_id,user_id,role_ids,restore_at) VALUES(?,?,?,?)",
                   (ctx.guild.id, member.id, json.dumps([r.id for r in stripped]), time.time() + total_seconds + 5))
        db.commit()
        try:
            await member.remove_roles(*stripped, reason=f"Timeout by {ctx.author} (Administrator roles paused)")
        except (discord.Forbidden, discord.HTTPException):
            db.execute("DELETE FROM timeout_role_strip WHERE guild_id=? AND user_id=?", (ctx.guild.id, member.id))
            db.commit()
            return await ctx.send("❌ I couldn't take the Administrator role off them, so the timeout wasn't applied.")
    try:
        await member.timeout(timedelta(seconds=total_seconds), reason=f"{ctx.author}: {reason}")
    except discord.Forbidden:
        if stripped:
            await restore_stripped_roles(ctx.guild, member.id, reason="Timeout failed - roles restored")
        return await ctx.send("❌ Discord denied the timeout. My role is above theirs, so the usual cause is that they (or one of their roles) have the **Administrator** permission, which Discord never lets anyone time out. Check Server Settings → Roles. Otherwise confirm I have **Timeout Members**.")
    except discord.HTTPException as exc:
        logger.exception("Discord HTTP error applying timeout")
        if stripped:
            await restore_stripped_roles(ctx.guild, member.id, reason="Timeout failed - roles restored")
        return await ctx.send(f"❌ Discord couldn't apply the timeout (HTTP error {exc.status}). Please try again.")
    sanction_id = record_sanction(ctx.guild.id, member.id, ctx.author.id, "Timeout", reason,
                                  details=f"Duration: {duration_label}"
                                  + (f" | Admin roles paused: {', '.join(r.name for r in stripped)}" if stripped else ""))
    dm_msg = await dm_mod_action(member, action="Timeout (mute)", moderator=ctx.author, reason=reason,
                                 guild=ctx.guild, case_id=sanction_id, duration=duration_label)
    panel = build_mod_action_embed(
        action_title="Timeout applied",
        member_display=f"{member.mention}\n`{member.id}`",
        reason=reason,
        moderator=f"{ctx.author.mention}\n`{ctx.author.id}`",
        case_id=sanction_id,
        extra_fields=[("Duration", f"**{duration_label}**", True), dm_status_field(dm_msg)]
        + ([("Roles paused", ", ".join(r.name for r in stripped) + " (returned when it ends)", False)] if stripped else []),
        color=WARN_COLOR,
        thumbnail_url=getattr(member.display_avatar, "url", None),
    )
    await ctx.send(embed=panel)
    asyncio.create_task(send_mod_log(
        ctx.guild,
        f"⏳ **Timeout**\nUser: {member} (`{member.id}`)\nDuration: {duration_label}\n"
        f"Moderator: {ctx.author} (`{ctx.author.id}`)\nReason: {reason}"
    ))


@bot.command()
@require_perm1()
async def unmute(ctx, member: FlexibleMember):
    if not isinstance(member, discord.Member):
        return await ctx.send("I couldn't find that member in this server. Please mention them or use their server member ID.")
    if not can_moderate_target(ctx, member):
        return await ctx.send("You can't unmute that member because of staff-rank protection.")
    bot_ok, bot_error = bot_can_timeout_member(ctx.guild, member, allow_admin=True)
    # Removing a timeout can be allowed even if the target is above the bot's role;
    # Discord's API may still enforce hierarchy, so attempt it and report failures.
    try:
        await member.timeout(None, reason=f"Timeout removed by {ctx.author}")
    except discord.Forbidden:
        return await ctx.send("❌ Discord denied unmute. Check my permissions and role hierarchy. " + (bot_error or ""))
    except discord.HTTPException as exc:
        logger.exception("Discord HTTP error removing timeout")
        return await ctx.send(f"❌ Discord couldn't remove the timeout (HTTP error {exc.status}). Please try again.")
    await restore_stripped_roles(ctx.guild, member.id, reason=f"Timeout removed by {ctx.author} - roles restored")
    dm_msg = await dm_mod_action(member, action="Timeout lifted", moderator=ctx.author,
                                 reason="Your timeout was removed — you can speak again.",
                                 guild=ctx.guild, color=SUCCESS_COLOR)
    panel = build_mod_action_embed(
        action_title="Timeout lifted",
        member_display=f"{member.mention}\n`{member.id}`",
        reason="Timeout removed — they can speak again.",
        moderator=f"{ctx.author.mention}\n`{ctx.author.id}`",
        extra_fields=[dm_status_field(dm_msg)],
        color=SUCCESS_COLOR,
        thumbnail_url=getattr(member.display_avatar, "url", None),
    )
    await ctx.send(embed=panel)
    await send_mod_log(ctx.guild, f"🔊 **Timeout removed**\nUser: {member} (`{member.id}`)\nModerator: {ctx.author} (`{ctx.author.id}`)")


# ---------------------------------------------------------------------------
# VC LOCKS: while a +vcmute / +vcdeafen is active, the bot re-applies it if anyone
# (the user, another mod, a Discord right-click) removes it, or if the user leaves
# and rejoins VC. It only stops when +vcunmute / +vcundeafen is used or the timer ends.
# Stored in the database so a bot restart doesn't lose it.
# ---------------------------------------------------------------------------
db.execute("""CREATE TABLE IF NOT EXISTS vc_locks (
    guild_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    expires_at REAL,
    PRIMARY KEY (guild_id, user_id, kind)
)""")
db.commit()


def vc_lock_set(guild_id, user_id, kind, seconds=None):
    expires = (time.time() + seconds) if seconds else None
    db.execute(
        "INSERT OR REPLACE INTO vc_locks (guild_id, user_id, kind, expires_at) VALUES (?, ?, ?, ?)",
        (guild_id, user_id, kind, expires),
    )
    db.commit()


def vc_lock_clear(guild_id, user_id, kind):
    db.execute("DELETE FROM vc_locks WHERE guild_id=? AND user_id=? AND kind=?", (guild_id, user_id, kind))
    db.commit()


def vc_lock_get(guild_id, user_id):
    """{'mute': expires_at|None, 'deafen': expires_at|None} for active locks."""
    rows = db.execute(
        "SELECT kind, expires_at FROM vc_locks WHERE guild_id=? AND user_id=?", (guild_id, user_id)
    ).fetchall()
    return {k: e for k, e in rows}


async def _schedule_vc_lift(guild, user_id, kind, seconds, moderator):
    """After `seconds`, clear server mute or deafen on the member."""
    key = (guild.id, user_id, kind)
    old = temp_vc_tasks.pop(key, None)
    if old and not old.done():
        old.cancel()

    async def _lift():
        try:
            await asyncio.sleep(seconds)
            member = guild.get_member(user_id)
            if member is None:
                try:
                    member = await guild.fetch_member(user_id)
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    return
            vc_lock_clear(guild.id, user_id, kind)
            kwargs = {"mute": False} if kind == "mute" else {"deafen": False}
            await member.edit(**kwargs, reason="Temporary VC restriction expired")
            label = "unmute" if kind == "mute" else "undeafen"
            await send_mod_log(
                guild,
                f"🔊 **VC {label} (timer)**\nUser: {member} (`{member.id}`)\n"
                f"Original mod: {moderator}",
            )
        except asyncio.CancelledError:
            return
        except (discord.Forbidden, discord.HTTPException):
            logger.exception("Failed to auto-%s user %s", kind, user_id)
        finally:
            temp_vc_tasks.pop(key, None)

    temp_vc_tasks[key] = asyncio.create_task(_lift())


@bot.command(name="vcmute", aliases=["voicemute", "servermute"])
@commands.guild_only()
@require_staff_rank(4)
async def vcmute(ctx, member: FlexibleMember = None, duration: str = None, *, reason="No reason provided"):
    """Server-mute someone in VC. Optional time: +vcmute @user 10m / 30s / 10 secs"""
    if member is None:
        return await ctx.send(
            f"Usage: `{PREFIX}vcmute @user [time] [reason]`\n"
            f"Or reply to them: `{PREFIX}vcmute [time] [reason]`\n"
            f"Time is optional (e.g. `30s`, `10 secs`, `10m`, `1h`). No time = stays muted until unmuted."
        )
    if not can_moderate_target(ctx, member):
        return await ctx.send("You can’t VC mute that member because of role hierarchy.")

    seconds, reason = parse_vc_duration_arg(duration, reason)
    if seconds is not None and (seconds < 1 or seconds > 28 * 86400):
        return await ctx.send("VC mute timer must be between **1 second and 28 days**.")

    try:
        await member.edit(mute=True, reason=f"{ctx.author}: {reason}")
    except discord.Forbidden:
        return await ctx.send("I can’t server-mute them. I need **Mute Members** and a higher role.")
    except discord.HTTPException:
        logger.exception("vcmute failed for %s", member.id)
        return await ctx.send("Discord couldn’t apply the VC mute. Are they in the server?")

    vc_lock_set(ctx.guild.id, member.id, "mute", seconds)
    if seconds:
        await _schedule_vc_lift(ctx.guild, member.id, "mute", seconds, str(ctx.author))
        label = format_duration_label(seconds)
        extras = [("Duration", f"**{label}**", True)]
    else:
        key = (ctx.guild.id, member.id, "mute")
        old = temp_vc_tasks.pop(key, None)
        if old and not old.done():
            old.cancel()
        label = "until unmuted"
        extras = [("Duration", "**Permanent**", True)]
    dm_msg = await dm_mod_action(member, action="Voice mute", moderator=ctx.author, reason=reason,
                                 guild=ctx.guild, duration=("Until unmuted" if not seconds else label))
    extras.append(dm_status_field(dm_msg))
    panel = build_mod_action_embed(
        action_title="VC mute",
        member_display=f"{member.mention}\n`{member.id}`",
        reason=reason,
        moderator=f"{ctx.author.mention}\n`{ctx.author.id}`",
        extra_fields=extras,
        color=WARN_COLOR,
        thumbnail_url=getattr(member.display_avatar, "url", None),
    )
    await ctx.send(embed=panel)
    await send_mod_log(
        ctx.guild,
        f"🔇 **VC mute**\nUser: {member} (`{member.id}`)\nDuration: {label}\n"
        f"Moderator: {ctx.author} (`{ctx.author.id}`)\nReason: {reason}",
    )


@bot.command(name="vcunmute", aliases=["voiceunmute", "serverunmute"])
@commands.guild_only()
@require_staff_rank(4)
async def vcunmute(ctx, member: FlexibleMember = None):
    if member is None:
        return await ctx.send(f"Usage: `{PREFIX}vcunmute @user` (or reply to them).")
    if not can_moderate_target(ctx, member):
        return await ctx.send("You can’t VC unmute that member because of role hierarchy.")
    key = (ctx.guild.id, member.id, "mute")
    old = temp_vc_tasks.pop(key, None)
    if old and not old.done():
        old.cancel()
    vc_lock_clear(ctx.guild.id, member.id, "mute")
    try:
        await member.edit(mute=False, reason=f"VC unmute by {ctx.author}")
    except discord.Forbidden:
        return await ctx.send("I can’t unmute them. I need **Mute Members** and a higher role.")
    except discord.HTTPException:
        return await ctx.send("Discord couldn’t unmute them.")
    dm_msg = await dm_mod_action(member, action="Voice unmute", moderator=ctx.author,
                                 reason="Your server voice mute was removed.",
                                 guild=ctx.guild, color=SUCCESS_COLOR)
    panel = build_mod_action_embed(
        action_title="VC unmute",
        member_display=f"{member.mention}\n`{member.id}`",
        reason="Server mute removed.",
        moderator=f"{ctx.author.mention}\n`{ctx.author.id}`",
        extra_fields=[dm_status_field(dm_msg)],
        color=SUCCESS_COLOR,
        thumbnail_url=getattr(member.display_avatar, "url", None),
    )
    await ctx.send(embed=panel)
    await send_mod_log(
        ctx.guild,
        f"🔊 **VC unmute**\nUser: {member} (`{member.id}`)\nModerator: {ctx.author} (`{ctx.author.id}`)",
    )


@bot.command(name="vcdeafen", aliases=["vcdeaf", "voicedeafen", "serverdeafen"])
@commands.guild_only()
@require_staff_rank(4)
async def vcdeafen(ctx, member: FlexibleMember = None, duration: str = None, *, reason="No reason provided"):
    """Server-deafen someone in VC. Optional time: +vcdeafen @user 10m / 30s / 10 secs"""
    if member is None:
        return await ctx.send(
            f"Usage: `{PREFIX}vcdeafen @user [time] [reason]`\n"
            f"Or reply to them: `{PREFIX}vcdeafen [time] [reason]`\n"
            f"Time is optional (e.g. `30s`, `10 secs`, `10m`, `1h`). No time = stays deafened until undeafened."
        )
    if not can_moderate_target(ctx, member):
        return await ctx.send("You can’t VC deafen that member because of role hierarchy.")

    seconds, reason = parse_vc_duration_arg(duration, reason)
    if seconds is not None and (seconds < 1 or seconds > 28 * 86400):
        return await ctx.send("VC deafen timer must be between **1 second and 28 days**.")

    try:
        await member.edit(deafen=True, reason=f"{ctx.author}: {reason}")
    except discord.Forbidden:
        return await ctx.send("I can’t server-deafen them. I need **Deafen Members** and a higher role.")
    except discord.HTTPException:
        logger.exception("vcdeafen failed for %s", member.id)
        return await ctx.send("Discord couldn’t apply the VC deafen. Are they in the server?")

    vc_lock_set(ctx.guild.id, member.id, "deafen", seconds)
    if seconds:
        await _schedule_vc_lift(ctx.guild, member.id, "deafen", seconds, str(ctx.author))
        label = format_duration_label(seconds)
        extras = [("Duration", f"**{label}**", True)]
    else:
        key = (ctx.guild.id, member.id, "deafen")
        old = temp_vc_tasks.pop(key, None)
        if old and not old.done():
            old.cancel()
        label = "until undeafened"
        extras = [("Duration", "**Permanent**", True)]
    dm_msg = await dm_mod_action(member, action="Voice deafen", moderator=ctx.author, reason=reason,
                                 guild=ctx.guild, duration=("Until undeafened" if not seconds else label))
    extras.append(dm_status_field(dm_msg))
    panel = build_mod_action_embed(
        action_title="VC deafen",
        member_display=f"{member.mention}\n`{member.id}`",
        reason=reason,
        moderator=f"{ctx.author.mention}\n`{ctx.author.id}`",
        extra_fields=extras,
        color=WARN_COLOR,
        thumbnail_url=getattr(member.display_avatar, "url", None),
    )
    await ctx.send(embed=panel)
    await send_mod_log(
        ctx.guild,
        f"🔇 **VC deafen**\nUser: {member} (`{member.id}`)\nDuration: {label}\n"
        f"Moderator: {ctx.author} (`{ctx.author.id}`)\nReason: {reason}",
    )


@bot.command(name="vcundeafen", aliases=["vcundeaf", "voiceundeafen", "serverundeafen"])
@commands.guild_only()
@require_staff_rank(4)
async def vcundeafen(ctx, member: FlexibleMember = None):
    if member is None:
        return await ctx.send(f"Usage: `{PREFIX}vcundeafen @user` (or reply to them).")
    if not can_moderate_target(ctx, member):
        return await ctx.send("You can’t VC undeafen that member because of role hierarchy.")
    key = (ctx.guild.id, member.id, "deafen")
    old = temp_vc_tasks.pop(key, None)
    if old and not old.done():
        old.cancel()
    vc_lock_clear(ctx.guild.id, member.id, "deafen")
    try:
        await member.edit(deafen=False, reason=f"VC undeafen by {ctx.author}")
    except discord.Forbidden:
        return await ctx.send("I can’t undeafen them. I need **Deafen Members** and a higher role.")
    except discord.HTTPException:
        return await ctx.send("Discord couldn’t undeafen them.")
    dm_msg = await dm_mod_action(member, action="Voice undeafen", moderator=ctx.author,
                                 reason="Your server voice deafen was removed.",
                                 guild=ctx.guild, color=SUCCESS_COLOR)
    panel = build_mod_action_embed(
        action_title="VC undeafen",
        member_display=f"{member.mention}\n`{member.id}`",
        reason="Server deafen removed.",
        moderator=f"{ctx.author.mention}\n`{ctx.author.id}`",
        extra_fields=[dm_status_field(dm_msg)],
        color=SUCCESS_COLOR,
        thumbnail_url=getattr(member.display_avatar, "url", None),
    )
    await ctx.send(embed=panel)
    await send_mod_log(
        ctx.guild,
        f"🔊 **VC undeafen**\nUser: {member} (`{member.id}`)\nModerator: {ctx.author} (`{ctx.author.id}`)",
    )



async def _vc_lock_listener(member, before, after):
    """Re-apply server mute/deafen if someone removed it while the lock is active."""
    try:
        if member.bot or after.channel is None:
            return
        locks = vc_lock_get(member.guild.id, member.id)
        if not locks:
            return
        now = time.time()
        edit = {}
        for kind, expires in locks.items():
            if expires is not None and now >= expires:
                # Timer ran out (e.g. bot was offline) -> release it.
                vc_lock_clear(member.guild.id, member.id, kind)
                if kind == "mute" and after.mute:
                    edit["mute"] = False
                if kind == "deafen" and after.deaf:
                    edit["deafen"] = False
                continue
            if kind == "mute" and not after.mute:
                edit["mute"] = True
            elif kind == "deafen" and not after.deaf:
                edit["deafen"] = True
        if edit:
            await member.edit(**edit, reason="VC lock active - re-applying (use the unmute/undeafen command to remove)")
    except (discord.Forbidden, discord.NotFound):
        pass
    except discord.HTTPException:
        logger.exception("vc lock re-apply failed for %s", member.id)


bot.add_listener(_vc_lock_listener, "on_voice_state_update")


async def _vc_lock_resume_timers():
    """After a restart, re-create the auto-lift timers for timed VC locks."""
    rows = db.execute("SELECT guild_id, user_id, kind, expires_at FROM vc_locks WHERE expires_at IS NOT NULL").fetchall()
    for gid, uid, kind, expires in rows:
        guild = bot.get_guild(gid)
        if guild is None or (gid, uid, kind) in temp_vc_tasks:
            continue
        await _schedule_vc_lift(guild, uid, kind, max(1, expires - time.time()), "bot restart")


bot.add_listener(_vc_lock_resume_timers, "on_ready")

@bot.command()
@require_ban()
async def ban(ctx, target_input: str, *, reason="No reason provided"):
    # normal server ban — kicks them out and keeps them out
    dm_msg = None
    try:
        member = await resolve_member_arg(ctx, target_input)
        if not can_moderate_target(ctx, member):
            return await ctx.send("You can’t ban that member because of role hierarchy.")
        # DM first: once banned they usually can't be reached any more.
        dm_msg = await dm_mod_action(member, action="Ban", moderator=ctx.author, reason=reason,
                                     guild=ctx.guild, color=ERROR_COLOR)
        try:
            await member.ban(reason=f"{ctx.author}: {reason}")
        except (discord.Forbidden, discord.HTTPException):
            await _undo_dm(dm_msg)
            raise
        target_id = member.id
        target_label = str(member)
    except commands.BadArgument:
        cleaned = re.sub(r"^[<@!]+|[>]+$", "", str(target_input).strip())
        if not cleaned.isdigit():
            # try resolving as a user (username / id) so it works offline too
            try:
                user = await resolve_user_arg(ctx, target_input)
                target_id = user.id
                target_label = str(user)
                dm_msg = await dm_mod_action(user, action="Ban", moderator=ctx.author, reason=reason,
                                             guild=ctx.guild, color=ERROR_COLOR)
                try:
                    await ctx.guild.ban(discord.Object(id=target_id), reason=f"{ctx.author}: {reason}")
                except (discord.Forbidden, discord.HTTPException):
                    await _undo_dm(dm_msg)
                    raise
            except commands.BadArgument:
                return await ctx.send(f"Couldn’t find that user. Use a mention, ID, or exact username.")
        else:
            target_id = int(cleaned)
            try:
                fetched = await bot.fetch_user(target_id)
                target_label = f"{fetched} (`{target_id}`)"
            except (discord.NotFound, discord.HTTPException):
                target_label = f"User `{target_id}`"
            dm_msg = await dm_mod_action(discord.Object(id=target_id), action="Ban", moderator=ctx.author,
                                         reason=reason, guild=ctx.guild, color=ERROR_COLOR)
            try:
                await ctx.guild.ban(discord.Object(id=target_id), reason=f"{ctx.author}: {reason}")
            except (discord.Forbidden, discord.HTTPException):
                await _undo_dm(dm_msg)
                raise
    sanction_id = record_sanction(ctx.guild.id, target_id, ctx.author.id, "Ban", reason)
    clear_temp_ban(ctx.guild.id, target_id)  # a permanent ban cancels any pending auto-unban
    panel = build_mod_action_embed(
        action_title="Member banned",
        member_display=f"{target_label}\n`{target_id}`",
        reason=reason,
        moderator=f"{ctx.author.mention}\n`{ctx.author.id}`",
        case_id=sanction_id,
        extra_fields=[dm_status_field(dm_msg)],
        color=ERROR_COLOR,
    )
    await ctx.send(embed=panel)
    await send_mod_log(ctx.guild, f"🔨 **Ban**\nUser: {target_label} (`{target_id}`)\nModerator: {ctx.author} (`{ctx.author.id}`)\nReason: {reason}")


@bot.command()
@require_ban()
async def unban(ctx, user_id: int, *, reason="No reason provided"):
    try:
        user = await bot.fetch_user(user_id)
        await ctx.guild.unban(user, reason=f"{ctx.author}: {reason}")
    except discord.NotFound:
        return await ctx.send("I couldn’t find an active ban for that ID. Check the ID and try again.")
    clear_temp_ban(ctx.guild.id, user.id)
    dm_msg = await dm_mod_action(user, action="Unban", moderator=ctx.author, reason=reason,
                                 guild=ctx.guild, color=SUCCESS_COLOR)
    panel = build_mod_action_embed(
        action_title="Member unbanned",
        member_display=f"{user}\n`{user.id}`",
        reason=reason,
        moderator=f"{ctx.author.mention}\n`{ctx.author.id}`",
        extra_fields=[dm_status_field(dm_msg)],
        color=SUCCESS_COLOR,
    )
    await ctx.send(embed=panel)
    await send_mod_log(ctx.guild, f"♻️ **Unban**\nUser: {user} (`{user.id}`)\nModerator: {ctx.author} (`{ctx.author.id}`)\nReason: {reason}")


@bot.command(name="softban")
@require_staff_rank(5)
async def softban(ctx, member: FlexibleMember, *, reason="No reason provided"):
    """Ban then immediately unban to purge recent messages (1 day of history). Perm 5+ only."""
    if not can_moderate_target(ctx, member):
        return await ctx.send("You can’t softban that member because of role hierarchy.")
    reason = (reason or "No reason provided").strip()[:900] or "No reason provided"
    target_id = member.id
    target_label = str(member)
    # DM first: they're removed from the server, so DMing afterwards often fails.
    dm_msg = await dm_mod_action(member, action="Softban", moderator=ctx.author, reason=reason,
                                 guild=ctx.guild,
                                 note="You were removed from the server and your recent messages were purged. "
                                      "You are free to rejoin.")
    try:
        await member.ban(reason=f"Softban by {ctx.author}: {reason}", delete_message_days=1)
        await ctx.guild.unban(discord.Object(id=target_id), reason=f"Softban complete by {ctx.author}")
    except discord.Forbidden:
        await _undo_dm(dm_msg)
        return await ctx.send("I don’t have permission to ban/unban that member. Check Ban Members and role order.")
    except discord.HTTPException:
        await _undo_dm(dm_msg)
        logger.exception("Softban failed for %s", target_id)
        return await ctx.send("Discord blocked the softban. They may already be banned, or something else went wrong.")
    sanction_id = record_sanction(ctx.guild.id, target_id, ctx.author.id, "Softban", reason,
                                  details="Ban + unban; 1 day of messages purged")
    panel = build_mod_action_embed(
        action_title="Member softbanned",
        member_display=f"{target_label}\n`{target_id}`",
        reason=reason,
        moderator=f"{ctx.author.mention}\n`{ctx.author.id}`",
        case_id=sanction_id,
        extra_fields=[("Effect", "Kicked + recent messages purged (1 day)", False), dm_status_field(dm_msg)],
        color=WARN_COLOR,
    )
    await ctx.send(embed=panel)
    await send_mod_log(
        ctx.guild,
        f"🧼 **Softban**\nUser: {target_label} (`{target_id}`)\n"
        f"Moderator: {ctx.author} (`{ctx.author.id}`)\nReason: {reason}",
    )


@bot.command()
@require_admin_actions()
async def kick(ctx, member: FlexibleMember, *, reason="No reason provided"):
    if not can_moderate_target(ctx, member):
        return await ctx.send("You can’t kick that member because of role hierarchy.")
    # DM first: once kicked they usually can't be reached any more.
    dm_msg = await dm_mod_action(member, action="Kick", moderator=ctx.author, reason=reason,
                                 guild=ctx.guild)
    try:
        await member.kick(reason=f"{ctx.author}: {reason}")
    except (discord.Forbidden, discord.HTTPException):
        await _undo_dm(dm_msg)
        raise
    sanction_id = record_sanction(ctx.guild.id, member.id, ctx.author.id, "Kick", reason)
    panel = build_mod_action_embed(
        action_title="Member kicked",
        member_display=f"{member.mention}\n`{member.id}`",
        reason=reason,
        moderator=f"{ctx.author.mention}\n`{ctx.author.id}`",
        case_id=sanction_id,
        extra_fields=[dm_status_field(dm_msg)],
        color=WARN_COLOR,
        thumbnail_url=getattr(member.display_avatar, "url", None),
    )
    await ctx.send(embed=panel)
    await send_mod_log(ctx.guild, f"👢 **Kick**\nUser: {member} (`{member.id}`)\nModerator: {ctx.author} (`{ctx.author.id}`)\nReason: {reason}")


@bot.command(name="bl", aliases=["blacklist"])
@require_owner_actions()
async def blacklist_user(ctx, user: FlexibleUser, *, reason="Blacklisted"):
    # blacklist = permanent ban + mark in the db so they get re-banned if they sneak back
    reason = (reason or "Blacklisted").strip()[:900] or "Blacklisted"
    ban_reason = f"Blacklisted: {reason}"

    # DM first: once banned they usually can't be reached any more.
    dm_msg = await dm_mod_action(user, action="Blacklist (permanent ban)", moderator=ctx.author,
                                 reason=reason, guild=ctx.guild, color=ERROR_COLOR)

    # ban them from the server if they're in it (or by id if not)
    member = ctx.guild.get_member(user.id)
    try:
        if member is not None:
            if not can_moderate_target(ctx, member) and ctx.author.id != ctx.guild.owner_id:
                await _undo_dm(dm_msg)
                return await ctx.send("You can’t blacklist that member because of role hierarchy.")
            await member.ban(reason=f"{ctx.author}: {ban_reason}")
        else:
            await ctx.guild.ban(discord.Object(id=user.id), reason=f"{ctx.author}: {ban_reason}")
    except discord.Forbidden:
        await _undo_dm(dm_msg)
        return await ctx.send("I don’t have permission to ban that user. Check my role is above theirs and I have Ban Members.")
    except discord.HTTPException:
        await _undo_dm(dm_msg)
        logger.exception("Failed to ban user %s during blacklist", user.id)
        return await ctx.send("Discord blocked the ban. They might already be banned, or something else went wrong.")

    db.execute(
        "INSERT OR REPLACE INTO blacklist(guild_id,user_id,moderator_id,reason) VALUES(?,?,?,?)",
        (ctx.guild.id, user.id, ctx.author.id, reason),
    )
    db.commit()
    sanction_id = record_sanction(ctx.guild.id, user.id, ctx.author.id, "Blacklist", reason)
    clear_temp_ban(ctx.guild.id, user.id)  # never auto-unban a blacklisted user
    panel = build_mod_action_embed(
        action_title="GALAXY  /  BLACKLIST",
        member_display=f"{user}\n`{user.id}`",
        reason=reason,
        moderator=f"{ctx.author.mention}\n`{ctx.author.id}`",
        case_id=sanction_id,
        extra_fields=[("Action", "Blacklisted + banned from the server", False), dm_status_field(dm_msg)],
        color=ERROR_COLOR,
    )
    await ctx.send(embed=panel)
    await send_mod_log(
        ctx.guild,
        f"⛔ **Blacklist + Ban**\nUser: {user} (`{user.id}`)\n"
        f"Moderator: {ctx.author} (`{ctx.author.id}`)\nReason: {reason}",
    )


@bot.command(name="unbl", aliases=["unblacklist"])
@require_owner_actions()
async def unblacklist_user(ctx, user_id: int, *, reason="Removed from blacklist"):
    cursor = db.execute(
        "DELETE FROM blacklist WHERE guild_id=? AND user_id=?",
        (ctx.guild.id, user_id),
    )
    db.commit()
    if cursor.rowcount == 0:
        return await ctx.send("That user isn’t on the blacklist.")

    # also unban so they can actually come back
    try:
        user = await bot.fetch_user(user_id)
        await ctx.guild.unban(user, reason=f"{ctx.author}: {reason}")
        label = str(user)
    except discord.NotFound:
        label = f"User `{user_id}`"
    except (discord.Forbidden, discord.HTTPException):
        label = f"User `{user_id}`"
        await ctx.send(
            f"✅ Removed `{user_id}` from the blacklist, but I couldn’t unban them "
            f"(maybe they weren’t banned, or I’m missing permission)."
        )
        await send_mod_log(
            ctx.guild,
            f"✅ **Blacklist removal** (unban failed)\nUser ID: `{user_id}`\n"
            f"Moderator: {ctx.author} (`{ctx.author.id}`)",
        )
        return

    dm_msg = await dm_mod_action(user, action="Blacklist removed + unbanned", moderator=ctx.author,
                                 reason=reason, guild=ctx.guild, color=SUCCESS_COLOR)
    await ctx.send(f"✅ **{label}** removed from the blacklist and unbanned. "
                   f"{'(User DMed.)' if dm_msg else '(Couldn’t DM them.)'}")
    await send_mod_log(
        ctx.guild,
        f"✅ **Blacklist removal + Unban**\nUser: {label} (`{user_id}`)\n"
        f"Moderator: {ctx.author} (`{ctx.author.id}`)\nReason: {reason}",
    )


@bot.command(name="sanctions", aliases=["cases", "history"])
@require_staff_rank(1)  # Trial Moderator+
async def sanctions(ctx, user: FlexibleUser):
    rows = db.execute(
        """SELECT id, sanction_type, reason, details, moderator_id, created_at
           FROM sanctions WHERE guild_id=? AND user_id=? ORDER BY id DESC LIMIT 25""",
        (ctx.guild.id, user.id),
    ).fetchall()
    embed = discord.Embed(
        title="Sanction history",
        color=GALAXY_ACCENT,
        timestamp=discord.utils.utcnow(),
    )
    embed.set_author(name=str(user), icon_url=getattr(getattr(user, "display_avatar", None), "url", None))
    embed.description = f"{getattr(user, 'mention', user)} · `{user.id}`"
    if not rows:
        embed.add_field(name="Records", value="No sanctions on file.", inline=False)
    else:
        lines = []
        for case_id, kind, reason, details, moderator_id, created_at in rows:
            safe = discord.utils.escape_markdown(
                discord.utils.escape_mentions(reason or "No reason")
            )
            if len(safe) > 100:
                safe = safe[:97] + "..."
            extra = f" · {details}" if details else ""
            lines.append(
                f"`#{case_id}` **{kind}** — {safe}{extra}\n"
                f"┗ <@{moderator_id}> · `{created_at}`"
            )
        embed.add_field(
            name=f"{len(rows)} shown (newest first)",
            value="\n".join(lines)[:1024],
            inline=False,
        )
    embed.set_footer(text=f"Steal A Galacticrot  ·  {PREFIX}del sanction <id>")
    await ctx.send(embed=embed)


@bot.command(name="del", aliases=["delsanction", "deletesanction"])
@require_staff_rank(2)  # Senior Moderator+
async def delete_sanction(ctx, *, args: str = ""):
    """Delete a sanction from +sanctions. Supports:
    - +del sanction <sanction_id> [reason]
    - +del sanction @user <sanction_id> [reason]
    - +del sanction @user #<position_in_list> [reason]
    - +del sanction @user all [reason] / +del sanction all @user [reason]
    - +delsanction <sanction_id> [reason] or +delsanction @user <sanction_id> [reason]
    """
    tokens = args.split()
    invoked = (ctx.invoked_with or "del").lower()
    if invoked == "del":
        if not tokens or tokens[0].lower() not in {"sanction", "sanctions", "case", "cases"}:
            return await ctx.send(
                f"Usage: `{PREFIX}del sanction <sanction_id> [reason]` or `{PREFIX}del sanction @user <sanction_id> [reason]`."
            )
        tokens = tokens[1:]
    elif tokens and tokens[0].lower() in {"sanction", "sanctions", "case", "cases"}:
        tokens = tokens[1:]

    if not tokens:
        return await ctx.send(
            f"Usage: `{PREFIX}del sanction <sanction_id> [reason]` or `{PREFIX}del sanction @user <sanction_id> [reason]`."
        )

    target_user = None
    user_match = re.fullmatch(r"<@!?(\d+)>", tokens[0])
    if user_match:
        uid = int(user_match.group(1))
        try:
            target_user = ctx.guild.get_member(uid) or await bot.fetch_user(uid)
            tokens = tokens[1:]
        except discord.NotFound:
            return await ctx.send("I couldn’t find that user. Check the mention or user ID.")
    elif tokens[0].isdigit() and len(tokens[0]) >= 15:
        uid = int(tokens[0])
        try:
            target_user = ctx.guild.get_member(uid) or await bot.fetch_user(uid)
            tokens = tokens[1:]
        except discord.NotFound:
            return await ctx.send("I couldn’t find a user with that ID.")

    if not tokens:
        return await ctx.send(
            f"Please include the sanction ID (or `all`) to delete. Example: `{PREFIX}del sanction @user 2` or `{PREFIX}del sanction 2`."
        )

    if tokens[0].lower() == "all":
        tokens = tokens[1:]
        if target_user is None and tokens:
            m2 = re.fullmatch(r"<@!?(\d+)>", tokens[0])
            if m2:
                uid = int(m2.group(1))
                try:
                    target_user = ctx.guild.get_member(uid) or await bot.fetch_user(uid)
                    tokens = tokens[1:]
                except discord.NotFound:
                    return await ctx.send("I couldn’t find that user.")
            elif tokens[0].isdigit() and len(tokens[0]) >= 15:
                uid = int(tokens[0])
                try:
                    target_user = ctx.guild.get_member(uid) or await bot.fetch_user(uid)
                    tokens = tokens[1:]
                except discord.NotFound:
                    return await ctx.send("I couldn’t find a user with that ID.")
        if target_user is None:
            return await ctx.send(f"Specify which member's sanctions to clear: `{PREFIX}del sanction @user all [reason]`.")
        reason = " ".join(tokens).strip() or "No reason provided"
        rows = db.execute(
            "SELECT id, sanction_type, source_warning_id FROM sanctions WHERE guild_id=? AND user_id=?",
            (ctx.guild.id, target_user.id),
        ).fetchall()
        if not rows:
            return await ctx.send(f"📋 **{target_user}** (`{target_user.id}`) has no sanctions to delete.")
        warning_ids = [r[2] for r in rows if (r[1] or "").lower() == "warn" and r[2] is not None]
        if warning_ids:
            placeholders = ",".join("?" for _ in warning_ids)
            db.execute(f"DELETE FROM warnings WHERE guild_id=? AND id IN ({placeholders})", (ctx.guild.id, *warning_ids))
        db.execute("DELETE FROM sanctions WHERE guild_id=? AND user_id=?", (ctx.guild.id, target_user.id))
        db.execute("DELETE FROM blacklist WHERE guild_id=? AND user_id=?", (ctx.guild.id, target_user.id))
        db.commit()
        await ctx.send(f"✅ Deleted all **{len(rows)}** sanction(s) for **{target_user}** (`{target_user.id}`).")
        asyncio.create_task(send_mod_log(
            ctx.guild,
            f"🧹 **All sanctions deleted**\nUser: {target_user} (`{target_user.id}`)\n"
            f"Count: **{len(rows)}**\nDeleted by: {ctx.author} (`{ctx.author.id}`)\nReason: {reason}"
        ))
        return

    raw_id = tokens[0].lstrip("#")
    if not raw_id.isdigit():
        return await ctx.send(
            f"Invalid sanction ID `{discord.utils.escape_markdown(tokens[0])}`. Use a case number like `1` or `#1`."
        )
    sanction_id = int(raw_id)
    reason = " ".join(tokens[1:]).strip() or "No reason provided"

    if target_user is not None:
        row = db.execute(
            """SELECT id, user_id, sanction_type, reason, source_warning_id
               FROM sanctions WHERE guild_id=? AND user_id=? AND id=?""",
            (ctx.guild.id, target_user.id, sanction_id),
        ).fetchone()
        if row is None and sanction_id >= 1:
            user_rows = db.execute(
                """SELECT id, user_id, sanction_type, reason, source_warning_id
                   FROM sanctions WHERE guild_id=? AND user_id=? ORDER BY id DESC LIMIT 25""",
                (ctx.guild.id, target_user.id),
            ).fetchall()
            if sanction_id <= len(user_rows):
                row = user_rows[sanction_id - 1]
    else:
        row = db.execute(
            """SELECT id, user_id, sanction_type, reason, source_warning_id
               FROM sanctions WHERE guild_id=? AND id=?""",
            (ctx.guild.id, sanction_id),
        ).fetchone()

    if row is None:
        return await ctx.send("That sanction ID doesn’t match anything in the records. Check `+sanctions @user` and try again.")

    actual_id, user_id, sanction_type, original_reason, warning_id = row
    db.execute("DELETE FROM sanctions WHERE guild_id=? AND id=?", (ctx.guild.id, actual_id))
    if (sanction_type or "").lower() == "warn" and warning_id is not None:
        db.execute("DELETE FROM warnings WHERE guild_id=? AND id=?", (ctx.guild.id, warning_id))
    if (sanction_type or "").lower() == "blacklist":
        remaining_bl = db.execute(
            "SELECT 1 FROM sanctions WHERE guild_id=? AND user_id=? AND LOWER(sanction_type)='blacklist'",
            (ctx.guild.id, user_id),
        ).fetchone()
        if not remaining_bl:
            db.execute("DELETE FROM blacklist WHERE guild_id=? AND user_id=?", (ctx.guild.id, user_id))
    db.commit()
    await ctx.send(f"✅ Deleted sanction `#{actual_id}` ({sanction_type}) for <@{user_id}> (`{user_id}`).")
    asyncio.create_task(send_mod_log(
        ctx.guild,
        f"🧹 **Sanction deleted**\nSanction: `#{actual_id}` ({sanction_type})"
        f"\nUser ID: `{user_id}`\nOriginal reason: {original_reason}"
        f"\nDeleted by: {ctx.author} (`{ctx.author.id}`)\nDeletion reason: {reason}",
    ))

@bot.command(name="clear", aliases=["purge"])
@commands.guild_only()
@require_admin_actions()
async def clear_messages(ctx, target_or_amount: str = None, amount: int = None):
    """Delete messages in the channel (Admin / Perm 3+ only).
    Supports:
    - +clear <amount> (1–10000; deletes in batches of 100 — Discord limit)
    - Reply to a user with +clear <amount>
    - +clear @user <amount>
    """
    target_member = None
    delete_count = None

    if target_or_amount is not None and amount is not None:
        try:
            target_member = await resolve_member_arg(ctx, target_or_amount)
        except commands.BadArgument:
            return await ctx.send(
                f"Usage: `{PREFIX}clear <amount>` or reply to a member's message with `{PREFIX}clear <amount>`."
            )
        delete_count = amount
    elif target_or_amount is not None and amount is None:
        if target_or_amount.isdigit():
            delete_count = int(target_or_amount)
            if ctx.message.reference and ctx.message.reference.message_id:
                try:
                    ref_msg = ctx.message.reference.resolved
                    if ref_msg is None:
                        ref_msg = await ctx.channel.fetch_message(ctx.message.reference.message_id)
                    if ref_msg and getattr(ref_msg, "author", None):
                        target_member = ref_msg.author
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    pass
        else:
            return await ctx.send(
                f"Usage: `{PREFIX}clear <amount>` or reply to a member's message with `{PREFIX}clear <amount>`."
            )

    if delete_count is None:
        return await ctx.send(
            f"Usage: `{PREFIX}clear <amount>` or reply to a member's message with `{PREFIX}clear <amount>`."
        )
    if delete_count < 1 or delete_count > 10000:
        return await ctx.send("Please choose an amount between **1 and 10,000** messages.")

    cleared_message_ids.add(ctx.message.id)

    try:
        to_delete = []
        # Scan enough history to find the requested amount
        scan_limit = delete_count + 5 if target_member is None else min(delete_count * 20, 50000)
        if target_member is None:
            async for msg in ctx.channel.history(limit=scan_limit):
                if msg.id == ctx.message.id:
                    continue
                to_delete.append(msg)
                if len(to_delete) >= delete_count:
                    break
        else:
            async for msg in ctx.channel.history(limit=scan_limit):
                if msg.id == ctx.message.id:
                    continue
                if msg.author.id == target_member.id:
                    to_delete.append(msg)
                    if len(to_delete) >= delete_count:
                        break

        # include the command message so it disappears with the rest
        to_delete.append(ctx.message)
        for m in to_delete:
            cleared_message_ids.add(m.id)

        now_utc = discord.utils.utcnow()
        # Discord bulk delete: max 100 msgs, all must be < 14 days old
        FOURTEEN_DAYS = 14 * 24 * 3600
        bulk_eligible = [m for m in to_delete if (now_utc - m.created_at).total_seconds() < FOURTEEN_DAYS]
        older_msgs = [m for m in to_delete if (now_utc - m.created_at).total_seconds() >= FOURTEEN_DAYS]

        actual_deleted = 0

        # Batch bulk deletes in chunks of 100 (Discord hard limit)
        for i in range(0, len(bulk_eligible), 100):
            chunk = bulk_eligible[i:i + 100]
            if len(chunk) >= 2:
                try:
                    await ctx.channel.delete_messages(chunk)
                    actual_deleted += len(chunk)
                except discord.HTTPException as exc:
                    logger.warning("Bulk delete chunk failed: %s", exc)
                    # fall back to one-by-one for this chunk
                    for m in chunk:
                        try:
                            await m.delete()
                            actual_deleted += 1
                        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                            pass
            elif len(chunk) == 1:
                try:
                    await chunk[0].delete()
                    actual_deleted += 1
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    pass
            # small pause between large batches to reduce rate limits
            if i + 100 < len(bulk_eligible):
                await asyncio.sleep(0.6)

        # Older than 14 days must be deleted individually
        for old_msg in older_msgs:
            try:
                await old_msg.delete()
                actual_deleted += 1
                await asyncio.sleep(0.35)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                pass

        # don't count the command message itself in the reported number
        if any(m.id == ctx.message.id for m in to_delete):
            actual_deleted = max(0, actual_deleted - 1)

        log_lines = [
            "🧹 **Messages cleared**",
            f"Channel: {ctx.channel.mention}",
        ]
        if target_member is not None:
            log_lines.append(f"Target: {target_member} (`{target_member.id}`)")
        log_lines.append(f"Deleted: **{actual_deleted}**")
        log_lines.append(f"By: {ctx.author} (`{ctx.author.id}`)")
        asyncio.create_task(send_mod_log(ctx.guild, "\n".join(log_lines)))
        # No public "Deleted X messages" embed — only staff log.
    except discord.Forbidden:
        await ctx.send("I don’t have the **Manage Messages** permission needed to delete messages here.")
    except discord.HTTPException as exc:
        logger.warning("Clear command HTTP error in channel %s: %s", ctx.channel.id, exc)
        await ctx.send(
            f"Discord blocked part of the clear (`{type(exc).__name__}`). "
            "Some messages may remain — try again."
        )



def _staff_role_ids_for_lock():
    """Roles that should keep send access when a channel is locked."""
    return set(PERM1_ROLE_IDS) | {
        ROLE_IDS.get("main_founder"), ROLE_IDS.get("founder"), ROLE_IDS.get("co_owner"),
        ROLE_IDS.get("dev"), ROLE_IDS.get("axelle"), ROLE_IDS.get("drc"), ROLE_IDS.get("senior_drc"),
    }


async def _apply_channel_lock(channel, moderator, *, lock: bool):
    """Change overwrites so non-staff cannot (or can) send messages.

    - Always set @everyone send_messages to False (lock) or None (unlock = inherit).
    - On lock: any role overwrite that allows send_messages is forced to False,
      except staff ladder roles. The Member role is always denied on lock so an
      explicit Allow on that role cannot bypass +lock.
    - On unlock: those non-staff send_messages overwrites are cleared back to inherit.
    Returns (ok, detail_or_error).
    """
    reason = f"Channel {'locked' if lock else 'unlocked'} by {moderator}"
    staff_ids = {rid for rid in _staff_role_ids_for_lock() if rid}
    targets = []

    everyone = channel.overwrites_for(channel.guild.default_role)
    everyone.send_messages = False if lock else None
    targets.append((channel.guild.default_role, everyone))

    for target, ow in list(channel.overwrites.items()):
        if not isinstance(target, discord.Role):
            continue
        if target.is_default():
            continue
        if target.id in staff_ids:
            continue
        is_member_role = target.id == MEMBER_ROLE_ID
        if ow.send_messages is True or (lock and is_member_role):
            patched = channel.overwrites_for(target)
            patched.send_messages = False if lock else None
            targets.append((target, patched))
        elif not lock and ow.send_messages is False:
            patched = channel.overwrites_for(target)
            patched.send_messages = None
            targets.append((target, patched))

    member_role = channel.guild.get_role(MEMBER_ROLE_ID)
    if member_role is not None and all(
        not (isinstance(t, discord.Role) and t.id == member_role.id) for t, _ in targets
    ):
        patched = channel.overwrites_for(member_role)
        if lock:
            patched.send_messages = False
            targets.append((member_role, patched))
        elif patched.send_messages is False:
            patched.send_messages = None
            targets.append((member_role, patched))

    try:
        for target, overwrite in targets:
            await channel.set_permissions(target, overwrite=overwrite, reason=reason)
    except discord.Forbidden:
        return False, (
            "I don’t have permission to edit channel overwrites here. "
            "I need **Manage Channels** / **Manage Permissions**, and my role must be high enough."
        )
    except discord.HTTPException as exc:
        logger.exception("Channel lock/unlock failed for %s", channel.id)
        return False, f"Discord rejected the permission change: {exc}"
    return True, f"updated {len(targets)} overwrite(s)"


@bot.command(name="lock")
@commands.guild_only()
@require_perm1()
async def lock(ctx, channel: discord.TextChannel = None):
    """Lock a channel so members can’t send messages. +lock [#channel]"""
    channel = channel or ctx.channel
    if not isinstance(channel, (discord.TextChannel, discord.VoiceChannel, discord.ForumChannel, discord.StageChannel)):
        return await ctx.send("I can only lock text, voice, forum, or stage channels.")

    ok, detail = await _apply_channel_lock(channel, ctx.author, lock=True)
    if not ok:
        return await ctx.send(embed=build_galaxy_embed(
            detail, title="GALAXY  /  CHANNEL LOCK", color=ERROR_COLOR, footer="GALAXY  ·  STAFF ACTION",
        ))

    try:
        channel = await ctx.guild.fetch_channel(channel.id)
    except (discord.NotFound, discord.Forbidden, discord.HTTPException):
        pass
    final = channel.overwrites_for(channel.guild.default_role)
    verified = final.send_messages is False
    body = (
        f"{channel.mention} is locked.\n"
        "Members can't send messages here until it's unlocked."
    )
    if not verified:
        body += (
            "\n\n"
            "\u26a0\ufe0f @everyone still has send access — "
            "check my **Manage Permissions** and role height."
        )

    await ctx.send(
        embed=build_galaxy_embed(
            body,
            title="GALAXY  /  CHANNEL LOCKED",
            color=WARN_COLOR,
            footer="GALAXY  ·  STAFF ACTION",
        )
    )
    await send_mod_log(
        ctx.guild,
        (
            f"🔒 **Channel locked**\n"
            f"Channel: {channel.mention}\n"
            f"By: {ctx.author} (`{ctx.author.id}`)\n"
            f"{detail}"
        ),
    )


@bot.command(name="unlock")
@commands.guild_only()
@require_perm1()
async def unlock(ctx, channel: discord.TextChannel = None):
    """Unlock a channel so members can chat again. +unlock [#channel]"""
    channel = channel or ctx.channel
    if not isinstance(channel, (discord.TextChannel, discord.VoiceChannel, discord.ForumChannel, discord.StageChannel)):
        return await ctx.send("I can only unlock text, voice, forum, or stage channels.")

    ok, detail = await _apply_channel_lock(channel, ctx.author, lock=False)
    if not ok:
        return await ctx.send(embed=build_galaxy_embed(
            detail, title="GALAXY  /  CHANNEL UNLOCK", color=ERROR_COLOR, footer="GALAXY  ·  STAFF ACTION",
        ))

    await ctx.send(
        embed=build_galaxy_embed(
            (
                f"{channel.mention} is unlocked.\n"
                "Members can chat here again."
            ),
            title="GALAXY  /  CHANNEL UNLOCKED",
            color=SUCCESS_COLOR,
            footer="GALAXY  ·  STAFF ACTION",
        )
    )
    await send_mod_log(
        ctx.guild,
        (
            f"🔓 **Channel unlocked**\n"
            f"Channel: {channel.mention}\n"
            f"By: {ctx.author} (`{ctx.author.id}`)\n"
            f"{detail}"
        ),
    )


@bot.command()
@require_perm1()
async def slowmode(ctx, duration: str):
    raw = str(duration).strip().lower()
    if raw in {"0", "off", "disable", "none"}:
        seconds = 0
    elif raw.isdigit():
        seconds = int(raw)
    else:
        try:
            seconds = parse_duration_seconds(raw)
        except ValueError:
            return await ctx.send("Invalid slowmode duration. Examples: `0` (off), `10`, `30s`, `2m`, `1h` (max **6 hours**).")
    if not 0 <= seconds <= 21600:
        return await ctx.send("Slowmode can be anywhere from **0 seconds to 6 hours (21,600s)**.")
    await ctx.channel.edit(slowmode_delay=seconds, reason=f"Slowmode changed by {ctx.author}")
    label = "off" if seconds == 0 else format_duration_label(seconds)
    await ctx.send(
        embed=build_galaxy_embed(
            f"Slowmode in {ctx.channel.mention} is now **{label}**.",
            title="GALAXY  /  SLOWMODE",
            color=GALAXY_ACCENT,
            footer="GALAXY  ·  STAFF ACTION",
        )
    )
    asyncio.create_task(send_mod_log(
        ctx.guild,
        f"⏱️ **Slowmode changed**\nChannel: {ctx.channel.mention}\nSlowmode: {label}\nBy: {ctx.author} (`{ctx.author.id}`)"
    ))


@bot.command()
@require_perm1()
async def nick(ctx, member: FlexibleMember, *, nickname: str = None):
    if not can_moderate_target(ctx, member):
        return await ctx.send("You can’t change that member’s nickname because of role hierarchy.")
    await member.edit(nick=nickname, reason=f"Nickname changed by {ctx.author}")
    await ctx.send(f"✏️ Changed {member.mention}’s nickname.")
    await send_mod_log(ctx.guild, f"✏️ **Nickname changed**\nMember: {member} (`{member.id}`)\nNew nickname: {nickname or 'Reset to username'}\nBy: {ctx.author} (`{ctx.author.id}`)")


async def find_role_by_name(ctx, role_name):
    """Find a role by mention, id, full name, or a short partial name."""
    text = (role_name or "").strip()
    if not text:
        return None
    # role ping: <@&123...>
    mention = re.fullmatch(r"<@&(\d{15,22})>", text)
    if mention:
        role = ctx.guild.get_role(int(mention.group(1)))
        if role is not None:
            return role
    # raw snowflake
    if text.isdigit() and len(text) >= 15:
        role = ctx.guild.get_role(int(text))
        if role is not None:
            return role
    # mention buried in the string
    buried = re.search(r"<@&(\d{15,22})>", text)
    if buried:
        role = ctx.guild.get_role(int(buried.group(1)))
        if role is not None:
            return role

    wanted = text.casefold()
    roles = [r for r in ctx.guild.roles if not r.is_default()]

    # 1) exact name
    exact = [r for r in roles if r.name.casefold() == wanted]
    if exact:
        return exact[0]

    # 2) starts with what they typed (e.g. "partner" -> "Partnership Manager")
    starts = [r for r in roles if r.name.casefold().startswith(wanted)]
    if len(starts) == 1:
        return starts[0]
    if len(starts) > 1:
        starts.sort(key=lambda r: len(r.name))
        return starts[0]

    # 3) name contains what they typed
    contains = [r for r in roles if wanted in r.name.casefold()]
    if len(contains) == 1:
        return contains[0]
    if len(contains) > 1:
        contains.sort(key=lambda r: len(r.name))
        return contains[0]

    return None


def special_self_escalation(actor, target, role):
    """True when a special user is trying to give THEMSELVES a role above their own highest role.
    Special users still bypass the hierarchy for other people; this only closes the self-promotion hole.
    The server owner is not affected."""
    return (
        actor.id in SPECIAL_USERS
        and actor.id != actor.guild.owner_id
        and target.id == actor.id
        and role > actor.top_role
    )


SELF_ESCALATION_MSG = "You can't give yourself a role above your own highest role."


async def _special_self_role_guard(before, after):
    """Same rule for roles added by hand in Discord: if a special user gives THEMSELVES a role above
    their previous highest role, take it back. (Needs the bot to have View Audit Log.)"""
    try:
        guild = after.guild
        if guild is None or after.id not in SPECIAL_USERS or after.id == guild.owner_id:
            return
        before_ids = {r.id for r in before.roles}
        added = [r for r in after.roles if r.id not in before_ids and not r.is_default()]
        too_high = [r for r in added if r > before.top_role]
        if not too_high:
            return
        me = guild.me
        # only act when THEY made the change (bot-made changes and other admins' changes are left alone)
        self_made = False
        async for entry in guild.audit_logs(limit=6, action=discord.AuditLogAction.member_role_update):
            if entry.target is not None and entry.target.id == after.id and entry.user is not None \
                    and entry.user.id == after.id \
                    and (discord.utils.utcnow() - entry.created_at).total_seconds() < 15:
                self_made = True
                break
        if not self_made:
            return
        removable = [r for r in too_high if not r.managed and me is not None and r < me.top_role]
        if removable:
            await after.remove_roles(*removable, reason="Special users can't give themselves roles above their own")
        asyncio.create_task(send_mod_log(
            guild,
            f"🚫 **Self-promotion blocked**\nUser: {after} (`{after.id}`)\n"
            f"Roles taken back: {', '.join(r.name for r in removable) or 'none (I could not remove them)'}",
        ))
    except (discord.Forbidden, discord.HTTPException):
        logger.warning("Self-role guard couldn't read the audit log or remove the role")
    except Exception:
        logger.exception("special self role guard failed")


bot.add_listener(_special_self_role_guard, "on_member_update")


async def update_member_role(ctx, member, role_name, adding):
    role = await find_role_by_name(ctx, role_name)
    if role is None:
        return await ctx.send(f"I couldn’t find that role. Ping it, use the name, or paste the role id.")
    if role.is_default() or role.managed:
        return await ctx.send("I can’t manage the @everyone role or a role managed by an integration.")
    # Special users + server owner bypass the *author* role hierarchy.
    # The bot's own role must still sit above the target role (Discord rule).
    if (
        ctx.author.id not in SPECIAL_USERS
        and ctx.author.id != ctx.guild.owner_id
        and role >= ctx.author.top_role
    ):
        return await ctx.send("I can’t manage that role because it is equal to or higher than your highest role.")
    if adding and special_self_escalation(ctx.author, member, role):
        return await ctx.send(SELF_ESCALATION_MSG)
    me = ctx.guild.me
    if me is None or role >= me.top_role:
        bot_role = me.top_role.mention if me and me.top_role else "my bot role"
        return await ctx.send(
            f"Discord won’t let me manage {role.mention} because that role is **equal to or above** {bot_role}.\n"
            f"**Fix:** Server Settings → Roles → drag **my bot role** *above* **{role.name}**, then try again."
        )
    # Special users can manage anyone (including themselves); others still respect hierarchy.
    if member.id != ctx.author.id and not can_moderate_target(ctx, member):
        return await ctx.send("You can’t manage roles for that member because of role hierarchy.")
    if adding and role in member.roles:
        return await ctx.send(f"{member.mention} already has {role.mention}.")
    if not adding and role not in member.roles:
        return await ctx.send(f"{member.mention} doesn’t have {role.mention}.")
    action = "added" if adding else "removed"
    try:
        if adding:
            await member.add_roles(role, reason=f"Role added by {ctx.author} ({ctx.author.id})")
        else:
            await member.remove_roles(role, reason=f"Role removed by {ctx.author} ({ctx.author.id})")
    except discord.Forbidden:
        return await ctx.send("I don’t have permission to manage that role. Check that I have Manage Roles and that my bot role is above it.")
    except discord.HTTPException:
        logger.exception("Role update failed for member %s, role %s", member.id, role.id)
        return await ctx.send("Discord couldn’t complete that role update. Please try again.")
    await ctx.send(f"✅ {role.mention} {action} {member.mention}.")
    await send_mod_log(ctx.guild, f"🎭 **Role {action}**\nRole: {role.name} (`{role.id}`)\nMember: {member} (`{member.id}`)\nBy: {ctx.author} (`{ctx.author.id}`)")


async def _parse_role_command_args(ctx, raw: str):
    """Parse optional member + role name for +addrole / +delrole.

    Forms:
      @member Role Name
      Role Name            -> target self
      (reply) Role Name    -> reply author already injected into message content
    """
    raw = (raw or "").strip()
    if not raw:
        return None, None

    # Prefer explicit mention / snowflake at the start as the member
    mention = re.match(r"^(<@!?(\d+)>|(\d{15,22}))\s+(.+)$", raw)
    if mention:
        member_token = mention.group(1)
        role_name = mention.group(4).strip()
        try:
            member = await resolve_member_arg(ctx, member_token)
            return member, role_name
        except commands.BadArgument:
            pass

    # Try first token as member; if that fails, whole string is the role (target = self)
    parts = raw.split(None, 1)
    if len(parts) == 2:
        try:
            member = await resolve_member_arg(ctx, parts[0])
            return member, parts[1].strip()
        except commands.BadArgument:
            pass

    # No member resolved — role is the full text, target self
    return ctx.author, raw


@bot.command(name="addrole")
@commands.guild_only()
@require_staff_rank(5)
async def addrole(ctx, *, args: str = None):
    """Add a role to a member (or yourself).
    Examples:
      +addrole @user Staff Manager
      +addrole Staff Manager          (gives it to you)
      reply to someone: +addrole Staff Manager
    """
    if not args or not args.strip():
        return await ctx.send(
            f"Usage: `{PREFIX}addrole @member Role Name`\n"
            f"`{PREFIX}addrole Role Name` (yourself)\n"
            f"Or reply to them: `{PREFIX}addrole Role Name`"
        )
    member, role_name = await _parse_role_command_args(ctx, args)
    if member is None or not role_name:
        return await ctx.send(
            f"Usage: `{PREFIX}addrole @member Role Name` or `{PREFIX}addrole Role Name`"
        )
    await update_member_role(ctx, member, role_name, adding=True)


@bot.command(name="delrole")
@commands.guild_only()
@require_staff_rank(5)
async def delrole(ctx, *, args: str = None):
    """Remove a role from a member (or yourself).
    Examples:
      +delrole @user Manager Team
      +delrole Manager Team           (removes it from you)
      reply to someone: +delrole Manager Team
    """
    if not args or not args.strip():
        return await ctx.send(
            f"Usage: `{PREFIX}delrole @member Role Name`\n"
            f"`{PREFIX}delrole Role Name` (yourself)\n"
            f"Or reply to them: `{PREFIX}delrole Role Name`"
        )
    member, role_name = await _parse_role_command_args(ctx, args)
    if member is None or not role_name:
        return await ctx.send(
            f"Usage: `{PREFIX}delrole @member Role Name` or `{PREFIX}delrole Role Name`"
        )
    await update_member_role(ctx, member, role_name, adding=False)


@bot.command(name="temprole", aliases=["temproles", "temproleadd"])
@commands.guild_only()
@require_staff_rank(5)
async def temprole(ctx, member: FlexibleMember = None, duration: str = None, *, role_name: str = None):
    """Give a role for a limited time.
    Examples:
      +temprole @user 1h Cool Role
      reply to someone +temprole 30m Cool Role
      +temprole @user 2d Event Access
    """
    # reply can supply the member (handled by FlexibleMember / reply injector)
    if member is None or duration is None or not role_name:
        return await ctx.send(
            f"Usage: `{PREFIX}temprole @user <time> <role name>`\n"
            f"Or reply to their message: `{PREFIX}temprole <time> <role name>`\n"
            f"Time examples: `10m`, `1h`, `6h`, `1d`, `7d`"
        )

    try:
        seconds = parse_duration_seconds(duration)
    except ValueError:
        return await ctx.send(
            f"Invalid time. Examples: `10m`, `30m`, `1h`, `6h`, `1d`.\n"
            f"Full usage: `{PREFIX}temprole @user 1h Role Name`"
        )
    if seconds < 60:
        return await ctx.send("Temp role has to last at least **1 minute**.")
    if seconds > 30 * 86400:
        return await ctx.send("Temp role can’t be longer than **30 days**.")

    role = await find_role_by_name(ctx, role_name)
    if role is None:
        return await ctx.send(f"I couldn’t find a role named **{discord.utils.escape_markdown(role_name)}**.")
    if role.is_default() or role.managed:
        return await ctx.send("I can’t manage the @everyone role or a role managed by an integration.")
    if (
        ctx.author.id not in SPECIAL_USERS
        and ctx.author.id != ctx.guild.owner_id
        and role >= ctx.author.top_role
    ):
        return await ctx.send("That role is equal to or higher than your highest role.")
    if special_self_escalation(ctx.author, member, role):
        return await ctx.send(SELF_ESCALATION_MSG)
    me = ctx.guild.me
    if me is None or role >= me.top_role:
        bot_role = me.top_role.mention if me and me.top_role else "my bot role"
        return await ctx.send(
            f"Discord won’t let me manage {role.mention} because that role is **equal to or above** {bot_role}.\n"
            f"**Fix:** Server Settings → Roles → drag **my bot role** *above* **{role.name}**, then try again."
        )
    if member.id != ctx.author.id and not can_moderate_target(ctx, member):
        return await ctx.send("You can’t manage roles for that member because of role hierarchy.")

    already_had = role in member.roles
    if not already_had:
        try:
            await member.add_roles(role, reason=f"Temp role by {ctx.author} ({ctx.author.id}) for {format_duration_label(seconds)}")
        except discord.Forbidden:
            return await ctx.send("I don’t have permission to add that role. Check Manage Roles + role order.")
        except discord.HTTPException:
            logger.exception("Temp role add failed for %s / %s", member.id, role.id)
            return await ctx.send("Discord couldn’t add that role. Try again.")

    key = (ctx.guild.id, member.id, role.id)
    old_task = temp_role_tasks.pop(key, None)
    if old_task and not old_task.done():
        old_task.cancel()

    async def _remove_later():
        try:
            await asyncio.sleep(seconds)
            # re-fetch in case they left / rejoined
            target = ctx.guild.get_member(member.id)
            if target is None:
                return
            current_role = ctx.guild.get_role(role.id)
            if current_role is None or current_role not in target.roles:
                return
            await target.remove_roles(current_role, reason="Temp role expired")
            await send_mod_log(
                ctx.guild,
                f"⌛ **Temp role expired**\nRole: {current_role.name} (`{current_role.id}`)\n"
                f"Member: {target} (`{target.id}`)",
            )
        except asyncio.CancelledError:
            return
        except (discord.Forbidden, discord.HTTPException):
            logger.exception("Failed to remove temp role %s from %s", role.id, member.id)
        finally:
            temp_role_tasks.pop(key, None)

    temp_role_tasks[key] = asyncio.create_task(_remove_later())
    label = format_duration_label(seconds)
    if already_had:
        await ctx.send(
            f"⏱️ {member.mention} already had {role.mention}. Timer reset — it will be removed in **{label}**."
        )
    else:
        await ctx.send(
            f"⏱️ Gave {member.mention} {role.mention} for **{label}**. It’ll be removed automatically."
        )
    await send_mod_log(
        ctx.guild,
        f"⏱️ **Temp role added**\nRole: {role.name} (`{role.id}`)\n"
        f"Member: {member} (`{member.id}`)\nDuration: {label}\n"
        f"By: {ctx.author} (`{ctx.author.id}`)",
    )


@bot.command(name="unwarn")
@require_perm1()
async def unwarn(ctx, warning_id: int):
    row = db.execute("SELECT user_id, reason FROM warnings WHERE guild_id=? AND id=?", (ctx.guild.id, warning_id)).fetchone()
    if row is None:
        return await ctx.send("I couldn’t find that warning. Make sure you copied the right ID.")
    db.execute("DELETE FROM warnings WHERE guild_id=? AND id=?", (ctx.guild.id, warning_id))
    db.execute(
        "DELETE FROM sanctions WHERE guild_id=? AND source_warning_id=? AND sanction_type='Warn'",
        (ctx.guild.id, warning_id),
    )
    db.commit()
    unwarned = ctx.guild.get_member(row[0])
    if unwarned is None:
        try:
            unwarned = await bot.fetch_user(row[0])
        except (discord.NotFound, discord.HTTPException):
            unwarned = None
    dm_msg = None
    if unwarned is not None:
        dm_msg = await dm_mod_action(unwarned, action="Warning removed", moderator=ctx.author,
                                     reason=f"Warning #{warning_id} was removed from your record. "
                                            f"Original reason: {row[1]}",
                                     guild=ctx.guild, color=SUCCESS_COLOR)
    await ctx.send(f"✅ Removed warning `#{warning_id}` from user `{row[0]}` and its sanctions history. "
                   f"{'(User DMed.)' if dm_msg else '(Couldn’t DM them.)'}")
    await send_mod_log(ctx.guild, f"🧹 **Warning removed**\nWarning: `#{warning_id}`\nUser ID: `{row[0]}`\nOriginal reason: {row[1]}\nBy: {ctx.author} (`{ctx.author.id}`)")


@bot.command(aliases=["whois"])
async def userinfo(ctx, target_input: str = None):
    if target_input is None:
        target = ctx.author
    else:
        try:
            target = await resolve_member_arg(ctx, target_input)
        except commands.BadArgument:
            target = await resolve_user_arg(ctx, target_input)
    is_member = isinstance(target, discord.Member)
    embed = discord.Embed(
        title="GALAXY  /  USER INFO",
        color=GALAXY_ACCENT,
        timestamp=discord.utils.utcnow(),
    )
    embed.set_author(name=str(target), icon_url=target.display_avatar.url)
    embed.set_thumbnail(url=target.display_avatar.url)
    embed.add_field(name="User ID", value=f"`{target.id}`", inline=True)
    embed.add_field(name="Created", value=discord.utils.format_dt(target.created_at, style="R"), inline=True)
    if is_member:
        embed.add_field(
            name="Joined",
            value=discord.utils.format_dt(target.joined_at, style="R") if target.joined_at else "Unknown",
            inline=True,
        )
        embed.add_field(name="Top role", value=target.top_role.mention, inline=True)
        rank = effective_staff_rank(target)
        embed.add_field(name="Staff rank", value=f"Perm **{rank}**" if rank else "Member", inline=True)
        coins = get_coin_balance(ctx.guild.id, target.id)
        embed.add_field(name="Galaxy Coins", value=f"**{coins:,}**", inline=True)
    else:
        embed.add_field(name="Status", value="Not currently in this server", inline=True)
    embed.set_footer(text="GALAXY  ·  LOOKUP")
    await ctx.send(embed=embed)


@bot.command()
@require_perm1()
async def serverinfo(ctx):
    guild = ctx.guild
    embed = discord.Embed(
        title="GALAXY  /  SERVER INFO",
        description=f"**{guild.name}**",
        color=GALAXY_ACCENT,
        timestamp=discord.utils.utcnow(),
    )
    if guild.icon:
        embed.set_thumbnail(url=guild.icon.url)
    embed.add_field(name="Server ID", value=f"`{guild.id}`", inline=True)
    embed.add_field(name="Members", value=f"**{guild.member_count:,}**", inline=True)
    embed.add_field(name="Owner", value=f"<@{guild.owner_id}>", inline=True)
    embed.add_field(name="Created", value=discord.utils.format_dt(guild.created_at, style="R"), inline=True)
    embed.add_field(name="Channels", value=f"**{len(guild.channels)}**", inline=True)
    embed.add_field(name="Roles", value=f"**{len(guild.roles)}**", inline=True)
    embed.set_footer(text="GALAXY  ·  LOOKUP")
    await ctx.send(embed=embed)


@bot.command()
async def avatar(ctx, target_input: str = None):
    if target_input is None:
        target = ctx.author
    else:
        try:
            target = await resolve_member_arg(ctx, target_input)
        except commands.BadArgument:
            target = await resolve_user_arg(ctx, target_input)
    display = getattr(target, "display_name", getattr(target, "global_name", None) or target.name)
    embed = discord.Embed(
        title="GALAXY  /  AVATAR",
        description=f"**{discord.utils.escape_markdown(display)}**",
        color=GALAXY_ACCENT,
        timestamp=discord.utils.utcnow(),
    )
    embed.set_image(url=target.display_avatar.url)
    embed.set_footer(text="GALAXY  ·  LOOKUP")
    await ctx.send(embed=embed)


@bot.command(aliases=["mc"])
async def membercount(ctx):
    embed = discord.Embed(
        title="GALAXY  /  MEMBER COUNT",
        description=f"**{ctx.guild.name}** has **{ctx.guild.member_count:,}** members.",
        color=GALAXY_ACCENT,
        timestamp=discord.utils.utcnow(),
    )
    embed.set_footer(text="GALAXY  ·  LOOKUP")
    await ctx.send(embed=embed)


@bot.command()
@require_perm1()
async def roleinfo(ctx, role: discord.Role):
    embed = discord.Embed(
        title="GALAXY  /  ROLE INFO",
        description=f"{role.mention} · **{discord.utils.escape_markdown(role.name)}**",
        color=role.color if role.color.value else GALAXY_ACCENT,
        timestamp=discord.utils.utcnow(),
    )
    embed.add_field(name="Role ID", value=f"`{role.id}`", inline=True)
    embed.add_field(name="Members", value=f"**{len(role.members):,}**", inline=True)
    embed.add_field(name="Position", value=f"**{role.position}**", inline=True)
    embed.add_field(name="Mentionable", value="Yes" if role.mentionable else "No", inline=True)
    embed.add_field(name="Hoisted", value="Yes" if role.hoist else "No", inline=True)
    embed.add_field(name="Created", value=discord.utils.format_dt(role.created_at, style="R"), inline=True)
    embed.set_footer(text="GALAXY  ·  LOOKUP")
    await ctx.send(embed=embed)


@bot.command()
@require_perm1()
async def ping(ctx):
    ms = round(bot.latency * 1000)
    embed = discord.Embed(
        title="GALAXY  /  PING",
        description=f"Right here.\nLatency: **`{ms} ms`**",
        color=SUCCESS_COLOR if ms < 200 else WARN_COLOR,
        timestamp=discord.utils.utcnow(),
    )
    embed.set_footer(text="GALAXY  ·  STATUS")
    await ctx.send(embed=embed)


@bot.command(name="botinfo", aliases=["uptime", "about"])
async def botinfo(ctx):
    """Bot status, uptime, and basic diagnostics."""
    uptime_s = max(0, int(time.time() - BOT_STARTED_AT))
    days, rem = divmod(uptime_s, 86400)
    hours, rem = divmod(rem, 3600)
    mins, secs = divmod(rem, 60)
    parts = []
    if days:
        parts.append(f"{days}d")
    if hours or days:
        parts.append(f"{hours}h")
    parts.append(f"{mins}m")
    parts.append(f"{secs}s")
    uptime_label = " ".join(parts)
    latency = round(bot.latency * 1000)
    guilds = len(bot.guilds)
    members = sum(g.member_count or 0 for g in bot.guilds)
    coin_holders = 0
    coin_total = 0
    try:
        row = _safe_coin_totals(db, "WHERE balance > 0")
        coin_holders = int(row[0] or 0)
        coin_total = int(row[1] or 0)
    except Exception:
        logger.exception("botinfo coin stats failed")
    embed = discord.Embed(
        title="GALAXY  /  BOT INFO",
        description="Steal A Galacticrot community systems.",
        color=GALAXY_ACCENT,
        timestamp=discord.utils.utcnow(),
    )
    embed.add_field(name="Uptime", value=f"**{uptime_label}**", inline=True)
    embed.add_field(name="Latency", value=f"**{latency} ms**", inline=True)
    embed.add_field(name="Servers", value=f"**{guilds}**", inline=True)
    embed.add_field(name="Members (cached)", value=f"**{members:,}**", inline=True)
    embed.add_field(name="Coin holders", value=f"**{coin_holders:,}**", inline=True)
    embed.add_field(name="Coins in circulation", value=f"**{coin_total:,}**", inline=True)
    embed.add_field(name="Prefix", value=f"`{PREFIX}`", inline=True)
    embed.add_field(name="discord.py", value=f"`{getattr(discord, '__version__', '?')}`", inline=True)
    if bot.user:
        embed.set_thumbnail(url=bot.user.display_avatar.url)
        embed.set_footer(text=f"GALAXY  ·  {bot.user}  ·  ID {bot.user.id}")
    else:
        embed.set_footer(text="GALAXY  ·  STATUS")
    await ctx.send(embed=embed)


@bot.command(name="remind", aliases=["remindme"])
@commands.cooldown(1, 5, commands.BucketType.user)
async def remind(ctx, duration: str = None, *, text: str = None):
    """Set a personal reminder. Example: +remind 30m check the event"""
    if duration is None or not text:
        return await ctx.send(
            f"Usage: `{PREFIX}remind <time> <message>`\n"
            f"Examples: `{PREFIX}remind 10m stretch` · `{PREFIX}remind 2h staff meeting`"
        )
    try:
        seconds = parse_duration_seconds(duration)
    except ValueError:
        return await ctx.send(
            f"Invalid time. Examples: `10m`, `1h`, `2h30m` is not supported — use `2h`.\n"
            f"Try: `{PREFIX}remind 30m check applications`"
        )
    if seconds < 30:
        return await ctx.send("Reminders need to be at least **30 seconds**.")
    if seconds > 7 * 86400:
        return await ctx.send("Reminders can’t be longer than **7 days**.")
    label = format_duration_label(seconds)
    await ctx.send(
        embed=build_galaxy_embed(
            f"Okay {ctx.author.mention} — I’ll remind you in **{label}**:\n> {discord.utils.escape_markdown(text[:500])}",
            title="GALAXY  /  REMINDER SET",
            color=SUCCESS_COLOR,
            footer="GALAXY  ·  REMINDERS",
        )
    )

    async def _fire():
        try:
            await asyncio.sleep(seconds)
            panel = build_galaxy_embed(
                f"⏰ {ctx.author.mention} reminder:\n> {discord.utils.escape_markdown(text[:900])}",
                title="GALAXY  /  REMINDER",
                color=GALAXY_ACCENT,
                footer="GALAXY  ·  REMINDERS",
            )
            try:
                await ctx.author.send(embed=panel)
            except (discord.Forbidden, discord.HTTPException):
                try:
                    await ctx.channel.send(
                        content=ctx.author.mention,
                        embed=panel,
                        allowed_mentions=discord.AllowedMentions(users=[ctx.author]),
                    )
                except (discord.Forbidden, discord.HTTPException):
                    logger.warning("Could not deliver reminder to %s", ctx.author.id)
        except asyncio.CancelledError:
            return

    task = asyncio.create_task(_fire())
    active_reminders.setdefault(ctx.author.id, []).append(task)


# ---------------------------------------------------------------------------
# GAMES: +code (first to type the code wins coins) is Trial Director
# and above ONLY, by ROLE. Discord Administrator permission, server ownership
# and lower staff roles (Head Admin and below) do NOT grant access.
# +poker (5-card draw card game, 2-5 players) is open to everyone.
# ---------------------------------------------------------------------------
def require_asm_plus():
    async def predicate(ctx):
        return ctx.guild is not None and can_start_riddles(ctx.author)
    return commands.check(predicate)


# +code: Trial Director and above ONLY, by role (Head Director is above Trial Director,
# so it is included). Discord Administrator permission does not bypass this.
CODE_COMMAND_ROLE_IDS = {
    ROLE_IDS["trial_director"], ROLE_IDS["head_director"],
    ROLE_IDS["senior_drc"], ROLE_IDS["drc"], ROLE_IDS["axelle"], ROLE_IDS["dev"],
    ROLE_IDS["main_founder"], ROLE_IDS["founder"], ROLE_IDS["co_owner"],
}


def require_director_plus():
    async def predicate(ctx):
        return ctx.guild is not None and bool(member_role_ids(ctx.author) & CODE_COMMAND_ROLE_IDS)
    return commands.check(predicate)


CODE_EXPIRE_SECONDS = 10 * 60      # an unclaimed code expires after 10 minutes
CODE_PING_ROLE_ID = 1571339142816858132  # role that can get pinged when a code drops
CODE_PING_CHANCE = 0.20  # ~20% chance a code drop pings the role (auto and manual)
MAX_CODE_REWARD = MAX_SQLITE_INT  # manual code rewards may use any positive SQLite-safe coin amount
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O/1/I confusion
active_codes = {}                  # (guild_id, "manual"|"auto") -> {"code", "amount", "channel_id", ...}


async def _award_code_claim(message, active):
    """Pay the first person who typed the active code."""
    guild_id = message.guild.id
    try:
        change_coins(guild_id, message.author.id, active["amount"])
        new_bal = get_coin_balance(guild_id, message.author.id)
    except Exception:
        logger.exception("Code payout failed for user %s", message.author.id)
        # Restore this claim if the payout failed, so stock is never consumed unfairly.
        active["remaining"] = active.get("remaining", 1) + 1
        active.setdefault("claimed_by", set()).discard(message.author.id)
        active_codes[(guild_id, active.get("slot", "manual"))] = active
        return False
    panel = build_galaxy_embed(
        f"› {message.author.mention} typed the code first and won "
        f"**{active['amount']:,} Galaxy Coins**!\n"
        f"Balance: **{new_bal:,}**",
        title="GALAXY  /  CODE CLAIMED", color=SUCCESS_COLOR, footer="GALAXY  ·  CODE DROP",
    )
    try:
        await message.channel.send(
            embed=panel,
            allowed_mentions=discord.AllowedMentions(users=[message.author], roles=False, everyone=False),
        )
    except (discord.Forbidden, discord.HTTPException):
        logger.exception("Failed to announce code winner in %s", message.channel.id)
    # Update the drop panel after each successful claim; close it when stock is empty.
    if active.get("message_id"):
        try:
            drop_channel = message.guild.get_channel(active["channel_id"]) or message.channel
            drop_message = await drop_channel.fetch_message(active["message_id"])
            if active.get("remaining", 0) <= 0:
                updated = build_galaxy_embed(
                    f"This code is out of stock. Last claim: {message.author.mention}.",
                    title="GALAXY  /  CODE DROP (SOLD OUT)", color=GALAXY_COLOR, footer="GALAXY  ·  CODE DROP",
                )
            else:
                updated = drop_message.embeds[0].copy() if drop_message.embeds else build_galaxy_embed(
                    "Code still available.", title="GALAXY  /  CODE DROP", color=GALAXY_COLOR,
                    footer="GALAXY  ·  CODE DROP",
                )
                updated.description = (
                    f"First **{active['remaining']}** people to type this code in chat can still win "
                    f"**{active['amount']:,} Galaxy Coins** each.\n\n"
                    f"# `{_anti_paste_code(active['code'])}`\n\n"
                    f"You have to **type it out** — copy and paste won't work.\n"
                    f"Expires in **{CODE_EXPIRE_SECONDS // 60} minutes**."
                )
            await drop_message.edit(embed=updated)
        except (discord.Forbidden, discord.NotFound, discord.HTTPException):
            pass
    await send_mod_log(
        message.guild,
        f"🎟️ **Code claimed**\nWinner: {message.author} (`{message.author.id}`)"
        f"\nAmount: {active['amount']:,}\nStarted by: <@{active['starter_id']}>",
    )
    return True


# Invisible characters hidden inside the displayed code. They are copied along with
# the code, so a pasted code no longer matches and has to be typed by hand.
CODE_INVISIBLE_CHARS = ("\u200b", "\u200c", "\u200d", "\u2060")


def _anti_paste_code(code):
    """The code as shown to members: looks normal, but pasting it won't work."""
    return "".join(ch + random.choice(CODE_INVISIBLE_CHARS) for ch in code)


def _strip_invisible(text):
    for ch in CODE_INVISIBLE_CHARS:
        text = text.replace(ch, "")
    return text


AUTO_CODE_CHANNEL_ID = 1575961199047348366   # channel where the bot drops codes by itself
AUTO_CODE_MIN = 1                            # smallest automatic reward (coins)
AUTO_CODE_MAX = 1_000_000                    # biggest automatic reward: 1 million coins (very rare)
AUTO_CODE_RARITY = 8                         # higher = rarer big rewards (reward = MAX * random()**RARITY)
AUTO_CODE_INTERVAL_SECONDS = 30 * 60         # an automatic drop every 30 minutes, whether or not staff used +code
AUTO_CODE_STOCK = 3                           # stock when an automatic drop gets the bonus stock
AUTO_CODE_STOCK_CHANCE = 0.10                 # 10% chance an automatic code gets 3 claims; otherwise it gets 1
MAX_CODE_STOCK = MAX_SQLITE_INT               # manual stock can be any positive whole-number amount
last_auto_code_at = {}                       # guild_id -> time of the latest AUTOMATIC drop


def _code_drop_embed(reward, code, remaining):
    """Build the code panel with the current number of claims remaining."""
    return build_galaxy_embed(
        f"First **{remaining}** people to type this code in chat (any channel) each win "
        f"**{reward:,} Galaxy Coins**!\n\n"
        f"# `{_anti_paste_code(code)}`\n\n"
        f"You have to **type it out** — copy and paste won't work.\n"
        f"Expires in **{CODE_EXPIRE_SECONDS // 60} minutes**.",
        title="GALAXY  /  CODE DROP", color=GALAXY_ACCENT, footer="GALAXY  ·  CODE DROP",
    )


async def _send_code_drop(channel, reward, starter_id, starter_label, always_ping=False, slot="manual", stock=1, custom_code=None, ping_override=None):
    """Post a code drop with a limited number of claims."""
    guild = channel.guild
    code = custom_code.upper() if custom_code else "".join(random.choice(CODE_ALPHABET) for _ in range(8))
    panel = _code_drop_embed(reward, code, stock)
    # ping_override lets slash commands explicitly choose ping/no-ping.
    # Otherwise +code can force a ping and automatic drops use the configured chance.
    should_ping = ping_override if ping_override is not None else (always_ping or random.random() < CODE_PING_CHANCE)
    if should_ping:
        sent = await channel.send(
            content=f"<@&{CODE_PING_ROLE_ID}>",
            embed=panel,
            allowed_mentions=discord.AllowedMentions(
                roles=[discord.Object(id=CODE_PING_ROLE_ID)], users=False, everyone=False),
        )
    else:
        sent = await channel.send(embed=panel, allowed_mentions=discord.AllowedMentions.none())
    now = time.time()
    active_codes[(guild.id, slot)] = {
        "code": code, "amount": reward, "channel_id": channel.id, "slot": slot,
        "message_id": sent.id, "starter_id": starter_id, "expires_at": now + CODE_EXPIRE_SECONDS,
        "remaining": stock, "stock": stock, "claimed_by": set(),
    }
    await send_mod_log(
        guild,
        f"🎟️ **Code dropped**\nBy: {starter_label}\nChannel: {channel.mention}"
        f"\nReward per claim: {reward:,}\nStock: {stock}",
    )
    return sent


async def auto_code_scheduler():
    """Drop a code by itself in the code channel every AUTO_CODE_INTERVAL_SECONDS (30 min)."""
    await bot.wait_until_ready()
    # Start the clock at boot so a restart never fires a code instantly.
    for guild in bot.guilds:
        last_auto_code_at.setdefault(guild.id, time.time())
    while not bot.is_closed():
        await asyncio.sleep(15)
        try:
            for guild in bot.guilds:
                channel = guild.get_channel(AUTO_CODE_CHANNEL_ID)
                if not isinstance(channel, discord.TextChannel):
                    continue
                now = time.time()
                last = last_auto_code_at.setdefault(guild.id, now)
                if now - last < AUTO_CODE_INTERVAL_SECONDS:
                    continue
                last_auto_code_at[guild.id] = now  # reset first so a failure can't loop-spam
                reward = max(AUTO_CODE_MIN, min(AUTO_CODE_MAX, int(AUTO_CODE_MAX * (random.random() ** AUTO_CODE_RARITY))))
                # Automatic drops normally have 1 claim. Only 10% (configurable)
                # receive bonus stock (3 claims by default). Each member can claim
                # a particular code only once.
                auto_stock = AUTO_CODE_STOCK if random.random() < AUTO_CODE_STOCK_CHANCE else 1
                await _send_code_drop(
                    channel, reward, bot.user.id, "automatic drop (bot)",
                    slot="auto", stock=auto_stock,
                )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Automatic code drop failed")


@bot.command(name="code", aliases=["dropcode", "coincode"])
@commands.guild_only()
@require_director_plus()
async def code_cmd(ctx, amount: str = None, stock: str = "1"):
    """Drop a code with limited claims. Usage: +code [reward] [stock]"""
    current = active_codes.get((ctx.guild.id, "manual"))
    if current and time.time() < current["expires_at"]:
        return await ctx.send(
            f"There's already an active code in <#{current['channel_id']}>. "
            "Wait for it to be claimed or to expire."
        )
    if amount is None:
        reward = random.randint(GALAXY_QUESTION_REWARD_MIN, GALAXY_QUESTION_REWARD_MAX)
    else:
        try:
            reward = parse_coin_amount(amount)
        except ValueError:
            return await ctx.send(
                f"Usage: `{PREFIX}code [reward] [stock]` — example: `{PREFIX}code 500 10`."
            )
        if not 1 <= reward <= MAX_CODE_REWARD:
            return await ctx.send(f"The reward must be a positive whole-number amount (up to **{MAX_CODE_REWARD:,}** coins).")

    try:
        claim_stock = int(stock)
    except (TypeError, ValueError):
        return await ctx.send("Stock must be a whole number.")
    if not 1 <= claim_stock <= MAX_CODE_STOCK:
        return await ctx.send(f"Stock must be between **1** and **{MAX_CODE_STOCK:,}** claims.")

    await _send_code_drop(
        ctx.channel, reward, ctx.author.id, f"{ctx.author} (`{ctx.author.id}`)",
        always_ping=False, stock=claim_stock,
    )


# /customcode access is based ONLY on these staff roles. Discord Administrator
# permission does not grant access, and lower admin/moderator roles are excluded.
CUSTOM_CODE_ROLE_IDS = {
    ROLE_IDS["server_manager"], ROLE_IDS["manager"],
    ROLE_IDS["assistant_head_manager"], ROLE_IDS["head_manager"],
    ROLE_IDS["trial_director"], ROLE_IDS["head_director"],
    ROLE_IDS["senior_drc"], ROLE_IDS["drc"], ROLE_IDS["axelle"], ROLE_IDS["dev"],
    ROLE_IDS["main_founder"], ROLE_IDS["founder"], ROLE_IDS["co_owner"],
}


@bot.tree.command(name="customcode", description="Create a Galaxy Coins code with your own name, reward, and stock.")
@discord.app_commands.guild_only()
async def custom_code_slash(
    interaction: discord.Interaction,
    reward: str,
    stock: int,
    code: str,
    ping: bool = True,
):
    """Create a custom named code. Set ping to false to post without pinging the role."""
    if interaction.guild is None or not isinstance(interaction.user, discord.Member):
        return await interaction.response.send_message(
            "This command can only be used inside the server.", ephemeral=True
        )

    # Role IDs only: Administrator permission by itself never grants access.
    if not (member_role_ids(interaction.user) & CUSTOM_CODE_ROLE_IDS):
        return await interaction.response.send_message(
            "You need the Server Manager role or a higher approved staff role to use this command.",
            ephemeral=True,
        )

    current = active_codes.get((interaction.guild.id, "manual"))
    if current and time.time() < current["expires_at"]:
        return await interaction.response.send_message(
            f"There's already an active code in <#{current['channel_id']}>. Wait for it to be claimed or to expire.",
            ephemeral=True,
        )

    try:
        reward_amount = parse_coin_amount(reward)
    except ValueError:
        return await interaction.response.send_message(
            "Reward must be a valid whole-number coin amount.", ephemeral=True
        )
    if not 1 <= reward_amount <= MAX_CODE_REWARD:
        return await interaction.response.send_message(
            f"The reward must be a positive whole-number amount (up to **{MAX_CODE_REWARD:,}** coins).",
            ephemeral=True,
        )

    if not 1 <= stock <= MAX_CODE_STOCK:
        return await interaction.response.send_message(
            f"Stock must be between **1** and **{MAX_CODE_STOCK:,}** claims.", ephemeral=True
        )

    chosen_code = code.strip().upper()
    if not 3 <= len(chosen_code) <= 24 or not all(ch.isalnum() or ch in "_-" for ch in chosen_code):
        return await interaction.response.send_message(
            "Your code must be 3–24 characters and use only letters, numbers, `_` or `-`.",
            ephemeral=True,
        )

    now = time.time()
    for (guild_id, slot_name), active in list(active_codes.items()):
        if guild_id != interaction.guild.id:
            continue
        if now >= active.get("expires_at", 0):
            active_codes.pop((guild_id, slot_name), None)
        elif active.get("code", "").upper() == chosen_code:
            return await interaction.response.send_message(
                "That code is already active. Choose a different code.", ephemeral=True
            )

    await interaction.response.defer(ephemeral=True)
    await _send_code_drop(
        interaction.channel, reward_amount, interaction.user.id,
        f"{interaction.user} (`{interaction.user.id}`)",
        always_ping=False, stock=stock, custom_code=chosen_code, ping_override=ping,
    )
    ping_status = "and pinged the code role" if ping else "without pinging the code role"
    await interaction.followup.send(
        f"Created code **{chosen_code}** with **{reward_amount:,}** coins and **{stock:,}** claim(s), {ping_status}.",
        ephemeral=True,
    )


# ----------------------------- 1v1 POKER -----------------------------------
POKER_TURN_TIMEOUT = 120           # seconds to choose cards before auto-standing
POKER_SUITS = ("♠", "♥", "♦", "♣")
POKER_RANK_LABELS = {11: "J", 12: "Q", 13: "K", 14: "A"}
POKER_HAND_NAMES = (
    "High Card", "Pair", "Two Pair", "Three of a Kind", "Straight",
    "Flush", "Full House", "Four of a Kind", "Straight Flush",
)
poker_busy = set()                 # (guild_id, user_id) in a pending/active duel


def _card_text(card):
    return f"{POKER_RANK_LABELS.get(card[0], str(card[0]))}{POKER_SUITS[card[1]]}"


def _hand_text(cards):
    return "  ".join(f"`{_card_text(c)}`" for c in cards)


def evaluate_poker_hand(cards):
    """Return a comparable (category, tiebreakers) tuple for a 5-card hand."""
    ranks = sorted((c[0] for c in cards), reverse=True)
    counts = {}
    for r in ranks:
        counts[r] = counts.get(r, 0) + 1
    groups = sorted(counts.items(), key=lambda kv: (kv[1], kv[0]), reverse=True)
    ordered = [r for r, _ in groups]
    flush = len({c[1] for c in cards}) == 1
    unique = sorted(set(ranks), reverse=True)
    straight_high = None
    if len(unique) == 5:
        if unique[0] - unique[4] == 4:
            straight_high = unique[0]
        elif unique == [14, 5, 4, 3, 2]:  # A-2-3-4-5 "wheel"
            straight_high = 5
    if straight_high and flush:
        return (8, [straight_high])
    if groups[0][1] == 4:
        return (7, ordered)
    if groups[0][1] == 3 and groups[1][1] == 2:
        return (6, ordered)
    if flush:
        return (5, ranks)
    if straight_high:
        return (4, [straight_high])
    if groups[0][1] == 3:
        return (3, ordered)
    if groups[0][1] == 2 and groups[1][1] == 2:
        return (2, ordered)
    if groups[0][1] == 2:
        return (1, ordered)
    return (0, ranks)


def poker_hand_name(cards):
    score = evaluate_poker_hand(cards)
    if score[0] == 8 and score[1][0] == 14:
        return "Royal Flush"
    return POKER_HAND_NAMES[score[0]]


MAX_POKER_PLAYERS = 5  # host + up to 4 invited (5 cards + up to 5 draws each still fits a 52-card deck)


class PokerGame:
    def __init__(self, guild, players, amount):
        self.guild = guild
        self.players = list(players)      # members who accepted and paid the ante
        self.amount = amount
        self.pot = amount * len(self.players)
        deck = [(r, s) for r in range(2, 15) for s in range(4)]
        random.shuffle(deck)
        self.deck = deck
        self.hands = {p.id: [self.deck.pop() for _ in range(5)] for p in self.players}
        self.locked = set()
        self.finished = False
        self.message = None
        self.watch_task = None

    def release(self):
        for p in self.players:
            poker_busy.discard((self.guild.id, p.id))

    def status_embed(self):
        lines = []
        for p in self.players:
            state = "✅ locked in" if p.id in self.locked else "⏳ choosing cards"
            lines.append(f"{p.mention} — {state}")
        return build_galaxy_embed(
            f"**Poker · 5-card draw · {len(self.players)} players**\n"
            f"Pot: **{self.pot:,}** Galaxy Coins (**{self.amount:,}** each)\n\n" + "\n".join(lines) +
            "\n\nPress **View Hand / Draw** to see your cards privately and swap any of them once.",
            title="GALAXY  /  POKER DUEL", color=GALAXY_ACCENT, footer="GALAXY  ·  CASINO",
        )

    async def refresh(self):
        if self.message is None or self.finished:
            return
        try:
            await self.message.edit(embed=self.status_embed())
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            pass

    async def lock_in(self, user_id, discard):
        if self.finished or user_id in self.locked:
            return False
        hand = self.hands[user_id]
        for i in sorted(discard):
            hand[i] = self.deck.pop()
        self.locked.add(user_id)
        return True

    async def watch(self):
        try:
            await asyncio.sleep(POKER_TURN_TIMEOUT)
        except asyncio.CancelledError:
            return
        try:
            await self.finish(timed_out=True)
        except Exception:
            logger.exception("Poker timeout resolution failed")

    async def finish(self, timed_out=False):
        if self.finished:
            return
        self.finished = True
        if self.watch_task and self.watch_task is not asyncio.current_task():
            self.watch_task.cancel()

        scores = {p.id: evaluate_poker_hand(self.hands[p.id]) for p in self.players}
        best = max(scores.values())
        winners = [p for p in self.players if scores[p.id] == best]
        # Work out every payout first, then pay them one by one.
        if len(winners) == 1:
            payouts = {winners[0].id: self.pot}
            result = f"🏆 {winners[0].mention} wins the pot of **{self.pot:,}** Galaxy Coins!"
            color = SUCCESS_COLOR
        else:
            share, extra = divmod(self.pot, len(winners))
            payouts = {w.id: share + (extra if i == 0 else 0) for i, w in enumerate(winners)}
            result = (
                f"🤝 **Tie!** {', '.join(w.mention for w in winners)} split the pot of "
                f"**{self.pot:,}** coins (**{share:,}** each)."
            )
            color = WARN_COLOR

        paid = set()
        try:
            for uid, amount in payouts.items():
                change_coins(self.guild.id, uid, amount)
                paid.add(uid)
        except Exception:
            logger.exception("Poker payout failed")
            if not paid:
                # Nothing was paid yet, so safely return every stake.
                for p in self.players:
                    try:
                        change_coins(self.guild.id, p.id, self.amount)
                    except Exception:
                        logger.exception("Poker fallback refund failed for %s", p.id)
                result = "⚠️ A database error happened, so every stake was refunded."
                color = WARN_COLOR
            else:
                # Some winners were already paid, so just retry the unpaid ones.
                for uid, amount in payouts.items():
                    if uid not in paid:
                        try:
                            change_coins(self.guild.id, uid, amount)
                        except Exception:
                            logger.exception("Poker payout retry failed for %s", uid)
        finally:
            self.release()

        embed = build_galaxy_embed(
            result + ("\n*(Time ran out, so players who hadn't drawn kept their hands.)*" if timed_out else ""),
            title="GALAXY  /  POKER RESULT", color=color, footer="GALAXY  ·  CASINO",
        )
        for p in self.players:
            embed.add_field(
                name=p.display_name,
                value=f"{_hand_text(self.hands[p.id])}\n**{poker_hand_name(self.hands[p.id])}**",
                inline=False,
            )
        if self.message is not None:
            try:
                await self.message.edit(embed=embed, view=None)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                try:
                    await self.message.channel.send(embed=embed)
                except (discord.Forbidden, discord.HTTPException):
                    pass
        await send_mod_log(
            self.guild,
            f"🃏 **Poker duel finished**\nPlayers: " + ", ".join(f"{p} (`{p.id}`)" for p in self.players) +
            f"\nStake: {self.amount:,} each · Pot: {self.pot:,}"
            f"\nResult: " + ("tie between " if len(winners) > 1 else "winner: ") +
            ", ".join(f"{w} (`{w.id}`)" for w in winners),
        )


class PokerDrawView(discord.ui.View):
    """Private (ephemeral) view where one player marks cards to discard."""

    def __init__(self, game, user_id):
        super().__init__(timeout=POKER_TURN_TIMEOUT)
        self.game = game
        self.user_id = user_id
        self.discard = set()
        self._build()

    def _build(self):
        self.clear_items()
        for i, card in enumerate(self.game.hands[self.user_id]):
            marked = i in self.discard
            button = discord.ui.Button(
                label=_card_text(card),
                style=discord.ButtonStyle.danger if marked else discord.ButtonStyle.secondary,
                row=0,
            )
            button.callback = self._make_toggle(i)
            self.add_item(button)
        confirm = discord.ui.Button(
            label="Keep all cards" if not self.discard else f"Draw {len(self.discard)} new card(s)",
            style=discord.ButtonStyle.success, emoji="✅", row=1,
        )
        confirm.callback = self._confirm
        self.add_item(confirm)

    def build_embed(self, final=False):
        hand = self.game.hands[self.user_id]
        text = f"{_hand_text(hand)}\n**{poker_hand_name(hand)}**\n\n"
        if final:
            text += "You're locked in. Waiting for the other players..." if not self.game.finished else "Game over."
        else:
            text += "Tap cards to mark them for discard (they turn red), then press the green button."
        return build_galaxy_embed(
            text, title="GALAXY  /  YOUR HAND", color=GALAXY_ACCENT, footer="GALAXY  ·  ONLY YOU CAN SEE THIS",
        )

    def _make_toggle(self, index):
        async def toggle(interaction: discord.Interaction):
            if interaction.user.id != self.user_id:
                return await interaction.response.send_message("That's not your hand.", ephemeral=True)
            if self.game.finished or self.user_id in self.game.locked:
                return await interaction.response.edit_message(embed=self.build_embed(final=True), view=None)
            self.discard.symmetric_difference_update({index})
            self._build()
            await interaction.response.edit_message(embed=self.build_embed(), view=self)
        return toggle

    async def _confirm(self, interaction: discord.Interaction):
        if interaction.user.id != self.user_id:
            return await interaction.response.send_message("That's not your hand.", ephemeral=True)
        game = self.game
        if game.finished:
            return await interaction.response.edit_message(
                content="This game has already ended.", embed=None, view=None)
        ok = await game.lock_in(self.user_id, self.discard)
        await interaction.response.edit_message(embed=self.build_embed(final=True), view=None)
        self.stop()
        if not ok:
            return
        if len(game.locked) == len(game.players):
            await game.finish()
        else:
            await game.refresh()


class PokerTableView(discord.ui.View):
    def __init__(self, game):
        super().__init__(timeout=None)
        self.game = game

    @discord.ui.button(label="View Hand / Draw", emoji="🃏", style=discord.ButtonStyle.primary)
    async def view_hand(self, interaction: discord.Interaction, button: discord.ui.Button):
        game = self.game
        if interaction.user.id not in game.hands:
            return await interaction.response.send_message("You're not playing in this duel.", ephemeral=True)
        if game.finished:
            return await interaction.response.send_message("This duel has already ended.", ephemeral=True)
        draw_view = PokerDrawView(game, interaction.user.id)
        if interaction.user.id in game.locked:
            return await interaction.response.send_message(
                embed=draw_view.build_embed(final=True), ephemeral=True)
        await interaction.response.send_message(
            embed=draw_view.build_embed(), view=draw_view, ephemeral=True)


class PokerChallengeView(discord.ui.View):
    """Lobby: every invited player is pinged and chooses Accept or Decline."""

    def __init__(self, guild, host, invited, amount):
        super().__init__(timeout=60)
        self.guild = guild
        self.host = host
        self.invited = list(invited)
        self.amount = amount
        self.responses = {m.id: None for m in self.invited}  # None = waiting, True = accepted, False = declined
        self.message = None
        self.resolved = False

    def _release_all(self):
        poker_busy.discard((self.guild.id, self.host.id))
        for m in self.invited:
            poker_busy.discard((self.guild.id, m.id))

    def lobby_embed(self):
        lines = []
        for m in self.invited:
            state = self.responses[m.id]
            label = "⏳ waiting" if state is None else ("✅ accepted" if state else "❌ declined")
            lines.append(f"• {m.mention} — {label}")
        return build_galaxy_embed(
            f"{self.host.mention} invited you to a **Poker** duel!\n\n"
            f"**Ante:** {self.amount:,} each · **Pot:** {self.amount:,} × the number of players\n"
            "5-card draw: everyone gets 5 cards, swaps any of them once, and the best hand wins the pot.\n\n"
            + "\n".join(lines) +
            "\n\nInvited players, press **Accept** or **Decline** within 60 seconds. "
            f"{self.host.mention} can press **Start Now** once at least one person has accepted.",
            title="GALAXY  /  POKER DUEL", color=GALAXY_ACCENT, footer="GALAXY  ·  CASINO",
        )

    async def _swap(self, interaction, embed, view=None):
        """Edit the lobby message, using the interaction when we have one."""
        if interaction is not None:
            await interaction.response.edit_message(content=None, embed=embed, view=view)
        elif self.message is not None:
            try:
                await self.message.edit(content=None, embed=embed, view=view)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                pass

    async def _cancel(self, interaction, text, color=None):
        self.resolved = True
        self.stop()
        self._release_all()
        await self._swap(interaction, build_galaxy_embed(
            text, title="GALAXY  /  POKER DUEL", color=color or GALAXY_COLOR, footer="GALAXY  ·  CASINO"))

    async def _begin(self, interaction=None):
        """Take the antes from the host and everyone who accepted, then deal."""
        self.resolved = True
        self.stop()
        gid, amount = self.guild.id, self.amount
        accepted = [m for m in self.invited if self.responses[m.id]]
        charged = []
        try:
            ok, _ = spend_coins(gid, self.host.id, amount)
            if not ok:
                self._release_all()
                return await self._swap(interaction, build_galaxy_embed(
                    f"{self.host.mention} no longer has enough coins. Duel cancelled.",
                    title="GALAXY  /  POKER DUEL", color=ERROR_COLOR, footer="GALAXY  ·  CASINO"))
            charged.append(self.host)
            for m in accepted:
                ok, _ = spend_coins(gid, m.id, amount)
                if ok:
                    charged.append(m)
        except Exception:
            logger.exception("Poker escrow failed")
            for m in charged:
                try:
                    change_coins(gid, m.id, amount)
                except Exception:
                    logger.exception("Poker escrow refund failed for %s", m.id)
            self._release_all()
            return await self._swap(interaction, build_galaxy_embed(
                "Couldn't safely take the stakes, so the duel was cancelled.",
                title="GALAXY  /  POKER DUEL", color=ERROR_COLOR, footer="GALAXY  ·  CASINO"))

        if len(charged) < 2:
            for m in charged:
                change_coins(gid, m.id, amount)  # give the host their ante back
            self._release_all()
            return await self._swap(interaction, build_galaxy_embed(
                "Not enough players joined (or the others couldn't afford the ante), so the duel was cancelled.",
                title="GALAXY  /  POKER DUEL", color=GALAXY_COLOR, footer="GALAXY  ·  CASINO"))

        # Anyone invited who isn't playing (declined, no answer, too poor) is free again.
        playing = {m.id for m in charged}
        for m in [self.host] + self.invited:
            if m.id not in playing:
                poker_busy.discard((gid, m.id))

        game = PokerGame(self.guild, charged, amount)
        await self._swap(interaction, game.status_embed(), PokerTableView(game))
        game.message = interaction.message if interaction is not None else self.message
        game.watch_task = asyncio.create_task(game.watch())

    async def _after_response(self, interaction):
        if all(v is not None for v in self.responses.values()):
            if any(self.responses.values()):
                return await self._begin(interaction)
            return await self._cancel(interaction, "Everyone declined the poker duel.")
        await interaction.response.edit_message(embed=self.lobby_embed(), view=self)

    async def interaction_check(self, interaction: discord.Interaction):
        if interaction.user.id != self.host.id and interaction.user.id not in self.responses:
            await interaction.response.send_message("This poker duel isn't for you.", ephemeral=True)
            return False
        return True

    async def on_timeout(self):
        if self.resolved:
            return
        try:
            if any(self.responses.values()):
                await self._begin(None)  # start with whoever accepted
            else:
                await self._cancel(None, "Nobody accepted in time, so the poker duel expired.")
        except Exception:
            logger.exception("Poker lobby timeout failed")
            self._release_all()

    @discord.ui.button(label="Accept", emoji="✅", style=discord.ButtonStyle.success)
    async def accept(self, interaction: discord.Interaction, button: discord.ui.Button):
        uid = interaction.user.id
        if uid not in self.responses:
            return await interaction.response.send_message("Only invited players can accept.", ephemeral=True)
        if self.resolved:
            return await interaction.response.send_message("This duel is no longer active.", ephemeral=True)
        if self.responses[uid] is not None:
            return await interaction.response.send_message("You already answered.", ephemeral=True)
        self.responses[uid] = True
        await self._after_response(interaction)

    @discord.ui.button(label="Decline", emoji="✖️", style=discord.ButtonStyle.danger)
    async def decline(self, interaction: discord.Interaction, button: discord.ui.Button):
        uid = interaction.user.id
        if uid not in self.responses:
            return await interaction.response.send_message("Only invited players can decline.", ephemeral=True)
        if self.resolved:
            return await interaction.response.send_message("This duel is no longer active.", ephemeral=True)
        if self.responses[uid] is not None:
            return await interaction.response.send_message("You already answered.", ephemeral=True)
        self.responses[uid] = False
        await self._after_response(interaction)

    @discord.ui.button(label="Start Now", emoji="▶️", style=discord.ButtonStyle.primary)
    async def start_now(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.host.id:
            return await interaction.response.send_message("Only the host can start the duel.", ephemeral=True)
        if self.resolved:
            return await interaction.response.send_message("This duel is no longer active.", ephemeral=True)
        if not any(self.responses.values()):
            return await interaction.response.send_message("Nobody has accepted yet.", ephemeral=True)
        await self._begin(interaction)

    @discord.ui.button(label="Cancel Duel", emoji="🛑", style=discord.ButtonStyle.secondary)
    async def cancel_duel(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.host.id:
            return await interaction.response.send_message("Only the host can cancel the duel.", ephemeral=True)
        if self.resolved:
            return await interaction.response.send_message("This duel is no longer active.", ephemeral=True)
        await self._cancel(interaction, f"{self.host.mention} cancelled the poker duel.")


@bot.command(name="poker", aliases=["pokerduel", "1v1"])
@commands.guild_only()
async def poker_cmd(ctx, member: commands.Greedy[discord.Member], amount: str):
    """Invite one or more people to 5-card draw poker for coins. +poker @a [@b ...] <amount>"""
    # `member` is the parameter name on purpose: replying to someone with the command still targets them.
    invited, seen = [], {ctx.author.id}
    for m in member:
        if m.bot or m.id in seen:
            continue
        seen.add(m.id)
        invited.append(m)
    if not invited:
        return await ctx.send(
            f"Mention at least one real member to play against, e.g. `{PREFIX}poker @user 500` "
            f"or `{PREFIX}poker @user1 @user2 500`.")
    if len(invited) > MAX_POKER_PLAYERS - 1:
        return await ctx.send(
            f"A poker game can have at most **{MAX_POKER_PLAYERS} players** (you plus {MAX_POKER_PLAYERS - 1}).")
    try:
        stake = parse_coin_amount(amount, current_balance=get_coin_balance(ctx.guild.id, ctx.author.id))
    except ValueError:
        return await ctx.send(f"Enter a valid amount, e.g. `{PREFIX}poker @user 500`.")
    if stake < 1:
        return await ctx.send("The minimum ante is **1 Galaxy Coin**.")
    for person in [ctx.author] + invited:
        if (ctx.guild.id, person.id) in poker_busy:
            return await ctx.send(f"{person.display_name} is already in a poker duel.",
                                  allowed_mentions=discord.AllowedMentions.none())
    mine = get_coin_balance(ctx.guild.id, ctx.author.id)
    if mine < stake:
        return await ctx.send(f"You only have **{mine:,} Galaxy Coins**.")
    broke = [m for m in invited if get_coin_balance(ctx.guild.id, m.id) < stake]
    if broke:
        return await ctx.send(
            "These players can't match that ante: " + ", ".join(m.display_name for m in broke) + ".",
            allowed_mentions=discord.AllowedMentions.none())

    poker_busy.add((ctx.guild.id, ctx.author.id))
    for m in invited:
        poker_busy.add((ctx.guild.id, m.id))
    view = PokerChallengeView(ctx.guild, ctx.author, invited, stake)
    try:
        view.message = await ctx.send(
            content=" ".join(m.mention for m in invited),  # pings every invited player
            embed=view.lobby_embed(), view=view,
            allowed_mentions=discord.AllowedMentions(users=invited, roles=False, everyone=False),
        )
    except Exception:
        view._release_all()
        raise


@bot.command(name="endriddle", aliases=["skipriddle", "closeriddle"])
@commands.guild_only()
@require_staff_rank(5)
async def endriddle(ctx):
    """End the active riddle early and reveal the answer (Perm 5+)."""
    active = active_galaxy_questions.pop(ctx.guild.id, None)
    if not active:
        return await ctx.send("There’s no active riddle to end.")
    answer = active.get("answer", "???")
    channel_id = active.get("channel_id")
    await ctx.send(
        embed=build_galaxy_embed(
            f"Riddle closed by {ctx.author.mention}.\nThe answer was **{discord.utils.escape_markdown(str(answer))}**.",
            title="GALAXY  /  RIDDLE ENDED",
            color=WARN_COLOR,
            footer="GALAXY  ·  COMMUNITY GAME",
        )
    )
    if channel_id and channel_id != ctx.channel.id:
        channel = ctx.guild.get_channel(channel_id)
        if channel is not None:
            try:
                await send_panel(
                    channel,
                    f"⌛ Round closed by staff. The answer was **{answer}**.",
                    title="GALAXY  /  RIDDLE",
                )
            except (discord.Forbidden, discord.HTTPException):
                pass
    await send_mod_log(
        ctx.guild,
        f"⌛ **Riddle ended early**\nBy: {ctx.author} (`{ctx.author.id}`)\nAnswer: {answer}",
    )


# #############################################################################
#  +help : one page per topic / permission level, with arrow buttons
#  Each entry is "command and inputs | what it does | example" (no prefix).
#  A "=" in front means it is typed without the prefix.
# #############################################################################
HELP_SECTIONS = [
    (0, "General", """
help|Opens this guide.|help
botinfo|Bot status and uptime.|botinfo
membercount|Shows how many members there are.|membercount
userinfo [@user]|Details about a member.|userinfo @user
avatar [@user]|Shows a profile picture.|avatar @user
banner [@user]|Shows a profile banner.|banner @user
icon|Shows the server icon.|icon
boosters|Who is boosting the server.|boosters
snipe|Browse deleted and edited messages here.|snipe
editsnipe|Browse edited messages here.|editsnipe
afk [reason]|Marks you as away.|afk eating dinner
remind <time> <text>|Sets a reminder for you.|remind 30m check the event
poll [question and options]|Creates a poll.|poll "Best planet?" "Mars" "Saturn"
endpoll [message id]|Ends a poll early.|endpoll 123456789012345678
tts join|Reads your voice channel chat out loud.|tts join
tts leave|Stops reading and leaves voice.|tts leave
report @user <reason>|Reports someone to the Manager Team.|report @user spamming
=g.m [@user | user ID | name]|Shows today, week, month and total messages. They reset at 9 PM Eastern. `g.m top week` shows the leaderboard.|g.m 1390060633856409745
timestamp <when>|Makes a Discord timestamp.|timestamp 2h
color <hex>|Previews a color.|color #6f42c1
calc <math>|Quick calculator.|calc (12 + 8) * 3
"""),
    (0, "Galaxy Coins", """
balance [@user]|Shows a coin balance.|balance
profile [@user]|Wallet, bank, rank and timers.|profile
cooldowns|Your reward timers.|cooldowns
leaderboard|Richest members.|leaderboard
daily|Claims your daily coins.|daily
work|Earns coins every 30 minutes.|work
weekly|Claims a bigger weekly reward.|weekly
deposit <amount>|Moves coins into your bank.|deposit all
withdraw <amount>|Takes coins out of your bank.|withdraw 500
tradecoins @user <amount>|Gives your coins to someone.|tradecoins @user 100
rob @user|Tries to rob their wallet.|rob @user
riddle <answer>|Answers the active riddle.|riddle comet
"""),
    (0, "Casino", """
casino|Lists the games.|casino
coinflip <amount> [heads or tails]|Flips for coins.|coinflip 500 heads
slots <amount>|Spins the slots.|slots 200
dice <amount>|Rolls a die for coins.|dice 100
blackjack <amount>|Plays against the dealer.|blackjack 500
roulette <amount> <choice>|Bets on the wheel.|roulette 500 red
crash <amount>|Cash out before it crashes.|crash 250
mines <amount> [mines]|Avoid the mines.|mines 500 3
hilo <amount>|Guess higher or lower.|hilo 100
wheel <amount>|Spins a prize wheel.|wheel 100
rps <choice> [bet]|Rock paper scissors.|rps rock 100
poker @user <amount>|Five card draw for coins.|poker @user 500
"""),
    (0, "Fun", """
fun|Lists the member fun commands.|fun
joke|Tells a joke.|joke
fact|Shares a fact.|fact
wyr|Would you rather.|wyr
truth|A truth question.|truth
dare|A dare.|dare
fortunecookie|Opens a fortune cookie.|fortunecookie
compliment [@user]|Says something nice.|compliment @user
highfive @user|High-fives someone.|highfive @user
iq [@user]|A silly IQ score.|iq
aura [@user]|A silly aura score.|aura @user
guess|Guess a number from 1 to 50.|guess
scramble|Unscramble a space word.|scramble
8ball <question>|Ask the magic 8 ball.|8ball will I win?
choose <options>|Picks one for you.|choose pizza | tacos
ship @user [@user]|Compatibility check.|ship @a @b
rate <thing>|Rates anything.|rate pineapple pizza
hug @user|Hugs someone.|hug @user
pat @user|Pats someone.|pat @user
"""),
    (1, "Perm 1: Moderation", """
warn @user [reason]|Warns a member.|warn @user spamming
warnings @user|Lists their warnings.|warnings @user
unwarn <warning id>|Removes one warning.|unwarn 12
clearwarns @user|Removes all their warnings.|clearwarns @user
tempmute @user <time> [reason]|Times someone out.|tempmute @user 10m spam
unmute @user|Ends a timeout.|unmute @user
sanctions @user|Their moderation history.|sanctions @user
case <number>|Looks up one case.|case 123
modstats @user|Cases received and issued.|modstats @user
mutelist|Who is timed out now.|mutelist
note @user <text>|Saves a private staff note.|note @user keep an eye on this
notes @user|DMs you their notes.|notes @user
msglogs [@user] [count]|DMs you deleted and edited messages.|msglogs @user 10
antiraid [on, off or status]|Controls raid protection.|antiraid status
"""),
    (1, "Perm 1: Server", """
modhelp|Short list of extra mod tools.|modhelp
perms|Shows the staff ladder.|perms
lock [#channel]|Stops members chatting.|lock #chat
unlock [#channel]|Reopens a channel.|unlock #chat
slowmode <time>|Sets slowmode.|slowmode 10s
lockthread|Locks the current thread.|lockthread
archivethread|Archives the current thread.|archivethread
pin (reply)|Pins the replied message.|pin
unpin (reply)|Unpins the replied message.|unpin
nick @user [name]|Changes a nickname.|nick @user Star
resetnick @user|Clears a nickname.|resetnick @user
newmembers|The newest members.|newmembers
serverinfo|Server details.|serverinfo
roleinfo <role>|Role details.|roleinfo Helper
inrole <role>|Who has a role.|inrole Event Host
channelinfo [#channel]|Channel details.|channelinfo #chat
stafflist|The staff team by level.|stafflist
ping|Checks the bot's response time.|ping
loa [time and reason]|Starts a leave of absence.|loa 3d family trip
loaextend <time>|Adds time to your leave.|loaextend 2d
loaend [@user]|Ends a leave.|loaend
loalist|Who is on leave.|loalist
loahistory [@user]|Past leaves.|loahistory @user
"""),
    (2, "Perm 2", """
del sanction <id>|Deletes a sanction.|del sanction 12
reason <case> <new reason>|Edits a case reason.|reason 12 spam links
delnote <number>|Deletes a staff note.|delnote 4
vckick @user [reason]|Disconnects someone from voice.|vckick @user
vcmove @user <voice channel>|Moves someone in voice.|vcmove @user General
hide [#channel]|Hides a channel.|hide #chat
unhide [#channel]|Shows a hidden channel.|unhide #chat
"""),
    (3, "Perm 3", """
kick @user [reason]|Kicks a member.|kick @user rule breaking
clear <amount>|Deletes recent messages.|clear 20
purgebots [amount]|Deletes bot messages.|purgebots 50
purgelinks [amount]|Deletes messages with links.|purgelinks 50
purgefiles [amount]|Deletes messages with files.|purgefiles 50
purgecontains <text>|Deletes messages containing text.|purgecontains free nitro
vcmoveall <from> <to>|Moves everyone in a voice channel.|vcmoveall 123456789012345678 234567890123456789
dm @user <message>|DMs a member through the bot.|dm @user please check the rules
"""),
    (4, "Perm 4", """
ban @user [reason]|Bans a member.|ban @user scamming
unban <user id> [reason]|Lifts a ban.|unban 123456789012345678
tempbans|Active temporary bans.|tempbans
baninfo <user id>|Why someone is banned.|baninfo 123456789012345678
vcmute [@user] [time]|Server mutes in voice.|vcmute @user 10m
vcunmute [@user]|Removes a voice mute.|vcunmute @user
vcdeafen [@user] [time]|Server deafens in voice.|vcdeafen @user 5m
vcundeafen [@user]|Removes a voice deafen.|vcundeafen @user
bllist|Lists blacklisted users.|bllist
"""),
    (5, "Perm 5: Members and roles", """
softban @user [reason]|Bans then unbans to clear messages.|softban @user spam
tempban @user <time> [reason]|Bans for a set time.|tempban @user 7d raiding
addrole @user <role>|Gives a role.|addrole @user Event Host
delrole @user <role>|Removes a role.|delrole @user Event Host
temprole @user <time> <role>|Gives a role for a while.|temprole @user 1h Event Host
strike @user [reason]|Issues a staff strike.|strike @user inactive
strikes @user|Lists staff strikes.|strikes @user
removestrike <id> [reason]|Removes a staff strike.|removestrike 3 appealed
"""),
    (5, "Perm 5: Server and coins", """
announce [#channel] <text>|Posts an announcement panel.|announce #news Event tonight
say [#channel] <text>|Posts as the bot.|say #chat hello
staffguide|Refreshes the staff guidelines.|staffguide
addword <word>|Blocks a word.|addword scamword
removeword <word>|Unblocks an added word.|removeword scamword
addcoins @user <amount>|Adds coins.|addcoins @user 500
removecoins @user <amount>|Takes coins.|removecoins @user 500
setcoins @user <amount>|Sets a balance.|setcoins @user 1000
endriddle|Ends the active riddle.|endriddle
riddle [1 to 3]|Starts a riddle (Assistant Staff Manager+).|riddle 2
"""),
    (6, "Co-Owner and special roles", """
bl @user [reason]|Blacklists a user.|bl @user scammer
unbl <user id> [reason]|Removes from the blacklist.|unbl 123456789012345678
resetcoins @user|Resets someone's coins.|resetcoins @user
staffupdate [message id]|Applies a promotions post.|staffupdate 123456789012345678
lockdown|Locks public text channels.|lockdown
unlockdown|Undoes a lockdown.|unlockdown
code [reward] [stock]|Drops a coin code (Trial Director+).|code 500 3
=give @user <role>|Gives a role (Co-Owner, DRC, Senior DRC, Head Director).|give @user Event Host
=take @user <role>|Takes a role (same people as give).|take @user Event Host
"""),
    (6, "Update announcements", """
botupdate [text]|Posts a bot update (approved users only).|botupdate We added new games.
serverupdate [#channel] <text>|Posts a server update (approved users only).|serverupdate New roles are here.
"""),
]
HELP_PER_PAGE = 6


def build_help_pages(member, is_staff):
    """Return [(section title, embed)] for what this person should see."""
    pages = []
    for level, title, block in HELP_SECTIONS:
        if level and not is_staff:
            continue
        entries = []
        for line in block.strip().splitlines():
            first = line.find("|")
            usage = line[:first]
            # The description never contains "|", but an example may.
            description, example = line[first + 1:].split("|", 1)
            typed = usage.startswith("=")
            usage = usage.lstrip("=")
            if not typed and not is_staff:
                command = bot.get_command(usage.split()[0])
                if command is None or (isinstance(member, discord.Member) and not member_command_is_allowed(member, command)):
                    continue
            prefix = "" if typed else PREFIX
            entries.append((f"{prefix}{usage}", f"{description}\nExample: `{prefix}{example}`"))
        for start in range(0, len(entries), HELP_PER_PAGE):
            embed = discord.Embed(title=f"GALAXY  /  {title.upper()}", color=GALAXY_ACCENT)
            for name, value in entries[start:start + HELP_PER_PAGE]:
                embed.add_field(name=name, value=value, inline=False)
            pages.append((title, embed))
    for number, (_, embed) in enumerate(pages, 1):
        embed.set_footer(text=f"Page {number} of {len(pages)}  •  <> needed, [] optional")
    return pages


class HelpView(discord.ui.View):
    def __init__(self, owner_id, pages):
        super().__init__(timeout=180)
        self.owner_id, self.pages, self.index, self.message = owner_id, pages, 0, None
        starts = {}
        for number, (title, _) in enumerate(pages):
            starts.setdefault(title, number)
        self.jump = discord.ui.Select(
            placeholder="Jump to a section",
            options=[discord.SelectOption(label=t, value=str(n)) for t, n in starts.items()][:25],
            row=1,
        )
        self.jump.callback = self._jump
        self.add_item(self.jump)
        self.previous_page.emoji = arrow_emoji("galaxy_left")
        self.next_page.emoji = arrow_emoji("galaxy_right")
        self._refresh_buttons()

    async def interaction_check(self, interaction):
        if interaction.user.id == self.owner_id:
            return True
        await interaction.response.send_message(f"Use `{PREFIX}help` to open your own.", ephemeral=True)
        return False

    async def _show(self, interaction, index):
        self.index = max(0, min(index, len(self.pages) - 1))
        self._refresh_buttons()
        await interaction.response.edit_message(embed=self.pages[self.index][1], view=self)

    async def _jump(self, interaction):
        await self._show(interaction, int(self.jump.values[0]))

    def _refresh_buttons(self):
        """Grey out arrows at either end and show where you are."""
        last = len(self.pages) - 1
        self.previous_page.disabled = self.index == 0
        self.next_page.disabled = self.index == last
        self.counter.label = f"{self.index + 1} / {len(self.pages)}"

    @discord.ui.button(emoji="◀️", style=discord.ButtonStyle.primary, row=0)
    async def previous_page(self, interaction, button):
        await self._show(interaction, self.index - 1)

    @discord.ui.button(label="1 / 1", style=discord.ButtonStyle.secondary, disabled=True, row=0)
    async def counter(self, interaction, button):
        pass  # display only

    @discord.ui.button(emoji="▶️", style=discord.ButtonStyle.primary, row=0)
    async def next_page(self, interaction, button):
        await self._show(interaction, self.index + 1)

    async def on_timeout(self):
        if self.message:
            try:
                await self.message.edit(view=None)
            except discord.HTTPException:
                pass


@bot.command()
async def help(ctx):
    """Command guide with arrows. Members only see what they can use."""
    is_staff = ctx.guild is not None and isinstance(ctx.author, discord.Member) and effective_staff_rank(ctx.author) >= 1
    pages = build_help_pages(ctx.author, is_staff)
    view = HelpView(ctx.author.id, pages)
    view.message = await ctx.send(embed=pages[0][1], view=view)

@bot.event
async def on_command_error(ctx, error):
    """Handle command errors; permission denials remain completely silent."""
    original = getattr(error, "original", error)
    command_name = ctx.command.qualified_name if ctx.command else "that command"
    usage = f"`{PREFIX}{command_name}"
    if ctx.command and ctx.command.signature:
        usage += f" {ctx.command.signature}"
    usage += "`"

    if isinstance(error, commands.MissingRequiredArgument):
        missing = error.param.name.replace("_", " ")
        panel = discord.Embed(
            title="GALAXY  /  COMMAND HELP",
            description=(
                f"› {ctx.author.mention} I still need **{missing}** to run that.\n\n"
                f"**Try:** {usage}\n"
                f"If you’re not sure what goes there, use `{PREFIX}help`."
            ),
            color=GALAXY_COLOR,
        )
        panel.set_footer(text=f"GALAXY  •  COMMAND SUPPORT  •  {PREFIX}help")
        await ctx.send(embed=panel, allowed_mentions=discord.AllowedMentions.none())
        if ctx.guild:
            await send_mod_log(
                ctx.guild,
                f"⚠️ **Command missing an argument**\nCommand: `{command_name}`"
                f"\nMissing: `{error.param.name}`\nUser: {ctx.author} (`{ctx.author.id}`)"
                f"\nChannel: {ctx.channel.mention}"
            )

    elif isinstance(error, commands.BadArgument):
        panel = discord.Embed(
            title="GALAXY  /  CHECK YOUR COMMAND",
            description=(
                f"› {ctx.author.mention} I couldn’t match one of those details.\n\n"
                + (f"{error}\n\n" if str(error).startswith("Multiple members") else
                   "Make sure the member is mentioned or their ID is correct, and check that any numbers are valid.\n\n")
                + f"**Try:** {usage}\n"
                + f"Need the full command list? Use `{PREFIX}help`."
            ),
            color=GALAXY_COLOR,
        )
        panel.set_footer(text=f"GALAXY  •  COMMAND SUPPORT  •  {PREFIX}help")
        await ctx.send(embed=panel, allowed_mentions=discord.AllowedMentions.none())
        if ctx.guild:
            await send_mod_log(
                ctx.guild,
                f"⚠️ **Command argument couldn’t be read**\nCommand: `{command_name}`"
                f"\nUser: {ctx.author} (`{ctx.author.id}`)\nChannel: {ctx.channel.mention}"
            )

    elif isinstance(error, commands.CheckFailure):
        return

    elif isinstance(error, commands.CommandNotFound):
        return

    elif isinstance(error, commands.CommandOnCooldown):
        wait = max(1, round(error.retry_after))
        panel = discord.Embed(
            title="GALAXY  /  COOLDOWN",
            description=f"› {ctx.author.mention} Give it a second — you can use that command again in **{wait}s**.",
            color=GALAXY_COLOR,
        )
        panel.set_footer(text="GALAXY  •  PLEASE TRY AGAIN SHORTLY")
        await ctx.send(embed=panel, allowed_mentions=discord.AllowedMentions.none())

    elif isinstance(error, commands.NoPrivateMessage):
        return

    elif isinstance(original, discord.Forbidden):
        logger.warning("Discord permission failure for %s: %s", command_name, original)
        await ctx.send(
            "I can’t carry that out with the permissions I have right now. "
            "The server may need to give me the required permission and move my role "
            "above the member or role I’m trying to manage. If everything looks right, "
            "ask an admin to check my role settings."
        )
        if ctx.guild:
            await send_mod_log(
                ctx.guild,
                f"🚫 **Discord blocked a command**\nCommand: `{command_name}`"
                f"\nUser: {ctx.author} (`{ctx.author.id}`)"
                f"\nDetails: `{discord.utils.escape_markdown(str(original)[:500])}`"
            )

    elif isinstance(original, discord.HTTPException):
        logger.error(
            "Discord HTTP error while running %s: %s", command_name, original,
            exc_info=(type(original), original, original.__traceback__)
            if original.__traceback__ else None
        )
        await ctx.send(
            "Discord didn’t accept that action. Nothing else to try on your end for now — "
            "an admin can check the bot’s permissions and role position."
        )
        if ctx.guild:
            await send_mod_log(
                ctx.guild,
                f"⚠️ **Discord API error**\nCommand: `{command_name}`"
                f"\nUser: {ctx.author} (`{ctx.author.id}`)"
                f"\nDetails: `{discord.utils.escape_markdown(str(original)[:500])}`"
            )

    else:
        logger.error(
            "Unexpected command error in %s: %s", command_name, original,
            exc_info=(type(original), original, original.__traceback__)
            if original.__traceback__ else None
        )
        await ctx.send(
            "That didn’t work. I’ve logged the error so the staff team can check it — "
            "try again in a moment."
        )
        if ctx.guild:
            await send_mod_log(
                ctx.guild,
                f"❗ **Unexpected bot error**\nCommand: `{command_name}`"
                f"\nUser: {ctx.author} (`{ctx.author.id}`)"
                f"\nError: `{discord.utils.escape_markdown(str(original)[:700])}`"
            )


# #############################################################################
# PART 1: ADD-ONS (work, weekly, blackjack, 8ball, choose, afk, modstats)
# #############################################################################
MEMBER_ALLOWED_COMMANDS.update({
    "work", "weekly", "blackjack", "bj", "8ball", "eightball", "choose", "afk",
})

# ---------------------------------------------------------------------------
# Persistent cooldowns (survive restarts, unlike commands.cooldown)
# ---------------------------------------------------------------------------
db.execute("""CREATE TABLE IF NOT EXISTS cooldowns (
    guild_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    last_at REAL NOT NULL,
    PRIMARY KEY (guild_id, user_id, kind)
)""")
db.commit()


def cooldown_remaining(guild_id, user_id, kind, seconds):
    row = db.execute(
        "SELECT last_at FROM cooldowns WHERE guild_id=? AND user_id=? AND kind=?",
        (guild_id, user_id, kind),
    ).fetchone()
    if not row:
        return 0
    return max(0.0, seconds - (time.time() - float(row[0])))


def start_cooldown(guild_id, user_id, kind):
    db.execute(
        "INSERT INTO cooldowns(guild_id,user_id,kind,last_at) VALUES(?,?,?,?) "
        "ON CONFLICT(guild_id,user_id,kind) DO UPDATE SET last_at=excluded.last_at",
        (guild_id, user_id, kind, time.time()),
    )
    db.commit()


def fmt_remaining(seconds):
    seconds = int(seconds)
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    mins, secs = divmod(rem, 60)
    parts = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if mins:
        parts.append(f"{mins}m")
    if secs and not days and not hours:
        parts.append(f"{secs}s")
    return " ".join(parts) or "0s"


# ---------------------------------------------------------------------------
# +work / +weekly
# ---------------------------------------------------------------------------
WORK_COOLDOWN_SECONDS = 30 * 60
WORK_MIN, WORK_MAX = 150, 400
WEEKLY_COOLDOWN_SECONDS = 7 * 86400
WEEKLY_MIN, WEEKLY_MAX = 1500, 2500
WORK_JOBS = (
    "mined asteroids for a shady space corporation",
    "delivered cosmic pizza to a black hole",
    "repaired a satellite dish in zero gravity",
    "walked a very large alien dog",
    "stole a Galacticrot and sold it on the black market",
    "debugged the mothership's wifi",
    "cleaned the windows of a space station",
    "guarded the server vault all night",
)


@bot.command(name="work")
@commands.guild_only()
async def galaxy_work(ctx):
    """Earn some Galaxy Coins. Available every 30 minutes."""
    left = cooldown_remaining(ctx.guild.id, ctx.author.id, "work", WORK_COOLDOWN_SECONDS)
    if left > 0:
        return await ctx.send(f"You're worn out. You can work again in **{fmt_remaining(left)}**.")
    reward = random.randint(WORK_MIN, WORK_MAX)
    start_cooldown(ctx.guild.id, ctx.author.id, "work")
    change_coins(ctx.guild.id, ctx.author.id, reward)
    embed = build_galaxy_embed(
        f"{ctx.author.mention} {random.choice(WORK_JOBS)} and earned **+{reward:,}** Galaxy Coins.\n"
        f"Balance: **{get_coin_balance(ctx.guild.id, ctx.author.id):,}**",
        title="GALAXY  /  WORK", color=SUCCESS_COLOR, footer="GALAXY  ·  COINS",
    )
    coin_file = apply_galaxy_coin_icon(embed)
    if coin_file:
        await ctx.send(embed=embed, file=coin_file)
    else:
        await ctx.send(embed=embed)


@bot.command(name="weekly")
@commands.guild_only()
async def galaxy_weekly(ctx):
    """Claim a bigger reward once every 7 days."""
    left = cooldown_remaining(ctx.guild.id, ctx.author.id, "weekly", WEEKLY_COOLDOWN_SECONDS)
    if left > 0:
        return await ctx.send(f"Your weekly reward isn't ready yet. Come back in **{fmt_remaining(left)}**.")
    reward = random.randint(WEEKLY_MIN, WEEKLY_MAX)
    start_cooldown(ctx.guild.id, ctx.author.id, "weekly")
    change_coins(ctx.guild.id, ctx.author.id, reward)
    embed = build_galaxy_embed(
        f"🎁 {ctx.author.mention} claimed their weekly reward!\n\n"
        f"**+{reward:,}** Galaxy Coins\n"
        f"Balance: **{get_coin_balance(ctx.guild.id, ctx.author.id):,}**",
        title="GALAXY  /  WEEKLY", color=SUCCESS_COLOR, footer="GALAXY  ·  COINS",
    )
    coin_file = apply_galaxy_coin_icon(embed)
    if coin_file:
        await ctx.send(embed=embed, file=coin_file)
    else:
        await ctx.send(embed=embed)


# ---------------------------------------------------------------------------
# +blackjack
# Hit / Stand buttons. Win pays 2x, blackjack pays 2.5x, push returns the bet.
# ---------------------------------------------------------------------------
blackjack_busy = set()  # (guild_id, user_id)


def _bj_value(hand):
    total = sum(min(rank, 10) for rank, _ in hand)
    if any(rank == 1 for rank, _ in hand) and total + 10 <= 21:
        total += 10
    return total


def _bj_card(card):
    label = {1: "A", 11: "J", 12: "Q", 13: "K"}.get(card[0], str(card[0]))
    return f"`{label}{POKER_SUITS[card[1]]}`"


def _bj_hand_text(hand):
    return "  ".join(_bj_card(c) for c in hand)


class BlackjackView(discord.ui.View):
    def __init__(self, player, guild_id, bet):
        super().__init__(timeout=90)
        self.player = player
        self.guild_id = guild_id
        self.bet = bet
        self.deck = [(r, s) for r in range(1, 14) for s in range(4)]
        random.shuffle(self.deck)
        self.hand = [self.deck.pop(), self.deck.pop()]
        self.dealer = [self.deck.pop(), self.deck.pop()]
        self.done = False
        self.message = None

    @property
    def natural(self):
        return len(self.hand) == 2 and _bj_value(self.hand) == 21

    def build(self, reveal=False, result=None, color=None):
        if reveal:
            dealer_line = f"{_bj_hand_text(self.dealer)}  (**{_bj_value(self.dealer)}**)"
        else:
            dealer_line = f"{_bj_card(self.dealer[0])}  `❔`"
        text = (
            f"🃏 {self.player.mention} bet **{self.bet:,}** Galaxy Coins\n\n"
            f"**Your hand** (**{_bj_value(self.hand)}**)\n{_bj_hand_text(self.hand)}\n\n"
            f"**Dealer**\n{dealer_line}"
        )
        if result:
            text += f"\n\n{result}"
        return build_galaxy_embed(
            text, title="GALAXY  /  BLACKJACK", color=color or GALAXY_ACCENT, footer="GALAXY  ·  CASINO",
        )

    async def interaction_check(self, interaction: discord.Interaction):
        if interaction.user.id != self.player.id:
            await interaction.response.send_message("This isn't your hand.", ephemeral=True)
            return False
        return True

    async def _edit(self, interaction, embed, view):
        if interaction is not None:
            await interaction.response.edit_message(embed=embed, view=view)
        elif self.message is not None:
            try:
                await self.message.edit(embed=embed, view=view)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                pass

    async def settle(self, interaction=None):
        if self.done:
            return
        self.done = True
        self.stop()
        blackjack_busy.discard((self.guild_id, self.player.id))

        mine = _bj_value(self.hand)
        if mine <= 21:
            while _bj_value(self.dealer) < 17:
                self.dealer.append(self.deck.pop())
        theirs = _bj_value(self.dealer)
        dealer_natural = len(self.dealer) == 2 and theirs == 21

        if mine > 21:
            payout, text, color = 0, f"**Bust!** You lost **-{self.bet:,}**.", ERROR_COLOR
        elif self.natural and not dealer_natural:
            payout = self.bet * 5 // 2
            text, color = f"**Blackjack!** Paid **2.5x** (**+{payout - self.bet:,}**).", SUCCESS_COLOR
        elif theirs > 21 or mine > theirs:
            payout = self.bet * 2
            text, color = f"**You win!** Paid **2x** (**+{self.bet:,}**).", SUCCESS_COLOR
        elif mine == theirs:
            payout, text, color = self.bet, "**Push.** Your bet was returned.", WARN_COLOR
        else:
            payout, text, color = 0, f"**Dealer wins.** You lost **-{self.bet:,}**.", ERROR_COLOR

        if payout:
            try:
                change_coins(self.guild_id, self.player.id, payout)
            except Exception:
                logger.exception("Blackjack payout failed for %s", self.player.id)
                text += "\n⚠️ The payout hit a database error. Please tell staff."
        text += f"\nBalance: **{get_coin_balance(self.guild_id, self.player.id):,}**"
        await self._edit(interaction, self.build(reveal=True, result=text, color=color), None)

    async def on_timeout(self):
        # Treat an abandoned hand as a stand so coins are never stuck in limbo.
        await self.settle(None)

    @discord.ui.button(label="Hit", emoji="➕", style=discord.ButtonStyle.primary)
    async def hit(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.done:
            return await interaction.response.send_message("This hand is over.", ephemeral=True)
        self.hand.append(self.deck.pop())
        if _bj_value(self.hand) >= 21:
            return await self.settle(interaction)
        await interaction.response.edit_message(embed=self.build(), view=self)

    @discord.ui.button(label="Stand", emoji="✋", style=discord.ButtonStyle.secondary)
    async def stand(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.done:
            return await interaction.response.send_message("This hand is over.", ephemeral=True)
        await self.settle(interaction)


@bot.command(name="blackjack", aliases=["bj"])
@commands.guild_only()
@commands.cooldown(1, 3, commands.BucketType.user)
async def galaxy_blackjack(ctx, amount: str):
    """Play blackjack against the dealer. +bj 500 / +bj all"""
    key = (ctx.guild.id, ctx.author.id)
    if key in blackjack_busy:
        return await ctx.send("You already have a blackjack hand in progress.")
    try:
        bet = parse_coin_amount(amount, current_balance=get_coin_balance(ctx.guild.id, ctx.author.id))
    except ValueError:
        return await ctx.send(f"Enter a valid bet (example: `{PREFIX}bj 500`, `{PREFIX}bj all`).")
    if bet < 1:
        return await ctx.send("Minimum bet is **1 Galaxy Coin**.")
    if bet > MAX_SQLITE_INT // 3:
        return await ctx.send("That bet is too large for blackjack.")
    success, balance = spend_coins(ctx.guild.id, ctx.author.id, bet)
    if not success:
        return await ctx.send(f"You only have **{balance:,} Galaxy Coins**.")

    blackjack_busy.add(key)
    view = BlackjackView(ctx.author, ctx.guild.id, bet)
    try:
        view.message = await ctx.send(embed=view.build(), view=view)
    except Exception:
        # Couldn't even post the hand: give the stake back.
        blackjack_busy.discard(key)
        change_coins(ctx.guild.id, ctx.author.id, bet)
        raise
    if view.natural:
        await view.settle(None)


# ---------------------------------------------------------------------------
# +8ball and +choose
# ---------------------------------------------------------------------------
EIGHT_BALL_ANSWERS = (
    "It is certain.", "Without a doubt.", "Yes, definitely.", "Most likely.",
    "Signs point to yes.", "Ask again later.", "Cannot predict now.",
    "Better not tell you now.", "Don't count on it.", "My sources say no.",
    "Very doubtful.", "Outlook not so good.",
)


@bot.command(name="8ball", aliases=["eightball"])
@commands.cooldown(1, 3, commands.BucketType.user)
async def eight_ball(ctx, *, question: str = None):
    if not question or not question.strip():
        return await ctx.send(f"Ask me something. Example: `{PREFIX}8ball will I win the next riddle?`")
    await ctx.send(embed=build_galaxy_embed(
        f"🎱 **{discord.utils.escape_markdown(question[:200])}**\n\n{random.choice(EIGHT_BALL_ANSWERS)}",
        title="GALAXY  /  8BALL", color=GALAXY_ACCENT, footer="GALAXY  ·  FUN",
    ))


@bot.command(name="choose", aliases=["pick"])
@commands.cooldown(1, 3, commands.BucketType.user)
async def choose(ctx, *, options: str = None):
    """+choose pizza | tacos | sushi   (or comma separated)"""
    if not options:
        return await ctx.send(f"Give me options. Example: `{PREFIX}choose pizza | tacos | sushi`")
    sep = "|" if "|" in options else ","
    choices = [o.strip() for o in options.split(sep) if o.strip()]
    if len(choices) < 2:
        return await ctx.send("I need at least **two** options to choose between.")
    await ctx.send(embed=build_galaxy_embed(
        f"I choose **{discord.utils.escape_markdown(random.choice(choices)[:200])}**.",
        title="GALAXY  /  CHOOSE", color=GALAXY_ACCENT, footer="GALAXY  ·  FUN",
    ))


# ---------------------------------------------------------------------------
# +afk  (uses its own on_message listener, so your existing on_message is untouched)
# ---------------------------------------------------------------------------
AFK_TAG = "[afk]"
afk_users = {}  # (guild_id, user_id) -> dict(reason, since, original_nick, afk_nick)

db.execute("""CREATE TABLE IF NOT EXISTS afk_state (
    guild_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    reason TEXT,
    since REAL,
    original_nick TEXT,
    afk_nick TEXT,
    PRIMARY KEY (guild_id, user_id)
)""")
db.commit()
try:
    for _g, _u, _r, _s, _o, _a in db.execute(
        "SELECT guild_id, user_id, reason, since, original_nick, afk_nick FROM afk_state"
    ).fetchall():
        afk_users[(int(_g), int(_u))] = {"reason": _r or "AFK", "since": float(_s or time.time()),
                                         "original_nick": _o, "afk_nick": _a}
except Exception:
    logger.exception("Could not load AFK state")


def build_afk_nick(current_name):
    """'[afk] name', trimmed to Discord's 32-character nickname limit."""
    prefix = f"{AFK_TAG} "
    base = (current_name or "").strip()
    if base.lower().startswith(prefix.lower()):
        return base
    room = 32 - len(prefix)
    if len(base) > room:
        base = base[: room - 1].rstrip() + "…"
    return prefix + base


def _afk_save(guild_id, user_id, entry):
    try:
        db.execute(
            "INSERT OR REPLACE INTO afk_state(guild_id,user_id,reason,since,original_nick,afk_nick) VALUES(?,?,?,?,?,?)",
            (guild_id, user_id, entry["reason"], entry["since"], entry["original_nick"], entry["afk_nick"]),
        )
        db.commit()
    except Exception:
        logger.exception("AFK save failed")


def _afk_forget(guild_id, user_id):
    try:
        db.execute("DELETE FROM afk_state WHERE guild_id=? AND user_id=?", (guild_id, user_id))
        db.commit()
    except Exception:
        logger.exception("AFK delete failed")


@bot.command(name="afk")
@commands.guild_only()
async def afk_cmd(ctx, *, reason: str = "AFK"):
    reason = discord.utils.escape_mentions(reason.strip() or "AFK")[:150]
    key = (ctx.guild.id, ctx.author.id)
    entry = afk_users.get(key)
    note = ""
    if entry:  # already AFK: just update the reason, keep the saved original name
        entry["reason"] = reason
    else:
        entry = {"reason": reason, "since": time.time(), "original_nick": ctx.author.nick, "afk_nick": None}
        new_nick = build_afk_nick(ctx.author.display_name)
        try:
            await ctx.author.edit(nick=new_nick, reason="AFK")
            entry["afk_nick"] = new_nick
        except (discord.Forbidden, discord.HTTPException):
            why = nick_edit_blocker(ctx.guild, ctx.author)
            note = f"\n*(I couldn't change your nickname: {why or 'check my Manage Nicknames permission and role order'}.)*"
        afk_users[key] = entry
    _afk_save(ctx.guild.id, ctx.author.id, entry)
    await ctx.send(f"💤 {ctx.author.mention} is now AFK: {reason}{note}")


async def _afk_restore_nick(member, entry):
    """Put the member's name back after they return from AFK."""
    if not entry.get("afk_nick"):
        return
    current = member.nick
    new_nick, should_edit = None, False
    if current == entry["afk_nick"]:
        new_nick, should_edit = entry.get("original_nick"), True
    elif current and current.lower().startswith(f"{AFK_TAG} ".lower()):
        new_nick, should_edit = (current[len(AFK_TAG):].strip() or None), True
    if should_edit:
        try:
            await member.edit(nick=new_nick, reason="Returned from AFK")
        except (discord.Forbidden, discord.HTTPException):
            pass


async def _afk_listener(message):
    if message.guild is None or message.author.bot:
        return
    key = (message.guild.id, message.author.id)
    if key in afk_users and not message.content.lower().startswith(f"{PREFIX}afk"):
        entry = afk_users.pop(key)
        _afk_forget(*key)
        await _afk_restore_nick(message.author, entry)
        try:
            await send_panel(
                message.channel,
                f"👋 Welcome back {message.author.mention}. I removed your AFK "
                f"(gone for {fmt_remaining(time.time() - entry['since'])}).",
                title="GALAXY  /  AFK", delete_after=10,
            )
        except (discord.Forbidden, discord.HTTPException):
            pass
    notices, seen = [], set()
    for user in message.mentions:
        entry = afk_users.get((message.guild.id, user.id))
        if entry and user.id not in seen and user.id != message.author.id:
            seen.add(user.id)
            notices.append(f"**{discord.utils.escape_markdown(user.display_name)}** is AFK: {entry['reason']} "
                           f"(since {fmt_remaining(time.time() - entry['since'])} ago)")
    if notices:
        try:
            await send_panel(message.channel, "\n".join(notices[:5]), title="GALAXY  /  AFK", delete_after=15)
        except (discord.Forbidden, discord.HTTPException):
            pass


bot.add_listener(_afk_listener, "on_message")


# ---------------------------------------------------------------------------
# +modstats  (Perm 1+)
# ---------------------------------------------------------------------------
@bot.command(name="modstats")
@commands.guild_only()
@require_perm1()
async def modstats(ctx, user: FlexibleUser):
    """Sanctions a person has received and sanctions they have issued."""
    received = db.execute(
        "SELECT sanction_type, COUNT(*) FROM sanctions WHERE guild_id=? AND user_id=? "
        "GROUP BY sanction_type ORDER BY COUNT(*) DESC",
        (ctx.guild.id, user.id),
    ).fetchall()
    issued = db.execute(
        "SELECT sanction_type, COUNT(*) FROM sanctions WHERE guild_id=? AND moderator_id=? "
        "GROUP BY sanction_type ORDER BY COUNT(*) DESC",
        (ctx.guild.id, user.id),
    ).fetchall()
    last = db.execute(
        "SELECT sanction_type, created_at FROM sanctions WHERE guild_id=? AND user_id=? "
        "ORDER BY id DESC LIMIT 1",
        (ctx.guild.id, user.id),
    ).fetchone()
    cutoff = (datetime.now(timezone.utc) - timedelta(days=WORD_STRIKE_WINDOW_DAYS)).strftime("%Y-%m-%d %H:%M:%S")
    word_strikes = db.execute(
        "SELECT COUNT(*) FROM blacklisted_word_strikes WHERE guild_id=? AND user_id=? AND created_at >= ?",
        (ctx.guild.id, user.id, cutoff),
    ).fetchone()[0]

    def fmt(rows):
        return "\n".join(f"**{kind}:** `{count}`" for kind, count in rows) or "None"

    embed = discord.Embed(
        title="GALAXY  /  MOD STATS", color=GALAXY_ACCENT, timestamp=discord.utils.utcnow(),
        description=f"{getattr(user, 'mention', user)} · `{user.id}`",
    )
    embed.add_field(name="Sanctions received", value=fmt(received)[:1024], inline=True)
    embed.add_field(name="Sanctions issued", value=fmt(issued)[:1024], inline=True)
    embed.add_field(name=f"Word strikes ({WORD_STRIKE_WINDOW_DAYS}d)", value=f"`{int(word_strikes or 0)}`", inline=True)
    if last:
        embed.add_field(name="Latest record", value=f"**{last[0]}** · `{last[1]}`", inline=False)
    embed.set_footer(text="GALAXY  ·  STAFF TOOLS")
    await ctx.send(embed=embed)


# ---------------------------------------------------------------------------
# Optional: add this field to your existing +help command so people can find
# the new commands:
#
#   embed.add_field(
#       name="MORE FUN & COINS",
#       value=(
#           f"`{PREFIX}work` (30m)  `{PREFIX}weekly`  `{PREFIX}blackjack <amount|all>`\n"
#           f"`{PREFIX}8ball <question>`  `{PREFIX}choose a | b | c`  `{PREFIX}afk [reason]`\n"
#           f"`{PREFIX}modstats @user` (Perm 1+)"
#       ),
#       inline=False,
#   )
# ---------------------------------------------------------------------------


# #############################################################################
# PART 2: NEW +poll
# #############################################################################


@bot.command(name="poll")
@commands.cooldown(1, 10, commands.BucketType.user)
@commands.guild_only()
async def poll(ctx, *, question_and_options: str = None):
    """Create a Discord poll with up to 10 options and a timer."""
    usage = (
        f"**Usage**\n"
        f"`{PREFIX}poll \"question\" \"opt 1\" \"opt 2\" \"opt 3\" ...` (up to 10 options)\n"
        f"`{PREFIX}poll question? | opt 1 | opt 2 | opt 3`\n"
        f"`{PREFIX}poll 24h \"question\" \"opt 1\" \"opt 2\"` (timer: `1h` `4h` `8h` `24h` `3d` `7d`)\n"
        f"Add `--multi` to let people pick more than one option.\n"
        f"Only a question = Yes / No poll."
    )
    if not question_and_options or not question_and_options.strip():
        return await ctx.send(usage)

    raw = question_and_options.strip()

    # Phones often turn " into curly quotes; treat them as normal quotes.
    for fancy in ("\u201c", "\u201d", "\u201e", "\u201f", "\u00ab", "\u00bb"):
        raw = raw.replace(fancy, '"')

    # --multi flag (anywhere in the message)
    multiple = False
    if re.search(r"(?<!\S)--multi(?!\S)", raw, flags=re.I):
        multiple = True
        raw = re.sub(r"(?<!\S)--multi(?!\S)", " ", raw, flags=re.I).strip()

    # Discord native polls only allow these durations (hours).
    allowed_hours = (1, 4, 8, 24, 72, 168)
    duration_hours = 24
    dur_pattern = r"\d+(?:\.\d+)?\s*(?:h|hr|hrs|hour|hours|d|day|days|w|wk|wks|week|weeks)"
    duration_token = None
    m = re.match(rf"^({dur_pattern})\s+(.+)$", raw, flags=re.I | re.S)
    if m:
        duration_token, raw = m.group(1), m.group(2).strip()
    else:
        m = re.match(rf"^(.+?)\s+({dur_pattern})$", raw, flags=re.I | re.S)
        # only treat a trailing time as the timer if options follow a separator/quotes before it
        if m and ('"' in m.group(1) or "|" in m.group(1) or "\n" in m.group(1)):
            raw, duration_token = m.group(1).strip(), m.group(2)
    if duration_token:
        try:
            hours = max(1, round(parse_duration_seconds(duration_token) / 3600))
            duration_hours = min(allowed_hours, key=lambda h: abs(h - hours))
        except ValueError:
            duration_hours = 24

    # ---- split into question + options ----
    question, options = None, []
    quoted = re.findall(r'"([^"]+)"', raw)
    if "\n" in raw and not quoted:
        lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
        question, options = lines[0], lines[1:]
    elif "|" in raw:
        parts = [p.strip().strip('"') for p in raw.split("|") if p.strip().strip('"')]
        question, options = parts[0], parts[1:]
    elif quoted:
        before = raw[: raw.index('"')].strip()
        if before:                      # question typed without quotes
            question, options = before, quoted
        else:                           # first quoted item is the question
            question, options = quoted[0], quoted[1:]
    else:
        question = raw

    question = (question or "").strip()
    if not question:
        return await ctx.send("I need a question for the poll.\n\n" + usage)

    # clean + de-duplicate options while keeping their order
    cleaned, seen = [], set()
    for opt in options:
        opt = opt.strip().strip("'").strip()
        if opt and opt.casefold() not in seen:
            seen.add(opt.casefold())
            cleaned.append(opt)
    options = cleaned
    if not options:
        options = ["Yes", "No"]
    elif len(options) < 2:
        return await ctx.send("A poll needs **at least 2 options**.\n\n" + usage)

    # ---- Discord limits ----
    if len(question) > 300:
        return await ctx.send("Keep the question under **300** characters.")
    if len(options) > 10:
        return await ctx.send(f"Discord polls support at most **10** options (you gave {len(options)}).")
    too_long = next((o for o in options if len(o) > 55), None)
    if too_long:
        return await ctx.send(f"Each option must be **55 characters or fewer**.\nToo long: `{too_long[:60]}…`")

    # ---- native Discord poll ----
    if hasattr(discord, "Poll"):
        try:
            poll_obj = discord.Poll(
                question=question,
                duration=timedelta(hours=duration_hours),
                multiple=multiple,
            )
            for opt in options:
                poll_obj.add_answer(text=opt)
            try:
                await ctx.message.delete()
            except (discord.Forbidden, discord.NotFound, discord.HTTPException):
                pass
            sent_poll = await ctx.send(poll=poll_obj)
            if sent_poll is not None:
                poll_owners[sent_poll.id] = ctx.author.id
                if len(poll_owners) > 300:
                    poll_owners.pop(next(iter(poll_owners)), None)
            return
        except Exception:
            logger.exception("Native poll creation failed; falling back to reaction poll")

    # ---- fallback: reaction poll ----
    number_emojis = ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣", "9️⃣", "🔟"]
    ends_at = discord.utils.utcnow() + timedelta(hours=duration_hours)
    lines = [f"**{discord.utils.escape_markdown(question)}**", ""]
    for i, opt in enumerate(options):
        lines.append(f"{number_emojis[i]}  {discord.utils.escape_markdown(opt)}")
    lines.append("")
    lines.append(f"⏱ Ends {discord.utils.format_dt(ends_at, style='R')}")
    embed = discord.Embed(
        title="GALAXY  /  POLL",
        description="\n".join(lines),
        color=GALAXY_ACCENT,
        timestamp=discord.utils.utcnow(),
    )
    embed.set_footer(text=f"Poll by {ctx.author}  ·  react to vote  ·  {duration_hours}h")
    msg = await ctx.send(embed=embed)
    poll_owners[msg.id] = ctx.author.id
    for i in range(len(options)):
        try:
            await msg.add_reaction(number_emojis[i])
        except (discord.Forbidden, discord.HTTPException):
            break


# #############################################################################
# PART 3: CASINO PACK (roulette, crash, mines, hilo, wheel, casino)
# #############################################################################
from decimal import Decimal

MEMBER_ALLOWED_COMMANDS.update({
    "roulette", "rl", "crash", "mines", "hilo", "wheel", "casino",
})

casino_busy = set()  # (guild_id, user_id) with an interactive game running


def _payout(bet, mult):
    """Exact bet * multiplier, clamped to the database limit."""
    return clamp_coins(int(Decimal(int(bet)) * Decimal(str(mult))))


async def _take_bet(ctx, amount):
    """Parse the bet and take it from the wallet. Returns the bet, or None if an error was sent."""
    try:
        bet = parse_coin_amount(amount, current_balance=get_coin_balance(ctx.guild.id, ctx.author.id))
    except ValueError:
        await ctx.send(f"Enter a valid bet (example: `{PREFIX}{ctx.command.name} 500`, `2k`, or `all`).")
        return None
    if bet < 1:
        await ctx.send("Minimum bet is **1 Galaxy Coin**.")
        return None
    if bet > MAX_SQLITE_INT // 100:
        await ctx.send("That bet is too large for this game.")
        return None
    ok, balance = spend_coins(ctx.guild.id, ctx.author.id, bet)
    if not ok:
        await ctx.send(f"You only have **{balance:,} Galaxy Coins**.")
        return None
    return bet


def _game_embed(text, title, color=None):
    return build_galaxy_embed(text, title=f"GALAXY  /  {title}", color=color or GALAXY_ACCENT, footer="GALAXY  ·  CASINO")


# ---------------------------------------------------------------------------
# +roulette <amount> <bet>
# ---------------------------------------------------------------------------
ROULETTE_RED = {1, 3, 5, 7, 9, 12, 14, 16, 18, 19, 21, 23, 25, 27, 30, 32, 34, 36}


def _roulette_parse(choice):
    """Return (label, multiplier, test_function) or None for an unknown bet."""
    c = (choice or "").strip().lower().replace(" ", "")
    if c in ("red", "r"):
        return "Red", 2, lambda n: n in ROULETTE_RED
    if c in ("black", "b"):
        return "Black", 2, lambda n: n != 0 and n not in ROULETTE_RED
    if c in ("odd",):
        return "Odd", 2, lambda n: n != 0 and n % 2 == 1
    if c in ("even",):
        return "Even", 2, lambda n: n != 0 and n % 2 == 0
    if c in ("low", "1-18"):
        return "Low (1-18)", 2, lambda n: 1 <= n <= 18
    if c in ("high", "19-36"):
        return "High (19-36)", 2, lambda n: 19 <= n <= 36
    if c in ("1st", "first", "dozen1", "1-12"):
        return "1st dozen (1-12)", 3, lambda n: 1 <= n <= 12
    if c in ("2nd", "second", "dozen2", "13-24"):
        return "2nd dozen (13-24)", 3, lambda n: 13 <= n <= 24
    if c in ("3rd", "third", "dozen3", "25-36"):
        return "3rd dozen (25-36)", 3, lambda n: 25 <= n <= 36
    if c in ("green", "zero"):
        return "Green 0", 36, lambda n: n == 0
    if c.isdigit() and 0 <= int(c) <= 36:
        number = int(c)
        return f"Number {number}", 36, lambda n, number=number: n == number
    return None


@bot.command(name="roulette", aliases=["rl"])
@commands.guild_only()
@commands.cooldown(1, 4, commands.BucketType.user)
async def galaxy_roulette(ctx, amount: str, *, choice: str = None):
    """+roulette 500 red · +roulette 100 17 · +roulette all odd"""
    parsed = _roulette_parse(choice) if choice else None
    if parsed is None:
        return await ctx.send(embed=_game_embed(
            f"**Usage:** `{PREFIX}roulette <amount|all> <bet>`\n\n"
            "**2x:** `red` `black` `odd` `even` `low` (1-18) `high` (19-36)\n"
            "**3x:** `1st` `2nd` `3rd` (dozens)\n"
            "**36x:** a number `0`-`36` or `green`\n\n"
            f"Example: `{PREFIX}roulette 500 red`", "ROULETTE", GALAXY_COLOR))
    label, mult, test = parsed
    bet = await _take_bet(ctx, amount)
    if bet is None:
        return

    spin = random.randint(0, 36)
    color = "green" if spin == 0 else ("red" if spin in ROULETTE_RED else "black")
    icon = {"green": "🟢", "red": "🔴", "black": "⚫"}[color]
    head = f"🎡 {ctx.author.mention} bet **{bet:,}** on **{label}**"
    msg = await ctx.send(embed=_game_embed(f"{head}\n\nThe wheel is spinning... 🌀", "ROULETTE"))
    await asyncio.sleep(1.6)

    won = test(spin)
    if won:
        payout = _payout(bet, mult)
        change_coins(ctx.guild.id, ctx.author.id, payout)
        text = f"{head}\n\nThe ball landed on {icon} **{spin} {color}**\n\n**You win!** (**{mult}x**) **+{payout - bet:,}** Galaxy Coins"
        embed_color = SUCCESS_COLOR
    else:
        text = f"{head}\n\nThe ball landed on {icon} **{spin} {color}**\n\n**You lost** **-{bet:,}** Galaxy Coins"
        embed_color = ERROR_COLOR
    text += f"\nBalance: **{get_coin_balance(ctx.guild.id, ctx.author.id):,}**"
    embed = _game_embed(text, "ROULETTE", embed_color)
    try:
        await msg.edit(embed=embed)
    except (discord.NotFound, discord.HTTPException):
        await ctx.send(embed=embed)


# ---------------------------------------------------------------------------
# +crash <amount>
# The multiplier climbs until it crashes. Press Cash Out before it does.
# ---------------------------------------------------------------------------
class CrashView(discord.ui.View):
    def __init__(self, player, guild_id, bet):
        super().__init__(timeout=180)
        self.player = player
        self.guild_id = guild_id
        self.bet = bet
        # ~3% house edge: P(crash point >= x) = 0.97 / x, capped at 50x so rounds stay short.
        self.crash_at = min(50.0, max(1.0, 0.97 / (1.0 - random.random())))
        self.mult = 1.0
        self.done = False
        self.message = None

    def build(self, result=None, color=None):
        text = (
            f"🚀 {self.player.mention} bet **{self.bet:,}**\n\n"
            f"# {self.mult:.2f}x\n"
            f"Cash out now for **{_payout(self.bet, self.mult):,}** Galaxy Coins"
        )
        if result:
            text += f"\n\n{result}"
        return _game_embed(text, "CRASH", color)

    def _finish(self):
        self.done = True
        self.stop()
        casino_busy.discard((self.guild_id, self.player.id))

    async def run(self):
        tick = 0
        while not self.done:
            await asyncio.sleep(1.2)
            if self.done:
                return
            tick += 1
            nxt = round(1.14 ** tick, 2)
            if nxt >= self.crash_at:
                self._finish()
                embed = _game_embed(
                    f"🚀 {self.player.mention} bet **{self.bet:,}**\n\n"
                    f"# 💥 {self.crash_at:.2f}x\n"
                    f"**Crashed!** You lost **-{self.bet:,}** Galaxy Coins.\n"
                    f"Balance: **{get_coin_balance(self.guild_id, self.player.id):,}**",
                    "CRASH", ERROR_COLOR)
                try:
                    await self.message.edit(embed=embed, view=None)
                except (discord.NotFound, discord.HTTPException):
                    pass
                return
            self.mult = nxt
            try:
                await self.message.edit(embed=self.build())
            except (discord.NotFound, discord.HTTPException):
                pass

    async def interaction_check(self, interaction: discord.Interaction):
        if interaction.user.id != self.player.id:
            await interaction.response.send_message("This isn't your game.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Cash Out", emoji="💰", style=discord.ButtonStyle.success)
    async def cash_out(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.done:
            return await interaction.response.send_message("Too late, it already crashed.", ephemeral=True)
        self._finish()
        payout = _payout(self.bet, self.mult)
        change_coins(self.guild_id, self.player.id, payout)
        net = payout - self.bet
        sign = f"**+{net:,}**" if net >= 0 else f"**{net:,}**"
        await interaction.response.edit_message(
            embed=self.build(
                f"**Cashed out at {self.mult:.2f}x!** {sign} Galaxy Coins\n"
                f"(It would have crashed at {self.crash_at:.2f}x.)\n"
                f"Balance: **{get_coin_balance(self.guild_id, self.player.id):,}**",
                SUCCESS_COLOR),
            view=None)


@bot.command(name="crash")
@commands.guild_only()
@commands.cooldown(1, 4, commands.BucketType.user)
async def galaxy_crash(ctx, amount: str):
    """The multiplier climbs. Cash out before it crashes."""
    key = (ctx.guild.id, ctx.author.id)
    if key in casino_busy:
        return await ctx.send("You already have a casino game in progress.")
    bet = await _take_bet(ctx, amount)
    if bet is None:
        return
    casino_busy.add(key)
    view = CrashView(ctx.author, ctx.guild.id, bet)
    try:
        view.message = await ctx.send(embed=view.build(), view=view)
    except Exception:
        casino_busy.discard(key)
        change_coins(ctx.guild.id, ctx.author.id, bet)
        raise
    asyncio.create_task(view.run())


# ---------------------------------------------------------------------------
# +mines <amount> [mines]
# 4x4 grid. Find gems, avoid mines, cash out any time.
# ---------------------------------------------------------------------------
class MinesView(discord.ui.View):
    TILES = 16

    def __init__(self, player, guild_id, bet, mines):
        super().__init__(timeout=120)
        self.player = player
        self.guild_id = guild_id
        self.bet = bet
        self.mines = mines
        self.mine_set = set(random.sample(range(self.TILES), mines))
        self.revealed = set()
        self.done = False
        self.message = None
        self._build()

    def multiplier(self, picks):
        mult = 0.97
        for i in range(picks):
            mult *= (self.TILES - i) / (self.TILES - self.mines - i)
        return mult

    def _build(self, reveal_all=False, lost_index=None):
        self.clear_items()
        for i in range(self.TILES):
            if reveal_all:
                if i in self.mine_set:
                    button = discord.ui.Button(
                        emoji="💣", disabled=True, row=i // 4,
                        style=discord.ButtonStyle.danger if i == lost_index else discord.ButtonStyle.secondary)
                else:
                    button = discord.ui.Button(
                        emoji="💎", disabled=True, row=i // 4,
                        style=discord.ButtonStyle.success if i in self.revealed else discord.ButtonStyle.secondary)
            elif i in self.revealed:
                button = discord.ui.Button(emoji="💎", disabled=True, row=i // 4, style=discord.ButtonStyle.success)
            else:
                button = discord.ui.Button(emoji="❔", row=i // 4, style=discord.ButtonStyle.secondary)
                button.callback = self._make_pick(i)
            self.add_item(button)
        cash = discord.ui.Button(
            label=f"Cash Out ({_payout(self.bet, self.multiplier(len(self.revealed))):,})" if self.revealed else "Cash Out",
            emoji="💰", style=discord.ButtonStyle.primary, row=4,
            disabled=reveal_all or not self.revealed)
        cash.callback = self._cash_out
        self.add_item(cash)

    def build(self, result=None, color=None):
        picks = len(self.revealed)
        text = (
            f"💣 {self.player.mention} bet **{self.bet:,}** · **{self.mines}** mines\n\n"
            f"Gems found: **{picks}** · Multiplier: **{self.multiplier(picks):.2f}x**"
        )
        if not self.done and picks < self.TILES - self.mines:
            text += f"\nNext gem: **{self.multiplier(picks + 1):.2f}x**"
        if result:
            text += f"\n\n{result}"
        return _game_embed(text, "MINES", color)

    def _end(self):
        self.done = True
        self.stop()
        casino_busy.discard((self.guild_id, self.player.id))

    async def _edit(self, interaction, embed):
        if interaction is not None:
            await interaction.response.edit_message(embed=embed, view=self)
        elif self.message is not None:
            try:
                await self.message.edit(embed=embed, view=self)
            except (discord.NotFound, discord.HTTPException):
                pass

    async def _win(self, interaction):
        self._end()
        picks = len(self.revealed)
        payout = _payout(self.bet, self.multiplier(picks))
        change_coins(self.guild_id, self.player.id, payout)
        self._build(reveal_all=True)
        await self._edit(interaction, self.build(
            f"**Cashed out!** **+{payout - self.bet:,}** Galaxy Coins\n"
            f"Balance: **{get_coin_balance(self.guild_id, self.player.id):,}**", SUCCESS_COLOR))

    async def _lose(self, interaction, index):
        self._end()
        self._build(reveal_all=True, lost_index=index)
        await self._edit(interaction, self.build(
            f"💥 **Boom!** You hit a mine and lost **-{self.bet:,}** Galaxy Coins.\n"
            f"Balance: **{get_coin_balance(self.guild_id, self.player.id):,}**", ERROR_COLOR))

    async def interaction_check(self, interaction: discord.Interaction):
        if interaction.user.id != self.player.id:
            await interaction.response.send_message("This isn't your game.", ephemeral=True)
            return False
        return True

    def _make_pick(self, index):
        async def pick(interaction: discord.Interaction):
            if self.done:
                return await interaction.response.send_message("This game is over.", ephemeral=True)
            if index in self.mine_set:
                return await self._lose(interaction, index)
            self.revealed.add(index)
            if len(self.revealed) >= self.TILES - self.mines:
                return await self._win(interaction)  # cleared the whole board
            self._build()
            await interaction.response.edit_message(embed=self.build(), view=self)
        return pick

    async def _cash_out(self, interaction: discord.Interaction):
        if self.done:
            return await interaction.response.send_message("This game is over.", ephemeral=True)
        if not self.revealed:
            return await interaction.response.send_message("Find at least one gem first.", ephemeral=True)
        await self._win(interaction)

    async def on_timeout(self):
        if self.done:
            return
        if self.revealed:
            await self._win(None)  # auto cash out
        else:
            self._end()
            change_coins(self.guild_id, self.player.id, self.bet)  # nothing played: refund
            self._build(reveal_all=True)
            await self._edit(None, self.build("⌛ Timed out before the first pick. Your bet was refunded.", WARN_COLOR))


@bot.command(name="mines")
@commands.guild_only()
@commands.cooldown(1, 4, commands.BucketType.user)
async def galaxy_mines(ctx, amount: str, mines: int = 3):
    """4x4 minefield. +mines 500 [1-10 mines]"""
    if not 1 <= mines <= 10:
        return await ctx.send("Pick between **1 and 10** mines. More mines = bigger multipliers.")
    key = (ctx.guild.id, ctx.author.id)
    if key in casino_busy:
        return await ctx.send("You already have a casino game in progress.")
    bet = await _take_bet(ctx, amount)
    if bet is None:
        return
    casino_busy.add(key)
    view = MinesView(ctx.author, ctx.guild.id, bet, mines)
    try:
        view.message = await ctx.send(embed=view.build(), view=view)
    except Exception:
        casino_busy.discard(key)
        change_coins(ctx.guild.id, ctx.author.id, bet)
        raise


# ---------------------------------------------------------------------------
# +hilo <amount>
# Guess if the next card is higher or lower. Build a streak, cash out any time.
# Ties lose. Ace is high.
# ---------------------------------------------------------------------------
class HiLoView(discord.ui.View):
    def __init__(self, player, guild_id, bet):
        super().__init__(timeout=120)
        self.player = player
        self.guild_id = guild_id
        self.bet = bet
        self.card = (random.randint(2, 14), random.randrange(4))
        self.mult = 1.0
        self.streak = 0
        self.done = False
        self.message = None
        self._sync()

    def _probs(self):
        rank = self.card[0]
        return (14 - rank) / 13, (rank - 2) / 13   # higher, lower

    def _sync(self):
        p_high, p_low = self._probs()
        for child in self.children:
            if child.custom_id == "hilo_higher":
                child.disabled = self.done or p_high == 0
            elif child.custom_id == "hilo_lower":
                child.disabled = self.done or p_low == 0
            elif child.custom_id == "hilo_cash":
                child.disabled = self.done or self.streak == 0

    def build(self, result=None, color=None):
        p_high, p_low = self._probs()
        text = (
            f"🃏 {self.player.mention} bet **{self.bet:,}**\n\n"
            f"Current card: {_card_text(self.card)}\n"
            f"Streak: **{self.streak}** · Multiplier: **{self.mult:.2f}x** "
            f"(**{_payout(self.bet, self.mult):,}**)"
        )
        if not self.done:
            text += f"\n\nHigher: **{p_high * 100:.0f}%** · Lower: **{p_low * 100:.0f}%** (ties lose)"
        if result:
            text += f"\n\n{result}"
        return _game_embed(text, "HI-LO", color)

    def _end(self):
        self.done = True
        self.stop()
        casino_busy.discard((self.guild_id, self.player.id))

    async def _cash(self, interaction):
        self._end()
        payout = _payout(self.bet, self.mult)
        change_coins(self.guild_id, self.player.id, payout)
        self._sync()
        embed = self.build(
            f"**Cashed out!** **+{payout - self.bet:,}** Galaxy Coins\n"
            f"Balance: **{get_coin_balance(self.guild_id, self.player.id):,}**", SUCCESS_COLOR)
        if interaction is not None:
            await interaction.response.edit_message(embed=embed, view=None)
        elif self.message is not None:
            try:
                await self.message.edit(embed=embed, view=None)
            except (discord.NotFound, discord.HTTPException):
                pass

    async def _guess(self, interaction, higher):
        if self.done:
            return await interaction.response.send_message("This game is over.", ephemeral=True)
        p_high, p_low = self._probs()
        chance = p_high if higher else p_low
        old = self.card
        self.card = (random.randint(2, 14), random.randrange(4))
        won = self.card[0] > old[0] if higher else self.card[0] < old[0]
        if not won:
            self._end()
            self._sync()
            return await interaction.response.edit_message(embed=self.build(
                f"❌ The next card was {_card_text(self.card)}. You lost **-{self.bet:,}** Galaxy Coins.\n"
                f"Balance: **{get_coin_balance(self.guild_id, self.player.id):,}**", ERROR_COLOR), view=None)
        self.streak += 1
        self.mult *= 0.97 / chance
        if self.mult >= 200:
            return await self._cash(interaction)  # safety cap
        self._sync()
        await interaction.response.edit_message(embed=self.build("✅ Correct! Keep going or cash out."), view=self)

    async def interaction_check(self, interaction: discord.Interaction):
        if interaction.user.id != self.player.id:
            await interaction.response.send_message("This isn't your game.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Higher", emoji="⬆️", style=discord.ButtonStyle.primary, custom_id="hilo_higher")
    async def higher(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._guess(interaction, True)

    @discord.ui.button(label="Lower", emoji="⬇️", style=discord.ButtonStyle.primary, custom_id="hilo_lower")
    async def lower(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._guess(interaction, False)

    @discord.ui.button(label="Cash Out", emoji="💰", style=discord.ButtonStyle.success, custom_id="hilo_cash")
    async def cash(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.done:
            return await interaction.response.send_message("This game is over.", ephemeral=True)
        await self._cash(interaction)

    async def on_timeout(self):
        if self.done:
            return
        if self.streak:
            await self._cash(None)
        else:
            self._end()
            change_coins(self.guild_id, self.player.id, self.bet)  # nothing played: refund
            if self.message is not None:
                try:
                    await self.message.edit(embed=self.build("⌛ Timed out. Your bet was refunded.", WARN_COLOR), view=None)
                except (discord.NotFound, discord.HTTPException):
                    pass


@bot.command(name="hilo", aliases=["highlow"])
@commands.guild_only()
@commands.cooldown(1, 4, commands.BucketType.user)
async def galaxy_hilo(ctx, amount: str):
    """Higher or lower card streak game."""
    key = (ctx.guild.id, ctx.author.id)
    if key in casino_busy:
        return await ctx.send("You already have a casino game in progress.")
    bet = await _take_bet(ctx, amount)
    if bet is None:
        return
    casino_busy.add(key)
    view = HiLoView(ctx.author, ctx.guild.id, bet)
    try:
        view.message = await ctx.send(embed=view.build(), view=view)
    except Exception:
        casino_busy.discard(key)
        change_coins(ctx.guild.id, ctx.author.id, bet)
        raise


# ---------------------------------------------------------------------------
# +wheel <amount>
# Spin the wheel of fortune. About 97% return over time.
# ---------------------------------------------------------------------------
WHEEL_SEGMENTS = (
    # (multiplier, weight, emoji)
    (0.0, 32, "💀"), (0.5, 22, "🟠"), (1.0, 18, "🟡"), (1.5, 12, "🟢"),
    (2.0, 9, "🔵"), (3.0, 4, "🟣"), (5.0, 2, "⭐"), (10.0, 1, "💎"),
)


@bot.command(name="wheel", aliases=["fortune", "spin"])
@commands.guild_only()
@commands.cooldown(1, 4, commands.BucketType.user)
async def galaxy_wheel(ctx, amount: str):
    """Spin the wheel: 0x up to 10x."""
    bet = await _take_bet(ctx, amount)
    if bet is None:
        return
    mult, _, icon = random.choices(
        WHEEL_SEGMENTS, weights=[w for _, w, _ in WHEEL_SEGMENTS], k=1)[0]
    ring = "  ".join(e for _, _, e in WHEEL_SEGMENTS)
    head = f"🎡 {ctx.author.mention} spun the wheel for **{bet:,}**\n\n{ring}"
    msg = await ctx.send(embed=_game_embed(f"{head}\n\nSpinning... 🌀", "WHEEL"))
    await asyncio.sleep(1.5)

    payout = _payout(bet, mult)
    if payout:
        change_coins(ctx.guild.id, ctx.author.id, payout)
    net = payout - bet
    if mult == 0:
        text, color = f"{head}\n\nLanded on {icon} **0x**\n**Bust!** You lost **-{bet:,}** Galaxy Coins.", ERROR_COLOR
    elif net > 0:
        text, color = f"{head}\n\nLanded on {icon} **{mult:g}x**\n**You win** **+{net:,}** Galaxy Coins!", SUCCESS_COLOR
    elif net == 0:
        text, color = f"{head}\n\nLanded on {icon} **{mult:g}x**\n**Break even.** Your bet was returned.", WARN_COLOR
    else:
        text, color = f"{head}\n\nLanded on {icon} **{mult:g}x**\nYou got back part of your bet (**{net:,}**).", WARN_COLOR
    text += f"\nBalance: **{get_coin_balance(ctx.guild.id, ctx.author.id):,}**"
    embed = _game_embed(text, "WHEEL", color)
    try:
        await msg.edit(embed=embed)
    except (discord.NotFound, discord.HTTPException):
        await ctx.send(embed=embed)


# ---------------------------------------------------------------------------
# +casino  (game list)
# ---------------------------------------------------------------------------
@bot.command(name="casino")
async def casino_menu(ctx):
    await ctx.send(embed=_game_embed(
        f"`{PREFIX}cf <amount> [heads/tails]`  Coin flip, 2x\n"
        f"`{PREFIX}slots <amount>`  Slots, up to 12x\n"
        f"`{PREFIX}dice <amount>`  Dice, up to 3x\n"
        f"`{PREFIX}blackjack <amount>`  Beat the dealer, Hit / Stand\n"
        f"`{PREFIX}roulette <amount> <bet>`  red/black/odd/even/dozens 2x-3x, numbers 36x\n"
        f"`{PREFIX}crash <amount>`  Cash out before the multiplier crashes\n"
        f"`{PREFIX}mines <amount> [mines]`  4x4 minefield, cash out any time\n"
        f"`{PREFIX}hilo <amount>`  Higher or lower card streak\n"
        f"`{PREFIX}wheel <amount>`  Wheel of fortune, up to 10x\n"
        f"`{PREFIX}poker @user <amount>`  5-card draw vs other players\n\n"
        f"You can bet everything with `all`, or use `2k` / `1.5m`. Games with buttons only respond to the player who started them.",
        "CASINO", GALAXY_COLOR))


# #############################################################################
# PART 4: +endpoll and auto-deleting command messages
# #############################################################################
MEMBER_ALLOWED_COMMANDS.update({"endpoll", "closepoll", "stoppoll"})

poll_owners = {}  # poll message id -> user id of the person who created it (for +endpoll)
POLL_NUMBER_EMOJIS = ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣", "9️⃣", "🔟"]


def _is_reaction_poll(m):
    """True for the fallback reaction poll that +poll posts on older discord.py versions."""
    if not m.embeds:
        return False
    emb = m.embeds[0]
    return emb.title == "GALAXY  /  POLL" and "react to vote" in ((emb.footer.text if emb.footer else "") or "")


def _poll_is_open(m):
    poll = getattr(m, "poll", None)
    if poll is not None:
        finalised = getattr(poll, "is_finalised", None)
        if callable(finalised):
            try:
                return not finalised()
            except Exception:
                pass
        expires = getattr(poll, "expires_at", None)
        return expires is None or expires > discord.utils.utcnow()
    return _is_reaction_poll(m)


async def _find_poll_message(ctx, identifier):
    target_id = None
    if ctx.message.reference and ctx.message.reference.message_id:
        target_id = ctx.message.reference.message_id
    elif identifier:
        found = re.search(r"\d{15,22}", identifier)
        if found:
            target_id = int(found.group(0))
    if target_id:
        try:
            return await ctx.channel.fetch_message(target_id)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            return None
    # no reply / ID: use the newest poll that is still open in this channel
    async for m in ctx.channel.history(limit=100):
        if bot.user and m.author.id == bot.user.id and (getattr(m, "poll", None) is not None or _is_reaction_poll(m)):
            if _poll_is_open(m):
                return m
    return None


@bot.command(name="endpoll", aliases=["closepoll", "stoppoll"])
@commands.guild_only()
async def endpoll(ctx, message_id: str = None):
    """End a poll early. Reply to the poll with +endpoll, or use +endpoll <message id>.
    With neither, it ends the newest open poll in this channel.
    Only the person who made the poll (or staff) can end it."""
    msg = await _find_poll_message(ctx, message_id)
    is_native = msg is not None and getattr(msg, "poll", None) is not None
    if msg is None or not bot.user or msg.author.id != bot.user.id or not (is_native or _is_reaction_poll(msg)):
        return await ctx.send(
            f"I couldn't find an open poll. Reply to the poll with `{PREFIX}endpoll`, "
            f"or use `{PREFIX}endpoll <message id>`.")
    if not _poll_is_open(msg):
        return await ctx.send("That poll has already ended.")
    if not (has_perm1(ctx.author) or poll_owners.get(msg.id) == ctx.author.id):
        return await ctx.send("Only the person who made the poll, or staff, can end it.")

    if is_native:
        try:
            await msg.poll.end()
        except discord.Forbidden:
            return await ctx.send("Discord wouldn't let me end that poll.")
        except (discord.HTTPException, discord.ClientException):
            logger.exception("Could not end poll %s", msg.id)
            return await ctx.send("Discord couldn't end that poll. Try again in a moment.")
        await ctx.send(embed=build_galaxy_embed(
            f"{ctx.author.mention} ended the poll early. [Jump to poll]({msg.jump_url})",
            title="GALAXY  /  POLL ENDED", color=WARN_COLOR, footer="GALAXY  ·  POLLS"))
        return

    # fallback reaction poll: tally the reactions and close it
    emb = msg.embeds[0]
    lines = (emb.description or "").splitlines()
    question = lines[0] if lines else "Poll"
    options = []
    for line in lines[1:]:
        for emoji in POLL_NUMBER_EMOJIS:
            if line.startswith(emoji):
                options.append((emoji, line[len(emoji):].strip()))
                break
    counts = {str(r.emoji): max(0, r.count - (1 if r.me else 0)) for r in msg.reactions}
    tally = [(text, counts.get(emoji, 0), emoji) for emoji, text in options]
    total = sum(c for _, c, _ in tally)
    top = max((c for _, c, _ in tally), default=0)
    result_lines = [question, ""]
    for text, count, emoji in tally:
        share = (count / total * 100) if total else 0
        crown = " 🏆" if total and count == top else ""
        result_lines.append(f"{emoji}  {text} — **{count}** vote{'s' if count != 1 else ''} ({share:.0f}%){crown}")
    result_lines += ["", f"Total votes: **{total}**"]
    closed = discord.Embed(
        title="GALAXY  /  POLL ENDED", description="\n".join(result_lines),
        color=WARN_COLOR, timestamp=discord.utils.utcnow())
    closed.set_footer(text=f"Poll ended early by {ctx.author}")
    try:
        await msg.edit(embed=closed)
    except (discord.Forbidden, discord.NotFound, discord.HTTPException):
        return await ctx.send("I couldn't edit that poll to close it.")
    await ctx.send(embed=build_galaxy_embed(
        f"{ctx.author.mention} ended the poll early. [Jump to poll]({msg.jump_url})",
        title="GALAXY  /  POLL ENDED", color=WARN_COLOR, footer="Galaxy  ·  POLLS"))


# Commands whose message gets deleted as soon as they are used (aliases count too:
# cf / gamble -> coinflip, with -> withdraw, trade / givecoins -> tradecoins, etc.).
# Add or remove command names here to change it.
AUTO_DELETE_COMMANDS = {
    "code", "riddle", "coinflip", "rob", "deposit", "withdraw",
    "resetcoins", "tradecoins", "endriddle", "leaderboard", "endpoll", "mines",
    "wheel", "hilo", "ban", "strike", "strikes", "removestrike",
}


async def _auto_delete_invocation(ctx):
    if ctx.guild is None or ctx.command is None:
        return
    if ctx.command.name not in AUTO_DELETE_COMMANDS:
        return
    try:
        await ctx.message.delete()
    except (discord.Forbidden, discord.NotFound, discord.HTTPException):
        pass  # no Manage Messages permission, or it's already gone


bot.add_listener(_auto_delete_invocation, "on_command")


# #############################################################################
# PART 5: PARTNERSHIP REQUIREMENTS PANEL
# Posted once (with an @here ping). On every restart the bot finds the same
# message and only EDITS it if the text below changed, so it never duplicates.
# To change the panel: edit PARTNERSHIP_PANEL_LINES, then restart the bot.
# Note: Discord never pings on an edit, so @here only fires when the panel is
# first posted (or re-posted because someone deleted it).
# #############################################################################
PARTNERSHIP_PANEL_CHANNEL_ID = 1574966383383683134
PARTNERSHIP_PANEL_KEY = "partnership_requirements"
PARTNERSHIP_PANEL_TITLE = "__Partnership Requirements__"
# (emoji, member range, what WE ping, what YOU ping) — edit these, then restart.
PARTNERSHIP_TIERS = (
    ("🌌", "0-50", "nothing", "@everyone"),
    ("⭐", "50-100", "nothing", "@everyone"),
    ("🪐", "150-250", "@here", "@everyone"),
    ("☄️", "250-350", "@here", "@everyone"),
    ("💎", "400+", "@everyone", "@everyone"),
)

db.execute("""CREATE TABLE IF NOT EXISTS panel_messages (
    guild_id INTEGER NOT NULL,
    panel_key TEXT NOT NULL,
    channel_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    PRIMARY KEY (guild_id, panel_key)
)""")
db.commit()


def build_partnership_panel_embed():
    # Plain mentions inside an embed never ping anyone, so this text is safe.
    embed = discord.Embed(
        title=PARTNERSHIP_PANEL_TITLE,
        description="\n\n".join(
            f"{emoji} **{size}**\nWe ping: {we_ping}\nYou ping: {you_ping}"
            for emoji, size, we_ping, you_ping in PARTNERSHIP_TIERS
        ),
        color=GALAXY_ACCENT,
    )
    embed.set_footer(text="Steal A Galacticrot")
    return embed


def _partnership_panel_matches(message, embed):
    if not message.embeds:
        return False
    current = message.embeds[0]
    cur_fields = [(f.name, f.value, bool(f.inline)) for f in current.fields]
    new_fields = [(f.name, f.value, bool(f.inline)) for f in embed.fields]
    return (
        (current.title or "") == (embed.title or "")
        and (current.description or "") == (embed.description or "")
        and ((current.footer.text if current.footer else "") or "")
        == ((embed.footer.text if embed.footer else "") or "")
        and current.color == embed.color
        and cur_fields == new_fields
    )


async def sync_partnership_panel():
    """Send the panel if it doesn't exist yet; otherwise edit it only if it changed."""
    await bot.wait_until_ready()
    for guild in bot.guilds:
        channel = await fetch_guild_text_channel(guild, PARTNERSHIP_PANEL_CHANNEL_ID)
        if channel is None or not hasattr(channel, "send"):
            continue  # this server doesn't have the panel channel
        try:
            embed = build_partnership_panel_embed()
            row = db.execute(
                "SELECT channel_id, message_id FROM panel_messages WHERE guild_id=? AND panel_key=?",
                (guild.id, PARTNERSHIP_PANEL_KEY),
            ).fetchone()

            existing = None
            if row and int(row[0]) == channel.id:
                try:
                    existing = await channel.fetch_message(int(row[1]))
                except discord.NotFound:
                    existing = None  # deleted, so it gets re-posted below

            if existing is not None:
                if not _partnership_panel_matches(existing, embed):
                    await existing.edit(embed=embed, allowed_mentions=discord.AllowedMentions.none())
                    logger.info("Partnership panel edited in guild %s", guild.id)
                else:
                    logger.info("Partnership panel already up to date in guild %s", guild.id)
                continue

            sent = await channel.send(
                content="@here",
                embed=embed,
                allowed_mentions=discord.AllowedMentions(everyone=True, users=False, roles=False),
            )
            db.execute(
                "INSERT INTO panel_messages(guild_id, panel_key, channel_id, message_id) VALUES(?,?,?,?) "
                "ON CONFLICT(guild_id, panel_key) DO UPDATE SET "
                "channel_id=excluded.channel_id, message_id=excluded.message_id",
                (guild.id, PARTNERSHIP_PANEL_KEY, channel.id, sent.id),
            )
            db.commit()
            logger.info("Partnership panel posted in guild %s", guild.id)
        except (discord.Forbidden, discord.HTTPException):
            logger.exception("Could not post/edit the partnership panel in guild %s", guild.id)
        except Exception:
            logger.exception("Partnership panel sync failed in guild %s", guild.id)


# #############################################################################
# PART 6: AUTO PROMOTIONS / DEMOTIONS
# A Co-Owner+ posts a message like:
#
#   PROMOTIONS
#   Aerox --> @Assistant Staff Manager
#   Crispy --> @Head Admin
#   DEMOTIONS
#   brant --> @Trial Moderator
#   Astral --> off staff team
#
# in PROMOTION_CHANNEL_ID and the bot handles the roles automatically:
#   - finds each person (mention, ID, or name among members of the Staff Team role)
#   - gives them the role after the arrow
#   - takes away their old staff-ladder role(s)
#   - "off staff team" (or removed/fired/etc.) takes ALL their ladder roles + Staff Team
# The same thing works manually: reply to the post (or give its message ID/link)
# with  +staffupdate   (aliases: +promote, +promotions)
# #############################################################################
PROMOTION_CHANNEL_ID = 1549958840198365254
STAFF_TEAM_ROLE_ID = 1549922770320629903   # people are searched among holders of this role

# Staff ladder, lowest -> highest. Only these roles can be given/taken by this system.
# Reorder or add roles here if your ladder differs.
PROMOTION_LADDER = tuple(ROLE_IDS[k] for k in (
    "trial_moderator", "moderator", "senior_moderator", "head_moderator",
    "admin", "junior_admin", "senior_admin", "head_admin",
    "assistant_staff_manager", "staff_manager", "server_manager", "manager",
    "assistant_head_manager", "head_manager", "trial_director", "head_director",
))
STAFF_UPDATE_ROLE_IDS = set(RESET_COINS_ROLE_IDS)   # Co-Owner and above only
# Strong phrases mean "take everything" (all ladder roles + Staff Team).
STAFF_STRONG_REMOVE_KEYWORDS = (
    "off staff", "off the staff", "fired", "terminated", "resign", "left staff", "no longer staff",
)
# Weak words only count as "take everything" when no specific role is named.
STAFF_REMOVE_KEYWORDS = STAFF_STRONG_REMOVE_KEYWORDS + ("removed", "remove", "none")
# In a DEMOTIONS section (or a line saying demoted/remove/take), the role listed is TAKEN AWAY
# instead of given. Set to False to make demotions give the listed role (demote *to* it).
DEMOTION_TAKES_ROLE = True
STAFF_ARROW_RE = re.compile(r"\s*(?:-+>|=+>|[—–]+>|→|➜|➡️?)\s*")

db.execute("""CREATE TABLE IF NOT EXISTS staff_updates_done (
    guild_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (guild_id, message_id)
)""")
db.commit()


def can_run_staff_updates(member):
    return bool(
        member is not None
        and (
            member.id in SPECIAL_USERS
            or member.id == getattr(member.guild, "owner_id", None)
            or member_role_ids(member) & STAFF_UPDATE_ROLE_IDS
        )
    )


def _norm_name(text):
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", "", str(text or ""))).strip().casefold()


def _message_plain_text(message):
    parts = [message.content or ""]
    for emb in message.embeds:
        if emb.title:
            parts.append(emb.title)
        if emb.description:
            parts.append(emb.description)
        for field in emb.fields:
            parts.append(f"{field.name}\n{field.value}")
    return "\n".join(parts)


def parse_staff_update_text(text):
    """Return [{'section','who','target','line'}] for every 'name --> role' line."""
    entries, section = [], None
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        has_arrow = bool(STAFF_ARROW_RE.search(line))
        low = line.casefold()
        if not has_arrow:
            # A header line (no pings in it) just switches the section.
            if "<@" not in line and "promotion" in low:
                section = "promotion"
                continue
            if "<@" not in line and "demotion" in low:
                section = "demotion"
                continue
            # No arrow: keep the line, it gets split into person + role later.
            entries.append({"section": section, "who": None, "target": None, "line": line, "arrow": False})
            continue
        left, right = STAFF_ARROW_RE.split(line, maxsplit=1)
        left = re.sub(r"^[\s>*\-•·#~`]+", "", left).strip(" *~`")
        right = right.strip()
        if left and right:
            entries.append({"section": section, "who": left, "target": right, "line": line, "arrow": True})
    return entries


_LOOSE_FILLER_WORDS = {
    "is", "now", "to", "as", "a", "an", "the", "promoted", "demoted", "promote", "demote",
    "gets", "get", "got", "will", "be", "becomes", "become", "moved", "move", "new", "role",
    "rank", "of",
}


def _split_loose_line(guild, line):
    """Split a line with NO arrow into (person, role-text), or None if it isn't a staff change.

    Works for things like:
      @Geek @Trial Moderator        @Geek Trial Moderator        @Geek - trial mod
      Geek Trial Moderator          Geek is now Head Admin       @Astral off staff team
    """
    text = re.sub(r"^[\s>*\-•·#~`]+", "", line).strip(" *~`")

    # 1) A user ping: that's the person, everything else is the role text.
    user_ping = re.search(r"<@!?(\d{15,22})>", text)
    if user_ping:
        rest = (text[:user_ping.start()] + " " + text[user_ping.end():]).strip()
        rest = re.sub(r"^[\s:,\-–—]+|[\s:,\-–—]+$", "", rest)
        return (user_ping.group(0), rest) if rest else None

    # 2) A role ping (ignoring the Staff Team ping): the name before it is the person.
    for role_ping in re.finditer(r"<@&(\d{15,22})>", text):
        if int(role_ping.group(1)) == STAFF_TEAM_ROLE_ID:
            continue
        who = re.sub(r"[\s:,\-–—]+$", "", text[:role_ping.start()]).strip()
        return (who, text[role_ping.start():]) if who else None

    # 3) Plain text: find a staff role name (or "off staff team") inside the line.
    cleaned = _norm_name(text)
    if not cleaned:
        return None
    phrases = []
    for kw in STAFF_REMOVE_KEYWORDS:
        if kw != "none":
            phrases.append(_norm_name(kw))
    abbreviations = {"moderator": "mod", "senior": "sr", "junior": "jr", "assistant": "asst"}
    for rid in PROMOTION_LADDER:
        role = guild.get_role(rid)
        if role is None or not _norm_name(role.name):
            continue
        variants = [[]]
        for word in _norm_name(role.name).split():
            options = [word] + ([abbreviations[word]] if word in abbreviations else [])
            variants = [v + [o] for v in variants for o in options]
        phrases.extend(" ".join(v) for v in variants)

    best = None  # (start, -length, end)
    for phrase in phrases:
        if not phrase:
            continue
        found = re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", cleaned)
        if found:
            candidate = (found.start(), -len(phrase), found.end())
            if best is None or candidate < best:
                best = candidate
    if best is None:
        return None
    words = cleaned[:best[0]].split()
    while words and words[-1] in _LOOSE_FILLER_WORDS:
        words.pop()
    who = " ".join(words)
    return (who, cleaned[best[0]:]) if who else None


async def _resolve_staff_member(guild, who):
    """Find the member for a mention / ID / name (names are searched among Staff Team holders)."""
    found = re.search(r"<@!?(\d{15,22})>", who) or re.fullmatch(r"(\d{15,22})", who.strip())
    if found:
        uid = int(found.group(1))
        member = guild.get_member(uid)
        if member is None:
            try:
                member = await guild.fetch_member(uid)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                member = None
        return member, (None if member else "that user isn't in the server")

    staff_role = guild.get_role(STAFF_TEAM_ROLE_ID)
    pool = list(staff_role.members) if staff_role else []
    if not pool:
        return None, "I can't see anyone with the Staff Team role (is the role ID right?)"
    wanted = _norm_name(who)
    if not wanted:
        return None, "no name given"

    def names(m):
        return {_norm_name(x) for x in (m.display_name, m.name, getattr(m, "global_name", None)) if x}

    for matcher in (
        lambda n: wanted == n,
        lambda n: n.startswith(wanted),
        lambda n: wanted in n,
    ):
        hits = [m for m in pool if any(matcher(n) for n in names(m))]
        if len(hits) == 1:
            return hits[0], None
        if len(hits) > 1:
            return None, "more than one staff member matches that name (use a mention or ID)"
    return None, "no Staff Team member found with that name"


def _resolve_target_roles(guild, target_text):
    """Return (roles, remove_all, error) for the text after the arrow."""
    roles = []
    for rid in re.findall(r"<@&(\d{15,22})>", target_text):
        role = guild.get_role(int(rid))
        if role:
            roles.append(role)
    if roles:
        return roles, False, None
    low = target_text.casefold()
    if any(k in low for k in STAFF_STRONG_REMOVE_KEYWORDS):
        return [], True, None

    # No role ping: match the typed text against the staff ladder role names.
    # Handles "Trial Moderator", "trial mod", "sr mod", "jr admin", "promoted to head admin", etc.
    aliases = {"mod": "moderator", "mods": "moderator", "sr": "senior", "jr": "junior", "asst": "assistant"}
    cleaned = " ".join(aliases.get(w, w) for w in _norm_name(target_text).split())
    ladder = []
    for rid in PROMOTION_LADDER:
        role = guild.get_role(rid)
        if role and _norm_name(role.name):
            ladder.append((role, _norm_name(role.name)))
    for role, name in ladder:
        if name == cleaned:
            return [role], False, None
    inside = [
        (role, name) for role, name in ladder
        if re.search(rf"(?<!\w){re.escape(name)}(?!\w)", cleaned)
    ]
    if inside:
        # "senior moderator" beats "moderator" when both appear in the text
        return [max(inside, key=lambda pair: len(pair[1]))[0]], False, None
    if any(re.search(rf"(?<!\w){re.escape(k)}(?!\w)", low) for k in ("removed", "remove", "none")):
        return [], True, None
    return [], False, "I couldn't tell which role that is (use the role's name after the arrow)"


async def _apply_staff_change(guild, member, new_role, remove_all, take_away=False):
    """Give new_role (if any), then take away old ladder roles. Returns (ok, detail).

    take_away=True (demotions): new_role is TAKEN AWAY from the member and nothing is given.
    """
    me = guild.me
    if me is None:
        return False, "I couldn't resolve my own member"
    if not me.guild_permissions.manage_roles:
        return False, "I need the **Manage Roles** permission"

    if take_away and new_role is not None:
        if new_role.id not in PROMOTION_LADDER:
            return False, f"{new_role.mention} isn't a role this system can take away"
        if new_role not in member.roles:
            return True, f"they don't have {new_role.mention}, nothing to remove"
        if new_role.managed or new_role >= me.top_role:
            return False, f"my bot role must be **above** {new_role.mention} to remove it"
        try:
            await member.remove_roles(new_role, reason="Staff demotion (auto)")
        except discord.Forbidden:
            return False, "Discord blocked the role change (check my role is above theirs)"
        except discord.HTTPException:
            logger.exception("Staff demotion failed for %s", member.id)
            return False, "Discord couldn't complete the role change"
        return True, f"removed {new_role.mention}"

    ladder = [r for r in (guild.get_role(rid) for rid in PROMOTION_LADDER) if r]
    staff_role = guild.get_role(STAFF_TEAM_ROLE_ID)

    if new_role is not None:
        if new_role.id not in PROMOTION_LADDER:
            return False, f"{new_role.mention} isn't a role this system can hand out"
        if new_role.managed or new_role >= me.top_role:
            return False, f"my bot role must be **above** {new_role.mention} to give it"

    to_remove = [r for r in ladder if r in member.roles and r != new_role]
    if remove_all and staff_role is not None and staff_role in member.roles:
        to_remove.append(staff_role)
    removable = [r for r in to_remove if not r.managed and r < me.top_role]
    skipped = [r for r in to_remove if r not in removable]

    reason = "Staff promotion/demotion (auto)"
    try:
        # Give the new role first so nobody is ever left with no staff role mid-change.
        if new_role is not None and new_role not in member.roles:
            await member.add_roles(new_role, reason=reason)
        if removable:
            await member.remove_roles(*removable, reason=reason)
    except discord.Forbidden:
        return False, "Discord blocked the role change (check my role is above theirs)"
    except discord.HTTPException:
        logger.exception("Staff role change failed for %s", member.id)
        return False, "Discord couldn't complete the role change"

    parts = []
    if new_role is not None:
        parts.append(f"gave {new_role.mention}")
    if removable:
        parts.append("removed " + ", ".join(r.mention for r in removable))
    if not parts:
        parts.append("nothing to change")
    detail = "; ".join(parts)
    if skipped:
        detail += " (couldn't remove " + ", ".join(r.mention for r in skipped) + " — my role is too low)"
    return True, detail


async def process_staff_update_message(message, *, announce=True):
    """Run every 'name --> role' line in a message. Returns number of lines handled, or None if already done."""
    guild = message.guild
    entries = parse_staff_update_text(_message_plain_text(message))
    if not entries:
        return 0
    claim = db.execute(
        "INSERT OR IGNORE INTO staff_updates_done(guild_id, message_id) VALUES(?,?)",
        (guild.id, message.id),
    )
    db.commit()
    if claim.rowcount == 0:
        return None

    lines, ok_count, attempted = [], 0, 0
    for entry in entries:
        loose = not entry.get("arrow", True)
        who, target = entry["who"], entry["target"]
        if loose:
            # No arrow on this line. Only act when both a person and a role are clear;
            # ordinary chat lines are ignored silently.
            split = _split_loose_line(guild, entry["line"])
            if split is None:
                continue
            who, target = split
        shown = discord.utils.escape_markdown(discord.utils.escape_mentions(who))[:60]
        member, err = await _resolve_staff_member(guild, who)
        if member is None:
            if not loose:
                attempted += 1
                lines.append(f"⚠️ **{shown}** — {err}")
            continue
        roles, remove_all, role_err = _resolve_target_roles(guild, target)
        if role_err:
            if not loose:
                attempted += 1
                lines.append(f"⚠️ {member.mention} — {role_err}")
            continue
        attempted += 1
        if len(roles) > 1:
            lines.append(f"⚠️ {member.mention} — more than one role was pinged; use one role per line")
            continue
        new_role = roles[0] if roles else None
        take_away = bool(
            DEMOTION_TAKES_ROLE and new_role is not None and not remove_all
            and (
                entry["section"] == "demotion"
                or re.search(r"(?<!\w)(demot\w*|take|taken|remove|removed)(?!\w)", entry["line"], re.I)
            )
        )
        ok, detail = await _apply_staff_change(guild, member, new_role, remove_all, take_away=take_away)
        if ok:
            ok_count += 1
            if remove_all:
                tag = "off staff team"
            elif take_away:
                tag = "demotion"
            else:
                tag = "promotion" if entry["section"] == "promotion" else "update"
            lines.append(f"✅ {member.mention} — {tag}: {detail}")
        else:
            lines.append(f"⚠️ {member.mention} — {detail}")

    if attempted == 0:
        # Nothing in this message was a staff change (just chat), so don't mark it as used.
        db.execute("DELETE FROM staff_updates_done WHERE guild_id=? AND message_id=?", (guild.id, message.id))
        db.commit()
        return 0

    # The summary goes to the logs channel only; nothing is posted in the promotions channel.
    summary = discord.Embed(
        title="GALAXY  /  STAFF UPDATE",
        description=("\n".join(lines)[:3700] + f"\n\n[Jump to post]({message.jump_url})"),
        color=SUCCESS_COLOR if ok_count == attempted else WARN_COLOR,
        timestamp=discord.utils.utcnow(),
    )
    summary.set_footer(text=f"GALAXY  ·  {ok_count}/{attempted} applied  ·  STAFF LOG")
    asyncio.create_task(send_mod_log(guild, summary))
    return attempted


async def _staff_update_listener(message):
    """Auto-detect promotion/demotion posts in the configured channel (Co-Owner+ posters only)."""
    if message.guild is None or message.author.bot:
        return
    if message.channel.id != PROMOTION_CHANNEL_ID:
        return
    if (message.content or "").startswith(PREFIX):
        return
    member = message.guild.get_member(message.author.id)
    if not can_run_staff_updates(member):
        return
    try:
        await process_staff_update_message(message)
    except Exception:
        logger.exception("Automatic staff update failed for message %s", message.id)


bot.add_listener(_staff_update_listener, "on_message")


def require_staff_update_access():
    async def predicate(ctx):
        return ctx.guild is not None and can_run_staff_updates(ctx.author)
    return commands.check(predicate)


@bot.command(name="staffupdate", aliases=["promote", "promotions", "demotions", "staffchanges"])
@commands.guild_only()
@require_staff_update_access()
async def staffupdate_cmd(ctx, message_ref: str = None):
    """Co-Owner+: apply a promotions/demotions post. Reply to it, or give its message ID/link."""
    target = None
    try:
        if ctx.message.reference and ctx.message.reference.message_id:
            target = await ctx.channel.fetch_message(ctx.message.reference.message_id)
        elif message_ref:
            found = re.findall(r"\d{15,22}", message_ref)
            if found:
                msg_id = int(found[-1])
                for channel in (ctx.channel, await fetch_guild_text_channel(ctx.guild, PROMOTION_CHANNEL_ID)):
                    if channel is None:
                        continue
                    try:
                        target = await channel.fetch_message(msg_id)
                        break
                    except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                        continue
    except (discord.NotFound, discord.Forbidden, discord.HTTPException):
        target = None
    if target is None:
        return await ctx.send(
            f"Reply to the promotions post with `{PREFIX}staffupdate`, "
            f"or use `{PREFIX}staffupdate <message id or link>`."
        )
    result = await process_staff_update_message(target)
    if result is None:
        return await ctx.send("That post was already processed, so I didn't change any roles again.")
    if result == 0:
        return await ctx.send(
            "I couldn't find any `name --> role` lines in that message."
        )
    try:
        await ctx.message.add_reaction("✅")
    except (discord.Forbidden, discord.NotFound, discord.HTTPException):
        pass

# #############################################################################
# PART 7: NATURAL-LANGUAGE "give role"
# Paste this block ABOVE the line:   if not TOKEN:
#
# Staff (Perm 6 only — Main Founder / Founder / Co-Owner, plus specials/owner).
# +addrole stays Perm 5+. Natural chat phrases only:
#   give @user Trial Moderator          give role @user Event Host
#   give Trial Moderator to @user       give @Event Host @user   (role ping + user ping)
#   give Geek Trial Moderator           (person by name, role by exact name)
#   give Geek the Event Host role       (reply to someone: "give Event Host")
# If the bot can't tell WHO and WHICH ROLE, it stays silent (normal chat is ignored).
# Role hierarchy / permission checks are the same ones +addrole uses.
# ############################################################################# 
from types import SimpleNamespace

NATURAL_GIVE_RE = re.compile(
    r"^\s*(?:pls\s+|please\s+)?(?:give|grant|add)\s+(?:the\s+)?(?:role\s+)?(.+?)\s*$",
    re.IGNORECASE | re.DOTALL,
)


def _clean_give_text(text):
    text = re.sub(r"<@!?\d{15,22}>|<@&\d{15,22}>", " ", text)
    text = re.sub(r"\s+", " ", text).strip(" :,-–—")
    # trim connector words from both ends: "Event Host to" / "to Event Host"
    while True:
        new = re.sub(r"^(?:to|for|the|role)\s+|\s+(?:to|for|role)$", "", text, flags=re.I).strip(" :,-–—")
        if new == text:
            return text
        text = new


def _find_member_by_name(guild, name):
    wanted = _norm_name(name)
    if not wanted:
        return None

    def names(m):
        return {_norm_name(x) for x in (m.display_name, m.name, getattr(m, "global_name", None)) if x}

    for matcher in (lambda n: n == wanted, lambda n: n.startswith(wanted)):
        hits = [m for m in guild.members if not m.bot and any(matcher(n) for n in names(m))]
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            return None  # ambiguous, so don't guess
    return None


def _find_role_exact(guild, name):
    wanted = _norm_name(name)
    if not wanted:
        return None
    hits = [r for r in guild.roles if not r.is_default() and _norm_name(r.name) == wanted]
    return hits[0] if len(hits) == 1 else None


def _role_similarity(wanted, name):
    """0..1 similarity that forgives typos and a cut-off ending ("manage" for "manager")."""
    import difflib
    scores = [difflib.SequenceMatcher(None, wanted, name).ratio()]
    if len(name) > len(wanted):
        scores.append(difflib.SequenceMatcher(None, wanted, name[: len(wanted) + 1]).ratio())
    return max(scores)


def _find_role_typo(guild, name):
    """Closest role name when the text has typos (e.g. "assitant staff manage" -> ASISTANT STAFF MANAGER).
    Only answers when ONE role is clearly the best match, so it never guesses between two."""
    wanted = _norm_name(name)
    if len(wanted) < 4:
        return None
    scored = []
    for r in guild.roles:
        if r.is_default() or r.managed:
            continue
        rn = _norm_name(r.name)
        if rn:
            scored.append((_role_similarity(wanted, rn), r))
    if not scored:
        return None
    scored.sort(key=lambda t: t[0], reverse=True)
    best = scored[0]
    second = scored[1][0] if len(scored) > 1 else 0.0
    if best[0] >= 0.80 and best[0] - second >= 0.08:
        return best[1]
    return None


def _find_role_fuzzy(guild, name, typo=True):
    """Exact role name first, then (3+ letters) a unique 'starts with', then a unique 'contains',
    then (typo=True) the clearly closest spelling. Ambiguous partials return None so the bot never
    guesses between two roles."""
    exact = _find_role_exact(guild, name)
    if exact is not None:
        return exact
    wanted = _norm_name(name)
    if len(wanted) < 3:
        return None
    roles = [r for r in guild.roles if not r.is_default() and not r.managed]
    for tier in (lambda n: n.startswith(wanted), lambda n: wanted in n):
        hits = [r for r in roles if tier(_norm_name(r.name))]
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            return _find_role_typo(guild, name) if typo else None
    return _find_role_typo(guild, name) if typo else None


async def _find_member_fuzzy(guild, text):
    """Member by partial name (nickname / display name / username), same rules as the commands.
    Needs 3+ letters unless it is an exact name. Ambiguous -> None."""
    text = (text or "").strip()
    if not text:
        return None
    try:
        found = await _fuzzy_member(guild, text)
    except commands.BadArgument:
        return None
    if found is None or found.bot:
        return None
    if len(_norm_name(text)) < 3 and _norm_name(text) not in {_norm_name(n) for n in (found.nick, found.display_name, found.global_name, found.name) if n}:
        return None
    return found


async def _natural_give_parse(message, rest):
    """Return (member, role) or (None, None)."""
    guild = message.guild
    ctx_like = SimpleNamespace(guild=guild)

    role = None
    for rid in re.findall(r"<@&(\d{15,22})>", rest):
        r = guild.get_role(int(rid))
        if r is not None:
            role = r
            break

    member = None
    user_ping = re.search(r"<@!?(\d{15,22})>", rest)
    if user_ping:
        uid = int(user_ping.group(1))
        member = guild.get_member(uid)
        if member is None:
            try:
                member = await guild.fetch_member(uid)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                member = None

    leftover = _clean_give_text(rest)

    # Role ping + user ping
    if member is not None and role is not None:
        return member, role
    # User ping, role typed by name
    if member is not None:
        if leftover:
            role = _find_role_fuzzy(guild, leftover) or await find_role_by_name(ctx_like, leftover)
        return (member, role) if role else (None, None)
    # Role ping, person typed by name (or reply)
    if role is not None:
        if leftover:
            member = await _find_member_fuzzy(guild, leftover)
        if member is None and message.reference and message.reference.message_id:
            member = await _replied_member(message)
        return (member, role) if member else (None, None)

    # Nothing pinged: work it out from plain words.
    if not leftover:
        return None, None
    is_reply = bool(message.reference and message.reference.message_id)
    pairs = []
    to_split = re.split(r"\s+to\s+", leftover, flags=re.I)
    if len(to_split) >= 2:                      # "<role> to <person>"
        pairs.append((to_split[-1], " to ".join(to_split[:-1])))
    words = leftover.split()
    for i in range(1, len(words)):               # "<person> <role>"
        pairs.append((" ".join(words[:i]), " ".join(words[i:])))
    # Reply + the whole text is exactly a role ("give Event Host")
    if is_reply:
        r = _find_role_exact(guild, leftover)
        if r:
            m = await _replied_member(message)
            if m:
                return m, r
    # Strict spelling first, then forgive typos ("give assitant staff manage").
    for typo in (False, True):
        if typo and is_reply:
            r = _find_role_fuzzy(guild, leftover, typo=True)
            if r:
                m = await _replied_member(message)
                if m:
                    return m, r
        for person_text, role_text in pairs:
            r = _find_role_fuzzy(guild, _clean_give_text(role_text), typo=typo)
            m = await _find_member_fuzzy(guild, person_text) if r else None
            if m and r:
                return m, r
        if not typo and is_reply:
            r = _find_role_fuzzy(guild, leftover, typo=False)
            if r:
                m = await _replied_member(message)
                if m:
                    return m, r
    return None, None


async def _replied_member(message):
    try:
        ref = message.reference.resolved
        if ref is None:
            ref = await message.channel.fetch_message(message.reference.message_id)
        author = getattr(ref, "author", None)
        if author is None or author.bot:
            return None
        member = message.guild.get_member(author.id)
        if member is None:
            member = await message.guild.fetch_member(author.id)
        return member
    except (discord.NotFound, discord.Forbidden, discord.HTTPException, AttributeError):
        return None


# DRC, Senior DRC and Head Director may also use the typed "give" / "take" phrases.
NATURAL_ROLE_EXTRA_IDS = {ROLE_IDS["drc"], ROLE_IDS["senior_drc"], ROLE_IDS["head_director"]}


async def _natural_give_listener(message):
    if message.guild is None or message.author.bot:
        return
    content = message.content or ""
    if not content or content.startswith(PREFIX):
        return
    match = NATURAL_GIVE_RE.match(content)
    if not match:
        return

    author = message.guild.get_member(message.author.id)
    if author is None:
        return
    # Perm 6 only (Founder/Co-Owner ladder), special users, or the server owner.
    # +addrole / +delrole remain Perm 5+.
    if not (
        author.id in SPECIAL_USERS
        or author.id == message.guild.owner_id
        or has_staff_rank(author, 6)
        or has_any_role(author, NATURAL_ROLE_EXTRA_IDS)
    ):
        return

    try:
        member, role = await _natural_give_parse(message, match.group(1))
        if member is None or role is None:
            return  # couldn't tell who/what: probably just chat
        ctx = await bot.get_context(message, cls=GalaxyContext)
        # Reuses all the hierarchy checks, logging and replies from +addrole.
        await update_member_role(ctx, member, str(role.id), adding=True)
    except Exception:
        logger.exception("Natural-language role give failed for message %s", message.id)


bot.add_listener(_natural_give_listener, "on_message")
# #############################################################################
# PART 8: NATURAL-LANGUAGE "take role"
# Paste this block BELOW Part 7 (natural_role_give.py) and above:  if not TOKEN:
# It reuses helpers from Part 7, so Part 7 must be in the file too.
#
# Staff (Perm 6 only — Main Founder / Founder / Co-Owner, plus specials/owner).
# +delrole stays Perm 5+. Natural chat phrases only:
#   take @user Trial Moderator          take role @user Event Host
#   take Event Host from @user          remove Event Host from Geek
#   take @Event Host @user              (role ping + user ping)
#   take Geek Trial Moderator           (person by name, role by exact name)
#   reply to someone:  take Event Host
# Silent if it can't tell WHO and WHICH ROLE.
# #############################################################################
NATURAL_TAKE_RE = re.compile(
    r"^\s*(?:pls\s+|please\s+)?(?:take|remove|revoke|strip)\s+(?:the\s+)?(?:role\s+)?(.+?)\s*$",
    re.IGNORECASE | re.DOTALL,
)


def _clean_take_text(text):
    text = re.sub(r"<@!?\d{15,22}>|<@&\d{15,22}>", " ", text)
    text = re.sub(r"\s+", " ", text).strip(" :,-–—")
    while True:
        new = re.sub(r"^(?:from|off|the|role)\s+|\s+(?:from|off|role)$", "", text, flags=re.I).strip(" :,-–—")
        if new == text:
            return text
        text = new


async def _natural_take_parse(message, rest):
    """Return (member, role) or (None, None)."""
    guild = message.guild
    ctx_like = SimpleNamespace(guild=guild)

    role = None
    for rid in re.findall(r"<@&(\d{15,22})>", rest):
        r = guild.get_role(int(rid))
        if r is not None:
            role = r
            break

    member = None
    user_ping = re.search(r"<@!?(\d{15,22})>", rest)
    if user_ping:
        uid = int(user_ping.group(1))
        member = guild.get_member(uid)
        if member is None:
            try:
                member = await guild.fetch_member(uid)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                member = None

    leftover = _clean_take_text(rest)

    if member is not None and role is not None:
        return member, role
    if member is not None:
        if leftover:
            role = _find_role_fuzzy(guild, leftover) or await find_role_by_name(ctx_like, leftover)
        return (member, role) if role else (None, None)
    if role is not None:
        if leftover:
            member = await _find_member_fuzzy(guild, leftover)
        if member is None and message.reference and message.reference.message_id:
            member = await _replied_member(message)
        return (member, role) if member else (None, None)

    if not leftover:
        return None, None
    is_reply = bool(message.reference and message.reference.message_id)
    pairs = []
    from_split = re.split(r"\s+(?:from|off)\s+", leftover, flags=re.I)
    if len(from_split) >= 2:                     # "<role> from <person>"
        pairs.append((from_split[-1], " from ".join(from_split[:-1])))
    words = leftover.split()
    for i in range(1, len(words)):               # "<person> <role>"
        pairs.append((" ".join(words[:i]), " ".join(words[i:])))
    if is_reply:
        r = _find_role_exact(guild, leftover)
        if r:
            m = await _replied_member(message)
            if m:
                return m, r
    for typo in (False, True):
        if typo and is_reply:
            r = _find_role_fuzzy(guild, leftover, typo=True)
            if r:
                m = await _replied_member(message)
                if m:
                    return m, r
        for person_text, role_text in pairs:
            r = _find_role_fuzzy(guild, _clean_take_text(role_text), typo=typo)
            m = await _find_member_fuzzy(guild, person_text) if r else None
            if m and r:
                return m, r
        if not typo and is_reply:
            r = _find_role_fuzzy(guild, leftover, typo=False)
            if r:
                m = await _replied_member(message)
                if m:
                    return m, r
    return None, None


async def _natural_take_listener(message):
    if message.guild is None or message.author.bot:
        return
    content = message.content or ""
    if not content or content.startswith(PREFIX):
        return
    match = NATURAL_TAKE_RE.match(content)
    if not match:
        return

    author = message.guild.get_member(message.author.id)
    if author is None:
        return
    if not (
        author.id in SPECIAL_USERS
        or author.id == message.guild.owner_id
        or has_staff_rank(author, 6)
        or has_any_role(author, NATURAL_ROLE_EXTRA_IDS)
    ):
        return

    try:
        member, role = await _natural_take_parse(message, match.group(1))
        if member is None or role is None:
            return
        ctx = await bot.get_context(message, cls=GalaxyContext)
        await update_member_role(ctx, member, str(role.id), adding=False)
    except Exception:
        logger.exception("Natural-language role take failed for message %s", message.id)


bot.add_listener(_natural_take_listener, "on_message")

# #############################################################################
# PART 9: LOA (leave of absence) + STAFF MESSAGE LOGS
#
#  +loa                   Opens a form (time, reason, handoff notes). Or type it: +loa 3d family trip | Sam covers
#                         - report goes to the LOA channel with Extend / End buttons (edited in place)
#                         - adds [LOA] to their current nickname, restored when they return
#                         - auto-return, DM reminder 24h before the end, pings on them get an "on LOA" notice
#  +loaextend <time>      Add time (Perm 5+ can do it for others)     /loa  slash version
#  +loaend [@staff]       Come back early (Perm 5+ can end someone else's LOA)
#  +loalist / +loahistory Who is away now / past LOAs and 90-day totals
#
#  Message logs: every deleted/edited message is posted to the message-logs
#  channel (and saved for 14 days). Staff (Perm 1+) can look them up with
#  +msglogs / /msglogs, and ONLY the staff member sees the result
#  (/msglogs is ephemeral, +msglogs deletes the command and DMs the result).
# #############################################################################
LOA_CHANNEL_ID = 1549959625640644728
MESSAGE_LOG_CHANNEL_ID = 1549960476870451281
LOA_TAG = "[LOA]"
LOA_MAX_SECONDS = 90 * 86400
LOA_END_WORDS = {"end", "return", "back", "over", "done", "finish", "off"}
LOA_DURATION_RE = re.compile(
    r"\d+(?:\.\d+)?(?:s|sec|secs|m|min|mins|h|hr|hrs|d|day|days|w|wk|wks|week|weeks)", re.IGNORECASE
)
MSGLOG_KEEP_DAYS = 14

db.execute("""CREATE TABLE IF NOT EXISTS loa (
    guild_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    reason TEXT NOT NULL,
    original_nick TEXT,
    loa_nick TEXT,
    nick_changed INTEGER NOT NULL DEFAULT 0,
    started_at REAL NOT NULL,
    ends_at REAL,
    PRIMARY KEY (guild_id, user_id)
)""")
db.execute("""CREATE TABLE IF NOT EXISTS message_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    channel_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    message_id INTEGER,
    kind TEXT NOT NULL,
    before_text TEXT,
    after_text TEXT,
    created_at REAL NOT NULL
)""")
db.execute("CREATE INDEX IF NOT EXISTS idx_message_logs_lookup ON message_logs(guild_id, user_id, created_at)")
db.commit()


# ------------------------------- LOA ---------------------------------------
LOA_ROLE_ID = 0                    # optional: put a role ID here to also give an "On LOA" role (0 = off)
LOA_MIN_SECONDS = 3600             # shortest LOA: 1 hour
LOA_REMINDER_SECONDS = 86400       # DM a "your LOA ends soon" reminder this long before the end
LOA_REMINDER_MIN_TOTAL = 2 * 86400 # only LOAs at least this long get that reminder
LOA_NOTICE_COOLDOWN = 45           # seconds between "X is on LOA" notices per person per channel

for _col in (
    "notes TEXT", "report_channel_id INTEGER", "report_message_id INTEGER",
    "rank_role_id INTEGER", "reminded INTEGER NOT NULL DEFAULT 0",
):
    try:
        db.execute(f"ALTER TABLE loa ADD COLUMN {_col}")
    except sqlite3.OperationalError:
        pass  # column already exists
db.execute("""CREATE TABLE IF NOT EXISTS loa_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    reason TEXT,
    started_at REAL NOT NULL,
    ended_at REAL NOT NULL,
    auto INTEGER NOT NULL DEFAULT 0
)""")
db.execute("CREATE INDEX IF NOT EXISTS idx_loa_history_lookup ON loa_history(guild_id, user_id, ended_at)")
db.commit()

_LOA_UNIT = r"(?:weeks?|wks?|w|days?|d|hours?|hrs?|h|minutes?|mins?|m)"
_LOA_PART = rf"\d+(?:\.\d+)?\s*{_LOA_UNIT}(?![a-z])"
LOA_PART_RE = re.compile(rf"(\d+(?:\.\d+)?)\s*({_LOA_UNIT})(?![a-z])", re.IGNORECASE)
LOA_LEAD_RE = re.compile(rf"^\s*((?:{_LOA_PART}\s*(?:(?:,|and|&)\s*(?=\d))?\s*)+)", re.IGNORECASE)


def _loa_seconds(duration_text):
    total = 0.0
    for number, unit in LOA_PART_RE.findall(duration_text):
        unit = unit.lower()
        mult = 604800 if unit.startswith("w") else 86400 if unit.startswith("d") else 3600 if unit.startswith("h") else 60
        total += float(number) * mult
    return int(round(total))


def split_loa_duration(text):
    """Pull a leading duration like '3d', '1w2d' or '2 weeks and 3 days' off a string.

    Returns (seconds or None, the rest of the text)."""
    text = (text or "").strip()
    match = LOA_LEAD_RE.match(text)
    if not match:
        return None, text
    return _loa_seconds(match.group(1)), text[match.end():].strip()


def parse_loa_duration_exact(text):
    """The whole string must be a duration. Raises ValueError otherwise."""
    seconds, rest = split_loa_duration(text)
    if seconds is None or rest:
        raise ValueError("not a duration")
    return seconds


def nick_edit_blocker(guild, member):
    """Why the bot can't rename this member (None if it should be able to).
    Discord itself forbids bots from renaming the server owner or anyone whose highest role is
    equal to or above the bot's highest role. No code can get around that."""
    me = guild.me
    if me is None:
        return None
    if member.id == guild.owner_id:
        return "Discord never lets a bot rename the server owner"
    if not me.guild_permissions.manage_nicknames and not me.guild_permissions.administrator:
        return "I'm missing the Manage Nicknames permission"
    if member.top_role >= me.top_role:
        return f"their highest role ({member.top_role.name}) is above mine - drag my bot role higher in Server Settings > Roles"
    return None


def build_loa_nick(current_name):
    """Current name + ' [LOA]', trimmed so it fits Discord's 32-character nickname limit."""
    suffix = f" {LOA_TAG}"
    base = (current_name or "").strip()
    if base.endswith(suffix):
        return base
    room = 32 - len(suffix)
    if len(base) > room:
        base = base[: room - 1].rstrip() + "…"
    return base + suffix


LOA_COLUMNS = (
    "user_id", "reason", "original_nick", "loa_nick", "nick_changed", "started_at", "ends_at",
    "notes", "report_channel_id", "report_message_id", "rank_role_id", "reminded",
)


def get_loa(guild_id, user_id):
    row = db.execute(
        f"SELECT {', '.join(LOA_COLUMNS)} FROM loa WHERE guild_id=? AND user_id=?", (guild_id, user_id)
    ).fetchone()
    return dict(zip(LOA_COLUMNS, row)) if row else None


def _loa_when(ts):
    return f"<t:{int(ts)}:F>  ·  <t:{int(ts)}:R>"


def _safe_text(text, limit=1024):
    return discord.utils.escape_markdown(discord.utils.escape_mentions(str(text or "")))[:limit]


def build_loa_report_embed(member, rec, *, ended_at=None, ended_by_text=None, nick_text=None):
    """One embed used for the live report AND (edited in place) for the ended report."""
    active = ended_at is None
    uid = rec["user_id"]
    mention = member.mention if member is not None else f"<@{uid}>"
    embed = discord.Embed(
        title="GALAXY  /  LEAVE OF ABSENCE",
        description=(f"{mention} is on leave of absence." if active
                     else f"{mention} is back from their leave of absence."),
        color=GALAXY_ACCENT if active else SUCCESS_COLOR,
        timestamp=discord.utils.utcnow(),
    )
    if member is not None:
        embed.set_thumbnail(url=member.display_avatar.url)
    embed.add_field(name="Staff member", value=f"{mention}\n`{uid}`", inline=True)
    rank = f"<@&{rec['rank_role_id']}>" if rec.get("rank_role_id") else "Unknown"
    embed.add_field(name="Rank", value=rank, inline=True)
    embed.add_field(name="Status", value="🟣 **On LOA**" if active else "🟢 **Ended**", inline=True)
    embed.add_field(name="Started", value=_loa_when(rec["started_at"]), inline=False)
    if active:
        if rec.get("ends_at"):
            total = fmt_remaining(rec["ends_at"] - rec["started_at"])
            embed.add_field(name="Returning", value=f"{_loa_when(rec['ends_at'])}\n*(total length: {total})*", inline=False)
        else:
            embed.add_field(name="Returning", value="No set date. Back when they use `+loaend`.", inline=False)
    else:
        embed.add_field(
            name="Ended",
            value=f"{_loa_when(ended_at)}\nAway for **{fmt_remaining(max(0, ended_at - rec['started_at']))}** · ended by {ended_by_text}",
            inline=False,
        )
    embed.add_field(name="Reason", value=_safe_text(rec["reason"]) or "—", inline=False)
    if rec.get("notes"):
        embed.add_field(name="Handoff notes", value=_safe_text(rec["notes"]), inline=False)
    if nick_text is None:
        nick_text = f"`{rec['loa_nick']}`" if rec.get("nick_changed") else "Not changed"
    embed.add_field(name="Nickname", value=nick_text, inline=False)
    embed.set_footer(text="GALAXY  ·  LOA REPORTS" + ("" if active else "  ·  closed"))
    return embed


async def _edit_loa_report(guild, rec, embed, view):
    """Edit the report message in place. Returns True if it worked."""
    channel_id, message_id = rec.get("report_channel_id"), rec.get("report_message_id")
    if not channel_id or not message_id:
        return False
    channel = await fetch_guild_text_channel(guild, int(channel_id))
    if channel is None:
        return False
    try:
        msg = await channel.fetch_message(int(message_id))
        await msg.edit(embed=embed, view=view, allowed_mentions=discord.AllowedMentions.none())
        return True
    except (discord.NotFound, discord.Forbidden, discord.HTTPException):
        return False


async def _post_loa_report(guild, embed, view=None):
    """Post a new report. Returns the sent message or None."""
    channel = await fetch_guild_text_channel(guild, LOA_CHANNEL_ID)
    if channel is None or not hasattr(channel, "send"):
        logger.warning("LOA channel %s is unavailable in guild %s", LOA_CHANNEL_ID, guild.id)
        return None
    try:
        return await channel.send(embed=embed, view=view, allowed_mentions=discord.AllowedMentions.none())
    except (discord.Forbidden, discord.HTTPException):
        logger.exception("Could not post LOA report in channel %s", LOA_CHANNEL_ID)
        return None


async def _dm_member(member, embed):
    if member is None:
        return
    try:
        await member.send(embed=embed)
    except (discord.Forbidden, discord.HTTPException):
        pass


async def _loa_role(guild, member, add):
    if not LOA_ROLE_ID or member is None:
        return
    role = guild.get_role(LOA_ROLE_ID)
    if role is None:
        return
    try:
        if add:
            await member.add_roles(role, reason="Leave of absence")
        else:
            await member.remove_roles(role, reason="Leave of absence ended")
    except (discord.Forbidden, discord.HTTPException):
        logger.warning("Could not update the LOA role for %s", member.id)


async def _fetch_member(guild, user_id):
    member = guild.get_member(user_id)
    if member is None:
        try:
            member = await guild.fetch_member(user_id)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            member = None
    return member


# -- start / extend / end -----------------------------------------------------
async def start_loa(guild, member, seconds, reason, notes=None):
    """Put a staff member on LOA. Returns (ok, embed_or_text)."""
    if get_loa(guild.id, member.id):
        return False, f"You're already on LOA. Use `{PREFIX}loaend` when you're back, or `{PREFIX}loaextend <time>` to add time."
    reason = (reason or "").strip()[:500]
    notes = (notes or "").strip()[:500] or None
    if not reason:
        return False, "A reason is required."

    original_nick = member.nick
    new_nick = build_loa_nick(member.display_name)
    nick_changed = False
    nick_block = None
    try:
        await member.edit(nick=new_nick, reason="Leave of absence")
        nick_changed = True
    except (discord.Forbidden, discord.HTTPException):
        nick_block = nick_edit_blocker(guild, member) or "check my Manage Nicknames permission and role order"
    await _loa_role(guild, member, True)

    now = time.time()
    ends_at = now + seconds if seconds else None
    reminded = 0 if (seconds and seconds >= LOA_REMINDER_MIN_TOTAL) else 1
    db.execute(
        "INSERT OR REPLACE INTO loa(guild_id,user_id,reason,original_nick,loa_nick,nick_changed,started_at,ends_at,"
        "notes,rank_role_id,reminded) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (guild.id, member.id, reason, original_nick, new_nick if nick_changed else None, int(nick_changed),
         now, ends_at, notes, member.top_role.id, reminded),
    )
    db.commit()

    rec = get_loa(guild.id, member.id)
    nick_text = f"`{new_nick}`" if nick_changed else f"Couldn't change it ({nick_block})."
    msg = await _post_loa_report(guild, build_loa_report_embed(member, rec, nick_text=nick_text), LoaReportView())
    if msg is not None:
        db.execute(
            "UPDATE loa SET report_channel_id=?, report_message_id=? WHERE guild_id=? AND user_id=?",
            (msg.channel.id, msg.id, guild.id, member.id),
        )
        db.commit()

    confirm = discord.Embed(
        title="GALAXY  /  LOA STARTED",
        description=(
            f"{member.mention} you're now on leave of absence.\n\n"
            + (f"**Returning:** {discord.utils.format_dt(discord.utils.utcnow() + timedelta(seconds=seconds), style='F')} "
               f"({discord.utils.format_dt(discord.utils.utcnow() + timedelta(seconds=seconds), style='R')})\n"
               if seconds else f"**Returning:** when you use `{PREFIX}loaend`\n")
            + f"**Nickname:** {'tagged with ' + LOA_TAG if nick_changed else 'unchanged (' + str(nick_block) + ')'}\n"
            + ("**Report:** sent to the LOA channel. Use its buttons to extend or end your LOA."
               if msg is not None else "⚠️ I couldn't post in the LOA channel. Check my access to it.")
        ),
        color=SUCCESS_COLOR,
        timestamp=discord.utils.utcnow(),
    )
    confirm.set_footer(text="GALAXY  ·  LOA REPORTS")
    asyncio.create_task(send_mod_log(
        guild,
        f"🏖️ **LOA started**\nStaff: {member} (`{member.id}`)\nUntil: "
        + (f"<t:{int(ends_at)}:F>" if ends_at else "further notice") + f"\nReason: {reason}",
    ))
    return True, confirm


async def extend_loa(guild, user_id, add_seconds, by):
    """Add time to an LOA (or give an open-ended one a return date). Returns (ok, text)."""
    rec = get_loa(guild.id, user_id)
    if not rec:
        return False, "That person isn't on LOA."
    if add_seconds < LOA_MIN_SECONDS:
        return False, "Add at least **1 hour**."
    now = time.time()
    base = rec["ends_at"] if rec["ends_at"] and rec["ends_at"] > now else now
    new_end = base + add_seconds
    if new_end - now > LOA_MAX_SECONDS:
        return False, "An LOA can't run more than **90 days** from now."
    reminded = 0 if (new_end - now) > LOA_REMINDER_SECONDS + 120 else 1
    db.execute(
        "UPDATE loa SET ends_at=?, reminded=? WHERE guild_id=? AND user_id=?",
        (new_end, reminded, guild.id, user_id),
    )
    db.commit()
    rec = get_loa(guild.id, user_id)
    member = await _fetch_member(guild, user_id)
    embed = build_loa_report_embed(member, rec)
    if not await _edit_loa_report(guild, rec, embed, LoaReportView()):
        msg = await _post_loa_report(guild, embed, LoaReportView())
        if msg is not None:
            db.execute("UPDATE loa SET report_channel_id=?, report_message_id=? WHERE guild_id=? AND user_id=?",
                       (msg.channel.id, msg.id, guild.id, user_id))
            db.commit()
    asyncio.create_task(send_mod_log(
        guild, f"⏳ **LOA extended**\nStaff: <@{user_id}> (`{user_id}`)\nBy: {by} (`{by.id}`)\nNew return: <t:{int(new_end)}:F>",
    ))
    return True, f"LOA extended. New return: <t:{int(new_end)}:F> (<t:{int(new_end)}:R>)."


async def finish_loa(guild, user_id, *, ended_by=None, auto=False):
    """End an LOA: restore the nickname, update the report in place, DM the member. False if not on LOA."""
    rec = get_loa(guild.id, user_id)
    if not rec:
        return False
    db.execute("DELETE FROM loa WHERE guild_id=? AND user_id=?", (guild.id, user_id))
    now = time.time()
    db.execute(
        "INSERT INTO loa_history(guild_id,user_id,reason,started_at,ended_at,auto) VALUES(?,?,?,?,?,?)",
        (guild.id, user_id, rec["reason"], rec["started_at"], now, int(auto)),
    )
    db.commit()

    member = await _fetch_member(guild, user_id)
    nick_note = "Member is no longer in the server."
    if member is not None:
        nick_note = "Nickname was not changed."
        if rec["nick_changed"]:
            suffix = f" {LOA_TAG}"
            current = member.nick
            new_nick, should_edit = None, False
            if current == rec["loa_nick"]:
                new_nick, should_edit = rec["original_nick"], True
            elif current and current.endswith(suffix):
                new_nick, should_edit = (current[: -len(suffix)].rstrip() or None), True
            if should_edit:
                try:
                    await member.edit(nick=new_nick, reason="Leave of absence ended")
                    nick_note = "Nickname restored."
                except (discord.Forbidden, discord.HTTPException):
                    nick_note = "Couldn't restore the nickname (check my permissions and role order)."
            else:
                nick_note = "Nickname was changed manually, so I left it alone."
        await _loa_role(guild, member, False)

    if auto:
        who = "automatically (return date reached)"
    elif ended_by is not None and ended_by.id == user_id:
        who = "themselves"
    else:
        who = ended_by.mention if ended_by is not None else "staff"

    embed = build_loa_report_embed(member, rec, ended_at=now, ended_by_text=who, nick_text=nick_note)
    if not await _edit_loa_report(guild, rec, embed, None):
        await _post_loa_report(guild, embed)

    # Quick stats for the logs: how often / how long they've been away lately.
    since = now - 90 * 86400
    count, total = db.execute(
        "SELECT COUNT(*), COALESCE(SUM(ended_at - started_at), 0) FROM loa_history "
        "WHERE guild_id=? AND user_id=? AND ended_at >= ?", (guild.id, user_id, since),
    ).fetchone()
    asyncio.create_task(send_mod_log(
        guild,
        f"🏁 **LOA ended**\nStaff: <@{user_id}> (`{user_id}`)\nEnded by: {who}\n"
        f"Away: {fmt_remaining(max(0, now - rec['started_at']))}\n"
        f"Last 90 days: **{int(count)}** LOA(s), **{fmt_remaining(total)}** total",
    ))
    if member is not None and (auto or (ended_by is not None and ended_by.id != user_id)):
        dm = build_galaxy_embed(
            f"Your leave of absence in **{discord.utils.escape_markdown(guild.name)}** has ended"
            + (" because your return date was reached." if auto else f" (ended by {ended_by}).")
            + "\nWelcome back!",
            title="GALAXY  /  WELCOME BACK", color=SUCCESS_COLOR, footer="GALAXY  ·  LOA REPORTS",
        )
        await _dm_member(member, dm)
    return True


# -- buttons + forms ------------------------------------------------------------
class LoaExtendModal(discord.ui.Modal, title="Extend LOA"):
    amount = discord.ui.TextInput(
        label="How much time to add?", placeholder="e.g. 1d, 3d, 1w, 1w2d, 36h", required=True, max_length=30,
    )

    def __init__(self, user_id):
        super().__init__()
        self.user_id = user_id

    async def on_submit(self, interaction: discord.Interaction):
        try:
            seconds = parse_loa_duration_exact(str(self.amount))
        except ValueError:
            return await interaction.response.send_message(
                "I couldn't read that time. Try `3d`, `1w` or `1w2d`.", ephemeral=True)
        await interaction.response.defer(ephemeral=True)
        ok, text = await extend_loa(interaction.guild, self.user_id, seconds, interaction.user)
        await interaction.followup.send(("✅ " if ok else "❌ ") + text, ephemeral=True)


class LoaReportView(discord.ui.View):
    """Buttons under every LOA report. Persistent: they keep working after a restart."""

    def __init__(self):
        super().__init__(timeout=None)

    async def _target(self, interaction: discord.Interaction):
        row = db.execute(
            "SELECT user_id FROM loa WHERE guild_id=? AND report_message_id=?",
            (interaction.guild.id, interaction.message.id),
        ).fetchone()
        if not row:
            await interaction.response.send_message("This LOA has already ended.", ephemeral=True)
            return None
        uid = int(row[0])
        user = interaction.user
        allowed = (
            user.id == uid or user.id in SPECIAL_USERS or user.id == interaction.guild.owner_id
            or has_staff_rank(user, 5)
        )
        if not allowed:
            await interaction.response.send_message(
                "Only the person on LOA, or Perm 5+ staff, can use these buttons.", ephemeral=True)
            return None
        return uid

    @discord.ui.button(label="Extend", emoji="⏳", style=discord.ButtonStyle.secondary, custom_id="loa:extend")
    async def extend_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        uid = await self._target(interaction)
        if uid is not None:
            await interaction.response.send_modal(LoaExtendModal(uid))

    @discord.ui.button(label="End LOA", emoji="🏁", style=discord.ButtonStyle.danger, custom_id="loa:end")
    async def end_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        uid = await self._target(interaction)
        if uid is None:
            return
        await interaction.response.defer(ephemeral=True)
        ok = await finish_loa(interaction.guild, uid, ended_by=interaction.user)
        await interaction.followup.send("✅ LOA ended." if ok else "That LOA had already ended.", ephemeral=True)


class LoaRequestModal(discord.ui.Modal, title="Leave of Absence"):
    duration = discord.ui.TextInput(
        label="How long? (blank = until you return)", placeholder="e.g. 3d, 1w, 1w2d, 36h",
        required=False, max_length=30,
    )
    reason = discord.ui.TextInput(
        label="Reason", style=discord.TextStyle.paragraph, placeholder="Why are you going on LOA?",
        required=True, max_length=500,
    )
    notes = discord.ui.TextInput(
        label="Handoff notes (optional)", style=discord.TextStyle.paragraph,
        placeholder="Who covers for you / anything staff should know", required=False, max_length=500,
    )

    async def on_submit(self, interaction: discord.Interaction):
        seconds = None
        raw = str(self.duration).strip()
        if raw:
            try:
                seconds = parse_loa_duration_exact(raw)
            except ValueError:
                return await interaction.response.send_message(
                    "I couldn't read that time. Try `3d`, `1w` or `1w2d`, or leave it blank.", ephemeral=True)
            if not LOA_MIN_SECONDS <= seconds <= LOA_MAX_SECONDS:
                return await interaction.response.send_message(
                    "An LOA has to be between **1 hour and 90 days**.", ephemeral=True)
        await interaction.response.defer(ephemeral=True)
        ok, result = await start_loa(interaction.guild, interaction.user, seconds, str(self.reason), str(self.notes))
        if isinstance(result, discord.Embed):
            await interaction.followup.send(embed=result, ephemeral=True)
        else:
            await interaction.followup.send(result, ephemeral=True)


class LoaRequestView(discord.ui.View):
    """The panel shown by a bare +loa."""

    def __init__(self, author_id):
        super().__init__(timeout=180)
        self.author_id = author_id
        self.message = None

    async def interaction_check(self, interaction: discord.Interaction):
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("This isn't your panel. Run `+loa` yourself.", ephemeral=True)
            return False
        return True

    async def on_timeout(self):
        for child in self.children:
            child.disabled = True
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except (discord.NotFound, discord.HTTPException):
                pass

    @discord.ui.button(label="File my LOA", emoji="🏖️", style=discord.ButtonStyle.primary)
    async def open_form(self, interaction: discord.Interaction, button: discord.ui.Button):
        if get_loa(interaction.guild.id, interaction.user.id):
            return await interaction.response.send_message(
                f"You're already on LOA. Use `{PREFIX}loaend` or the buttons on your report.", ephemeral=True)
        await interaction.response.send_modal(LoaRequestModal())


# -- scheduler (auto-return + reminders) -----------------------------------------
async def loa_scheduler():
    await bot.wait_until_ready()
    while not bot.is_closed():
        try:
            now = time.time()
            for guild_id, user_id in db.execute(
                "SELECT guild_id, user_id FROM loa WHERE ends_at IS NOT NULL AND ends_at <= ?", (now,)
            ).fetchall():
                guild = bot.get_guild(int(guild_id))
                if guild is not None:
                    await finish_loa(guild, int(user_id), auto=True)
            for guild_id, user_id, ends_at in db.execute(
                "SELECT guild_id, user_id, ends_at FROM loa WHERE ends_at IS NOT NULL AND reminded=0 AND ends_at - ? <= ?",
                (now, LOA_REMINDER_SECONDS),
            ).fetchall():
                db.execute("UPDATE loa SET reminded=1 WHERE guild_id=? AND user_id=?", (guild_id, user_id))
                db.commit()
                guild = bot.get_guild(int(guild_id))
                member = await _fetch_member(guild, int(user_id)) if guild else None
                if member is not None:
                    await _dm_member(member, build_galaxy_embed(
                        f"Your leave of absence ends <t:{int(ends_at)}:R> (<t:{int(ends_at)}:F>).\n"
                        f"Need more time? Press **Extend** on your LOA report or use `{PREFIX}loaextend <time>`.",
                        title="GALAXY  /  LOA ENDING SOON", color=WARN_COLOR, footer="GALAXY  ·  LOA REPORTS",
                    ))
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("LOA scheduler pass failed")
        await asyncio.sleep(60)


async def _loa_on_ready():
    if not getattr(bot, "_loa_view_added", False):
        bot.add_view(LoaReportView())   # keeps old report buttons working after restarts
        bot._loa_view_added = True
    task = getattr(bot, "loa_task", None)
    if task is None or task.done():
        bot.loa_task = asyncio.create_task(loa_scheduler())


bot.add_listener(_loa_on_ready, "on_ready")


# People pinging someone on LOA get a short notice (the reason stays private).
_loa_notice_last = {}


async def _loa_mention_listener(message):
    if message.guild is None or message.author.bot or not message.mentions:
        return
    now = time.time()
    notices = []
    for user in message.mentions[:5]:
        if user.id == message.author.id or user.bot:
            continue
        key = (message.channel.id, user.id)
        if now - _loa_notice_last.get(key, 0) < LOA_NOTICE_COOLDOWN:
            continue
        rec = get_loa(message.guild.id, user.id)
        if not rec:
            continue
        _loa_notice_last[key] = now
        back = f"back <t:{int(rec['ends_at'])}:R>" if rec["ends_at"] else "no return date set"
        notices.append(f"**{_safe_text(user.display_name, 60)}** is on leave of absence ({back}).")
    if len(_loa_notice_last) > 500:
        _loa_notice_last.clear()
    if notices:
        try:
            await send_panel(message.channel, "\n".join(notices), title="GALAXY  /  ON LOA", color=WARN_COLOR, delete_after=20)
        except (discord.Forbidden, discord.HTTPException):
            pass


bot.add_listener(_loa_mention_listener, "on_message")


# -- commands ---------------------------------------------------------------------
LOA_USAGE = (
    f"**File an LOA**\n"
    f"`{PREFIX}loa` · opens a form (reason, time, handoff notes)\n"
    f"`{PREFIX}loa 3d family trip` · back automatically in 3 days\n"
    f"`{PREFIX}loa 1w2d exams | Sam covers my tickets` · text after `|` = handoff notes\n"
    f"`{PREFIX}loa school break` · no time = until `{PREFIX}loaend`\n\n"
    f"**Manage it**\n"
    f"`{PREFIX}loaextend 2d` · add time  ·  `{PREFIX}loaend` · come back  ·  `{PREFIX}loalist` · who's away\n"
    f"`{PREFIX}loahistory [@user]` · past LOAs\n\n"
    "Times: `h` hours · `d` days · `w` weeks, and they can be combined (`1w2d`). Min **1 hour**, max **90 days**."
)


@bot.command(name="loa", aliases=["leaveofabsence"])
@commands.guild_only()
@require_perm1()
async def loa_cmd(ctx, *, args: str = None):
    """Go on leave of absence. Run +loa on its own for a form, or +loa [time] <reason> | [notes]."""
    text = (args or "").strip()
    first = text.split(None, 1)[0].lower() if text else ""
    if first in LOA_END_WORDS and len(text.split()) == 1:
        return await _end_own_loa(ctx)
    if first in {"extend", "add"}:
        return await loaextend_cmd(ctx, args=text.split(None, 1)[1] if len(text.split()) > 1 else "")
    if first in {"help", "?"}:
        return await ctx.send(embed=build_galaxy_embed(LOA_USAGE, title="GALAXY  /  LOA", color=GALAXY_COLOR, footer="GALAXY  ·  LOA REPORTS"))

    if get_loa(ctx.guild.id, ctx.author.id):
        return await ctx.send(f"You're already on LOA. Use `{PREFIX}loaend` when you're back, or `{PREFIX}loaextend <time>`.")

    if not text:
        view = LoaRequestView(ctx.author.id)
        view.message = await ctx.send(embed=build_galaxy_embed(
            "Press the button to fill out your leave of absence.\n\n"
            "You'll pick how long you'll be away, give a reason, and can leave handoff notes. "
            f"Prefer typing? `{PREFIX}loa 3d family trip` works too (`{PREFIX}loa help` for more).",
            title="GALAXY  /  LEAVE OF ABSENCE", color=GALAXY_ACCENT, footer="GALAXY  ·  LOA REPORTS",
        ), view=view)
        return

    seconds, rest = split_loa_duration(text)
    reason, _, notes = rest.partition("|")
    reason, notes = reason.strip(), notes.strip()
    if not reason:
        return await ctx.send(embed=build_galaxy_embed(
            "Add a reason too.\nExample: `" + PREFIX + "loa " + (text.split()[0] if seconds else "3d") + " family trip`",
            title="GALAXY  /  LOA", color=WARN_COLOR, footer="GALAXY  ·  LOA REPORTS"))
    if seconds is not None and not LOA_MIN_SECONDS <= seconds <= LOA_MAX_SECONDS:
        return await ctx.send("An LOA has to be between **1 hour and 90 days**.")
    ok, result = await start_loa(ctx.guild, ctx.author, seconds, reason, notes)
    if isinstance(result, discord.Embed):
        await ctx.send(embed=result)
    else:
        await ctx.send(result)


async def _end_own_loa(ctx):
    ok = await finish_loa(ctx.guild, ctx.author.id, ended_by=ctx.author)
    if not ok:
        return await ctx.send("You're not on LOA right now.")
    await ctx.send(embed=build_galaxy_embed(
        f"{ctx.author.mention} welcome back. Your LOA has ended and your nickname was restored.",
        title="GALAXY  /  LOA ENDED", color=SUCCESS_COLOR, footer="GALAXY  ·  LOA REPORTS",
    ))


def _can_manage_other_loa(member):
    return member.id in SPECIAL_USERS or member.id == member.guild.owner_id or has_staff_rank(member, 5)


@bot.command(name="loaend", aliases=["unloa", "loareturn", "endloa"])
@commands.guild_only()
@require_perm1()
async def loaend_cmd(ctx, who: FlexibleMember = None):
    """End your LOA early. Perm 5+ can end someone else's: +loaend @user"""
    if who is None or who.id == ctx.author.id:
        return await _end_own_loa(ctx)
    if not _can_manage_other_loa(ctx.author):
        return await ctx.send("Only Perm 5+ staff can end someone else's LOA.")
    if not await finish_loa(ctx.guild, who.id, ended_by=ctx.author):
        return await ctx.send(f"{who.display_name} isn't on LOA.")
    await ctx.send(embed=build_galaxy_embed(
        f"{who.mention}'s LOA was ended by {ctx.author.mention}.",
        title="GALAXY  /  LOA ENDED", color=SUCCESS_COLOR, footer="GALAXY  ·  LOA REPORTS",
    ))


@bot.command(name="loaextend", aliases=["extendloa", "loaadd"])
@commands.guild_only()
@require_perm1()
async def loaextend_cmd(ctx, *, args: str = ""):
    """Add time to your LOA: +loaextend 2d  (Perm 5+: +loaextend @user 2d)"""
    text = args.strip()
    target_id = ctx.author.id
    found = re.match(r"^(?:<@!?(\d{15,22})>|(\d{15,22}))\s+(.*)$", text, re.S)
    if found:
        target_id = int(found.group(1) or found.group(2))
        text = found.group(3).strip()
    try:
        seconds = parse_loa_duration_exact(text)
    except ValueError:
        return await ctx.send(f"Tell me how much time to add. Example: `{PREFIX}loaextend 2d` (or `1w`, `36h`).")
    if target_id != ctx.author.id and not _can_manage_other_loa(ctx.author):
        return await ctx.send("Only Perm 5+ staff can extend someone else's LOA.")
    ok, result = await extend_loa(ctx.guild, target_id, seconds, ctx.author)
    await ctx.send(("✅ " if ok else "❌ ") + result)


@bot.command(name="loalist", aliases=["loas", "onloa"])
@commands.guild_only()
@require_perm1()
async def loalist_cmd(ctx):
    """Everyone currently on LOA, soonest return first."""
    rows = db.execute(
        "SELECT user_id, reason, started_at, ends_at FROM loa WHERE guild_id=? "
        "ORDER BY ends_at IS NULL, ends_at ASC, started_at ASC",
        (ctx.guild.id,),
    ).fetchall()
    embed = discord.Embed(title="GALAXY  /  ACTIVE LOAS", color=GALAXY_ACCENT, timestamp=discord.utils.utcnow())
    if not rows:
        embed.description = "Nobody is on leave of absence right now. 🎉"
    else:
        lines = []
        for user_id, reason, started_at, ends_at in rows:
            back = f"back <t:{int(ends_at)}:R>" if ends_at else "no return date"
            lines.append(f"<@{user_id}> · since <t:{int(started_at)}:R> · **{back}**\n┗ {_safe_text(reason, 120)}")
        embed.description = "\n\n".join(lines)[:4000]
    embed.set_footer(text=f"GALAXY  ·  {len(rows)} on LOA")
    await ctx.send(embed=embed)


@bot.command(name="loahistory", aliases=["loalog", "loastats"])
@commands.guild_only()
@require_perm1()
async def loahistory_cmd(ctx, who: FlexibleMember = None):
    """Past LOAs for you (or someone else)."""
    target = who or ctx.author
    now = time.time()
    rows = db.execute(
        "SELECT reason, started_at, ended_at, auto FROM loa_history WHERE guild_id=? AND user_id=? "
        "ORDER BY id DESC LIMIT 10", (ctx.guild.id, target.id),
    ).fetchall()
    count, total = db.execute(
        "SELECT COUNT(*), COALESCE(SUM(ended_at - started_at), 0) FROM loa_history "
        "WHERE guild_id=? AND user_id=? AND ended_at >= ?", (ctx.guild.id, target.id, now - 90 * 86400),
    ).fetchone()
    current = get_loa(ctx.guild.id, target.id)
    embed = discord.Embed(title="GALAXY  /  LOA HISTORY", color=GALAXY_ACCENT, timestamp=discord.utils.utcnow())
    embed.set_author(name=target.display_name, icon_url=target.display_avatar.url)
    embed.description = f"{target.mention} · `{target.id}`"
    embed.add_field(name="Last 90 days", value=f"**{int(count)}** LOA(s) · **{fmt_remaining(total)}** away", inline=True)
    embed.add_field(
        name="Right now",
        value=(f"On LOA" + (f", back <t:{int(current['ends_at'])}:R>" if current["ends_at"] else ", no return date")) if current else "Not on LOA",
        inline=True,
    )
    if rows:
        lines = [
            f"<t:{int(s)}:d> → <t:{int(e)}:d> · **{fmt_remaining(e - s)}**{' · auto' if a else ''}\n┗ {_safe_text(r, 100)}"
            for r, s, e, a in rows
        ]
        embed.add_field(name="Recent LOAs", value="\n".join(lines)[:1024], inline=False)
    else:
        embed.add_field(name="Recent LOAs", value="No finished LOAs on record.", inline=False)
    embed.set_footer(text="GALAXY  ·  LOA REPORTS")
    await ctx.send(embed=embed)


@bot.tree.command(name="loa", description="Staff only: go on leave of absence.")
@discord.app_commands.guild_only()
@discord.app_commands.describe(
    reason="Why you're going on LOA",
    duration="How long, e.g. 3d, 1w, 1w2d (leave empty = until you return)",
    notes="Handoff notes: who covers you, anything staff should know",
)
async def loa_slash(interaction: discord.Interaction, reason: str, duration: str = None, notes: str = None):
    if not isinstance(interaction.user, discord.Member) or not has_perm1(interaction.user):
        return await interaction.response.send_message("Staff only.", ephemeral=True)
    seconds = None
    if duration and duration.strip():
        try:
            seconds = parse_loa_duration_exact(duration)
        except ValueError:
            return await interaction.response.send_message("I couldn't read that time. Try `3d`, `1w` or `1w2d`.", ephemeral=True)
        if not LOA_MIN_SECONDS <= seconds <= LOA_MAX_SECONDS:
            return await interaction.response.send_message("An LOA has to be between **1 hour and 90 days**.", ephemeral=True)
    await interaction.response.defer(ephemeral=True)
    ok, result = await start_loa(interaction.guild, interaction.user, seconds, reason, notes)
    if isinstance(result, discord.Embed):
        await interaction.followup.send(embed=result, ephemeral=True)
    else:
        await interaction.followup.send(result, ephemeral=True)


# --------------------------- MESSAGE LOGS ----------------------------------
def _clip(text, limit):
    text = (text or "").strip()
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _msglog_store(message, kind, before_text, after_text):
    cutoff = time.time() - MSGLOG_KEEP_DAYS * 86400
    db.execute("DELETE FROM message_logs WHERE created_at < ?", (cutoff,))
    db.execute(
        "INSERT INTO message_logs(guild_id,channel_id,user_id,message_id,kind,before_text,after_text,created_at) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (message.guild.id, message.channel.id, message.author.id, message.id, kind,
         before_text, after_text, time.time()),
    )
    db.commit()


async def _post_message_log(guild, embed):
    channel = await fetch_guild_text_channel(guild, MESSAGE_LOG_CHANNEL_ID)
    if channel is None or not hasattr(channel, "send"):
        logger.warning("Message logs channel %s is unavailable in guild %s", MESSAGE_LOG_CHANNEL_ID, guild.id)
        return
    try:
        await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
    except (discord.Forbidden, discord.HTTPException):
        logger.exception("Could not post to the message logs channel")


async def log_deleted_message(message, *, post=True):
    """Save a deleted message and (unless it came from +clear) post it to the message logs channel."""
    if not message.guild or message.author.bot or message.channel.id == MESSAGE_LOG_CHANNEL_ID:
        return
    attachments = [a.url for a in message.attachments[:4]]
    if not (message.content or "").strip() and not attachments:
        return
    stored = (message.content or "").strip()
    if attachments:
        stored = (stored + "\n" + "\n".join(attachments)).strip()
    _msglog_store(message, "delete", stored, None)
    if not post:
        return
    embed = discord.Embed(
        title="GALAXY  /  MESSAGE DELETED",
        description=discord.utils.escape_mentions(_clip(message.content, 3500)) or "*No text (attachment only).*",
        color=ERROR_COLOR,
        timestamp=discord.utils.utcnow(),
    )
    embed.set_author(name=str(message.author), icon_url=message.author.display_avatar.url)
    embed.add_field(name="Author", value=f"{message.author.mention}\n`{message.author.id}`", inline=True)
    embed.add_field(name="Channel", value=message.channel.mention, inline=True)
    embed.add_field(name="Sent", value=discord.utils.format_dt(message.created_at, style="R"), inline=True)
    if attachments:
        embed.add_field(name="Attachments", value="\n".join(attachments)[:1024], inline=False)
    embed.set_footer(text="GALAXY  ·  MESSAGE LOGS")
    await _post_message_log(message.guild, embed)


async def log_edited_message(before, after):
    if not after.guild or after.author.bot or after.channel.id == MESSAGE_LOG_CHANNEL_ID:
        return
    old, new = (before.content or "").strip(), (after.content or "").strip()
    if old == new:
        return
    _msglog_store(after, "edit", old, new)
    embed = discord.Embed(
        title="GALAXY  /  MESSAGE EDITED",
        color=GALAXY_ACCENT,
        timestamp=discord.utils.utcnow(),
    )
    embed.set_author(name=str(after.author), icon_url=after.author.display_avatar.url)
    embed.add_field(name="Before", value=discord.utils.escape_mentions(_clip(old, 1000)) or "*empty*", inline=False)
    embed.add_field(name="After", value=discord.utils.escape_mentions(_clip(new, 1000)) or "*empty*", inline=False)
    embed.add_field(name="Author", value=f"{after.author.mention}\n`{after.author.id}`", inline=True)
    embed.add_field(name="Channel", value=after.channel.mention, inline=True)
    embed.add_field(name="Jump", value=f"[Open message]({after.jump_url})", inline=True)
    embed.set_footer(text="GALAXY  ·  MESSAGE LOGS")
    await _post_message_log(after.guild, embed)


def build_msglogs_embed(guild, user_id=None, count=10):
    count = max(1, min(int(count), 25))
    query = "SELECT kind, user_id, channel_id, before_text, after_text, created_at FROM message_logs WHERE guild_id=?"
    params = [guild.id]
    if user_id is not None:
        query += " AND user_id=?"
        params.append(user_id)
    query += " ORDER BY id DESC LIMIT ?"
    params.append(count)
    rows = db.execute(query, params).fetchall()

    embed = discord.Embed(title="GALAXY  /  MESSAGE LOGS", color=GALAXY_ACCENT, timestamp=discord.utils.utcnow())
    scope = f"<@{user_id}>" if user_id is not None else "the whole server"
    if not rows:
        embed.description = f"No logged deletes or edits for {scope} in the last {MSGLOG_KEEP_DAYS} days."
    else:
        lines, used = [], 0
        for kind, uid, channel_id, before_text, after_text, created_at in rows:
            def flat(value):
                return discord.utils.escape_mentions(_clip(" ".join((value or "").split()), 200)).replace("`", "'")
            if kind == "edit":
                body = f"✏️ **Edited** · <t:{int(created_at)}:R> · <@{uid}> · <#{channel_id}>\n> `{flat(before_text)}` → `{flat(after_text)}`"
            else:
                body = f"🗑️ **Deleted** · <t:{int(created_at)}:R> · <@{uid}> · <#{channel_id}>\n> {flat(before_text) or '*empty*'}"
            if used + len(body) > 3900:
                break
            lines.append(body)
            used += len(body) + 2
        embed.description = "\n\n".join(lines)
    embed.set_footer(text=f"GALAXY  ·  {len(rows)} shown for {('user' if user_id else 'server')}  ·  only you can see this")
    return embed


@bot.tree.command(name="msglogs", description="Staff only: see recent deleted/edited messages (only you can see it).")
@discord.app_commands.guild_only()
@discord.app_commands.describe(user="Only show this member's messages", count="How many entries (1-25)")
async def msglogs_slash(interaction: discord.Interaction, user: discord.User = None, count: int = 10):
    if not isinstance(interaction.user, discord.Member) or not has_perm1(interaction.user):
        return await interaction.response.send_message("Staff only.", ephemeral=True)
    await interaction.response.send_message(
        embed=build_msglogs_embed(interaction.guild, user.id if user else None, count),
        ephemeral=True,
    )


@bot.command(name="msglogs", aliases=["messagelogs", "mlogs"])
@commands.guild_only()
@require_perm1()
async def msglogs_cmd(ctx, *, args: str = ""):
    """+msglogs [@user] [count]. The command is deleted and the result is DMed to you only."""
    user_id, count = None, 10
    for token in args.split():
        found = re.fullmatch(r"<@!?(\d{15,22})>|(\d{15,22})", token)
        if found:
            user_id = int(found.group(1) or found.group(2))
        elif token.isdigit():
            count = int(token)
    embed = build_msglogs_embed(ctx.guild, user_id, count)
    try:
        await ctx.message.delete()
    except (discord.Forbidden, discord.NotFound, discord.HTTPException):
        pass
    try:
        await ctx.author.send(embed=embed)
    except (discord.Forbidden, discord.HTTPException):
        await ctx.send(
            f"{ctx.author.mention} I couldn't DM you. Open your DMs or use `/msglogs` (only you can see it).",
            delete_after=10,
        )



# #############################################################################
# PART 10: EXTRA COMMANDS
#
#  Staff notes      +note @user <text>   +notes @user (DMed to you)   +delnote <id> (Perm 2+)
#  +stafflist       Staff team by permission level, with an LOA marker (Perm 1+)
#  +profile         Wallet, bank, rank and every cooldown in one panel (everyone)
#  +cooldowns       Just the cooldown timers (everyone)
#  +rps             Rock paper scissors, optionally for coins (everyone)
#  +inrole <role>   Who has a role (Perm 1+)
#  +channelinfo     Details about a channel (Perm 1+)
#  +bllist          Everyone on the blacklist (Perm 4+)
#  +announce        Post a clean announcement panel in any channel (Perm 5+)
# #############################################################################
MEMBER_ALLOWED_COMMANDS.update({"profile", "wallet", "stats", "cooldowns", "cooldown", "cd", "rps", "rockpaperscissors"})
AUTO_DELETE_COMMANDS.update({"note", "notes", "delnote", "announce"})

db.execute("""CREATE TABLE IF NOT EXISTS staff_notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    author_id INTEGER NOT NULL,
    note TEXT NOT NULL,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
)""")
db.execute("CREATE INDEX IF NOT EXISTS idx_staff_notes_lookup ON staff_notes(guild_id, user_id)")
db.commit()


def _db_time_label(raw):
    """SQLite 'YYYY-MM-DD HH:MM:SS' (UTC) -> Discord timestamp text."""
    try:
        ts = int(datetime.strptime(str(raw), "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp())
        return f"<t:{ts}:d>"
    except (TypeError, ValueError):
        return f"`{raw}`"


# ------------------------------ STAFF NOTES --------------------------------
@bot.command(name="note", aliases=["addnote"])
@commands.guild_only()
@require_perm1()
async def note_cmd(ctx, member: FlexibleMember, *, text: str):
    """Save a private staff note about someone. +note @user <text>"""
    text = text.strip()[:900]
    if not text:
        return await ctx.send(f"Write the note too. Example: `{PREFIX}note @user keeps arguing about the rules`")
    cursor = db.execute(
        "INSERT INTO staff_notes(guild_id,user_id,author_id,note) VALUES(?,?,?,?)",
        (ctx.guild.id, member.id, ctx.author.id, text),
    )
    db.commit()
    count = db.execute(
        "SELECT COUNT(*) FROM staff_notes WHERE guild_id=? AND user_id=?", (ctx.guild.id, member.id)
    ).fetchone()[0]
    await ctx.send(embed=build_galaxy_embed(
        f"📝 Note **#{cursor.lastrowid}** saved for {member.mention}. They now have **{count}** note(s).\n"
        f"Read them with `{PREFIX}notes @user` (sent to your DMs).",
        title="GALAXY  /  NOTE SAVED", color=SUCCESS_COLOR, footer="GALAXY  ·  STAFF NOTES",
    ), delete_after=12)
    asyncio.create_task(send_mod_log(
        ctx.guild,
        f"📝 **Staff note #{cursor.lastrowid}**\nAbout: {member} (`{member.id}`)\nBy: {ctx.author} (`{ctx.author.id}`)\nNote: {text}",
    ))


@bot.command(name="notes", aliases=["viewnotes", "shownotes"])
@commands.guild_only()
@require_perm1()
async def notes_cmd(ctx, member: FlexibleMember):
    """Read the staff notes about someone. The result is DMed to you only."""
    rows = db.execute(
        "SELECT id, author_id, note, created_at FROM staff_notes WHERE guild_id=? AND user_id=? ORDER BY id DESC LIMIT 15",
        (ctx.guild.id, member.id),
    ).fetchall()
    embed = discord.Embed(title="GALAXY  /  STAFF NOTES", color=GALAXY_ACCENT, timestamp=discord.utils.utcnow())
    embed.set_author(name=str(member), icon_url=member.display_avatar.url)
    embed.description = f"{member.mention} · `{member.id}`"
    if not rows:
        embed.add_field(name="Notes", value="No staff notes on file.", inline=False)
    else:
        lines, used = [], 0
        for note_id, author_id, note, created_at in rows:
            block = (f"**#{note_id}** · {_db_time_label(created_at)} · <@{author_id}>\n"
                     f"> {discord.utils.escape_mentions(note)}")
            if used + len(block) > 3700:
                break
            lines.append(block)
            used += len(block) + 2
        embed.description += "\n\n" + "\n\n".join(lines)
    embed.set_footer(text=f"GALAXY  ·  {len(rows)} shown  ·  only you can see this")
    try:
        await ctx.author.send(embed=embed)
    except (discord.Forbidden, discord.HTTPException):
        await ctx.send(f"{ctx.author.mention} I couldn't DM you. Open your DMs so I can send the notes privately.", delete_after=10)


@bot.command(name="delnote", aliases=["removenote"])
@commands.guild_only()
@require_staff_rank(2)
async def delnote_cmd(ctx, note_id: int):
    """Delete a staff note by its number (Perm 2+)."""
    row = db.execute(
        "SELECT user_id, note FROM staff_notes WHERE guild_id=? AND id=?", (ctx.guild.id, note_id)
    ).fetchone()
    if not row:
        return await ctx.send("I couldn't find a note with that number.", delete_after=10)
    db.execute("DELETE FROM staff_notes WHERE guild_id=? AND id=?", (ctx.guild.id, note_id))
    db.commit()
    await ctx.send(f"🗑️ Deleted note **#{note_id}** about <@{row[0]}>.", delete_after=10)
    asyncio.create_task(send_mod_log(
        ctx.guild,
        f"🗑️ **Staff note deleted**\nNote: #{note_id} about <@{row[0]}> (`{row[0]}`)\nBy: {ctx.author} (`{ctx.author.id}`)\nWas: {row[1]}",
    ))


# ------------------------------ STAFF LIST ---------------------------------
STAFF_LEVEL_LABELS = {
    6: "OWNERSHIP", 5: "LEADERSHIP", 4: "SENIOR ADMINISTRATION",
    3: "ADMINISTRATION", 2: "SENIOR MODERATION", 1: "MODERATION",
}


@bot.command(name="stafflist", aliases=["staffteam", "staff"])
@commands.guild_only()
@require_perm1()
async def stafflist_cmd(ctx):
    """The whole staff team by permission level. 🏖️ = on LOA."""
    on_loa = {int(r[0]) for r in db.execute("SELECT user_id FROM loa WHERE guild_id=?", (ctx.guild.id,)).fetchall()}
    by_level = {level: [] for level in STAFF_LEVEL_LABELS}
    for m in ctx.guild.members:
        if m.bot:
            continue
        # No staff role = not on the list, even if they still hold a leftover rank role.
        if not any(r.id == STAFF_TEAM_ROLE_ID for r in m.roles):
            continue
        rank = max((ROLE_RANK.get(r.id, 0) for r in m.roles), default=0)
        if rank:
            by_level[rank].append(m)

    total = sum(len(v) for v in by_level.values())
    away = sum(1 for v in by_level.values() for m in v if m.id in on_loa)
    embed = discord.Embed(
        title="GALAXY  /  STAFF TEAM",
        description=f"**{total}** staff members · **{away}** on LOA 🏖️",
        color=GALAXY_ACCENT, timestamp=discord.utils.utcnow(),
    )
    for level in sorted(STAFF_LEVEL_LABELS, reverse=True):
        members = sorted(by_level[level], key=lambda m: m.display_name.casefold())
        if not members:
            continue
        shown, used = [], 0
        for m in members:
            piece = m.mention + (" 🏖️" if m.id in on_loa else "")
            if used + len(piece) + 3 > 930:
                break
            shown.append(piece)
            used += len(piece) + 3
        extra = len(members) - len(shown)
        value = " · ".join(shown) + (f"\n*+{extra} more*" if extra > 0 else "")
        embed.add_field(name=f"PERM {level}  /  {STAFF_LEVEL_LABELS[level]}  ({len(members)})", value=value, inline=False)
    embed.set_footer(text="GALAXY  ·  STAFF TEAM")
    await ctx.send(embed=embed)


# ------------------------- PROFILE / COOLDOWNS ------------------------------
def _cooldown_lines(guild_id, user_id):
    now = datetime.now(timezone.utc)
    daily_left = 0.0
    row = db.execute("SELECT last_daily FROM galaxy_coins WHERE guild_id=? AND user_id=?", (guild_id, user_id)).fetchone()
    if row and row[0]:
        try:
            last = datetime.fromisoformat(str(row[0]).strip().replace(" ", "T", 1))
            if last.tzinfo is None:
                last = last.replace(tzinfo=timezone.utc)
            daily_left = max(0.0, 86400 - (now - last).total_seconds())
        except (ValueError, TypeError):
            daily_left = 0.0
    work_left = cooldown_remaining(guild_id, user_id, "work", WORK_COOLDOWN_SECONDS)
    weekly_left = cooldown_remaining(guild_id, user_id, "weekly", WEEKLY_COOLDOWN_SECONDS)
    day = now.strftime("%Y-%m-%d")
    used = db.execute(
        "SELECT attempts FROM rob_log WHERE guild_id=? AND user_id=? AND day=?", (guild_id, user_id, day)
    ).fetchone()
    rob_left = max(0, ROB_DAILY_LIMIT - (int(used[0]) if used else 0))

    def line(label, command, left):
        return f"✅ **{label}** · ready (`{PREFIX}{command}`)" if left <= 0 else f"⏳ **{label}** · {fmt_remaining(left)}"

    return [
        line("Daily", "daily", daily_left),
        line("Work", "work", work_left),
        line("Weekly", "weekly", weekly_left),
        f"🦹 **Rob attempts** · {rob_left}/{ROB_DAILY_LIMIT} left today",
    ]


@bot.command(name="profile", aliases=["wallet", "stats"])
@commands.guild_only()
async def profile_cmd(ctx, member: FlexibleMember = None):
    """Wallet, bank, rank and cooldowns. +profile [@user]"""
    member = member or ctx.author
    wallet = get_coin_balance(ctx.guild.id, member.id)
    bank = get_bank_balance(ctx.guild.id, member.id)
    if wallet > 0:
        ahead = db.execute(
            "SELECT COUNT(*) FROM galaxy_coins WHERE guild_id=? AND (balance > ? OR (balance=? AND user_id<?))",
            (ctx.guild.id, wallet, wallet, member.id),
        ).fetchone()[0]
        rank_text = f"#{int(ahead) + 1}"
    else:
        rank_text = "Unranked"
    staff_rank = effective_staff_rank(member)
    embed = discord.Embed(title="GALAXY  /  PROFILE", color=GALAXY_ACCENT, timestamp=discord.utils.utcnow())
    embed.set_author(name=member.display_name, icon_url=member.display_avatar.url)
    embed.description = f"{member.mention}" + (f" · Staff Perm **{staff_rank}**" if staff_rank else "")
    embed.add_field(name="Wallet", value=f"**{wallet:,}**", inline=True)
    embed.add_field(name="Bank", value=f"**{bank:,}**", inline=True)
    embed.add_field(name="Net worth", value=f"**{clamp_coins(wallet + bank):,}**", inline=True)
    embed.add_field(name="Wallet rank", value=f"**{rank_text}**", inline=True)
    if member.joined_at:
        embed.add_field(name="Joined", value=discord.utils.format_dt(member.joined_at, style="R"), inline=True)
    embed.add_field(name="Cooldowns", value="\n".join(_cooldown_lines(ctx.guild.id, member.id)), inline=False)
    embed.set_footer(text="GALAXY  ·  PROFILE")
    coin_file = apply_galaxy_coin_icon(embed)
    if coin_file:
        await ctx.send(embed=embed, file=coin_file)
    else:
        embed.set_thumbnail(url=member.display_avatar.url)
        await ctx.send(embed=embed)


@bot.command(name="cooldowns", aliases=["cooldown", "cd"])
@commands.guild_only()
async def cooldowns_cmd(ctx):
    """Your daily / work / weekly / rob timers."""
    await ctx.send(embed=build_galaxy_embed(
        "\n".join(_cooldown_lines(ctx.guild.id, ctx.author.id)),
        title="GALAXY  /  COOLDOWNS", color=GALAXY_ACCENT, footer="GALAXY  ·  COINS",
    ))


# ---------------------------------- RPS -------------------------------------
RPS_EMOJI = {"rock": "🪨", "paper": "📄", "scissors": "✂️"}
RPS_ALIASES = {
    "r": "rock", "rock": "rock", "p": "paper", "paper": "paper",
    "s": "scissors", "scissor": "scissors", "scissors": "scissors",
}
RPS_BEATS = {"rock": "scissors", "paper": "rock", "scissors": "paper"}


@bot.command(name="rps", aliases=["rockpaperscissors"])
@commands.guild_only()
@commands.cooldown(1, 3, commands.BucketType.user)
async def rps_cmd(ctx, choice: str, bet: str = None):
    """Rock paper scissors vs the bot. +rps rock  ·  +rps paper 500 (win = 2x)"""
    pick = RPS_ALIASES.get(choice.strip().lower())
    if pick is None:
        return await ctx.send(f"Pick **rock**, **paper** or **scissors**. Example: `{PREFIX}rps rock` or `{PREFIX}rps paper 500`.")
    stake = 0
    if bet is not None:
        stake = await _take_bet(ctx, bet)
        if stake is None:
            return
    bot_pick = random.choice(list(RPS_EMOJI))
    head = f"You: {RPS_EMOJI[pick]} **{pick}**  ·  Me: {RPS_EMOJI[bot_pick]} **{bot_pick}**"
    if pick == bot_pick:
        outcome, color = "**Draw!**", WARN_COLOR
        if stake:
            change_coins(ctx.guild.id, ctx.author.id, stake)
            outcome += " Your bet was returned."
    elif RPS_BEATS[pick] == bot_pick:
        outcome, color = "**You win!**", SUCCESS_COLOR
        if stake:
            payout = _payout(stake, 2)
            change_coins(ctx.guild.id, ctx.author.id, payout)
            outcome += f" **+{payout - stake:,}** Galaxy Coins"
    else:
        outcome, color = "**I win.**", ERROR_COLOR
        if stake:
            outcome += f" You lost **-{stake:,}** Galaxy Coins."
    text = f"{head}\n\n{outcome}"
    if stake:
        text += f"\nBalance: **{get_coin_balance(ctx.guild.id, ctx.author.id):,}**"
    await ctx.send(embed=build_galaxy_embed(text, title="GALAXY  /  ROCK PAPER SCISSORS", color=color, footer="GALAXY  ·  FUN"))


# ------------------------------ LOOKUP TOOLS --------------------------------
@bot.command(name="inrole", aliases=["rolemembers"])
@commands.guild_only()
@require_perm1()
async def inrole_cmd(ctx, *, role_name: str = None):
    """List who has a role. +inrole Event Host"""
    if not role_name:
        return await ctx.send(f"Tell me which role. Example: `{PREFIX}inrole Event Host`")
    role = await find_role_by_name(ctx, role_name)
    if role is None:
        return await ctx.send("I couldn't find that role. Ping it, use the name, or paste the role ID.")
    members = sorted(role.members, key=lambda m: m.display_name.casefold())
    embed = discord.Embed(
        title="GALAXY  /  ROLE MEMBERS",
        color=role.color if role.color.value else GALAXY_ACCENT,
        timestamp=discord.utils.utcnow(),
    )
    shown, used = [], 0
    for m in members:
        if used + len(m.mention) + 3 > 3800:
            break
        shown.append(m.mention)
        used += len(m.mention) + 3
    extra = len(members) - len(shown)
    embed.description = (
        f"{role.mention} · **{len(members):,}** member(s)\n\n"
        + (" · ".join(shown) if shown else "Nobody has this role.")
        + (f"\n\n*+{extra:,} more*" if extra > 0 else "")
    )
    embed.set_footer(text="GALAXY  ·  LOOKUP")
    await ctx.send(embed=embed)


@bot.command(name="channelinfo", aliases=["ci", "chinfo"])
@commands.guild_only()
@require_perm1()
async def channelinfo_cmd(ctx, channel: discord.abc.GuildChannel = None):
    """Details about a channel. +channelinfo [#channel]"""
    channel = channel or ctx.channel
    embed = discord.Embed(title="GALAXY  /  CHANNEL INFO", color=GALAXY_ACCENT, timestamp=discord.utils.utcnow())
    embed.description = f"{channel.mention} · **{discord.utils.escape_markdown(channel.name)}**"
    embed.add_field(name="ID", value=f"`{channel.id}`", inline=True)
    embed.add_field(name="Type", value=type(channel).__name__.replace("Channel", " channel"), inline=True)
    embed.add_field(name="Category", value=channel.category.name if getattr(channel, "category", None) else "None", inline=True)
    embed.add_field(name="Created", value=discord.utils.format_dt(channel.created_at, style="R"), inline=True)
    embed.add_field(name="Position", value=f"**{channel.position}**", inline=True)
    slow = getattr(channel, "slowmode_delay", None)
    if slow is not None:
        embed.add_field(name="Slowmode", value=format_duration_label(slow) if slow else "Off", inline=True)
    if getattr(channel, "is_nsfw", None) and channel.is_nsfw():
        embed.add_field(name="NSFW", value="Yes", inline=True)
    if getattr(channel, "bitrate", None):
        embed.add_field(name="Bitrate", value=f"{channel.bitrate // 1000} kbps", inline=True)
        embed.add_field(name="User limit", value=str(channel.user_limit) if channel.user_limit else "Unlimited", inline=True)
    topic = getattr(channel, "topic", None)
    if topic:
        embed.add_field(name="Topic", value=discord.utils.escape_mentions(topic)[:1024], inline=False)
    embed.set_footer(text="GALAXY  ·  LOOKUP")
    await ctx.send(embed=embed)


@bot.command(name="bllist", aliases=["blacklisted", "blacklistlist"])
@commands.guild_only()
@require_staff_rank(4)
async def bllist_cmd(ctx):
    """Everyone on the blacklist (Perm 4+)."""
    rows = db.execute(
        "SELECT user_id, moderator_id, reason, created_at FROM blacklist WHERE guild_id=? ORDER BY created_at DESC LIMIT 25",
        (ctx.guild.id,),
    ).fetchall()
    embed = discord.Embed(title="GALAXY  /  BLACKLIST", color=ERROR_COLOR, timestamp=discord.utils.utcnow())
    if not rows:
        embed.description = "Nobody is blacklisted."
    else:
        lines, used = [], 0
        for user_id, mod_id, reason, created_at in rows:
            block = (f"<@{user_id}> (`{user_id}`) · {_db_time_label(created_at)} · by <@{mod_id}>\n"
                     f"┗ {_safe_text(reason, 150)}")
            if used + len(block) > 3900:
                break
            lines.append(block)
            used += len(block) + 2
        embed.description = "\n\n".join(lines)
    embed.set_footer(text=f"GALAXY  ·  {len(rows)} shown  ·  {PREFIX}unbl <id> to remove")
    await ctx.send(embed=embed)


# -------------------------------- ANNOUNCE ----------------------------------

# --------------------------- STAFF GUIDELINES PANEL ------------------------
def build_staff_guidelines_embed():
    """Formal staff guidelines panel for #staff-guidelines."""
    embed = discord.Embed(
        title="GALAXY  /  STAFF GUIDELINES",
        description=(
            "Read this guide carefully before moderating.\n"
            "All staff are expected to follow these standards."
        ),
        color=GALAXY_ACCENT,
        timestamp=discord.utils.utcnow(),
    )
    embed.add_field(
        name="Warnings",
        value=(
            "Issue a warning for:\n"
            "• Spamming — first offense\n"
            "• Harassment or bullying — first offense\n"
            "• Channel misuse\n"
            "• Self-promotion (including advertising in DMs to members of this server)\n"
            "• Starting drama — first offense\n"
            "• Bringing up old drama — second offense\n\n"
            f"**Escalation:** **4 warnings = ban.**"
        ),
        inline=False,
    )
    embed.add_field(
        name="Mutes / Timeouts",
        value=(
            "Use a mute or timeout for:\n"
            "• Spamming or flooding — second offense\n"
            "• Harassment or bullying — second offense\n"
            "• Starting drama after being told to stop — second offense"
        ),
        inline=False,
    )
    embed.add_field(
        name="Bans",
        value=(
            "Ban only for valid, serious violations:\n"
            "• NSFW content\n"
            "• Homophobic content\n"
            "• Racism or hate speech\n"
            "• Being underage in violation of Discord’s Terms of Service "
            "(under 13 — do **not** ban solely for age if the member is 13 or older)"
        ),
        inline=False,
    )
    embed.add_field(
        name="Commands",
        value=(
            f"Use **SAG Moderation Bot** with the `{PREFIX}` prefix for all moderation:\n"
            f"`{PREFIX}warn <user> <reason>`\n"
            f"`{PREFIX}tempmute` / `{PREFIX}timeout <user> <duration> <reason>`\n"
            f"`{PREFIX}kick <user> <reason>`\n"
            f"`{PREFIX}ban <user> <reason>`\n\n"
            "Always use the correct command for the action you intend."
        ),
        inline=False,
    )
    embed.add_field(
        name="Staff expectations",
        value=(
            "• After every moderation action, take a screenshot and send it to **Brawlka** or **Rgx** first.\n"
            "• Only ban members for a valid reason.\n"
            "• If you are unsure, ask another moderator before acting.\n"
            "• Do **not** ping Brawlka or Rgx unless the situation is urgent.\n"
            "• SAG Moderation Bot is the required moderation tool until further notice."
        ),
        inline=False,
    )
    embed.add_field(
        name="Acknowledgement",
        value=(
            "React with ✅ once you have read and understood this guide.\n"
            "Staff will be notified if these guidelines change."
        ),
        inline=False,
    )
    embed.set_footer(text="GALAXY  ·  STAFF GUIDELINES  ·  Steal A Galacticrot")
    return embed


def _get_staff_guidelines_message_id(guild_id):
    row = db.execute(
        "SELECT staff_guidelines_message_id FROM galaxy_meta WHERE guild_id=?",
        (guild_id,),
    ).fetchone()
    return int(row[0]) if row and row[0] else None


def _set_staff_guidelines_message_id(guild_id, message_id):
    db.execute(
        "INSERT INTO galaxy_meta(guild_id, staff_guidelines_message_id) VALUES(?, ?) "
        "ON CONFLICT(guild_id) DO UPDATE SET staff_guidelines_message_id=excluded.staff_guidelines_message_id",
        (guild_id, int(message_id)),
    )
    db.commit()


async def _find_own_panel(channel, title):
    """Newest panel with this title that the bot already posted, or None."""
    async for message in channel.history(limit=200):
        if message.author.id == bot.user.id and message.embeds and message.embeds[0].title == title:
            return message
    return None


async def ensure_staff_guidelines_panel(guild, *, force_ping=False):
    """Post the staff guidelines panel once, or edit the existing message in place.

    - First time (no stored message): send with role ping + ✅ reaction, save message id.
    - Later startups / updates: edit the same message only (no new post, no re-ping)
      unless force_ping=True.
    """
    if guild is None:
        return None
    channel = await fetch_guild_text_channel(guild, STAFF_GUIDELINES_CHANNEL_ID)
    if channel is None or not hasattr(channel, "send"):
        logger.warning(
            "Staff guidelines channel %s unavailable in guild %s",
            STAFF_GUIDELINES_CHANNEL_ID, getattr(guild, "id", "?"),
        )
        return None
    me_perms = channel.permissions_for(guild.me)
    if not (me_perms.view_channel and me_perms.send_messages and me_perms.embed_links):
        logger.warning(
            "Missing permissions to post staff guidelines in #%s (%s)",
            getattr(channel, "name", "?"), channel.id,
        )
        return None

    embed = build_staff_guidelines_embed()
    existing_id = _get_staff_guidelines_message_id(guild.id)

    if existing_id and not force_ping:
        try:
            msg = await channel.fetch_message(existing_id)
            await msg.edit(embed=embed, allowed_mentions=discord.AllowedMentions.none())
            logger.info("Staff guidelines panel updated in place (message %s)", existing_id)
            return msg
        except discord.NotFound:
            logger.info("Stored staff guidelines message %s was deleted or moved", existing_id)
        except discord.HTTPException:
            # A temporary error is not a missing panel, so don't post another one.
            logger.exception("Could not update staff guidelines panel; not reposting")
            return None

    # The saved ID can be lost (new server or database), so look in the channel first.
    if not force_ping:
        try:
            msg = await _find_own_panel(channel, embed.title)
            if msg is not None:
                _set_staff_guidelines_message_id(guild.id, msg.id)
                await msg.edit(embed=embed, allowed_mentions=discord.AllowedMentions.none())
                return msg
        except discord.HTTPException:
            logger.exception("Could not check for an existing staff guidelines panel; not posting")
            return None

    ping = f"<@&{STAFF_GUIDELINES_PING_ROLE_ID}>"
    allowed = discord.AllowedMentions(roles=[discord.Object(id=STAFF_GUIDELINES_PING_ROLE_ID)])
    try:
        msg = await channel.send(content=ping, embed=embed, allowed_mentions=allowed)
        _set_staff_guidelines_message_id(guild.id, msg.id)
        try:
            await msg.add_reaction("✅")
        except (discord.Forbidden, discord.HTTPException):
            pass
        logger.info("Staff guidelines panel posted (message %s)", msg.id)
        return msg
    except (discord.Forbidden, discord.HTTPException):
        logger.exception("Could not post staff guidelines panel")
        return None


@bot.command(name="staffguide", aliases=["staffguidelines", "guidelines", "postguidelines"])
@commands.guild_only()
@require_staff_rank(5)
async def staffguide_cmd(ctx, *, mode: str = ""):
    """Manually refresh the staff guidelines panel (Perm 5+).

    Default: edit in place (or post once if missing).
    `+staffguide ping` — post a fresh message and ping the staff role again.
    """
    force_ping = mode.strip().lower() in {"ping", "repost", "new", "force"}
    msg = await ensure_staff_guidelines_panel(ctx.guild, force_ping=force_ping)
    if msg is None:
        return await ctx.send(
            embed=build_galaxy_embed(
                "Could not post or update the staff guidelines panel. Check channel permissions.",
                title="GALAXY  /  STAFF GUIDELINES", color=ERROR_COLOR, footer="GALAXY  ·  STAFF",
            ),
            delete_after=12,
        )
    action = "reposted with a role ping" if force_ping else "updated (same message, no repost)"
    await ctx.send(
        embed=build_galaxy_embed(
            f"Staff guidelines **{action}** in <#{STAFF_GUIDELINES_CHANNEL_ID}>.",
            title="GALAXY  /  STAFF GUIDELINES", color=SUCCESS_COLOR, footer="GALAXY  ·  STAFF",
        ),
        delete_after=10,
    )


@bot.command(name="announce", aliases=["announcement"])
@commands.guild_only()
@require_staff_rank(5)
async def announce_cmd(ctx, *, args: str = ""):
    """Post a clean announcement panel. +announce [#channel] <text>"""
    text, channel = args.strip(), ctx.channel
    found = re.match(r"^<#(\d{15,22})>\s*(.*)$", text, re.S)
    if found:
        channel = await fetch_guild_text_channel(ctx.guild, int(found.group(1)))
        text = found.group(2).strip()
        if channel is None or not hasattr(channel, "send"):
            return await ctx.send("I can't post in that channel.", delete_after=10)
    if not text:
        return await ctx.send(f"Usage: `{PREFIX}announce [#channel] <text>`", delete_after=10)
    me_perms = channel.permissions_for(ctx.guild.me)
    if not (me_perms.view_channel and me_perms.send_messages):
        return await ctx.send(f"I don't have permission to post in {channel.mention}.", delete_after=10)
    if not channel.permissions_for(ctx.author).send_messages and ctx.author.id not in SPECIAL_USERS:
        return await ctx.send(f"You can't post in {channel.mention} yourself.", delete_after=10)
    embed = build_galaxy_embed(
        text[:3900], title="GALAXY  /  ANNOUNCEMENT", color=GALAXY_ACCENT,
        footer=f"Posted by {ctx.author.display_name}  ·  GALAXY",
    )
    try:
        await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
    except (discord.Forbidden, discord.HTTPException):
        return await ctx.send("Discord wouldn't let me post that announcement.", delete_after=10)
    if channel.id != ctx.channel.id:
        await ctx.send(f"✅ Announcement posted in {channel.mention}.", delete_after=8)
    asyncio.create_task(send_mod_log(
        ctx.guild,
        f"📢 **Announcement**\nBy: {ctx.author} (`{ctx.author.id}`)\nChannel: {channel.mention}\nText: {text[:900]}",
    ))


# #############################################################################
# PART 11: MORE STAFF + MEMBER COMMANDS
#
#  STAFF
#   +tempban @user <time> [reason]   Ban that unbans itself on schedule        (Perm 5+)
#   +tempbans                        Everyone with an active temp ban          (Perm 4+)
#   +baninfo <user id>               Ban reason / temp-ban timer / blacklist   (Perm 4+)
#   +vckick @user [reason]           Disconnect someone from voice             (Perm 2+)
#   +vcmove @user <voice channel>    Move someone to another voice channel     (Perm 2+)
#   +hide / +unhide [#channel]       Hide or show a channel for @everyone      (Perm 2+)
#   +case <id>                       Look up one sanction by its case number   (Perm 1+)
#   +reason <id> <new reason>        Edit the reason on a case                 (Perm 2+)
#   +mutelist                        Who is timed out right now                (Perm 1+)
#   +dm @user <message>              DM a member through the bot (logged)      (Perm 3+)
#   +say [#channel] <text>           Make the bot post a message (logged)      (Perm 5+)
#  MEMBER (everyone)
#   +icon  +banner [@user]  +ship  +rate  +hug  +pat  +calc  +timestamp  +color  +boosters
# #############################################################################
import ast
import hashlib
import operator
from typing import Optional

PART11_MEMBER_COMMANDS = {
    "icon", "servericon", "guildicon", "banner", "ship", "rate", "hug", "pat",
    "calc", "calculate", "math", "timestamp", "ts", "color", "colour",
    "boosters", "boosts",
}
MEMBER_ALLOWED_COMMANDS.update(PART11_MEMBER_COMMANDS)
AUTO_DELETE_COMMANDS.update({"say", "dm"})

db.execute("""CREATE TABLE IF NOT EXISTS temp_bans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    moderator_id INTEGER NOT NULL,
    reason TEXT NOT NULL,
    expires_at INTEGER NOT NULL,
    UNIQUE(guild_id, user_id)
)""")
db.commit()

TEMPBAN_MAX_SECONDS = 365 * 86400


def clear_temp_ban(guild_id, user_id):
    """Forget a scheduled auto-unban (called when someone is perma-banned, blacklisted or unbanned)."""
    db.execute("DELETE FROM temp_bans WHERE guild_id=? AND user_id=?", (guild_id, user_id))
    db.commit()


async def tempban_scheduler():
    """Every 30s: unban anyone whose temporary ban has run out. Survives restarts (stored in the DB)."""
    await bot.wait_until_ready()
    while not bot.is_closed():
        try:
            now_ts = int(datetime.now(timezone.utc).timestamp())
            rows = db.execute(
                "SELECT id, guild_id, user_id, moderator_id, reason FROM temp_bans WHERE expires_at<=?",
                (now_ts,),
            ).fetchall()
            for row_id, guild_id, user_id, mod_id, reason in rows:
                guild = bot.get_guild(guild_id)
                if guild is None:
                    continue  # not in that server right now; try again next pass
                try:
                    await guild.unban(discord.Object(id=user_id), reason="Temporary ban expired")
                except discord.NotFound:
                    pass  # they were already unbanned by hand
                except (discord.Forbidden, discord.HTTPException):
                    logger.exception("Could not auto-unban %s in guild %s", user_id, guild_id)
                    continue
                db.execute("DELETE FROM temp_bans WHERE id=?", (row_id,))
                db.commit()
                await dm_mod_action(
                    discord.Object(id=user_id), action="Temporary ban ended", moderator=bot.user,
                    reason="Your temporary ban has expired. You are welcome to rejoin the server.",
                    guild=guild, color=SUCCESS_COLOR,
                )
                await send_mod_log(
                    guild,
                    f"♻️ **Temp ban expired (auto-unban)**\nUser ID: `{user_id}`\n"
                    f"Original mod: <@{mod_id}>\nOriginal reason: {reason}",
                )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("tempban_scheduler pass failed")
        await asyncio.sleep(30)


# ------------------------------ STAFF: TEMPBAN -----------------------------
@bot.command(name="tempban", aliases=["tban"])
@commands.guild_only()
@require_staff_rank(5)
async def tempban_cmd(ctx, user: FlexibleUser, duration: str, *, reason="No reason provided"):
    """Ban someone for a set time, then unban them automatically. +tempban @user 7d reason"""
    try:
        seconds = parse_duration_seconds(duration)
    except ValueError:
        return await ctx.send(
            "Invalid duration. Examples: `12h`, `3d`, `2w` (max **365 days**). A bare number means minutes."
        )
    if seconds < 60 or seconds > TEMPBAN_MAX_SECONDS:
        return await ctx.send("A temporary ban must be between **1 minute and 365 days**.")
    reason = (reason or "No reason provided").strip()[:900] or "No reason provided"
    member = ctx.guild.get_member(user.id)
    if member is not None and not can_moderate_target(ctx, member):
        return await ctx.send("You can’t ban that member because of role hierarchy.")
    label = format_duration_label(seconds)
    expires_at = int(datetime.now(timezone.utc).timestamp()) + seconds

    # DM first: once banned they usually can't be reached any more.
    dm_msg = await dm_mod_action(
        user, action="Temporary ban", moderator=ctx.author, reason=reason, guild=ctx.guild,
        duration=label, color=ERROR_COLOR,
        note=f"You will be unbanned automatically <t:{expires_at}:R>.",
    )
    try:
        await ctx.guild.ban(discord.Object(id=user.id), reason=f"Tempban ({label}) by {ctx.author}: {reason}")
    except discord.Forbidden:
        await _undo_dm(dm_msg)
        return await ctx.send("I don’t have permission to ban that user. Check my role is above theirs and I have Ban Members.")
    except discord.HTTPException:
        await _undo_dm(dm_msg)
        logger.exception("Tempban failed for %s", user.id)
        return await ctx.send("Discord blocked the ban. Please try again.")

    db.execute(
        "INSERT OR REPLACE INTO temp_bans(guild_id,user_id,moderator_id,reason,expires_at) VALUES(?,?,?,?,?)",
        (ctx.guild.id, user.id, ctx.author.id, reason, expires_at),
    )
    db.commit()
    sanction_id = record_sanction(ctx.guild.id, user.id, ctx.author.id, "Tempban", reason,
                                  details=f"Duration: {label}")
    panel = build_mod_action_embed(
        action_title="Member temporarily banned",
        member_display=f"<@{user.id}>\n`{user.id}`",
        reason=reason,
        moderator=f"{ctx.author.mention}\n`{ctx.author.id}`",
        case_id=sanction_id,
        extra_fields=[
            ("Duration", f"**{label}**", True),
            ("Unbans", f"<t:{expires_at}:R>", True),
            dm_status_field(dm_msg),
        ],
        color=ERROR_COLOR,
    )
    await ctx.send(embed=panel)
    await send_mod_log(
        ctx.guild,
        f"⏱️ **Temp ban**\nUser: {user} (`{user.id}`)\nDuration: {label}\n"
        f"Moderator: {ctx.author} (`{ctx.author.id}`)\nReason: {reason}\nCase: #{sanction_id}",
    )


@bot.command(name="tempbans", aliases=["tbans", "activetempbans"])
@commands.guild_only()
@require_ban()
async def tempbans_cmd(ctx):
    """List every active temporary ban and when it ends."""
    rows = db.execute(
        "SELECT user_id, moderator_id, reason, expires_at FROM temp_bans "
        "WHERE guild_id=? ORDER BY expires_at LIMIT 25",
        (ctx.guild.id,),
    ).fetchall()
    embed = discord.Embed(title="GALAXY  /  ACTIVE TEMP BANS", color=GALAXY_ACCENT, timestamp=discord.utils.utcnow())
    if not rows:
        embed.description = "Nobody is temp banned right now."
    else:
        lines = []
        for user_id, mod_id, reason, expires_at in rows:
            safe = discord.utils.escape_markdown(discord.utils.escape_mentions(reason or "No reason"))[:120]
            lines.append(f"<@{user_id}> (`{user_id}`) · ends <t:{expires_at}:R>\n┗ by <@{mod_id}> · {safe}")
        embed.description = "\n".join(lines)[:4000]
    embed.set_footer(text=f"GALAXY  ·  {len(rows)} active  ·  STAFF ACTION")
    await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())


@bot.command(name="baninfo", aliases=["checkban"])
@commands.guild_only()
@require_ban()
async def baninfo_cmd(ctx, user_id: int):
    """Look up why someone is banned. +baninfo <user id>"""
    try:
        entry = await ctx.guild.fetch_ban(discord.Object(id=user_id))
    except discord.NotFound:
        return await ctx.send("That user isn’t banned in this server.")
    except (discord.Forbidden, discord.HTTPException):
        return await ctx.send("I couldn’t read the ban list. I need the **Ban Members** permission.")
    embed = discord.Embed(title="GALAXY  /  BAN INFO", color=ERROR_COLOR, timestamp=discord.utils.utcnow())
    embed.add_field(name="User", value=f"{entry.user}\n`{entry.user.id}`", inline=True)
    embed.add_field(
        name="Reason",
        value=discord.utils.escape_markdown(discord.utils.escape_mentions(entry.reason or "No reason recorded"))[:1024],
        inline=False,
    )
    temp = db.execute(
        "SELECT expires_at FROM temp_bans WHERE guild_id=? AND user_id=?", (ctx.guild.id, user_id)
    ).fetchone()
    if temp:
        embed.add_field(name="Temp ban", value=f"Unbans <t:{temp[0]}:R>", inline=True)
    if db.execute("SELECT 1 FROM blacklist WHERE guild_id=? AND user_id=?", (ctx.guild.id, user_id)).fetchone():
        embed.add_field(name="Blacklisted", value="Yes — re-banned automatically if unbanned by hand.", inline=False)
    embed.set_thumbnail(url=entry.user.display_avatar.url)
    embed.set_footer(text="GALAXY  ·  STAFF ACTION")
    await ctx.send(embed=embed)


# ------------------------------ STAFF: VOICE -------------------------------
@bot.command(name="vckick", aliases=["vcdisconnect", "disconnect"])
@commands.guild_only()
@require_staff_rank(2)
async def vckick_cmd(ctx, member: FlexibleMember, *, reason="No reason provided"):
    """Disconnect someone from their voice channel. +vckick @user [reason]"""
    if not isinstance(member, discord.Member):
        return await ctx.send("I couldn't find that member in this server.")
    if not can_moderate_target(ctx, member):
        return await ctx.send("You can’t VC kick that member because of role hierarchy.")
    if member.voice is None or member.voice.channel is None:
        return await ctx.send(f"{member.display_name} isn’t in a voice channel.",
                              allowed_mentions=discord.AllowedMentions.none())
    reason = (reason or "No reason provided").strip()[:900] or "No reason provided"
    channel_name = member.voice.channel.name
    try:
        await member.move_to(None, reason=f"{ctx.author}: {reason}")
    except discord.Forbidden:
        return await ctx.send("I can’t disconnect them. I need **Move Members** and a higher role.")
    except discord.HTTPException:
        logger.exception("vckick failed for %s", member.id)
        return await ctx.send("Discord couldn’t disconnect them. Are they still in voice?")
    sanction_id = record_sanction(ctx.guild.id, member.id, ctx.author.id, "VC Kick", reason,
                                  details=f"Disconnected from {channel_name}")
    dm_msg = await dm_mod_action(member, action="Voice kick (disconnected)", moderator=ctx.author,
                                 reason=reason, guild=ctx.guild, case_id=sanction_id)
    panel = build_mod_action_embed(
        action_title="Disconnected from voice",
        member_display=f"{member.mention}\n`{member.id}`",
        reason=reason,
        moderator=f"{ctx.author.mention}\n`{ctx.author.id}`",
        case_id=sanction_id,
        extra_fields=[("Was in", f"**{discord.utils.escape_markdown(channel_name)}**", True), dm_status_field(dm_msg)],
        color=WARN_COLOR,
        thumbnail_url=getattr(member.display_avatar, "url", None),
    )
    await ctx.send(embed=panel)
    await send_mod_log(
        ctx.guild,
        f"🔌 **VC kick**\nUser: {member} (`{member.id}`)\nFrom: {channel_name}\n"
        f"Moderator: {ctx.author} (`{ctx.author.id}`)\nReason: {reason}\nCase: #{sanction_id}",
    )


@bot.command(name="vcmove", aliases=["movevc", "vcm"])
@commands.guild_only()
@require_staff_rank(2)
async def vcmove_cmd(ctx, member: FlexibleMember, *, channel: discord.VoiceChannel):
    """Move someone to another voice channel. +vcmove @user <voice channel name/id>"""
    if not isinstance(member, discord.Member):
        return await ctx.send("I couldn't find that member in this server.")
    if not can_moderate_target(ctx, member):
        return await ctx.send("You can’t move that member because of role hierarchy.")
    if member.voice is None or member.voice.channel is None:
        return await ctx.send(f"{member.display_name} isn’t in a voice channel.",
                              allowed_mentions=discord.AllowedMentions.none())
    if member.voice.channel.id == channel.id:
        return await ctx.send("They’re already in that voice channel.")
    origin = member.voice.channel.name
    try:
        await member.move_to(channel, reason=f"Moved by {ctx.author}")
    except discord.Forbidden:
        return await ctx.send("I can’t move them there. I need **Move Members** and access to that channel.")
    except discord.HTTPException:
        logger.exception("vcmove failed for %s", member.id)
        return await ctx.send("Discord couldn’t move them. Are they still in voice?")
    await ctx.send(
        embed=build_galaxy_embed(
            f"Moved {member.mention} from **{discord.utils.escape_markdown(origin)}** to {channel.mention}.",
            title="GALAXY  /  VC MOVE", color=SUCCESS_COLOR, footer="GALAXY  ·  STAFF ACTION",
        ),
        allowed_mentions=discord.AllowedMentions.none(),
    )
    asyncio.create_task(send_mod_log(
        ctx.guild,
        f"🔀 **VC move**\nUser: {member} (`{member.id}`)\n{origin} → {channel.name}\n"
        f"By: {ctx.author} (`{ctx.author.id}`)",
    ))


# ------------------------------ STAFF: CHANNELS ----------------------------
@bot.command(name="hide", aliases=["hidechannel"])
@commands.guild_only()
@require_staff_rank(2)
async def hide_cmd(ctx, channel: Optional[discord.TextChannel] = None):
    """Hide a channel from @everyone. +hide [#channel]"""
    channel = channel or ctx.channel
    overwrite = channel.overwrites_for(ctx.guild.default_role)
    if overwrite.view_channel is False:
        return await ctx.send(f"{channel.mention} is already hidden.")
    overwrite.view_channel = False
    try:
        await channel.set_permissions(ctx.guild.default_role, overwrite=overwrite,
                                      reason=f"Hidden by {ctx.author}")
    except discord.Forbidden:
        return await ctx.send("I don’t have permission to edit that channel. I need **Manage Channels / Permissions**.")
    except discord.HTTPException:
        return await ctx.send("Discord couldn’t hide that channel. Please try again.")
    await ctx.send(f"🙈 {channel.mention} is now hidden from @everyone.")
    asyncio.create_task(send_mod_log(
        ctx.guild, f"🙈 **Channel hidden**\nChannel: {channel.mention}\nBy: {ctx.author} (`{ctx.author.id}`)"))


@bot.command(name="unhide", aliases=["unhidechannel"])
@commands.guild_only()
@require_staff_rank(2)
async def unhide_cmd(ctx, channel: Optional[discord.TextChannel] = None):
    """Make a hidden channel visible to @everyone again. +unhide [#channel]"""
    channel = channel or ctx.channel
    overwrite = channel.overwrites_for(ctx.guild.default_role)
    if overwrite.view_channel is not False:
        return await ctx.send(f"{channel.mention} isn’t hidden.")
    overwrite.view_channel = None
    try:
        await channel.set_permissions(ctx.guild.default_role, overwrite=overwrite,
                                      reason=f"Unhidden by {ctx.author}")
    except discord.Forbidden:
        return await ctx.send("I don’t have permission to edit that channel. I need **Manage Channels / Permissions**.")
    except discord.HTTPException:
        return await ctx.send("Discord couldn’t unhide that channel. Please try again.")
    await ctx.send(f"👀 {channel.mention} is visible again.")
    asyncio.create_task(send_mod_log(
        ctx.guild, f"👀 **Channel unhidden**\nChannel: {channel.mention}\nBy: {ctx.author} (`{ctx.author.id}`)"))


# ------------------------------ STAFF: CASES -------------------------------
@bot.command(name="case", aliases=["sanction", "lookupcase"])
@commands.guild_only()
@require_staff_rank(1)
async def case_cmd(ctx, case_id: int):
    """Look up one sanction by its case number. +case 123"""
    row = db.execute(
        "SELECT id, user_id, moderator_id, sanction_type, reason, details, created_at "
        "FROM sanctions WHERE guild_id=? AND id=?",
        (ctx.guild.id, case_id),
    ).fetchone()
    if row is None:
        return await ctx.send("I couldn’t find a case with that number.")
    cid, user_id, mod_id, kind, reason, details, created_at = row
    embed = discord.Embed(title=f"GALAXY  /  CASE #{cid}", color=GALAXY_ACCENT, timestamp=discord.utils.utcnow())
    embed.add_field(name="Type", value=f"**{kind}**", inline=True)
    embed.add_field(name="Member", value=f"<@{user_id}>\n`{user_id}`", inline=True)
    embed.add_field(name="Staff", value=f"<@{mod_id}>\n`{mod_id}`", inline=True)
    embed.add_field(name="Date", value=_db_time_label(created_at), inline=True)
    embed.add_field(
        name="Reason",
        value=discord.utils.escape_markdown(discord.utils.escape_mentions(reason or "No reason"))[:1024],
        inline=False,
    )
    if details:
        embed.add_field(name="Details", value=discord.utils.escape_mentions(str(details))[:1024], inline=False)
    embed.set_footer(text="GALAXY  ·  STAFF ACTION")
    await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())


@bot.command(name="reason", aliases=["editreason", "casereason"])
@commands.guild_only()
@require_staff_rank(2)
async def reason_cmd(ctx, case_id: int, *, new_reason: str):
    """Change the reason on a case. +reason <case id> <new reason>"""
    new_reason = new_reason.strip()[:900]
    if not new_reason:
        return await ctx.send(f"Write the new reason too. Example: `{PREFIX}reason 123 spamming in #general`")
    row = db.execute(
        "SELECT user_id, sanction_type, reason, source_warning_id FROM sanctions WHERE guild_id=? AND id=?",
        (ctx.guild.id, case_id),
    ).fetchone()
    if row is None:
        return await ctx.send("I couldn’t find a case with that number.")
    user_id, kind, old_reason, warning_id = row
    db.execute("UPDATE sanctions SET reason=? WHERE guild_id=? AND id=?", (new_reason, ctx.guild.id, case_id))
    if warning_id:
        db.execute("UPDATE warnings SET reason=? WHERE guild_id=? AND id=?", (new_reason, ctx.guild.id, warning_id))
    db.commit()
    await ctx.send(
        embed=build_galaxy_embed(
            f"Case **#{case_id}** ({kind}) for <@{user_id}> now reads:\n> "
            f"{discord.utils.escape_markdown(discord.utils.escape_mentions(new_reason))}",
            title="GALAXY  /  REASON UPDATED", color=SUCCESS_COLOR, footer="GALAXY  ·  STAFF ACTION",
        ),
        allowed_mentions=discord.AllowedMentions.none(),
    )
    asyncio.create_task(send_mod_log(
        ctx.guild,
        f"✏️ **Case reason edited**\nCase: #{case_id} ({kind}) · User ID: `{user_id}`\n"
        f"By: {ctx.author} (`{ctx.author.id}`)\nOld: {old_reason}\nNew: {new_reason}",
    ))


@bot.command(name="mutelist", aliases=["timeouts", "muted"])
@commands.guild_only()
@require_staff_rank(1)
async def mutelist_cmd(ctx):
    """Everyone who is timed out right now."""
    now = discord.utils.utcnow()
    muted = [m for m in ctx.guild.members if m.timed_out_until and m.timed_out_until > now]
    muted.sort(key=lambda m: m.timed_out_until)
    embed = discord.Embed(title="GALAXY  /  ACTIVE TIMEOUTS", color=GALAXY_ACCENT, timestamp=now)
    if not muted:
        embed.description = "Nobody is timed out right now."
    else:
        lines = [f"{m.mention} (`{m.id}`) · ends <t:{int(m.timed_out_until.timestamp())}:R>" for m in muted[:25]]
        if len(muted) > 25:
            lines.append(f"…and **{len(muted) - 25}** more.")
        embed.description = "\n".join(lines)
    embed.set_footer(text=f"GALAXY  ·  {len(muted)} timed out  ·  STAFF ACTION")
    await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())


# ------------------------------ STAFF: MESSAGING ---------------------------
@bot.command(name="dm", aliases=["dmuser"])
@commands.guild_only()
@require_staff_rank(3)
async def dm_cmd(ctx, member: FlexibleMember, *, text: str):
    """DM a member through the bot. It shows who sent it, and it's logged. +dm @user <message>"""
    # This user is explicitly blocked from +dm, regardless of staff roles,
    # Administrator permission, or server ownership bypasses in the command check.
    if ctx.author.id == 1244774065231761458:
        return await ctx.send("You aren't allowed to use the +dm command.", delete_after=10)
    if not isinstance(member, discord.Member):
        return await ctx.send("I couldn't find that member in this server.", delete_after=10)
    if member.bot:
        return await ctx.send("I can’t DM bots.", delete_after=10)
    # Members with the Main Founder role cannot be reached via this command.
    if any(role.id == ROLE_IDS["main_founder"] for role in member.roles):
        return await ctx.send(f"I couldn’t DM {member.display_name}.", delete_after=10,
                              allowed_mentions=discord.AllowedMentions.none())
    text = text.strip()[:1800]
    if not text:
        return await ctx.send(f"Write a message too. Example: `{PREFIX}dm @user hey, please check your tickets`",
                              delete_after=10)
    embed = discord.Embed(
        title="Message from the staff team",
        description=discord.utils.escape_mentions(text),
        color=GALAXY_ACCENT,
        timestamp=discord.utils.utcnow(),
    )
    embed.add_field(name="Server", value=discord.utils.escape_markdown(ctx.guild.name), inline=True)
    embed.add_field(name="Sent by", value=f"{discord.utils.escape_markdown(ctx.author.display_name)} (`{ctx.author.id}`)", inline=True)
    embed.set_footer(text="Steal A Galacticrot  ·  staff message")
    try:
        await member.send(embed=embed)
    except (discord.Forbidden, discord.HTTPException):
        return await ctx.send(f"{ctx.author.mention} I couldn’t DM {member.display_name}. Their DMs are closed.",
                              delete_after=10, allowed_mentions=discord.AllowedMentions.none())
    await ctx.send(f"✅ Sent your message to **{discord.utils.escape_markdown(member.display_name)}**.", delete_after=8)
    asyncio.create_task(send_mod_log(
        ctx.guild,
        f"💬 **Staff DM**\nTo: {member} (`{member.id}`)\nBy: {ctx.author} (`{ctx.author.id}`)\nMessage: {text[:900]}",
    ))


@bot.command(name="say", aliases=["echo"])
@commands.guild_only()
@require_staff_rank(5)
async def say_cmd(ctx, channel: Optional[discord.TextChannel] = None, *, text: str):
    """Make the bot post a plain message. It's logged. +say [#channel] <text>"""
    channel = channel or ctx.channel
    text = text.strip()[:1900]
    if not text:
        return await ctx.send(f"Usage: `{PREFIX}say [#channel] <text>`", delete_after=10)
    perms = channel.permissions_for(ctx.guild.me)
    if not (perms.view_channel and perms.send_messages):
        return await ctx.send(f"I don’t have permission to post in {channel.mention}.", delete_after=10)
    try:
        await channel.send(text, allowed_mentions=discord.AllowedMentions.none())
    except (discord.Forbidden, discord.HTTPException):
        return await ctx.send("Discord wouldn’t let me post that.", delete_after=10)
    if channel.id != ctx.channel.id:
        await ctx.send(f"✅ Posted in {channel.mention}.", delete_after=8)
    asyncio.create_task(send_mod_log(
        ctx.guild,
        f"🗣️ **Say**\nBy: {ctx.author} (`{ctx.author.id}`)\nChannel: {channel.mention}\nText: {text[:900]}",
    ))


# ------------------------------ MEMBER: SERVER -----------------------------
@bot.command(name="icon", aliases=["servericon", "guildicon"])
@commands.guild_only()
async def icon_cmd(ctx):
    """Show the server icon in full size."""
    if ctx.guild.icon is None:
        return await ctx.send("This server doesn’t have an icon.")
    embed = discord.Embed(title=f"{ctx.guild.name}  ·  server icon", color=GALAXY_ACCENT)
    embed.set_image(url=ctx.guild.icon.with_size(1024).url)
    embed.set_footer(text="GALAXY  ·  COMMUNITY")
    await ctx.send(embed=embed)


@bot.command(name="boosters", aliases=["boosts"])
@commands.guild_only()
async def boosters_cmd(ctx):
    """Who is boosting the server."""
    boosters = sorted(
        ctx.guild.premium_subscribers,
        key=lambda m: m.premium_since or discord.utils.utcnow(),
    )
    embed = discord.Embed(title="GALAXY  /  SERVER BOOSTERS", color=GALAXY_ACCENT, timestamp=discord.utils.utcnow())
    embed.add_field(name="Boosts", value=f"**{ctx.guild.premium_subscription_count}**", inline=True)
    embed.add_field(name="Level", value=f"**{ctx.guild.premium_tier}**", inline=True)
    if boosters:
        lines = [
            f"{m.mention}" + (f" · since <t:{int(m.premium_since.timestamp())}:D>" if m.premium_since else "")
            for m in boosters[:30]
        ]
        if len(boosters) > 30:
            lines.append(f"…and **{len(boosters) - 30}** more.")
        embed.add_field(name=f"Boosters ({len(boosters)})", value="\n".join(lines)[:1024], inline=False)
    else:
        embed.add_field(name="Boosters", value="Nobody is boosting right now.", inline=False)
    embed.set_footer(text="GALAXY  ·  COMMUNITY")
    await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())


# ------------------------------ MEMBER: PROFILE ----------------------------
@bot.command(name="banner")
@commands.guild_only()
async def banner_cmd(ctx, target_input: str = None):
    """Show someone's profile banner. +banner [@user]"""
    if target_input is None:
        user = ctx.author
    else:
        user = await resolve_user_arg(ctx, target_input)
    try:
        user = await bot.fetch_user(user.id)  # banners are only on the full user object
    except (discord.NotFound, discord.HTTPException):
        return await ctx.send("I couldn’t look that user up.")
    if user.banner is None:
        return await ctx.send(
            f"**{discord.utils.escape_markdown(user.display_name)}** doesn’t have a profile banner.",
            allowed_mentions=discord.AllowedMentions.none(),
        )
    embed = discord.Embed(title=f"{user.display_name}  ·  banner", color=user.accent_color or GALAXY_ACCENT)
    embed.set_image(url=user.banner.with_size(1024).url)
    embed.set_footer(text="GALAXY  ·  COMMUNITY")
    await ctx.send(embed=embed)


# ------------------------------ MEMBER: FUN --------------------------------
def _clean_name(value):
    return discord.utils.escape_markdown(discord.utils.escape_mentions(str(value)))


@bot.command(name="ship")
@commands.guild_only()
async def ship_cmd(ctx, first: FlexibleMember, second: FlexibleMember = None):
    """Check the compatibility of two people. +ship @a [@b]"""
    if second is None:
        first, second = ctx.author, first
    low, high = sorted((first.id, second.id))
    percent = int(hashlib.md5(f"{low}:{high}".encode()).hexdigest(), 16) % 101  # same pair, same result
    if percent >= 90:
        verdict = "Soulmates. Plan the wedding. 💍"
    elif percent >= 70:
        verdict = "Something is definitely there. 💕"
    elif percent >= 50:
        verdict = "Could work with a little effort. 🙂"
    elif percent >= 30:
        verdict = "Better as friends. 🤝"
    else:
        verdict = "Yeah… no. 💀"
    filled = percent // 10
    bar = "█" * filled + "░" * (10 - filled)
    name_a, name_b = first.display_name, second.display_name
    ship_name = name_a[: max(1, len(name_a) // 2)] + name_b[len(name_b) // 2:]
    embed = discord.Embed(
        title="GALAXY  /  SHIP",
        description=(
            f"**{_clean_name(name_a)}** × **{_clean_name(name_b)}**\n"
            f"Ship name: **{_clean_name(ship_name)}**\n\n`{bar}` **{percent}%**\n{verdict}"
        ),
        color=GALAXY_ACCENT,
    )
    embed.set_footer(text="GALAXY  ·  just for fun")
    await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())


@bot.command(name="rate")
@commands.guild_only()
async def rate_cmd(ctx, *, thing: str):
    """Rate anything out of 10. +rate pineapple pizza"""
    thing = thing.strip()[:100]
    if not thing:
        return await ctx.send(f"Tell me what to rate. Example: `{PREFIX}rate pineapple pizza`")
    score = int(hashlib.md5(thing.lower().encode()).hexdigest(), 16) % 11  # same thing, same score
    emoji = "💀" if score <= 2 else "😬" if score <= 4 else "🙂" if score <= 6 else "🔥" if score <= 9 else "👑"
    await ctx.send(
        f"{emoji} I rate **{_clean_name(thing)}** a **{score}/10**.",
        allowed_mentions=discord.AllowedMentions.none(),
    )


HUG_LINES = [
    "{a} gives {b} a big warm hug 🤗",
    "{a} wraps {b} in the comfiest hug ever 💜",
    "{a} sneaks up and hugs {b} 🫂",
    "{a} hugs {b} and refuses to let go 🥹",
]
PAT_LINES = [
    "{a} gently pats {b} on the head ✨",
    "{a} gives {b} some well-deserved headpats 💫",
    "{a} pats {b} — good job! 🌟",
    "{a} pat pat pats {b} 🐾",
]


async def _send_interaction_line(ctx, member, lines, color):
    a, b = _clean_name(ctx.author.display_name), _clean_name(member.display_name)
    if member.id == ctx.author.id:
        text = f"{a} treats themselves to some self-care 💖"
    elif member.bot:
        text = f"{a} tries it on **{b}**. The bot appreciates it. 🤖"
    else:
        text = random.choice(lines).format(a=f"**{a}**", b=f"**{b}**")
    await ctx.send(embed=discord.Embed(description=text, color=color),
                   allowed_mentions=discord.AllowedMentions.none())


@bot.command(name="hug")
@commands.guild_only()
async def hug_cmd(ctx, member: FlexibleMember):
    """Give someone a hug. +hug @user"""
    await _send_interaction_line(ctx, member, HUG_LINES, GALAXY_ACCENT)


@bot.command(name="pat", aliases=["headpat"])
@commands.guild_only()
async def pat_cmd(ctx, member: FlexibleMember):
    """Give someone a headpat. +pat @user"""
    await _send_interaction_line(ctx, member, PAT_LINES, GALAXY_ACCENT)


# ------------------------------ MEMBER: TOOLS ------------------------------
_CALC_BIN = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
    ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_CALC_UN = {ast.UAdd: operator.pos, ast.USub: operator.neg}


def _calc_eval(node, depth=0):
    """Evaluate a tiny arithmetic expression safely (no names, calls or attributes)."""
    if depth > 30:
        raise ValueError("Too deeply nested")
    if isinstance(node, ast.Expression):
        return _calc_eval(node.body, depth + 1)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return node.value
    if isinstance(node, ast.UnaryOp) and type(node.op) in _CALC_UN:
        return _CALC_UN[type(node.op)](_calc_eval(node.operand, depth + 1))
    if isinstance(node, ast.BinOp) and type(node.op) in _CALC_BIN:
        left = _calc_eval(node.left, depth + 1)
        right = _calc_eval(node.right, depth + 1)
        if isinstance(node.op, ast.Pow) and abs(right) > 1000:
            raise ValueError("Exponent too large")
        result = _CALC_BIN[type(node.op)](left, right)
        if isinstance(result, int) and result.bit_length() > 4096:
            raise ValueError("Result too large")
        return result
    raise ValueError("Only numbers and + - * / // % ** ( ) are allowed")


@bot.command(name="calc", aliases=["calculate", "math"])
async def calc_cmd(ctx, *, expression: str):
    """Quick calculator. +calc (12 + 8) * 3 / 2   (use ^ or ** for powers)"""
    cleaned = expression.strip().replace("^", "**").replace("×", "*").replace("÷", "/").replace(",", "")
    if not cleaned or len(cleaned) > 200:
        return await ctx.send("Give me a short math expression, e.g. `+calc (12 + 8) * 3 / 2`.")
    try:
        result = _calc_eval(ast.parse(cleaned, mode="eval"))
    except ZeroDivisionError:
        return await ctx.send("You can’t divide by zero. 🙃")
    except (ValueError, SyntaxError, OverflowError, RecursionError, TypeError):
        return await ctx.send("I couldn’t work that out. I only understand numbers and `+ - * / // % ** ( )`.")
    if isinstance(result, float):
        if result != result or result in (float("inf"), float("-inf")):
            return await ctx.send("That result is too big to show.")
        shown = f"{int(result):,}" if result.is_integer() and abs(result) < 1e15 else f"{result:,.10g}"
    else:
        shown = f"{result:,}"
    await ctx.send(
        embed=build_galaxy_embed(
            f"`{discord.utils.escape_markdown(expression.strip()[:150])}`\n= **{shown[:200]}**",
            title="GALAXY  /  CALCULATOR", color=GALAXY_ACCENT, footer="GALAXY  ·  COMMUNITY",
        ),
        allowed_mentions=discord.AllowedMentions.none(),
    )


@bot.command(name="timestamp", aliases=["ts"])
async def timestamp_cmd(ctx, *, when: str = "now"):
    """Make Discord timestamps. +timestamp 2h  /  +timestamp 3d  /  +timestamp now"""
    text = (when or "now").strip().lower()
    if text.startswith("in "):
        text = text[3:].strip()
    base = int(datetime.now(timezone.utc).timestamp())
    if text == "now":
        ts = base
    else:
        try:
            ts = base + parse_duration_seconds(text)
        except ValueError:
            return await ctx.send("Try a length of time from now, like `30m`, `2h`, `3d` or `1w` (or just `now`).")
    formats = [("t", "Short time"), ("T", "Long time"), ("d", "Short date"), ("D", "Long date"),
               ("f", "Short date & time"), ("F", "Full date & time"), ("R", "Relative")]
    lines = [f"**{label}** · <t:{ts}:{code}>\n`<t:{ts}:{code}>`" for code, label in formats]
    embed = discord.Embed(title="GALAXY  /  TIMESTAMPS", description="\n".join(lines), color=GALAXY_ACCENT)
    embed.set_footer(text="Copy the code in the box to use it in any message")
    await ctx.send(embed=embed)


@bot.command(name="color", aliases=["colour"])
async def color_cmd(ctx, hex_code: str):
    """Preview a colour. +color #6f42c1"""
    match = re.fullmatch(r"#?([0-9a-fA-F]{6}|[0-9a-fA-F]{3})", hex_code.strip())
    if not match:
        return await ctx.send("Give me a hex colour, like `#6f42c1` or `#fff`.")
    digits = match.group(1)
    if len(digits) == 3:
        digits = "".join(ch * 2 for ch in digits)
    value = int(digits, 16)
    r, g, b = (value >> 16) & 255, (value >> 8) & 255, value & 255
    embed = discord.Embed(
        title=f"#{digits.upper()}",
        description=f"**RGB** `{r}, {g}, {b}`\n**Decimal** `{value}`",
        color=discord.Color(value),
    )
    embed.set_footer(text="GALAXY  ·  COMMUNITY")
    await ctx.send(embed=embed)




# #############################################################################
# #############################################################################
# APPLICATIONS SYSTEM — staff & helper
#
#  /apppanel type:staff|helper   Perm 5+ posts the panel (no auto-post)
#  Apply → bot DMs the questions one by one (Appy-style)
#  Submit → pending channel + manager ping
#  Accept / Deny → only Manager Team role (or special/owner)
#    staff accept  → Trial Moderator
#    helper accept → Helper + Staff Team
#  Accepted / denied copies go to their channels; applicant is DMed
#  /appstatus type state       Perm 5+ opens/closes applications (panel updates live)
#  Panels show Open/Closed + pending count; "My status" button; 7-day deny cooldown
#  Applicants review answers (Submit / Restart / Cancel) before it reaches managers
# #############################################################################

APP_PANEL_CHANNEL_ID = 1560359411632050237
APP_PENDING_CHANNEL_ID = 1560306013238857728
APP_ACCEPTED_CHANNEL_ID = 1560306519986409513
APP_DENIED_CHANNEL_ID = 1560306410066153592
APP_TICKET_CATEGORY_ID = 1576514311998808146  # 'Open ticket with user' channels go here
MANAGER_TEAM_ROLE_ID = STAFF_APP_PING_ROLE_ID  # 1568324149791694878 — accept/deny + ping
STAFF_TEAM_ROLE_ID = 1549922770320629903
HELPER_ROLE_ID = ROLE_IDS["helper"]
# Channels accepted applicants (staff + helper) are told to go to
STAFF_GUIDELINES_APP_CHANNEL_ID = 1549959014786269244  # staff guidelines
STAFF_COMMANDS_CHANNEL_ID = 1549959508175101952        # staff commands
STAFF_ALERTS_CHANNEL_ID = 1549958840198365254          # staff alerts
APP_STARTED_GREEN = discord.Color.from_rgb(87, 242, 135)

# Each question is (short label shown to managers, full question shown to the applicant).
STAFF_APP_QUESTIONS = [
    ("About you",
     "How old are you, what's your timezone, and roughly how many hours a week can you realistically "
     "give to staff duties?"),
    ("Time in server",
     "How long have you been in Steal A Galacticrot, and what do you usually do here? "
     "Tell us how you already contribute to the community."),
    ("Experience",
     "What moderation or staff experience do you have (Discord servers, Roblox groups, games)? "
     "Say what you handled and what you learned. If you have none, say so — honesty is fine."),
    ("Why staff",
     "Why do you want to be staff here specifically? Skip the generic answer — "
     "what do you want to protect or improve in this community?"),
    ("Scenario: spam & toxicity",
     "SCENARIO — A member is spamming and insulting others in chat. Other members already asked them "
     "to stop and it didn't work. Walk us through exactly what you would do, step by step."),
    ("Scenario: friend breaks rules",
     "SCENARIO — Your close friend breaks a server rule right in front of you and begs you to let it slide. "
     "What do you do?"),
    ("Scenario: public argument",
     "SCENARIO — You punish a member and they start arguing in public chat, calling you unfair while "
     "everyone watches. How do you handle it?"),
    ("Scenario: staff abuse report",
     "SCENARIO — A member DMs you saying another staff member abused their power. You have no proof yet. "
     "What do you do?"),
    ("Scenario: raid",
     "SCENARIO — A raid starts: a dozen new accounts flood chat with invite links and nobody senior is "
     "online. What are your first three moves?"),
    ("Weakness & growth",
     "Name one real weakness you have and what you're doing to improve it. Then tell us about one mistake "
     "you've made in a community and what it taught you."),
    ("Your idea",
     "Give one concrete idea to help the server grow or stay active (an event, a system, a change) "
     "and how you would help make it happen."),
    ("Agreement",
     "Do you understand and agree that: leaking staff-only information gets you demoted, 3 active staff "
     "strikes get you demoted, you must follow server rules, Roblox TOS and Discord TOS, you will tell the "
     "Manager Team if you'll be inactive, and Trial Moderators are supervised and can be removed at any time?\n\n"
     "Type **I agree** and add anything else we should know."),
]

HELPER_APP_QUESTIONS = [
    ("About you",
     "How old are you, what's your timezone, and what hours are you usually online?"),
    ("Game knowledge",
     "Explain to a brand-new player how to get started in Steal A Galacticrot, as if you were helping "
     "them in chat right now (4–6 sentences)."),
    ("Why Helper",
     "Why do you want to be a Helper here? Skip the generic answer — what do you enjoy about helping people?"),
    ("Experience",
     "Have you helped or supported people in a community before (Discord, Roblox, games)? What did you do? "
     "If not, tell us how you already help people here."),
    ("Scenario: repeat question",
     "SCENARIO — The same question has been asked in chat five times today and a member asks it again. "
     "How do you answer?"),
    ("Scenario: rule break",
     "SCENARIO — You see someone breaking a server rule. Helpers can't warn, timeout, kick or ban. "
     "What exactly do you do?"),
    ("Scenario: left out",
     "SCENARIO — A new member tells you they feel left out and that some people keep picking on them. "
     "How do you help?"),
    ("Scenario: begging",
     "SCENARIO — A member keeps begging you for free items, roles or a promotion because \"you're a Helper\". "
     "How do you respond?"),
    ("Your idea",
     "Share one idea to make new members feel welcome or to keep chat active, and how you would help "
     "make it happen."),
    ("Strengths & weakness",
     "What are your strongest traits for this role, and what's one real weakness you're working on?"),
    ("Agreement",
     "Do you understand that Helpers are not moderators and cannot warn, timeout, kick or ban, that you must "
     "follow server rules, Roblox TOS and Discord TOS, and that you can be removed if you're inactive or "
     "misuse the role?\n\nType **I agree** and add anything else we should know."),
]

db.execute("""CREATE TABLE IF NOT EXISTS applications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    app_type TEXT NOT NULL,
    answers TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    reviewer_id INTEGER,
    message_id INTEGER,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    reviewed_at TEXT
)""")
db.execute(
    "CREATE INDEX IF NOT EXISTS idx_apps_user ON applications(guild_id, user_id, app_type, status)"
)
db.commit()

# In-progress DM questionnaires: user_id -> state dict
_active_app_sessions = {}

APP_DENY_COOLDOWN_DAYS = 7              # denied applicants must wait this long to reapply
APP_SESSION_TIMEOUT_SECONDS = 30 * 60   # DM questionnaire expires after this much silence
APP_MAX_ANSWER_LENGTH = 1000
APP_EMBED_ANSWER_LIMIT = 350            # per-answer preview size inside review embeds (6000 char embed cap)

db.execute("""CREATE TABLE IF NOT EXISTS app_settings (
    guild_id INTEGER NOT NULL,
    app_type TEXT NOT NULL,
    is_open INTEGER NOT NULL DEFAULT 1,
    panel_channel_id INTEGER,
    panel_message_id INTEGER,
    PRIMARY KEY (guild_id, app_type)
)""")
db.commit()


def _app_label(app_type):
    return "Staff Application" if app_type == "staff" else "Helper Application"


def _app_is_open(guild_id, app_type):
    row = db.execute(
        "SELECT is_open FROM app_settings WHERE guild_id=? AND app_type=?", (guild_id, app_type)
    ).fetchone()
    return True if row is None else bool(row[0])


def _app_set_open(guild_id, app_type, is_open):
    db.execute(
        "INSERT INTO app_settings(guild_id, app_type, is_open) VALUES(?,?,?) "
        "ON CONFLICT(guild_id, app_type) DO UPDATE SET is_open=excluded.is_open",
        (guild_id, app_type, 1 if is_open else 0),
    )
    db.commit()


def _app_set_panel(guild_id, app_type, channel_id, message_id):
    db.execute(
        "INSERT INTO app_settings(guild_id, app_type, panel_channel_id, panel_message_id) VALUES(?,?,?,?) "
        "ON CONFLICT(guild_id, app_type) DO UPDATE SET "
        "panel_channel_id=excluded.panel_channel_id, panel_message_id=excluded.panel_message_id",
        (guild_id, app_type, channel_id, message_id),
    )
    db.commit()


def _app_pending_count(guild_id, app_type):
    return db.execute(
        "SELECT COUNT(*) FROM applications WHERE guild_id=? AND app_type=? AND status='pending'",
        (guild_id, app_type),
    ).fetchone()[0]


def _app_queue_position(guild_id, app_type, app_id):
    return db.execute(
        "SELECT COUNT(*) FROM applications WHERE guild_id=? AND app_type=? AND status='pending' AND id<=?",
        (guild_id, app_type, app_id),
    ).fetchone()[0]


def _app_db_time(text):
    """sqlite CURRENT_TIMESTAMP text -> unix seconds (or None)."""
    try:
        return int(datetime.strptime(str(text), "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp())
    except (TypeError, ValueError):
        return None


def _app_cooldown_until(guild_id, user_id, app_type):
    """Unix time when a denied applicant may reapply, or None if they can apply now."""
    row = db.execute(
        "SELECT reviewed_at FROM applications WHERE guild_id=? AND user_id=? AND app_type=? "
        "AND status='denied' ORDER BY id DESC LIMIT 1",
        (guild_id, user_id, app_type),
    ).fetchone()
    denied_at = _app_db_time(row[0]) if row else None
    if denied_at is None:
        return None
    until = denied_at + APP_DENY_COOLDOWN_DAYS * 86400
    return until if until > time.time() else None


def _add_answer_fields(embed, answers):
    """Add answers as fields, trimmed so the embed stays under Discord's 6000-char cap.
    The per-answer size adapts to how many questions there are.
    Returns True if anything was trimmed (caller should attach the full text file)."""
    names_len = sum(min(len(str(n)), 256) for n in answers)
    budget = max(0, 4300 - names_len)
    limit = max(120, min(APP_EMBED_ANSWER_LIMIT, budget // max(1, len(answers))))
    trimmed = False
    for name, value in answers.items():
        text = discord.utils.escape_mentions(str(value))
        if len(text) > limit:
            text = text[:limit].rstrip() + "…"
            trimmed = True
        embed.add_field(name=str(name)[:256], value=text or "—", inline=False)
    return trimmed


def _app_answers_file(app_id, answers):
    from io import BytesIO
    lines = [f"Application #{app_id}", ""]
    for name, value in answers.items():
        lines += [str(name), str(value), ""]
    return discord.File(BytesIO("\n".join(lines).encode("utf-8")), filename=f"application-{app_id}.txt")


def _app_can_post_panel(member):
    if member is None:
        return False
    return (
        getattr(member, "id", None) in SPECIAL_USERS
        or getattr(member, "id", None) == getattr(member.guild, "owner_id", None)
        or (getattr(member, "guild_permissions", None) and member.guild_permissions.administrator)
        or has_staff_rank(member, 5)
    )


def _app_can_review(member):
    """Manager Team role (or special / owner / admin) may accept or deny."""
    if member is None:
        return False
    if getattr(member, "id", None) in SPECIAL_USERS:
        return True
    if getattr(member, "id", None) == getattr(member.guild, "owner_id", None):
        return True
    if getattr(member, "guild_permissions", None) and member.guild_permissions.administrator:
        return True
    return MANAGER_TEAM_ROLE_ID in member_role_ids(member)


def build_staff_app_panel_embed():
    embed = discord.Embed(
        title="🛡️  Staff Applications",
        description=(
            "Want a real say in how **Steal A Galacticrot** is run?\n"
            "We're recruiting dependable members to join the staff team as **Trial Moderators**.\n\n"
            "Staff keep the community safe, fair and fun — and the people who do it well move up."
        ),
        color=GALAXY_ACCENT,
        timestamp=discord.utils.utcnow(),
    )
    embed.add_field(
        name="🎁  What you get",
        value=(
            "• **Trial Moderator** and **Staff Team** roles\n"
            "• Access to the staff guidelines, commands and alerts channels\n"
            "• Moderation tools, plus guidance from the Manager Team while you're on trial\n"
            f"• A fair strike system — strikes expire after **{STAFF_STRIKE_EXPIRE_DAYS} days**"
        ),
        inline=False,
    )
    embed.add_field(
        name="📈  Growth path",
        value=(
            "Trial Moderator → Moderator → Senior Moderator → Head Moderator → Admin and beyond.\n"
            "Reliable, high-quality work gets noticed."
        ),
        inline=False,
    )
    embed.add_field(
        name="✅  What we look for",
        value=(
            "• Consistent activity and a good reputation in the server\n"
            "• Solid knowledge of the rules and Discord's Terms of Service\n"
            "• Calm, fair judgment under pressure\n"
            "• Honesty, maturity and teamwork"
        ),
        inline=False,
    )
    embed.add_field(
        name="📝  How it works",
        value=(
            f"1. Press **Apply** — the bot DMs you **{len(STAFF_APP_QUESTIONS)}** questions "
            "(about 10–15 minutes, including real scenarios)\n"
            "2. Review your answers, then submit\n"
            "3. The Manager Team reviews it and you get the decision by DM"
        ),
        inline=False,
    )
    embed.add_field(
        name="⚠️  Before you apply",
        value=(
            "Be honest and detailed. Copy-pasted, rushed or low-effort applications are denied. "
            f"If denied, you can reapply after **{APP_DENY_COOLDOWN_DAYS} days**."
        ),
        inline=False,
    )
    embed.set_footer(text="Steal A Galacticrot  ·  Role Management")
    return embed


def build_helper_app_panel_embed():
    embed = discord.Embed(
        title="🤝  Helper Applications",
        description=(
            "Love helping people? Become a **Helper** and be the friendly face that makes "
            "**Steal A Galacticrot** feel like home.\n\n"
            "This is **not** a moderation position — Helpers guide and support; they don't "
            "warn, timeout, kick or ban."
        ),
        color=GALAXY_ACCENT,
        timestamp=discord.utils.utcnow(),
    )
    embed.add_field(
        name="🎁  What you get",
        value=(
            "• **Helper** and **Staff Team** roles\n"
            "• Access to the staff guidelines, commands and alerts channels\n"
            "• A real role in how new members experience the server\n"
            "• A place on the team where reliable work gets noticed"
        ),
        inline=False,
    )
    embed.add_field(
        name="🧭  What Helpers do",
        value=(
            "• Welcome new members and point them to the right channels\n"
            "• Answer common questions about the game and the server\n"
            "• Report rule-breaking to staff instead of handling it yourself\n"
            "• Help keep chat friendly and active, and support events"
        ),
        inline=False,
    )
    embed.add_field(
        name="✅  What we look for",
        value=(
            "• Patient, clear and friendly communication\n"
            "• Good knowledge of the game, the rules and the server layout\n"
            "• Consistent presence in the community"
        ),
        inline=False,
    )
    embed.add_field(
        name="📝  How it works",
        value=(
            f"1. Press **Apply** — the bot DMs you **{len(HELPER_APP_QUESTIONS)}** questions "
            "(about 10 minutes, including real scenarios)\n"
            "2. Review your answers, then submit\n"
            "3. The Manager Team reviews it and you get the decision by DM"
        ),
        inline=False,
    )
    embed.add_field(
        name="⚠️  Before you apply",
        value=(
            "Answer honestly and in detail. Rushed or low-effort applications are denied. "
            f"If denied, you can reapply after **{APP_DENY_COOLDOWN_DAYS} days**."
        ),
        inline=False,
    )
    embed.set_footer(text="Steal A Galacticrot  ·  Role Management")
    return embed


def build_app_panel(kind, guild):
    """Panel embed + view with a live Open/Closed status and pending count."""
    embed = build_staff_app_panel_embed() if kind == "staff" else build_helper_app_panel_embed()
    is_open = _app_is_open(guild.id, kind)
    pending = _app_pending_count(guild.id, kind)
    status = (
        "🟢 **Open** — applications are being accepted"
        if is_open else
        "🔴 **Closed** — not accepting applications right now"
    )
    embed.insert_field_at(0, name="Status", value=f"{status}\n📥 **{pending}** awaiting review", inline=False)
    if guild.icon:
        embed.set_thumbnail(url=guild.icon.url)
    view_cls = StaffAppPanelView if kind == "staff" else HelperAppPanelView
    return embed, view_cls(closed=not is_open)


async def _refresh_app_panel(guild, kind):
    """Re-render the posted panel so its status / pending count stay current."""
    row = db.execute(
        "SELECT panel_channel_id, panel_message_id FROM app_settings WHERE guild_id=? AND app_type=?",
        (guild.id, kind),
    ).fetchone()
    if not row or not row[0] or not row[1]:
        return
    try:
        channel = await fetch_guild_text_channel(guild, row[0])
        if channel is None:
            return
        msg = await channel.fetch_message(row[1])
        embed, view = build_app_panel(kind, guild)
        await msg.edit(embed=embed, view=view)
    except (discord.NotFound, discord.Forbidden, discord.HTTPException):
        pass
    except Exception:
        logger.exception("Could not refresh %s application panel", kind)


def _app_questions(app_type):
    return STAFF_APP_QUESTIONS if app_type == "staff" else HELPER_APP_QUESTIONS


async def _dm_app_question(user, session):
    """Send the current question (or finish) to the applicant via DM."""
    questions = session["questions"]
    idx = session["index"]
    total = len(questions)
    if idx >= total:
        return await _send_app_review(user, session)

    short, q = questions[idx]
    label = "Staff Application" if session["app_type"] == "staff" else "Helper Application"
    filled = round((idx + 1) / total * 10)
    bar = "▰" * filled + "▱" * (10 - filled)
    embed = discord.Embed(
        title=label,
        description=f"`{bar}`  **Question {idx + 1} of {total}**\n\n**{short}**\n{q}",
        color=GALAXY_ACCENT,
        timestamp=discord.utils.utcnow(),
    )
    embed.set_footer(text="Reply in this DM · type cancel to stop · Steal A Galacticrot · Role Management")
    try:
        await user.send(embed=embed)
        return True
    except (discord.Forbidden, discord.HTTPException):
        _active_app_sessions.pop(user.id, None)
        return False


async def _send_app_review(user, session):
    """Show the applicant their answers with Submit / Restart / Cancel before anything is posted."""
    session["stage"] = "review"
    session["last_activity"] = time.time()
    embed = discord.Embed(
        title=f"Review your {_app_label(session['app_type'])}",
        description=(
            "Check your answers below.\n"
            "✅ **Submit** sends it to the Manager Team\n"
            "🔄 **Restart** lets you answer everything again\n"
            "✖️ **Cancel** withdraws it"
        ),
        color=GALAXY_ACCENT,
        timestamp=discord.utils.utcnow(),
    )
    for i, ((q_short, _full), a) in enumerate(zip(session["questions"], session["answers"]), start=1):
        a_text = discord.utils.escape_mentions(a)
        if len(a_text) > 250:
            a_text = a_text[:250].rstrip() + "…"
        embed.add_field(name=f"{i}. {q_short}", value=a_text or "—", inline=False)
    embed.set_footer(text="Steal A Galacticrot  ·  Role Management")
    view = AppConfirmView(user.id)
    try:
        view.message = await user.send(embed=embed, view=view)
    except (discord.Forbidden, discord.HTTPException):
        _active_app_sessions.pop(user.id, None)
        return False
    session["review_view"] = view
    return True


class AppConfirmView(discord.ui.View):
    """DM buttons shown after the last question."""

    def __init__(self, user_id):
        super().__init__(timeout=APP_SESSION_TIMEOUT_SECONDS)
        self.user_id = user_id
        self.message = None

    async def interaction_check(self, interaction: discord.Interaction):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("This isn’t your application.", ephemeral=True)
            return False
        return True

    def _session(self):
        sess = _active_app_sessions.get(self.user_id)
        return sess if sess and sess.get("stage") == "review" else None

    async def _lock(self, interaction):
        for item in self.children:
            item.disabled = True
        await interaction.response.edit_message(view=self)
        self.stop()

    @discord.ui.button(label="Submit", emoji="✅", style=discord.ButtonStyle.success)
    async def submit_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        session = self._session()
        await self._lock(interaction)
        if session is None:
            return await interaction.followup.send("This application is no longer active.", ephemeral=True)
        await _finish_app_session(interaction.user, session)

    @discord.ui.button(label="Restart", emoji="🔄", style=discord.ButtonStyle.secondary)
    async def restart_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        session = self._session()
        await self._lock(interaction)
        if session is None:
            return await interaction.followup.send("This application is no longer active.", ephemeral=True)
        session["answers"] = []
        session["index"] = 0
        session["stage"] = "questions"
        session["last_activity"] = time.time()
        await _dm_app_question(interaction.user, session)

    @discord.ui.button(label="Cancel", emoji="✖️", style=discord.ButtonStyle.danger)
    async def cancel_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        _active_app_sessions.pop(self.user_id, None)
        await self._lock(interaction)
        await interaction.followup.send(embed=build_galaxy_embed(
            "Application cancelled. You can start again from the panel anytime.",
            title="Application",
            color=WARN_COLOR,
            footer="Steal A Galacticrot  ·  Role Management",
        ))

    async def on_timeout(self):
        sess = _active_app_sessions.get(self.user_id)
        if sess is not None and sess.get("review_view") is self:
            _active_app_sessions.pop(self.user_id, None)
        for item in self.children:
            item.disabled = True
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                pass


async def _finish_app_session(user, session):
    """All questions answered — post to pending and confirm to the user."""
    _active_app_sessions.pop(user.id, None)
    guild = bot.get_guild(session["guild_id"])
    if guild is None:
        try:
            await user.send("Couldn’t find the server anymore. Tell staff your answers were lost.")
        except (discord.Forbidden, discord.HTTPException):
            pass
        return False

    answers = {}
    questions = session["questions"]
    for i, ans in enumerate(session["answers"]):
        label = questions[i][0] if i < len(questions) else f"Q{i + 1}"
        # Keep field names short for embeds
        short = label if len(label) <= 250 else label[:247] + "..."
        answers[f"{i + 1}. {short}"] = ans

    answers_json = json.dumps(answers, ensure_ascii=False)
    app_type = session["app_type"]
    cursor = db.execute(
        "INSERT INTO applications(guild_id, user_id, app_type, answers, status) VALUES(?,?,?,?, 'pending')",
        (guild.id, user.id, app_type, answers_json),
    )
    db.commit()
    app_id = cursor.lastrowid

    pending = await fetch_guild_text_channel(guild, APP_PENDING_CHANNEL_ID)
    if pending is None or not hasattr(pending, "send"):
        try:
            await user.send(
                "Your answers were saved but the pending channel is unavailable. "
                "Please contact staff with your application ID: "
                f"**#{app_id}**."
            )
        except (discord.Forbidden, discord.HTTPException):
            pass
        return False

    title = "STAFF APPLICATION" if app_type == "staff" else "HELPER APPLICATION"
    embed = discord.Embed(
        title=f"GALAXY  /  {title}",
        description=f"From <@{user.id}> (`{user.id}`)",
        color=GALAXY_ACCENT,
        timestamp=discord.utils.utcnow(),
    )
    try:
        embed.set_thumbnail(url=user.display_avatar.url)
    except Exception:
        pass
    _trimmed = _add_answer_fields(embed, answers)
    _prev = db.execute(
        "SELECT status, COUNT(*) FROM applications WHERE guild_id=? AND user_id=? AND id<>? GROUP BY status",
        (guild.id, user.id, app_id),
    ).fetchall()
    _prev_txt = " · ".join(f"{n} {st}" for st, n in _prev) or "none"
    _m = guild.get_member(user.id)
    _joined = (
        f"<t:{int(_m.joined_at.timestamp())}:R>" if _m is not None and _m.joined_at else "unknown"
    )
    embed.add_field(
        name="Submission stats",
        value=(
            f"UserId: `{user.id}`\n"
            f"Username: `{user.name}`\n"
            f"User: <@{user.id}>\n"
            f"Joined guild: {_joined}\n"
            f"Account created: <t:{int(user.created_at.timestamp())}:R>\n"
            f"Previous applications: {_prev_txt}\n"
            f"Submitted: <t:{int(time.time())}:R>"
        ),
        inline=False,
    )
    embed.set_footer(text=f"{app_id}  ·  PENDING  ·  Steal A Galacticrot  ·  Role Management")

    ping = f"<@&{MANAGER_TEAM_ROLE_ID}>"
    allowed = discord.AllowedMentions(roles=[discord.Object(id=MANAGER_TEAM_ROLE_ID)])
    try:
        msg = await pending.send(
            content=(
                f"{ping} — new **{app_type}** application from <@{user.id}>. "
                f"Review with the buttons below."
            ),
            embed=embed,
            view=ApplicationReviewView(),
            allowed_mentions=allowed,
            **({"file": _app_answers_file(app_id, answers)} if _trimmed else {}),
        )
    except (discord.Forbidden, discord.HTTPException):
        logger.exception("Failed to post application #%s to pending", app_id)
        try:
            await user.send(
                f"Couldn’t post your application to the review channel. "
                f"Tell staff — application ID **#{app_id}**."
            )
        except (discord.Forbidden, discord.HTTPException):
            pass
        return False

    db.execute("UPDATE applications SET message_id=? WHERE id=?", (msg.id, app_id))
    db.commit()
    asyncio.create_task(_refresh_app_panel(guild, app_type))

    try:
        await user.send(embed=build_galaxy_embed(
            f"Your application **#{app_id}** has been submitted.\n"
            f"Queue position: **{_app_queue_position(guild.id, app_type, app_id)}**\n"
            "You’ll get a DM here when it’s accepted or denied — sit tight.",
            title="Application Submitted",
            color=SUCCESS_COLOR,
            footer="Steal A Galacticrot  ·  Role Management",
        ))
    except (discord.Forbidden, discord.HTTPException):
        pass
    return True


def _app_start_dm_embed(app_type: str):
    total = len(_app_questions(app_type))
    embed = discord.Embed(
        title="Staff Application" if app_type == "staff" else "Helper Application",
        description=(
            f"Your application has started.\n\n"
            f"You'll answer **{total}** questions in this DM — take your time and write in full sentences. "
            f"Honest, detailed answers get accepted far more often than quick ones.\n\n"
            f"• Each answer can be up to {APP_MAX_ANSWER_LENGTH} characters\n"
            f"• You'll review everything before it's submitted\n"
            f"• Type `cancel` at any time to withdraw"
        ),
        color=GALAXY_ACCENT,
        timestamp=discord.utils.utcnow(),
    )
    embed.set_footer(text="Steal A Galacticrot  ·  Role Management")
    return embed


async def _show_my_app_status(interaction: discord.Interaction, app_type: str):
    """Ephemeral card: the applicant's recent applications of this type."""
    if interaction.guild is None:
        return await interaction.response.send_message("Server only.", ephemeral=True)
    rows = db.execute(
        "SELECT id, status, created_at FROM applications WHERE guild_id=? AND user_id=? AND app_type=? "
        "ORDER BY id DESC LIMIT 5",
        (interaction.guild.id, interaction.user.id, app_type),
    ).fetchall()
    icons = {"pending": "🟡", "accepted": "🟢", "denied": "🔴"}
    lines = []
    for app_id, status, created in rows:
        ts = _app_db_time(created)
        when = f"<t:{ts}:R>" if ts else "—"
        lines.append(f"{icons.get(status, '⚪')} **#{app_id}** · {status.title()} · submitted {when}")
    if not lines:
        lines = [f"You haven’t submitted a {_app_label(app_type).lower()} yet. Press **Apply** to start one."]
    cooldown = _app_cooldown_until(interaction.guild.id, interaction.user.id, app_type)
    if cooldown:
        lines.append(f"\n⏳ You can reapply <t:{cooldown}:R>.")
    if not _app_is_open(interaction.guild.id, app_type):
        lines.append("\n🔴 Applications are currently **closed**.")
    await interaction.response.send_message(
        embed=build_galaxy_embed(
            "\n".join(lines),
            title=f"Your {_app_label(app_type)}s",
            color=GALAXY_ACCENT,
            footer="Steal A Galacticrot  ·  Role Management",
        ),
        ephemeral=True,
    )


async def _open_application_modal(interaction: discord.Interaction, app_type: str):
    """Start a DM questionnaire after the Apply button is pressed."""
    if app_type not in ("staff", "helper"):
        return await interaction.response.send_message("This panel is broken. Tell staff.", ephemeral=True)
    if interaction.guild is None or not isinstance(interaction.user, discord.Member):
        return await interaction.response.send_message(
            "Applications have to be started from inside the server.", ephemeral=True
        )

    if not _app_is_open(interaction.guild.id, app_type):
        return await interaction.response.send_message(
            embed=build_galaxy_embed(
                "Applications for this role are **closed** right now. Check back later.",
                title="Applications closed",
                color=ERROR_COLOR,
                footer="Steal A Galacticrot  ·  Role Management",
            ),
            ephemeral=True,
        )
    cooldown = _app_cooldown_until(interaction.guild.id, interaction.user.id, app_type)
    if cooldown:
        return await interaction.response.send_message(
            embed=build_galaxy_embed(
                f"Your last application was denied. You can reapply <t:{cooldown}:R> (<t:{cooldown}:f>).",
                title="Application cooldown",
                color=WARN_COLOR,
                footer="Steal A Galacticrot  ·  Role Management",
            ),
            ephemeral=True,
        )

    existing = db.execute(
        "SELECT id FROM applications WHERE guild_id=? AND user_id=? AND app_type=? AND status='pending'",
        (interaction.guild.id, interaction.user.id, app_type),
    ).fetchone()
    if existing:
        return await interaction.response.send_message(
            "You already have a pending application of this type. Wait for a decision.",
            ephemeral=True,
        )

    role_id = ROLE_IDS["trial_moderator"] if app_type == "staff" else HELPER_ROLE_ID
    if any(r.id == role_id for r in interaction.user.roles):
        label = "Trial Moderator" if app_type == "staff" else "Helper"
        return await interaction.response.send_message(
            f"You already have the **{label}** role.",
            ephemeral=True,
        )

    _old = _active_app_sessions.get(interaction.user.id)
    if _old is not None and time.time() - _old.get("last_activity", 0) > APP_SESSION_TIMEOUT_SECONDS:
        _active_app_sessions.pop(interaction.user.id, None)  # abandoned — let them start fresh
        _old = None
    if _old is not None:
        return await interaction.response.send_message(
            "You already have an application in progress in your DMs. "
            "Finish it or type `cancel` there first.",
            ephemeral=True,
        )

    # Open / verify DM before claiming the session
    try:
        dm_message = await interaction.user.send(embed=_app_start_dm_embed(app_type))
    except (discord.Forbidden, discord.HTTPException):
        return await interaction.response.send_message(
            "I can’t DM you. Open your DMs (Privacy Settings → allow server members / messages from bots) and try again.",
            ephemeral=True,
        )

    session = {
        "guild_id": interaction.guild.id,
        "app_type": app_type,
        "questions": list(_app_questions(app_type)),
        "answers": [],
        "index": 0,
        "stage": "questions",
        "last_activity": time.time(),
    }
    _active_app_sessions[interaction.user.id] = session
    started_embed = discord.Embed(
        title="Application started",
        description="Application has been started in your direct messages!",
        color=APP_STARTED_GREEN,
    )
    jump_view = discord.ui.View()
    jump_view.add_item(discord.ui.Button(
        label="Jump to application",
        emoji="↗️",
        style=discord.ButtonStyle.link,
        url=f"https://discord.com/channels/@me/{dm_message.channel.id}",
    ))
    await interaction.response.send_message(embed=started_embed, view=jump_view, ephemeral=True)
    ok = await _dm_app_question(interaction.user, session)
    if not ok:
        await interaction.followup.send(
            "Couldn’t send the first question. Check your DMs and try again.",
            ephemeral=True,
        )


class StaffAppPanelView(discord.ui.View):
    def __init__(self, closed=False):
        super().__init__(timeout=None)
        self.apply_button.disabled = closed

    @discord.ui.button(
        label="Apply", emoji="📝", style=discord.ButtonStyle.primary,
        custom_id="galaxy_app:apply:staff",
    )
    async def apply_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await _open_application_modal(interaction, "staff")

    @discord.ui.button(
        label="My status", emoji="📋", style=discord.ButtonStyle.secondary,
        custom_id="galaxy_app:status:staff",
    )
    async def status_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await _show_my_app_status(interaction, "staff")


class HelperAppPanelView(discord.ui.View):
    def __init__(self, closed=False):
        super().__init__(timeout=None)
        self.apply_button.disabled = closed

    @discord.ui.button(
        label="Apply", emoji="📝", style=discord.ButtonStyle.primary,
        custom_id="galaxy_app:apply:helper",
    )
    async def apply_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await _open_application_modal(interaction, "helper")

    @discord.ui.button(
        label="My status", emoji="📋", style=discord.ButtonStyle.secondary,
        custom_id="galaxy_app:status:helper",
    )
    async def status_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await _show_my_app_status(interaction, "helper")


async def _repost_app_decision(guild, *, app_id, app_type, user_id, answers_json, status, reviewer, roles_note):
    """Send a copy of the application to the accepted or denied channel."""
    channel_id = APP_ACCEPTED_CHANNEL_ID if status == "accepted" else APP_DENIED_CHANNEL_ID
    channel = await fetch_guild_text_channel(guild, channel_id)
    if channel is None or not hasattr(channel, "send"):
        return
    try:
        answers = json.loads(answers_json) if answers_json else {}
    except (TypeError, json.JSONDecodeError):
        answers = {"Raw": str(answers_json)[:1000]}
    title = "STAFF APPLICATION" if app_type == "staff" else "HELPER APPLICATION"
    color = SUCCESS_COLOR if status == "accepted" else ERROR_COLOR
    embed = discord.Embed(
        title=f"GALAXY  /  {title} · {status.upper()}",
        description=f"Applicant: <@{user_id}> (`{user_id}`)",
        color=color,
        timestamp=discord.utils.utcnow(),
    )
    trimmed = _add_answer_fields(embed, dict(list(answers.items())[:15]))
    embed.add_field(
        name="Decision",
        value=f"**{status.title()}** by {reviewer.mention}\n{roles_note}",
        inline=False,
    )
    embed.set_footer(text=f"#{app_id}  ·  Steal A Galacticrot  ·  Role Management")
    try:
        await channel.send(
            embed=embed,
            allowed_mentions=discord.AllowedMentions.none(),
            **({"file": _app_answers_file(app_id, answers)} if trimmed else {}),
        )
    except (discord.Forbidden, discord.HTTPException):
        logger.exception("Could not post %s application #%s", status, app_id)


class AppTicketCloseView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Close ticket", emoji="🔒", style=discord.ButtonStyle.danger,
                       custom_id="galaxy_app:ticket_close")
    async def close_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            return await interaction.response.send_message("Server only.", ephemeral=True)
        if not _app_can_review(interaction.user):
            return await interaction.response.send_message(
                "Only the **Manager Team** can close this ticket.", ephemeral=True
            )
        await interaction.response.send_message(
            f"🔒 Ticket closed by {interaction.user.mention}. Deleting in 5 seconds…",
            allowed_mentions=discord.AllowedMentions.none(),
        )
        channel = interaction.channel
        asyncio.create_task(send_mod_log(
            interaction.guild,
            f"🔒 **Application ticket closed**\n"
            f"Channel: #{getattr(channel, 'name', '?')}\n"
            f"Closed by: {interaction.user} (`{interaction.user.id}`)",
        ))
        await asyncio.sleep(5)
        try:
            await channel.delete(reason=f"Application ticket closed by {interaction.user}")
        except (discord.Forbidden, discord.HTTPException):
            logger.exception("Could not delete application ticket channel")


class AppReasonModal(discord.ui.Modal):
    reason = discord.ui.TextInput(
        label="Reason",
        style=discord.TextStyle.paragraph,
        max_length=500,
        required=True,
    )

    def __init__(self, decision: str, message: discord.Message):
        super().__init__(title=f"{decision.title()} with reason")
        self.decision = decision
        self.message = message

    async def on_submit(self, interaction: discord.Interaction):
        view = ApplicationReviewView()
        data = await view._load(interaction, self.message)
        if data is None:
            return
        await interaction.response.defer(ephemeral=True)
        if self.decision == "accept":
            await view._do_accept(interaction, self.message, data, str(self.reason.value))
        else:
            await view._do_deny(interaction, self.message, data, str(self.reason.value))


class ApplicationReviewView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    async def _load(self, interaction: discord.Interaction, message=None):
        message = message or interaction.message
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message("Server only.", ephemeral=True)
            return None
        if not _app_can_review(interaction.user):
            await interaction.response.send_message(
                "Only the **Manager Team** can review applications.",
                ephemeral=True,
            )
            return None
        row = db.execute(
            "SELECT id, user_id, app_type, status, answers FROM applications "
            "WHERE guild_id=? AND message_id=?",
            (interaction.guild.id, message.id),
        ).fetchone()
        if row is None:
            await interaction.response.send_message("Application record not found.", ephemeral=True)
            return None
        app_id, user_id, app_type, status, answers = row
        return {
            "id": int(app_id),
            "user_id": int(user_id),
            "app_type": app_type,
            "status": status,
            "answers": answers or "{}",
        }

    async def _load_pending(self, interaction, message=None):
        data = await self._load(interaction, message)
        if data is None:
            return None
        if data["status"] != "pending":
            await interaction.response.send_message(
                f"This application was already **{data['status']}**.",
                ephemeral=True,
            )
            return None
        return data

    @staticmethod
    async def _delete_pending_message(message):
        try:
            await message.delete()
        except discord.NotFound:
            pass
        except (discord.Forbidden, discord.HTTPException):
            logger.exception("Could not delete pending application message")

    async def _do_accept(self, interaction, message, data, reason=None):
        guild = interaction.guild
        member = guild.get_member(data["user_id"])
        if member is None:
            try:
                member = await guild.fetch_member(data["user_id"])
            except (discord.NotFound, discord.HTTPException):
                member = None

        roles_to_add = []
        if data["app_type"] == "staff":
            role = guild.get_role(ROLE_IDS["trial_moderator"])
            staff_team = guild.get_role(STAFF_TEAM_ROLE_ID)
            if role:
                roles_to_add.append(role)
            if staff_team:
                roles_to_add.append(staff_team)
            role_label = "Trial Moderator + Staff Team"
        else:
            helper = guild.get_role(HELPER_ROLE_ID)
            staff_team = guild.get_role(STAFF_TEAM_ROLE_ID)
            if helper:
                roles_to_add.append(helper)
            if staff_team:
                roles_to_add.append(staff_team)
            role_label = "Helper + Staff Team"

        role_ok = False
        role_error = None
        if member is None:
            role_error = "Member left the server — roles not assigned."
        elif not roles_to_add:
            role_error = "Target role(s) missing from the server."
        else:
            try:
                await member.add_roles(
                    *roles_to_add,
                    reason=f"{data['app_type']} application accepted by {interaction.user}",
                )
                role_ok = True
            except discord.Forbidden:
                role_error = "Missing permission / role hierarchy to assign the role(s)."
            except discord.HTTPException:
                role_error = "Discord rejected the role assignment."

        db.execute(
            "UPDATE applications SET status='accepted', reviewer_id=?, reviewed_at=CURRENT_TIMESTAMP WHERE id=?",
            (interaction.user.id, data["id"]),
        )
        db.commit()

        roles_note = (
            f"Roles: **{role_label}** · assigned."
            if role_ok
            else f"Roles: **{role_label}** · not assigned — {role_error}"
        )
        if reason:
            roles_note += f"\nReason: {reason}"

        # Repost to accepted channel FIRST, then remove it from pending
        await _repost_app_decision(
            guild,
            app_id=data["id"],
            app_type=data["app_type"],
            user_id=data["user_id"],
            answers_json=data["answers"],
            status="accepted",
            reviewer=interaction.user,
            roles_note=roles_note,
        )
        await self._delete_pending_message(message)
        asyncio.create_task(_refresh_app_panel(guild, data["app_type"]))

        if member is not None:
            try:
                note = (
                    f"Your **{data['app_type']}** application was **accepted**.\n"
                    f"You received: **{role_label}**."
                    if role_ok
                    else (
                        f"Your **{data['app_type']}** application was **accepted**.\n"
                        f"Staff still need to hand you **{role_label}** manually."
                    )
                )
                if reason:
                    note += f"\n\n**Reason:** {reason}"
                note += (
                    "\n\n**Go to these channels:**\n"
                    f"• <#{STAFF_GUIDELINES_APP_CHANNEL_ID}> — staff guidelines\n"
                    f"• <#{STAFF_COMMANDS_CHANNEL_ID}> — staff commands\n"
                    f"• <#{STAFF_ALERTS_CHANNEL_ID}> — staff alerts"
                )
                channel_view = discord.ui.View()
                for _label, _cid in (
                    ("Staff Guidelines", STAFF_GUIDELINES_APP_CHANNEL_ID),
                    ("Staff Commands", STAFF_COMMANDS_CHANNEL_ID),
                    ("Staff Alerts", STAFF_ALERTS_CHANNEL_ID),
                ):
                    channel_view.add_item(discord.ui.Button(
                        label=_label,
                        style=discord.ButtonStyle.link,
                        url=f"https://discord.com/channels/{guild.id}/{_cid}",
                    ))
                await member.send(embed=build_galaxy_embed(
                    note,
                    title="Application Accepted",
                    color=SUCCESS_COLOR,
                    footer="Steal A Galacticrot  ·  Role Management",
                ), view=channel_view)
            except (discord.Forbidden, discord.HTTPException):
                pass

        await interaction.followup.send(
            f"Accepted **#{data['id']}**."
            + (" Roles assigned." if role_ok else f" Role issue: {role_error}"),
            ephemeral=True,
        )
        asyncio.create_task(send_mod_log(
            guild,
            f"✅ **Application accepted**\n"
            f"Type: {data['app_type']}\n"
            f"Applicant: <@{data['user_id']}> (`{data['user_id']}`)\n"
            f"Reviewer: {interaction.user} (`{interaction.user.id}`)\n"
            f"{roles_note}",
        ))

    async def _do_deny(self, interaction, message, data, reason=None):
        guild = interaction.guild

        db.execute(
            "UPDATE applications SET status='denied', reviewer_id=?, reviewed_at=CURRENT_TIMESTAMP WHERE id=?",
            (interaction.user.id, data["id"]),
        )
        db.commit()

        note = "No roles assigned."
        if reason:
            note += f"\nReason: {reason}"

        await _repost_app_decision(
            guild,
            app_id=data["id"],
            app_type=data["app_type"],
            user_id=data["user_id"],
            answers_json=data["answers"],
            status="denied",
            reviewer=interaction.user,
            roles_note=note,
        )
        await self._delete_pending_message(message)
        asyncio.create_task(_refresh_app_panel(guild, data["app_type"]))

        member = guild.get_member(data["user_id"])
        if member is not None:
            try:
                text = (
                    f"Your **{data['app_type']}** application was **denied**.\n"
                    f"You can apply again <t:{int(time.time()) + APP_DENY_COOLDOWN_DAYS * 86400}:R>."
                )
                if reason:
                    text += f"\n\n**Reason:** {reason}"
                await member.send(embed=build_galaxy_embed(
                    text,
                    title="Application Denied",
                    color=ERROR_COLOR,
                    footer="Steal A Galacticrot  ·  Role Management",
                ))
            except (discord.Forbidden, discord.HTTPException):
                pass

        await interaction.followup.send(f"Denied **#{data['id']}**.", ephemeral=True)
        asyncio.create_task(send_mod_log(
            guild,
            f"✖️ **Application denied**\n"
            f"Type: {data['app_type']}\n"
            f"Applicant: <@{data['user_id']}> (`{data['user_id']}`)\n"
            f"Reviewer: {interaction.user} (`{interaction.user.id}`)"
            + (f"\nReason: {reason}" if reason else ""),
        ))

    # ---- row 0: decisions -------------------------------------------------
    @discord.ui.button(label="Accept", style=discord.ButtonStyle.success,
                       custom_id="galaxy_app:accept", row=0)
    async def accept_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        data = await self._load_pending(interaction)
        if data is None:
            return
        await interaction.response.defer(ephemeral=True)
        await self._do_accept(interaction, interaction.message, data)

    @discord.ui.button(label="Deny", style=discord.ButtonStyle.danger,
                       custom_id="galaxy_app:deny", row=0)
    async def deny_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        data = await self._load_pending(interaction)
        if data is None:
            return
        await interaction.response.defer(ephemeral=True)
        await self._do_deny(interaction, interaction.message, data)

    @discord.ui.button(label="Accept with reason", style=discord.ButtonStyle.success,
                       custom_id="galaxy_app:accept_reason", row=0)
    async def accept_reason_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        data = await self._load_pending(interaction)
        if data is None:
            return
        await interaction.response.send_modal(AppReasonModal("accept", interaction.message))

    @discord.ui.button(label="Deny with reason", style=discord.ButtonStyle.danger,
                       custom_id="galaxy_app:deny_reason", row=0)
    async def deny_reason_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        data = await self._load_pending(interaction)
        if data is None:
            return
        await interaction.response.send_modal(AppReasonModal("deny", interaction.message))

    # ---- row 1: tools -----------------------------------------------------
    @discord.ui.button(label="History", style=discord.ButtonStyle.primary,
                       custom_id="galaxy_app:history", row=1)
    async def history_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        data = await self._load(interaction)
        if data is None:
            return
        rows = db.execute(
            "SELECT id, app_type, status, created_at FROM applications "
            "WHERE guild_id=? AND user_id=? ORDER BY id DESC LIMIT 15",
            (interaction.guild.id, data["user_id"]),
        ).fetchall()
        lines = [
            f"**#{r[0]}** · {r[1]} · **{r[2]}** · {r[3]}" for r in rows
        ] or ["No applications."]
        embed = build_galaxy_embed(
            "\n".join(lines),
            title=f"Application history — {data['user_id']}",
            color=GALAXY_ACCENT,
            footer="Steal A Galacticrot  ·  Role Management",
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @discord.ui.button(label="Open ticket with user", emoji="🎫",
                       style=discord.ButtonStyle.secondary,
                       custom_id="galaxy_app:ticket", row=1)
    async def ticket_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        data = await self._load(interaction)
        if data is None:
            return
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild

        category = guild.get_channel(APP_TICKET_CATEGORY_ID)
        if category is None:
            try:
                category = await guild.fetch_channel(APP_TICKET_CATEGORY_ID)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                category = None
        if not isinstance(category, discord.CategoryChannel):
            return await interaction.followup.send(
                "Ticket category is missing or I can't see it.", ephemeral=True
            )

        applicant = guild.get_member(data["user_id"])
        if applicant is None:
            try:
                applicant = await guild.fetch_member(data["user_id"])
            except (discord.NotFound, discord.HTTPException):
                applicant = None
        if applicant is None:
            return await interaction.followup.send(
                "That user isn't in the server anymore.", ephemeral=True
            )

        # one ticket per application — reuse if it already exists
        marker = f"app-ticket:{data['id']}"
        for ch in category.text_channels:
            if ch.topic and marker in ch.topic:
                try:
                    await ch.set_permissions(
                        interaction.user, view_channel=True, send_messages=True,
                        read_message_history=True,
                    )
                except (discord.Forbidden, discord.HTTPException):
                    pass
                return await interaction.followup.send(
                    f"A ticket for this application already exists: {ch.mention}",
                    ephemeral=True,
                )

        allow = discord.PermissionOverwrite(
            view_channel=True, send_messages=True, read_message_history=True,
            attach_files=True, embed_links=True,
        )
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            guild.me: discord.PermissionOverwrite(
                view_channel=True, send_messages=True, manage_channels=True,
                manage_permissions=True, read_message_history=True, embed_links=True,
            ),
            interaction.user: allow,
            applicant: allow,
        }
        name = re.sub(r"[^a-z0-9-]", "", f"app-{applicant.name}".lower().replace(" ", "-"))[:90] or f"app-{data['id']}"
        try:
            channel = await guild.create_text_channel(
                name=name,
                category=category,
                overwrites=overwrites,
                topic=f"{marker} · applicant {applicant.id} · opened by {interaction.user.id}",
                reason=f"Application ticket opened by {interaction.user}",
            )
        except (discord.Forbidden, discord.HTTPException):
            logger.exception("Could not create application ticket")
            return await interaction.followup.send(
                "I couldn't create the ticket channel (check my Manage Channels permission in that category).",
                ephemeral=True,
            )

        try:
            await channel.send(
                content=f"{interaction.user.mention} {applicant.mention}",
                embed=build_galaxy_embed(
                    f"{interaction.user.mention} opened this ticket with {applicant.mention} "
                    f"about their **{data['app_type']}** application (#{data['id']}).",
                    title="Application Ticket",
                    color=GALAXY_ACCENT,
                    footer="Steal A Galacticrot  ·  Role Management",
                ),
                view=AppTicketCloseView(),
                allowed_mentions=discord.AllowedMentions(users=[interaction.user, applicant]),
            )
        except (discord.Forbidden, discord.HTTPException):
            pass

        await interaction.followup.send(f"Ticket opened: {channel.mention}", ephemeral=True)


@bot.tree.command(
    name="apppanel",
    description="Post the staff or helper application panel into the applications channel.",
)
@discord.app_commands.guild_only()
@discord.app_commands.describe(app_type="Which application panel to post")
@discord.app_commands.choices(app_type=[
    discord.app_commands.Choice(name="Staff applications", value="staff"),
    discord.app_commands.Choice(name="Helper applications", value="helper"),
])
async def apppanel_slash(interaction: discord.Interaction, app_type: discord.app_commands.Choice[str]):
    if interaction.guild is None or not isinstance(interaction.user, discord.Member):
        return await interaction.response.send_message(
            "Server only.", ephemeral=True
        )
    if not _app_can_post_panel(interaction.user):
        return await interaction.response.send_message(
            "Only senior staff can post application panels.",
            ephemeral=True,
        )

    kind = app_type.value
    channel = await fetch_guild_text_channel(interaction.guild, APP_PANEL_CHANNEL_ID)
    if channel is None or not hasattr(channel, "send"):
        return await interaction.response.send_message(
            "Applications panel channel is missing or inaccessible.", ephemeral=True
        )
    me_perms = channel.permissions_for(interaction.guild.me)
    if not (me_perms.view_channel and me_perms.send_messages and me_perms.embed_links):
        return await interaction.response.send_message(
            "I need View Channel, Send Messages, and Embed Links in the panel channel.",
            ephemeral=True,
        )

    embed, view = build_app_panel(kind, interaction.guild)

    try:
        panel_msg = await channel.send(embed=embed, view=view, allowed_mentions=discord.AllowedMentions.none())
        _app_set_panel(interaction.guild.id, kind, channel.id, panel_msg.id)
    except (discord.Forbidden, discord.HTTPException):
        logger.exception("Failed to post %s application panel", kind)
        return await interaction.response.send_message(
            "Discord blocked posting the panel.", ephemeral=True
        )

    await interaction.response.send_message(
        f"**{kind.title()}** panel posted in <#{APP_PANEL_CHANNEL_ID}>.",
        ephemeral=True,
    )
    asyncio.create_task(send_mod_log(
        interaction.guild,
        f"📋 **Application panel posted**\n"
        f"Type: {kind}\n"
        f"By: {interaction.user} (`{interaction.user.id}`)\n"
        f"Channel: <#{APP_PANEL_CHANNEL_ID}>",
    ))


@bot.tree.command(
    name="appstatus",
    description="Open or close staff or helper applications (updates the panel).",
)
@discord.app_commands.guild_only()
@discord.app_commands.describe(app_type="Which applications", state="Open or closed")
@discord.app_commands.choices(
    app_type=[
        discord.app_commands.Choice(name="Staff applications", value="staff"),
        discord.app_commands.Choice(name="Helper applications", value="helper"),
    ],
    state=[
        discord.app_commands.Choice(name="Open", value="open"),
        discord.app_commands.Choice(name="Closed", value="closed"),
    ],
)
async def appstatus_slash(
    interaction: discord.Interaction,
    app_type: discord.app_commands.Choice[str],
    state: discord.app_commands.Choice[str],
):
    if interaction.guild is None or not isinstance(interaction.user, discord.Member):
        return await interaction.response.send_message("Server only.", ephemeral=True)
    if not _app_can_post_panel(interaction.user):
        return await interaction.response.send_message(
            "Only senior staff can open or close applications.", ephemeral=True
        )
    kind, is_open = app_type.value, state.value == "open"
    _app_set_open(interaction.guild.id, kind, is_open)
    await interaction.response.send_message(
        f"**{kind.title()}** applications are now **{'open' if is_open else 'closed'}**.",
        ephemeral=True,
    )
    asyncio.create_task(_refresh_app_panel(interaction.guild, kind))
    asyncio.create_task(send_mod_log(
        interaction.guild,
        f"📋 **Applications {'opened' if is_open else 'closed'}**\n"
        f"Type: {kind}\n"
        f"By: {interaction.user} (`{interaction.user.id}`)",
    ))


@bot.listen("on_message")
async def _application_dm_listener(message):
    """Collect answers for in-progress DM applications."""
    if message.guild is not None or message.author.bot:
        return
    session = _active_app_sessions.get(message.author.id)
    if session is None:
        return

    content = (message.content or "").strip()
    if not content:
        return
    if time.time() - session.get("last_activity", time.time()) > APP_SESSION_TIMEOUT_SECONDS:
        _active_app_sessions.pop(message.author.id, None)
        try:
            await message.channel.send(embed=build_galaxy_embed(
                "Your application timed out from inactivity. Start again from the panel anytime.",
                title="Application expired",
                color=WARN_COLOR,
                footer="Steal A Galacticrot  ·  Role Management",
            ))
        except (discord.Forbidden, discord.HTTPException):
            pass
        return
    if content.lower() in {"cancel", "stop", "quit", "exit"}:
        _active_app_sessions.pop(message.author.id, None)
        try:
            await message.channel.send(embed=build_galaxy_embed(
                "Application cancelled. You can start again from the panel anytime.",
                title="Application",
                color=WARN_COLOR,
                footer="Steal A Galacticrot  ·  Role Management",
            ))
        except (discord.Forbidden, discord.HTTPException):
            pass
        return

    if session.get("stage") == "review":
        try:
            await message.channel.send(
                "Use the buttons on your review message to **Submit**, **Restart**, or **Cancel**.",
                delete_after=8,
            )
        except (discord.Forbidden, discord.HTTPException):
            pass
        return

    session["last_activity"] = time.time()
    if len(content) > APP_MAX_ANSWER_LENGTH:
        content = content[:APP_MAX_ANSWER_LENGTH]
        try:
            await message.channel.send(
                f"Your answer was trimmed to {APP_MAX_ANSWER_LENGTH} characters.", delete_after=6
            )
        except (discord.Forbidden, discord.HTTPException):
            pass
    session["answers"].append(content)
    session["index"] += 1
    await _dm_app_question(message.author, session)


async def _applications_on_ready():
    if getattr(bot, "_app_views_added", False):
        return
    bot.add_view(StaffAppPanelView())
    bot.add_view(HelperAppPanelView())
    bot.add_view(ApplicationReviewView())
    bot.add_view(AppTicketCloseView())
    bot._app_views_added = True
    logger.info("Application panel views registered (persistent).")


bot.add_listener(_applications_on_ready, "on_ready")


# #############################################################################
#  EXTRA MODERATION COMMANDS
# #############################################################################
MANAGER_ALERT_PING = discord.AllowedMentions(
    everyone=False, users=False, roles=[discord.Object(id=1568324149791694878)]
)

db.execute("CREATE TABLE IF NOT EXISTS custom_blocked_words (word TEXT PRIMARY KEY)")
db.execute("""CREATE TABLE IF NOT EXISTS lockdown_channels (
    guild_id INTEGER NOT NULL, channel_id INTEGER NOT NULL, previous INTEGER,
    PRIMARY KEY (guild_id, channel_id)
)""")
db.commit()
for (_word,) in db.execute("SELECT word FROM custom_blocked_words").fetchall():
    if _word not in BLACKLISTED_WORDS:
        BLACKLISTED_WORDS.append(_word)


async def _purge_matching(ctx, amount, check, label):
    if not 1 <= amount <= 10000:
        return await ctx.send("Please choose an amount between **1 and 10,000** messages.")

    def wanted(m):
        if m.id == ctx.message.id or m.pinned or not check(m):
            return False
        cleared_message_ids.add(m.id)
        return True

    try:
        # purge() already batches internally, but keep a high limit for big cleans
        deleted = await ctx.channel.purge(limit=amount, check=wanted, bulk=True)
    except discord.HTTPException:
        return await ctx.send("I couldn't delete messages. Check my Manage Messages permission.")
    await ctx.send(f"Deleted **{len(deleted)}** {label} from the last {amount} messages.", delete_after=8)


@bot.command(name="purgebots")
@commands.guild_only()
@require_admin_actions()
async def purge_bots(ctx, amount: int = 50):
    await _purge_matching(ctx, amount, lambda m: m.author.bot, "bot messages")


@bot.command(name="purgelinks")
@commands.guild_only()
@require_admin_actions()
async def purge_links(ctx, amount: int = 50):
    await _purge_matching(ctx, amount, lambda m: re.search(r"https?://|discord\.gg/", m.content, re.I), "link messages")


@bot.command(name="purgefiles")
@commands.guild_only()
@require_admin_actions()
async def purge_files(ctx, amount: int = 50):
    await _purge_matching(ctx, amount, lambda m: bool(m.attachments), "file messages")


@bot.command(name="purgecontains")
@commands.guild_only()
@require_admin_actions()
async def purge_contains(ctx, *, text: str):
    await _purge_matching(ctx, 100, lambda m: text.casefold() in m.content.casefold(), "matching messages")


async def _pin_replied(ctx, pin):
    ref = ctx.message.reference
    if not ref or not ref.message_id:
        return await ctx.send("Reply to the message you want to pin or unpin.")
    try:
        message = await ctx.channel.fetch_message(ref.message_id)
        if pin:
            await message.pin(reason=f"By {ctx.author}")
        else:
            await message.unpin(reason=f"By {ctx.author}")
    except discord.HTTPException:
        return await ctx.send("I couldn't do that. Check my pin permission.")
    await ctx.send("Message pinned." if pin else "Message unpinned.")


@bot.command(name="pin")
@commands.guild_only()
@require_perm1()
async def pin_cmd(ctx):
    await _pin_replied(ctx, True)


@bot.command(name="unpin")
@commands.guild_only()
@require_perm1()
async def unpin_cmd(ctx):
    await _pin_replied(ctx, False)


@bot.command(name="lockdown")
@commands.guild_only()
@require_founder_or_coowner()
async def lockdown_cmd(ctx):
    """Lock every public text channel. +unlockdown restores them."""
    everyone = ctx.guild.default_role
    count = failed = 0
    for channel in ctx.guild.text_channels:
        overwrite = channel.overwrites_for(everyone)
        # Leave hidden and already-locked channels alone.
        if overwrite.view_channel is False or overwrite.send_messages is False:
            continue
        previous = None if overwrite.send_messages is None else 1
        overwrite.send_messages = False
        try:
            await channel.set_permissions(everyone, overwrite=overwrite, reason=f"Lockdown by {ctx.author}")
        except discord.HTTPException:
            failed += 1
            continue
        db.execute("INSERT OR REPLACE INTO lockdown_channels VALUES(?,?,?)", (ctx.guild.id, channel.id, previous))
        db.commit()
        count += 1
    await ctx.send(f"Lockdown on: **{count}** channels locked, {failed} failed. Use `{PREFIX}unlockdown` to undo.")


@bot.command(name="unlockdown")
@commands.guild_only()
@require_founder_or_coowner()
async def unlockdown_cmd(ctx):
    everyone = ctx.guild.default_role
    count = failed = 0
    rows = db.execute(
        "SELECT channel_id, previous FROM lockdown_channels WHERE guild_id=?", (ctx.guild.id,)
    ).fetchall()
    for channel_id, previous in rows:
        channel = ctx.guild.get_channel(channel_id)
        if channel is not None:
            overwrite = channel.overwrites_for(everyone)
            overwrite.send_messages = None if previous is None else bool(previous)
            try:
                await channel.set_permissions(everyone, overwrite=overwrite, reason=f"Unlockdown by {ctx.author}")
                count += 1
            except discord.HTTPException:
                failed += 1
                continue
        db.execute("DELETE FROM lockdown_channels WHERE guild_id=? AND channel_id=?", (ctx.guild.id, channel_id))
        db.commit()
    await ctx.send(f"Lockdown off: **{count}** channels restored, {failed} failed.")


@bot.command(name="addword")
@commands.guild_only()
@require_staff_strike_access()
async def add_word(ctx, *, word: str):
    word = word.strip().strip("|").lower()
    if not word or len(word) > 60:
        return await ctx.send("Give a word or phrase of up to 60 characters.")
    if word in BLACKLISTED_WORDS:
        return await ctx.send("That is already blocked.")
    db.execute("INSERT OR IGNORE INTO custom_blocked_words VALUES(?)", (word,))
    db.commit()
    BLACKLISTED_WORDS.append(word)
    await ctx.send("Added to the blocked words.")


@bot.command(name="removeword")
@commands.guild_only()
@require_staff_strike_access()
async def remove_word(ctx, *, word: str):
    word = word.strip().strip("|").lower()
    if not db.execute("DELETE FROM custom_blocked_words WHERE word=?", (word,)).rowcount:
        return await ctx.send(f"Only words added with `{PREFIX}addword` can be removed this way.")
    db.commit()
    if word in BLACKLISTED_WORDS:
        BLACKLISTED_WORDS.remove(word)
    await ctx.send("Removed from the blocked words.")


@bot.command(name="report")
@commands.guild_only()
@commands.cooldown(1, 120, commands.BucketType.user)
async def report_cmd(ctx, member: FlexibleMember, *, reason: str):
    """Anyone can report a member to the Manager Team. +report @user reason"""
    safe = discord.utils.escape_mentions(reason)[:1000]
    embed = discord.Embed(
        title="GALAXY  /  REPORT",
        description=(
            f"{ctx.author.mention} reported {member.mention} in {ctx.channel.mention}.\n"
            f"**Reason:** {safe}\n[Jump to report]({ctx.message.jump_url})"
        ),
        color=WARN_COLOR,
    )
    await ctx.send(content="<@&1568324149791694878>", embed=embed, allowed_mentions=MANAGER_ALERT_PING)


@bot.command(name="newmembers")
@commands.guild_only()
@require_perm1()
async def new_members(ctx):
    members = sorted((m for m in ctx.guild.members if m.joined_at), key=lambda m: m.joined_at, reverse=True)[:10]
    lines = [f"{m.mention} joined <t:{int(m.joined_at.timestamp())}:R>" for m in members]
    await ctx.send("\n".join(lines) or "No members found.")


@bot.command(name="vcmoveall")
@commands.guild_only()
@require_admin_actions()
async def vc_move_all(ctx, source: discord.VoiceChannel, destination: discord.VoiceChannel):
    moved = 0
    for member in list(source.members):
        try:
            await member.move_to(destination, reason=f"By {ctx.author}")
            moved += 1
        except discord.HTTPException:
            pass
    await ctx.send(f"Moved **{moved}** members to {destination.mention}.")


@bot.command(name="resetnick")
@commands.guild_only()
@require_perm1()
async def reset_nick(ctx, member: FlexibleMember):
    if not can_moderate_target(ctx, member):
        return await ctx.send("You can't change that member's nickname.")
    try:
        await member.edit(nick=None, reason=f"By {ctx.author}")
    except discord.HTTPException:
        return await ctx.send("I couldn't reset that nickname. Check my role position.")
    await ctx.send(f"Reset the nickname for {member.mention}.")


async def _edit_thread(ctx, **changes):
    if not isinstance(ctx.channel, discord.Thread):
        return await ctx.send("Use this inside a thread.")
    try:
        await ctx.send("Done.")
        await ctx.channel.edit(**changes, reason=f"By {ctx.author}")
    except discord.HTTPException:
        await ctx.send("I couldn't change this thread. Check my Manage Threads permission.")


@bot.command(name="lockthread")
@commands.guild_only()
@require_perm1()
async def lock_thread(ctx):
    await _edit_thread(ctx, locked=True)


@bot.command(name="archivethread")
@commands.guild_only()
@require_perm1()
async def archive_thread(ctx):
    await _edit_thread(ctx, archived=True)


@bot.command(name="modhelp")
@commands.guild_only()
@require_perm1()
async def mod_help(ctx):
    p = PREFIX
    await ctx.send(
        f"**Cleanup:** `{p}purgebots` `{p}purgelinks` `{p}purgefiles` `{p}purgecontains <text>`\n"
        f"**Channels:** `{p}pin` `{p}unpin` (reply) `{p}lockthread` `{p}archivethread`\n"
        f"**Server:** `{p}lockdown` `{p}unlockdown`\n"
        f"**Members:** `{p}newmembers` `{p}resetnick @user` `{p}vcmoveall <from> <to>`\n"
        f"**Word filter:** `{p}addword <word>` `{p}removeword <word>`\n"
        f"**Everyone:** `{p}report @user <reason>`"
    )


# #############################################################################
#  g.m  -> message counts, copied from Giveaway Boat's "messages" panels
#  This bot can't read Giveaway Boat's database. It saves the numbers whenever
#  Giveaway Boat posts a visible panel, and shows the latest saved ones.
# #############################################################################
MESSAGE_STAT_LABELS = ("Today", "This Week", "This Month", "Total")
db.execute("""CREATE TABLE IF NOT EXISTS giveaway_message_stats (
    guild_id INTEGER NOT NULL, username TEXT NOT NULL,
    today INTEGER, week INTEGER, month INTEGER, total INTEGER, seen_at REAL,
    PRIMARY KEY (guild_id, username)
)""")
db.commit()


def parse_message_stats(embed):
    """Return (username, [today, week, month, total]) or None."""
    parts = [embed.author.name, embed.title, embed.description]
    parts += [f"{field.name}: {field.value}" for field in embed.fields]
    text = "\n".join(str(part) for part in parts if part).replace("*", "").replace("`", "")
    name = re.search(r"^\W*([\w.]{2,32})[’']s Messages", text, re.I | re.M)
    if not name:
        return None
    values = []
    for label in MESSAGE_STAT_LABELS:
        found = re.search(rf"\b{label}\s*:\s*([\d,]+)", text, re.I)
        if not found:
            return None
        values.append(int(found.group(1).replace(",", "")))
    return name.group(1).lower(), values


def save_message_stats(message):
    if message.guild is None or message.author.id != GIVEAWAY_BOT_ID:
        return
    seen_at = (message.edited_at or message.created_at).timestamp()
    for embed in message.embeds:
        parsed = parse_message_stats(embed)
        if not parsed:
            continue
        username, values = parsed
        # Never let an older panel replace newer numbers.
        db.execute(
            "INSERT INTO giveaway_message_stats VALUES(?,?,?,?,?,?,?) "
            "ON CONFLICT(guild_id, username) DO UPDATE SET today=excluded.today, week=excluded.week, "
            "month=excluded.month, total=excluded.total, seen_at=excluded.seen_at "
            "WHERE excluded.seen_at >= giveaway_message_stats.seen_at",
            (message.guild.id, username, *values, seen_at),
        )
        db.commit()


def get_message_stats(guild_id, username):
    return db.execute(
        "SELECT today, week, month, total, seen_at FROM giveaway_message_stats "
        "WHERE guild_id=? AND username=?", (guild_id, username.lower())
    ).fetchone()


# "Today" is counted by this bot and starts over at 9 PM US Eastern.
try:
    from zoneinfo import ZoneInfo
    GM_TIMEZONE = ZoneInfo("America/New_York")
except Exception:
    GM_TIMEZONE = timezone(timedelta(hours=-5))
    logger.warning("No timezone data; g.m Today resets at 9 PM EST all year")

# Message counts are counted by this bot itself, one row per person per "message day".
# Day, week and month all roll over at 9 PM US Eastern (the same moment the day starts over),
# so nothing has to be reset by hand: a new day / week / month simply starts a fresh count.
#   week  = Monday -> Sunday   (set GM_WEEK_STARTS_MONDAY = False for Sunday -> Saturday)
#   month = 1st -> last day of the month
GM_WEEK_STARTS_MONDAY = True
GM_KEEP_DAYS = 120   # daily rows older than this are deleted (the running total is kept separately)

db.execute("""CREATE TABLE IF NOT EXISTS gm_counts (
    guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL, day TEXT NOT NULL, count INTEGER NOT NULL,
    PRIMARY KEY (guild_id, user_id, day)
)""")
db.execute("""CREATE TABLE IF NOT EXISTS gm_totals (
    guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL, count INTEGER NOT NULL,
    PRIMARY KEY (guild_id, user_id)
)""")
db.execute("CREATE TABLE IF NOT EXISTS gm_meta (key TEXT PRIMARY KEY, value TEXT)")
db.commit()


def gm_day(moment):
    """The message day a time belongs to (ISO date). A new day begins at 9 PM Eastern."""
    # 9 PM is 3 hours before midnight, so shift the wall clock forward 3 hours.
    return (moment.astimezone(GM_TIMEZONE) + timedelta(hours=3)).date().isoformat()


def gm_period_starts(moment):
    """(today, first day of this week, first day of this month) as ISO dates."""
    today = datetime.fromisoformat(gm_day(moment)).date()
    back = today.weekday() if GM_WEEK_STARTS_MONDAY else (today.weekday() + 1) % 7
    return today.isoformat(), (today - timedelta(days=back)).isoformat(), today.replace(day=1).isoformat()


# One-time move of the old "today only" counts into the new tables.
try:
    if not db.execute("SELECT 1 FROM gm_meta WHERE key='today_migrated'").fetchone():
        try:
            for _g, _u, _d, _c in db.execute("SELECT guild_id, user_id, day, count FROM gm_today").fetchall():
                db.execute("INSERT INTO gm_counts VALUES(?,?,?,?) ON CONFLICT(guild_id, user_id, day) DO NOTHING",
                           (_g, _u, _d, _c))
                db.execute("INSERT INTO gm_totals VALUES(?,?,?) ON CONFLICT(guild_id, user_id) "
                           "DO UPDATE SET count=count+excluded.count", (_g, _u, _c))
        except sqlite3.OperationalError:
            pass   # no old table: fresh install
        db.execute("INSERT OR IGNORE INTO gm_meta VALUES('today_migrated', '1')")
    db.execute("INSERT OR IGNORE INTO gm_meta VALUES('counting_since', ?)", (gm_day(datetime.now(timezone.utc)),))
    db.commit()
except Exception:
    logger.exception("g.m: could not prepare the message count tables")

_gm_last_prune = None


def gm_prune(today_label):
    global _gm_last_prune
    if _gm_last_prune == today_label:
        return
    _gm_last_prune = today_label
    cutoff = (datetime.fromisoformat(today_label).date() - timedelta(days=GM_KEEP_DAYS)).isoformat()
    db.execute("DELETE FROM gm_counts WHERE day < ?", (cutoff,))


def gm_count_message(guild_id, user_id, moment):
    day = gm_day(moment)
    db.execute(
        "INSERT INTO gm_counts VALUES(?,?,?,1) ON CONFLICT(guild_id, user_id, day) DO UPDATE SET count=count+1",
        (guild_id, user_id, day))
    db.execute(
        "INSERT INTO gm_totals VALUES(?,?,1) ON CONFLICT(guild_id, user_id) DO UPDATE SET count=count+1",
        (guild_id, user_id))
    gm_prune(day)
    db.commit()


def gm_get_counts(guild_id, user_id, moment):
    """-> (today, this week, this month, total)"""
    today, week_start, month_start = gm_period_starts(moment)
    rows = db.execute("SELECT day, count FROM gm_counts WHERE guild_id=? AND user_id=? AND day>=?",
                      (guild_id, user_id, min(week_start, month_start))).fetchall()
    day_n = sum(c for d, c in rows if d == today)
    week_n = sum(c for d, c in rows if week_start <= d <= today)
    month_n = sum(c for d, c in rows if month_start <= d <= today)
    row = db.execute("SELECT count FROM gm_totals WHERE guild_id=? AND user_id=?", (guild_id, user_id)).fetchone()
    return day_n, week_n, month_n, int(row[0]) if row else 0


GM_TOP_PERIODS = {
    "today": "Today", "day": "Today", "d": "Today",
    "week": "This Week", "w": "This Week",
    "month": "This Month", "m": "This Month",
    "total": "Total", "all": "Total", "t": "Total",
}


def gm_top(guild_id, period_label, moment, limit=10):
    today, week_start, month_start = gm_period_starts(moment)
    if period_label == "Total":
        return db.execute("SELECT user_id, count FROM gm_totals WHERE guild_id=? ORDER BY count DESC LIMIT ?",
                          (guild_id, limit)).fetchall()
    start = {"Today": today, "This Week": week_start, "This Month": month_start}[period_label]
    return db.execute(
        "SELECT user_id, SUM(count) AS c FROM gm_counts WHERE guild_id=? AND day BETWEEN ? AND ? "
        "GROUP BY user_id ORDER BY c DESC LIMIT ?", (guild_id, start, today, limit)).fetchall()


_gm_last_used = {}
# g.m                 -> your messages          g.m @user | g.m 1390060633856409745 | g.m username
# (reply to someone)  -> g.m                    g.m top [today|week|month|total]   (also: g.top week)
_GM_CMD_RE = re.compile(r"\s*g\.(m|top)\b(?:\s+(.*?))?\s*", re.I | re.S)


async def _gm_resolve_target(message, arg):
    """Who is being looked up? -> (user_id, name, avatar_url) or None."""
    guild = message.guild
    arg = (arg or "").strip()
    if not arg:   # nothing typed: the person you replied to, else yourself
        ref = message.reference.resolved if message.reference else None
        who = ref.author if isinstance(ref, discord.Message) else message.author
        return who.id, who.name, who.display_avatar.url
    found = re.fullmatch(r"<@!?(\d{15,22})>|(\d{15,22})", arg)
    if found:   # mention or plain user ID (works for people who left the server too)
        uid = int(found.group(1) or found.group(2))
        who = guild.get_member(uid)
        if who is None:
            try:
                who = await bot.fetch_user(uid)
            except discord.HTTPException:
                return None
        return uid, who.name, who.display_avatar.url
    wanted = arg.lstrip("@").lower()
    exact = [m for m in guild.members
             if wanted in {m.name.lower(), m.display_name.lower(), (m.global_name or "").lower()}]
    if not exact:
        exact = [m for m in guild.members
                 if m.name.lower().startswith(wanted) or m.display_name.lower().startswith(wanted)]
    if len(exact) != 1:
        return None
    return exact[0].id, exact[0].name, exact[0].display_avatar.url


async def _gm_send_counts(message, arg):
    target = await _gm_resolve_target(message, arg)
    if target is None:
        return await message.channel.send(
            "I couldn't find that person. Use a mention, their user ID, or their exact username.", delete_after=15)
    uid, name, avatar = target
    values = gm_get_counts(message.guild.id, uid, discord.utils.utcnow())
    if uid == message.author.id:   # this g.m message is counted right after the panel is sent
        values = tuple(v + 1 for v in values)
    lines = [f"{label}: **{value:,}**" for label, value in zip(MESSAGE_STAT_LABELS, values)]
    since = db.execute("SELECT value FROM gm_meta WHERE key='counting_since'").fetchone()
    embed = discord.Embed(description="Messages Sent:\n\n" + "\n".join(lines),
                          color=discord.Color.from_rgb(160, 196, 255), timestamp=discord.utils.utcnow())
    embed.set_author(name=f"{name}'s Messages", icon_url=avatar)
    embed.set_thumbnail(url=avatar)
    embed.set_footer(text=(f"Counting since {since[0]} · " if since else "") + "Day, week and month reset at 9 PM Eastern")
    await message.channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())


async def _gm_send_top(message, arg):
    label = GM_TOP_PERIODS.get((arg or "").strip().lower().split(" ")[0] or "month")
    if label is None:
        return await message.channel.send("Use `g.m top today`, `week`, `month` or `total`.", delete_after=15)
    rows = gm_top(message.guild.id, label, discord.utils.utcnow())
    if not rows:
        return await message.channel.send("Nobody has any messages counted for that yet.", delete_after=15)
    lines = [f"**{i}.** <@{uid}> · {count:,}" for i, (uid, count) in enumerate(rows, start=1)]
    embed = discord.Embed(title=f"Top Messages · {label}", description="\n".join(lines),
                          color=discord.Color.from_rgb(160, 196, 255), timestamp=discord.utils.utcnow())
    embed.set_footer(text="Day, week and month reset at 9 PM Eastern")
    await message.channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())


async def _gm_answer(message):
    if message.author.id in COMMAND_BANNED_USER_IDS:
        return
    match = _GM_CMD_RE.fullmatch(message.content or "")
    if not match:
        return
    now = time.time()
    if now - _gm_last_used.get(message.author.id, 0) < 3:   # just enough to stop spam
        return
    _gm_last_used[message.author.id] = now
    kind, arg = match.group(1).lower(), (match.group(2) or "").strip()
    if kind == "m" and arg.split(None, 1)[:1] == ["top"]:
        kind, arg = "top", arg[3:].strip()
    try:
        if kind == "top":
            await _gm_send_top(message, arg)
        else:
            await _gm_send_counts(message, arg)
    except discord.HTTPException:
        logger.exception("g.m failed in channel %s", message.channel.id)
    except Exception:
        logger.exception("g.m crashed in channel %s", message.channel.id)


async def _message_stats_listener(message):
    if message.guild is None:
        return
    if message.author.id == GIVEAWAY_BOT_ID:
        return save_message_stats(message)
    if message.author.bot:
        return
    # The panel goes out immediately in the same channel; counting happens after it is sent.
    await _gm_answer(message)
    try:
        gm_count_message(message.guild.id, message.author.id, message.created_at)
    except Exception:
        logger.exception("g.m: could not count a message")


async def _message_stats_edit_listener(before, after):
    save_message_stats(after)  # slash replies are often filled in by an edit


bot.add_listener(_message_stats_listener, "on_message")
bot.add_listener(_message_stats_edit_listener, "on_message_edit")


# #############################################################################
#  MEMBER ENTERTAINMENT COMMANDS  (Member role; staff can use them too)
# #############################################################################
FUN_JOKES = [
    "Why don't aliens eat clowns? They taste funny.",
    "How do you organize a space party? You planet.",
    "Why did the star go to school? To get a little brighter.",
    "What's an astronaut's favorite key? The space bar.",
    "I'm reading a book about anti-gravity. I can't put it down.",
]
FUN_FACTS = [
    "A day on Venus is longer than its year.",
    "Octopuses have three hearts.",
    "Honey can stay good for thousands of years when sealed.",
    "Neutron stars can spin hundreds of times a second.",
    "Sharks have been around longer than trees.",
]
FUN_WYR = [
    "Would you rather be able to fly or be invisible?",
    "Would you rather explore space or the deep ocean?",
    "Would you rather always win coinflips or always solve riddles?",
    "Would you rather have a pet dragon or a pet robot?",
    "Would you rather pause time or rewind it?",
]
FUN_TRUTHS = [
    "What's the last thing that made you laugh really hard?",
    "What game have you spent the most time on?",
    "What's a food you pretend to like?",
    "What's your most used emoji?",
    "What's a skill you wish you had?",
]
FUN_DARES = [
    "Type your next message without using the letter E.",
    "Compliment the last person who chatted.",
    "Describe your day using only emojis.",
    "Talk like a pirate for your next three messages.",
    "Make up a name for a new galaxy.",
]
FUN_COOKIES = [
    "A lucky surprise is closer than you think.",
    "Your next idea will be a good one.",
    "Someone is glad you're here.",
    "Patience will pay off this week.",
    "Try the thing you keep putting off.",
]
FUN_COMPLIMENTS = [
    "makes this server better",
    "has great energy",
    "is a legend of the galaxy",
    "is way cooler than they think",
    "always shows up when it counts",
]
FUN_SCRAMBLE_WORDS = ["galaxy", "planet", "rocket", "comet", "meteor", "nebula", "asteroid", "orbit", "saturn", "eclipse"]
FUN_COMMAND_NAMES = {
    "fun", "joke", "fact", "wyr", "truth", "dare", "fortunecookie",
    "compliment", "highfive", "iq", "aura", "guess", "scramble",
}
MEMBER_ALLOWED_COMMANDS.update(FUN_COMMAND_NAMES)
_fun_games = set()  # (channel_id, user_id) with a game running


def members_only():
    async def predicate(ctx):
        return ctx.guild is not None and (
            has_any_role(ctx.author, {MEMBER_ROLE_ID}) or is_staff_member(ctx.author)
        )
    return commands.check(predicate)


def _fun_command(name):
    """Register a members-only command with a short cooldown."""
    def wrap(func):
        func = members_only()(func)
        func = commands.cooldown(1, 5, commands.BucketType.user)(func)
        return bot.command(name=name)(func)
    return wrap


@_fun_command("fun")
async def fun_menu(ctx):
    await ctx.send(" ".join(f"`{PREFIX}{n}`" for n in sorted(FUN_COMMAND_NAMES - {"fun"})))


@_fun_command("joke")
async def joke_cmd(ctx):
    await ctx.send(random.choice(FUN_JOKES))


@_fun_command("fact")
async def fact_cmd(ctx):
    await ctx.send(random.choice(FUN_FACTS))


@_fun_command("wyr")
async def wyr_cmd(ctx):
    await ctx.send(random.choice(FUN_WYR))


@_fun_command("truth")
async def truth_cmd(ctx):
    await ctx.send(random.choice(FUN_TRUTHS))


@_fun_command("dare")
async def dare_cmd(ctx):
    await ctx.send(random.choice(FUN_DARES))


@_fun_command("fortunecookie")
async def fortune_cookie_cmd(ctx):
    await ctx.send(f"🥠 {random.choice(FUN_COOKIES)}")


@_fun_command("compliment")
async def compliment_cmd(ctx, member: FlexibleMember = None):
    member = member or ctx.author
    await ctx.send(f"{member.mention} {random.choice(FUN_COMPLIMENTS)}.")


@_fun_command("highfive")
async def highfive_cmd(ctx, member: FlexibleMember):
    await ctx.send(f"🙌 {ctx.author.mention} high-fived {member.mention}!")


@_fun_command("iq")
async def iq_cmd(ctx, member: FlexibleMember = None):
    member = member or ctx.author
    await ctx.send(f"🧠 {member.mention}'s totally scientific IQ: **{random.randint(80, 200)}**")


@_fun_command("aura")
async def aura_cmd(ctx, member: FlexibleMember = None):
    member = member or ctx.author
    await ctx.send(f"✨ {member.mention} has **{random.randint(-1000, 10000):,}** aura.")


async def _fun_wait(ctx, check, timeout):
    def mine(m):
        return m.author == ctx.author and m.channel == ctx.channel and check(m.content.strip())
    try:
        return (await bot.wait_for("message", check=mine, timeout=timeout)).content.strip()
    except asyncio.TimeoutError:
        return None


@_fun_command("guess")
async def guess_cmd(ctx):
    key = (ctx.channel.id, ctx.author.id)
    if key in _fun_games:
        return await ctx.send("Finish your current game first.")
    _fun_games.add(key)
    try:
        number = random.randint(1, 50)
        await ctx.send("I picked a number from **1 to 50**. You have 6 tries. Type your guess.")
        for left in range(5, -1, -1):
            answer = await _fun_wait(ctx, str.isdecimal, 30)
            if answer is None:
                break
            if int(answer) == number:
                return await ctx.send("🎉 You got it!")
            if left:
                await ctx.send(f"{'Higher' if int(answer) < number else 'Lower'}. {left} tries left.")
        await ctx.send(f"Game over. The number was **{number}**.")
    finally:
        _fun_games.discard(key)


@_fun_command("scramble")
async def scramble_cmd(ctx):
    key = (ctx.channel.id, ctx.author.id)
    if key in _fun_games:
        return await ctx.send("Finish your current game first.")
    _fun_games.add(key)
    try:
        word = random.choice(FUN_SCRAMBLE_WORDS)
        mixed = word
        while mixed == word:
            mixed = "".join(random.sample(word, len(word)))
        await ctx.send(f"Unscramble this space word in 30 seconds: **{mixed}**")
        answer = await _fun_wait(ctx, lambda text: text.lower() == word, 30)
        await ctx.send("🎉 Correct!" if answer else f"Time's up. It was **{word}**.")
    finally:
        _fun_games.discard(key)


# #############################################################################
#  UPDATE ANNOUNCEMENTS
#  Bot update:    +botupdate [your text]   (nothing is ever sent automatically)
#  Server update: +serverupdate [#channel] your text
# #############################################################################
UPDATE_CHANNEL_ID = 1549926808907022376
UPDATE_PING_ROLE_ID = 1549925861904355369
UPDATE_TEAM = [
    "bloxxboy.", "rgxvrz", "spoodermanistuff", "9xbix",
    "marceldagoat67", "kyancreates", "mr.a.the.goat",
]

BOT_UPDATE_SECTIONS = [
    ("🎮  Fun Commands",
     "Jokes, would you rather, truth or dare, number guessing, word scramble and more. "
     "Type `+fun` to see them all."),
    ("💬  Message Count",
     "Type `g.m` to check your messages, or `g.m @user` / `g.m <user ID>` for someone else. "
     "Today, week and month counts reset on their own at 9 PM Eastern. `g.m top week` shows the leaderboard."),
    ("🛡️  Moderation",
     "Blacklisted words and Discord server invites are now removed, and the Manager Team is alerted."),
    ("🚨  Reports", "Use `+report @user reason` to reach the Manager Team."),
    ("🔧  Staff Tools", "New cleanup, lockdown, thread and word filter tools. Type `+modhelp`."),
    ("✅  Fixes", "Better protection for banked coins and fewer duplicate panels."),
]

def _update_team_text(guild):
    """Mention each helper if they're in the server, otherwise show their username."""
    names = []
    for username in UPDATE_TEAM:
        member = discord.utils.find(
            lambda m: m.name.lower() in (username, username.rstrip(".")), guild.members
        )
        names.append(member.mention if member else f"@{username}")
    return "\n".join(names)


def _build_update_embed(guild, title, intro, sections, footer):
    embed = discord.Embed(title=title, description=intro, color=GALAXY_ACCENT,
                          timestamp=discord.utils.utcnow())
    for name, value in sections:
        embed.add_field(name=name, value=value, inline=False)
    embed.add_field(name="👥  Made by", value=_update_team_text(guild), inline=False)
    if guild.icon:
        embed.set_thumbnail(url=guild.icon.url)
    embed.set_footer(text=footer)
    return embed


async def _send_update(channel, embed):
    return await channel.send(
        content=f"<@&{UPDATE_PING_ROLE_ID}>",
        embed=embed,
        allowed_mentions=discord.AllowedMentions(
            everyone=False, users=False, roles=[discord.Object(id=UPDATE_PING_ROLE_ID)]
        ),
    )


UPDATE_ALLOWED_USER_IDS = {
    1464807318637121618, 1566616591267930112, 1485054123618340864, 1532561566271017009,
    841710745897009212, 1390060633856409745, 1244774065231761458,
}


def update_users_only():
    # Failing this check is silent: the bot simply ignores the command.
    async def predicate(ctx):
        return ctx.author.id in UPDATE_ALLOWED_USER_IDS
    return commands.check(predicate)


@bot.command(name="botupdate")
@commands.guild_only()
@update_users_only()
async def bot_update_cmd(ctx, *, text: str = None):
    """+botupdate [what changed]  (with no text it sends the built-in notes)"""
    channel = ctx.guild.get_channel(UPDATE_CHANNEL_ID)
    if channel is None:
        return await ctx.send("I couldn't find the update channel.")
    if text and len(text) > 3500:
        return await ctx.send("Please keep the update under 3,500 characters.")
    embed = _build_update_embed(
        ctx.guild, "🌌  Bot Update",
        text or "Galaxy Bot has been updated. Here's what's new.",
        [] if text else BOT_UPDATE_SECTIONS, "Steal A Galacticrot  •  Bot update",
    )
    try:
        await _send_update(channel, embed)
    except discord.HTTPException:
        return await ctx.send("I couldn't post it. Check my permissions in the update channel.")
    await ctx.send(f"Bot update posted in {channel.mention}.")


@bot.command(name="serverupdate")
@commands.guild_only()
@update_users_only()
async def server_update_cmd(ctx, channel: Optional[discord.TextChannel] = None, *, text: str):
    """+serverupdate [#channel] <what changed>"""
    channel = channel or ctx.guild.get_channel(UPDATE_CHANNEL_ID)
    if channel is None:
        return await ctx.send("I couldn't find that channel.")
    if len(text) > 3500:
        return await ctx.send("Please keep the update under 3,500 characters.")
    embed = _build_update_embed(
        ctx.guild, "📢  Server Update", text, [], "Steal A Galacticrot  •  Server update"
    )
    try:
        await _send_update(channel, embed)
    except discord.HTTPException:
        return await ctx.send("I couldn't post there. Check my permissions in that channel.")
    await ctx.send(f"Server update posted in {channel.mention}.")


async def _arrows_on_ready():
    if len(ARROW_EMOJIS) < len(ARROW_IMAGES):
        await load_arrow_emojis()


bot.add_listener(_arrows_on_ready, "on_ready")


# #############################################################################
#  TEXT TO SPEECH — Steal A Galacticrot / Galaxy
#  Engine: edge-tts (primary) with gTTS fallback. Needs ffmpeg/imageio-ffmpeg.
#  Host packages: discord.py PyNaCl davey edge-tts gTTS imageio-ffmpeg python-dotenv
#  Optional (only for /set target_lang translation): deep-translator
# #############################################################################
TTS_MAX_CHARS = 250
TTS_QUEUE_LIMIT = 20
TTS_DEFAULTS = {
    "language": "en",
    "tld": "com",                  # gTTS default domain = exactly what the reference bot uses
    "voice": "en-US-JennyNeural",  # edge-tts BACKUP voice (used only if Google is unreachable)
    "engine": "google",            # "google" = Google girl voice (gTTS), the default
    "say_names": True,
    "required_role_id": None,
    "required_prefix": None,
    "bot_ignore": True,
    "skip_emoji": True,
    "require_voice": True,   # only read people who are in the voice channel (/set require_voice)
    "target_lang": None,     # translate every message into this language (/set target_lang)
    "text_channel_id": None,
    "max_repeated": 3,
    "autojoin": False,  # OFF on every restart; turn on with /set autojoin
}
# Map short codes -> (edge voice used only as backup, gTTS lang, gTTS tld, label)
# Every entry below speaks with the GOOGLE GIRL voice (gTTS / Google Translate). The tld picks the
# accent. The edge voice in each entry is a female voice used only if Google is unreachable.
TTS_VOICES = {
    "en-us": ("en-US-JennyNeural", "en", "com", "Google girl — English (US)"),
    "en-uk": ("en-GB-SoniaNeural", "en", "co.uk", "Google girl — English (UK)"),
    "en-au": ("en-AU-NatashaNeural", "en", "com.au", "Google girl — English (Australia)"),
    "en-in": ("en-IN-NeerjaNeural", "en", "co.in", "Google girl — English (India)"),
    "en-ca": ("en-CA-ClaraNeural", "en", "ca", "Google girl — English (Canada)"),
    "en-ie": ("en-IE-EmilyNeural", "en", "ie", "Google girl — English (Ireland)"),
    "en-za": ("en-ZA-LeahNeural", "en", "co.za", "Google girl — English (South Africa)"),
    "en-ng": ("en-NG-EzinneNeural", "en", "com.ng", "Google girl — English (Nigeria)"),
    "es": ("es-ES-ElviraNeural", "es", "es", "Google girl — Spanish (Spain)"),
    "es-mx": ("es-MX-DaliaNeural", "es", "com.mx", "Google girl — Spanish (Mexico)"),
    "es-us": ("es-US-PalomaNeural", "es", "us", "Google girl — Spanish (US)"),
    "fr": ("fr-FR-DeniseNeural", "fr", "fr", "Google girl — French"),
    "fr-ca": ("fr-CA-SylvieNeural", "fr", "ca", "Google girl — French (Canada)"),
    "de": ("de-DE-KatjaNeural", "de", "de", "Google girl — German"),
    "it": ("it-IT-ElsaNeural", "it", "it", "Google girl — Italian"),
    "pt-br": ("pt-BR-FranciscaNeural", "pt", "com.br", "Google girl — Portuguese (Brazil)"),
    "pt": ("pt-PT-RaquelNeural", "pt", "pt", "Google girl — Portuguese (Portugal)"),
    "nl": ("nl-NL-ColetteNeural", "nl", "nl", "Google girl — Dutch"),
    "pl": ("pl-PL-ZofiaNeural", "pl", "pl", "Google girl — Polish"),
    "ru": ("ru-RU-SvetlanaNeural", "ru", "ru", "Google girl — Russian"),
    "uk": ("uk-UA-PolinaNeural", "uk", "com", "Google girl — Ukrainian"),
    "ja": ("ja-JP-NanamiNeural", "ja", "co.jp", "Google girl — Japanese"),
    "ko": ("ko-KR-SunHiNeural", "ko", "co.kr", "Google girl — Korean"),
    "zh-cn": ("zh-CN-XiaoxiaoNeural", "zh-CN", "com", "Google girl — Chinese (Simplified)"),
    "zh-tw": ("zh-TW-HsiaoChenNeural", "zh-TW", "com", "Google girl — Chinese (Traditional)"),
    "ar": ("ar-SA-ZariyahNeural", "ar", "com", "Google girl — Arabic"),
    "hi": ("hi-IN-SwaraNeural", "hi", "co.in", "Google girl — Hindi"),
    "tr": ("tr-TR-EmelNeural", "tr", "com.tr", "Google girl — Turkish"),
    "id": ("id-ID-GadisNeural", "id", "co.id", "Google girl — Indonesian"),
    "th": ("th-TH-PremwadeeNeural", "th", "com", "Google girl — Thai"),
    "vi": ("vi-VN-HoaiMyNeural", "vi", "com.vn", "Google girl — Vietnamese"),
    "sv": ("sv-SE-SofieNeural", "sv", "se", "Google girl — Swedish"),
    "da": ("da-DK-ChristelNeural", "da", "dk", "Google girl — Danish"),
    "fi": ("fi-FI-NooraNeural", "fi", "fi", "Google girl — Finnish"),
    "cs": ("cs-CZ-VlastaNeural", "cs", "cz", "Google girl — Czech"),
    "el": ("el-GR-AthinaNeural", "el", "gr", "Google girl — Greek"),
    "ro": ("ro-RO-AlinaNeural", "ro", "ro", "Google girl — Romanian"),
    "hu": ("hu-HU-NoemiNeural", "hu", "hu", "Google girl — Hungarian"),
    # Not Google: the Google voice has no male option, so this one uses the edge-tts male voice.
    "en-us-male": ("en-US-GuyNeural", "en", "us", "English (US, male — edge-tts, not Google)"),
}
TTS_EDGE_ONLY = {"en-us-male"}

_tts_sessions = {}  # guild_id -> session dict
_tts_settings = {}
_tts_nicks = {}
_tts_last_error = {}  # guild_id -> str

# ---- TTS persistence: survive kicks + host restarts until /leave ----
try:
    db.execute("""CREATE TABLE IF NOT EXISTS tts_sticky (
        guild_id INTEGER PRIMARY KEY,
        channel_id INTEGER NOT NULL,
        active INTEGER NOT NULL DEFAULT 1
    )""")
    db.commit()
except Exception:
    logger.exception("Could not create tts_sticky table")

# Per-person voice/accent: (guild_id, user_id) -> key of TTS_VOICES. Only that person's messages use it.
_tts_user_lang = {}
try:
    db.execute("""CREATE TABLE IF NOT EXISTS tts_user_lang (
        guild_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        voice_key TEXT NOT NULL,
        PRIMARY KEY (guild_id, user_id)
    )""")
    db.commit()
    for _g, _u, _k in db.execute("SELECT guild_id, user_id, voice_key FROM tts_user_lang").fetchall():
        _tts_user_lang[(int(_g), int(_u))] = _k
except Exception:
    logger.exception("Could not set up tts_user_lang")


def _tts_user_lang_set(guild_id, user_id, key):
    try:
        if key is None:
            _tts_user_lang.pop((guild_id, user_id), None)
            db.execute("DELETE FROM tts_user_lang WHERE guild_id=? AND user_id=?", (guild_id, user_id))
        else:
            _tts_user_lang[(guild_id, user_id)] = key
            db.execute(
                "INSERT INTO tts_user_lang(guild_id, user_id, voice_key) VALUES(?,?,?) "
                "ON CONFLICT(guild_id, user_id) DO UPDATE SET voice_key=excluded.voice_key",
                (guild_id, user_id, key),
            )
        db.commit()
    except Exception:
        logger.exception("tts_user_lang save failed")


# ---- more TTS persistence: settings, nicknames, per-person speed, blocked people, pronunciations ----
_tts_saved_settings = {}   # guild_id -> settings loaded from the database
_tts_user_speed = {}       # (guild_id, user_id) -> voice speed 0.5-2.0 (missing = normal)
_tts_banned = set()        # {(guild_id, user_id)} people blocked from TTS
_tts_pronounce = {}        # guild_id -> {word (lowercase): how to say it}
_tts_now = {}              # guild_id -> text being spoken right now
_tts_last_item = {}        # guild_id -> last queue item that was spoken (for /replay)


def _tts_db_run(sql, params=()):
    try:
        db.execute(sql, params)
        db.commit()
    except Exception:
        logger.exception("TTS database write failed: %s", sql[:60])


try:
    db.execute("""CREATE TABLE IF NOT EXISTS tts_guild_settings (
        guild_id INTEGER PRIMARY KEY,
        data TEXT NOT NULL
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS tts_nicks (
        guild_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        name TEXT NOT NULL,
        PRIMARY KEY (guild_id, user_id)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS tts_user_speed (
        guild_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        speed REAL NOT NULL,
        PRIMARY KEY (guild_id, user_id)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS tts_banned (
        guild_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        PRIMARY KEY (guild_id, user_id)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS tts_pronounce (
        guild_id INTEGER NOT NULL,
        word TEXT NOT NULL,
        say_as TEXT NOT NULL,
        PRIMARY KEY (guild_id, word)
    )""")
    db.commit()
    for _g, _d in db.execute("SELECT guild_id, data FROM tts_guild_settings").fetchall():
        try:
            _tts_saved_settings[int(_g)] = json.loads(_d)
        except Exception:
            pass
    for _g, _u, _n in db.execute("SELECT guild_id, user_id, name FROM tts_nicks").fetchall():
        _tts_nicks[(int(_g), int(_u))] = _n
    for _g, _u, _sp in db.execute("SELECT guild_id, user_id, speed FROM tts_user_speed").fetchall():
        _tts_user_speed[(int(_g), int(_u))] = float(_sp)
    for _g, _u in db.execute("SELECT guild_id, user_id FROM tts_banned").fetchall():
        _tts_banned.add((int(_g), int(_u)))
    for _g, _w, _a in db.execute("SELECT guild_id, word, say_as FROM tts_pronounce").fetchall():
        _tts_pronounce.setdefault(int(_g), {})[_w] = _a
except Exception:
    logger.exception("Could not set up the extra TTS tables")


try:
    db.execute("""CREATE TABLE IF NOT EXISTS tts_last_played (
        guild_id INTEGER PRIMARY KEY,
        message_id INTEGER NOT NULL
    )""")
    db.commit()
except Exception:
    logger.exception("Could not create tts_last_played")


def _tts_mark_played(guild_id, message_id):
    """Remember the newest chat message that was spoken. Only ever moves forward."""
    if not message_id:
        return
    _tts_db_run(
        "INSERT INTO tts_last_played(guild_id, message_id) VALUES(?,?) "
        "ON CONFLICT(guild_id) DO UPDATE SET message_id=MAX(message_id, excluded.message_id)",
        (int(guild_id), int(message_id)),
    )


def _tts_settings_save(guild_id):
    """Save this server's TTS settings (autojoin is deliberately never saved: it starts OFF every restart)."""
    st = _tts_settings.get(guild_id)
    if st is None:
        return
    try:
        payload = json.dumps({k: v for k, v in st.items() if k != "autojoin"})
    except Exception:
        logger.exception("TTS settings could not be saved")
        return
    _tts_db_run(
        "INSERT INTO tts_guild_settings(guild_id, data) VALUES(?,?) "
        "ON CONFLICT(guild_id) DO UPDATE SET data=excluded.data",
        (int(guild_id), payload),
    )


def _tts_nick_set(guild_id, user_id, name):
    """Only changes the name the VOICE says. Never touches the person's Discord name."""
    if name:
        _tts_nicks[(guild_id, user_id)] = name
        _tts_db_run(
            "INSERT INTO tts_nicks(guild_id, user_id, name) VALUES(?,?,?) "
            "ON CONFLICT(guild_id, user_id) DO UPDATE SET name=excluded.name",
            (guild_id, user_id, name),
        )
    else:
        _tts_nicks.pop((guild_id, user_id), None)
        _tts_db_run("DELETE FROM tts_nicks WHERE guild_id=? AND user_id=?", (guild_id, user_id))


def _tts_speed_set(guild_id, user_id, speed):
    if speed is None:
        _tts_user_speed.pop((guild_id, user_id), None)
        _tts_db_run("DELETE FROM tts_user_speed WHERE guild_id=? AND user_id=?", (guild_id, user_id))
    else:
        _tts_user_speed[(guild_id, user_id)] = float(speed)
        _tts_db_run(
            "INSERT INTO tts_user_speed(guild_id, user_id, speed) VALUES(?,?,?) "
            "ON CONFLICT(guild_id, user_id) DO UPDATE SET speed=excluded.speed",
            (guild_id, user_id, float(speed)),
        )


def _tts_ban_set(guild_id, user_id, banned):
    if banned:
        _tts_banned.add((guild_id, user_id))
        _tts_db_run("INSERT OR IGNORE INTO tts_banned(guild_id, user_id) VALUES(?,?)", (guild_id, user_id))
    else:
        _tts_banned.discard((guild_id, user_id))
        _tts_db_run("DELETE FROM tts_banned WHERE guild_id=? AND user_id=?", (guild_id, user_id))


def _tts_pronounce_set(guild_id, word, say_as):
    table = _tts_pronounce.setdefault(guild_id, {})
    if say_as:
        table[word] = say_as
        _tts_db_run(
            "INSERT INTO tts_pronounce(guild_id, word, say_as) VALUES(?,?,?) "
            "ON CONFLICT(guild_id, word) DO UPDATE SET say_as=excluded.say_as",
            (guild_id, word, say_as),
        )
    else:
        table.pop(word, None)
        _tts_db_run("DELETE FROM tts_pronounce WHERE guild_id=? AND word=?", (guild_id, word))


def _tts_apply_pronounce(guild_id, text):
    """Swap words for how this server wants them said (e.g. 'galacticrot' -> 'galactic rot')."""
    table = _tts_pronounce.get(guild_id)
    if not table or not text:
        return text
    pat = re.compile(
        r"(?<![\w'])(" + "|".join(sorted(map(re.escape, table), key=len, reverse=True)) + r")(?![\w'])",
        re.I,
    )
    return pat.sub(lambda m: table.get(m.group(1).lower(), m.group(0)), text)


# ---- translation (server-wide /set target_lang) ----
_tts_translate_cache = {}


def _tts_target_langs():
    """code -> label for every language the voice can actually speak."""
    out = {}
    for key, (_ev, lang, _tld, label) in TTS_VOICES.items():
        if key in TTS_EDGE_ONLY:
            continue
        out.setdefault(lang, label.split("— ", 1)[-1])
    return out


def _tts_voice_for_lang(code):
    for key, (ev, lang, tld, _label) in TTS_VOICES.items():
        if key not in TTS_EDGE_ONLY and lang.lower() == str(code).lower():
            return ev, lang, tld
    return None


def _tts_translate_sync(text, target):
    from deep_translator import GoogleTranslator
    return GoogleTranslator(source="auto", target=target).translate(text)


async def _tts_translate(text, target):
    key = (target, text)
    if key in _tts_translate_cache:
        return _tts_translate_cache[key]
    try:
        out = await asyncio.wait_for(asyncio.to_thread(_tts_translate_sync, text, target), timeout=6)
    except Exception as e:
        logger.warning("TTS translate failed (%s): %s: %s", target, type(e).__name__, e)
        return text   # never stay silent: read the original instead
    out = (out or "").strip() or text
    if len(_tts_translate_cache) > 200:
        _tts_translate_cache.pop(next(iter(_tts_translate_cache)))
    _tts_translate_cache[key] = out
    return out


_tts_last_speaker = {}  # guild_id -> (user_id, time of their last read message)
_TTS_NAME_GAP = 120  # seconds of quiet after which a name is announced again


def _tts_needs_name(guild_id, user_id):
    """Say "<name> says" only when the speaker changes (or after a pause)."""
    now = time.time()
    last = _tts_last_speaker.get(guild_id)
    _tts_last_speaker[guild_id] = (user_id, now)
    return not (last and last[0] == user_id and now - last[1] < _TTS_NAME_GAP)


async def _tts_announce(channel, text):
    """Post a short text note in the voice channel's own chat (never spoken aloud)."""
    try:
        me = channel.guild.me
        if me is not None and not channel.permissions_for(me).send_messages:
            return
        await channel.send(f"🔊 {text}")
    except Exception:
        pass


def _tts_pack(text, guild_id, user_id, body=None, mid=None):
    """Queue item: the text, that person's own voice key (or None) and their personal speed."""
    return {
        "text": text,
        "key": _tts_user_lang.get((guild_id, user_id)),
        "speed": _tts_user_speed.get((guild_id, user_id)),
        "body": body if body is not None else text,   # the message without "name said" (used by /replay)
        "mid": mid,                                   # Discord message id (used to catch up after a restart)
    }


def _tts_apply_user_voice(settings, key):
    if not key or key not in TTS_VOICES:
        return settings
    edge_v, lang, tld, _label = TTS_VOICES[key]
    merged = dict(settings)
    merged["voice"], merged["language"], merged["tld"] = edge_v, lang, tld
    merged["engine"] = "edge" if key in TTS_EDGE_ONLY else "google"
    return merged


_tts_shutting_down = False  # True while the bot is stopping for an update/restart
_tts_manual_leave = set()  # guild_ids that explicitly left — do not auto-rejoin
_tts_rejoin_tasks = {}  # guild_id -> asyncio.Task


def _tts_sticky_save(guild_id, channel_id):
    try:
        db.execute(
            "INSERT INTO tts_sticky(guild_id, channel_id, active) VALUES(?,?,1) "
            "ON CONFLICT(guild_id) DO UPDATE SET channel_id=excluded.channel_id, active=1",
            (int(guild_id), int(channel_id)),
        )
        db.commit()
    except Exception:
        logger.exception("tts_sticky save failed")


def _tts_sticky_clear(guild_id):
    try:
        db.execute("UPDATE tts_sticky SET active=0 WHERE guild_id=?", (int(guild_id),))
        db.commit()
    except Exception:
        logger.exception("tts_sticky clear failed")


def _tts_sticky_all_active():
    try:
        rows = db.execute("SELECT guild_id, channel_id FROM tts_sticky WHERE active=1").fetchall()
        return [(int(g), int(c)) for g, c in rows]
    except Exception:
        logger.exception("tts_sticky load failed")
        return []


async def _tts_connect_channel(guild, channel):
    """Connect or move into channel without ending sticky state."""
    voice = guild.voice_client
    if voice and voice.is_connected():
        if voice.channel and voice.channel.id == channel.id:
            return True
        try:
            await voice.move_to(channel)
            return True
        except Exception:
            try:
                await voice.disconnect(force=True)
            except Exception:
                pass
    try:
        await channel.connect(timeout=30, reconnect=True, self_deaf=False, self_mute=False)
        return True
    except Exception:
        logger.exception("TTS connect failed guild=%s channel=%s", guild.id, channel.id)
        return False


TTS_CATCHUP_MAX_MESSAGES = 15
TTS_CATCHUP_MAX_AGE_MIN = 5


async def _tts_catch_up(guild, channel_id):
    """After a restart/disconnect, read the chat that was typed while the bot was away (newest 5 minutes only)."""
    try:
        row = db.execute("SELECT message_id FROM tts_last_played WHERE guild_id=?", (guild.id,)).fetchone()
        if not row:
            return
        last_id = int(row[0])
        cutoff = discord.utils.utcnow() - timedelta(minutes=TTS_CATCHUP_MAX_AGE_MIN)
        st = tts_get_settings(guild.id)
        channel_ids = {channel_id}
        if st.get("text_channel_id"):
            channel_ids.add(st["text_channel_id"])
        missed = []
        for cid in channel_ids:
            ch = guild.get_channel(cid)
            if ch is None or not hasattr(ch, "history"):
                continue
            try:
                async for m in ch.history(limit=TTS_CATCHUP_MAX_MESSAGES, after=discord.Object(id=last_id)):
                    if m.created_at >= cutoff:
                        missed.append(m)
            except Exception as e:
                logger.warning("TTS catch-up could not read %s: %s: %s", cid, type(e).__name__, e)
        missed.sort(key=lambda m: m.id)
        for m in missed[-TTS_CATCHUP_MAX_MESSAGES:]:
            _tts_queue_message(m)   # same filters as live messages (bots, bans, prefix, required voice...)
        if missed:
            logger.info("TTS catch-up: queued up to %s missed message(s) in guild %s", len(missed), guild.id)
    except Exception:
        logger.exception("TTS catch-up failed guild=%s", guild.id)


async def _tts_rejoin_loop(guild_id, channel_id):
    """Keep trying to sit in the sticky channel until leave or success."""
    delay = 2
    try:
        while guild_id not in _tts_manual_leave:
            guild = bot.get_guild(guild_id)
            if guild is None:
                await asyncio.sleep(delay)
                delay = min(delay * 2, 60)
                continue
            channel = guild.get_channel(channel_id)
            if channel is None:
                try:
                    channel = await bot.fetch_channel(channel_id)
                except Exception:
                    channel = None
            if channel is None:
                logger.warning("TTS sticky channel %s missing in guild %s", channel_id, guild_id)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 60)
                continue
            if guild_id in _tts_joining:
                await asyncio.sleep(1)
                continue
            voice = guild.voice_client
            if voice and voice.is_connected() and voice.channel and voice.channel.id == channel_id:
                _tts_ensure_session(guild, channel_id)
                return
            ok = await _tts_connect_channel(guild, channel)
            if ok:
                _tts_ensure_session(guild, channel_id)
                logger.info("TTS re-joined sticky channel %s in guild %s", channel_id, guild_id)
                asyncio.create_task(_tts_catch_up(guild, channel_id))
                return
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("TTS rejoin loop crashed guild=%s", guild_id)
    finally:
        _tts_rejoin_tasks.pop(guild_id, None)


def _tts_schedule_rejoin(guild_id, channel_id):
    if guild_id in _tts_manual_leave:
        return
    existing = _tts_rejoin_tasks.get(guild_id)
    if existing and not existing.done():
        return
    _tts_rejoin_tasks[guild_id] = asyncio.create_task(
        _tts_rejoin_loop(guild_id, channel_id), name=f"tts-rejoin-{guild_id}"
    )




_tts_ffmpeg_cached = None
_tts_ffmpeg_resolved = False

def tts_ffmpeg_path():
    global _tts_ffmpeg_cached, _tts_ffmpeg_resolved
    if _tts_ffmpeg_resolved:
        return _tts_ffmpeg_cached
    found = shutil.which("ffmpeg")
    if found:
        _tts_ffmpeg_cached = found
        _tts_ffmpeg_resolved = True
        return found
    try:
        import imageio_ffmpeg
        _tts_ffmpeg_cached = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        _tts_ffmpeg_cached = None
    _tts_ffmpeg_resolved = True
    return _tts_ffmpeg_cached


def tts_opus_ready():
    """Make sure libopus is loaded (discord.py cannot send audio without it)."""
    try:
        if discord.opus.is_loaded():
            return True
    except Exception:
        pass
    import ctypes.util
    candidates = []
    found = ctypes.util.find_library("opus")
    if found:
        candidates.append(found)
    candidates += ["libopus.so.0", "libopus.so", "libopus-0.dll", "libopus.0.dylib", "opus"]
    for name in candidates:
        try:
            discord.opus.load_opus(name)
            if discord.opus.is_loaded():
                logger.info("Loaded Opus library: %s", name)
                return True
        except Exception:
            continue
    return False


def tts_davey_problem():
    """davey 0.2+ with discord.py <= 2.7.1 gives SILENT voice (DAVE never becomes ready).
    Returns a human string if that combination is installed, else None."""
    try:
        from importlib.metadata import version
        dv = version("davey")
    except Exception:
        return None
    try:
        nums = [int(x) for x in re.findall(r"\d+", dv)[:3]]
        while len(nums) < 3:
            nums.append(0)
        dpy = tuple(discord.version_info[:3])
    except Exception:
        return None
    if tuple(nums) >= (0, 2, 0) and dpy <= (2, 7, 1):
        return (
            f"davey {dv} is too new for discord.py {discord.__version__} and makes the bot silent. "
            f"In your host Packages replace `davey` with `davey==0.1.7`, then restart."
        )
    return None


def tts_diagnostics():
    """Plain facts about the voice stack, shown in /debug info and /debug test."""
    import importlib.util
    info = {
        "discord.py": getattr(discord, "__version__", "?"),
        "dave_ok": importlib.util.find_spec("davey") is not None
        and tuple(getattr(discord, "version_info", (0, 0, 0))[:2]) >= (2, 7)
        and tts_davey_problem() is None,
        "opus": tts_opus_ready(),
        "ffmpeg": tts_ffmpeg_path(),
    }
    return info


def tts_missing_requirements():
    import importlib.util
    missing = []
    try:
        if tuple(discord.version_info[:2]) < (2, 7):
            missing.append(f"discord.py 2.7+ (you have {discord.__version__})")
    except Exception:
        pass
    _dv = tts_davey_problem()
    if _dv:
        missing.append("**davey version** — " + _dv)
    if not tts_opus_ready():
        missing.append("libopus (system Opus library)")
    if importlib.util.find_spec("nacl") is None:
        missing.append("PyNaCl")
    if importlib.util.find_spec("davey") is None:
        missing.append("davey")
    has_edge = importlib.util.find_spec("edge_tts") is not None
    has_gtts = importlib.util.find_spec("gtts") is not None
    if not has_gtts:
        missing.append("gTTS (this is the Google girl voice — add `gTTS` to your packages)")
    if not has_edge and not has_gtts:
        missing.append("edge-tts (backup voice)")
    if tts_ffmpeg_path() is None:
        missing.append("imageio-ffmpeg")
    return missing


def tts_get_settings(guild_id):
    if guild_id not in _tts_settings:
        merged = dict(TTS_DEFAULTS)
        merged.update(_tts_saved_settings.get(guild_id, {}))
        merged["autojoin"] = False   # always OFF after a restart; turn on with /set autojoin
        _tts_settings[guild_id] = merged
    return _tts_settings[guild_id]


def _tts_clean_name(name):
    """Make a display name readable for a voice: no emoji, [tags], | bars or fancy symbols."""
    import unicodedata
    name = unicodedata.normalize("NFKC", str(name or ""))   # fancy letters (𝕭𝖎𝖝, ＢＩＸ) -> plain letters
    name = re.sub(r"[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U0001F1E0-\U0001F1FF\uFE0F\u200d]+", " ", name)
    name = re.sub(r"[\[\(\{<][^\]\)\}>]*[\]\)\}>]", " ", name)      # [TAG] (tag) {tag}
    name = re.sub(r"[|/\\_~*`#@:;=+^<>]+", " ", name)
    name = re.sub(r"[^\w\s'.\-]", " ", name)                            # leftover symbols / fancy punctuation
    name = re.sub(r"\s+", " ", name).strip(" .-'")
    return name


def tts_spoken_name(guild_id, member):
    nick = _tts_nicks.get((guild_id, member.id))
    if nick:
        return nick
    for raw in (member.display_name, getattr(member, "global_name", None), member.name):
        cleaned = _tts_clean_name(raw)
        if len(cleaned) >= 2:
            return cleaned[:32]
    return "Someone"


def tts_limit_repeats(text, max_rep):
    if max_rep is None or max_rep <= 0:
        return text
    out, prev, count = [], None, 0
    for ch in text:
        if ch == prev:
            count += 1
            if count <= max_rep:
                out.append(ch)
        else:
            prev, count = ch, 1
            out.append(ch)
    return "".join(out)


_TTS_SLANG = {
    "lol": "L O L", "lmao": "L M A O", "lmfao": "L M F A O", "omg": "oh my god", "brb": "be right back",
    "idk": "I don't know", "idc": "I don't care", "ty": "thank you", "thx": "thanks", "np": "no problem",
    "ngl": "not gonna lie", "tbh": "to be honest", "imo": "in my opinion", "rn": "right now",
    "wyd": "what are you doing", "ig": "I guess", "smh": "shaking my head", "nvm": "never mind",
    "pls": "please", "plz": "please", "u": "you", "ur": "your", "gg": "good game", "wtf": "what the",
    "afk": "away from keyboard", "dm": "D M", "dms": "D Ms", "gn": "good night", "gm": "good morning",
    "bc": "because", "cuz": "because", "tho": "though", "ik": "I know", "ily": "I love you",
}
_TTS_SLANG_RE = re.compile(r"(?<![\w'])(" + "|".join(sorted(map(re.escape, _TTS_SLANG), key=len, reverse=True)) + r")(?![\w'])", re.I)


def _tts_expand_slang(text):
    return _TTS_SLANG_RE.sub(lambda m: _TTS_SLANG[m.group(1).lower()], text)


def tts_clean_text(text, settings=None):
    settings = settings or TTS_DEFAULTS
    if not text:
        return ""
    if DISCORD_GG_INVITE_PATTERN.search(text) or any(
        contains_blocked_phrase(text, word) for word in BLACKLISTED_WORDS
    ):
        return ""
    import unicodedata
    text = unicodedata.normalize("NFKC", text)   # fancy letters read as normal words
    text = re.sub(r"https?://\S+", " link ", text)
    text = re.sub(r"<a?:(\w+):\d+>", r"\1", text)
    text = re.sub(r"<@!?(\d+)>", " someone ", text)
    text = re.sub(r"<@&(\d+)>", " role ", text)
    text = re.sub(r"<#(\d+)>", " channel ", text)
    if settings.get("skip_emoji"):
        text = re.sub(
            r"[\U0001F300-\U0001FAFF\U00002700-\U000027BF\U0001F1E0-\U0001F1FF]+",
            " ",
            text,
        )
    text = re.sub(r"[*_~`|>#]+", " ", text)
    text = re.sub(r"([!?.,])\1{1,}", r"\1", text)  # "!!!!" / "????" -> one
    text = re.sub(r"\s+", " ", text).strip()
    text = tts_limit_repeats(text, settings.get("max_repeated", 3))
    text = _tts_expand_slang(text)
    try:
        limit = int(settings.get("msg_length") or TTS_MAX_CHARS)
    except Exception:
        limit = TTS_MAX_CHARS
    return text[:limit]


_tts_engine_info = {"engine": None, "gtts_error": None}
_tts_gtts_skip_until = 0.0  # only set after EVERY gTTS retry failed; kept short so Google comes back fast

# --- Google girl voice (gTTS = the Google Translate voice) -------------------------------------
# How it works now:
#   1. The message is cut into short natural pieces (sentences packed up to ~110 characters).
#   2. Every piece is fetched from Google AT THE SAME TIME (one request each, no slow
#      one-after-another downloads), and repeated pieces come straight from a cache.
#   3. Each piece is decoded on its own, trimmed of dead air, and joined with a tiny natural pause,
#      so it sounds like one smooth sentence instead of choppy clips.
#   4. If Google ever fails, a female edge-tts voice covers so the channel is never silent.
TTS_GOOGLE_CHUNK_CHARS = 100
TTS_GOOGLE_PARALLEL = 6
TTS_GOOGLE_TEMPO = 1.0     # 1.0 = Google's own speed (reference bot has speaking_rate None). Raise to 1.1 for faster.
TTS_EDGE_TEMPO = 1.0       # edge voices are already brisk
TTS_CACHE_MAX = 300        # remembered Google pieces (name announcements and repeated phrases are instant)
_tts_mp3_cache = {}        # (lang, tld, piece) -> mp3 bytes   (oldest dropped first)


def _tts_cache_get(key):
    data = _tts_mp3_cache.pop(key, None)
    if data is not None:
        _tts_mp3_cache[key] = data  # move to newest
    return data


def _tts_cache_put(key, data):
    _tts_mp3_cache.pop(key, None)
    _tts_mp3_cache[key] = data
    while len(_tts_mp3_cache) > TTS_CACHE_MAX:
        _tts_mp3_cache.pop(next(iter(_tts_mp3_cache)))


def _tts_split_pieces(text, limit=TTS_GOOGLE_CHUNK_CHARS):
    """Cut text into pieces <= limit chars. Sentences stay whole when they fit, short ones are packed
    together, long ones are cut at commas and then at spaces."""
    text = re.sub(r"\s+", " ", text or "").strip()
    if not text:
        return []
    sentences = [s.strip() for s in re.split(r"(?<=[.!?…。！？])\s+", text) if s.strip()]
    units = []
    for s in sentences:
        if len(s) <= limit:
            units.append(s)
            continue
        clauses = [c.strip() for c in re.split(r"(?<=[,;:，、])\s+", s) if c.strip()]
        for c in clauses:
            if len(c) <= limit:
                units.append(c)
                continue
            line = ""
            for word in c.split(" "):
                while len(word) > limit:           # one giant word (spam): hard cut
                    if line:
                        units.append(line)
                        line = ""
                    units.append(word[:limit])
                    word = word[limit:]
                if not line:
                    line = word
                elif len(line) + 1 + len(word) <= limit:
                    line += " " + word
                else:
                    units.append(line)
                    line = word
            if line:
                units.append(line)
    pieces, cur = [], ""
    for u in units:
        if not cur:
            cur = u
        elif len(cur) + 1 + len(u) <= limit:
            cur += " " + u
        else:
            pieces.append(cur)
            cur = u
    if cur:
        pieces.append(cur)
    return pieces


def _tts_piece_pause_ms(piece):
    end = piece.rstrip()[-1:]
    if end in ".!?…。！？":
        return 170
    if end in ",;:，、":
        return 110
    return 70


def _tts_gtts_fetch_sync(piece, lang, tld):
    """One Google request for one short piece -> mp3 bytes."""
    from gtts import gTTS
    buf = io.BytesIO()
    gTTS(
        text=piece,
        lang=lang,
        tld=tld,
        slow=False,
        lang_check=False,
        tokenizer_func=lambda t: [t],   # one request per piece (gTTS would otherwise split again)
        timeout=6,
    ).write_to_fp(buf)
    return buf.getvalue()


async def _tts_google_pieces(text, settings):
    """Fetch every piece from Google in parallel. Returns [(mp3_bytes, pause_ms), ...] or raises."""
    lang = settings.get("language", "en")
    tld = settings.get("tld", "com")
    pieces = _tts_split_pieces(text)
    if not pieces:
        raise RuntimeError("nothing to say")
    sem = asyncio.Semaphore(TTS_GOOGLE_PARALLEL)

    async def one(piece):
        key = (lang, tld, piece)
        cached = _tts_cache_get(key)
        if cached:
            return cached
        last = None
        async with sem:
            for attempt in (1, 2, 3):
                try:
                    data = await asyncio.wait_for(
                        asyncio.to_thread(_tts_gtts_fetch_sync, piece, lang, tld), timeout=7
                    )
                    if data and len(data) > 64:
                        _tts_cache_put(key, data)
                        return data
                    last = RuntimeError("empty audio")
                except Exception as e:
                    last = e
                    logger.warning("Google TTS attempt %s failed: %s: %s", attempt, type(e).__name__, e)
                await asyncio.sleep(0.1 * attempt)
        raise last or RuntimeError("Google TTS failed")

    results = await asyncio.gather(*(one(p) for p in pieces))
    return [(data, _tts_piece_pause_ms(p)) for data, p in zip(results, pieces)]


async def _tts_edge_pieces(text, settings):
    import edge_tts
    handle, path = None, None
    import tempfile
    handle, path = tempfile.mkstemp(suffix=".mp3")
    os.close(handle)
    try:
        voice = settings.get("voice") or "en-US-JennyNeural"
        communicate = edge_tts.Communicate(text, voice)
        await asyncio.wait_for(communicate.save(path), timeout=15)
        with open(path, "rb") as fh:
            data = fh.read()
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
    if len(data) <= 64:
        raise RuntimeError("edge-tts wrote empty file")
    return [(data, 0)]


async def _tts_synthesize(text, settings):
    """Return (pieces, engine_name, tempo). pieces = [(mp3_bytes, pause_ms), ...].
    Google girl voice first (unless that person's voice is an edge-only one); female edge voice as backup."""
    import importlib.util
    global _tts_gtts_skip_until
    errors = []
    has_gtts = importlib.util.find_spec("gtts") is not None
    has_edge = importlib.util.find_spec("edge_tts") is not None
    prefer_edge = settings.get("engine") == "edge" and has_edge

    async def google():
        global _tts_gtts_skip_until
        if not has_gtts:
            errors.append("gTTS not installed (add `gTTS` to your packages to get the Google girl voice)")
            return None
        if time.time() < _tts_gtts_skip_until:
            errors.append("Google skipped (failed a moment ago)")
            return None
        try:
            pieces = await _tts_google_pieces(text, settings)
            _tts_engine_info.update(engine="Google girl (gTTS)", gtts_error=None)
            return pieces, "gTTS", TTS_GOOGLE_TEMPO
        except Exception as e:
            _tts_engine_info["gtts_error"] = f"{type(e).__name__}: {str(e)[:120]}"
            errors.append(f"gTTS: {type(e).__name__}: {e}")
            _tts_gtts_skip_until = time.time() + 15
            return None

    async def edge():
        if not has_edge:
            errors.append("edge-tts not installed")
            return None
        try:
            pieces = await _tts_edge_pieces(text, settings)
            _tts_engine_info["engine"] = "edge-tts" + ("" if prefer_edge else " (backup)")
            return pieces, "edge-tts", TTS_EDGE_TEMPO
        except Exception as e:
            logger.exception("edge-tts failed")
            errors.append(f"edge-tts: {type(e).__name__}: {e}")
            return None

    for engine in ((edge, google) if prefer_edge else (google, edge)):
        got = await engine()
        if got:
            return got
    raise RuntimeError(" | ".join(errors) if errors else "TTS engine failed")


_tts_last_peak = {}  # guild_id -> peak (0-32767) of the last clip we played
_tts_joining = set()  # guild_ids currently inside tts_join (rejoin loop waits)
_TTS_FRAME = 3840  # 20ms of 48kHz stereo s16le


# Voice polish. Google's voice is boxy/"phone-like" (nearly all its energy sits at 300-1000 Hz), so we
# cut the rumble and the boxy low-mids and lift the clarity range where consonants live.
TTS_VOICE_EQ = ""   # "" = raw Google voice, exactly like the reference bot. (Old crisp EQ is kept below in TTS_VOICE_EQ_CRISP.)
TTS_VOICE_EQ_CRISP = (
    "highpass=f=95,"
    "equalizer=f=140:t=q:w=0.9:g=-2.5,"
    "equalizer=f=450:t=q:w=1.0:g=-3,"
    "equalizer=f=2800:t=q:w=0.9:g=4,"
    "equalizer=f=4800:t=q:w=1.0:g=4.5,"
    "treble=g=3:f=7000"
)
TTS_NORMALIZE = False  # False = play Google's own volume (matches the reference). True = level every clip to a steady loudness.


async def _tts_decode_pcm(data, tempo=1.0):
    """Decode mp3 bytes to raw s16le / 48kHz / stereo PCM in memory, with silence trimmed off both ends."""
    exe = tts_ffmpeg_path()
    if not exe:
        raise RuntimeError("ffmpeg not found. Add the imageio-ffmpeg package on the host.")
    trim = "silenceremove=start_periods=1:start_threshold=-48dB:detection=peak"
    parts = []
    if abs(tempo - 1.0) > 0.001:
        parts.append(f"atempo={tempo:.3f}")
    if TTS_VOICE_EQ:
        parts.append(TTS_VOICE_EQ)
    parts += [trim, "areverse", trim, "areverse"]
    chain = ",".join(parts)
    proc = await asyncio.create_subprocess_exec(
        exe, "-nostdin", "-loglevel", "error", "-i", "pipe:0",
        "-vn", "-af", chain,
        "-f", "s16le", "-ac", "2", "-ar", "48000", "pipe:1",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(input=data), timeout=40)
    except asyncio.TimeoutError:
        try:
            proc.kill()
        except Exception:
            pass
        raise RuntimeError("ffmpeg decode timed out")
    if proc.returncode != 0 or not out:
        raise RuntimeError("ffmpeg decode failed: " + (err or b"").decode("utf-8", "ignore")[:200])
    return out


def _tts_pcm_peak(pcm):
    from array import array
    import sys
    usable = len(pcm) - (len(pcm) % 2)
    arr = array("h")
    arr.frombytes(pcm[:usable])
    if sys.byteorder == "big":
        arr.byteswap()
    if not arr:
        return 0
    return max(max(arr), -min(arr))


def _tts_normalize_pcm(pcm, target_rms=0.20, ceiling=0.85, knee=0.50, max_gain=12.0):
    """Level the clip to a steady speech loudness, then round off the peaks with a soft limiter.
    (The old version stretched every clip until its single loudest sample hit 85% and let the rest
    flat-top, which is what made the voice crackle/clip.)"""
    import math
    from array import array
    import sys
    usable = len(pcm) - (len(pcm) % 2)
    arr = array("h")
    arr.frombytes(pcm[:usable])
    if sys.byteorder == "big":
        arr.byteswap()
    if not arr:
        return pcm
    gate = 0.01 * 32767              # only measure the speech, not the gaps
    total, count = 0.0, 0
    for x in arr[::3]:
        if x > gate or x < -gate:
            total += x * x
            count += 1
    if count == 0:
        return pcm
    rms = math.sqrt(total / count) / 32767.0
    gain = max(0.25, min(max_gain, target_rms / rms))
    span = ceiling - knee
    tanh = math.tanh
    out = array("h", bytes(len(arr) * 2))
    for i, x in enumerate(arr):
        v = x * gain / 32767.0
        a = -v if v < 0 else v
        if a > knee:
            a = knee + span * tanh((a - knee) / span)
        out[i] = int((-a if v < 0 else a) * 32767)
    if sys.byteorder == "big":
        out.byteswap()
    return out.tobytes()


def _tts_pad_pcm(pcm):
    """Add silence at both ends so Discord never clips the first/last syllable."""
    lead = b"\x00" * (_TTS_FRAME * 1)    # ~20ms (speech starts almost instantly)
    tail = b"\x00" * (_TTS_FRAME * 3)    # ~60ms
    body = pcm[: len(pcm) - (len(pcm) % _TTS_FRAME)]
    rest = pcm[len(body):]
    if rest:
        body += rest + b"\x00" * (_TTS_FRAME - len(rest))
    return lead + body + tail


_tts_self_reconnect = set()  # guild_ids where WE are deliberately reconnecting voice
_tts_dave_retry_at = {}  # guild_id -> loop time of last forced reconnect


def _tts_dave_ready(voice):
    """True/False for the DAVE session, None when no DAVE session exists."""
    conn = getattr(voice, "_connection", None)
    sess = getattr(conn, "dave_session", None)
    if sess is None:
        return None
    try:
        return bool(getattr(sess, "ready", True))
    except Exception:
        return None


async def _tts_wait_dave(voice, timeout):
    end = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < end:
        state = _tts_dave_ready(voice)
        if state is None or state:
            return True
        await asyncio.sleep(0.25)
    return False


_tts_dave_checked = {}  # guild_id -> id() of the voice client we already waited on


async def _tts_ensure_dave(guild, voice):
    """Give the encryption session a brief moment ONCE per connection; never block later clips."""
    if _tts_dave_checked.get(guild.id) == id(voice):
        return voice
    _tts_dave_checked[guild.id] = id(voice)
    if not await _tts_wait_dave(voice, 2.0):
        logger.warning("TTS: DAVE not reported ready in guild %s (playing anyway)", guild.id)
    return voice


async def _tts_prepare(guild, item):
    """Turn a queue item into ready-to-play PCM (runs while the previous clip is still playing)."""
    if isinstance(item, dict):
        text, user_key = item.get("text") or "", item.get("key")
        speed = item.get("speed") or 1.0
    else:
        text, user_key, speed = str(item), None, 1.0
    if not text:
        return None
    base_settings = tts_get_settings(guild.id)
    settings = _tts_apply_user_voice(base_settings, user_key)
    target = base_settings.get("target_lang")
    if target:
        text = await _tts_translate(text, target)
        v = _tts_voice_for_lang(target)
        if v and str(settings.get("language", "")).lower() != str(target).lower():
            settings = dict(settings)   # speak the translation with a voice that matches its language
            settings["voice"], settings["language"], settings["tld"] = v
            settings["engine"] = "google"
    pieces, engine, tempo = await _tts_synthesize(text, settings)
    tempo = max(0.5, min(2.0, tempo * float(speed)))
    decoded = await asyncio.gather(*(_tts_decode_pcm(data, tempo) for data, _pause in pieces))
    parts = []
    for (_data, pause_ms), chunk in zip(pieces, decoded):
        chunk = chunk[: len(chunk) - (len(chunk) % 4)]
        if not chunk:
            continue
        parts.append(chunk)
        if pause_ms:
            parts.append(b"\x00" * (int(48000 * pause_ms / 1000) * 4))
    pcm = b"".join(parts)
    if len(pcm) < _TTS_FRAME * 5:
        raise RuntimeError("decoded audio is empty/too short")
    peak = await asyncio.to_thread(_tts_pcm_peak, pcm)
    _tts_last_peak[guild.id] = peak
    if peak < 40:
        raise RuntimeError(f"synthesized audio is silent (peak {peak}); TTS engine returned no sound")
    if TTS_NORMALIZE:
        pcm = await asyncio.to_thread(_tts_normalize_pcm, pcm)
    return {"pcm": _tts_pad_pcm(pcm), "engine": engine, "peak": peak, "text": text, "item": item}


async def _tts_player(guild, queue, skip_event):
    loop = asyncio.get_running_loop()
    pending = None  # look-ahead: next clip is built while the current one plays
    try:
        while True:
            if pending is None:
                item = await queue.get()
                pending = asyncio.create_task(_tts_prepare(guild, item))
            current, pending = pending, None
            voice = guild.voice_client
            try:
                ready = await current
                if ready is None:
                    continue
                if _music_blocks_tts(guild.id):
                    continue   # music is playing: stay quiet, never talk over it
                waited = 0.0
                while (voice is None or not voice.is_connected()) and waited < 15:
                    await asyncio.sleep(0.25)
                    waited += 0.25
                    voice = guild.voice_client
                if voice is None or not voice.is_connected():
                    raise RuntimeError("not connected to voice when trying to speak")
                voice = await _tts_ensure_dave(guild, voice)
                if voice.is_playing():
                    voice.stop()
                    await asyncio.sleep(0.1)

                done = asyncio.Event()
                skip_event.clear()

                def finished(error):
                    if error:
                        logger.error("TTS playback error: %s", error)
                        _tts_last_error[guild.id] = f"playback: {error}"
                    loop.call_soon_threadsafe(done.set)

                pcm = ready["pcm"]
                seconds = len(pcm) / (_TTS_FRAME * 50)
                _tts_now[guild.id] = ready["text"]
                if isinstance(ready.get("item"), dict):
                    _tts_last_item[guild.id] = ready["item"]
                    _tts_mark_played(guild.id, ready["item"].get("mid"))
                voice.play(discord.PCMAudio(io.BytesIO(pcm)), after=finished)
                logger.info("TTS [%s] guild=%s %.1fs peak=%s text=%s",
                            ready["engine"], guild.id, seconds, ready["peak"], ready["text"][:80])

                deadline = loop.time() + seconds + 10
                while not done.is_set() and loop.time() < deadline:
                    if pending is None and not queue.empty():
                        pending = asyncio.create_task(_tts_prepare(guild, queue.get_nowait()))
                    try:
                        await asyncio.wait_for(skip_event.wait(), timeout=0.1)
                        if voice.is_playing():
                            voice.stop()
                        skip_event.clear()
                        break
                    except asyncio.TimeoutError:
                        continue
                try:
                    await asyncio.wait_for(done.wait(), timeout=2)
                except asyncio.TimeoutError:
                    if voice.is_playing():
                        voice.stop()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.exception("TTS failed")
                _tts_last_error[guild.id] = f"{type(e).__name__}: {e}"
                try:
                    if voice and voice.is_playing():
                        voice.stop()
                except Exception:
                    pass
            finally:
                _tts_now.pop(guild.id, None)
    finally:
        if pending is not None:
            pending.cancel()


def _tts_end_session(guild_id):
    session = _tts_sessions.pop(guild_id, None)
    if not session:
        return
    try:
        session["skip"].set()
    except Exception:
        pass
    try:
        session["task"].cancel()
    except Exception:
        pass


def _tts_can_use(member, settings):
    role_id = settings.get("required_role_id")
    if role_id is None:
        return True
    return any(r.id == role_id for r in getattr(member, "roles", []))


def _tts_voice_label(settings):
    voice = settings.get("voice") or ""
    for key, (ev, _l, _t, label) in TTS_VOICES.items():
        if ev == voice:
            return label
    return voice or "English (US)"


def _tts_ensure_session(guild, channel_id):
    session = _tts_sessions.get(guild.id)
    if session:
        session["channel_id"] = channel_id
        task = session.get("task")
        if task is None or task.done():
            # Player died — restart it with the same queue
            skip_event = session.get("skip") or asyncio.Event()
            session["skip"] = skip_event
            session["task"] = asyncio.create_task(
                _tts_player(guild, session["queue"], skip_event),
                name=f"tts-{guild.id}",
            )
            logger.warning("TTS player restarted for guild %s", guild.id)
        return session
    queue = asyncio.Queue(maxsize=TTS_QUEUE_LIMIT)
    skip_event = asyncio.Event()
    task = asyncio.create_task(_tts_player(guild, queue, skip_event), name=f"tts-{guild.id}")
    session = {"queue": queue, "task": task, "skip": skip_event, "channel_id": channel_id}
    _tts_sessions[guild.id] = session
    return session


async def tts_join(member):
    if (member.guild.id, member.id) in _tts_banned:
        return False, "You're blocked from using TTS in this server."
    channel = member.voice.channel if member.voice else None
    if channel is None:
        return False, "Join a voice channel first, then try again."
    missing = tts_missing_requirements()
    if missing:
        return False, (
            "Voice isn't set up on the host yet. Missing packages: "
            + ", ".join(missing)
            + "\n\nOn the host Packages tab keep: `discord.py>=2.7`, `PyNaCl`, `davey==0.1.7`, `edge-tts`, "
            "`gTTS`, `imageio-ffmpeg`. If `libopus` is listed, the host OS must provide it "
            "(ask the host to install `libopus0` / `opus`)."
        )
    guild = member.guild
    settings = tts_get_settings(guild.id)
    if not _tts_can_use(member, settings) and not is_staff_member(member):
        role = guild.get_role(settings["required_role_id"])
        need = role.mention if role else "the required role"
        return False, f"You need {need} to use TTS here."

    if guild.id in _music_sessions:
        _vc = guild.voice_client
        if not (_vc and _vc.is_connected() and _vc.channel and _vc.channel.id == channel.id):
            _where = _vc.channel.mention if _vc and _vc.channel else "a voice channel"
            return False, f"🎵 Music is playing in {_where}. Join that channel to turn on TTS there."
        _tts_manual_leave.discard(guild.id)
        _tts_sticky_save(guild.id, channel.id)
        _tts_ensure_session(guild, channel.id)
        return True, (f"✅ 🔊 TTS is on in {channel.mention}. I stay quiet while music plays "
                      f"and read chat again when the music stops.")

    # Stop the background rejoin loop so it cannot fight with this manual join
    _old = _tts_rejoin_tasks.pop(guild.id, None)
    if _old and not _old.done():
        _old.cancel()
    _tts_joining.add(guild.id)
    try:
        return await _tts_join_inner(member, channel, guild, settings)
    finally:
        _tts_joining.discard(guild.id)


async def _tts_join_inner(member, channel, guild, settings):
    voice = guild.voice_client
    if (
        voice and voice.is_connected() and voice.channel
        and voice.channel.id == channel.id and guild.id in _tts_sessions
    ):
        names = "on" if settings.get("say_names") else "off"
        return True, (
            f"✅ 🔊 Already in {channel.mention}. I'll keep reading everything sent in "
            f"{channel.mention} out loud.\n"
            f"Language: **{_tts_voice_label(settings)}** • Names: **{names}** • `/leave` to stop."
        )

    if voice and voice.is_connected() and voice.channel and voice.channel.id != channel.id:
        if any(not m.bot for m in voice.channel.members):
            return False, f"I'm already being used in {voice.channel.mention}."
        try:
            await voice.move_to(channel)
        except Exception as error:
            logger.exception("TTS move failed")
            return False, f"I couldn't move to that channel ({type(error).__name__})."
    else:
        permissions = channel.permissions_for(guild.me)
        if not (permissions.view_channel and permissions.connect and permissions.speak):
            return False, "I need **View Channel**, **Connect**, and **Speak** in that voice channel."
        try:
            if voice and voice.is_connected():
                await voice.disconnect(force=True)
            await channel.connect(timeout=30, reconnect=True, self_deaf=False, self_mute=False)
        except Exception as error:
            logger.exception("TTS could not connect to voice")
            if guild.voice_client:
                try:
                    await guild.voice_client.disconnect(force=True)
                except Exception:
                    pass
            return False, f"I couldn't connect to voice ({type(error).__name__}). Check the console."

    _tts_manual_leave.discard(guild.id)
    _tts_sticky_save(guild.id, channel.id)
    session = _tts_ensure_session(guild, channel.id)
    # Clear previous error and prove audio works
    _tts_last_error.pop(guild.id, None)
    # TTS is live as soon as the bot is in the channel; nothing is spoken on join.
    asyncio.create_task(_tts_announce(channel, "I joined, so I'm reading this voice channel's chat now."))
    names = "on" if settings.get("say_names") else "off"
    mine = _tts_user_lang.get((guild.id, member.id))
    voice_name = TTS_VOICES[mine][3] if mine in TTS_VOICES else _tts_voice_label(settings)
    return True, (
        f"✅ 🔊 Joined {channel.mention}. Just type in {channel.mention} and I'll read it out loud.\n"
        f"Your voice: **{voice_name}** • Names: **{names}** • `/set voice` to change yours • `/leave` to stop."
    )


async def tts_leave(member):
    guild = member.guild
    voice = guild.voice_client
    if voice is None or not voice.is_connected():
        _tts_end_session(guild.id)
        return False, "I'm not in a voice channel."
    channel = voice.channel
    in_same = member.voice and member.voice.channel and member.voice.channel.id == channel.id
    if not in_same and not is_staff_member(member):
        return False, "Join my voice channel to make me leave."
    ch_mention = channel.mention if channel else "the voice channel"
    if guild.id in _music_sessions:
        _tts_manual_leave.add(guild.id)
        _tts_sticky_clear(guild.id)
        _task = _tts_rejoin_tasks.pop(guild.id, None)
        if _task and not _task.done():
            _task.cancel()
        _tts_end_session(guild.id)
        return True, "✅ 🔇 TTS is off. The music keeps playing, use `/music stop` to end it."
    # Explicit leave — do not auto-rejoin until someone joins again
    _tts_manual_leave.add(guild.id)
    _tts_sticky_clear(guild.id)
    task = _tts_rejoin_tasks.pop(guild.id, None)
    if task and not task.done():
        task.cancel()
    _tts_end_session(guild.id)
    try:
        await voice.disconnect(force=True)
    except Exception:
        logger.exception("TTS leave disconnect failed")
    return True, (
        f"✅ 🔇 Left {ch_mention}. I won't read chat out loud anymore.\n"
        f"Use `/join` when you want me back."
    )


async def tts_skip(member):
    session = _tts_sessions.get(member.guild.id)
    voice = member.guild.voice_client
    if not session or voice is None or not voice.is_connected():
        return False, "Nothing is being read right now."
    if not (member.voice and member.voice.channel == voice.channel) and not is_staff_member(member):
        return False, "Join the voice channel (or be staff) to skip."
    session["skip"].set()
    return True, "⏭️ Skipped the current message."


async def tts_clear(member):
    session = _tts_sessions.get(member.guild.id)
    if not session:
        return False, "There is no TTS session active."
    if not is_staff_member(member):
        voice = member.guild.voice_client
        if not (voice and member.voice and member.voice.channel == voice.channel):
            return False, "Join the voice channel (or be staff) to clear the queue."
    q = session["queue"]
    cleared = 0
    while not q.empty():
        try:
            q.get_nowait()
            cleared += 1
        except asyncio.QueueEmpty:
            break
    session["skip"].set()
    return True, f"🗑️ Cleared **{cleared}** message(s) from the queue."


async def tts_say(member, text: str):
    text = (text or "").strip()
    if not text:
        return False, "What should I say?"
    if len(text) > TTS_MAX_CHARS:
        return False, f"Keep it under {TTS_MAX_CHARS} characters."
    guild = member.guild
    voice = guild.voice_client
    session = _tts_sessions.get(guild.id)
    if not session or voice is None or not voice.is_connected():
        return False, "I'm not in a voice channel. Use `/join` first."
    if _music_blocks_tts(guild.id):
        return False, "🎵 Music is playing, so TTS is paused until it stops."
    settings = tts_get_settings(guild.id)
    if (guild.id, member.id) in _tts_banned:
        return False, "You're blocked from using TTS in this server."
    if not _tts_can_use(member, settings) and not is_staff_member(member):
        return False, "You don't have the required role to use TTS."
    cleaned = tts_clean_text(text, settings)
    if not cleaned:
        return False, "That message can't be read (blocked content)."
    if session["queue"].full():
        return False, "The queue is full. Wait a bit or `/clear`."
    name = tts_spoken_name(guild.id, member) if (
        settings.get("say_names") and _tts_needs_name(guild.id, member.id)
    ) else None
    cleaned = _tts_apply_pronounce(guild.id, cleaned)
    spoken = f"{name} said {cleaned}" if name else cleaned
    session["queue"].put_nowait(_tts_pack(spoken, guild.id, member.id, body=cleaned))
    return True, f"📢 Queued: *{cleaned[:80]}{'…' if len(cleaned) > 80 else ''}*"


def _tts_voice_facts(guild):
    """Mute state + DAVE encryption state of the live voice connection."""
    facts = []
    try:
        from importlib.metadata import version as _ver
        facts.append(f"davey={_ver('davey')}")
    except Exception:
        facts.append("davey=NOT INSTALLED")
    me = guild.me
    vs = getattr(me, "voice", None)
    if vs is not None:
        facts.append(
            f"server-mute={vs.mute} self-mute={vs.self_mute} server-deaf={vs.deaf} suppressed={vs.suppress}"
        )
    voice = guild.voice_client
    conn = getattr(voice, "_connection", None)
    for obj, label in ((conn, "conn"), (voice, "vc")):
        if obj is None:
            continue
        for name in dir(obj):
            if "dave" not in name.lower():
                continue
            try:
                val = getattr(obj, name)
            except Exception:
                continue
            if callable(val):
                continue
            if name.lower().endswith("session") and val is not None:
                for sub in ("ready", "protocol_version", "epoch", "status"):
                    try:
                        sv = getattr(val, sub)
                        if not callable(sv):
                            facts.append(f"{label}.{name}.{sub}={sv}")
                    except Exception:
                        pass
            facts.append(f"{label}.{name}={str(val)[:40]}")
    return facts


async def tts_test(member):
    guild = member.guild
    voice = guild.voice_client
    session = _tts_sessions.get(guild.id)
    if not session or voice is None or not voice.is_connected():
        return False, "I'm not in a voice channel. Use `/join` first."
    if _music_blocks_tts(guild.id):
        return False, "🎵 Music is playing, so TTS is paused until it stops."
    diag = tts_diagnostics()
    _tts_last_error.pop(guild.id, None)
    _tts_last_peak.pop(guild.id, None)
    try:
        session["queue"].put_nowait(_tts_pack("Audio test. If you can hear this, text to speech is working.", guild.id, member.id))
    except asyncio.QueueFull:
        return False, "The queue is full. Try `/clear` first."
    for _ in range(90):
        await asyncio.sleep(0.5)
        if _tts_last_error.get(guild.id) or (guild.id in _tts_last_peak and not voice.is_playing()):
            break
    err = _tts_last_error.get(guild.id)
    peak = _tts_last_peak.get(guild.id)
    _eng = _tts_engine_info.get("engine") or "?"
    if _tts_engine_info.get("gtts_error"):
        _eng += f" (gTTS failed: {_tts_engine_info['gtts_error']})"
    report = (
        f"Voice engine: **{_eng}**\n"
        f"discord.py `{diag['discord.py']}` • DAVE {'ok' if diag['dave_ok'] else '**MISSING/too old**'} • "
        f"Opus {'ok' if diag['opus'] else '**NOT LOADED**'} • ffmpeg {'ok' if diag['ffmpeg'] else '**MISSING**'}"
    )
    facts = _tts_voice_facts(guild)
    logger.info("TTS voice facts guild=%s: %s", guild.id, facts)
    if facts:
        report += "\n`" + " | ".join(facts)[:900] + "`"
    if err:
        return False, f"❌ Audio test failed: `{err[:200]}`\n{report}"
    return True, (
        f"🔊 Test clip sent (loudness {peak}/32767). If you heard nothing, the problem is the "
        f"voice link (usually discord.py older than 2.7 / DAVE or Opus), not the TTS engine.\n{report}"
    )


def _tts_status_embed(guild):
    settings = tts_get_settings(guild.id)
    session = _tts_sessions.get(guild.id)
    voice = guild.voice_client
    role = guild.get_role(settings["required_role_id"]) if settings.get("required_role_id") else None
    text_ch = guild.get_channel(settings["text_channel_id"]) if settings.get("text_channel_id") else None
    err = _tts_last_error.get(guild.id)
    lines = [
        f"**Voice channel:** {voice.channel.mention if voice and voice.is_connected() else 'Not connected'}",
        f"**Speaking now:** {'yes' if voice and voice.is_playing() else 'no'}",
        f"**Queue:** {session['queue'].qsize() if session else 0} / {TTS_QUEUE_LIMIT}",
        f"**Language / voice:** {_tts_voice_label(settings)}",
        f"**Say names:** {'on' if settings.get('say_names') else 'off'}",
        f"**Required role:** {role.mention if role else 'none (everyone)'}",
        f"**Required prefix:** `{settings['required_prefix']}`" if settings.get("required_prefix") else "**Required prefix:** none",
        f"**Ignore bots:** {'on' if settings.get('bot_ignore') else 'off'}",
        f"**Skip emoji:** {'on' if settings.get('skip_emoji') else 'off'}",
        f"**Require voice:** {'on' if settings.get('require_voice') else 'off'}",
        f"**Translate to:** {settings['target_lang']}" if settings.get("target_lang") else "**Translate to:** off",
        f"**Extra text channel:** {text_ch.mention if text_ch else 'none'}",
        f"**ffmpeg:** `{tts_ffmpeg_path() or 'MISSING — add imageio-ffmpeg'}`",
    ]
    diag = tts_diagnostics()
    lines.append(f"**discord.py:** `{diag['discord.py']}` • **DAVE (davey):** {'ok' if diag['dave_ok'] else 'MISSING/too old'}")
    lines.append(f"**Opus:** {'loaded' if diag['opus'] else 'NOT LOADED'}")
    _dr = _tts_dave_ready(voice) if voice and voice.is_connected() else None
    lines.append(f"**Voice encryption ready:** {'n/a' if _dr is None else ('yes' if _dr else 'NO — audio will be silent')}")
    _eng = _tts_engine_info.get("engine")
    if _eng:
        extra = f" — gTTS failed: `{_tts_engine_info['gtts_error']}`" if _tts_engine_info.get("gtts_error") else ""
        lines.append(f"**Voice engine in use:** {_eng}{extra}")
    peak = _tts_last_peak.get(guild.id)
    if peak is not None:
        lines.append(f"**Last clip loudness:** {peak}/32767")
    if err:
        lines.append(f"**Last error:** `{err[:200]}`")
    embed = discord.Embed(
        title="🌌 Steal A Galacticrot · TTS Status",
        description="\n".join(lines),
        color=GALAXY_ACCENT,
        timestamp=discord.utils.utcnow(),
    )
    embed.set_footer(text="GALAXY  ·  TTS")
    return embed


def _rs_opt(value, wrap=None):
    """Print a value the way the other bot's debug panel does: Some(x) / None."""
    if value is None:
        return "None"
    return f"Some({wrap(value) if wrap else value})"


def _tts_debug_embed(guild, user):
    st = tts_get_settings(guild.id)
    session = _tts_sessions.get(guild.id)
    voice = guild.voice_client
    connected = bool(voice and voice.is_connected() and voice.channel)
    vc = (f"Some(VoiceDebug {{ is_open: true, channel_id: ChannelId({voice.channel.id}) }})"
          if connected else "None")
    key = _tts_user_lang.get((guild.id, user.id))
    if key in TTS_VOICES:
        _ev, u_lang, u_tld, _label = TTS_VOICES[key]
    else:
        u_lang, u_tld = st.get("language", "en"), st.get("tld", "com")
    guild_mode = "edge-tts" if st.get("engine") == "edge" else "gTTS"
    user_mode = "edge-tts" if key in TTS_EDGE_ONLY else guild_mode
    speed = _tts_user_speed.get((guild.id, user.id))
    flags = " | ".join(name for name, on in (
        ("XSAID", st.get("say_names")), ("BOT_IGNORE", st.get("bot_ignore")),
        ("REQUIRE_VOICE", st.get("require_voice")), ("SKIP_EMOJI", st.get("skip_emoji")),
        ("AUTOJOIN", st.get("autojoin")),
    ) if on) or "(none)"
    nick = _tts_nicks.get((guild.id, user.id))
    try:
        msg_len = int(st.get("msg_length") or TTS_MAX_CHARS)
    except Exception:
        msg_len = TTS_MAX_CHARS
    diag = tts_diagnostics()
    peak = _tts_last_peak.get(guild.id)
    err = _tts_last_error.get(guild.id)
    lines = [
        f"Shard ID: `{guild.shard_id if guild.shard_id is not None else 0}`",
        f"Voice Connection: `{vc}`",
        f"Voice Engine: `{_tts_engine_info.get('engine') or 'not used yet'}`",
        "",
        "Server Data: `GuildRow { "
        f"channel: {_rs_opt(st.get('text_channel_id'), lambda v: f'ChannelId({v})')}, "
        f"required_role: {_rs_opt(st.get('required_role_id'), lambda v: f'RoleId({v})')}, "
        f"msg_length: {msg_len}, "
        f"repeated_chars: {_rs_opt(st.get('max_repeated') or None)}, "
        f"prefix: \"{PREFIX}\", "
        f"target_lang: {_rs_opt(st.get('target_lang'), lambda v: chr(34) + v + chr(34))}, "
        f"required_prefix: {_rs_opt(st.get('required_prefix'), lambda v: chr(34) + v + chr(34))}, "
        f"voice_mode: {guild_mode}, flags: {flags} }}`",
        f"User Data: `UserRow {{ bot_banned: {'true' if (guild.id, user.id) in _tts_banned else 'false'}, "
        f"voice_mode: {user_mode}, speaking_rate: {_rs_opt(speed)} }}`",
        f"Nickname Data: `NicknameRow {{ name: {_rs_opt(nick, lambda v: chr(34) + v + chr(34))} }}`",
        f"User Voice Data: `UserVoiceRow {{ user_id: Some(UserId({user.id})), mode: {user_mode}, "
        f"voice: Some(\"{u_lang}\"), tld: \"{u_tld}\", speaking_rate: {_rs_opt(speed)} }}`",
        f"Guild Voice Data: `GuildVoiceRow {{ guild_id: Some(GuildId({guild.id})), mode: {guild_mode}, "
        f"voice: \"{st.get('language', 'en')}\" }}`",
        "",
        f"Queue: `{session['queue'].qsize() if session else 0}/{TTS_QUEUE_LIMIT}` • "
        f"Speaking: `{'yes' if voice and voice.is_playing() else 'no'}`",
        f"discord.py: `{diag['discord.py']}` • DAVE: `{'ok' if diag['dave_ok'] else 'MISSING/too old'}` • "
        f"Opus: `{'ok' if diag['opus'] else 'NOT LOADED'}` • ffmpeg: `{'ok' if diag['ffmpeg'] else 'MISSING'}`",
        f"Blocked from TTS: `{sum(1 for g, _u in _tts_banned if g == guild.id)}` • "
        f"Custom pronunciations: `{len(_tts_pronounce.get(guild.id, {}))}`",
    ]
    if peak is not None:
        lines.append(f"Last clip loudness: `{peak}/32767`")
    if err:
        lines.append(f"Last error: `{err[:200]}`")
    embed = discord.Embed(
        title="TTS Bot Debug Info",
        description="\n".join(lines)[:4000],
        color=GALAXY_ACCENT,
        timestamp=discord.utils.utcnow(),
    )
    embed.set_footer(text="GALAXY  ·  TTS")
    return embed


def _tts_embed(worked, text):
    return discord.Embed(
        description=text,
        color=SUCCESS_COLOR if worked else ERROR_COLOR,
        timestamp=discord.utils.utcnow(),
    )


def _tts_staff_only(member):
    return (is_staff_member(member) or member.guild_permissions.manage_guild
            or any(r.id == STAFF_TEAM_ROLE_ID for r in member.roles))


def _tts_manager_only(member):
    """Manager and above (Perm 5+). Owner, Discord administrators and special users also pass, like the other commands."""
    guild = getattr(member, "guild", None)
    return bool(
        member.id in SPECIAL_USERS
        or (guild is not None and member.id == guild.owner_id)
        or member.guild_permissions.administrator
        or has_staff_rank(member, 5)
    )


set_group = discord.app_commands.Group(
    name="set",
    description="Change your TTS voice and the server's TTS settings",
    guild_only=True,
)
debug_group = discord.app_commands.Group(
    name="debug",
    description="TTS debug tools",
    guild_only=True,
)


async def _tts_slash_safe(interaction: discord.Interaction, coro):
    """Always acknowledge the interaction, even if the handler crashes."""
    deferred = False
    try:
        if not interaction.response.is_done():
            await interaction.response.defer()
            deferred = True
    except Exception:
        pass
    try:
        ok, msg = await coro
        if ok and interaction.guild_id:
            _tts_settings_save(interaction.guild_id)   # keep settings through restarts
        embed = _tts_embed(ok, msg)
        if deferred or interaction.response.is_done():
            await interaction.followup.send(embed=embed)
        else:
            await interaction.response.send_message(embed=embed)
    except Exception as e:
        logger.exception("TTS slash command failed")
        err_embed = _tts_embed(False, f"Something went wrong: `{type(e).__name__}: {e}`")
        try:
            if deferred or interaction.response.is_done():
                await interaction.followup.send(embed=err_embed, ephemeral=True)
            else:
                await interaction.response.send_message(embed=err_embed, ephemeral=True)
        except Exception:
            pass


@bot.tree.command(name="join", description="Join your voice channel and read its chat out loud")
@discord.app_commands.guild_only()
async def tts_join_slash(interaction: discord.Interaction):
    await _tts_slash_safe(interaction, tts_join(interaction.user))


@bot.tree.command(name="leave", description="Stop reading and leave the voice channel")
@discord.app_commands.guild_only()
async def tts_leave_slash(interaction: discord.Interaction):
    await _tts_slash_safe(interaction, tts_leave(interaction.user))


@bot.tree.command(name="skip", description="Skip the message being read right now")
@discord.app_commands.guild_only()
async def tts_skip_slash(interaction: discord.Interaction):
    await _tts_slash_safe(interaction, tts_skip(interaction.user))


@bot.tree.command(name="clear", description="Clear the TTS message queue")
@discord.app_commands.guild_only()
async def tts_clear_slash(interaction: discord.Interaction):
    await _tts_slash_safe(interaction, tts_clear(interaction.user))


@bot.tree.command(name="say", description="Say something out loud in the voice channel")
@discord.app_commands.guild_only()
@discord.app_commands.describe(text="What the bot should read")
async def tts_say_slash(interaction: discord.Interaction, text: str):
    await _tts_slash_safe(interaction, tts_say(interaction.user, text))


@debug_group.command(name="test", description="Play a test clip and report what's wrong if it's silent")
async def tts_test_slash(interaction: discord.Interaction):
    await _tts_slash_safe(interaction, tts_test(interaction.user))


@debug_group.command(name="info", description="Show TTS debug info (shard, voice link, server/user data)")
async def tts_status_slash(interaction: discord.Interaction):
    # Answer Discord IMMEDIATELY so it never shows "did not respond"
    try:
        await interaction.response.defer()
    except Exception:
        try:
            await interaction.response.send_message("Loading status…", ephemeral=True)
        except Exception:
            return
    try:
        embed = _tts_debug_embed(interaction.guild, interaction.user)
        await interaction.followup.send(embed=embed)
    except Exception as e:
        logger.exception("TTS status failed")
        try:
            await interaction.followup.send(f"Status failed: `{type(e).__name__}: {e}`", ephemeral=True)
        except Exception:
            pass



def _tts_set_my_language(guild_id, user_id, raw, other=None):
    """Shared by slash + prefix. Changes ONLY one person's voice (yours, or `other` when staff picks someone)."""
    whose = f"{other.mention}'s" if other else "Your"
    their = "their" if other else "your"
    key = (raw or "").strip().lower().replace("_", "-")
    if key in ("", "show", "current"):
        mine = _tts_user_lang.get((guild_id, user_id))
        label = TTS_VOICES[mine][3] if mine in TTS_VOICES else "default (English US)"
        return True, f"🗣️ {whose} TTS voice is **{label}**. Use `/voices` to see the options."
    if key in ("reset", "default", "off", "none"):
        _tts_user_lang_set(guild_id, user_id, None)
        return True, f"🗣️ {whose} TTS voice is back to the default. This only affected {'them' if other else 'you'}."
    if key not in TTS_VOICES:
        sample = ", ".join(list(TTS_VOICES.keys())[:12]) + ", …"
        return False, f"Unknown voice `{raw}`. Try: {sample}\nUse `/voices` for the full list."
    _tts_user_lang_set(guild_id, user_id, key)
    return True, (
        f"🗣️ {whose} TTS voice is now **{TTS_VOICES[key][3]}** (`{key}`). I'll still read English, just "
        f"with that accent — and only **{their}** messages change, nobody else's."
    )


def _tts_pick_target(interaction, user):
    """Returns (member, error). Anyone can edit themselves; only staff can pick someone else."""
    if user is None or user.id == interaction.user.id:
        return interaction.user, None
    if not _tts_staff_only(interaction.user):
        return None, "Only staff can change TTS settings for another person."
    if user.bot:
        return None, "Bots don't have TTS settings."
    return user, None


@set_group.command(name="voice", description="Change your voice accent (staff can pick another person)")
@discord.app_commands.describe(voice="Language code, e.g. en-us, en-uk, es, fr, ja — or 'reset'",
                               user="Staff only: set it for this person instead of yourself")
async def tts_language_slash(interaction: discord.Interaction, voice: str, user: discord.Member = None):
    async def _run():
        target, err = _tts_pick_target(interaction, user)
        if err:
            return False, err
        return _tts_set_my_language(interaction.guild_id, target.id, voice,
                                    other=target if target.id != interaction.user.id else None)
    await _tts_slash_safe(interaction, _run())


@tts_language_slash.autocomplete("voice")
async def tts_language_autocomplete(interaction: discord.Interaction, current: str):
    current = (current or "").lower()
    choices = []
    for key, (_, _, _, label) in TTS_VOICES.items():
        if current in key or current in label.lower():
            choices.append(discord.app_commands.Choice(name=f"{label} ({key})", value=key))
        if len(choices) >= 25:
            break
    if not choices:
        choices = [
            discord.app_commands.Choice(name=f"{label} ({key})", value=key)
            for key, (_, _, _, label) in list(TTS_VOICES.items())[:25]
        ]
    return choices


@set_group.command(name="autojoin", description="Join voice channels automatically when someone joins")
@discord.app_commands.describe(enabled="Turn auto-join on or off")
@discord.app_commands.choices(enabled=[
    discord.app_commands.Choice(name="on", value="on"),
    discord.app_commands.Choice(name="off", value="off"),
])
async def tts_autojoin_slash(interaction: discord.Interaction, enabled: discord.app_commands.Choice[str]):
    async def _run():
        if not _tts_staff_only(interaction.user):
            return False, "Only staff can change this setting."
        on = enabled.value == "on"
        tts_get_settings(interaction.guild_id)["autojoin"] = on
        return True, f"Auto-join is now **{'on' if on else 'off'}**."
    await _tts_slash_safe(interaction, _run())


@set_group.command(name="xsaid", description="Say who sent each message (\"Name said …\")")
@discord.app_commands.describe(enabled="Turn name announcements on or off")
@discord.app_commands.choices(enabled=[
    discord.app_commands.Choice(name="on", value="on"),
    discord.app_commands.Choice(name="off", value="off"),
])
async def tts_names_slash(interaction: discord.Interaction, enabled: discord.app_commands.Choice[str]):
    async def _run():
        if not _tts_staff_only(interaction.user):
            return False, "Only staff can change this setting."
        on = enabled.value == "on"
        tts_get_settings(interaction.guild_id)["say_names"] = on
        return True, f"Names are now **{'on' if on else 'off'}**."
    await _tts_slash_safe(interaction, _run())


@set_group.command(name="required_role", description="Require a role to use TTS (leave empty to allow everyone)")
@discord.app_commands.describe(role="Required role, or omit to clear")
async def tts_role_slash(interaction: discord.Interaction, role: discord.Role = None):
    async def _run():
        if not _tts_staff_only(interaction.user):
            return False, "Only staff can change this setting."
        settings = tts_get_settings(interaction.guild_id)
        settings["required_role_id"] = role.id if role else None
        if role:
            return True, f"TTS now requires {role.mention}."
        return True, "TTS is open to everyone again."
    await _tts_slash_safe(interaction, _run())


@set_group.command(name="required_prefix", description="Only read messages that start with this prefix (empty = off)")
@discord.app_commands.describe(prefix="Prefix text, or leave empty to disable")
async def tts_prefix_slash(interaction: discord.Interaction, prefix: str = None):
    async def _run():
        if not _tts_staff_only(interaction.user):
            return False, "Only staff can change this setting."
        settings = tts_get_settings(interaction.guild_id)
        cleaned = (prefix or "").strip() or None
        settings["required_prefix"] = cleaned
        if cleaned:
            return True, f"Only messages starting with `{cleaned}` will be read."
        return True, "Prefix filter disabled — all messages can be read."
    await _tts_slash_safe(interaction, _run())


@set_group.command(name="botignore", description="Ignore messages from bots and webhooks")
@discord.app_commands.describe(enabled="on = ignore bots, off = read bots too")
@discord.app_commands.choices(enabled=[
    discord.app_commands.Choice(name="on", value="on"),
    discord.app_commands.Choice(name="off", value="off"),
])
async def tts_botignore_slash(interaction: discord.Interaction, enabled: discord.app_commands.Choice[str]):
    async def _run():
        if not _tts_staff_only(interaction.user):
            return False, "Only staff can change this setting."
        on = enabled.value == "on"
        tts_get_settings(interaction.guild_id)["bot_ignore"] = on
        return True, f"Bot ignore is **{'on' if on else 'off'}**."
    await _tts_slash_safe(interaction, _run())


@set_group.command(name="skip_emoji", description="Strip emoji from messages before reading")
@discord.app_commands.describe(enabled="on = skip emoji, off = try to read them")
@discord.app_commands.choices(enabled=[
    discord.app_commands.Choice(name="on", value="on"),
    discord.app_commands.Choice(name="off", value="off"),
])
async def tts_skip_emoji_slash(interaction: discord.Interaction, enabled: discord.app_commands.Choice[str]):
    async def _run():
        if not _tts_staff_only(interaction.user):
            return False, "Only staff can change this setting."
        on = enabled.value == "on"
        tts_get_settings(interaction.guild_id)["skip_emoji"] = on
        return True, f"Skip emoji is **{'on' if on else 'off'}**."
    await _tts_slash_safe(interaction, _run())


@set_group.command(name="audience_ignore", description="Same as /set require_voice (only read people in the voice channel)")
@discord.app_commands.describe(enabled="on = must be in VC, off = anyone in the text chat")
@discord.app_commands.choices(enabled=[
    discord.app_commands.Choice(name="on", value="on"),
    discord.app_commands.Choice(name="off", value="off"),
])
async def tts_require_voice_slash(interaction: discord.Interaction, enabled: discord.app_commands.Choice[str]):
    async def _run():
        if not _tts_staff_only(interaction.user):
            return False, "Only staff can change this setting."
        on = enabled.value == "on"
        tts_get_settings(interaction.guild_id)["require_voice"] = on
        return True, f"Require voice is **{'on' if on else 'off'}**."
    await _tts_slash_safe(interaction, _run())


@set_group.command(name="channel", description="Also read messages from a specific text channel (or clear)")
@discord.app_commands.describe(channel="Text channel to read, or omit to clear")
async def tts_setup_slash(interaction: discord.Interaction, channel: discord.TextChannel = None):
    async def _run():
        if not _tts_staff_only(interaction.user):
            return False, "Only staff can change this setting."
        settings = tts_get_settings(interaction.guild_id)
        settings["text_channel_id"] = channel.id if channel else None
        if channel:
            return True, f"I'll also read messages from {channel.mention} while in voice."
        return True, "Extra text channel cleared — only the voice channel chat is read."
    await _tts_slash_safe(interaction, _run())


@set_group.command(name="nick", description="Set how a name is spoken (\"Name said …\") - staff can pick another person")
@discord.app_commands.describe(name="Spoken name, or leave empty to reset to the display name",
                               user="Staff only: set it for this person instead of yourself")
async def tts_nick_slash(interaction: discord.Interaction, name: str = None, user: discord.Member = None):
    async def _run():
        target, err = _tts_pick_target(interaction, user)
        if err:
            return False, err
        other = target.id != interaction.user.id
        cleaned = (name or "").strip()
        if not cleaned:
            _tts_nick_set(interaction.guild_id, target.id, None)
            who = f"{target.mention}'s" if other else "Your"
            return True, f"{who} spoken name was reset to the display name. (Discord name was not changed.)"
        if len(cleaned) > 32:
            return False, "Keep the spoken name under 32 characters."
        _tts_nick_set(interaction.guild_id, target.id, cleaned)
        who = f"{target.mention}" if other else "you"
        return True, f"I'll call {who} **{cleaned}** when reading messages. Only the voice uses it; the Discord name stays the same."
    await _tts_slash_safe(interaction, _run())


@bot.tree.command(name="voices", description="List available TTS languages and accents")
@discord.app_commands.guild_only()
async def tts_voices_slash(interaction: discord.Interaction):
    try:
        if not interaction.response.is_done():
            await interaction.response.defer()
    except Exception:
        pass
    try:
        lines = [f"`{key}` — {label}" for key, (_, _, _, label) in TTS_VOICES.items()]
        embed = discord.Embed(
            title="🌌 Steal A Galacticrot · TTS Voices",
            description="Use `/set voice` to switch.\n\n" + "\n".join(lines),
            color=GALAXY_ACCENT,
            timestamp=discord.utils.utcnow(),
        )
        embed.set_footer(text="GALAXY  ·  TTS")
        if interaction.response.is_done():
            await interaction.followup.send(embed=embed)
        else:
            await interaction.response.send_message(embed=embed)
    except Exception as e:
        logger.exception("TTS voices failed")
        try:
            msg = _tts_embed(False, f"Failed: `{type(e).__name__}: {e}`")
            if interaction.response.is_done():
                await interaction.followup.send(embed=msg, ephemeral=True)
            else:
                await interaction.response.send_message(embed=msg, ephemeral=True)
        except Exception:
            pass


@set_group.command(name="server_voice", description="Staff: change the server's default voice/accent")
@discord.app_commands.describe(voice="Language code, e.g. en-us, en-uk, es, fr, ja")
async def tts_server_voice_slash(interaction: discord.Interaction, voice: str):
    async def _run():
        if not _tts_staff_only(interaction.user):
            return False, "Only staff can change the server voice."
        key = voice.strip().lower().replace("_", "-")
        if key not in TTS_VOICES:
            return False, f"Unknown voice `{voice}`. Use `/voices` for the list."
        edge_v, lang, tld, label = TTS_VOICES[key]
        st = tts_get_settings(interaction.guild_id)
        st["voice"], st["language"], st["tld"] = edge_v, lang, tld
        return True, f"🗣️ Server default voice is now **{label}**. People who used `/set voice` keep their own."
    await _tts_slash_safe(interaction, _run())


@tts_server_voice_slash.autocomplete("voice")
async def tts_server_voice_autocomplete(interaction: discord.Interaction, current: str):
    return await tts_language_autocomplete(interaction, current)


@set_group.command(name="msg_length", description="Staff: max characters read per message (10-250)")
@discord.app_commands.describe(length="Maximum characters per message")
async def tts_msg_length_slash(interaction: discord.Interaction, length: discord.app_commands.Range[int, 10, 250]):
    async def _run():
        if not _tts_staff_only(interaction.user):
            return False, "Only staff can change this setting."
        tts_get_settings(interaction.guild_id)["msg_length"] = int(length)
        return True, f"Messages are now cut off after **{int(length)}** characters."
    await _tts_slash_safe(interaction, _run())


@set_group.command(name="repeated_chars", description="Staff: max repeated characters (0 = off)")
@discord.app_commands.describe(count="Allow this many of the same character in a row")
async def tts_repeated_chars_slash(interaction: discord.Interaction, count: discord.app_commands.Range[int, 0, 20]):
    async def _run():
        if not _tts_staff_only(interaction.user):
            return False, "Only staff can change this setting."
        tts_get_settings(interaction.guild_id)["max_repeated"] = int(count)
        return True, "Repeated-character limit is **off**." if count == 0 else f"Repeated characters are limited to **{int(count)}** in a row."
    await _tts_slash_safe(interaction, _run())


@bot.tree.command(name="channel", description="Shows the current setup channel")
@discord.app_commands.guild_only()
async def tts_channel_slash(interaction: discord.Interaction):
    async def _run():
        st = tts_get_settings(interaction.guild_id)
        cid = st.get("text_channel_id")
        voice = interaction.guild.voice_client
        parts = []
        if voice and voice.is_connected() and voice.channel:
            parts.append(f"I read the chat of {voice.channel.mention}.")
        if cid:
            parts.append(f"I also read <#{cid}>.")
        if not parts:
            parts.append("No channel is set up. Use `/join`, or `/set channel` (staff).")
        return True, " ".join(parts)
    await _tts_slash_safe(interaction, _run())


@bot.tree.command(name="settings", description="Show all TTS settings (same as /debug info)")
@discord.app_commands.guild_only()
async def tts_settings_slash(interaction: discord.Interaction):
    try:
        if not interaction.response.is_done():
            await interaction.response.defer()
    except Exception:
        pass
    try:
        embed = _tts_status_embed(interaction.guild)
        if interaction.response.is_done():
            await interaction.followup.send(embed=embed)
        else:
            await interaction.response.send_message(embed=embed)
    except Exception as e:
        logger.exception("TTS settings failed")
        err = _tts_embed(False, f"Settings failed: `{type(e).__name__}: {e}`")
        try:
            if interaction.response.is_done():
                await interaction.followup.send(embed=err, ephemeral=True)
            else:
                await interaction.response.send_message(embed=err, ephemeral=True)
        except Exception:
            pass


@bot.tree.command(name="help", description="Show Steal A Galacticrot TTS commands")
@discord.app_commands.guild_only()
async def tts_help_slash(interaction: discord.Interaction):
    try:
        if not interaction.response.is_done():
            await interaction.response.defer()
    except Exception:
        pass
    try:
        embed = discord.Embed(
            title="🌌 Steal A Galacticrot · TTS Help",
            description=(
                "**Main**\n"
                "`/join` — Join your voice channel and read its chat\n"
                "`/leave` — Leave and stop\n"
                "`/skip` — Skip the current message\n"
                "`/clear` — Clear the message queue\n"
                "`/say <text>` — Queue a custom line\n"
                "`/channel` — Shows the current setup channel\n"
                "`/settings` — Shows the current settings\n"
                "`/voices` — List the available voices/accents\n\n"
                "**Personal**\n"
                "`/set voice` — Pick YOUR accent (only changes your messages)\n"
                "`/set nick` — How your name is spoken (your Discord name is never changed)\n"
                "`/set speed` — How fast YOUR voice talks (0.5-2.0)\n"
                "`/queue` — See what's being read and what's waiting\n"
                "`/replay` — Read the last message again\n"
                "`/set pronunciations` — See how special words are said\n\n"
                "**Staff settings**\n"
                "`/set server_voice` · `/set autojoin` · `/set xsaid` · `/set botignore`\n"
                "`/set skip_emoji` · `/set audience_ignore` · `/set required_role`\n"
                "`/set required_prefix` · `/set msg_length` · `/set repeated_chars` · `/set channel`\n"
                "`/set require_voice` · `/set target_lang` · `/set pronounce`\n"
                "`/tts ban` · `/tts unban` · `/tts banned`\n\n"
                "**Debug**\n"
                "`/debug info` — Debug panel (shard, voice link, server + your data)\n"
                "`/debug test` — Play a test clip and show what's wrong if silent"
            ),
            color=GALAXY_ACCENT,
            timestamp=discord.utils.utcnow(),
        )
        embed.set_footer(text="GALAXY  ·  Steal A Galacticrot TTS")
        if interaction.response.is_done():
            await interaction.followup.send(embed=embed)
        else:
            await interaction.response.send_message(embed=embed)
    except Exception as e:
        logger.exception("TTS help failed")
        try:
            msg = _tts_embed(False, f"Failed: `{type(e).__name__}: {e}`")
            if interaction.response.is_done():
                await interaction.followup.send(embed=msg, ephemeral=True)
            else:
                await interaction.response.send_message(embed=msg, ephemeral=True)
        except Exception:
            pass



# ============================ extra TTS commands ============================
@set_group.command(name="speed", description="Change how fast a voice talks (0.5 slow - 2.0 fast) - staff can pick another person")
@discord.app_commands.describe(rate="0.5 to 2.0. Use 1.0 to go back to normal",
                               user="Staff only: set it for this person instead of yourself")
async def tts_speed_slash(interaction: discord.Interaction, rate: discord.app_commands.Range[float, 0.5, 2.0],
                          user: discord.Member = None):
    async def _run():
        target, err = _tts_pick_target(interaction, user)
        if err:
            return False, err
        who = f"{target.mention}'s" if target.id != interaction.user.id else "Your"
        r = round(float(rate), 2)
        if abs(r - 1.0) < 0.001:
            _tts_speed_set(interaction.guild_id, target.id, None)
            return True, f"⏩ {who} voice speed is back to normal (1.0x)."
        _tts_speed_set(interaction.guild_id, target.id, r)
        return True, f"⏩ {who} voice speed is now **{r}x**."
    await _tts_slash_safe(interaction, _run())


@set_group.command(name="require_voice", description="Staff: only read messages from people who are in the voice channel")
@discord.app_commands.describe(enabled="on = must be in the voice channel, off = anyone in the text chat")
@discord.app_commands.choices(enabled=[
    discord.app_commands.Choice(name="on", value="on"),
    discord.app_commands.Choice(name="off", value="off"),
])
async def tts_require_voice_named_slash(interaction: discord.Interaction, enabled: discord.app_commands.Choice[str]):
    async def _run():
        if not _tts_staff_only(interaction.user):
            return False, "Only staff can change this setting."
        on = enabled.value == "on"
        tts_get_settings(interaction.guild_id)["require_voice"] = on
        return True, ("Now I only read people who are **in the voice channel**." if on
                      else "Now I read **anyone** typing in the chat.")
    await _tts_slash_safe(interaction, _run())


@set_group.command(name="target_lang", description="Staff: translate every message into a language before reading (off = no translation)")
@discord.app_commands.describe(language="Language code like es, fr, ja, de - or 'off'")
async def tts_target_lang_slash(interaction: discord.Interaction, language: str):
    async def _run():
        import importlib.util
        if not _tts_staff_only(interaction.user):
            return False, "Only staff can change this setting."
        st = tts_get_settings(interaction.guild_id)
        raw = (language or "").strip()
        if raw.lower() in ("", "off", "none", "reset", "disable", "disabled"):
            st["target_lang"] = None
            return True, "🌐 Translation is **off**. Messages are read as written."
        langs = _tts_target_langs()
        match = next((c for c in langs if c.lower() == raw.lower().replace("_", "-")), None)
        if match is None:
            sample = ", ".join(sorted(langs)[:20])
            return False, f"I can't speak `{raw}`. Try one of: {sample}"
        if importlib.util.find_spec("deep_translator") is None:
            return False, ("Translation needs the `deep-translator` package. Add `deep-translator` to the host "
                           "packages, restart the bot, then run this again.")
        st["target_lang"] = match
        return True, f"🌐 Every message will now be translated to **{langs[match]}** (`{match}`) before it's read."
    await _tts_slash_safe(interaction, _run())


@tts_target_lang_slash.autocomplete("language")
async def tts_target_lang_autocomplete(interaction: discord.Interaction, current: str):
    current = (current or "").lower()
    out = [discord.app_commands.Choice(name="Off (no translation)", value="off")]
    for code, label in sorted(_tts_target_langs().items(), key=lambda kv: kv[1]):
        if not current or current in code.lower() or current in label.lower():
            out.append(discord.app_commands.Choice(name=f"{label} ({code})", value=code))
        if len(out) >= 25:
            break
    return out


@set_group.command(name="pronounce", description="Staff: teach me how to say a word (leave 'say_as' empty to remove it)")
@discord.app_commands.describe(word="The word as people type it", say_as="How it should be spoken (empty = remove)")
async def tts_pronounce_slash(interaction: discord.Interaction, word: str, say_as: str = None):
    async def _run():
        if not _tts_staff_only(interaction.user):
            return False, "Only staff can change pronunciations."
        w = (word or "").strip().lower()
        if not re.fullmatch(r"[\w'\-\.]{1,30}", w):
            return False, "Give me a single word (letters/numbers, up to 30 characters)."
        table = _tts_pronounce.get(interaction.guild_id, {})
        spoken = re.sub(r"\s+", " ", (say_as or "")).strip()
        if not spoken:
            if w not in table:
                return False, f"`{w}` doesn't have a custom pronunciation."
            _tts_pronounce_set(interaction.guild_id, w, None)
            return True, f"🗑️ Removed the pronunciation for `{w}`."
        if len(spoken) > 60:
            return False, "Keep the pronunciation under 60 characters."
        if w not in table and len(table) >= 50:
            return False, "This server already has 50 pronunciations. Remove one first."
        _tts_pronounce_set(interaction.guild_id, w, spoken)
        return True, f"🔤 I'll say **{w}** as **{spoken}**."
    await _tts_slash_safe(interaction, _run())


@set_group.command(name="pronunciations", description="Show the custom pronunciations for this server")
async def tts_pronunciations_slash(interaction: discord.Interaction):
    async def _run():
        table = _tts_pronounce.get(interaction.guild_id, {})
        if not table:
            return True, "No custom pronunciations yet. Staff can add one with `/set pronounce`."
        rows = [f"`{w}` → {discord.utils.escape_markdown(a)}" for w, a in sorted(table.items())]
        return True, "🔤 **Custom pronunciations**\n" + "\n".join(rows)[:3800]
    await _tts_slash_safe(interaction, _run())


@bot.tree.command(name="queue", description="Show what's being read now and what's waiting")
@discord.app_commands.guild_only()
async def tts_queue_slash(interaction: discord.Interaction):
    async def _run():
        guild = interaction.guild
        session = _tts_sessions.get(guild.id)
        if not session:
            return False, "I'm not reading chat right now. Use `/join` first."

        def tidy(t):
            return discord.utils.escape_markdown(discord.utils.escape_mentions(str(t)))[:80]

        lines = []
        now = _tts_now.get(guild.id)
        if now:
            lines.append(f"🔊 **Now:** {tidy(now)}")
        items = list(session["queue"]._queue)
        for i, it in enumerate(items[:10], 1):
            lines.append(f"`{i}.` {tidy(it.get('text') if isinstance(it, dict) else it)}")
        if len(items) > 10:
            lines.append(f"…and **{len(items) - 10}** more")
        if not lines:
            return True, "Nothing is being read and the queue is empty."
        lines.append(f"\n{len(items)}/{TTS_QUEUE_LIMIT} waiting")
        return True, "\n".join(lines)
    await _tts_slash_safe(interaction, _run())


@bot.tree.command(name="replay", description="Read the last message again")
@discord.app_commands.guild_only()
async def tts_replay_slash(interaction: discord.Interaction):
    async def _run():
        member = interaction.user
        guild = interaction.guild
        session = _tts_sessions.get(guild.id)
        voice = guild.voice_client
        if not session or voice is None or not voice.is_connected():
            return False, "I'm not in a voice channel. Use `/join` first."
        if (guild.id, member.id) in _tts_banned:
            return False, "You're blocked from using TTS in this server."
        if not (member.voice and member.voice.channel == voice.channel) and not is_staff_member(member):
            return False, "Join the voice channel (or be staff) to replay."
        last = _tts_last_item.get(guild.id)
        if not last:
            return False, "There's nothing to replay yet."
        if session["queue"].full():
            return False, "The queue is full. Wait a bit or `/clear`."
        again = dict(last)
        again.pop("mid", None)
        again["text"] = last.get("body") or last.get("text") or ""
        if not again["text"]:
            return False, "There's nothing to replay yet."
        session["queue"].put_nowait(again)
        return True, "🔁 Replaying the last message."
    await _tts_slash_safe(interaction, _run())


tts_group = discord.app_commands.Group(
    name="tts",
    description="Managers and above: block people from TTS",
    guild_only=True,
)


@tts_group.command(name="ban", description="Managers+: stop a person's messages from being read and block them from /join and /say")
@discord.app_commands.describe(user="The person to block")
async def tts_ban_slash(interaction: discord.Interaction, user: discord.Member):
    async def _run():
        if not _tts_manager_only(interaction.user):
            return False, "Only managers and above can block people from TTS."
        if user.bot:
            return False, "Bots can't be blocked here. Use `/set botignore` instead."
        if user.id == interaction.user.id:
            return False, "You can't block yourself."
        if (effective_staff_rank(user) >= effective_staff_rank(interaction.user)
                and not interaction.user.guild_permissions.administrator
                and interaction.user.id != interaction.guild.owner_id
                and interaction.user.id not in SPECIAL_USERS):
            return False, "You can't block someone who has the same staff rank as you or higher."
        if (interaction.guild_id, user.id) in _tts_banned:
            return False, f"{user.mention} is already blocked."
        _tts_ban_set(interaction.guild_id, user.id, True)
        return True, f"🚫 {user.mention} is blocked from TTS. Their messages won't be read."
    await _tts_slash_safe(interaction, _run())


@tts_group.command(name="unban", description="Managers+: let a blocked person use TTS again")
@discord.app_commands.describe(user="The person to unblock")
async def tts_unban_slash(interaction: discord.Interaction, user: discord.User):
    async def _run():
        if not _tts_manager_only(interaction.user):
            return False, "Only managers and above can unblock people."
        if (interaction.guild_id, user.id) not in _tts_banned:
            return False, f"{user.mention} isn't blocked."
        _tts_ban_set(interaction.guild_id, user.id, False)
        return True, f"✅ {user.mention} can use TTS again."
    await _tts_slash_safe(interaction, _run())


@tts_group.command(name="userinfo", description="Staff: see one person's TTS settings")
@discord.app_commands.describe(user="Whose TTS settings to show")
async def tts_userinfo_slash(interaction: discord.Interaction, user: discord.Member):
    async def _run():
        if not _tts_staff_only(interaction.user):
            return False, "Only staff can see this."
        k = (interaction.guild_id, user.id)
        v = _tts_user_lang.get(k)
        voice = TTS_VOICES[v][3] if v in TTS_VOICES else "default"
        nick = _tts_nicks.get(k) or "(display name)"
        spd = _tts_user_speed.get(k)
        spd = f"{spd}x" if spd else "1.0x (normal)"
        blocked = "yes 🚫" if k in _tts_banned else "no"
        return True, (f"🎙️ **TTS settings for {user.mention}**\n"
                      f"Voice: **{voice}**\nSpoken name: **{nick}**\nSpeed: **{spd}**\nBlocked: **{blocked}**")
    await _tts_slash_safe(interaction, _run())


@tts_group.command(name="reset", description="Staff: reset one person's voice, spoken name and speed")
@discord.app_commands.describe(user="Whose personal TTS settings to reset")
async def tts_reset_slash(interaction: discord.Interaction, user: discord.Member):
    async def _run():
        if not _tts_staff_only(interaction.user):
            return False, "Only staff can do this."
        _tts_user_lang_set(interaction.guild_id, user.id, None)
        _tts_nick_set(interaction.guild_id, user.id, None)
        _tts_speed_set(interaction.guild_id, user.id, None)
        return True, f"♻️ Reset {user.mention}'s voice, spoken name and speed to defaults."
    await _tts_slash_safe(interaction, _run())


@tts_group.command(name="banned", description="Managers+: list the people blocked from TTS")
async def tts_banned_slash(interaction: discord.Interaction):
    async def _run():
        if not _tts_manager_only(interaction.user):
            return False, "Only managers and above can see this list."
        ids = sorted(u for g, u in _tts_banned if g == interaction.guild_id)
        if not ids:
            return True, "Nobody is blocked from TTS."
        return True, "🚫 **Blocked from TTS**\n" + "\n".join(f"<@{u}> (`{u}`)" for u in ids[:40])
    await _tts_slash_safe(interaction, _run())



bot.tree.add_command(set_group)
bot.tree.add_command(debug_group)
bot.tree.add_command(tts_group)


@bot.command(name="tts")
@commands.guild_only()
@commands.cooldown(1, 5, commands.BucketType.user)
async def tts_prefix(ctx, *, rest: str = None):
    """TTS is slash-only now; this just points people to the slash commands."""
    await ctx.send(embed=_tts_embed(
        False,
        "TTS now uses slash commands only: `/join`, `/leave`, `/set voice`, `/help`.",
    ))


MEMBER_ALLOWED_COMMANDS.add("tts")


def _tts_queue_message(message):
    """Shared path used by the on_message listener."""
    if message.guild is None:
        return
    if _music_blocks_tts(message.guild.id):
        return   # music is playing: TTS stays quiet until it stops
    if message.author.id in COMMAND_BANNED_USER_IDS:
        return
    if bot.user and message.author.id == bot.user.id:
        return
    if (message.guild.id, message.author.id) in _tts_banned:
        return

    session = _tts_sessions.get(message.guild.id)
    voice = message.guild.voice_client
    joining = message.guild.id in _tts_joining
    if not session or (not joining and (voice is None or not voice.is_connected())):
        return

    settings = tts_get_settings(message.guild.id)
    allowed = set()
    if voice is not None and voice.channel is not None:
        allowed.add(voice.channel.id)
    if session.get("channel_id"):
        allowed.add(session["channel_id"])
    if settings.get("text_channel_id"):
        allowed.add(settings["text_channel_id"])
    if message.channel.id not in allowed:
        return

    if settings.get("bot_ignore") and message.author.bot:
        return
    content_raw = message.content or ""
    if content_raw.startswith(PREFIX) or re.match(r"\s*g\.(m|top)\b", content_raw, re.I):
        return
    if not _tts_can_use(message.author, settings) and not is_staff_member(message.author):
        return
    if settings.get("require_voice"):
        av = message.author.voice
        if not (av and av.channel and session.get("channel_id") == av.channel.id):
            return

    content = message.clean_content or content_raw
    prefix = settings.get("required_prefix")
    if prefix:
        if not content.startswith(prefix):
            return
        content = content[len(prefix):].lstrip()

    text = tts_clean_text(content, settings)
    if not text or session["queue"].full():
        return
    text = _tts_apply_pronounce(message.guild.id, text)
    if settings.get("say_names") and _tts_needs_name(message.guild.id, message.author.id):
        name = tts_clean_text(tts_spoken_name(message.guild.id, message.author), settings) or "Someone"
        spoken = f"{name} said {text}"
    else:
        spoken = text
    try:
        session["queue"].put_nowait(_tts_pack(spoken, message.guild.id, message.author.id, body=text, mid=message.id))
        logger.info("TTS queued guild=%s: %s", message.guild.id, spoken[:80])
    except asyncio.QueueFull:
        pass


async def _tts_message_listener(message):
    try:
        _tts_queue_message(message)
    except Exception:
        logger.exception("TTS message listener error")


async def _tts_autojoin_check(member, before, after):
    """A human joined a voice channel: hop in on our own so their chat gets read."""
    try:
        if member.bot or after.channel is None:
            return
        if before.channel is not None and before.channel.id == after.channel.id:
            return  # mute/deafen/etc, not a join
        guild = member.guild
        if guild.id in _music_sessions:
            return   # music is playing: don't pull the bot away
        settings = tts_get_settings(guild.id)
        if not settings.get("autojoin", False):
            return
        if guild.id in _tts_manual_leave or guild.id in _tts_joining or guild.id in _tts_self_reconnect:
            return
        if not _tts_can_use(member, settings) and not is_staff_member(member):
            return
        channel = after.channel
        voice = guild.voice_client
        if voice and voice.is_connected():
            current = voice.channel
            # Already somewhere with people in it -> stay put
            if current is None or any(not m.bot for m in current.members):
                return
            if current.id == channel.id:
                return
        perms = channel.permissions_for(guild.me)
        if not (perms.view_channel and perms.connect and perms.speak):
            return
        if tts_missing_requirements():
            return
        task = _tts_rejoin_tasks.pop(guild.id, None)
        if task and not task.done():
            task.cancel()
        _tts_joining.add(guild.id)
        _tts_ensure_session(guild, channel.id)  # so chat typed while we connect is queued, not lost
        try:
            if not await _tts_connect_channel(guild, channel):
                _tts_end_session(guild.id)
                return
            _tts_sticky_save(guild.id, channel.id)
            logger.info("TTS auto-joined %s in guild %s", channel.id, guild.id)
            asyncio.create_task(_tts_announce(channel, "I joined, so I'm reading this voice channel's chat now."))
        finally:
            _tts_joining.discard(guild.id)
    except Exception:
        logger.exception("TTS autojoin failed")


async def _tts_voice_listener(member, before, after):
    """Never stay disconnected while sticky is active.

    - /leave sets manual leave and clears sticky → stay out
    - Discord kick / move-out / network drop → auto-rejoin sticky channel
    - Host restart → on_ready restores sticky channels
    Other bot commands never disconnect TTS.
    """
    guild = member.guild
    if bot.user is None:
        return
    if _tts_shutting_down:
        return   # we are leaving voice on purpose for an update; sticky stays on so we rejoin after
    if member.id != bot.user.id:
        await _tts_autojoin_check(member, before, after)
        return
    if guild.id in _tts_self_reconnect:
        return
    # Bot moved to another channel — keep session pointed there
    if after.channel is not None:
        session = _tts_sessions.get(guild.id)
        if session:
            moved = session.get("channel_id") != after.channel.id
            session["channel_id"] = after.channel.id
            _tts_sticky_save(guild.id, after.channel.id)
            if moved:
                asyncio.create_task(_tts_announce(after.channel, "I moved here, so I'm reading this voice channel's chat now."))
        return
    # after.channel is None → bot left voice
    if guild.id in _tts_manual_leave:
        _tts_end_session(guild.id)
        return
    # Still sticky — schedule rejoin instead of giving up
    channel_id = None
    session = _tts_sessions.get(guild.id)
    if session:
        channel_id = session.get("channel_id")
    if channel_id is None:
        try:
            row = db.execute(
                "SELECT channel_id FROM tts_sticky WHERE guild_id=? AND active=1",
                (guild.id,),
            ).fetchone()
            if row:
                channel_id = int(row[0])
        except Exception:
            pass
    _tts_end_session(guild.id)  # stop player; connection is already gone
    if channel_id is not None:
        logger.info("TTS disconnected externally — rejoining channel %s guild %s", channel_id, guild.id)
        _tts_schedule_rejoin(guild.id, channel_id)




bot.add_listener(_tts_message_listener, "on_message")
bot.add_listener(_tts_voice_listener, "on_voice_state_update")

async def _tts_on_ready_restore():
    """After host restart / reconnect, sit back in every sticky TTS channel."""
    try:
        tts_opus_ready()   # voice needs Opus loaded before we connect
    except Exception:
        pass
    await asyncio.sleep(1)  # rejoin loop keeps retrying if the guilds are not cached yet
    _problem = tts_davey_problem()
    if _problem:
        logger.error("TTS VOICE WILL BE SILENT: %s", _problem)
        print("[TTS] WARNING: " + _problem, flush=True)
    for guild_id, channel_id in _tts_sticky_all_active():
        if guild_id in _tts_manual_leave:
            continue
        logger.info("TTS restore: guild=%s channel=%s", guild_id, channel_id)
        _tts_schedule_rejoin(guild_id, channel_id)
    try:  # pre-load engines while we reconnect so the first message is read instantly
        await asyncio.to_thread(lambda: (__import__("gtts"), tts_ffmpeg_path()))
        try:
            import edge_tts  # noqa: F401
        except Exception:
            pass
    except Exception:
        pass


bot.add_listener(_tts_on_ready_restore, "on_ready")




# #############################################################################
# NATIVE GIVEAWAYS  —  /giveaway create | end | reroll | cancel | list
#
#  /giveaway create  duration winners prize  [channel] [host] [description] [required_role]
#                    [bypass_role] [winner_role] [extra_entries] [require_boost] [min_server_days]
#                    [min_account_days] [ping_role] [dm_winners] [image] [thumbnail] [color] [end_color]
#  Prefix quick form:  +gcreate 1h 2 Nitro Classic     (duration, winners, prize)
#                      +gend <id>  +greroll <id> [count]  +gcancel <id>  +glist
#
#  * Members join with the 🎉 button (press again to leave). Everything is saved in the database,
#    so giveaways survive restarts and finish on time even if the bot was offline.
#  * If the prize reads like Galaxy Coins ("5000 galaxy coins", "10k coins") the winners are PAID
#    AUTOMATICALLY when it ends (and on reroll, the new winners are paid).
#  * extra_entries format:  @VIP:3, @Booster:5   (the member gets that many entries in total)
#  * Who can use it: staff roles + role GIVEAWAY_EXTRA_ROLE_ID (plus the server owner / special users).
# #############################################################################
GW_BUTTON_ID = "galaxy_gw:enter"
GW_MIN_SECONDS = 10
GW_MAX_SECONDS = 90 * 86400
GW_DEFAULT_COLOR = 0x8A63FF
GW_END_COLOR = 0x4B4658

db.execute("""CREATE TABLE IF NOT EXISTS native_giveaways (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    channel_id INTEGER NOT NULL,
    message_id INTEGER,
    host_id INTEGER NOT NULL,
    creator_id INTEGER NOT NULL,
    prize TEXT NOT NULL,
    winners INTEGER NOT NULL DEFAULT 1,
    ends_at REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    config TEXT NOT NULL DEFAULT '{}',
    winner_ids TEXT NOT NULL DEFAULT '[]',
    coin_amount INTEGER,
    created_at REAL NOT NULL
)""")
db.execute("""CREATE TABLE IF NOT EXISTS native_giveaway_entries (
    giveaway_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    entries INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (giveaway_id, user_id)
)""")
db.commit()

_GW_COLS = ("id, guild_id, channel_id, message_id, host_id, creator_id, prize, winners, ends_at, "
            "status, config, winner_ids, coin_amount, created_at")


def _gw_row(raw):
    if not raw:
        return None
    keys = [c.strip() for c in _GW_COLS.split(",")]
    row = dict(zip(keys, raw))
    try:
        row["config"] = json.loads(row["config"] or "{}")
    except Exception:
        row["config"] = {}
    try:
        row["winner_ids"] = [int(x) for x in json.loads(row["winner_ids"] or "[]")]
    except Exception:
        row["winner_ids"] = []
    return row


def _gw_get(gid):
    return _gw_row(db.execute(f"SELECT {_GW_COLS} FROM native_giveaways WHERE id=?", (int(gid),)).fetchone())


def _gw_by_message(message_id):
    return _gw_row(db.execute(
        f"SELECT {_GW_COLS} FROM native_giveaways WHERE message_id=?", (int(message_id),)).fetchone())


def _gw_entry_count(gid):
    row = db.execute("SELECT COUNT(*), COALESCE(SUM(entries),0) FROM native_giveaway_entries WHERE giveaway_id=?",
                     (int(gid),)).fetchone()
    return int(row[0]), int(row[1])


GIVEAWAY_EXTRA_ROLE_ID = 1549923830972162099   # this role may also run the giveaway commands


def _gw_can_manage(member):
    """Staff roles (any rank on the staff ladder) and the giveaway role. Nobody else."""
    if member is None or getattr(member, "guild", None) is None:
        return False
    return (
        member.id in SPECIAL_USERS
        or member.id == member.guild.owner_id
        or has_staff_rank(member, 1)
        or has_any_role(member, PERM1_ROLE_IDS)
        or has_any_role(member, {GIVEAWAY_EXTRA_ROLE_ID})
    )


def require_giveaway_access():
    async def predicate(ctx):
        return ctx.guild is not None and _gw_can_manage(ctx.author)
    return commands.check(predicate)


def _gw_parse_duration(text):
    """'1h', '30m', '2d', '1d 12h', '1h30m', or a bare number (= minutes)."""
    text = (text or "").strip().lower()
    tokens = re.findall(r"\d+(?:\.\d+)?\s*[a-z]+|\d+", text)
    if not tokens or re.sub(r"[\s,]+", "", "".join(tokens)) != re.sub(r"[\s,]+", "", text):
        raise ValueError("Use a duration like `30m`, `2h`, `1d`, or `1d 12h`.")
    total = sum(parse_duration_seconds(t.replace(" ", "")) for t in tokens)
    if total < GW_MIN_SECONDS:
        raise ValueError(f"The giveaway has to last at least {GW_MIN_SECONDS} seconds.")
    if total > GW_MAX_SECONDS:
        raise ValueError("The giveaway can't last longer than 90 days.")
    return total


def _gw_parse_color(text, default):
    text = (text or "").strip().lstrip("#")
    if not text:
        return default
    if not re.fullmatch(r"[0-9a-fA-F]{6}", text):
        raise ValueError("Colors must be a hex code like `#8A63FF`.")
    return int(text, 16)


def _gw_parse_extra_entries(text):
    """'@VIP:3, @Booster:5' -> {role_id: total_entries}. Raises ValueError on junk."""
    out = {}
    if not text or not text.strip():
        return out
    for part in re.split(r"[,\n;]+", text):
        part = part.strip()
        if not part:
            continue
        m = re.search(r"<@&(\d{15,22})>\s*[:=x*]?\s*(\d{1,2})", part) or re.search(r"(\d{15,22})\s*[:=x*]\s*(\d{1,2})", part)
        if not m:
            raise ValueError("extra_entries looks like `@VIP:3, @Booster:5` (role, then total entries).")
        out[str(int(m.group(1)))] = max(1, min(50, int(m.group(2))))
    return out


def _gw_url_ok(url):
    return bool(url) and re.match(r"^https?://\S+$", url.strip()) is not None


def _gw_requirement_lines(cfg):
    lines = []
    req = cfg.get("required_roles") or []
    if req:
        lines.append("Must have " + " and ".join(f"<@&{r}>" for r in req))
    if cfg.get("require_boost"):
        lines.append("Must be a **server booster**")
    if cfg.get("min_server_days"):
        lines.append(f"In the server for **{cfg['min_server_days']}+ days**")
    if cfg.get("min_account_days"):
        lines.append(f"Discord account **{cfg['min_account_days']}+ days** old")
    bypass = cfg.get("bypass_roles") or []
    if lines and bypass:
        lines.append("Bypass: " + ", ".join(f"<@&{r}>" for r in bypass))
    extra = cfg.get("extra_entries") or {}
    if extra:
        lines.append("Bonus entries: " + ", ".join(f"<@&{r}> **{n}x**" for r, n in extra.items()))
    return lines


def _gw_embed(row, *, state="active", n_entries=None):
    """state: active | ended | cancelled"""
    cfg = row["config"]
    ends = int(row["ends_at"])
    color = discord.Color(cfg.get("color", GW_DEFAULT_COLOR) if state == "active"
                          else cfg.get("end_color", GW_END_COLOR))
    title = (row["prize"] or "Giveaway")[:250]
    if state == "ended":
        title = "🎉 " + title
    elif state == "cancelled":
        title = "🚫 " + title
    lines = []
    if cfg.get("description"):
        lines.append(cfg["description"][:900])
        lines.append("")
    if state == "active":
        lines.append(f"Click **🎉 Enter Giveaway** below to join!")
        lines.append("")
        lines.append(f"**Ends:** <t:{ends}:R> (<t:{ends}:f>)")
    elif state == "ended":
        lines.append(f"**Ended:** <t:{ends}:R>")
    else:
        lines.append("**This giveaway was cancelled.**")
    lines.append(f"**Hosted by:** <@{row['host_id']}>")
    lines.append(f"**Winners:** {row['winners']}")
    if n_entries is None:
        n_entries = _gw_entry_count(row["id"])[0]
    lines.append(f"**Entries:** {n_entries}")
    if state == "ended":
        wins = row["winner_ids"]
        lines.append("**Winner" + ("s" if len(wins) != 1 else "") + ":** " +
                     (", ".join(f"<@{u}>" for u in wins) if wins else "No valid entries"))
    reqs = _gw_requirement_lines(cfg)
    if reqs and state == "active":
        lines.append("")
        lines.append("**Requirements**")
        lines.extend(f"• {r}" for r in reqs)
    embed = discord.Embed(title=title, description="\n".join(lines)[:4000], color=color)
    embed.timestamp = datetime.fromtimestamp(row["ends_at"], tz=timezone.utc)
    embed.set_footer(text=f"GALAXY  ·  GIVEAWAY  ·  ID {row['id']}  ·  " + ("Ends" if state == "active" else "Ended"))
    if cfg.get("image"):
        embed.set_image(url=cfg["image"])
    if cfg.get("thumbnail"):
        embed.set_thumbnail(url=cfg["thumbnail"])
    return embed


class GiveawayEnterView(discord.ui.View):
    """One persistent button shared by every giveaway (looked up by the message it sits on)."""

    def __init__(self, disabled=False):
        super().__init__(timeout=None)
        self.enter_button.disabled = disabled
        if disabled:
            self.enter_button.label = "Giveaway ended"

    @discord.ui.button(label="Enter Giveaway", emoji="🎉", style=discord.ButtonStyle.primary, custom_id=GW_BUTTON_ID)
    async def enter_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        try:
            await _gw_handle_enter(interaction)
        except Exception:
            logger.exception("Giveaway enter failed")
            try:
                if interaction.response.is_done():
                    await interaction.followup.send("Something went wrong entering. Try again in a moment.", ephemeral=True)
                else:
                    await interaction.response.send_message("Something went wrong entering. Try again in a moment.", ephemeral=True)
            except Exception:
                pass


class _GwLeaveView(discord.ui.View):
    def __init__(self, gid, user_id):
        super().__init__(timeout=60)
        self.gid, self.user_id = gid, user_id

    @discord.ui.button(label="Leave giveaway", style=discord.ButtonStyle.danger)
    async def leave(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            return await interaction.response.send_message("This button isn't yours.", ephemeral=True)
        row = _gw_get(self.gid)
        if not row or row["status"] != "active":
            return await interaction.response.edit_message(content="That giveaway has already ended.", view=None)
        db.execute("DELETE FROM native_giveaway_entries WHERE giveaway_id=? AND user_id=?", (self.gid, self.user_id))
        db.commit()
        _gw_refresh_soon(self.gid)
        await interaction.response.edit_message(content="You left the giveaway.", view=None)


def _gw_check_entry(member, cfg):
    """Returns (ok, reason, entries)."""
    role_ids = {r.id for r in member.roles}
    bonus = 1
    for rid, n in (cfg.get("extra_entries") or {}).items():
        if int(rid) in role_ids:
            bonus = max(bonus, int(n))
    if role_ids & {int(r) for r in (cfg.get("bypass_roles") or [])}:
        return True, "", bonus
    missing = [int(r) for r in (cfg.get("required_roles") or []) if int(r) not in role_ids]
    if missing:
        return False, "You need " + " and ".join(f"<@&{r}>" for r in missing) + " to enter.", 0
    if cfg.get("require_boost") and not member.premium_since:
        return False, "This giveaway is for **server boosters** only.", 0
    now = datetime.now(timezone.utc)
    if cfg.get("min_server_days") and member.joined_at:
        have = (now - member.joined_at).days
        if have < int(cfg["min_server_days"]):
            return False, f"You need to be in the server for **{cfg['min_server_days']}+ days** (you're at {have}).", 0
    if cfg.get("min_account_days"):
        have = (now - member.created_at).days
        if have < int(cfg["min_account_days"]):
            return False, f"Your Discord account must be **{cfg['min_account_days']}+ days** old.", 0
    return True, "", bonus


async def _gw_handle_enter(interaction):
    if interaction.guild is None or interaction.message is None:
        return
    row = _gw_by_message(interaction.message.id)
    if row is None:
        return await interaction.response.send_message("I can't find this giveaway any more.", ephemeral=True)
    if row["status"] != "active" or row["ends_at"] <= time.time():
        return await interaction.response.send_message("This giveaway has already ended.", ephemeral=True)
    member = interaction.user if isinstance(interaction.user, discord.Member) else interaction.guild.get_member(interaction.user.id)
    if member is None or member.bot:
        return await interaction.response.send_message("You can't enter this giveaway.", ephemeral=True)
    ok, reason, entries = _gw_check_entry(member, row["config"])
    if not ok:
        return await interaction.response.send_message("❌ " + reason, ephemeral=True,
                                                        allowed_mentions=discord.AllowedMentions.none())
    already = db.execute("SELECT entries FROM native_giveaway_entries WHERE giveaway_id=? AND user_id=?",
                         (row["id"], member.id)).fetchone()
    if already:
        return await interaction.response.send_message(
            f"You're already in this giveaway ({int(already[0])} {'entry' if int(already[0]) == 1 else 'entries'}).",
            ephemeral=True, view=_GwLeaveView(row["id"], member.id))
    db.execute("INSERT OR REPLACE INTO native_giveaway_entries(giveaway_id, user_id, entries) VALUES(?,?,?)",
               (row["id"], member.id, entries))
    db.commit()
    _gw_refresh_soon(row["id"])
    extra = f" You have **{entries} entries**!" if entries > 1 else ""
    await interaction.response.send_message(f"✅ You're in! Good luck 🍀{extra}", ephemeral=True)


_gw_refresh_pending = set()


def _gw_refresh_soon(gid):
    """Update the entry count on the giveaway message (batched so a rush of clicks is one edit)."""
    if gid in _gw_refresh_pending:
        return
    _gw_refresh_pending.add(gid)
    asyncio.create_task(_gw_refresh_later(gid))


async def _gw_fetch_message(row):
    guild = bot.get_guild(row["guild_id"])
    channel = guild.get_channel(row["channel_id"]) if guild else None
    if channel is None or not row.get("message_id"):
        return None, channel
    try:
        return await channel.fetch_message(row["message_id"]), channel
    except (discord.NotFound, discord.Forbidden, discord.HTTPException):
        return None, channel


async def _gw_refresh_later(gid):
    try:
        await asyncio.sleep(8)
    finally:
        _gw_refresh_pending.discard(gid)
    try:
        row = _gw_get(gid)
        if not row or row["status"] != "active":
            return
        msg, _ch = await _gw_fetch_message(row)
        if msg:
            await msg.edit(embed=_gw_embed(row))
    except Exception:
        logger.exception("Giveaway refresh failed for %s", gid)


def _gw_weighted_sample(pool, k):
    pool = list(pool)
    picked = []
    while pool and len(picked) < k:
        total = sum(n for _u, n in pool)
        roll = random.uniform(0, total)
        acc = 0
        for i, (uid, n) in enumerate(pool):
            acc += n
            if roll <= acc:
                picked.append(uid)
                pool.pop(i)
                break
        else:
            picked.append(pool.pop()[0])
    return picked


async def gw_finish(gid, *, reroll=False, count=None):
    """End a giveaway (or reroll an ended one). Returns the list of winner ids, or None if nothing happened."""
    row = _gw_get(gid)
    if row is None:
        return None
    if reroll:
        if row["status"] != "ended":
            return None
    else:
        cur = db.execute("UPDATE native_giveaways SET status='ended' WHERE id=? AND status='active'", (int(gid),))
        db.commit()
        if cur.rowcount != 1:
            return None   # someone else already ended it
        row = _gw_get(gid)

    guild = bot.get_guild(row["guild_id"])
    cfg = row["config"]
    entries = db.execute("SELECT user_id, entries FROM native_giveaway_entries WHERE giveaway_id=?",
                         (row["id"],)).fetchall()
    previous = set(int(x) for x in cfg.get("all_winners", [])) if reroll else set()
    pool = []
    for uid, n in entries:
        if int(uid) in previous:
            continue
        member = guild.get_member(int(uid)) if guild else None
        if member is None or member.bot:
            continue   # left the server
        pool.append((int(uid), int(n)))
    want = int(count or row["winners"])
    winners = _gw_weighted_sample(pool, want)

    cfg["all_winners"] = sorted(previous | set(winners))
    db.execute("UPDATE native_giveaways SET winner_ids=?, config=? WHERE id=?",
               (json.dumps(winners), json.dumps(cfg), row["id"]))
    db.commit()
    row = _gw_get(gid)

    # ---- pay coin prizes (once per winner, guarded by the status flag above) ----
    paid_text = ""
    amount = row.get("coin_amount")
    if amount and winners and guild:
        paid = 0
        for uid in winners:
            try:
                change_coins(guild.id, uid, int(amount))
                paid += 1
            except Exception:
                logger.exception("Giveaway %s: could not pay coins to %s", gid, uid)
        if paid:
            paid_text = f"\n💰 **{int(amount):,} Galaxy Coins** were added to " + ("their balance." if paid == 1 else "each winner's balance.")

    # ---- winner role ----
    role_id = cfg.get("winner_role")
    if role_id and guild:
        role = guild.get_role(int(role_id))
        if role:
            for uid in winners:
                m = guild.get_member(uid)
                if m:
                    try:
                        await m.add_roles(role, reason=f"Won giveaway #{row['id']}")
                    except (discord.Forbidden, discord.HTTPException):
                        logger.warning("Giveaway %s: could not give winner role to %s", gid, uid)

    msg, channel = await _gw_fetch_message(row)
    n_entries = len(entries)
    if msg:
        try:
            await msg.edit(content=None, embed=_gw_embed(row, state="ended", n_entries=n_entries),
                           view=GiveawayEnterView(disabled=True))
        except (discord.Forbidden, discord.HTTPException):
            logger.warning("Giveaway %s: could not edit the ended message", gid)

    if channel:
        try:
            if winners:
                mentions = ", ".join(f"<@{u}>" for u in winners)
                head = "🔁 **Reroll!**" if reroll else "🎉"
                await channel.send(
                    f"{head} Congratulations {mentions}! You won **{row['prize']}**!{paid_text}",
                    reference=msg if msg else None,
                    allowed_mentions=discord.AllowedMentions(users=True),
                )
            else:
                await channel.send(
                    f"😔 No valid entries for **{row['prize']}**, so there is no winner.",
                    reference=msg if msg else None, allowed_mentions=discord.AllowedMentions.none())
        except (discord.Forbidden, discord.HTTPException):
            logger.warning("Giveaway %s: could not post the winner message", gid)

    if cfg.get("dm_winners", True) and msg:
        for uid in winners:
            user = guild.get_member(uid) if guild else None
            if user:
                try:
                    await user.send(embed=build_galaxy_embed(
                        f"🎉 You won **{row['prize']}** in **{guild.name}**!\n[Jump to the giveaway]({msg.jump_url})"
                        + paid_text,
                        title="GALAXY  /  YOU WON", color=SUCCESS_COLOR, footer="GALAXY  ·  GIVEAWAY"))
                except (discord.Forbidden, discord.HTTPException):
                    pass

    if guild:
        try:
            await send_mod_log(guild, f"🎁 **Giveaway {'rerolled' if reroll else 'ended'}** (#{row['id']})\n"
                                      f"Prize: {row['prize']}\nWinners: {', '.join(str(u) for u in winners) or 'none'}")
        except Exception:
            pass
    return winners


async def gw_create(guild, creator, channel, *, duration, winners, prize, host=None, description=None,
                    required_role=None, bypass_role=None, winner_role=None, extra_entries=None,
                    require_boost=False, min_server_days=0, min_account_days=0, ping_role=None,
                    dm_winners=True, image=None, thumbnail=None, color=None, end_color=None):
    """Shared by /giveaway create and +gcreate. Returns (ok, text_or_message)."""
    try:
        seconds = _gw_parse_duration(duration)
        color_v = _gw_parse_color(color, GW_DEFAULT_COLOR)
        end_color_v = _gw_parse_color(end_color, GW_END_COLOR)
        extra = _gw_parse_extra_entries(extra_entries)
    except ValueError as exc:
        return False, str(exc)
    prize = re.sub(r"\s+", " ", prize or "").strip()
    if not prize:
        return False, "Tell me what the prize is."
    if len(prize) > 200:
        return False, "Keep the prize under 200 characters."
    if not 1 <= int(winners) <= 50:
        return False, "Winners must be between 1 and 50."
    if image and not _gw_url_ok(image):
        return False, "`image` must be a direct link starting with http(s)://."
    if thumbnail and not _gw_url_ok(thumbnail):
        return False, "`thumbnail` must be a direct link starting with http(s)://."
    me = guild.me
    perms = channel.permissions_for(me)
    if not (perms.send_messages and perms.embed_links and perms.view_channel):
        return False, f"I need **View Channel, Send Messages and Embed Links** in {channel.mention}."
    if winner_role and winner_role >= me.top_role:
        return False, f"I can't hand out {winner_role.mention} (it is above my highest role). Move my role above it first."

    cfg = {
        "description": (description or "").strip()[:900] or None,
        "required_roles": [required_role.id] if required_role else [],
        "bypass_roles": [bypass_role.id] if bypass_role else [],
        "winner_role": winner_role.id if winner_role else None,
        "extra_entries": extra,
        "require_boost": bool(require_boost),
        "min_server_days": int(min_server_days or 0),
        "min_account_days": int(min_account_days or 0),
        "dm_winners": bool(dm_winners),
        "image": image.strip() if image else None,
        "thumbnail": thumbnail.strip() if thumbnail else None,
        "color": color_v,
        "end_color": end_color_v,
    }
    coin_amount = parse_galaxy_coin_amount(prize)
    ends_at = time.time() + seconds
    host_id = (host or creator).id
    cur = db.execute(
        "INSERT INTO native_giveaways(guild_id, channel_id, host_id, creator_id, prize, winners, ends_at, status, "
        "config, winner_ids, coin_amount, created_at) VALUES(?,?,?,?,?,?,?,'active',?,'[]',?,?)",
        (guild.id, channel.id, host_id, creator.id, prize, int(winners), ends_at, json.dumps(cfg),
         coin_amount, time.time()),
    )
    db.commit()
    gid = cur.lastrowid
    row = _gw_get(gid)
    # Always ping the giveaway ping role (or the role chosen in ping_role) when the giveaway is posted.
    if ping_role is not None:
        ping_text = ping_role.mention
    else:
        _default_ping = guild.get_role(GIVEAWAY_PING_ROLE_ID)
        ping_text = _default_ping.mention if _default_ping else f"<@&{GIVEAWAY_PING_ROLE_ID}>"
    try:
        msg = await channel.send(
            content=ping_text,
            embed=_gw_embed(row, n_entries=0),
            view=GiveawayEnterView(),
            allowed_mentions=discord.AllowedMentions(roles=True, users=False, everyone=False),
        )
    except (discord.Forbidden, discord.HTTPException) as exc:
        db.execute("DELETE FROM native_giveaways WHERE id=?", (gid,))
        db.commit()
        return False, f"I couldn't post the giveaway in {channel.mention}: {exc}"
    db.execute("UPDATE native_giveaways SET message_id=? WHERE id=?", (msg.id, gid))
    db.commit()
    try:
        await send_mod_log(guild, f"🎁 **Giveaway started** (#{gid})\nPrize: {prize}\nWinners: {winners}\n"
                                  f"Ends: <t:{int(ends_at)}:f>\nBy: {creator} (`{creator.id}`)\n{msg.jump_url}")
    except Exception:
        pass
    note = ""
    if coin_amount:
        note = f"\n💰 The prize reads as **{coin_amount:,} Galaxy Coins**, so winners get paid automatically."
    return True, (msg, gid, note)


def _gw_resolve(guild_id, text):
    """Accepts the giveaway ID, the message ID, or a message link."""
    text = (text or "").strip()
    nums = re.findall(r"\d+", text)
    if not nums:
        return None
    n = int(nums[-1])
    row = _gw_by_message(n) if len(str(n)) >= 15 else _gw_get(n)
    if row is None and len(str(n)) < 15:
        row = _gw_by_message(n)
    if row is None or row["guild_id"] != guild_id:
        return None
    return row


async def _gw_cancel(gid):
    cur = db.execute("UPDATE native_giveaways SET status='cancelled' WHERE id=? AND status='active'", (int(gid),))
    db.commit()
    if cur.rowcount != 1:
        return False
    row = _gw_get(gid)
    msg, _ch = await _gw_fetch_message(row)
    if msg:
        try:
            await msg.edit(content=None, embed=_gw_embed(row, state="cancelled"), view=GiveawayEnterView(disabled=True))
        except (discord.Forbidden, discord.HTTPException):
            pass
    return True


async def gw_scheduler():
    await bot.wait_until_ready()
    while True:
        try:
            due = db.execute("SELECT id FROM native_giveaways WHERE status='active' AND ends_at<=?",
                             (time.time(),)).fetchall()
            for (gid,) in due:
                try:
                    await gw_finish(gid)
                except Exception:
                    logger.exception("Giveaway %s failed to finish", gid)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Giveaway scheduler pass failed")
        await asyncio.sleep(5)


async def _gw_on_ready():
    if not getattr(bot, "_gw_view_added", False):
        bot.add_view(GiveawayEnterView())   # keeps the Enter button working after restarts
        bot._gw_view_added = True
    task = getattr(bot, "gw_task", None)
    if task is None or task.done():
        bot.gw_task = asyncio.create_task(gw_scheduler())


bot.add_listener(_gw_on_ready, "on_ready")


# ------------------------------ slash commands ------------------------------
giveaway_group = discord.app_commands.Group(name="giveaway", description="Create and manage giveaways", guild_only=True)


async def _gw_slash_guard(interaction):
    if not _gw_can_manage(interaction.user):
        await interaction.response.send_message("You don't have permission to manage giveaways.", ephemeral=True)
        return False
    return True


@giveaway_group.command(name="create", description="Start a giveaway")
@discord.app_commands.describe(
    duration="How long it lasts: 30m, 2h, 1d, 1d 12h ...",
    winners="How many winners (1-50)",
    prize="The prize. Coin prizes like '5000 galaxy coins' are paid out automatically",
    channel="Where to post it (default: this channel)",
    host="Who is hosting (default: you)",
    description="Extra text shown on the giveaway",
    required_role="Members must have this role to enter",
    bypass_role="Members with this role skip all requirements",
    winner_role="Role handed to the winners",
    extra_entries="Bonus entries, e.g. @VIP:3, @Booster:5 (total entries for that role)",
    require_boost="Only server boosters can enter",
    min_server_days="Must have been in the server this many days",
    min_account_days="Discord account must be this many days old",
    ping_role="Role to ping when it starts (default: the giveaway ping role)",
    dm_winners="DM the winners (default yes)",
    image="Image link shown at the bottom of the giveaway",
    thumbnail="Image link shown in the top corner",
    color="Embed color as hex, e.g. #8A63FF",
    end_color="Embed color once it ends, as hex",
)
async def giveaway_create_slash(
    interaction: discord.Interaction,
    duration: str,
    winners: discord.app_commands.Range[int, 1, 50],
    prize: str,
    channel: discord.TextChannel = None,
    host: discord.Member = None,
    description: str = None,
    required_role: discord.Role = None,
    bypass_role: discord.Role = None,
    winner_role: discord.Role = None,
    extra_entries: str = None,
    require_boost: bool = False,
    min_server_days: discord.app_commands.Range[int, 0, 3650] = 0,
    min_account_days: discord.app_commands.Range[int, 0, 3650] = 0,
    ping_role: discord.Role = None,
    dm_winners: bool = True,
    image: str = None,
    thumbnail: str = None,
    color: str = None,
    end_color: str = None,
):
    if not await _gw_slash_guard(interaction):
        return
    await interaction.response.defer(ephemeral=True)
    target = channel or interaction.channel
    if not isinstance(target, (discord.TextChannel, discord.Thread)):
        return await interaction.followup.send("Pick a normal text channel for the giveaway.", ephemeral=True)
    ok, result = await gw_create(
        interaction.guild, interaction.user, target, duration=duration, winners=winners, prize=prize,
        host=host, description=description, required_role=required_role, bypass_role=bypass_role,
        winner_role=winner_role, extra_entries=extra_entries, require_boost=require_boost,
        min_server_days=min_server_days, min_account_days=min_account_days, ping_role=ping_role,
        dm_winners=dm_winners, image=image, thumbnail=thumbnail, color=color, end_color=end_color,
    )
    if not ok:
        return await interaction.followup.send("❌ " + result, ephemeral=True)
    msg, gid, note = result
    await interaction.followup.send(f"✅ Giveaway **#{gid}** started in {target.mention}: {msg.jump_url}{note}",
                                    ephemeral=True)


async def _gw_autocomplete(interaction: discord.Interaction, current: str, statuses):
    marks = ",".join("?" for _ in statuses)
    rows = db.execute(
        f"SELECT id, prize, status FROM native_giveaways WHERE guild_id=? AND status IN ({marks}) "
        "ORDER BY id DESC LIMIT 25", (interaction.guild_id, *statuses)).fetchall()
    current = (current or "").lower()
    out = []
    for gid, prize, status in rows:
        label = f"#{gid} · {prize} ({status})"[:100]
        if current and current not in label.lower():
            continue
        out.append(discord.app_commands.Choice(name=label, value=str(gid)))
    return out[:25]


@giveaway_group.command(name="end", description="End a giveaway right now and pick the winners")
@discord.app_commands.describe(giveaway="The giveaway (pick from the list, or paste its ID / message link)")
async def giveaway_end_slash(interaction: discord.Interaction, giveaway: str):
    if not await _gw_slash_guard(interaction):
        return
    await interaction.response.defer(ephemeral=True)
    row = _gw_resolve(interaction.guild_id, giveaway)
    if row is None:
        return await interaction.followup.send("I can't find that giveaway.", ephemeral=True)
    if row["status"] != "active":
        return await interaction.followup.send(f"Giveaway #{row['id']} is already {row['status']}.", ephemeral=True)
    winners = await gw_finish(row["id"])
    await interaction.followup.send(f"✅ Ended giveaway **#{row['id']}**. Winners: "
                                    + (", ".join(f"<@{u}>" for u in winners) if winners else "none (no valid entries)"),
                                    ephemeral=True, allowed_mentions=discord.AllowedMentions.none())


@giveaway_end_slash.autocomplete("giveaway")
async def _giveaway_end_ac(interaction: discord.Interaction, current: str):
    return await _gw_autocomplete(interaction, current, ("active",))


@giveaway_group.command(name="reroll", description="Pick new winner(s) for a giveaway that already ended")
@discord.app_commands.describe(giveaway="The ended giveaway", count="How many new winners (default: the original number)")
async def giveaway_reroll_slash(interaction: discord.Interaction, giveaway: str,
                                count: discord.app_commands.Range[int, 1, 50] = None):
    if not await _gw_slash_guard(interaction):
        return
    await interaction.response.defer(ephemeral=True)
    row = _gw_resolve(interaction.guild_id, giveaway)
    if row is None:
        return await interaction.followup.send("I can't find that giveaway.", ephemeral=True)
    if row["status"] != "ended":
        return await interaction.followup.send("Only giveaways that have ended can be rerolled.", ephemeral=True)
    winners = await gw_finish(row["id"], reroll=True, count=count)
    if not winners:
        return await interaction.followup.send("There is nobody left to pick (everyone eligible already won).", ephemeral=True)
    await interaction.followup.send("✅ Rerolled: " + ", ".join(f"<@{u}>" for u in winners), ephemeral=True,
                                    allowed_mentions=discord.AllowedMentions.none())


@giveaway_reroll_slash.autocomplete("giveaway")
async def _giveaway_reroll_ac(interaction: discord.Interaction, current: str):
    return await _gw_autocomplete(interaction, current, ("ended",))


@giveaway_group.command(name="cancel", description="Cancel a running giveaway without picking winners")
@discord.app_commands.describe(giveaway="The running giveaway")
async def giveaway_cancel_slash(interaction: discord.Interaction, giveaway: str):
    if not await _gw_slash_guard(interaction):
        return
    await interaction.response.defer(ephemeral=True)
    row = _gw_resolve(interaction.guild_id, giveaway)
    if row is None:
        return await interaction.followup.send("I can't find that giveaway.", ephemeral=True)
    if not await _gw_cancel(row["id"]):
        return await interaction.followup.send(f"Giveaway #{row['id']} isn't running.", ephemeral=True)
    await interaction.followup.send(f"🚫 Cancelled giveaway **#{row['id']}**.", ephemeral=True)


@giveaway_cancel_slash.autocomplete("giveaway")
async def _giveaway_cancel_ac(interaction: discord.Interaction, current: str):
    return await _gw_autocomplete(interaction, current, ("active",))


@giveaway_group.command(name="list", description="Show the running giveaways")
async def giveaway_list_slash(interaction: discord.Interaction):
    rows = db.execute(
        f"SELECT {_GW_COLS} FROM native_giveaways WHERE guild_id=? AND status='active' ORDER BY ends_at LIMIT 15",
        (interaction.guild_id,)).fetchall()
    if not rows:
        return await interaction.response.send_message("No giveaways are running right now.", ephemeral=True)
    lines = []
    for raw in rows:
        r = _gw_row(raw)
        link = f"https://discord.com/channels/{r['guild_id']}/{r['channel_id']}/{r['message_id']}"
        lines.append(f"**#{r['id']}** [{r['prize'][:60]}]({link}) · {r['winners']} winner(s) · ends <t:{int(r['ends_at'])}:R> "
                     f"· {_gw_entry_count(r['id'])[0]} entries")
    await interaction.response.send_message(
        embed=build_galaxy_embed("\n".join(lines), title="GALAXY  /  RUNNING GIVEAWAYS", color=GALAXY_COLOR,
                                 footer="GALAXY  ·  GIVEAWAY"), ephemeral=True)


bot.tree.add_command(giveaway_group)


# ------------------------------ prefix versions ------------------------------
@bot.command(name="gcreate", aliases=["gstart", "gw"])
@commands.guild_only()
@require_giveaway_access()
async def gcreate_prefix(ctx, duration: str = None, winners: str = None, *, prize: str = None):
    """+gcreate <duration> <winners> <prize>   e.g.  +gcreate 1h 2 5000 galaxy coins"""
    usage = f"Use: `{PREFIX}gcreate <duration> <winners> <prize>`  e.g. `{PREFIX}gcreate 1h 2 5000 galaxy coins`\nFor every option use **/giveaway create**."
    if not duration or not winners or not prize:
        return await ctx.send(usage)
    m = re.fullmatch(r"(\d{1,2})w?", winners.strip().lower())
    if not m:
        return await ctx.send(usage)
    ok, result = await gw_create(ctx.guild, ctx.author, ctx.channel, duration=duration, winners=int(m.group(1)), prize=prize)
    if not ok:
        return await ctx.send("❌ " + result)
    msg, gid, note = result
    try:
        await ctx.message.add_reaction("✅")
    except (discord.Forbidden, discord.NotFound, discord.HTTPException):
        pass
    if note:
        await ctx.send(f"Giveaway **#{gid}** started.{note}", delete_after=15)


@bot.command(name="gend")
@commands.guild_only()
@require_giveaway_access()
async def gend_prefix(ctx, *, giveaway: str = None):
    row = _gw_resolve(ctx.guild.id, giveaway or "")
    if row is None:
        return await ctx.send(f"Use: `{PREFIX}gend <giveaway id or message link>`")
    if row["status"] != "active":
        return await ctx.send(f"Giveaway #{row['id']} is already {row['status']}.")
    await gw_finish(row["id"])


@bot.command(name="greroll")
@commands.guild_only()
@require_giveaway_access()
async def greroll_prefix(ctx, giveaway: str = None, count: int = None):
    row = _gw_resolve(ctx.guild.id, giveaway or "")
    if row is None:
        return await ctx.send(f"Use: `{PREFIX}greroll <giveaway id or message link> [winners]`")
    if row["status"] != "ended":
        return await ctx.send("Only giveaways that have ended can be rerolled.")
    winners = await gw_finish(row["id"], reroll=True, count=max(1, min(50, count)) if count else None)
    if not winners:
        await ctx.send("There is nobody left to pick (everyone eligible already won).")


@bot.command(name="gcancel")
@commands.guild_only()
@require_giveaway_access()
async def gcancel_prefix(ctx, *, giveaway: str = None):
    row = _gw_resolve(ctx.guild.id, giveaway or "")
    if row is None:
        return await ctx.send(f"Use: `{PREFIX}gcancel <giveaway id or message link>`")
    if await _gw_cancel(row["id"]):
        await ctx.send(f"🚫 Cancelled giveaway **#{row['id']}**.")
    else:
        await ctx.send(f"Giveaway #{row['id']} isn't running.")


@bot.command(name="glist")
@commands.guild_only()
@require_giveaway_access()
async def glist_prefix(ctx):
    rows = db.execute(
        f"SELECT {_GW_COLS} FROM native_giveaways WHERE guild_id=? AND status='active' ORDER BY ends_at LIMIT 15",
        (ctx.guild.id,)).fetchall()
    if not rows:
        return await ctx.send("No giveaways are running right now.")
    lines = []
    for raw in rows:
        r = _gw_row(raw)
        link = f"https://discord.com/channels/{r['guild_id']}/{r['channel_id']}/{r['message_id']}"
        lines.append(f"**#{r['id']}** [{r['prize'][:60]}]({link}) · ends <t:{int(r['ends_at'])}:R> · {_gw_entry_count(r['id'])[0]} entries")
    await ctx.send("\n".join(lines))


# #############################################################################
# MUSIC PLAYER  —  /music play | skip | stop | pause | resume | queue | nowplaying
#                               loop | volume | shuffle | remove | clear
#
#  • Only members with MUSIC_ROLE_ID, or any staff role / admin / owner, can use it.
#  • Plays YouTube, SoundCloud, Bandcamp, Twitch, Mixcloud, direct mp3 / radio streams and
#    any other site yt-dlp supports (links, playlists and albums), or a plain text search.
#  • Spotify track / album / playlist links are read and each song is found on YouTube
#    (Spotify itself can't be streamed by bots).
#  • On demand, not 24/7: it joins when someone uses /music play, and leaves by itself when the
#    queue ends, when everyone has left the channel, or on /music stop.
#  • Works with the TTS reader: TTS stays quiet while a song is loaded/playing and starts reading
#    chat again when the music stops. Chat typed during the music is not read (no backlog).
#    If TTS is already in a channel, music plays in that same channel (and stays when music ends).
#  • Needs on the host:  yt-dlp[default]  PyNaCl  davey==0.1.7  imageio-ffmpeg  (+ libopus)
#    YouTube also needs a JavaScript runtime (Deno, or Node 22+) installed on the host.
#  • Optional env vars: MUSIC_IDLE_SECONDS, MUSIC_EMPTY_SECONDS, MUSIC_COOKIES_FILE (cookies.txt for YouTube blocks / age limits),
#    MUSIC_JS_RUNTIME (e.g. node), MUSIC_MAX_QUEUE, MUSIC_MAX_PLAYLIST.
# #############################################################################
import shlex

MUSIC_ROLE_ID = 1549923640487706695          # besides staff, this role may use /music
MUSIC_MAX_QUEUE = int(os.getenv("MUSIC_MAX_QUEUE", "500"))
MUSIC_MAX_PLAYLIST = int(os.getenv("MUSIC_MAX_PLAYLIST", "200"))
MUSIC_DEFAULT_VOLUME = 0.5
MUSIC_FFMPEG_BEFORE = "-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5 -nostdin"
MUSIC_AUDIO_FILTER = (os.getenv("MUSIC_AUDIO_FILTER") or "loudnorm=I=-16:TP=-1.5:LRA=11").strip()
if MUSIC_AUDIO_FILTER.lower() in ("off", "none", "0", "false"):
    MUSIC_AUDIO_FILTER = ""   # set MUSIC_AUDIO_FILTER=off on the host to turn the loudness levelling off
MUSIC_FFMPEG_OPTIONS = "-vn" + (f' -af "{MUSIC_AUDIO_FILTER}"' if MUSIC_AUDIO_FILTER else "")
MUSIC_FOOTER = "GALAXY  ·  MUSIC"
MUSIC_IDLE_SECONDS = int(os.getenv("MUSIC_IDLE_SECONDS", "120"))     # leave this long after the queue ends
MUSIC_EMPTY_SECONDS = int(os.getenv("MUSIC_EMPTY_SECONDS", "180"))   # leave this long after everyone left

class MusicSession:
    """Everything the player remembers for one server."""

    def __init__(self, guild_id, channel_id, text_channel_id=None):
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.text_channel_id = text_channel_id
        self.queue = []              # upcoming tracks
        self.current = None          # track being played
        self.loop = "off"            # off | track | queue
        self.volume = MUSIC_DEFAULT_VOLUME
        self.wake = asyncio.Event()  # set when something is added to the queue
        self.skip_requested = False
        self.stopping = False
        self.task = None
        self.source = None           # live audio source (for volume changes)
        self.started_at = None       # monotonic time the current track started
        self.paused_at = None
        self.paused_total = 0.0
        self.fail_streak = 0
        self.connect_failures = 0
        self.connected_once = False
        self.idle_since = None
        self.empty_since = None
        self.leave_reason = None
        self.last_notice = -1e9


_music_sessions = {}   # guild_id -> MusicSession


# ----------------------------------------------------------------------------- permissions
def music_can_use(member):
    """Music role, or any staff role / admin / server owner / special user."""
    if member is None or not hasattr(member, "roles"):
        return False
    if any(r.id == MUSIC_ROLE_ID for r in member.roles):
        return True
    return is_staff_member(member)


async def _music_guard(interaction):
    """Return True if this person may use the music player, else tell them why (privately)."""
    if interaction.guild is None:
        await interaction.response.send_message("The music player only works inside a server.", ephemeral=True)
        return False
    if not music_can_use(interaction.user):
        await interaction.response.send_message(
            f"🎵 You need <@&{MUSIC_ROLE_ID}> or a staff role to use the music player.", ephemeral=True)
        return False
    return True


def _music_embed(text, title="GALAXY  /  MUSIC"):
    return build_galaxy_embed(text, title=title, color=GALAXY_ACCENT, footer=MUSIC_FOOTER)


# ----------------------------------------------------------------------------- small helpers
def _music_fmt_duration(seconds):
    if not seconds:
        return "live / ?"
    seconds = int(seconds)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _music_trim(text, n=70):
    text = str(text or "").replace("\n", " ").strip()
    return text if len(text) <= n else text[: n - 1] + "…"


def _music_elapsed(session):
    if session.started_at is None:
        return 0
    now = time.monotonic()
    paused = session.paused_total + ((now - session.paused_at) if session.paused_at else 0.0)
    return max(0, int(now - session.started_at - paused))


def _music_blocks_tts(guild_id):
    """True while a song is loaded / playing / paused: TTS must not talk over it."""
    s = _music_sessions.get(guild_id)
    return bool(s and s.current is not None)


def _music_tts_conflict(guild):
    """TTS wants the bot in a channel (sticky) but has no live session: rare, ask them to /leave."""
    if guild.id in _tts_sessions:
        return False
    try:
        row = db.execute("SELECT 1 FROM tts_sticky WHERE guild_id=? AND active=1", (guild.id,)).fetchone()
        return row is not None
    except Exception:
        return False


def _music_opus_kwargs(voice):
    """Opus encoder settings for music: full bandwidth, music mode, and as many kbps as the channel allows."""
    try:
        kbps = int((getattr(voice.channel, "bitrate", 0) or 96000) // 1000)
    except Exception:
        kbps = 96
    kbps = max(64, min(kbps, 510))
    return dict(application="audio", bitrate=kbps, fec=True, expected_packet_loss=0.05,
                bandwidth="full", signal_type="music")


def _music_missing_requirements():
    import importlib.util
    missing = []
    if importlib.util.find_spec("yt_dlp") is None:
        missing.append("yt-dlp (add `yt-dlp[default]` to the host Packages)")
    if importlib.util.find_spec("nacl") is None:
        missing.append("PyNaCl")
    dv = tts_davey_problem()
    if dv:
        missing.append(dv)
    try:
        if not tts_opus_ready():
            missing.append("libopus (system Opus library)")
    except Exception:
        missing.append("libopus (system Opus library)")
    if tts_ffmpeg_path() is None:
        missing.append("ffmpeg (add `imageio-ffmpeg` to the host Packages)")
    return missing


# ----------------------------------------------------------------------------- Spotify (links -> song names)
_SPOTIFY_URL_RE = re.compile(
    r"open\.spotify\.com/(?:intl-[a-z]{2,3}(?:-[a-z]{2,4})?/)?(?:embed/)?(?:user/[^/\s]+/)?"
    r"(track|album|playlist)/([A-Za-z0-9]{22})", re.I)
_SPOTIFY_URI_RE = re.compile(r"spotify:(?:user:[^:\s]+:)?(track|album|playlist):([A-Za-z0-9]{22})", re.I)
_SPOTIFY_SHORT_RE = re.compile(r"https?://(?:spotify\.link|spotify\.app\.link)/\S+", re.I)


def _music_parse_spotify(text):
    """('track'|'album'|'playlist', id) for a Spotify link / URI, else None."""
    m = _SPOTIFY_URL_RE.search(text) or _SPOTIFY_URI_RE.search(text)
    if not m:
        return None
    return m.group(1).lower(), m.group(2)


def _music_parse_spotify_html(html):
    """Read the song list out of Spotify's public embed page. -> (name, [(title, artist), ...])"""
    m = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', html, re.S)
    if not m:
        raise RuntimeError("I couldn't read that Spotify link. Is the playlist public?")
    data = json.loads(m.group(1))
    entity = (((data.get("props") or {}).get("pageProps") or {}).get("state") or {}).get("data", {}).get("entity") or {}
    if not entity:
        raise RuntimeError("Spotify didn't give me any songs for that link. Is it public?")

    def clean(s):
        return re.sub(r"\s+", " ", str(s or "").replace("\xa0", " ")).strip()

    items = []
    for t in entity.get("trackList") or []:
        title, artist = clean(t.get("title")), clean(t.get("subtitle"))
        if title:
            items.append((title, artist))
    if not items:   # a single track
        title = clean(entity.get("title") or entity.get("name"))
        artists = entity.get("artists") or []
        artist = clean(entity.get("subtitle")) or ", ".join(clean(a.get("name")) for a in artists if isinstance(a, dict))
        if title:
            items.append((title, artist))
    name = clean(entity.get("name") or entity.get("title")) or "Spotify"
    return name, items


async def _music_spotify_items(kind, sid):
    import aiohttp
    headers = {
        "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                       "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"),
        "Accept-Language": "en-US,en;q=0.9",
    }
    async with aiohttp.ClientSession(headers=headers, timeout=aiohttp.ClientTimeout(total=20)) as http:
        async with http.get(f"https://open.spotify.com/embed/{kind}/{sid}") as resp:
            if resp.status != 200:
                raise RuntimeError(f"Spotify answered HTTP {resp.status} for that link.")
            html = await resp.text()
    return _music_parse_spotify_html(html)


async def _music_follow_short_link(url):
    import aiohttp
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as http:
            async with http.get(url, allow_redirects=True) as resp:
                return str(resp.url)
    except Exception:
        return url


# ----------------------------------------------------------------------------- yt-dlp (everything else)
def _music_ydl_opts():
    opts = {
        "format": "bestaudio[acodec^=opus]/bestaudio/best",
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "ignoreerrors": False,
        "socket_timeout": 20,
        "retries": 3,
        "cachedir": False,
        "source_address": "0.0.0.0",   # IPv4: YouTube often rejects hosts' IPv6 ranges
    }
    cookies = (os.getenv("MUSIC_COOKIES_FILE") or "").strip()
    if cookies and os.path.exists(cookies):
        opts["cookiefile"] = cookies
    runtime = (os.getenv("MUSIC_JS_RUNTIME") or "").strip()
    if runtime:   # only needed when Deno isn't on PATH (e.g. "node")
        opts["js_runtimes"] = {runtime: {}}
        opts["remote_components"] = ["ejs:github"]
    return opts


def _music_extract_blocking(query, flat):
    import yt_dlp
    opts = _music_ydl_opts()
    if flat:
        radio_mix = "list=RD" in query or "start_radio" in query
        opts.update({"extract_flat": "in_playlist", "noplaylist": bool(radio_mix),
                     "playlistend": MUSIC_MAX_PLAYLIST})
    with yt_dlp.YoutubeDL(opts) as ydl:
        return ydl.extract_info(query, download=False)


def _music_tracks_from_info(info, requester_id):
    """yt-dlp result (single video, playlist or search) -> list of track dicts."""
    if not info:
        return []
    entries = info.get("entries")
    if entries is None:
        entries = [info]
    tracks = []
    for e in entries:
        if not e:
            continue
        url = e.get("webpage_url") or e.get("url")
        if not url and e.get("id") and str(e.get("ie_key") or "").lower() == "youtube":
            url = f"https://www.youtube.com/watch?v={e['id']}"
        if not url or not str(url).startswith(("http://", "https://")):
            continue
        dur = e.get("duration")
        tracks.append({
            "title": str(e.get("title") or url),
            "query": url,
            "duration": int(dur) if isinstance(dur, (int, float)) and dur else None,
            "requester": requester_id,
        })
    return tracks


def _music_resolve_blocking(query):
    """Get a fresh stream URL for a track right before it plays (stream URLs expire)."""
    import yt_dlp
    try:
        with yt_dlp.YoutubeDL(_music_ydl_opts()) as ydl:
            info = ydl.extract_info(query, download=False)
    except Exception:
        if str(query).lower().startswith(("http://", "https://")):
            # not a site yt-dlp knows: maybe a plain mp3 / radio stream, let ffmpeg try it directly
            return {"stream_url": query, "title": None, "duration": None, "page_url": query, "headers": {}}
        raise
    if info and info.get("entries"):
        info = next((e for e in info["entries"] if e), None)
    if not info:
        raise RuntimeError("No results.")
    stream = info.get("url")
    if not stream:
        fmts = [f for f in (info.get("formats") or []) if f.get("url") and f.get("acodec") not in (None, "none")]
        if not fmts:
            raise RuntimeError("No playable audio found.")
        stream = fmts[-1]["url"]
    return {
        "stream_url": stream,
        "title": info.get("title"),
        "duration": info.get("duration"),
        "page_url": info.get("webpage_url") or query,
        "headers": info.get("http_headers") or {},
    }


async def _music_expand(raw, requester_id, search_source="youtube"):
    """Turn what the person typed into (label, [tracks]). Raises RuntimeError with a friendly message."""
    raw = (raw or "").strip()
    if _SPOTIFY_SHORT_RE.search(raw):
        raw = await _music_follow_short_link(_SPOTIFY_SHORT_RE.search(raw).group(0))
    sp = _music_parse_spotify(raw)
    if sp:
        kind, sid = sp
        name, items = await _music_spotify_items(kind, sid)
        if not items:
            raise RuntimeError("That Spotify link has no songs I can read.")
        items = items[:MUSIC_MAX_PLAYLIST]
        tracks = []
        for title, artist in items:
            label = f"{artist} - {title}" if artist else title
            tracks.append({"title": label, "query": f"ytsearch1:{label}", "duration": None, "requester": requester_id})
        label = f"Spotify {kind} **{_music_trim(name, 60)}**" if kind != "track" else f"**{_music_trim(tracks[0]['title'], 80)}**"
        return label, tracks

    is_url = bool(re.match(r"https?://", raw, re.I))
    if is_url:
        query = raw
    else:
        query = ("scsearch1:" if search_source == "soundcloud" else "ytsearch1:") + raw
    try:
        info = await asyncio.wait_for(asyncio.to_thread(_music_extract_blocking, query, True), timeout=90)
    except asyncio.TimeoutError:
        raise RuntimeError("That took too long to load. Try again.")
    except Exception as exc:
        if is_url:   # unknown site / direct stream: let ffmpeg try it as-is
            return f"**{_music_trim(raw, 80)}**", [{"title": raw, "query": raw, "duration": None, "requester": requester_id}]
        raise RuntimeError(f"Search failed: {_music_trim(exc, 150)}")
    tracks = _music_tracks_from_info(info, requester_id)
    if not tracks:
        raise RuntimeError("I couldn't find anything for that.")
    tracks = tracks[:MUSIC_MAX_PLAYLIST]
    if len(tracks) == 1:
        return f"**{_music_trim(tracks[0]['title'], 80)}**", tracks
    return f"playlist **{_music_trim(info.get('title') or 'playlist', 60)}**", tracks


# ----------------------------------------------------------------------------- voice + player loop
async def _music_connect(guild, channel):
    try:
        tts_opus_ready()
    except Exception:
        pass
    voice = guild.voice_client
    try:
        if voice and voice.is_connected():
            if voice.channel and voice.channel.id == channel.id:
                return True
            await voice.move_to(channel)
            return True
        if voice:   # half-dead connection
            try:
                await voice.disconnect(force=True)
            except Exception:
                pass
        await channel.connect(timeout=30, reconnect=True, self_deaf=True)
        if isinstance(channel, discord.StageChannel):
            try:
                await guild.me.edit(suppress=False)
            except Exception:
                pass
        return True
    except Exception:
        logger.exception("music connect failed guild=%s channel=%s", guild.id, channel.id)
        return False


async def _music_notice(session, text):
    """Tell the text channel something went wrong (at most once a minute, so it can't spam)."""
    if time.monotonic() - session.last_notice < 60 or not session.text_channel_id:
        return
    session.last_notice = time.monotonic()
    ch = bot.get_channel(session.text_channel_id)
    if ch is not None:
        try:
            await ch.send(embed=_music_embed(text), delete_after=60)
        except Exception:
            pass


async def _music_release_voice(guild):
    """Music is over: stop the audio. Leave the channel unless the TTS reader still needs it."""
    voice = guild.voice_client if guild is not None else None
    if voice is None:
        return
    try:
        voice.stop()
    except Exception:
        pass
    if guild.id in _tts_sessions:
        return   # TTS keeps this connection and starts talking again
    try:
        await voice.disconnect(force=True)
    except Exception:
        pass


async def _music_finish(session, guild, reason=None):
    """The player ended by itself (queue over, alone, lost connection): leave and clean up."""
    if _music_sessions.get(session.guild_id) is session:
        _music_sessions.pop(session.guild_id, None)
    session.stopping = True
    session.queue.clear()
    session.current = None
    await _music_release_voice(guild)
    if reason:
        await _music_notice(session, reason)


def _music_alone_too_long(session, guild):
    voice = guild.voice_client
    ch = voice.channel if voice else None
    if ch is None or any(not m.bot for m in ch.members):
        session.empty_since = None
        return False
    if session.empty_since is None:
        session.empty_since = time.monotonic()
        return False
    return time.monotonic() - session.empty_since >= MUSIC_EMPTY_SECONDS


async def _music_ensure_voice(session, guild):
    """Join the channel (a few tries). If we get disconnected later, the music ends."""
    voice = guild.voice_client
    if voice and voice.is_connected() and voice.channel:
        if voice.channel.id != session.channel_id:   # someone dragged the bot: follow the move
            session.channel_id = voice.channel.id
        session.connected_once = True
        session.connect_failures = 0
        return True
    if session.connected_once:
        await _music_finish(session, guild, "I lost the voice connection, so the music has stopped.")
        return False
    channel = guild.get_channel(session.channel_id)
    if channel is None:
        try:
            channel = await bot.fetch_channel(session.channel_id)
        except Exception:
            channel = None
    if channel is not None:
        perms = channel.permissions_for(guild.me)
        if not (perms.view_channel and perms.connect and perms.speak):
            await _music_finish(session, guild, f"I need **View Channel**, **Connect** and **Speak** in {channel.mention} to play music.")
            return False
        if await _music_connect(guild, channel):
            session.connected_once = True
            session.connect_failures = 0
            return True
    session.connect_failures += 1
    if session.connect_failures >= 3:
        await _music_finish(session, guild, "I couldn't join the voice channel, so the music has stopped.")
        return False
    await asyncio.sleep(3)
    return False


async def _music_player_loop(session):
    guild_id = session.guild_id
    loop = asyncio.get_running_loop()
    try:
        while not session.stopping:
            guild = bot.get_guild(guild_id)
            if guild is None:
                _music_sessions.pop(guild_id, None)
                return
            if not await _music_ensure_voice(session, guild):
                continue
            if _music_alone_too_long(session, guild):
                session.leave_reason = "Everyone left the voice channel, so I stopped the music."
                break

            if session.current is None:
                if not session.queue:
                    now = time.monotonic()
                    if session.idle_since is None:
                        session.idle_since = now
                    elif now - session.idle_since >= MUSIC_IDLE_SECONDS:
                        session.leave_reason = "The queue ended, so I left the voice channel. Use `/music play` to start again."
                        break
                    session.wake.clear()
                    try:
                        await asyncio.wait_for(session.wake.wait(), timeout=10)
                    except asyncio.TimeoutError:
                        pass
                    continue
                session.current = session.queue.pop(0)
            session.idle_since = None
            track = session.current

            try:
                resolved = await asyncio.wait_for(asyncio.to_thread(_music_resolve_blocking, track["query"]), timeout=75)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                session.fail_streak += 1
                logger.warning("music resolve failed (%s): %s", track.get("query"), exc)
                await _music_notice(session, f"⚠️ I couldn't play **{_music_trim(track.get('title'), 60)}** "
                                             f"and skipped it.\n`{_music_trim(exc, 160)}`")
                session.current = None   # bad tracks drop out, even in loop mode
                if session.fail_streak >= 3:   # everything failing (blocked IP, no JS runtime...): slow down
                    await asyncio.sleep(min(5 * session.fail_streak, 30))
                continue

            if resolved.get("title"):
                track["title"] = resolved["title"]
            if resolved.get("duration"):
                track["duration"] = int(resolved["duration"])
            track["page_url"] = resolved.get("page_url")

            voice = guild.voice_client
            if voice is None or not voice.is_connected():
                continue   # ensure_voice decides what happens next
            if voice.is_playing() or voice.is_paused():
                voice.stop()

            hdrs = {k: v for k, v in (resolved.get("headers") or {}).items()
                    if k.lower() in ("user-agent", "referer", "origin", "cookie", "authorization")}
            before = MUSIC_FFMPEG_BEFORE
            if hdrs:
                before += " -headers " + shlex.quote("".join(f"{k}: {v}\r\n" for k, v in hdrs.items()))
            try:
                raw_source = discord.FFmpegPCMAudio(
                    resolved["stream_url"], executable=tts_ffmpeg_path() or "ffmpeg",
                    before_options=before, options=MUSIC_FFMPEG_OPTIONS)
                source = discord.PCMVolumeTransformer(raw_source, volume=session.volume)
            except Exception as exc:
                logger.exception("music could not start ffmpeg")
                session.fail_streak += 1
                session.current = None
                await _music_notice(session, f"⚠️ I couldn't start ffmpeg: `{_music_trim(exc, 160)}`")
                await asyncio.sleep(5)
                continue

            done = asyncio.Event()

            def _after(err, _done=done):
                if err:
                    logger.warning("music playback error: %s", err)
                loop.call_soon_threadsafe(_done.set)

            session.skip_requested = False
            session.source = source
            session.paused_at = None
            session.paused_total = 0.0
            session.started_at = time.monotonic()
            try:
                voice.play(source, after=_after, **_music_opus_kwargs(voice))
            except TypeError:   # older discord.py without the encoder options
                voice.play(source, after=_after)
            while not done.is_set():
                try:
                    await asyncio.wait_for(done.wait(), timeout=15)
                except asyncio.TimeoutError:
                    if _music_alone_too_long(session, guild):   # nobody is listening any more
                        session.leave_reason = "Everyone left the voice channel, so I stopped the music."
                        session.stopping = True
                        try:
                            voice.stop()
                        except Exception:
                            pass

            played_for = time.monotonic() - session.started_at
            finished = session.current
            session.current = None
            session.source = None
            session.started_at = None
            if session.stopping:
                break

            vc_now = guild.voice_client
            dropped = vc_now is None or not vc_now.is_connected()
            if played_for < 3 and not session.skip_requested and not dropped:
                session.fail_streak += 1     # stream died right away
                await asyncio.sleep(2)
            else:
                session.fail_streak = 0

            if finished and not dropped:
                if session.fail_streak >= 1 and played_for < 3:
                    pass                                        # broken stream: drop it
                elif session.loop == "track" and not session.skip_requested:
                    session.queue.insert(0, finished)
                elif session.loop == "queue":
                    session.queue.append(finished)

        # we left the loop by ourselves (idle / alone): leave the channel and clean up
        if _music_sessions.get(guild_id) is session:
            await _music_finish(session, bot.get_guild(guild_id), session.leave_reason)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("music player loop crashed guild=%s", guild_id)
        if not session.stopping and _music_sessions.get(guild_id) is session:
            await asyncio.sleep(3)
            session.task = asyncio.create_task(_music_player_loop(session), name=f"music-{guild_id}")


def _music_start_session(guild_id, channel_id, text_channel_id=None):
    session = MusicSession(guild_id, channel_id, text_channel_id)
    _music_sessions[guild_id] = session
    session.task = asyncio.create_task(_music_player_loop(session), name=f"music-{guild_id}")
    return session


async def _music_end_session(guild):
    session = _music_sessions.pop(guild.id, None)
    if session is None:
        return False
    session.stopping = True
    session.queue.clear()
    session.wake.set()
    session.current = None
    if session.task and not session.task.done():
        session.task.cancel()
    await _music_release_voice(guild)
    return True


# ----------------------------------------------------------------------------- /music commands
music_group = discord.app_commands.Group(
    name="music",
    description="Music player (music role + staff only)",
    guild_only=True,
)


@music_group.command(name="play", description="Play a song, link or playlist (YouTube, SoundCloud, Spotify, any site...)")
@discord.app_commands.describe(
    query="A link (YouTube / SoundCloud / Spotify / website / playlist) or words to search for",
    source="Where to search when you type words instead of a link",
    channel="Voice channel to play in (default: your voice channel, or where I already am)",
    loop="Repeat: the song, the whole queue, or off",
    play_next="Put it at the front of the queue instead of the end",
    shuffle="Shuffle the songs of a playlist before adding them",
)
@discord.app_commands.rename(play_next="next")
@discord.app_commands.choices(
    source=[
        discord.app_commands.Choice(name="YouTube", value="youtube"),
        discord.app_commands.Choice(name="SoundCloud", value="soundcloud"),
    ],
    loop=[
        discord.app_commands.Choice(name="Song (repeat this song)", value="track"),
        discord.app_commands.Choice(name="Queue (repeat everything)", value="queue"),
        discord.app_commands.Choice(name="Off (play once)", value="off"),
    ],
)
async def music_play_slash(interaction: discord.Interaction, query: str,
                           source: Optional[discord.app_commands.Choice[str]] = None,
                           channel: Optional[discord.VoiceChannel] = None,
                           loop: Optional[discord.app_commands.Choice[str]] = None,
                           play_next: bool = False,
                           shuffle: bool = False):
    if not await _music_guard(interaction):
        return
    guild = interaction.guild
    missing = _music_missing_requirements()
    if missing:
        return await interaction.response.send_message(
            "🎵 The music player isn't set up on the host yet. Missing: " + ", ".join(missing), ephemeral=True)
    voice = guild.voice_client
    tts_here = guild.id in _tts_sessions
    if tts_here and (voice is None or not voice.is_connected()):
        return await interaction.response.send_message(
            "🎵 The TTS reader is reconnecting. Try again in a few seconds.", ephemeral=True)
    if _music_tts_conflict(guild):
        return await interaction.response.send_message(
            "🎵 TTS is set to rejoin its voice channel. Try again in a few seconds, or use `/leave` to turn TTS off first.",
            ephemeral=True)

    session = _music_sessions.get(guild.id)
    target = channel
    if tts_here and voice is not None and voice.channel is not None:
        # TTS already holds the bot in a channel: play in that same channel, for people who are in it
        mine = interaction.user.voice.channel if interaction.user.voice else None
        if mine is None or mine.id != voice.channel.id:
            return await interaction.response.send_message(
                f"I'm reading chat in {voice.channel.mention}. Join it to play music there "
                f"(TTS pauses while the music plays).", ephemeral=True)
        target = voice.channel
    elif target is None and session is None:
        target = interaction.user.voice.channel if interaction.user.voice else None
        if target is None:
            return await interaction.response.send_message(
                "Join a voice channel first, or pick one with the `channel` option.", ephemeral=True)
    if target is not None:
        perms = target.permissions_for(guild.me)
        if not (perms.view_channel and perms.connect and perms.speak):
            return await interaction.response.send_message(
                f"I need **View Channel**, **Connect** and **Speak** in {target.mention}.", ephemeral=True)

    await interaction.response.defer()
    try:
        label, tracks = await _music_expand(query, interaction.user.id, source.value if source else "youtube")
    except RuntimeError as exc:
        return await interaction.followup.send(f"❌ {exc}", ephemeral=True)
    except Exception as exc:
        logger.exception("music expand failed")
        return await interaction.followup.send(f"❌ Something went wrong: `{_music_trim(exc, 160)}`", ephemeral=True)

    if shuffle:
        random.shuffle(tracks)
    session = _music_sessions.get(guild.id)   # may have been created while we were loading
    if session is None:
        session = _music_start_session(guild.id, target.id, interaction.channel_id)
    elif target is not None and target.id != session.channel_id:
        session.channel_id = target.id            # move the player to the chosen channel
        voice = guild.voice_client
        if voice and voice.is_connected():
            try:
                await voice.move_to(target)
            except Exception:
                pass
    session.text_channel_id = interaction.channel_id
    if loop is not None:
        session.loop = loop.value

    room = MUSIC_MAX_QUEUE - len(session.queue)
    if room <= 0:
        return await interaction.followup.send(f"❌ The queue is full ({MUSIC_MAX_QUEUE} songs).", ephemeral=True)
    added = tracks[:room]
    if play_next:
        session.queue[0:0] = added
    else:
        session.queue.extend(added)
    session.wake.set()

    ahead = (0 if play_next else len(session.queue) - len(added)) + (1 if session.current else 0)
    where = "Playing now" if ahead == 0 else f"Added to the queue (position {ahead + 1})"
    extra = f"\n⚠️ Queue limit reached, added {len(added)} of {len(tracks)}." if len(added) < len(tracks) else ""
    count = f" · {len(added)} songs" if len(added) > 1 else ""
    loop_note = f"\n🔁 Loop: **{session.loop}**" if session.loop != "off" else ""
    tts_note = "\n🔇 TTS is paused until the music stops." if guild.id in _tts_sessions else ""
    await interaction.followup.send(embed=_music_embed(
        f"🎵 {where}: {label}{count}{extra}{loop_note}{tts_note}\nRequested by {interaction.user.mention}"))


@music_group.command(name="skip", description="Skip the current song")
@discord.app_commands.describe(amount="How many songs to skip (default 1)")
async def music_skip_slash(interaction: discord.Interaction, amount: discord.app_commands.Range[int, 1, 50] = 1):
    if not await _music_guard(interaction):
        return
    session = _music_sessions.get(interaction.guild_id)
    voice = interaction.guild.voice_client
    if session is None or session.current is None or voice is None:
        return await interaction.response.send_message("Nothing is playing right now.", ephemeral=True)
    title = _music_trim(session.current.get("title"), 70)
    if amount > 1:   # drop the next (amount-1) songs from the queue; in queue-loop they go to the back
        skipped = session.queue[: amount - 1]
        del session.queue[: amount - 1]
        if session.loop == "queue":
            session.queue.extend(skipped)
    session.skip_requested = True
    voice.stop()
    await interaction.response.send_message(embed=_music_embed(
        f"⏭️ Skipped **{title}**" + (f" and {amount - 1} more" if amount > 1 else "") + f"\nBy {interaction.user.mention}"))


@music_group.command(name="stop", description="Stop the music, clear the queue and leave the voice channel")
async def music_stop_slash(interaction: discord.Interaction):
    if not await _music_guard(interaction):
        return
    if not await _music_end_session(interaction.guild):
        return await interaction.response.send_message("The music player isn't running.", ephemeral=True)
    tail = "TTS is reading chat again." if interaction.guild.id in _tts_sessions else "I left the voice channel."
    await interaction.response.send_message(embed=_music_embed(
        f"⏹️ Stopped the music. {tail}\nBy {interaction.user.mention}"))


@music_group.command(name="pause", description="Pause the music")
async def music_pause_slash(interaction: discord.Interaction):
    if not await _music_guard(interaction):
        return
    session = _music_sessions.get(interaction.guild_id)
    voice = interaction.guild.voice_client
    if session is None or voice is None or not voice.is_playing():
        return await interaction.response.send_message("Nothing is playing right now.", ephemeral=True)
    voice.pause()
    session.paused_at = time.monotonic()
    await interaction.response.send_message(embed=_music_embed(f"⏸️ Paused by {interaction.user.mention}"))


@music_group.command(name="resume", description="Resume the music")
async def music_resume_slash(interaction: discord.Interaction):
    if not await _music_guard(interaction):
        return
    session = _music_sessions.get(interaction.guild_id)
    voice = interaction.guild.voice_client
    if session is None or voice is None or not voice.is_paused():
        return await interaction.response.send_message("The music isn't paused.", ephemeral=True)
    voice.resume()
    if session.paused_at:
        session.paused_total += time.monotonic() - session.paused_at
        session.paused_at = None
    await interaction.response.send_message(embed=_music_embed(f"▶️ Resumed by {interaction.user.mention}"))


@music_group.command(name="nowplaying", description="Show the song that's playing right now")
async def music_nowplaying_slash(interaction: discord.Interaction):
    if not await _music_guard(interaction):
        return
    session = _music_sessions.get(interaction.guild_id)
    if session is None or session.current is None:
        return await interaction.response.send_message("Nothing is playing right now.", ephemeral=True)
    t = session.current
    title = _music_trim(t.get("title"), 90)
    link = t.get("page_url")
    name = f"[{title}]({link})" if link and str(link).startswith("http") else title
    dur, elapsed = t.get("duration"), _music_elapsed(session)
    if dur:
        pos = min(9, int(elapsed / dur * 10))
        bar = "▬" * pos + "🔘" + "▬" * (9 - pos)
        timing = f"`{_music_fmt_duration(elapsed)}` {bar} `{_music_fmt_duration(dur)}`"
    else:
        timing = f"`{_music_fmt_duration(elapsed)}` · live / unknown length"
    requester = f"<@{t['requester']}>" if t.get("requester") else "?"
    state = "⏸️ Paused" if session.paused_at else "🎵 Playing"
    channel = interaction.guild.get_channel(session.channel_id)
    text = (f"{state}: {name}\n{timing}\n\nRequested by {requester}\n"
            f"Loop: **{session.loop}** · Volume: **{int(session.volume * 100)}%** · "
            f"Up next: **{len(session.queue)}**" + (f"\nChannel: {channel.mention}" if channel else ""))
    await interaction.response.send_message(embed=_music_embed(text, title="GALAXY  /  NOW PLAYING"))


@music_group.command(name="queue", description="Show the songs coming up")
@discord.app_commands.describe(page="Page number")
async def music_queue_slash(interaction: discord.Interaction, page: discord.app_commands.Range[int, 1, 100] = 1):
    if not await _music_guard(interaction):
        return
    session = _music_sessions.get(interaction.guild_id)
    if session is None or (session.current is None and not session.queue):
        return await interaction.response.send_message("The queue is empty. Use `/music play` to add something.", ephemeral=True)
    per = 10
    pages = max(1, (len(session.queue) + per - 1) // per)
    page = min(page, pages)
    lines = []
    if session.current:
        lines.append(f"**Now:** {_music_trim(session.current.get('title'), 70)}")
    start = (page - 1) * per
    for i, t in enumerate(session.queue[start:start + per], start=start + 1):
        lines.append(f"`{i}.` {_music_trim(t.get('title'), 70)}  ·  {_music_fmt_duration(t.get('duration'))}")
    if not session.queue:
        lines.append("_Nothing queued after this._")
    known = sum(t.get("duration") or 0 for t in session.queue)
    lines.append(f"\n{len(session.queue)} queued · {_music_fmt_duration(known)} known · loop **{session.loop}** · page {page}/{pages}")
    await interaction.response.send_message(embed=_music_embed("\n".join(lines), title="GALAXY  /  QUEUE"))


@music_group.command(name="loop", description="Repeat the current song, the whole queue, or nothing")
@discord.app_commands.describe(mode="Off (default): each song plays once, then I leave when the queue ends")
@discord.app_commands.choices(mode=[
    discord.app_commands.Choice(name="Off (play each song once)", value="off"),
    discord.app_commands.Choice(name="Song (repeat the current song)", value="track"),
    discord.app_commands.Choice(name="Queue (repeat everything)", value="queue"),
])
async def music_loop_slash(interaction: discord.Interaction, mode: discord.app_commands.Choice[str]):
    if not await _music_guard(interaction):
        return
    session = _music_sessions.get(interaction.guild_id)
    if session is None:
        return await interaction.response.send_message("The music player isn't running.", ephemeral=True)
    session.loop = mode.value
    await interaction.response.send_message(embed=_music_embed(f"🔁 Loop set to **{mode.name}** by {interaction.user.mention}"))


@music_group.command(name="volume", description="Change the volume")
@discord.app_commands.describe(percent="1 to 150 (default 50)")
async def music_volume_slash(interaction: discord.Interaction, percent: discord.app_commands.Range[int, 1, 150]):
    if not await _music_guard(interaction):
        return
    session = _music_sessions.get(interaction.guild_id)
    if session is None:
        return await interaction.response.send_message("The music player isn't running.", ephemeral=True)
    session.volume = percent / 100
    if session.source is not None:
        try:
            session.source.volume = session.volume
        except Exception:
            pass
    await interaction.response.send_message(embed=_music_embed(f"🔊 Volume set to **{percent}%** by {interaction.user.mention}"))


@music_group.command(name="shuffle", description="Shuffle the queue")
async def music_shuffle_slash(interaction: discord.Interaction):
    if not await _music_guard(interaction):
        return
    session = _music_sessions.get(interaction.guild_id)
    if session is None or len(session.queue) < 2:
        return await interaction.response.send_message("There aren't enough songs in the queue to shuffle.", ephemeral=True)
    random.shuffle(session.queue)
    await interaction.response.send_message(embed=_music_embed(f"🔀 Shuffled {len(session.queue)} songs ({interaction.user.mention})"))


@music_group.command(name="remove", description="Remove a song from the queue")
@discord.app_commands.describe(position="Its number in /music queue")
async def music_remove_slash(interaction: discord.Interaction, position: discord.app_commands.Range[int, 1, 1000]):
    if not await _music_guard(interaction):
        return
    session = _music_sessions.get(interaction.guild_id)
    if session is None or position > len(session.queue):
        return await interaction.response.send_message("There's no song at that position.", ephemeral=True)
    removed = session.queue.pop(position - 1)
    await interaction.response.send_message(embed=_music_embed(
        f"🗑️ Removed **{_music_trim(removed.get('title'), 70)}** ({interaction.user.mention})"))


@music_group.command(name="clear", description="Clear the queue (the current song keeps playing)")
async def music_clear_slash(interaction: discord.Interaction):
    if not await _music_guard(interaction):
        return
    session = _music_sessions.get(interaction.guild_id)
    if session is None or not session.queue:
        return await interaction.response.send_message("The queue is already empty.", ephemeral=True)
    count = len(session.queue)
    session.queue.clear()
    await interaction.response.send_message(embed=_music_embed(f"🧹 Cleared {count} songs ({interaction.user.mention})"))


bot.tree.add_command(music_group)


if not TOKEN:
    raise SystemExit(
        "Galaxy Bot cannot start: no bot token found. "
        "Set DISCORD_TOKEN in your host environment variables or in a .env file, then restart."
    )

# Exit right away when the host says stop/restart, so it can't hang on "Stopping".
_stop_requested = False


async def _tts_graceful_shutdown():
    """Let the sentence that is being spoken finish, then leave voice cleanly.
    Sticky stays on, so the bot rejoins by itself as soon as the update is done."""
    global _tts_shutting_down
    _tts_shutting_down = True
    try:
        clients = [g.voice_client for g in bot.guilds if g.voice_client is not None]
        waited = 0.0
        while waited < 3.0 and any(vc.is_playing() for vc in clients):
            await asyncio.sleep(0.2)
            waited += 0.2
        await asyncio.wait_for(
            asyncio.gather(*(vc.disconnect(force=True) for vc in clients), return_exceptions=True), timeout=2
        )
    except Exception:
        pass


def _exit_now(*_):
    global _stop_requested
    print("Stop requested, shutting down.", flush=True)
    if _stop_requested:
        os._exit(0)   # second stop signal: go right now
    _stop_requested = True
    import threading
    hard = threading.Timer(5.0, lambda: os._exit(0))   # never hang the host's "Stopping" state
    hard.daemon = True
    hard.start()
    loop = getattr(bot, "loop", None)
    if not isinstance(loop, asyncio.AbstractEventLoop) or not loop.is_running():
        os._exit(0)
    try:
        fut = asyncio.run_coroutine_threadsafe(_tts_graceful_shutdown(), loop)
        fut.add_done_callback(lambda _f: os._exit(0))   # saved (committed) data is already on disk
    except Exception:
        os._exit(0)


signal.signal(signal.SIGINT, _exit_now)
signal.signal(signal.SIGTERM, _exit_now)

bot.run(TOKEN)
