@echo off
chcp 65001 >nul
cd /d %~dp0
python --version || (echo 请先安装 Python 3.11+ 并勾选 Add to PATH & pause & exit /b)
if not exist .venv python -m venv .venv
.venv\Scripts\pip install -e .
.venv\Scripts\playwright install chromium
echo.
echo 安装完成。运行冒烟测试：
echo 网页录音需要 FFmpeg。请将 ffmpeg.exe 放在 Python 的 Scripts 目录或加入 PATH。
.venv\Scripts\python scripts\smoke_test.py
pause
