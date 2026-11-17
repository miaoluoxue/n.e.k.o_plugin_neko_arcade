"""宿主插件 SDK 存储契约：完整身份、包装解包与写入失败语义。"""

from __future__ import annotations

import asyncio
import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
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
