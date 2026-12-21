"""Verified sing-box core updater with pre-activation config validation."""
import hashlib
import io
import json
import re
import shutil
import subprocess
import tempfile
import urllib.request
import zipfile
from pathlib import Path

from account_nodes import atomic_json, config_for, parse_node

API = 'https://api.github.com/repos/SagerNet/sing-box/releases/latest'
FLAGS = getattr(subprocess, 'CREATE_NO_WINDOW', 0)


def version(exe):
    result = subprocess.check_output([str(exe), 'version'], timeout=10, creationflags=FLAGS)
    m = re.search(rb'sing-box version (\d+)\.(\d+)\.(\d+)(?=\s|$)', result)
    if not m:
        raise ValueError('Unexpected version')
    return tuple(map(int, m.groups()))


def fetch(url, limit):
    req = urllib.request.Request(
        url, headers={'User-Agent': 'TikTok-Live-Console', 'Accept': 'application/vnd.github+json'}
    )
    with urllib.request.urlopen(req, timeout=15) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError('Download exceeds limit')
    return data


def update(core, nodes, interfaces):
    current = version(core)
    release = json.loads(fetch(API, 2_000_000))
    tag = release['tag_name']
    if release.get('prerelease') or release.get('draft') or not re.fullmatch(r'v\d+\.\d+\.\d+', tag):
        return '未发现正式版内核。'
    target = tuple(map(int, tag[1:].split('.')))
    if target <= current:
        return 'sing-box 内核已是最新版本。'
    name = f'sing-box-{tag[1:]}-windows-amd64.zip'
    url = f'https://github.com/SagerNet/sing-box/releases/download/{tag}/{name}'
    asset = next(a for a in release['assets'] if a['name'] == name and a['browser_download_url'] == url)
    digest = asset.get('digest', '')
    if not re.fullmatch(r'sha256:[a-f0-9]{64}', digest):
        raise ValueError('Missing SHA256')
    data = fetch(url, 80_000_000)
    if len(data) != asset['size'] or 'sha256:' + hashlib.sha256(data).hexdigest() != digest:
        raise ValueError('Archive verification failed')
    with tempfile.TemporaryDirectory(dir=core.parent, prefix='update-') as folder:
        root = Path(folder)
        exe = root / 'sing-box.exe'
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            items = [x for x in z.infolist() if x.filename.split('/')[-1] == 'sing-box.exe']
            if len(items) != 1 or not 0 < items[0].file_size < 160_000_000:
                raise ValueError('Unexpected binary')
            with z.open(items[0]) as src, exe.open('wb') as dst:
                shutil.copyfileobj(src, dst)
        if version(exe) != target:
            raise ValueError('Version mismatch')
        fixtures = [(parse_node('socks5://203.0.113.1:1080'), nic) for nic in interfaces]
        fixtures.extend(nodes)
        if not fixtures:
            raise ValueError('No compatible physical interface')
        cfg = root / 'check.json'
        for node, nic in fixtures:
            atomic_json(cfg, config_for(node, 19876, 'fixture', 'fixture', nic))
            subprocess.run(
                [str(exe), 'check', '-c', str(cfg)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=15,
                creationflags=FLAGS,
                check=True,
            )
        backup = root / 'previous.exe'
        shutil.copy2(core, backup)
        backup.replace(core.with_name('sing-box.previous.exe'))
        exe.replace(core)
    return 'sing-box 已更新至 ' + tag + '，已保留上一版。'
