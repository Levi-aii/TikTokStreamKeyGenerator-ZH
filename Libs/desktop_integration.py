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


def _windows_short_path(path_str: str) -> str:
    if sys.platform != 'win32':
        return ''
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(1024)
        length = ctypes.windll.kernel32.GetShortPathNameW(str(path_str), buf, len(buf))
        if 0 < length < len(buf):
            return buf.value
    except Exception:
        pass
    return ''


def ensure_ascii_ca_bundle(source_ca: str | None = None, *, fallback_dir: Path | None = None) -> str:
    """Ensure SSL_CERT_FILE/CURL_CA_BUNDLE point to a pure-ASCII path so libcurl never fails with code 77 on Chinese paths."""
    if source_ca is None:
        try:
            import certifi
            source_ca = certifi.where()
        except Exception:
            return ''
    src = str(source_ca or '').strip()
    if not src or not os.path.isfile(src):
        return ''
    if src.isascii():
        return src

    short = _windows_short_path(src)
    if short and short.isascii() and os.path.isfile(short):
        resolved = short
    else:
        candidates = []
        if fallback_dir is not None:
            candidates.append(Path(fallback_dir) / 'cacert.pem')
        if sys.platform == 'win32':
            public_dir = os.environ.get('PUBLIC', 'C:\\Users\\Public')
            prog_data = os.environ.get('ProgramData', 'C:\\ProgramData')
            candidates.append(Path(public_dir) / 'TongdaoLive' / 'cacert.pem')
            candidates.append(Path(prog_data) / 'TongdaoLive' / 'cacert.pem')
        else:
            candidates.append(Path('/tmp/tongdao-live-cacert.pem'))

        resolved = ''
        src_bytes = Path(src).read_bytes()
        for target in candidates:
            if not str(target).isascii():
                continue
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                if not target.is_file() or target.read_bytes() != src_bytes:
                    target.write_bytes(src_bytes)
                resolved = str(target)
                break
            except OSError:
                continue
        if not resolved:
            return src

    for env_key in ('SSL_CERT_FILE', 'CURL_CA_BUNDLE', 'REQUESTS_CA_BUNDLE'):
        os.environ[env_key] = resolved
    return resolved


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

    from Libs.app_paths import current_executable_path, is_frozen_build

    root = Path(root_dir).resolve()
    is_frozen = is_frozen_build()
    if is_frozen:
        target = Path(current_executable_path()).resolve()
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
