"""Tests for the pure parts of tools/next_batch.py (no files, no network).  Usage: python tools/test_next_batch.py"""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import next_batch as nb  # noqa: E402

ok = fails = 0


def check(name, cond):
    global ok, fails
    print(("ok    " if cond else "FAIL  ") + name)
    ok, fails = ok + bool(cond), fails + (not cond)


good = {"verdict": "fit", "middle": "you match volunteers to shifts by hand", "area": "matching volunteers to shifts",
        "area2": "sign-ups", "source_url": "https://voorbeeld.nl/vrijwilliger"}
check("a clean answer validates", nb.validate(good) is None)
check("a model reject is refused", nb.validate({"verdict": "reject", "skip": "no workflow"}) == "model: no workflow")
check("a digit in the middle line is refused", nb.validate(dict(good, middle="you handle 500 orders")) is not None)
check("a semicolon is refused", nb.validate(dict(good, middle="you match; and plan")) is not None)
check("two sentences are refused", nb.validate(dict(good, middle="you match. you plan")) is not None)
check("an address inside a field is refused", nb.validate(dict(good, area="mail info@voorbeeld.nl")) is not None)
check("a missing source url is refused", nb.validate(dict(good, source_url="")) is not None)
check("arms alternate D then E", [nb.arm_for(i) for i in range(4)] == ["D", "E", "D", "E"])
check("a donation address is not used", not nb.usable_address({"address": "donatie@voorbeeld.nl"}))
check("a general address is used", nb.usable_address({"address": "info@voorbeeld.nl"}))
check("no address is not usable", not nb.usable_address(None))
check("greeting name drops Stichting", nb.clean_name("Stichting Shareaty") == "Shareaty")
check("greeting name drops Stichting Beheer", nb.clean_name("Stichting Beheer De Nieuwe Nachtegaal") == "De Nieuwe Nachtegaal")
check("greeting name drops quotes", nb.clean_name('Kinderboerderij "de Heij"') == "Kinderboerderij de Heij")
check("greeting name drops a trailing B.V.", nb.clean_name("Freshtable B.V.") == "Freshtable")
check("greeting name keeps an inner apostrophe", nb.clean_name("Stichting Theater 't Kapelletje") == "Theater 't Kapelletje")
check("a bare legal form is kept rather than emptied", nb.clean_name("Stichting") == "Stichting")
print(f"\n{ok} passed, {fails} failed")
sys.exit(1 if fails else 0)
