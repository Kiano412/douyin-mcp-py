# 抖音 MCP for WorkBuddy

适用于 Windows 桌面版 WorkBuddy。包内包含 0.4.0 版抖音 MCP，使用本机 Python 3.11 或更新版本启动。首次安装会下载 Python 依赖和 Chromium。

## 安装

1. 退出 WorkBuddy，完整解压 ZIP，双击 Install.cmd。
2. 看到「MCP 工具已加载」和「安装完成」后，打开 WorkBuddy，查看自定义 MCP 连接器。配置项名为 douyin-mcp-private。
3. 开一个会话，让 WorkBuddy 调用 check_login_status(surface="creator")。第一次使用时，可让它调用 get_login_qrcode，在抖音 App 里扫码。

安装器会把该服务合并到用户目录下的 .workbuddy/mcp.json。已有 Codex 版时，两边使用同一个 %LOCALAPPDATA%\DouyinMcpPrivate\data 目录。切换客户端之前，先结束另一个客户端的抖音任务并关闭它占用的抖音浏览器窗口，一个浏览器配置同一时间由一个进程使用。

若安装器找不到 Python，在解压目录的 PowerShell 中运行下列命令，把路径换成你的 Python 路径。

    .\Install.cmd -PythonExe "C:\path\to\python.exe"

## 验证工具

可以对 WorkBuddy 说「用抖音 MCP 检查登录，然后只读查看一条自有作品的流量分析」。接着可测试录音、Whisper 转写，或预演发布。确认发布前请先审阅作品和可见范围。

网页录音需要 FFmpeg。请把 FFmpeg 加入 PATH 或将 ffmpeg.exe 放到 %LOCALAPPDATA%\DouyinMcpPrivate\runtime\Scripts。Whisper 转写还需要另行安装 Whisper 和语音模型。遇到抖音验证请在保留的浏览器中手动处理。

其他支持本机 stdio MCP 的 Agent 可使用 .workbuddy/mcp.json 中此服务的 command、args 和 env，按该客户端的要求导入。WorkBuddy 的 timeout 字段使用毫秒。其他客户端的超时字段和单位以各自文档为准。

[WorkBuddy 连接器文档](https://open.workbuddy.cn/docs/connector)
