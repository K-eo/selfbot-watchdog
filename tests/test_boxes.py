"""Every box the bot can send, checked against the house style."""
import re
import time

import pytest

import boxes
import captcha
from bot import ModButton, NewPictureButton, CodeButton, WatchButton
from tests.fakes import parts

EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F\u200D]")
NOT_TEXT = re.compile(r"<[@#][!&]?\d+>|<t:\d+:\w>|\*\*|`[^`]*`")
NOW = time.time()
REPORT = {"score": 80, "count": 31, "context": {"forward_ratio": "28/31 forwarded"},
          "hits": {"clockwork": {"points": 30, "detail": "<#5> gets a post every ~60 min (24 posts, 96% on the beat)"},
                   "exact_timing": {"points": 20, "detail": "<#5> lands within ±0.4 min of the same beat every time"},
                   "channel_desync": {"points": 30, "detail": "<#5> and <#6> each run on their own timer, only 0% of posts line up, <#6> always ~20 min after <#5>"}}}


def check(status, **kw):
    base = dict(id=7, uid=42, report=REPORT, delivered="dm", private_channel=None, status=status,
                reason="timeout", created=NOW - 60, deadline=NOW + 120, solved_at=NOW, action_line=None, mod_note=None)
    return {**base, **kw}


async def every_box():
    yield "captcha dm", boxes.captcha_box("Test Server", NOW, 3, [CodeButton(1), NewPictureButton(1)])
    yield "captcha channel", boxes.captcha_box("Test Server", NOW, 3, [CodeButton(1), NewPictureButton(1)], "<@42>")
    for passed, reason in [(True, "solved"), (False, "timeout"), (False, "out of tries"), (False, "cancelled")]:
        yield f"done {reason}", boxes.captcha_done(passed, reason)
    yield "wrong code", boxes.wrong_code(2)
    yield "not yours", boxes.not_yours()
    yield "too late", boxes.too_late()
    yield "no more pictures", boxes.no_more_pictures()
    for status, kw in [("pending", {}), ("passed", {}), ("failed", {"action_line": "timed them out for **1,440** min"}),
                       ("failed", {"reason": "out of tries"}), ("undeliverable", {}), ("cancelled", {"mod_note": "called off by <@1>"}),
                       ("pending", {"delivered": "channel", "private_channel": 900})]:
        yield f"log {status}", boxes.check_log(check(status, **kw), 50,
                                               [ModButton("timeout", 7), ModButton("kick", 7), ModButton("ignore", 7)])
    yield "watch", boxes.watch_log(42, REPORT, 50, [WatchButton("check", 42), WatchButton("ignore", 42)])
    yield "score", boxes.score_box(42, REPORT, 50, ["<#5> every ~60 min (24 posts)"], [check("passed")])
    yield "score empty", boxes.score_box(42, {"score": 0, "count": 2, "hits": {}, "context": {}}, 50, [], [])
    yield "recent", boxes.recent_box([check("failed"), check("passed")])
    yield "recent empty", boxes.recent_box([])
    yield "notice", boxes.notice("nope", "only staff can use that")


async def test_every_box_follows_the_house_style():
    seen = 0
    async for name, view in every_box():
        seen += 1
        top = view.to_components()
        assert len(top) == 1 and top[0]["type"] == 17, f"{name}: one container per message"
        assert top[0].get("accent_color") is None, f"{name}: no accent colour"
        texts = [c["content"] for c in parts(view) if c.get("type") == 10]
        assert texts, name
        assert texts[0].startswith("**") or name == "captcha channel", f"{name}: bold title first"
        for t in texts:
            assert not EMOJI.search(t), f"{name}: emoji in {t!r}"
            for line in t.split("\n"):
                assert not re.match(r"#{1,3} ", line), f"{name}: heading in {line!r}"
                assert not line.rstrip().endswith("."), f"{name}: full stop in {line!r}"
                plain = NOT_TEXT.sub("", line)
                assert plain == plain.lower(), f"{name}: not lowercase: {line!r}"
        for c in parts(view):
            if c.get("type") == 2:
                assert c["style"] == 2, f"{name}: buttons are grey"
                assert c["label"] == c["label"].lower() and "emoji" not in c, name
            if c.get("type") == 12:
                for item in c["items"]:
                    assert "description" not in item, f"{name}: no alt text on images"
    assert seen > 20


async def test_captcha_box_layout():
    view = boxes.captcha_box("Test Server", NOW, 3, [CodeButton(9), NewPictureButton(9)])
    kinds = [c["type"] for c in view.to_components()[0]["components"]]
    assert kinds == [10, 12, 1, 10]  # title + body, picture, buttons, footer
    gallery = next(c for c in parts(view) if c.get("type") == 12)
    assert gallery["items"][0]["media"]["url"] == "attachment://captcha.png"
    footer = view.to_components()[0]["components"][-1]["content"]
    assert footer.startswith("-# ends <t:")


def test_captcha_images():
    seen = set()
    for _ in range(50):
        code, img = captcha.make(5)
        assert len(code) == 5 and set(code) <= set(captcha.ALPHABET)
        assert img.getvalue()[:8] == b"\x89PNG\r\n\x1a\n"
        seen.add(code)
    assert len(seen) > 45
    assert captcha.matches(" k7m Qx ", "K7MQX") and not captcha.matches("K7MQ", "K7MQX")
