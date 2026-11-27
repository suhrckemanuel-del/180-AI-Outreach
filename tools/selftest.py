"""Offline self-test: every sending rule against a throwaway tenant, Gmail stubbed. Zero LLM tokens.

Copies the real tenant's config to a temp folder as tenant 'selftest', fills the TODOs, and runs the
tools in-process. Nothing touches Gmail, monday or the real pipeline.

Usage:  python tools/selftest.py
"""

from __future__ import annotations

import datetime as dt
import os
import shutil
import sys
import tempfile
from argparse import Namespace
from pathlib import Path

HERE = Path(__file__).resolve().parent
REAL = HERE.parent / "tenants" / "180dc-delft-rotterdam"
TMP = Path(tempfile.mkdtemp(prefix="outreach-selftest-"))
T = TMP / "tenants" / "selftest"
shutil.copytree(REAL, T, ignore=shutil.ignore_patterns("private", "state", "drafts", "cards"))
(T / "pipeline.yaml").write_text("orgs: []\n", encoding="utf-8")  # start empty: never test on the real pipeline
os.environ["OUTREACH_ROOT"] = str(TMP)
os.environ["OUTREACH_TENANT"] = "selftest"
sys.path.insert(0, str(HERE))

import yaml  # noqa: E402

cfg = yaml.safe_load((T / "tenant.yaml").read_text(encoding="utf-8"))
cfg["sender"]["address"] = "outreach@180dc.example"
cfg["booking_link"] = "https://calendar.app.google/selftest"
cfg["registry"]["backend"] = "local"
(T / "tenant.yaml").write_text(yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True), encoding="utf-8")
lim = yaml.safe_load((T / "limits.yaml").read_text(encoding="utf-8"))
lim.update(send_window=["00:00", "23:59"], send_weekdays=["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
           last_send_date="2999-12-31", gap_seconds=[0, 0],
           tick_slots=["09:00", "11:30", "14:00", "16:00"])  # fixture: the tick tests never read the live slots
lim.pop("ramp_by_date", None)  # the ramp tests use ramp_per_week; ramp_by_date has its own tests (pacing)
(T / "limits.yaml").write_text(yaml.safe_dump(lim, sort_keys=False), encoding="utf-8")

import gmail_draft  # noqa: E402
import lint_email  # noqa: E402
import pipeline as pl  # noqa: E402
import registry  # noqa: E402
import send  # noqa: E402
import tenant  # noqa: E402

REAL_DRAFT = gmail_draft.draft  # the follow-up test below swaps it for a stub
pl._resolve_mx = lambda domain: [f"mx.{domain}"]  # no real DNS in the self-test; MX checks stub it below
PASSED, FAILED = [], []


def check(name, cond):
    (PASSED if cond else FAILED).append(name)
    print(("ok    " if cond else "FAIL  ") + name)


GOOD_B = """Subject: Two ideas for your volunteer intake

Dear Ms de Vries,

Your site says new volunteers sign up through a form and are matched by hand each week. [src:https://stichtingx.nl/vrijwilligers] Two things we could automate there:

1. match new sign-ups to open shifts and draft the confirmation email
2. fill the monthly funder report from the intake records

I lead AI at 180 Degrees Consulting Delft & Rotterdam [claim:ROLE] and recently built and demoed an automation that reads incoming reports and drafts the next step. [claim:TR-PROPERTY] We run short projects for nonprofits: audit, one automation built with you, handover.

Would a free 30-minute call be useful to go through these? https://calendar.app.google/selftest

Best regards,
Manuel
"""

FOLLOW = """Ms de Vries, one short question on my note last week: which of these takes your team the most hours, matching volunteers to shifts or the monthly funder report? A one-line answer helps us either way.

Manuel
"""

# ---------- lint ----------
e, w, clean = lint_email.lint(GOOD_B, followup=False, lang="en")
check("lint: a good arm-B email passes", not e)
check("lint: --clean strips both tag kinds", "[claim:" not in clean and "[src:" not in clean)
bad = GOOD_B.replace("Two things", "Two things — both quick?")
check("lint: em dash and a second question fail", len(lint_email.lint(bad, followup=False, lang="en")[0]) >= 2)
check("lint: unknown claim ID fails", lint_email.lint(GOOD_B.replace("TR-PROPERTY", "TR-NOPE"), followup=False, lang="en")[0])
check("lint: unusable claim fails", lint_email.lint(GOOD_B.replace("TR-PROPERTY", "BR-PAST-WORK"), followup=False, lang="en")[0])
check("lint: first email without [src:] fails",
      lint_email.lint(GOOD_B.replace(" [src:https://stichtingx.nl/vrijwilligers]", ""), followup=False, lang="en")[0])
check("lint: a second link fails", lint_email.lint(GOOD_B.replace("handover.", "handover, see https://x.org."), followup=False, lang="en")[0])
check("lint: a time-saving number fails", lint_email.lint(GOOD_B.replace("handover.", "handover, saving 20%."), followup=False, lang="en")[0])
check("lint: an unfilled template slot fails", lint_email.lint(GOOD_B.replace("Ms de Vries", "{first name}"), followup=False, lang="en")[0])
check("lint: footer in the body fails", lint_email.lint(GOOD_B + '\n--\nNot relevant? Reply "no"', followup=False, lang="en")[0])
check("lint: the follow-up passes", not lint_email.lint(FOLLOW, followup=True, lang="en")[0])
check("lint: English email with --lang de fails", lint_email.lint(GOOD_B, followup=False, lang="de")[0])

# ---------- pipeline + arms ----------
def ns(**kw):
    return Namespace(**kw)

for i, (oid, dom, tier) in enumerate([("org-a", "orga.nl", 1), ("org-b", "orgb.nl", 2), ("org-c", "orgc.de", 2)]):
    pl.add_org(ns(id=oid, name=oid.upper(), domain=f"https://www.{dom}/", city="Rotterdam",
                  country="DE" if dom.endswith(".de") else "NL", segment="nonprofit", tier=tier, card=None))
    pl.add_contact(ns(org=oid, id=f"{oid}-p1", name="P One", title="Directeur", email=f"p1@{dom}",
                      source=f"https://{dom}/team", allow_other_domain=False))
    pl.add_touch(ns(org=oid, contact=f"{oid}-p1", kind="first",
                    workflows=["matching volunteers to shifts", "the monthly funder report"]))
p = tenant.load(tenant.PIPELINE)
arms = [o["touches"][0]["arm"] for o in p["orgs"]]
check("pipeline: arms alternate A, B, A", arms == ["A", "B", "A"])
check("pipeline: German org gets lang de", p["orgs"][2]["lang"] == "de")
check("pipeline: domain normalised", p["orgs"][0]["domain"] == "orga.nl")
try:
    pl.add_contact(ns(org="org-a", id="x", name="X", title="t", email="x@other.org",
                      source="https://orga.nl/team", allow_other_domain=False))
    check("pipeline: address off the org's domain is refused", False)
except SystemExit:
    check("pipeline: address off the org's domain is refused", True)

# lawful basis and MX check on add-contact
stored = tenant.load(tenant.CONTACTS)["org-a-p1"]
check("basis: the default basis is stored next to the address, naming its source page",
      stored["basis"].startswith("legitimate interest") and "https://orga.nl/team" in stored["basis"])
pl.add_contact(ns(org="org-a", id="org-a-p2", name="P Two", title="Bestuurder", email="p2@orga.nl",
                  source="https://orga.nl/team", allow_other_domain=False, basis="consent: asked us to write"))
check("basis: --basis is stored as given", tenant.load(tenant.CONTACTS)["org-a-p2"]["basis"] == "consent: asked us to write")


def refused_with(stub, email):
    pl._resolve_mx = stub
    try:
        pl.add_contact(ns(org="org-a", id="org-a-mx", name="M", title="t", email=email,
                          source="https://orga.nl/team", allow_other_domain=True))
        return None
    except SystemExit as exc:
        return str(exc)
    finally:
        pl._resolve_mx = lambda domain: [f"mx.{domain}"]


def _dns_down(domain):
    raise pl.DnsUnreachable("LifetimeTimeout: no answer")


msg_none = refused_with(lambda d: [], "x@nomail.example")
check("mx: an address whose domain has no mail server is refused", msg_none is not None and "no mail server" in msg_none)
msg_down = refused_with(_dns_down, "x@orga.nl")
check("mx: DNS unreachable refuses with a clear message, never accepts",
      msg_down is not None and "could not reach DNS" in msg_down)
check("mx: a refused address is not stored", "org-a-mx" not in tenant.load(tenant.CONTACTS)
      and all(c["id"] != "org-a-mx" for c in tenant.load(tenant.PIPELINE)["orgs"][0]["contacts"]))
check("mx: a domain with a mail server is accepted", refused_with(lambda d: ["mx1." + d], "p3@orga.nl") is None)

# give every first touch a body and a fake Gmail draft
(T / "drafts").mkdir(exist_ok=True)
for o in p["orgs"]:
    t = o["touches"][0]
    body = GOOD_B if o["lang"] == "en" else GOOD_B  # German case is checked by lint above
    (T / t["body"]).write_text(body, encoding="utf-8")
    t.update(status="drafted", draft_id=f"d-{t['id']}", drafted=dt.date.today().isoformat())
p["orgs"][2]["lang"] = "en"  # keep the third org sendable for the loop test
tenant.save(tenant.PIPELINE, p)

# ---------- registry ----------
registry._local_put("orgb.nl", {"org": "ORG-B", "owner": "someone-else", "status": "contacted",
                                "blocked_until": (dt.date.today() + dt.timedelta(days=30)).isoformat()})
check("registry: another owner's recent contact blocks", registry.blocked_reason("orgb.nl") is not None)
check("registry: our own claim does not block", registry.blocked_reason("orga.nl") is None)
registry._local_put("orgb.nl", {"org": "ORG-B", "owner": "someone-else", "status": "contacted", "blocked_until": "2020-01-01"})
check("registry: an expired block frees the domain", registry.blocked_reason("orgb.nl") is None)

# ---------- ready / approval ----------
check("ready: tier 1 goes to needs_approval", send.cmd_ready(ns(touch="org-a-p1-1")) == 0
      and send.find(tenant.load(tenant.PIPELINE), "org-a-p1-1")[1]["status"] == "needs_approval")
send.cmd_ready(ns(touch="org-b-p1-1"))
check("ready: tier 2 inside the first 30 also needs approval",
      send.find(tenant.load(tenant.PIPELINE), "org-b-p1-1")[1]["status"] == "needs_approval")
send.cmd_approve(ns(touch=["org-a-p1-1", "org-b-p1-1"]))
check("approve: both become ready", all(send.find(tenant.load(tenant.PIPELINE), x)[1]["status"] == "ready"
                                        for x in ("org-a-p1-1", "org-b-p1-1")))

# suppression holds org-c
tenant.save(tenant.SUPPRESSION, {"domains": {"orgc.de": "opted out"}})
check("suppression: a suppressed domain is held", send.cmd_ready(ns(touch="org-c-p1-1")) == 2)

# ---------- the send loop with Gmail stubbed ----------
sent_ids = []
gmail_draft.send_draft = lambda draft_id: (sent_ids.append(draft_id) or {"message_id": "m-" + draft_id, "thread_id": "th-" + draft_id})
send.cmd_run(ns(dry_run=False, max=None))
p = tenant.load(tenant.PIPELINE)
check("run: sends exactly the two ready touches", sorted(sent_ids) == ["d-org-a-p1-1", "d-org-b-p1-1"])
check("run: the pipeline records sent + thread in the same step",
      all(send.find(p, x)[1]["status"] == "sent" and send.find(p, x)[1]["gmail_thread_id"] for x in ("org-a-p1-1", "org-b-p1-1")))
check("run: the send log has both rows with arm and tier", len(send.sent_rows()) == 2 and send.sent_rows()[0][4] in "AB")
check("run: the registry now holds our claim", (registry.lookup("orga.nl") or {}).get("status") == "contacted")
check("run: the suppressed org was not sent", "d-org-c-p1-1" not in sent_ids)

# ---------- follow-ups, end to end, no model ----------
try:
    pl.add_touch(ns(org="org-a", contact="org-a-p1", kind="first", workflows=["only one"]))
    check("pipeline: a first email without two workflows is refused", False)
except SystemExit:
    check("pipeline: a first email without two workflows is refused", True)

import followups  # noqa: E402
import outreach_due  # noqa: E402

check("follow-up: nothing due on the day of sending", not list(followups.due(tenant.load(tenant.PIPELINE), dt.date.today())))
p = tenant.load(tenant.PIPELINE)
eight_days_ago = (dt.datetime.now() - dt.timedelta(days=8)).isoformat(timespec="seconds")
for x in ("org-a-p1-1", "org-b-p1-1"):
    send.find(p, x)[1]["sent"] = eight_days_ago
tenant.save(tenant.PIPELINE, p)
TAB, NL = chr(9), chr(10)
tenant.SENT_LOG.write_text("".join(
    TAB.join([eight_days_ago, o, t, "first", "A", "1", "d"]) + NL
    for o, t in (("org-a", "org-a-p1-1"), ("org-b", "org-b-p1-1"))), encoding="utf-8")
due_lines = outreach_due.plan(tenant.load(tenant.PIPELINE), dt.date.today())["FOLLOW-UP"]
check("follow-up: outreach_due lists both after 7 days", len(due_lines) == 2)

def fake_draft(args):
    with tenant_lock("claude"):
        pp = tenant.load(tenant.PIPELINE)
        org, t = send.find(pp, args.touch)
        first = next(x for x in org["touches"] if x.get("contact") == t["contact"] and x.get("kind") == "first")
        t.update(status="drafted", draft_id="d-" + args.touch, gmail_thread_id=first["gmail_thread_id"],
                 drafted=dt.date.today().isoformat())
        tenant.save(tenant.PIPELINE, pp)

from writer_lock import locked as tenant_lock  # noqa: E402
gmail_draft.draft = fake_draft
check("follow-up: prepare writes and queues both", followups.prepare(ns(dry_run=False)) == 0)
p = tenant.load(tenant.PIPELINE)
fu_a = send.find(p, "org-a-p1-fu")[1]
body_a = (T / fu_a["body"]).read_text(encoding="utf-8")
check("follow-up: ready without approval", fu_a["status"] == "ready")
check("follow-up: the question names both stored workflows",
      "matching volunteers to shifts or the monthly funder report?" in body_a and body_a.startswith("P,"))
check("follow-up: same thread as the first email", fu_a["gmail_thread_id"] == send.find(p, "org-a-p1-1")[1]["gmail_thread_id"])
check("follow-up: a second prepare adds nothing", not list(followups.due(p, dt.date.today())))

# a new first email is queued too; the loop must send the follow-ups before it
pl.add_org(ns(id="org-d", name="ORG-D", domain="orgd.nl", city="Delft", country="NL", segment="nonprofit", tier=2, card=None))
pl.add_contact(ns(org="org-d", id="org-d-p1", name="Q", title="Directeur", email="q@orgd.nl", source="https://orgd.nl/team", allow_other_domain=False))
pl.add_touch(ns(org="org-d", contact="org-d-p1", kind="first", workflows=["intake", "reports"]))
p = tenant.load(tenant.PIPELINE)
t_d = send.find(p, "org-d-p1-1")[1]
(T / t_d["body"]).write_text(GOOD_B, encoding="utf-8")
t_d.update(status="ready", draft_id="d-org-d-p1-1", approved=True, drafted=dt.date.today().isoformat())
tenant.save(tenant.PIPELINE, p)
sent_ids.clear()
send.cmd_run(ns(dry_run=False, max=2))
check("run: follow-ups go before new first emails", sorted(sent_ids) == ["d-org-a-p1-fu", "d-org-b-p1-fu"])
org, t = send.find(tenant.load(tenant.PIPELINE), "org-a-p1-fu")
check("follow-up: a second follow-up to the same address is refused",
      any("already had its follow-up" in r for r in send.content_and_contact_reasons(org, {**t, "id": "x", "status": "drafted", "draft_id": "y"}, dt.date.today())))

# daily cap from the ramp
first_send = dt.date.today() - dt.timedelta(days=8)
check("ramp: the first send's day is week 1", send.daily_cap(first_send) == (lim["ramp_per_week"][0], 1))
check("ramp: 8 days after the first send is week 2", send.daily_cap(dt.date.today()) == (lim["ramp_per_week"][1], 2))
check("ramp: four weeks later the last value holds",
      send.daily_cap(dt.date.today() + dt.timedelta(days=40))[0] == lim["ramp_per_week"][-1])

# STOP
tenant.STOP.write_text("test", encoding="utf-8")
check("STOP: holds everything", any("STOP" in r for r in send.clock_reasons(None, [], dt.datetime.now())))
tenant.STOP.unlink()

# auto-pause on bounces
p = tenant.load(tenant.PIPELINE)
for i in range(45):
    p["orgs"][1]["touches"].append({"id": f"fake-{i}", "contact": "org-b-p1", "kind": "first",
                                    "status": "bounced" if i < 3 else "sent", "sent": f"2026-11-0{1 + i % 9}T09:00:00"})
check("auto-pause: >3% bounces over 40+ sends pauses", send.auto_pause_reason(p) is not None)

# ---------- reply classification ----------
def msg(frm, subject="Re: x", snippet="", **headers):
    hs = [{"name": "From", "value": frm}, {"name": "Subject", "value": subject}]
    hs += [{"name": k.replace("_", "-"), "value": v} for k, v in headers.items()]
    return {"payload": {"headers": hs}, "snippet": snippet}

me = "outreach@180dc.example"
check("classify: our own message is skipped", gmail_draft.classify(msg("Manuel <outreach@180dc.example>"), me) is None)
check("classify: mailer-daemon is a bounce", gmail_draft.classify(msg("Mail Delivery Subsystem <mailer-daemon@googlemail.com>"), me) == "bounce")
check("classify: Auto-Submitted is auto", gmail_draft.classify(msg("a@orga.nl", Auto_Submitted="auto-replied"), me) == "auto")
check("classify: 'Afwezig' subject is auto", gmail_draft.classify(msg("a@orga.nl", subject="Afwezig: tot 1 december"), me) == "auto")
check("classify: a bare 'No thanks' is an opt-out", gmail_draft.classify(msg("a@orga.nl", snippet="No thanks. On Tue, 24 Nov 2026 Manuel wrote: Dear"), me) == "opt_out")
check("classify: 'geen interesse' is an opt-out", gmail_draft.classify(msg("a@orga.nl", snippet="Wij hebben geen interesse, groet Jan"), me) == "opt_out")
check("classify: a real answer is human", gmail_draft.classify(msg("a@orga.nl", snippet="Interesting, the funder report is our biggest pain. Can you do Thursday?"), me) == "human")
check("classify: 'no' inside a real answer stays human",
      gmail_draft.classify(msg("a@orga.nl", snippet="No problem, we would like to talk next week."), me) == "human")

# T6: reply-kit cases that had no test (out-of-office in Dutch and German, unsubscribe in a body, bounces)
check("classify: a Dutch out-of-office auto-reply is auto",
      gmail_draft.classify(msg("a@orga.nl", subject="Automatisch antwoord: ik ben afwezig"), me) == "auto")
check("classify: a Dutch afwezigheid body with the Auto-Submitted header is auto",
      gmail_draft.classify(msg("a@orga.nl", snippet="Ik ben tot 8 december afwezig en lees mijn mail niet.",
                                Auto_Submitted="auto-replied"), me) == "auto")
check("classify: a German out-of-office subject is auto",
      gmail_draft.classify(msg("a@orga.de", subject="Abwesenheitsnotiz: bis 1. Dezember"), me) == "auto")
check("classify: a German automatische Antwort body with X-Autoreply is auto",
      gmail_draft.classify(msg("a@orga.de", snippet="Ich bin bis zum 1. Dezember nicht im Büro.",
                                X_Autoreply="yes"), me) == "auto")
check("classify: 'unsubscribe' inside a longer English body is an opt-out",
      gmail_draft.classify(msg("a@orga.nl", snippet="Thanks, but please unsubscribe us from these mails."), me) == "opt_out")
check("classify: a bounce from postmaster is a bounce, not an auto-reply",
      gmail_draft.classify(msg("postmaster@orga.nl", subject="Undelivered Mail Returned to Sender"), me) == "bounce")
check("classify: an X-Failed-Recipients notice is a bounce whatever the subject says",
      gmail_draft.classify(msg("a@orga.nl", subject="unsubscribe", X_Failed_Recipients="p1@orga.nl"), me) == "bounce")
check("classify: a bounce notice is never read as an opt-out",
      gmail_draft.classify(msg("MAILER-DAEMON@example.org", subject="geen interesse"), me) == "bounce")

# ---------- footer ----------
c = {"email": "p1@orga.nl", "source": "https://orga.nl/team"}
foot = gmail_draft.build_footer(tenant.config(), {"name": "ORG-A"}, c, follow=False, lang="en")
check("footer: names the address source and the opt-out", "orga.nl/team" in foot and 'Reply "no"' in foot and "ORG-A" in foot)
foot_de = gmail_draft.build_footer(tenant.config(), {"name": "ORG-C"}, c, follow=False, lang="de")
check("footer: German footer for lang de", "Kein Interesse" in foot_de)

# ---------- the Gmail login must be the tenant's inbox ----------
class FakeGmail:
    def __init__(self, addr):
        self.addr = addr

    def users(self):
        return self

    def getProfile(self, userId):
        return self

    def execute(self):
        return {"emailAddress": self.addr}

check("sender: the matching inbox is accepted", gmail_draft.assert_sender(FakeGmail("Outreach@180dc.example")) == "outreach@180dc.example")
try:
    gmail_draft.assert_sender(FakeGmail("someone.personal@gmail.com"))
    check("sender: a personal Gmail login is refused", False)
except SystemExit as exc:
    check("sender: a personal Gmail login is refused", "WRONG_ACCOUNT" in str(exc))

# ---------- List-Unsubscribe header and "unsubscribe" as an opt-out ----------
import base64 as _b64  # noqa: E402
import email as _email  # noqa: E402


class _Exec:
    def __init__(self, value):
        self.value = value

    def execute(self):
        return self.value


class FakeDraftGmail:
    """Enough of the Gmail API for gmail_draft.draft(): profile, thread metadata, draft create/delete."""
    def __init__(self):
        self.created = []

    def users(self):
        return self

    def getProfile(self, userId):
        return _Exec({"emailAddress": "outreach@180dc.example"})

    def drafts(self):
        return self

    def threads(self):
        return self

    def create(self, userId, body):
        self.created.append(body)
        return _Exec({"id": f"dr-{len(self.created)}", "message": {"threadId": body["message"].get("threadId", f"th-{len(self.created)}")}})

    def delete(self, userId, id):
        return _Exec({})

    def get(self, userId, id, format=None, metadataHeaders=None):
        return _Exec({"messages": [{"payload": {"headers": [{"name": "Subject", "value": "Two ideas"},
                                                            {"name": "Message-ID", "value": "<m1@180dc.example>"}]}}]})


fake_gm = FakeDraftGmail()
gmail_draft.service = lambda **kw: fake_gm
pl.add_org(ns(id="org-e", name="ORG-E", domain="orge.nl", city="Delft", country="NL", segment="nonprofit", tier=2, card=None))
for cid in ("org-e-p1", "org-e-p2"):
    pl.add_contact(ns(org="org-e", id=cid, name="R", title="Directeur", email=f"{cid}@orge.nl",
                      source="https://orge.nl/team", allow_other_domain=False))
pl.add_touch(ns(org="org-e", contact="org-e-p1", kind="first", workflows=["intake", "reports"]))
pl.add_touch(ns(org="org-e", contact="org-e-p2", kind="chain", workflows=["intake", "reports"]))
p = tenant.load(tenant.PIPELINE)
for tid in ("org-e-p1-1", "org-e-p2-1"):
    (T / send.find(p, tid)[1]["body"]).write_text(GOOD_B, encoding="utf-8")
REAL_DRAFT(ns(touch="org-e-p1-1"))
p = tenant.load(tenant.PIPELINE)
send.find(p, "org-e-p1-1")[1]["status"] = "sent"
tenant.save(tenant.PIPELINE, p)
pl.add_touch(ns(org="org-e", contact="org-e-p1", kind="follow_up", workflows=None))
(T / "drafts" / "org-e-p1-fu.txt").write_text(FOLLOW, encoding="utf-8")
REAL_DRAFT(ns(touch="org-e-p1-fu"))
REAL_DRAFT(ns(touch="org-e-p2-1"))
want = "<mailto:outreach@180dc.example?subject=unsubscribe>"
heads = [_email.message_from_bytes(_b64.urlsafe_b64decode(b["message"]["raw"]))["List-Unsubscribe"] for b in fake_gm.created]
check("unsubscribe: first email, follow-up and chain all carry List-Unsubscribe to the sender",
      len(heads) == 3 and all(h == want for h in heads))
check("unsubscribe: the follow-up is still threaded", fake_gm.created[1]["message"].get("threadId") == "th-1")

check("classify: subject 'unsubscribe' with an empty body is an opt-out",
      gmail_draft.classify(msg("a@orga.nl", subject="unsubscribe"), me) == "opt_out")
check("classify: a reply whose body is just 'Unsubscribe' is an opt-out",
      gmail_draft.classify(msg("a@orga.nl", subject="Re: Two ideas", snippet="Unsubscribe."), me) == "opt_out")
check("classify: an unsubscribe mail flagged auto-generated is still an opt-out",
      gmail_draft.classify(msg("a@orga.nl", subject="unsubscribe", Auto_Submitted="auto-generated"), me) == "opt_out")
p = tenant.load(tenant.PIPELINE)
contacts = tenant.load(tenant.CONTACTS)
rows = gmail_draft.match_unsubscribes([msg("P One <p1@orga.nl>", subject="unsubscribe")], p, contacts, me, {})
check("sync: an unthreaded unsubscribe mail opts out that contact's sent touches",
      sorted(rows) == ["org-a-p1-1", "org-a-p1-fu"] and all(r[2] == "opt_out" for r in rows.values()))
rows = gmail_draft.match_unsubscribes([msg("office@orgb.nl", subject="unsubscribe")], p, contacts, me, {})
check("sync: an unsubscribe from another address at the domain opts out the organisation",
      sorted(rows) == ["org-b-p1-1", "org-b-p1-fu"])

# a touch whose contact has no lawful basis is held
p = tenant.load(tenant.PIPELINE)
org_e, t_e = send.find(p, "org-e-p2-1")
check("basis: a contact with a basis is not held for it",
      not any("lawful basis" in r for r in send.content_and_contact_reasons(org_e, t_e, dt.date.today())))
contacts = tenant.load(tenant.CONTACTS)
contacts["org-e-p2"].pop("basis")
tenant.save(tenant.CONTACTS, contacts)
check("basis: send.py holds a touch whose contact has no basis",
      send.cmd_ready(ns(touch="org-e-p2-1")) == 2
      and any("lawful basis" in r for r in send.content_and_contact_reasons(org_e, t_e, dt.date.today())))

# ---------- approval page ----------
(T / "cards").mkdir(exist_ok=True)
(T / "cards" / "org-f.md").write_text(
    "ORG: x\nWORKFLOW: volunteers <b>sign up</b> by form (https://orgf.nl/vrijwilligers)\n"
    "FUNDING: javascript:alert(1) and gemeente subsidy https://orgf.nl/over?a=1&b=2\n", encoding="utf-8")
pl.add_org(ns(id="org-f", name="<script>alert(1)</script> & Co", domain="orgf.nl", city="Delft", country="NL",
              segment="nonprofit", tier=2, card="cards/org-f.md"))
pl.add_contact(ns(org="org-f", id="org-f-p1", name="S", title="Directeur", email="info@orgf.nl",
                  source="https://orgf.nl/contact", allow_other_domain=False))
pl.add_touch(ns(org="org-f", contact="org-f-p1", kind="first", workflows=["intake", "reports"]))
p = tenant.load(tenant.PIPELINE)
t_f = send.find(p, "org-f-p1-1")[1]
(T / t_f["body"]).write_text(GOOD_B, encoding="utf-8")
t_f.update(status="drafted", draft_id="d-org-f", drafted=dt.date.today().isoformat())
tenant.save(tenant.PIPELINE, p)
send.cmd_ready(ns(touch="org-f-p1-1"))
send.cmd_approvals(ns(html=True))
page = (T / "state" / "approvals.html").read_text(encoding="utf-8") if (T / "state" / "approvals.html").exists() else ""
check("approvals: --html writes state/approvals.html with the touch id to approve",
      "org-f-p1-1" in page and "send.py approve --touch org-f-p1-1" in page)
check("approvals: every text is escaped", "<script>alert" not in page and "&lt;script&gt;alert(1)&lt;/script&gt; &amp; Co" in page
      and "<b>sign up" not in page)
check("approvals: card facts keep their source links, and only http(s) becomes a link",
      'href="https://orgf.nl/vrijwilligers"' in page and 'href="https://orgf.nl/over?a=1&amp;b=2"' in page
      and 'href="javascript' not in page)
check("approvals: the clean text is shown, tags stripped, with the footer",
      "Two ideas for your volunteer intake" in page and "[claim:" not in page and "[src:" not in page
      and "We found info@orgf.nl on orgf.nl/contact" in page)
check("approvals: tier and arm are shown", "tier 2 · arm" in page)

# ---------- enrich.py: code-only site facts and the score gate (HTTP stubbed, no network) ----------
import enrich  # noqa: E402

HOME = ("<html><body><nav><a href='/aanmelden'>Aanmelden</a> <a href='/contact'>Contact</a> "
        "<a href='/vacatures'>Vacatures</a></nav><h1>Stichting Voorbeeld</h1>"
        "<p>Wij werken met 25 medewerkers. De werkdruk is hoog en alles gaat handmatig in Excel. Mogelijk gemaakt door Oranje Fonds.</p>"
        "<p>Jan de Vries - jan [at] voorbeeld.nl</p><p>Aanmelden: <a href='mailto:aanmelden@voorbeeld.nl'>mail</a></p>"
        "<p>Extern: spam@elders.com</p></body></html>")
FORM = ("<html><body><form action='/x'><label>Naam</label><input name=n><label>Leeftijd kind</label><input name=a>"
        "<label>School</label><input name=s><label>Hulpvraag</label><textarea name=h></textarea></form></body></html>")
PAGES = {
    "https://voorbeeld.nl/": HOME, "https://voorbeeld.nl/aanmelden": FORM,
    "https://voorbeeld.nl/contact": "<html><body><p>Bel ons.</p></body></html>",
    "https://voorbeeld.nl/vacatures": "<html><body><h2>Administratief medewerker</h2></body></html>",
}
CALLS = []


def stub(url):
    CALLS.append(url)
    if url.endswith("robots.txt"):
        return {"body": "User-agent: *\nDisallow: /vacatures\n", "final": url, "ctype": "text/plain"}
    if url in PAGES:
        return {"body": PAGES[url], "final": url, "ctype": "text/html"}
    return None


facts = enrich.enrich("voorbeeld.nl", fetcher=stub, mx_check=False)
addrs = {e["address"]: e for e in facts["emails"]}
check("enrich: a printed mailto address on the domain is found, with its page",
      "aanmelden@voorbeeld.nl" in addrs and addrs["aanmelden@voorbeeld.nl"]["url"].startswith("https://voorbeeld.nl/"))
check("enrich: '[at]' is decoded and the name printed beside the address is kept",
      "jan@voorbeeld.nl" in addrs and addrs["jan@voorbeeld.nl"]["name"] == "Jan de Vries")
check("enrich: an address on another domain is skipped", not any("elders" in a for a in addrs))
check("enrich: robots.txt is obeyed (a disallowed page is never fetched)",
      "https://voorbeeld.nl/vacatures" not in CALLS and facts["vacancies"] == [])
check("enrich: every extracted value carries a URL",
      all(x.get("url") for k in ("emails", "forms", "funders", "staff", "pain") for x in facts[k]) and facts["funders"] and facts["staff"])
check("enrich: the workflow form's field labels are read",
      any(f["kind"] == "form" and "Hulpvraag" in f["fields"] for f in facts["forms"]))
check("enrich: it suggests the printed workflow address over a general one",
      facts["role_match"]["address"] == "aanmelden@voorbeeld.nl")
check("enrich: no guessing, every address returned is printed in the fixture pages",
      all(a in " ".join(PAGES.values()).replace(" [at] ", "@") for a in addrs))
check("enrich: it stays inside the request budget", len(CALLS) <= enrich.FETCH_BUDGET)
sc = enrich.score(facts, {"name": "Stichting Voorbeeld", "segment": "social_enterprise"}, d1=False)
check("score: a social enterprise with a workflow form, funder and named person goes to the model",
      sc["go"] and sc["score"] >= 9)
no_addr = dict(facts, emails=[])
check("score: gate on no on-domain address (skip, whatever the points)",
      enrich.score(no_addr, {"segment": "social_enterprise"}, d1=False)["skip"] == "no on-domain address")
check("score: gate on a site that is down", enrich.score(dict(facts, alive=False), {}, d1=False)["skip"] == "site down")
check("score: gate on a suppressed domain",
      enrich.score(facts, {}, d1=False, suppressed={"voorbeeld.nl"})["skip"] == "suppressed")
check("score: cultural names only lose points when D1 is yes",
      enrich.score(facts, {"name": "Theater X"}, d1=True)["score"] == enrich.score(facts, {"name": "Theater X"}, d1=False)["score"] - 3)
check("enrich: a person without a printed address stays without one (no guessing path)",
      enrich.enrich("zonder.nl", fetcher=lambda u: {"body": "<html><body><p>Jan de Vries, directeur</p></body></html>", "final": u, "ctype": "text/html"}
                    if not u.endswith("robots.txt") else None, mx_check=False)["emails"] == [])

# reviewer findings: redirects, robots failures, uncached failures, odd mailto, sister TLDs
CALLS2 = []


def stub_redirect(url):
    CALLS2.append(url)
    if url.endswith("robots.txt"):
        return {"body": "", "final": url, "ctype": "text/plain", "status": 404}
    if url == "https://redir.nl/":
        return {"body": "<html><body><p>x@redir.nl</p></body></html>", "final": "https://elders.com/", "ctype": "text/html", "status": 200}
    return None


f2 = enrich.enrich("redir.nl", fetcher=stub_redirect, mx_check=False)
check("enrich: a redirect to another host is dropped, its content never used", not f2["alive"] and f2["emails"] == [])
CALLS3 = []


def stub_robots_down(url):
    CALLS3.append(url)
    return {"body": "", "final": url, "ctype": "", "status": 503} if url.endswith("robots.txt") else {"body": "<html>x</html>", "final": url, "ctype": "text/html", "status": 200}


f3 = enrich.enrich("robotsdown.nl", fetcher=stub_robots_down, mx_check=False)
check("enrich: an unreachable robots.txt (5xx) means nothing is fetched", CALLS3 == ["https://robotsdown.nl/robots.txt"] and not f3["alive"])
n_before = len(CALLS2)
enrich.enrich("redir.nl", fetcher=stub_redirect, mx_check=False)
check("enrich: a failed fetch is not cached (the next run asks again)", len(CALLS2) > n_before)
mail_html = "<a href='mailto:a@multi.nl,b@multi.nl'>x</a><a href='mailto:Jan%20%3Cjan@multi.nl%3E'>y</a>"
got = sorted(e["address"] for e in enrich.extract_emails(mail_html, "https://multi.nl/", "multi.nl"))
check("enrich: a multi-recipient or decorated mailto yields single clean addresses only", got == ["a@multi.nl", "jan@multi.nl"])
check("enrich: an address on a sister TLD of a suppressed domain is suppressed",
      enrich.score(dict(facts, domain="voorbeeld.com"), {}, d1=False, suppressed={"voorbeeld.nl"})["skip"] == "suppressed")
check("enrich: x.co.uk style names keep their stem", enrich.stem("shop.ziggo.co.uk") == "ziggo")

# ---------- T1: a partner's staff count is not the organisation's ----------
SAMEN = {
    "https://samen.nl/": "<html><body><h1>Stichting Samen</h1><p>Wij werken met 30 medewerkers.</p>"
                        "<p><a href='/over-ons/team'>Team</a> <a href='/over-ons/partners'>Partners</a></p></body></html>",
    "https://samen.nl/over-ons/team": "<html><body><h1>Team</h1><p>Wij zijn met 24 medewerkers.</p></body></html>",
    "https://samen.nl/over-ons/partners": "<html><body><h1>Onze partners</h1>"
                                          "<p>Bakkerij Jansen werkt met 500 medewerkers.</p></body></html>",
}


def stub_pages(pages):
    def f(url):
        if url.endswith("robots.txt"):
            return {"body": "", "final": url, "ctype": "text/plain", "status": 404}
        return {"body": pages[url], "final": url, "ctype": "text/html"} if url in pages else None
    return f


fs = enrich.enrich("samen.nl", fetcher=stub_pages(SAMEN), mx_check=False)
numbers = [s["n"] for s in fs["staff"]]
check("enrich T1: a partner's staff figure on a partners page is not counted as the organisation's",
      500 not in numbers and not any(s["url"].endswith("/partners") for s in fs["staff"]))
check("enrich T1: the organisation's own figures on its homepage and team page are kept",
      30 in numbers and 24 in numbers)
PARTNERS_ONLY = {
    "https://alleenpartners.nl/": "<html><body><h1>Onze partners</h1>"
                                 "<p>Bakkerij Jansen werkt met 500 medewerkers.</p></body></html>",
}
check("enrich T1: a staff figure on a partners page never counts, even on the homepage",
      enrich.enrich("alleenpartners.nl", fetcher=stub_pages(PARTNERS_ONLY), mx_check=False)["staff"] == [])

# ---------- T2: the funders page and the team page always make the 8 ----------
NAV = {
    "https://nav.nl/": "<html><body><h1>Stichting Navigatie</h1><p><a href='/contact'>Contact</a> "
                       "<a href='/team'>Team</a> <a href='/team/contact'>Team contact</a> "
                       "<a href='/over-ons/partners'>Partners</a> <a href='/vacatures'>Vacatures</a> "
                       "<a href='/anbi'>ANBI</a> <a href='/aanmelden'>Aanmelden</a> "
                       "<a href='/inschrijven'>Inschrijven</a> <a href='/intake'>Intake</a></p></body></html>",
    "https://nav.nl/team/contact": "<html><body><h1>Team</h1><p>Mail <a href='mailto:team@nav.nl'>team@nav.nl</a></p></body></html>",
    "https://nav.nl/over-ons/partners": "<html><body><h1>Partners</h1><p>Gesteund door Oranje Fonds.</p></body></html>",
}
for u in ("contact", "team", "vacatures", "anbi", "aanmelden", "inschrijven", "intake"):
    NAV[f"https://nav.nl/{u}"] = f"<html><body><p>{u}</p></body></html>"
fn = enrich.enrich("nav.nl", fetcher=stub_pages(NAV), mx_check=False)
check("enrich T2: the partners page is read even when eight other pages match",
      any(x.endswith("/partners") for x in fn["pages"]) and any(f["name"] == "Oranje Fonds" for f in fn["funders"]))
check("enrich T2: the team contact page (with the address) is read, not just the team page",
      any(x.endswith("/team/contact") for x in fn["pages"])
      and any(e["address"] == "team@nav.nl" for e in fn["emails"]))
check("enrich T2: guaranteed pages still fit the request budget", len(enrich.choose_pages(
    "https://nav.nl/", NAV["https://nav.nl/"], enrich.Site("nav.nl", fetcher=stub_pages(NAV)), [])) <= enrich.MAX_PAGES)

# ---------- T4: calls.py, the call track (never in the send path) ----------
import io  # noqa: E402
from contextlib import redirect_stdout  # noqa: E402

import calls  # noqa: E402

calls.CALLS = T / "state" / "calls.yaml"
(T / "dossiers").mkdir(exist_ok=True)
(T / "dossiers" / "orga.md").write_text(
    "# Org A\n\n## Opener\nHello, I am calling about your volunteer intake. Is now a good time?\n\n"
    "Phone: 010-1234567\n", encoding="utf-8")
calls.add(ns(org="org-a", due="2026-12-01", script="dossiers/orga.md", phone=None))
calls.add(ns(org="org-b", due="2026-11-25", script=None, phone=None))
try:
    calls.add(ns(org="org-a", due="2026-12-02", script=None, phone=None))
    check("calls: a second planned call for the same organisation is refused", False)
except SystemExit:
    check("calls: a second planned call for the same organisation is refused", True)


def calls_out(fn, *args, **kw):
    buf = io.StringIO()
    with redirect_stdout(buf):
        fn(Namespace(*args, **kw)) if args else fn(Namespace(**kw))
    return buf.getvalue()


today_text = calls_out(calls.due, date=dt.date(2026, 11, 25))
check("calls: due today lists only the call that is due", "org-b" in today_text and "org-a" not in today_text)
all_text = calls_out(calls.due, date=dt.date(2026, 12, 1))
check("calls: due lists both when both are due, with the dossier's number and opener",
      "org-a" in all_text and "org-b" in all_text and "010-1234567" in all_text and "volunteer intake" in all_text)
check("calls: list shows the planned calls by due date",
      [x.replace(" OVERDUE", "").split()[1] for x in calls_out(calls.list_calls, all=False).strip().splitlines()]
      == ["org-b", "org-a"])  # fixture dates are in the past from 25 Nov on: the OVERDUE tag must not shift the column

calls.log(ns(org="org-b", outcome="call_booked", note="Tuesday 10:00"))
p = tenant.load(tenant.PIPELINE)
org_b = next(o for o in p["orgs"] if o["id"] == "org-b")
check("calls: call_booked is recorded and runs pipeline.py set --outcome call",
      org_b.get("outcome") == "call" and any(c["org"] == "org-b" and c["status"] == "done" for c in calls.load()))
calls.log(ns(org="org-a", outcome="callback", note=None))
try:
    calls.log(ns(org="org-a", outcome="no_answer", note=None))
    check("calls: logging an organisation with no planned call is refused", False)
except SystemExit:
    check("calls: logging an organisation with no planned call is refused", True)

calls.add(ns(org="org-e", due="2026-12-03", script=None, phone=None))
calls.log(ns(org="org-e", outcome="not_interested", note=None))
check("calls: not_interested suppresses the domain like an email opt-out",
      "orge.nl" in (tenant.load(tenant.SUPPRESSION).get("domains") or {}))
check("calls: calls never enter pipeline.yaml, and send.py never reads them",
      all("calls" not in o for o in tenant.load(tenant.PIPELINE)["orgs"])
      and "calls.yaml" not in (HERE / "send.py").read_text(encoding="utf-8")
      and "import calls" not in (HERE / "send.py").read_text(encoding="utf-8"))

# ---------- T5: verdict_harness.py (model supplied from outside the repo, stubbed here) ----------
import verdict_harness as vh  # noqa: E402

D = T / "state" / "enrich"
D.mkdir(parents=True, exist_ok=True)
(D / "alpha.nl.digest.md").write_text(
    "# alpha.nl (nl, 4 pages read)\nFORMS: Naam, Hulpvraag, School [https://alpha.nl/aanmelden]\n"
    "ADDRESS: aanmelden@alpha.nl, printed [https://alpha.nl/contact]\n", encoding="utf-8")
(D / "beta.nl.digest.md").write_text(
    "# beta.nl (nl, 2 pages read)\nFORMS: newsletter form only [https://beta.nl/]\n"
    "ADDRESS: info@beta.nl, printed [https://beta.nl/contact]\n", encoding="utf-8")
(T / "cards" / "alpha.md").write_text("ORG: Alpha https://alpha.nl\nVERDICT: FIT tier 2: a form with steps\n", encoding="utf-8")
(T / "cards" / "beta.md").write_text("ORG: Beta https://beta.nl\nVERDICT: REJECT tier 3: no workflow\n", encoding="utf-8")
MODEL = TMP / "model_stub.py"
MODEL.write_text(
    "import json\n\n"
    "def model(prompt):\n"
    "    if 'alpha.nl' in prompt:\n"
    "        return '```json\\n' + json.dumps({'domain': 'alpha.nl', 'verdict': 'fit', 'tier': 2,\n"
    "            'reason': 'aanmelden form with steps and an address', 'evidence_url': 'https://alpha.nl/aanmelden'}) + '\\n```'\n"
    "    if 'beta.nl' in prompt:\n"
    "        return json.dumps({'domain': 'beta.nl', 'verdict': 'reject', 'tier': 3,\n"
    "            'reason': 'newsletter only', 'evidence_url': 'https://beta.nl/'})\n"
    "    raise RuntimeError('boom')\n", encoding="utf-8")

ctx = vh.context_text()
prompt = vh.build_prompt(ctx, (D / "alpha.nl.digest.md").read_text(encoding="utf-8"))
check("harness: the prompt carries the job-A rule and the digest",
      "A. **Verdict.**" in prompt and "## Never" in prompt and "https://alpha.nl/aanmelden" in prompt)
check("harness: a fenced JSON reply is read", vh.parse_json('```json\n{"verdict": "fit"}\n```')[0] == {"verdict": "fit"})
check("harness: prose without JSON is an error", vh.parse_json("I think it is a fit")[0] is None)
dig = (D / "alpha.nl.digest.md").read_text(encoding="utf-8")
good = {"domain": "alpha.nl", "verdict": "fit", "tier": 2, "reason": "short and true",
        "evidence_url": "https://alpha.nl/aanmelden"}
check("harness: a well-formed record has no problems", vh.validate(good, dig) == [])
check("harness: a reason over 25 words fails", vh.validate({**good, "reason": "word " * 26}, dig))
check("harness: a tier outside 1-3 fails", vh.validate({**good, "tier": 4}, dig))
check("harness: a verdict other than fit/reject fails", vh.validate({**good, "verdict": "maybe"}, dig))
check("harness: an evidence URL the digest does not contain fails",
      vh.validate({**good, "evidence_url": "https://alpha.nl/verzonnen"}, dig))
model = vh.load_model(str(MODEL))
rows = vh.compare(model, vh.digests(D), vh.answer_key(T / "cards"), ctx)
s = vh.summarise(rows)
check("harness: both stubbed verdicts match the answer key", s["total"] == 2 and s["matched"] == 2 and not s["invalid"])

def raising(prompt):
    raise RuntimeError("boom")

rows = vh.compare(raising, [("alpha.nl", dig)], {"alpha.nl": "fit"}, ctx)
check("harness: a model that raises is reported, not crashed on",
      rows[0]["error"].startswith("model raised RuntimeError") and vh.summarise(rows)["matched"] == 0)
try:
    vh.load_model(str(TMP / "geen-model.py"))
    check("harness: a missing model file is refused", False)
except SystemExit:
    check("harness: a missing model file is refused", True)

# ---------- W2: the CSV shortlist ----------
import enrich  # noqa: E402

FACTS = {"domain": "janvoorbeeld.nl", "fetched": "2026-11-24T12:00:00",
         "role_match": {"address": "info@janvoorbeeld.nl"},
         "staff": [{"n": 4, "unit": "fte"}, {"n": 24, "unit": "medewerkers"}]}
SC_GO = {"score": 6, "skip": None, "go": True,
         "parts": [("form with 3+ fields or aanmelden/inschrijven/intake in nav", 3), ("staff about 8-100", 1)]}
ROW = {"name": "Stichting Voorbeeld", "city": "Delft", "segment": "nonprofit"}
SHORT = enrich.shortlist_csv([enrich.shortlist_record(ROW, FACTS, SC_GO)])
check("enrich W2: the shortlist header is the agreed column order",
      SHORT.splitlines()[0] == ",".join(enrich.SHORTLIST_COLUMNS))
check("enrich W2: one row per organisation with score, verdict, reasons and printed staff size",
      "janvoorbeeld.nl,Stichting Voorbeeld,Delft,nonprofit,6,GO," in SHORT
      and "staff about 8-100:+1" in SHORT and ",yes,24,2026-11-24T12:00:00" in SHORT)
GATED = enrich.shortlist_csv([enrich.shortlist_record(
    ROW, {**FACTS, "role_match": None},
    {"score": 9, "skip": "no on-domain address", "go": False, "parts": []})])
check("enrich W2: a gated row says below, names the gate, and still shows no address",
      ",below,gate:no on-domain address," in GATED and ",no,24,2026-11-24T12:00:00" in GATED)
check("enrich W2: the shortlist never contains an @ or a person's name",
      "@" not in SHORT and "@" not in GATED and "Manuel" not in SHORT)
check("enrich W2: --csv without a path writes out/shortlist.csv", enrich.SHORTLIST_DEFAULT == "out/shortlist.csv")

# ---------- W3: tools/report.py ----------
import report  # noqa: E402

t0 = dt.datetime.now()
REPORT_PATH = report.write_report()
REPORT_HTML = REPORT_PATH.read_text(encoding="utf-8")
seconds = (dt.datetime.now() - t0).total_seconds()
check("report: writes a single self-contained report.html", REPORT_PATH.exists() and REPORT_PATH.name == "report.html")
check("R7: the report goes to the tenant's state/ folder, which git ignores",
      REPORT_PATH.parent == tenant.STATE and __import__("subprocess").run(
          ["git", "check-ignore", "-q", f"tenants/{tenant.NAME}/state/report.html"], cwd=HERE.parent).returncode == 0)
check("report: carries no email address and no @ anywhere in the page", "@" not in REPORT_HTML)
check("report: carries no contact person's name", "P One" not in REPORT_HTML)
check("report: a bare mailbox fragment such as management@ is scrubbed too",
      "@" not in report.scrub("write to management@ only", set()))
check("report: has the six sections", all(x in REPORT_HTML for x in
      ("Headline", "The funnel", "Batch 1", "Shortlist", "Blocked on a decision", "Next 10 days")))
check("report: says to run the shortlist when out/shortlist.csv is absent",
      "run enrich.py batch --csv first" in REPORT_HTML)
check("report: no external request in src or href",
      "http://" not in REPORT_HTML and "https://" not in REPORT_HTML
      and "<script" not in REPORT_HTML.lower())
check(f"report: under 200 KB and under 2s (rendered in {seconds:.2f}s)",
      len(REPORT_HTML.encode("utf-8")) < 200_000 and seconds < 2)

# ---------- round 2 W1: import another sender's suppression and contacted lists ----------
import import_lists  # noqa: E402
import writer_lock  # noqa: E402
from sources import _common  # noqa: E402

# an organisation already in our pipeline before the import, on a domain the import will block
pl.add_org(ns(id="org-m", name="ORG-M", domain="https://www.vereniging.voorbeeld.nl/", city="Delft",
              country="NL", segment="nonprofit", tier=2, card=None))
pl.add_contact(ns(org="org-m", id="org-m-p1", name="Jan Voorbeeld", title="Directeur",
                  email="jan@vereniging.voorbeeld.nl", source="https://vereniging.voorbeeld.nl/team",
                  allow_other_domain=False))
pl.add_touch(ns(org="org-m", contact="org-m-p1", kind="first", workflows=["the intake", "the funder report"]))
p = tenant.load(tenant.PIPELINE)
org_m = next(o for o in p["orgs"] if o["id"] == "org-m")
t_m = org_m["touches"][0]
(T / t_m["body"]).write_text(GOOD_B, encoding="utf-8")
t_m.update(status="drafted", draft_id=f"d-{t_m['id']}", drafted=dt.date.today().isoformat())
tenant.save(tenant.PIPELINE, p)
check("import: before the import the organisation is not held by suppression",
      "organisation is on the suppression list" not in send.content_and_contact_reasons(org_m, t_m, dt.date.today()))

IMP = TMP / "mats"
IMP.mkdir()
(IMP / "suppressed.csv").write_text(
    "email,domain,reason,date\n"
    "jan@stichting.voorbeeld.nl,stichting.voorbeeld.nl,stop-request,2026-11-20\n"
    "piet@stichting.voorbeeld.nl,stichting.voorbeeld.nl,bounce-permanent,2026-11-21\n"
    "kees@voorbeeld.nl,,bounce-permanent,2026-11-21\n"
    "geen-adres,voorbeeld.nl,stop-request,2026-11-21\n"
    "anna@post.voorbeeld.nl,post.voorbeeld.nl,stop-request,2026-11-22\n", encoding="utf-8")
(IMP / "contacted.csv").write_text(
    "key,domain,name\n"
    "stichtingvoorbeeld,stichting.voorbeeld.nl,Stichting Voorbeeld\n"
    "verenigingvoorbeeld,https://www.vereniging.voorbeeld.nl/,Vereniging Voorbeeld\n"
    "zonderdomein,,Stichting Zonder Domein\n"
    ",,\n"
    "orgc,orgc.de,ORG-C\n", encoding="utf-8")
import_lists.SHARED_EXACT.add("post.voorbeeld.nl")  # stands in for gmail.com without a real-looking address
before = (T / "private" / "suppression.private.yaml").read_text(encoding="utf-8")
buf = io.StringIO()
with redirect_stdout(buf):
    dry = import_lists.run(IMP / "suppressed.csv", IMP / "contacted.csv", apply=False)
dry_out = buf.getvalue()
check("import: dry run writes nothing",
      (T / "private" / "suppression.private.yaml").read_text(encoding="utf-8") == before)
check("import: dry run prints counts only, never an address, domain or name",
      "@" not in dry_out and "voorbeeld" not in dry_out.lower() and "zonder" not in dry_out.lower()
      and "orgc" not in dry_out)
check("import: dry-run counts (4 new addresses, 2 new domains, 3 known, 2 without domain, 2 malformed)",
      (dry["rows"], dry["new_addresses"], dry["new_domains"], dry["new_names"], dry["already_known"],
       dry["no_domain"], dry["shared_provider"], dry["malformed"]) == (10, 4, 2, 1, 3, 2, 1, 2))

writer_lock.acquire("sync")
try:
    with redirect_stdout(io.StringIO()):
        import_lists.run(IMP / "suppressed.csv", IMP / "contacted.csv", apply=True, wait=0)
    check("import: --apply waits for the writer lock and refuses while another seat holds it", False)
except SystemExit:
    check("import: --apply waits for the writer lock and refuses while another seat holds it",
          (T / "private" / "suppression.private.yaml").read_text(encoding="utf-8") == before)
writer_lock.release("sync")

with redirect_stdout(io.StringIO()):
    applied = import_lists.run(IMP / "suppressed.csv", IMP / "contacted.csv", apply=True, wait=0)
supp = tenant.load(tenant.SUPPRESSION)
check("import: --apply merges addresses and domains with reason imported-mats and the original date",
      supp["domains"].get("stichting.voorbeeld.nl") == "imported-mats 2026-11-20"
      and supp["addresses"].get("piet@stichting.voorbeeld.nl") == "imported-mats 2026-11-21"
      and supp["domains"].get("vereniging.voorbeeld.nl") == "imported-mats")
check("import: an existing entry is never overwritten", supp["domains"].get("orgc.de") == "opted out")
check("import: a shared mail provider is never blocked as a domain, its address still is",
      "post.voorbeeld.nl" not in supp["domains"] and "anna@post.voorbeeld.nl" in supp["addresses"])
check("import: a row without a domain keeps its name key under names:, no domain guessed",
      supp.get("names") == ["zonderdomein"] and not any("zonder" in d for d in supp["domains"]))
check("import: the malformed row adds nothing", "geen-adres" not in supp["addresses"])
with redirect_stdout(io.StringIO()):
    again = import_lists.run(IMP / "suppressed.csv", IMP / "contacted.csv", apply=True, wait=0)
check("import: a second run adds nothing (idempotent)",
      again["new_addresses"] == again["new_domains"] == again["new_names"] == 0
      and tenant.load(tenant.SUPPRESSION) == supp)
import_lists.SHARED_EXACT.discard("post.voorbeeld.nl")
check("import: gmail.com and hotmail.* count as shared providers",
      import_lists.is_shared_provider("gmail.com") and import_lists.is_shared_provider("hotmail.nl")
      and not import_lists.is_shared_provider("stichting.voorbeeld.nl"))

# the imported domains are blocked everywhere a target can enter or leave
offered = _common.add_rows([{"name": "Stichting Voorbeeld", "website": "https://www.stichting.voorbeeld.nl/",
                             "city": "Delft", "segment": "nonprofit"}], "selftest", dry_run=True)
check("import: add_rows skips a target on an imported domain", offered["added"] == 0 and offered["dup"] == 1)
try:
    pl.add_org(ns(id="org-n", name="ORG-N", domain="stichting.voorbeeld.nl", city="Delft", country="NL",
                  segment="nonprofit", tier=2, card=None))
    check("import: pipeline add-org refuses an imported domain", False)
except SystemExit:
    check("import: pipeline add-org refuses an imported domain", True)
p = tenant.load(tenant.PIPELINE)
org_m = next(o for o in p["orgs"] if o["id"] == "org-m")
check("import: send.py holds a touch to an organisation on an imported domain",
      "organisation is on the suppression list" in send.content_and_contact_reasons(org_m, org_m["touches"][0],
                                                                                    dt.date.today()))
with redirect_stdout(io.StringIO()):
    held = send.cmd_ready(ns(touch=org_m["touches"][0]["id"]))
check("import: send.py ready refuses it (exit 2) and it never reaches ready",
      held == 2 and send.find(tenant.load(tenant.PIPELINE), org_m["touches"][0]["id"])[1]["status"] != "ready")

# ---------- round 2 W2: the inbox-triage patch, tested against a patched copy ----------
import subprocess  # noqa: E402

# (the inbox-triage patch test read the private repo's history; the patch itself is merged)

# ---------- round 2 W3: tick.py (one scheduler pass) and settle ----------
import re  # noqa: E402

import tick  # noqa: E402

WED, SAT = dt.date(2026, 11, 25), dt.date(2026, 11, 28)
LIM = {"send_weekdays": ["mon", "tue", "wed", "thu", "fri"], "send_window": ["08:30", "16:30"],
       "last_send_date": "2026-12-22"}


def at(d, hm):
    return dt.datetime.combine(d, dt.time.fromisoformat(hm))


check("tick: STOP means nothing starts", tick.decide(at(WED, "09:05"), LIM, {}, "auto-pause")[0] is None
      and "STOP" in tick.decide(at(WED, "09:05"), LIM, {}, "auto-pause")[1])
check("tick: Saturday is not a send day", tick.decide(at(SAT, "09:05"), LIM, {}, None) == (None, "not a send day"))
check("tick: after last_send_date nothing runs",
      tick.decide(at(dt.date(2026, 12, 23), "09:05"), LIM, {}, None) == (None, "after last_send_date"))
check("tick: before the window nothing runs", "outside the send window" in tick.decide(at(WED, "07:00"), LIM, {}, None)[1])
check("tick: inside the window but before the first slot", tick.decide(at(WED, "08:45"), LIM, {}, None)
      == (None, "no slot due (next 09:00)"))
check("tick: 09:05 runs the 09:00 slot", tick.decide(at(WED, "09:05"), LIM, {}, None)[0] == "09:00")
check("tick: a missed slot runs first, earliest first, and says how many are behind",
      tick.decide(at(WED, "12:00"), LIM, {}, None) == ("09:00", "slot 09:00 due, 1 missed slot(s) behind it"))
check("tick: a slot already run is not run again",
      tick.decide(at(WED, "12:00"), LIM, {"2026-11-25": {"09:00": {}}}, None)[0] == "11:30")
check("tick: after the window ends, missed slots are dropped, not run late",
      tick.decide(at(WED, "16:45"), LIM, {}, None)[0] is None)
check("tick: a slot outside the send window never counts",
      tick.slots(dict(LIM, tick_slots=["07:00", "09:00", "17:00"])) == ["09:00"])

# run_tick against a stub send.py that records its arguments
STUB_LOG = TMP / "stub-send.log"
STUB = TMP / "stub_send.py"
STUB.write_text(
    "import sys, pathlib\n"
    f"pathlib.Path(r'{STUB_LOG}').open('a').write(' '.join(sys.argv[1:]) + '\\n')\n"
    "if 'fail' in pathlib.Path(r'" + str(TMP / "stub-mode") + "').read_text():\n"
    "    print('SEND FAILED org-x-p1-1: connection reset'); sys.exit(1)\n"
    "print('would send nothing'); print('run done: 2 sent')\n", encoding="utf-8")
(TMP / "stub-mode").write_text("ok", encoding="utf-8")
tick.SEND = [sys.executable, str(STUB)]
stop_saved = tenant.STOP.read_text(encoding="utf-8") if tenant.STOP.exists() else None
tenant.STOP.unlink(missing_ok=True)


def stub_calls():
    return STUB_LOG.read_text().splitlines() if STUB_LOG.exists() else []


import pacing  # noqa: E402

_cap_w = pacing.daily_cap(WED)[0]
_sent_w = sum(1 for r in pacing.sent_rows() if r[0].startswith(WED.isoformat()))
N_EXP = -(-max(0, _cap_w - _sent_w) // 4)  # 09:05: this pass + 11:30, 14:00, 16:00
with redirect_stdout(io.StringIO()):
    rc1 = tick.run_tick(now=at(WED, "09:05"))
ticks_now = tick.load_ticks()["2026-11-25"]["09:00"]
check("tick: a due slot runs send.py run --max <cap left / passes left> as a subprocess",
      rc1 == 0 and N_EXP > 0 and stub_calls() == [f"run --max {N_EXP}"])
check("tick: ticks.yaml records the slot with exit code and the send summary",
      ticks_now.get("exit") == 0 and ticks_now.get("summary") == "run done: 2 sent" and ticks_now.get("started"))
check("tick: one status line, naming the slot and the result",
      tick.STATUS.read_text(encoding="utf-8").count("\n") == 1
      and "slot 09:00 due: send.py exit 0, run done: 2 sent" in tick.STATUS.read_text(encoding="utf-8"))
with redirect_stdout(io.StringIO()):
    tick.run_tick(now=at(WED, "09:20"))
check("tick: the next pass in the same slot does not run it again",
      len(stub_calls()) == 1 and "no slot due" in tick.STATUS.read_text(encoding="utf-8"))
with redirect_stdout(io.StringIO()):
    tick.run_tick(now=at(WED, "11:35"), dry_run=True, max_n=3)
check("tick: --dry-run and --max are passed on to send.py", stub_calls()[-1] == "run --max 3 --dry-run")
check("R4: a dry-run pass does not record its slot, so it never uses one up",
      "11:30" not in tick.load_ticks()["2026-11-25"])

tick.LOCKF.write_text("pid 1\n", encoding="utf-8")
with redirect_stdout(io.StringIO()):
    tick.run_tick(now=at(WED, "14:05"))
check("tick: a fresh lock means another pass is running: nothing starts",
      len(stub_calls()) == 2 and "another tick is running" in tick.STATUS.read_text(encoding="utf-8")
      and "14:00" not in tick.load_ticks()["2026-11-25"])
old_time = __import__("time").time() - (tick.STALE_MINUTES + 5) * 60
os.utime(tick.LOCKF, (old_time, old_time))
with redirect_stdout(io.StringIO()):
    tick.run_tick(now=at(WED, "14:05"))
check("tick: a stale lock from a crashed pass is cleared and the slot runs",
      len(stub_calls()) == 3 and not tick.LOCKF.exists())

tenant.STOP.write_text("auto-pause: bounce rate\n", encoding="utf-8")
with redirect_stdout(io.StringIO()):
    tick.run_tick(now=at(WED, "16:05"))
check("tick: STOP present means send.py is not started", len(stub_calls()) == 3
      and "STOP present" in tick.STATUS.read_text(encoding="utf-8"))
tenant.STOP.unlink()

(TMP / "stub-mode").write_text("fail", encoding="utf-8")
with redirect_stdout(io.StringIO()):
    rc_fail = tick.run_tick(now=at(WED, "16:05"))
rec = tick.load_ticks()["2026-11-25"]["14:00"]  # 11:30 ran at 14:05 (its dry run did not use it up)
check("tick: a failed send is recorded with its touch id, exit 1, and not re-run",
      rc_fail == 1 and rec.get("failed") == ["org-x-p1-1"] and rec.get("exit") == 1)

tick.SEND = [str(TMP / "no-such-python.exe")]
crashed = False
try:
    with redirect_stdout(io.StringIO()):
        tick.run_tick(now=at(dt.date(2026, 11, 26), "09:05"))
except OSError:
    crashed = True
rec = tick.load_ticks().get("2026-11-26", {}).get("09:00", {})
check("tick: a crash after start leaves the slot recorded (started, never finished) and the lock released",
      crashed and rec.get("started") and "finished" not in rec and not tick.LOCKF.exists())
tick.SEND = [sys.executable, str(STUB)]
(TMP / "stub-mode").write_text("ok", encoding="utf-8")
with redirect_stdout(io.StringIO()):
    tick.run_tick(now=at(dt.date(2026, 11, 26), "09:30"))
check("tick: ...so the crashed slot is never run a second time", len(stub_calls()) == 4)
TICK_SRC = (HERE / "tick.py").read_text(encoding="utf-8")
check("tick: tick.py never imports send.py", not re.search(r"^\s*(import send\b|from send import)", TICK_SRC, re.M))

# the real send.py, dry run, as tick runs it (no Gmail call is possible in --dry-run)
tick.SEND = [sys.executable, str(HERE / "send.py")]
log_before = tenant.SENT_LOG.read_text(encoding="utf-8") if tenant.SENT_LOG.exists() else ""
with redirect_stdout(io.StringIO()):
    rc_real = tick.run_tick(now=at(dt.date(2026, 11, 27), "09:05"), dry_run=True, max_n=1)
check("tick: with the real send.py --dry-run the pass ends cleanly and the sent log is unchanged",
      rc_real == 0 and "send.py exit 0, run done" in tick.STATUS.read_text(encoding="utf-8")
      and "2026-11-27" not in tick.load_ticks()
      and (tenant.SENT_LOG.read_text(encoding="utf-8") if tenant.SENT_LOG.exists() else "") == log_before)

# settle: list, never retry, never change
p_saved = tenant.PIPELINE.read_text(encoding="utf-8")
p = tenant.load(tenant.PIPELINE)
orgs_by = {o["id"]: o for o in p["orgs"]}
orgs_by["org-m"]["touches"][0]["status"] = "sending"
ta = orgs_by["org-a"]["touches"][0]
lost = dict(ta, id="org-a-p1-9", draft_id="d-lost", status="sent", sent="2026-11-25T10:00:00")
orgs_by["org-a"]["touches"].append(lost)
fail_t = dict(ta, id="org-x-p1-1", draft_id="d-x", status="ready")
orgs_by["org-a"]["touches"].append(fail_t)
tenant.save(tenant.PIPELINE, p)
with tenant.SENT_LOG.open("a", encoding="utf-8") as fh:
    fh.write("2026-11-25T11:00:00\torg-b\torg-b-ghost-1\tfirst\tA\t2\td-ghost\n")
state_before = [x.read_text(encoding="utf-8") for x in (tenant.PIPELINE, tenant.SENT_LOG, tick.TICKS)]
calls_before = len(stub_calls())
buf = io.StringIO()
with redirect_stdout(buf):
    rc_settle = tick.settle()
listed = {r[0]: r[4] for r in tick.settle_rows()}
check("settle: a touch left as sending is listed", "sending" in listed.get(org_m["touches"][0]["id"], ""))
check("settle: a sent touch whose draft id is missing from the sent log is listed",
      "nor the touch is in the sent log" in listed.get("org-a-p1-9", ""))
check("settle: a touch send.py reported as SEND FAILED is listed", "SEND FAILED" in listed.get("org-x-p1-1", ""))
check("settle: a sent-log row the pipeline does not know is listed", "org-b-ghost-1" in listed)
check("settle: a properly recorded send is not listed", "org-a-p1-1" not in listed)
check("settle: exit 2 when something needs checking, and it tells the human not to re-send",
      rc_settle == 2 and "do not re-send" in buf.getvalue())
check("settle: changes nothing and starts nothing (no retry)",
      [x.read_text(encoding="utf-8") for x in (tenant.PIPELINE, tenant.SENT_LOG, tick.TICKS)] == state_before
      and len(stub_calls()) == calls_before and "send_draft" not in TICK_SRC and "gmail_draft" not in TICK_SRC)
tenant.PIPELINE.write_text(p_saved, encoding="utf-8")
if stop_saved is not None:
    tenant.STOP.write_text(stop_saved, encoding="utf-8")

# ---------- round 2 W4: template D in German, job E, and the code renderer ----------
import json  # noqa: E402

import render_first_d as rfd  # noqa: E402

DE_DIR = TMP / "digests-e"
DE_DIR.mkdir()
DIG_NL = ("# stichting.voorbeeld.nl (nl, 4 pages read)\n"
          "WORKFLOW: vrijwilligers worden elke maand met de hand aan scholen gekoppeld "
          "[https://stichting.voorbeeld.nl/vrijwilligers]\n")
DIG_DE = ("# verein-beispiel.de (de, 3 pages read)\n"
          "WORKFLOW: Anmeldungen fuer Kurse kommen per Formular und werden von Hand eingetragen "
          "[https://verein-beispiel.de/kurse]\n")
(DE_DIR / "stichting.voorbeeld.nl.digest.md").write_text(DIG_NL, encoding="utf-8")
(DE_DIR / "verein-beispiel.de.digest.md").write_text(DIG_DE, encoding="utf-8")
REC_NL = {"domain": "stichting.voorbeeld.nl",
          "middle": "you match new volunteers to schools by hand every month",
          "area": "matching volunteers to schools", "source_url": "https://stichting.voorbeeld.nl/vrijwilligers"}
REC_DE = {"domain": "verein-beispiel.de",
          "middle": "Sie Kursanmeldungen aus dem Formular von Hand eintragen",
          "area": "das Eintragen der Kursanmeldungen", "source_url": "https://verein-beispiel.de/kurse"}

check("job E: a good record is valid", vh.validate_e(REC_NL, DIG_NL) == [])
check("job E: a good German record (starts with Sie) is valid", vh.validate_e(REC_DE, DIG_DE) == [])
check("job E: '. ' inside the middle line fails",
      any("one sentence" in x for x in vh.validate_e({**REC_NL, "middle": "you match volunteers. It works"}, DIG_NL)))
check("job E: a middle line starting with 'The' or a capital fails",
      vh.validate_e({**REC_NL, "middle": "the volunteers are matched by hand"}, DIG_NL)
      and vh.validate_e({**REC_NL, "middle": "You match volunteers"}, DIG_NL))
check("job E: a German middle line starting with 'Die' fails",
      vh.validate_e({**REC_DE, "middle": "Die Anmeldungen kommen per Formular"}, DIG_DE))
check("job E: a number fails", vh.validate_e({**REC_NL, "middle": "you match 40 volunteers by hand"}, DIG_NL))
check("job E: a banned phrase from lint_email fails",
      any("banned phrase" in x for x in vh.validate_e({**REC_NL, "middle": "you leverage volunteers"}, DIG_NL)))
check("job E: a marketing word fails",
      any("marketing" in x for x in vh.validate_e({**REC_NL, "middle": "you run an innovative matching scheme"}, DIG_NL)))
check("job E: an area over 10 words fails",
      vh.validate_e({**REC_NL, "area": "one two three four five six seven eight nine ten eleven"}, DIG_NL))
check("job E: a source_url the digest does not contain fails",
      any("substring" in x for x in vh.validate_e({**REC_NL, "source_url": "https://stichting.voorbeeld.nl/x"}, DIG_NL)))
check("job E: a skip with a reason is valid, without one it is not",
      vh.validate_e({"domain": "stichting.voorbeeld.nl", "skip": "no workflow on the pages"}, DIG_NL) == []
      and vh.validate_e({"domain": "stichting.voorbeeld.nl", "skip": ""}, DIG_NL))
ctx_e = vh.context_text()
pe = vh.build_prompt_e(ctx_e, DIG_NL)
check("job E: the context doc carries job E and its prompt has the rule, the Never list and the digest",
      "E. **Middle line" in ctx_e and "E. **Middle line" in pe and "## Never" in pe and "stichting.voorbeeld.nl" in pe
      and "A. **Verdict.**" not in pe and "E. **Middle line" not in vh.build_prompt(ctx_e, DIG_NL))
OUTS = TMP / "job-e.jsonl"
OUTS.write_text("\n".join([json.dumps(REC_NL), json.dumps(REC_DE),
                           json.dumps({**REC_NL, "middle": "The 40 volunteers are great. Really"})]) + "\n",
                encoding="utf-8")
with redirect_stdout(io.StringIO()) as buf_e:
    ve = vh.run_e(vh.check_e(vh.read_outputs(OUTS), vh.digests(DE_DIR)))
check("job E: the harness prints the fraction valid (2/3)", ve == (2, 3) and "job E valid: 2/3 (67%)" in buf_e.getvalue())
env_e = {k: v for k, v in os.environ.items() if k != "VERDICT_MODEL"}
cli_e = subprocess.run([sys.executable, str(HERE / "verdict_harness.py"), "--job", "E", "--outputs", str(OUTS),
                        "--digests", str(DE_DIR)], capture_output=True, text=True, env=env_e)
check("job E: the CLI validates an outputs file with no model and exits 1 on an invalid record",
      cli_e.returncode == 1 and "job E valid: 2/3" in cli_e.stdout)

en_t = (T / "templates" / "first-D.en.md").read_text(encoding="utf-8")
de_t = (T / "templates" / "first-D.de.md").read_text(encoding="utf-8")
check("template D: the German version has the same claims and slots as the English one",
      sorted(re.findall(r"\[claim:[^\]]+\]", en_t)) == sorted(re.findall(r"\[claim:[^\]]+\]", de_t))
      and sorted(set(re.findall(r"\{[^}]+\}", en_t))) == sorted(set(re.findall(r"\{[^}]+\}", de_t)))
      and "[src:URL]" in de_t)
check("template D: the German version uses Sie, never du",
      not re.search(r"\b(du|dich|dir|dein\w*|euch|euer\w*)\b", de_t.lower()) and "Ihr" in de_t)
email_en = rfd.render(REC_NL, "Stichting Voorbeeld", digest_text=DIG_NL)
e_en, w_en, _ = lint_email.lint(email_en, followup=False, lang="en")
check(f"render D: the English email passes lint_email ({'; '.join(e_en + w_en) or 'clean'})", not e_en and not w_en)
check("render D: it keeps the tags and fills org, middle, area, source and the booking link",
      "[claim:ROLE]" in email_en and "[src:https://stichting.voorbeeld.nl/vrijwilligers]" in email_en
      and email_en.startswith("Subject: Stichting Voorbeeld:") and "Dear Stichting Voorbeeld team," in email_en
      and "interested in how you match new volunteers to schools by hand every month." in email_en
      and "matching volunteers to schools off your team" in email_en
      and "https://calendar.app.google/selftest" in email_en)
email_de = rfd.render(REC_DE, "Verein Beispiel", lang="de", greeting="Sehr geehrte Frau Beispiel,",
                      digest_text=DIG_DE)
e_de, w_de, _ = lint_email.lint(email_de, followup=False, lang="de")
check(f"render D: the German email passes lint_email --lang de ({'; '.join(e_de + w_de) or 'clean'})",
      not e_de and not w_de)
check("render D: a contact greeting replaces the team greeting",
      "Sehr geehrte Frau Beispiel," in email_de and "Sehr geehrtes Team von" not in email_de)


def render_refused(rec, **kw):
    try:
        rfd.render(rec, "Stichting Voorbeeld", **kw)
        return False
    except rfd.RenderError:
        return True


check("render D: an invalid record is refused, not rendered",
      render_refused({**REC_NL, "middle": "The 40 volunteers. Great"}, digest_text=DIG_NL))
check("render D: a skip record is refused", render_refused({"domain": "stichting.voorbeeld.nl", "skip": "no workflow"}))
check("render D: a source the digest does not contain is refused",
      render_refused({**REC_NL, "source_url": "https://stichting.voorbeeld.nl/verzonnen"}, digest_text=DIG_NL))
check("render D: a greeting that is not one line ending in a comma is refused",
      render_refused(REC_NL, greeting="Dear Jan\nVoorbeeld"))
real_config = tenant.config
tenant.config = lambda: {"booking_link": "TODO"}
check("render D: no booking link in tenant.yaml means no email", render_refused(REC_NL))
tenant.config = real_config
REC_FILE = TMP / "rec.json"
REC_FILE.write_text(json.dumps(REC_NL), encoding="utf-8")
cli_r = subprocess.run([sys.executable, str(HERE / "render_first_d.py"), "--record", str(REC_FILE), "--org",
                        "Stichting Voorbeeld", "--out", str(TMP / "d-1.txt")], capture_output=True, text=True)
check("render D: the CLI writes the file and its lint passes (exit 0)",
      cli_r.returncode == 0 and (TMP / "d-1.txt").read_text(encoding="utf-8") == email_en)

# ---------- round 2 W5: prepush_check.py against a throwaway git repo ----------
import prepush_check  # noqa: E402

GR = TMP / "prepush-repo"
(GR / "tenants" / "t" / "private").mkdir(parents=True)
(GR / "tenants" / "t" / "cards").mkdir()
(GR / "tenants" / "t" / "state").mkdir()
(GR / "docs").mkdir()
(GR / "data").mkdir()
# addresses that are not invented-domain ones are built at run time, so this file itself stays clean
SENDER = "outreach" + "@" + "kit-sender.nl"
LEAK1, LEAK2 = "jan" + "@" + "stichting-echt.nl", "info" + "@" + "vereniging-echt.de"
NAME = "Jan van Voorbeeldstraat"
(GR / "tenants" / "t" / "tenant.yaml").write_text(f"sender:\n  address: {SENDER}\n", encoding="utf-8")
(GR / "tenants" / "t" / "private" / "contacts.private.yaml").write_text(
    f"c1:\n  name: {NAME}\n  email: {LEAK1}\nc2:\n  name: Jan\n", encoding="utf-8")
(GR / "docs" / "ok.md").write_text(
    "Write to jan@voorbeeld.nl, info@team.voorbeeld.nl, a@example.org or b@kit.example. Bounces come from "
    "mailer-daemon@googlemail.com. Jan said hello.\n", encoding="utf-8")
(GR / "docs" / "allowed.md").write_text(f"The sending inbox is {SENDER}.\n", encoding="utf-8")
(GR / "docs" / "leak.md").write_text(f"Write to {LEAK1}, or {LEAK2}, or again {LEAK1}.\n", encoding="utf-8")
(GR / "tenants" / "t" / "cards" / "x.md").write_text(f"CONTACT: {NAME.lower()}, director\n", encoding="utf-8")
(GR / "tenants" / "t" / "state" / "sent.log").write_text("row\n", encoding="utf-8")
(GR / "data" / "x.csv").write_text("a,b\n", encoding="utf-8")
(GR / "out").mkdir()
(GR / "out" / "report.html").write_text("<p>status</p>\n", encoding="utf-8")
subprocess.run(["git", "init", "-q"], cwd=GR, check=True)
subprocess.run(["git", "add", "-f", "docs", "tenants/t/tenant.yaml", "tenants/t/cards", "tenants/t/state", "data", "out"],
               cwd=GR, check=True)
flags = {(f[0], f[1].split()[0]): f[2] for f in prepush_check.scan(GR)}
check("prepush: an address outside the invented domains is flagged, counted once per address",
      flags.get(("docs/leak.md", "email")) == 2)
check("prepush: voorbeeld.nl, example.*, reserved test domains, mailer-daemon and the tenant allow-list pass",
      not any(k[0] in ("docs/ok.md", "docs/allowed.md", "tenants/t/tenant.yaml") for k in flags))
check("prepush: a contact's name from contacts.private.yaml is flagged, a one-word name is ignored",
      flags.get(("tenants/t/cards/x.md", "contact")) == 1 and not any(k[0] == "docs/ok.md" for k in flags))
check("prepush: a tracked file under state/ or data/ is flagged",
      ("tenants/t/state/sent.log", "tracked") in flags and ("data/x.csv", "tracked") in flags)
check("R7: prepush fails on a tracked report*.html", ("out/report.html", "report") in flags)
check("R7: no report*.html is tracked in this repo", not [f for f in subprocess.run(
    ["git", "ls-files"], cwd=HERE.parent, capture_output=True, text=True).stdout.splitlines()
    if prepush_check.REPORT_PAGE.search(f)])
check("prepush: the untracked contacts file itself is never scanned as a tracked file",
      not any(k[0].endswith("contacts.private.yaml") for k in flags))
cli_p = subprocess.run([sys.executable, str(HERE / "prepush_check.py"), "--repo", str(GR)], capture_output=True, text=True)
check("prepush: exit 1, and the output has paths and counts only (no address, no name)",
      cli_p.returncode == 1 and "@" not in cli_p.stdout and "voorbeeldstraat" not in cli_p.stdout.lower()
      and "docs/leak.md" in cli_p.stdout)
(GR / "docs" / "leak.md").write_text("Write to jan@voorbeeld.nl.\n", encoding="utf-8")
(GR / "tenants" / "t" / "cards" / "x.md").write_text("CONTACT: the director\n", encoding="utf-8")
subprocess.run(["git", "rm", "-q", "--cached", "tenants/t/state/sent.log", "data/x.csv", "out/report.html"], cwd=GR,
               check=True)
cli_ok = subprocess.run([sys.executable, str(HERE / "prepush_check.py"), "--repo", str(GR)], capture_output=True,
                        text=True)
check("prepush: once cleaned, exit 0", cli_ok.returncode == 0 and "clean" in cli_ok.stdout)

# ---------- round 3: audit fixes ----------
P_ROUND3 = tenant.PIPELINE.read_text(encoding="utf-8")
LOG_ROUND3 = tenant.SENT_LOG.read_text(encoding="utf-8") if tenant.SENT_LOG.exists() else ""
tenant.STOP.unlink(missing_ok=True)
tenant.SENT_LOG.write_text("", encoding="utf-8")  # the settle test above left a row dated in the future
pl.add_org(ns(id="org-r", name="Stichting Ronde Drie", domain="rondedrie.voorbeeld.nl", city="Delft", country="NL",
              segment="nonprofit", tier=2, card=None))
pl.add_contact(ns(org="org-r", id="org-r-p1", name="Rien Drie", title="Directeur", email="rien@rondedrie.voorbeeld.nl",
                  source="https://rondedrie.voorbeeld.nl/team", allow_other_domain=False))
pl.add_touch(ns(org="org-r", contact="org-r-p1", kind="first", workflows=["the intake", "the funder report"]))
R_ID = "org-r-p1-1"


def only_ready(status="ready"):
    """org-r's touch in `status`; every other ready touch parked, so a run can only pick org-r."""
    pp = tenant.load(tenant.PIPELINE)
    for o in pp["orgs"]:
        for x in o["touches"]:
            if x["id"] == R_ID:
                (T / x["body"]).write_text(GOOD_B, encoding="utf-8")
                x.update(status=status, draft_id="d-" + R_ID, approved=True, drafted=dt.date.today().isoformat())
            elif x.get("status") == "ready":
                x["status"] = "drafted"
    tenant.save(tenant.PIPELINE, pp)


def r_status():
    return send.find(tenant.load(tenant.PIPELINE), R_ID)[1]["status"]


def quiet_run(**kw):
    with redirect_stdout(io.StringIO()) as out:
        rc = send.cmd_run(ns(**{"dry_run": False, "max": None, **kw}))
    return rc, out.getvalue()


# R1: the sending mark, taken under the sender lock
only_ready()
sent_ids.clear()
stale = send.next_ready(tenant.load(tenant.PIPELINE))  # run A picks the touch ...
quiet_run()  # ... run B sends it first ...
real_next_ready = send.next_ready
send.next_ready = lambda pp: stale  # ... then run A goes on with what it picked,
tenant.SENT_LOG.write_text("", encoding="utf-8")  # its checks made before B's send was logged
_, out_a = quiet_run()
send.next_ready = real_next_ready
check("R1: two runs that picked the same touch send it once", sent_ids == ["d-" + R_ID] and r_status() == "sent"
      and "status is now sent" in out_a)
only_ready()
tenant.SENT_LOG.write_text("", encoding="utf-8")
first_claim, second_claim = send.claim(R_ID), send.claim(R_ID)
check("R1: claim marks the touch sending, and a second claim of it gets nothing",
      first_claim[1]["status"] == "sending" and second_claim[:2] == (None, None) and r_status() == "sending")
sent_ids.clear()
quiet_run()
check("R1: a touch left in sending is never sent again by a run", not sent_ids and r_status() == "sending")
gmail_draft.send_draft, ok_send = (lambda d: (_ for _ in ()).throw(OSError("connection reset"))), gmail_draft.send_draft
only_ready()
tenant.SENT_LOG.write_text("", encoding="utf-8")
_, out_f = quiet_run()
gmail_draft.send_draft = ok_send
check("R1: a failed send leaves the touch sending, sets STOP and says to settle",
      r_status() == "sending" and tenant.STOP.exists() and "tick.py settle" in out_f)
tenant.STOP.unlink(missing_ok=True)
check("R1: settle lists it", "sending" in dict((r[0], r[4]) for r in tick.settle_rows()).get(R_ID, ""))

# R2: every rule again after the random gap, against a stub clock
LIM_SAVED, SUPP_SAVED = tenant.LIMITS.read_text(encoding="utf-8"), tenant.SUPPRESSION.read_text(encoding="utf-8")
CLOCK = [dt.datetime.combine(dt.date.today(), dt.time(10, 0))]
slept = []


def gap_run(during_wait, **limits):
    """One run with a 30 s gap after a send one second ago; during_wait() happens while it sleeps."""
    tenant.save(tenant.LIMITS, {**yaml.safe_load(LIM_SAVED), "gap_seconds": [30, 30], **limits})
    tenant.SENT_LOG.write_text(TAB.join([(CLOCK[0] - dt.timedelta(seconds=1)).isoformat(timespec="seconds"),
                                          "org-other", "org-other-1", "first", "A", "2", "d-other"]) + NL,
                               encoding="utf-8")
    only_ready()
    sent_ids.clear()
    slept.clear()

    def sleeping(sec):
        slept.append(sec)
        CLOCK[0] += dt.timedelta(seconds=sec)
        during_wait()
    send._now, send._sleep = (lambda: CLOCK[0]), sleeping
    try:
        return quiet_run()[1]
    finally:
        send._now, send._sleep = real_now, real_sleep
        tenant.LIMITS.write_text(LIM_SAVED, encoding="utf-8")


real_now, real_sleep = send._now, send._sleep
gap_run(lambda: None)
check("R2: control: with nothing changing in the gap, the run waits and then sends", slept and sent_ids == ["d-" + R_ID])


def suppress_during_wait():
    supp = tenant.load(tenant.SUPPRESSION)
    supp["domains"]["rondedrie.voorbeeld.nl"] = "opted out during the gap"
    tenant.save(tenant.SUPPRESSION, supp)


out_s = gap_run(suppress_during_wait)
check("R2: a suppression recorded during the wait stops that email",
      slept and not sent_ids and "suppression" in out_s and r_status() == "ready")
tenant.SUPPRESSION.write_text(SUPP_SAVED, encoding="utf-8")
out_stop = gap_run(lambda: tenant.STOP.write_text("stopped by hand", encoding="utf-8"))
check("R2: a STOP file written during the wait stops that email",
      slept and not sent_ids and "STOP" in out_stop and r_status() == "ready")
tenant.STOP.unlink(missing_ok=True)


def past_midnight():
    CLOCK[0] += dt.timedelta(days=1)


out_c = gap_run(past_midnight, last_send_date=CLOCK[0].date().isoformat())
check("R2: the clock is read again after the wait (a PC that slept past last_send_date sends nothing)",
      slept and not sent_ids and "after last_send_date" in out_c and r_status() == "ready")

# R3: one send.py run at a time; tick kills a run that hangs
only_ready()
tenant.SENT_LOG.write_text("", encoding="utf-8")
send.RUN_LOCK.write_text("pid 1 since 09:00", encoding="utf-8")
sent_ids.clear()
rc_l, out_l = quiet_run()
check("R3: while another run holds state/send.run.lock, a run exits at once (2) and sends nothing",
      rc_l == 2 and "another send.py run holds" in out_l and not sent_ids and send.RUN_LOCK.exists())
send.RUN_LOCK.unlink()
quiet_run()
check("R3: the run lock is taken and released by a normal run", sent_ids == ["d-" + R_ID] and not send.RUN_LOCK.exists())
real_pause, crashed_run = send.auto_pause_reason, False
send.auto_pause_reason = lambda pp: 1 / 0
try:
    quiet_run()
except ZeroDivisionError:
    crashed_run = True
send.auto_pause_reason = real_pause
check("R3: the run lock is released when the run fails", crashed_run and not send.RUN_LOCK.exists())
check("R3: tick's timeout for send.py is below its own stale-lock age", tick.RUN_TIMEOUT < tick.STALE_MINUTES * 60)
HANG = TMP / "hang_send.py"
HANG.write_text("import time\nprint('started', flush=True)\ntime.sleep(60)\n", encoding="utf-8")
tick.SEND, real_timeout, tick.RUN_TIMEOUT = [sys.executable, str(HANG)], tick.RUN_TIMEOUT, 2
send.RUN_LOCK.write_text("pid of the hung run", encoding="utf-8")
with redirect_stdout(io.StringIO()):
    rc_hang = tick.run_tick(now=at(dt.date(2026, 11, 30), "09:05"))
tick.SEND, tick.RUN_TIMEOUT = [sys.executable, str(HERE / "send.py")], real_timeout
hung = tick.load_ticks()["2026-11-30"]["09:00"]
check("R3: tick kills a send.py that outlives the timeout, records it, sets STOP and frees the run lock",
      rc_hang == 1 and hung.get("exit") == 1 and "killed" in hung.get("summary", "")
      and "killed" in tenant.STOP.read_text(encoding="utf-8") and not send.RUN_LOCK.exists()
      and not tick.LOCKF.exists())
tenant.STOP.unlink(missing_ok=True)

# R5: name-only suppression rows block (W1 imported the key "zonderdomein" with no domain)
check("R5: names normalise: lowercase, legal forms dropped, no spaces or dots",
      import_lists.norm_name("Stichting Zonder  Domein B.V.") == "zonderdomein"
      and import_lists.norm_name("Zonder Domein e.V.") == import_lists.norm_name("ZONDER DOMEIN gmbh") == "zonderdomein"
      and import_lists.norm_name("Zonder Domein Ltd vzw") == "zonderdomein")


def add_org_refused(name, dom):
    try:
        with redirect_stdout(io.StringIO()):
            pl.add_org(ns(id=dom.split(".")[0], name=name, domain=dom, city="Delft", country="NL",
                          segment="nonprofit", tier=2, card=None))
        return False
    except SystemExit as exc:
        return "suppression" in str(exc)


check("R5: pipeline add-org refuses an organisation whose name is a suppressed key",
      add_org_refused("Stichting Zonder Domein", "zonder-domein.voorbeeld.nl"))
check("R5: a near miss (one letter more) is not refused",
      not add_org_refused("Stichting Zonder Domeinen", "domeinen.voorbeeld.nl"))
rows_r5 = [{"name": "Zonder Domein vzw", "website": "https://zd.voorbeeld.nl/", "city": "Delft", "segment": "nonprofit"},
           {"name": "Zonder Domein Noord", "website": "https://zdn.voorbeeld.nl/", "city": "Delft", "segment": "nonprofit"}]
added_r5 = _common.add_rows(rows_r5, "selftest", dry_run=True)
check("R5: add_rows skips a suppressed name on a new domain and keeps the near miss",
      added_r5["added"] == 1 and added_r5["dup"] == 1)
pp = tenant.load(tenant.PIPELINE)
org_r, t_r = send.find(pp, R_ID)
check("R5: send.py holds a touch for an organisation whose name is suppressed",
      "organisation name is on the suppression list" in send.content_and_contact_reasons(
          dict(org_r, name="Zonder Domein GmbH"), t_r, dt.date.today()))
check("R5: ...and not for the near miss",
      "organisation name is on the suppression list" not in send.content_and_contact_reasons(
          dict(org_r, name="Zonder Domeinen GmbH"), t_r, dt.date.today()))

# R6: shared mail providers by exact name only
check("R6: a domain that only starts like a provider is not a shared provider, so it gets blocked",
      not any(import_lists.is_shared_provider(d) for d in ("live.voorbeeld.nl", "outlook.voorbeeld.nl", "yahoo.voorbeeld.nl"))
      and import_lists.plan([], [{"key": "k", "domain": "live.voorbeeld.nl", "name": "N"}], {})[0]["domains"]
      == {"live.voorbeeld.nl": "imported-mats"})
check("R6: the real providers still are",
      all(import_lists.is_shared_provider(d) for d in ("hotmail.nl", "outlook.com", "live.nl", "gmx.de", "yahoo.com")))

# R8: a receipt (auto only by the acknowledgement rule) is recorded like auto: it never stops the follow-up
only_ready("sent")
with redirect_stdout(io.StringIO()):
    gmail_draft.apply_results([("org-r", R_ID, gmail_draft.ACK, "th-r")])
t_ack = send.find(tenant.load(tenant.PIPELINE), R_ID)[1]
check("R8: an auto_ack row leaves the touch sent (the follow-up still goes) and marks auto_reply",
      t_ack["status"] == "sent" and t_ack.get("auto_reply") and not t_ack.get("reply_seen"))
import google_auth  # noqa: E402
check("R8: gmail.modify is a separate constant in google_auth, not in the daily scopes",
      google_auth.MODIFY_SCOPE.endswith("/gmail.modify") and google_auth.MODIFY_SCOPE not in google_auth.GMAIL_SCOPES
      and gmail_draft.MODIFY_SCOPE == google_auth.MODIFY_SCOPE)

# R9a: one warning line naming how many contacts have no lawful basis
CONTACTS_SAVED = tenant.CONTACTS.read_text(encoding="utf-8")
cs = tenant.load(tenant.CONTACTS)
n0 = sum(1 for c in cs.values() if not c.get("basis"))  # an earlier test left contacts without one
for cid in ("org-r-p1", "org-a-p1"):
    cs[cid].pop("basis", None)
tenant.save(tenant.CONTACTS, cs)
with redirect_stdout(io.StringIO()) as out_st:
    send.cmd_status(None)
only_ready()
tenant.SENT_LOG.write_text("", encoding="utf-8")
sent_ids.clear()
_, out_nb = quiet_run()
check("R9a: status and run print one warning line naming the count of contacts without a basis",
      [ln for ln in out_st.getvalue().splitlines() if "no lawful basis" in ln] == [
          f"warn  {n0 + 2} contact(s) have no lawful basis; their emails are held (pipeline.py add-contact --basis)"]
      and sum(f"{n0 + 2} contact(s) have no lawful basis" in ln for ln in out_nb.splitlines()) == 1 and not sent_ids)
tenant.save(tenant.CONTACTS, {k: {**v, "basis": v.get("basis") or "consent: test"} for k, v in cs.items()})
with redirect_stdout(io.StringIO()) as out_ok:
    send.cmd_status(None)
check("R9a: no warning when every contact has a basis", "lawful basis" not in out_ok.getvalue())

# R9b: --basis is stored as typed, braces and all; the default still names its source page
with redirect_stdout(io.StringIO()):
    pl.add_contact(ns(org="org-r", id="org-r-p2", name="Roos Drie", title="Bestuurder", email="roos@rondedrie.voorbeeld.nl",
                      source="https://rondedrie.voorbeeld.nl/team", allow_other_domain=False,
                      basis="consent {asked at an event} for {source}"))
check("R9b: braces in --basis do not crash and are kept; {source} is filled in",
      tenant.load(tenant.CONTACTS)["org-r-p2"]["basis"]
      == "consent {asked at an event} for https://rondedrie.voorbeeld.nl/team")
tenant.CONTACTS.write_text(CONTACTS_SAVED, encoding="utf-8")

# R9c: an unsubscribe also suppresses the domain of a touch already replied to, or already found as a reply
SUPP_R9 = tenant.SUPPRESSION.read_text(encoding="utf-8")
unsub = [msg("Rien Drie <rien@rondedrie.voorbeeld.nl>", subject="unsubscribe")]
only_ready("replied")
found_r = gmail_draft.match_unsubscribes(unsub, tenant.load(tenant.PIPELINE), tenant.load(tenant.CONTACTS), me, {})
check("R9c: a touch in replied gets the opt-out row", found_r.get(R_ID, (0, 0, ""))[2] == "opt_out")
only_ready("sent")
found_h = gmail_draft.match_unsubscribes(unsub, tenant.load(tenant.PIPELINE), tenant.load(tenant.CONTACTS), me,
                                         {R_ID: ("org-r", R_ID, "human", "th-r")})
check("R9c: a touch already found as a reply is turned into the opt-out", found_h[R_ID][2] == "opt_out")
with redirect_stdout(io.StringIO()):
    gmail_draft.apply_results(list(found_r.values()))
check("R9c: ...and applying it suppresses the domain", "rondedrie.voorbeeld.nl" in tenant.load(tenant.SUPPRESSION)["domains"])
tenant.SUPPRESSION.write_text(SUPP_R9, encoding="utf-8")

# R10: the gaps the audit named
only_ready("sending")
tenant.SENT_LOG.write_text("", encoding="utf-8")
pp = tenant.load(tenant.PIPELINE)
org_r, t_r = send.find(pp, R_ID)
with redirect_stdout(io.StringIO()):
    rc_ready = send.cmd_ready(ns(touch=R_ID))
check("R10: a touch in sending is never picked: not a run candidate, held by check, refused by ready, not claimable",
      R_ID not in [t["id"] for _, t in send.next_ready(pp)]
      and "touch status is sending" in send.content_and_contact_reasons(org_r, t_r, dt.date.today())
      and rc_ready == 2 and send.claim(R_ID)[:2] == (None, None) and r_status() == "sending")
for o in pp["orgs"]:
    for x in o["touches"]:
        if x["id"] == R_ID:
            x["status"] = "needs_approval"
cs = tenant.load(tenant.CONTACTS)
cs["org-r-p1"]["name"] = '<img src=x onerror="alert(2)"> Drie & Zn'
tenant.save(tenant.CONTACTS, cs)
pp["orgs"] = [dict(o, name='Stichting "Drie" <b>& Co</b>') if o["id"] == "org-r" else o for o in pp["orgs"]]
tenant.save(tenant.PIPELINE, pp)
with redirect_stdout(io.StringIO()):
    send.cmd_approvals(ns(html=True))
page_r = send.APPROVALS_HTML.read_text(encoding="utf-8")
check("R10: the approvals page escapes the contact's name and the organisation's name",
      "<img" not in page_r and "&lt;img src=x onerror=&quot;alert(2)&quot;&gt; Drie &amp; Zn" in page_r
      and "<b>& Co" not in page_r and "Stichting &quot;Drie&quot; &lt;b&gt;&amp; Co&lt;/b&gt;" in page_r)
tenant.CONTACTS.write_text(CONTACTS_SAVED, encoding="utf-8")
check("R10: the approvals page is written under state/, which git ignores",
      send.APPROVALS_HTML.parent == tenant.STATE and subprocess.run(
          ["git", "check-ignore", "-q", f"tenants/{tenant.NAME}/state/approvals.html"], cwd=HERE.parent).returncode == 0)

tenant.PIPELINE.write_text(P_ROUND3, encoding="utf-8")
tenant.SENT_LOG.write_text(LOG_ROUND3, encoding="utf-8")

# ---------- reply desk (tools/replies.py), Gmail and Calendar stubbed ----------
import email as _em  # noqa: E402

import replies  # noqa: E402


def _rmsg(mid, frm, text, subject="Re: A possible project", labels=None, **headers):
    hs = [{"name": "From", "value": frm}, {"name": "Subject", "value": subject},
          {"name": "Message-ID", "value": f"<{mid}@mail>"}]
    hs += [{"name": k.replace("_", "-"), "value": v} for k, v in headers.items()]
    return {"id": mid, "labelIds": labels or [], "internalDate": str(len(mid)), "snippet": text[:200],
            "payload": {"mimeType": "text/plain", "headers": hs,
                        "body": {"data": _b64.urlsafe_b64encode(text.encode()).decode()}}}


class _Call:
    def __init__(self, fn):
        self.fn = fn

    def execute(self):
        return self.fn()


class FakeDesk:
    """threads().get, drafts() create/get/delete/send, as replies.py calls them."""
    def __init__(self, threads):
        self.th, self.drafts_, self.sent, self.n = threads, {}, [], 0

    def users(self):
        return self

    def threads(self):
        return self

    def drafts(self):
        return self

    def get(self, userId, id, format=None, **_):
        if id in self.th:
            return _Call(lambda: self.th[id])
        if id not in self.drafts_:
            def gone():
                raise RuntimeError("404 draft not found")
            return _Call(gone)
        return _Call(lambda: {"id": id, "message": self.drafts_[id]})

    def create(self, userId, body):
        self.n += 1
        did = f"dr{self.n}"
        m = _em.message_from_bytes(_b64.urlsafe_b64decode(body["message"]["raw"]))
        text = m.get_payload(decode=True).decode("utf-8")
        self.drafts_[did] = {"id": f"m{did}", "threadId": body["message"]["threadId"],
                             "payload": {"mimeType": "text/plain",
                                         "headers": [{"name": k, "value": v} for k, v in m.items()],
                                         "body": {"data": _b64.urlsafe_b64encode(text.encode()).decode()}}}
        return _Call(lambda: {"id": did, "message": {"threadId": body["message"]["threadId"]}})

    def delete(self, userId, id):
        return _Call(lambda: self.drafts_.pop(id, None))

    def list(self, userId, maxResults=None, pageToken=None):  # drafts().list
        return _Call(lambda: {"drafts": [{"id": did, "message": {"id": m["id"], "threadId": m["threadId"]}}
                                         for did, m in self.drafts_.items()]})

    def send(self, userId, body):
        def go():
            m = self.drafts_.pop(body["id"])
            self.sent.append((body["id"], m["threadId"]))
            self.th[m["threadId"]]["messages"].append(_rmsg(f"sent{len(self.sent)}", "Manuel <outreach@180dc.example>", "sent"))
            return {"id": f"sent{len(self.sent)}", "threadId": m["threadId"]}
        return _Call(go)


def _desk_threads():
    first = _rmsg("a1", "Manuel <outreach@180dc.example>", "Dear team, ...", subject="A possible project")
    return {
        "th-yes": {"messages": [first, _rmsg("a2", "Elin Jansen <elin@orgrp.nl>",
                                             "Yes, a call sounds good. Is next Wednesday possible for you?")]},
        "th-dec": {"messages": [first, _rmsg("b2", "Piet <piet@orgdec.nl>",
                                             "Thanks, but we have no budget for this at the moment.")]},
        "th-x": {"messages": [first, _rmsg("c2", "Someone <x@elsewhere.nl>", "Who are you? Tell me more.")]},
    }


pp = tenant.load(tenant.PIPELINE)
for oid, dom, th in (("org-rp", "orgrp.nl", "th-yes"), ("org-dec", "orgdec.nl", "th-dec")):
    pp["orgs"].append({"id": oid, "name": oid.upper(), "domain": dom, "status": "replied", "lang": "en",
                       "touches": [{"id": f"{oid}-p1-1", "contact": f"{oid}-p1", "kind": "first",
                                    "status": "replied", "gmail_thread_id": th}]})
tenant.save(tenant.PIPELINE, pp)
desk = FakeDesk(_desk_threads())
replies._gmail = lambda: desk
REPLY = "Hi Elin,\n\nThank you, Wednesday works well. Would 10:00 or 15:00 suit you?\n\nKind regards,\nManuel\n"


def refused(fn, *args, **kw):
    try:
        fn(*args, **kw)
    except replies.Refused as exc:
        return str(exc)
    return ""


OUTLOOK_NL = ("Goedemiddag, het kan alleen in het Nederlands. En we hebben geen enkel budget. Als er nog wel "
              "interesse is na deze voorwaarden dan lees ik het graag.\n\nCarolien\n\n-----Oorspronkelijk bericht-----\n"
              "Van: Manuel <outreach@180dc.example>\nWould someone be open to a call?")
check("replies: Outlook's Dutch quote block is cut, and a no-budget reply that invites an answer stays open",
      replies.state_of({"messages": [_rmsg("o1", "<carolien@orgnl.nl>", OUTLOOK_NL)]}, me)[0] == "open"
      and "Van:" not in replies.body_text(_rmsg("o1", "<c@orgnl.nl>", OUTLOOK_NL))
      and "bericht" not in replies.body_text(_rmsg("o2", "<c@orgnl.nl>", OUTLOOK_NL.replace("-----Oorspronkelijk ", "\r\n"))))
GMAIL_NL = "Graag, volgende week woensdag?\n\nOp wo 25 nov 2026 om 12:18 schreef Manuel Suhrcke <m@x.org>:\n> Dear team"
check("replies: Gmail's Dutch 'Op ... schreef Name <addr>:' quote line is cut",
      replies.body_text(_rmsg("g1", "<e@orgnl.nl>", GMAIL_NL)) == "Graag, volgende week woensdag?")
listed = [r["thread"] for r in replies.rows(desk)]
check("replies: list shows the open human reply, never the decline or a thread outside the pipeline",
      listed == ["th-yes"])
check("replies: no draft outside an outreach thread", "not an outreach thread" in refused(replies.make_draft, desk, "th-x", REPLY))
check("replies: a plain decline is never answered, not even drafted",
      "decline" in refused(replies.make_draft, desk, "th-dec", REPLY) and not desk.drafts_)
check("replies: the reply lint refuses an em dash and an unfilled slot",
      "dash" in refused(replies.make_draft, desk, "th-yes", REPLY.replace("Thank you,", "Thank you —"))
      and "slot" in refused(replies.make_draft, desk, "th-yes", REPLY.replace("10:00", "{slot1}")))
rec = replies.make_draft(desk, "th-yes", REPLY)
dm = desk.drafts_[rec["draft_id"]]
check("replies: the draft sits in the thread, to the sender, with In-Reply-To and the thread's subject",
      dm["threadId"] == "th-yes" and gmail_draft.header(dm, "To") == "elin@orgrp.nl"
      and gmail_draft.header(dm, "In-Reply-To") == "<a2@mail>" and gmail_draft.header(dm, "Subject") == "Re: A possible project")
check("replies: no send without an approval", "no approval" in refused(replies.send, desk, "th-yes") and not desk.sent)
check("replies: an approval needs Manuel's words", "said" in refused(replies.approve, "th-yes", "  "))
replies.approve("th-yes", "send 1")
dm["payload"]["body"]["data"] = _b64.urlsafe_b64encode(b"Hi Elin, something else entirely.").decode()
check("replies: a draft whose text changed after the approval is not sent",
      "differs" in refused(replies.send, desk, "th-yes") and not desk.sent)
rec = replies.make_draft(desk, "th-yes", REPLY)
check("replies: a new draft voids the old approval", "no approval" in refused(replies.send, desk, "th-yes"))
replies.approve("th-yes", "send 1")
dm = desk.drafts_[rec["draft_id"]]
dm["threadId"] = "th-dec"
check("replies: no send when the draft sits in another thread", "not th-yes" in refused(replies.send, desk, "th-yes"))
dm["threadId"] = "th-yes"
to_h = next(h for h in dm["payload"]["headers"] if h["name"] == "To")
to_h["value"] = "boss@elsewhere.nl"
check("replies: no send to an address outside the thread", "not the sender" in refused(replies.send, desk, "th-yes"))
to_h["value"] = "elin@orgrp.nl"
dm["payload"]["headers"].append({"name": "Cc", "value": "board@orgrp.nl"})
check("replies: no send with a Cc", "Cc" in refused(replies.send, desk, "th-yes"))
dm["payload"]["headers"].pop()
check("replies: an approval older than 12 h is refused",
      "old" in refused(replies.send, desk, "th-yes", now=dt.datetime.now() + dt.timedelta(hours=13)))
desk.th["th-yes"]["messages"].append(_rmsg("a3", "Elin Jansen <elin@orgrp.nl>", "Sorry, on reflection we have no budget for this."))
check("replies: a decline that arrives after the approval stops the send", "decline" in refused(replies.send, desk, "th-yes"))
desk.th["th-yes"]["messages"].pop()
check("replies: send --dry-run sends nothing", "would send" in replies.send(desk, "th-yes", dry_run=True) and not desk.sent)
out_r = replies.send(desk, "th-yes")
check("replies: the approved draft is sent once, in its thread, and logged",
      out_r.startswith("SENT") and desk.sent == [(rec["draft_id"], "th-yes")]
      and "\tsent\tth-yes\torg-rp\telin@orgrp.nl" in replies.LOG.read_text(encoding="utf-8"))
check("replies: the same approval never sends twice", refused(replies.send, desk, "th-yes") and len(desk.sent) == 1)
check("replies: an answered thread leaves the list", replies.rows(desk) == [])


class FakeCal:
    def __init__(self):
        self.made = []

    def events(self):
        return self

    def insert(self, calendarId, body, conferenceDataVersion, sendUpdates):
        self.made.append((body, conferenceDataVersion, sendUpdates))
        return _Call(lambda: {"id": "ev1", "hangoutLink": "https://meet.google.com/x"})

    def list(self, **_):  # an empty calendar: nothing busy, no holds
        return _Call(lambda: {"items": []})


cal = FakeCal()
WHEN = "2026-12-02T10:00"
check("replies: no invite without an approval for that time",
      "approval" in refused(replies.invite, desk, cal, "th-yes", WHEN, 30) and not cal.made)
replies.approve("th-yes", "10:00 for Elin", invite="2026-12-02T15:00")
check("replies: an invite approved for another time is refused",
      "no invite approved" in refused(replies.invite, desk, cal, "th-yes", WHEN, 30) and not cal.made)
replies.approve("th-yes", "10:00 for Elin", invite=WHEN)
with redirect_stdout(io.StringIO()):
    out_i = replies.invite(desk, cal, "th-yes", WHEN, 30)
body_i, ver_i, upd_i = cal.made[0]
check("replies: the invite goes to the thread's sender with a Meet link, and the outcome becomes call",
      out_i.startswith("INVITED elin@orgrp.nl") and body_i["attendees"] == [{"email": "elin@orgrp.nl"}]
      and "createRequest" in body_i["conferenceData"] and ver_i == 1 and upd_i == "all"
      and next(o for o in tenant.load(tenant.PIPELINE)["orgs"] if o["id"] == "org-rp").get("outcome") == "call")
check("replies: an invite approval is used once", refused(replies.invite, desk, cal, "th-yes", WHEN, 30) and len(cal.made) == 1)
rules_r = replies.parse_rules()
mon = dt.date(2026, 11, 29)  # a Sunday: the slots start on Monday 30 Nov
slots_r = replies.candidate_slots(mon, 7, rules_r)
check("replies: slots skip weekends and the Monday and Thursday tutorials",
      slots_r and all(s.weekday() < 5 for s in slots_r)
      and not any(s.weekday() in (0, 3) and s.strftime("%H:%M") == "11:00" for s in slots_r)
      and any(s.weekday() == 1 and s.strftime("%H:%M") == "11:00" for s in slots_r))
busy_r = [(dt.datetime(2026, 11, 30, 9, 45), dt.datetime(2026, 11, 30, 10, 15))]
free_r = replies.free_slots(mon, 1, busy_r)
check("replies: a busy calendar event removes the slots it overlaps",
      dt.datetime(2026, 11, 30, 10, 0) not in free_r and dt.datetime(2026, 11, 30, 9, 30) not in free_r
      and dt.datetime(2026, 11, 30, 14, 0) in free_r)

# ---------- reply automation (2026-11-26): earliest slots, holds, cloud drafts, "send N" / "book N", briefs ----------
import json as _json  # noqa: E402

CLOUD = HERE.parent / "cloud"
FIX = _json.loads((CLOUD / "fixtures" / "slots.json").read_text(encoding="utf-8"))
fx_rules = replies.rules_from(FIX["rules"])
fx_bad = [c["name"] for c in FIX["cases"] if [s.isoformat(timespec="minutes") for s in replies.earliest_slots(
    dt.datetime.fromisoformat(c["now"]), c["events"], fx_rules, c["n"])] != c["expect"]]
check(f"slots: replies.py gives the cloud's answer on all {len(FIX['cases'])} shared cases (both calendars, 'no calls', "
      f"holds, 4 working hours, 2 a day, morning and afternoon, last day)" + (f": FAILED {fx_bad}" if fx_bad else ""),
      not fx_bad)
s_first = replies.earliest_slots(dt.datetime(2026, 11, 30, 8, 0), [], fx_rules, 3)
s_held = [{"title": "Hold: voorbeeld.nl", "start": s.isoformat(timespec="minutes"),
           "end": (s + dt.timedelta(minutes=30)).isoformat(timespec="minutes")} for s in s_first]
s_second = replies.earliest_slots(dt.datetime(2026, 11, 30, 8, 20), s_held, fx_rules, 3)
check("slots: two yeses in the same hour get different slots (a held slot is busy)",
      len(s_first) == 3 and len(s_second) == 3 and not set(s_first) & set(s_second))

NODE = shutil.which("node")
if NODE:
    nt = subprocess.run([NODE, "--test", str(CLOUD / "apps-script" / "test" / "core.test.js")], capture_output=True,
                        text=True, encoding="utf-8")
    nt_pass = re.search(r"(?:# |ℹ )pass (\d+)", nt.stdout)
    check(f"cloud: the Apps Script rules pass their node tests ({nt_pass.group(1) if nt_pass else '?'} passed: decline, "
          "opt-out, ambiguous, 'Tuesday at 10', 48 h holds, two yeses)", nt.returncode == 0)
    render_js = ("const C=require(process.argv[1]);const G=require(process.argv[2]);process.stdout.write(JSON.stringify(["
                 "C.renderOffer(G.templates.offer,'Jan',['2026-12-01T10:00','2026-12-01T14:00','2026-12-03T10:00']),"
                 "C.renderOffer(G.templates.offer,'',['2026-12-01T10:00','2026-12-01T14:00']),"
                 "C.renderConfirm(G.templates.confirm,'Jan','2026-12-01T10:00')]))")
    rj = subprocess.run([NODE, "-e", render_js, str(CLOUD / "apps-script" / "Core.js"), str(CLOUD / "apps-script" / "Config.js")],
                        capture_output=True, text=True, encoding="utf-8")
    rendered = _json.loads(rj.stdout or "[]")
    check("cloud: every text the cloud drafts passes the reply lint", len(rendered) == 3
          and all(not replies.lint_reply(t)[0] for t in rendered))
else:
    check("cloud: node is installed to test the Apps Script rules (cloud/apps-script/test)", False)
cc_env = {k: v for k, v in os.environ.items() if k not in ("OUTREACH_ROOT", "OUTREACH_TENANT")}
cc = subprocess.run([sys.executable, str(HERE / "cloud_config.py"), "--check"], capture_output=True, text=True, env=cc_env)
check("cloud: Config.js matches tenant.yaml and the reply templates (tools/cloud_config.py --check)", cc.returncode == 0)


class HoldCal:
    """Calendar stub: events().list (with privateExtendedProperty) / insert / delete over several calendars."""
    def __init__(self, items=None):
        self.items, self.n, self.invites = list(items or []), 0, []

    def events(self):
        return self

    def list(self, calendarId="primary", privateExtendedProperty=None, **_):
        def go():
            out = []
            for e in self.items:
                p = (e.get("extendedProperties") or {}).get("private") or {}
                if e.get("_cal", "primary") != calendarId or (privateExtendedProperty and not all(
                        p.get(k) == v for k, v in (x.split("=", 1) for x in privateExtendedProperty))):
                    continue
                out.append({k: v for k, v in e.items() if k != "_cal"})
            return {"items": out}
        return _Call(go)

    def insert(self, calendarId, body, conferenceDataVersion=None, sendUpdates=None):
        self.n += 1
        ev = dict(body, id=f"hev{self.n}", _cal=calendarId)
        (self.invites if conferenceDataVersion else self.items).append(ev)
        return _Call(lambda: {"id": ev["id"], "hangoutLink": "https://meet.google.com/y"})

    def delete(self, calendarId, eventId):
        def go():
            self.items = [e for e in self.items if e["id"] != eventId]
            return {}
        return _Call(go)


def _cev(title, start, end, cal="primary", **extra):
    return dict({"summary": title, "start": {"dateTime": start + ":00+01:00"}, "end": {"dateTime": end + ":00+01:00"},
                 "_cal": cal, "id": f"x-{title}-{start}"}, **extra)


PERSONAL = "manuel.prive@voorbeeld.nl"
(T / "private").mkdir(exist_ok=True)
replies.CAL_PRIVATE.write_text(f"busy_calendars: [{PERSONAL}]\n", encoding="utf-8")
hc = HoldCal([_cev("Lecture", "2026-12-01T13:30", "2026-12-01T15:30", cal=PERSONAL),
              {"summary": "No calls", "start": {"date": "2026-12-02"}, "end": {"date": "2026-12-03"}, "_cal": PERSONAL, "id": "nc"}])
ev_r, notes_r, errs_r = replies.read_calendars(hc, dt.datetime(2026, 11, 30), dt.datetime(2026, 12, 24))
check("calendars: the 180DC calendar and the personal calendar are both read, 'no calls' blocks its day",
      not errs_r and len(notes_r) == 2 and any(e.get("title") == "Lecture" for e in ev_r)
      and all(not (dt.datetime(2026, 12, 2) <= s < dt.datetime(2026, 12, 3)) for s in replies.earliest_slots(
          dt.datetime(2026, 12, 1, 8, 0), ev_r, fx_rules, 3)))

# the cloud desk's work, as /replies finds it: an offer draft with 3 holds, and a confirmation after a pick
OFFER_TXT = ("Hi Jan,\n\nThank you, I would be glad to talk. Would one of these times suit you?\n\n"
             "- Tuesday 1 December at 10:00\n- Tuesday 1 December at 16:30\n- Thursday 3 December at 10:00\n\n"
             "Kind regards,\nManuel\n\n--\nManuel Suhrcke, Head of AI\n180 Degrees Consulting Delft & Rotterdam\n")
CONFIRM_TXT = ("Hi Els,\n\nGreat, Friday 4 December at 10:00 it is. I will send you a calendar invite with a Google Meet "
               "link shortly.\n\nKind regards,\nManuel\n\n--\nManuel Suhrcke, Head of AI\n180 Degrees Consulting Delft & Rotterdam\n")


def _cloud_draft(did, thread, to, text):
    desk.drafts_[did] = {"id": f"m{did}", "threadId": thread, "payload": {
        "mimeType": "text/plain", "headers": [{"name": "To", "value": to}, {"name": "Subject", "value": "Re: A possible project"}],
        "body": {"data": _b64.urlsafe_b64encode(text.encode()).decode()}}}


pp = tenant.load(tenant.PIPELINE)
for oid, dom, th in (("org-cl", "voorbeeld.nl", "th-cl"), ("org-pk", "proef.voorbeeld.nl", "th-pk")):
    pp["orgs"].append({"id": oid, "name": oid.upper(), "domain": dom, "status": "replied", "lang": "en",
                       "touches": [{"id": f"{oid}-p1-1", "contact": f"{oid}-p1", "kind": "first",
                                    "status": "replied", "gmail_thread_id": th}]})
tenant.save(tenant.PIPELINE, pp)
first_m = _rmsg("f1", "Manuel <outreach@180dc.example>", "Dear team, ...", subject="A possible project")
desk.th["th-cl"] = {"messages": [first_m, _rmsg("cl2", "Jan de Vries <jan@voorbeeld.nl>", "Yes, please send me a few times.")]}
desk.th["th-pk"] = {"messages": [first_m, _rmsg("pk2", "Els Bakker <els@proef.voorbeeld.nl>", "Yes, a call sounds good."),
                                 _rmsg("pk3", "Manuel <outreach@180dc.example>", "Would one of these suit you?"),
                                 _rmsg("pk4", "Els Bakker <els@proef.voorbeeld.nl>", "Tuesday at 10 works for me.")]}
_cloud_draft("cloud1", "th-cl", "jan@voorbeeld.nl", OFFER_TXT)
_cloud_draft("cloud2", "th-pk", "els@proef.voorbeeld.nl", CONFIRM_TXT)
for s in ("2026-12-01T10:00", "2026-12-01T16:30", "2026-12-03T10:00"):
    replies.create_hold(hc, "th-cl", "voorbeeld.nl", s)
pk_holds = [replies.create_hold(hc, "th-pk", "proef.voorbeeld.nl", "2026-12-04T10:00"),
            replies.create_hold(hc, "th-pk", "proef.voorbeeld.nl", "2026-12-04T14:00")]
next(e for e in hc.items if e["id"] == pk_holds[0]["id"])["extendedProperties"]["private"]["state"] = "picked"

found_r = replies.rows(desk, cal=hc)
replies.save_listing(found_r)
n_cl = next(i for i, r in enumerate(found_r, 1) if r["thread"] == "th-cl")
n_pk = next(i for i, r in enumerate(found_r, 1) if r["thread"] == "th-pk")
r_cl, r_pk = found_r[n_cl - 1], found_r[n_pk - 1]
check("cloud draft: /replies takes over the cloud's offer (its text, linted, and the 3 slots it holds)",
      r_cl["draft"] == "cloud1" and r_cl["draft_source"] == "gmail" and "Thursday 3 December at 10:00" in r_cl["draft_text"]
      and r_cl["offers"] == ["2026-12-01T10:00", "2026-12-01T16:30", "2026-12-03T10:00"] and not r_cl["lint"])
check("cloud draft: after a pick, the list shows the confirmation with the invite ready to book",
      r_pk["draft"] == "cloud2" and r_pk["invite"] == "2026-12-04T10:00" and r_pk["offers"] == [])
check("cloud draft: nothing sends without an approval record",
      "no approval" in refused(replies.send, desk, "th-cl", cal=hc) and not any(t == "th-cl" for _, t in desk.sent))
desk.drafts_.pop("cloud1")
_cloud_draft("cloud1b", "th-cl", "jan@voorbeeld.nl", OFFER_TXT.replace("Thank you", "Thanks a lot"))
replies.rows(desk, cal=hc)  # the session re-reads, but Manuel has not seen the new text
check("send N: a draft that changed since the list Manuel saw is not approved",
      "changed since the list" in refused(replies.approve_listed, n_cl, "send 1"))
found_r = replies.rows(desk, cal=hc)
replies.save_listing(found_r)
check("send N: there is no reply 9 to approve", "no reply 9" in refused(replies.approve_listed, 9, "send 9"))
check("book N: 'book' needs a prepared invite", "no prepared invite" in refused(replies.approve_listed, n_cl, "book 1", True))
replies.approve_listed(n_cl, f"send {n_cl}")
lapsed_id = next(h["id"] for h in replies.list_holds(hc, "th-cl") if h["slot"] == "2026-12-03T10:00")
hc.items = [e for e in hc.items if e["id"] != lapsed_id]
check("send N: an offer whose hold lapsed (48 h) is not sent", "lapsed" in refused(replies.send, desk, "th-cl", cal=hc))
replies.create_hold(hc, "th-cl", "voorbeeld.nl", "2026-12-03T10:00")
hc.items.append(_cev("Dentist", "2026-12-01T16:00", "2026-12-01T17:00", cal=PERSONAL))
check("send N: an offer something was booked over since is not sent",
      "booked on Tue 01 Dec 16:30" in refused(replies.send, desk, "th-cl", cal=hc))
hc.items.pop()
out_cl = replies.send(desk, "th-cl", cal=hc)
check("send N: the approved cloud offer is sent once, in its thread", out_cl.startswith("SENT") and
      [t for _, t in desk.sent].count("th-cl") == 1)
thread_b, rec_b = replies.approve_listed(n_pk, f"book {n_pk}", book=True)
check("book N: one word approves the confirmation and the invite at the picked slot",
      thread_b == "th-pk" and rec_b["invite"] == "2026-12-04T10:00" and rec_b["draft_id"] == "cloud2")
replies.send(desk, "th-pk", cal=hc)
hc.items.append(_cev("Tutorial moved", "2026-12-04T09:45", "2026-12-04T10:15", cal=PERSONAL))
check("book N: never book over a busy event on either calendar",
      "never book over" in refused(replies.invite, desk, hc, "th-pk", "2026-12-04T10:00", 30) and not hc.invites)
hc.items.pop()
with redirect_stdout(io.StringIO()):
    out_b = replies.invite(desk, hc, "th-pk", "2026-12-04T10:00", 30)
brief_p = T / "calls" / "org-pk-2026-12-04.md"
brief_t = brief_p.read_text(encoding="utf-8") if brief_p.exists() else ""
check("book N: the invite goes out with a Meet link and every hold of that thread is released",
      out_b.startswith("INVITED els@proef.voorbeeld.nl") and len(hc.invites) == 1 and not replies.list_holds(hc, "th-pk")
      and len(replies.list_holds(hc, "th-cl")) == 3)
check("call brief: written for the booked call, with what they wrote and three questions, no model",
      "Tuesday at 10 works for me." in brief_t and "## Three questions to ask" in brief_t and "\n3. " in brief_t)
check("status: replies waiting, drafts waiting for approval, holds open, calls booked this week",
      replies.status_line([{"draft": None, "approved": False}, {"draft": "d", "approved": False}],
                          replies.list_holds(hc), today=dt.date(2026, 12, 1))
      == "replies waiting 1, drafts waiting for approval 1, holds open 3, calls booked this week 2")  # 2 and 4 Dec
check("gitignore: call briefs (they quote prospects) are never committed",
      "tenants/*/calls/" in (HERE.parent / ".gitignore").read_text(encoding="utf-8"))
tenant.PIPELINE.write_text(P_ROUND3, encoding="utf-8")

# ---------- /prep: template approval rules, the need count, held countries ----------
import next_batch  # noqa: E402
from grok_import import HOLD as _HOLD  # noqa: E402

TEN_SAVED = tenant.TENANT_FILE.read_text(encoding="utf-8")
cfg_t = yaml.safe_load(TEN_SAVED)
cfg_t["approval_rules"] = {"review_first": 20, "templates": {"D": {"approved": "2026-11-24", "review_first": 2}}}
tenant.save(tenant.TENANT_FILE, cfg_t)
base = [{"id": f"s{i}", "kind": "first", "arm": "A", "status": "sent", "approved": True} for i in range(30)]
pl_t = {"orgs": [{"id": "o", "tier": 2, "touches": base}]}
org_t = pl_t["orgs"][0]
check("prep: a first email from a template not in approval_rules waits for Manuel",
      send.needs_approval(org_t, {"kind": "first", "arm": "F"}, pl_t))
check("prep: an approved template's first review_first emails still wait",
      send.needs_approval(org_t, {"kind": "first", "arm": "D"}, pl_t))
base += [{"id": f"d{i}", "kind": "first", "arm": "D", "status": "sent", "approved": True} for i in range(2)]
check("prep: after review_first approved emails the template sends without approval",
      not send.needs_approval(org_t, {"kind": "first", "arm": "D"}, pl_t))
check("prep: a chain email waits until the chain template is approved",
      send.needs_approval(org_t, {"kind": "chain", "arm": "D"}, pl_t))
check("prep: follow-ups never wait, and tier 1 always does",
      not send.needs_approval(org_t, {"kind": "follow_up", "arm": "F"}, pl_t)
      and send.needs_approval(dict(org_t, tier=1), {"kind": "first", "arm": "D"}, pl_t))
cfg_t.pop("approval_rules")
tenant.save(tenant.TENANT_FILE, cfg_t)
check("prep: without approval_rules the old rule holds (no template gate)",
      not send.needs_approval(org_t, {"kind": "first", "arm": "F"}, pl_t))
tenant.TENANT_FILE.write_text(TEN_SAVED, encoding="utf-8")
check("prep: a register name that is a URL is caught, a real name is not",
      all(next_batch.NAME_IS_URL.search(n) for n in ("http://www.juvent.nl", "https://almata.nl/", "www.siloan.nl", "wbjv.nl"))
      and not any(next_batch.NAME_IS_URL.search(n) for n in ("Stichting Juvent", "Voedselbank Nijmegen", "Kunst.nl Stichting")))
check("prep: register names are tidied for the greeting",
      next_batch.clean_name("Welzijn Rijswijk (swr") == "Welzijn Rijswijk"
      and next_batch.clean_name("Voedselbank Gooi En Omstreken") == "Voedselbank Gooi"
      and next_batch.clean_name("Eigenwijks, Organisatie Van Samenwerkende Wijkbewoners") == "Eigenwijks"
      and next_batch.clean_name("Grootouders Voor Het Klimaat") == "Grootouders voor Het Klimaat"
      and next_batch.clean_name("Club- En Buurthuiswerk Edam-volendam") == "Club- en Buurthuiswerk Edam-Volendam"
      and next_batch.clean_name("Leergeld Den Haag") == "Leergeld Den Haag")
check("prep: the model's short site name wins when it is usable",
      next_batch.greeting_name({"name": "Waddenvereniging"}, "Landelijke Vereniging Tot Behoud Van De Waddenzee") == "Waddenvereniging"
      and next_batch.greeting_name({"name": "https://x.nl"}, "Mens En Tuin") == "Mens en Tuin"
      and next_batch.greeting_name({}, "Thuis In Welzijn") == "Thuis in Welzijn")
check("prep: the next send day after a Friday is Monday",
      next_batch.next_send_day(dt.date(2026, 11, 27), ["mon", "tue", "wed", "thu", "fri"]) == dt.date(2026, 11, 30))
tenant.save(tenant.PIPELINE, {"orgs": [{"id": "o", "status": "active", "contacts": [], "touches": [
    {"id": "r1", "kind": "first", "status": "ready"}, {"id": "r2", "kind": "first", "status": "ready"},
    {"id": "w1", "kind": "first", "status": "needs_approval"}]}]})
n_t = next_batch.need(dt.date.today())
check("prep: need = next day's cap minus ready, waiting and follow-ups due, and asks for more candidates than that",
      n_t["new_needed"] == max(0, n_t["cap"] - 3) and n_t["prepare_n"] >= n_t["new_needed"])
check("prep: UK, ES and IT are held like DE/AT/CH until their legal answer", {"UK", "ES", "IT", "DE"} <= _HOLD)
tenant.PIPELINE.write_text(P_ROUND3, encoding="utf-8")

# ---------- step 4: the cap follows ramp_by_date, ticks follow the cap ----------
SL4 = ["09:00", "11:30", "14:00", "16:00"]
check("pacing: 60 a day from 09:05 with nothing sent is 15 per pass", pacing.tick_max("09:05", SL4, 60, 0) == 15)
check("pacing: what is left is spread over this pass and the slots still ahead",
      pacing.tick_max("14:05", SL4, 60, 40) == 10 and pacing.tick_max("16:05", SL4, 200, 150) == 50)
check("pacing: a reached cap means 0, and tick_max stays a ceiling",
      pacing.tick_max("11:35", SL4, 60, 60) == 0 and pacing.tick_max("09:05", SL4, 200, 0, 30) == 30)
STEPS = {dt.date(2026, 11, 26): 60, dt.date(2026, 11, 30): 100, dt.date(2026, 12, 7): 150, dt.date(2026, 12, 14): 200}
check("pacing: ramp_by_date gives 60 from 26 Nov, 100 from 30 Nov, 150 from 7 Dec, 200 from 14 Dec",
      [pacing.step_cap(dt.date(2026, 11, d), STEPS, 0.0, 0.02)[0] for d in (25, 26, 29, 30)] == [None, 60, 60, 100]
      and pacing.step_cap(dt.date(2026, 12, 8), STEPS, 0.0, 0.02)[0] == 150
      and pacing.step_cap(dt.date(2026, 12, 20), STEPS, 0.0, 0.02)[0] == 200)
held_s = pacing.step_cap(dt.date(2026, 12, 8), STEPS, 0.025, 0.02)
check("pacing: a step up is held while bounces over the last 100 are 2% or more", held_s[0] == 60 and "held" in held_s[1])
LIM_SAVED = tenant.LIMITS.read_text(encoding="utf-8")
lim4 = yaml.safe_load(LIM_SAVED)
lim4["ramp_by_date"] = {"2026-11-26": 60, "2026-11-30": 100}
tenant.save(tenant.LIMITS, lim4)
check("pacing: send.py's daily cap uses ramp_by_date once its first date has come, ramp_per_week before",
      send.daily_cap(dt.date(2026, 11, 30))[0] == 100 and send.daily_cap(dt.date(2026, 11, 25))[0] in lim4["ramp_per_week"])
tenant.LIMITS.write_text(LIM_SAVED, encoding="utf-8")
real_lim = yaml.safe_load((REAL.parent.parent / "tenants" / "180dc-delft-rotterdam" / "limits.yaml").read_text(encoding="utf-8"))
check("pacing: the real limits.yaml carries the ramp (100, Fri 27 Nov 200, 100, 150/170), gaps 50-100 s, follow-up after 5 days",
      {str(k): v for k, v in (real_lim.get("ramp_by_date") or {}).items()}
      == {"2026-11-26": 100, "2026-11-27": 200, "2026-11-30": 100, "2026-12-01": 150, "2026-12-03": 170}
      and real_lim.get("gap_seconds") == [50, 100] and real_lim.get("follow_up_after_days") == 5)
shutil.rmtree(TMP, ignore_errors=True)
print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
sys.exit(1 if FAILED else 0)
