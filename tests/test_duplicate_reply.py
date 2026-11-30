"""重复回调守门测试：同会话同游戏同输入在短窗口内只执行一次。"""
from __future__ import annotations

import asyncio
import time

from plugin.plugins.neko_arcade.core.brain import (
    DUP_INPUT_WINDOW,
    NO_PROGRESS_OUTCOMES,
    GameBrain,
)
from plugin.plugins.neko_arcade.core.session import (
    SINGLE_SESSION,
    SessionKey,
    host_call_meta,
)


class _FakeMood:
    def snapshot(self):
        return {"mood": "calm"}

    def style(self):
        return "calm"


class _FakePersona:
    def __init__(self):
        self.mood = _FakeMood()

    def on_event(self, kind):
        pass

    def polish(self, text):
        return text


class _FakeMemory:
    async def register_play(self, *a, **k):
        pass

    def record(self, gid, outcome, facts, msg):
        pass

    async def bump_stat(self, *a, **k):
        pass


class _FakeProactive:
    def on_result(self, outcome):
        pass


class _FakeEmotion:
    async def render(self, *a, **k):
        return ("", "routine")


class _FakePush:
    def __init__(self):
        self.texts = []

    async def text(self, text, **kw):
        self.texts.append(text)


class _RecorderGame:
    """每次 handle_action 计一次，返回脚本给定的 outcome。"""

    id = "boardgame"
    name = "棋类对弈"
    icon = "♟️"
    enabled = True

    def __init__(self, outcome: str = "illegal", *, repeatable: bool = True,
                 game_id: str = "boardgame", name: str = "棋类对弈"):
        self.outcome = outcome
        self.repeatable = repeatable
        self.id = game_id
        self.name = name
        self.calls = []

    def get_keywords(self):
        return [self.name]

    def get_emotion_templates(self):
        return {}

    def classify_event(self, outcome, facts):
        return "routine"

    def wants_card(self, outcome, facts):
        return False

    def is_repeatable(self, outcome, cmd, args=None):
        return self.repeatable

    async def on_milestone(self, outcome, facts, memory):
        pass

    async def handle_action(self, uid, cmd, args=None):
        self.calls.append(cmd)
        return {"facts": [], "outcome": self.outcome, "message": "有子了喵"}


class _FakeRegistry:
    def __init__(self, game):
        self.game = game

    def get(self, gid):
        return self.game if gid == self.game.id else None

    async def get_help(self, gid):
        return {"commands": []}


def _make_brain(game, current="boardgame"):
    brain = GameBrain.__new__(GameBrain)
    brain.registry = _FakeRegistry(game)
    brain.persona = _FakePersona()
    brain.memory = _FakeMemory()
    brain.proactive = _FakeProactive()
    brain.emotion = _FakeEmotion()
    brain.push = _FakePush()
    brain.tts = None
    brain.img = None
    brain.cfg = {}
    brain.plugin = None
    brain.cfg_mgr = None
    brain._current_game = current
    brain._current_user = "default"
    brain._session_start = 0.0
    brain._last_anchor_ts = 0.0
    brain._last_invite = {}
    brain._help_rend = None
    brain._persona_raw = None
    brain._pending_switch = {}
    return brain


def test_repeated_non_progress_input_is_ignored():
    """同一条输入 + 上次没推进状态 + 窗口内 → 不再执行、不再推送。"""
    async def run():
        game = _RecorderGame(outcome="illegal")
        brain = _make_brain(game)

        first = await brain.handle_action("boardgame", "我下在J9吧")
        assert game.calls == ["我下在J9吧"], "第一次必须真执行"
        assert first.get("outcome") == "illegal"
        assert brain.push.texts == ["有子了喵"], "第一次要推送提示"

        second = await brain.handle_action("boardgame", "我下在J9吧")
        assert second.get("duplicate") is True
        assert game.calls == ["我下在J9吧"], "重复回调不得再执行一次"
        assert brain.push.texts == ["有子了喵"], "重复回调不得再推第二条（双重回复）"

    asyncio.run(run())


def test_progress_input_twice_still_runs():
    """推进了状态的输入（连点「抛竿」）不受守门影响。"""
    async def run():
        game = _RecorderGame(outcome="done")
        brain = _make_brain(game)

        await brain.handle_action("boardgame", "抛竿")
        await brain.handle_action("boardgame", "抛竿")
        assert game.calls == ["抛竿", "抛竿"], "正常推进的重复输入必须照常执行"
        assert len(brain.push.texts) == 2

    asyncio.run(run())


def test_window_expiry_allows_retry():
    """超出窗口后同一条输入重来一次仍会被执行（用户真的又试了一次）。"""
    async def run():
        game = _RecorderGame(outcome="illegal")
        brain = _make_brain(game)

        await brain.handle_action("boardgame", "我下在J9吧")
        # 把时间戳推到窗口外
        brain._recent_inputs[(SINGLE_SESSION, "boardgame", "我下在J9吧")] = (
            0.0, "illegal")
        await brain.handle_action("boardgame", "我下在J9吧")
        assert game.calls == ["我下在J9吧", "我下在J9吧"]
        assert DUP_INPUT_WINDOW > 0
        assert "illegal" in NO_PROGRESS_OUTCOMES

    asyncio.run(run())


def test_other_input_not_affected():
    """不同输入互不干扰。"""
    async def run():
        game = _RecorderGame(outcome="illegal")
        brain = _make_brain(game)

        await brain.handle_action("boardgame", "我下在J9吧")
        await brain.handle_action("boardgame", "我下在H8吧")
        assert game.calls == ["我下在J9吧", "我下在H8吧"]

    asyncio.run(run())


def test_same_input_for_different_users_is_not_deduplicated():
    async def run():
        game = _RecorderGame(outcome="illegal")
        brain = _make_brain(game)

        await brain.handle_action("boardgame", "我下在J9吧", user_id="alice")
        await brain.handle_action("boardgame", "我下在J9吧", user_id="bob")
        assert game.calls == ["我下在J9吧", "我下在J9吧"], (
            "不同用户的相同输入不能当成同一个重复回调"
        )

    asyncio.run(run())


def test_same_input_for_different_channels_is_not_deduplicated():
    async def run():
        game = _RecorderGame(outcome="illegal")
        brain = _make_brain(game)

        await brain.handle_action(
            "boardgame", "我下在J9吧", session=SessionKey("qq", "alice"))
        await brain.handle_action(
            "boardgame", "我下在J9吧", session=SessionKey("web", "alice"))
        assert game.calls == ["我下在J9吧", "我下在J9吧"]

    asyncio.run(run())


def test_progress_duplicate_from_another_source_is_ignored():
    """任务评估 entry 与对话 LLM tool 同时送进同一句 → 只执行一次。"""
    async def run():
        game = _RecorderGame(outcome="done")
        brain = _make_brain(game)

        first = await brain.handle_action(
            "boardgame", "抛竿", source="host_task")
        second = await brain.handle_action(
            "boardgame", "抛竿", source="llm_tool")

        assert first.get("outcome") == "done"
        assert second.get("duplicate") is True
        assert second.get("duplicate_reason") == "cross_source"
        assert game.calls == ["抛竿"], "双入口重复派发不得再执行一次"
        assert len(brain.push.texts) == 1, "不得再推第二条"

    asyncio.run(run())


def test_progress_repeat_from_same_source_still_runs():
    """同一入口连点「抛竿」是正常操作，不能被跨来源守门误伤。"""
    async def run():
        game = _RecorderGame(outcome="done")
        brain = _make_brain(game)

        await brain.handle_action("boardgame", "抛竿", source="llm_tool")
        await brain.handle_action("boardgame", "抛竿", source="llm_tool")

        assert game.calls == ["抛竿", "抛竿"]
        assert len(brain.push.texts) == 2

    asyncio.run(run())


def test_same_host_call_id_replay_is_ignored():
    """同一个 host call_id 被重放（即使上次成功推进）也只执行一次。"""
    async def run():
        game = _RecorderGame(outcome="done")
        brain = _make_brain(game)

        await brain.handle_action(
            "boardgame", "抛竿", source="llm_tool", call_id="call-1")
        second = await brain.handle_action(
            "boardgame", "抛竿", source="llm_tool", call_id="call-1")

        assert second.get("duplicate") is True
        assert second.get("duplicate_reason") == "same_call"
        assert game.calls == ["抛竿"]

    asyncio.run(run())


def test_session_start_replay_is_ignored():
    """重复的开局指令在会话仍在进行时不再执行。"""
    async def run():
        game = _RecorderGame(outcome="done")
        brain = _make_brain(game)
        brain._recent_inputs = {
            (SINGLE_SESSION, "boardgame", "下棋"): {
                "ts": time.time(),
                "outcome": "done",
                "started": True,
                "source": "direct",
                "call_id": "",
                "repeatable": True,
            }
        }

        result = await brain.handle_action("boardgame", "下棋")

        assert result.get("duplicate") is True
        assert result.get("duplicate_reason") == "session_start"
        assert game.calls == []

    asyncio.run(run())


def test_one_shot_tarot_duplicate_is_ignored():
    """塔罗抽牌成功后再来同一条输入，不得再抽第二张。"""
    async def run():
        game = _RecorderGame(
            outcome="tarot", repeatable=False,
            game_id="tarot", name="塔罗牌",
        )
        brain = _make_brain(game, current="tarot")

        first = await brain.handle_action("tarot", "塔罗牌")
        second = await brain.handle_action("tarot", "塔罗牌")

        assert first.get("outcome") == "tarot"
        assert second.get("duplicate") is True
        assert second.get("duplicate_reason") == "one_shot"
        assert game.calls == ["塔罗牌"], "一次抽牌请求只能抽一张"
        assert len(brain.push.texts) == 1

    asyncio.run(run())


def test_host_call_meta_distinguishes_entrypoints():
    assert host_call_meta({}) == ("direct", "")
    assert host_call_meta({"_ctx": {}}) == ("direct", "")
    assert host_call_meta(
        {"_ctx": {"host_reply": {"call_id": "c1"}}}
    ) == ("llm_tool", "c1")
    assert host_call_meta(
        {"_ctx": {"host_reply": {"request_id": "r1"}}}
    ) == ("llm_tool", "r1")
    assert host_call_meta(
        {"_ctx": {"run_id": "u1"}}
    ) == ("host_ui", "u1")
    assert host_call_meta(
        {"_ctx": {"conversation_id": "conv",
                  "latest_user_request": "塔罗牌"}}
    ) == ("host_task", "")


def test_tarot_marks_single_draw_and_spread_non_repeatable():
    """塔罗的抽牌/牌阵是一次性动作；换主题仍可重复。"""
    from plugin.plugins.neko_arcade.games.tarot.game import TarotGame

    game = object.__new__(TarotGame)
    assert game.is_repeatable("tarot", "塔罗牌") is False
    assert game.is_repeatable("divine", "占卜") is False
    assert game.is_repeatable("theme", "塔罗主题 bili") is True
    assert game.is_repeatable("help", "塔罗牌帮助") is True
