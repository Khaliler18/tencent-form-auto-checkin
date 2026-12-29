@echo off
chcp 65001 >nul
choice /c YN /n /m "确认删除每日自动填写定时任务？按 Y 确认 / N 取消: "
if errorlevel 2 exit /b 0
call "%~dp0_run.bat" --remove-task
