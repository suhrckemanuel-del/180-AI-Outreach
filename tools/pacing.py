"""How many emails a day and a tick may send. Pure arithmetic over limits.yaml, the sent log and the pipeline;
never sends. Zero LLM tokens. Used by send.py (the cap it enforces) and tick.py (its --max per slot), so
tick.py can size a slot without importing send.py.

limits.yaml keys:
    ramp_by_date     {YYYY-MM-DD: cap}: from that date on, that many emails a day. A step up is taken only
                     while the bounce rate over the last 100 sends is below step_up_max_bounce_rate;
                     otherwise the cap stays at the last step taken. Before the first date, ramp_per_week.
    ramp_per_week    [cap week 1, week 2, ...] counted from the first real send (the old ramp, the fallback)
    step_up_max_bounce_rate   default 0.02
    tick_max         optional ceiling per tick; without it a tick sends ceil(remaining cap / passes left)
"""

from __future__ import annotations

import datetime as dt
import math

import tenant


def as_date(v):
    if v is None or isinstance(v, dt.date) and not isinstance(v, dt.datetime):
        return v
    return dt.date.fromisoformat(str(v)[:10])


def sent_rows() -> list[list[str]]:
    if not tenant.SENT_LOG.exists():
        return []
    return [ln.split("\t") for ln in tenant.SENT_LOG.read_text(encoding="utf-8").splitlines() if ln.strip()]


def recent_bounce_rate(pipeline: dict | None = None, last: int = 100) -> float:
    p = pipeline if pipeline is not None else (tenant.load(tenant.PIPELINE, {}) or {})
    touches = sorted((t for o in p.get("orgs", []) for t in o.get("touches", []) if t.get("sent")),
                     key=lambda t: str(t["sent"]))[-last:]
    return sum(1 for t in touches if t.get("status") == "bounced") / len(touches) if touches else 0.0


def step_cap(today: dt.date, steps: dict, bounce_rate: float, max_rate: float) -> tuple[int | None, str]:
    """(cap, note) from ramp_by_date. None when today is before the first step. Pure."""
    taken = sorted((as_date(d), int(c)) for d, c in (steps or {}).items() if as_date(d) <= today)
    if not taken:
        return None, ""
    cap = taken[0][1]
    for d, c in taken[1:]:
        if c > cap and bounce_rate >= max_rate:
            return cap, (f"step to {c} from {d} held: bounce rate {bounce_rate:.1%} over the last 100 sends "
                         f"is not below {max_rate:.0%}")
        cap = c
    return cap, ""


def daily_cap(today: dt.date) -> tuple[int, int]:
    """(cap, week number). Weeks count from the first real send, so the old ramp never skips."""
    cap, _, week = cap_and_note(today)
    return cap, week


def cap_and_note(today: dt.date) -> tuple[int, str, int]:
    lim = tenant.limits()
    rows = sent_rows()
    first = as_date(rows[0][0]) if rows else today
    week = max(0, (today - first).days // 7)
    if lim.get("ramp_by_date"):
        cap, note = step_cap(today, lim["ramp_by_date"], recent_bounce_rate(),
                             float(lim.get("step_up_max_bounce_rate", 0.02)))
        if cap is not None:
            return cap, note, week + 1
    ramp = lim.get("ramp_per_week") or [10]
    return ramp[min(week, len(ramp) - 1)], "", week + 1


def tick_max(hm: str, todays_slots: list[str], cap: int, sent_today: int, ceiling: int | None = None) -> int:
    """Sends for this pass: what is left of today's cap, spread over this pass and the slots still ahead.
    A missed slot behind this one is not counted: it only runs if another pass comes. Pure."""
    left = 1 + sum(1 for s in todays_slots if s > hm)
    n = math.ceil(max(0, cap - sent_today) / left)
    return min(n, int(ceiling)) if ceiling else n
