"""大脑调度：游戏结果→情感流→多渠道输出。"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Dict, List, Optional

from .brain_config import safe_float_config, safe_int_config
from .brain_help import BrainHelpMixin
from .brain_persona import BrainPersonaMixin, CompanionRouter
from .brain_sessions import BrainSessionMixin
from .companion import Companion
from .emotion import EmotionRenderer
from .help import split_help_intent
from .memory import GameMemory
from .persona import Persona
from .proactive import ProactiveEngine
from .registry import GameRegistry
from .session import SINGLE_SESSION, SessionKey, SessionLike, coerce_session_key

log = logging.getLogger("neko_arcade.brain")

# 重复回调守门：同输入短窗口、跨入口或一次性动作都只执行一次。
DUP_INPUT_WINDOW = 15.0
DUP_CROSS_SOURCE_WINDOW = 20.0
DUP_REPEAT_WINDOW = 15.0
NO_PROGRESS_OUTCOMES = frozenset({"illegal", "unknown", "idle", "hint", "error", "not_found"})


# 保留原私有导出名，避免依赖旧模块布局的插件受影响。
_safe_float_config = safe_float_config
_safe_int_config = safe_int_config
_CompanionRouter = CompanionRouter


class GameBrain(BrainPersonaMixin, BrainSessionMixin, BrainHelpMixin):
    """游戏大脑。"""

    def __init__(self, plugin: Any, registry: GameRegistry, cfg: Dict[str, Any],
                 llm_provider, push_sender, image_renderer, config_manager=None,
                 tts_client=None) -> None:
        self.plugin = plugin
        self.registry = registry
        self.cfg = cfg
        self.push = push_sender
        self.img = image_renderer
        self.cfg_mgr = config_manager
        self.tts = tts_client
        self._persona_base = Persona(self._load_host_persona())
        self.persona = self._persona_base
        self.emotion = EmotionRenderer(
            llm_provider,
            safe_int_config(cfg, "llm_max_calls_per_minute", 15, minimum=1),
        )
        self._llm_provider = llm_provider
        self._companions: Dict[SessionKey, Companion] = {}
        self.companion = self._companion_for(SINGLE_SESSION)
        self.companion_router = CompanionRouter(self)
        self.memory = GameMemory(plugin)
        self._proactive_by_session: Dict[SessionKey, ProactiveEngine] = {}
        self.proactive = self._proactive_for(SINGLE_SESSION)
        # 会话按 (channel,user_id) 分槽，避免多人/多频道互相覆盖。
        self._sessions: Dict[SessionKey, str] = {}
        self._session_start_by_key: Dict[SessionKey, float] = {}
        self._current_session: Optional[SessionKey] = None
        self._session_start = 0.0                  # 最近活跃用户的开始时间(兼容旧字段)
        self._sessions_dirty = False
        self._last_persist_failed = False
        # 每个游戏最近一次推送完整邀请的时间戳（秒），用于抑制重复刷屏
        self._last_invite: Dict[tuple[SessionKey, str], float] = {}
        # 重复回调守门记录：时间戳/outcome/来源/call_id/开局/可重复。
        self._recent_inputs: Dict[Any, Any] = {}
        # 同一会话的动作必须原子执行；限次、货币和存档更新都不能在 await 处交错。
        self._action_locks: Dict[
            tuple[SessionKey, asyncio.AbstractEventLoop], asyncio.Lock
        ] = {}
        # 状态锚节流：LLM 长时间没调工具时，只注入当前游戏的指令提醒。
        self._last_anchor_ts_by_session: Dict[SessionKey, float] = {}
        self._anchor_interval = safe_float_config(
            cfg, "game_anchor_interval", 20.0)
        # 后台发图的活动窗口：主人超过该秒数没说话就不再自动发图。
        self._last_activity_ts_by_session: Dict[SessionKey, float] = {}
        self._background_active_window = safe_float_config(
            cfg, "background_active_window", 900.0)
        # 换游戏待确认：先让 LLM 问一句，超时自动作废。
        self._pending_switch: Dict[SessionKey, Dict[str, Any]] = {}
        self._switch_confirm_ttl = safe_float_config(
            cfg, "game_switch_confirm_ttl", 180.0)
        # 统一帮助渲染器(懒加载): 游戏只给 help.json 数据, 主题与排版由插件解决
        self._help_rend = None
        self._persona_raw: Optional[Dict[str, Any]] = None
        self._last_game_by_session: Dict[SessionKey, str] = {}
        # 辅助缓存按会话 TTL/上限清理，进行中的游戏会话受保护。
        self._session_cache_ttl = safe_float_config(
            cfg, "session_cache_ttl", 86400.0)
        self._session_cache_max = safe_int_config(
            cfg, "session_cache_max", 500, minimum=0)
        self._session_prune_interval = safe_float_config(
            cfg, "session_prune_interval", 60.0, minimum=1.0)
        self._last_session_prune_ts = 0.0
        # 每会话主动邀请仍有 3 次/日上限；再加插件级总量，防止大量群聊合计刷屏。
        self._proactive_global_limit = safe_int_config(
            cfg, "proactive_daily_global_limit", 12, minimum=0)
        self._proactive_invite_day = ""
        self._proactive_invite_count = 0

    async def handle_action(self, game_id: str, cmd: str, args: Optional[Dict] = None,
                            session: SessionLike = SINGLE_SESSION,
                            *, user_id: Optional[str] = None,
                            source: str = "", call_id: str = "") -> Dict[str, Any]:
        if user_id is not None:
            session = user_id
        session_key = coerce_session_key(session)
        lock = self._action_lock(session_key)
        async with lock:
            return await self._handle_action_unlocked(
                game_id, cmd, args, session_key,
                source=source, call_id=call_id,
            )

    async def _handle_action_unlocked(
        self,
        game_id: str,
        cmd: str,
        args: Optional[Dict[str, Any]],
        session_key: SessionKey,
        *,
        source: str = "",
        call_id: str = "",
    ) -> Dict[str, Any]:
        storage_user_id = session_key.storage_id
        args = dict(args or {})
        switch_to = str(args.get("switch_to") or "").strip()

        # ① 用户已确认换游戏（LLM 填了 switch_to）→ 先完整切会话，再执行新游戏。
        if switch_to:
            target = self.registry.get(switch_to) or self.registry.get_by_name(
                switch_to
            )
            if target is not None:
                pending = self.pending_switch_for(session_key) or {}
                pending_cmd = str(pending.get("cmd") or "").strip()
                duplicate = self._duplicate_input(
                    target, session_key, pending_cmd or cmd,
                    source, call_id,
                )
                if duplicate is not None:
                    return duplicate
            return await self._switch_confirmed(
                switch_to, cmd, session_key, args,
                source=source, call_id=call_id,
            )

        game = self.registry.get(game_id)
        if not game:
            return {"message": f"没有找到游戏「{game_id}」喵"}
        if not game.enabled:
            return {"message": f"「{game.name}」已经停用了喵，去面板把它打开吧"}

        # ② 会话中点名别的游戏：先处理「XX帮助」，否则交 LLM 确认换游戏。
        cur_game = self.session_game(session_key)
        if cur_game and game_id != cur_game:
            help_topic = split_help_intent(cmd, strip_words=self._help_strip_words(game))
            if help_topic is not None and len((cmd or "").strip()) <= 14:
                return await self.show_help(game_id, topic=help_topic)
            return await self._ask_switch(game, cmd, session_key)

        # ③ 记下是否有待确认的切换，稍后按当前游戏是否认得这条输入决定。
        pending_before = self.pending_switch_for(session_key) is not None

        if not cmd or not cmd.strip():
            return await self._invite_game(game, session_key)

        # 重复回调守门必须在 _start_session 之前，避免重复 on_start。
        started_now = not cur_game
        duplicate = self._duplicate_input(
            game, session_key, cmd, source, call_id
        )
        if duplicate is not None:
            return duplicate

        if started_now:
            await self._start_session(game_id, session_key)

        # 帮助意图统一由插件拦截(游戏无需实现): 「修仙帮助」「修仙帮助 战斗」都能定位
        help_topic = split_help_intent(cmd, strip_words=self._help_strip_words(game))
        if help_topic is not None and len((cmd or "").strip()) <= 14:
            return await self.show_help(game_id, topic=help_topic)

        # 确认/催促语义由 LLM 判断，主插件不硬编码词表。
        try:
            result = await game.handle_action(storage_user_id, cmd, args or {})
            if not isinstance(result, dict):
                raise TypeError("game.handle_action must return a dict")
        except Exception:
            log.exception("游戏动作执行失败: %s/%s", game_id, cmd)
            message = f"{game.name}执行时出了点问题喵，请稍后再试。"
            try:
                await self.push.text(message, ai_behavior="blind")
            except Exception:
                log.exception("游戏错误提示推送失败: %s", game_id)
            # 失败也要记账：宿主重复回调同一条坏输入时不应反复抛异常/推提示。
            self._remember_input(
                session_key, game_id, cmd, "error",
                started=started_now, source=source, call_id=call_id,
                repeatable=True,
            )
            return {
                "game": game_id,
                "game_name": game.name,
                "game_icon": game.icon,
                "outcome": "error",
                "level": "routine",
                "facts": [],
                "game_result": message,
                "emotion_suggestion": message,
                "summary": message,
                "mood": self._companion_for(session_key).persona.mood.snapshot(),
                "session_ended": False,
                "game_commands": [],
                "card_image": False,
            }
        outcome = str(result.get("outcome", "done"))
        self._remember_input(
            session_key, game_id, cmd, outcome,
            started=started_now, source=source, call_id=call_id,
            repeatable=self._outcome_repeatable(game, outcome, cmd, args),
        )

        # 工具被调用 = LLM 还连着游戏, 刷新状态锚节流(脱节时才注入锚)。
        self._mark_anchor(session_key)

        # 记录最近玩过的游戏(供「继续」类输入路由回当前游戏)
        if outcome not in ("unknown", "idle", "error"):
            self._last_games()[session_key] = game_id

        if self.session_game(session_key) == game_id:
            pending_switch = self.pending_switch_for(session_key)
            if outcome == "unknown" and pending_before and pending_switch:
                # 有换游戏待确认且当前游戏不认：不当作放弃，重新交给 LLM。
                pending_game = self.registry.get(
                    str(pending_switch.get("to") or ""))
                if pending_game is not None:
                    return await self._ask_switch(
                        pending_game,
                        str(pending_switch.get("cmd") or ""), session_key)
            self._clear_pending_switch(session_key)

        # 游戏不认识指令 → 短提示（不再甩一长串玩法说明，避免刷屏）
        if outcome == "unknown":
            return await self._unknown_hint(game, session_key)

        facts = result.get("facts", [])
        if not isinstance(facts, list):
            facts = []
        game_msg = str(result.get("message", "") or "")
        images = result.get("images") or []
        if not isinstance(images, list):
            images = []

        # 状态推进后每步独立兜底：台词/记忆/推送失败不能让宿主丢结果。
        level = "routine"
        try:
            level = game.classify_event(outcome, facts) or "routine"
        except Exception:
            log.exception("分类游戏结果失败: %s/%s", game_id, outcome)
        try:
            self._companion_for(session_key).persona.on_event(level)
        except Exception:
            log.exception("更新猫娘心情失败: %s/%s", game_id, outcome)
        try:
            self.memory.record(
                game_id, outcome, facts, game_msg, session_key=session_key
            )
        except Exception:
            log.exception("记录短期游戏记忆失败: %s/%s", game_id, outcome)
        try:
            await game.on_milestone(
                outcome, facts, self.memory.scoped(session_key)
            )
        except Exception:
            log.exception("处理游戏里程碑失败: %s/%s", game_id, outcome)
        try:
            self._proactive_for(session_key).on_result(outcome)
        except Exception:
            log.exception("更新主动陪玩状态失败: %s/%s", game_id, outcome)

        neko_text = ""
        try:
            neko_text = await self._companion_for(session_key).speak(
                game_id, result, user_text=cmd, situation=game_msg,
            )
        except Exception:
            log.exception("陪伴台词生成失败，回退游戏结果: %s/%s", game_id, outcome)
        if not neko_text:
            try:
                templates = game.get_emotion_templates()
                neko_text, _ = await self.emotion.render(
                    game.name, outcome, facts,
                    self._companion_for(session_key).persona.mood.style(),
                    templates)
            except Exception:
                log.exception("情感文本兜底失败: %s/%s", game_id, outcome)
        try:
            neko_text = self._companion_for(session_key).persona.polish(
                neko_text or ""
            )
        except Exception:
            log.exception("台词人格润色失败: %s/%s", game_id, outcome)
        neko_text = neko_text or game_msg
        if self.tts and neko_text:
            try:
                self.tts.note_tts_line(neko_text)
            except Exception:
                log.exception("记录 TTS 台词失败: %s/%s", game_id, outcome)

        # 输出编排：图片/文本每一条单独推送，失败后至少再尝试纯文本。
        pushed_any = False
        pushed_image = False
        for img in images[:3]:
            if not isinstance(img, dict):
                continue
            text = str(img.get("text") or "")
            caption = text
            if game_msg and text != game_msg:
                caption = f"{text}\n\n{game_msg}" if text else game_msg
            caption = caption or neko_text
            try:
                img_url = img.get("url")
                img_bytes = img.get("bytes")
                if img_url:
                    await self.push.text_with_image_url(caption, img_url)
                    pushed_any = True
                    pushed_image = True
                elif img_bytes:
                    await self.push.text_with_image(
                        caption, img_bytes, img.get("mime", "image/png"))
                    pushed_any = True
                    pushed_image = True
            except Exception:
                log.exception("游戏图片推送失败: %s/%s", game_id, outcome)
        fallback_text = game_msg or neko_text
        if not pushed_any and fallback_text:
            try:
                await self.push.text(fallback_text, ai_behavior="blind")
                pushed_any = True
            except Exception:
                log.exception("游戏文本推送失败: %s/%s", game_id, outcome)

        card_img = None
        try:
            if level == "highlight" and game.wants_card(outcome, facts):
                card_img = await self._render_card(
                    game, outcome, facts, session_key
                )
                if card_img and not pushed_image:
                    # 结果文字通常已经推过；卡片只补图片，不能再用同一段文字刷屏。
                    await self.push.text_with_image("", card_img)
                    pushed_any = True
                    pushed_image = True
        except Exception:
            log.exception("高光卡片生成/推送失败: %s/%s", game_id, outcome)

        session_ended = False
        end_set = tuple(getattr(game, "end_session_outcomes", ()) or ())
        if (end_set and str(outcome) in end_set
                and self.session_game(session_key) == game_id):
            try:
                await self._end_current_game(session_key)
                session_ended = True
            except Exception:
                log.exception("结束游戏会话失败: %s/%s",
                              game_id, session_key.storage_id)

        cmds = []
        try:
            help_data = (
                await self.registry.get_help(game.id)
                if hasattr(self.registry, "get_help") else {}
            )
            cmds = (help_data.get("commands", []) or [])[:5]
        except Exception:
            log.exception("读取游戏指令失败: %s", game_id)

        summary = neko_text or game_msg or "操作已经完成喵"
        try:
            facts_hint = self._facts_to_hint(facts)
        except Exception:
            facts_hint = ""
        if facts_hint:
            summary = f"{summary}\n[结果要点] {facts_hint}"
        if session_ended:
            summary += (f"\n[本局已结束] 已经退出{game.name}游戏模式。"
                        f"想再来一局直接说「{game.name}」就行；现在可以正常聊天了。")
        if getattr(self, "_last_persist_failed", False):
            summary += "\n[存档提醒] 操作已经执行，但会话存档没存上，请提醒主人稍后重试。"
        try:
            mood = self._companion_for(session_key).persona.mood.snapshot()
        except Exception:
            mood = {}
        return {
            "game": game_id,
            "game_name": game.name,
            "game_icon": game.icon,
            "outcome": outcome,
            "level": level,
            "facts": facts,
            "game_result": game_msg,
            "emotion_suggestion": neko_text,
            "summary": summary,
            "mood": mood,
            "session_ended": session_ended,
            "game_commands": [c[0] for c in cmds if isinstance(c, (list, tuple)) and c[0]],
            "card_image": bool(card_img),
        }

    @staticmethod
    def _facts_to_hint(facts: List[Dict]) -> str:
        """从 facts 提取给 LLM 的解读素材(结构化要点, 与 game_msg 不同表述)。

        游戏把关键结果字段放进 facts(如塔罗的 card/position/meaning), 这里
        提取拼进 summary——宿主 LLM 拿到素材才能真实解读(如解析塔罗牌意),
        而不是只会说情感模板话。只取常见字段, 不枚举整条 fact。
        """
        parts = []
        for f in facts[:8]:
            if not isinstance(f, dict):
                continue
            kind = f.get("kind", "")
            card = f.get("card") or f.get("name") or f.get("item") or ""
            meaning = f.get("meaning") or ""
            position = f.get("position") or ""
            pos_name = f.get("position_name") or ""
            if card:
                bit = f"{card}"
                if position:
                    bit += f"({position})"
                if pos_name:
                    bit = f"{pos_name}: {bit}"
                if meaning:
                    bit += f" 含义:{meaning}"
                parts.append(bit)
            elif kind and f.get("value") is not None:
                parts.append(f"{kind}={f.get('value')}")
        return "；".join(parts) if parts else ""

    # ── 重复回调守门 ────────────────────────────────────────────────
    @staticmethod
    def _dup_record_parts(record: Any):
        """兼容旧版 ``(ts, outcome)`` 元组与新版的 dict 记录。"""
        if isinstance(record, dict):
            try:
                ts = float(record.get("ts") or 0.0)
            except (TypeError, ValueError):
                ts = 0.0
            return (
                ts,
                str(record.get("outcome") or ""),
                bool(record.get("started")),
                str(record.get("source") or ""),
                str(record.get("call_id") or ""),
                bool(record.get("repeatable", True)),
            )
        if isinstance(record, (tuple, list)) and len(record) >= 2:
            try:
                ts = float(record[0])
            except (TypeError, ValueError):
                ts = 0.0
            return (ts, str(record[1]), False, "", "", True)
        return None

    def _duplicate_input(
        self,
        game: Any,
        session_key: SessionKey,
        cmd: str,
        source: str = "",
        call_id: str = "",
    ) -> Optional[Dict[str, Any]]:
        """判定同一条输入是否宿主重复回调；是则返回一份不执行/不推送的结果。"""
        table = self._recent_inputs_map()
        key = (session_key, game.id, (cmd or "").strip())
        record = table.get(key)
        if record is None:
            return None
        parts = self._dup_record_parts(record)
        if parts is None:
            return None
        last_ts, last_outcome, started, last_source, last_call, repeatable = parts
        age = time.time() - last_ts
        if age < 0 or age > DUP_CROSS_SOURCE_WINDOW:
            return None

        reason = ""
        if call_id and last_call and call_id == last_call:
            # 同一个 host call_id 被重放：无论上次是否推进，都只执行一次。
            reason = "same_call"
        elif (
            source
            and last_source
            and source != last_source
            and age <= DUP_CROSS_SOURCE_WINDOW
        ):
            # 任务评估 entry + 对话 LLM tool 两条独立入口送进同一句指令。
            reason = "cross_source"
        elif age <= DUP_INPUT_WINDOW and last_outcome in NO_PROGRESS_OUTCOMES:
            reason = "no_progress"
        elif (
            age <= DUP_INPUT_WINDOW
            and started
            and self.session_game(session_key) == game.id
        ):
            # 同一句开局指令重复回调：会话还在该游戏，不能再抽一张/再开一局。
            reason = "session_start"
        elif age <= DUP_REPEAT_WINDOW and not repeatable:
            # 游戏声明该 outcome 是一次性动作（如塔罗抽牌）。
            reason = "one_shot"

        if not reason:
            return None
        log.info(
            "忽略重复回调(%s): game=%s input=%r 上次 outcome=%s 来源=%s→%s",
            reason, game.id, key[2], last_outcome,
            last_source or "-", source or "-",
        )
        return {
            "game": game.id,
            "game_name": game.name,
            "game_icon": game.icon,
            "outcome": "duplicate",
            "level": "routine",
            "facts": [],
            "game_result": "",
            "emotion_suggestion": "",
            "duplicate": True,
            "duplicate_reason": reason,
            # silent：重复回调只留内部 summary，不再触发第二轮播报。
            "meta": {"agent": {"delivery": "silent"}},
            # 给宿主 LLM 的说明：这条是重复回调，别再复述/再执行一遍
            "summary": (
                f"（{game.name}：这条指令刚刚已经执行过，是宿主重复回调，已忽略。"
                f"不要重复执行，也不要复述上一轮结果。）"
            ),
        }

    def _remember_input(
        self,
        session_key: SessionKey,
        game_id: str,
        cmd: str,
        outcome: str,
        *,
        started: bool,
        source: str,
        call_id: str,
        repeatable: bool,
    ) -> None:
        """记录本次输入的结果，供短窗口内的重复回调判定使用。"""
        table = self._recent_inputs_map()
        key = (session_key, game_id, (cmd or "").strip())
        now = time.time()
        table[key] = {
            "ts": now,
            "outcome": str(outcome),
            "started": bool(started),
            "source": str(source or ""),
            "call_id": str(call_id or ""),
            "repeatable": bool(repeatable),
        }
        if len(table) <= 64:
            return
        for stale_key, value in list(table.items()):
            parts = self._dup_record_parts(value)
            if parts is not None and now - parts[0] >= DUP_CROSS_SOURCE_WINDOW:
                table.pop(stale_key, None)
        if len(table) > 64:
            oldest = sorted(
                table.items(),
                key=lambda kv: (
                    self._dup_record_parts(kv[1]) or (0.0, "", False, "", "", True)
                )[0],
            )[: len(table) - 64]
            for stale_key, _ in oldest:
                table.pop(stale_key, None)

    @staticmethod
    def _outcome_repeatable(game: Any, outcome: str, cmd: str,
                            args: Dict[str, Any]) -> bool:
        checker = getattr(game, "is_repeatable", None)
        if not callable(checker):
            return True
        try:
            return bool(checker(str(outcome), cmd, dict(args or {})))
        except Exception:
            log.debug(
                "判断 outcome 可重复性失败: %s/%s",
                getattr(game, "id", "?"), outcome, exc_info=True,
            )
            return True

    async def _start_session(self, game_id: str, session: SessionLike) -> None:
        """开始游戏会话，不推送文本（由 LLM 生成邀请/开场白）。"""
        key = coerce_session_key(session)
        game = self.registry.get(game_id)
        if not game:
            return
        self.set_session(key, game_id)
        try:
            await self.memory.register_play(game_id, session_key=key)
        except Exception:
            log.warning("记录开局统计失败，游戏继续: %s", game_id, exc_info=True)
        await self._persist_sessions()
        try:
            self._companion_for(key).persona.on_event("invite")
        except Exception:
            log.exception("启动游戏会话时更新猫娘心情失败: %s", game_id)
        if hasattr(game, "on_start"):
            try:
                await game.on_start(key.storage_id)
            except Exception as exc:
                log.warning("on_start 异常: %s", exc)

    async def _game_commands(self, game) -> List[str]:
        """取游戏的可玩指令名列表（用于邀请/提示）。"""
        help_data = await self.registry.get_help(game.id) if hasattr(self.registry, "get_help") else None
        if not help_data:
            help_data = getattr(game, "_help", {}) or {}
        commands = help_data.get("commands", []) or []
        return [c[0] for c in commands if isinstance(c, (list, tuple)) and c[0]]

    async def _unknown_hint(
        self, game, session: SessionLike = SINGLE_SESSION
    ) -> Dict[str, Any]:
        """游戏没听懂的指令：给一句短提示，不再甩一长串玩法说明。"""
        cmds = await self._game_commands(game)
        first = "、".join(f"「{c}」" for c in cmds[:3]) or "「钓鱼」"
        hint = f"这个指令喵没听懂呢……可以试试 {first} 喵"
        try:
            await self.push.text(hint, ai_behavior="blind")
        except Exception:
            log.warning("未知指令提示推送失败: %s", game.id, exc_info=True)
        return {"game": game.id, "game_name": game.name, "game_icon": game.icon,
                "outcome": "unknown", "summary": hint, "invitation": False,
                "mood": self._companion_for(session).persona.mood.snapshot(),
                "game_commands": cmds}

    async def _invite_game(self, game, session: SessionLike) -> Dict[str, Any]:
        """用户想玩但没给具体指令 → 推送邀请到聊天框，返回指令列表给 LLM。"""
        key = coerce_session_key(session)
        help_data = await self.registry.get_help(game.id) if hasattr(self.registry, "get_help") else None
        if not help_data:
            help_data = getattr(game, "_help", {}) or {}
        commands = help_data.get("commands", []) or []
        lines = [f"【{game.name}】{game.description}"]
        for cmd_entry in commands[:8]:
            if isinstance(cmd_entry, (list, tuple)) and len(cmd_entry) >= 2 and cmd_entry[0]:
                lines.append(f"  {cmd_entry[0]}：{cmd_entry[1]}")
        docs = "\n".join(lines)
        persona = self._companion_for(key).persona
        call = persona.user_call

        # 冷却：短时间内同一游戏不再重复刷一长串玩法说明，换成一句短提醒
        now = time.time()
        invite_key = (key, game.id)
        last = self._last_invite.get(invite_key, 0.0)
        if now - last < 90.0:
            keywords = game.get_keywords() or []
            start_cmd = keywords[0] if keywords else game.name
            short = f"还在{game.name}这里喵，发「{start_cmd}」就能开始～"
            try:
                await self.push.text(short, ai_behavior="blind")
            except Exception:
                log.warning("游戏邀请提示推送失败: %s", game.id, exc_info=True)
            return {"game": game.id, "game_name": game.name, "game_icon": game.icon,
                    "user_call": call, "invitation": True, "summary": short,
                    "mood": persona.mood.snapshot(),
                    "game_commands": [c[0] for c in commands[:8] if isinstance(c, (list, tuple)) and c[0]]}
        self._last_invite[invite_key] = now
        self._mark_activity(key)

        text = f"{call}要玩{game.name}吗？{game.icon}\n\n玩法说明：\n{docs}"
        # 邀请原样推送，AI 回应由宿主按 summary 触发；blind 避免重复轮次。
        try:
            await self.push.text(text, ai_behavior="blind")
        except Exception:
            log.warning("游戏邀请推送失败: %s", game.id, exc_info=True)
        return {"game": game.id, "game_name": game.name, "game_icon": game.icon,
                "user_call": call, "game_docs": docs, "invitation": True,
                "summary": text, "mood": persona.mood.snapshot(),
                "game_commands": [c[0] for c in commands[:8] if isinstance(c, (list, tuple)) and c[0]]}

    async def _render_card(
        self, game, outcome: str, facts: List[Dict],
        session: SessionLike = SINGLE_SESSION,
    ) -> Optional[bytes]:
        """使用游戏提供的格式化方法渲染卡片。"""
        lines = []
        for f in facts[:5]:
            detail, rarity = game.format_fact_for_card(f)
            if detail:
                lines.append((detail, rarity))
        if not lines:
            return None
        mood = self._companion_for(session).persona.mood.primary()
        return await self.img.render_card(game.name, "游戏结果", lines, outcome, mood)

    async def on_owner_speak(self, session: SessionLike = SINGLE_SESSION) -> None:
        key = coerce_session_key(session)
        self._proactive_for(key).on_owner_speak()
        # 主人说话：立即刷新状态锚节流，让下一 tick 尽快提醒 LLM 还在游戏中。
        if not hasattr(self, "_last_anchor_ts_by_session"):
            self._last_anchor_ts_by_session = {}
        self._last_anchor_ts_by_session.pop(key, None)
        # 记录最近活跃时间: 后台自动发图只在此窗口内触发(避免无人也刷图)
        self._mark_activity(key)

    async def tick(self) -> Optional[str]:
        self._maybe_refresh_persona()          # 猫娘可换: 每秒轻量检查一次
        now = time.time()
        self._prune_session_caches(now)
        focus = getattr(self, "_current_session", None) or SINGLE_SESSION
        sessions = self.active_sessions()
        active_keys = set(sessions) or {focus}
        for key in active_keys:
            self._companion_for(key).persona.mood.decay_all()
            self._proactive_for(key).tick()
        # 换游戏确认会过期：用户半天不回就不再提，避免旧的确认一直挂在上下文里。
        for uid, pending in list(self._pending_switch_map().items()):
            if now - float(pending.get("ts") or 0) > self._switch_confirm_ttl:
                self._clear_pending_switch(uid)
        # 后台自动发图：不依赖游戏会话，聊天中猫娘也会随机发图。
        await self._tick_background_games(focus)
        # 每个用户的会话各自跑每秒钩子(多人同时玩不同游戏互不影响)
        if sessions:
            for uid, gid in list(sessions.items()):
                game = self.registry.get(gid)
                if game is None:                 # 游戏被删/改名 → 清掉这个槽
                    self.set_session(uid, None)
                    continue
                if getattr(game, "tick_split", False) or hasattr(game, "on_tick"):
                    try:
                        said = None
                        tick_payload = None
                        lock = await self._try_acquire_action_lock(uid)
                        if lock is None:
                            continue
                        try:
                            if getattr(game, "tick_split", False):
                                tick_payload = await game.on_tick_state(uid.storage_id)
                            else:
                                said = await game.on_tick(uid.storage_id)
                        finally:
                            lock.release()
                        if tick_payload is not None and self.session_game(uid) == gid:
                            said = await game.on_tick_narrate(
                                uid.storage_id, tick_payload
                            )
                        # 局中主动搭话: 游戏只返回文字, 推送统一由本体做
                        if (self.session_game(uid) == gid
                                and isinstance(said, str) and said.strip()):
                            await self.push.text(said)
                    except Exception as exc:
                        log.warning("游戏 %s on_tick 异常: %s", gid, exc)
            if self._sessions_dirty:
                await self._persist_sessions()
            # 注入当前游戏状态锚（read，用户不可见），防止 LLM 脱节。
            if time.time() - self._last_anchor(focus) >= self._anchor_interval:
                await self._inject_game_anchor(focus)
            # 游戏进行中禁止 proactive 抢话，等待感由状态锚负责。
            return None
        proactive = self._proactive_for(focus)
        if proactive.ready_to_speak:
            text = await self._proactive_text(focus)
            if text:
                text = self._companion_for(focus).persona.polish(text)
                proactive.mark_spoke()
                await self.push.text(text)
                return text
        return None

    async def _tick_background_games(
        self, session: SessionKey = SINGLE_SESSION
    ) -> None:
        """后台游戏每秒钩子: 无会话时也运行, 用于「猫娘聊天中自动发图」。

        只对标记了 background_tick=True 且未在会话中的游戏调用 on_tick。
        调用间隔由游戏自身的冷却逻辑(如 neko_photo._next_auto_ts)控制,
        默认 60~180 秒一张, 低打扰(blind 推送, 不触发 AI 轮次)。

        活动窗口门控: 只有最近(默认 15 分钟内)主人说过话才允许自动发图,
        每次主人说话(@message 监听 → on_owner_speak)都会刷新该会话的活动时间,
        超过窗口后后台发图自动停止, 避免无人聊天时猫娘持续刷图。
        """
        if self.active_sessions():
            return  # 有会话时, 当前游戏的 on_tick 已由主 tick 调用
        activity_ts = self._last_activity(session)
        if not activity_ts:
            return  # 从未聊过天, 不自动发图
        if time.time() - activity_ts > self._background_active_window:
            return  # 超过活动窗口(默认15分钟无人说话), 停止自动发图
        for game in self.registry.games:
            if not getattr(game, "background_tick", False):
                continue
            if not game.enabled:
                continue
            lock = await self._try_acquire_action_lock(session)
            if lock is None:
                continue
            try:
                await game.on_tick(session.storage_id)
            except Exception as exc:
                log.warning("后台游戏 %s on_tick 异常: %s", game.id, exc)
            finally:
                lock.release()

    async def _inject_game_anchor(
        self, session: SessionLike = SINGLE_SESSION
    ) -> None:
        """向 LLM 上下文注入「当前游戏状态锚」: 只含当前游戏的少量指令。

        场景: LLM 忘了调 play_game(如 22:33 轮盘全程自己扮演)时, 注入一条
        read 文本让 LLM 知道游戏引擎还在等输入, 并给出当前游戏的可选指令。
        只取当前游戏 help 前 6 条指令名, 不拼接全部游戏的指令。
        """
        key = coerce_session_key(session)
        game_id = self.session_game(key)
        if not game_id:
            return
        game = self.registry.get(game_id)
        if game is None:
            return
        pending_switch = self.pending_switch_for(key)
        if pending_switch:
            target = self.registry.get(str(pending_switch.get("to") or ""))
            to_name = target.name if target else str(pending_switch.get("to") or "")
            anchor = (
                f"[游戏切换待确认] 主人提出想玩「{to_name}」，你刚问了他要不要换，"
                "正在等他回答。他确认后请调用 play_game 并填 "
                f"switch_to=\"{to_name}\"；他说不换就继续当前游戏，不要自己切换，"
                "也不要输出固定模板句。"
            )
            self._mark_anchor(key)
            try:
                await self.push.text(anchor, visibility=[], ai_behavior="read")
                log.info("已注入换游戏确认锚(%s)", to_name)
            except Exception as exc:
                log.warning("注入换游戏确认锚失败: %s", exc)
            return
        try:
            help_data = await self.registry.get_help(game_id)
            commands = (help_data or {}).get("commands", []) or []
        except Exception as exc:
            log.warning("取 %s 帮助失败, 状态锚用关键词兜底: %s", game_id, exc)
            commands = []
        names = []
        for entry in commands:
            if isinstance(entry, (list, tuple)) and entry and entry[0]:
                names.append(str(entry[0]))
            if len(names) >= 6:
                break
        if not names:
            # help 缺失时兜底用当前游戏关键词(同样截断)
            for kw in game.get_keywords():
                if kw and kw not in names:
                    names.append(kw)
                if len(names) >= 6:
                    break
        cmd_text = "、".join(f"「{n}」" for n in names) if names else "任意指令"
        anchor = (
            f"[游戏状态] 正在玩{game.name}, 游戏还没结束, 引擎在等主人的输入喵。"
            f"可用指令: {cmd_text}。"
            "即使刚才插入过其他消息或闲聊, 游戏会话仍在进行——主人接下来说的"
            "原话请通过 play_game 工具传进来, 不要自己扮演游戏流程, 也不要因为"
            "中间有别的对话就以为游戏结束了。"
        )
        self._mark_anchor(key)
        try:
            await self.push.text(anchor, visibility=[], ai_behavior="read")
            log.info("已注入游戏状态锚(%s): %s", game_id, anchor)
        except Exception as exc:
            log.warning("注入游戏状态锚失败: %s", exc)

    async def _proactive_text(
        self, session: SessionLike = SINGLE_SESSION
    ) -> Optional[str]:
        # 走到这里说明不在游戏中；非游戏状态才可能主动说话。
        proactive = self._proactive_for(session)
        today = time.strftime("%Y-%m-%d")
        if getattr(self, "_proactive_invite_day", "") != today:
            self._proactive_invite_day = today
            self._proactive_invite_count = 0
        limit = max(0, int(getattr(self, "_proactive_global_limit", 12)))
        if getattr(self, "_proactive_invite_count", 0) >= limit:
            return None
        if await proactive.should_invite():
            proactive.mark_invited()
            self._proactive_invite_count = getattr(self, "_proactive_invite_count", 0) + 1
            return "好久没一起玩游戏了喵，要不要来一局？"
        return None

    async def snapshot(self, session: Optional[SessionLike] = None) -> Dict[str, Any]:
        sessions = self.active_sessions()
        key = (
            coerce_session_key(session)
            if session is not None
            else (getattr(self, "_current_session", None) or SINGLE_SESSION)
        )
        focus = self.session_game(key)
        started = float(self._session_start_table().get(key, 0.0) or 0.0)
        pending = self._pending_switch_map().get(key)
        return {
            "persona": self._companion_for(key).persona.snapshot(),
            "session": {
                "active": key in sessions,
                "game": focus,
                "elapsed": round(time.time() - started, 1) if started else 0,
                "session_count": len(sessions),
                "sessions": {key.storage_id: focus} if focus else {},
            },
            "pending_switch": {key.storage_id: pending} if pending else {},
            "proactive": self._proactive_for(key).snapshot(),
            "memory": await self.memory.snapshot(session_key=key),
        }
