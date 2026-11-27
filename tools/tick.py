"""One scheduler pass for the send loop, and a check for sends whose outcome is unknown. Zero LLM tokens.

Borrowed from Mats Ulrich's `run.py tick` (a pass every 15 minutes that starts a batch only when a slot
is due), without his shortcuts: it never sends itself, never overrides a cap, and never retries.

    python tools/tick.py [tick] [--dry-run] [--max N]
        One pass. In order: exits if state/STOP exists; checks the weekday, last_send_date and the send
        window from limits.yaml; finds the earliest slot of today that is due and not yet run; records it
        in state/ticks.yaml BEFORE starting (a --dry-run pass records nothing), so a crash never runs a slot twice; then runs
        `python tools/send.py run --max N` as a subprocess (never imported), killed after RUN_TIMEOUT
        (below the stale-lock age; a kill sets STOP for a human). A lock file stops two passes running at once. Every pass writes one status line to state/tick-status.txt and prints it.

    python tools/tick.py settle
        Lists touches whose send outcome is unknown, for a human to check in the Sent folder: status
        `sending`, a sent touch whose draft id is missing from the sent log, a sent-log row the pipeline
        does not show as sent, and touches send.py reported as SEND FAILED. It changes nothing and never
        retries. Exit 2 when something needs checking, 0 when clean.

limits.yaml keys read (all optional except the ones send.py already uses):
    send_weekdays, send_window, last_send_date     same as send.py
    tick_slots       default ["09:00", "11:30", "14:00", "16:00"], only those inside send_window count
    tick_max         optional ceiling per slot. Without it a pass sends ceil(cap left today / passes left),
                     passes left = this one + the slots still ahead (tools/pacing.py), so the day's cap goes
                     out without a manual run; 0 left means nothing starts. send.py still enforces the cap.

send.py remains the only thing that sends, and it re-checks every rule (STOP, window, cap, approval)
before each email. Missed slots run one per pass, earliest first; nothing runs after the window ends.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pacing
import tenant

HERE = Path(__file__).resolve().parent
SEND = [sys.executable, str(HERE / "send.py")]
TICKS = tenant.STATE / "ticks.yaml"
LOCKF = tenant.STATE / "tick.lock"
STATUS = tenant.STATE / "tick-status.txt"
RUNLOG = tenant.STATE / "runs" / "tick.log"
DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
SENT_LIKE = ("sent", "replied", "bounced", "opted_out", "no_reply")
DEFAULT_SLOTS = ["09:00", "11:30", "14:00", "16:00"]
STALE_MINUTES = 180  # a lock older than this was left by a crashed pass
RUN_TIMEOUT = (STALE_MINUTES - 30) * 60  # send.py is killed before the tick lock could look stale
KEEP_DAYS = 14
FAILED_RE = re.compile(r"^SEND FAILED (\S+?):", re.M)


class Busy(Exception):
    pass


def _date(v) -> dt.date:
    return v if isinstance(v, dt.date) else dt.date.fromisoformat(str(v)[:10])


def slots(lim: dict) -> list[str]:
    start, end = lim.get("send_window", ["08:30", "16:30"])
    return sorted(s for s in (lim.get("tick_slots") or DEFAULT_SLOTS) if start <= s <= end)


def decide(now: dt.datetime, lim: dict, ticks: dict, stop_text: str | None) -> tuple[str | None, str]:
    """(slot to run or None, reason). Pure: reads nothing, writes nothing."""
    if stop_text is not None:
        return None, f"STOP present ({stop_text.strip()[:80] or 'state/STOP'}); nothing started"
    if DAYS[now.weekday()] not in lim.get("send_weekdays", DAYS[:5]):
        return None, "not a send day"
    if now.date() > _date(lim.get("last_send_date", "2999-12-31")):
        return None, "after last_send_date"
    start, end = lim.get("send_window", ["08:30", "16:30"])
    hm = now.strftime("%H:%M")
    if not start <= hm <= end:
        return None, f"outside the send window {start}-{end}"
    done = ticks.get(now.date().isoformat()) or {}
    todays = slots(lim)
    due = [s for s in todays if s <= hm and s not in done]
    if not due:
        later = [s for s in todays if s > hm]
        return None, f"no slot due (next {later[0]})" if later else "every slot of today has run"
    behind = f", {len(due) - 1} missed slot(s) behind it" if len(due) > 1 else ""
    return due[0], f"slot {due[0]} due{behind}"


def load_ticks() -> dict:
    return tenant.load(TICKS, {}) or {}


def save_ticks(ticks: dict, today: dt.date) -> None:
    cut = (today - dt.timedelta(days=KEEP_DAYS)).isoformat()
    tenant.save(TICKS, {d: v for d, v in sorted(ticks.items()) if str(d) >= cut})


@contextlib.contextmanager
def tick_lock():
    LOCKF.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(2):
        try:
            fd = os.open(LOCKF, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            break
        except FileExistsError:
            if time.time() - LOCKF.stat().st_mtime < STALE_MINUTES * 60:
                raise Busy() from None
            LOCKF.unlink(missing_ok=True)  # left by a crashed pass
    else:
        raise Busy()
    os.write(fd, f"pid {os.getpid()} since {dt.datetime.now().isoformat(timespec='seconds')}\n".encode())
    os.close(fd)
    try:
        yield
    finally:
        LOCKF.unlink(missing_ok=True)


def status(now: dt.datetime, text: str) -> str:
    line = f"{now:%Y-%m-%d %H:%M} tick: {text}"
    STATUS.parent.mkdir(parents=True, exist_ok=True)
    STATUS.write_text(line + "\n", encoding="utf-8")
    RUNLOG.parent.mkdir(parents=True, exist_ok=True)
    with RUNLOG.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")
    print(line)
    return line


def run_tick(now: dt.datetime | None = None, dry_run: bool = False, max_n: int | None = None) -> int:
    now = now or dt.datetime.now()
    lim = tenant.limits()
    try:
        with tick_lock():
            ticks = load_ticks()
            stop = tenant.STOP.read_text(encoding="utf-8") if tenant.STOP.exists() else None
            slot, reason = decide(now, lim, ticks, stop)
            if slot is None:
                status(now, reason)
                return 0
            if max_n is not None:
                n = max_n
            else:  # the cap left today, spread over this pass and the slots still ahead
                cap, _ = pacing.daily_cap(now.date())
                sent_today = sum(1 for r in pacing.sent_rows() if r[0].startswith(now.date().isoformat()))
                n = pacing.tick_max(now.strftime("%H:%M"), slots(lim), cap, sent_today, lim.get("tick_max"))
                if n == 0:
                    if not dry_run:
                        ticks.setdefault(now.date().isoformat(), {})[slot] = {
                            "started": now.isoformat(timespec="seconds"), "summary": f"daily cap {cap} reached"}
                        save_ticks(ticks, now.date())
                    status(now, f"{reason}: daily cap {cap} reached ({sent_today} sent today); nothing started")
                    return 0
            if not dry_run:  # a dry run sends nothing, so it never uses up the slot
                ticks.setdefault(now.date().isoformat(), {})[slot] = {"started": now.isoformat(timespec="seconds")}
                save_ticks(ticks, now.date())  # recorded first: a crash below never runs this slot again
            cmd = SEND + ["run", "--max", str(n)] + (["--dry-run"] if dry_run else [])
            try:
                res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                     env=os.environ.copy(), timeout=RUN_TIMEOUT)
            except subprocess.TimeoutExpired as exc:  # killed: a send may be half done, so a human looks
                killed = f"run killed by tick after {RUN_TIMEOUT // 60} min; run tick.py settle"
                tenant.STOP.write_text(f"{dt.datetime.now().isoformat(timespec='minutes')} {killed}\n",
                                       encoding="utf-8")
                (tenant.STATE / "send.run.lock").unlink(missing_ok=True)  # its holder is dead
                out = exc.stdout.decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
                res = subprocess.CompletedProcess(cmd, 1, out + "\n" + killed + "\n", "")
            out = (res.stdout or "") + (res.stderr or "")
            RUNLOG.parent.mkdir(parents=True, exist_ok=True)
            with RUNLOG.open("a", encoding="utf-8") as fh:
                fh.write(out if out.endswith("\n") or not out else out + "\n")
            lines = [ln for ln in out.splitlines() if ln.strip()]
            summary = next((ln for ln in reversed(lines) if ln.startswith("run done")), lines[-1] if lines else "")
            failed = FAILED_RE.findall(out)
            if not dry_run:
                ticks = load_ticks()
                ticks.setdefault(now.date().isoformat(), {})[slot].update(
                    finished=dt.datetime.now().isoformat(timespec="seconds"), exit=res.returncode,
                    summary=summary[:120], failed=failed)
                save_ticks(ticks, now.date())
            halt = " HALT: state/STOP is set, run settle" if tenant.STOP.exists() else ""
            status(now, f"{reason}: send.py exit {res.returncode}, {summary or 'no output'}{halt}")
            return 0 if res.returncode == 0 else 1
    except Busy:
        status(now, "another tick is running; this pass did nothing")
        return 0


# ---------- settle ----------

def settle_rows() -> list[tuple[str, str, str, str, str]]:
    """(touch id, org id, draft id, thread id, why) for every send whose outcome a human must check."""
    p = tenant.load(tenant.PIPELINE, {}) or {}
    rows = [ln.split("\t") for ln in (tenant.SENT_LOG.read_text(encoding="utf-8").splitlines()
                                      if tenant.SENT_LOG.exists() else []) if ln.strip()]
    logged_drafts = {r[6] for r in rows if len(r) > 6}
    logged_touches = {r[2]: r for r in rows if len(r) > 2}
    failed = {tid for day in load_ticks().values() for s in (day or {}).values()
              for tid in ((s or {}).get("failed") or [])}
    out, seen = [], set()
    for org in p.get("orgs", []):
        for t in org.get("touches", []):
            st, tid, draft = t.get("status"), t["id"], t.get("draft_id") or "-"
            thread = t.get("gmail_thread_id") or "-"
            why = None
            if st == "sending":
                why = "status sending: the send started and its result was never recorded"
            elif st in SENT_LIKE and t.get("sent") and t.get("draft_id") and t["draft_id"] not in logged_drafts                     and tid not in logged_touches:
                why = "pipeline says sent, but neither its draft id nor the touch is in the sent log"
            elif tid in failed and st not in SENT_LIKE:
                why = f"send.py reported SEND FAILED; status is {st}, delivery unknown"
            elif tid in logged_touches and st not in SENT_LIKE:
                why = f"in the sent log, but the pipeline says {st}"
            if why:
                out.append((tid, org.get("id", "?"), draft, thread, why))
            seen.add(tid)
    for tid, r in logged_touches.items():
        if tid not in seen:
            out.append((tid, r[1] if len(r) > 1 else "?", r[6] if len(r) > 6 else "-", "-",
                        "in the sent log, but the touch is not in the pipeline"))
    return out


def settle() -> int:
    rows = settle_rows()
    if not rows:
        print("settle: nothing to check; every send is recorded in both the pipeline and the sent log")
        return 0
    for tid, org, draft, thread, why in rows:
        print(f"{tid:30} {org:24} draft {draft:14} thread {thread:18} {why}")
    print(f"settle: {len(rows)} to check by hand in the Sent folder of the sending inbox. "
          "Nothing was retried or changed; do not re-send until each is confirmed.")
    return 2


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("cmd", nargs="?", default="tick", choices=["tick", "settle"])
    ap.add_argument("--dry-run", action="store_true", help="pass --dry-run to send.py run")
    ap.add_argument("--max", type=int, default=None, help="sends this slot (default: cap left / passes left)")
    a = ap.parse_args()
    sys.exit(settle() if a.cmd == "settle" else run_tick(dry_run=a.dry_run, max_n=a.max))


if __name__ == "__main__":
    main()
