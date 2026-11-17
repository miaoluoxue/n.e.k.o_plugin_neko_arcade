"""诸天修仙游戏入口：GameAdapter 实现 + 指令分发。

单人化：所有玩法围绕「玩家 + 猫娘」，多人玩法由 NPC 顶替(见 docs/SINGLE_PLAYER_DESIGN.md)。
未移植模块返回「移植中」占位，保证功能清单在分发表里完整可见、逐模块填充。
"""

from __future__ import annotations

import logging
import random
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from ...core.contracts import GameAdapter
from .core import (
    NPC,
    Achievement,
    CombatEngine,
    CraftService,
    DailyTask,
    ItemCatalog,
    MarketManager,
    MoShen,
    NekoCompanion,
    NPCPool,
    Occupation,
    PetSystem,
    PlayerSave,
    Ranking,
    XiaoShiJie,
    Zhutian,
)
from .core.guild import GuildManager
from .core.player import PlayerStore
from .core.prompts import SCENE_TEMPLATES
from .features.combat import XiuxianCombatMixin
from .features.companion import XiuxianCompanionMixin
from .features.economy import XiuxianEconomyMixin
from .features.growth import XiuxianGrowthMixin
from .features.progression import XiuxianProgressionMixin
from .features.sect import XiuxianSectMixin
from .features.world import XiuxianWorldMixin

__all__ = ["XiuxianGame", "NPC", "CombatEngine", "NPCPool"]

log = logging.getLogger("neko_arcade.xiuxian")


def _pick(templates: List[str]) -> str:
    return random.choice(templates) if templates else "喵~"


class XiuxianGame(
    XiuxianGrowthMixin,
    XiuxianSectMixin,
    XiuxianWorldMixin,
    XiuxianCombatMixin,
    XiuxianEconomyMixin,
    XiuxianCompanionMixin,
    XiuxianProgressionMixin,
    GameAdapter,
):
    id = "xiuxian"
    name = "诸天修仙"
    description = "单人修仙 + 猫娘陪玩：境界突破、道侣、师徒、宗门、秘境，猫娘与你并肩修仙。"
    version = "0.1.0"
    icon = "⛩️"

    def __init__(self, plugin: Any) -> None:
        super().__init__(plugin)
        self.store = PlayerStore(self)
        self.neko: Optional[NekoCompanion] = None

    def _cfg(self, key: str, default: Any = None) -> Any:
        """读取 config.json 配置(支持 a.b 嵌套键), 缺省回退默认值。(与 fishing 一致)"""
        cfg = getattr(self, "_config", None) or {}
        cur = cfg
        for part in key.split("."):
            if isinstance(cur, dict) and part in cur:
                cur = cur[part]
            else:
                return default
        return cur

    # ── 生命周期 ───────────────────────────

    async def on_register(self) -> None:
        self.neko = NekoCompanion(self, self._cfg("neko", {}))
        # LLM 只走主插件统一接口(主插件配置, 所有游戏共用)
        self.guilds = GuildManager(self)
        self.catalog = ItemCatalog()
        self.market = MarketManager(self, self.catalog)
        self.occupation = Occupation(self, self.catalog)
        self.pets = PetSystem(self)
        self.tasks = DailyTask(self)
        self.achievements = Achievement(self)
        self.ranking = Ranking(self)
        self.zhutian = Zhutian(self)
        self.xiaoshijie = XiaoShiJie(self)
        self.moshen = MoShen(self)
        self.craft = CraftService(self)

    async def on_unload(self) -> None:
        self.store.clear_cache()

    # ── 指令分发 ───────────────────────────

    # (关键词, 说明, handler名)；按顺序匹配
    _RULES: List[Tuple[List[str], str, str]] = [
        (["踏入仙途", "再入仙途"], "创建角色开始修仙", "start"),
        (["改名", "更名", "设置姓名"], "修改道号(1000灵石)", "rename"),
        (["修仙状态", "状态", "我的练气"], "查看境界属性", "status"),
        (["修仙签到", "签到"], "每日签到领灵石", "sign"),
        (["修炼"], "修炼获得修为", "cultivate"),
        (["闭关"], "闭关修炼(定时结算,猫娘守关)", "seclusion"),
        (["突破"], "突破境界", "breakthrough"),
        (["幸运突破"], "幸运突破(成功率更高)", "breakthrough_lucky"),
        (["破体"], "炼体突破", "body_breakthrough"),
        (["我的纳戒", "纳戒", "背包"], "查看背包", "bag"),
        (["结为道侣"], "与猫娘缔结道侣", "daolv_propose"),
        (["赠予百合花篮"], "给猫娘送礼提升亲密度", "daolv_gift"),
        (["查询亲密度", "亲密度"], "查看与猫娘的好感度", "daolv_qinmidu"),
        (["拜师", "收徒"], "与猫娘结为师徒", "shitu"),
        (["开宗立派"], "创建宗门", "sect_create"),
        (["我的宗门"], "查看宗门", "sect_show"),
        (["宗门俸禄"], "领取宗门俸禄", "sect_salary"),
        (["宗门仓库"], "宗门仓库(第二背包)存取", "sect_store"),
        (["宗门贡献"], "灌注经验贡献宗门", "sect_contribute"),
        (["宗门药田"], "种植/收获药田", "sect_field"),
        (["探索秘境", "秘境"], "进入秘境探险(猫娘陪玩)", "secret"),
        (["和猫娘说话", "猫娘说话", "陪陪我"], "与猫娘闲聊", "chat"),
        # ── 战斗/PK(单人化: NPC 顶替真人) ──
        (["打劫"], "打劫散修NPC", "rob"),
        (["切磋", "比武", "以武会友"], "切磋挑战NPC", "duel"),
        (["妖王", "黑暗动乱", "天骄", "龙王"], "讨伐BOSS(猫娘助阵)", "boss"),
        (["讨伐", "帝尊"], "讨伐BOSS(猫娘助阵)", "boss"),
        (["团本", "讨伐帝尊", "讨伐队伍"], "团本(猫娘+队友合攻)", "tuanben"),
        (["宗门大战"], "攻打NPC宗门", "sect_war"),
        # ── 市场/职业(NPC 顶替真人) ──
        (["市场", "商店", "交易"], "市场NPC商店(买)", "shop"),
        (["出售"], "出售物品给市场NPC", "sell"),
        (["拍卖"], "星阁拍卖行", "auction"),
        (["竞价"], "拍卖出价", "bid"),
        (["采药"], "采药(职业·采集)", "gather_herb"),
        (["采矿"], "采矿(职业·采集)", "gather_ore"),
        (["炼丹"], "炼丹(按配方)", "refine_pill"),
        (["炼器", "锻造"], "炼器(按配方)", "forge_equip"),
        (["合成"], "按配方合成", "combine"),
        (["加工"], "食材加工", "process"),
        (["配方"], "查看配方", "recipe"),
        # ── 装备/丹药 ──
        (["卸下"], "卸下装备", "unequip"),
        (["我的装备", "装备栏"], "查看装备", "equip_view"),
        (["装备"], "穿戴装备", "equip"),
        (["服用"], "服用丹药", "use_pill"),
        # ── 宠物(仙宠) ──
        (["领养仙宠"], "领养仙宠(灵石)", "pet_adopt"),
        (["出战仙宠"], "仙宠出战", "pet_active"),
        (["喂给仙宠"], "喂食仙宠升级", "pet_feed"),
        (["进阶仙宠"], "仙宠进阶(灵石)", "pet_evolve"),
        (["派仙宠寻宝"], "仙宠寻宝(定时)", "pet_explore"),
        (["结束仙宠寻宝"], "召回仙宠", "pet_explore_end"),
        (["仙宠", "宠物"], "仙宠面板", "pet"),
        # ── 任务/成就/排行 ──
        (["提交每日任务", "领取每日奖励"], "提交每日任务领奖", "task_claim"),
        (["每日任务", "我的任务", "任务"], "每日任务面板", "task"),
        (["成就", "修仙助手"], "成就面板", "achievement"),
        (["天榜", "天地榜", "封神榜"], "天榜(虚拟榜)", "ranking"),
        (["比试"], "挑战天榜NPC", "rank_challenge"),
        # ── 诸天/小世界 ──
        (["投影诸天", "诸天"], "投影诸天探索", "zhutian"),
        (["开辟小世界"], "开辟小世界", "xsj_open"),
        (["小世界栽种"], "小世界栽种作物", "xsj_plant"),
        (["收获小世界作物", "收获小世界"], "收获小世界作物", "xsj_harvest"),
        (["演化小世界"], "演化小世界升级", "xsj_evolve"),
        (["我的小世界", "小世界"], "小世界面板", "xsj"),
        # ── 魔道/神界/周年 ──
        (["供奉魔石"], "供奉魔石(灵石→魔石)", "offer_moshi"),
        (["修炼魔功"], "修炼魔功(消耗魔石)", "xiu_mogong"),
        (["堕入魔界", "魔界"], "魔界状态", "mojie"),
        (["供奉神石"], "供奉神石(灵石→神石)", "offer_shenshi"),
        (["参悟神石"], "参悟神石(消耗神石)", "canwu"),
        (["踏入神界", "神界"], "神界状态", "shenjie"),
        (["周年签到"], "周年签到", "anniversary"),
    ]

    async def handle_action(self, user_id: str, cmd: str, args: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        # 统一规范化: 去首部 # 和空白(用户带不带 # 都能识别)
        cmd = (cmd or "").strip().lstrip("#").strip()
        if not cmd:
            return {"message": "想做什么喵?试试「修仙状态」「修炼」「突破」", "outcome": "idle"}

        # 匹配指令: 最长关键词优先(零误判, 解决「修炼魔功vs修炼」「周年签到vs签到」等前缀冲突)
        handler_name = None
        best_len = 0
        for keywords, _, fn in self._RULES:
            for kw in keywords:
                if kw and kw in cmd and len(kw) > best_len:
                    best_len = len(kw)
                    handler_name = fn
                    break

        if not handler_name:
            # 契约(rules.md §2.3): 不认识指令返回 outcome="unknown", 大脑触发邀请流程
            return {"facts": [], "outcome": "unknown", "message": ""}

        handler = getattr(self, f"_h_{handler_name}", None)
        if not handler:
            return {"message": "该功能尚未实现喵", "outcome": "error"}
        # 除创建角色外，所有玩法都必须基于真实玩家存档运行。集中拦截可避免
        # 漏掉某个 handler 时把未开局的空对象写回持久层。
        if handler_name != "start":
            save = await self._load(user_id)
            if not save.created_at:
                return {"message": "先「踏入仙途」喵", "outcome": "no_player"}
        result = await handler(user_id, cmd)
        return await self._post_event(user_id, result)

    async def _post_event(self, user_id: str, result: Dict[str, Any]) -> Dict[str, Any]:
        """集中式任务/成就记录(按 outcome 归类), 新成就追加到消息。"""
        oc = result.get("outcome", "")
        task_id = None
        stat_key = None
        if oc == "sign":
            task_id, stat_key = "sign", "sign"
        elif oc == "cultivate":
            task_id, stat_key = "cultivate", "cultivate"
        elif oc in ("breakthrough_ok", "breakthrough_fail", "body_breakthrough_ok", "body_breakthrough_fail"):
            task_id, stat_key = "breakthrough", "breakthrough"
        elif oc in (
            "rob_win",
            "rob_lose",
            "duel_win",
            "duel_lose",
            "boss_win",
            "boss_lose",
            "tuanben_win",
            "tuanben_lose",
            "sectwar_win",
            "sectwar_lose",
        ):
            task_id, stat_key = "battle", "battle"
        elif oc.startswith("secret_"):
            task_id, stat_key = "secret", "secret"
        elif oc == "seclusion_start":
            task_id = "seclusion"
        if oc in ("boss_win", "tuanben_win"):
            stat_key = "boss_win"
        # start 等无计数事件也要跑成就检查(如「初入仙途」)
        if not (task_id or stat_key) and oc != "start":
            return result
        try:
            save = await self._load(user_id)
            if task_id:
                self.tasks.record(save, task_id)
            if stat_key:
                self.achievements.record(save, stat_key)
            # 猫娘修仙记忆: 记录值得提起的共同经历(近 5 条)
            self._record_neko_mem(save, oc, result.get("facts", []))
            news = self.achievements.check_all(save)
            if news:
                ach = "🏆 成就解锁: " + "、".join(a["name"] for a in news)
                result["message"] = result.get("message", "") + "\n" + ach
                result["summary"] = result.get("summary", "") + f"|成就:{len(news)}"
            await self.store.save(save)
        except Exception as exc:  # noqa: BLE001 - 游戏结果仍应返回，失败只影响记账
            log.warning(
                "修仙事件后处理失败 outcome=%s error=%s",
                oc or "<empty>",
                type(exc).__name__,
            )
        return result

    # ── 玩家核心 ───────────────────────────

    async def _load(self, user_id: str) -> PlayerSave:
        return await self.store.load(user_id)

    @staticmethod
    def _parse_num(text: str, default: int = 1) -> int:
        n = 0
        for ch in text:
            if ch.isdigit():
                n = n * 10 + int(ch)
        return n if n > 0 else default

    @staticmethod
    def _action_cd(save: PlayerSave, key: str, seconds: int) -> int:
        """通用行动冷却: 返回剩余秒数(0=可用)。"""
        last = save.extra.get(key, 0)
        return max(0, int(seconds - (time.time() - last)))

    @staticmethod
    def _set_action_cd(save: PlayerSave, key: str) -> None:
        save.extra[key] = time.time()

    # ── 工具 ───────────────────────────────

    def _record_neko_mem(self, save: PlayerSave, oc: str, facts: List[Dict[str, Any]]) -> None:
        """记录猫娘能提起的共同经历(近 5 条, 供闲聊注入)。"""
        memo = {
            "breakthrough_ok": lambda f: f"主人突破到了{next((x['realm'] for x in f if 'realm' in x), '新境界')}",
            "daolv": lambda f: "主人和喵喵结为了道侣",
            "boss_win": lambda f: f"主人讨伐了{next((x['npc'] for x in f if 'npc' in x), '大妖')}",
            "tuanben_win": lambda f: f"主人团本击败了{next((x['npc'] for x in f if 'npc' in x), '帝尊')}",
            "gift": lambda f: f"主人送了喵喵礼物(亲密度{next((x['qinmidu'] for x in f if 'qinmidu' in x), 0)})",
            "pet_adopt": lambda f: f"主人领养了仙宠{next((x['item'] for x in f if 'item' in x), '')}",
            "sect_create": lambda f: "主人开宗立派建立了自己的宗门",
            "sectwar_win": lambda f: f"主人宗门大战攻破了{next((x['npc'] for x in f if 'npc' in x), 'NPC宗门')}",
            "secret_lingshi": lambda f: "主人秘境里发现了灵泉",
            "secret_exp": lambda f: "主人秘境里找到前辈遗蜕",
            "xsj_open": lambda f: "主人开辟了小世界",
        }
        gen = memo.get(oc)
        if gen:
            mem = save.extra.setdefault("neko_mem", [])
            mem.append(gen(facts))
            save.extra["neko_mem"] = mem[-5:]

    def _ctx(self, save: PlayerSave) -> Dict[str, Any]:
        rel = self.neko.relationship_summary(save)
        return {
            "neko_name": self.neko.name,
            "relation": rel,
            "qinmidu": save.qinmidu,
            "player_state": save.snapshot(),
            "memory": save.extra.get("neko_mem", []),
        }

    @staticmethod
    def _parse_item(text: str) -> Tuple[str, int]:
        """解析「物品名」或「物品名x3/×3/*3」→ (名称, 数量)。"""
        text = text.strip()
        n = 1
        m = re.search(r"[x×*](\d+)$", text)
        if m:
            n = int(m.group(1))
            text = text[: m.start()].strip()
        return text or "未知物品", n

    # ── 面板/元数据 ────────────────────────

    def classify_event(self, outcome: str, facts: List[Dict[str, Any]]) -> str:
        """修仙语义的事件分级(供大脑 persona 情绪弧线 + emotion 渲染)。

        highlight = 值得渲染卡片的高光事件(与 wants_card 白名单对齐);
        start(踏入仙途)由游戏内自绘角色卡推送, 不进 highlight 避免双卡。
        """
        oc = (outcome or "").lower()
        if any(
            k in oc
            for k in (
                "breakthrough_ok",
                "daolv",
                "sect_create",
                "gift",
                "secret_lingshi",
                "secret_exp",
                "body_breakthrough_ok",
                "boss_win",
                "tuanben_win",
                "sectwar_win",
                "task_claim",
                "rank_win",
                "pet_evolve",
                "zhutian_ok",
                "xsj_evolve",
                "sign",
                "anniversary",
                "xsj_open",
            )
        ):
            return "highlight"
        if any(k in oc for k in ("breakthrough_fail", "body_breakthrough_fail", "lose", "lowlight")):
            return "lowlight"
        return "routine"

    def format_fact_for_card(self, fact: Dict[str, Any]) -> tuple:
        """修仙专属卡片行格式化(主项目大脑渲染高光卡片时调用)。"""
        kind = fact.get("kind", "")
        if kind in ("breakthrough_ok", "breakthrough_fail"):
            return (f"突破 → {fact.get('realm', '?')}", "gold" if kind == "breakthrough_ok" else "gray")
        if kind in ("boss_win", "tuanben_win"):
            loot = "、".join(fact.get("loot", [])) or "无"
            return (f"讨伐 {fact.get('npc', '?')} 成功 · 战利: {loot}", "legendary")
        if kind == "daolv":
            return (f"与 {fact.get('name', '猫娘')} 结为道侣 ♥", "legendary")
        if kind == "gift":
            return (f"亲密度 → {fact.get('qinmidu', 0)}", "rare")
        if kind == "sectwar_win":
            return (f"攻破 {fact.get('npc', '?')} 山门 · 灵石+{fact.get('gain', 0)}", "rare")
        if kind == "sign":
            return (f"连续签到 {fact.get('days', 1)} 天", "common")
        if kind in ("pet_adopt", "pet_evolve"):
            return (f"仙宠「{fact.get('item', '?')}」", "rare")
        if kind in ("zhutian_ok",):
            return (f"投影 {fact.get('world', '?')} 收获", "rare")
        if kind in ("task_claim",):
            return (f"完成每日任务 · 灵石+{fact.get('reward', 0)}", "rare")
        return super().format_fact_for_card(fact)

    def wants_card(self, outcome: str, facts: List[Dict[str, Any]]) -> bool:
        """高光修仙事件生成卡片。"""
        if outcome in ("breakthrough_ok", "boss_win", "tuanben_win", "daolv", "sectwar_win", "gift", "task_claim"):
            return True
        return bool(facts)

    async def get_status(self, user_id: str = "default") -> Dict[str, Any]:
        save = await self._load(user_id)
        started = bool(save.created_at)
        # 注意：面板每 3s 轮询，这里绝不调 LLM(否则刷爆调用)，只用模板
        neko_line = _pick(SCENE_TEMPLATES.get("greet", [])) if started else ""
        return {
            "started": started,
            "player": save.snapshot() if started else None,
            "neko": self.neko.name if self.neko else "喵喵",
            "neko_line": neko_line,
        }

    def get_meta(self) -> Dict[str, Any]:
        meta = super().get_meta()
        meta["start_cmd"] = "踏入仙途"
        return meta

    def support_panel(self) -> Optional[Dict[str, Any]]:
        """游戏配置面板(锅巴风格 schema)。

        注意: LLM 配置属于主插件全局(插件 UI「全部游戏」下方), 不在这里配。
        """
        return {
            "schemas": [
                {"label": "游戏参数", "component": "Group"},
                {
                    "field": "breakthrough.base_rate",
                    "label": "突破成功率",
                    "component": "InputNumber",
                    "props": {"min": 0.1, "max": 1, "step": 0.05},
                },
                {"field": "neko.name", "label": "猫娘名字", "component": "Input"},
                {
                    "field": "neko.realm_bonus",
                    "label": "猫娘战力加成",
                    "component": "InputNumber",
                    "props": {"min": 0, "max": 1, "step": 0.05},
                },
            ]
        }
