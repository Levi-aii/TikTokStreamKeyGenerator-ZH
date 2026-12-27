"""Writable filesystem locations shared by the GUI and the SEI-proxy child
processes.

The app keeps its data (config, cookies, logs, caches) next to the
executable on Windows/Linux. macOS .app bundles put the executable inside
<App>.app/Contents/MacOS, which is not a durable, writable location — the
bundle is replaced on every app update and can be read-only — so user data
goes to ~/Library/Application Support/TiktokStreamKeyGenerator instead.

Every Libs module that writes to disk (rapidapi_quota, XFrameSign, signers)
resolves its paths through logs_dir() so the GUI process and the packaged
proxy children agree on the same locations.
"""
import json
import os
from pathlib import Path
import sys


def is_frozen_build() -> bool:
    return bool(getattr(sys, "frozen", False) or globals().get("__compiled__"))


def current_executable_path() -> str:
    """Return the real running executable path, safe in Nuitka standalone builds.

    Nuitka standalone intentionally sets sys.executable to a non-existent
    'python.exe' next to the compiled binary to prevent accidental fork bombs.
    Use Win32 GetModuleFileNameW and sys.argv[0] first so spawning worker
    processes, shortcuts, protocol callbacks, and self-updates always target
    the actual executable.
    """
    if is_frozen_build():
        if sys.platform == "win32":
            try:
                import ctypes

                buf = ctypes.create_unicode_buffer(32768)
                length = ctypes.windll.kernel32.GetModuleFileNameW(None, buf, len(buf))
                if length > 0 and os.path.isfile(buf.value):
                    return os.path.abspath(buf.value)
            except Exception:
                pass
        candidates = [
            sys.argv[0] if sys.argv else "",
            sys.executable or "",
        ]
        if sys.platform == "win32" and sys.executable:
            candidates.append(
                os.path.join(os.path.dirname(os.path.abspath(sys.executable)), "TiktokStreamKeyGenerator.exe")
            )
        for candidate in candidates:
            if candidate:
                path = os.path.abspath(candidate)
                if os.path.isfile(path):
                    return path
    return os.path.abspath(sys.executable)


def is_macos_app_bundle() -> bool:
    return sys.platform == "darwin" and is_frozen_build()


def user_data_dir() -> str:
    if os.environ.get("TK_PROFILE_DIR"):
        return os.path.abspath(os.environ["TK_PROFILE_DIR"])
    if is_macos_app_bundle():
        base = os.path.join(
            os.path.expanduser("~"),
            "Library",
            "Application Support",
            "TiktokStreamKeyGenerator",
        )
        try:
            os.makedirs(base, exist_ok=True)
            return base
        except OSError:
            pass
    if is_frozen_build():
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def config_path() -> str:
    return os.path.join(user_data_dir(), "config.json")


def read_signer_config() -> dict:
    from Libs.local_security import reveal_config, with_shared_key

    preferred = Path(config_path())
    app_root = Path(__file__).resolve().parents[1]
    filename = preferred.name
    candidates = (preferred,) if os.environ.get("TK_PROFILE_DIR") else (
        preferred,
        app_root / filename,
        app_root.parent / filename,
        Path(filename),
    )
    for path in candidates:
        try:
            with path.open(encoding="utf-8-sig") as file:
                data = json.load(file)
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            return with_shared_key(reveal_config(data))
    return with_shared_key({})


def logs_dir() -> str:
    path = os.path.join(user_data_dir(), "logs")
    try:
        os.makedirs(path, exist_ok=True)
        return path
    except OSError:
        fallback = os.path.join(os.path.expanduser("~"), "TiktokStreamKeyGenerator-logs")
        os.makedirs(fallback, exist_ok=True)
        return fallback
