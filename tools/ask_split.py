"""Split test of the call ask in first emails (Manuel 2026-11-26). Zero LLM tokens.

  link   (as written)  "Would someone from your team be open to a short 15-minute call before Christmas? <booking link>"
  reply  (new)         "Would a short 15-minute call next week work for someone on your team?"
                       + "You can also pick a time here: <booking link>"

Why: prospects rarely click the booking link; they answer "are you free?" by mail, which the reply desk now
answers within 10 minutes. The reply ask asks for that answer directly; the link stays as the second option.

Every second queued first email per template (D, E) gets the reply ask, so the test is balanced across both arms.
The assignment lives in state/ask-split.yaml (touch id -> link | reply); pipeline.yaml is not touched. A touch
counts once: re-running assigns only touches not in the file yet (new batches), continuing the alternation.

    python tools/ask_split.py plan            what apply would change (nothing written)
    python tools/ask_split.py apply           rewrite the draft file, re-lint, replace the Gmail draft
    python tools/ask_split.py stats           sent / replied / call booked, per ask and per template

`apply` only swaps the ask line of a touch still in status ready (never one sending or sent), then runs
`gmail_draft.py draft --touch`, which lints again and replaces the Gmail draft. The send path is unchanged.
"""

from __future__ import annotations

import argparse
import collections
import datetime as dt
import subprocess
import sys
from pathlib import Path

import tenant

ROOT = Path(__file__).resolve().parent.parent
SPLIT = tenant.STATE / "ask-split.yaml"
LINK_ASK = "Would someone from your team be open to a short 15-minute call before Christmas? "
REPLY_ASK = "Would a short 15-minute call next week work for someone on your team?\n\nYou can also pick a time here: "
LAST_SEND_DAY = dt.date(2026, 12, 11)  # "next week" after this means the Christmas week: stop assigning the reply ask


class SplitError(Exception):
    pass


def to_reply(text: str, booking: str) -> str:
    """The same email with the reply ask. Raises when the link ask is not there exactly once."""
    old = LINK_ASK + booking
    if text.count(old) != 1:
        raise SplitError("link ask not found exactly once")
    return text.replace(old, REPLY_ASK + booking, 1)


def assign(queued: list[tuple[str, str]], known: dict[str, str]) -> dict[str, str]:
    """queued: [(touch id, arm)] in pipeline order. New touches alternate per arm, link first, continuing the
    count already in `known` for that arm, so the two asks stay level as batches arrive."""
    count = collections.Counter()
    arm_of = dict(queued)
    for tid, ask in known.items():
        if tid in arm_of:
            count[(arm_of[tid], ask)] += 1
    out = {}
    for tid, arm in queued:
        if tid in known:
            continue
        ask = "reply" if count[(arm, "link")] > count[(arm, "reply")] else "link"
        out[tid] = ask
        count[(arm, ask)] += 1
    return out


def queued_firsts(p) -> list[tuple[dict, dict]]:
    return [(o, t) for o in p.get("orgs", []) for t in o.get("touches", [])
            if t.get("kind") == "first" and t.get("status") == "ready" and t.get("arm") in ("D", "E") and t.get("body")]


def load_split() -> dict[str, str]:
    return dict(tenant.load(SPLIT, {}) or {})


def plan(today: dt.date | None = None) -> tuple[dict[str, str], dict[str, str], list]:
    p = tenant.load(tenant.PIPELINE, {}) or {}
    pairs = queued_firsts(p)
    known = load_split()
    new = assign([(t["id"], t["arm"]) for _, t in pairs], known)
    if (today or dt.date.today()) > LAST_SEND_DAY:
        new = {tid: "link" for tid in new}
    return known, new, pairs


def cmd_plan(_a) -> int:
    known, new, pairs = plan()
    by = collections.Counter()
    for o, t in pairs:
        if t["id"] in new:
            by[(t["arm"], o.get("status"), new[t["id"]])] += 1
    print(f"{len(pairs)} queued first emails (D/E), {len(known)} already assigned, {len(new)} new")
    for k in sorted(by):
        print(f"  arm {k[0]}  org {k[1]:<7} {k[2]:<6} {by[k]}")
    return 0


def run(*args: str) -> tuple[int, str]:
    r = subprocess.run([sys.executable, *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    return r.returncode, (r.stdout + r.stderr).strip()


def cmd_apply(a) -> int:
    known, new, pairs = plan()
    booking = str((tenant.config() or {}).get("booking_link") or "").strip()
    by_id = {t["id"]: t for _, t in pairs}
    done = collections.Counter()
    failed = []
    for tid, ask in new.items():
        if ask == "reply":
            src = tenant.DIR / by_id[tid]["body"]
            old = src.read_text(encoding="utf-8")
            try:
                src.write_text(to_reply(old, booking), encoding="utf-8")
            except SplitError as exc:
                failed.append((tid, str(exc)))
                continue
            code, out = run("tools/gmail_draft.py", "draft", "--touch", tid)
            if code:
                src.write_text(old, encoding="utf-8")  # the Gmail draft was not replaced: keep file and draft equal
                failed.append((tid, out.splitlines()[-1][:120] if out else f"exit {code}"))
                continue
        known[tid] = ask
        tenant.save(SPLIT, known)  # after each one, so an interrupted run never loses what it did
        done[ask] += 1
    print(f"assigned: link {done['link']}, reply {done['reply']} (reply ones re-drafted in Gmail); failed {len(failed)}")
    for tid, why in failed:
        print(f"  failed {tid}: {why} (stays on the link ask, not assigned)")
    return 1 if failed else 0


def stats_rows(p, split: dict[str, str]) -> dict:
    rows = collections.defaultdict(lambda: collections.Counter())
    for o in p.get("orgs", []):
        for t in o.get("touches", []):
            ask = split.get(t.get("id"))
            if not ask or not t.get("sent"):
                continue
            replied = any(x.get("status") == "replied" for x in o.get("touches", []))
            for key in (ask, f"{ask} / arm {t.get('arm')}"):
                rows[key]["sent"] += 1
                rows[key]["replied"] += replied
                rows[key]["call"] += o.get("outcome") in ("call", "proposal", "signed")
    return rows


def cmd_stats(_a) -> int:
    rows = stats_rows(tenant.load(tenant.PIPELINE, {}) or {}, load_split())
    if not rows:
        print("nothing sent with an assigned ask yet")
        return 0
    print(f"{'ask':<18}{'sent':>6}{'replied':>9}{'call':>6}")
    for k in sorted(rows):
        r = rows[k]
        print(f"{k:<18}{r['sent']:>6}{r['replied']:>9}{r['call']:>6}")
    print("Read it as a direction only: at under ~100 sent per ask, a few replies either way is noise.")
    return 0


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("plan", "apply", "stats"):
        sub.add_parser(name)
    a = ap.parse_args()
    sys.exit({"plan": cmd_plan, "apply": cmd_apply, "stats": cmd_stats}[a.cmd](a))


if __name__ == "__main__":
    main()
