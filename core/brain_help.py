"""GameBrain 的帮助目录、主题和渲染降级链。"""

from __future__ import annotations

import logging
import time
from typing import Any, Dict, List

from .help import HelpRenderer, normalize_help, resolve_topic

log = logging.getLogger("neko_arcade.brain")

# 同一游戏同一主题的帮助图 8 秒内只推一次，挡住双击和重复回调。
HELP_REPEAT_WINDOW = 8.0


class BrainHelpMixin:
    """把游戏帮助数据渲染成宿主可推送的一页帮助。"""

    def _help_renderer(self) -> HelpRenderer:
        """懒加载统一帮助渲染器（素材与缓存都取自插件自身路径）。"""
        if self._help_rend is None:
            code_dir = str(getattr(self.plugin, "plugin_dir", "") or "")
            cache_dir = ""
            cache_path = getattr(self.plugin, "cache_path", None)
            if callable(cache_path):
                try:
                    cache_dir = str(cache_path("help"))
                except Exception as exc:
                    log.debug("cache_path 不可用, 帮助图不缓存: %s", exc)
            self._help_rend = HelpRenderer(
                self.img,
                code_dir,
                cache_dir,
                config_manager=self.cfg_mgr,
            )
        return self._help_rend

    @staticmethod
    def _help_strip_words(game: Any) -> List[str]:
        """帮助主题里要去掉的噪声词：游戏名 + 该游戏触发关键词。"""
        words = {
            str(getattr(game, "name", "") or ""),
            str(getattr(game, "id", "") or ""),
        }
        try:
            words.update(str(word) for word in (game.get_keywords() or []))
        except Exception:
            pass
        return [word for word in words if len(word) >= 2]

    def _help_theme(self) -> str:
        """帮助图主题：优先桥接，否则读主配置，缺省官方亮色。"""
        bridge = getattr(self.registry, "_render", None)
        theme = ""
        if bridge is not None and hasattr(bridge, "theme"):
            try:
                theme = str(bridge.theme() or "")
            except Exception:
                theme = ""
        if theme in ("light", "dark"):
            return theme
        try:
            cfg = (self.cfg_mgr.load_main_config() or {}) if self.cfg_mgr else {}
        except Exception:
            cfg = {}
        section = cfg.get("help") if isinstance(cfg.get("help"), dict) else {}
        theme = str(
            section.get("theme") or cfg.get("help_theme") or "light"
        ).lower()
        return theme if theme in ("light", "dark") else "light"

    async def show_help(self, game_id: str, topic: str = "") -> Dict[str, Any]:
        """渲染并推送游戏帮助图（支持功能主题和纯文本兜底）。"""
        game = self.registry.get(game_id)
        if not game:
            msg = f"没有找到游戏「{game_id}」喵"
            return {"message": msg, "summary": msg}

        now = time.time()
        cache = getattr(self, "_last_help_ts", None)
        if not isinstance(cache, dict):
            cache = {}
            self._last_help_ts = cache
        help_key = (game_id, (topic or "").strip())
        if now - float(cache.get(help_key, 0.0) or 0.0) < HELP_REPEAT_WINDOW:
            msg = f"{game.name}的帮助刚发过喵，先看上面那张就好"
            return {"message": msg, "summary": msg, "image": True,
                    "duplicate": True,
                    "meta": {"agent": {"delivery": "silent"}}}
        cache[help_key] = now

        try:
            help_data = await self.registry.get_help(game_id)
            doc = normalize_help(help_data or {}, game_id, game.name)
            page = resolve_topic(doc, topic)

            try:
                bridge = getattr(self.registry, "_render", None)
                if bridge is not None and getattr(bridge, "ready", False):
                    pages = await bridge.help(
                        game_id,
                        game_name=game.name,
                        raw_help=help_data,
                        topic=topic,
                    )
                else:
                    renderer = self._help_renderer()
                    pages = await renderer.render(
                        doc, page, theme=self._help_theme()
                    )
            except Exception as exc:
                log.warning("统一帮助渲染失败: %s", exc)
                pages = []
            if pages:
                label = doc.title or game.name
                if page.kind == "group" and page.group is not None:
                    label = f"{label} · {page.group.name}"
                elif page.kind == "command" and page.command is not None:
                    label = f"{label} · {page.command.cmd}"
                extra = ""
                if len(pages) > 1:
                    extra = (
                        f"（还有 {len(pages) - 1} 页没展开："
                        f"发「{game.name}帮助 <功能名>」逐级查看）"
                    )
                text = ((doc.text or "") + extra).strip() or None
                await self.push.help_doc(f"{label} 帮助", pages[0], text)
                msg = (
                    f"已发送 {label} 的帮助喵"
                    if len(pages) == 1
                    else f"已发送 {label} 的帮助目录喵（共 {len(pages)} 页，按功能分级查看）"
                )
                return {"message": msg, "summary": msg, "image": True}

            commands = [c.as_pair() for c in (doc.all_commands() or doc.flat)]
            text = doc.text
            if commands:
                try:
                    pages = None
                    html_render = getattr(self.img, "render_help_html", None)
                    if callable(html_render):
                        try:
                            pages = await html_render(game.name, commands, text)
                        except Exception as exc:
                            log.warning("帮助图浏览器渲染失败, 回退 PIL: %s", exc)
                    if not pages:
                        pages = await self.img.render_help(game.name, commands, text)
                    if pages:
                        extra = (
                            f"（还有 {len(pages) - 1} 页没展开："
                            f"发「{game.name}帮助 <功能名>」逐级查看）"
                            if len(pages) > 1
                            else ""
                        )
                        await self.push.help_doc(
                            f"{game.name} 帮助",
                            pages[0],
                            ((text or "") + extra).strip() or None,
                        )
                        msg = f"已发送 {game.name} 的帮助文档喵"
                        return {"message": msg, "summary": msg, "image": True}
                except Exception as exc:
                    log.warning("帮助图渲染/推送失败, 降级纯文本: %s", exc)
            lines = [text or f"{game.name} 玩法帮助："]
            lines += [
                f"{command[0]}：{command[1]}"
                for command in commands
                if (
                    isinstance(command, (list, tuple))
                    and len(command) >= 2
                    and command[0]
                )
            ]
            msg = "\n".join(lines)
            await self.push.text(msg)
            return {"message": msg, "summary": msg}
        except Exception as exc:
            log.warning("show_help 异常: %s", exc)
            msg = f"{game.name} 的帮助暂时打不开喵(稍后再试)"
            return {"message": msg, "summary": msg}
