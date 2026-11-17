"""修仙真实流程回归：从 ``handle_action`` 进入，经真实存档与业务对象结算。"""

from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path

from plugin.plugins.neko_arcade.games.xiuxian import game as xiuxian_module
from plugin.plugins.neko_arcade.games.xiuxian.core.guild import STORE_CAPACITY
from plugin.plugins.neko_arcade.games.xiuxian.core.npc import NPC
from plugin.plugins.neko_arcade.games.xiuxian.game import XiuxianGame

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

    def data_path(self, *parts: str) -> Path:
        return Path(self._data).joinpath(*parts) if parts else Path(self._data)

    async def store_get_user(self, gid, uid, default=None):
        return copy.deepcopy(self.store.data.get((gid, uid), default))

    async def store_save_user(self, gid, uid, data):
        self.store.data[(gid, uid)] = copy.deepcopy(data)


async def _game(tmp_path: Path) -> XiuxianGame:
    game = XiuxianGame(StubPlugin(tmp_path / "data"))
    game._config = json.loads(
        (ROOT / "data" / "config" / "xiuxian" / "config.json").read_text(
            encoding="utf-8"
        )
    )
    await game.on_register()
    return game


async def _started_game(tmp_path: Path, user_id: str = "user-a"):
    game = await _game(tmp_path)
    result = await game.handle_action(user_id, "踏入仙途")
    assert result["outcome"] == "start"
    return game, await game._load(user_id)


async def _create_sect(game: XiuxianGame, save) -> tuple[str, object]:
    save.add_lingshi(10000)
    await game.store.save(save)
    result = await game.handle_action(save.user_id, "开宗立派")
    assert result["outcome"] == "sect_create"
    guild = await game.guilds.store.load(save.sect)
    assert guild is not None
    return save.sect, guild


def test_start_status_and_player_isolation(tmp_path) -> None:
    async def run():
        game = await _game(tmp_path)

        before = await game.handle_action("alice", "修仙状态")
        assert before["outcome"] == "no_player"

        started = await game.handle_action("alice", "踏入仙途")
        assert started["outcome"] == "start"
        assert started["facts"][0]["name"] == "无名散修"

        repeated = await game.handle_action("alice", "踏入仙途")
        assert repeated["outcome"] == "already"

        status = await game.handle_action("alice", "修仙状态")
        assert status["outcome"] == "status"
        assert status["game_result"]["name"] == "无名散修"

        bob = await game.handle_action("bob", "修仙状态")
        assert bob["outcome"] == "no_player"

        game.store.clear_cache()
        restored = await game.get_user_data("alice")
        assert restored is not None
        assert restored["created_at"] > 0

    asyncio.run(run())


def test_sign_and_cultivate_update_real_save(tmp_path) -> None:
    async def run():
        game, save = await _started_game(tmp_path)
        before_stones = save.lingshi_total()

        sign = await game.handle_action(save.user_id, "修仙签到")
        assert sign["outcome"] == "sign"
        assert sign["facts"][0]["days"] == 1
        assert save.lingshi_total() > before_stones

        repeated = await game.handle_action(save.user_id, "修仙签到")
        assert repeated["outcome"] == "signed"

        cultivate = await game.handle_action(save.user_id, "修炼")
        assert cultivate["outcome"] == "cultivate"
        assert save.exp > 0

        game.store.clear_cache()
        restored = await game._load(save.user_id)
        assert restored.last_sign == save.last_sign
        assert restored.exp == save.exp

    asyncio.run(run())


def test_sect_store_full_keeps_bag_and_store_unchanged(tmp_path) -> None:
    async def run():
        game, save = await _started_game(tmp_path)
        _guild_id, guild = await _create_sect(game, save)
        guild.store = {"占位物": STORE_CAPACITY}
        await game.guilds.store.save(guild)
        save.bag["玄铁剑"] = 2
        await game.store.save(save)

        result = await game.handle_action(
            save.user_id, "宗门仓库 存入 玄铁剑x1"
        )
        assert result["outcome"] == "store_full"
        assert save.bag["玄铁剑"] == 2
        assert guild.store_count() == STORE_CAPACITY
        assert "玄铁剑" not in guild.store

        game.store.clear_cache()
        game.guilds.store.drop(guild.guild_id)
        restored_player = await game._load(save.user_id)
        restored_guild = await game.guilds.store.load(guild.guild_id)
        assert restored_player.bag["玄铁剑"] == 2
        assert restored_guild.store_count() == STORE_CAPACITY
        assert "玄铁剑" not in restored_guild.store

    asyncio.run(run())


def test_sect_war_loot_respects_store_capacity(tmp_path, monkeypatch) -> None:
    async def run():
        game, save = await _started_game(tmp_path)
        _guild_id, guild = await _create_sect(game, save)
        guild.store = {"占位物": STORE_CAPACITY}
        guild.spirit_stones = 10
        await game.guilds.store.save(guild)

        npc = NPC(
            nid="test-sect",
            name="测试宗",
            role="宗门",
            realm_idx=save.realm_idx,
            hp=1,
            attack=1,
            defense=0,
            loot=["宗门秘藏", "护山大阵残图"],
            reward_lingshi=123,
        )
        monkeypatch.setattr(
            xiuxian_module.NPCPool,
            "spawn_npc_sect",
            classmethod(lambda cls, player: npc),
        )
        monkeypatch.setattr(
            xiuxian_module.CombatEngine,
            "fight",
            staticmethod(
                lambda attacker, defender: {
                    "win": True,
                    "rounds": 1,
                    "hp_left": 1,
                    "detail": "第1回合击破对手",
                }
            ),
        )

        result = await game.handle_action(save.user_id, "宗门大战")
        assert result["outcome"] == "sectwar_win"
        fact = next(f for f in result["facts"] if f["kind"] == "sectwar_win")
        assert fact["stored"] == 0
        assert fact["overflow"] == 2
        assert fact["gain"] == 123
        assert guild.store_count() == STORE_CAPACITY
        assert guild.spirit_stones >= 133
        assert "2 件秘藏未能带回" in result["message"]

        game.guilds.store.drop(guild.guild_id)
        restored = await game.guilds.store.load(guild.guild_id)
        assert restored.store_count() == STORE_CAPACITY
        assert restored.spirit_stones == guild.spirit_stones

    asyncio.run(run())


def test_sect_salary_contribution_and_field_round_trip(tmp_path) -> None:
    async def run():
        game, save = await _started_game(tmp_path)
        _guild_id, guild = await _create_sect(game, save)
        guild.spirit_stones = 1000
        await game.guilds.store.save(guild)

        before_player = save.lingshi_total()
        salary = await game.handle_action(save.user_id, "宗门俸禄")
        assert salary["outcome"] == "sect_salary"
        assert save.lingshi_total() == before_player + 600
        repeated = await game.handle_action(save.user_id, "宗门俸禄")
        assert repeated["outcome"] == "sect_salary_cd"

        save.exp = 100
        await game.store.save(save)
        stones_before = guild.spirit_stones
        contribute = await game.handle_action(save.user_id, "宗门贡献 50")
        assert contribute["outcome"] == "sect_contribute"
        assert save.exp == 50
        assert guild.spirit_stones == stones_before + 100

        planted = await game.handle_action(save.user_id, "宗门药田 种灵芝")
        assert planted["outcome"] == "sect_plant"
        guild.herb_field["harvest_time"] = 0
        await game.guilds.store.save(guild)
        harvested = await game.handle_action(save.user_id, "宗门药田 收获")
        assert harvested["outcome"] == "sect_harvest"
        assert save.bag["灵芝"] > 0

    asyncio.run(run())


def test_seclusion_tick_settles_once(tmp_path) -> None:
    async def run():
        game, save = await _started_game(tmp_path)
        started = await game.handle_action(save.user_id, "闭关")
        assert started["outcome"] == "seclusion_start"
        save.extra["seclusion"]["end"] = 0
        await game.store.save(save)
        exp_before = save.exp

        first = await game.on_tick(save.user_id)
        assert first is not None
        assert "【出关】" in first
        assert save.exp > exp_before
        assert "seclusion" not in save.extra

        second = await game.on_tick(save.user_id)
        assert second is None or "【出关】" not in second
        assert save.exp > exp_before

    asyncio.run(run())


def test_unstarted_action_does_not_create_ghost_save(tmp_path) -> None:
    async def run():
        game = await _game(tmp_path)

        for command in ("仙宠", "小世界栽种 灵芝", "拍卖"):
            result = await game.handle_action("new-player", command)
            assert result["outcome"] == "no_player"

        assert game.plugin.store.data == {}
        assert await game.get_user_data("new-player") is None

    asyncio.run(run())


def test_pet_evolution_stops_at_max_quality_without_charging(tmp_path) -> None:
    async def run():
        game, save = await _started_game(tmp_path)
        pet_name = next(iter(game.pets.pets))
        save.extra["pets"] = {pet_name: {"level": 1, "exp": 0, "active": True}}
        save.add_lingshi(10000)
        await game.store.save(save)

        while game.pets.current_quality(save, pet_name) != "圣兽":
            result = await game.handle_action(save.user_id, f"进阶仙宠 {pet_name}")
            assert result["outcome"] == "pet_evolve"

        stones_at_max = save.lingshi_total()
        rejected = await game.handle_action(save.user_id, f"进阶仙宠 {pet_name}")
        assert rejected["outcome"] == "no_lingshi"
        assert "最高品质 圣兽" in rejected["message"]
        assert save.lingshi_total() == stones_at_max

        game.store.clear_cache()
        refreshed = await game._load(save.user_id)
        assert game.pets.current_quality(refreshed, pet_name) == "圣兽"

    asyncio.run(run())


def test_auctions_are_isolated_and_persisted_per_player(tmp_path) -> None:
    async def run():
        game, alice = await _started_game(tmp_path, "alice")
        bob = await game.handle_action("bob", "踏入仙途")
        assert bob["outcome"] == "start"
        bob_save = await game._load("bob")
        alice.add_lingshi(10000)
        bob_save.add_lingshi(10000)
        await game.store.save(alice)
        await game.store.save(bob_save)

        alice_open = await game.handle_action("alice", "拍卖")
        bob_open = await game.handle_action("bob", "拍卖")
        assert alice_open["outcome"] == "auction_view"
        assert bob_open["outcome"] == "auction_view"
        assert alice_open["game_result"]["item"]["name"] != ""
        assert bob_open["game_result"]["item"]["name"] != ""
        assert alice.extra["auction"] is not bob_save.extra["auction"]

        alice_item = alice.extra["auction"]["item"]["name"]
        bob_item = bob_save.extra["auction"]["item"]["name"]
        alice_price = int(
            alice.extra["auction"]["base"]
            * game.market.AUCTION_NPC_CEIL_RATIO
        ) + 1
        alice_bid = await game.handle_action("alice", f"竞价 {alice_price}")
        assert alice_bid["outcome"] == "auction_win"
        assert alice.bag[alice_item] == 1
        assert "auction" not in alice.extra

        game.store.clear_cache()
        bob_restored = await game._load("bob")
        assert bob_restored.extra["auction"]["item"]["name"] == bob_item
        bob_price = int(
            bob_restored.extra["auction"]["base"]
            * game.market.AUCTION_NPC_CEIL_RATIO
        ) + 1
        bob_bid = await game.handle_action("bob", f"竞价 {bob_price}")
        assert bob_bid["outcome"] == "auction_win"
        assert bob_restored.bag[bob_item] == 1

    asyncio.run(run())


def test_invalid_rank_challenge_does_not_consume_cooldown(tmp_path) -> None:
    async def run():
        game, save = await _started_game(tmp_path)
        before = save.extra.get("cd_rank")

        no_rank = await game.handle_action(save.user_id, "比试")
        assert no_rank["outcome"] == "rank_help"
        assert save.extra.get("cd_rank") == before

        no_target = await game.handle_action(save.user_id, "比试 99")
        assert no_target["outcome"] == "no_target"
        assert save.extra.get("cd_rank") == before

        game.store.clear_cache()
        restored = await game._load(save.user_id)
        assert restored.extra.get("cd_rank") == before

    asyncio.run(run())
