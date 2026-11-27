"""One-page brief for a booked call, assembled from files we already have. Zero LLM tokens.

    python tools/call_brief.py --org ORG_ID --when 2026-12-01T10:00

`replies.py invite` writes it by itself after every booked call, with what they wrote in the thread. It goes to
tenants/<t>/calls/<org>-<date>.md, which is gitignored: it quotes the prospect.

Sections: who they are (pipeline + card header), what they wrote, our card, the enrich digest
(state/enrich/<domain>.digest.md), three questions built from the card's WORKFLOW and IDEA lines, and what we
can promise (tenant.yaml offer).
"""

from __future__ import annotations

import argparse
import datetime as dt
import re
import sys
from pathlib import Path

import tenant

CALLS_DIR = tenant.DIR / "calls"


def _card(org: dict) -> str:
    for rel in (org.get("card"), f"cards/{org.get('id')}.md"):
        if rel and (tenant.DIR / rel).exists():
            return (tenant.DIR / rel).read_text(encoding="utf-8").strip()
    return ""


def _digest(org: dict) -> str:
    dom = (org.get("domain") or "").replace("/", "_")
    p = tenant.STATE / "enrich" / f"{dom}.digest.md"
    if not dom or not p.exists():
        return ""
    lines = p.read_text(encoding="utf-8").strip().splitlines()
    return "\n".join(lines[:60]) + ("\n(cut at 60 lines)" if len(lines) > 60 else "")


def _field(card: str, key: str) -> str:
    m = re.search(rf"(?im)^{re.escape(key)}:\s*(.+)$", card)
    return re.sub(r"\s*\(https?://[^)]*\)\s*$", "", m.group(1)).strip() if m else ""


def questions(card: str) -> list[str]:
    workflow, idea1, idea2 = _field(card, "WORKFLOW"), _field(card, "IDEA 1"), _field(card, "IDEA 2")
    qs = []
    if workflow:
        qs.append(f"Walk me through {workflow} today: who does it, how often, and in which tools?")
    else:
        qs.append("Which task takes your team the most hours each week, and who does it now?")
    if idea1 and idea2 and idea1.lower() != idea2.lower():
        qs.append(f"Of {idea1} and {idea2}, which costs you more time, and what goes wrong in it most often?")
    elif idea1 and idea1.lower() != workflow.lower():
        qs.append(f"How much of the week goes into {idea1}, and what would you rather spend that time on?")
    else:
        qs.append("What have you already tried to make that easier, and why did it not stick?")
    qs.append("If we built one thing with you this winter, what would make it a success for you, "
              "and who would use it every day?")
    return qs


def build(org: dict, when: dt.datetime, their: list[str], who: str = "") -> str:
    cfg = tenant.config()
    card = _card(org)
    digest = _digest(org)
    minutes = int(((cfg.get("call_availability") or {}).get("rules") or {}).get("minutes", 30))
    offer = cfg.get("offer") or {}
    wrote = "\n\n".join("> " + t.strip().replace("\n", "\n> ") for t in their if t.strip()) or "(nothing in the thread)"
    parts = [
        f"# Call: {org.get('name') or org.get('id')}, {when:%a %d %b %Y %H:%M} ({minutes} min, Google Meet)",
        "",
        "## Who they are",
        f"- organisation: {org.get('name', '')} ({org.get('domain', '')}), language {org.get('lang', 'en')}, "
        f"tier {org.get('tier', '?')}",
        f"- on the call: {who or 'the sender of the reply'}",
        f"- card: {_field(card, 'ORG') or 'no card'}",
        "",
        "## What they wrote",
        wrote,
        "",
        "## Three questions to ask",
        *[f"{i}. {q}" for i, q in enumerate(questions(card), 1)],
        "",
        "## What we can promise",
        f"- {offer.get('project', 'a scoped project')}",
        f"- pricing: {offer.get('pricing', 'set after the call')}",
        "- no maintenance after handover" if offer.get("no_maintenance") else "",
        "- never name a past client; claims only from ledger.yaml with usable: true",
        "",
        "## Our card",
        card or "(no card)",
        "",
        "## Digest",
        digest or "(no enrich digest for this domain)",
        "",
        f"_Assembled by tools/call_brief.py on {dt.date.today().isoformat()} from the pipeline, the card, the digest "
        "and the thread. No model wrote this._",
    ]
    return "\n".join(p for p in parts if p is not None) + "\n"


def write(org: dict, when: dt.datetime, their: list[str], who: str = "") -> Path:
    CALLS_DIR.mkdir(parents=True, exist_ok=True)
    path = CALLS_DIR / f"{org.get('id')}-{when:%Y-%m-%d}.md"
    path.write_text(build(org, when, their, who), encoding="utf-8")
    return path


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--org", required=True)
    ap.add_argument("--when", required=True)
    a = ap.parse_args()
    p = tenant.load(tenant.PIPELINE, {}) or {}
    org = next((o for o in p.get("orgs", []) if o.get("id") == a.org), None)
    if not org:
        sys.exit(f"{a.org} is not in the pipeline")
    print(write(org, dt.datetime.fromisoformat(a.when), []))


if __name__ == "__main__":
    main()
