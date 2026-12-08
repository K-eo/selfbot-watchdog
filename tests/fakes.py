"""Just enough fake discord to drive the bot without a connection."""
from __future__ import annotations

import copy
import itertools
import json
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import discord

import bot as botmod
from db import DB

BASE = json.loads((Path(__file__).parent.parent / "config.json").read_text())
GUILD, MODLOG, CHECK_CHANNEL = 1, 500, 900
_ids = itertools.count(10_000)


def config(**challenge) -> dict:
    c = copy.deepcopy(BASE)
    c["guild_id"], c["mod_log_channel_id"] = GUILD, MODLOG
    c["challenge"].update(challenge)
    return c


def sent_message(channel_id: int) -> MagicMock:
    m = MagicMock()
    m.id = next(_ids)
    m.channel.id = channel_id
    return m


def forbidden() -> discord.Forbidden:
    return discord.Forbidden(MagicMock(status=403, reason="Forbidden"), "Cannot send messages to this user")


class World:
    def __init__(self, cfg: dict, db: DB | None = None):
        self.bot = botmod.Watchdog(cfg, db or DB(":memory:"))
        self.members: dict[int, MagicMock] = {}
        self.edits: dict[tuple[int, int], list[dict]] = {}

        g = self.guild = MagicMock()
        g.id, g.name = GUILD, "Test Server"
        g.default_role, g.me = MagicMock(name="everyone"), MagicMock(name="me")
        g.get_role = lambda rid: None
        g.get_member = lambda uid: self.members.get(uid)

        self.modlog = MagicMock()
        self.modlog.send = AsyncMock(side_effect=lambda **kw: sent_message(MODLOG))
        self.check_channel = MagicMock()
        self.check_channel.id = CHECK_CHANNEL
        self.check_channel.send = AsyncMock(side_effect=lambda **kw: sent_message(CHECK_CHANNEL))
        self.check_channel.delete = AsyncMock()
        g.create_text_channel = AsyncMock(return_value=self.check_channel)
        channels = {MODLOG: self.modlog, CHECK_CHANNEL: self.check_channel}
        g.get_channel = lambda cid: channels.get(cid)

        b = self.bot
        b.get_guild = lambda gid: g if gid == GUILD else None
        b.get_channel = lambda cid: channels.get(cid)
        b.get_partial_messageable = self._partial

    def _partial(self, channel_id: int):
        pm = MagicMock()

        def message(mid):
            msg = MagicMock()

            async def edit(**kw):
                self.edits.setdefault((channel_id, mid), []).append(kw)
            msg.edit = edit
            return msg
        pm.get_partial_message = message
        return pm

    def member(self, uid: int, mod: bool = False) -> MagicMock:
        m = MagicMock(spec=discord.Member)
        m.id, m.guild, m.bot = uid, self.guild, False
        m.name, m.mention, m.roles = f"user{uid}", f"<@{uid}>", []
        m.guild_permissions = discord.Permissions(manage_messages=mod)
        m.status = discord.Status.online
        dm_id = 70_000 + uid
        m.send = AsyncMock(side_effect=lambda **kw: sent_message(dm_id))
        m.timeout, m.kick, m.add_roles = AsyncMock(), AsyncMock(), AsyncMock()
        self.members[uid] = m
        return m

    def interaction(self, user) -> MagicMock:
        i = MagicMock()
        i.user, i.guild, i.client = user, self.guild, self.bot
        r = i.response
        r.send_message, r.send_modal, r.edit_message, r.defer = AsyncMock(), AsyncMock(), AsyncMock(), AsyncMock()
        i.followup.send = AsyncMock()
        return i

    def message(self, author, channel_id: int, ts: float, content: str = "", forwarded: bool = False,
                nonce=None) -> MagicMock:
        m = MagicMock()
        m.guild, m.author, m.webhook_id = self.guild, author, None
        m.type = discord.MessageType.default
        m.content = "" if forwarded else content
        m.attachments = []
        if forwarded:
            snap = MagicMock(content=content, attachments=[])
            m.message_snapshots = [snap]
        else:
            m.message_snapshots = []
        m.reference = None
        m.nonce = nonce if nonce is not None else str(((int(ts * 1000) - 1420070400000) << 22) + 7)
        m.created_at = datetime.fromtimestamp(ts, tz=timezone.utc)
        m.channel = MagicMock(id=channel_id, parent_id=None)
        return m


# ------------------------------------------------------------------ reading boxes back

def walk(components):
    for c in components:
        yield c
        for key in ("components", "items"):
            if isinstance(c.get(key), list):
                yield from walk(c[key])
        if isinstance(c.get("accessory"), dict):
            yield from walk([c["accessory"]])


def parts(view) -> list[dict]:
    return list(walk(view.to_components()))


def text_of(view) -> str:
    return "\n".join(c["content"] for c in parts(view) if c.get("type") == 10)


def title_of(view) -> str:
    first = next(c["content"] for c in parts(view) if c.get("type") == 10)
    return first.split("\n")[0].strip("*")


def button_ids(view) -> list[str]:
    return [c["custom_id"] for c in parts(view) if c.get("type") == 2]


def button_labels(view) -> list[str]:
    return [c["label"] for c in parts(view) if c.get("type") == 2]
