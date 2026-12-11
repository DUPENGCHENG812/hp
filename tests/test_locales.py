"""Locale completeness guards for the Japanese-first desktop UI."""

import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
LOCALES = ROOT / "src" / "hp_atp" / "locales"
# Keys built at runtime from a validated suffix, e.g. link_<state> or event_<category>.
DYNAMIC_PREFIXES = ("device_protocol_", "device_transport_", "link_", "protection_", "trend_axis_")


def load_keys(name):
    return json.loads((LOCALES / f"{name}.json").read_text(encoding="utf-8"))


def test_locales_share_the_same_keys_and_no_empty_values():
    japanese, chinese, english = load_keys("ja"), load_keys("zh"), load_keys("en")
    assert japanese.keys() == chinese.keys() == english.keys()
    for name, table in (("ja", japanese), ("zh", chinese), ("en", english)):
        assert all(str(value).strip() for value in table.values()), f"empty value in {name}"


def test_static_ui_literals_exist_in_the_japanese_catalogue():
    japanese = load_keys("ja")
    used = set()
    for path in (ROOT / "src" / "hp_atp").rglob("*.py"):
        for match in re.finditer(r'\b(?:tr_key|tr)\(\s*"([^"]+)"', path.read_text(encoding="utf-8")):
            used.add(match.group(1))
    missing = {key for key in used if key not in japanese
               and not any(key.startswith(prefix) for prefix in DYNAMIC_PREFIXES)}
    assert not missing, f"untranslated UI literals: {sorted(missing)}"
