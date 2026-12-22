"""Smart alerts: local TTS voice announcements and mobile Webhook notifications."""
import json
import os
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

from Libs.stability import durable_json

DEFAULT_SMART_SETTINGS = {
    'tts_enabled': True,
    'webhook_enabled': False,
    'webhook_url': '',
    'webhook_type': 'auto',  # auto | feishu | dingtalk | wecom | telegram | bark | generic
    'telegram_chat_id': '',
    'auto_stop_on_violation_threshold': 0,  # 0=off, >=1=auto end stream when active violations >= threshold
    'auto_stop_on_severe_violation': False,
}

SEVERE_VIOLATION_KEYWORDS = (
    'suspend',
    'ban',
    'block',
    'terminate',
    'revoked',
    'severe',
    '永久',
    '封禁',
    '封号',
    '中断',
    '严重',
    '停止直播',
    '关闭直播',
)


def load_smart_settings(path) -> dict:
    result = dict(DEFAULT_SMART_SETTINGS)
    p = Path(path)
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding='utf-8-sig'))
            if isinstance(data, dict):
                result.update(data)
        except (OSError, ValueError):
            pass
    try:
        result['auto_stop_on_violation_threshold'] = max(
            0, int(result.get('auto_stop_on_violation_threshold', 0) or 0)
        )
    except (TypeError, ValueError):
        result['auto_stop_on_violation_threshold'] = 0
    result['tts_enabled'] = bool(result.get('tts_enabled', True))
    result['webhook_enabled'] = bool(result.get('webhook_enabled', False))
    result['auto_stop_on_severe_violation'] = bool(result.get('auto_stop_on_severe_violation', False))
    result['webhook_url'] = str(result.get('webhook_url', '') or '').strip()
    result['webhook_type'] = str(result.get('webhook_type', 'auto') or 'auto').strip().lower()
    result['telegram_chat_id'] = str(result.get('telegram_chat_id', '') or '').strip()
    return result


def save_smart_settings(path, settings: dict) -> dict:
    merged = dict(DEFAULT_SMART_SETTINGS)
    if isinstance(settings, dict):
        merged.update(settings)
    durable_json(path, merged)
    return load_smart_settings(path)


def is_severe_violation_text(text: str) -> bool:
    lowered = str(text or '').lower()
    return any(keyword in lowered for keyword in SEVERE_VIOLATION_KEYWORDS)


def speak_text(text: str) -> bool:
    """Speak Chinese/UTF-8 text asynchronously using built-in OS speech synthesis."""
    message = str(text or '').strip()
    if not message:
        return False
    if sys.platform != 'win32':
        return False

    def _run():
        escaped = message.replace("'", "''")
        ps_script = (
            "Add-Type -AssemblyName System.Speech; "
            "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
            "$s.Rate = 1; "
            f"$s.Speak('{escaped}');"
        )
        ps = str(
            Path(os.environ.get('WINDIR', 'C:/Windows'))
            / 'System32/WindowsPowerShell/v1.0/powershell.exe'
        )
        try:
            subprocess.run(
                [ps, '-NoProfile', '-NonInteractive', '-Command', ps_script],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
                timeout=20,
            )
        except Exception:
            pass

    threading.Thread(target=_run, daemon=True, name='tk-tts').start()
    return True


def detect_webhook_type(url: str, configured_type: str = 'auto') -> str:
    kind = str(configured_type or 'auto').strip().lower()
    if kind and kind != 'auto':
        return kind
    lower = str(url or '').lower()
    if 'feishu.cn' in lower or 'larksuite.com' in lower:
        return 'feishu'
    if 'oapi.dingtalk.com' in lower:
        return 'dingtalk'
    if 'qyapi.weixin.qq.com' in lower:
        return 'wecom'
    if 'api.telegram.org' in lower:
        return 'telegram'
    if 'api.day.app' in lower or '/bark' in lower:
        return 'bark'
    return 'generic'


def build_webhook_request(url: str, title: str, body: str, *, webhook_type: str = 'auto', telegram_chat_id: str = ''):
    """Build (target_url, payload_dict) for popular mobile notification channels."""
    kind = detect_webhook_type(url, webhook_type)
    text = f"{title}\n{body}".strip()
    if kind == 'feishu':
        return url, {'msg_type': 'text', 'content': {'text': text}}
    if kind == 'dingtalk':
        return url, {'msgtype': 'text', 'text': {'content': text}}
    if kind == 'wecom':
        return url, {'msgtype': 'text', 'text': {'content': text}}
    if kind == 'telegram':
        payload = {'text': text}
        if telegram_chat_id:
            payload['chat_id'] = telegram_chat_id
        return url, payload
    if kind == 'bark':
        return url, {'title': title, 'body': body, 'group': 'TikTokLive'}
    return url, {'title': title, 'text': text, 'body': body, 'timestamp': int(time.time())}


def send_webhook(url: str, title: str, body: str, *, webhook_type: str = 'auto', telegram_chat_id: str = '', timeout: float = 10.0) -> tuple[bool, str]:
    target = str(url or '').strip()
    if not target:
        return False, '未配置 Webhook 地址'
    parsed = urllib.parse.urlsplit(target)
    if parsed.scheme not in ('http', 'https') or not parsed.netloc:
        return False, 'Webhook 地址必须以 http:// 或 https:// 开头'
    req_url, payload = build_webhook_request(
        target, title, body, webhook_type=webhook_type, telegram_chat_id=telegram_chat_id
    )
    data = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    req = urllib.request.Request(
        req_url,
        data=data,
        headers={'Content-Type': 'application/json; charset=utf-8', 'User-Agent': 'TikTokLiveWorkbench/3.4'},
        method='POST',
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, 'status', 200)
            if 200 <= status < 300:
                return True, f'推送成功（HTTP {status}）'
            return False, f'推送返回 HTTP {status}'
    except Exception as exc:
        return False, f'推送失败：{exc}'


def dispatch_alert(settings: dict, title: str, body: str, *, voice_text: str = ''):
    """Fire non-blocking TTS + Webhook according to smart settings."""
    if not isinstance(settings, dict):
        return
    if settings.get('tts_enabled'):
        speak_text(voice_text or f"{title}。{body}")
    if settings.get('webhook_enabled') and settings.get('webhook_url'):
        threading.Thread(
            target=send_webhook,
            args=(settings['webhook_url'], title, body),
            kwargs={
                'webhook_type': settings.get('webhook_type', 'auto'),
                'telegram_chat_id': settings.get('telegram_chat_id', ''),
            },
            daemon=True,
            name='tk-webhook',
        ).start()
