"""Tests for tools/sources/grok_import.py (pure vet function, no files, no network).  Usage: python tools/test_grok_import.py"""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "sources"))
import grok_import as g  # noqa: E402

ok = fails = 0


def check(name, cond):
    global ok, fails
    print(("ok    " if cond else "FAIL  ") + name)
    ok, fails = ok + bool(cond), fails + (not cond)


def row(**kw):
    base = dict(name="Voorbeeld", website="https://voorbeeld.nl", city="Amsterdam", country="NL", segment="sme",
                size_hint="", process_seen="orders by email", process_url="https://voorbeeld.nl/bestellen",
                printed_email="jan@voorbeeld.nl", email_url="")
    base.update(kw)
    return base


good, why = g.vet([row()], {})
check("a complete row is accepted and the evidence is kept", len(good) == 1 and "orders by email" in good[0]["size_hint"]
      and "https://voorbeeld.nl/bestellen" in good[0]["size_hint"])
check("no address is carried into the row", "@" not in str(good[0]))
check("no process_url is rejected", g.vet([row(process_url="")], {})[1]["no process_url"] == 1)
check("a social media site is rejected", g.vet([row(website="https://facebook.com/voorbeeld")], {})[0] == [])
check("an unlisted country is rejected", g.vet([row(country="US")], {})[0] == [])
check("GB is read as UK", g.vet([row(country="GB")], {})[0][0]["country"] == "UK")
check("segment must be known", g.vet([row(segment="startup")], {})[0] == [])
check("a known domain (pipeline, suppression, targets) is rejected", g.vet([row()], {"voorbeeld.nl": "suppression"})[0] == [])
check("a duplicate inside the file is rejected once", len(g.vet([row(), row(website="https://www.voorbeeld.nl/")], {})[0]) == 1)
check("Luxembourg is accepted", len(g.vet([row(country="lu", website="https://exemple.lu")], {})[0]) == 1)
print(f"\n{ok} passed, {fails} failed")
sys.exit(1 if fails else 0)
