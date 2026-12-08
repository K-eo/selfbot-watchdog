"""
Fake message timelines for the tests. The selfbot ones schedule posts the way
common autoposter scripts do; the human ones post by hand.
All times are seconds from 0. Hour 0 = midnight.
"""
from __future__ import annotations

import random

from detector import Msg

H = 3600
CH = [111111111111111111 + i for i in range(6)]


def _asleep(t: float, sleep: tuple[int, int] | None) -> bool:
    if not sleep:
        return False
    h = (t / H) % 24
    a, b = sleep
    return a <= h < b if a < b else (h >= a or h < b)


def _wake(t: float, sleep: tuple[int, int]) -> float:
    while _asleep(t, sleep):
        t += 60
    return t


def ad(t, ch, n=0, fwd=True):
    return Msg(ts=t, channel=CH[ch], digest=f"ad{n}", forwarded=fwd, link=True)


def chat(t, ch, rng):
    return Msg(ts=t, channel=CH[ch], digest=f"chat{rng.random()}")


# ----------------------------------------------------------------- selfbots

def selfbot_per_channel(rng: random.Random, channels=2, hours=30, base=3600, var=(300, 1500),
                        skip=0.1, sleep=None) -> list[Msg]:
    """Every channel has its own timer: interval + randint(300, 1500).
    `skip` is the chance a post gets skipped because the last ad is still on top."""
    out = []
    for c in range(channels):
        t = rng.uniform(0, base)
        while t < hours * H:
            if _asleep(t, sleep):
                t = _wake(t, sleep) + rng.uniform(0, 30)
                continue
            if rng.random() > skip:
                out.append(ad(t + rng.uniform(0, 4), c, c))
            t += base + rng.randint(*var)
    return out


def selfbot_fixed(rng: random.Random, offsets_min=(50, 30), hours=30, interval=3600, sleep=None) -> list[Msg]:
    """Fixed interval, no randomness, each channel on its own minute."""
    out = []
    for c, off in enumerate(offsets_min):
        t = off * 60.0
        while t < hours * H:
            if not _asleep(t, sleep):
                out.append(ad(t, c, c))
            t += interval + rng.uniform(0.5, 3)  # 1s loop + request time
    return out


def selfbot_sweep(rng: random.Random, channels=3, hours=30, base=3600, var=(300, 1500),
                  fixed=False, sleep=None) -> list[Msg]:
    """One pass over every channel (a few seconds apart), then wait
    interval + randint(variance) and go again."""
    out = []
    t = rng.uniform(0, 600)
    while t < hours * H:
        if _asleep(t, sleep):
            t = _wake(t, sleep)
            continue
        for c in range(channels):
            out.append(ad(t, c))
            t += rng.uniform(2, 25)
        t += base + (0 if fixed else rng.randint(*var))
    return out


def selfbot_per_channel_with_chatter(rng: random.Random, hours=30) -> list[Msg]:
    """Per-channel timers, plus the owner chatting by hand now and then."""
    out = selfbot_per_channel(rng, channels=2, hours=hours)
    t = 9 * H
    while t < hours * H:
        if not _asleep(t, (2, 9)):
            out.append(chat(t, rng.choice([0, 1, 2]), rng))
        t += rng.expovariate(1 / (100 * 60))
    return out


# ----------------------------------------------------------------- humans

def human_promoter(rng: random.Random, channels=3, hours=30, sleep=(1, 9)) -> list[Msg]:
    """Promotes by hand: drops the ad in every channel in one go, whenever."""
    out = []
    t = 9 * H + rng.uniform(0, H)
    while t < hours * H:
        if _asleep(t, sleep):
            t = _wake(t, sleep) + rng.uniform(0, 2 * H)
            continue
        for c in range(channels):
            if rng.random() < 0.9:
                out.append(ad(t, c, fwd=rng.random() < 0.5))
            t += rng.uniform(5, 60)
        t += rng.uniform(40, 200) * 60
    return out


def human_disciplined(rng: random.Random, channels=3, hours=30, sleep=(0, 8)) -> list[Msg]:
    """Sets a reminder and reposts about every hour, all channels together."""
    out = []
    t = 8 * H + rng.uniform(0, H)
    while t < hours * H:
        if _asleep(t, sleep):
            t = _wake(t, sleep) + rng.uniform(0, H)
            continue
        for c in range(channels):
            out.append(ad(t, c))
            t += rng.uniform(5, 40)
        t += (60 + rng.uniform(-12, 12)) * 60
    return out


def human_chatter(rng: random.Random, hours=30, sleep=(2, 10)) -> list[Msg]:
    """Normal chatting: bursts of messages, quiet stretches, sleeps."""
    out = []
    t = 10 * H
    while t < hours * H:
        if _asleep(t, sleep):
            t = _wake(t, sleep) + rng.uniform(0, 2 * H)
            continue
        c = rng.choice([0, 1, 2])
        for _ in range(rng.randint(1, 8)):
            out.append(chat(t, c, rng))
            t += rng.uniform(5, 120)
        t += rng.expovariate(1 / (45 * 60))
    return out


def human_night_owl(rng: random.Random, hours=30) -> list[Msg]:
    """Online all day and night, posts ads irregularly in random channels."""
    out = []
    t = rng.uniform(0, H)
    while t < hours * H:
        out.append(ad(t, rng.choice([0, 1, 2])))
        t += rng.uniform(15, 150) * 60
    return out


def human_split_channels(rng: random.Random, hours=30, sleep=(1, 9)) -> list[Msg]:
    """Posts in different channels at different times, but no fixed rhythm."""
    out = []
    for c in range(2):
        t = 9 * H + rng.uniform(0, 2 * H)
        while t < hours * H:
            if _asleep(t, sleep):
                t = _wake(t, sleep) + rng.uniform(0, 2 * H)
                continue
            out.append(ad(t, c, c))
            t += rng.uniform(45, 240) * 60
    return out


SELFBOTS = {
    "per-channel timers, 2 ch, 24/7": lambda r: selfbot_per_channel(r, channels=2),
    "per-channel timers, 4 ch, 24/7": lambda r: selfbot_per_channel(r, channels=4),
    "per-channel timers, 2 ch, sleeps 8h": lambda r: selfbot_per_channel(r, channels=2, sleep=(1, 9)),
    "per-channel timers, 1 ch, 24/7": lambda r: selfbot_per_channel(r, channels=1),
    "per-channel timers, 30 min base, 3 ch": lambda r: selfbot_per_channel(r, channels=3, base=1800, var=(120, 600)),
    "per-channel timers + manual chat": selfbot_per_channel_with_chatter,
    "fixed :50 / :30, 24/7": lambda r: selfbot_fixed(r),
    "fixed :50 / :30, sleeps 8h": lambda r: selfbot_fixed(r, sleep=(1, 9)),
    "fixed :48, 1 ch, sleeps 8h": lambda r: selfbot_fixed(r, offsets_min=(48,), sleep=(1, 9)),
    "sweep all channels, random wait, 24/7": lambda r: selfbot_sweep(r),
    "sweep all channels, fixed wait, sleeps 8h": lambda r: selfbot_sweep(r, fixed=True, sleep=(1, 9)),
}

HUMANS = {
    "promoter, all channels at once": human_promoter,
    "hourly reminder, all channels at once": human_disciplined,
    "chatter": human_chatter,
    "night owl, irregular ads": human_night_owl,
    "different channels, no rhythm": human_split_channels,
}

# scenarios a timing-only detector cannot tell apart from a disciplined person
# (1 channel + sleep hours + random delay looks just like a person with a reminder)
KNOWN_HARD = {
    "per-channel timers, 1 ch, sleeps 8h",
    "sweep all channels, random wait, sleeps 8h",
}
SELFBOTS["per-channel timers, 1 ch, sleeps 8h"] = lambda r: selfbot_per_channel(r, channels=1, sleep=(1, 9))
SELFBOTS["sweep all channels, random wait, sleeps 8h"] = lambda r: selfbot_sweep(r, sleep=(1, 9))
