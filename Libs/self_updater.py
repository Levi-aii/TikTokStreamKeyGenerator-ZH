"""In-app one-click self-updater that verifies SHA-256 and preserves user Data/."""
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

PRESERVED_ROOT_ENTRIES = {
    'Data',
    'logs',
    'cache',
    'config.json',
    'cookies.json',
    'manager.lock',
}


def download_and_verify_zip(url: str, destination: Path, *, expected_size: int = 0, expected_sha256: str = '', progress_cb=None):
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={'User-Agent': 'TikTokStreamKeyGenerator-ZH-Updater'})
    digest = hashlib.sha256()
    downloaded = 0
    with urllib.request.urlopen(req, timeout=180) as resp, destination.open('wb') as out:
        total = int(resp.headers.get('Content-Length') or expected_size or 0)
        while True:
            chunk = resp.read(256 * 1024)
            if not chunk:
                break
            out.write(chunk)
            digest.update(chunk)
            downloaded += len(chunk)
            if progress_cb:
                progress_cb(downloaded, total)
    if expected_size and downloaded != expected_size:
        destination.unlink(missing_ok=True)
        raise RuntimeError(f'安装包大小校验失败（期望 {expected_size}，实际 {downloaded}）')
    if expected_sha256:
        clean_expected = expected_sha256.removeprefix('sha256:').strip().lower()
        if clean_expected and digest.hexdigest().lower() != clean_expected:
            destination.unlink(missing_ok=True)
            raise RuntimeError('安装包 SHA-256 校验失败，已取消更新')
    return destination


def stage_update_zip(zip_path: Path, stage_dir: Path) -> Path:
    """Safely extract zip into stage_dir and locate the extracted root containing the exe."""
    stage_dir = Path(stage_dir)
    if stage_dir.exists():
        shutil.rmtree(stage_dir, ignore_errors=True)
    stage_dir.mkdir(parents=True, exist_ok=True)
    resolved_stage = stage_dir.resolve()
    with zipfile.ZipFile(zip_path, 'r') as zf:
        for member in zf.infolist():
            target = (resolved_stage / member.filename).resolve()
            if resolved_stage != target and resolved_stage not in target.parents:
                raise RuntimeError('更新包内包含非法路径，已中止更新')
        zf.extractall(resolved_stage)
    # Locate directory containing TiktokStreamKeyGenerator.exe
    for exe in resolved_stage.rglob('TiktokStreamKeyGenerator.exe'):
        return exe.parent
    raise RuntimeError('更新包中未找到主程序 TiktokStreamKeyGenerator.exe')


def build_windows_update_script(
    install_dir: Path,
    staged_root: Path,
    exe_name: str,
    pid: int,
    script_path: Path,
) -> Path:
    """Write a safe Windows batch updater that waits for exit, copies new files while preserving Data/, and relaunches."""
    install_dir = Path(install_dir).resolve()
    staged_root = Path(staged_root).resolve()
    script_path = Path(script_path)
    script_path.parent.mkdir(parents=True, exist_ok=True)

    # robocopy excludes Data, logs, cache and user config/cookies files so user state is 100% preserved
    content = (
        '@echo off\r\n'
        'chcp 65001 >nul\r\n'
        'setlocal\r\n'
        f'set "TARGET_PID={int(pid)}"\r\n'
        f'set "SRC={staged_root}"\r\n'
        f'set "DST={install_dir}"\r\n'
        f'set "EXE={exe_name}"\r\n'
        ':wait_loop\r\n'
        'tasklist /FI "PID eq %TARGET_PID%" 2>nul | find "%TARGET_PID%" >nul\r\n'
        'if not errorlevel 1 (\r\n'
        '    timeout /t 1 /nobreak >nul\r\n'
        '    goto wait_loop\r\n'
        ')\r\n'
        'timeout /t 1 /nobreak >nul\r\n'
        'robocopy "%SRC%" "%DST%" /E /R:5 /W:1 /XD Data logs cache /XF config.json cookies.json manager.lock >nul\r\n'
        'start "" "%DST%\\%EXE%"\r\n'
        'rmdir /S /Q "%SRC%" >nul 2>&1\r\n'
        'del "%~f0" >nul 2>&1\r\n'
    )
    script_path.write_text(content, encoding='utf-8')
    return script_path


def launch_windows_self_update(install_dir: Path, staged_root: Path, exe_name: str = 'TiktokStreamKeyGenerator.exe'):
    if sys.platform != 'win32':
        raise RuntimeError('一键覆盖更新仅支持 Windows 独立打包版')
    temp_dir = Path(tempfile.gettempdir())
    script = temp_dir / f'tk-self-update-{os.getpid()}.bat'
    build_windows_update_script(install_dir, staged_root, exe_name, os.getpid(), script)
    subprocess.Popen(
        ['cmd.exe', '/c', str(script)],
        cwd=str(temp_dir),
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0) | getattr(subprocess, 'DETACHED_PROCESS', 0),
        close_fds=True,
    )
    return script
