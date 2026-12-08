"""
Selfbot watchdog.

Watches when people send messages. Autoposters run on timers, people don't.
When someone's timing looks automated, they get a captcha by dm (or in a
private channel if dms are off). No answer before the deadline means nobody
was at the keyboard.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import random
import re
import time
from datetime import timedelta
from pathlib import Path

import discord
from discord import app_commands, ui

import boxes
import captcha
import detector
from db import DB

LINK_RE = re.compile(r"https?://\S+", re.I)
HOUR = 3600


def log(*a):
    print(time.strftime("[%H:%M:%S]"), *a, flush=True)


def load_config(path: str | os.PathLike) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


# --------------------------------------------------------------------------- message -> timing record

def to_msg(m: discord.Message, track_presence: bool = False) -> detector.Msg:
    snaps = getattr(m, "message_snapshots", None) or []
    text = (m.content or "") + "".join(" " + (getattr(s, "content", "") or "") for s in snaps)
    files = [a.filename for a in m.attachments]
    for s in snaps:
        files += [a.filename for a in (getattr(s, "attachments", None) or [])]
    norm = " ".join(text.lower().split()) + "|" + "|".join(sorted(files))
    digest = hashlib.sha1(norm.encode()).hexdigest()[:16] if norm.strip("|") else ""
    ref = m.reference
    forwarded = bool(snaps) or (ref is not None and getattr(ref, "type", None) == discord.MessageReferenceType.forward)
    sent = m.created_at.timestamp()
    offline = None
    if track_presence and isinstance(m.author, discord.Member):
        offline = m.author.status == discord.Status.offline
    return detector.Msg(ts=sent, channel=m.channel.id, digest=digest, forwarded=forwarded,
                        link=bool(LINK_RE.search(text)), offline=offline,
                        ts_nonce=is_timestamp_nonce(m.nonce, sent))


def is_timestamp_nonce(nonce, sent: float) -> bool:
    """The official client sends a snowflake-style nonce (~19 digits). A lot of
    selfbot scripts just send str(int(time.time() * 1000)) instead (13 digits)."""
    try:
        v = int(nonce)
    except (TypeError, ValueError):
        return False
    return 10**12 <= v < 10**13 and abs(v - sent * 1000) < 120_000


# --------------------------------------------------------------------------- persistent buttons

class CodeButton(ui.DynamicItem[ui.Button], template=r"sbw:code:(?P<cid>\d+)"):
    def __init__(self, cid: int):
        super().__init__(boxes.grey("enter code", f"sbw:code:{cid}"))
        self.cid = cid

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["cid"]))

    async def callback(self, interaction: discord.Interaction):
        await interaction.client.on_code_click(interaction, self.cid)


class NewPictureButton(ui.DynamicItem[ui.Button], template=r"sbw:new:(?P<cid>\d+)"):
    def __init__(self, cid: int):
        super().__init__(boxes.grey("new picture", f"sbw:new:{cid}"))
        self.cid = cid

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["cid"]))

    async def callback(self, interaction: discord.Interaction):
        await interaction.client.on_new_picture(interaction, self.cid)


MOD_LABELS = {
    "cancel": "call it off", "timeout": "timeout", "untimeout": "undo timeout",
    "kick": "kick", "ignore": "ignore them", "recheck": "check again",
}


class ModButton(ui.DynamicItem[ui.Button], template=r"sbw:mod:(?P<action>[a-z]+):(?P<cid>\d+)"):
    def __init__(self, action: str, cid: int):
        super().__init__(boxes.grey(MOD_LABELS[action], f"sbw:mod:{action}:{cid}"))
        self.action, self.cid = action, cid

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["action"], int(match["cid"]))

    async def callback(self, interaction: discord.Interaction):
        await interaction.client.on_mod_action(interaction, self.action, self.cid)


class WatchButton(ui.DynamicItem[ui.Button], template=r"sbw:watch:(?P<action>[a-z]+):(?P<uid>\d+)"):
    def __init__(self, action: str, uid: int):
        label = {"check": "check them now", "ignore": "ignore them"}[action]
        super().__init__(boxes.grey(label, f"sbw:watch:{action}:{uid}"))
        self.action, self.uid = action, uid

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["action"], int(match["uid"]))

    async def callback(self, interaction: discord.Interaction):
        await interaction.client.on_watch_action(interaction, self.action, self.uid)


# --------------------------------------------------------------------------- the bot

class Watchdog(discord.Client):
    def __init__(self, cfg: dict, db: DB):
        intents = discord.Intents.default()
        intents.message_content = True
        intents.members = True
        intents.typing = False
        intents.presences = bool(cfg.get("track_presence", False))
        super().__init__(intents=intents, allowed_mentions=boxes.NO_PINGS)
        self.cfg, self.det, self.chal, self.db = cfg, cfg["detection"], cfg["challenge"], db
        self.tree = app_commands.CommandTree(self)
        self.tree.add_command(commands(self))
        self.timers: dict[int, asyncio.Task] = {}
        self.last_scored: dict[tuple[int, int], float] = {}

    # ---- startup

    async def setup_hook(self):
        self.add_dynamic_items(CodeButton, NewPictureButton, ModButton, WatchButton)
        gid = self.cfg.get("guild_id")
        if gid:
            self.tree.copy_global_to(guild=discord.Object(gid))
            await self.tree.sync(guild=discord.Object(gid))
        else:
            await self.tree.sync()
        self.restore_pending()
        asyncio.create_task(self.housekeeping())

    def restore_pending(self):
        """Checks that were running when the bot went down get their timer back.
        Anyone whose deadline passed while we were offline gets a minute more,
        since the buttons couldn't have worked."""
        for chk in self.db.pending():
            deadline = max(chk["deadline"], time.time() + 60)
            self.db.update(chk["id"], deadline=deadline)
            self.arm(chk["id"])

    async def housekeeping(self):
        while not self.is_closed():
            self.db.prune(time.time() - self.det["keep_hours"] * HOUR)
            cutoff = time.time() - HOUR
            self.last_scored = {k: v for k, v in self.last_scored.items() if v > cutoff}
            await asyncio.sleep(HOUR)

    async def on_ready(self):
        log(f"logged in as {self.user}")

    # ---- who counts

    def is_mod(self, member) -> bool:
        if not isinstance(member, discord.Member):
            return False
        p = member.guild_permissions
        return p.administrator or p.manage_messages or any(r.id in self.cfg["mod_role_ids"] for r in member.roles)

    def exempt(self, member: discord.Member) -> bool:
        if member.bot or self.is_mod(member):
            return True
        if any(r.id in self.cfg["exempt_role_ids"] for r in member.roles):
            return True
        return self.db.is_ignored(member.guild.id, member.id)

    def watched(self, channel) -> bool:
        ids = self.cfg.get("watched_channel_ids") or []
        return not ids or channel.id in ids or getattr(channel, "parent_id", None) in ids

    # ---- intake

    async def on_message(self, m: discord.Message):
        if m.guild is None or m.webhook_id or m.author.bot:
            return
        if m.type not in (discord.MessageType.default, discord.MessageType.reply):
            return
        gid = self.cfg.get("guild_id")
        if gid and m.guild.id != gid:
            return
        if not self.watched(m.channel):
            return
        member = m.author if isinstance(m.author, discord.Member) else m.guild.get_member(m.author.id)
        if member is None or self.exempt(member):
            return
        self.db.add_message(m.guild.id, member.id, to_msg(m, self.cfg.get("track_presence", False)))
        await self.evaluate(member)

    def report(self, guild_id: int, uid: int) -> detector.Report:
        now = time.time()
        msgs = self.db.messages(guild_id, uid, now - self.det["window_hours"] * HOUR)
        return detector.score(msgs, self.det, now)

    async def evaluate(self, member: discord.Member):
        g, uid, now = member.guild.id, member.id, time.time()
        if self.db.pending(g, uid) or now < self.db.quiet_until(g, uid):
            return
        if now - self.last_scored.get((g, uid), 0) < self.det["check_cooldown_seconds"]:
            return
        self.last_scored[(g, uid)] = now
        rep = self.report(g, uid)
        if rep.score >= self.det["score_threshold"]:
            log(f"flagged {member} score={rep.score} {list(rep.hits)}")
            await self.start_check(member, rep.to_dict())
        elif rep.score >= self.det.get("watch_threshold", 10**9) and now - self.db.watched_at(g, uid) > 24 * HOUR:
            self.db.mark_watched(g, uid)
            await self.send_log(member.guild, boxes.watch_log(
                uid, rep.to_dict(), self.det["score_threshold"],
                [WatchButton("check", uid), WatchButton("ignore", uid)]))

    # ---- the check

    def captcha_view(self, cid: int, guild_name: str, deadline: float, mention: str | None = None) -> ui.LayoutView:
        return boxes.captcha_box(guild_name, deadline, self.chal["max_attempts"],
                                 [CodeButton(cid), NewPictureButton(cid)], mention)

    async def start_check(self, member: discord.Member, report: dict, by: int | None = None) -> int | None:
        g = member.guild
        if self.db.pending(g.id, member.id):
            return None
        if by:
            report = {**report, "manual_by": by}
        code, img = captcha.make(self.chal["code_length"])
        deadline = time.time() + self.chal["timeout_seconds"]
        cid = self.db.new_check(g.id, member.id, code, deadline, report)
        method = self.chal["method"]
        delivered = None

        if method in ("dm", "dm_then_channel"):
            try:
                msg = await member.send(view=self.captcha_view(cid, g.name, deadline),
                                        file=discord.File(img, "captcha.png"))
                delivered = "dm"
                self.db.update(cid, delivered="dm", msg_channel=msg.channel.id, msg_id=msg.id)
            except discord.HTTPException:
                img.seek(0)

        if delivered is None and method in ("channel", "dm_then_channel"):
            try:
                chan = await self.private_channel(member)
                self.db.update(cid, private_channel=chan.id)
                msg = await chan.send(view=self.captcha_view(cid, g.name, deadline, member.mention),
                                      file=discord.File(img, "captcha.png"),
                                      allowed_mentions=discord.AllowedMentions(users=[member]))
                delivered = "channel"
                self.db.update(cid, delivered="channel", msg_channel=chan.id, msg_id=msg.id)
            except discord.HTTPException as e:
                log(f"couldn't open a check channel for {member}: {e}")

        if delivered is None:
            self.db.close_check(cid, "undeliverable", "undeliverable")
            await self.post_check_log(cid)
            return cid
        self.arm(cid)
        await self.post_check_log(cid)
        return cid

    async def private_channel(self, member: discord.Member) -> discord.TextChannel:
        g = member.guild
        ow = {
            g.default_role: discord.PermissionOverwrite(view_channel=False),
            member: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True),
            g.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, attach_files=True,
                                              embed_links=True, read_message_history=True, manage_channels=True),
        }
        for rid in self.cfg["mod_role_ids"]:
            role = g.get_role(rid)
            if role:
                ow[role] = discord.PermissionOverwrite(view_channel=True, read_message_history=True)
        cat = g.get_channel(self.cfg["challenge_category_id"]) if self.cfg.get("challenge_category_id") else None
        return await g.create_text_channel(f"check-{member.name}"[:90], overwrites=ow, category=cat,
                                           reason=f"selfbot check for {member}")

    def arm(self, cid: int):
        old = self.timers.pop(cid, None)
        if old:
            old.cancel()
        self.timers[cid] = asyncio.create_task(self._expire(cid))

    async def _expire(self, cid: int):
        while True:
            chk = self.db.check(cid)
            if not chk or chk["status"] != "pending":
                return
            wait = chk["deadline"] - time.time()
            if wait <= 0:
                break
            await asyncio.sleep(wait)
        await self.finish(cid, passed=False, reason="timeout")

    async def finish(self, cid: int, passed: bool, reason: str,
                     interaction: discord.Interaction | None = None) -> bool:
        now = time.time()
        status = "passed" if passed else ("cancelled" if reason == "cancelled" else "failed")
        fields: dict = {}
        if passed:
            fields["solved_at"] = now
        if status in ("passed", "cancelled"):
            lo, hi = self.chal["recheck_after_pass_hours"]
            fields["quiet_until"] = now + random.uniform(lo, hi) * HOUR
        if not self.db.close_check(cid, status, reason, **fields):
            return False  # already finished by someone else
        timer = self.timers.pop(cid, None)
        if timer and timer is not asyncio.current_task():
            timer.cancel()
        chk = self.db.check(cid)
        log(f"check #{cid} for {chk['uid']}: {status} ({reason})")

        done = boxes.captcha_done(passed, reason)
        try:
            if interaction is not None:
                await interaction.response.edit_message(view=done, attachments=[])
            elif chk["msg_channel"] and chk["msg_id"]:
                await self.get_partial_messageable(chk["msg_channel"]).get_partial_message(chk["msg_id"]).edit(
                    view=done, attachments=[])
        except discord.HTTPException as e:
            log(f"couldn't update check message #{cid}: {e}")

        if status == "failed":
            guild = self.get_guild(chk["guild"])
            member = guild.get_member(chk["uid"]) if guild else None
            line, action = await self.punish(member)
            self.db.update(cid, action=action, action_line=line)
        await self.refresh_check_log(cid)
        if chk["private_channel"]:
            asyncio.create_task(self._delete_later(chk["private_channel"]))
        return True

    async def punish(self, member: discord.Member | None) -> tuple[str, str]:
        if member is None:
            return "they left the server", "left"
        mode = self.chal["on_fail"]
        why = "failed selfbot check"
        try:
            if mode == "timeout":
                mins = self.chal["timeout_minutes"]
                await member.timeout(timedelta(minutes=mins), reason=why)
                return f"timed them out for **{mins:,}** min", "timeout"
            if mode == "role":
                role = member.guild.get_role(self.chal["fail_role_id"])
                if role is None:
                    return "fail role isn't set up right, did nothing", "error"
                await member.add_roles(role, reason=why)
                return f"gave them **{role.name.lower()}**", "role"
            if mode == "kick":
                await member.kick(reason=why)
                return "kicked them", "kick"
        except discord.HTTPException:
            return "couldn't do anything to them, check my perms and role position", "error"
        return "nothing done yet, ur call", "log"

    async def _delete_later(self, channel_id: int):
        await asyncio.sleep(self.chal["delete_channel_after_seconds"])
        ch = self.get_channel(channel_id)
        if ch:
            try:
                await ch.delete(reason="selfbot check finished")
            except discord.HTTPException:
                pass

    # ---- mod log

    def mod_controls(self, chk: dict) -> list[ui.Item]:
        cid, s, act = chk["id"], chk["status"], chk.get("action")
        if s == "pending":
            return [ModButton("cancel", cid), ModButton("ignore", cid)]
        if s == "passed" or s == "cancelled":
            return [ModButton("recheck", cid), ModButton("ignore", cid)]
        out: list[ui.Item] = [ModButton("untimeout" if act == "timeout" else "timeout", cid)]
        if act != "kick":
            out.append(ModButton("kick", cid))
        out += [ModButton("recheck", cid), ModButton("ignore", cid)]
        return out

    def check_log_view(self, chk: dict) -> ui.LayoutView:
        return boxes.check_log(chk, self.det["score_threshold"], self.mod_controls(chk))

    async def send_log(self, guild: discord.Guild, view: ui.LayoutView) -> discord.Message | None:
        ch = guild.get_channel(self.cfg["mod_log_channel_id"]) if self.cfg.get("mod_log_channel_id") else None
        if ch is None:
            return None
        try:
            return await ch.send(view=view)
        except discord.HTTPException as e:
            log(f"couldn't post to mod log: {e}")
            return None

    async def post_check_log(self, cid: int):
        chk = self.db.check(cid)
        guild = self.get_guild(chk["guild"])
        if guild is None:
            return
        msg = await self.send_log(guild, self.check_log_view(chk))
        if msg:
            self.db.update(cid, log_channel=msg.channel.id, log_msg=msg.id)

    async def refresh_check_log(self, cid: int):
        chk = self.db.check(cid)
        if not chk["log_msg"]:
            return
        try:
            await self.get_partial_messageable(chk["log_channel"]).get_partial_message(chk["log_msg"]).edit(
                view=self.check_log_view(chk))
        except discord.HTTPException as e:
            log(f"couldn't update mod log for #{cid}: {e}")

    # ---- button handlers: the person being checked

    async def _live_check(self, interaction: discord.Interaction, cid: int) -> dict | None:
        chk = self.db.check(cid)
        if chk and interaction.user.id != chk["uid"]:
            await interaction.response.send_message(view=boxes.not_yours(), ephemeral=True)
            return None
        if not chk or chk["status"] != "pending":
            await interaction.response.send_message(view=boxes.too_late(), ephemeral=True)
            return None
        if time.time() > chk["deadline"] + 3:
            await interaction.response.send_message(view=boxes.too_late(), ephemeral=True)
            await self.finish(cid, passed=False, reason="timeout")
            return None
        return chk

    async def on_code_click(self, interaction: discord.Interaction, cid: int):
        if await self._live_check(interaction, cid):
            await interaction.response.send_modal(boxes.CodeModal(cid, self.on_code_submit))

    async def on_code_submit(self, interaction: discord.Interaction, cid: int, answer: str):
        chk = await self._live_check(interaction, cid)
        if not chk:
            return
        if captcha.matches(answer, chk["code"]):
            if not await self.finish(cid, passed=True, reason="solved", interaction=interaction):
                await interaction.response.send_message(view=boxes.too_late(), ephemeral=True)
            return
        attempts = chk["attempts"] + 1
        self.db.update(cid, attempts=attempts)
        left = self.chal["max_attempts"] - attempts
        if left <= 0:
            await self.finish(cid, passed=False, reason="out of tries", interaction=interaction)
        else:
            await interaction.response.send_message(view=boxes.wrong_code(left), ephemeral=True)

    async def on_new_picture(self, interaction: discord.Interaction, cid: int):
        chk = await self._live_check(interaction, cid)
        if not chk:
            return
        if chk["new_images"] >= self.chal["max_new_images"]:
            await interaction.response.send_message(view=boxes.no_more_pictures(), ephemeral=True)
            return
        code, img = captcha.make(self.chal["code_length"])
        self.db.update(cid, code=code, new_images=chk["new_images"] + 1)
        guild = self.get_guild(chk["guild"])
        mention = f"<@{chk['uid']}>" if chk["delivered"] == "channel" else None
        await interaction.response.edit_message(
            view=self.captcha_view(cid, guild.name if guild else "the server", chk["deadline"], mention),
            attachments=[discord.File(img, "captcha.png")])

    # ---- button handlers: mods

    async def on_mod_action(self, interaction: discord.Interaction, action: str, cid: int):
        if not self.is_mod(interaction.user):
            await interaction.response.send_message(view=boxes.notice("nope", "only staff can use that"), ephemeral=True)
            return
        chk = self.db.check(cid)
        if chk is None:
            await interaction.response.send_message(view=boxes.notice("who?", "can't find that check anymore"),
                                                    ephemeral=True)
            return
        await interaction.response.defer()
        mod = interaction.user
        member = interaction.guild.get_member(chk["uid"]) if interaction.guild else None
        note, problem = None, None
        try:
            if action == "cancel":
                if await self.finish(cid, passed=False, reason="cancelled"):
                    note = f"called off by <@{mod.id}>"
                else:
                    problem = ("too late", "that check already ended")
            elif action == "ignore":
                self.db.ignore(chk["guild"], chk["uid"], mod.id)
                if chk["status"] == "pending":
                    await self.finish(cid, passed=False, reason="cancelled")
                note = f"ignored from now on by <@{mod.id}>"
            elif member is None:
                problem = ("who?", "they're not in the server anymore")
            elif action == "timeout":
                mins = self.chal["timeout_minutes"]
                await member.timeout(timedelta(minutes=mins), reason=f"selfbot check, by {mod}")
                self.db.update(cid, action="timeout", action_line=f"timed them out for **{mins:,}** min")
                note = f"timed out by <@{mod.id}>"
            elif action == "untimeout":
                await member.timeout(None, reason=f"undone by {mod}")
                self.db.update(cid, action="untimeout", action_line="timeout taken off")
                note = f"timeout undone by <@{mod.id}>"
            elif action == "kick":
                await member.kick(reason=f"selfbot check, by {mod}")
                self.db.update(cid, action="kick", action_line="kicked them")
                note = f"kicked by <@{mod.id}>"
            elif action == "recheck":
                new = await self.start_check(member, self.report(chk["guild"], chk["uid"]).to_dict(), by=mod.id)
                note = f"checked again by <@{mod.id}>" + (f", see #{new}" if new else "")
                if new is None:
                    problem = ("already checking", "they've got a check open rn")
        except discord.HTTPException:
            problem = ("couldn't do that", "check my perms and role position")
        if note:
            self.db.update(cid, mod_note=note)
        await self.refresh_check_log(cid)
        if problem:
            await interaction.followup.send(view=boxes.notice(*problem), ephemeral=True)

    async def on_watch_action(self, interaction: discord.Interaction, action: str, uid: int):
        if not self.is_mod(interaction.user):
            await interaction.response.send_message(view=boxes.notice("nope", "only staff can use that"), ephemeral=True)
            return
        guild = interaction.guild
        member = guild.get_member(uid) if guild else None
        if member is None:
            await interaction.response.send_message(view=boxes.notice("who?", "they're not in the server anymore"),
                                                    ephemeral=True)
            return
        rep = self.report(guild.id, uid).to_dict()
        if action == "ignore":
            self.db.ignore(guild.id, uid, interaction.user.id)
            note = f"ignored from now on by <@{interaction.user.id}>"
        else:
            cid = await self.start_check(member, rep, by=interaction.user.id)
            note = f"checked by <@{interaction.user.id}>" + (f", see #{cid}" if cid else ", one was already open")
        await interaction.response.edit_message(view=boxes.watch_log(uid, rep, self.det["score_threshold"], [], note))


# --------------------------------------------------------------------------- slash commands

def commands(bot: Watchdog) -> app_commands.Group:
    grp = app_commands.Group(name="selfbot", description="autoposter watchdog", guild_only=True,
                             default_permissions=discord.Permissions(manage_messages=True))

    async def staff(i: discord.Interaction) -> bool:
        if bot.is_mod(i.user):
            return True
        await i.response.send_message(view=boxes.notice("nope", "only staff can use that"), ephemeral=True)
        return False

    @grp.command(name="score", description="see how automated someone's posting looks")
    async def score_cmd(i: discord.Interaction, member: discord.Member):
        if not await staff(i):
            return
        rep = bot.report(i.guild.id, member.id)
        timed = [f"<#{ch}> every ~{detector.fmt_minutes(c.period)} ({len(c.times)} posts)"
                 for ch, c in rep.channels.items()]
        await i.response.send_message(view=boxes.score_box(member.id, rep.to_dict(), bot.det["score_threshold"],
                                                           timed, bot.db.history(i.guild.id, member.id)),
                                      ephemeral=True)

    @grp.command(name="check", description="send someone a captcha right now")
    async def check_cmd(i: discord.Interaction, member: discord.Member):
        if not await staff(i):
            return
        if member.bot:
            return await i.response.send_message(view=boxes.notice("who?", "that's a bot"), ephemeral=True)
        if bot.db.pending(i.guild.id, member.id):
            return await i.response.send_message(
                view=boxes.notice("already checking", f"<@{member.id}> has a check open rn"), ephemeral=True)
        await i.response.send_message(view=boxes.notice("sent", f"checking <@{member.id}> now",
                                                        footer="result shows up in the mod log"), ephemeral=True)
        await bot.start_check(member, bot.report(i.guild.id, member.id).to_dict(), by=i.user.id)

    @grp.command(name="cancel", description="call off someone's open check")
    async def cancel_cmd(i: discord.Interaction, member: discord.Member):
        if not await staff(i):
            return
        open_ = bot.db.pending(i.guild.id, member.id)
        if not open_:
            return await i.response.send_message(view=boxes.notice("nothing to cancel", f"<@{member.id}> has no open check"),
                                                 ephemeral=True)
        await i.response.send_message(view=boxes.notice("cancelled", f"called off <@{member.id}>'s check"), ephemeral=True)
        for chk in open_:
            bot.db.update(chk["id"], mod_note=f"called off by <@{i.user.id}>")
            await bot.finish(chk["id"], passed=False, reason="cancelled")

    @grp.command(name="ignore", description="never check someone (or undo that)")
    async def ignore_cmd(i: discord.Interaction, member: discord.Member, undo: bool = False):
        if not await staff(i):
            return
        bot.db.ignore(i.guild.id, member.id, i.user.id, on=not undo)
        if undo:
            await i.response.send_message(view=boxes.notice("unignored", f"<@{member.id}> can get checked again"),
                                          ephemeral=True)
        else:
            await i.response.send_message(view=boxes.notice("ignored", f"won't check <@{member.id}> anymore"),
                                          ephemeral=True)

    @grp.command(name="recent", description="last 10 checks")
    async def recent_cmd(i: discord.Interaction):
        if not await staff(i):
            return
        await i.response.send_message(view=boxes.recent_box(bot.db.recent(i.guild.id)), ephemeral=True)

    return grp


def main():
    cfg = load_config(os.getenv("WATCHDOG_CONFIG", Path(__file__).parent / "config.json"))
    token = os.getenv("DISCORD_TOKEN")
    if not token:
        raise SystemExit("set DISCORD_TOKEN to ur bot token first")
    db_path = cfg.get("database", "watchdog.db")
    if not os.path.isabs(db_path):
        db_path = str(Path(__file__).parent / db_path)
    Watchdog(cfg, DB(db_path)).run(token)


if __name__ == "__main__":
    main()
