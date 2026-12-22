"""Per-account live telemetry status file and workbench command signaling."""
import json
import os
import time
from pathlib import Path

from Libs.stability import durable_json

STATUS_FILENAME = 'worker-status.json'
CMD_STOP_LIVE_FILENAME = 'cmd-stop-live.json'


def status_path(profile_dir) -> Path:
    return Path(profile_dir) / STATUS_FILENAME


def stop_live_cmd_path(profile_dir) -> Path:
    return Path(profile_dir) / CMD_STOP_LIVE_FILENAME


def write_worker_status(profile_dir, payload: dict):
    data = dict(payload or {})
    data['pid'] = os.getpid()
    data['updated_at'] = time.time()
    try:
        durable_json(status_path(profile_dir), data)
    except OSError:
        pass


def read_worker_status(profile_dir, *, max_age_seconds: float = 30.0) -> dict | None:
    p = status_path(profile_dir)
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text(encoding='utf-8-sig'))
        if not isinstance(data, dict):
            return None
        updated = float(data.get('updated_at', 0.0) or 0.0)
        if max_age_seconds and (time.time() - updated) > max_age_seconds:
            return None
        return data
    except (OSError, ValueError, TypeError):
        return None


def clear_worker_status(profile_dir):
    for p in (status_path(profile_dir), stop_live_cmd_path(profile_dir)):
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass


def send_stop_live_command(profile_dir):
    durable_json(stop_live_cmd_path(profile_dir), {'action': 'stop_live', 'ts': time.time()})


def consume_stop_live_command(profile_dir) -> bool:
    p = stop_live_cmd_path(profile_dir)
    if not p.exists():
        return False
    try:
        p.unlink()
        return True
    except OSError:
        return False
