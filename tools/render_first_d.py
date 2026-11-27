"""Render a template-D first email from a job-E record, in code. Zero LLM tokens, no network.

    python tools/render_first_d.py --record out/job-e/stichting.json --org "Stichting Voorbeeld" \
        [--greeting "Dear Ms de Vries,"] [--lang en|de] [--digest PATH] [--out drafts/stichting-1.txt]

Input: one job-E record (`docs/prompts/cheap-model-context.md`, job E):
    {"domain", "middle", "area", "source_url"}
plus the contact: the organisation's name, an optional greeting line (default: the template's
"Dear {org} team,"), and the booking link from tenant.yaml. The record is validated first with the
job-E rules (`verdict_harness.validate_e`, with the digest when given). The output keeps every tag:
the template's [claim:ID]s and a [src:URL] with the record's source_url, so `tools/lint_email.py`
checks it as it checks any draft. The rendered text is linted at the end; exit 1 on a lint error.

It never writes an address, never touches the pipeline and never sends.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import lint_email
import tenant
import verdict_harness

MIDDLE_SLOT = "{one sentence on what they do, in their words}"
GREETING = {"en": "Dear {org} team,", "de": "Sehr geehrtes Team von {org},"}


class RenderError(Exception):
    pass


def template(lang: str) -> str:
    path = tenant.TEMPLATES / f"first-D.{lang}.md"
    if not path.exists():
        raise RenderError(f"no template {path.name}")
    return path.read_text(encoding="utf-8")


def render(rec: dict, org: str, *, lang: str = "en", greeting: str | None = None,
           digest_text: str | None = None) -> str:
    """The finished email text with all tags. Raises RenderError instead of guessing."""
    if "middle" not in rec:
        raise RenderError(f"record has no middle line ({rec.get('skip') or 'skipped'}): nothing to render")
    problems = verdict_harness.validate_e(rec, digest_text, lang)
    if problems:
        raise RenderError("job-E record is invalid: " + "; ".join(problems))
    org = (org or "").strip()
    if not org or any(c in org for c in "{}[]\n"):
        raise RenderError("organisation name missing or not plain text")
    booking = str((tenant.config() or {}).get("booking_link") or "").strip()
    if not booking or "TODO" in booking:
        raise RenderError("tenant.yaml has no booking_link")
    text = template(lang)
    default_greeting = GREETING[lang]
    if greeting:
        greeting = greeting.strip()
        if "\n" in greeting or any(c in greeting for c in "{}[]") or not greeting.endswith(","):
            raise RenderError("greeting must be one plain line ending with a comma")
        if default_greeting not in text:
            raise RenderError("template greeting line not found")
        text = text.replace(default_greeting, greeting, 1)
    middle = rec["middle"].strip().rstrip(".").strip()
    text = (text.replace(MIDDLE_SLOT, middle)
                .replace("[src:URL]", f"[src:{rec['source_url'].strip()}]")
                .replace("{area}", rec["area"].strip())
                .replace("{booking link}", booking)
                .replace("{org}", org))
    left = lint_email.SLOT.search(text)
    if left:
        raise RenderError(f"slot left unfilled: {left.group(0)}")
    return text


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--record", type=Path, required=True, help="one job-E record (JSON)")
    ap.add_argument("--org", required=True, help="the organisation's name as it writes it")
    ap.add_argument("--greeting", default=None, help='e.g. "Dear Ms de Vries," (default: the team greeting)')
    ap.add_argument("--lang", choices=["en", "de"], default="en")
    ap.add_argument("--digest", type=Path, default=None, help="check source_url and domain against this digest")
    ap.add_argument("--out", type=Path, default=None, help="write here (default: print)")
    a = ap.parse_args()
    rec, why = verdict_harness.parse_json(a.record.read_text(encoding="utf-8"))
    if rec is None:
        sys.exit(f"record: {why}")
    digest = a.digest.read_text(encoding="utf-8") if a.digest else None
    try:
        text = render(rec, a.org, lang=a.lang, greeting=a.greeting, digest_text=digest)
    except RenderError as exc:
        sys.exit(f"not rendered: {exc}")
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(text, encoding="utf-8")
        print(f"wrote {a.out}")
    else:
        print(text)
    errors, warns, _ = lint_email.lint(text, followup=False, lang=a.lang)
    for e in errors:
        print("ERROR ", e)
    for w in warns:
        print("warn  ", w)
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()
