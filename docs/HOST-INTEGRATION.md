# 宿主接入与权限清单

本文按“声明=实际”原则记录 `neko_arcade` 对 N.E.K.O 宿主和本机系统的真实能力。
当前 `plugin.toml` 只声明 UI surface 的 `state:read`、`action:call`；宿主云玩家
权限模板发布后，应把下表能力映射为正式权限声明。

> 红线结论：不写 N.E.K.O 本体记忆库、对话数据库或角色记忆卡。本插件产生的
> 猫娘可见台词和隐藏上下文只通过官方 `push_message` 注入。

## 高风险权限使用矩阵（发布前必读）

本表按当前代码事实描述，**不把“需要用户确认”写成“默认关闭”**。

| 高风险能力 | 使用插件 | 为什么必须 | 当前默认状态 | 用户确认与限制 | 回滚 |
|---|---|---|---|---|---|
| 宿主记忆/对话写入 | 无 | 没有此能力也能完成游戏 | 未使用 | 插件存档、会话和统计只写自己的 Store/数据目录 | 无需回滚 |
| 猫娘回复/隐藏上下文 | `neko_arcade`、`neko_fishpower`、`neko_pawpilot`、`neko_pbz`、`neko_terraria` | 回复必须由宿主当前人设生成 | 按功能需要调用 | 只走官方 `push_message` 的 `respond/read/blind`；不写角色记忆卡 | 关闭对应推送开关或停用插件 |
| 代理 DLL / UE4SS | 仅 `neko_pbz` | PBZ 游戏侧状态和字幕需要 UE4SS 加载自有 Mod | `neko_arcade` 未使用 | `neko_arcade` 没有 DLL、Hook 或 BepInEx | 不适用 |
| 键鼠输入注入 | 仅 `neko_pawpilot` | 用户明确同意后接力驾驶 | `neko_arcade` 未使用 | `neko_arcade` 不注入键鼠 | 不适用 |
| 启动游戏进程 | 仅 `neko_terraria` | 拉起用户主动连接的 AI 游戏客户端 | `neko_arcade` 未使用 | `neko_arcade` 不启动游戏进程 | 不适用 |
| 屏幕截图 | `neko_pbz`、`neko_fishpower`、`neko_pawpilot`、`neko_terraria` | 游戏视觉侦察或 HUD OCR | `neko_arcade` 未使用 | `neko_arcade` 只渲染自有 HTML，不截桌面 | 不适用 |
| 私有照片/文件读写 | `neko_arcade`、`neko_pawpilot` 保存照片；六个插件均有各自的数据目录 | 图库、截图、存档和游标必须持久化 | `neko_arcade` 仅在用户选择图片或游戏发图时读取 | 用户通过文件选择器主动上传；不扫描私人相册，不写宿主记忆库 | 删除插件相册/数据目录 |

## 声明=实际

## 宿主能力

| 能力 | 实际用途 | 当前声明 |
|---|---|---|
| `@lifecycle` | 启动游戏注册表、恢复会话；关闭 tick、LLM 统计任务和游戏资源 | 隐式 |
| `@message` | 监听 `chat_activity`，刷新最近聊天时间和后台活动窗口 | 隐式 |
| `@plugin_entry` | 游戏列表、开始/停止、帮助、配置、LLM、生图和状态面板 | `action:call` |
| `@llm_tool` | `play_game` 与动态 `send_photo`，让猫娘在聊天中调用游戏 | 隐式 |
| `push_message` | 发送结果文字、棋盘/结果卡/帮助图，并向宿主 LLM 注入结果摘要 | 未单列 |
| `plugin.config.dump()` | 读取运行参数和游戏配置 | 未单列 |
| `data_path()` / `cache_path()` | 存档、图库、帮助图、素材与渲染缓存 | 未单列 |
| `plugin.store` | 游戏会话、短期记忆、长期统计和每玩家存档 | 未单列 |
| 宿主角色配置 | 读取当前猫娘人格与主人称呼；支持环境变量覆盖 | 未单列 |

## 本机与网络能力

| 能力 | 用途 | 约束 |
|---|---|---|
| 插件数据目录读写 | 存档、上传图库、配置、帮助和卡片缓存 | 优先 `data_path()` / `cache_path()` |
| HTTPS 下载 | 塔罗牌面等外置素材、历史事件；仅按需下载 | URL 必须 HTTPS，素材有尺寸和 SHA-256 校验 |
| 独立 LLM HTTPS | 用户主动配置 provider/model/key 后调用 | 未配置则使用模板或宿主 summary 通道 |
| 浏览器渲染 | 把游戏提供的帮助/页面数据渲染成 PNG | 只渲染插件生成的 HTML，不抓桌面或其他应用 |
| Pillow 图像处理 | 头像、棋盘、卡片、图片缩放和校验 | 不读取来源不明的图片 |

明确不使用：Win32 桌面截图、窗口枚举、键盘/鼠标注入、注册表、进程启动、
游戏内存 Hook、代理 DLL、UE4SS/BepInEx。

## 数据与隐私

- 不写 N.E.K.O 本体记忆库、对话数据库或角色记忆卡。
- 猫娘台词和隐藏上下文只通过官方 `push_message` 注入：
  `respond` 触发一次宿主回复，`read` 只提供上下文，`blind` 只给用户看。
- 图库按用户 ID 摘要隔离；不会扫描宿主其他用户或其他应用的图片。
- LLM Key 只保存在插件配置中；面板不返回明文。
- 外置素材下载失败时回退本地素材或占位图，不阻断游戏。

## 权限差距

宿主正式权限模板出现后，需要重点补齐：

- 消息发送与 LLM 上下文注入；
- 对话活动监听；
- 插件数据/缓存目录；
- 宿主 Store；
- 外置 HTTPS 下载；
- 宿主角色配置读取；
- UI 渲染和静态资源服务。

在这些权限标识正式发布前，不应在 `plugin.toml` 猜测或虚构不存在的权限名。

## 完整权限清单

下表中的 ID 是本次审查使用的权限标签，用于后续映射云玩家正式模板，不是当前 SDK 已存在的字段名。

| 审计 ID | 权限 | 实际 API/资源 | 启停与回滚 |
|---|---|---|---|
| `HOST_LIFECYCLE` | 生命周期 | `@lifecycle("startup"/"shutdown")` | 停用插件即停止 |
| `HOST_ENTRY` | 面板/入口调用 | `@plugin_entry`、`@ui` action | 面板关闭后聊天入口仍可存在 |
| `HOST_LLM_TOOL` | LLM 工具注册 | `@llm_tool play_game/send_photo` | 不注册时仅面板/聊天文本可调用 |
| `HOST_CHAT_EVENT` | 聊天活动监听 | `@message chat_activity` | 缺少时后台活动窗口不刷新 |
| `HOST_PUSH_MESSAGE` | 消息与上下文注入 | `plugin.push_message` 的 `respond/read/blind` | 推送失败时返回/记录降级结果 |
| `HOST_IMAGE_PART` | 原生图片气泡 | `parts[type=image]`、`ctx.images.upload` | 不可用时回退 markdown 或文字 |
| `HOST_CONFIG_READ` | 读运行配置 | `plugin.config.dump()` | 使用安全默认值 |
| `HOST_STORE` | 持久化键值 | `plugin.store.get/set` | 失败时游戏可运行但不保证跨会话恢复 |
| `HOST_DATA_PATH` | 私有数据目录 | `plugin.data_path()` | 老宿主回退插件目录旁 `data/` |
| `HOST_CACHE_PATH` | 缓存目录 | `plugin.cache_path()` | 不可用时帮助图不缓存 |
| `HOST_STATIC_UI` | 静态面板 | `register_static_ui` | 仅面板不可用 |
| `HOST_PERSONA_READ` | 宿主角色人设读取 | 宿主 `config/characters*.json`、角色环境变量 | 缺失时使用默认猫娘 |
| `HOST_CTX_PRIVATE` | 推送目标解析 | `ctx._current_lanlan`、`ctx._host_ctx` | 缺失时退回单角色默认目标 |
| `FS_PLUGIN_DATA_RW` | 插件文件读写 | 存档、图片、帮助缓存、配置 | 删除插件数据可清理 |
| `FS_USER_PHOTO_READ` | 用户图库读取 | 当前用户上传目录和插件公共图库 | 不扫描其他用户目录 |
| `NET_HTTPS_ASSETS` | 外置素材下载 | `urllib.request`，固定清单和 SHA-256 | 关闭 `asset_auto_download` 可禁用 |
| `NET_HTTPS_HISTORY` | 历史事件查询 | `urllib.request` | 网络失败回退本地内容 |
| `NET_HTTPS_LLM` | 独立 LLM | `httpx`，用户配置的 provider/base_url | 清空配置即回退模板 |
| `BROWSER_RENDER` | HTML 页面截图 | 插件 HTML 渲染器/宿主浏览器 | 失败回退 PIL 或文字 |
| `IMAGE_PROCESS` | Pillow 图片处理 | 卡片、头像、图片校验与缩放 | 失败保留文字结果 |

明确**不使用**：宿主记忆数据库读写、宿主对话数据库写操作、桌面截图、窗口枚举、
注册表、进程启动/查询、键鼠输入、游戏 Hook、代理 DLL、UE4SS、BepInEx。

红线审计：未发现写宿主记忆库；猫娘可见内容和隐藏上下文均通过官方
`push_message` 通道。

## 回滚

- 关闭插件并删除插件数据即可清空存档、会话和图库索引。
- 设置 `asset_auto_download=false` 可停止外置素材下载。
- 清空独立 LLM 配置后回退模板/宿主 summary 通道。
- 删除 `cache/help` 与 `static/cards` 可清理生成图片，不影响游戏存档。

