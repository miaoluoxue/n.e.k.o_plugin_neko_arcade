"""人生重开条件表达式：白名单解析与随包数据全量校验。"""

from __future__ import annotations

import json
from pathlib import Path

from plugin.plugins.neko_arcade.games.remake.property import Property
from plugin.plugins.neko_arcade.games.remake.utils import parse_condition

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "games" / "remake" / "resources" / "data"


def _shipped_conditions() -> set[str]:
    found = set()
    for name in ("talents.json", "events.json", "age.json"):
        data = json.loads((DATA / name).read_text(encoding="utf-8"))
        for item in data.values():
            if not isinstance(item, dict):
                continue
            for key in ("condition", "include", "exclude"):
                value = item.get(key)
                if isinstance(value, str) and value.strip():
                    found.add(value)
    return found


def test_all_shipped_conditions_parse_without_eval() -> None:
    conditions = _shipped_conditions()
    assert len(conditions) > 1000
    prop = Property()
    invalid = []
    for condition in conditions:
        predicate = parse_condition(condition)
        if str(predicate.__doc__ or "").startswith("invalid:"):
            invalid.append(condition)
        assert isinstance(predicate(prop), bool)
    assert not invalid, invalid[:10]


def test_condition_semantics_comparison_boolean_and_membership() -> None:
    prop = Property()
    prop.INT = 10
    prop.CHR = 9
    prop.EVT = {10001}
    prop.TLT = {1026}
    assert parse_condition("INT>8")(prop)
    assert parse_condition("(INT>8)&(EVT?[10001,10002])")(prop)
    assert parse_condition("(CHR<3)|(TLT?[1026])")(prop)
    assert not parse_condition("EVT![10001]")(prop)


def test_condition_rejects_arbitrary_python() -> None:
    malicious = (
        "__import__('os').system('echo unsafe')",
        "(lambda: 1)()",
        "INT.__class__",
        "[x for x in range(3)]",
    )
    prop = Property()
    for condition in malicious:
        predicate = parse_condition(condition)
        assert str(predicate.__doc__ or "").startswith("invalid:")
        assert predicate(prop) is False


def test_malformed_condition_fails_closed_without_looping(caplog) -> None:
    predicate = parse_condition("(INT>8")
    assert predicate(Property()) is False
    assert str(predicate.__doc__ or "").startswith("invalid:")
    assert "条件语法无效" in caplog.text
