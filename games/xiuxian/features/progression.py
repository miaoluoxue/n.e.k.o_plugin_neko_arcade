"""任务、成就、排行、诸天、小世界与神魔玩法。"""

from __future__ import annotations

from typing import Any, Dict

from ..core import CombatEngine


class XiuxianProgressionMixin:
    async def _h_task(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        if save.name == "无名散修" and not save.created_at:
            return {"message": "先「踏入仙途」喵", "outcome": "no_player"}
        v = self.tasks.view(save)
        lines = [f"【每日任务 · {v['date']}】"]
        for r in v["rows"]:
            mark = "✅" if r["done"] else "⬜"
            lines.append(f"{mark} {r['name']} {r['cur']}/{r['target']}")
        if v["all_done"] and not v["claimed"]:
            lines.append("全部完成!发「提交每日任务」领奖喵")
        elif v["claimed"]:
            lines.append("今日奖励已领取喵")
        return {
            "message": "\n".join(lines),
            "outcome": "task_view",
            "game_result": v,
            "summary": f"每日任务{sum(1 for r in v['rows'] if r['done'])}/{len(v['rows'])}",
        }

    async def _h_task_claim(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        r = self.tasks.claim(save)
        if r["ok"]:
            await self.store.save(save)
            return {
                "message": r["msg"],
                "outcome": "task_claim",
                "facts": [{"kind": "task_claim", "reward": r["reward"]}],
                "summary": r["msg"],
            }
        return {"message": r["msg"], "outcome": "task_incomplete"}

    async def _h_achievement(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        if save.name == "无名散修" and not save.created_at:
            return {"message": "先「踏入仙途」喵", "outcome": "no_player"}
        # 先检查一次新成就
        news = self.achievements.check_all(save)
        if news:
            await self.store.save(save)
        v = self.achievements.view(save)
        lines = [f"【成就】{v['unlocked']}/{v['total']}"]
        for r in v["rows"]:
            mark = "🏆" if r["unlocked"] else "🔒"
            lines.append(f"{mark} {r['name']}: {r['desc']}")
        return {
            "message": "\n".join(lines),
            "outcome": "achievement_view",
            "game_result": v,
            "summary": f"成就{v['unlocked']}/{v['total']}",
        }

    async def _h_ranking(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        if save.name == "无名散修" and not save.created_at:
            return {"message": "先「踏入仙途」喵", "outcome": "no_player"}
        lb = self.ranking.leaderboard(save)
        lines = ["【天榜】"]
        for e in lb[:10]:
            mark = "▶" if not e["is_npc"] else "  "
            lines.append(f"{e['rank']:>2}. {mark} {e['name']} 战力{e['power']}")
        my = next(e for e in lb if not e["is_npc"])
        lines.append(f"你在第 {my['rank']} 名,发「比试 名次」挑战上位喵")
        return {
            "message": "\n".join(lines),
            "outcome": "ranking_view",
            "game_result": lb,
            "summary": f"天榜第{my['rank']}名",
        }

    async def _h_rank_challenge(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        if save.name == "无名散修" and not save.created_at:
            return {"message": "先「踏入仙途」喵", "outcome": "no_player"}
        cd = self._action_cd(save, "cd_rank", 300)
        if cd > 0:
            return {"message": f"天榜比试在冷却中,剩 {cd}s 喵", "outcome": "cd"}
        text = cmd.replace("比试", "", 1).strip()
        rank = 0
        for ch in text:
            if ch.isdigit():
                rank = rank * 10 + int(ch)
        if rank <= 0:
            return {"message": "用法: 比试 名次(如「比试 3」挑战天榜第3)", "outcome": "rank_help"}
        npc = self.ranking.npc_at_rank(save, rank)
        if npc is None:
            return {"message": f"天榜第{rank}名不是可挑战的NPC喵(或名次不存在)", "outcome": "no_target"}
        self._set_action_cd(save, "cd_rank")
        side = CombatEngine.player_side(save)
        side = self._pet_bonus_side(save, side)
        result = CombatEngine.fight(side, self._npc_stats(npc))
        if result["win"]:
            reward = npc.reward_lingshi
            save.add_lingshi(reward)
            await self.store.save(save)
            return {
                "message": f"【比试】挑战天榜第{rank} {npc.name}!\n{result['detail']},获胜!排名上升,灵石+{reward}",
                "outcome": "rank_win",
                "facts": [{"kind": "rank_win", "npc": npc.name, "rank": rank, "reward": reward}],
                "summary": f"天榜挑战胜{npc.name}",
            }
        lost = int(save.lingshi_total() * 0.02)
        save.add_lingshi(-lost)
        await self.store.save(save)
        return {
            "message": f"【比试】挑战天榜第{rank} {npc.name}!\n{result['detail']},落败,损失{lost}灵石",
            "outcome": "rank_lose",
            "facts": [{"kind": "rank_lose", "npc": npc.name, "rank": rank}],
            "summary": f"天榜挑战败于{npc.name}",
        }

    async def _h_zhutian(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        if save.name == "无名散修" and not save.created_at:
            return {"message": "先「踏入仙途」喵", "outcome": "no_player"}
        cd = self._action_cd(save, "cd_zhutian", 300)
        if cd > 0:
            return {"message": f"诸天通道还在凝聚,剩 {cd}s 可再投影喵", "outcome": "cd"}
        self._set_action_cd(save, "cd_zhutian")
        r = await self.zhutian.project(save)
        await self.store.save(save)
        if r["danger"]:
            return {
                "message": r["msg"],
                "outcome": "zhutian_danger",
                "facts": [{"kind": "zhutian_danger", "world": r["world"]["name"], "lost": r["lost"]}],
                "summary": f"投影{r['world']['name']}遇险",
            }
        return {
            "message": r["msg"],
            "outcome": "zhutian_ok",
            "facts": [{"kind": "zhutian_ok", "world": r["world"]["name"], "type": r["type"], "value": r["value"]}],
            "summary": f"投影{r['world']['name']}收获{r['detail']}",
        }

    async def _h_xsj_open(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        if save.name == "无名散修" and not save.created_at:
            return {"message": "先「踏入仙途」喵", "outcome": "no_player"}
        r = await self.xiaoshijie.open_world(save)
        if r["ok"]:
            await self.store.save(save)
            return {"message": r["msg"], "outcome": "xsj_open", "facts": [{"kind": "xsj_open"}], "summary": r["msg"]}
        return {"message": r["msg"], "outcome": "no_lingshi"}

    async def _h_xsj(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        if save.name == "无名散修" and not save.created_at:
            return {"message": "先「踏入仙途」喵", "outcome": "no_player"}
        st = await self.xiaoshijie.status(save)
        return {
            "message": st["msg"] if st.get("opened") else st["msg"],
            "outcome": "xsj_view",
            "game_result": st,
            "summary": "小世界" + ("Lv." + str(st["level"]) if st.get("opened") else "未开辟"),
        }

    async def _h_xsj_plant(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        crop = cmd.replace("小世界栽种", "", 1).strip() or "灵稻"
        r = await self.xiaoshijie.plant(save, crop)
        if r["ok"]:
            await self.store.save(save)
            return {
                "message": r["msg"],
                "outcome": "xsj_plant",
                "facts": [{"kind": "xsj_plant", "crop": crop}],
                "summary": r["msg"],
            }
        return {"message": r["msg"], "outcome": "xsj_err"}

    async def _h_xsj_harvest(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        r = await self.xiaoshijie.harvest(save)
        if r["ok"]:
            save.add_lingshi(r["yield"] * 5)
            await self.store.save(save)
            return {
                "message": r["msg"] + f"(灵稻折算灵石+{r['yield'] * 5})",
                "outcome": "xsj_harvest",
                "facts": [{"kind": "xsj_harvest", "crop": r["crop"], "yield": r["yield"]}],
                "summary": r["msg"],
            }
        return {"message": r["msg"], "outcome": "xsj_err"}

    async def _h_xsj_evolve(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        r = await self.xiaoshijie.evolve(save)
        if r["ok"]:
            await self.store.save(save)
            return {
                "message": r["msg"],
                "outcome": "xsj_evolve",
                "facts": [{"kind": "xsj_evolve", "level": r["level"]}],
                "summary": r["msg"],
            }
        return {"message": r["msg"], "outcome": "no_lingshi"}

    async def _do_moshi(self, user_id: str, fn: str, n: int = 1) -> Dict[str, Any]:
        save = await self._load(user_id)
        if save.name == "无名散修" and not save.created_at:
            return {"message": "先「踏入仙途」喵", "outcome": "no_player"}
        if fn == "offer":
            r = await self.moshen.offer_moshi(save, n)
            if not r["ok"]:
                return {"message": r["msg"], "outcome": "no_lingshi"}
            await self.store.save(save)
            return {
                "message": r["msg"],
                "outcome": "moshi_offer",
                "facts": [{"kind": "moshi_offer", "count": n}],
                "summary": r["msg"],
            }
        r = await self.moshen.xiu_mogong(save, n)
        if not r["ok"]:
            return {"message": r["msg"], "outcome": "no_moshi"}
        await self.store.save(save)
        return {
            "message": r["msg"],
            "outcome": "mogong",
            "facts": [{"kind": "mogong", "gain": r["gain"]}],
            "summary": r["msg"],
        }

    async def _h_offer_moshi(self, user_id: str, cmd: str) -> Dict[str, Any]:
        n = self._parse_num(cmd.replace("供奉魔石", "", 1), 1)
        return await self._do_moshi(user_id, "offer", n)

    async def _h_xiu_mogong(self, user_id: str, cmd: str) -> Dict[str, Any]:
        n = self._parse_num(cmd.replace("修炼魔功", "", 1), 1)
        return await self._do_moshi(user_id, "xiu", n)

    async def _h_mojie(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        st = self.moshen.mojie_status(save)
        return {"message": st["msg"], "outcome": "mojie_view", "game_result": st, "summary": st["msg"]}

    async def _h_offer_shenshi(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        n = self._parse_num(cmd.replace("供奉神石", "", 1), 1)
        r = await self.moshen.offer_shenshi(save, n)
        if not r["ok"]:
            return {"message": r["msg"], "outcome": "no_lingshi"}
        await self.store.save(save)
        return {
            "message": r["msg"],
            "outcome": "shenshi_offer",
            "facts": [{"kind": "shenshi_offer", "count": n}],
            "summary": r["msg"],
        }

    async def _h_canwu(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        n = self._parse_num(cmd.replace("参悟神石", "", 1), 1)
        r = await self.moshen.canwu(save, n)
        if not r["ok"]:
            return {"message": r["msg"], "outcome": "no_shenshi"}
        await self.store.save(save)
        return {
            "message": r["msg"],
            "outcome": "canwu",
            "facts": [{"kind": "canwu", "gain": r["gain"]}],
            "summary": r["msg"],
        }

    async def _h_shenjie(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        st = self.moshen.shenjie_status(save)
        return {"message": st["msg"], "outcome": "shenjie_view", "game_result": st, "summary": st["msg"]}

    async def _h_anniversary(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        if save.name == "无名散修" and not save.created_at:
            return {"message": "先「踏入仙途」喵", "outcome": "no_player"}
        r = await self.moshen.anniversary_sign(save)
        if not r["ok"]:
            return {"message": r["msg"], "outcome": "signed"}
        await self.store.save(save)
        return {
            "message": r["msg"],
            "outcome": "anniversary",
            "facts": [{"kind": "anniversary", "days": r["days"]}],
            "summary": r["msg"],
        }
