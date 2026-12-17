# 抖音创作者中心 Codex 桌面私测

版本 `0.3.0`，适用于 Windows 上的 Codex 桌面版。安装时需要联网下载 Python 依赖和 Chromium。安装器会查找可用的 Python 3.11 或更新版本，包括已注册的 Python 和 Conda 环境。需要时从 [Python 官网](https://www.python.org/downloads/windows/) 安装，并勾选 **Add python.exe to PATH**。

## 1. 安装和扫码

1. 退出 Codex，完整解压 ZIP，双击 **Install.cmd**。看到「MCP 工具已加载」和「安装完成」后按任意键退出。
2. 双击 **Login.cmd**。用小奇或自己的测试账号从抖音 App 扫码，在手机上确认。等创作者中心显示已登录，回到命令窗口按 Enter。
3. 确认输出中有 `"logged_in": true`，并核对昵称。登录助手结束后会关闭浏览器，保存会话供 Codex 使用。出现本人验证时在抖音页面手动完成。

## 2. 在 Codex 启用和验收

1. 完全退出并重开 Codex 桌面版。打开 **插件（Plugins）**，在来源中选择安装窗口提示的目录，首次创建时叫 **抖音 MCP 私测**。
2. 安装 **抖音创作者中心（私测）**，新开一个本机 Codex 会话。
3. 发送这句做只读验收。

   > 调用抖音创作者中心插件的 `check_login_status`，参数 `surface="creator"`，告诉我 `logged_in` 和昵称。只检查登录。

4. 关掉并重开 Codex，在新会话重复该检查。再次得到 `logged_in=true` 就验证了这台机器的会话持久化。

## 3. 放素材和预演

把图片或视频放进 `%LOCALAPPDATA%\DouyinMcpPrivate\data\media`。在 Codex 调用 `prepare_publish_image_text` 或 `prepare_publish_video` 查看预览。三个设置分别是 `visibility`、`allow_download`、`publish_at`。例如 `visibility="private"` 表示仅自己可见，`allow_download=false` 表示不允许保存，`publish_at` 用北京时间 `YYYY-MM-DD HH:MM`。

私测验收做到预览即可。正式提交时使用 `confirm_publish(confirm_token)`。
如果确认工具返回 `unconfirmed` 和 `publish_id`，用同一个 ID 调用 `check_publish_status` 跟进这次提交。

## 排查

- **目录没出现**。完全退出 Codex，再打开插件页面。已经有个人插件目录时，安装窗口会显示原目录的名字。可检查 `%USERPROFILE%\.agents\plugins\marketplace.json` 中是否有 `douyin-mcp-private`。
- **安装失败**。保留命令窗口的完整输出。已有 Python 但安装器找不到时，在解压目录打开 PowerShell，运行 `.\Install.cmd -PythonExe "C:\path\to\python.exe"`，把路径换成你的 `python.exe` 实际位置。Chromium 下载失败时，确认网络可用后重跑 `Install.cmd`。
- **插件读不到登录态**。退出 Codex，关闭这套插件弹出的创作者中心窗口，再执行 `Login.cmd`。扫码后等待窗口退出，重开 Codex，从新会话检查。浏览器已占用提示通常意味着另一个会话还在用这个专用 profile。
- **更新或卸载**。更新时先退出 Codex，再解压新版、重跑 `Install.cmd`，然后在桌面插件页重新安装。卸载时在插件页移除插件即可停止使用。登录态和素材保存在 `%LOCALAPPDATA%\DouyinMcpPrivate\data`。

[OpenAI 本地插件安装文档](https://developers.openai.com/plugins/build/plugins#install-a-local-plugin-manually)
