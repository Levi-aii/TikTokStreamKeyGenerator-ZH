"""Durable writes and redacted local timing diagnostics; no platform requests."""
import json
import os
import tempfile
import threading
import time
from pathlib import Path

_lock = threading.Lock()


def durable_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(value, ensure_ascii=False, indent=2)
    fd, tmp = tempfile.mkstemp(prefix='.' + path.name + '-', suffix='.tmp', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            fd = None
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        if fd is not None:
            os.close(fd)
        Path(tmp).unlink(missing_ok=True)


def note(root, event, elapsed=None, error=None):
    # Events are fixed labels, never exception text, URLs, account or device identifiers.
    if event not in {
        'finish-start',
        'finish-confirmed',
        'finish-failed',
        'finish-state-write-failed',
        'heartbeat-failed',
        'heartbeat-restored',
    }:
        return
    entry = {'time': time.strftime('%Y-%m-%dT%H:%M:%S'), 'event': event}
    if elapsed is not None:
        entry['seconds'] = round(max(0, float(elapsed)), 3)
    if error is not None:
        entry['error_type'] = type(error).__name__
    try:
        with _lock:
            path = Path(root) / 'logs/stability.jsonl'
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists() and path.stat().st_size > 524288:
                path.replace(path.with_suffix('.previous.jsonl'))
            with path.open('a', encoding='utf-8') as out:
                out.write(json.dumps(entry) + '\n')
    except OSError:
        pass
