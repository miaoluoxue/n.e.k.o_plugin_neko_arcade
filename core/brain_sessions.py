"""GameBrain 的按用户会话状态、缓存和动作锁。"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Dict, Optional

from .session import SINGLE_SESSION, SessionKey, SessionLike, coerce_session_key

log = logging.getLogger("neko_arcade.brain")


class BrainSessionMixin:
    """维护 ``(channel, user_id)`` 会话槽及不会泄漏的辅助缓存。"""

    def _last_anchor(self, session: SessionKey) -> float:
        if not hasattr(self, "_last_anchor_ts_by_session"):
            self._last_anchor_ts_by_session = {}
        return float(self._last_anchor_ts_by_session.get(session, 0.0))

    def _mark_anchor(self, session: SessionKey) -> None:
        if not hasattr(self, "_last_anchor_ts_by_session"):
            self._last_anchor_ts_by_session = {}
        self._last_anchor_ts_by_session[session] = time.time()

    def _last_activity(self, session: SessionKey) -> float:
        if not hasattr(self, "_last_activity_ts_by_session"):
            self._last_activity_ts_by_session = {}
        return float(self._last_activity_ts_by_session.get(session, 0.0))

    def _mark_activity(self, session: SessionKey) -> None:
        if not hasattr(self, "_last_activity_ts_by_session"):
            self._last_activity_ts_by_session = {}
        self._last_activity_ts_by_session[session] = time.time()

    @staticmethod
    def _dict_pop(mapping: Any, key: Any) -> None:
        if isinstance(mapping, dict):
            mapping.pop(key, None)

    def _drop_session_caches(self, key: SessionKey) -> None:
        """清理某会话的全部辅助缓存；_sessions 由游戏生命周期单独管理。"""
        for name in (
            "_companions",
            "_proactive_by_session",
            "_last_anchor_ts_by_session",
            "_last_activity_ts_by_session",
            "_pending_switch",
            "_last_game_by_session",
        ):
            self._dict_pop(getattr(self, name, None), key)
        invites = getattr(self, "_last_invite", None)
        if isinstance(invites, dict):
            for invite_key in [k for k in invites if k and k[0] == key]:
                invites.pop(invite_key, None)
        recent = getattr(self, "_recent_inputs", None)
        if isinstance(recent, dict):
            for input_key in [k for k in recent if k and k[0] == key]:
                recent.pop(input_key, None)
        locks = getattr(self, "_action_locks", None)
        if isinstance(locks, dict):
            for lock_key, lock in list(locks.items()):
                if not (isinstance(lock_key, tuple) and lock_key and lock_key[0] == key):
                    continue
                checker = getattr(lock, "locked", None)
                if callable(checker) and checker():
                    continue
                locks.pop(lock_key, None)

    def _session_cache_last_seen(self, key: SessionKey, now: float) -> float:
        stamps = [
            self._last_activity(key),
            self._last_anchor(key),
            float(getattr(self, "_session_start_by_key", {}).get(key, 0.0)),
        ]
        pending = self._pending_switch_map().get(key)
        if isinstance(pending, dict):
            try:
                stamps.append(float(pending.get("ts") or 0.0))
            except (TypeError, ValueError):
                pass
        for invite_key, ts in getattr(self, "_last_invite", {}).items():
            if invite_key and invite_key[0] == key:
                try:
                    stamps.append(float(ts or 0.0))
                except (TypeError, ValueError):
                    pass
        return max([stamp for stamp in stamps if stamp] or [0.0])

    def _prune_session_caches(
        self, now: Optional[float] = None, *, force: bool = False
    ) -> int:
        """按 TTL 与数量上限清理辅助缓存；活跃游戏/当前会话永不淘汰。"""
        now = time.time() if now is None else float(now)
        interval = float(getattr(self, "_session_prune_interval", 60.0))
        last = float(getattr(self, "_last_session_prune_ts", 0.0))
        if not force and now - last < interval:
            return 0
        self._last_session_prune_ts = now
        protected = set(self._session_table())
        current = getattr(self, "_current_session", None)
        if current is not None:
            protected.add(current)

        keys: set[SessionKey] = set()
        for name in (
            "_companions",
            "_proactive_by_session",
            "_last_anchor_ts_by_session",
            "_last_activity_ts_by_session",
            "_pending_switch",
            "_last_game_by_session",
        ):
            mapping = getattr(self, name, None)
            if isinstance(mapping, dict):
                keys.update(mapping)
        for invite_key in getattr(self, "_last_invite", {}):
            if invite_key:
                keys.add(invite_key[0])
        for input_key in getattr(self, "_recent_inputs", {}):
            if input_key:
                keys.add(input_key[0])
        for lock_key in getattr(self, "_action_locks", {}):
            if isinstance(lock_key, tuple) and lock_key:
                keys.add(lock_key[0])

        removed = 0
        ttl = float(getattr(self, "_session_cache_ttl", 86400.0))
        for key in list(keys):
            if key in protected:
                continue
            seen = self._session_cache_last_seen(key, now)
            if ttl > 0 and (not seen or now - seen > ttl):
                self._drop_session_caches(key)
                keys.discard(key)
                removed += 1

        limit = max(0, int(getattr(self, "_session_cache_max", 500)))
        remaining = [k for k in keys if k not in protected]
        if len(keys) > limit:
            remaining.sort(key=lambda k: self._session_cache_last_seen(k, now))
            for key in remaining:
                if len(keys) <= limit:
                    break
                self._drop_session_caches(key)
                keys.discard(key)
                removed += 1
        return removed

    def _session_table(self) -> Dict[SessionKey, str]:
        table = getattr(self, "_sessions", None)
        if table is None:
            table = {}
            self._sessions = table
        return table

    def _session_start_table(self) -> Dict[SessionKey, float]:
        starts = getattr(self, "_session_start_by_key", None)
        if starts is None:
            starts = {}
            self._session_start_by_key = starts
        return starts

    def _action_lock(self, key: SessionKey) -> asyncio.Lock:
        locks = getattr(self, "_action_locks", None)
        if locks is None:
            locks = {}
            self._action_locks = locks
        cache_key = (key, asyncio.get_running_loop())
        return locks.setdefault(cache_key, asyncio.Lock())

    async def _try_acquire_action_lock(
        self, key: SessionKey
    ) -> Optional[asyncio.Lock]:
        """立即获取会话动作锁；锁已被用户操作占用时返回 None。"""
        lock = self._action_lock(key)
        if lock.locked():
            return None
        await lock.acquire()
        return lock

    def session_game(self, session: Optional[SessionLike] = None) -> Optional[str]:
        """某会话当前在玩的游戏；不给会话就取最近活跃会话。"""
        key = (
            coerce_session_key(session)
            if session is not None
            else (getattr(self, "_current_session", None) or SINGLE_SESSION)
        )
        return self._session_table().get(key)

    def set_session(self, session: SessionLike, game_id: Optional[str]) -> None:
        """写入/清除某个 ``(channel,user_id)`` 会话槽。"""
        table = self._session_table()
        key = coerce_session_key(session)
        starts = self._session_start_table()
        if game_id:
            table[key] = str(game_id)
            starts[key] = time.time()
            self._current_session = key
            self._session_start = starts[key]
            self._mark_activity(key)
        else:
            table.pop(key, None)
            starts.pop(key, None)
            if getattr(self, "_current_session", None) == key:
                self._current_session = next(iter(table), None)
                self._session_start = (
                    starts.get(self._current_session, 0.0)
                    if self._current_session
                    else 0.0
                )
        self._sessions_dirty = True

    def active_sessions(self) -> Dict[SessionKey, str]:
        """所有在玩中的会话(``(channel,user_id)`` → game_id)。"""
        return dict(self._session_table())

    @property
    def _current_game(self) -> Optional[str]:
        """兼容旧字段/旧调用 = 最近活跃用户的当前游戏。"""
        return self.session_game(None)

    @_current_game.setter
    def _current_game(self, value: Optional[str]) -> None:
        self.set_session(
            getattr(self, "_current_session", None) or SINGLE_SESSION,
            value,
        )

    async def _persist_sessions(self) -> bool:
        """把「谁在玩什么」落盘，重启后能接着玩。"""
        self._last_persist_failed = False
        try:
            saved = await self.memory.save_sessions({
                key.storage_id: game_id
                for key, game_id in self.active_sessions().items()
            })
            if saved is False:
                raise RuntimeError("会话表写入失败")
            self._sessions_dirty = False
            return True
        except Exception as exc:
            self._last_persist_failed = True
            log.warning("会话落盘失败: %s", exc)
            return False

    async def restore_sessions(self) -> int:
        """启动时恢复上次的会话；游戏数据由各自存档负责。"""
        try:
            saved = await self.memory.load_sessions()
        except Exception as exc:
            log.warning("读取会话存档失败: %s", exc)
            return 0
        n = 0
        for stored_id, gid in (saved or {}).items():
            key = SessionKey.from_storage_id(stored_id)
            game = self.registry.get(gid)
            if game is None or not getattr(game, "enabled", True):
                continue
            self.set_session(key, gid)
            try:
                starter = getattr(game, "on_start", None)
                if callable(starter):
                    await starter(key.storage_id)
            except Exception as exc:
                log.debug(
                    "恢复 %s 的 %s on_start 失败: %s",
                    key.storage_id,
                    gid,
                    exc,
                )
            n += 1
        if n:
            self._sessions_dirty = False
            log.info(
                "恢复了 %d 个游戏会话: %s",
                n,
                {
                    key.storage_id: game_id
                    for key, game_id in self.active_sessions().items()
                },
            )
        return n

    @property
    def in_session(self) -> bool:
        return bool(self.active_sessions())

    @property
    def current_game(self) -> Optional[str]:
        return self.session_game(None)

    async def start_game(
        self,
        game_id: str,
        session: SessionLike = SINGLE_SESSION,
        *,
        user_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """开始游戏会话，不直接推送文本，返回上下文让 LLM 生成开场白。"""
        if user_id is not None:
            session = user_id
        key = coerce_session_key(session)
        async with self._action_lock(key):
            return await self._start_game_unlocked(game_id, key)

    async def _start_game_unlocked(
        self, game_id: str, key: SessionKey
    ) -> Dict[str, Any]:
        game = self.registry.get(game_id)
        if not game:
            return {"message": f"没有找到游戏「{game_id}」喵"}
        if not game.enabled:
            return {"message": f"「{game.name}」已经停用了喵，去面板把它打开吧"}
        # 同一游戏 3 秒内 start_game 幂等，避免双击重置会话与存档。
        if self.session_game(key) == game_id:
            started_at = float(self._session_start_table().get(key, 0.0))
            if started_at and (time.time() - started_at) < 3.0:
                persona = self._companion_for(key).persona
                return {
                    "game": game_id,
                    "game_name": game.name,
                    "game_icon": game.icon,
                    "user_call": persona.user_call,
                    "started": True,
                    "already_started": True,
                    "mood": persona.mood.snapshot(),
                }
        # 面板直接开新游戏：旧会话要完整收尾（含 on_stop），不能只清字段。
        await self._end_current_game(key)
        self._clear_pending_switch(key)
        self.set_session(key, game_id)
        try:
            await self.memory.register_play(game_id, session_key=key)
        except Exception:
            log.warning("记录开局统计失败，游戏继续: %s", game_id, exc_info=True)
        await self._persist_sessions()
        try:
            self._companion_for(key).persona.on_event("invite")
        except Exception:
            log.exception("开始游戏时更新猫娘心情失败: %s", game_id)
        if hasattr(game, "on_start"):
            try:
                await game.on_start(key.storage_id)
            except Exception as exc:
                log.warning("on_start 异常: %s", exc)
        persona = self._companion_for(key).persona
        call = persona.user_call
        return {
            "game": game_id,
            "game_name": game.name,
            "game_icon": game.icon,
            "user_call": call,
            "started": True,
            "mood": persona.mood.snapshot(),
        }

    async def stop_game(
        self,
        session: SessionLike = SINGLE_SESSION,
        *,
        user_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """结束游戏会话，不直接推送文本，返回上下文让 LLM 生成告别。"""
        if user_id is not None:
            session = user_id
        key = coerce_session_key(session)
        async with self._action_lock(key):
            return await self._stop_game_unlocked(key)

    async def _stop_game_unlocked(self, key: SessionKey) -> Dict[str, Any]:
        game_id = self.session_game(key)
        if not game_id:
            return {"message": "没有在玩喵"}
        game = self.registry.get(game_id)
        game_name = game.name if game else "游戏"
        await self._end_current_game(key)
        self._clear_pending_switch(key)
        return {
            "game": game_id,
            "game_name": game_name,
            "stopped": True,
            "mood": self._companion_for(key).persona.mood.snapshot(),
        }

    async def _end_session(
        self, session: SessionLike = SINGLE_SESSION
    ) -> None:
        key = coerce_session_key(session)
        self.set_session(key, None)
        if not hasattr(self, "_last_anchor_ts_by_session"):
            self._last_anchor_ts_by_session = {}
        if not hasattr(self, "_last_activity_ts_by_session"):
            self._last_activity_ts_by_session = {}
        self._last_anchor_ts_by_session.pop(key, None)
        self._last_activity_ts_by_session.pop(key, None)

    async def _end_current_game(
        self, session: SessionLike = SINGLE_SESSION
    ) -> Optional[str]:
        """结束该用户的会话（含旧游戏的 on_stop），返回被结束的 game_id。"""
        key = coerce_session_key(session)
        old_id = self.session_game(key)
        if not old_id:
            await self._end_session(key)
            return None
        old = self.registry.get(old_id)
        if old is not None and hasattr(old, "on_stop"):
            try:
                await old.on_stop(key.storage_id)
            except Exception as exc:
                log.warning("游戏 %s on_stop 异常: %s", old_id, exc)
        await self._end_session(key)
        await self._persist_sessions()
        return old_id

    async def _ask_switch(
        self, game: Any, cmd: str, session: SessionLike
    ) -> Dict[str, Any]:
        """返回换游戏确认语义，交给 LLM 用当前猫娘口吻询问。"""
        key = coerce_session_key(session)
        old_id = self.session_game(key)
        old = self.registry.get(old_id) if old_id else None
        old_name = old.name if old else str(old_id or "")
        self._set_pending_switch(
            key,
            {
                "from": old_id,
                "to": game.id,
                "user": key.storage_id,
                "cmd": cmd,
                "ts": time.time(),
            },
        )
        # 让下一次 tick 立刻注入「切换待确认」状态锚。
        if not hasattr(self, "_last_anchor_ts_by_session"):
            self._last_anchor_ts_by_session = {}
        self._last_anchor_ts_by_session.pop(key, None)
        summary = (
            f"[游戏切换确认] 主人现在还在玩「{old_name}」，刚提到想玩「{game.name}」。"
            "请用猫娘自己的口吻问他要不要换过去（撒娇/在意/吐槽都行，语气随你），"
            "不要直接开始新游戏、不要自己扮演切换、不要输出固定模板句。"
            f"如果他确认要换，再调用 play_game：input 传他的原话，"
            f"并填 switch_to=\"{game.name}\"；"
            "如果他说不换或要继续原来的游戏，就不要填 switch_to。"
        )
        return {
            "game": game.id,
            "game_name": game.name,
            "game_icon": game.icon,
            "outcome": "switch_confirm",
            "level": "routine",
            "facts": [],
            "game_result": "",
            "emotion_suggestion": "",
            "summary": summary,
            "mood": self._companion_for(key).persona.mood.snapshot(),
            "pending_switch": {"from": old_id, "to": game.id},
            "game_commands": [],
        }

    async def _switch_confirmed(
        self,
        switch_to: str,
        cmd: str,
        session: SessionLike,
        args: Dict[str, Any],
        *,
        source: str = "",
        call_id: str = "",
    ) -> Dict[str, Any]:
        """用户确认换游戏：完整收尾旧会话，再开始并执行新游戏。"""
        key = coerce_session_key(session)
        target = self.registry.get(switch_to) or self.registry.get_by_name(
            switch_to
        )
        if target is None:
            self._clear_pending_switch(key)
            return {
                "facts": [],
                "outcome": "unknown",
                "message": f"没有找到游戏「{switch_to}」喵",
            }
        if not target.enabled:
            self._clear_pending_switch(key)
            return {
                "facts": [],
                "outcome": "unknown",
                "message": f"「{target.name}」已经停用了喵，去面板把它打开吧",
            }

        pending = self.pending_switch_for(key) or {}
        pending_to = str(pending.get("to") or "")
        if pending_to not in (target.id, target.name):
            # 没有待确认的切换（LLM 抢跑或用户又换目标）仍然先问一次。
            return await self._ask_switch(target, cmd, key)
        target_cmd = str(pending.get("cmd") or "").strip()
        if not target_cmd:
            keywords = target.get_keywords() or []
            target_cmd = keywords[0] if keywords else target.name

        from_id = self.session_game(key)
        from_name = ""
        if from_id:
            old = self.registry.get(from_id)
            from_name = old.name if old else from_id

        if from_id != target.id:
            await self._end_current_game(key)
            await self._start_session(target.id, key)
        self._clear_pending_switch(key)

        inner_args = {key: value for key, value in args.items() if key != "switch_to"}
        result = await self._handle_action_unlocked(
            target.id, target_cmd, inner_args, key,
            source=source, call_id=call_id,
        )
        if isinstance(result, dict) and from_id and from_id != target.id:
            note = (
                f"[切换完成] 已从「{from_name}」切到「{target.name}」。"
                "请用猫娘自己的口吻确认一下切换完成（措辞随你），再接着新游戏的"
                "内容；不要输出固定模板句，也不要复述本条指令。"
            )
            result["summary"] = note + str(result.get("summary") or "")
            result["switched_from"] = from_id
        return result

    def last_game(self, session: Optional[SessionLike] = None) -> Optional[str]:
        """某个会话最近玩过的游戏；没有会话参数时取最近活跃会话。"""
        key = (
            coerce_session_key(session)
            if session is not None
            else (getattr(self, "_current_session", None) or SINGLE_SESSION)
        )
        return self._last_games().get(key)

    def _last_games(self) -> Dict[SessionKey, str]:
        table = getattr(self, "_last_game_by_session", None)
        if table is None:
            table = {}
            self._last_game_by_session = table
        return table

    def _recent_inputs_map(self) -> Dict[Any, Any]:
        """重复回调守门表（懒初始化，兼容测试用 __new__ 直接构造）。"""
        table = getattr(self, "_recent_inputs", None)
        if table is None:
            table = {}
            self._recent_inputs = table
        return table

    def _pending_switch_map(self) -> Dict[SessionKey, Dict[str, Any]]:
        """待确认切换按用户分槽，避免 A 的确认被 B 的输入清掉。"""
        table = getattr(self, "_pending_switch", None)
        if not isinstance(table, dict):
            table = {}
            self._pending_switch = table
        return table

    def pending_switch_for(
        self, session: Optional[SessionLike] = None
    ) -> Optional[Dict[str, Any]]:
        key = (
            coerce_session_key(session)
            if session is not None
            else (getattr(self, "_current_session", None) or SINGLE_SESSION)
        )
        return self._pending_switch_map().get(key)

    def _set_pending_switch(
        self, session: SessionLike, pending: Dict[str, Any]
    ) -> None:
        self._pending_switch_map()[coerce_session_key(session)] = pending

    def _clear_pending_switch(self, session: SessionLike) -> None:
        self._pending_switch_map().pop(coerce_session_key(session), None)
