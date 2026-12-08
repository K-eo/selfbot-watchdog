import json
import random
from pathlib import Path

import pytest

from detector import Msg, collapse, find_cadence, score
from tests import sim

CFG = json.loads((Path(__file__).parent.parent / "config.json").read_text())
DET = CFG["detection"]
THRESHOLD = DET["score_threshold"]
SEEDS = range(500)
H = 3600


def run(gen, seed, hours=30):
    rng = random.Random(seed)
    msgs = gen(rng)
    return score(msgs, DET, now=hours * H)


def rate(gen):
    return sum(run(gen, s).score >= THRESHOLD for s in SEEDS) / len(SEEDS)


# ----------------------------------------------------------------- specific patterns

def test_two_channels_offset_every_hour_is_flagged():
    """#1 at :50 and #2 at :30, every hour: one autoposter session per channel."""
    rep = score(sim.selfbot_fixed(random.Random(1), offsets_min=(50, 30)), DET, now=30 * H)
    assert "channel_desync" in rep.hits
    assert "~20 min after" in rep.hits["channel_desync"].detail
    assert "exact_timing" in rep.hits
    assert rep.score >= THRESHOLD


def test_same_channels_posted_together_is_not_desync():
    msgs = []
    for i in range(20):
        t = 9 * H + i * 75 * 60 + random.Random(i).uniform(-900, 900)
        msgs += [sim.ad(t, 0), sim.ad(t + 40, 1), sim.ad(t + 95, 2)]
    rep = score(msgs, DET, now=40 * H)
    assert "channel_desync" not in rep.hits


def test_same_minute_every_hour():
    """6:48, 7:48, 8:48, 9:48 ... all day."""
    times = [(h * 60 + 48) * 60 + random.Random(h).uniform(0, 20) for h in range(6, 22)]
    rep = score([sim.ad(t, 0) for t in times], DET, now=23 * H)
    assert "clockwork" in rep.hits and "exact_timing" in rep.hits
    assert "60 min" in rep.hits["clockwork"].detail


def test_skipped_cycles_still_count():
    """Autoposters often skip a round when their last ad is still the newest message."""
    times = [0, 1, 2, 4, 5, 6, 8, 9, 10]  # cycles 3 and 7 skipped
    cad = find_cadence([9 * H + c * 4500 for c in times], DET["cadence"])
    assert cad and abs(cad.period - 4500) < 60


def test_context_signals_score_nothing():
    msgs = [Msg(ts=i * 2000 + random.Random(i).uniform(0, 5000), channel=1, digest="x",
                forwarded=True, offline=True) for i in range(12)]
    rep = score(msgs, DET, now=30 * H)
    assert {"forward_ratio", "duplicate_content", "offline_while_posting"} <= set(rep.context)
    assert not {"forward_ratio", "duplicate_content", "offline_while_posting"} & set(rep.hits)


def test_timestamp_nonce_counts():
    msgs = [Msg(ts=i * 600.0, channel=1, ts_nonce=True) for i in range(8)]
    assert "timestamp_nonce" in score(msgs, DET, now=8 * 600).hits


def test_too_few_messages_is_zero():
    rep = score([sim.ad(i * H, 0) for i in range(3)], DET, now=4 * H)
    assert rep.score == 0


def test_collapse_merges_bursts():
    assert collapse([0, 30, 60, 500, 520], 90) == [0, 500]


def test_window_drops_old_messages():
    old = [sim.ad(i * 3600.0, 0) for i in range(20)]
    rep = score(old, DET, now=200 * H)
    assert rep.count == 0


# ----------------------------------------------------------------- detection rates over many runs

@pytest.mark.parametrize("name", list(sim.SELFBOTS))
def test_selfbots_get_caught(name):
    r = rate(sim.SELFBOTS[name])
    print(f"\n  selfbot  {name:<45} caught {r:.0%}")
    expected = 0.0 if name in sim.KNOWN_HARD else 0.95
    assert r >= expected


@pytest.mark.parametrize("name", list(sim.HUMANS))
def test_humans_are_left_alone(name):
    r = rate(sim.HUMANS[name])
    print(f"\n  human    {name:<45} flagged {r:.0%}")
    assert r <= 0.02
