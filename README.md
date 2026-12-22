# douyin-mcp-py（原型）

Clean-room 抖音 MCP 原型：Python + Playwright + 官方 MCP SDK（FastMCP）。
只参考同类工具的设计思路（扫码登录、持久化 profile、两步确认发布），
未复制任何现有开源项目代码。

## ⚠️ 风险提示（先读）

- 这是**非官方浏览器自动化**，违反抖音用户协议的可能性存在，账号有被
  限流、验证、封禁的风险。只用**你自己的账号**，低频使用，后果自负。
- 本项目仅供个人学习研究，录制和转写内容不得分发或用于商业用途，使用者自行承担与平台规则相关的风险。
- **必须在本地电脑运行**。抖音对云端 IP/自动化环境风控严格：云端扫码
  二维码会直接判过期、触发安全验证。不要把服务部署到云服务器上托管
  登录态。
- 登录态保存在 `data/browser-profile/`，等同于账号凭证：不要提交到
  Git、不要分享、不要让别人访问。HTTP 模式只监听 127.0.0.1 且强制
  Bearer token，但仍不应暴露到局域网/公网。
- 发布是两步式（prepare → confirm）。图文、文章和视频的可见范围
  **默认 `visibility="private"`（仅自己可见）**；公开必须显式传
  `visibility="public"`。没有“不设置/跟随账号默认”的选项，避免漏传
  参数时按账号默认（通常公开）发出。

## 工具清单

| 工具 | 说明 |
|---|---|
| `get_own_work_insights(work_id, sections=None)` | 只读查看自有作品详情里的总览、流量、观众、评论热词和评论管理。可按板块查询。 |
| `prepare_reply_comment(work_id, comment_id, reply_text)` | 校验登录、作品归属和目标评论，返回预览和 10 分钟有效的一次性令牌。 |
| `confirm_reply_comment(confirm_token)` | 提交已准备的回复并复查评论线程，返回成功状态和可取得的回复 ID。 |
| `check_login_status(surface)` | surface=creator/web，判断是否已登录，尽量返回昵称 |
| `get_login_qrcode(surface)` | 打开并保留扫码页，返回二维码供用户扫码；手机确认后调用 `check_login_status` |
| `search_posts(keyword, limit)` | 网页版搜索，解析失败降级返回原始文本摘要 |
| `prepare_publish_image_text(title, images, description, tags, visibility='private', allow_download=None, publish_at=None)` | 使用抖音从上传图片选取的默认封面，返回预览和一次性确认 token |
| `prepare_publish_video(title, video, description, tags, cover=None, visibility='private', allow_download=None, publish_at=None)` | 同上，视频可另传 `cover` |
| `prepare_publish_article(title, body, cover, summary='', visibility='private')` | 预演纯文字文章，正文至少 100 字，需要 JPG 或 PNG 封面 |
| `confirm_publish(confirm_token)` | 审阅预览后用一次性 token 确认发布，服务端根据 token 绑定的类型和设置提交 |
| `check_publish_status(publish_id=None, force_clear=False, title=None)` | 按 `publish_id` 查询挂起提交，或只传 `title` 从作品管理查询已有作品的发布、审核和可见状态。`force_clear` 只适用于 ID 查询。 |
| `extract_transcript(video_id)` | 通过官方 CLI 查询自有作品已有的文稿。实测无音轨的公开视频和图文返回 `item_id not available`，私密视频也未取得文稿。尚缺有口播的公开样本。手头有原始文件时可用 `transcribe_media` 本地转写。 |
| `capture_video_audio(video_url)` | 在已登录浏览器正常播放时录制一条选定的抖音视频音轨。成功返回 `audio_path`、`duration` 和 `has_audio`。 |
| `transcribe_media(media_file, model='small')` | 转写本地素材或录音工具返回的 `audio_path`，统一输出带时间戳的简体中文 Markdown。 |
| `collect_peer_data(keyword, …, sort_by='relevance', video_only=False)` | 关键词搜索。可筛出有视频链接的结果，再按点赞数降序排列。 |
| `prepare_delete_cookies()` | 预演退出登录，返回一次性确认 token（不实际退出） |
| `delete_cookies(confirm_token)` | 带 token 才清除浏览器 profile（退出登录）；与发布共用同一把锁，有挂起提交时拒绝执行 |

媒体文件必须放在 `data/media/` 内（防路径穿越），prepare 时传相对路径
如 `cover.jpg`。

图文和视频的发布设置可分别传入：

- `visibility`：`private`（默认，仅自己可见）、`friends`（好友可见）、`public`（公开）。
- `allow_download`：`true` 表示允许保存作品，`false` 表示不允许，省略则使用抖音默认值。
- `publish_at`：省略则立即发布。定时值用北京时间 `YYYY-MM-DD HH:MM`，例如 `2026-12-17 15:20`，须在当前时间 2 小时后至 14 天内。确认发布前会核对所选模式和时间。

旧客户端调用图文预演时请去掉 `cover` 参数。图文直接使用平台默认封面。

浏览器导航、点击、输入和上传前会等待随机的 0.8–1.5 秒。

发布时如果抖音要求本人验证，请以 `DOUYIN_HEADLESS=0` 启动 MCP 服务。
`confirm_*` 返回 `verification_required` 和 `publish_id` 后，保持同一个 MCP
服务进程与浏览器窗口运行，在原窗口完成短信验证或原设备扫码。然后调用
`check_publish_status(publish_id)` 查询。若返回 `unconfirmed`，可稍后再查，
或在作品管理中核对。关闭发布标签页后仍可用原 ID 做一次最后查询。
挂起的提交最多阻塞后续发布 30 分钟，超时自动清除并返回
`pending_expired`；也可以在作品管理核对后用
`check_publish_status(publish_id, force_clear=True)` 提前放弃。两种情况
都不代表提交失败，重新提交前务必先核对，避免重复发布。

## 本地安装

```bash
cd douyin-mcp-py
python3 -m venv .venv
.venv/bin/pip install -e .          # Windows: .venv\Scripts\pip
.venv/bin/playwright install chromium
```

想用本机已装的 Chrome（指纹更接近真人）：设置环境变量
`DOUYIN_BROWSER_CHANNEL=chrome`，可跳过 chromium 下载。

### 从一条视频链接转写

1. 选定一条视频。私密作品使用已有抖音网页登录态。
2. 调用 `capture_video_audio(video_url)`，支持抖音视频直链和视频分享短链。工具包自带标签页录音扩展。录音时会在 MCP 管理的浏览器中临时加载扩展，只授权本次指定标签页的音频。录音结束后卸载扩展。
3. `ok=true` 时，将返回的 `audio_path` 原样传给 `transcribe_media(media_file=audio_path, model="small")`。录音保存在 `data/audio/`，文稿保存在 `data/transcripts/`。

录制需要支持扩展调试接口的有头 Chromium 与 FFmpeg。安装步骤会下载配套 Chromium。将 FFmpeg 放入 PATH 或 Python 解释器所在目录。转写另外需要 `openai-whisper` 和相应模型。录制按实际播放时长运行，单条上限为 15 分钟，客户端工具超时建议设为 1800 秒。

`no_audio` 表示解码后没有有效信号。`verification_required` 会中止本次录音并保留验证标签页。请在当前浏览器中手动完成验证，之后由用户决定是否重新调用。遇到 `unknown_risk` 时暂停后续操作并报告返回的 `risk`。`DOUYIN_AUDIO_CAPTURE=0` 可关闭录音和浏览器的扩展调试接口。

### 同类作品数据与口播文案分析

1. 调用 `collect_peer_data(keyword="OPC", limit=5, sort_by="likes", video_only=True, persist=False)`。返回作者、标题、话题、发布时间、视频链接和平台提供的互动指标。按点赞排序的范围是本次搜索样本。
2. 等待至少 5 秒，对选定的作品调用 `capture_video_audio(video_url)`。录音成功后再等至少 5 秒，将 `audio_path` 交给 `transcribe_media`，取得带时间戳的简体口播原稿。
3. Agent 用搜索结果的 `video_id` 与录音和转写结果中的 `work_id` 对齐。逐条分析开场、论点、结构、案例和行动引导，再结合样本的互动数据做横向比较。引用文稿时给出作品链接和时间戳，标明缺失指标和未取得文稿的样本。

标题和发布描述可用于筛选。口播分析使用音轨转写的正文。MCP 返回样本和原始数据，接入的 Agent 输出分析。每条录音独立调用，出现验证或其他风控信号时暂停流程。

可直接对 Agent 说：「搜关键词 OPC，按点赞选 5 条候选。对选定的作品逐条转写口播，结合每条点赞、评论和收藏，分析开场、内容结构以及常见的结尾引导。结论附原视频链接和口播时间戳。」

### 自有作品详情分析

先用 `collect_snapshot(persist=False)` 取得作品 ID，再调用 `get_own_work_insights` 读取详情。可用板块为 `overview`（总览）、`traffic`（流量分析）、`audience`（观众分析）、`comment_keywords`（评论热词）和 `comments`（评论管理已加载的评论）。省略 `sections` 时读取全部板块。

例如 `get_own_work_insights(work_id="7720000000000000000", sections=["traffic", "audience"])`。把示例 ID 换成你自己的作品 ID。

百分比以页面数值和单位返回，例如 `{"value": 60, "unit": "%", "display": "60.00%"}`。`no_data` 表示平台明确显示暂无数据或返回了空结果，`unavailable` 表示本次未取得该板块。界面提供的样本门槛一并返回。以「万」「亿」缩写的数字保留显示值，精确数值为 `null`。总览趋势保留平台时间点和最早、最晚时间。评论管理只读取当前页加载的批次，需要更多一级评论时可调用 `fetch_own_work_comments`。

## 确认模式与自主运营

由部署者在 MCP 客户端的启动环境里设置 `DOUYIN_CONFIRM_MODE`。默认 `manual`，未设置或值非法会在启动日志提示并回退到 `manual`。

- `manual` 要求 Agent 展示完整预览，包括发布内容、可见范围、封面、话题，或评论对象和回复正文，并等用户明确确认。
- `auto` 允许 Agent 在部署者授权范围内审阅 `prepare` 的结果后自行持令牌确认。发布和回复前，Agent 应先核对人设档案和运营禁区。

两种模式都需要一次性令牌。触发本人验证或平台风控时，本次写操作停止。Agent 应通知用户，待用户手动处理后先核对既有操作结果。发布或回复结果为 `unconfirmed` 时，先查作品或评论线程，避免重复提交。两种模式的写入尝试都追加到运行数据目录的 `operation-log.jsonl`（源码运行默认在 `data/` 下），记录时间、模式、操作、摘要、目标 ID、结果和风险。日志保留本机。

账号人设、运营风格、选题偏好和历史教训由 Agent 维护，例如放在 Agent 工作区的 `persona.md`。MCP 只提供工具。定时任务同样由 Agent 调度，MCP 的 `publish_at` 用于把单条作品交给抖音排期。常见自主运营配置是 Agent 定时任务读取人设档案，再按部署者设定的范围调用 MCP。

以 Codex 的 MCP 启动环境为例，可在该服务已有的 `env` 配置中加入下列字段。

```toml
[mcp_servers.douyin_mcp_private.env]
DOUYIN_CONFIRM_MODE = "auto"
```

应用设置后重启对应 MCP 服务。使用 WorkBuddy 或其他 JSON 配置客户端时，将同名键添加到该服务的 `env` 对象。

## 运行

stdio 模式（给本地 MCP 客户端用）：

```bash
.venv/bin/python -m douyin_mcp
```

HTTP 模式（Streamable HTTP，仅 127.0.0.1，强制 token）：

```bash
export DOUYIN_MCP_TOKEN="$(openssl rand -hex 24)"   # 只放环境变量，别写文件
.venv/bin/python -m douyin_mcp --http               # http://127.0.0.1:18070/mcp
```

常用环境变量：`DOUYIN_HEADLESS=1`（默认 0，方便本地扫码看窗口）、
`DOUYIN_BROWSER_CHANNEL=chrome`、`DOUYIN_MEDIA_DIR`、`DOUYIN_PROFILE_DIR`、
`DOUYIN_HTTP_PORT`、`DOUYIN_AVOID_FOCUS_STEAL`（默认 1）。

## MCP 客户端配置示例

```json
{
  "mcpServers": {
    "douyin": {
      "command": "/path/to/douyin-mcp-py/.venv/bin/python",
      "args": ["-m", "douyin_mcp"],
      "env": {
        "PYTHONPATH": "/path/to/douyin-mcp-py/src",
        "DOUYIN_BROWSER_CHANNEL": "chrome"
      }
    }
  }
}
```

## 不抢焦点（有头模式）

默认保持有头窗口，但自动化不抢操作系统焦点：常规发布/搜索/查状态
不会把 Chrome 弹到前台，窗口在后台也能正常渲染（已关后台节流、
页面 focus 模拟；Windows 上启动/开新标签后会把焦点还给原窗口）。
只有扫码登录和需要本人手动验证时，窗口才会主动弹到前台提醒。
不想用这个行为可设 `DOUYIN_AVOID_FOCUS_STEAL=0` 恢复原样；
它不是最小化、也不是无头，窗口仍是正常可见窗口。

## 扫码登录流程

1. 调 `get_login_qrcode("creator")`，用抖音 App 扫返回的二维码；
2. 调 `check_login_status("creator")` 确认已登录；
3. 登录态保存在 profile 里，重启服务不用重扫（过期/被踢后重扫）。

## 验证

```bash
.venv/bin/python -m pytest tests/ -q     # 路径穿越 + 确认 token 单元测试
.venv/bin/python scripts/smoke_test.py   # stdio 连通性 + 工具清单 + 登录状态
```

## 封面上传策略

抖音封面编辑器可能弹出「封面上传失败，请稍后重试」，且相关请求
（ApplyImageUpload / CommitImageUpload）HTTP 仍是 200——抖音接口常用
200 + JSON 错误码表示业务失败。为此发布流程内置：

- **响应捕获**：监听封面相关请求，记录状态码 + 响应体摘要（截断、
  脱敏，不记 cookie/token）。失败时返回 dict 的
  `cover.responses.failures[].body_excerpt` 里能看到后端错误码/信息，
  日志里也会打 warning。复现封面问题时先看这里。
- **弹窗处理**：发布前检测封面编辑弹窗，轮询等待上传完成；失败
  自动重试一次（重新选择封面图）；仍失败按策略降级或中止，
  不会无限重试，也不会带着弹窗点发布。**显式传入的 cover 例外**：
  喂不进封面编辑器、或重试后仍无法确认已应用时，直接中止发布并
  明确报错，绝不静默改用默认封面；封面文件只喂弹窗内的文件输入框，
  不会误替换图文自身的素材。
- **prepare 预校验**：显式传入的 `cover` 在 prepare 阶段校验格式
  （按文件头识别，webp/gif 等直接报错提示转 jpg/png）、大小与
  比例（3:4 或 4:3 之外给警告）。未传 cover 时对第一张图做同样的
  检查并把警告放进返回的 `cover_check`。

配置项（环境变量）：

| 变量 | 默认 | 说明 |
|---|---|---|
| `DOUYIN_COVER_POLICY` | `fallback` | 仅对抖音自动弹出的隐式封面生效：`fallback`=失败时关弹窗用默认封面继续发布；`abort`=中止不发布并截图。显式 cover 失败一律中止 |
| `DOUYIN_COVER_WAIT_TIMEOUT_MS` | `30000` | 等待封面上传完成的最长毫秒数 |
| `DOUYIN_COVER_POLL_INTERVAL_MS` | `500` | 弹窗状态轮询间隔 |
| `DOUYIN_COVER_MAX_RETRIES` | `1` | 封面失败重试次数（钳制 0–2） |

## 已知限制

- 选择器是基于公开页面结构的最佳猜测，抖音改版即失效；工具会降级
  返回截图/原始文本便于调试，修 `src/douyin_mcp/selectors.py` 即可。
- 视频和文章的封面控件随抖音页面变化。封面操作失败时可检查返回的截图与 `cover.responses`。
- 云端不可用（风控），定位本地单账号使用；多账号需多实例隔离 profile。
- 搜索解析字段有限（标题/原始行/链接），点赞数等未结构化。
