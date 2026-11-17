"""统一 LLM 入口: 场景缓存 / 失败兜底 / 统计。"""
from __future__ import annotations

import asyncio
import logging
import sys
import types

from plugin.plugins.neko_arcade.adapters.llm_client import LLMClient, LLMProvider
from plugin.plugins.neko_arcade.core.llm_gateway import LLMGateway


class FakeProvider:
    def __init__(self, out="答\n案", fail=False) -> None:
        self.out = out
        self.fail = fail
        self.prompts: list = []

    async def call(self, prompt: str):
        self.prompts.append(prompt)
        if self.fail:
            raise RuntimeError("boom")
        return self.out


def _install_fake_httpx(monkeypatch, response):
    captured = {}

    class FakeAsyncClient:
        def __init__(self, **kwargs):
            captured["client_kwargs"] = kwargs

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return None

        async def post(self, url, *, headers, json):
            captured.update(url=url, headers=headers, json=json)
            return response

    monkeypatch.setitem(
        sys.modules,
        "httpx",
        types.SimpleNamespace(AsyncClient=FakeAsyncClient),
    )
    return captured


def test_gemini_key_uses_header_and_never_url(monkeypatch):
    class SuccessResponse:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return {"candidates": [{"content": {"parts": [{"text": "喵"}]}}]}

    captured = _install_fake_httpx(monkeypatch, SuccessResponse())
    secret = "gemini-secret-key"
    client = LLMClient(
        "gemini",
        "gemini-2.0-flash",
        api_key=secret,
        base_url="https://gemini.example/v1beta/models",
    )

    assert asyncio.run(client.call("你好")) == "喵"
    assert secret not in captured["url"]
    assert "?key=" not in captured["url"]
    assert captured["headers"]["x-goog-api-key"] == secret


def test_llm_failure_log_has_type_and_status_but_no_secret_or_url(
    monkeypatch, caplog
):
    class FailureResponse:
        status_code = 401

        def raise_for_status(self):
            exc = RuntimeError(
                "failed at https://secret-url.example/?key=gemini-secret-key")
            exc.response = types.SimpleNamespace(status_code=self.status_code)
            raise exc

    _install_fake_httpx(monkeypatch, FailureResponse())
    client = LLMClient(
        "gemini",
        "gemini-2.0-flash",
        api_key="gemini-secret-key",
        base_url="https://gemini.example/v1beta/models",
    )
    provider = LLMProvider(call_timeout=0.5)
    provider._client = client

    caplog.set_level(logging.WARNING, logger="neko_arcade.llm")
    assert asyncio.run(provider.call("你好")) is None
    logged = "\n".join(record.getMessage() for record in caplog.records)
    assert "RuntimeError" in logged
    assert "HTTP 401" in logged
    assert "gemini-secret-key" not in logged
    assert "secret-url.example" not in logged


def test_scene_caches_by_key_and_counts() -> None:
    gw = LLMGateway(FakeProvider("题面\n第二行"))
    a = asyncio.run(gw.scene("soup.puzzle", "出题", cache_key="soup:1", fallback="兜底"))
    b = asyncio.run(gw.scene("soup.puzzle", "出题", cache_key="soup:1", fallback="兜底"))
    assert a == b == "题面 第二行"
    assert gw.stats["soup.puzzle"]["calls"] == 1      # 第二次命中缓存
    assert gw.stats["soup.puzzle"]["cache"] == 1
    assert len(gw.provider.prompts) == 1


def test_scene_without_cache_key_always_calls() -> None:
    gw = LLMGateway(FakeProvider("x"))
    asyncio.run(gw.scene("soup.puzzle", "p", fallback="f"))
    asyncio.run(gw.scene("soup.puzzle", "p", fallback="f"))
    assert gw.stats["soup.puzzle"]["calls"] == 2


def test_scene_failure_returns_fallback_and_no_cache() -> None:
    gw = LLMGateway(FakeProvider(fail=True))
    out = asyncio.run(gw.scene("soup.puzzle", "p", cache_key="k", fallback="兜底喵"))
    assert out == "兜底喵"
    assert gw.stats["soup.puzzle"]["fail"] == 1
    assert gw.snapshot()["cache"] == 0                # 失败不进缓存


def test_gateway_without_provider_is_safe() -> None:
    gw = LLMGateway(None)
    assert asyncio.run(gw.scene("x", "p", fallback="f")) == "f"


def test_gateway_timeout_returns_fallback_without_leaking_error() -> None:
    class HangingProvider:
        async def call(self, _prompt):
            await asyncio.sleep(5)
            return "太晚了"

    gw = LLMGateway(HangingProvider(), call_timeout=0.01)
    out = asyncio.run(gw.scene("soup.puzzle", "出题", fallback="游戏原文兜底"))
    assert out == "游戏原文兜底"
    assert gw.stats["soup.puzzle"]["fail"] == 1


def test_provider_timeout_returns_none_for_template_fallback() -> None:
    class HangingClient:
        last_usage = None

        async def call(self, _prompt):
            await asyncio.sleep(5)
            return "太晚了"

    provider = LLMProvider(15, call_timeout=0.01)
    provider._client = HangingClient()
    assert asyncio.run(provider.call("说话")) is None


def test_provider_rate_limit_returns_none_without_calling_client() -> None:
    class CountingClient:
        last_usage = None

        def __init__(self):
            self.calls = 0

        async def call(self, _prompt):
            self.calls += 1
            return "答"

    client = CountingClient()
    provider = LLMProvider(1, call_timeout=0.1)
    provider._client = client

    async def run():
        return await provider.call("一"), await provider.call("二")

    assert asyncio.run(run()) == ("答", None)
    assert client.calls == 1


def test_game_call_llm_goes_through_gateway() -> None:
    """游戏侧 call_llm 必须走统一入口(场景标签 + 统计), 不再直连 provider。"""
    from plugin.plugins.neko_arcade.core.contracts import GameAdapter

    class Bare(GameAdapter):
        id = "demo"

        async def handle_action(self, user_id, cmd, args=None):
            return {}

    provider = FakeProvider("题面")
    gw = LLMGateway(provider)
    game = Bare(plugin=None)
    game.bind_services(llm=provider, llm_gateway=gw)
    out = asyncio.run(game.call_llm("出个题", scene="soup.puzzle"))
    assert out == "题面"
    assert gw.stats["soup.puzzle"]["calls"] == 1          # 统计归到 scene
    # 不传 scene 也有兜底标签, 不会漏统计
    asyncio.run(game.call_llm("随便写点"))
    assert gw.stats["demo.llm"]["calls"] == 1
