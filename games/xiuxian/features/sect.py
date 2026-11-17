"""宗门创建、俸禄、仓库、贡献和药田。"""

from __future__ import annotations

import time
from typing import Any, Dict, Optional

from ..core import PlayerSave
from ..core.guild import HERB_GROW_SECONDS, GuildSave


class XiuxianSectMixin:
    async def _guild_of(self, save: PlayerSave) -> Optional[GuildSave]:
        """由玩家存档解析宗门(无则 None)。"""
        if not save.sect:
            return None
        guild = await self.guilds.store.load(save.sect)
        if guild is None:
            guild = await self.guilds.store.load_or_create(save.sect, save.sect, save.user_id)
        return guild

    async def _h_sect_create(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        if save.sect:
            return {"message": f"你已有宗门 {save.sect} 喵", "outcome": "already"}
        if save.lingshi_total() < 10000:
            return {"message": f"开宗立派需要一万灵石喵(当前 {save.lingshi_total()})", "outcome": "no_lingshi"}
        save.add_lingshi(-10000)
        guild_id = f"{user_id}_sect"  # 存档 key
        guild_name = f"{save.name}的宗门"  # 显示名
        save.sect = guild_id  # 玩家存档存 key, 查询一致
        await self.guilds.store.load_or_create(guild_id, guild_name, user_id)
        await self.store.save(save)
        return {
            "message": f"开宗立派成功喵!宗门【{guild_name}】建立,{self.neko.name}随你入宗。\n"
            "宗门是咱们的洞府:仓库/贡献/俸禄/药田 都可用喵",
            "outcome": "sect_create",
            "facts": [{"kind": "sect_create", "name": guild_name}],
            "summary": f"创建宗门{guild_name}",
        }

    async def _h_sect_show(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        guild = await self._guild_of(save)
        if guild is None:
            return {"message": "你还没有宗门,发「开宗立派」创建喵(需一万灵石)", "outcome": "no_sect"}
        gained = self.guilds.settle(guild)  # 懒结算
        await self.guilds.store.save(guild)
        hf = guild.herb_field
        if hf and hf.get("harvest_time", 0) > time.time():
            herb_txt = f"药田: {hf['plant']} 生长中(剩{int(hf['harvest_time'] - time.time())}s)"
        elif hf:
            herb_txt = "药田: 可收获喵!"
        else:
            herb_txt = "药田: 可种植(如「宗门药田 种灵芝」)"
        gain_txt = f"(懒结算+{gained}灵石)" if gained else ""
        return {
            "message": (
                f"【{guild.name}】Lv.{guild.level}(单机洞府)\n"
                f"成员: {len(guild.members)}人(你+{self.neko.name})\n"
                f"灵石池: {guild.spirit_stones}{gain_txt}\n"
                f"仓库: {len(guild.store)}种物品\n{herb_txt}"
            ),
            "outcome": "sect_show",
            "game_result": guild.to_dict(),
            "facts": [{"kind": "sect_show", "name": guild.name}],
            "summary": f"宗门{guild.name} Lv.{guild.level}",
        }

    async def _h_sect_salary(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        guild = await self._guild_of(save)
        if guild is None:
            return {"message": "没有宗门领什么俸禄喵～", "outcome": "no_sect"}
        today = time.strftime("%Y-%m-%d")
        if save.extra.get("sect_salary_date") == today:
            return {"message": "今日俸禄已领过喵,明天再来(宗门懒结算会继续产出)", "outcome": "sect_salary_cd"}
        gained = self.guilds.settle(guild)  # 懒结算先补齐产出
        salary = 500 + guild.level * 100
        if guild.spirit_stones < salary:
            await self.guilds.store.save(guild)
            return {
                "message": f"灵石池不足(当前{guild.spirit_stones},需{salary})喵,等产出或「宗门贡献」吧",
                "outcome": "sect_salary_low",
            }
        guild.spirit_stones -= salary
        await self.guilds.store.save(guild)
        save.extra["sect_salary_date"] = today
        save.add_lingshi(salary)
        await self.store.save(save)
        return {
            "message": f"宗门俸禄 {salary} 灵石已入账喵(懒结算产出{gained},每日限领)",
            "outcome": "sect_salary",
            "facts": [{"kind": "sect_salary", "amount": salary}],
            "summary": f"领取俸禄{salary}灵石",
        }

    async def _h_sect_store(self, user_id: str, cmd: str) -> Dict[str, Any]:
        """宗门仓库 = 第二背包: 查看 / 存入 / 取出。"""
        save = await self._load(user_id)
        guild = await self._guild_of(save)
        if guild is None:
            return {"message": "没有宗门,仓库无从谈起喵～", "outcome": "no_sect"}
        text = cmd.replace("宗门仓库", "", 1).strip()
        if not text:
            if not guild.store:
                return {"message": "宗门仓库空空如也喵(这是你的第二背包)", "outcome": "sect_store", "game_result": {}}
            lines = ["【宗门仓库】"] + [f"  {k} ×{v}" for k, v in list(guild.store.items())[:20]]
            return {
                "message": "\n".join(lines),
                "outcome": "sect_store",
                "game_result": guild.store,
                "summary": f"仓库{len(guild.store)}种物品",
            }
        if "存入" in text or "存" in text:
            item, n = self._parse_item(text.replace("存入", "").replace("存", "").strip())
            if save.bag.get(item, 0) < n:
                return {"message": f"背包里没有 {n} 个{item}喵", "outcome": "no_item"}
            if not guild.can_store(n):
                return {"message": "宗门仓库满啦喵", "outcome": "store_full"}
            # 预检查之外仍保留回滚：持久化层拒绝写入时绝不能先丢背包物品。
            save.bag[item] -= n
            if save.bag[item] <= 0:
                del save.bag[item]
            ok = await self.guilds.store_put(guild, item, n)
            if not ok:
                save.bag[item] = save.bag.get(item, 0) + n
                return {"message": "宗门仓库满啦喵", "outcome": "store_full"}
            await self.store.save(save)
            return {
                "message": f"存入 {item} ×{n} 到宗门仓库喵",
                "outcome": "sect_store_in",
                "facts": [{"kind": "sect_store", "op": "in", "item": item, "count": n}],
                "summary": f"存入{item}x{n}",
            }
        if "取出" in text or "取" in text:
            item, n = self._parse_item(text.replace("取出", "").replace("取", "").strip())
            take = await self.guilds.store_take(guild, item, n)
            if take <= 0:
                return {"message": "宗门仓库没有这个喵", "outcome": "no_item"}
            save.bag[item] = save.bag.get(item, 0) + take
            await self.store.save(save)
            return {
                "message": f"从宗门仓库取出 {item} ×{take} 喵",
                "outcome": "sect_store_out",
                "facts": [{"kind": "sect_store", "op": "out", "item": item, "count": take}],
                "summary": f"取出{item}x{take}",
            }
        return {
            "message": "宗门仓库用法: 查看「宗门仓库」/ 存「宗门仓库 存入 玄铁剑x2」/ 取「宗门仓库 取出 玄铁剑」",
            "outcome": "sect_store_help",
        }

    async def _h_sect_contribute(self, user_id: str, cmd: str) -> Dict[str, Any]:
        """宗门贡献 = 灌注经验(溢出修为换灵石, 有 CD, 防止刷灵石)。"""
        save = await self._load(user_id)
        guild = await self._guild_of(save)
        if guild is None:
            return {"message": "没有宗门喵,先「开宗立派」吧", "outcome": "no_sect"}
        cd = self._action_cd(save, "cd_contribute", 600)
        if cd > 0:
            return {"message": f"灌注在冷却中,剩 {cd}s 喵", "outcome": "cd"}
        text = cmd.replace("宗门贡献", "", 1).strip()
        amount = 0
        for ch in text:
            if ch.isdigit():
                amount = amount * 10 + int(ch)
        if amount <= 0:
            amount = save.exp  # 默认全部灌注
        amount = min(amount, save.exp)
        if amount <= 0:
            return {"message": "没有修为可灌注喵,先「修炼」吧", "outcome": "no_exp"}
        self._set_action_cd(save, "cd_contribute")
        save.exp -= amount
        gain = await self.guilds.contribute_exp(guild, amount)
        await self.store.save(save)
        return {
            "message": f"灌注 {amount} 修为,宗门灵石 +{gain}喵(当前{guild.spirit_stones})",
            "outcome": "sect_contribute",
            "facts": [{"kind": "sect_contribute", "exp": amount, "gain": gain}],
            "summary": f"灌注{amount}修为,灵石+{gain}",
        }

    async def _h_sect_field(self, user_id: str, cmd: str) -> Dict[str, Any]:
        """宗门药田: 种植 / 收获(懒结算生长)。"""
        save = await self._load(user_id)
        guild = await self._guild_of(save)
        if guild is None:
            return {"message": "没有宗门喵,先「开宗立派」吧", "outcome": "no_sect"}
        text = cmd.replace("宗门药田", "", 1).strip()
        if "收" in text or "摘" in text or not text:
            result = await self.guilds.harvest_herb(guild)
            if result is None:
                return {"message": "药田还没种东西喵,试试「宗门药田 种灵芝」", "outcome": "no_herb"}
            if not result.get("ready"):
                return {"message": f"{result['plant']} 还在生长,剩 {int(result['remain'])}s 喵", "outcome": "growing"}
            # 药田产出真进背包(修复: 之前只显示"收获"但没给东西)
            plant = result["plant"]
            save.bag[plant] = save.bag.get(plant, 0) + result["yield"]
            await self.store.save(save)
            return {
                "message": f"收获 {plant} ×{result['yield']} 入背包喵(药田产出)",
                "outcome": "sect_harvest",
                "facts": [{"kind": "sect_harvest", "plant": plant, "yield": result["yield"]}],
                "summary": f"收获{result['plant']}x{result['yield']}",
            }
        plant = text.strip()
        # 去掉「种/栽/种植」前缀(修复: 之前会把"种"字带进作物名)
        for p in ("种植", "种", "栽"):
            if plant.startswith(p):
                plant = plant[len(p) :].strip()
                break
        plant = plant or "灵芝"
        ok = await self.guilds.plant_herb(guild, plant)
        if not ok:
            return {"message": "药田还在生长中喵,等收获吧", "outcome": "growing"}
        return {
            "message": f"种下 {plant} 喵,{HERB_GROW_SECONDS // 60}分钟后可收获",
            "outcome": "sect_plant",
            "facts": [{"kind": "sect_plant", "plant": plant}],
            "summary": f"种植{plant}",
        }
