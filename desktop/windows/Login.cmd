@echo off
setlocal
set "douyin_python=%LOCALAPPDATA%\DouyinMcpPrivate\runtime\Scripts\python.exe"
if not exist "%douyin_python%" (
    echo Run Install.cmd before starting the login helper.
    pause
    exit /b 1
)
"%douyin_python%" -I -X utf8 "%~dp0desktop_setup.py" login
set "login_exit=%errorlevel%"
pause
exit /b %login_exit%
