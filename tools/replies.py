"""Reply desk: answer human replies in their own thread, and only what Manuel approved in chat. Zero LLM tokens.

The session writes the answer; this file decides whether it may go. Every rule below is code, checked again
right before anything leaves the mailbox:

    python tools/replies.py list [--json]
        Human replies not yet answered: one row per outreach thread whose newest message is theirs.
        Shows the sender, a first name, their newest message (quote stripped) and the draft/approval state.
        A plain decline, an opt-out, a bounce or an auto-reply is never listed (nothing to answer).
        A draft the cloud desk (cloud/apps-script) left in the thread is taken over here: its text is shown,
        hashed and linted like our own, with the slots it holds and, after they picked one, the invite ready
        to book. The numbered list is saved (state/reply-list.yaml) so "send 1" / "book 1" means what he saw.
    python tools/replies.py slots [--days 4] [--n 6]     (--days counts working days from tomorrow)
        Free 30-minute call starts from tenant.yaml call_availability.rules, minus busy events on the sending
        account's calendar when the login has the calendar scope (else it says the calendar was not checked).
    python tools/replies.py slots --earliest N
        The N soonest free slots on the 180DC calendar AND the calendars in private/calendars.private.yaml
        (busy_calendars), holds included: never sooner than min_working_hours working hours from now, never
        after last_day, at most max_per_day a day, a morning and an afternoon when possible. Same rules as the
        cloud (cloud/fixtures/slots.json holds the cases both must pass).
    python tools/replies.py hold --thread T --slots ISO,ISO,...   /   release --thread T
        Hold events ("Hold: <org>", tentative, busy) on the 180DC calendar for slots offered by hand, so the
        cloud never offers them again; release deletes a thread's holds.
    python tools/replies.py status
        One line: replies waiting, drafts waiting for approval, holds open, calls booked this week. Saved to
        state/reply-status.txt, which tools/report.py shows.
    python tools/replies.py draft --thread T --file F
        Gmail draft in thread T, to the sender of their newest message, same subject, In-Reply-To and
        References set. Lints F (no dash, no slot, no banned phrase, only usable claims, only the booking link).
        A new draft for the same thread replaces the old one and voids its approval.
    python tools/replies.py approve --thread T --said "Manuel's words" [--invite ISO]
    python tools/replies.py approve --n N --said "send N" | "book N" [--book]
        Records Manuel's approval of the CURRENT draft (its id and a hash of its text) in
        state/reply-approvals.yaml, valid APPROVAL_HOURS. Run only after Manuel named this reply in chat in
        this session. --invite also approves a calendar invite at that time. --n takes reply N of the last
        `list`, refused when that draft changed since; --book also approves the invite the list showed.
    python tools/replies.py send --thread T [--dry-run]
        Sends the approved draft. Refuses unless: an approval exists, is fresh and matches the draft id and
        text in Gmail; the draft sits in thread T and goes only to a sender of that thread (no Cc/Bcc); the
        thread is an outreach thread with a human reply; the newest reply is not a decline or opt-out; the
        organisation is not suppressed. One approval sends once. Logs to state/replies.log.
    python tools/replies.py invite --thread T --when ISO [--minutes 30] [--dry-run]
        Google Calendar event with a Meet link on the sending account, attendee = the thread's sender.
        Needs an approval with the same --invite time and the calendar scope. Refused when anything but this
        thread's own hold is busy then, on any calendar. Releases the thread's holds, sets the outcome to call
        and writes the call brief (tools/call_brief.py, tenants/<t>/calls/, never committed).

Nothing here is ever run by the scheduler. `send` and `invite` are the session's, after Manuel's approval.
The cloud desk drafts and holds but never sends; this file is still the only way a reply leaves.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import json
import re
import sys
from email.message import EmailMessage
from pathlib import Path

import gmail_draft
import lint_email
import tenant

DRAFTS = tenant.STATE / "reply-drafts.yaml"
APPROVALS = tenant.STATE / "reply-approvals.yaml"
LOG = tenant.STATE / "replies.log"
LISTED = tenant.STATE / "reply-list.yaml"      # the numbered list Manuel last saw, for "send 1" / "book 1"
STATUS = tenant.STATE / "reply-status.txt"
CAL_PRIVATE = tenant.PRIVATE / "calendars.private.yaml"   # busy_calendars: [Manuel's personal calendar ID]
HOLD_KEY = "outreachHold"                      # private extended property on hold events (same as Main.js)
HOLD_HOURS = 48
NO_CALLS = re.compile(r"\bno calls?\b", re.I)
APPROVAL_HOURS = 12
CALENDAR_SCOPE = "https://www.googleapis.com/auth/calendar.events"  # same as google_auth.CALENDAR_SCOPE
ADDR = re.compile(r"[\w.+'-]+@[\w-]+(?:\.[\w-]+)+")
DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


class Refused(Exception):
    pass


# ---------- Gmail access (the self-test swaps _gmail and _calendar for stubs) ----------

def _gmail():
    gm = gmail_draft.service()
    gmail_draft.assert_sender(gm)
    return gm


def _scopes() -> list[str]:
    import google_auth
    return google_auth.token_info().get("scopes") or []


def _calendar():
    if CALENDAR_SCOPE not in _scopes():
        raise Refused("the Google login has no calendar scope: run `python tools/gmail_draft.py auth` once "
                      "more (it asks for the calendar since 2026-11-25)")
    import google_auth
    from googleapiclient.discovery import build
    return build("calendar", "v3", credentials=google_auth.load_credentials(), cache_discovery=False)


def _me() -> str:
    return str(tenant.config().get("sender", {}).get("address", "")).lower()


# ---------- pipeline side ----------

def outreach_threads() -> dict[str, dict]:
    """thread id -> {org, touch, contact} for every touch someone replied to. Only these threads are answered."""
    p = tenant.load(tenant.PIPELINE, {}) or {}
    out = {}
    for org in p.get("orgs", []):
        for t in org.get("touches", []):
            th = t.get("gmail_thread_id")
            if th and t.get("status") == "replied" and th not in out:
                out[th] = {"org": org, "touch": t}
    return out


def suppressed_reason(org: dict) -> str | None:
    supp = tenant.load(tenant.SUPPRESSION, {}) or {}
    if org.get("status") == "opted_out":
        return "the organisation opted out"
    if org.get("domain") in (supp.get("domains") or {}):
        return "the organisation is on the suppression list"
    return None


# ---------- thread reading ----------

def addr_of(value: str) -> str:
    m = ADDR.search(value or "")
    return m.group(0).lower() if m else ""


def first_name(from_header: str) -> str:
    name = re.sub(r"<[^>]*>", "", from_header or "").strip().strip('"').strip()
    if not name or "@" in name:
        return ""
    if "," in name:  # "Jansen, Elin"
        name = name.split(",", 1)[1].strip()
    return name.split()[0].capitalize()


# Quote headers gmail_draft.strip_quote misses: Outlook's "-----Oorspronkelijk bericht-----" / "Van:" block and
# Gmail's Dutch or German "Op wo 25 nov 2026 om 12:18 schreef Name <addr>:" (the name sits between verb and colon).
QUOTE_MORE = re.compile(r"-{2,}\s*(oorspronkelijk bericht|original message|urspr(ü|ue)ngliche nachricht)|"
                        r"^[^\n]*(bericht|message|nachricht)\s*-{3,}|"  # Outlook's plain part can lose the first word
                        r"^\s*(van|von|from):\s.+$|"
                        r"^\s*(op|on|am|le)\s.{5,120}(schreef|wrote|schrieb|a écrit)\b[^\n]*:\s*$", re.I | re.M)
# A decline that still invites an answer ("no budget; if you are still interested, I'll read it") stays open.
STILL_OPEN = re.compile(r"als er (nog )?(wel )?interesse|lees ik (het )?graag|if (you are|you're) still interested|"
                        r"let me know if|happy to hear|falls (sie )?(noch |weiterhin )?interesse|"
                        r"h(ö|oe)re (gerne|gern) von", re.I)


def body_text(message: dict) -> str:
    raw = gmail_draft._text_of(message.get("payload") or {}) or (message.get("snippet") or "")
    m = QUOTE_MORE.search(raw)
    text = gmail_draft.strip_quote(" " + (raw[: m.start()] if m else raw))
    return re.sub(r"\n\s*\n(\s*\n)+", "\n\n", text).strip()


def real_messages(thread: dict) -> list[dict]:
    """The thread's messages without drafts (Gmail lists our unsent drafts inside the thread)."""
    return [m for m in thread.get("messages") or [] if "DRAFT" not in (m.get("labelIds") or [])]


def state_of(thread: dict, me: str) -> tuple[str, dict | None, str]:
    """(state, message to answer, text). state: open | answered | decline | opt_out | bounce | auto | empty.

    Walks back from the newest message: our own message means answered; an auto-reply or receipt is
    skipped (it never needs an answer and must not hide the human one before it); the first other
    message decides."""
    for m in reversed(real_messages(thread)):
        if me and me in gmail_draft.header(m, "From").lower():
            return "answered", None, ""
        kind = gmail_draft.classify(m, me)
        if kind in (gmail_draft.AUTO, gmail_draft.ACK):
            continue
        text = body_text(m)
        if kind == gmail_draft.OPT_OUT:
            return "opt_out", m, text
        if kind == gmail_draft.BOUNCE:
            return "bounce", m, text
        if gmail_draft.is_decline(text) and not STILL_OPEN.search(text):
            return "decline", m, text
        return "open", m, text
    return "empty", None, ""


def senders(thread: dict, me: str) -> set[str]:
    return {a for a in (addr_of(gmail_draft.header(m, "From")) for m in real_messages(thread)) if a and a != me}


def get_thread(gm, thread_id: str) -> dict:
    return gm.users().threads().get(userId="me", id=thread_id, format="full").execute()


# ---------- reply lint ----------

def lint_reply(raw: str) -> tuple[list[str], str]:
    """(errors, clean text). The cold-email lint minus the word count, question and [src:] rules."""
    errors = []
    claims = re.findall(r"\[claim:([A-Za-z0-9-]+)\]", raw)
    led = lint_email.ledger()
    for cid in claims:
        if cid not in led:
            errors.append(f"unknown claim {cid}")
        elif not led[cid].get("usable"):
            errors.append(f"claim {cid} is not usable")
    clean = re.sub(r"\s*\[(claim|src):[^\]]+\]", "", raw)
    clean = re.sub(r"[ \t]+\n", "\n", clean).strip() + "\n"
    low = clean.lower()
    if not clean.strip():
        errors.append("empty reply")
    if lint_email.SLOT.search(clean):
        errors.append(f"unfilled template slot: {lint_email.SLOT.search(clean).group(0)}")
    if re.search(r"[—–]", clean):
        errors.append("em/en dash: use a comma or a full stop")
    for phrase in lint_email.BANNED:
        if phrase in low:
            errors.append(f"banned phrase: '{phrase}'")
    if re.search(r"(?im)^\s*--\s*$|not relevant\? reply", clean):
        errors.append("footer written into the body: replies.py adds the signature")
    if re.search(r"(?im)^\s*(subject|betreff):", clean):
        errors.append("a reply keeps the thread's subject: remove the Subject line")
    booking = str(tenant.config().get("booking_link") or "")
    for url in re.findall(r"https?://\S+", clean):
        if not (booking and url.rstrip(".,)").startswith(booking)):
            errors.append(f"link other than the booking link: {url}")
    if re.search(r"\b\d+\s?%", low):
        errors.append("usage or time-saving number: never in outreach")
    return errors, clean


def signature() -> str:
    s = tenant.config().get("sender", {})
    return f"--\n{s.get('name', '')}, {s.get('role', '')}\n{s.get('organisation', '')}\n"


def norm(text: str) -> str:
    return "\n".join(ln.rstrip() for ln in (text or "").replace("\r\n", "\n").strip().splitlines())


def digest(text: str) -> str:
    return hashlib.sha256(norm(text).encode("utf-8")).hexdigest()[:16]


# ---------- state files ----------

def load(path: Path) -> dict:
    return tenant.load(path, {}) or {}


def log(*fields: str) -> None:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as fh:
        fh.write("\t".join([dt.datetime.now().isoformat(timespec="seconds"), *fields]) + "\n")


# ---------- commands ----------

def gmail_drafts_in(gm, thread_id: str) -> list[str]:
    """IDs of the Gmail drafts sitting in this thread (ours or the cloud desk's)."""
    out, token = [], None
    while True:
        kw = {"userId": "me", "maxResults": 100}
        if token:
            kw["pageToken"] = token
        res = gm.users().drafts().list(**kw).execute() or {}
        out += [d["id"] for d in res.get("drafts") or [] if (d.get("message") or {}).get("threadId") == thread_id]
        token = res.get("nextPageToken")
        if not token:
            return out


def draft_body(text: str) -> str:
    """A draft's text without the signature replies.py and the cloud add."""
    return norm(text).split("\n--\n")[0].strip() + "\n"


def adopt(gm, thread_id: str, ref: dict, cal=None) -> dict | None:
    """The draft record for this thread, taking over a draft we did not make (the cloud desk's): its id, its
    recipient and a hash of its text from Gmail, linted like our own. None when the thread has no draft."""
    drafts = load(DRAFTS)
    rec = drafts.get(thread_id)
    ids = gmail_drafts_in(gm, thread_id)
    if not ids:
        if rec:  # sent or deleted by hand
            drafts.pop(thread_id)
            tenant.save(DRAFTS, drafts)
        return None
    if not (rec and rec.get("draft_id") in ids):
        g = gm.users().drafts().get(userId="me", id=ids[0], format="full").execute()
        msg = g.get("message") or {}
        text = gmail_draft._text_of(msg.get("payload") or {})
        errors, _ = lint_reply(draft_body(text))
        rec = {"draft_id": ids[0], "to": addr_of(gmail_draft.header(msg, "To")), "org": ref["org"]["id"],
               "touch": ref["touch"]["id"], "hash": digest(text), "created": dt.datetime.now().isoformat(timespec="seconds"),
               "source": "gmail", "lint": errors, "text": draft_body(text)}
        if len(ids) > 1:
            rec["note"] = f"{len(ids)} drafts in this thread: only {ids[0]} is used, delete the others"
        approvals = load(APPROVALS)
        if approvals.pop(thread_id, None) is not None:  # a different draft needs a new approval
            tenant.save(APPROVALS, approvals)
    if cal is not None:
        holds = list_holds(cal, thread_id)
        rec["invite"] = next((h["slot"] for h in holds if h["state"] == "picked"), None)
        if rec.get("source") == "gmail":  # a confirmation offers nothing; an offer offers what it holds
            rec["offers"] = [] if rec["invite"] else [h["slot"] for h in holds if h["state"] == "offered"]
    drafts[thread_id] = rec
    tenant.save(DRAFTS, drafts)
    return rec


def rows(gm, states=("open",), cal=None) -> list[dict]:
    """Every unanswered human reply (state open), oldest first; pass states=("open", "decline") for declines too."""
    me = _me()
    approvals = load(APPROVALS)
    out = []
    for th_id, ref in outreach_threads().items():
        th = get_thread(gm, th_id)
        state, m, text = state_of(th, me)
        if state not in states:
            continue
        frm = gmail_draft.header(m, "From")
        d = (adopt(gm, th_id, ref, cal) if state == "open" else None) or {}
        a = approvals.get(th_id) or {}
        out.append({
            "state": state, "thread": th_id, "org": ref["org"]["id"], "org_name": ref["org"].get("name", ""),
            "lang": ref["org"].get("lang", "en"), "touch": ref["touch"]["id"],
            "from": frm, "to": addr_of(frm), "first_name": first_name(frm),
            "cc": gmail_draft.header(m, "Cc"), "date": gmail_draft.header(m, "Date"),
            "subject": gmail_draft.header(real_messages(th)[0], "Subject"),
            "text": text[:2000],
            "draft": d.get("draft_id"), "approved": bool(a and d and a.get("draft_id") == d.get("draft_id")),
            "draft_hash": d.get("hash"), "draft_text": d.get("text"), "draft_source": d.get("source", "desk"),
            "lint": d.get("lint") or [], "offers": d.get("offers") or [], "invite": d.get("invite"),
            "note": d.get("note"), "internal_date": int(m.get("internalDate") or 0),
        })
    out.sort(key=lambda r: r["internal_date"])
    return out


def _short(slot: str) -> str:
    return dt.datetime.fromisoformat(slot).strftime("%a %d %b %H:%M")


def save_listing(found: list[dict]) -> None:
    """The numbered list Manuel is about to see: "send 2" later means this thread and this draft text."""
    tenant.save(LISTED, {"at": dt.datetime.now().isoformat(timespec="seconds"), "items": {
        i: {"thread": r["thread"], "org": r["org"], "draft_id": r["draft"], "hash": r["draft_hash"], "invite": r["invite"]}
        for i, r in enumerate(found, 1)}})


def cmd_list(a) -> int:
    cal = _calendar_or_none()
    allr = rows(_gmail(), states=("open", "decline"), cal=cal)
    found = [r for r in allr if r["state"] == "open"]
    week_ago = (dt.datetime.now() - dt.timedelta(days=7)).timestamp() * 1000
    declines = [r for r in allr if r["state"] == "decline" and r["internal_date"] >= week_ago]
    save_listing(found)
    if a.json:
        print(json.dumps(found, ensure_ascii=False, indent=1))
        return 0
    if not found:
        print("no unanswered human replies")
    for i, r in enumerate(found, 1):
        state = "approved" if r["approved"] else (("draft ready" + (" (cloud)" if r["draft_source"] == "gmail" else ""))
                                                  if r["draft"] else "no draft")
        print(f"[{i}] {r['org_name']} ({r['org']}, {r['lang']})  thread {r['thread']}  {state}")
        print(f"    from {r['from']}  first name: {r['first_name'] or '?'}  date {r['date']}")
        if r["cc"]:
            print(f"    cc {r['cc']} (the answer goes to the sender only)")
        print("    " + r["text"].replace("\n", "\n    "))
        if r["draft"] and r["draft_text"]:
            print("    --- draft in the thread ---")
            print("    " + r["draft_text"].rstrip().replace("\n", "\n    "))
        if r["lint"]:
            print(f"    LINT: {'; '.join(r['lint'])} (redraft before approving)")
        if r["note"]:
            print(f"    note: {r['note']}")
        if r["offers"]:
            print(f"    holds: {' / '.join(_short(s) for s in r['offers'])}")
        if r["invite"]:
            print(f"    invite ready: {_short(r['invite'])}, {parse_rules()['minutes']} min, Google Meet  ->  \"book {i}\"")
        elif r["draft"] and not r["lint"]:
            print(f"    ->  \"send {i}\"")
    if cal is None:
        print("(calendar not readable: holds and prepared invites are not shown)")
    print(f"{len(found)} unanswered")
    for r in declines:
        print(f"decline, not answered: {r['org_name']} ({r['org']}): {' '.join(r['text'].split())[:140]}")
    return 0


def rules_from(r: dict) -> dict:
    """tenant.yaml call_availability.rules (or a fixture's rules) with defaults filled in."""
    return {"days": r.get("days") or DAYS[:5], "start": r.get("start", "08:00"), "end": r.get("end", "20:00"),
            "avoid": r.get("avoid") or [], "starts": r.get("preferred_starts") or ["10:00", "14:00", "15:30"],
            "minutes": int(r.get("minutes", 30)), "last_day": str(r.get("last_day") or ""),
            "timezone": r.get("timezone") or "Europe/Amsterdam",
            "min_working_hours": float(r.get("min_working_hours", 4)), "max_per_day": int(r.get("max_per_day", 2)),
            "same_day_gap_minutes": int(r.get("same_day_gap_minutes", 0)),
            "buffer_minutes": int(r.get("buffer_minutes", 0)),
            "afternoon_from": r.get("afternoon_from", "12:00"), "offer_slots": int(r.get("offer_slots", 3))}


def parse_rules() -> dict:
    return rules_from((tenant.config().get("call_availability") or {}).get("rules") or {})


def candidate_slots(today: dt.date, days: int, rules: dict) -> list[dt.datetime]:
    """Preferred starts on the next `days` allowed (working) days from tomorrow, outside the avoid windows. Pure."""
    out, d, seen = [], today, 0
    while seen < days:
        d += dt.timedelta(days=1)
        if DAYS[d.weekday()] not in rules["days"]:
            continue
        seen += 1
        for hm in rules["starts"]:
            start = dt.datetime.combine(d, dt.time.fromisoformat(hm))
            end = start + dt.timedelta(minutes=rules["minutes"])
            if not (rules["start"] <= start.strftime("%H:%M") and end.strftime("%H:%M") <= rules["end"]):
                continue
            clash = any(w.get("day") == DAYS[d.weekday()] and start.strftime("%H:%M") < w["to"]
                        and w["from"] < end.strftime("%H:%M") for w in rules["avoid"])
            if not clash:
                out.append(start)
    return out


def busy_windows(cal, start: dt.datetime, end: dt.datetime) -> list[tuple[dt.datetime, dt.datetime]]:
    tz = _tz()  # slot strings are wall time in the rules timezone, not the machine's
    res = cal.events().list(calendarId="primary", timeMin=start.replace(tzinfo=tz).isoformat(),
                            timeMax=end.replace(tzinfo=tz).isoformat(), singleEvents=True,
                            orderBy="startTime", maxResults=250).execute()
    out = []
    for e in res.get("items", []):
        if e.get("transparency") == "transparent" or "dateTime" not in (e.get("start") or {}):
            continue
        if any(x.get("self") and x.get("responseStatus") == "declined" for x in e.get("attendees") or []):
            continue
        s = dt.datetime.fromisoformat(e["start"]["dateTime"]).astimezone(tz).replace(tzinfo=None)
        f = dt.datetime.fromisoformat(e["end"]["dateTime"]).astimezone(tz).replace(tzinfo=None)
        out.append((s, f))
    return out


def free_slots(today: dt.date, days: int, busy) -> list[dt.datetime]:
    rules = parse_rules()
    mins = dt.timedelta(minutes=rules["minutes"])
    return [s for s in candidate_slots(today, days, rules) if not any(b0 < s + mins and s < b1 for b0, b1 in busy)]


# ---------- earliest-first slots on both calendars (the same rules as cloud/apps-script/Core.js) ----------

def _hm(t: dt.datetime) -> str:
    return t.strftime("%H:%M")


def day_candidates(now: dt.datetime, rules: dict) -> list[dt.datetime]:
    """Preferred starts from today until last_day, outside the avoid windows. Pure."""
    last = dt.date.fromisoformat(rules["last_day"]) if rules["last_day"] else now.date() + dt.timedelta(days=30)
    out, d = [], now.date()
    while d <= last:
        wd = DAYS[d.weekday()]
        if wd in rules["days"]:
            for hm in sorted(rules["starts"]):
                s = dt.datetime.combine(d, dt.time.fromisoformat(hm))
                e = s + dt.timedelta(minutes=rules["minutes"])
                if hm < rules["start"] or e.date() != d or _hm(e) > rules["end"]:
                    continue
                if not any(w.get("day") == wd and hm < w["to"] and w["from"] < _hm(e) for w in rules["avoid"]):
                    out.append(s)
        d += dt.timedelta(days=1)
    return out


def working_hours_from(now: dt.datetime, rules: dict, hours: float) -> dt.datetime:
    """The moment `hours` working hours (allowed days, start-end) after now."""
    left, t = dt.timedelta(hours=hours), now
    for _ in range(60):
        d = t.date()
        if DAYS[d.weekday()] in rules["days"]:
            start = dt.datetime.combine(d, dt.time.fromisoformat(rules["start"]))
            end = dt.datetime.combine(d, dt.time.fromisoformat(rules["end"]))
            frm = max(t, start)
            if frm < end:
                if end - frm >= left:
                    return frm + left
                left -= end - frm
        t = dt.datetime.combine(d + dt.timedelta(days=1), dt.time())
    raise ValueError("working hours never reached: check call_availability.rules")


def busy_from_events(events: list[dict]) -> list[tuple[dt.datetime, dt.datetime]]:
    """Busy means busy: every timed event blocks (tentative or marked free), except a declined or cancelled one.
    An all-day event blocks its days only when titled "no calls" (birthdays and reminders do not block)."""
    out = []
    for e in events:
        if e.get("cancelled") or e.get("declined"):
            continue
        if e.get("date"):
            if NO_CALLS.search(e.get("title") or ""):
                d0 = dt.date.fromisoformat(e["date"])
                d1 = dt.date.fromisoformat(e["end_date"]) if e.get("end_date") else d0 + dt.timedelta(days=1)
                out.append((dt.datetime.combine(d0, dt.time()), dt.datetime.combine(d1, dt.time())))
            continue
        if e.get("start") and e.get("end"):
            out.append((dt.datetime.fromisoformat(e["start"]), dt.datetime.fromisoformat(e["end"])))
    return out


def _valid_picks(picks: list[dt.datetime], rules: dict) -> bool:
    by_day: dict[dt.date, list[dt.datetime]] = {}
    for p in picks:
        by_day.setdefault(p.date(), []).append(p)
    gap = dt.timedelta(minutes=rules["same_day_gap_minutes"])
    for xs in by_day.values():
        if len(xs) > rules["max_per_day"]:
            return False
        if any(abs(a - b) < gap for i, a in enumerate(xs) for b in xs[i + 1:]):
            return False
    return True


def earliest_slots(now: dt.datetime, events: list[dict], rules: dict, n: int) -> list[dt.datetime]:
    """The n earliest free slots; mirrors Core.earliestSlots (cloud/fixtures/slots.json tests both)."""
    busy = busy_from_events(events)
    floor = working_hours_from(now, rules, rules["min_working_hours"])
    mins = dt.timedelta(minutes=rules["minutes"])
    pad = dt.timedelta(minutes=rules["buffer_minutes"])  # 15 min clear of every other event
    free = [s for s in day_candidates(now, rules)
            if s >= floor and not any(b0 < s + mins + pad and s - pad < b1 for b0, b1 in busy)]
    picks: list[dt.datetime] = []
    for s in free:
        if len(picks) >= n:
            break
        if _valid_picks(picks + [s], rules):
            picks.append(s)
    if len(picks) >= 2:
        morning = lambda s: _hm(s) < rules["afternoon_from"]  # noqa: E731
        if not (any(morning(s) for s in picks) and any(not morning(s) for s in picks)):
            want = not any(morning(s) for s in picks)
            for s in free:
                if morning(s) != want or s in picks:
                    continue
                trial = picks[:-1] + [s]
                if _valid_picks(trial, rules):
                    picks = trial
                    break
    return sorted(picks)


def _tz():
    from zoneinfo import ZoneInfo
    return ZoneInfo(parse_rules()["timezone"])


def _naive(iso: str) -> str:
    """An RFC 3339 time from the Calendar API as a naive wall-clock string in the tenant's time zone."""
    t = dt.datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(_tz())
    return t.replace(tzinfo=None).isoformat(timespec="minutes")


def _aware(naive: str | dt.datetime) -> dt.datetime:
    t = dt.datetime.fromisoformat(naive) if isinstance(naive, str) else naive
    return t if t.tzinfo else t.replace(tzinfo=_tz())


def normalize_event(e: dict) -> dict:
    s, en = e.get("start") or {}, e.get("end") or {}
    cancelled = e.get("status") == "cancelled"
    if "date" in s:
        return {"title": e.get("summary", ""), "date": s["date"], "end_date": en.get("date"), "cancelled": cancelled}
    declined = any(x.get("self") and x.get("responseStatus") == "declined" for x in e.get("attendees") or [])
    p = (e.get("extendedProperties") or {}).get("private") or {}
    return {"title": e.get("summary", ""), "start": _naive(s["dateTime"]), "end": _naive(en["dateTime"]),
            "declined": declined, "cancelled": cancelled, "hold": p if p.get(HOLD_KEY) == "1" else {}}


def busy_calendar_ids() -> list[str]:
    return [str(x).strip() for x in (tenant.load(CAL_PRIVATE, {}) or {}).get("busy_calendars") or [] if str(x).strip()]


def read_calendars(cal, start: dt.datetime, end: dt.datetime) -> tuple[list[dict], list[str], list[str]]:
    """(events, notes, errors) for the 180DC calendar and every busy_calendars calendar. A calendar shared as
    free/busy only gives busy times without titles (an all-day "no calls" there is not seen: noted)."""
    events, notes, errors = [], [], []
    t0, t1 = _aware(start).isoformat(), _aware(end).isoformat()
    for cid in ["primary"] + busy_calendar_ids():
        try:
            n, token = 0, None
            while True:
                kw = dict(calendarId=cid, timeMin=t0, timeMax=t1, singleEvents=True, maxResults=2500)
                if token:
                    kw["pageToken"] = token
                res = cal.events().list(**kw).execute()
                for e in res.get("items", []):
                    events.append(normalize_event(e))
                    n += 1
                token = res.get("nextPageToken")
                if not token:
                    break
            notes.append(f"{'180DC calendar' if cid == 'primary' else cid}: {n} events")
        except Exception as exc:  # noqa: BLE001
            try:
                fb = cal.freebusy().query(body={"timeMin": t0, "timeMax": t1, "items": [{"id": cid}]}).execute()
                c = (fb.get("calendars") or {}).get(cid) or {}
                if c.get("errors"):
                    raise RuntimeError(c["errors"][0].get("reason"))
                for b in c.get("busy") or []:
                    events.append({"title": "busy", "start": _naive(b["start"]), "end": _naive(b["end"])})
                notes.append(f"{cid}: free/busy only, an all-day 'no calls' there is NOT seen")
            except Exception as exc2:  # noqa: BLE001
                errors.append(f"{cid} not readable ({exc}; {exc2})")
    return events, notes, errors


# ---------- holds: tentative events on the 180DC calendar (shared with the cloud desk) ----------

def list_holds(cal, thread: str | None = None) -> list[dict]:
    q = [f"{HOLD_KEY}=1"] + ([f"thread={thread}"] if thread else [])
    t0 = (dt.datetime.now(_tz()) - dt.timedelta(days=2)).isoformat()
    res = cal.events().list(calendarId="primary", privateExtendedProperty=q, timeMin=t0, singleEvents=True,
                            maxResults=500).execute()
    out = []
    for e in res.get("items", []):
        p = (e.get("extendedProperties") or {}).get("private") or {}
        if e.get("status") == "cancelled" or p.get(HOLD_KEY) != "1" or (thread and p.get("thread") != thread):
            continue
        out.append({"id": e["id"], "thread": p.get("thread"), "slot": p.get("slot"), "state": p.get("state", "offered"),
                    "held_at": p.get("heldAt"), "org": p.get("org", "")})
    return sorted(out, key=lambda h: h["slot"] or "")


def create_hold(cal, thread: str, org: str, slot: str) -> dict:
    """The same hold event the cloud makes (Main.js createHold_)."""
    rules = parse_rules()
    start = _aware(slot)
    end = start + dt.timedelta(minutes=rules["minutes"])
    held = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    body = {"summary": f"Hold: {org}",
            "description": f"Call slot offered to {org} in an outreach reply. Removed automatically when the call is "
                           f"booked, when they decline, or {HOLD_HOURS} h after it was offered. Thread {thread}",
            "start": {"dateTime": start.isoformat(), "timeZone": rules["timezone"]},
            "end": {"dateTime": end.isoformat(), "timeZone": rules["timezone"]},
            "status": "tentative", "transparency": "opaque", "visibility": "private", "colorId": "8",
            "reminders": {"useDefault": False, "overrides": []},
            "extendedProperties": {"private": {HOLD_KEY: "1", "thread": thread, "slot": slot[:16], "state": "offered",
                                               "heldAt": held, "org": org}}}
    ev = cal.events().insert(calendarId="primary", body=body).execute()
    return {"id": ev.get("id"), "thread": thread, "slot": slot[:16], "state": "offered", "held_at": held, "org": org}


def release_holds(cal, thread: str) -> int:
    n = 0
    for h in list_holds(cal, thread):
        try:
            cal.events().delete(calendarId="primary", eventId=h["id"]).execute()
            n += 1
        except Exception:  # noqa: BLE001
            pass  # already gone
    return n


def _calendar_or_none():
    try:
        return _calendar()
    except Refused:
        return None


def cmd_slots(a) -> int:
    if a.earliest:
        cal = _calendar_or_none()
        now = dt.datetime.now().replace(second=0, microsecond=0)
        rules = parse_rules()
        if cal is None:
            events, note = [], "calendar NOT checked: the Google login has no calendar scope"
        else:
            last = dt.date.fromisoformat(rules["last_day"]) if rules["last_day"] else now.date() + dt.timedelta(days=30)
            events, notes, errors = read_calendars(cal, now, dt.datetime.combine(last + dt.timedelta(days=1), dt.time()))
            if errors:
                print("REFUSED: " + "; ".join(errors) + " (no slots offered from a calendar that cannot be read)")
                return 2
            note = "checked " + "; ".join(notes) + ("" if busy_calendar_ids() else
                                                     "; personal calendar NOT checked (private/calendars.private.yaml)")
        slots = earliest_slots(now, events, rules, a.earliest)
        for s in slots:
            print(s.strftime("%a %d %b %H:%M") + "   " + s.isoformat(timespec="minutes"))
        print(f"{len(slots)} earliest slots ({note}); last call day {rules['last_day'] or 'not set'}")
        return 0
    today = dt.date.today()
    try:
        cal = _calendar()
        busy = busy_windows(cal, dt.datetime.combine(today, dt.time()), dt.datetime.combine(
            today + dt.timedelta(days=a.days + 1), dt.time()))
        note = "calendar checked"
    except Refused as exc:
        busy, note = [], f"calendar NOT checked: {exc}"
    slots = free_slots(today, a.days, busy)[: a.n]
    for s in slots:
        print(s.strftime("%a %d %b %H:%M"))
    print(f"{len(slots)} slots ({note}); rules from tenant.yaml call_availability.rules")
    return 0


def compose_reply(thread: dict, m: dict, body: str) -> tuple[EmailMessage, str]:
    s = tenant.config().get("sender", {})
    msg = EmailMessage()
    to = addr_of(gmail_draft.header(m, "From"))
    msg["To"] = to
    msg["From"] = f"{s.get('name')} <{s.get('address')}>"
    subject = gmail_draft.header(real_messages(thread)[0], "Subject")
    msg["Subject"] = subject if subject.lower().startswith(("re:", "aw:")) else f"Re: {subject}"
    mid = gmail_draft.header(m, "Message-ID")
    if mid:
        msg["In-Reply-To"] = mid
        msg["References"] = (gmail_draft.header(m, "References") + " " + mid).strip()
    text = body.rstrip() + "\n\n" + signature()
    msg.set_content(text)
    return msg, text


def make_draft(gm, thread_id: str, raw: str) -> dict:
    threads = outreach_threads()
    if thread_id not in threads:
        raise Refused(f"thread {thread_id} is not an outreach thread with a human reply in the pipeline")
    ref = threads[thread_id]
    why = suppressed_reason(ref["org"])
    if why:
        raise Refused(why)
    errors, clean = lint_reply(raw)
    if errors:
        raise Refused("lint: " + "; ".join(errors))
    th = get_thread(gm, thread_id)
    state, m, _ = state_of(th, _me())
    if state != "open":
        raise Refused(f"nothing to answer in this thread ({state}); a decline or opt-out is never answered")
    msg, text = compose_reply(th, m, clean)
    drafts = load(DRAFTS)
    old = (drafts.get(thread_id) or {}).get("draft_id")
    for stale in {old} | set(gmail_drafts_in(gm, thread_id)):  # ours and any the cloud desk left: one draft per thread
        if not stale:
            continue
        try:
            gm.users().drafts().delete(userId="me", id=stale).execute()
        except Exception:
            pass  # sent or deleted by hand already
    payload = {"message": {"raw": base64.urlsafe_b64encode(msg.as_bytes()).decode(), "threadId": thread_id}}
    d = gm.users().drafts().create(userId="me", body=payload).execute()
    drafts[thread_id] = {"draft_id": d["id"], "to": addr_of(str(msg["To"])), "org": ref["org"]["id"], "touch": ref["touch"]["id"],
                         "hash": digest(text), "created": dt.datetime.now().isoformat(timespec="seconds")}
    tenant.save(DRAFTS, drafts)
    approvals = load(APPROVALS)
    if approvals.pop(thread_id, None) is not None:  # a new text needs a new approval
        tenant.save(APPROVALS, approvals)
    return drafts[thread_id]


def cmd_draft(a) -> int:
    raw = Path(a.file).read_text(encoding="utf-8")
    d = make_draft(_gmail(), a.thread, raw)
    print(f"drafted reply in thread {a.thread}: draft {d['draft_id']} to {d['to']} (not sent; "
          f"waits for Manuel's approval in chat)")
    return 0


def approve(thread_id: str, said: str, invite: str | None = None) -> dict:
    if not (said or "").strip():
        raise Refused("--said needs Manuel's own words from the chat")
    d = load(DRAFTS).get(thread_id)
    if not d and not invite:
        raise Refused(f"no reply draft for thread {thread_id}: draft it first")
    if d and d.get("lint"):
        raise Refused("the draft fails the reply lint (" + "; ".join(d["lint"]) + "): redraft it, never approve it")
    if invite:
        dt.datetime.fromisoformat(invite)  # refuses a malformed time early
    approvals = load(APPROVALS)
    approvals[thread_id] = {"draft_id": (d or {}).get("draft_id"), "hash": (d or {}).get("hash"),
                            "invite": invite, "said": said.strip()[:300],
                            "approved_at": dt.datetime.now().isoformat(timespec="seconds")}
    tenant.save(APPROVALS, approvals)
    return approvals[thread_id]


def approve_listed(n: int, said: str, book: bool = False, now: dt.datetime | None = None) -> tuple[str, dict]:
    """Approve reply N of the last `list`, only if its draft is still the one that list showed."""
    snap = load(LISTED)
    item = (snap.get("items") or {}).get(n)
    if not item:
        raise Refused(f"there is no reply {n} in the last list: run `replies.py list` and show Manuel again")
    age = (now or dt.datetime.now()) - dt.datetime.fromisoformat(snap["at"])
    if age > dt.timedelta(hours=APPROVAL_HOURS):
        raise Refused(f"the list is {age} old: run `replies.py list` and show Manuel again")
    d = load(DRAFTS).get(item["thread"]) or {}
    if not item.get("draft_id") or d.get("draft_id") != item["draft_id"] or d.get("hash") != item["hash"]:
        raise Refused(f"reply {n}'s draft changed since the list Manuel saw: list again and show him the new text")
    invite_at = None
    if book:
        invite_at = item.get("invite") or d.get("invite")
        if not invite_at:
            raise Refused(f"reply {n} has no prepared invite: they have not picked one of the held slots")
    return item["thread"], approve(item["thread"], said, invite_at)


def cmd_approve(a) -> int:
    if (a.n is None) == (a.thread is None):
        raise Refused("name the reply either by --thread or by --n (its number in the last list)")
    if a.n is not None:
        thread, rec = approve_listed(a.n, a.said, a.book)
    else:
        if a.book:
            raise Refused("--book goes with --n")
        thread, rec = a.thread, approve(a.thread, a.said, a.invite)
    what = ("reply" if rec["draft_id"] else "") + (" and invite " + rec["invite"] if rec["invite"] else "")
    print(f"approved {what.strip()} for thread {thread} (valid {APPROVAL_HOURS} h, once)")
    return 0


def check_offers(cal, thread_id: str, offers: list[str]) -> None:
    """Every slot the draft offers is still held for this thread and nothing else landed on it since."""
    if not offers:
        return
    if cal is None:
        raise Refused("this draft offers held slots, and the calendar cannot be read to check them")
    held = {h["slot"] for h in list_holds(cal, thread_id) if h["state"] in ("offered", "picked")}
    gone = [s for s in offers if s not in held]
    if gone:
        raise Refused(f"the hold on {', '.join(_short(s) for s in gone)} lapsed ({HOLD_HOURS} h): redraft with fresh slots")
    first, last = min(offers), max(offers)
    events, _, errors = read_calendars(cal, dt.datetime.fromisoformat(first) - dt.timedelta(hours=1),
                                       dt.datetime.fromisoformat(last) + dt.timedelta(hours=1))
    if errors:
        raise Refused("; ".join(errors))
    busy = busy_from_events([e for e in events if (e.get("hold") or {}).get("thread") != thread_id])
    mins = dt.timedelta(minutes=parse_rules()["minutes"])
    clash = [s for s in offers if any(b0 < dt.datetime.fromisoformat(s) + mins and dt.datetime.fromisoformat(s) < b1
                                      for b0, b1 in busy)]
    if clash:
        raise Refused(f"something was booked on {', '.join(_short(s) for s in clash)} since: redraft with fresh slots")


def fresh_approval(thread_id: str, now: dt.datetime) -> dict:
    a = load(APPROVALS).get(thread_id)
    if not a:
        raise Refused(f"thread {thread_id} has no approval: Manuel must approve this reply in chat first")
    age = now - dt.datetime.fromisoformat(a["approved_at"])
    if age > dt.timedelta(hours=APPROVAL_HOURS):
        raise Refused(f"the approval is {age} old (limit {APPROVAL_HOURS} h): ask Manuel again")
    return a


def send_checks(gm, thread_id: str, now: dt.datetime) -> tuple[dict, dict]:
    """(draft record, approval) when every rule holds, else Refused. Reads Gmail, changes nothing."""
    a = fresh_approval(thread_id, now)
    d = load(DRAFTS).get(thread_id)
    if not d or not a.get("draft_id"):
        raise Refused("the approval covers no reply draft")
    if a["draft_id"] != d["draft_id"] or a.get("hash") != d.get("hash"):
        raise Refused("the draft changed after the approval: show it to Manuel again")
    threads = outreach_threads()
    if thread_id not in threads:
        raise Refused(f"thread {thread_id} is not an outreach thread with a human reply")
    why = suppressed_reason(threads[thread_id]["org"])
    if why:
        raise Refused(why)
    th = get_thread(gm, thread_id)
    me = _me()
    state, _, _ = state_of(th, me)
    if state != "open":
        raise Refused(f"thread is {state}: nothing to send (a decline or opt-out is never answered)")
    try:
        g = gm.users().drafts().get(userId="me", id=d["draft_id"], format="full").execute()
    except Exception as exc:
        raise Refused(f"the draft is gone from Gmail ({exc}): draft again") from None
    gmsg = g.get("message") or {}
    if gmsg.get("threadId") != thread_id:
        raise Refused(f"the draft is in thread {gmsg.get('threadId')}, not {thread_id}")
    to = {addr_of(x) for x in re.split(r",", gmail_draft.header(gmsg, "To")) if addr_of(x)}
    if gmail_draft.header(gmsg, "Cc") or gmail_draft.header(gmsg, "Bcc"):
        raise Refused("the draft has Cc or Bcc: a reply goes to the sender only")
    if to != {d["to"]} or d["to"] not in senders(th, me):
        raise Refused(f"the draft goes to {sorted(to)}, which is not the sender of this thread")
    if digest(gmail_draft._text_of(gmsg.get("payload") or {})) != d["hash"]:
        raise Refused("the draft's text in Gmail differs from the approved text: show it to Manuel again")
    return d, a


def send(gm, thread_id: str, *, dry_run=False, now: dt.datetime | None = None, cal=None) -> str:
    d, _ = send_checks(gm, thread_id, now or dt.datetime.now())
    check_offers(cal, thread_id, d.get("offers") or [])
    if dry_run:
        return f"would send draft {d['draft_id']} in thread {thread_id} to {d['to']}"
    approvals = load(APPROVALS)
    rec = approvals.get(thread_id) or {}
    rec["draft_id"], rec["hash"] = None, None  # consumed before the call: a crash never sends twice
    if not rec.get("invite"):
        approvals.pop(thread_id, None)
    else:
        approvals[thread_id] = rec
    tenant.save(APPROVALS, approvals)
    res = gm.users().drafts().send(userId="me", body={"id": d["draft_id"]}).execute()
    drafts = load(DRAFTS)
    drafts.pop(thread_id, None)
    tenant.save(DRAFTS, drafts)
    log("sent", thread_id, d["org"], d["to"], res.get("id", ""))
    return f"SENT reply in thread {thread_id} to {d['to']} (message {res.get('id')})"


def cmd_send(a) -> int:
    print(send(_gmail(), a.thread, dry_run=a.dry_run, cal=_calendar_or_none()))
    return 0


def invite(gm, cal, thread_id: str, when: str, minutes: int, *, dry_run=False, now=None) -> str:
    a = fresh_approval(thread_id, now or dt.datetime.now())
    if a.get("invite") != when:
        raise Refused(f"no invite approved for {when} (approved: {a.get('invite')})")
    threads = outreach_threads()
    if thread_id not in threads:
        raise Refused(f"thread {thread_id} is not an outreach thread with a human reply")
    ref = threads[thread_id]
    why = suppressed_reason(ref["org"])
    if why:
        raise Refused(why)
    th = get_thread(gm, thread_id)
    me = _me()
    guests = senders(th, me)
    _, m, _ = state_of(th, me)
    who = addr_of(gmail_draft.header(m, "From")) if m else ""
    if not who:  # our answer is the newest message: invite the person we answered
        who = next((addr_of(gmail_draft.header(x, "From")) for x in reversed(real_messages(th))
                    if addr_of(gmail_draft.header(x, "From")) in guests), "")
    if who not in guests:
        raise Refused("no sender in this thread to invite")
    start = dt.datetime.fromisoformat(when)
    tz = _tz()  # slot strings are wall time in the rules timezone, not the machine's
    start = start if start.tzinfo else start.replace(tzinfo=tz)
    end = start + dt.timedelta(minutes=minutes)
    org = ref["org"].get("name", "")
    body = {"summary": f"{org} x 180 Degrees Consulting: {minutes}-minute call",
            "description": "Introductory call about a possible project. Google Meet link below.",
            "start": {"dateTime": start.isoformat()}, "end": {"dateTime": end.isoformat()},
            "attendees": [{"email": who}],
            "conferenceData": {"createRequest": {"requestId": f"{thread_id}-{start:%Y%m%d%H%M}",
                                                 "conferenceSolutionKey": {"type": "hangoutsMeet"}}}}
    if dry_run:
        return f"would invite {who} to '{body['summary']}' at {start.isoformat()}"
    naive_start = start.astimezone(_tz()).replace(tzinfo=None)
    events, _, errors = read_calendars(cal, naive_start - dt.timedelta(hours=1), naive_start + dt.timedelta(hours=2))
    if errors:
        raise Refused("; ".join(errors) + ": never book without checking every calendar")
    busy = busy_from_events([e for e in events if (e.get("hold") or {}).get("thread") != thread_id])
    taken = [(b0, b1) for b0, b1 in busy if b0 < naive_start + dt.timedelta(minutes=minutes) and naive_start < b1]
    if taken:
        raise Refused(f"{naive_start:%a %d %b %H:%M} is busy ({taken[0][0]:%H:%M}-{taken[0][1]:%H:%M}): never book over "
                      "an event; offer another time")
    approvals = load(APPROVALS)
    rec = approvals.get(thread_id) or {}
    rec["invite"] = None
    if not rec.get("draft_id"):
        approvals.pop(thread_id, None)
    else:
        approvals[thread_id] = rec
    tenant.save(APPROVALS, approvals)
    ev = cal.events().insert(calendarId="primary", body=body, conferenceDataVersion=1,
                             sendUpdates="all").execute()
    log("invite", thread_id, ref["org"]["id"], who, ev.get("id", ""), start.isoformat())
    set_call_outcome(ref["org"]["id"])
    released = release_holds(cal, thread_id)
    import call_brief
    their = [body_text(x) for x in real_messages(th) if me not in gmail_draft.header(x, "From").lower()]
    brief = call_brief.write(ref["org"], naive_start, their, who)
    return (f"INVITED {who} at {start:%a %d %b %H:%M}: event {ev.get('id')} {ev.get('hangoutLink', '')}".rstrip()
            + f"\n  holds released: {released}; call brief: {brief.relative_to(tenant.ROOT)}")


def set_call_outcome(org_id: str) -> None:
    import pipeline as pl
    try:
        pl.set_org(argparse.Namespace(org=org_id, status=None, outcome="call"))
    except SystemExit as exc:
        print(f"warn  outcome not recorded: {exc}")


def cmd_invite(a) -> int:
    print(invite(_gmail(), None if a.dry_run else _calendar(), a.thread, a.when, a.minutes, dry_run=a.dry_run))
    return 0


def cmd_hold(a) -> int:
    threads = outreach_threads()
    if a.thread not in threads:
        raise Refused(f"thread {a.thread} is not an outreach thread with a human reply")
    cal = _calendar()
    org = threads[a.thread]["org"]
    slots = [dt.datetime.fromisoformat(s.strip()).isoformat(timespec="minutes") for s in a.slots.split(",") if s.strip()]
    last = max(slots)
    events, _, errors = read_calendars(cal, dt.datetime.fromisoformat(min(slots)) - dt.timedelta(hours=1),
                                       dt.datetime.fromisoformat(last) + dt.timedelta(hours=1))
    if errors:
        raise Refused("; ".join(errors))
    busy = busy_from_events([e for e in events if (e.get("hold") or {}).get("thread") != a.thread])
    mins = dt.timedelta(minutes=parse_rules()["minutes"])
    for s in slots:
        t = dt.datetime.fromisoformat(s)
        if any(b0 < t + mins and t < b1 for b0, b1 in busy):
            raise Refused(f"{_short(s)} is busy: pick from `replies.py slots --earliest 3`")
    for s in slots:
        create_hold(cal, a.thread, org.get("domain") or org["id"], s)
    drafts = load(DRAFTS)
    if a.thread in drafts:
        drafts[a.thread]["offers"] = sorted(set(drafts[a.thread].get("offers") or []) | set(slots))
        tenant.save(DRAFTS, drafts)
    print(f"held {len(slots)} slot(s) for {org['id']}: {' / '.join(_short(s) for s in slots)}")
    return 0


def cmd_release(a) -> int:
    print(f"released {release_holds(_calendar(), a.thread)} hold(s) of thread {a.thread}")
    return 0


def calls_booked_this_week(today: dt.date | None = None) -> int:
    """Invites sent (replies.log) for a call in this Monday-to-Sunday week."""
    today = today or dt.date.today()
    monday = today - dt.timedelta(days=today.weekday())
    n = 0
    for line in (LOG.read_text(encoding="utf-8").splitlines() if LOG.exists() else []):
        f = line.split("\t")
        if len(f) >= 7 and f[1] == "invite":
            try:
                day = dt.datetime.fromisoformat(f[6]).date()
            except ValueError:
                continue
            n += monday <= day < monday + dt.timedelta(days=7)
    return n


def status_line(found: list[dict], holds: list[dict] | None, today: dt.date | None = None) -> str:
    waiting = sum(1 for r in found if not r["draft"])
    drafts = sum(1 for r in found if r["draft"] and not r["approved"])
    held = "?" if holds is None else len({(h["thread"], h["slot"]) for h in holds if h["state"] == "offered"})
    return (f"replies waiting {waiting}, drafts waiting for approval {drafts}, holds open {held}, "
            f"calls booked this week {calls_booked_this_week(today)}")


def cmd_status(a) -> int:
    cal = _calendar_or_none()
    found = rows(_gmail(), cal=cal)
    line = status_line(found, list_holds(cal) if cal is not None else None)
    STATUS.parent.mkdir(parents=True, exist_ok=True)
    STATUS.write_text(f"{dt.datetime.now().isoformat(timespec='minutes')}  {line}\n", encoding="utf-8")
    print(line)
    return 0


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    ls = sub.add_parser("list")
    ls.add_argument("--json", action="store_true")
    sl = sub.add_parser("slots")
    sl.add_argument("--days", type=int, default=4, help="working days ahead (calls before the break: keep it short)")
    sl.add_argument("--n", type=int, default=6)
    sl.add_argument("--earliest", type=int, help="the N soonest free slots on both calendars, holds included")
    dr = sub.add_parser("draft")
    dr.add_argument("--thread", required=True)
    dr.add_argument("--file", required=True)
    ap_ = sub.add_parser("approve")
    ap_.add_argument("--thread")
    ap_.add_argument("--n", type=int, help="reply number in the last `list`")
    ap_.add_argument("--said", required=True, help="Manuel's words from the chat")
    ap_.add_argument("--invite", help="also approve a calendar invite at this ISO time")
    ap_.add_argument("--book", action="store_true", help="with --n: also approve the invite the list showed")
    ho = sub.add_parser("hold")
    ho.add_argument("--thread", required=True)
    ho.add_argument("--slots", required=True, help="comma-separated ISO starts, e.g. 2026-12-01T10:00,2026-12-01T14:00")
    rl = sub.add_parser("release")
    rl.add_argument("--thread", required=True)
    sub.add_parser("status")
    se = sub.add_parser("send")
    se.add_argument("--thread", required=True)
    se.add_argument("--dry-run", action="store_true")
    iv = sub.add_parser("invite")
    iv.add_argument("--thread", required=True)
    iv.add_argument("--when", required=True)
    iv.add_argument("--minutes", type=int, default=30)
    iv.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    fn = {"list": cmd_list, "slots": cmd_slots, "draft": cmd_draft, "approve": cmd_approve,
          "send": cmd_send, "invite": cmd_invite, "hold": cmd_hold, "release": cmd_release,
          "status": cmd_status}[a.cmd]
    try:
        sys.exit(fn(a) or 0)
    except Refused as exc:
        print(f"REFUSED: {exc}")
        sys.exit(2)


if __name__ == "__main__":
    main()
