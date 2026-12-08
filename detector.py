"""
Timing-based autoposter detection. Pure logic: no discord imports, easy to test.

People post when they feel like it, autoposters post on a timer, so
everything here works off *when* messages were sent:

  clockwork       posts land on a steady cadence (allowing skipped cycles)
  exact_timing    that cadence is near-perfect, e.g. :48 past every hour
  channel_desync  two+ channels each run their own timer and rarely line up,
                  i.e. one autoposter session per channel. A person promoting
                  by hand hits their channels together in one go
  no_sleep        posting around the clock with no real break
  timestamp_nonce message nonce is a unix-ms timestamp, not a client snowflake

forward_ratio, duplicate_content and offline_while_posting are reported as
context only (0 points by default) since they're easy to fake or innocent.
"""
from __future__ import annotations

import statistics
from collections import Counter
from dataclasses import dataclass, field
from itertools import combinations


@dataclass(frozen=True)
class Msg:
    ts: float
    channel: int
    digest: str = ""
    forwarded: bool = False
    link: bool = False
    offline: bool | None = None
    ts_nonce: bool = False


@dataclass
class Cadence:
    period: float          # seconds between posts
    fit: float             # share of gaps that land on the period (or a skipped multiple)
    jitter: float          # spread of matched gaps, as a fraction of the period
    times: list[float]

    @property
    def minutes(self) -> float:
        return self.period / 60


@dataclass
class Hit:
    points: int
    detail: str


@dataclass
class Report:
    score: int = 0
    count: int = 0
    hits: dict[str, Hit] = field(default_factory=dict)
    context: dict[str, str] = field(default_factory=dict)
    channels: dict[int, Cadence] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "score": self.score,
            "count": self.count,
            "hits": {k: {"points": v.points, "detail": v.detail} for k, v in self.hits.items()},
            "context": dict(self.context),
        }


# --------------------------------------------------------------------------- helpers

def collapse(times: list[float], merge: float) -> list[float]:
    """Merge times closer than `merge` seconds into one event (keeps the first)."""
    out: list[float] = []
    last = None
    for t in sorted(times):
        if last is not None and t - last <= merge:
            last = t
            continue
        out.append(t)
        last = t
    return out


def find_cadence(times: list[float], c: dict) -> Cadence | None:
    """Look for a steady period in a list of event times.

    Gaps may be whole multiples of the period (an autoposter that skips a
    cycle because its last ad is still the newest message). Chatter in
    between shows up as gaps that don't fit, which lowers the fit score.
    """
    if len(times) < c["min_events"]:
        return None
    gaps = [b - a for a, b in zip(times, times[1:])]
    lo, hi = c["min_period_minutes"] * 60, c["max_period_minutes"] * 60
    max_k = c["max_skipped_cycles"] + 1
    tol = c["tolerance"]

    def match(p: float):
        hits = []
        for g in gaps:
            k = round(g / p)
            if 1 <= k <= max_k and abs(g / p - k) <= tol:
                hits.append((g, k))
        return hits

    best: tuple[int, float, list] | None = None
    for p in {g / k for g in gaps for k in range(1, max_k + 1)}:
        if not lo <= p <= hi:
            continue
        hits = match(p)
        if not _mostly_single(hits, c):
            continue  # most gaps must be one clean cycle, or random gaps "fit" via skips
        if best is None or (len(hits), p) > (len(best[2]), best[1]):
            best = (len(hits), p, hits)
    if best is None:
        return None

    _, p, hits = best
    refined = statistics.mean(g / k for g, k in hits)
    if lo <= refined <= hi:
        again = match(refined)
        if len(again) >= len(hits) and _mostly_single(again, c):
            p, hits = refined, again
    fit = len(hits) / len(gaps)
    if fit < c["min_fit"] or len(hits) < c["min_events"] - 1:
        return None
    per_cycle = [g / k for g, k in hits]
    period = statistics.mean(per_cycle)
    jitter = statistics.pstdev(per_cycle) / period
    if jitter > c["max_jitter"]:
        return None  # a loose rhythm that happens to line up, not a timer
    return Cadence(period=period, fit=fit, jitter=jitter, times=times)


def _mostly_single(hits: list[tuple[float, int]], c: dict) -> bool:
    singles = sum(k == 1 for _, k in hits)
    return bool(hits) and singles >= c["min_single_cycles"] and singles * 3 >= len(hits) * 2


def best_cadence(msgs: list[Msg], merge: float, c: dict, repeated: set[str]) -> Cadence | None:
    """Cadence over every message, falling back to just the ad-looking ones
    so a bit of normal chat in the same channel doesn't hide a timer."""
    found = find_cadence(collapse([m.ts for m in msgs], merge), c)
    ads = [m for m in msgs if m.forwarded or m.link or (m.digest and m.digest in repeated)]
    if len(ads) < len(msgs):
        alt = find_cadence(collapse([m.ts for m in ads], merge), c)
        if alt and (found is None or alt.fit > found.fit):
            return alt
    return found


def fmt_minutes(seconds: float) -> str:
    m = seconds / 60
    if m >= 90:
        return f"{m / 60:.1f}h".replace(".0h", "h")
    return f"{m:.0f} min"


# --------------------------------------------------------------------------- scoring

def score(msgs: list[Msg], cfg: dict, now: float) -> Report:
    det = cfg
    W = det["weights"]
    window = [m for m in msgs if m.ts >= now - det["window_hours"] * 3600]
    window.sort(key=lambda m: m.ts)
    rep = Report(count=len(window))
    if len(window) < det["min_messages_before_scoring"]:
        return rep

    found: dict[str, str] = {}
    cad_cfg = det["cadence"]
    sync = det["channel_desync"]["sync_window_seconds"]
    repeated = {d for d, n in Counter(m.digest for m in window if m.digest).items() if n >= 2}

    # per-channel cadence
    by_channel: dict[int, list[Msg]] = {}
    for m in window:
        by_channel.setdefault(m.channel, []).append(m)
    for ch, ms in by_channel.items():
        cad = best_cadence(ms, det["burst_merge_seconds"], cad_cfg, repeated)
        if cad:
            rep.channels[ch] = cad

    # whole-account cadence: posts across channels within the sync window count as one round
    account = best_cadence(window, sync, cad_cfg, repeated)

    # clockwork
    candidates = [("all channels", account)] if account else []
    candidates += [(f"<#{ch}>", cad) for ch, cad in rep.channels.items()]
    if candidates:
        where, cad = max(candidates, key=lambda x: (x[1].fit, -x[1].jitter))
        n = len(cad.times)
        found["clockwork"] = (f"{where} gets a post every ~{fmt_minutes(cad.period)} "
                              f"({n} posts, {cad.fit:.0%} on the beat)")
        tight = [x for x in candidates if x[1].jitter <= det["exact_timing"]["max_jitter"]]
        if tight:
            where, cad = min(tight, key=lambda x: x[1].jitter)
            found["exact_timing"] = (f"{where} lands within ±{cad.jitter * cad.period / 60:.1f} min "
                                     f"of the same beat every time")

    # channel desync: separate timers per channel
    d = det["channel_desync"]
    worst = None
    for (a, ca), (b, cb) in combinations(rep.channels.items(), 2):
        overlap_lo = max(ca.times[0], cb.times[0])
        overlap_hi = min(ca.times[-1], cb.times[-1])
        if overlap_hi - overlap_lo < d["min_overlap_hours"] * 3600:
            continue
        ratio = _sync_ratio(ca.times, cb.times, sync, overlap_lo, overlap_hi)
        if ratio is None:
            continue
        drift = _drift(ca.times, cb.times, min(ca.period, cb.period))
        apart = ratio <= d["max_sync_ratio"]
        wandering = drift is not None and drift >= d["min_drift_seconds"] and ratio <= d["max_sync_ratio_if_drifting"]
        if not (apart or wandering):
            continue
        if worst is None or ratio < worst[0]:
            worst = (ratio, a, ca, b, cb, drift if wandering and not apart else None)
    if worst:
        ratio, a, ca, b, cb, drift = worst
        if drift is None:
            detail = (f"<#{a}> and <#{b}> each run on their own timer, "
                      f"only {ratio:.0%} of posts line up")
        else:
            detail = (f"<#{a}> and <#{b}> each run on their own timer, "
                      f"the gap between them wanders ~{fmt_minutes(drift)} every round")
        offset = _stable_offset(ca, cb, d["stable_offset_jitter"])
        if offset is not None:
            first, second, gap = (a, b, offset) if offset <= ca.period / 2 else (b, a, ca.period - offset)
            detail += f", <#{second}> always ~{fmt_minutes(gap)} after <#{first}>"
        others = len(rep.channels) - 2
        if others > 0:
            detail += f" (+{others} more timed channel{'s' if others > 1 else ''})"
        found["channel_desync"] = detail

    # no sleep (last 24h)
    s = det["no_sleep"]
    day = [m.ts for m in window if m.ts >= now - 24 * 3600]
    if len(day) >= 2 and day[-1] - day[0] >= s["min_span_hours"] * 3600:
        hours = {int(t // 3600) for t in day}
        idle = max(b - a for a, b in zip(day, day[1:])) / 3600
        if len(hours) >= s["min_active_hours"] and idle <= s["max_idle_gap_hours"]:
            found["no_sleep"] = f"posted in {len(hours)} different hours today, longest break {idle:.1f}h"

    # nonce = unix ms (common selfbot tell, only visible when discord passes nonces through)
    tn = sum(m.ts_nonce for m in window)
    if tn >= det["timestamp_nonce"]["min_count"]:
        found["timestamp_nonce"] = f"{tn} messages sent with a unix-ms nonce instead of a client snowflake"

    # context-only by default
    c = det["context"]
    fwd = sum(m.forwarded for m in window)
    if fwd >= c["min_count"] and fwd / len(window) >= c["min_ratio"]:
        found["forward_ratio"] = f"{fwd}/{len(window)} forwarded"
    top = max(Counter(m.digest for m in window if m.digest).values(), default=0)
    if top >= c["min_count"] and top / len(window) >= c["min_ratio"]:
        found["duplicate_content"] = f"{top}/{len(window)} identical"
    known = [m for m in window if m.offline is not None]
    off = sum(bool(m.offline) for m in known)
    if known and off >= c["min_count"] and off / len(known) >= c["min_ratio"]:
        found["offline_while_posting"] = f"{off}/{len(known)} sent while showing offline"

    for name, detail in found.items():
        pts = int(W.get(name, 0))
        if pts > 0:
            rep.hits[name] = Hit(pts, detail)
            rep.score += pts
        else:
            rep.context[name] = detail
    return rep


def _sync_ratio(a: list[float], b: list[float], window: float, lo: float, hi: float) -> float | None:
    """Share of posts in one channel that have a post in the other within `window`."""
    def side(xs, ys):
        xs = [x for x in xs if lo - window <= x <= hi + window]
        if not xs:
            return None
        return sum(any(abs(x - y) <= window for y in ys) for x in xs) / len(xs)
    ra, rb = side(a, b), side(b, a)
    if ra is None or rb is None:
        return None
    return (ra + rb) / 2


def _drift(a: list[float], b: list[float], period: float) -> float | None:
    """Median change, round to round, in how far apart the two channels post.
    One person posting everywhere at once: tiny (seconds). Separate timers per
    channel: each adds its own random delay, so the gap wanders by minutes."""
    offs = []
    for t in a:
        o = min(b, key=lambda u: abs(u - t)) - t
        offs.append(o if abs(o) < period / 2 else None)
    steps = [abs(y - x) for x, y in zip(offs, offs[1:]) if x is not None and y is not None]
    return statistics.median(steps) if len(steps) >= 3 else None


def _stable_offset(ca: Cadence, cb: Cadence, max_jitter: float) -> float | None:
    """If B consistently posts a fixed time after A, return that gap in seconds."""
    if abs(ca.period - cb.period) / max(ca.period, cb.period) > 0.1:
        return None
    offs = []
    for t in ca.times:
        nxt = next((u for u in cb.times if u > t), None)
        if nxt is not None and nxt - t < ca.period:
            offs.append(nxt - t)
    if len(offs) < 4:
        return None
    if statistics.pstdev(offs) > max_jitter * ca.period:
        return None
    return statistics.mean(offs)
