"""Windows-user protected local records (DPAPI). Legacy plaintext remains readable."""
import base64
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

from Libs.stability import durable_json

MAGIC = 'tk-dpapi-v1:'
PLAIN_MAGIC = 'tk-local-v1:'


def _is_windows():
    return sys.platform == 'win32'


def seal_value(value):
    raw = json.dumps(value, ensure_ascii=False).encode('utf-8')
    if _is_windows():
        import win32crypt
        protected = win32crypt.CryptProtectData(raw, 'TikTok local data', None, None, None, 1)
        return MAGIC + base64.b64encode(protected).decode('ascii')
    return PLAIN_MAGIC + base64.b64encode(raw).decode('ascii')


def open_value(value):
    if not isinstance(value, str):
        return value
    if value.startswith(MAGIC):
        if not _is_windows():
            raise ValueError('DPAPI 加密资料仅支持在原 Windows 用户下解密。')
        import win32crypt
        try:
            decrypted = win32crypt.CryptUnprotectData(
                base64.b64decode(value[len(MAGIC):]), None, None, None, 1
            )[1]
            return json.loads(decrypted)
        except Exception:
            raise ValueError('本地资料无法解密，请使用保存资料的 Windows 用户；原文件未重置。') from None
    if value.startswith(PLAIN_MAGIC):
        try:
            return json.loads(base64.b64decode(value[len(PLAIN_MAGIC):]).decode('utf-8'))
        except Exception:
            raise ValueError('本地资料格式损坏，原文件未重置。') from None
    return value


def protect_config(data):
    result = dict(data)
    for key in ('rapidapi_key', 'devices'):
        if key in result and not (
            isinstance(result[key], str) and result[key].startswith((MAGIC, PLAIN_MAGIC))
        ):
            result[key] = seal_value(result[key])
    return result


def reveal_config(data):
    if not isinstance(data, dict):
        return data
    result = dict(data)
    for key in ('rapidapi_key', 'devices'):
        if key in result:
            result[key] = open_value(result[key])
    return result


def decode_cookies(value):
    if isinstance(value, dict) and set(value) == {'protected_cookies'}:
        return open_value(value['protected_cookies'])
    return value


def encode_cookies(value):
    return {'protected_cookies': seal_value(value)}


def load_record(path, default=None):
    p = Path(path)
    if not p.exists():
        return default
    return open_value(json.loads(p.read_text(encoding='utf-8-sig')))


def save_record(path, value):
    durable_json(path, seal_value(value))


def fingerprint(record):
    return hashlib.sha256(
        json.dumps(record, sort_keys=True, separators=(',', ':')).encode()
    ).hexdigest()


def private_json(path, value):
    """Create a user-only file before writing plaintext runtime credentials."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix='.node-private-', suffix='.tmp', dir=path.parent)
    try:
        if _is_windows():
            import ntsecuritycon
            import win32api
            import win32security
            token = win32security.OpenProcessToken(
                win32api.GetCurrentProcess(), win32security.TOKEN_QUERY
            )
            try:
                sid = win32security.GetTokenInformation(token, win32security.TokenUser)[0]
            finally:
                token.Close()
            acl = win32security.ACL()
            acl.AddAccessAllowedAce(win32security.ACL_REVISION, ntsecuritycon.FILE_ALL_ACCESS, sid)
            win32security.SetNamedSecurityInfo(
                tmp,
                win32security.SE_FILE_OBJECT,
                win32security.DACL_SECURITY_INFORMATION | win32security.PROTECTED_DACL_SECURITY_INFORMATION,
                None,
                None,
                acl,
                None,
            )
        else:
            os.chmod(tmp, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            fd = None
            json.dump(value, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        if fd is not None:
            os.close(fd)
        Path(tmp).unlink(missing_ok=True)


def shared_api_key():
    path = os.environ.get('TK_SHARED_CONFIG')
    if not path:
        return ''
    value = load_record(path, {})
    if not isinstance(value, dict):
        raise ValueError('统一 API 配置格式错误')
    key = value.get('rapidapi_key', '')
    if not isinstance(key, str):
        raise ValueError('统一 API 配置格式错误')
    return key.strip()


def with_shared_key(config):
    result = dict(config) if isinstance(config, dict) else {}
    key = shared_api_key()
    if key:
        result['rapidapi_key'] = key
    return result
