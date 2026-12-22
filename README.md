<div align="center">

# douyin-mcp-py

**让你的 Agent 真正自己运营一个抖音账号——采集、分析、发布、回评论，像有个真人在运营。**

<p>
  <img src="https://img.shields.io/badge/MCP-FastMCP-blue" alt="MCP" />
  <img src="https://img.shields.io/badge/Python-3.11%2B-brightgreen" alt="Python 3.11+" />
  <img src="https://img.shields.io/badge/Playwright-Chromium-orange" alt="Playwright" />
  <img src="https://img.shields.io/badge/Confirm-manual%20%7C%20auto-lightgrey" alt="Confirm modes" />
  <a href="./LICENSE"><img src="https://img.shields.io/badge/License-MIT-lightgrey" alt="MIT License" /></a>
</p>

[为什么用它](#为什么用它) · [它能做什么](#它能做什么) · [自主运营](#自主运营模式) · [快速开始](#快速开始) · [工具清单](#工具清单) · [已知限制](#已知限制)

</div>

---

## 为什么用它

大多数抖音 MCP 只能当工具：你喊一句，它动一下。运营一个账号不是这样——真人运营有日程、有风格、会看数据、会回评论、会研究同类账号在发什么。

douyin-mcp-py 的理念是：**MCP 提供完整的运营手脚，Agent 提供大脑和习惯。** 定时任务、人设档案、选题判断都放在 Agent 侧（主流 Agent 都支持），MCP 只负责感知和执行，并如实报告发生了什么——包括风险信号。自主到什么程度，由部署者在配置里决定，不由 Agent 自己决定。

### 核心优势

1. **运营闭环齐全，不只发布**
   采集自己账号数据与作品洞察、研究同类品牌作品并转写口播、发布图文/视频/文章、回复自己作品的评论——运营要用的动作都在。
2. **默认安全，显式开启才自主**
   默认 `manual` 模式：每次发布和回复都要人工确认。部署者显式设置 `DOUYIN_CONFIRM_MODE=auto` 后，Agent 才可自行确认。开关是环境变量，不是工具参数，Agent 不能自己给自己授权。
3. **风险如实报告，不替你做决定**
   不设发布频率限制、不给风险评分。遇到本人验证或风控提示，任何模式下都立即停止并返回结构化风险信号，交回给人处理。
4. **登录态只在本地**
   持久化浏览器 profile 保存在本机 `data/browser-profile/`，不上传、不回传给 Agent。必须在本地电脑运行，云端 IP 会触发抖音风控。
5. **写操作全留痕**
   每次发布、改可见度、回复评论都追加到 `data/operation-log.jsonl`，人工看日报就是看这个文件。

---

## 它能做什么

```mermaid
flowchart LR
    A[Agent 定时任务] --> B[采集: 自己数据 + 同类作品]
    B --> C[分析: 洞察 + 口播转写]
    C --> D[创作: 按人设档案选题写稿]
    D --> E{确认模式}
    E -->|manual| F[人工确认后发布]
    E -->|auto| G[Agent 自行确认发布]
    F --> H[回评论 + 数据回收]
    G --> H
    H --> A
```

- **看自己**：账号快照、作品列表与状态、单条作品洞察（流量、观众、评论热词）、自己作品的评论。
- **看同类**：按关键词采集同类品牌作品，录制选定作品的音轨并转写成带时间戳的口播文稿，供 Agent 分析选题与话术。
- **发内容**：图文、视频、纯文字文章，支持封面、话题、可见度（默认仅自己可见，公开必须显式指定）、定时发布。
- **做互动**：回复自己作品下的评论。不做私信。

---

## 自主运营模式

三件套，缺一不可：

1. **Agent 定时任务**：由 Agent 侧调度（每天采集、隔天发布等），MCP 不内置定时。
2. **人设档案**：账号定位、风格、选题偏好、禁区、历史教训，维护在 Agent 工作区，MCP 不存储不读取。Agent 发布和回复前先读人设，保持风格一致。
3. **确认模式开关**：在 MCP 客户端启动环境中设置后重启服务生效。

```json
{"env": {"DOUYIN_CONFIRM_MODE": "auto"}}
```

`auto` 模式下 Agent 可在校验通过后自行确认发布与回复；出现风险信号时仍会停止并通知你。日常使用建议先用 `manual` 跑顺流程，再切 `auto`。

---

## 快速开始

环境要求：Windows / macOS / Linux 本地电脑，Python 3.11+。

```bash
git clone https://github.com/Kiano412/douyin-mcp-py.git
cd douyin-mcp-py
pip install -e .
playwright install chromium
```

在 MCP 客户端（Codex、Claude Code、Cursor 等）中以 stdio 方式接入，首次使用时调用 `get_login_qrcode` 扫码登录，登录态自动持久化，后续启动不用重复扫码。视频发布耗时较长，建议把客户端工具超时设为 1800 秒。

媒体文件（图片、视频、封面）放在 `data/media/` 内，prepare 时传相对路径。

---

## 工具清单

| 工具 | 说明 |
|---|---|
| `check_login_status` / `get_login_qrcode` | 检查登录态 / 获取扫码登录二维码 |
| `prepare_delete_cookies` / `delete_cookies` | 两步确认退出登录 |
| `prepare_publish_image_text` / `prepare_publish_video` / `prepare_publish_article` | 预演发布，返回预览与一次性确认令牌 |
| `confirm_publish` | 凭令牌确认发布 |
| `check_publish_status` | 查询作品发布、审核与可见状态 |
| `prepare_set_visibility` / `confirm_set_visibility` | 两步确认修改作品可见度 |
| `collect_snapshot` | 采集自己账号与作品数据快照 |
| `get_own_work_insights` | 自有作品洞察：总览、流量、观众、评论热词 |
| `fetch_own_work_comments` | 读取自己作品的评论 |
| `prepare_reply_comment` / `confirm_reply_comment` | 两步确认回复自己作品的评论 |
| `collect_peer_data` / `analyze_peer_data` | 采集与分析同类品牌作品数据 |
| `search_posts` | 网页版关键词搜索 |
| `capture_video_audio` | 录制选定作品正常播放时的音轨 |
| `transcribe_media` / `list_transcripts` | 本地转写为带时间戳文稿 / 列出已有转写 |
| `extract_transcript` | 通过官方 CLI 查询自有作品已有文稿 |
| `collect_favorites` | 采集收藏列表 |

发布与回复均为两步式（prepare → confirm），令牌 10 分钟有效、一次性。可见度默认 `private`（仅自己可见），公开必须显式传 `visibility="public"`。

---

## 已知限制

- `collect_favorites` 目前只能拿到收藏作品 ID，部分描述与统计字段缺失，修复中。
- `extract_transcript` 对无音轨、私密作品返回 `item_id not available`，有口播的公开样本尚缺；手头有原始文件时用 `transcribe_media` 本地转写。
- 抖音页面改版可能导致选择器失效，需要跟随维护。
- 好友可见状态无真实样本，状态查询对该情形返回 unknown。

---

## 风险提示

- 这是**非官方浏览器自动化**，存在违反抖音用户协议、账号被限流/验证/封禁的可能。
- 本项目仅供个人学习研究，录制与转写内容不得分发或用于商业用途。
- 登录态保存在 `data/browser-profile/`，等同账号凭证：不要提交到 Git、不要分享。HTTP 模式只监听 127.0.0.1 并强制 Bearer 鉴权，仍不应暴露到局域网或公网。
- Clean-room 实现：只参考同类工具的设计思路，未复制任何现有开源项目代码。

## License

[MIT](LICENSE)
