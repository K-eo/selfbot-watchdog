"""
Every message the bot sends, as Components V2 boxes.

House style: one grey container per message (no accent colour, no embeds),
a **lowercase bold title** on the first line, one or two short casual lines,
a `-# ` footer for small print, dividers only between two different things,
grey buttons with lowercase labels, zero emojis, and no pings unless the ping
is the point of the message.
"""
from __future__ import annotations

from typing import Iterable

import discord
from discord import ui

NO_PINGS = discord.AllowedMentions(everyone=False, users=False, roles=False, replied_user=False)

SIGNAL_NAMES = {
    "clockwork": "on a timer",
    "exact_timing": "same minute every time",
    "channel_desync": "separate timer per channel",
    "no_sleep": "never takes a break",
    "timestamp_nonce": "selfbot nonce",
    "forward_ratio": "mostly forwards",
    "duplicate_content": "same message over and over",
    "offline_while_posting": "shows offline while posting",
}


def n(x: float) -> str:
    return f"{int(round(x)):,}"


def ts(unix: float, style: str = "R") -> str:
    return f"<t:{int(unix)}:{style}>"


def text(title: str | None, *lines: str, footer: str | None = None) -> ui.TextDisplay:
    parts = ([f"**{title}**"] if title else []) + [l for l in lines if l]
    if footer:
        parts.append(f"-# {footer}")
    return ui.TextDisplay("\n".join(parts))


def divider() -> ui.Separator:
    return ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small)


def grey(label: str, custom_id: str, disabled: bool = False) -> ui.Button:
    return ui.Button(label=label, style=discord.ButtonStyle.secondary, custom_id=custom_id, disabled=disabled)


class Box(ui.LayoutView):
    """A single grey container. Never times out on its own: buttons are
    DynamicItems, so they keep working across restarts."""

    def __init__(self, *items: ui.Item):
        super().__init__(timeout=None)
        self.add_item(ui.Container(*items))


def notice(title: str, *lines: str, footer: str | None = None) -> Box:
    return Box(text(title, *lines, footer=footer))


def buttons(items: Iterable[ui.Item]) -> list[ui.Item]:
    items = list(items)
    return [ui.ActionRow(*items)] if items else []


# --------------------------------------------------------------------------- the check itself

def captcha_box(guild_name: str, deadline: float, tries: int, controls: list[ui.Item],
                mention: str | None = None) -> Box:
    first = f"{mention} ur posting" if mention else "ur posting"
    return Box(
        text("quick check",
             f"{first} in **{guild_name.lower()}** looks automated, so we need to make sure ur actually here",
             "type the code from the picture below"),
        ui.MediaGallery(discord.MediaGalleryItem("attachment://captcha.png")),
        *buttons(controls),
        text(None, footer=f"ends {ts(deadline)} · {tries} {'try' if tries == 1 else 'tries'}"),
    )


def captcha_done(passed: bool, reason: str) -> Box:
    if passed:
        return notice("ur good", "thanks for checking in, carry on")
    if reason == "out of tries":
        return notice("out of tries", "that's too many wrong codes, the mods have been told")
    if reason == "cancelled":
        return notice("check cancelled", "a mod called this one off, ur good")
    return notice("times up", "no answer in time, the mods have been told")


def wrong_code(tries_left: int) -> Box:
    return notice("wrong code", "try again, it's not case sensitive",
                  footer=f"{tries_left} {'try' if tries_left == 1 else 'tries'} left")


def not_yours() -> Box:
    return notice("nope", "this check isn't for u")


def too_late() -> Box:
    return notice("too late", "this check already ended")


def no_more_pictures() -> Box:
    return notice("no more new pictures", "use the one u have, it's not case sensitive")


class CodeModal(ui.Modal):
    def __init__(self, check_id: int, on_submit):
        super().__init__(title="quick check", custom_id=f"sbw:modal:{check_id}", timeout=600)
        self.check_id = check_id
        self._handler = on_submit
        self.answer = ui.TextInput(label="type the code from the picture", placeholder="not case sensitive",
                                   min_length=1, max_length=12)
        self.add_item(self.answer)

    async def on_submit(self, interaction: discord.Interaction):
        await self._handler(interaction, self.check_id, self.answer.value)


# --------------------------------------------------------------------------- mod log

def reasons(report: dict) -> list[str]:
    lines = [f"**{h['points']}** {SIGNAL_NAMES.get(k, k)} · {h['detail']}" for k, h in report.get("hits", {}).items()]
    if not lines and report.get("manual_by"):
        lines.append(f"checked by hand by <@{report['manual_by']}>")
    return lines


def context_footer(report: dict) -> str | None:
    ctx = report.get("context") or {}
    if not ctx:
        return None
    return "also seen, not scored: " + ", ".join(SIGNAL_NAMES.get(k, k) for k in ctx)


def check_log(check: dict, threshold: int, controls: list[ui.Item]) -> Box:
    """The mod-log entry for one check. Rebuilt and edited in place as it moves along."""
    uid, report = check["uid"], check["report"]
    via = "in dms" if check["delivered"] == "dm" else (f"in <#{check['private_channel']}>"
                                                       if check["private_channel"] else "nowhere")
    status = check["status"]
    if status == "pending":
        title, line = "check sent", f"<@{uid}> scored **{n(report['score'])}** (needs {threshold}), sent a captcha {via}"
    elif status == "passed":
        took = check["solved_at"] - check["created"]
        title, line = "passed", f"<@{uid}> solved it in **{n(took)}s**"
    elif status == "failed":
        why = "didn't answer in time" if check["reason"] == "timeout" else "got the code wrong too many times"
        title, line = "failed", f"<@{uid}> {why}"
    elif status == "undeliverable":
        title, line = "couldn't send check", f"<@{uid}> has dms off and i couldn't make a private channel"
    else:
        title, line = "cancelled", f"<@{uid}>'s check was called off"

    items: list[ui.Item] = [text(title, line, check.get("action_line") or "")]
    why = reasons(report)
    if why:
        items += [divider(), text(None, *why, footer=context_footer(report))]
    items += buttons(controls)
    foot = []
    if status == "pending":
        foot.append(f"ends {ts(check['deadline'])}")
    if check.get("mod_note"):
        foot.append(check["mod_note"])
    foot.append(f"check #{check['id']}")
    items.append(text(None, footer=" · ".join(foot)))
    return Box(*items)


def watch_log(uid: int, report: dict, threshold: int, controls: list[ui.Item], note: str | None = None) -> Box:
    items: list[ui.Item] = [
        text("keeping an eye on", f"<@{uid}> scored **{n(report['score'])}**, not enough for an auto check ({threshold})"),
        divider(),
        text(None, *reasons(report), footer=context_footer(report)),
    ]
    items += buttons(controls)
    if note:
        items.append(text(None, footer=note))
    return Box(*items)


# --------------------------------------------------------------------------- slash command replies

def score_box(uid: int, report: dict, threshold: int, timed: list[str], history: list[dict]) -> Box:
    items: list[ui.Item] = [text("score", f"<@{uid}> is at **{n(report['score'])}** (auto check at {threshold})",
                                 f"{report['count']} messages in the window")]
    why = reasons(report)
    if why or timed:
        items += [divider(), text(None, *why, *timed, footer=context_footer(report))]
    if history:
        last = history[0]
        foot = f"last check: {last['status']} {ts(last['created'])} · {len(history)} total"
    else:
        foot = "never been checked"
    items.append(text(None, footer=foot))
    return Box(*items)


def recent_box(rows: list[dict]) -> Box:
    if not rows:
        return notice("recent checks", "nothing yet")
    lines = [f"<@{r['uid']}> {r['status']} {ts(r['created'])} · #{r['id']}" for r in rows]
    return notice("recent checks", *lines)
