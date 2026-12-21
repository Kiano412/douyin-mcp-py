# 抖音创作者中心 Codex 桌面私测

版本 `0.3.2`，适用于 Windows 上的 Codex 桌面版。安装时需要联网下载 Python 依赖和 Chromium。安装器会查找可用的 Python 3.11 或更新版本，包括已注册的 Python 和 Conda 环境。需要时从 [Python 官网](https://www.python.org/downloads/windows/) 安装，并勾选 **Add python.exe to PATH**。

## 1. 安装或升级

1. 退出 Codex，完整解压 ZIP，双击 **Install.cmd**。看到「MCP 工具已加载」和「安装完成」后按任意键退出。
2. 已安装旧版时，安装器会用 Codex CLI 更新插件并清理旧版缓存。浏览器登录态、素材和采集结果保存在 `%LOCALAPPDATA%\DouyinMcpPrivate\data`。
3. 首次安装，或安装窗口提示无法自动更新时，重开 Codex，在 **插件（Plugins）** 中选择安装窗口提示的目录，安装 **抖音创作者中心（私测）**。

重复运行同一份安装包时，安装器会先自检。自检通过就复用运行环境；自检失败会重新安装依赖并修复。若提示另一个安装正在运行，等待它完成即可。

## 2. 在 Agent 内登录

接入本机 MCP 后，在 Codex 或支持本地 MCP 的 Agent 中打开新会话，发送这句。

> 用 `check_login_status(surface="creator")` 检查抖音创作者中心登录。需要登录的话，请打开扫码页，等我在手机确认后再检查昵称和状态。

Agent 调用 `get_login_qrcode(surface="creator")` 后，用抖音 App 扫浏览器窗口中的二维码并在手机确认，再告诉 Agent「扫完了」。如果客户端显示了二维码图片，也可以直接扫图片。Agent 会再调 `check_login_status`，看到 `logged_in=true` 后核对昵称。二维码过期时可以请 Agent 打开新的扫码页。

`Login.cmd` 是备用登录入口。需要使用它时，先退出占用专用浏览器配置的客户端，双击脚本扫码，在手机确认后按 Enter。

## 3. 放素材和预演

把图片或视频放进 `%LOCALAPPDATA%\DouyinMcpPrivate\data\media`。在 Codex 调用 `prepare_publish_image_text` 或 `prepare_publish_video` 查看预览。三个设置分别是 `visibility`、`allow_download`、`publish_at`。例如 `visibility="private"` 表示仅自己可见，`allow_download=false` 表示不允许保存，`publish_at` 用北京时间 `YYYY-MM-DD HH:MM`。

私测验收做到预览即可。正式提交时使用 `confirm_publish(confirm_token)`。
如果确认工具返回 `unconfirmed` 和 `publish_id`，用同一个 ID 调用 `check_publish_status` 跟进这次提交。

## 4. 单条视频录音和转写

把选定的抖音视频链接交给 Agent 调用 `capture_video_audio`。安装包已包含录音扩展，运行时临时加载，私密作品沿用当前账号的网页登录态。请在本机安装 FFmpeg 并加入 PATH，或将 `ffmpeg.exe` 放入插件运行环境的 `Scripts` 目录。录音成功后，将 `audio_path` 交给 `transcribe_media`。转写需要另外安装 Whisper 和模型。录制与转写内容仅供个人学习研究，使用者自行承担与平台规则相关的风险。

做同类作品分析时，先用 `collect_peer_data` 按关键词选取视频，再逐条录音和转写。让 Agent 用作品 ID 对齐搜索返回的互动数据与带时间戳的口播原稿，结合两者写出分析。

## 5. 读取自有作品详情

先调用 `collect_snapshot(persist=False)` 找到作品 ID，再调用 `get_own_work_insights(work_id=...)` 查看总览、流量分析、观众分析、评论热词和评论管理当前页。可传 `sections=["traffic", "audience"]` 只读流量和观众板块。遇到平台验证时，工具会保留页面，请手动完成验证后再调用。

## 排查

- **目录没出现**。完全退出 Codex，再打开插件页面。已经有个人插件目录时，安装窗口会显示原目录的名字。可检查 `%USERPROFILE%\.agents\plugins\marketplace.json` 中是否有 `douyin-mcp-private`。
- **安装失败**。保留命令窗口的完整输出。已有 Python 但安装器找不到时，在解压目录打开 PowerShell，运行 `.\Install.cmd -PythonExe "C:\path\to\python.exe"`，把路径换成你的 `python.exe` 实际位置。Chromium 下载失败时，确认网络可用后重跑 `Install.cmd`。
- **插件读不到登录态**。先检查是否仍在同一个本机会话，或二维码是否已过期。浏览器已占用时，退出其他使用同一专用浏览器配置的客户端，再调用扫码工具。
- **卸载**。在桌面插件页移除 **抖音创作者中心（私测）**。登录态和素材保存在 `%LOCALAPPDATA%\DouyinMcpPrivate\data`。

[OpenAI 本地插件安装文档](https://developers.openai.com/plugins/build/plugins#install-a-local-plugin-manually)
