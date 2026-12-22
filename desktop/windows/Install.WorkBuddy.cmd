@echo off
setlocal
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -File "%~dp0Install.ps1" -Client workbuddy %*
set "install_exit=%errorlevel%"
pause
exit /b %install_exit%
