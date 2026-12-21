@echo off
setlocal enabledelayedexpansion
chcp 65001 >nul
set "PYTHONUTF8=1"
set "APP_VERSION=3.2.7"
set "BUILD_TYPE=Release"
if not "%~1"=="" set "APP_VERSION=%~1"
if not "%~2"=="" set "BUILD_TYPE=%~2"
cd /d "%~dp0"

echo ============================================================
echo   TikTok 直播推流码生成器 - Windows 独立 EXE 一键打包工具
echo   版本: %APP_VERSION%  模式: %BUILD_TYPE%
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
        echo [错误] 未检测到 Python 3。请先安装 Python 3.11~3.13（64 位）。
        pause
        exit /b 1
    )
)

if not exist ".venv-build\Scripts\python.exe" (
    echo [1/4] 正在创建打包虚拟环境 .venv-build ...
    %PY_CMD% -m venv .venv-build
    if errorlevel 1 (
        echo [错误] 创建打包虚拟环境失败。
        pause
        exit /b 1
    )
)

set "BUILD_PY=.venv-build\Scripts\python.exe"

echo [2/4] 正在安装编译与测试依赖（Nuitka / PySide6 等）...
"%BUILD_PY%" -m pip install --upgrade pip
"%BUILD_PY%" -m pip install -r requirements-build.txt -r requirements-test.txt
if errorlevel 1 (
    echo [错误] 安装编译依赖失败，请检查网络连接。
    pause
    exit /b 1
)

echo [3/4] 正在运行离线回归测试...
set "QT_QPA_PLATFORM=offscreen"
set "TIKTOK_SIGNER_MODE=api"
"%BUILD_PY%" scripts\run_tests.py
if errorlevel 1 (
    echo [错误] 离线回归测试未通过，已终止打包。
    pause
    exit /b 1
)

echo [4/4] 正在使用 Nuitka 编译 Windows 独立程序并自动内置 FFmpeg ...
"%BUILD_PY%" scripts\build_release.py --version "%APP_VERSION%" --build-type "%BUILD_TYPE%"
if errorlevel 1 (
    echo [错误] Nuitka 编译或冒烟测试失败。
    pause
    exit /b 1
)

"%BUILD_PY%" scripts\build_release.py --package-only --version "%APP_VERSION%" --build-type "%BUILD_TYPE%" --signing unsigned
if errorlevel 1 (
    echo [错误] 压缩打包失败。
    pause
    exit /b 1
)

echo.
echo ============================================================
echo   打包完成！
echo   独立目录: build\TiktokStreamKeyGenerator.dist\
echo   发布压缩包: artifacts\TiktokStreamKeyGenerator-%BUILD_TYPE%-win-x86_64-%APP_VERSION%-unsigned.zip
echo ============================================================
pause
exit /b 0
