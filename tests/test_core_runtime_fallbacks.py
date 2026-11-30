"""宿主接入关键降级路径：情感、运行时、注册表、帮助图和卸载。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from plugin.plugins.neko_arcade.core import runtime as runtime_module
from plugin.plugins.neko_arcade.core.brain_help import BrainHelpMixin
from plugin.plugins.neko_arcade.core.brain_sessions import BrainSessionMixin
from plugin.plugins.neko_arcade.core.contracts import GameAdapter
from plugin.plugins.neko_arcade.core.emotion import EmotionRenderer
from plugin.plugins.neko_arcade.core.registry import GameRegistry
from plugin.plugins.neko_arcade.core.runtime import ArcadeRuntime
from plugin.plugins.neko_arcade.core.session import SessionKey


class _LLM:
    def __init__(self, reply=""):
        self.reply = reply
        self.prompts = []

    async def call(self, prompt):
        self.prompts.append(prompt)
        return self.reply


def test_emotion_renderer_llm_templates_and_fact_fallbacks() -> None:
    async def run():
        llm = _LLM("赢麻了喵！")
        renderer = EmotionRenderer(llm, 10)
        facts = [{"kind": "boss", "name": "妖王", "rarity": "legendary"}]
        text, level = await renderer.render(
            "修仙",
            "boss_win",
            facts,
            {"name": "六月喵"},
            {"boss_rare": "击败{name}啦", "boss": "击败{name}"},
        )
        assert (text, level) == ("赢麻了喵！", "highlight")
        assert "六月喵" in llm.prompts[0]

        llm.reply = ""
        text, level = await renderer.render(
            "修仙",
            "boss_win",
            facts,
            {},
            {"boss_rare": ["击败{name}啦"]},
        )
        assert (text, level) == ("击败妖王啦", "highlight")

        text, level = await renderer.render(
            "钓鱼",
            "catch",
            [{"kind": "fish", "item": "鲤鱼", "text": "钓到{item}"}],
            {},
            {},
        )
        assert (text, level) == ("钓到鲤鱼", "routine")
        text, level = await renderer.render("棋类", "match_lose", [], {}, {})
        assert level == "lowlight"
        assert text
        text, level = await renderer.render(
            "棋类",
            "match",
            [{"kind": "score", "rarity": "epic", "value": 99}],
            {},
            {"score": ["得分{value}"], "event": ["通用{missing}"]},
        )
        assert (text, level) == ("得分99", "highlight")
        assert renderer._fill("{missing}", {}, quiet=True) == ""
        assert renderer._pick({}, "unknown")

    asyncio.run(run())


def test_session_cache_pruning_releases_only_idle_action_locks() -> None:
    class _Lock:
        def __init__(self, locked=False):
            self._locked = locked

        def locked(self):
            return self._locked

    class _Sessions(BrainSessionMixin):
        pass

    mixin = _Sessions()
    old = SessionKey("qq", "old")
    active = SessionKey("qq", "active")
    loop_marker = object()
    mixin._sessions = {active: "boardgame"}
    mixin._current_session = active
    mixin._session_start_by_key = {active: 100.0}
    mixin._last_activity_ts_by_session = {}
    mixin._last_anchor_ts_by_session = {}
    mixin._pending_switch = {}
    mixin._last_invite = {}
    mixin._recent_inputs = {}
    mixin._companions = {}
    mixin._proactive_by_session = {}
    mixin._last_game_by_session = {}
    mixin._session_cache_ttl = 10
    mixin._session_cache_max = 100
    mixin._action_locks = {
        (old, loop_marker): _Lock(),
        (active, loop_marker): _Lock(),
    }

    assert mixin._prune_session_caches(now=1000, force=True) == 1
    assert (old, loop_marker) not in mixin._action_locks
    assert (active, loop_marker) in mixin._action_locks

    busy = SessionKey("qq", "busy")
    mixin._action_locks[(busy, loop_marker)] = _Lock(locked=True)
    mixin._prune_session_caches(now=2000, force=True)
    assert (busy, loop_marker) in mixin._action_locks


class _Config:
    def __init__(self, game_id: str) -> None:
        self.config = {"id": game_id}
        self.help = {"commands": [["开始", "开始游戏"]]}
        self.emotion_templates = {"win": ["赢了喵"]}

    def get_keywords(self):
        return ["测试游戏"]


class _ConfigManager:
    def __init__(self) -> None:
        self.states = {}
        self.saved = []

    def load(self, _gid):
        return _Config("demo")

    def save(self, gid, cfg):
        self.saved.append((gid, cfg))

    def load_game_states(self):
        return dict(self.states)

    def save_game_states(self, states):
        self.states = dict(states)
        self.saved.append(("states", dict(states)))


class _DemoGame(GameAdapter):
    id = "demo"
    name = "测试游戏"
    description = "测试"

    def __init__(self, plugin):
        super().__init__(plugin)
        self.migrated = False

    def migrate_config(self, _config):
        self.migrated = True
        return True

    async def handle_action(self, user_id, cmd, args=None):
        return {"outcome": "ok", "message": cmd}

    async def get_status(self, user_id="default"):
        if self.id == "broken":
            raise RuntimeError("status failed")
        return {"ok": True}

    def support_panel(self):
        if self.id == "broken":
            raise RuntimeError("panel failed")
        return {"schemas": []}


class _BrokenGame(_DemoGame):
    id = "broken"
    name = "损坏游戏"


def test_registry_migrates_restores_state_and_isolates_failures() -> None:
    async def run():
        cfg = _ConfigManager()
        registry = GameRegistry(object(), cfg)
        game = _DemoGame(object())
        cfg.states = {"demo": False}
        registry.register(game)
        registry.register(_DemoGame(object()))
        assert game.migrated is True
        assert game.enabled is False
        assert game.get_keywords() == ["测试游戏"]
        assert registry.get_by_name("测试") is game
        assert registry.get_meta("missing") is None
        assert registry.get_panel("demo") == {"schemas": []}

        assert await registry.set_enabled("missing", True) is False
        assert await registry.set_enabled("demo", True) is True
        assert registry.is_enabled("demo") is True
        assert registry.enabled_ids() == ["demo"]
        assert registry.game_ids == ["demo"]
        assert registry.game_names() == "测试游戏"
        metas = registry.get_meta_list(with_help=True)
        assert metas[0]["help_commands"] == [["开始", "开始游戏"]]

        broken = _BrokenGame(object())
        registry.register(broken)
        statuses = await registry.get_statuses("u")
        assert statuses["demo"] == {"ok": True}
        assert "status failed" in statuses["broken"]["error"]
        assert registry.get_panel("broken") is None
        assert await registry.get_help("missing") is None
        assert await registry.get_help("demo") == {
            "commands": [["开始", "开始游戏"]],
            "text": "",
        }
        registry.unregister("missing")
        registry.unregister("broken")
        assert registry.get("broken") is None

    asyncio.run(run())


class _Push:
    def __init__(self) -> None:
        self.docs = []
        self.texts = []

    async def help_doc(self, title, image, text=None):
        self.docs.append((title, image, text))

    async def text(self, text):
        self.texts.append(text)


class _Bridge:
    def __init__(self, *, ready=True, fail=False, pages=None):
        self.ready = ready
        self.fail = fail
        self.pages = pages if pages is not None else [b"png-1", b"png-2"]

    async def help(self, *args, **kwargs):
        if self.fail:
            raise RuntimeError("bridge failed")
        return self.pages


class _Image:
    def __init__(self, *, html_pages=None, pil_pages=None, fail=False):
        self.html_pages = html_pages
        self.pil_pages = pil_pages
        self.fail = fail

    async def render_help_html(self, *_args):
        if self.fail:
            raise RuntimeError("browser failed")
        return self.html_pages

    async def render_help(self, *_args):
        return self.pil_pages


class _Registry:
    def __init__(self, game=None, bridge=None, help_data=None, fail=False):
        self.game = game
        self._render = bridge
        self.help_data = help_data or {}
        self.fail = fail

    def get(self, gid):
        return self.game if self.game and gid == self.game.id else None

    async def get_help(self, _gid):
        if self.fail:
            raise RuntimeError("help failed")
        return self.help_data


class _HelpBrain(BrainHelpMixin):
    def __init__(self, registry, *, image=None, config_manager=None) -> None:
        self.registry = registry
        self.plugin = SimpleNamespace(plugin_dir="", cache_path=lambda _name: "")
        self.img = image or _Image()
        self.push = _Push()
        self.cfg_mgr = config_manager
        self._help_rend = None


def test_brain_help_bridge_pagination_fallbacks_and_errors() -> None:
    async def run():
        game = SimpleNamespace(id="demo", name="测试游戏", get_keywords=lambda: ["测试"])
        raw = {"commands": [["开始", "开始游戏"]], "text": "玩法说明"}
        brain = _HelpBrain(_Registry(game, _Bridge(), raw))
        result = await brain.show_help("demo")
        assert result["image"] is True
        assert "共 2 页" in result["message"]
        assert len(brain.push.docs) == 1

        missing = await brain.show_help("missing")
        assert "没有找到游戏" in missing["message"]

        bridge_fail = _HelpBrain(
            _Registry(game, _Bridge(fail=True), raw),
            image=_Image(html_pages=[b"html"]),
        )
        result = await bridge_fail.show_help("demo")
        assert result["image"] is True
        assert bridge_fail.push.docs[0][1] == b"html"

        html_fail = _HelpBrain(
            _Registry(game, None, raw),
            image=_Image(fail=True, pil_pages=[b"pil"]),
        )
        result = await html_fail.show_help("demo")
        assert result["image"] is True
        assert html_fail.push.docs[0][1] == b"pil"

        text_only = _HelpBrain(
            _Registry(game, None, raw),
            image=_Image(html_pages=[], pil_pages=[]),
        )
        result = await text_only.show_help("demo")
        assert "开始：开始游戏" in result["message"]
        assert text_only.push.texts

        failed = _HelpBrain(_Registry(game, None, raw, fail=True))
        result = await failed.show_help("demo")
        assert "暂时打不开" in result["message"]

    asyncio.run(run())


class _RuntimeStore:
    def __init__(self) -> None:
        self.values = {}

    async def set(self, key, value):
        self.values[key] = value
        return SimpleNamespace(is_err=lambda: False)


class _RuntimePlugin:
    def __init__(self, data_dir, payload=None) -> None:
        self.plugin_dir = str(data_dir)
        self.store = _RuntimeStore()
        self.config = SimpleNamespace(dump=self._dump)
        self._payload = payload
        self.registered = []
        self.unregistered = []

    async def _dump(self):
        return self._payload or {
            "neko_arcade": {
                "llm_timeout": 4,
                "llm_main_provider": "mock",
                "llm_main_model": "demo",
                "asset_prefetch": True,
            }
        }

    def data_path(self, *parts):
        return None

    def cache_path(self, name):
        return self.plugin_dir + "/" + name

    def register_llm_tool(self, **kwargs):
        self.registered.append(kwargs)

    def unregister_llm_tool(self, name):
        self.unregistered.append(name)

    async def tool_send_photo(self, **_kwargs):
        return None


class _RuntimeBrain:
    instances = []

    def __init__(self, *args, **kwargs) -> None:
        self.args = args
        self.kwargs = kwargs
        self.companion_router = object()
        self.restored = False
        self.ticks = 0
        self.__class__.instances.append(self)

    async def restore_sessions(self):
        self.restored = True
        return 2

    async def tick(self):
        self.ticks += 1

    async def handle_action(self, game_id, cmd, args, user_id, *, source="", call_id=""):
        return {"game_id": game_id, "cmd": cmd, "args": args, "user_id": user_id}


def test_runtime_start_wire_services_dispatch_and_shutdown(tmp_path, monkeypatch) -> None:
    async def run():
        import plugin.plugins.neko_arcade.adapters.asset_store as asset_store

        class Assets:
            def __init__(self):
                self.prefetched = False
                self.stopped = False

            def start_prefetch(self):
                self.prefetched = True

            async def stop(self):
                self.stopped = True
                raise RuntimeError("stop failed")

        assets = Assets()
        monkeypatch.setattr(runtime_module, "GameBrain", _RuntimeBrain)
        monkeypatch.setattr(
            asset_store,
            "build_store_from_cfg",
            lambda *_args, **_kwargs: assets,
        )
        plugin = _RuntimePlugin(tmp_path)
        runtime = ArcadeRuntime(plugin)

        async def discover():
            return 7

        monkeypatch.setattr(runtime.registry, "discover", discover)
        monkeypatch.setattr(runtime.registry, "get", lambda _gid: None)
        assert runtime.capabilities()["data_dir"]
        assert runtime._code_dir() == str(tmp_path)
        assert runtime._help_cache_dir().endswith("help")
        assert await runtime.start() == 7
        assert runtime.assets is assets
        assert assets.prefetched is True
        assert runtime.brain.restored is True
        assert runtime.registry._render is runtime.render_bridge
        assert runtime.registry._llm_gateway is runtime.llm_gateway

        dispatched = await runtime.dispatch("fishing", "钓鱼", {"n": 1}, "u")
        assert dispatched["user_id"] == "u"
        await runtime.shutdown()
        assert assets.stopped is True
        assert runtime._tick_task is None

        runtime.brain = None
        assert await runtime.dispatch("fishing", "钓鱼", None, "u") == {"message": "大脑还没准备好喵"}

    asyncio.run(run())


def test_runtime_sanitizes_invalid_llm_limits_before_startup(tmp_path, monkeypatch) -> None:
    async def run():
        import plugin.plugins.neko_arcade.adapters.asset_store as asset_store

        monkeypatch.setattr(runtime_module, "GameBrain", _RuntimeBrain)
        monkeypatch.setattr(
            asset_store,
            "build_store_from_cfg",
            lambda *_args, **_kwargs: None,
        )
        plugin = _RuntimePlugin(tmp_path, payload={
            "neko_arcade": {
                "llm_timeout": "not-a-number",
                "llm_max_calls_per_minute": "many",
            }
        })
        runtime = ArcadeRuntime(plugin)

        async def discover():
            return 0

        monkeypatch.setattr(runtime.registry, "discover", discover)
        await runtime.start()
        assert runtime.llm._call_timeout == 30.0
        assert runtime.llm._throttle.max_calls == 15
        await runtime.shutdown()

    asyncio.run(run())


def test_runtime_host_capability_errors_are_contained(tmp_path, monkeypatch) -> None:
    async def run():
        plugin = _RuntimePlugin(tmp_path)

        def broken_cache(_name):
            raise OSError("cache unavailable")

        plugin.cache_path = broken_cache
        runtime = ArcadeRuntime(plugin)
        assert runtime._help_cache_dir() == ""

        class BadStore:
            async def set(self, *_args):
                raise RuntimeError("write failed")

        called = []
        monkeypatch.setattr(runtime_module.log, "warning", lambda *args: called.append(args))
        runtime._persist_llm_stats(BadStore(), {"calls": 1})
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert called

        class BadGame:
            id = "bad"

            async def on_unload(self):
                raise RuntimeError("unload failed")

        class BadAssets:
            async def stop(self):
                raise RuntimeError("assets failed")

        runtime.assets = BadAssets()
        runtime._tick_task = None
        runtime.registry = SimpleNamespace(games=[BadGame()])
        await runtime.shutdown()

        with pytest.raises(RuntimeError, match="token 统计写入返回 Err"):
            await runtime._write_llm_stats(_ErrStore(), {})

    asyncio.run(run())


class _ErrResult:
    def is_err(self):
        return True


class _ErrStore:
    async def set(self, *_args):
        return _ErrResult()
