# douyin-mcp-py（原型）

Clean-room 抖音 MCP 原型：Python + Playwright + 官方 MCP SDK（FastMCP）。
只参考同类工具的设计思路（扫码登录、持久化 profile、两步确认发布），
未复制任何现有开源项目代码。

## ⚠️ 风险提示（先读）

- 这是**非官方浏览器自动化**，违反抖音用户协议的可能性存在，账号有被
  限流、验证、封禁的风险。只用**你自己的账号**，低频使用，后果自负。
- **必须在本地电脑运行**。抖音对云端 IP/自动化环境风控严格：云端扫码
  二维码会直接判过期、触发安全验证。不要把服务部署到云服务器上托管
  登录态。
- 登录态保存在 `data/browser-profile/`，等同于账号凭证：不要提交到
  Git、不要分享、不要让别人访问。HTTP 模式只监听 127.0.0.1 且强制
  Bearer token，但仍不应暴露到局域网/公网。
- 发布是两步式（prepare → confirm），未确认绝不发布；第一版不能设置
  可见范围，发布保留创作者中心页面默认值，确认前请想清楚。

## 工具清单

| 工具 | 说明 |
|---|---|
| `check_login_status(surface)` | surface=creator/web，判断是否已登录，尽量返回昵称 |
| `get_login_qrcode(surface)` | 截取登录二维码返回图片；找不到时返回整页截图调试 |
| `search_posts(keyword, limit)` | 网页版搜索，解析失败降级返回原始文本摘要 |
| `prepare_publish_image_text(title, images, description, tags)` | 校验媒体文件，返回预览 + 一次性确认 token |
| `confirm_publish_image_text(confirm_token)` | 带 token 才真正上传发布图文 |
| `prepare_publish_video(title, video, description, tags)` | 同上，视频版 |
| `confirm_publish_video(confirm_token)` | 带 token 才真正上传发布视频 |
| `delete_cookies()` | 清除浏览器 profile（退出登录） |

媒体文件必须放在 `data/media/` 内（防路径穿越），prepare 时传相对路径
如 `cover.jpg`。

## 本地安装

```bash
cd douyin-mcp-py
python3 -m venv .venv
.venv/bin/pip install -e .          # Windows: .venv\Scripts\pip
.venv/bin/playwright install chromium
```

想用本机已装的 Chrome（指纹更接近真人）：设置环境变量
`DOUYIN_BROWSER_CHANNEL=chrome`，可跳过 chromium 下载。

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
`DOUYIN_HTTP_PORT`。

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

## 扫码登录流程

1. 调 `get_login_qrcode("creator")`，用抖音 App 扫返回的二维码；
2. 调 `check_login_status("creator")` 确认已登录；
3. 登录态保存在 profile 里，重启服务不用重扫（过期/被踢后重扫）。

## 验证

```bash
.venv/bin/python -m pytest tests/ -q     # 路径穿越 + 确认 token 单元测试
.venv/bin/python scripts/smoke_test.py   # stdio 连通性 + 工具清单 + 登录状态
```

## 已知限制

- 选择器是基于公开页面结构的最佳猜测，抖音改版即失效；工具会降级
  返回截图/原始文本便于调试，修 `src/douyin_mcp/selectors.py` 即可。
- 不能设置可见范围/定时发布/封面/话题选择器（话题以 #文本 拼进描述）。
- 云端不可用（风控），定位本地单账号使用；多账号需多实例隔离 profile。
- 搜索解析字段有限（标题/原始行/链接），点赞数等未结构化。
