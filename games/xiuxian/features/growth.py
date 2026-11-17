"""玩家成长、签到、突破与道侣/师徒玩法。"""

from __future__ import annotations

import logging
import random
import time
from typing import Any, Dict

from ..core import PlayerSave, RealmSystem
from ..core.player import NEKO_ID

log = logging.getLogger("neko_arcade.xiuxian.growth")


class XiuxianGrowthMixin:
    async def _h_start(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        if save.created_at:
            return {"message": "你已是修仙者了喵,无需重新入仙途(想改名用「改名 新名字」)", "outcome": "already"}
        gcfg = self._cfg("game", {})
        save = PlayerSave(user_id=user_id)
        save.name = "无名散修"
        save.lingshi_low = gcfg.get("initial_lingshi", 100)
        save.created_at = time.time()
        save.refresh_stats()
        await self.store.save(save)
        msg = (
            f"【踏入仙途】{save.name} 踏入修仙之路喵!\n"
            f"境界：{save.realm_name()} | 炼体：{save.body_name()}\n"
            f"气血 {save.hp}/{save.max_hp} 攻击 {save.attack} 防御 {save.defense}\n"
            f"灵石 ×{save.lingshi_low}\n"
            f"猫娘 {self.neko.name} 也在你身边喵～\n"
            f"试试「修炼」「突破」「修仙签到」吧!"
        )
        # 渲染角色卡(游戏负责生成数据, brain 负责推送)
        # 「游戏适配插件」: 返回 images 数据, 不直接 push
        images = []
        try:
            lines = [
                (f"境界：{save.realm_name()}", "common"),
                (f"炼体：{save.body_name()}", "common"),
                (f"气血 {save.hp}/{save.max_hp} | 攻击 {save.attack} | 防御 {save.defense}", "rare"),
                (f"灵石 ×{save.lingshi_low}", "gold"),
                (f"猫娘 {self.neko.name} 与你同行", "epic"),
            ]
            img = await self.render_page(
                title="踏入仙途", subtitle=f"道友 {save.name}", rows=[[a, b] for a, b in lines], theme="light"
            )
            if img:
                images.append(self.build_image(msg, img, "image/png"))
                msg = ""
        except Exception as exc:  # noqa: BLE001 - 出图失败时退回纯文本开局
            log.warning("修仙首局卡片渲染失败 error=%s", type(exc).__name__)
        return {
            "message": msg,
            "outcome": "start",
            "facts": [{"kind": "start", "name": save.name, "realm": save.realm_name()}],
            "images": images,
        }

    async def _h_rename(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        if not save.created_at:
            return {"message": "先「踏入仙途」喵", "outcome": "no_player"}
        name = cmd.replace("改名", "", 1).replace("更名", "", 1).replace("设置姓名", "", 1).strip()
        if not name or len(name) > 8:
            return {"message": "道号要 1-8 个字喵(如「改名 玄天」)", "outcome": "rename_bad"}
        if save.lingshi_total() < 1000:
            return {"message": f"改名需 1000 灵石(当前 {save.lingshi_total()})", "outcome": "no_lingshi"}
        save.add_lingshi(-1000)
        old = save.name
        save.name = name
        await self.store.save(save)
        return {
            "message": f"道号已改: {old} → {name}(花费1000灵石)喵",
            "outcome": "rename",
            "facts": [{"kind": "rename", "name": name}],
            "summary": f"改名{name}",
        }

    async def _h_status(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        if save.name == "无名散修" and not save.created_at:
            return {"message": "你尚未踏入仙途,发「踏入仙途」开始修仙喵", "outcome": "no_player"}
        save.refresh_stats()
        rel = self.neko.relationship_summary(save)
        rel_txt = "、".join(k for k, v in rel.items() if v and k != "qinmidu") or "伙伴"
        eq = save.extra.get("equips", {}) or {}
        eq_txt = "、".join(f"{s}:{n}" for s, n in eq.items() if n) or "无"
        eqs = self._equip_stats(save)
        pb = self.pets.combat_bonus(save)
        # 实际战力(含装备绝对值 + 仙宠百分比)
        eff_atk = int((save.attack + eqs["attack"]) * (1 + pb["attack"]))
        eff_def = int((save.defense + eqs["defense"]) * (1 + pb["defense"]))
        eff_hp = int((save.max_hp + eqs["hp"]) * (1 + pb["hp"]))
        eq_bonus = f"(装备攻+{eqs['attack']} 防+{eqs['defense']} 血+{eqs['hp']})" if any(eqs.values()) else ""
        msg = (
            f"【{save.name}】({save.gender})\n"
            f"境界：{save.realm_name()} | 炼体：{save.body_name()}\n"
            f"修为：{save.exp}\n"
            f"气血：{save.hp}/{save.max_hp}(实战{eff_hp}) | 灵力：{save.mana}/{save.max_mana}\n"
            f"攻击：{save.attack}(实战{eff_atk}) | 防御：{save.defense}(实战{eff_def})\n"
            f"装备：{eq_txt}{eq_bonus}\n"
            f"灵石：{save.lingshi_total()}\n"
            f"宗门：{save.sect or '无'} | 与猫娘关系：{rel_txt}(亲密度{save.qinmidu})"
        )
        return {
            "message": msg,
            "outcome": "status",
            "game_result": save.snapshot(),
            "summary": f"{save.name}当前{save.realm_name()}",
        }

    async def _h_sign(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        if save.name == "无名散修" and not save.created_at:
            return {"message": "先「踏入仙途」再签到喵", "outcome": "no_player"}
        today = time.strftime("%Y-%m-%d")
        if save.last_sign == today:
            return {"message": "今天已经签到过啦喵,明天再来～", "outcome": "signed"}
        if save.last_sign == time.strftime("%Y-%m-%d", time.localtime(time.time() - 86400)):
            save.sign_days += 1
        else:
            save.sign_days = 1
        save.last_sign = today
        reward = 100 + save.sign_days * 10
        save.add_lingshi(reward)
        await self.store.save(save)
        return {
            "message": f"签到成功喵!连续签到 {save.sign_days} 天,获得 {reward} 灵石",
            "outcome": "sign",
            "facts": [{"kind": "sign", "days": save.sign_days, "reward": reward}],
            "summary": f"签到成功,连续{save.sign_days}天,获得{reward}灵石",
        }

    async def _h_cultivate(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        if save.name == "无名散修" and not save.created_at:
            return {"message": "先「踏入仙途」再修炼喵", "outcome": "no_player"}
        secl = save.extra.get("seclusion")
        if secl and secl.get("end", 0) > time.time():
            return {"message": "正在闭关中喵,出关后再修炼更专注(闭关收益会按时结算)", "outcome": "secluding"}
        # 平衡: 产出与"离开当前境界的需求"挂钩(8%+), 各境界稳定 ~10-12 次突破一次
        need = RealmSystem.realm_require(save.realm_idx)
        gain = max(100, int(need * 0.08)) + random.randint(0, 50)
        save.exp += gain
        save.refresh_stats()
        await self.store.save(save)
        return {
            "message": f"修炼一轮,修为 +{gain}(当前 {save.exp},距突破还需 {max(0, need - save.exp)})。继续「修炼」或「突破」喵",
            "outcome": "cultivate",
            "facts": [{"kind": "cultivate", "gain": gain, "exp": save.exp}],
            "summary": f"修炼获得{gain}修为",
        }

    async def _h_breakthrough(self, user_id: str, cmd: str) -> Dict[str, Any]:
        return await self._do_breakthrough(user_id, lucky=False)

    async def _h_breakthrough_lucky(self, user_id: str, cmd: str) -> Dict[str, Any]:
        return await self._do_breakthrough(user_id, lucky=True)

    async def _do_breakthrough(self, user_id: str, lucky: bool) -> Dict[str, Any]:
        save = await self._load(user_id)
        if save.name == "无名散修" and not save.created_at:
            return {"message": "先「踏入仙途」喵", "outcome": "no_player"}
        secl = save.extra.get("seclusion")
        if secl and secl.get("end", 0) > time.time():
            return {"message": "正在闭关中喵,出关后再尝试突破更稳", "outcome": "secluding"}
        bcfg = self._cfg("breakthrough", {})
        rate = bcfg.get("base_rate", 0.8) + (0.1 if lucky else 0)
        # 魔性代价: 每点魔性 -0.5% 突破成功率(堕魔的代价, 最低 0.5)
        modao = int((save.extra.get("moshi", {}) or {}).get("modao", 0))
        if modao > 0:
            rate -= modao * 0.005
        rate = max(0.5, min(0.98, rate))
        result = RealmSystem.try_breakthrough(
            save.realm_idx,
            save.exp,
            rate=rate,
            neko_assist=self.neko.enabled,
            assist_bonus=self.neko.assist_bonus(),
            fail_penalty_ratio=bcfg.get("fail_penalty_ratio", 0.1),
        )
        save.exp -= result["exp_lost"]
        if result["success"]:
            save.realm_idx = result["new_idx"]
            save.refresh_stats()
        await self.store.save(save)
        return {
            "message": result["msg"],
            "outcome": "breakthrough_ok" if result["success"] else "breakthrough_fail",
            "facts": [
                {
                    "kind": "breakthrough_ok" if result["success"] else "breakthrough_fail",
                    "success": result["success"],
                    "realm": save.realm_name(),
                }
            ],
            "summary": f"{'突破成功:' + save.realm_name() if result['success'] else '突破失败'}",
        }

    async def _h_body_breakthrough(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        if save.name == "无名散修" and not save.created_at:
            return {"message": "先「踏入仙途」喵", "outcome": "no_player"}
        secl = save.extra.get("seclusion")
        if secl and secl.get("end", 0) > time.time():
            return {"message": "正在闭关中喵,出关后再尝试破体更稳", "outcome": "secluding"}
        bcfg = self._cfg("breakthrough", {})
        result = RealmSystem.try_body_breakthrough(
            save.body_idx,
            save.exp,
            rate=bcfg.get("base_rate", 0.8),
            fail_penalty_ratio=bcfg.get("fail_penalty_ratio", 0.1),
        )
        save.exp -= result["exp_lost"]
        if result["success"]:
            save.body_idx = result["new_idx"]
            save.refresh_stats()
        await self.store.save(save)
        return {
            "message": result["msg"],
            "outcome": "body_breakthrough_ok" if result["success"] else "body_breakthrough_fail",
            "facts": [
                {
                    "kind": "body_breakthrough_ok" if result["success"] else "body_breakthrough_fail",
                    "success": result["success"],
                    "body": save.body_name(),
                }
            ],
            "summary": f"{'炼体突破:' + save.body_name() if result['success'] else '炼体失败'}",
        }

    async def _h_bag(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        if not save.bag:
            return {
                "message": "纳戒空空如也喵,去「探索秘境」或市场看看吧(移植中)",
                "outcome": "bag",
                "game_result": {"bag": []},
            }
        lines = [f"【{save.name}的纳戒】"]
        for item_id, count in save.bag.items():
            lines.append(f"  {item_id} ×{count}")
        return {
            "message": "\n".join(lines),
            "outcome": "bag",
            "game_result": {"bag": list(save.bag.items())},
            "summary": f"纳戒里有{len(save.bag)}种物品",
        }

    async def _h_daolv_propose(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        if save.daolv == NEKO_ID:
            return {"message": f"你和{self.neko.name}已是道侣啦喵～", "outcome": "already"}
        if save.qinmidu < 300:
            return {
                "message": f"亲密度不足300,无法与{self.neko.name}心意相通(当前{save.qinmidu})。"
                "先送「百合花篮」提升好感吧喵",
                "outcome": "qinmidu_low",
            }
        save.daolv = NEKO_ID
        await self.store.save(save)
        return {
            "message": f"与{self.neko.name}结为道侣喵!",
            "outcome": "daolv",
            "facts": [{"kind": "daolv", "name": self.neko.name}],
            "summary": f"与猫娘{self.neko.name}结为道侣",
        }

    async def _h_daolv_gift(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        if save.bag.get("百合花篮", 0) <= 0:
            return {"message": "没有百合花篮喵,去「商店 买 百合花篮」吧(2000灵石/个)", "outcome": "no_item"}
        save.bag["百合花篮"] -= 1
        if save.bag["百合花篮"] <= 0:
            del save.bag["百合花篮"]
        gain = self.neko.qinmidu_per_gift
        self.neko.add_qinmidu(save, gain)
        await self.store.save(save)
        return {
            "message": f"赠予{self.neko.name}百合花篮,亲密度 +{gain}(当前{save.qinmidu})",
            "outcome": "gift",
            "facts": [{"kind": "gift", "qinmidu": save.qinmidu}],
            "summary": f"送礼提升亲密度至{save.qinmidu}",
        }

    async def _h_daolv_qinmidu(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        return {
            "message": f"与{self.neko.name}的亲密度：{save.qinmidu}"
            f"({'已是道侣喵~' if save.daolv == NEKO_ID else '继续努力喵'})",
            "outcome": "qinmidu",
            "game_result": {"qinmidu": save.qinmidu},
            "summary": f"亲密度{save.qinmidu}",
        }

    async def _h_shitu(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        if NEKO_ID in save.disciples and save.master == NEKO_ID:
            return {"message": "你和猫娘互为师徒了喵,这关系好乱～", "outcome": "already"}
        if NEKO_ID in save.disciples:
            return {"message": f"{self.neko.name}已是你的徒弟喵", "outcome": "already"}
        if save.master == NEKO_ID:
            return {"message": f"{self.neko.name}已是你的师父喵", "outcome": "already"}
        save.disciples.append(NEKO_ID)
        await self.store.save(save)
        return {
            "message": f"你收{self.neko.name}为徒了喵!要好好教她修仙哦～",
            "outcome": "shitu",
            "facts": [{"kind": "shitu", "role": "disciple"}],
            "summary": "收猫娘为徒",
        }
