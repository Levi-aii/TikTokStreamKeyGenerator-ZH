"""Windows desktop-grade integration: AppUserModelID and Desktop/Start Menu shortcut creation."""
import os
import subprocess
import sys
from pathlib import Path

APP_DISPLAY_NAME = '通道直播'
APP_USER_MODEL_ID = 'TongdaoLive.Desktop.App'


def set_windows_app_id(app_id: str = APP_USER_MODEL_ID) -> bool:
    """Bind process to a dedicated Windows taskbar AppUserModelID so custom icon renders cleanly."""
    if sys.platform != 'win32':
        return False
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(str(app_id))
        return True
    except Exception:
        return False


def _ps_quote(text: str) -> str:
    return "'" + str(text).replace("'", "''") + "'"


def build_shortcut_powershell(
    target_path: Path,
    *,
    shortcut_name: str = APP_DISPLAY_NAME,
    icon_path: Path | None = None,
    working_dir: Path | None = None,
    arguments: str = '',
    description: str = '通道直播 - 多账号独立通道直播工作台',
    include_start_menu: bool = True,
) -> str:
    target = str(Path(target_path).resolve())
    workdir = str((Path(working_dir) if working_dir else Path(target_path).parent).resolve())
    icon = str(Path(icon_path).resolve()) if icon_path and Path(icon_path).is_file() else target
    lines = [
        "$ErrorActionPreference = 'Stop'",
        "$ws = New-Object -ComObject WScript.Shell",
        f"$desktop = [Environment]::GetFolderPath('Desktop')",
        f"$lnkPath = Join-Path $desktop ({_ps_quote(shortcut_name + '.lnk')})",
        "$sc = $ws.CreateShortcut($lnkPath)",
        f"$sc.TargetPath = {_ps_quote(target)}",
        f"$sc.WorkingDirectory = {_ps_quote(workdir)}",
        f"$sc.IconLocation = {_ps_quote(icon + ',0')}",
        f"$sc.Description = {_ps_quote(description)}",
    ]
    if arguments:
        lines.append(f"$sc.Arguments = {_ps_quote(arguments)}")
    lines.append("$sc.Save()")

    if include_start_menu:
        lines.extend([
            "$programs = [Environment]::GetFolderPath('Programs')",
            f"$menuPath = Join-Path $programs ({_ps_quote(shortcut_name + '.lnk')})",
            "$sm = $ws.CreateShortcut($menuPath)",
            f"$sm.TargetPath = {_ps_quote(target)}",
            f"$sm.WorkingDirectory = {_ps_quote(workdir)}",
            f"$sm.IconLocation = {_ps_quote(icon + ',0')}",
            f"$sm.Description = {_ps_quote(description)}",
        ])
        if arguments:
            lines.append(f"$sm.Arguments = {_ps_quote(arguments)}")
        lines.append("$sm.Save()")
    return "; ".join(lines)


def create_desktop_shortcut(
    root_dir: Path,
    *,
    shortcut_name: str = APP_DISPLAY_NAME,
    include_start_menu: bool = True,
) -> tuple[bool, str]:
    """Create Desktop (and optionally Start Menu) shortcut for 通道直播 on Windows."""
    if sys.platform != 'win32':
        return False, '仅支持在 Windows 电脑上创建桌面快捷方式。'

    root = Path(root_dir).resolve()
    is_frozen = bool(getattr(sys, 'frozen', False) or globals().get('__compiled__'))
    if is_frozen:
        target = Path(sys.executable).resolve()
        arguments = ''
    else:
        exe_candidate = root / 'TiktokStreamKeyGenerator.exe'
        if exe_candidate.is_file():
            target = exe_candidate
            arguments = ''
        else:
            target = Path(sys.executable).resolve()
            arguments = f'"{root / "Launcher.py"}"'

    icon_file = root / 'assets' / 'app-icon.ico'
    ps_script = build_shortcut_powershell(
        target,
        shortcut_name=shortcut_name,
        icon_path=icon_file if icon_file.is_file() else None,
        working_dir=root,
        arguments=arguments,
        include_start_menu=include_start_menu,
    )
    ps_exe = str(
        Path(os.environ.get('WINDIR', 'C:/Windows'))
        / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    )
    try:
        res = subprocess.run(
            [ps_exe, '-NoProfile', '-NonInteractive', '-Command', ps_script],
            capture_output=True,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
            timeout=15,
        )
        if res.returncode != 0:
            err = res.stderr.decode('utf-8', errors='replace').strip()
            return False, f'创建快捷方式失败：{err or "PowerShell 返回错误"}'
        return True, f'已在桌面和开始菜单创建「{shortcut_name}」快捷方式。'
    except Exception as exc:
        return False, f'创建快捷方式失败：{exc}'
