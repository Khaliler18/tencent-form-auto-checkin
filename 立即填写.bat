@echo off
chcp 65001 >nul
choice /c YN /n /m "确认立即打开收集表填写并提交？按 Y 确认 / N 取消: "
if errorlevel 2 exit /b 0
call "%~dp0_run.bat" --headed --anytime
