"""End-to-end check lifecycle against fake discord objects."""
import asyncio
import dataclasses
import random
import time
from datetime import timedelta

import pytest

import bot as botmod
from tests import sim
from tests.fakes import (CHECK_CHANNEL, MODLOG, World, button_ids, button_labels, config, forbidden, text_of,
                         title_of)

REPORT = {"score": 80, "count": 30, "context": {},
          "hits": {"clockwork": {"points": 30, "detail": "<#5> gets a post every ~60 min"},
                   "channel_desync": {"points": 30, "detail": "<#5> and <#6> each run on their own timer"},
                   "no_sleep": {"points": 20, "detail": "posted in 22 different hours today"}}}


def last_log_view(w: World, chk: dict):
    edits = w.edits.get((MODLOG, chk["log_msg"]))
    return edits[-1]["view"] if edits else w.modlog.send.await_args.kwargs["view"]


async def test_dm_check_then_solved():
    w = World(config())
    m = w.member(42)
    cid = await w.bot.start_check(m, REPORT)

    kw = m.send.await_args.kwargs
    assert kw["file"].filename == "captcha.png"
    view = kw["view"]
    assert title_of(view) == "quick check"
    assert "**test server**" in text_of(view)
    assert button_ids(view) == [f"sbw:code:{cid}", f"sbw:new:{cid}"]
    chk = w.bot.db.check(cid)
    assert chk["status"] == "pending" and chk["delivered"] == "dm" and chk["log_msg"]
    assert title_of(w.modlog.send.await_args.kwargs["view"]) == "check sent"

    click = w.interaction(m)
    await w.bot.on_code_click(click, cid)
    click.response.send_modal.assert_awaited_once()

    submit = w.interaction(m)
    await w.bot.on_code_submit(submit, cid, " " + chk["code"].lower() + " ")
    done = submit.response.edit_message.await_args.kwargs
    assert title_of(done["view"]) == "ur good" and done["attachments"] == []

    chk = w.bot.db.check(cid)
    assert chk["status"] == "passed"
    assert chk["quiet_until"] >= time.time() + 6 * 3600 - 5
    assert cid not in w.bot.timers
    assert title_of(last_log_view(w, chk)) == "passed"
    m.timeout.assert_not_awaited()


async def test_three_wrong_codes_fails_and_times_out():
    w = World(config(on_fail="timeout"))
    m = w.member(42)
    cid = await w.bot.start_check(m, REPORT)
    replies = []
    for _ in range(3):
        i = w.interaction(m)
        await w.bot.on_code_submit(i, cid, "nope")
        replies.append(i)
    assert "2 tries left" in text_of(replies[0].response.send_message.await_args.kwargs["view"])
    assert "1 try left" in text_of(replies[1].response.send_message.await_args.kwargs["view"])
    assert title_of(replies[2].response.edit_message.await_args.kwargs["view"]) == "out of tries"

    chk = w.bot.db.check(cid)
    assert chk["status"] == "failed" and chk["reason"] == "out of tries"
    m.timeout.assert_awaited_once()
    assert m.timeout.await_args.args[0] == timedelta(minutes=1440)
    log = last_log_view(w, chk)
    assert title_of(log) == "failed"
    assert "timed them out for **1,440** min" in text_of(log)
    assert "undo timeout" in button_labels(log)


async def test_no_answer_expires_and_kicks():
    w = World(config(timeout_seconds=0.3, on_fail="kick"))
    m = w.member(42)
    cid = await w.bot.start_check(m, REPORT)
    await asyncio.sleep(0.6)
    chk = w.bot.db.check(cid)
    assert chk["status"] == "failed" and chk["reason"] == "timeout"
    m.kick.assert_awaited_once()
    edit = w.edits[(chk["msg_channel"], chk["msg_id"])][-1]
    assert title_of(edit["view"]) == "times up" and edit["attachments"] == []
    assert "didn't answer in time" in text_of(last_log_view(w, chk))


async def test_log_mode_takes_no_action():
    w = World(config(timeout_seconds=0.2, on_fail="log"))
    m = w.member(42)
    cid = await w.bot.start_check(m, REPORT)
    await asyncio.sleep(0.5)
    m.timeout.assert_not_awaited()
    m.kick.assert_not_awaited()
    log = last_log_view(w, w.bot.db.check(cid))
    assert "nothing done yet, ur call" in text_of(log)
    assert button_labels(log) == ["timeout", "kick", "check again", "ignore them"]


async def test_dms_closed_falls_back_to_private_channel():
    w = World(config(delete_channel_after_seconds=0))
    m = w.member(42)
    m.send.side_effect = forbidden()
    cid = await w.bot.start_check(m, REPORT)

    ow = w.guild.create_text_channel.await_args.kwargs["overwrites"]
    assert ow[w.guild.default_role].view_channel is False
    assert ow[m].view_channel is True and ow[m].send_messages is True
    kw = w.check_channel.send.await_args.kwargs
    assert kw["allowed_mentions"].users == [m]
    assert "<@42> ur posting in **test server**" in text_of(kw["view"])
    chk = w.bot.db.check(cid)
    assert chk["delivered"] == "channel" and chk["private_channel"] == CHECK_CHANNEL
    assert "in <#900>" in text_of(w.modlog.send.await_args.kwargs["view"])

    await w.bot.on_code_submit(w.interaction(m), cid, chk["code"])
    await asyncio.sleep(0.05)
    w.check_channel.delete.assert_awaited_once()


async def test_undeliverable_is_reported():
    w = World(config(method="dm"))
    m = w.member(42)
    m.send.side_effect = forbidden()
    cid = await w.bot.start_check(m, REPORT)
    assert w.bot.db.check(cid)["status"] == "undeliverable"
    assert title_of(w.modlog.send.await_args.kwargs["view"]) == "couldn't send check"
    assert cid not in w.bot.timers
    w.guild.create_text_channel.assert_not_awaited()


async def test_someone_else_cant_answer_and_late_clicks_are_refused():
    w = World(config())
    m, other = w.member(42), w.member(43)
    cid = await w.bot.start_check(m, REPORT)
    i = w.interaction(other)
    await w.bot.on_code_click(i, cid)
    i.response.send_modal.assert_not_awaited()
    assert title_of(i.response.send_message.await_args.kwargs["view"]) == "nope"
    assert i.response.send_message.await_args.kwargs["ephemeral"] is True

    await w.bot.finish(cid, passed=False, reason="timeout")
    late = w.interaction(m)
    await w.bot.on_code_submit(late, cid, "whatever")
    assert title_of(late.response.send_message.await_args.kwargs["view"]) == "too late"


async def test_finishing_twice_only_acts_once():
    w = World(config(on_fail="timeout"))
    m = w.member(42)
    cid = await w.bot.start_check(m, REPORT)
    results = await asyncio.gather(w.bot.finish(cid, False, "timeout"), w.bot.finish(cid, False, "timeout"))
    assert sorted(results) == [False, True]
    m.timeout.assert_awaited_once()


async def test_new_picture_swaps_code_and_has_a_limit():
    w = World(config(max_new_images=2))
    m = w.member(42)
    cid = await w.bot.start_check(m, REPORT)
    codes = {w.bot.db.check(cid)["code"]}
    for _ in range(2):
        i = w.interaction(m)
        await w.bot.on_new_picture(i, cid)
        kw = i.response.edit_message.await_args.kwargs
        assert kw["attachments"][0].filename == "captcha.png"
        assert title_of(kw["view"]) == "quick check"
        codes.add(w.bot.db.check(cid)["code"])
    i = w.interaction(m)
    await w.bot.on_new_picture(i, cid)
    assert title_of(i.response.send_message.await_args.kwargs["view"]) == "no more new pictures"
    assert len(codes) >= 2


async def test_restart_gives_open_checks_their_timer_back():
    w = World(config())
    m = w.member(42)
    cid = await w.bot.start_check(m, REPORT)
    w.bot.db.update(cid, deadline=time.time() - 500)  # deadline passed while we were down
    w2 = World(config(), db=w.bot.db)
    w2.member(42)
    w2.bot.restore_pending()
    assert w2.bot.db.check(cid)["deadline"] >= time.time() + 55
    assert cid in w2.bot.timers
    w2.bot.timers[cid].cancel()


async def test_mod_buttons():
    w = World(config(timeout_seconds=0.2, on_fail="log"))
    m, mod, rando = w.member(42), w.member(1, mod=True), w.member(2)
    cid = await w.bot.start_check(m, REPORT)
    await asyncio.sleep(0.4)

    i = w.interaction(rando)
    await w.bot.on_mod_action(i, "timeout", cid)
    assert title_of(i.response.send_message.await_args.kwargs["view"]) == "nope"
    m.timeout.assert_not_awaited()

    i = w.interaction(mod)
    await w.bot.on_mod_action(i, "timeout", cid)
    m.timeout.assert_awaited_once()
    log = last_log_view(w, w.bot.db.check(cid))
    assert "undo timeout" in button_labels(log)
    assert "timed out by <@1>" in text_of(log)

    await w.bot.on_mod_action(w.interaction(mod), "ignore", cid)
    assert w.bot.db.is_ignored(1, 42)


async def test_mod_can_call_off_an_open_check():
    w = World(config())
    m, mod = w.member(42), w.member(1, mod=True)
    cid = await w.bot.start_check(m, REPORT)
    await w.bot.on_mod_action(w.interaction(mod), "cancel", cid)
    chk = w.bot.db.check(cid)
    assert chk["status"] == "cancelled"
    assert title_of(w.edits[(chk["msg_channel"], chk["msg_id"])][-1]["view"]) == "check cancelled"
    m.timeout.assert_not_awaited()


# ------------------------------------------------------------------ messages in, check out

def feed_world(on_fail="log"):
    c = config(on_fail=on_fail)
    c["detection"]["check_cooldown_seconds"] = 0
    return World(c)


async def replay(w, member, timeline, hours=30):
    """Replay a sim timeline so that it ends right now."""
    start = time.time() - hours * 3600
    for msg in sorted(timeline, key=lambda x: x.ts):
        await w.bot.on_message(w.message(member, msg.channel, start + msg.ts,
                                         "https://example.com/join-my-group", forwarded=msg.forwarded))


async def test_offset_channel_timers_get_checked():
    """Channel 1 at :50, channel 2 at :30, every hour, around the clock."""
    w = feed_world()
    m = w.member(42)
    await replay(w, m, sim.selfbot_fixed(random.Random(3), offsets_min=(50, 30)))
    m.send.assert_awaited_once()  # exactly one check, no spam
    chk = w.bot.db.pending(1, 42)[0]
    # fires as soon as it crosses the line: ~6 posts per channel in, not 30 hours later
    assert chk["report"]["count"] <= 14
    assert {"exact_timing", "clockwork"} <= set(chk["report"]["hits"])
    full = w.bot.report(1, 42)  # by the end the separate-timer pattern is clear too
    assert {"channel_desync", "exact_timing", "clockwork"} <= set(full.hits)
    assert "~20 min after" in full.hits["channel_desync"].detail
    assert "forward_ratio" in full.context  # seen, but 0 points


async def test_hand_promoter_is_left_alone():
    w = feed_world()
    m = w.member(42)
    await replay(w, m, sim.human_promoter(random.Random(3)))
    m.send.assert_not_awaited()
    assert w.bot.db.messages(1, 42, 0)


async def test_mods_and_ignored_people_are_not_tracked():
    w = feed_world()
    mod, ignored = w.member(1, mod=True), w.member(42)
    w.bot.db.ignore(1, 42, by=1)
    timeline = sim.selfbot_fixed(random.Random(3))
    await replay(w, mod, timeline)
    await replay(w, ignored, timeline)
    assert not w.bot.db.messages(1, 1, 0) and not w.bot.db.messages(1, 42, 0)
    mod.send.assert_not_awaited()
    ignored.send.assert_not_awaited()


async def test_passing_gives_a_quiet_period_then_rechecks():
    w = feed_world()
    m = w.member(42)
    await replay(w, m, sim.selfbot_fixed(random.Random(3)))
    cid = w.bot.db.pending(1, 42)[0]["id"]
    await w.bot.on_code_submit(w.interaction(m), cid, w.bot.db.check(cid)["code"])
    await w.bot.on_message(w.message(m, sim.CH[0], time.time(), "https://x"))
    assert m.send.await_count == 1  # quiet period
    w.bot.db.update(cid, quiet_until=time.time() - 1)
    await w.bot.on_message(w.message(m, sim.CH[0], time.time(), "https://x"))
    assert m.send.await_count == 2  # still on a timer, so checked again


def test_nonce_shapes():
    now = time.time()
    assert botmod.is_timestamp_nonce(str(int(now * 1000)), now)
    assert not botmod.is_timestamp_nonce(str(((int(now * 1000) - 1420070400000) << 22)), now)
    assert not botmod.is_timestamp_nonce(None, now)
    assert not botmod.is_timestamp_nonce("hello", now)


async def test_forwards_are_read_from_snapshots():
    w = feed_world()
    m = w.member(42)
    rec = botmod.to_msg(w.message(m, 5, time.time(), "https://example.com/join-my-group", forwarded=True))
    assert rec.forwarded and rec.link and rec.digest


# ------------------------------------------------------------------ slash commands

def cmd(w, name):
    return w.bot.tree.get_command("selfbot").get_command(name)


async def test_commands_need_staff():
    w = World(config())
    i = w.interaction(w.member(2))
    await cmd(w, "score").callback(i, w.member(42))
    assert title_of(i.response.send_message.await_args.kwargs["view"]) == "nope"


async def test_score_and_check_commands():
    w = feed_world()
    m, mod = w.member(42), w.member(1, mod=True)
    start = time.time() - 30 * 3600
    for msg in sim.selfbot_fixed(random.Random(3)):
        w.bot.db.add_message(1, 42, dataclasses.replace(msg, ts=start + msg.ts))

    i = w.interaction(mod)
    await cmd(w, "score").callback(i, m)
    view = i.response.send_message.await_args.kwargs["view"]
    assert title_of(view) == "score"
    assert "every ~60 min" in text_of(view)
    assert "never been checked" in text_of(view)

    i = w.interaction(mod)
    await cmd(w, "check").callback(i, m)
    assert title_of(i.response.send_message.await_args.kwargs["view"]) == "sent"
    chk = w.bot.db.pending(1, 42)[0]
    assert chk["report"]["manual_by"] == 1

    i = w.interaction(mod)
    await cmd(w, "check").callback(i, m)
    assert title_of(i.response.send_message.await_args.kwargs["view"]) == "already checking"

    i = w.interaction(mod)
    await cmd(w, "cancel").callback(i, m)
    assert w.bot.db.check(chk["id"])["status"] == "cancelled"

    i = w.interaction(mod)
    await cmd(w, "recent").callback(i)
    assert f"#{chk['id']}" in text_of(i.response.send_message.await_args.kwargs["view"])
