"""In-app one-click self-updater that verifies SHA-256, mirrors new code cleanly, and preserves user Data/."""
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
    for exe in resolved_stage.rglob('TiktokStreamKeyGenerator.exe'):
        return exe.parent
    raise RuntimeError('更新包中未找到主程序 TiktokStreamKeyGenerator.exe')


def _ps_quote(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def build_windows_update_powershell(
    install_dir: Path,
    staged_root: Path,
    exe_name: str,
    pid: int,
) -> str:
    """Build a UTF-8 BOM PowerShell updater that mirrors new code, preserves Data/, logs progress, and relaunches."""
    dst = str(Path(install_dir).resolve())
    src = str(Path(staged_root).resolve())
    exe_path = str((Path(install_dir).resolve() / exe_name))
    log_path = str((Path(install_dir).resolve() / 'logs' / 'self-update.log'))
    return (
        "$ErrorActionPreference = 'Continue'\n"
        f"$targetPid = {int(pid)}\n"
        f"$src = {_ps_quote(src)}\n"
        f"$dst = {_ps_quote(dst)}\n"
        f"$exe = {_ps_quote(exe_path)}\n"
        f"$logFile = {_ps_quote(log_path)}\n"
        "New-Item -ItemType Directory -Force -Path (Split-Path -Parent $logFile) | Out-Null\n"
        "function Write-Log($msg) {\n"
        "    $ts = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss')\n"
        "    Add-Content -LiteralPath $logFile -Value \"[$ts] $msg\" -Encoding UTF8 -ErrorAction SilentlyContinue\n"
        "}\n"
        "Write-Log \"Start update: pid=$targetPid src=$src dst=$dst\"\n"
        "$deadline = (Get-Date).AddSeconds(15)\n"
        "while ((Get-Date) -lt $deadline) {\n"
        "    if (-not (Get-Process -Id $targetPid -ErrorAction SilentlyContinue)) { break }\n"
        "    Start-Sleep -Milliseconds 300\n"
        "}\n"
        "if (Get-Process -Id $targetPid -ErrorAction SilentlyContinue) {\n"
        "    Write-Log 'Process still alive after wait; forcing stop'\n"
        "    Stop-Process -Id $targetPid -Force -ErrorAction SilentlyContinue\n"
        "    Start-Sleep -Milliseconds 600\n"
        "}\n"
        "# Also stop any stray processes running from the same install dir so DLLs are never locked\n"
        "$dstPrefix = $dst.TrimEnd('\\') + '\\'\n"
        "Get-Process -ErrorAction SilentlyContinue | Where-Object {\n"
        "    $_.Id -ne $PID -and $_.Path -and $_.Path.StartsWith($dstPrefix, [System.StringComparison]::OrdinalIgnoreCase)\n"
        "} | ForEach-Object {\n"
        "    Write-Log \"Stopping locked process $($_.Name) (PID $($_.Id))\"\n"
        "    Stop-Process -Id $_.Id -Force -ErrorAction SilentlyContinue\n"
        "}\n"
        "Start-Sleep -Milliseconds 500\n"
        "$robocopy = Join-Path $env:WINDIR 'System32\\robocopy.exe'\n"
        "$xdData = Join-Path $dst 'Data'\n"
        "$xdLogs = Join-Path $dst 'logs'\n"
        "$xdCache = Join-Path $dst 'cache'\n"
        "& $robocopy $src $dst /MIR /R:8 /W:1 /NP /NFL /NDL /XD $xdData $xdLogs $xdCache /XF config.json cookies.json manager.lock | Out-Null\n"
        "$rc = $LASTEXITCODE\n"
        "Write-Log \"robocopy finished with exit code $rc\"\n"
        "if ($rc -ge 8) {\n"
        "    Write-Log 'robocopy reported error; running Copy-Item fallback'\n"
        "    Get-ChildItem -LiteralPath $src -Force | Where-Object {\n"
        "        $_.Name -notin @('Data','logs','cache','config.json','cookies.json','manager.lock')\n"
        "    } | ForEach-Object {\n"
        "        Copy-Item -LiteralPath $_.FullName -Destination $dst -Recurse -Force -ErrorAction SilentlyContinue\n"
        "    }\n"
        "}\n"
        "Start-Sleep -Milliseconds 500\n"
        "if (Test-Path -LiteralPath $exe) {\n"
        "    Write-Log \"Relaunching $exe\"\n"
        "    Start-Process -FilePath $exe -WorkingDirectory $dst\n"
        "} else {\n"
        "    Write-Log \"ERROR: target exe missing at $exe\"\n"
        "}\n"
        "Remove-Item -LiteralPath $src -Recurse -Force -ErrorAction SilentlyContinue\n"
        "Write-Log 'Update script completed'\n"
    )


def launch_windows_self_update(install_dir: Path, staged_root: Path, exe_name: str = 'TiktokStreamKeyGenerator.exe'):
    if sys.platform != 'win32':
        raise RuntimeError('一键覆盖更新仅支持 Windows 独立打包版')
    script_text = build_windows_update_powershell(install_dir, staged_root, exe_name, os.getpid())
    script_dir = Path(tempfile.gettempdir()) / 'TongdaoLiveUpdate'
    script_dir.mkdir(parents=True, exist_ok=True)
    script_path = script_dir / f'apply-update-{os.getpid()}.ps1'
    # Write with UTF-8 BOM so Windows PowerShell 5.1 always decodes Chinese paths properly
    script_path.write_bytes(b'\xef\xbb\xbf' + script_text.encode('utf-8'))

    ps_exe = str(
        Path(os.environ.get('WINDIR', 'C:/Windows'))
        / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    )
    # Never combine CREATE_NO_WINDOW with DETACHED_PROCESS (mutually exclusive in CreateProcessW)
    flags = getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0) | getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    subprocess.Popen(
        [ps_exe, '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-WindowStyle', 'Hidden', '-File', str(script_path)],
        cwd=str(script_dir),
        creationflags=flags,
        close_fds=True,
    )
    return script_path
