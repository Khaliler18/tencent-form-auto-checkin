@echo off
setlocal
chcp 65001 >nul
pushd "%~dp0"
if not exist "config.json" if exist "config.example.json" copy /y "config.example.json" "config.json" >nul
if not exist "config.json" (
    echo 未找到 config.json，请先把 config.example.json 复制为 config.json 并按说明填写。
    pause
    popd
    exit /b 1
)
start "" notepad "%~dp0config.json"
popd
