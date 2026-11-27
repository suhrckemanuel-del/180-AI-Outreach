"""Import a Grok lead CSV into targets.yaml. Zero LLM tokens, no network.

    python tools/sources/grok_import.py leads.csv            dry run: counts per reject reason, nothing written
    python tools/sources/grok_import.py leads.csv --apply    add the accepted rows to targets.yaml (status: new)

CSV columns (docs/prompts/grok-lead-research-prompt.md):
    name,website,city,country,segment,size_hint,process_seen,process_url,why_fit,source_url,language,printed_email,email_url

A row is rejected when it has no process_url, a website that is not the organisation's own (social media,
directories), a country outside the allowed list (NL BE LU UK IE FR ES PT IT SE DK NO FI IS; DE AT CH are stored as held), an unknown segment, or a domain already in targets, the pipeline or
the suppression list (this includes Mats's imported list). Email columns are ignored on purpose: addresses are only
ever taken from the organisation's own pages by tools/enrich.py, never from a list. The evidence (process_seen and
its URL) is kept in size_hint so the model verdict later can see why the row was picked.
"""

from __future__ import annotations

import argparse
import csv
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as c  # noqa: E402

COUNTRIES = {"NL", "BE", "LU", "UK", "IE", "FR", "ES", "PT", "IT", "SE", "DK", "NO", "FI", "IS", "DE", "AT", "CH"}
# Cold email to organisations in these countries needs a legal answer first (docs/lawful-basis.md, D14): rows are
# stored with status "held" so no batch picks them until someone changes the status on purpose, and
# next_batch.py prepare skips these countries whatever the status says. UK waits for its paragraph in
# docs/lawful-basis.md, ES and IT for the legal team (decisions-2026-11-25-grill.md, 2026-11-25).
HOLD = {"DE", "AT", "CH", "UK", "ES", "IT"}
SEGMENTS = {"nonprofit", "social_enterprise", "sme"}


def vet(rows: list[dict], known: dict[str, str]) -> tuple[list[dict], Counter]:
    """Split rows into accepted ones and a count of reject reasons. Pure: no file access."""
    good, why = [], Counter()
    seen = set(known)
    for r in rows:
        r = {k: (v or "").strip() for k, v in r.items() if k}
        name, site = r.get("name", ""), r.get("website", "")
        if not name or not site:
            why["missing name or website"] += 1
            continue
        if not r.get("process_url", "").startswith("http"):
            why["no process_url"] += 1
            continue
        if not c.own_site(site):
            why["not the organisation's own site"] += 1
            continue
        r["country"] = {"GB": "UK"}.get(r.get("country", "").upper(), r.get("country", "").upper())
        if r["country"] not in COUNTRIES:
            why["country not in the allowed list"] += 1
            continue
        if r.get("segment", "") not in SEGMENTS:
            why["unknown segment"] += 1
            continue
        d = c.domain(site)
        if d in seen:
            why["already known (targets, pipeline, suppression or earlier in this file)"] += 1
            continue
        seen.add(d)
        evidence = f"{r.get('process_seen', '')[:140]} [{r['process_url']}]".strip()
        hint = r.get("size_hint", "")
        good.append({"name": name, "website": site, "city": r.get("city", ""), "country": r["country"],
                     "segment": r["segment"], "size_hint": (f"{hint}; " if hint else "") + evidence})
    return good, why


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("csv")
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    with open(a.csv, encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    good, why = vet(rows, c.known_domains())
    print(f"{len(rows)} rows read, {len(good)} accepted, {sum(why.values())} rejected")
    for reason, n in why.most_common():
        print(f"  {n:>4}  {reason}")
    if not a.apply:
        print("dry run: nothing written (add --apply)")
        return
    stats = c.add_rows(good, "grok")
    held = {c.domain(r["website"]) for r in good if r["country"] in HOLD}
    if held:
        cands = (c.tenant.load(c.TARGETS, {}) or {}).get("candidates") or []
        for x in cands:
            if c.domain(x.get("website", "")) in held and x.get("source") == "grok":
                x["status"], x["why"] = "held", "legal check first (cold email to " + \
                    "/".join(sorted(HOLD)) + ")"
        c.save_candidates(cands)
        print(f"{len(held)} rows from held countries ({'/'.join(sorted(HOLD))}) stored as held")
    c.report("grok", stats, False)


if __name__ == "__main__":
    main()
