"""推送适配：通过主项目 push_message 发送文字/图片/音频。

图片显示策略（重要）：
- 旧宿主（未合并 #2835）：没有 ctx.images，聊天窗前端 ReactMarkdown 只开
  remark-gfm/rehype-katex，**不渲染 HTML 标签**——`<img>` 会原样显示成代码。
  唯一用户可见图片方式是**标准 markdown 图片语法 `![alt](url)`**。
- 新宿主（#2835 合并后，0.9.0.x）：`parts` + `visibility=["chat"]` 原生图片气泡。
  宿主聊天投影（app/main_server/character_runtime.py::_build_plugin_chat_blocks）
  对两种 part 的处理不同：
    * `{"type":"image","data":bytes,"mime":"image/png"}` → 内联 data: URL，
      **保留插件上传的原始分辨率、不重编码**；每推 ≤8 张、内联合计 ≤8 MiB；
    * `ctx.images.upload()` → 归一化成 JPEG q88、最长边 ≤2048px，走 /media/<id>
      URL（不吃内联预算，但文字边缘有压缩痕迹）。
  因此文字密集的帮助图**优先内联原始字节**；不可用时退回上传路径；再退回
  markdown（兼容旧宿主）。
  注意：同时带 url 和字节的 image part 会被宿主直接丢弃，别混用。

注意：宿主不支持 audio/video parts(见 text_with_audio 注释)。
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, List, Optional

DEFAULT_PLUGIN_SERVER_PORT = "48916"
CARD_RETENTION_SECONDS = 7 * 24 * 3600
CARD_CACHE_MAX_FILES = 500
CARD_CACHE_MAX_BYTES = 128 * 1024 * 1024

log = logging.getLogger("neko_arcade.push")


class PushSender:
    """封装主项目 push_message，支持文本、图片、音频混合推送。"""

    def __init__(self, plugin: Any) -> None:
        self.plugin = plugin
        self.source = "neko_arcade"
        self._card_lock = threading.Lock()

    # ── 图片落盘 → markdown URL ─────────────────────────

    def _static_dir(self) -> Optional[Path]:
        """插件 static 目录(宿主静态 UI 服务 /plugin/neko_arcade/ui/ 的根)。"""
        try:
            cfg_dir = getattr(self.plugin, "config_dir", None)
            if cfg_dir is None:
                return None
            return Path(cfg_dir) / "static"
        except Exception:
            return None

    def _base_url(self) -> str:
        """宿主插件 server 地址(USER_PLUGIN_SERVER_PORT, 默认 48916)。"""
        port = os.getenv("NEKO_USER_PLUGIN_SERVER_PORT", "") or \
               os.getenv("USER_PLUGIN_SERVER_PORT", "") or DEFAULT_PLUGIN_SERVER_PORT
        return f"http://127.0.0.1:{port}/plugin/neko_arcade/ui/"

    async def save_image(self, image_bytes: bytes, mime: str = "image/png") -> Optional[str]:
        """把图片写入 static/cards/，返回可访问的 http URL；失败返回 None。

        文件名带毫秒时间戳 + 内容哈希，避免缓存与冲突。
        旧宿主 markdown 通道的图片没有 CSS 宽度限制, 落盘前先缩放
        (最长边 ≤ 720px, 保持纵横比), 防止 720px 帮助图/大图在窄聊天窗溢出。
        """
        static = self._static_dir()
        if not static:
            return None
        try:
            name = await asyncio.to_thread(
                self._write_card, static / "cards", image_bytes, mime
            )
            return f"{self._base_url()}cards/{name}"
        except Exception:
            return None

    def _prepare_card(self, image_bytes: bytes, mime: str) -> tuple[str, bytes]:
        scaled = self._resize_for_markdown(image_bytes)
        data = scaled if scaled is not None else image_bytes
        if scaled is not None:
            ext = ".jpg"
        elif "jpeg" in mime or "jpg" in mime:
            ext = ".jpg"
        elif "gif" in mime:
            ext = ".gif"
        else:
            ext = ".png"
        digest = hashlib.md5(data[:4096]).hexdigest()[:8]
        return f"{int(time.time() * 1000)}_{digest}{ext}", data

    def _write_card(self, cards: Path, image_bytes: bytes, mime: str) -> str:
        name, data = self._prepare_card(image_bytes, mime)
        with self._card_lock:
            cards.mkdir(parents=True, exist_ok=True)
            self._prune_cards(cards, len(data))
            target = cards / name
            tmp = target.with_name(target.name + ".tmp")
            tmp.write_bytes(data)
            os.replace(tmp, target)
        return name

    @staticmethod
    def _prune_cards(cards: Path, incoming_size: int) -> None:
        now = time.time()
        files: List[tuple[float, int, Path]] = []
        try:
            entries = list(cards.iterdir())
        except OSError:
            return
        for path in entries:
            try:
                if not path.is_file():
                    continue
                stat = path.stat()
            except OSError:
                continue
            files.append((stat.st_mtime, stat.st_size, path))
        total = sum(size for _, size, _ in files)
        count = len(files)
        for stamp, size, path in sorted(files):
            too_old = CARD_RETENTION_SECONDS > 0 and now - stamp > CARD_RETENTION_SECONDS
            too_many = CARD_CACHE_MAX_FILES > 0 and count + 1 > CARD_CACHE_MAX_FILES
            too_large = CARD_CACHE_MAX_BYTES > 0 and total + incoming_size > CARD_CACHE_MAX_BYTES
            if not (too_old or too_many or too_large):
                break
            try:
                path.unlink()
                count -= 1
                total -= size
            except OSError:
                continue

    @staticmethod
    def _resize_for_markdown(image_bytes: bytes, max_side: int = 720) -> Optional[bytes]:
        """把图片缩放到最长边 ≤ max_side(默认 720px), 保持纵横比。

        旧宿主 markdown 图片无 CSS 限制, 大图会溢出聊天窗; 这里在落盘前
        缩放。PNG 转 JPEG 压缩体积(RGBA 需转 RGB)。失败返回 None(调用方原样落盘)。
        """
        try:
            import io

            from PIL import Image
            buf = io.BytesIO(image_bytes)
            img = Image.open(buf)
            w, h = img.size
            longest = max(w, h)
            if longest <= max_side:
                return None  # 不需要缩放
            ratio = max_side / longest
            new_w, new_h = max(1, int(w * ratio)), max(1, int(h * ratio))
            img = img.resize((new_w, new_h), Image.LANCZOS)
            if img.mode in ("RGBA", "LA", "P"):
                img = img.convert("RGB")
            out = io.BytesIO()
            img.save(out, format="JPEG", quality=85)
            return out.getvalue()
        except Exception:
            return None

    # ── 推送 ──────────────────────────────────────────

    async def text(self, text: str, visibility: Optional[List[str]] = None,
                   ai_behavior: str = "blind") -> bool:
        """推一条纯文本消息。"""
        return await self._push(
            [{"type": "text", "text": text}], visibility, ai_behavior
        )

    async def text_with_image(self, text: str, image_bytes: bytes,
                              mime: str = "image/png",
                              ai_behavior: str = "blind") -> None:
        """推文本 + 图片。

        ⚠️ ai_behavior 默认 "blind"（宿主侧 = silent，跳过 LLM 注入）。
        只有 visibility 决定"在聊天窗显示"，所以 blind 一样能出图；
        而 "read" 会把这条推送注入模型上下文并让宿主多起一轮——
        LLM 复述用户已见内容、还带着旧输入回调 play_game，用户看到的就是
        "双重回复"（实测 2026-09-27 五子棋对局：正常落子后 8 秒又收到同一句，
        第二次落子被判非法 → 两份状态卡）。需要模型真的"看图"时才显式传 "read"。

        优先走原生图片通道(#2835): 内联原始字节 part + visibility=["chat"]
        → 聊天窗原生图片气泡(原始分辨率、不重编码)；内联不可用时退回
        ctx.images.upload()(JPEG 归一化)。SDK 不支持(旧宿主)时回退 markdown
        图片语法 `![alt](url)`——旧宿主前端不渲染 <img> HTML 标签
        (ReactMarkdown 无 rehype-raw), 必须用标准 markdown 图片语法。
        """
        if await self._push_native_image(text, image_bytes, mime=mime,
                                         ai_behavior=ai_behavior):
            return
        # 回退: 旧宿主 markdown 图片语法(![alt](url), 前端 ReactMarkdown 内置支持)
        url = await self.save_image(image_bytes, mime)
        if url:
            content = f"{text}\n\n![游戏图片]({url})"
        else:
            content = text
        await self._push([{"type": "text", "text": content}], ai_behavior=ai_behavior)

    async def text_with_image_url(self, text: str, url: str,
                                  ai_behavior: str = "blind") -> None:
        """推文本 + 图片 URL（ai_behavior 语义同 text_with_image，默认 blind）。

        优先原生通道(URL 已由 ctx.images.upload() 产生时); 否则 markdown
        图片语法 `![alt](url)`(旧宿主前端不渲染 <img> HTML)。
        """
        if await self._push_native_image(text, url=url, ai_behavior=ai_behavior):
            return
        content = f"{text}\n\n![游戏图片]({url})" if url else text
        await self._push([{"type": "text", "text": content}], ai_behavior=ai_behavior)

    async def _push_parts(self, parts: List[dict], ai_behavior: str) -> bool:
        """按 v2 契约(parts + visibility)推送；失败返回 False 由调用方回退。"""
        try:
            receipt = self.plugin.push_message(
                source=self.source,
                parts=parts,
                visibility=["chat"],
                ai_behavior=ai_behavior,
                target_lanlan=self._resolve_target_lanlan() or None,
            )
            if inspect.isawaitable(receipt):
                receipt = await receipt
            # 超限内联图只回 rejected 回执，必须当失败处理。
            if self._receipt_ok(receipt):
                return True
            log.warning("推送被宿主拒绝: behavior=%s", ai_behavior)
            return False
        except Exception as exc:
            log.warning("推送调用失败: %s", type(exc).__name__)
            return False

    @staticmethod
    def _receipt_ok(receipt: Any) -> bool:
        """兼容 dict/对象回执；明确失败或 rejected 才判失败。"""
        if receipt is None:
            return True

        def field(name: str) -> Any:
            if isinstance(receipt, dict):
                return receipt.get(name)
            return getattr(receipt, name, None)

        if field("ok") is False:
            return False
        if field("accepted") is False:
            return False
        if field("submitted") is False:
            return False
        reason = str(
            field("reason") or field("error") or field("message") or ""
        ).lower()
        return not any(
            token in reason
            for token in ("reject", "too_large", "payload", "failed", "error")
        )

    async def _push_native_image(self, text: str, image_bytes: Optional[bytes] = None,
                                 url: Optional[str] = None,
                                 ai_behavior: str = "blind",
                                 mime: str = "image/png") -> bool:
        """原生图片通道：内联原始字节优先 → SDK 上传 → 都不行返回 False。

        返回 True 表示已推送；False 表示这条通道不可用，调用方应回退 markdown。
        visibility=["chat"] 让图片在用户聊天窗可见；ai_behavior="blind" 表示
        只给用户看、不喂 LLM（帮助文档图 / 对局状态图 / 照片都用它）——
        别改成 "read"：宿主会把内容注入模型上下文，多起一轮就变成"双重回复"。

        为什么内联优先：宿主聊天投影对 data 内联图**不缩放、不重编码**（官方
        注释: 帮助/文档/代码图正是读者要放大看的材料），而 ctx.images.upload
        会先把 PNG 压成 JPEG q88。帮助图是文字密集图，原始 PNG 明显更清晰。
        """
        images_api = getattr(getattr(self.plugin, "ctx", None), "images", None)
        if images_api is None or not hasattr(self.plugin, "push_message"):
            return False
        if url is None and not image_bytes:
            return False
        head = [{"type": "text", "text": text}] if text else []
        if url is not None:
            # 已是宿主侧 URL(原生媒体/static) → 直接按 url part 推
            return await self._push_parts(head + [{"type": "image", "url": url}], ai_behavior)
        # 内联原始字节：大图超过宿主预算，直接走上传通道。
        inline_max = 360_000
        if image_bytes and len(image_bytes) <= inline_max:
            if await self._push_parts(
                head + [{"type": "image", "data": image_bytes, "mime": mime}], ai_behavior
            ):
                return True
        # 2) 退回 SDK 归一化上传(JPEG, ≤2048px) → url part
        upload = getattr(images_api, "upload", None)
        if not callable(upload):
            return False
        try:
            part = await upload(image_bytes or b"", timeout=8.0)
        except Exception:
            return False
        if not isinstance(part, dict):
            return False
        return await self._push_parts(head + [part], ai_behavior)

    def static_url(self, relative_path: str) -> str:
        """把 static 下的相对路径转成可访问的 http URL。

        relative_path 形如 "img/neko/可爱/xx.png"(相对 static 目录)。
        """
        return f"{self._base_url()}{relative_path.lstrip('/')}"

    # 宿主不支持 audio/video parts；语音播报只保证文本是 TTS 短句。

    async def help_doc(self, title: str, image_bytes: bytes,
                       text: Optional[str] = None) -> None:
        """推帮助文档图片。

        优先原生通道: 内联 PNG(原始分辨率, 帮助图文字密集, 不做 JPEG 重编码)
        + visibility=["chat"] + ai_behavior="blind"(只给用户看, 不喂 LLM)；
        内联不可用 → ctx.images.upload()；SDK 不支持(旧宿主) → markdown
        图片语法 `![alt](url)`(前端 ReactMarkdown 内置支持)。
        """
        caption = text or title
        if await self._push_native_image(caption, image_bytes, ai_behavior="blind"):
            return
        # 回退: 旧宿主 markdown 图片语法
        url = await self.save_image(image_bytes, "image/png")
        lines = []
        if text:
            lines.append(text)
        if url:
            lines.append(f"![{title}]({url})")
        if not lines:
            return
        await self._push([{"type": "text", "text": "\n".join(lines)}])

    async def _push(self, parts: List[dict],
                    visibility: Optional[List[str]] = None,
                    ai_behavior: str = "blind") -> bool:
        # push_message 是同步方法；多角色环境必须带 target_lanlan。
        target = self._resolve_target_lanlan()
        try:
            receipt = self.plugin.push_message(
                source=self.source,
                parts=parts,
                visibility=visibility or ["chat", "hud"],
                ai_behavior=ai_behavior,
                target_lanlan=target or None,
            )
            if inspect.isawaitable(receipt):
                receipt = await receipt
        except Exception as exc:
            log.warning("推送调用失败: %s", type(exc).__name__)
            return False
        if self._receipt_ok(receipt):
            return True
        log.warning("推送回执拒绝本次消息: behavior=%s", ai_behavior)
        return False

    def _resolve_target_lanlan(self) -> str:
        """解析推送目标角色名(猫娘名)。

        顺序: ctx._current_lanlan → ctx._host_ctx._current_lanlan →
        环境变量(NEKO_TARGET_LANLAN / NEKO_LANLAN_NAME / NEKO_HER_NAME)。
        拿不到返回空串(宿主单角色 fallback 可兜住)。
        """
        ctx = getattr(self.plugin, "ctx", None)
        host_ctx = getattr(ctx, "_host_ctx", None) if ctx is not None else None
        for source in (
            getattr(ctx, "_current_lanlan", None) if ctx is not None else None,
            getattr(host_ctx, "_current_lanlan", None) if host_ctx is not None else None,
            os.getenv("NEKO_TARGET_LANLAN", ""),
            os.getenv("NEKO_LANLAN_NAME", ""),
            os.getenv("NEKO_HER_NAME", ""),
        ):
            if isinstance(source, str) and source.strip():
                return source.strip()
        return ""
