"""仙宠、装备和丹药使用。"""

from __future__ import annotations

import time
from typing import Any, Dict

from ..core import PlayerSave


class XiuxianCompanionMixin:
    @staticmethod
    def _slot_of(item: Dict[str, Any]) -> str:
        """装备类型 → 槽位(武器/护甲/饰品)。"""
        t = str(item.get("type", ""))
        if any(k in t for k in ("武器", "剑", "刀", "枪", "杖", "弓", "戟")):
            return "weapon"
        if any(k in t for k in ("甲", "袍", "衣", "护", "铠", "服")):
            return "armor"
        return "accessory"

    def _equip_stats(self, save: PlayerSave) -> Dict[str, Any]:
        """已穿戴装备的加成总和(atk/def/HP/bao)。"""
        total = {"attack": 0, "defense": 0, "hp": 0, "crit": 0.0}
        for item_name in (save.extra.get("equips", {}) or {}).values():
            if not item_name:
                continue
            item = self.catalog.search(item_name)
            if not item:
                continue
            total["attack"] += int(item.get("atk", 0))
            total["defense"] += int(item.get("def", 0))
            total["hp"] += int(item.get("HP", 0))
            total["crit"] += float(item.get("bao", 0))
        return total

    def _pet_bonus_side(self, save: PlayerSave, side: Dict[str, Any]) -> Dict[str, Any]:
        """出战仙宠(百分比)+ 穿戴装备(绝对值)加成应用到战斗侧。"""
        b = self.pets.combat_bonus(save)
        eq = self._equip_stats(save)
        side = dict(side)
        side["attack"] = int(side["attack"] * (1 + b["attack"]) + eq["attack"])
        side["defense"] = int(side["defense"] * (1 + b["defense"]) + eq["defense"])
        side["hp"] = int(side["hp"] * (1 + b["hp"]) + eq["hp"])
        side["crit_rate"] = min(0.9, side.get("crit_rate", 0.05) + eq["crit"])
        return side

    async def _h_pet(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        pets = self.pets._pets(save)
        if not pets:
            return {"message": "还没有仙宠喵,发「领养仙宠」看可领养列表(灵石)", "outcome": "no_pet"}
        active = self.pets.active_name(save)
        lines = ["【仙宠】"]
        for n, p in pets.items():
            q = self.pets.current_quality(save, n)
            mark = "▶" if n == active else "  "
            lines.append(f"{mark} {n}({q}) Lv.{p.get('level', 1)}")
        b = self.pets.combat_bonus(save)
        if active:
            lines.append(f"出战加成: 攻击+{b['attack'] * 100:.1f}% 防御+{b['defense'] * 100:.1f}%")
        lines.append("用法: 出战仙宠 X / 喂给仙宠 X / 进阶仙宠 X / 派仙宠寻宝")
        return {
            "message": "\n".join(lines),
            "outcome": "pet_view",
            "game_result": pets,
            "summary": f"仙宠{len(pets)}只",
        }

    async def _h_pet_adopt(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        name = cmd.replace("领养仙宠", "", 1).strip()
        if not name:
            # 无参数 → 列出可领养仙宠(前 10 只按价格)
            rows = sorted(self.pets.pets.values(), key=lambda x: int(x.get("售价") or 10**9))[:10]
            lines = ["【可领养仙宠】"]
            lines += [f"  {p['name']}({p.get('品质', '')}) {int(p.get('售价') or 1000)}灵石" for p in rows]
            lines.append("用法: 领养仙宠 名字")
            return {"message": "\n".join(lines), "outcome": "pet_list", "summary": f"可领养{len(rows)}只"}
        r = await self.pets.adopt(save, name)
        if r["ok"]:
            await self.store.save(save)
            return {
                "message": r["msg"],
                "outcome": "pet_adopt",
                "facts": [{"kind": "pet_adopt", "item": name}],
                "summary": r["msg"],
            }
        return {"message": r["msg"], "outcome": "no_pet"}

    async def _h_pet_active(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        name = cmd.replace("出战仙宠", "", 1).strip()
        if not self.pets.set_active(save, name):
            return {"message": f"没有仙宠「{name}」喵", "outcome": "no_pet"}
        await self.store.save(save)
        return {
            "message": f"「{name}」出战喵!",
            "outcome": "pet_active",
            "facts": [{"kind": "pet_active", "item": name}],
            "summary": f"{name}出战",
        }

    async def _h_pet_feed(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        name = cmd.replace("喂给仙宠", "", 1).strip() or self.pets.active_name(save) or ""
        r = await self.pets.feed(save, name)
        if r["ok"]:
            await self.store.save(save)
            return {
                "message": r["msg"],
                "outcome": "pet_feed",
                "facts": [{"kind": "pet_feed", "item": name, "level": r["level"]}],
                "summary": r["msg"],
            }
        return {"message": r["msg"], "outcome": "no_food"}

    async def _h_pet_evolve(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        name = cmd.replace("进阶仙宠", "", 1).strip() or self.pets.active_name(save) or ""
        r = await self.pets.evolve(save, name)
        if r["ok"]:
            await self.store.save(save)
            return {
                "message": r["msg"],
                "outcome": "pet_evolve",
                "facts": [{"kind": "pet_evolve", "item": name}],
                "summary": r["msg"],
            }
        return {"message": r["msg"], "outcome": "no_lingshi"}

    async def _h_pet_explore(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        name = self.pets.active_name(save) or ""
        if not name:
            return {"message": "先「出战仙宠」再派寻宝喵", "outcome": "no_pet"}
        r = await self.pets.explore_start(save, name)
        if r["ok"]:
            await self.store.save(save)
            return {
                "message": r["msg"],
                "outcome": "pet_explore",
                "facts": [{"kind": "pet_explore", "item": name}],
                "summary": r["msg"],
            }
        return {"message": r["msg"], "outcome": "exploring"}

    async def _h_pet_explore_end(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        name = self.pets.active_name(save) or ""
        # 提前召回不结算战利品(修复: 之前"派-立即结束"可瞬间刷高价值奖励)
        pets = save.extra.get("pets", {})
        p = pets.get(name) or {}
        end = p.get("explore_end")
        if end and end > time.time():
            remain = int(end - time.time())
            return {"message": f"「{name}」还在寻宝中,剩 {remain}s(提前召回无收获喵)", "outcome": "exploring"}
        r = await self.pets.explore_settle(save, name, force=True)
        if not r or not r.get("ready"):
            return {"message": "仙宠没有在寻宝喵", "outcome": "no_explore"}
        save.bag[r["item"]] = save.bag.get(r["item"], 0) + r["count"]
        await self.store.save(save)
        return {
            "message": f"「{name}」寻宝归来,带回 {r['item']} ×{r['count']} 喵!",
            "outcome": "pet_explore_done",
            "facts": [{"kind": "pet_explore_done", "item": r["item"], "count": r["count"]}],
            "summary": f"寻宝获得{r['item']}x{r['count']}",
        }

    async def _h_equip(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        if save.name == "无名散修" and not save.created_at:
            return {"message": "先「踏入仙途」喵", "outcome": "no_player"}
        name = cmd.replace("装备", "", 1).strip()
        item = self.catalog.search(name)
        if not item or item.get("class") != "装备":
            return {"message": f"「{name}」不是可穿戴的装备,用「合成」「炼器」或商店获取", "outcome": "no_equip"}
        if save.bag.get(name, 0) < 1:
            return {"message": f"背包里没有「{name}」", "outcome": "no_item"}
        slot = self._slot_of(item)
        eq = save.extra.setdefault("equips", {})
        old = eq.get(slot)
        # 替换时旧装备先回背包
        if old:
            save.bag[old] = save.bag.get(old, 0) + 1
        # 穿戴消耗背包 1 件(修复: 之前不扣背包 + 卸下再加回 = 无限复制漏洞)
        save.bag[name] -= 1
        if save.bag[name] <= 0:
            del save.bag[name]
        eq[slot] = name
        await self.store.save(save)
        return {
            "message": f"装备「{name}」到{slot}栏" + (f",替换「{old}」已回背包" if old else "") + "喵",
            "outcome": "equip",
            "facts": [{"kind": "equip", "item": name, "slot": slot}],
            "summary": f"装备{name}",
        }

    async def _h_unequip(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        name = cmd.replace("卸下", "", 1).strip()
        eq = save.extra.get("equips", {})
        slot = None
        for s, n in eq.items():
            if n == name:
                slot = s
                break
        if slot is None:
            return {"message": f"没有穿戴「{name}」喵", "outcome": "no_equip"}
        eq[slot] = None
        save.bag[name] = save.bag.get(name, 0) + 1
        await self.store.save(save)
        return {
            "message": f"卸下「{name}」,回到背包喵",
            "outcome": "unequip",
            "facts": [{"kind": "unequip", "item": name}],
            "summary": f"卸下{name}",
        }

    async def _h_equip_view(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        if save.name == "无名散修" and not save.created_at:
            return {"message": "先「踏入仙途」喵", "outcome": "no_player"}
        eq = save.extra.get("equips", {}) or {}
        eqs = self._equip_stats(save)
        lines = ["【装备栏】"]
        for slot in ("weapon", "armor", "accessory"):
            n = eq.get(slot)
            lines.append(f"  {slot}: {n or '空'}")
        if any(eqs.values()):
            lines.append(f"加成: 攻+{eqs['attack']} 防+{eqs['defense']} 血+{eqs['hp']} 暴击+{eqs['crit'] * 100:.1f}%")
        lines.append("用法: 装备 X / 卸下 X / 服用 X")
        return {
            "message": "\n".join(lines),
            "outcome": "equip_view",
            "game_result": {"equips": eq, "bonus": eqs},
            "summary": "查看装备",
        }

    async def _h_use_pill(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        if save.name == "无名散修" and not save.created_at:
            return {"message": "先「踏入仙途」喵", "outcome": "no_player"}
        name = cmd.replace("服用", "", 1).strip()
        item = self.catalog.search(name)
        if not item or item.get("class") != "丹药":
            return {"message": f"「{name}」不是丹药,用「商店」或「炼丹」获取", "outcome": "no_pill"}
        if save.bag.get(name, 0) < 1:
            return {"message": f"背包里没有「{name}」", "outcome": "no_item"}
        save.bag[name] -= 1
        if save.bag[name] <= 0:
            del save.bag[name]
        effects = []
        if item.get("xueqi"):
            heal = int(item["xueqi"])
            save.hp = min(save.max_hp, save.hp + heal)
            effects.append(f"气血+{heal}")
        if item.get("HP"):
            v = int(item["HP"])
            save.max_hp += v
            save.hp += v
            effects.append(f"气血上限+{v}")
        if item.get("HPp"):
            v = int(save.max_hp * float(item["HPp"]))
            save.max_hp += v
            save.hp += v
            effects.append(f"气血上限+{v}({float(item['HPp']) * 100:.0f}%)")
        if item.get("exp"):
            v = int(item["exp"])
            save.exp += v
            effects.append(f"修为+{v}")
        if not effects:
            # 兜底: 无效果字段的丹药按售价折算修为(避免"买了没用")
            v = max(200, int(item.get("售价", 1000)) // 20)
            save.exp += v
            effects.append(f"修为+{v}(丹药精粹)")
        await self.store.save(save)
        return {
            "message": f"服用「{name}」: {'、'.join(effects)}",
            "outcome": "use_pill",
            "facts": [{"kind": "use_pill", "item": name, "effects": effects}],
            "summary": f"服用{name}",
        }

    async def _h_todo(self, user_id: str, cmd: str) -> Dict[str, Any]:
        return {"facts": [], "outcome": "unknown", "message": ""}
