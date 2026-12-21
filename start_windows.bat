@echo off
setlocal enabledelayedexpansion
chcp 65001 >nul
set "PYTHONUTF8=1"
cd /d "%~dp0"

echo ============================================================
echo   TikTok 直播工作台 - 多账号中文精简安全版 (v3.3.0)
echo ============================================================
echo.

where py >nul 2>&1
if %errorlevel%==0 (
    set "PY_CMD=py -3"
) else (
    where python >nul 2>&1
    if %errorlevel%==0 (
        set "PY_CMD=python"
    ) else (
        echo [错误] 未检测到 Python 3。请先安装 Python 3.10 或更高版本：
        echo        https://www.python.org/downloads/windows/
        echo        安装时请务必勾选 "Add python.exe to PATH"。
        pause
        exit /b 1
    )
)

if not exist ".venv\Scripts\python.exe" (
    echo [1/3] 首次运行，正在创建独立虚拟环境 .venv ...
    %PY_CMD% -m venv .venv
    if errorlevel 1 (
        echo [错误] 创建虚拟环境失败，请检查 Python 安装是否完整。
        pause
        exit /b 1
    )
)

set "VENV_PY=.venv\Scripts\python.exe"

echo [2/3] 正在检查并安装依赖（首次运行可能需要 1~3 分钟）...
"%VENV_PY%" -c "import PySide6, qfluentwidgets, curl_cffi, websockets, truststore, packaging, requests, socks, win32crypt" >nul 2>&1
if errorlevel 1 (
    "%VENV_PY%" -m pip install --upgrade pip
    "%VENV_PY%" -m pip install -r requirements.txt
    if errorlevel 1 (
        echo [错误] 依赖安装失败，请检查网络连接后重试。
        pause
        exit /b 1
    )
)

if not exist "bin\ffmpeg.exe" (
    where ffmpeg >nul 2>&1
    if errorlevel 1 (
        echo [提示] 未在 bin\ffmpeg.exe 或系统 PATH 中检测到 FFmpeg。
        echo        开播启动本地签名代理需要 FFmpeg，请将 ffmpeg.exe 放到本目录的 bin\ 文件夹中，
        echo        或使用 build_windows.bat 打包（打包时会自动下载并内置 FFmpeg）。
        echo.
    )
)

echo [3/3] 正在启动多账号直播工作台...
"%VENV_PY%" Launcher.py
set "EXIT_CODE=%errorlevel%"
if not "%EXIT_CODE%"=="0" (
    echo.
    echo [提示] 程序异常退出（退出码 %EXIT_CODE%）。
    pause
)
exit /b %EXIT_CODE%
