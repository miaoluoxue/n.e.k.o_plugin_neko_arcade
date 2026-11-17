"""GameBrain 的宿主猫娘人格与陪伴实例路由。"""

from __future__ import annotations

import json
import logging
import os
from typing import Any, Dict, Optional

from .companion import Companion
from .persona import Persona, apply_persona, load_host_persona
from .proactive import ProactiveEngine
from .session import SINGLE_SESSION, SessionLike, coerce_session_key

log = logging.getLogger("neko_arcade.brain")


class CompanionRouter:
    """给游戏的陪伴服务入口；按会话返回独立台词缓存与心情。"""

    def __init__(self, brain: Any) -> None:
        self._brain = brain

    def for_session(self, session: SessionLike) -> Companion:
        return self._brain.companion_for(session)

    async def line(self, game_id: str, event: str, **kwargs: Any) -> str:
        return await self._brain.companion.line(game_id, event, **kwargs)


class BrainPersonaMixin:
    """人格读取、热刷新以及每会话陪伴/主动引擎。"""

    @staticmethod
    def _clone_persona(base: Persona) -> Persona:
        return Persona({
            "name": getattr(base, "name", "喵喵"),
            "traits": list(getattr(base, "traits", []) or []),
            "user_call": getattr(base, "user_call", "主人"),
            "description": getattr(base, "description", ""),
            "habits": dict(getattr(base, "habits", {}) or {}),
            "dislikes": list(getattr(base, "dislikes", []) or []),
            "self_call": getattr(base, "self_call", ""),
        })

    def _companion_for(self, session: SessionLike) -> Companion:
        key = coerce_session_key(session)
        if not hasattr(self, "_companions"):
            self._companions = {}
            existing = getattr(self, "companion", None)
            if existing is not None:
                self._companions[SINGLE_SESSION] = existing
        comp = self._companions.get(key)
        if comp is None:
            persona = (
                self.persona if key.is_single else self._clone_persona(self.persona)
            )
            comp = Companion(
                persona=persona,
                llm=getattr(self, "_llm_provider", None),
                config_manager=getattr(self, "cfg_mgr", None),
                cfg=getattr(self, "cfg", {}),
            )
            self._companions[key] = comp
        return comp

    def companion_for(self, session: SessionLike) -> Companion:
        return self._companion_for(session)

    def _proactive_for(self, session: SessionLike) -> ProactiveEngine:
        key = coerce_session_key(session)
        if not hasattr(self, "_proactive_by_session"):
            self._proactive_by_session = {}
        engine = self._proactive_by_session.get(key)
        if engine is None:
            engine = ProactiveEngine()
            self._proactive_by_session[key] = engine
        return engine

    def _maybe_refresh_persona(self) -> bool:
        """宿主随时可能换猫娘：检查一次并在变化时清空旧台词缓存。"""
        try:
            raw = load_host_persona(self.cfg)
        except Exception as exc:
            log.debug("读取宿主人设失败: %s", exc)
            return False
        if not raw:
            return False
        changed = False
        companions = list(getattr(self, "_companions", {}).values())
        if not companions:
            companions = [self.companion]
        for comp in companions:
            changed = apply_persona(comp.persona, raw) or changed
        self.persona = self._companion_for(SINGLE_SESSION).persona
        if changed:
            self._persona_raw = dict(raw)
            for comp in companions:
                clear = getattr(comp, "clear_line_cache", None)
                if callable(clear):
                    clear()
            log.info("检测到猫娘人设变化, 已刷新: %s", raw.get("name"))
        return changed

    def _load_host_persona(self) -> Optional[Dict[str, Any]]:
        try:
            fdir = os.path.dirname(os.path.abspath(__file__))
            host_root = fdir
            for _ in range(5):
                host_root = os.path.dirname(host_root)
            candidates = [
                os.path.join(host_root, "config", "characters.json"),
                os.path.join(host_root, "config", "characters", "zh-CN.json"),
                os.path.join(host_root, "config", "characters", "zh_CN.json"),
                os.path.join(host_root, "config", "characters", "en.json"),
            ]
            config_path = next((p for p in candidates if os.path.exists(p)), None)
            if not config_path:
                return None
            with open(config_path, encoding="utf-8") as f:
                characters = json.load(f)

            master = characters.get("主人", {}) or {}
            user_call = (master.get("昵称") or "").strip() or "主人"
            current_char = (characters.get("当前猫娘") or "").strip()
            char_name = (
                self.cfg.get("character_name", "")
                or os.environ.get("NEKO_CHARACTER", "")
            )
            persona = None
            if isinstance(characters, dict):
                cats = characters.get("猫娘")
                if isinstance(cats, dict):
                    persona = (
                        cats.get(char_name)
                        or cats.get("default")
                        or next(iter(cats.values()), None)
                    )
                else:
                    persona = (
                        characters.get(char_name)
                        or characters.get("default")
                        or next(iter(characters.values()), None)
                    )
            elif isinstance(characters, list) and characters:
                for char in characters:
                    if (
                        isinstance(char, dict)
                        and char.get("name", "").lower() == char_name.lower()
                    ):
                        persona = char
                        break
                if not persona:
                    persona = characters[0]
            if not persona:
                return None
            return {
                "traits": (
                    persona.get("核心特质", [])
                    or persona.get("traits", [])
                    or persona.get("core_traits", [])
                ),
                "description": (
                    persona.get("一句话台词", "")
                    or persona.get("description", "")
                    or ""
                ),
                "habits": (
                    persona.get("行为特点", {})
                    or persona.get("habits", {})
                    or {}
                ),
                "name": persona.get("name", "") or current_char or "喵喵",
                "user_call": user_call,
            }
        except Exception:
            return None
