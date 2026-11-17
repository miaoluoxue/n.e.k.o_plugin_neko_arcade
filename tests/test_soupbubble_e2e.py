"""海龟汤真实流程：经 ``handle_action`` 驱动 LLM 裁判与持久化会话。"""

from __future__ import annotations

import asyncio
import copy
import time
from unittest.mock import AsyncMock

from plugin.plugins.neko_arcade.games.soupbubble.game import SoupBubbleGame


class StubStore:
    def __init__(self) -> None:
        self.data = {}


class StubPlugin:
    def __init__(self) -> None:
        self.store = StubStore()

    async def store_get_user(self, gid, uid, default=None):
        return copy.deepcopy(self.store.data.get((gid, uid), default))

    async def store_save_user(self, gid, uid, data):
        self.store.data[(gid, uid)] = copy.deepcopy(data)


def _game() -> SoupBubbleGame:
    game = SoupBubbleGame(StubPlugin())
    game._config = {
        "puzzle_source": "local",
        "game_timeout": 600,
        "nudge_after": 300,
        "prompts": {
            "judge_system": "只判断问题",
            "guess_system": "只判断猜测",
            "nudge": "温和提醒",
            "reveal": "自然揭晓",
        },
    }
    return game


def test_question_guess_status_and_user_isolation() -> None:
    async def run():
        game = _game()
        game.call_llm = AsyncMock(
            side_effect=[
                '{"answer":"是","hint":"注意时间"}',
                '{"correct":false,"comment":"方向不对"}',
                None,
                '{"correct":true,"comment":"完全正确"}',
            ]
        )

        idle = await game.handle_action("alice", "提问 有人来过吗")
        assert idle["outcome"] == "idle"

        started = await game.handle_action("alice", "海龟汤 悬疑")
        assert started["outcome"] == "start"
        assert "悬疑" not in started["message"]
        again = await game.handle_action("alice", "海龟汤")
        assert again["outcome"] == "remind"

        question = await game.handle_action("alice", "提问 有人来过吗")
        assert question["outcome"] == "question"
        assert question["facts"][0]["answer"] == "是"
        assert question["facts"][0]["hint"] == "注意时间"

        wrong = await game.handle_action("alice", "猜汤底 是鬼魂作祟")
        assert wrong["outcome"] == "guess_wrong"
        assert "方向不对" in wrong["message"]

        failed = await game.handle_action("alice", "猜底 另一个答案")
        assert failed["outcome"] == "judge_fail"

        status = await game.handle_action("alice", "状态")
        assert status["outcome"] == "status"
        assert "有人来过吗" in status["message"]
        assert "方向不对" not in status["message"]

        won = await game.handle_action("alice", "猜汤底 正确汤底")
        assert won["outcome"] == "big_win"
        assert won["facts"][1] == {"kind": "stats", "played": 1, "solved": 1}
        assert game.classify_event(won["outcome"], won["facts"]) == "highlight"
        assert game.wants_card(won["outcome"], won["facts"]) is True
        assert game.format_fact_for_card(won["facts"][0])[0] == "🎉 猜对汤底！"

        bob = await game.handle_action("bob", "状态")
        assert bob["outcome"] == "status"
        assert "已玩 0 局" in bob["message"]
        assert "current" not in bob

        game.plugin.store.data.clear()
        alice_status = await game.get_status("alice")
        assert alice_status == {
            "state": "idle",
            "difficulty": "",
            "solved": 0,
            "played": 0,
        }

    asyncio.run(run())


def test_reveal_tick_nudge_timeout_and_persistence() -> None:
    async def run():
        game = _game()
        game.call_llm = AsyncMock(
            side_effect=["再想想，要不要公布答案？", "这锅汤的答案揭晓啦。"]
        )
        started = await game.handle_action("alice", "来一锅")
        assert started["outcome"] == "start"

        session = await game._load_session("alice")
        session["last_activity_at"] = time.time() - 301
        await game._save_session("alice", session)
        nudge = await game.on_tick("alice")
        assert nudge == "再想想，要不要公布答案？"
        assert await game.on_tick("alice") is None

        session = await game._load_session("alice")
        session["last_activity_at"] = time.time() - 601
        await game._save_session("alice", session)
        reveal = await game.on_tick("alice")
        assert reveal == "这锅汤的答案揭晓啦。"
        assert (await game._load_session("alice"))["state"] == "ended"

        started = await game.handle_action("alice", "开始海龟汤 跳过")
        assert started["outcome"] == "start"
        revealed = await game.handle_action("alice", "不猜了")
        assert revealed["outcome"] == "reveal"
        assert game.classify_event("reveal", revealed["facts"]) == "lowlight"

    asyncio.run(run())


def test_validation_help_and_local_llm_json_parsing(monkeypatch) -> None:
    async def run(monkeypatch):
        game = _game()
        started = await game.handle_action("alice", "海龟汤 悬疑")
        assert started["outcome"] == "start"

        assert (await game.handle_action("alice", "提问"))["outcome"] == "remind"
        assert (await game.handle_action("alice", "提问 短"))["outcome"] == "remind"
        assert (
            await game.handle_action("alice", f"提问 {'很' * 201}")
        )["outcome"] == "remind"
        assert (await game.handle_action("alice", "猜汤底"))["outcome"] == "remind"
        assert (await game.handle_action("alice", "猜底 短"))["outcome"] == "remind"
        assert (
            await game.handle_action("alice", f"猜底 {'长' * 501}")
        )["outcome"] == "remind"
        assert (await game.handle_action("alice", "随便聊聊"))["outcome"] == "remind"

        game.call_llm = AsyncMock(return_value="答案是 不是，因为时间不对")
        answer = await game.handle_action("alice", "是不是有人提前离开？")
        assert answer["outcome"] == "question"
        assert answer["facts"][0]["answer"] == "不是"

        monkeypatch.setattr(game, "_generate_puzzle", AsyncMock(return_value=None))
        ended = await game.handle_action("alice", "结束")
        assert ended["outcome"] == "reveal"
        unavailable = await game.handle_action("alice", "海龟汤")
        assert unavailable["outcome"] == "no_llm"

        assert SoupBubbleGame._parse_json("{not json}") is None
        assert SoupBubbleGame._parse_json("前缀 {\"ok\": true} 后缀") == {"ok": True}
        assert SoupBubbleGame._parse_answer("完全无关") == ("无关", "")
        assert SoupBubbleGame._category("开始海龟汤 超长" + "类" * 31) == ""
        assert SoupBubbleGame._looks_like_question("为什么灯灭了") is True
        assert SoupBubbleGame._looks_like_question("继续推理") is False

    asyncio.run(run(monkeypatch))
