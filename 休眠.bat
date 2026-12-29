@echo off
chcp 65001 >nul
choice /c YN /n /m "确认立即休眠电脑（相当于关机，稍后可被定时任务唤醒）？按 Y 确认 / N 取消: "
if errorlevel 2 exit /b 0
shutdown /h
if errorlevel 1 (
    echo.
    echo 休眠失败，请确认已启用休眠：以管理员身份运行 powercfg /hibernate on
    pause
    exit /b 1
)
