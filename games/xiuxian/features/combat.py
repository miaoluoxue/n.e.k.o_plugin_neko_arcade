"""NPC 战斗、切磋、BOSS、团本和宗门战。"""

from __future__ import annotations

import time
from typing import Any, Dict, Optional

from ..core import NPC, CombatEngine, NPCPool, PlayerSave
from ..core.player import NEKO_ID


class XiuxianCombatMixin:
    @staticmethod
    def _npc_stats(npc: NPC) -> Dict[str, Any]:
        return {"hp": npc.hp, "attack": npc.attack, "defense": npc.defense, "crit_rate": npc.crit_rate}

    def _neko_helper(self, save: PlayerSave) -> Optional[NPC]:
        """猫娘助阵(作为战斗队友)。"""
        if not self.neko.enabled:
            return None
        ns = self.neko.compute_save(save)
        return NPC(
            nid=NEKO_ID,
            name=self.neko.name,
            role="队友",
            realm_idx=ns.realm_idx,
            hp=ns.max_hp,
            attack=ns.attack,
            defense=ns.defense,
            crit_rate=ns.crit_rate,
        )

    async def _h_rob(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        if save.name == "无名散修" and not save.created_at:
            return {"message": "先「踏入仙途」喵", "outcome": "no_player"}
        cd = self._action_cd(save, "cd_rob", 60)
        if cd > 0:
            return {"message": f"打劫在冷却中,剩 {cd}s 喵", "outcome": "cd"}
        self._set_action_cd(save, "cd_rob")
        npc = NPCPool.spawn_sanxiu(save, "散修")
        side = CombatEngine.player_side(save)  # 打劫是个人行为,不叫猫娘
        side = self._pet_bonus_side(save, side)
        result = CombatEngine.fight(side, self._npc_stats(npc))
        if result["win"]:
            reward = npc.reward_lingshi
            save.add_lingshi(reward)
            await self.store.save(save)
            return {
                "message": f"【打劫】{npc.quote}\n{result['detail']},打劫成功!获得 {reward} 灵石",
                "outcome": "rob_win",
                "facts": [{"kind": "rob_win", "npc": npc.name, "reward": reward}],
                "summary": f"打劫{npc.name}成功,获{reward}灵石",
            }
        lost = int(save.lingshi_total() * 0.05)
        save.add_lingshi(-lost)
        await self.store.save(save)
        return {
            "message": f"【打劫】{npc.quote}\n{result['detail']},反被收拾,损失 {lost} 灵石",
            "outcome": "rob_lose",
            "facts": [{"kind": "rob_lose", "npc": npc.name, "lost": lost}],
            "summary": f"打劫{npc.name}失败,损{lost}灵石",
        }

    async def _h_duel(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        if save.name == "无名散修" and not save.created_at:
            return {"message": "先「踏入仙途」喵", "outcome": "no_player"}
        cd = self._action_cd(save, "cd_duel", 30)
        if cd > 0:
            return {"message": f"切磋在冷却中,剩 {cd}s 喵", "outcome": "cd"}
        self._set_action_cd(save, "cd_duel")
        npc = NPCPool.spawn_sanxiu(save, "散修")
        side = CombatEngine.player_side(save)
        side = self._pet_bonus_side(save, side)
        result = CombatEngine.fight(side, self._npc_stats(npc))
        if result["win"]:
            reward = 50 + save.realm_idx * 20
            save.add_lingshi(reward)
            await self.store.save(save)
            return {
                "message": f"【切磋】{npc.quote}\n{result['detail']},切磋获胜!获得 {reward} 灵石",
                "outcome": "duel_win",
                "facts": [{"kind": "duel_win", "npc": npc.name, "reward": reward}],
                "summary": f"切磋胜{npc.name}",
            }
        return {
            "message": f"【切磋】{npc.quote}\n{result['detail']},切磋落败,胜败乃兵家常事喵",
            "outcome": "duel_lose",
            "facts": [{"kind": "duel_lose", "npc": npc.name}],
            "summary": f"切磋败于{npc.name}",
        }

    async def _h_boss(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        if save.name == "无名散修" and not save.created_at:
            return {"message": "先「踏入仙途」喵", "outcome": "no_player"}
        cd = self._action_cd(save, "cd_boss", 600)
        if cd > 0:
            return {"message": f"大妖还没缓过来,剩 {cd}s 可再讨伐喵", "outcome": "cd"}
        self._set_action_cd(save, "cd_boss")
        # BOSS 轮换: 按当天/次数选
        boss_idx = (save.sign_days + save.realm_idx) % len(NPCPool.BOSS_TEMPLATES)
        npc = NPCPool.spawn_boss(save, boss_idx)
        helper = self._neko_helper(save)  # 猫娘助阵
        side = CombatEngine.player_side(save, helper)
        side = self._pet_bonus_side(save, side)
        result = CombatEngine.fight(side, self._npc_stats(npc))
        neko_note = f"{self.neko.name}助阵" if helper else ""
        if result["win"]:
            for item in npc.loot:
                save.bag[item] = save.bag.get(item, 0) + 1
            save.add_lingshi(npc.reward_lingshi)
            await self.store.save(save)
            loot_txt = "、".join(f"{i}x1" for i in npc.loot) or "无"
            return {
                "message": (
                    f"【讨伐·{npc.name}】{npc.quote}\n"
                    f"{result['detail']}({neko_note}),大妖伏诛!\n"
                    f"战利: {loot_txt}, 灵石+{npc.reward_lingshi}"
                ),
                "outcome": "boss_win",
                "facts": [{"kind": "boss_win", "npc": npc.name, "loot": npc.loot, "reward": npc.reward_lingshi}],
                "summary": f"讨伐{npc.name}成功",
            }
        lost = int(save.lingshi_total() * 0.03)
        save.add_lingshi(-lost)
        await self.store.save(save)
        return {
            "message": (f"【讨伐·{npc.name}】{npc.quote}\n{result['detail']}({neko_note}),不敌败退,损失 {lost} 灵石"),
            "outcome": "boss_lose",
            "facts": [{"kind": "boss_lose", "npc": npc.name, "lost": lost}],
            "summary": f"讨伐{npc.name}失败",
        }

    async def _h_tuanben(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        if save.name == "无名散修" and not save.created_at:
            return {"message": "先「踏入仙途」喵", "outcome": "no_player"}
        today = time.strftime("%Y-%m-%d")
        if save.extra.get("tuanben_cd") == today:
            return {"message": "今日团本已讨伐过喵,明日再来!", "outcome": "cd"}
        boss = NPCPool.spawn_tuanben_boss(save)
        helpers = [
            h for h in [self._neko_helper(save), NPCPool.spawn_teammate(save), NPCPool.spawn_teammate(save)] if h
        ]
        side = CombatEngine.player_side(save, *helpers)
        side = self._pet_bonus_side(save, side)
        result = CombatEngine.fight(side, self._npc_stats(boss))
        save.extra["tuanben_cd"] = today
        if result["win"]:
            for item in boss.loot:
                save.bag[item] = save.bag.get(item, 0) + 1
            save.add_lingshi(boss.reward_lingshi)
            exp_gain = 2000 + save.realm_idx * 500
            save.exp += exp_gain
            await self.store.save(save)
            return {
                "message": (
                    f"【团本·{boss.name}】{boss.quote}\n"
                    f"{result['detail']}(猫娘+队友合攻),帝尊伏诛!\n"
                    f"战利: {'、'.join(boss.loot)} + 灵石{boss.reward_lingshi} + 修为{exp_gain}"
                ),
                "outcome": "tuanben_win",
                "facts": [{"kind": "tuanben_win", "npc": boss.name, "loot": boss.loot, "exp": exp_gain}],
                "summary": f"团本讨伐{boss.name}成功",
            }
        lost = int(save.lingshi_total() * 0.03)
        save.add_lingshi(-lost)
        await self.store.save(save)
        return {
            "message": f"【团本·{boss.name}】{boss.quote}\n{result['detail']},团灭败退,损失{lost}灵石",
            "outcome": "tuanben_lose",
            "facts": [{"kind": "tuanben_lose", "npc": boss.name, "lost": lost}],
            "summary": f"团本讨伐{boss.name}失败",
        }

    async def _h_sect_war(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        guild = await self._guild_of(save)
        if guild is None:
            return {"message": "没有宗门打什么宗门大战喵,先「开宗立派」", "outcome": "no_sect"}
        cd = self._action_cd(save, "cd_sectwar", 3600)
        if cd > 0:
            return {"message": f"宗门大战在休整中,剩 {cd}s 喵", "outcome": "cd"}
        self._set_action_cd(save, "cd_sectwar")
        npc_sect = NPCPool.spawn_npc_sect(save)
        helpers = [self._neko_helper(save)]
        if self.neko.sect_enabled:
            helpers.append(NPCPool.spawn_teammate(save))  # NPC 弟子
        side = CombatEngine.player_side(save, *[h for h in helpers if h])
        side = self._pet_bonus_side(save, side)
        result = CombatEngine.fight(side, self._npc_stats(npc_sect))
        if result["win"]:
            gain = npc_sect.reward_lingshi
            guild.spirit_stones += gain
            stored = 0
            overflow = 0
            for item in npc_sect.loot:
                if guild.can_store(1):
                    guild.store[item] = guild.store.get(item, 0) + 1
                    stored += 1
                else:
                    overflow += 1
            await self.guilds.store.save(guild)
            overflow_msg = f"，仓库已满，{overflow} 件秘藏未能带回" if overflow else ""
            return {
                "message": (
                    f"【宗门大战】攻打{npc_sect.name}!\n"
                    f"{result['detail']},攻破山门!\n"
                    f"缴获: 灵石池+{gain}, 秘藏 {stored} 件入宗门仓库"
                    f"{overflow_msg}"
                ),
                "outcome": "sectwar_win",
                "facts": [
                    {"kind": "sectwar_win", "npc": npc_sect.name, "gain": gain, "stored": stored, "overflow": overflow}
                ],
                "summary": f"宗门大战胜{npc_sect.name}",
            }
        lost = int(guild.spirit_stones * 0.05)
        guild.spirit_stones = max(0, guild.spirit_stones - lost)
        await self.guilds.store.save(guild)
        return {
            "message": f"【宗门大战】攻打{npc_sect.name}!\n{result['detail']},兵败,宗门损失{lost}灵石",
            "outcome": "sectwar_lose",
            "facts": [{"kind": "sectwar_lose", "npc": npc_sect.name, "lost": lost}],
            "summary": f"宗门大战败于{npc_sect.name}",
        }
