"""ImageRenderer 的真实 Pillow 输出测试。

这里直接解码生成的 PNG，验证尺寸和像素结果，而不是只断言辅助函数被调用。
HTML 浏览器通道用替身隔离，测试不依赖网络或本机 Chromium。
"""

from __future__ import annotations

import asyncio
import io

import pytest
from plugin.plugins.neko_arcade.adapters.image_renderer import ImageRenderer

PIL = pytest.importorskip("PIL")
from PIL import Image  # noqa: E402


def _open_png(data: bytes) -> Image.Image:
    image = Image.open(io.BytesIO(data))
    image.load()
    assert image.format == "PNG"
    return image


@pytest.mark.parametrize(
    ("mood", "rgba"),
    [
        ("excitement", True),
        ("curiosity", True),
        ("proud", True),
        ("upset", True),
        ("sleepy", True),
        ("calm", True),
    ],
)
def test_avatar_moods_produce_non_empty_rgba_png(mood: str, rgba: bool) -> None:
    renderer = ImageRenderer()
    png = renderer.render_neko_avatar(mood, 96)
    assert png is not None
    image = _open_png(png)
    assert image.size == (96, 96)
    assert image.mode == "RGBA"
    assert image.getbbox() is not None
    assert rgba is True


def test_avatar_is_transparent_at_corner_and_contains_foreground_pixels() -> None:
    png = ImageRenderer().render_neko_avatar("unknown", 80)
    assert png is not None
    image = _open_png(png)
    assert image.getpixel((0, 0))[3] == 0
    assert image.getchannel("A").getbbox() is not None


def test_avatar_and_card_return_none_when_pillow_is_marked_unavailable() -> None:
    renderer = ImageRenderer()
    renderer._pil_ok = False
    assert renderer.render_neko_avatar() is None

    card = asyncio.run(renderer.render_card("G", "标题", [("行", "common")]))
    assert card is None
    assert asyncio.run(renderer.render_help("G", [("开始", "说明")])) is None


def test_render_card_with_rarity_lines_and_subtitle() -> None:
    png = asyncio.run(
        ImageRenderer().render_card(
            "钓鱼",
            "今日收获",
            [
                ("稀有鱼", "legendary"),
                ("普通鱼", "common"),
                ("未知", "missing-rarity"),
            ],
            subtitle="猫娘评价：不错喵",
        )
    )
    assert png is not None
    image = _open_png(png)
    assert image.size == (460, 64 + 3 * 34 + 40)
    assert image.mode == "RGB"
    assert image.getbbox() is not None


def test_render_card_supports_empty_lines_without_subtitle() -> None:
    png = asyncio.run(ImageRenderer().render_card("G", "空", []))
    assert png is not None
    image = _open_png(png)
    assert image.size == (460, 76)


def test_render_help_empty_commands_still_produces_cover_page() -> None:
    pages = asyncio.run(ImageRenderer().render_help("空游戏", [], footer=""))
    assert pages is not None
    assert len(pages) == 1
    image = _open_png(pages[0])
    assert image.size == (340, 56 + 16 + 46 + 34)


def test_render_help_paginates_footer_and_truncates_long_description() -> None:
    commands = [(f"/cmd-{i}", "很长的说明" * 30) for i in range(25)]
    pages = asyncio.run(ImageRenderer().render_help("测试游戏", commands, footer="页脚说明"))
    assert pages is not None
    assert len(pages) == 3
    assert [_open_png(page).height for page in pages] == [
        56 + 16 + 12 * 46 + 30 + 34,
        56 + 16 + 12 * 46 + 30 + 34,
        56 + 16 + 1 * 46 + 30 + 34,
    ]


def test_render_help_uses_fallback_when_text_measurement_fails(monkeypatch) -> None:
    from PIL import ImageDraw

    original_textlength = ImageDraw.ImageDraw.textlength

    def fail_for_help_text(self, text, *args, **kwargs):
        if str(text).startswith("/"):
            raise RuntimeError("measurement unavailable")
        return original_textlength(self, text, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "textlength", fail_for_help_text)
    pages = asyncio.run(ImageRenderer().render_help("G", [("/long", "说明")]))
    assert pages is not None
    assert _open_png(pages[0]).width == 340


def test_v_gradient_has_exact_endpoint_colors() -> None:
    image = ImageRenderer._v_gradient(5, 7, (1, 2, 3), (101, 102, 103))
    assert image.size == (5, 7)
    assert image.getpixel((2, 0)) == (1, 2, 3)
    assert image.getpixel((2, 6)) == (101, 102, 103)


def test_append_footer_adds_brand_bar_and_preserves_invalid_png() -> None:
    source = io.BytesIO()
    Image.new("RGB", (120, 40), (12, 34, 56)).save(source, format="PNG")
    renderer = ImageRenderer()

    footer = renderer._append_footer(source.getvalue(), "测试游戏")
    assert footer is not None
    assert _open_png(footer).size == (120, 72)
    assert renderer._append_footer(b"not-a-png", "G") == b"not-a-png"
    assert renderer._append_footer(source.getvalue(), "") is not None


def test_render_help_html_filters_invalid_rows_and_paginates(monkeypatch) -> None:
    renderer = ImageRenderer()
    calls = []

    async def fake_render_html(html, **kwargs):
        calls.append((html, kwargs))
        return b"\x89PNG\r\n\x1a\npage"

    monkeypatch.setattr(renderer, "render_html", fake_render_html)
    pages = asyncio.run(
        renderer.render_help_html(
            "G",
            [("a", "1"), ("bad",), ("b", 2), ["c", "3"]],
            footer="说明",
            per_page=2,
        )
    )
    assert pages == [b"\x89PNG\r\n\x1a\npage", b"\x89PNG\r\n\x1a\npage"]
    assert len(calls) == 2
    assert "说明" in calls[0][0]
    assert "说明" not in calls[1][0]
    assert calls[0][1] == {"width": 340, "height": 600, "selector": ".card"}


def test_render_help_html_empty_input_and_render_failure(monkeypatch) -> None:
    renderer = ImageRenderer()
    assert asyncio.run(renderer.render_help_html("G", [])) is None

    async def fail(_html, **_kwargs):
        return None

    monkeypatch.setattr(renderer, "render_html", fail)
    assert asyncio.run(renderer.render_help_html("G", [("a", "b")])) is None


def test_render_html_returns_none_when_browser_channel_fails(monkeypatch) -> None:
    renderer = ImageRenderer()

    async def no_browser(*_args, **_kwargs):
        return None

    monkeypatch.setattr(renderer, "_render_html_playwright", no_browser)
    assert asyncio.run(renderer.render_html("<p>x</p>", brand_footer=True)) is None


def test_render_html_applies_footer_only_on_success(monkeypatch) -> None:
    renderer = ImageRenderer()
    source = io.BytesIO()
    Image.new("RGB", (20, 10), (1, 2, 3)).save(source, format="PNG")

    async def rendered(*_args, **_kwargs):
        return source.getvalue()

    monkeypatch.setattr(renderer, "_render_html_playwright", rendered)
    plain = asyncio.run(renderer.render_html("<p>x</p>"))
    branded = asyncio.run(
        renderer.render_html("<p>x</p>", game_name="G", brand_footer=True)
    )
    assert plain == source.getvalue()
    assert branded is not None
    assert _open_png(branded).height == 42


def test_get_avatar_decodes_rendered_png(monkeypatch) -> None:
    renderer = ImageRenderer()
    avatar = renderer._get_avatar("proud", 64)
    assert avatar is not None
    assert avatar.mode == "RGBA"
    assert avatar.size == (64, 64)

    monkeypatch.setattr(renderer, "render_neko_avatar", lambda *_a, **_k: None)
    assert renderer._get_avatar("proud", 64) is None


def test_invalid_or_extreme_device_scale_is_bounded(monkeypatch) -> None:
    monkeypatch.setenv("NEKO_ARCADE_IMAGE_SCALE", "invalid")
    assert ImageRenderer().device_scale == 2.0
    monkeypatch.setenv("NEKO_ARCADE_IMAGE_SCALE", "99")
    assert ImageRenderer().device_scale == 3.0
    monkeypatch.setenv("NEKO_ARCADE_IMAGE_SCALE", "0")
    assert ImageRenderer().device_scale == 1.0
