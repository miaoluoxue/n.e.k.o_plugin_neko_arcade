"""诸天修仙完整业务回归：全部通过真实指令入口与持久化存档结算。"""

from __future__ import annotations

import asyncio
import copy
import json
import time
from pathlib import Path

from plugin.plugins.neko_arcade.games.xiuxian import game as xiuxian_module
from plugin.plugins.neko_arcade.games.xiuxian.core.npc import NPC
from plugin.plugins.neko_arcade.games.xiuxian.core.player import NEKO_ID
from plugin.plugins.neko_arcade.games.xiuxian.core.realm import RealmSystem
from plugin.plugins.neko_arcade.games.xiuxian.features import growth as xiuxian_growth
from plugin.plugins.neko_arcade.games.xiuxian.features import world as xiuxian_world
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
    game._config = json.loads((ROOT / "data" / "config" / "xiuxian" / "config.json").read_text(encoding="utf-8"))
    await game.on_register()
    return game


async def _started_game(tmp_path: Path):
    game = await _game(tmp_path)
    result = await game.handle_action("player", "踏入仙途")
    assert result["outcome"] == "start"
    return game, await game._load("player")


def _npc(name: str = "测试对手", *, hp: int = 10, loot: list[str] | None = None) -> NPC:
    return NPC(
        nid="test-npc",
        name=name,
        role="散修",
        realm_idx=0,
        hp=hp,
        attack=1,
        defense=1,
        loot=list(loot or []),
        reward_lingshi=123,
        quote="接招！",
    )


def test_growth_relationships_and_all_breakthrough_states(tmp_path, monkeypatch) -> None:
    async def run():
        game, save = await _started_game(tmp_path)

        assert (await game.handle_action(save.user_id, "改名"))["outcome"] == "rename_bad"
        assert (await game.handle_action(save.user_id, "改名 一二三四五六七八九"))["outcome"] == "rename_bad"
        assert (await game.handle_action(save.user_id, "改名 玄天"))["outcome"] == "no_lingshi"

        save.add_lingshi(5000)
        renamed = await game.handle_action(save.user_id, "# 改名 玄天")
        assert renamed["outcome"] == "rename"
        assert save.name == "玄天"

        assert (await game.handle_action(save.user_id, "结为道侣"))["outcome"] == "qinmidu_low"
        assert (await game.handle_action(save.user_id, "赠予百合花篮"))["outcome"] == "no_item"
        save.bag[game.neko.gift_item] = 1
        gifted = await game.handle_action(save.user_id, "赠予百合花篮")
        assert gifted["outcome"] == "gift"
        assert game.neko.gift_item not in save.bag
        assert save.qinmidu == game.neko.qinmidu_per_gift

        save.qinmidu = 300
        married = await game.handle_action(save.user_id, "结为道侣")
        assert married["outcome"] == "daolv"
        assert save.daolv == NEKO_ID
        assert (await game.handle_action(save.user_id, "结为道侣"))["outcome"] == "already"
        assert (await game.handle_action(save.user_id, "查询亲密度"))["outcome"] == "qinmidu"

        assert (await game.handle_action(save.user_id, "拜师"))["outcome"] == "shitu"
        assert NEKO_ID in save.disciples
        assert (await game.handle_action(save.user_id, "拜师"))["outcome"] == "already"
        save.disciples.remove(NEKO_ID)
        save.master = NEKO_ID
        assert (await game.handle_action(save.user_id, "拜师"))["outcome"] == "already"

        save.master = ""
        save.disciples = [NEKO_ID]
        save.realm_idx = 0
        save.exp = 0
        monkeypatch.setattr(xiuxian_growth.random, "random", lambda: 0.0)
        insufficient = await game.handle_action(save.user_id, "突破")
        assert insufficient["outcome"] == "breakthrough_fail"
        assert "修为不足" in insufficient["message"]

        save.exp = RealmSystem.realm_require(save.realm_idx)
        success = await game.handle_action(save.user_id, "幸运突破")
        assert success["outcome"] == "breakthrough_ok"
        assert save.realm_idx == 1

        monkeypatch.setattr(xiuxian_growth.random, "random", lambda: 0.999)
        save.exp = RealmSystem.realm_require(save.realm_idx)
        failed = await game.handle_action(save.user_id, "突破")
        assert failed["outcome"] == "breakthrough_fail"
        assert save.realm_idx == 1

        monkeypatch.setattr(xiuxian_growth.random, "random", lambda: 0.0)
        save.exp = RealmSystem.body_require(save.body_idx)
        body = await game.handle_action(save.user_id, "破体")
        assert body["outcome"] == "body_breakthrough_ok"
        assert save.body_idx == 1

        monkeypatch.setattr(xiuxian_growth.random, "random", lambda: 0.999)
        save.exp = RealmSystem.body_require(save.body_idx)
        body_fail = await game.handle_action(save.user_id, "破体")
        assert body_fail["outcome"] == "body_breakthrough_fail"

        save.extra["seclusion"] = {"end": time.time() + 60}
        await game.store.save(save)
        assert (await game.handle_action(save.user_id, "修炼"))["outcome"] == "secluding"
        assert (await game.handle_action(save.user_id, "突破"))["outcome"] == "secluding"
        assert (await game.handle_action(save.user_id, "破体"))["outcome"] == "secluding"

        game.store.clear_cache()
        restored = await game._load(save.user_id)
        assert restored.name == "玄天"
        assert restored.daolv == NEKO_ID
        assert restored.extra["seclusion"]["end"] > time.time()

    asyncio.run(run())

def test_pet_full_lifecycle_and_persistence(tmp_path) -> None:
    async def run():
        game, save = await _started_game(tmp_path)
        pet_name = next(iter(game.pets.pets))
        food_name = next(iter(game.pets.foods))

        assert (await game.handle_action(save.user_id, "仙宠"))["outcome"] == "no_pet"
        pet_list = await game.handle_action(save.user_id, "领养仙宠")
        assert pet_list["outcome"] == "pet_list"
        assert (await game.handle_action(save.user_id, "领养仙宠 不存在"))["outcome"] == "no_pet"

        save.lingshi_low = 0
        assert (await game.handle_action(save.user_id, f"领养仙宠 {pet_name}"))["outcome"] == "no_pet"
        save.add_lingshi(1_000_000)
        adopted = await game.handle_action(save.user_id, f"领养仙宠 {pet_name}")
        assert adopted["outcome"] == "pet_adopt"
        assert game.pets.active_name(save) == pet_name
        assert (await game.handle_action(save.user_id, f"领养仙宠 {pet_name}"))["outcome"] == "no_pet"
        assert (await game.handle_action(save.user_id, "出战仙宠 不存在"))["outcome"] == "no_pet"
        assert (await game.handle_action(save.user_id, f"出战仙宠 {pet_name}"))["outcome"] == "pet_active"

        view = await game.handle_action(save.user_id, "仙宠")
        assert view["outcome"] == "pet_view"
        assert game.pets.combat_bonus(save)["attack"] > 0
        assert (await game.handle_action(save.user_id, "喂给仙宠"))["outcome"] == "no_food"
        save.bag[food_name] = 3
        fed = await game.handle_action(save.user_id, "喂给仙宠")
        assert fed["outcome"] == "pet_feed"
        assert save.extra["pets"][pet_name]["level"] >= 1

        started = await game.handle_action(save.user_id, "派仙宠寻宝")
        assert started["outcome"] == "pet_explore"
        assert (await game.handle_action(save.user_id, "派仙宠寻宝"))["outcome"] == "exploring"
        assert (await game.handle_action(save.user_id, "结束仙宠寻宝"))["outcome"] == "exploring"
        save.extra["pets"][pet_name]["explore_end"] = 1
        recalled = await game.handle_action(save.user_id, "结束仙宠寻宝")
        assert recalled["outcome"] == "pet_explore_done"
        assert (await game.handle_action(save.user_id, "结束仙宠寻宝"))["outcome"] == "no_explore"

        await game.handle_action(save.user_id, "派仙宠寻宝")
        save.extra["pets"][pet_name]["explore_end"] = 1
        tick_text = await game.on_tick(save.user_id)
        assert tick_text is not None
        assert "寻宝" in tick_text

        evolved = await game.handle_action(save.user_id, "进阶仙宠")
        assert evolved["outcome"] == "pet_evolve"
        save.lingshi_low = save.lingshi_mid = save.lingshi_high = 0
        assert (await game.handle_action(save.user_id, "进阶仙宠"))["outcome"] == "no_lingshi"

        game.store.clear_cache()
        restored = await game._load(save.user_id)
        assert pet_name in restored.extra["pets"]
        assert restored.extra["pets"][pet_name]["active"] is True

    asyncio.run(run())


def test_equipment_pills_market_and_recipe_round_trip(tmp_path) -> None:
    async def run():
        game, save = await _started_game(tmp_path)
        save.add_lingshi(10_000_000)
        equips = game.catalog.list_class("装备", 30)
        assert len(equips) >= 2
        first = equips[0]
        first_slot = game._slot_of(first)
        second = next(item for item in equips[1:] if game._slot_of(item) == first_slot)
        pill = game.catalog.list_class("丹药", 1)[0]
        herb = game.catalog.list_class("草药", 1)[0]
        materials = game.catalog.list_class("材料", 3)

        assert (await game.handle_action(save.user_id, f"装备 {pill['name']}"))["outcome"] == "no_equip"
        assert (await game.handle_action(save.user_id, f"装备 {first['name']}"))["outcome"] == "no_item"
        save.bag[first["name"]] = 1
        equipped = await game.handle_action(save.user_id, f"装备 {first['name']}")
        assert equipped["outcome"] == "equip"
        save.bag[second["name"]] = 1
        replaced = await game.handle_action(save.user_id, f"装备 {second['name']}")
        assert replaced["outcome"] == "equip"
        assert save.bag[first["name"]] == 1
        assert (await game.handle_action(save.user_id, "我的装备"))["outcome"] == "equip_view"
        assert (await game.handle_action(save.user_id, "卸下 不存在"))["outcome"] == "no_equip"
        removed = await game.handle_action(save.user_id, f"卸下 {second['name']}")
        assert removed["outcome"] == "unequip"

        assert (await game.handle_action(save.user_id, f"服用 {first['name']}"))["outcome"] == "no_pill"
        assert (await game.handle_action(save.user_id, f"服用 {pill['name']}"))["outcome"] == "no_item"
        save.bag[pill["name"]] = 2
        used = await game.handle_action(save.user_id, f"服用 {pill['name']}")
        assert used["outcome"] == "use_pill"
        assert pill["name"] in save.bag

        shop = await game.handle_action(save.user_id, "市场")
        assert shop["outcome"] == "shop_view"
        assert (await game.handle_action(save.user_id, "市场 看看"))["outcome"] == "shop_help"
        assert (await game.handle_action(save.user_id, "市场 买 不存在"))["outcome"] == "no_item"
        gift = game.catalog.search(game.neko.gift_item)
        if gift is None:
            gift = pill
        gift_count = save.bag.get(gift["name"], 0)
        bought = await game.handle_action(save.user_id, f"市场 买 {gift['name']}x2")
        assert bought["outcome"] == "shop_buy"
        assert save.bag[gift["name"]] >= gift_count + 2

        assert (await game.handle_action(save.user_id, f"出售 {pill['name']}x99"))["outcome"] == "no_item"
        save.bag["非目录战利品"] = 2
        sold_special = await game.handle_action(save.user_id, "出售 非目录战利品x1")
        assert sold_special["outcome"] == "sell"
        assert save.bag["非目录战利品"] == 1
        save.bag[pill["name"]] = 2
        sold = await game.handle_action(save.user_id, f"出售 {pill['name']}x1")
        assert sold["outcome"] == "sell"
        assert save.bag[pill["name"]] == 1

        assert (await game.handle_action(save.user_id, "竞价 1"))["outcome"] == "bid_low"
        auction = await game.handle_action(save.user_id, "拍卖")
        assert auction["outcome"] == "auction_view"
        assert (await game.handle_action(save.user_id, "竞价"))["outcome"] == "bid_help"
        base = save.extra["auction"]["base"]
        assert (await game.handle_action(save.user_id, f"竞价 {base}"))["outcome"] == "bid_low"
        outbid = await game.handle_action(save.user_id, f"竞价 {int(base * 1.2)}")
        assert outbid["outcome"] == "auction_bid"

        assert (await game.handle_action(save.user_id, "采药"))["outcome"] == "gather"
        assert (await game.handle_action(save.user_id, "采药"))["outcome"] == "cd"
        assert (await game.handle_action(save.user_id, "采矿"))["outcome"] == "gather"
        assert (await game.handle_action(save.user_id, "采矿"))["outcome"] == "cd"

        save.bag[herb["name"]] = 10
        for item in game.catalog.list_class("草药", 2):
            save.bag[item["name"]] = 10
        for item in materials:
            save.bag[item["name"]] = 10
        assert (await game.handle_action(save.user_id, "炼丹"))["outcome"] == "refine"
        assert (await game.handle_action(save.user_id, "炼器"))["outcome"] == "forge"

        combine = next((r for r in game.craft.recipes.combine if r.get("materials")), None)
        assert combine is not None
        for mat in combine["materials"]:
            save.bag[mat["name"]] = 20
        made = await game.handle_action(save.user_id, f"合成 {combine['name']}")
        assert made["outcome"] == "combine"
        assert save.bag[combine["name"]] >= 1

        process = next((r for r in game.craft.recipes.process if r.get("inputs") and r.get("outputs")), None)
        assert process is not None
        for item in process["inputs"]:
            save.bag[item["name"]] = 20
        processed = await game.handle_action(save.user_id, f"加工 {process['name']}")
        assert processed["outcome"] == "process"
        assert (await game.handle_action(save.user_id, "合成"))["outcome"] == "recipe_view"
        assert (await game.handle_action(save.user_id, "加工"))["outcome"] == "recipe_view"
        assert (await game.handle_action(save.user_id, "配方"))["outcome"] == "recipe_help"
        assert (await game.handle_action(save.user_id, "配方 不存在"))["outcome"] == "no_recipe"
        assert (await game.handle_action(save.user_id, f"配方 {combine['name']}"))["outcome"] == "recipe_view"
        assert (await game.handle_action(save.user_id, f"配方 {process['name']}"))["outcome"] == "recipe_view"

        game.store.clear_cache()
        restored = await game._load(save.user_id)
        assert restored.bag[combine["name"]] >= 1

    asyncio.run(run())


def test_tasks_achievements_ranking_and_world_progression(tmp_path, monkeypatch) -> None:
    async def run():
        game, save = await _started_game(tmp_path)
        save.add_lingshi(200_000)

        task_view = await game.handle_action(save.user_id, "每日任务")
        assert task_view["outcome"] == "task_view"
        assert (await game.handle_action(save.user_id, "提交每日任务"))["outcome"] == "task_incomplete"
        for task in game.tasks.DAILY_TASKS:
            game.tasks.record(save, task["id"], task["target"])
        claimed = await game.handle_action(save.user_id, "提交每日任务")
        assert claimed["outcome"] == "task_claim"
        assert (await game.handle_action(save.user_id, "提交每日任务"))["outcome"] == "task_incomplete"
        achievements = await game.handle_action(save.user_id, "成就")
        assert achievements["outcome"] == "achievement_view"
        assert achievements["game_result"]["unlocked"] >= 1

        ranking = await game.handle_action(save.user_id, "天榜")
        assert ranking["outcome"] == "ranking_view"
        target = next(row["rank"] for row in ranking["game_result"] if row["is_npc"])
        monkeypatch.setattr(game.ranking, "npc_at_rank", lambda _save, _rank: _npc())
        monkeypatch.setattr(
            xiuxian_module.CombatEngine,
            "fight",
            staticmethod(lambda *_args: {"win": True, "rounds": 1, "hp_left": 1, "detail": "胜利"}),
        )
        rank_win = await game.handle_action(save.user_id, f"比试 {target}")
        assert rank_win["outcome"] == "rank_win"
        save.extra.pop("cd_rank", None)
        monkeypatch.setattr(
            xiuxian_module.CombatEngine,
            "fight",
            staticmethod(lambda *_args: {"win": False, "rounds": 1, "hp_left": 1, "detail": "失败"}),
        )
        rank_lose = await game.handle_action(save.user_id, f"比试 {target}")
        assert rank_lose["outcome"] == "rank_lose"
        assert (await game.handle_action(save.user_id, f"比试 {target}"))["outcome"] == "cd"

        success_world = {
            "world": {"name": "修真界"},
            "danger": False,
            "type": "exp",
            "value": 500,
            "detail": "修为 +500",
            "msg": "投影成功",
        }
        monkeypatch.setattr(game.zhutian, "project", lambda _save: asyncio.sleep(0, result=success_world))
        projected = await game.handle_action(save.user_id, "投影诸天")
        assert projected["outcome"] == "zhutian_ok"
        assert (await game.handle_action(save.user_id, "投影诸天"))["outcome"] == "cd"
        save.extra.pop("cd_zhutian", None)
        danger_world = {
            "world": {"name": "荒古禁地"},
            "danger": True,
            "lost": 99,
            "msg": "遭遇劫难",
        }
        monkeypatch.setattr(game.zhutian, "project", lambda _save: asyncio.sleep(0, result=danger_world))
        danger = await game.handle_action(save.user_id, "投影诸天")
        assert danger["outcome"] == "zhutian_danger"

        assert (await game.handle_action(save.user_id, "小世界"))["outcome"] == "xsj_view"
        assert (await game.handle_action(save.user_id, "开辟小世界"))["outcome"] == "xsj_open"
        assert (await game.handle_action(save.user_id, "开辟小世界"))["outcome"] == "no_lingshi"
        assert (await game.handle_action(save.user_id, "小世界栽种 不存在"))["outcome"] == "xsj_err"
        assert (await game.handle_action(save.user_id, "收获小世界作物"))["outcome"] == "xsj_err"
        assert (await game.handle_action(save.user_id, "小世界栽种 灵稻"))["outcome"] == "xsj_plant"
        assert (await game.handle_action(save.user_id, "小世界栽种 灵稻"))["outcome"] == "xsj_err"
        assert (await game.handle_action(save.user_id, "收获小世界作物"))["outcome"] == "xsj_err"
        save.extra["xiaoshijie"]["crop"]["harvest_time"] = 0
        harvested = await game.handle_action(save.user_id, "收获小世界作物")
        assert harvested["outcome"] == "xsj_harvest"
        evolved = await game.handle_action(save.user_id, "演化小世界")
        assert evolved["outcome"] == "xsj_evolve"
        save.lingshi_low = save.lingshi_mid = save.lingshi_high = 0
        assert (await game.handle_action(save.user_id, "演化小世界"))["outcome"] == "no_lingshi"

        save.add_lingshi(100_000)
        assert (await game.handle_action(save.user_id, "修炼魔功"))["outcome"] == "no_moshi"
        offered = await game.handle_action(save.user_id, "供奉魔石 2")
        assert offered["outcome"] == "moshi_offer"
        trained = await game.handle_action(save.user_id, "修炼魔功 1")
        assert trained["outcome"] == "mogong"
        assert (await game.handle_action(save.user_id, "魔界"))["outcome"] == "mojie_view"
        assert (await game.handle_action(save.user_id, "参悟神石"))["outcome"] == "no_shenshi"
        assert (await game.handle_action(save.user_id, "供奉神石 2"))["outcome"] == "shenshi_offer"
        assert (await game.handle_action(save.user_id, "参悟神石 1"))["outcome"] == "canwu"
        assert (await game.handle_action(save.user_id, "神界"))["outcome"] == "shenjie_view"
        assert (await game.handle_action(save.user_id, "周年签到"))["outcome"] == "anniversary"
        assert (await game.handle_action(save.user_id, "周年签到"))["outcome"] == "signed"

        assert (await game.handle_action(save.user_id, "探索秘境"))["outcome"].startswith("secret_")
        assert (await game.handle_action(save.user_id, "探索秘境"))["outcome"] == "cd"
        assert (await game.handle_action(save.user_id, "和猫娘说话"))["outcome"] == "chat"

    asyncio.run(run())


def test_secret_events_and_next_day_sign_and_reminders(tmp_path, monkeypatch) -> None:
    async def run():
        game, save = await _started_game(tmp_path)
        world_module = xiuxian_world
        for index, expected in enumerate(("lingshi", "material", "exp", "nothing")):
            save.extra.pop("cd_secret", None)
            monkeypatch.setattr(world_module.random, "choice", lambda rows, i=index: rows[i])
            result = await game.handle_action(save.user_id, "探索秘境")
            assert result["outcome"] == f"secret_{expected}"

        save.last_sign = time.strftime("%Y-%m-%d", time.localtime(time.time() - 86400))
        save.sign_days = 2
        signed = await game.handle_action(save.user_id, "签到")
        assert signed["outcome"] == "sign"
        assert save.sign_days == 3

        save.exp = 0
        save.extra.clear()
        text = await game.on_tick(save.user_id)
        assert text is not None
        assert "每日任务" in text or "修炼" in text

    asyncio.run(run())


def test_all_combat_modes_cover_win_loss_and_cooldown(tmp_path, monkeypatch) -> None:
    async def run():
        game, save = await _started_game(tmp_path)
        save.add_lingshi(100_000)
        monkeypatch.setattr(
            xiuxian_module.NPCPool,
            "spawn_sanxiu",
            classmethod(lambda _cls, _player, _role="散修": _npc(loot=["战利品"])),
        )
        monkeypatch.setattr(
            xiuxian_module.NPCPool,
            "spawn_boss",
            classmethod(lambda _cls, _player, _idx=0: _npc("妖王", loot=["妖丹"])),
        )
        monkeypatch.setattr(
            xiuxian_module.NPCPool,
            "spawn_tuanben_boss",
            classmethod(lambda _cls, _player: _npc("帝尊", loot=["帝血"])),
        )
        monkeypatch.setattr(
            xiuxian_module.NPCPool,
            "spawn_npc_sect",
            classmethod(lambda _cls, _player: _npc("血煞宗", loot=["秘藏"])),
        )
        monkeypatch.setattr(
            xiuxian_module.NPCPool,
            "spawn_teammate",
            classmethod(lambda _cls, _player: _npc("队友")),
        )

        def win(*_args):
            return {"win": True, "rounds": 1, "hp_left": 1, "detail": "获胜"}

        def lose(*_args):
            return {"win": False, "rounds": 1, "hp_left": 1, "detail": "落败"}

        for command, cd_key in (("打劫", "cd_rob"), ("切磋", "cd_duel")):
            monkeypatch.setattr(xiuxian_module.CombatEngine, "fight", staticmethod(win))
            won = await game.handle_action(save.user_id, command)
            assert won["outcome"].endswith("_win")
            assert (await game.handle_action(save.user_id, command))["outcome"] == "cd"
            save.extra.pop(cd_key, None)
            monkeypatch.setattr(xiuxian_module.CombatEngine, "fight", staticmethod(lose))
            lost = await game.handle_action(save.user_id, command)
            assert lost["outcome"].endswith("_lose")

        monkeypatch.setattr(xiuxian_module.CombatEngine, "fight", staticmethod(win))
        boss_win = await game.handle_action(save.user_id, "讨伐")
        assert boss_win["outcome"] == "boss_win"
        assert save.bag["妖丹"] == 1
        assert (await game.handle_action(save.user_id, "讨伐"))["outcome"] == "cd"
        save.extra.pop("cd_boss", None)
        monkeypatch.setattr(xiuxian_module.CombatEngine, "fight", staticmethod(lose))
        boss_lose = await game.handle_action(save.user_id, "讨伐")
        assert boss_lose["outcome"] == "boss_lose"

        monkeypatch.setattr(xiuxian_module.CombatEngine, "fight", staticmethod(win))
        raid_win = await game.handle_action(save.user_id, "团本")
        assert raid_win["outcome"] == "tuanben_win"
        assert save.bag["帝血"] == 1
        assert (await game.handle_action(save.user_id, "团本"))["outcome"] == "cd"
        save.extra.pop("tuanben_cd", None)
        monkeypatch.setattr(xiuxian_module.CombatEngine, "fight", staticmethod(lose))
        raid_lose = await game.handle_action(save.user_id, "团本")
        assert raid_lose["outcome"] == "tuanben_lose"

        assert (await game.handle_action(save.user_id, "宗门大战"))["outcome"] == "no_sect"
        save.add_lingshi(20_000)
        assert (await game.handle_action(save.user_id, "开宗立派"))["outcome"] == "sect_create"
        guild = await game.guilds.store.load(save.sect)
        assert guild is not None
        guild.spirit_stones = 10_000
        await game.guilds.store.save(guild)
        monkeypatch.setattr(xiuxian_module.CombatEngine, "fight", staticmethod(win))
        sect_win = await game.handle_action(save.user_id, "宗门大战")
        assert sect_win["outcome"] == "sectwar_win"
        assert (await game.handle_action(save.user_id, "宗门大战"))["outcome"] == "cd"
        save.extra.pop("cd_sectwar", None)
        guild.spirit_stones = 1_000
        await game.guilds.store.save(guild)
        monkeypatch.setattr(xiuxian_module.CombatEngine, "fight", staticmethod(lose))
        sect_lose = await game.handle_action(save.user_id, "宗门大战")
        assert sect_lose["outcome"] == "sectwar_lose"
        assert guild.spirit_stones == 950

        game.store.clear_cache()
        restored = await game._load(save.user_id)
        assert restored.bag["帝血"] == 1

    asyncio.run(run())


def test_sect_edge_paths_store_rollback_field_and_lazy_income(tmp_path, monkeypatch) -> None:
    async def run():
        game, save = await _started_game(tmp_path)
        for command in ("我的宗门", "宗门俸禄", "宗门仓库", "宗门贡献 1", "宗门药田", "宗门大战"):
            assert (await game.handle_action(save.user_id, command))["outcome"] == "no_sect"
        assert (await game.handle_action(save.user_id, "开宗立派"))["outcome"] == "no_lingshi"

        save.add_lingshi(20_000)
        assert (await game.handle_action(save.user_id, "开宗立派"))["outcome"] == "sect_create"
        assert (await game.handle_action(save.user_id, "开宗立派"))["outcome"] == "already"
        guild = await game.guilds.store.load(save.sect)
        assert guild is not None

        empty_store = await game.handle_action(save.user_id, "宗门仓库")
        assert empty_store["outcome"] == "sect_store"
        assert (await game.handle_action(save.user_id, "宗门仓库 帮助"))["outcome"] == "sect_store_help"
        assert (await game.handle_action(save.user_id, "宗门仓库 存入 玄铁剑"))["outcome"] == "no_item"
        save.bag["玄铁剑"] = 2
        assert (await game.handle_action(save.user_id, "宗门仓库 存入 玄铁剑x1"))["outcome"] == "sect_store_in"
        assert guild.store["玄铁剑"] == 1
        view_store = await game.handle_action(save.user_id, "宗门仓库")
        assert view_store["outcome"] == "sect_store"
        assert (await game.handle_action(save.user_id, "宗门仓库 取出 不存在"))["outcome"] == "no_item"
        assert (await game.handle_action(save.user_id, "宗门仓库 取出 玄铁剑"))["outcome"] == "sect_store_out"
        assert save.bag["玄铁剑"] == 2

        save.bag["回滚测试"] = 1
        monkeypatch.setattr(game.guilds, "store_put", lambda *_args, **_kwargs: asyncio.sleep(0, result=False))
        assert (await game.handle_action(save.user_id, "宗门仓库 存入 回滚测试"))["outcome"] == "store_full"
        assert save.bag["回滚测试"] == 1

        guild.spirit_stones = 0
        await game.guilds.store.save(guild)
        assert (await game.handle_action(save.user_id, "宗门俸禄"))["outcome"] == "sect_salary_low"
        guild.spirit_stones = 1_000
        guild.last_settle_time = time.time() - 1_200
        await game.guilds.store.save(guild)
        shown = await game.handle_action(save.user_id, "我的宗门")
        assert shown["outcome"] == "sect_show"
        assert "懒结算" in shown["message"]

        save.exp = 0
        assert (await game.handle_action(save.user_id, "宗门贡献"))["outcome"] == "no_exp"
        save.exp = 10
        assert (await game.handle_action(save.user_id, "宗门贡献 5"))["outcome"] == "sect_contribute"
        assert (await game.handle_action(save.user_id, "宗门贡献 5"))["outcome"] == "cd"
        save.extra.pop("cd_contribute", None)
        assert (await game.handle_action(save.user_id, "宗门贡献"))["outcome"] == "sect_contribute"

        assert (await game.handle_action(save.user_id, "宗门药田 收获"))["outcome"] == "no_herb"
        planted = await game.handle_action(save.user_id, "宗门药田 种植 灵芝")
        assert planted["outcome"] == "sect_plant"
        assert (await game.handle_action(save.user_id, "宗门药田 种 人参"))["outcome"] == "growing"
        guild.herb_field["harvest_time"] = time.time() + 60
        await game.guilds.store.save(guild)
        growing = await game.handle_action(save.user_id, "宗门药田 收获")
        assert growing["outcome"] == "growing"
        guild.herb_field["harvest_time"] = 0
        await game.guilds.store.save(guild)
        harvested = await game.handle_action(save.user_id, "宗门药田 收获")
        assert harvested["outcome"] == "sect_harvest"
        assert save.bag["灵芝"] > 0

        game.guilds.store.drop(guild.guild_id)
        game.store.clear_cache()
        restored_player = await game._load(save.user_id)
        restored_guild = await game.guilds.store.load(restored_player.sect)
        assert restored_guild is not None
        assert restored_player.bag["灵芝"] > 0

    asyncio.run(run())
