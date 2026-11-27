"""Refuse a push that would publish private data. Zero LLM tokens, no network.

    python tools/prepush_check.py [--repo PATH]

Looks at every file `git ls-files` tracks and fails (exit 1) when any of them:
  1. sits inside a `private/`, `state/`, `drafts/` or `data/` folder;
  2. contains an email address that is not invented or ours: allowed are addresses at voorbeeld.nl (or a
     subdomain), example.com/.org/.net, the reserved test domains (*.example, *.test, *.invalid,
     *.localhost), mail-system senders (mailer-daemon@, postmaster@), and every address written in a
     tenant's own `tenant.yaml` or `ledger.yaml` (the tenant allow-list);
  3. contains the name of a person in any `tenants/*/private/contacts.private.yaml`;
  4. is a generated status page (`report*.html`), which tools/report.py writes under state/.

It prints only file paths and counts: never an address, never a name. Exit 0 when clean.

To run it before every push, put this in .git/hooks/pre-push (not installed for you):
    #!/bin/sh
    exec python tools/prepush_check.py
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

import yaml

PRIVATE_DIR = re.compile(r"(^|/)(private|state|drafts|data)/")
REPORT_PAGE = re.compile(r"(^|/)report[^/]*[.]html$", re.I)
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)")
RESERVED_TLDS = ("example", "test", "invalid", "localhost")
SYSTEM_LOCAL = ("mailer-daemon", "postmaster")
MAX_BYTES = 5_000_000
MIN_NAME = 5  # shorter names ("Jan", "P One") match too much ordinary text to mean anything


def allowed_domain(domain: str) -> bool:
    d = domain.lower().rstrip(".")
    return (d == "voorbeeld.nl" or d.endswith(".voorbeeld.nl")
            or d in ("example.com", "example.org", "example.net")
            or d.rsplit(".", 1)[-1] in RESERVED_TLDS)


def tracked(repo: Path) -> list[str]:
    out = subprocess.run(["git", "ls-files", "-z"], cwd=repo, capture_output=True, check=True).stdout
    return [p for p in out.decode("utf-8", "replace").split("\0") if p]


def tenant_allow_list(repo: Path) -> set[str]:
    allow = set()
    for f in list(repo.glob("tenants/*/tenant.yaml")) + list(repo.glob("tenants/*/ledger.yaml")):
        allow |= {m.group(0).lower() for m in EMAIL.finditer(f.read_text(encoding="utf-8", errors="replace"))}
    return allow


def contact_names(repo: Path) -> list[str]:
    names = set()
    for f in repo.glob("tenants/*/private/contacts.private.yaml"):
        data = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
        rows = data.values() if isinstance(data, dict) else data if isinstance(data, list) else []
        for c in rows:
            n = str((c or {}).get("name") or "").strip() if isinstance(c, dict) else ""
            if len(n) >= MIN_NAME and " " in n:
                names.add(n)
    return sorted(names)


def scan(repo: Path) -> list[tuple[str, str, int]]:
    """(path, what, count) for every problem. `what` is a kind, never the matched text."""
    repo = Path(repo)
    allow = tenant_allow_list(repo)
    name_res = [re.compile(r"(?<!\w)" + re.escape(n) + r"(?!\w)", re.I) for n in contact_names(repo)]
    found = []
    for rel in tracked(repo):
        if PRIVATE_DIR.search(rel):
            found.append((rel, "tracked inside a private/state/drafts/data folder", 1))
        if REPORT_PAGE.search(rel):
            found.append((rel, "report page tracked (generated status report, keep it under state/)", 1))
        path = repo / rel
        try:
            if not path.is_file() or path.stat().st_size > MAX_BYTES:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        bad = {m.group(0).lower() for m in EMAIL.finditer(text)
               if not allowed_domain(m.group(1)) and m.group(0).lower() not in allow
               and m.group(0).split("@", 1)[0].lower() not in SYSTEM_LOCAL}
        if bad:
            found.append((rel, "email address(es) not invented and not on the allow-list", len(bad)))
        hits = sum(1 for r in name_res if r.search(text))
        if hits:
            found.append((rel, "contact name(s) from contacts.private.yaml", hits))
    return found


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[1])
    a = ap.parse_args()
    found = scan(a.repo)
    for rel, what, n in found:
        print(f"FAIL  {rel}: {n} {what}")
    files = len({f[0] for f in found})
    if found:
        print(f"prepush: {files} file(s) would publish private data; nothing was printed but paths and counts")
        sys.exit(1)
    print("prepush: clean")


if __name__ == "__main__":
    main()
