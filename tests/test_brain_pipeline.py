"""GameBrain 输出编排回归：高光结果卡与邀请冷却提示。"""

from __future__ import annotations

import asyncio
import time

from plugin.plugins.neko_arcade.core.brain import GameBrain
from plugin.plugins.neko_arcade.core.session import SINGLE_SESSION


class _Mood:
    def snapshot(self):
        return {"mood": "happy"}

    def style(self):
        return "happy"

    def primary(self):
        return "happy"

    def decay_all(self):
        pass


class _Persona:
    def __init__(self) -> None:
        self.mood = _Mood()
        self.user_call = "主人"
        self.events = []

    def on_event(self, event):
        self.events.append(event)

    def polish(self, text):
        return text

    def snapshot(self):
        return {"name": "YUI"}


class _Companion:
    def __init__(self) -> None:
        self.persona = _Persona()

    async def speak(self, *_args, **_kwargs):
        return ""


class _Memory:
    def __init__(self) -> None:
        self.records = []

    def record(self, *args, **kwargs):
        self.records.append((args, kwargs))

    async def register_play(self, *_args, **_kwargs):
        return None

    async def save_sessions(self, _sessions):
        return True

    def scoped(self, _session):
        return {}

    async def snapshot(self, **_kwargs):
        return {}


class _Proactive:
    def on_result(self, _outcome):
        pass

    def tick(self):
        pass

    def snapshot(self):
        return {}


class _Emotion:
    async def render(self, *_args, **_kwargs):
        return "赢啦喵", "highlight"


class _Push:
    def __init__(self) -> None:
        self.texts = []
        self.images = []

    async def text(self, text, **_kwargs):
        self.texts.append(text)

    async def text_with_image(self, text, image, mime="image/png", **_kwargs):
        self.images.append((text, image, mime))


class _Image:
    async def render_card(self, *_args, **_kwargs):
        return b"highlight-card"


class _Game:
    id = "demo"
    name = "示例游戏"
    icon = "🎮"
    description = "测试用游戏"
    enabled = True

    def __init__(self) -> None:
        self._help = {"commands": [["开始", "开始游戏"], ["状态", "查看状态"]]}
        self._keywords = ["开局", "示例游戏"]

    def get_keywords(self):
        return self._keywords

    def get_emotion_templates(self):
        return {}

    def classify_event(self, _outcome, _facts):
        return "highlight"

    def wants_card(self, _outcome, _facts):
        return True

    def format_fact_for_card(self, fact):
        return (fact.get("text", ""), "legendary")

    async def on_start(self, _uid):
        return None

    async def on_milestone(self, *_args):
        return None

    async def handle_action(self, _uid, _cmd, _args=None):
        return {
            "message": "击败妖王，获得秘宝。",
            "outcome": "boss_win",
            "facts": [{"kind": "boss_win", "text": "击败妖王", "rarity": "legendary"}],
        }


class _Registry:
    def __init__(self, game: _Game) -> None:
        self.game = game
        self.games = [game]

    def get(self, game_id):
        return self.game if game_id == self.game.id else None

    async def get_help(self, _game_id):
        return self.game._help


def _brain(game: _Game) -> GameBrain:
    brain = GameBrain.__new__(GameBrain)
    companion = _Companion()
    brain.registry = _Registry(game)
    brain.persona = companion.persona
    brain._companions = {SINGLE_SESSION: companion}
    brain.companion = companion
    brain.memory = _Memory()
    brain._proactive_by_session = {SINGLE_SESSION: _Proactive()}
    brain.emotion = _Emotion()
    brain.push = _Push()
    brain.tts = None
    brain.img = _Image()
    brain.cfg = {}
    brain.plugin = None
    brain.cfg_mgr = None
    brain._llm_provider = None
    brain._sessions = {}
    brain._session_start_by_key = {}
    brain._current_session = None
    brain._session_start = 0.0
    brain._sessions_dirty = False
    brain._last_persist_failed = False
    brain._last_invite = {}
    brain._recent_inputs = {}
    brain._action_locks = {}
    brain._last_anchor_ts_by_session = {}
    brain._last_activity_ts_by_session = {}
    brain._last_game_by_session = {}
    brain._pending_switch = {}
    brain._anchor_interval = 20.0
    brain._switch_confirm_ttl = 180.0
    brain._background_active_window = 900.0
    brain._help_rend = None
    return brain


def test_highlight_card_is_pushed_after_result_text() -> None:
    async def run():
        brain = _brain(_Game())
        result = await brain.handle_action("demo", "讨伐")
        assert brain.push.texts == ["击败妖王，获得秘宝。"]
        assert brain.push.images == [("", b"highlight-card", "image/png")]
        assert result["card_image"] is True

    asyncio.run(run())


def test_invite_cooldown_uses_current_game_start_keyword() -> None:
    async def run():
        game = _Game()
        brain = _brain(game)
        brain._last_invite[(SINGLE_SESSION, game.id)] = time.time()
        result = await brain.handle_action("demo", "")
        assert "修仙" not in brain.push.texts[-1]
        assert "钓鱼" not in brain.push.texts[-1]
        assert "示例游戏" in brain.push.texts[-1]
        assert "开局" in brain.push.texts[-1]
        assert result["invitation"] is True

    asyncio.run(run())


def test_split_tick_keeps_llm_narration_outside_action_lock() -> None:
    class _SplitGame(_Game):
        tick_split = True
        background_tick = False

        def __init__(self) -> None:
            super().__init__()
            self.seen = []
            self.action_lock = None

        async def on_tick_state(self, _uid):
            self.seen.append(("state", self.action_lock.locked()))
            return {"event": "nudge"}

        async def on_tick_narrate(self, _uid, payload):
            self.seen.append(("narrate", self.action_lock.locked()))
            return f"提醒:{payload['event']}"

    async def run():
        game = _SplitGame()
        brain = _brain(game)
        brain.set_session(SINGLE_SESSION, game.id)
        brain._sessions_dirty = False
        brain._last_anchor_ts_by_session[SINGLE_SESSION] = time.time()
        game.action_lock = brain._action_lock(SINGLE_SESSION)

        await brain.tick()
        assert game.seen == [("state", True), ("narrate", False)]
        assert brain.push.texts[-1] == "提醒:nudge"

    asyncio.run(run())
