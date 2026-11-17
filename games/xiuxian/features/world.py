"""秘境、闭关定时结算与猫娘闲聊。"""

from __future__ import annotations

import logging
import random
import time
from typing import Any, Dict, List, Optional

from ..core import RealmSystem
from ..core.player import NEKO_ID
from ..core.prompts import SCENE_TEMPLATES, build_neko_prompt

log = logging.getLogger("neko_arcade.xiuxian.world")


def _pick(templates: List[str]) -> str:
    return random.choice(templates) if templates else "喵~"


class XiuxianWorldMixin:
    async def _h_secret(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        if save.name == "无名散修" and not save.created_at:
            return {"message": "先「踏入仙途」喵", "outcome": "no_player"}
        cd = self._action_cd(save, "cd_secret", 60)
        if cd > 0:
            return {"message": f"秘境入口在封闭,剩 {cd}s 可再探索喵", "outcome": "cd"}
        self._set_action_cd(save, "cd_secret")
        events = [
            ("发现一处灵泉,灵石 +300", 300, "lingshi"),
            ("遭遇妖兽,险胜!", 0, "material"),
            ("找到前辈遗蜕,修为 +500", 500, "exp"),
            ("一无所获,但猫娘陪你走了一路", 0, "nothing"),
        ]
        ev, val, kind = random.choice(events)
        if kind == "lingshi":
            save.add_lingshi(val)
        elif kind == "exp":
            save.exp += val
        elif kind == "material":
            mat = self.catalog.random_of_class("材料")
            if mat:
                save.bag[mat["name"]] = save.bag.get(mat["name"], 0) + 1
                ev = f"遭遇妖兽,险胜!获得材料「{mat['name']}」×1"
        await self.store.save(save)
        return {
            "message": f"【探索秘境】{ev}",
            "outcome": f"secret_{kind}",
            "facts": [{"kind": f"secret_{kind}", "event": kind, "value": val}],
            "summary": f"秘境探索:{ev}",
        }

    async def _h_seclusion(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        if save.name == "无名散修" and not save.created_at:
            return {"message": "先「踏入仙途」喵", "outcome": "no_player"}
        secl = save.extra.get("seclusion")
        if secl and secl.get("end", 0) > time.time():
            remain = int(secl["end"] - time.time())
            return {"message": f"正在闭关中喵,还有 {remain} 秒出关", "outcome": "secluding", "summary": "闭关中"}
        gcfg = self._cfg("game", {})
        duration = gcfg.get("seclusion_seconds", 600)  # 默认10分钟
        # 平衡: 闭关产出挂钩当前境界需求(10分钟 ≈ 40% 突破需求, 两次闭关可突破)
        need = RealmSystem.realm_require(save.realm_idx)
        gain_per_sec = max(1, int(need * 0.0007))
        save.extra["seclusion"] = {
            "end": time.time() + duration,
            "gain_per_sec": gain_per_sec,
            "start_realm": save.realm_idx,
            "duration": duration,
        }
        await self.store.save(save)
        return {
            "message": (
                f"开始闭关 {duration // 60} 分钟喵,{self.neko.name}给你守关!\n"
                f"预计获得 {int(duration * gain_per_sec)} 修为"
            ),
            "outcome": "seclusion_start",
            "facts": [{"kind": "seclusion_start", "duration": duration}],
            "summary": "开始闭关",
        }

    async def on_tick(self, user_id: str) -> Optional[str]:
        """每秒 tick：结算到期状态，并最多发送一条每日主动提醒。

        return 只结束「主动提议」阶段，不会跳过后台结算。
        """
        lines: List[str] = []  # 收集本 tick 要说的话, 统一返回
        # 闭关到期结算(猫娘喊出关)
        try:
            save = await self._load(user_id)
            secl = save.extra.get("seclusion")
            if secl and secl.get("end", 0) <= time.time():
                duration = secl.get("duration", 0) or 600
                gain_per_sec = secl.get("gain_per_sec", 10)
                gain = int(duration * gain_per_sec)
                save.exp += gain
                save.extra.pop("seclusion", None)
                await self.store.save(save)
                neko_line = _pick(SCENE_TEMPLATES.get("seclusion_done", []))
                lines.append(f"【出关】主人闭关结束,修为 +{gain}!\n{neko_line}")
        except Exception as exc:  # noqa: BLE001 - 单个后台阶段失败不能中断其他阶段
            log.warning("修仙 tick 闭关结算失败 error=%s", type(exc).__name__)
        # 仙宠寻宝到期结算
        try:
            save = await self._load(user_id)
            pets = save.extra.get("pets", {})
            for name in list(pets.keys()):
                r = await self.pets.explore_settle(save, name, force=False)
                if r and r.get("ready"):
                    save.bag[r["item"]] = save.bag.get(r["item"], 0) + r["count"]
                    await self.store.save(save)
                    lines.append(f"【寻宝】{name}寻宝归来,带回 {r['item']} ×{r['count']} 喵!")
        except Exception as exc:  # noqa: BLE001
            log.warning("修仙 tick 仙宠寻宝结算失败 error=%s", type(exc).__name__)
        # 每日任务提醒(每天一次, 猫娘主动关心)
        try:
            save = await self._load(user_id)
            if save.created_at:
                v = self.tasks.view(save)
                today = time.strftime("%Y-%m-%d")
                if not v["claimed"] and not v["all_done"] and save.extra.get("task_remind") != today:
                    save.extra["task_remind"] = today
                    await self.store.save(save)
                    lines.append("喵~主人,今天的每日任务还没做完哦,发「每日任务」看看喵!")
        except Exception as exc:  # noqa: BLE001
            log.warning("修仙 tick 每日任务提醒失败 error=%s", type(exc).__name__)
        # 修仙专属主动提议(每天各一次, 猫娘陪伴感)
        try:
            save = await self._load(user_id)
            if save.created_at:
                today = time.strftime("%Y-%m-%d")
                stats = save.extra.get("stats", {})
                # 1. 修炼邀请: 今天还没修炼过
                if stats.get("cultivate", 0) == 0 and save.extra.get("invite_cultivate") != today:
                    save.extra["invite_cultivate"] = today
                    await self.store.save(save)
                    lines.append("主人,今天还没修炼喵~和喵喵一起闭关/修炼,离飞升更进一步喵!")
                    return "\n".join(lines)
                # 2. 亲密度撒娇: 亲密度低且没结道侣
                if save.qinmidu < 300 and save.daolv != NEKO_ID and save.extra.get("invite_gift") != today:
                    save.extra["invite_gift"] = today
                    await self.store.save(save)
                    lines.append("主人…喵喵想要个「百合花篮」喵,商店里就有,亲密度会涨哦~")
                    return "\n".join(lines)
                # 3. 突破预告: 修为接近突破线
                need = RealmSystem.realm_require(save.realm_idx)
                if need > 0 and save.exp >= need * 0.8 and save.extra.get("invite_break") != today:
                    save.extra["invite_break"] = today
                    await self.store.save(save)
                    lines.append("主人修为快到突破线啦喵!再修炼一下就能突破,喵喵给你护法!")
        except Exception as exc:  # noqa: BLE001
            log.warning("修仙 tick 主动提议失败 error=%s", type(exc).__name__)
        return "\n".join(lines) if lines else None  # 推送统一交本体

    async def _h_chat(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        ctx = self._ctx(save)
        ctx["event"] = f"主人说：{cmd}"
        # 走主插件统一 LLM 接口(配置的新 LLM → 宿主)
        result = await self.call_llm(build_neko_prompt("chat", ctx), scene="xiuxian.chat")
        if result and result.strip():
            return {"message": result.strip(), "outcome": "chat", "summary": f"猫娘回应:{result.strip()[:20]}"}
        return {"message": _pick(SCENE_TEMPLATES.get("chat", [])), "outcome": "chat", "summary": "猫娘闲聊"}
