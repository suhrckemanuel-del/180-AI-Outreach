"""Import another sender's do-not-contact lists into this tenant's suppression list. Zero LLM tokens, no network.

Built for Mats Ulrich's outreach system (another 180DC Delft & Rotterdam sender on the same domain), so
neither of us writes to an organisation the other already contacted, or to anyone who asked to stop.

    python tools/import_lists.py --suppressed PATH --contacted PATH            dry run: counts only
    python tools/import_lists.py --suppressed PATH --contacted PATH --apply    merge into the list

Inputs (either one may be given alone):
    suppressed.csv   email,domain,reason,date   every address, plus its domain, joins the list
    contacted.csv    key,domain,name            every domain joins the list; a row without a domain
                                                keeps its name key under `names:` (never guessed);
                                                pipeline.py add-org, add_rows and send.py match an
                                                organisation's name against them (norm_name)

The merge writes `tenants/<t>/private/suppression.private.yaml` in the shape the other tools read
(`domains: {domain: "reason date"}`, `addresses: {address: "reason date"}`), with the reason
`imported-mats` and the row's original date (contacted.csv has no date, so its entries carry none).
An existing entry is never overwritten. The write holds the writer lock.

A shared mail provider (gmail.com, outlook.com, ...) in the domain column is never added as a domain:
that would block every organisation using that provider. The address itself is still added.

Output is counts only: no address, domain or name from the files is ever printed.
"""

from __future__ import annotations

import argparse
import csv
import re
import sys
from pathlib import Path

import tenant
from writer_lock import SEATS, locked

REASON = "imported-mats"
SUPPRESSED_COLS = ["email", "domain", "reason", "date"]
CONTACTED_COLS = ["key", "domain", "name"]
EMAIL_RE = re.compile(r"^[^@\s,;]+@[^@\s,;]+\.[^@\s,;]+$")
DOMAIN_RE = re.compile(r"^[\w-]+(\.[\w-]+)+$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SHARED_EXACT = {
    "gmail.com", "googlemail.com", "icloud.com", "me.com", "mac.com", "aol.com", "proton.me", "protonmail.com",
    "pm.me", "web.de", "t-online.de", "freenet.de", "posteo.de", "mailbox.org", "ziggo.nl", "kpnmail.nl",
    "planet.nl", "home.nl", "hetnet.nl", "xs4all.nl", "chello.nl", "telenet.be", "skynet.be", "orange.fr",
    "free.fr", "wanadoo.fr", "laposte.net", "sfr.fr", "libero.it", "virgilio.it", "wp.pl", "o2.pl", "onet.pl",
    "interia.pl", "seznam.cz", "mail.ru", "zoho.com", "fastmail.com", "tutanota.com", "bluewin.ch", "gmx.net",
    "gmx.de", "gmx.at", "gmx.ch", "gmx.com", "hotmail.com", "hotmail.nl", "hotmail.de", "hotmail.be", "hotmail.fr",
    "hotmail.co.uk", "outlook.com", "outlook.nl", "outlook.de", "outlook.be", "live.com", "live.nl", "live.de",
    "live.be", "live.co.uk", "msn.com", "yahoo.com", "yahoo.de", "yahoo.fr", "yahoo.co.uk", "ymail.com",
    "yandex.ru", "yandex.com",
}


def is_shared_provider(domain: str) -> bool:
    """Exact names only: an organisation's own domain that merely starts like one (live.<org>.nl) is still
    blocked, so a provider missing here over-blocks (fails closed) instead of letting an organisation through."""
    return (domain or "").lower() in SHARED_EXACT


LEGAL_FORMS = {"stichting", "bv", "ltd", "gmbh", "ev", "vzw"}


def norm_name(name: str) -> str:
    """Lowercase, legal forms dropped (stichting, b.v., ltd, gmbh, e.V., vzw), spaces and punctuation removed.
    Mats's name keys carry no spaces, so 'Stichting Made of Air B.V.' must meet the key 'madeofair'."""
    words = re.findall(r"[^\W_]+", (name or "").lower().replace(".", ""))
    return "".join(w for w in words if w not in LEGAL_FORMS)


def suppressed_names(supp: dict | None = None) -> set[str]:
    """The `names:` keys of the suppression list, normalised. Read by pipeline.py, send.py and add_rows."""
    supp = (tenant.load(tenant.SUPPRESSION, {}) or {}) if supp is None else supp
    return {norm_name(str(n)) for n in (supp.get("names") or [])} - {""}


def norm_domain(value: str) -> str:
    return tenant.domain_of(value or "").split(":", 1)[0].strip(".")


def read_rows(path: Path, cols: list[str]) -> list[dict]:
    with path.open(newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        head = [c.strip().lower() for c in (reader.fieldnames or [])]
        missing = [c for c in cols if c not in head]
        if missing:
            sys.exit(f"{path.name}: expected columns {','.join(cols)}; missing {','.join(missing)}")
        return [{(k or "").strip().lower(): (v or "").strip() if isinstance(v, str) else "" for k, v in r.items()}
                for r in reader]


def plan(suppressed_rows: list[dict], contacted_rows: list[dict], existing: dict) -> tuple[dict, dict]:
    """What a merge would add, and the counts to print. Pure: touches no file."""
    have_a = {str(x).lower() for x in (existing.get("addresses") or {})}
    have_d = {str(x).lower() for x in (existing.get("domains") or {})}
    have_n = {str(x) for x in (existing.get("names") or [])}
    add = {"addresses": {}, "domains": {}, "names": []}
    c = {"rows": 0, "new_addresses": 0, "new_domains": 0, "new_names": 0, "already_known": 0,
         "no_domain": 0, "shared_provider": 0, "malformed": 0}

    def put_domain(d: str, value: str) -> None:
        if d in have_d or d in add["domains"]:
            c["already_known"] += 1
        else:
            add["domains"][d] = value
            c["new_domains"] += 1

    for r in suppressed_rows:
        c["rows"] += 1
        email = r.get("email", "").lower()
        dom = norm_domain(r.get("domain", ""))
        if not EMAIL_RE.match(email) or (dom and not DOMAIN_RE.match(dom)):
            c["malformed"] += 1
            continue
        date = r.get("date", "") if DATE_RE.match(r.get("date", "")) else ""
        value = f"{REASON} {date}".strip()
        if email in have_a or email in add["addresses"]:
            c["already_known"] += 1
        else:
            add["addresses"][email] = value
            c["new_addresses"] += 1
        if not dom:
            c["no_domain"] += 1
        elif is_shared_provider(dom):
            c["shared_provider"] += 1
        else:
            put_domain(dom, value)

    for r in contacted_rows:
        c["rows"] += 1
        key, raw = r.get("key", ""), r.get("domain", "")
        dom = norm_domain(raw)
        if not raw:
            if not key:
                c["malformed"] += 1
                continue
            c["no_domain"] += 1
            if key in have_n or key in add["names"]:
                c["already_known"] += 1
            else:
                add["names"].append(key)
                c["new_names"] += 1
            continue
        if not DOMAIN_RE.match(dom):
            c["malformed"] += 1
        elif is_shared_provider(dom):
            c["shared_provider"] += 1
        else:
            put_domain(dom, REASON)
    return add, c


def merge(add: dict, data: dict) -> dict:
    """Add the planned entries; an entry already in the list is left exactly as it is."""
    for kind in ("addresses", "domains"):
        if add[kind]:
            target = data.get(kind) or {}
            for k, v in add[kind].items():
                target.setdefault(k, v)
            data[kind] = target
    if add["names"]:
        names = list(data.get("names") or [])
        names += [n for n in add["names"] if n not in names]
        data["names"] = names
    return data


def report(c: dict, applied: bool) -> None:
    print(f"{c['rows']} rows read")
    print(f"  new addresses:      {c['new_addresses']}")
    print(f"  new domains:        {c['new_domains']}")
    print(f"  new name keys:      {c['new_names']}")
    print(f"  already known:      {c['already_known']}")
    print(f"  rows without domain: {c['no_domain']}")
    print(f"  shared mail provider (address only, domain not blocked): {c['shared_provider']}")
    print(f"  malformed rows:     {c['malformed']}")
    print("applied to the suppression list" if applied else "dry run: nothing written (add --apply to merge)")


def run(suppressed: Path | None, contacted: Path | None, apply: bool, seat: str = "manuel", wait: int = 30) -> dict:
    if not suppressed and not contacted:
        sys.exit("give --suppressed PATH, --contacted PATH, or both")
    for p in (suppressed, contacted):
        if p and not p.exists():
            sys.exit(f"not found: {p}")
    s_rows = read_rows(suppressed, SUPPRESSED_COLS) if suppressed else []
    c_rows = read_rows(contacted, CONTACTED_COLS) if contacted else []
    if not apply:
        _, counts = plan(s_rows, c_rows, tenant.load(tenant.SUPPRESSION, {}) or {})
        report(counts, applied=False)
        return counts
    with locked(seat, wait_seconds=wait):
        data = tenant.load(tenant.SUPPRESSION, {}) or {}  # read inside the lock: no lost update
        add, counts = plan(s_rows, c_rows, data)
        tenant.save(tenant.SUPPRESSION, merge(add, data))
    report(counts, applied=True)
    return counts


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--suppressed", type=Path, help="CSV with email,domain,reason,date")
    ap.add_argument("--contacted", type=Path, help="CSV with key,domain,name")
    ap.add_argument("--apply", action="store_true", help="merge into the suppression list (default: dry run)")
    ap.add_argument("--seat", default="manuel", choices=SEATS, help="writer-lock seat (default manuel)")
    ap.add_argument("--wait", type=int, default=30, help="seconds to wait for the writer lock")
    a = ap.parse_args()
    run(a.suppressed, a.contacted, a.apply, a.seat, a.wait)


if __name__ == "__main__":
    main()
