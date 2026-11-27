"""Dry run of the cloud reply desk on the real inbox, from the PC. Read-only, zero LLM tokens.

    python tools/cloud_dryrun.py [--days 14] [--now 2026-11-26T18:00]

Reads the inbox threads of the last --days days with the PC's Gmail login, keeps the outreach threads (one of our
messages carries our List-Unsubscribe header, exactly the cloud's test), and runs them through
cloud/apps-script/Core.js in node: per thread what the cloud would do (offer / confirm / needs_you / release /
skip), the slots and the draft text. Creates no draft, no hold, no label, no ping. With the calendar scope it
also reads both calendars and the holds; without it the slots are computed on an empty calendar and it says so.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import shutil
import subprocess
import sys

import gmail_draft
import replies
import tenant

DRYRUN_JS = tenant.ROOT / "cloud" / "apps-script" / "test" / "dryrun.js"
DE_MARKERS = ["Kein Interesse? Antworten Sie", "eine studentische Beratung"]
HEADERS = ["auto-submitted", "x-autoreply", "x-autorespond", "precedence", "x-failed-recipients"]


def threads(gm, me: str, days: int) -> list[dict]:
    users = gm.users()
    ids, token = [], None
    while True:
        kw = {"userId": "me", "q": f"in:inbox newer_than:{days}d", "maxResults": 100}
        if token:
            kw["pageToken"] = token
        res = users.threads().list(**kw).execute()
        ids += [t["id"] for t in res.get("threads") or []]
        token = res.get("nextPageToken")
        if not token or len(ids) >= 100:
            break
    out = []
    for tid in ids[:100]:
        th = users.threads().get(userId="me", id=tid, format="full").execute()
        msgs = []
        for m in th.get("messages") or []:
            frm = gmail_draft.header(m, "From")
            mine = me in frm.lower()
            sent = dt.datetime.fromtimestamp(int(m.get("internalDate", 0)) / 1000).isoformat(timespec="minutes")
            msgs.append({"id": m["id"], "from": frm, "subject": gmail_draft.header(m, "Subject"), "date": sent,
                         "body": gmail_draft._text_of(m.get("payload") or {}) or m.get("snippet", ""),
                         "mine": mine, "draft": "DRAFT" in (m.get("labelIds") or []),
                         "unsub": me in gmail_draft.header(m, "List-Unsubscribe").lower(),
                         "headers": {h: gmail_draft.header(m, h) for h in HEADERS}})
        if not any(x["mine"] and x["unsub"] and not x["draft"] for x in msgs):
            continue
        de = any(x["mine"] and any(k in x["body"] for k in DE_MARKERS) for x in msgs)
        out.append({"id": tid, "lang": "de" if de else "en", "messages": msgs})
    return out


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--days", type=int, default=14)
    ap.add_argument("--now", help="pretend it is this time (naive, Europe/Amsterdam)")
    a = ap.parse_args()
    node = shutil.which("node")
    if not node:
        sys.exit("node is not installed")
    gm = replies._gmail()
    me = replies._me()
    now = dt.datetime.fromisoformat(a.now) if a.now else dt.datetime.now().replace(second=0, microsecond=0)
    cal = replies._calendar_or_none()
    events, holds, note = [], [], "calendar NOT checked (no calendar scope yet): slots assume an empty calendar"
    if cal is not None:
        rules = replies.parse_rules()
        end = dt.datetime.combine(dt.date.fromisoformat(rules["last_day"]) + dt.timedelta(days=1), dt.time())
        events, notes, errors = replies.read_calendars(cal, now, end)
        holds = [dict(h, heldAt=h.get("held_at")) for h in replies.list_holds(cal)]
        note = "calendars: " + "; ".join(notes + errors)
    ths = threads(gm, me, a.days)
    payload = {"now": now.isoformat(timespec="minutes"), "events": events, "holds": holds, "threads": ths}
    res = subprocess.run([node, str(DRYRUN_JS)], input=json.dumps(payload), capture_output=True, text=True,
                         encoding="utf-8")
    if res.returncode:
        sys.exit(res.stderr)
    rows = json.loads(res.stdout)
    print(f"cloud dry run at {payload['now']}: {len(ths)} outreach threads in the inbox ({note})\n")
    for r in rows:
        if r["action"] == "skip":
            continue
        print(f"{r['action'].upper():9} {r['org']}  thread {r['thread']}  ({r['why']})")
        if r["text"]:
            print(f"          they wrote: \"{r['text']}\"")
        if r.get("slots"):
            print(f"          slots: {' / '.join(r['slots'])}")
        if r.get("draft"):
            print("          draft:\n            " + r["draft"].rstrip().replace("\n", "\n            "))
        print()
    skipped = [r for r in rows if r["action"] == "skip"]
    print(f"{len(skipped)} skipped: " + "; ".join(f"{r['org'] or r['thread']} ({r['why']})" for r in skipped))


if __name__ == "__main__":
    main()
