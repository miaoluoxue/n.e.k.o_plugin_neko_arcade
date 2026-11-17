"""运行时：装配大脑、注入 LLM、配置管理、启动 tick。"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any, Dict, Optional

from ..adapters import ImageRenderer, LLMProvider, PhotoBridge, PushSender, TTSClient
from .brain import GameBrain
from .config_manager import ConfigManager, resolve_data_dir_info
from .help import HelpRenderer, RenderBridge
from .registry import GameRegistry
from .session import SINGLE_SESSION, SessionLike

log = logging.getLogger("neko_arcade.runtime")


class ArcadeRuntime:
    """插件运行时。"""

    def __init__(self, plugin: Any) -> None:
        self.plugin = plugin
        self.cfg: Dict[str, Any] = {}
        # 数据目录走 SDK storage dir(0.9.0.2+ 插件代码目录不含 data/), 老宿主回退代码目录旁 data/
        self.data_dir_info = resolve_data_dir_info(plugin)
        self.data_dir = str(self.data_dir_info["path"])
        for warning in self.data_dir_info.get("warnings") or []:
            log.warning("宿主能力降级: %s", warning)
        self.cfg_mgr = ConfigManager(self.data_dir)
        self.registry = GameRegistry(plugin, self.cfg_mgr)
        self.llm = LLMProvider(15)
        self.llm_gateway: Any = None
        #: 外部素材库（塔罗牌面等大素材不进包，首次运行按需下载到缓存）
        self.assets: Any = None
        self.push = PushSender(plugin)
        self.img = ImageRenderer()
        self.tts = TTSClient(plugin)
        # 发图桥接: 插件主体通用发图能力, 注入所有游戏(游戏 self.send_photo 走桥接)
        self.photo = PhotoBridge(plugin, push=self.push, img=self.img)
        # 渲染桥接: 插件主体统一的图片渲染能力(帮助图/面板图/结果卡)。
        # 「游戏适配插件」——游戏只给数据, HTML/CSS/主题/浏览器全在插件侧。
        self.render_bridge = RenderBridge(
            renderer=HelpRenderer(self.img, self._code_dir(), self._help_cache_dir(),
                                  config_manager=self.cfg_mgr),
            config_manager=self.cfg_mgr, push_sender=self.push)
        self.brain: Optional[GameBrain] = None
        self._tick_task: Optional[asyncio.Task] = None
        self._persist_tasks: set[asyncio.Task[Any]] = set()

    def capabilities(self) -> Dict[str, Any]:
        """面板/日志可读的宿主能力与降级原因。"""
        return {
            "data_dir": self.data_dir,
            "data_dir_source": self.data_dir_info.get("source", ""),
            "warnings": list(self.data_dir_info.get("warnings") or []),
        }

    def _code_dir(self) -> str:
        """插件代码目录(只读, 放静态素材与默认配置)。"""
        return str(getattr(self.plugin, "plugin_dir", "") or "")

    def _help_cache_dir(self) -> str:
        """渲染缓存目录(插件私有缓存区; 老宿主不可用时退化为不缓存)。"""
        cache_path = getattr(self.plugin, "cache_path", None)
        if callable(cache_path):
            try:
                return str(cache_path("help"))
            except Exception as exc:
                log.debug("cache_path 不可用, 帮助图不缓存: %s", exc)
        return ""

    async def start(self) -> int:
        cfg = await self.plugin.config.dump()
        # 兼容两种形状: {"neko_arcade": {...}} 段 或 扁平配置
        if isinstance(cfg, dict):
            self.cfg = cfg.get("neko_arcade", cfg)
        else:
            self.cfg = {}
        llm_timeout = self.cfg.get("llm_timeout", 30)
        self.llm = LLMProvider(
            self.cfg.get("llm_max_calls_per_minute", 15),
            call_timeout=llm_timeout,
        )
        # token 统计落盘: 写插件自身 store(键 game_user_data:llm_stats), 供 UI 查询
        try:
            store = self.plugin.store
            self.llm.set_persist(
                lambda stats: self._persist_llm_stats(store, stats)
            )
        except Exception as exc:
            log.warning("设置 token 统计落盘失败: %s", exc)
        self.brain = GameBrain(self.plugin, self.registry, self.cfg,
                               self.llm, self.push, self.img, self.cfg_mgr, self.tts)
        self._wire_llm()
        # 陪伴层(带宿主猫娘人格)注入注册表 → 游戏注册时拿到
        self.registry._companion = getattr(self.brain, "companion_router", None)
        # 统一 LLM 入口: 所有游戏的 call_llm 都走它(场景缓存/限流/token 统计)
        from .llm_gateway import LLMGateway
        self.llm_gateway = LLMGateway(self.llm, call_timeout=llm_timeout)
        self.registry._llm_gateway = self.llm_gateway
        # 将插件服务注入注册表，游戏注册后可调用
        self.registry._push = self.push
        self.registry._img = self.img
        self.registry._render = self.render_bridge
        self.registry._tts = self.tts
        self.registry._llm = self.llm
        self.registry._photo = self.photo
        # 外部素材库：塔罗牌面等大素材不进包 → 首次运行后台拉一次，之后走本地缓存。
        # 配置: asset_base_url(主源) / asset_mirrors(备源) / asset_auto_download /
        #       asset_prefetch / asset_cache_mb
        # 注意：这里**必须用相对导入**（插件以 plugin.plugins.neko_arcade 挂载，
        # 绝对导入 `adapters.*` 只在宿主 sys.path 恰好含插件目录时才成立），
        # 且素材库不可用不能拖垮启动（退化为无外置素材，走包内/占位图）。
        try:
            from ..adapters.asset_store import build_store_from_cfg
            self.assets = build_store_from_cfg(
                self.plugin, self.cfg,
                bundled_manifest=os.path.join(self._code_dir(), "assets.manifest.json"),
                logger=log)
        except Exception as exc:  # noqa: BLE001 - 素材库是增强能力，不该阻断启动
            log.warning("外部素材库初始化失败，降级为仅本地素材: %s", exc)
            self.assets = None
        self.registry._assets = self.assets
        # 默认按需下载：只有当前游戏真正取某张图时才联网，避免首次启动
        # 无差别拉取整套塔罗牌面。需要离线的用户可显式开启 asset_prefetch。
        if self.assets is not None and self.cfg.get("asset_prefetch", False):
            self.assets.start_prefetch()
        count = await self.registry.discover()
        # 恢复上次的会话(谁在玩什么): 重启/宿主重连后能直接接着玩, 不必重新开局
        try:
            restored = await self.brain.restore_sessions() if self.brain else 0
            if restored:
                log.info("已恢复 %d 个进行中的游戏会话", restored)
        except Exception as exc:  # noqa: BLE001 - 恢复失败不该影响启动
            log.warning("恢复游戏会话失败: %s", exc)
        self._register_dynamic_llm_tool()
        self._tick_task = asyncio.create_task(self._tick_loop())
        log.info("猫娘小游戏就绪，加载 %d 个小游戏", count)
        return count

    def _register_dynamic_llm_tool(self) -> None:
        """动态注册 send_photo 工具（play_game 已用 @llm_tool 静态注册, 见 __init__.py）。

        send_photo 需要运行时确定 neko_photo 是否存在, 故动态注册。
        """
        plugin = self.plugin
        register = getattr(plugin, "register_llm_tool", None)
        if not register:
            log.info("宿主不支持 register_llm_tool，跳过动态工具")
            return
        self._register_send_photo_tool(plugin, register, getattr(plugin, "unregister_llm_tool", None))

    def _register_send_photo_tool(self, plugin, register, unregister) -> None:
        """注册 send_photo 工具：只在用户明确索图时发图。"""
        photo = self.registry.get("neko_photo")
        if not photo:
            return
        if unregister:
            try:
                unregister("send_photo")
            except Exception as exc:
                log.warning("注销静态 send_photo 工具失败: %s", exc)
        description = (
            "仅在用户明确索要图片时调用。触发语义包括「发图/来张图/来一张/"
            "照片/自拍/喵图/看图」；普通闲聊、问候、游戏进行中不要调用。"
            "调用后你会随机发一张照片给主人(可能是你的表情自拍, 也可能是主人上传的图库照片), "
            "同一轮只调用一次；若插件返回 limited，就不要再调用。"
            "本工具负责发图；不要改用 play_game 或自己编造图片。"
        )
        try:
            register(
                name="send_photo",
                description=description,
                parameters={
                    "type": "object",
                    "properties": {
                        "input": {"type": "string",
                                  "description": "可选的配文/发图理由, 不填则猫娘自动配文"},
                    },
                    "required": [],
                },
                handler=plugin.tool_send_photo,
            )
            log.info("已动态注册 send_photo 工具(猫娘聊天中自主发图)")
        except Exception as exc:
            log.error("动态注册 send_photo 工具失败: %s", exc)

    # 弱指令(无关键词、无会话时的「接着玩」意图) → 路由到最近玩过的游戏
    # 只收明确的"接着玩"意图词, 避免「又」「想玩」「换个」等宽泛词误伤闲聊
    _WEAK_PLAY_HINTS = (
        "再来一局", "再玩一局", "继续玩", "继续刚才的游戏", "接着玩",
        "再玩一次", "还想玩", "玩点什么", "随便玩", "来一局", "来一把", "开一局",
    )
    _EXPLICIT_INTENT_PREFIXES = (
        "陪我玩", "咱们玩", "一起玩", "我要玩", "我想玩", "再玩一次", "再玩一局",
        "来一局", "来一把", "开一局", "开始", "打开", "启动", "体验", "试试",
        "来玩", "想玩", "玩一下",
    )
    _COMMAND_SUFFIXES = (
        "帮助", "状态", "背包", "菜单", "列表", "继续", "随机", "棋盘",
        "悔棋", "认输", "下一步", "开始", "过", "正", "反", "正面", "反面",
    )
    _CONTEXT_COMMAND_MAX_CHARS = 12

    @classmethod
    def _explicit_keyword_intent(cls, raw: str, keyword: str) -> bool:
        """判断关键词是明确游戏意图，而不是闲聊中顺手提到。"""
        text = (raw or "").strip()
        kw = str(keyword or "").strip()
        if not text or not kw or kw not in text:
            return False
        if text == kw:
            return True
        for prefix in cls._EXPLICIT_INTENT_PREFIXES:
            if text.startswith(prefix) and text[len(prefix):].lstrip().startswith(kw):
                return True
        if text.startswith("玩") and text[1:].lstrip().startswith(kw):
            return True
        if not text.startswith(kw):
            return False
        suffix_raw = text[len(kw):]
        suffix = suffix_raw.strip()
        if not suffix:
            return True
        if suffix_raw[:1].isspace() or suffix_raw[:1] in "：:，,、":
            return True
        if suffix[:1].isdigit() or suffix[:1].isascii() and suffix[:1].isalpha():
            return True
        return any(suffix.startswith(word) for word in cls._COMMAND_SUFFIXES)

    @classmethod
    def _looks_like_context_command(cls, raw: str) -> bool:
        """会话内兜底只接短指令，长句留给正常聊天。"""
        text = (raw or "").strip()
        if not text or len(text) > cls._CONTEXT_COMMAND_MAX_CHARS:
            return False
        return not any(ch in text for ch in "。！？!?；;\n")

    def parse_input(
        self, input: str, session: SessionLike = SINGLE_SESSION
    ) -> tuple[Optional[str], str]:
        """解析用户输入，返回 (game_id, cmd)。

        规则(按优先级)：
        1. 当前会话游戏优先：若正在玩某游戏，且输入命中该游戏关键词 → 路由回去。
           (修复「商店」等词被钓鱼截胡——用户玩修仙时发「商店」应进修仙市场)
        2. 显式切游戏：输入命中**其他**游戏关键词 → 切过去(如玩修仙时发「钓鱼」应切钓鱼)。
        3. current_game 兜底：输入不含任何游戏关键词时回当前游戏(多轮续接, 如
           「随机」「0 1 2」等由游戏自身语义判断)。
        4. last_game 弱指令兜底：无会话时用户说「再来一局/继续玩/玩点什么」等
           模糊指令, 路由到最近玩过的游戏, 并把 cmd 换成该游戏的启动指令
           (各游戏 keywords[0] 即启动指令, 如「钓鱼」「人生重开」), 让 LLM
           拿到能真正执行的指令而不是"没有找到匹配的游戏"。

        确认/催促词(可以/帮我)不在此硬编码——由 LLM 判断并决定调用 play_game 传什么
        (工具描述已指导: 多轮选择时用户说「可以/随机」→ 传「随机」)。
        """
        input = input.strip()
        if not input:
            return None, ""

        def _normalize(game, raw: str) -> tuple[str, str]:
            """命中游戏关键词后, 把「玩X/来玩X/我要玩X」等口语前缀归一到游戏启动词。

            parse_input 的关键词匹配是子串匹配(「玩塔罗牌」命中「塔罗牌」), 但游戏
            handle_action 多用精确匹配——若把「玩塔罗牌」原样传过去, 游戏不认会返回
            unknown。归一化: raw 仅含口语玩意图(玩/来玩/我要玩/想玩)时, 换成该游戏
            启动词(keywords[0], 如「钓鱼」「人生重开」); 含具体指令(如「钓鱼3次」)
            则保留原样。
            """
            clean = raw.strip()
            # 剥掉「玩/来玩/我要玩/想玩/来把」前缀, 看剩下是否还有具体指令
            for p in ("陪我玩", "咱们玩", "一起玩", "我要玩", "我想玩", "来玩",
                      "来把", "来一局", "玩一下", "想玩", "开始", "打开", "启动",
                      "体验", "试试"):
                if clean.startswith(p):
                    rest = clean[len(p):].strip()
                    if rest and rest not in game.get_keywords():
                        return game.id, rest  # 有具体指令(如「塔罗牌 恋人」)
                    return game.id, (game.get_keywords()[0] if game.get_keywords() else rest or raw)
            if clean.startswith("玩"):
                rest = clean[1:].strip()
                keywords = [str(k) for k in game.get_keywords() if str(k)]
                if rest in keywords:
                    return game.id, (
                        game.get_keywords()[0] if game.get_keywords() else rest
                    )
                if any(len(kw) >= 2 and rest.startswith(kw) for kw in keywords):
                    return game.id, rest
            return game.id, raw

        if self.brain:
            session_game = getattr(self.brain, "session_game", None)
            cur = (
                session_game(session)
                if callable(session_game)
                else getattr(self.brain, "current_game", None)
            )
        else:
            cur = None

        # 1. 当前游戏优先
        if cur:
            cur_game = self.registry.get(cur)
            if cur_game:
                for kw in cur_game.get_keywords():
                    if self._explicit_keyword_intent(input, kw):
                        return _normalize(cur_game, input)

        # 2. 全局关键词(先到先得, 允许切游戏)
        for game in self.registry.games:
            if cur and game.id == cur:
                continue  # 当前游戏已在上面查过
            for kw in game.get_keywords():
                if self._explicit_keyword_intent(input, kw):
                    return _normalize(game, input)

        # 3. current_game 兜底(多轮续接: 数字/随机等无关键词输入)
        if cur and self._looks_like_context_command(input):
            return cur, input

        # 4. last_game 弱指令兜底: 无会话 + 弱指令意图词 → 回最近游戏并换启动指令
        if self.brain:
            last_getter = getattr(self.brain, "last_game", None)
            last = (
                last_getter(session)
                if callable(last_getter)
                else last_getter
            )
        else:
            last = None
        if last and self.registry.get(last):
            for hint in self._WEAK_PLAY_HINTS:
                if hint in input:
                    game = self.registry.get(last)
                    kws = game.get_keywords()
                    start = kws[0] if kws else input
                    return last, start
        return None, input

    def _wire_llm(self) -> None:
        """主插件 LLM 接口：配置了 → 所有游戏走新 LLM；没配 → 宿主。

        (用户要求: 配置优先于宿主, 而不是宿主优先。)
        配置来源: data/config/main/config.json 的 llm 段
        (兼容旧键: neko_arcade.llm_main_* 插件配置)。
        """
        if not self.brain:
            return
        provider = model = api_key = base_url = ""
        try:
            llm = self.cfg_mgr.load_llm_config()
            if isinstance(llm, dict):
                provider = str(llm.get("provider", "") or "")
                model = str(llm.get("model", "") or "")
                api_key = str(llm.get("api_key", "") or "")
                base_url = str(llm.get("base_url", "") or "")
        except Exception as exc:  # noqa: BLE001 - 配置损坏时回退旧插件配置
            log.warning(
                "读取自建 LLM 配置失败，回退插件配置 error_type=%s",
                type(exc).__name__,
            )
        if not provider or not model:
            # 兼容旧配置(plugin 配置 neko_arcade.llm_main_*)
            provider = self.cfg.get("llm_main_provider", "")
            model = self.cfg.get("llm_main_model", "")
            api_key = self.cfg.get("llm_main_api_key", "")
            base_url = self.cfg.get("llm_main_base_url", "")
        if provider and model:
            self.llm.set_client(provider, model, api_key, base_url)
            log.info("已配置 LLM: %s/%s (所有游戏走此接口)", provider, model)
            return
        # 宿主不提供「插件直调 LLM」的 API(官方插件从不直接调宿主 LLM——
        # 它们靠 @llm_tool / @plugin_entry 返回 summary 让宿主演绎, 本插件同样
        # 通过 entry 的 llm_result_fields=["summary"] 通道实现)。未配置自建 LLM
        # 时情感渲染降级到预制模板, 不影响对话(猫娘自然回应由宿主 LLM 按 summary 生成)。
        log.info("未配置自建 LLM, 情感渲染用模板兜底(对话由宿主按 summary 演绎)")

    @staticmethod
    async def _write_llm_stats(store: Any, stats: Dict[str, Any]) -> None:
        result = await store.set("game_user_data:llm_stats", stats)
        is_err = getattr(result, "is_err", None)
        if callable(is_err) and is_err():
            raise RuntimeError("token 统计写入返回 Err")

    def _persist_llm_stats(self, store: Any, stats: Dict[str, Any]) -> None:
        """保存异步任务引用，避免任务被 GC；无运行循环时明确告警。"""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            log.warning("token 统计落盘失败：当前没有运行中的事件循环")
            return
        task = loop.create_task(self._write_llm_stats(store, dict(stats)))
        self._persist_tasks.add(task)

        def _done(completed: asyncio.Task[Any]) -> None:
            self._persist_tasks.discard(completed)
            try:
                completed.result()
            except Exception as exc:
                log.warning("token 统计落盘失败: %s", exc)

        task.add_done_callback(_done)

    async def shutdown(self) -> None:
        if self.assets is not None:
            try:
                await self.assets.stop()      # 取消后台资源预热
            except Exception as exc:          # noqa: BLE001
                log.debug("资源预热取消异常: %s", exc)
        if self._tick_task:
            self._tick_task.cancel()
            self._tick_task = None
        persist_tasks = getattr(self, "_persist_tasks", set())
        if persist_tasks:
            tasks = list(persist_tasks)
            await asyncio.gather(*tasks, return_exceptions=True)
            persist_tasks.clear()
        for game in self.registry.games:
            try:
                await game.on_unload()
            except Exception as exc:
                log.warning("卸载 %s 异常: %s", game.id, exc)

    async def _tick_loop(self) -> None:
        fails = 0
        while True:
            try:
                await asyncio.sleep(1)
                if self.brain:
                    await self.brain.tick()
                fails = 0
            except asyncio.CancelledError:
                raise
            except Exception:
                fails += 1
                log.exception("arcade tick 出错（连续第 %d 次）", fails)
                # 连续异常时退避，避免每秒刷屏和持续打爆上游。
                await asyncio.sleep(min(60, 2 ** min(fails, 6)))

    async def dispatch(self, game_id: str, cmd: str, args: Optional[Dict],
                       user_id: str) -> Dict[str, Any]:
        if not self.brain:
            return {"message": "大脑还没准备好喵"}
        return await self.brain.handle_action(game_id, cmd, args, user_id)
