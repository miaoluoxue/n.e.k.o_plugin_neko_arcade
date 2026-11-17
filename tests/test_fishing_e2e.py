"""钓鱼玩法的真实业务流测试。

这些测试从 ``handle_action`` 入口进入，经真实存档、鱼缸、鱼市和商店流程，
只对随机数与当前日期做必要的确定性替换。
"""

from __future__ import annotations

import asyncio
import copy
import json
from datetime import date
from pathlib import Path

from plugin.plugins.neko_arcade.games.fishing import game as fishing_module
from plugin.plugins.neko_arcade.games.fishing.game import FishingGame

ROOT = Path(__file__).resolve().parent.parent


class StubStore:
    def __init__(self) -> None:
        self.data = {}


class StubPlugin:
    def __init__(self, data_dir: Path) -> None:
        self.store = StubStore()
        self.plugin_dir = str(ROOT)
        self.config_dir = str(ROOT)
        self._data = str(data_dir)

    def data_path(self, *parts):
        return Path(self._data).joinpath(*parts) if parts else Path(self._data)

    async def store_get_user(self, gid, uid, default=None):
        return copy.deepcopy(self.store.data.get((gid, uid), default))

    async def store_save_user(self, gid, uid, data):
        self.store.data[(gid, uid)] = copy.deepcopy(data)


def _game(tmp_path) -> FishingGame:
    game = FishingGame(StubPlugin(tmp_path / "data"))
    game._config = json.loads(
        (ROOT / "data" / "config" / "fishing" / "config.json").read_text(
            encoding="utf-8"
        )
    )
    return game


def _fish(
    name: str = "鲫鱼",
    rarity: str = "common",
    length: float = 20.0,
    weight: float = 0.8,
    value: int = 50,
) -> dict:
    return {
        "name": name,
        "rarity": rarity,
        "length": length,
        "weight": weight,
        "value": value,
    }


def test_new_player_cast_tank_and_sell_round_trip(tmp_path, monkeypatch) -> None:
    game = _game(tmp_path)
    caught = _fish()

    def single_cast(data, rod, bait):
        data["tank"]["fishes"].append(caught)
        data["stats"]["total_caught"] += 1
        data["stats"]["species"].append(caught["name"])
        return {"kind": "fish", "fish": caught, **caught}

    monkeypatch.setattr(game, "_single_cast", single_cast)

    async def run():
        cast = await game.handle_action("user-a", "我想钓鱼")
        assert cast["outcome"] == "caught"
        assert cast["today_used"] == 1
        assert cast["facts"][0]["name"] == caught["name"]

        tank = await game.handle_action("user-a", "看看我的鱼缸")
        assert tank["outcome"] == "tank"
        assert "1/5" in tank["message"]
        assert "鲫鱼" in tank["message"]

        sold = await game.handle_action("user-a", "卖鱼 全部")
        assert sold["outcome"] == "sold"
        assert sold["coins"] == 50

        empty = await game.handle_action("user-a", "鱼缸")
        assert "鱼缸还是空的" in empty["message"]
        persisted = await game.get_user_data("user-a")
        assert persisted["coins"] == 50
        assert persisted["tank"]["fishes"] == []
        assert persisted["stats"]["market_trades"] == 1

    asyncio.run(run())


def test_daily_cast_limit_and_date_rollover(tmp_path, monkeypatch) -> None:
    game = _game(tmp_path)
    monkeypatch.setattr(game, "_single_cast", lambda data, rod, bait: {"kind": "empty"})

    async def run():
        for _ in range(5):
            result = await game.handle_action("daily", "钓鱼")
            assert result["outcome"] == "nothing"
        exhausted = await game.handle_action("daily", "钓鱼")
        assert exhausted["outcome"] == "no_casts"
        assert exhausted["today_used"] == 5

        data = await game.get_user_data("daily")
        data["day"] = "2000-01-01"
        data["casts_used"] = 5
        await game.save_user_data("daily", data)
        tomorrow = await game.handle_action("daily", "钓鱼")
        assert tomorrow["outcome"] == "nothing"
        assert tomorrow["today_used"] == 1

    asyncio.run(run())


def test_shop_buys_bait_repeatedly_but_rejects_duplicate_rod(tmp_path) -> None:
    game = _game(tmp_path)

    async def run():
        player = game._new_player()
        player["coins"] = 500
        await game.save_user_data("shopper", player)

        first = await game.handle_action("shopper", "鱼市买一个香谷鱼饵")
        assert first["outcome"] == "buy"
        assert first["coins"] == 455
        second = await game.handle_action("shopper", "购买香谷鱼饵")
        assert second["outcome"] == "buy"
        data = await game.get_user_data("shopper")
        assert data["baits"]["special_bait"] == 6

        rod = await game.handle_action("shopper", "购买疾风短竿")
        assert rod["outcome"] == "buy"
        duplicate = await game.handle_action("shopper", "买一把疾风短竿")
        assert duplicate["outcome"] == "buy_idle"

        listed = await game.handle_action("shopper", "鱼市")
        assert "疾风短竿" in listed["message"]
        missing = await game.handle_action("shopper", "买不存在的东西")
        assert "没有" in missing["message"]

    asyncio.run(run())


def test_equipment_switching_and_consumable_bait_fallback(tmp_path, monkeypatch) -> None:
    game = _game(tmp_path)

    async def run():
        player = game._new_player()
        player.update(
            {
                "coins": 1000,
                "rod": "quick",
                "rods": ["starter", "quick", "hunter"],
                "bait": "special_bait",
                "baits": {"plain": 0, "special_bait": 1, "deep_bait": 2},
            }
        )
        await game.save_user_data("equip", player)

        rod_list = await game.handle_action("equip", "鱼竿")
        assert "当前鱼竿" in rod_list["message"]
        switched = await game.handle_action("equip", "换竿 猎珍长竿")
        assert switched["outcome"] == "equip"
        missing_rod = await game.handle_action("equip", "换竿 不存在")
        assert "没有" in missing_rod["message"]

        bait_list = await game.handle_action("equip", "鱼饵")
        assert "香谷鱼饵" in bait_list["message"]
        selected = await game.handle_action("equip", "换饵 香谷鱼饵")
        assert selected["outcome"] == "equip"

        # 最后一枚特殊饵消耗完，必须自动回退默认饵，后续抛竿不能断。
        monkeypatch.setattr(
            game, "_single_cast", lambda data, rod, bait: {"kind": "empty"}
        )
        cast = await game.handle_action("equip", "钓鱼")
        assert cast["outcome"] == "nothing"
        data = await game.get_user_data("equip")
        assert data["bait"] == "plain"
        assert data["baits"]["special_bait"] == 0

    asyncio.run(run())


def test_cast_result_types_and_empty_protection(tmp_path, monkeypatch) -> None:
    game = _game(tmp_path)
    data = game._new_player()
    rod = {"catchRateBonus": 0.0, "failProtection": 0.2}
    bait = {"id": "plain", "catchRateBonus": 0.0}
    rolls = iter([0.99, 0.1])
    monkeypatch.setattr(fishing_module.random, "random", lambda: next(rolls))
    assert game._single_cast(data, rod, bait) == {"kind": "empty"}

    rolls = iter([0.99, 0.9, 0.1])
    monkeypatch.setattr(fishing_module.random, "random", lambda: next(rolls))
    monkeypatch.setattr(
        fishing_module.random, "choice", lambda seq: seq[0]
    )
    trash = game._single_cast(data, {"failProtection": 0.0}, bait)
    assert trash["kind"] == "trash"
    assert trash["name"]

    rolls = iter([0.99, 0.9, 0.9])
    monkeypatch.setattr(fishing_module.random, "random", lambda: next(rolls))
    event = game._single_cast(data, {"failProtection": 0.0}, bait)
    assert event["kind"] == "event"
    assert event["message"]


def test_tank_capacity_keeps_only_unsellable_species(
    tmp_path, monkeypatch
) -> None:
    game = _game(tmp_path)
    data = game._new_player()
    data["tank"]["fishes"] = [
        _fish(f"普通鱼{i}", value=10) for i in range(5)
    ]

    common = {
        "name": "放生鱼",
        "rarity": "common",
        "length": 10,
        "weight": 1,
        "value": 10,
    }
    monkeypatch.setattr(fishing_module.random, "random", lambda: 0.0)
    monkeypatch.setattr(
        fishing_module,
        "_generate_fish",
        lambda rarity, bait_id="plain": dict(common),
    )
    result = game._single_cast(
        data,
        {"catchRateBonus": 1.0, "failProtection": 0.0, "rarityBias": {}},
        {"id": "plain", "catchRateBonus": 0.0, "rarityBias": {}},
    )
    assert result["kind"] == "fish"
    assert "放生" in result["message"]
    assert len(data["tank"]["fishes"]) == 5

    legendary = {**common, "name": "鲲", "rarity": "legendary", "value": 0}
    monkeypatch.setattr(
        fishing_module,
        "_generate_fish",
        lambda rarity, bait_id="plain": dict(legendary),
    )
    result = game._single_cast(
        data,
        {"catchRateBonus": 1.0, "failProtection": 0.0, "rarityBias": {}},
        {"id": "plain", "catchRateBonus": 0.0, "rarityBias": {}},
    )
    assert result["kind"] == "fish"
    assert "已放入鱼缸收藏" in result["message"]
    assert len(data["tank"]["fishes"]) == 6


def test_tank_upgrade_cost_insufficient_and_max_level(tmp_path) -> None:
    game = _game(tmp_path)

    async def run():
        poor = game._new_player()
        await game.save_user_data("poor", poor)
        result = await game.handle_action("poor", "升级鱼缸")
        assert "需要 300" in result["message"]

        rich = game._new_player()
        rich["coins"] = 100_000
        rich["tank"]["level"] = 9
        await game.save_user_data("rich", rich)
        upgraded = await game.handle_action("rich", "鱼缸升级")
        assert upgraded["outcome"] == "upgrade"
        assert upgraded["facts"][0]["new_level"] == 10
        capped = await game.handle_action("rich", "升级鱼缸")
        assert "最高" in capped["message"]

    asyncio.run(run())


def test_sell_selector_errors_and_unsellable_only(tmp_path) -> None:
    game = _game(tmp_path)

    async def run():
        player = game._new_player()
        player["tank"]["fishes"] = [
            _fish("鲫鱼", value=40),
            _fish("鲤鱼", value=60),
            _fish("鲲", "legendary", value=0),
        ]
        await game.save_user_data("seller", player)

        assert "没有这一条" in (await game.handle_action("seller", "卖鱼 9"))["message"]
        assert "没有「草鱼」" in (
            await game.handle_action("seller", "售鱼 草鱼")
        )["message"]
        one = await game.handle_action("seller", "售鱼 2")
        assert one["coins"] == 60
        mixed = await game.handle_action("seller", "卖鱼 全部")
        assert mixed["outcome"] == "sold"
        data = await game.get_user_data("seller")
        assert len(data["tank"]["fishes"]) == 1
        assert data["tank"]["fishes"][0]["name"] == "鲲"
        unsellable = await game.handle_action("seller", "卖鱼 全部")
        assert "没有可以出售" in unsellable["message"]

    asyncio.run(run())


def test_status_and_players_are_isolated(tmp_path) -> None:
    game = _game(tmp_path)

    async def run():
        first = game._new_player()
        first["coins"] = 123
        first["tank"]["level"] = 2
        second = game._new_player()
        second["coins"] = 456
        await game.save_user_data("channel:a", first)
        await game.save_user_data("channel:b", second)

        status_a = await game.get_status("channel:a")
        status_b = await game.get_status("channel:b")
        assert status_a["coins"] == 123
        assert status_a["daily_casts"] == 9
        assert status_b["coins"] == 456
        assert status_b["daily_casts"] == 5
        assert await game.get_user_data("missing") is None

    asyncio.run(run())


def test_status_failure_returns_empty_and_logs(tmp_path, monkeypatch, caplog) -> None:
    game = _game(tmp_path)

    async def broken(_user_id):
        raise ValueError("private details")

    monkeypatch.setattr(game, "_load_player", broken)
    result = asyncio.run(game.get_status("broken"))
    assert result == {}
    assert "ValueError" in caplog.text
    assert "private details" not in caplog.text


def test_helpers_cover_seasons_sell_value_and_unknown_commands() -> None:
    assert fishing_module._season_ok({}, date(2026, 1, 1))
    assert fishing_module._season_ok(
        {"startDate": "2026-01-01", "endDateExclusive": "2026-02-01"},
        date(2026, 1, 15),
    )
    assert not fishing_module._season_ok(
        {"startDate": "2026-02-01", "endDateExclusive": "2026-03-01"},
        date(2026, 1, 15),
    )
    assert fishing_module._fish_sell_value(
        {"name": "不存在的鱼", "rarity": "common", "length": 1, "weight": 1}
    ) > 0
    assert fishing_module._fish_sell_value(
        {"name": "鲲", "rarity": "legendary", "length": 1, "weight": 1}
    ) == 0

    game = FishingGame(StubPlugin(Path(".")))
    assert asyncio.run(game.handle_action("x", "随便聊聊"))["outcome"] == "unknown"
    assert game.support_panel()["schemas"]


def test_unauthorised_rod_and_bait_are_not_selected(tmp_path) -> None:
    game = _game(tmp_path)

    async def run():
        await game.handle_action("new", "鱼缸")
        rod = await game.handle_action("new", "换竿 疾风短竿")
        bait = await game.handle_action("new", "换饵 沉流鱼饵")
        assert "没有" in rod["message"]
        assert "用完" in bait["message"]

    asyncio.run(run())
