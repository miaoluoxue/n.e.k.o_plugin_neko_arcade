"""市场、拍卖、采集、炼丹、炼器与加工。"""

from __future__ import annotations

from typing import Any, Dict


class XiuxianEconomyMixin:
    async def _h_shop(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        if save.name == "无名散修" and not save.created_at:
            return {"message": "先「踏入仙途」喵", "outcome": "no_player"}
        text = cmd.replace("市场", "", 1).replace("商店", "", 1).replace("交易", "", 1).strip()
        if not text:
            goods = self.market.shop_goods()
            lines = ["【市场·NPC商店】"]
            for g in goods:
                lines.append(f"  {g['name']}({g.get('class', '')}) {self.catalog.buy_price(g)}灵石")
            lines.append("用法: 市场 买 丹药名xN / 出售 物品名xN")
            return {
                "message": "\n".join(lines),
                "outcome": "shop_view",
                "game_result": [g["name"] for g in goods],
                "summary": "查看商店",
            }
        if "买" in text or "购" in text:
            item_name, n = self._parse_item(text.replace("买", "").replace("购", "").strip())
            item = self.catalog.search(item_name)
            if not item:
                return {"message": f"商店没有「{item_name}」喵", "outcome": "no_item"}
            # 道侣定情物定价(原数据售价0 → 1灵石就买, 结道侣变儿戏; 设为真价格)
            price = None
            if item["name"] == self.neko.gift_item:
                price = int(self._cfg("neko.gift_price", 2000))
            r = await self.market.buy(save, item, n, price=price)
            if r["ok"]:
                await self.store.save(save)
                return {
                    "message": r["msg"],
                    "outcome": "shop_buy",
                    "facts": [{"kind": "shop_buy", "item": item_name, "count": n}],
                    "summary": r["msg"],
                }
            return {"message": r["msg"], "outcome": "no_lingshi"}
        return {"message": "市场用法: 市场 买 丹药名xN / 出售 物品名xN", "outcome": "shop_help"}

    async def _h_sell(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        item_name, n = self._parse_item(cmd.replace("出售", "", 1).strip())
        if save.bag.get(item_name, 0) < n:
            return {"message": f"背包里没有 {n} 个{item_name}", "outcome": "no_item"}
        item = self.catalog.search(item_name)
        if not item:
            # 非目录物品(BOSS掉落等)按通用价出售, 避免"死掉落"
            price = 50 * n
            save.bag[item_name] -= n
            if save.bag[item_name] <= 0:
                del save.bag[item_name]
            save.add_lingshi(price)
            await self.store.save(save)
            return {
                "message": f"出售 {item_name} ×{n}(获得 {price} 灵石)",
                "outcome": "sell",
                "facts": [{"kind": "sell", "item": item_name, "count": n, "price": price}],
                "summary": f"出售{item_name}x{n}",
            }
        r = await self.market.sell(save, item, n)
        if r["ok"]:
            await self.store.save(save)
            return {
                "message": r["msg"],
                "outcome": "sell",
                "facts": [{"kind": "sell", "item": item_name, "count": n, "price": r["price"]}],
                "summary": r["msg"],
            }
        return {"message": r["msg"], "outcome": "no_item"}

    async def _h_auction(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        r = self.market.open_auction(save)
        if not r["ok"]:
            return {"message": r["msg"], "outcome": "no_auction"}
        await self.store.save(save)
        a = r["auction"]
        ceil = int(a["base"] * self.market.AUCTION_NPC_CEIL_RATIO)
        return {
            "message": (
                f"【星阁拍卖行】\n拍品: {a['item']['name']}({a['item'].get('class', '')})\n"
                f"底价: {a['base']} 灵石 | 当前: 星阁 {a['npc_bid']}\n"
                f"出价「竞价 N」,超过 {ceil} 即成交喵"
            ),
            "outcome": "auction_view",
            "game_result": a,
            "summary": f"拍卖:{a['item']['name']}",
        }

    async def _h_bid(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        text = cmd.replace("竞价", "", 1).strip()
        amount = 0
        for ch in text:
            if ch.isdigit():
                amount = amount * 10 + int(ch)
        if amount <= 0:
            return {"message": "用法: 竞价 5000", "outcome": "bid_help"}
        r = await self.market.bid(save, amount)
        if not r["ok"]:
            return {"message": r["msg"], "outcome": "bid_low"}
        await self.store.save(save)
        if r.get("won"):
            return {
                "message": r["msg"],
                "outcome": "auction_win",
                "facts": [{"kind": "auction_win", "item": r["item"], "price": r["price"]}],
                "summary": r["msg"],
            }
        return {"message": r["msg"], "outcome": "auction_bid"}

    async def _do_gather(self, user_id: str, kind: str, label: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        if save.name == "无名散修" and not save.created_at:
            return {"message": "先「踏入仙途」喵", "outcome": "no_player"}
        r = await self.occupation.gather(save, kind)
        if r["ok"]:
            await self.store.save(save)
            return {
                "message": r["msg"],
                "outcome": "gather",
                "facts": [{"kind": "gather", "item": r["item"], "label": label}],
                "summary": r["msg"],
            }
        return {"message": r["msg"], "outcome": "cd"}

    async def _h_gather_herb(self, user_id: str, cmd: str) -> Dict[str, Any]:
        return await self._do_gather(user_id, "药", "草药")

    async def _h_gather_ore(self, user_id: str, cmd: str) -> Dict[str, Any]:
        return await self._do_gather(user_id, "矿", "材料")

    async def _h_refine_pill(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        if save.name == "无名散修" and not save.created_at:
            return {"message": "先「踏入仙途」喵", "outcome": "no_player"}
        text = cmd.replace("炼丹", "", 1).strip()
        if text:
            recipe = self.craft.recipes.find_combine(text)
            if recipe and recipe.get("class") == "丹药":
                r = await self.craft.combine(save, text)
                if r["ok"]:
                    await self.store.save(save)
                    return {
                        "message": r["msg"],
                        "outcome": "refine",
                        "facts": [{"kind": "refine", "item": r["item"]}],
                        "summary": r["msg"],
                    }
                return {"message": r["msg"], "outcome": "no_material"}
        # 无指定名称/无配方 → 简化炼丹(消耗草药)
        r = await self.occupation.refine_pill(save)
        if r["ok"]:
            await self.store.save(save)
            return {
                "message": r["msg"],
                "outcome": "refine",
                "facts": [{"kind": "refine", "item": r["item"], "consumed": r["consumed"]}],
                "summary": r["msg"],
            }
        return {"message": r["msg"], "outcome": "no_herb"}

    async def _h_forge_equip(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        if save.name == "无名散修" and not save.created_at:
            return {"message": "先「踏入仙途」喵", "outcome": "no_player"}
        text = cmd.replace("炼器", "", 1).replace("锻造", "", 1).strip()
        if text:
            recipe = self.craft.recipes.find_combine(text)
            if recipe and recipe.get("class") == "装备":
                r = await self.craft.combine(save, text)
                if r["ok"]:
                    await self.store.save(save)
                    return {
                        "message": r["msg"],
                        "outcome": "forge",
                        "facts": [{"kind": "forge", "item": r["item"]}],
                        "summary": r["msg"],
                    }
                return {"message": r["msg"], "outcome": "no_material"}
        # 无指定名称/无配方 → 简化炼器(消耗材料)
        r = await self.occupation.forge_equip(save)
        if r["ok"]:
            await self.store.save(save)
            return {
                "message": r["msg"],
                "outcome": "forge",
                "facts": [{"kind": "forge", "item": r["item"], "consumed": r["consumed"]}],
                "summary": r["msg"],
            }
        return {"message": r["msg"], "outcome": "no_material"}

    async def _h_combine(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        if save.name == "无名散修" and not save.created_at:
            return {"message": "先「踏入仙途」喵", "outcome": "no_player"}
        text = cmd.replace("合成", "", 1).strip()
        if not text:
            rows = self.craft.recipes.list_combine(limit=15)
            lines = ["【合成配方】"]
            lines += [f"  {self.craft.recipes.describe(r)}" for r in rows]
            lines.append("用法: 合成 物品名(如「合成 玄铁剑」)")
            return {"message": "\n".join(lines), "outcome": "recipe_view", "summary": f"合成配方{len(rows)}个"}
        r = await self.craft.combine(save, text)
        if r["ok"]:
            await self.store.save(save)
            return {
                "message": r["msg"],
                "outcome": "combine",
                "facts": [{"kind": "combine", "item": r["item"], "count": r["count"]}],
                "summary": r["msg"],
            }
        return {"message": r["msg"], "outcome": "no_material"}

    async def _h_process(self, user_id: str, cmd: str) -> Dict[str, Any]:
        save = await self._load(user_id)
        if save.name == "无名散修" and not save.created_at:
            return {"message": "先「踏入仙途」喵", "outcome": "no_player"}
        text = cmd.replace("加工", "", 1).strip()
        if not text:
            rows = self.craft.recipes.process[:15]
            lines = ["【加工配方】"]
            for r in rows:
                ins = "、".join(i["name"] for i in r.get("inputs", []))
                outs = "、".join(o["name"] for o in r.get("outputs", []))
                lines.append(f"  {r.get('name')}: {ins} → {outs}")
            lines.append("用法: 加工 物品名")
            return {"message": "\n".join(lines), "outcome": "recipe_view", "summary": f"加工配方{len(rows)}个"}
        r = await self.craft.process(save, text)
        if r["ok"]:
            await self.store.save(save)
            return {
                "message": r["msg"],
                "outcome": "process",
                "facts": [{"kind": "process", "item": r["item"]}],
                "summary": r["msg"],
            }
        return {"message": r["msg"], "outcome": "no_material"}

    async def _h_recipe(self, user_id: str, cmd: str) -> Dict[str, Any]:
        text = cmd.replace("配方", "", 1).strip()
        if not text:
            return {
                "message": "用法: 配方 物品名(如「配方 玄铁剑」),或「合成」「加工」看列表",
                "outcome": "recipe_help",
            }
        r = self.craft.recipes.find_combine(text) or self.craft.recipes.find_process(text)
        if not r:
            return {"message": f"没有「{text}」的配方喵", "outcome": "no_recipe"}
        if r.get("materials"):
            mats = "、".join(f"{m['name']}x{m.get('amount', 1)}" for m in r["materials"])
            return {
                "message": f"{r['name']}({r.get('class', '')}) ← {mats}",
                "outcome": "recipe_view",
                "summary": f"{r['name']}配方",
            }
        ins = "、".join(f"{i['name']}x{i.get('amount', 1)}" for i in r.get("inputs", []))
        outs = "、".join(f"{o['name']}x{o.get('amount', 1)}" for o in r.get("outputs", []))
        return {
            "message": f"{r.get('name')}: {ins} → {outs}",
            "outcome": "recipe_view",
            "summary": f"{r.get('name')}配方",
        }
