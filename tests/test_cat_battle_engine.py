"""猫猫进化底层战斗引擎的确定性测试。

覆盖真实属性结算、Buff 生命周期、伤害/毒/连击以及完整回合流程；
随机暴击统一 monkeypatch，结果不受运行次数影响。
"""

from __future__ import annotations

import pytest
from plugin.plugins.neko_arcade.games.cat_evolution.battle import (
    pokemon as pokemon_module,
)
from plugin.plugins.neko_arcade.games.cat_evolution.battle.buff import new_buff
from plugin.plugins.neko_arcade.games.cat_evolution.battle.enums import (
    BuffPriority,
    DamageType,
    Trigger,
)
from plugin.plugins.neko_arcade.games.cat_evolution.battle.gameBoard import GameBoard
from plugin.plugins.neko_arcade.games.cat_evolution.battle.logger import Logger
from plugin.plugins.neko_arcade.games.cat_evolution.battle.msgManager import MsgManager
from plugin.plugins.neko_arcade.games.cat_evolution.battle.msgPack import MsgPack
from plugin.plugins.neko_arcade.games.cat_evolution.battle.pokemon import (
    Pokemon,
    add_num,
    add_num_eval,
    add_percent,
    is_enemy,
    is_enemy_taken,
    is_pokemon,
    is_self,
    multi,
    multi_eval,
)


def _battle(
    our_skills: list[str] | None = None,
    enemy_skills: list[str] | None = None,
    *,
    init: bool = True,
):
    logger = Logger()
    logger.clean()
    manager = MsgManager(logger)
    board = GameBoard(logger, manager)
    our = Pokemon(manager, logger, board)
    enemy = Pokemon(manager, logger, board)
    our.name = "我方"
    enemy.name = "敌方"
    our.skillGroup = list(our_skills or [])
    enemy.skillGroup = list(enemy_skills or [])
    board.add_ally(our)
    board.add_enemy(enemy)
    if init:
        board.init()
    return board, our, enemy, manager, logger


def test_pokemon_core_getters_and_tag_operations() -> None:
    _, pokemon, _, _, _ = _battle(init=False)
    pokemon.lv = 3
    pokemon.CRIT = 17
    pokemon.CSD = 2.5
    assert pokemon.get_atk() == 20
    assert pokemon.get_def() == 10
    assert pokemon.get_spd() == 10
    assert pokemon.get_lv() == 3
    assert pokemon.get_crit() == 17
    assert pokemon.get_csd() == 2.5
    assert pokemon.get_life_inc_spd() == 1

    pokemon.add_tag("a", 2)
    assert pokemon.check_tag("a")
    assert pokemon.get_tag("a") == 2
    pokemon.change_tag("a", 5)
    assert pokemon.get_tag("a") == 5
    pokemon.remove_tag("a")
    pokemon.remove_tag("missing")
    assert not pokemon.check_tag("a")
    assert pokemon.__eq__(None) is False
    assert pokemon.__eq__(object()) is NotImplemented
    assert pokemon != object()


def test_msg_pack_all_value_mutators_are_type_safe() -> None:
    _, pokemon, _, _, _ = _battle(init=False)
    pack = (
        MsgPack.get_atk_pack()
        .our(pokemon)
        .atk(10)
        .defe(4)
        .spd(8)
        .hp(30)
        .lv(2)
        .life_inc_spd(1)
        .crit(3)
        .csd(2)
    )
    pack.change_atk(add_percent(10))
    pack.change_def(add_num(2))
    pack.change_spd(multi(2))
    pack.change_max_hp(add_num_eval(lambda: 5))
    pack.change_lv(add_num(1))
    pack.change_life_inc_spd(multi_eval(lambda: 2))
    pack.change_crit(add_num(7))
    pack.change_csd(add_num(0.5))
    assert pack.get_atk() == 11
    assert pack.get_def() == 6
    assert pack.get_spd() == 16
    assert pack.get_max_hp() == 35
    assert pack.get_lv() == 3
    assert pack.get_life_inc_spd() == 2
    assert pack.get_crit() == 10
    assert pack.get_csd() == 2.5
    assert pack.get_our() is pokemon
    assert pack.get_name() == "我方"

    damage = MsgPack.damage_pack(pokemon, None, 10.4, DamageType.POISON)
    damage.change_damage(lambda value: value * 120 / 100)
    assert damage.get_damage() == 12
    assert damage.check_damage_type(DamageType.POISON)
    assert "damage" in str(damage)

    pack.not_allow()
    assert not pack.get_allow()
    with pytest.raises(ValueError, match="循环使用"):
        pack.trigger_type(Trigger.ATTACK)


def test_basic_attack_respects_defense_and_crit(monkeypatch) -> None:
    _, our, enemy, manager, logger = _battle()
    enemy.hp = 50
    our.ATK = 30
    enemy.DEF = 10

    monkeypatch.setattr(pokemon_module.random, "random", lambda: 0.99)
    our.attack(enemy)
    assert enemy.hp == 30

    our.CRIT = 100
    our.CSD = 2
    monkeypatch.setattr(pokemon_module.random, "random", lambda: 0)
    our.attack(enemy)
    assert enemy.hp == -10
    assert "暴击" in logger.get_log()
    assert manager.force_end


def test_penetrating_and_real_damage_ignore_defense(monkeypatch) -> None:
    _, our, enemy, _, _ = _battle()
    our.ATK = 30
    enemy.DEF = 999
    enemy.hp = 100
    monkeypatch.setattr(pokemon_module.random, "random", lambda: 0.99)

    Pokemon._attack(our, MsgPack.atk_pack().our(our).enemy(enemy).perfw().percent(50))
    assert enemy.hp == 85

    Pokemon.counter(our, MsgPack.atk_pack().our(our).enemy(enemy).percent(20))
    assert enemy.hp == 79


def test_change_csd_changes_critical_damage_not_critical_rate() -> None:
    _, pokemon, _, _, _ = _battle()
    pokemon.change_csd("暴伤强化", add_num(1))
    assert pokemon.get_crit() == 0
    assert pokemon.get_csd() == 3


def test_change_crit_and_damage_helpers() -> None:
    _, pokemon, enemy, manager, _ = _battle()
    pokemon.change_crit("尖牙", add_num(25))
    pokemon.change_spd("机敏", add_num(5))
    pokemon.change_damage("野性", add_percent(20))
    assert pokemon.get_crit() == 25
    assert pokemon.get_spd() == 15

    pack = MsgPack.damage_pack(pokemon, enemy, 10)
    manager.send_msg(pack)
    assert pack.get_damage() == 12


@pytest.mark.parametrize(
    ("skill", "field", "expected"),
    [
        ("利爪10", "atk", 22),
        ("尖角10", "atk", 30),
        ("鳞片10", "def", 20),
        ("铠甲10", "def", 11),
        ("机敏5", "spd", 15),
        ("舍身10", "atk", 30),
        ("健壮50", "max_hp", 150),
        ("结实20", "max_hp", 120),
        ("不屈20", "max_hp", 120),
        ("坚韧20", "def", 12),
    ],
)
def test_passive_skill_numeric_effects(skill: str, field: str, expected: int) -> None:
    board, pokemon, _, _, _ = _battle([skill])
    getter = {
        "atk": pokemon.get_atk,
        "def": pokemon.get_def,
        "spd": pokemon.get_spd,
        "max_hp": pokemon.get_max_hp,
    }[field]
    assert getter() == expected
    assert board.our is pokemon


def test_damage_reduction_skill_and_iron_wall() -> None:
    _, iron, _, manager, _ = _battle(["铁壁"])
    assert iron.get_atk() == iron.get_def()

    _, poisoner, target, manager, _ = _battle(["毒刃10", "猛毒20"])
    pack = MsgPack.damage_pack(poisoner, target, 10, DamageType.POISON)
    manager.send_msg(pack)
    assert pack.get_damage() == 13
    assert pack.check_damage_type(DamageType.POISON)


def test_poison_activation_and_two_turn_damage() -> None:
    _, our, enemy, manager, logger = _battle(["毒液50"])
    enemy.hp = 50
    our.attack(enemy)
    assert enemy.hp == 50
    assert "中毒" in logger.get_log()

    manager.send_msg(MsgPack.turn_end_pack())
    assert enemy.hp == 40
    manager.turn_end()
    manager.send_msg(MsgPack.turn_end_pack())
    assert enemy.hp == 30
    manager.turn_end()
    manager.send_msg(MsgPack.turn_end_pack())
    assert enemy.hp == 30


def test_counter_skill_reflects_real_damage(monkeypatch) -> None:
    _, attacker, defender, _, _ = _battle([], ["反击50"])
    attacker.ATK = 20
    attacker.DEF = 0
    defender.DEF = 0
    attacker.hp = 100
    defender.hp = 100
    monkeypatch.setattr(pokemon_module.random, "random", lambda: 0.99)
    attacker.attack(defender)
    assert defender.hp == 80
    assert attacker.hp == 90


def test_healing_and_life_growth_skills() -> None:
    _, pokemon, _, manager, logger = _battle(["愈合20", "长生50"])
    pokemon.hp = 50
    manager.send_msg(MsgPack.turn_end_pack())
    manager.turn_end()
    assert pokemon.hp > 50
    assert pokemon.get_life_inc_spd() == 2
    assert "【愈合】" in logger.get_log()


def test_growth_and_level_skills() -> None:
    _, pokemon, _, _, _ = _battle(["攻击成长5", "防御成长3", "生命成长7", "地区霸主", "天才2"])
    assert pokemon.get_lv() == 4
    assert pokemon.get_atk() > 20
    assert pokemon.get_def() > 10
    assert pokemon.get_max_hp() > 100


def test_lifesteal_rage_pressure_and_curse_skills() -> None:
    _, pokemon, enemy, manager, _ = _battle(["吸收10", "暴怒50", "粘液20", "咒眼3", "蛊神", "威压"])
    pokemon.hp = 30
    assert pokemon.get_atk() > 20
    assert enemy.get_atk() < 20
    assert enemy.get_lv() < 1

    pack = MsgPack.taken_damage_pack(enemy, pokemon, 20, Trigger.ATTACK)
    manager.send_msg(pack)
    assert pokemon.hp > 30


def test_water_skills_add_environment_damage() -> None:
    _, pokemon, enemy, manager, logger = _battle(["游泳2"])
    pokemon.init_skill("溺水")
    manager.send_msg(MsgPack.turn_start_pack(1))
    manager.send_msg(MsgPack.turn_start_pack(2))
    manager.send_msg(MsgPack.turn_start_pack(3))
    assert pokemon.hp < pokemon.get_max_hp()
    assert "溺水" in logger.get_log()

    _, aquatic, _, _, _ = _battle(["水栖"])
    aquatic.ATK = 20
    assert aquatic.get_atk() >= 20


def test_avoidance_skill_can_cancel_attack(monkeypatch) -> None:
    _, attacker, defender, _, logger = _battle([], ["灵巧100"])
    defender.hp = 100
    monkeypatch.setattr(pokemon_module.random, "random", lambda: 0)
    attacker.attack(defender)
    assert defender.hp == 100
    assert "躲过" in logger.get_log()


def test_unknown_skill_is_rejected() -> None:
    _, pokemon, _, _, _ = _battle(init=False)
    with pytest.raises(Exception, match="不认识的技能"):
        pokemon.init_skill("不存在")


def test_buff_priority_filters_disable_and_expiration() -> None:
    _, pokemon, _, manager, logger = _battle()
    normal = new_buff(pokemon, Trigger.TURN_END).name("普通").priority(BuffPriority.NORMAL)
    final = new_buff(pokemon, Trigger.TURN_END).name("最后").priority(BuffPriority.ABS_FINAL)
    manager.register(normal)
    manager.register(final)
    priorities = [b.get_priority() for b in manager.buffs[Trigger.TURN_END]]
    assert priorities == sorted(priorities)

    normal.disable = True
    assert not normal.check(MsgPack.turn_end_pack().our(pokemon).buff_owner(pokemon))
    expiring = new_buff(pokemon, Trigger.TURN_START).name("过期").time(1)
    expiring._del_msg = "过期已移除"
    manager.register(expiring)
    manager.turn_end()
    assert expiring not in manager.buffs[Trigger.TURN_START]
    assert "过期已移除" in logger.get_log()

    assert manager.get_buff_stream().filter(lambda b: b.check_owner(pokemon)).count() > 0


def test_death_watcher_stops_subsequent_messages() -> None:
    _, pokemon, _, manager, _ = _battle()
    calls = []
    manager.register(
        new_buff(pokemon, Trigger.TAKEN_DAMAGE)
        .name("后续")
        .handler(lambda _pack: calls.append("called"))
    )
    pokemon.hp = 0
    manager.send_msg(MsgPack.taken_damage_pack(pokemon, None, 1, Trigger.ATTACK))
    assert manager.force_end
    assert calls == ["called"]

    calls.clear()
    manager.send_msg(MsgPack.taken_damage_pack(pokemon, None, 1, Trigger.ATTACK))
    assert calls == []

    manager.clean()
    calls.clear()
    pokemon.hp = 10
    manager.send_msg(MsgPack.taken_damage_pack(pokemon, None, 1, Trigger.ATTACK))
    assert not manager.force_end


def test_clean_and_force_end_pack_short_circuit() -> None:
    _, pokemon, _, manager, _ = _battle()
    manager.force_end = True
    manager.send_msg(MsgPack.damage_pack(pokemon, None, 1))
    manager.clean()
    assert manager.force_end is False
    assert Trigger.TAKEN_DAMAGE in manager.buffs


def test_board_mirror_copies_opponent_build() -> None:
    _, our, enemy, _, _ = _battle(["利爪50"], ["镜中自我"])
    assert enemy.ATK == our.ATK
    assert enemy.DEF == our.DEF
    assert enemy.MAX_HP == our.MAX_HP
    assert enemy.SPD == our.SPD + 1
    assert enemy.skillGroup == our.skillGroup


def test_battle_finishes_on_death_or_turn_limit() -> None:
    board, our, enemy, _, _ = _battle()
    our.hp = 0
    assert board.death_check(our, enemy) == "敌人胜利"
    our.hp = 10
    enemy.hp = 0
    assert board.death_check(our, enemy) == "我方胜利"
    our.hp = enemy.hp = 10
    assert board.death_check(our, enemy) is None

    board, our, enemy, _, _ = _battle()
    our.ATK = enemy.ATK = 0
    our.DEF = enemy.DEF = 10
    assert board.battle() == "敌人胜利"


@pytest.mark.parametrize(
    ("factory", "expect"),
    [
        (lambda p, e: is_self()(MsgPack.get_atk_pack().our(p).buff_owner(p)), True),
        (lambda p, e: is_enemy()(MsgPack.get_atk_pack().our(p).buff_owner(e)), True),
        (lambda p, e: is_pokemon(p)(MsgPack.get_atk_pack().our(p)), True),
        (lambda p, e: is_enemy_taken(p)(MsgPack.damage_pack(p, e, 1)), True),
    ],
)
def test_buff_checker_helpers(factory, expect: bool) -> None:
    _, pokemon, enemy, _, _ = _battle()
    assert factory(pokemon, enemy) is expect


def test_iron_wall_does_not_shadow_second_branch_behaviour() -> None:
    board, pokemon, _, _, _ = _battle([], init=False)
    pokemon.DEF = 40
    pokemon.init_skill("铁壁")
    assert pokemon.get_atk() == 40
    assert board is pokemon.gameBoard
