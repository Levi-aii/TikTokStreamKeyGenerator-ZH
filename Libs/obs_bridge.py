"""Lightweight zero-extra-dependency OBS WebSocket v5 client (uses bundled websockets)."""
import base64
import hashlib
import json
import uuid


def _obs_auth_response(password: str, salt: str, challenge: str) -> str:
    secret_hash = hashlib.sha256((password + salt).encode('utf-8')).digest()
    secret = base64.b64encode(secret_hash).decode('ascii')
    auth_hash = hashlib.sha256((secret + challenge).encode('utf-8')).digest()
    return base64.b64encode(auth_hash).decode('ascii')


def _is_loopback_host(host: str) -> bool:
    h = str(host or '').strip().lower()
    return h in ('127.0.0.1', 'localhost', '::1')


class ObsBridge:
    """Synchronous short-lived OBS WebSocket v5 RPC helper."""

    def __init__(self, host: str = '127.0.0.1', port: int = 4455, password: str = '', timeout: float = 5.0):
        self.host = str(host or '127.0.0.1').strip() or '127.0.0.1'
        self.port = int(port or 4455)
        self.password = str(password or '')
        self.timeout = float(timeout)

    @property
    def url(self) -> str:
        return f'ws://{self.host}:{self.port}'

    def _call_batch(self, requests_list: list[tuple[str, dict]]) -> list[dict]:
        import websockets.sync.client as ws_client

        connect_kwargs = {'open_timeout': self.timeout, 'close_timeout': 2}
        if _is_loopback_host(self.host):
            connect_kwargs['proxy'] = None

        results = []
        with ws_client.connect(self.url, **connect_kwargs) as sock:
            hello = json.loads(sock.recv(timeout=self.timeout))
            if hello.get('op') != 0:
                raise RuntimeError('OBS WebSocket 握手失败（未收到 Hello）')
            hello_data = hello.get('d') or {}
            identify_data = {'rpcVersion': int(hello_data.get('rpcVersion') or 1)}
            auth = hello_data.get('authentication')
            if isinstance(auth, dict) and auth.get('challenge') and auth.get('salt'):
                if not self.password:
                    raise RuntimeError('OBS WebSocket 需要密码，请先填写 OBS 密码')
                identify_data['authentication'] = _obs_auth_response(
                    self.password, auth['salt'], auth['challenge']
                )
            sock.send(json.dumps({'op': 1, 'd': identify_data}))

            identified = json.loads(sock.recv(timeout=self.timeout))
            if identified.get('op') != 2:
                raise RuntimeError('OBS WebSocket 认证失败，请检查密码和端口')

            for req_type, req_data in requests_list:
                req_id = uuid.uuid4().hex
                payload = {'op': 6, 'd': {'requestType': req_type, 'requestId': req_id}}
                if req_data:
                    payload['d']['requestData'] = req_data
                sock.send(json.dumps(payload))
                while True:
                    msg = json.loads(sock.recv(timeout=self.timeout))
                    if msg.get('op') == 7 and (msg.get('d') or {}).get('requestId') == req_id:
                        d = msg.get('d') or {}
                        status = d.get('requestStatus') or {}
                        if not status.get('result', False):
                            comment = status.get('comment') or f"code={status.get('code')}"
                            raise RuntimeError(f'OBS 指令 {req_type} 失败：{comment}')
                        results.append(d.get('responseData') or {})
                        break
        return results

    def test_connection(self) -> tuple[bool, str]:
        try:
            res = self._call_batch([('GetVersion', {})])[0]
            obs_ver = res.get('obsVersion', '未知')
            ws_ver = res.get('obsWebSocketVersion', '5')
            return True, f'已连接 OBS {obs_ver}（WebSocket {ws_ver}）'
        except Exception as exc:
            return False, f'无法连接 OBS（{self.host}:{self.port}）：{exc}'

    def configure_and_start_stream(self, server_url: str, stream_key: str, *, auto_start: bool = True) -> tuple[bool, str]:
        try:
            cmds = [
                (
                    'SetStreamServiceSettings',
                    {
                        'streamServiceType': 'rtmp_custom',
                        'streamServiceSettings': {
                            'server': str(server_url or '').strip(),
                            'key': str(stream_key or '').strip(),
                            'use_auth': False,
                        },
                    },
                )
            ]
            if auto_start:
                cmds.append(('GetStreamStatus', {}))
            responses = self._call_batch(cmds)
            if auto_start:
                active = bool((responses[-1] or {}).get('outputActive', False))
                if not active:
                    self._call_batch([('StartStream', {})])
                    return True, '已自动写入推流码并启动 OBS 推流'
                return True, '已写入推流码（OBS 已在推流中）'
            return True, '已自动写入推流码到 OBS'
        except Exception as exc:
            return False, f'OBS 联动失败：{exc}'

    def stop_stream(self) -> tuple[bool, str]:
        try:
            status = self._call_batch([('GetStreamStatus', {})])[0]
            if not status.get('outputActive', False):
                return True, 'OBS 当前未在推流'
            self._call_batch([('StopStream', {})])
            return True, '已同步停止 OBS 推流'
        except Exception as exc:
            return False, f'停止 OBS 推流失败：{exc}'
