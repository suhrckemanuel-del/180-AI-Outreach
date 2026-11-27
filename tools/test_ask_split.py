"""Tests for tools/ask_split.py (pure parts). Run: python tools/test_ask_split.py"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ask_split as s  # noqa: E402
import lint_email  # noqa: E402
import tenant  # noqa: E402

fails = 0


def check(name, ok):
    global fails
    print(("ok    " if ok else "FAIL  ") + name)
    fails += not ok


BOOK = str(tenant.config().get("booking_link"))
EMAIL = ("Subject: Voorbeeld: a possible project with 180 Degrees Consulting\n\nDear Voorbeeld team,\n\n"
         "I lead AI at 180 Degrees Consulting Delft & Rotterdam, a student consultancy. [claim:ROLE] [claim:BR-WHO]\n\n"
         "I recently came across your work and was particularly interested in how you match volunteers to shifts. "
         "[src:https://voorbeeld.nl/over]\n\n"
         "Our projects run about four months, and our teams build automations, dashboards and websites that your team "
         "keeps. [claim:BR-PROJECT-SHAPE] A project could take shift planning off your team; if that is not the right "
         "fit, I would like to work out what is.\n\n" + s.LINK_ASK + BOOK + "\n\nKind regards,\nManuel\n")

new = s.to_reply(EMAIL, BOOK)
check("reply ask: the link ask is replaced, the booking link stays", s.LINK_ASK not in new and new.count(BOOK) == 1
      and "next week work for someone on your team?" in new)
errors, _, _ = lint_email.lint(new, followup=False, lang="en")
check("reply ask: the rewritten email passes the lint (one question, one link, word count)", errors == [])
try:
    s.to_reply(new, BOOK)
    check("reply ask: an email without the link ask is refused", False)
except s.SplitError:
    check("reply ask: an email without the link ask is refused", True)

q = [("d1", "D"), ("e1", "E"), ("d2", "D"), ("e2", "E"), ("d3", "D"), ("e3", "E")]
a = s.assign(q, {})
check("assign: alternates per arm, link first", [a[t] for t, _ in q] == ["link", "link", "reply", "reply", "link", "link"])
a2 = s.assign(q + [("d4", "D")], a)
check("assign: a new batch continues the count and never re-assigns", a2 == {"d4": "reply"})

p = {"orgs": [
    {"outcome": "call", "touches": [{"id": "d1", "arm": "D", "sent": "2026-11-27", "status": "replied"}]},
    {"touches": [{"id": "d2", "arm": "D", "sent": "2026-11-27", "status": "sent"}]},
    {"touches": [{"id": "e1", "arm": "E", "status": "ready"}]}]}
r = s.stats_rows(p, {"d1": "reply", "d2": "link", "e1": "reply"})
check("stats: counts sent, replied and calls per ask, unsent ones not at all",
      r["reply"] == {"sent": 1, "replied": 1, "call": 1} and r["link"]["sent"] == 1 and r["link"]["replied"] == 0)
print(f"{'all passed' if not fails else str(fails) + ' failed'}")
sys.exit(1 if fails else 0)
