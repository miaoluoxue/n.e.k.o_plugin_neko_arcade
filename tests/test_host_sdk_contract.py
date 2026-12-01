"""宿主插件 SDK 存储契约：完整身份、包装解包与写入失败语义。"""

from __future__ import annotations

import asyncio
import importlib.util
import logging
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from plugin.sdk.plugin import NekoPluginBase as _SdkBase

ROOT = Path(__file__).resolve().parent.parent
try:
    # Market CI / neko-plugin check：优先使用宿主安装的源码别名。
    from plugin.plugins.neko_arcade import NekoArcadePlugin, SdkError
except (ImportError, AttributeError):
    # 本地独立跑：conftest 只建了包链和假 SDK，需要执行真实 __init__.py。
    _SPEC = importlib.util.spec_from_file_location(
        "plugin.plugins.neko_arcade.plugin_contract",
        ROOT / "__init__.py",
    )
    assert _SPEC is not None and _SPEC.loader is not None
    _MODULE = importlib.util.module_from_spec(_SPEC)
    sys.modules[_SPEC.name] = _MODULE
    _SPEC.loader.exec_module(_MODULE)
    NekoArcadePlugin = _MODULE.NekoArcadePlugin
    SdkError = _MODULE.SdkError

_REAL_SDK = getattr(_SdkBase, "__module__", "").startswith("plugin.sdk")


class FakeHostStore:
    def __init__(self) -> None:
        self.values = {}
        self.fail_write = False

    async def get(self, key):
        return self.values.get(key)

    async def set(self, key, value):
        if self.fail_write:
            return _Result(error=SdkError("write failed"))
        self.values[key] = value
        return _Result(value=value)


class _Result:
    def __init__(self, *, value=None, data=None, error=None) -> None:
        self.value = value
        self.data = data
        self._error = error

    def is_err(self) -> bool:
        return self._error is not None


def _plugin() -> NekoArcadePlugin:
    plugin = object.__new__(NekoArcadePlugin)
    plugin.store = FakeHostStore()
    return plugin


def test_storage_keeps_complete_session_id() -> None:
    async def run():
        plugin = _plugin()
        user_id = "v1:qq:user%3Awith%3Acolon:" + ("x" * 180)
        await plugin.store_save_user("fishing", user_id, {"coins": 7})

        expected_key = f"game_user_data:fishing:{user_id}"
        assert expected_key in plugin.store.values
        assert await plugin.store_get_user("fishing", user_id) == {"coins": 7}
        assert await plugin.store_get_user("fishing", user_id[:-1], "missing") == (
            "missing"
        )

    asyncio.run(run())


def test_storage_unwraps_value_data_and_err_fallbacks() -> None:
    assert NekoArcadePlugin.unwrap_result(None, default="fallback") == "fallback"
    assert NekoArcadePlugin.unwrap_result(
        _Result(value=0), default="fallback"
    ) == 0
    assert NekoArcadePlugin.unwrap_result(
        _Result(value=None, data={"legacy": True}), default="fallback"
    ) == {"legacy": True}
    assert NekoArcadePlugin.unwrap_result(
        _Result(error=SdkError("missing")), default="fallback"
    ) == "fallback"


def test_storage_write_error_raises_instead_of_silently_losing_data() -> None:
    async def run():
        plugin = _plugin()
        plugin.store.fail_write = True
        with pytest.raises(SdkError, match="玩家存档写入失败"):
            await plugin.store_save_user("xiuxian", "complete-session-id", {"exp": 1})

    asyncio.run(run())


def test_llm_key_is_not_reused_after_endpoint_changes() -> None:
    class _Cfg:
        def __init__(self):
            self.saved = None

        def load_main_config(self):
            return {
                "llm": {
                    "provider": "openai",
                    "model": "old-model",
                    "base_url": "https://old.example/v1",
                    "api_key_enc": "encrypted-old-key",
                }
            }

        def save_main_config(self, cfg):
            self.saved = cfg

    async def save(base_url: str, provider: str = "openai"):
        cfg = _Cfg()
        plugin = object.__new__(NekoArcadePlugin)
        plugin.logger = logging.getLogger("test")
        plugin.rt = SimpleNamespace(
            cfg_mgr=cfg,
            _wire_llm=lambda: None,
        )
        await plugin.entry_save_llm_config(config={
            "provider": provider,
            "model": "new-model",
            "base_url": base_url,
        })
        return cfg.saved["llm"]

    same = asyncio.run(save("https://old.example/v1/"))
    assert same["api_key_enc"] == "encrypted-old-key"

    changed_url = asyncio.run(save("https://new.example/v1"))
    assert "api_key_enc" not in changed_url

    changed_provider = asyncio.run(save(
        "https://old.example/v1", provider="gemini"
    ))
    assert "api_key_enc" not in changed_provider


def test_save_ui_settings_keeps_whitelisted_fields():
    class _Cfg:
        def __init__(self):
            self.saved = None
            self.cfg = {"ui": {"version": "classic", "motion": True}}

        def load_main_config(self):
            return dict(self.cfg)

        def save_main_config(self, cfg):
            self.saved = cfg

    async def run(payload):
        cfg = _Cfg()
        plugin = object.__new__(NekoArcadePlugin)
        plugin.logger = logging.getLogger("test")
        plugin.rt = SimpleNamespace(cfg_mgr=cfg)
        await plugin.entry_save_ui_settings(settings=payload)
        return cfg.saved["ui"]

    saved = asyncio.run(run({
        "version": "fresh", "theme": "dark", "motion": False,
        "density": "compact", "evil": "drop-me",
    }))
    assert saved == {
        "version": "fresh", "theme": "dark", "motion": False,
        "density": "compact",
    }
    assert "evil" not in saved


@pytest.mark.skipif(not _REAL_SDK, reason="本地使用 conftest 假 SDK；CI 真 SDK 才运行")
def test_real_sdk_instantiates_plugin_and_collects_public_entries(
    tmp_path, monkeypatch,
) -> None:
    from utils.storage.layout import (
        NEKO_STORAGE_ANCHOR_ROOT_ENV,
        NEKO_STORAGE_SELECTED_ROOT_ENV,
    )

    storage_root = tmp_path / "storage"
    monkeypatch.setenv(NEKO_STORAGE_SELECTED_ROOT_ENV, str(storage_root))
    monkeypatch.setenv(NEKO_STORAGE_ANCHOR_ROOT_ENV, str(storage_root))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg-data"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata"))

    # Import after redirecting platform storage so PluginContext cannot create
    # the host's real N.E.K.O plugin directory during the contract test.
    from plugin.core.context import PluginContext

    ctx = PluginContext(
        plugin_id="neko_arcade",
        config_path=ROOT / "plugin.toml",
        logger=logging.getLogger("test.neko_arcade.sdk"),
        status_queue=None,
    )
    plugin = NekoArcadePlugin(ctx)
    entries = plugin.collect_entries()
    expected = {
        "startup", "shutdown", "list_games", "play_game", "game_status",
        "save_llm_config", "get_arcade_state", "upload_photo",
        "save_ui_settings",
    }
    assert expected.issubset(entries)
    assert plugin.config_dir.exists()
