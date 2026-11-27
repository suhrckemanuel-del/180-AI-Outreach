"""Bulk batch builder: from candidates in targets.yaml to approved-ready drafts. Zero LLM tokens in this file.

    python tools/next_batch.py prepare --n 60 [--segment S]
        Takes the next N 'new' candidates (any city or country except held ones), reads each site with
        tools/enrich.py (code only), scores them, and writes out/batch/<date>/candidates.json plus
        digest groups for a cheap model (job E, docs/prompts/cheap-model-context.md). Candidates that fail
        the gate are marked rejected in targets.yaml with the reason, so the next prepare moves on.

    python tools/next_batch.py build out/batch/<date>/answers-1.json [more files] [--apply]
        Reads the model's job-E answers. Dry run by default. With --apply, for each good answer: add-org,
        add-contact (address and source from the site, never guessed), add-touch, render the email
        (template D, or E without the experience line, alternating), lint, Gmail draft, and send.py ready
        (needs_approval). Nothing is approved or sent here.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "sources"))
import _common as c  # noqa: E402
import enrich  # noqa: E402
import tenant  # noqa: E402
from grok_import import HOLD  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
T = tenant.DIR
BAD_ADDR = re.compile(r"^(donat|sponsor|sollicit|vacature|hr$|jobs|careers|privacy|pers$|press|media|webmaster|factuur|invoice|boekhoud|"
                      r"klacht|abuse|nieuwsbrief|newsletter|noreply|no-reply)", re.I)
PARTICLE = re.compile(r"(?<=\S )(En|Voor|Van|Tot|In|Op|Met|Te|Aan|Uit|Bij|Of|Der|Ter)\b(?=\s)")
NAME_IS_URL = re.compile(r"(?i)^\s*(https?:|www\.)|^\S+\.(nl|com|org|eu|nu|be|de|net|info)/?\s*$")
BAD_TEXT = re.compile(r"(?i)innovati|inspir|impressiv|unique|leading|passionate|[—–;]|\d")
STARTUP = " I also build end-to-end automations at an AI startup. [claim:TR-STARTUP]"
GROUP = 20


def usable_address(rm: dict | None) -> bool:
    return bool(rm and rm.get("address") and not BAD_ADDR.match(rm["address"].split("@")[0]))


LEGAL_PREFIX = re.compile(r"^(stichting|vereniging|co(ö|o)peratie(ve)?|cooperatieve vereniging|"
                          r"interculturele stichting|st\.)\s+(beheer\s+)?", re.I)
LEGAL_SUFFIX = re.compile(r"[\s,]+(b\.?\s?v\.?|n\.?\s?v\.?|u\.?\s?a\.?|v\.?o\.?f\.?|e\.?\s?v\.?|ggmbh|gmbh|"
                          r"ltd\.?|limited|llp|plc|cic|c\.?i\.?c\.?|inc\.?)\s*$", re.I)


def clean_name(n: str) -> str:
    """The name a person would use in a greeting: no register legal form ("Stichting", "B.V."), no stray
    quotes or brackets. 'Stichting Beheer De Nieuwe Nachtegaal' -> 'De Nieuwe Nachtegaal'."""
    n = re.sub(r"\s+", " ", n.split(":")[0].replace('"', "")).strip().strip("'[]?() ")
    bare = LEGAL_SUFFIX.sub("", LEGAL_PREFIX.sub("", n)).strip().strip("\"'[]?() ")
    if len(bare) >= 3:
        n = bare
    n = re.sub(r"\s+[?\]\[]+$", "", n).strip()
    # Register names come Title Cased and cut short: "Welzijn Rijswijk (swr", "Gooi En Omstreken",
    # "Eigenwijks, Organisatie Van ...". Cut at a comma, drop an unclosed bracket, lowercase Dutch particles.
    head = n.split(",")[0].strip()
    if len(head) >= 3:
        n = head
    n = re.sub(r"\s*\([^)]*$", "", n).strip()
    n = re.sub(r"\s+En Omstreken$|\s+En Omgeving$", "", n)
    n = PARTICLE.sub(lambda m: m.group(1).lower(), n)
    n = re.sub(r"(?<=[a-z])-([a-z])", lambda m: "-" + m.group(1).upper(), n)
    return n[:1].upper() + n[1:]


def greeting_name(rec: dict, register_name: str) -> str:
    """The job-E model's short name from the site when it is usable, else the cleaned register name."""
    own = str(rec.get("name") or "").strip()
    if 2 <= len(own) <= 40 and not NAME_IS_URL.search(own) and not re.search(r"[\[\]{}<>|;—–]", own):
        return own
    return clean_name(register_name)


def arm_for(existing: int) -> str:
    """D (with the experience line) and E (without) alternate, continuing from what is already in the pipeline."""
    return "D" if existing % 2 == 0 else "E"


def validate(rec: dict) -> str | None:
    """Why a model answer cannot be used, or None."""
    if rec.get("verdict") != "fit" or "skip" in rec:
        return "model: " + str(rec.get("skip", "reject"))
    mid, area = rec.get("middle", ""), rec.get("area", "")
    if not mid or not area or not rec.get("area2") or not str(rec.get("source_url", "")).startswith("http"):
        return "missing field"
    if BAD_TEXT.search(mid) or BAD_TEXT.search(area) or BAD_TEXT.search(rec["area2"]):
        return "banned word, digit, dash or semicolon"
    if len(mid.split()) > 32 or ". " in mid or "@" in mid + area:
        return "middle line too long, two sentences or an address"
    return None


def set_status(changes: dict[str, tuple[str, str]]) -> None:
    cands = (tenant.load(c.TARGETS, {}) or {}).get("candidates") or []
    for x in cands:
        d = c.domain(x.get("website", ""))
        if d in changes:
            x["status"], x["why"] = changes[d]
    c.save_candidates(cands)


def cmd_prepare(a) -> None:
    taken = c.known_domains()
    rows, seen = [], set()
    for x in (tenant.load(c.TARGETS, {}) or {}).get("candidates") or []:
        if x.get("status") != "new" or x.get("country", "NL").upper() in HOLD or (a.segment and x.get("segment") != a.segment):
            continue
        if getattr(a, "source", None) and x.get("source") != a.source or getattr(a, "country", None) \
                and x.get("country", "NL").upper() != a.country.upper():
            continue
        d = c.domain(x["website"])
        if d in seen:
            continue
        seen.add(d)
        if taken.get(d, "").startswith(("pipeline", "suppression")):
            continue
        rows.append(x)
        if len(rows) >= a.n:
            break
    sup = enrich.suppressed_set()

    def work(r):
        d = c.domain(r["website"])
        try:
            facts, _ = enrich.run_one(d)
        except Exception as exc:  # noqa: BLE001 - one bad site must not stop the batch
            return r, None, f"error {type(exc).__name__}"
        return r, facts, None

    with ThreadPoolExecutor(max_workers=4) as ex:
        res = list(ex.map(work, rows))
    keep, changes = [], {}
    for r, facts, err in res:
        d = c.domain(r["website"])
        if not facts:
            changes[d] = ("rejected", f"batch gate: {err}")
            continue
        sc = enrich.score(facts, r, d1=False, suppressed=sup, registry_blocked=enrich.registry_block(d))
        rm = facts.get("role_match")
        if sc["skip"] or not sc["go"] or not usable_address(rm):
            changes[d] = ("rejected", "batch gate: " + (sc["skip"] or ("no usable address" if sc["go"] else f"score {sc['score']}")))
            continue
        keep.append({"domain": d, "name": r["name"], "city": r.get("city", ""), "country": r.get("country", "NL"),
                     "segment": r.get("segment", "nonprofit"), "addr": rm["address"], "src": rm["url"],
                     "score": sc["score"], "lang": facts.get("language")})
    set_status(changes)
    out = ROOT / "out" / "batch" / dt.date.today().isoformat()
    out.mkdir(parents=True, exist_ok=True)
    (out / "candidates.json").write_text(json.dumps(keep, ensure_ascii=False, indent=1), encoding="utf-8")
    groups = [keep[i:i + GROUP] for i in range(0, len(keep), GROUP)]
    for i, g in enumerate(groups, 1):
        (out / f"group-{i}.txt").write_text(" ".join(x["domain"] for x in g), encoding="utf-8")
    print(f"{len(rows)} read, {len(keep)} passed the gate, {len(changes)} marked rejected")
    print(f"candidates: {out / 'candidates.json'}")
    for i, g in enumerate(groups, 1):
        print(f"  group {i}: {len(g)} domains in {out / f'group-{i}.txt'}  -> answers to {out / f'answers-{i}.json'}")


PASS_RATE = 0.25  # candidates read -> built emails, measured on the 24-25 Nov batches (~38 built of ~153 read)


def next_send_day(today: dt.date, days: list[str] | None = None) -> dt.date:
    days = days or tenant.limits().get("send_weekdays") or ["mon", "tue", "wed", "thu", "fri"]
    d = today + dt.timedelta(days=1)
    while ["mon", "tue", "wed", "thu", "fri", "sat", "sun"][d.weekday()] not in days:
        d += dt.timedelta(days=1)
    return d


def need(today: dt.date) -> dict:
    """How many new first emails the next send day still needs. Pure arithmetic over the pipeline."""
    import followups
    import send
    p = tenant.load(tenant.PIPELINE, {}) or {}
    day = next_send_day(today)
    cap, _ = send.daily_cap(day)
    touches = [t for o in p.get("orgs", []) if o.get("status") == "active" for t in o.get("touches", [])]
    ready = sum(1 for t in touches if t.get("status") == "ready")
    waiting = sum(1 for t in touches if t.get("status") == "needs_approval")
    queued_fu = {t["contact"] for t in touches if t.get("kind") == "follow_up" and t.get("status") in ("ready", "drafted")}
    fu_due = sum(1 for _, c_, _ in followups.due(p, day) if c_["id"] not in queued_fu)
    gap = max(0, cap - ready - waiting - fu_due)
    return {"day": day.isoformat(), "cap": cap, "ready": ready, "needs_approval": waiting, "follow_ups_due": fu_due,
            "new_needed": gap, "prepare_n": math.ceil(gap / PASS_RATE)}


def cmd_need(a) -> None:
    n = need(dt.date.today())
    print(f"next send day {n['day']}: cap {n['cap']}; queued {n['ready']} ready + {n['needs_approval']} waiting for "
          f"approval + {n['follow_ups_due']} follow-ups due; new first emails needed {n['new_needed']}")
    print(f"prepare --n {n['prepare_n']}" if n["prepare_n"] else "nothing to prepare")


def run(*args: str) -> tuple[int, str]:
    r = subprocess.run([sys.executable, *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    return r.returncode, (r.stdout + r.stderr).strip()


def cmd_build(a) -> None:
    day = Path(a.answers[0]).parent
    cand = {x["domain"]: x for x in json.loads((day / "candidates.json").read_text(encoding="utf-8"))}
    recs = []
    for f in a.answers:
        recs += json.loads(Path(f).read_text(encoding="utf-8"))
    p = tenant.load(tenant.PIPELINE, {}) or {}
    existing = sum(1 for o in p.get("orgs", []) for t in o.get("touches", []) if t.get("arm") in ("D", "E"))
    built, skipped, changes = [], [], {}
    for rec in recs:
        d = rec.get("domain", "")
        x = cand.get(d)
        if not x:
            skipped.append((d, "not a prepared candidate"))
            continue
        bad = validate(rec)
        if bad:
            skipped.append((d, bad))
            changes[d] = ("rejected", "batch: " + bad)
            continue
        if NAME_IS_URL.search(x["name"]):
            # The register sometimes holds the website as the name: it rendered "Dear Https team" (25 Nov).
            skipped.append((d, "name is a URL"))
            changes[d] = ("rejected", "batch: name is a URL")
            continue
        arm = arm_for(existing + len(built))
        org, oid = greeting_name(rec, x["name"]), re.sub(r"[^a-z0-9]", "", d.split(".")[0])[:24]
        print(f"{arm} {d}: {org} | {x['addr']} | {rec['middle']}")
        if not a.apply:
            continue
        card = T / "cards" / f"{oid}.md"
        card.parent.mkdir(exist_ok=True)
        card.write_text(f"ORG: {org} | {x['city']} | {x['country']} | {x['segment']} | staff unknown (https://{d}/)\n"
                        f"WORKFLOW: {rec['area']} ({rec['source_url']})\nFUNDING: not read (bulk batch, code digest only)\n"
                        f"IDEA 1: {rec['area']}\nIDEA 2: {rec['area2']}\nEMAILS: {x['addr']} ({x['src']})\nLANG: {x['lang']}\n"
                        f"VERDICT: FIT tier 2 (bulk batch; I was interested in how {rec['middle']})\n", encoding="utf-8")
        tid = f"{oid}-p1-1"
        steps = [
            ["tools/pipeline.py", "add-org", "--id", oid, "--name", org, "--domain", d, "--city", x["city"], "--country", x["country"],
             "--card", f"cards/{oid}.md", "--segment", x["segment"], "--tier", "2"],
            ["tools/pipeline.py", "add-contact", "--org", oid, "--id", f"{oid}-p1", "--name", "", "--title", "",
             "--email", x["addr"], "--source", x["src"]],
            ["tools/pipeline.py", "add-touch", "--org", oid, "--contact", f"{oid}-p1", "--kind", "first", "--workflows",
             rec["area"], rec["area2"]],
        ]
        ok = True
        for s in steps:
            code, out = run(*s)
            if code:
                skipped.append((d, f"{s[1]} failed: {out.splitlines()[-1][:90]}"))
                changes[d] = ("rejected", f"batch: {s[1]} failed")
                ok = False
                break
        if not ok:
            continue
        rj = ROOT / "out" / "job-e" / f"{oid}.json"
        rj.parent.mkdir(parents=True, exist_ok=True)
        rj.write_text(json.dumps({"domain": d, "middle": rec["middle"], "area": rec["area"], "source_url": rec["source_url"]}), encoding="utf-8")
        dr = T / "drafts" / f"{tid}.txt"
        code, out = run("tools/render_first_d.py", "--record", str(rj), "--org", org, "--lang", "en",
                        "--digest", str(T / "state" / "enrich" / f"{d}.digest.md"), "--out", str(dr))
        if code:
            skipped.append((d, "render failed: " + out[-80:]))
            continue
        if arm == "E":
            dr.write_text(dr.read_text(encoding="utf-8").replace(STARTUP, ""), encoding="utf-8")
        code, out = run("tools/lint_email.py", str(dr), "--lang", "en", "--clean", str(dr).replace(".txt", ".clean.txt"))
        if code:
            skipped.append((d, "lint failed"))
            continue
        _set_arm(oid, arm)
        for s in (["tools/gmail_draft.py", "draft", "--touch", tid], ["tools/send.py", "ready", "--touch", tid]):
            code, out = run(*s)
            if code:
                skipped.append((d, f"{s[1]} failed: {out.splitlines()[-1][:80]}"))
                break
        else:
            built.append(tid)
            changes[d] = ("researched", f"batch {dt.date.today().isoformat()} arm {arm}")
    if a.apply:
        set_status(changes)
    print(f"\n{'built' if a.apply else 'would build'}: {len(built) if a.apply else sum(1 for _ in recs) - len(skipped)}; "
          f"skipped {len(skipped)}")
    for d, why in skipped:
        print(f"  skipped {d}: {why}")
    if built:
        print("approve with: python tools/send.py approve --touch " + " ".join(built))


def _set_arm(org_id: str, arm: str) -> None:
    from writer_lock import locked
    with locked("claude"):
        p = tenant.load(tenant.PIPELINE, {})
        for o in p["orgs"]:
            if o["id"] == org_id:
                for t in o["touches"]:
                    t["arm"] = arm
        tenant.save(tenant.PIPELINE, p)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    pp = sub.add_parser("prepare")
    pp.add_argument("--n", type=int, default=60)
    pp.add_argument("--segment")
    pp.add_argument("--source", help="only candidates from this source (grok = researched lists with a process link)")
    pp.add_argument("--country", help="only candidates in this country code")
    bb = sub.add_parser("build")
    bb.add_argument("answers", nargs="+")
    bb.add_argument("--apply", action="store_true")
    sub.add_parser("need", help="new first emails the next send day still needs, and the prepare --n for it")
    a = ap.parse_args()
    if a.cmd == "need":
        return cmd_need(a)
    if tenant.STOP.exists():
        sys.exit(f"state/STOP exists: {tenant.STOP.read_text(encoding='utf-8').strip()}")
    {"prepare": cmd_prepare, "build": cmd_build}[a.cmd](a)


if __name__ == "__main__":
    main()
