@echo off
setlocal
chcp 65001 >nul
set "PYTHONUTF8=1"
pushd "%~dp0" || (echo 无法进入脚本所在目录。 & pause & exit /b 1)

set "PYEXE="
if exist "%~dp0.venv\Scripts\python.exe" set "PYEXE=%~dp0.venv\Scripts\python.exe"
if not defined PYEXE if exist "%~dp0venv\Scripts\python.exe" set "PYEXE=%~dp0venv\Scripts\python.exe"

if defined PYEXE (
    "%PYEXE%" "%~dp0auto_checkin.py" %*
) else (
    where python >nul 2>&1
    if errorlevel 1 (
        where py >nul 2>&1
        if errorlevel 1 (
            echo 未找到 Python，请先安装 Python 3.10 及以上版本，或在本目录创建 .venv 虚拟环境。
            echo.
            pause
            popd
            exit /b 1
        )
        py -3 "%~dp0auto_checkin.py" %*
    ) else (
        python "%~dp0auto_checkin.py" %*
    )
)
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" (
    echo.
    echo 执行失败（退出码 %RC%）。若涉及计划任务或权限问题，请尝试以管理员身份重新运行本脚本。
)
echo.
pause
popd
exit /b %RC%
