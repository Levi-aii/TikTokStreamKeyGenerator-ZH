"""Local node parsing, DPAPI persistence and one sing-box instance per account."""
import base64
import copy
import ipaddress
import json
import os
import secrets
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit


def b64(text):
    return base64.urlsafe_b64decode(text + '=' * (-len(text) % 4)).decode('utf-8')


def extract_node_name(link: str) -> str:
    """Extract URL-decoded #remark from a share link if present."""
    raw = str(link or '').strip().strip('"\'')
    if '#' in raw:
        frag = unquote(raw.rsplit('#', 1)[1]).strip()
        if frag:
            return frag[:80]
    if raw.lower().startswith('vmess://'):
        try:
            v = json.loads(b64(raw[8:]))
            ps = str(v.get('ps') or '').strip()
            if ps:
                return ps[:80]
        except Exception:
            pass
    return ''


def parse_node_with_notes(link: str) -> tuple[dict, list[str]]:
    """Parse share link and auto-correct common client quirks, returning (node_dict, correction_notes)."""
    notes: list[str] = []
    cleaned = str(link or '').strip().strip('"\'').replace('\r', '').replace('\n', '')
    if cleaned != str(link or '').strip():
        notes.append('已自动清理链接首尾引号或换行')
    link = cleaned
    try:
        if link.lower().startswith('vmess://'):
            v = json.loads(b64(link[8:]))
            out = {
                'type': 'vmess',
                'server': v['add'],
                'server_port': int(v['port']),
                'uuid': v['id'],
                'security': v.get('scy') or 'auto',
                'alter_id': int(v.get('aid', 0)),
            }
            transport = v.get('net', 'tcp')
            tls = str(v.get('tls', '')).lower() in ('tls', '1', 'true')
            q = {
                'type': [transport],
                'path': [v.get('path', '/')],
                'host': [v.get('host', '')],
                'sni': [v.get('sni') or v.get('host') or v['add']],
                'insecure': [str(v.get('skip-cert-verify') or v.get('insecure') or '')],
            }
        else:
            u = urlsplit(link)
            scheme = u.scheme.lower()
            raw_q = parse_qs(u.query, keep_blank_values=True)
            q = {k.lower(): v for k, v in raw_q.items()}

            def first(k, default=''):
                return q.get(k.lower(), [default])[0]

            if scheme == 'ss':
                if '@' not in u.netloc:
                    raw = b64(u.netloc)
                    u = urlsplit('ss://' + raw)
                credentials = unquote(u.username or '')
                if u.password is not None:
                    method, password = credentials, unquote(u.password)
                else:
                    method, password = b64(credentials).split(':', 1)
                if first('plugin'):
                    raise ValueError('暂不支持带插件的 Shadowsocks 节点')
                out = {
                    'type': 'shadowsocks',
                    'server': u.hostname,
                    'server_port': u.port or 443,
                    'method': method,
                    'password': password,
                }
                transport = 'tcp'
                tls = False
            elif scheme in ('socks5', 'socks5h', 'http', 'https'):
                out = {
                    'type': 'socks' if scheme.startswith('socks') else 'http',
                    'server': u.hostname,
                    'server_port': u.port
                    or (1080 if scheme.startswith('socks') else 443 if scheme == 'https' else 8080),
                }
                if scheme.startswith('socks'):
                    out['version'] = '5'
                if u.username:
                    out['username'] = unquote(u.username)
                if u.password:
                    out['password'] = unquote(u.password)
                transport = 'tcp'
                tls = scheme == 'https'
            elif scheme in ('vless', 'trojan', 'hy2', 'hysteria2', 'tuic'):
                kind = 'hysteria2' if scheme in ('hy2', 'hysteria2') else scheme
                out = {'type': kind, 'server': u.hostname, 'server_port': u.port or 443}
                if kind == 'vless':
                    if first('encryption', 'none') != 'none':
                        raise ValueError('暂不支持该 VLESS 加密扩展')
                    out['uuid'] = unquote(u.username or '')
                    if first('flow'):
                        out['flow'] = first('flow')
                elif kind == 'tuic':
                    out.update(
                        uuid=unquote(u.username or ''),
                        password=unquote(u.password or ''),
                        congestion_control=first('congestion_control', 'cubic'),
                    )
                else:
                    out['password'] = unquote(u.netloc.rsplit('@', 1)[0])
                if kind == 'hysteria2':
                    if first('mport'):
                        raise ValueError('暂不支持端口跳跃，请导入单端口节点')
                    obfs_type = first('obfs').strip().lower()
                    if obfs_type and obfs_type != 'none':
                        if obfs_type != 'salamander':
                            raise ValueError('不支持该混淆类型')
                        obfs_pwd = first('obfs-password') or first('obfs_password')
                        out['obfs'] = {'type': 'salamander', 'password': obfs_pwd}
                transport = first('type', 'tcp').lower()
                tls = kind != 'vless' or first('security').lower() in ('tls', 'reality')
            else:
                raise ValueError('支持 SOCKS5、HTTP(S)、VLESS、VMess、Trojan、SS、Hysteria2、TUIC 节点链接')

        def first(k, default=''):
            return q.get(k.lower(), [default])[0]

        if not out.get('server') or not 1 <= out['server_port'] <= 65535:
            raise ValueError('节点地址或端口无效')
        if tls:
            t = {'enabled': True, 'server_name': first('sni') or first('peer') or out['server']}
            insecure_vals = (
                first('insecure'),
                first('allowinsecure'),
                first('allow_insecure'),
                first('skip-cert-verify'),
                first('skip_cert_verify'),
            )
            pin_sha256 = first('pinsha256') or first('cert_sha256')
            verify_peer_zero = first('verify_peer').strip() in ('0', 'false')
            if any(str(v).strip().lower() in ('1', 'true', 'yes') for v in insecure_vals) or verify_peer_zero:
                t['insecure'] = True
            elif pin_sha256:
                t['insecure'] = True
                notes.append('识别到自签名证书指纹 pinSHA256，已自动启用 insecure=1')
            if first('alpn'):
                alpn_list = [item.strip() for item in first('alpn').split(',') if item.strip()]
                if out['type'] in ('hysteria2', 'tuic') and 'h3' in alpn_list and len(alpn_list) > 1:
                    alpn_list = ['h3']
                    notes.append('已自动将 Hysteria2/TUIC 的 ALPN 规范为 h3')
                if alpn_list:
                    t['alpn'] = alpn_list
            if first('fp'):
                t['utls'] = {'enabled': True, 'fingerprint': first('fp')}
            if first('security').lower() == 'reality':
                if not first('pbk'):
                    raise ValueError('Reality 节点缺少公钥')
                t['reality'] = {'enabled': True, 'public_key': first('pbk'), 'short_id': first('sid')}
            out['tls'] = t
        if transport in ('ws', 'grpc', 'httpupgrade'):
            t = {'type': transport}
            if transport == 'grpc':
                t['service_name'] = first('servicename') or first('path').lstrip('/')
            else:
                t['path'] = first('path', '/')
                if first('host'):
                    if transport == 'ws':
                        t['headers'] = {'Host': first('host')}
                    else:
                        t['host'] = first('host')
            out['transport'] = t
        elif transport not in ('tcp', 'none', ''):
            raise ValueError('此版本暂不支持节点的 ' + transport + ' 传输方式')
        out['tag'] = 'account-node'
        return out, notes
    except ValueError as e:
        if any(word in str(e) for word in ('支持', '节点', 'Reality', '地址', '端口')):
            raise
        raise ValueError('节点链接格式无效，请复制完整分享链接') from None
    except Exception:
        raise ValueError('节点链接格式无效，请复制完整分享链接') from None


def parse_node(link):
    node, _ = parse_node_with_notes(link)
    return node


def seal(text):
    if sys.platform == 'win32':
        import win32crypt
        return base64.b64encode(
            win32crypt.CryptProtectData(text.encode('utf-8'), None, None, None, None, 1)
        ).decode('ascii')
    return 'plain:' + base64.b64encode(text.encode('utf-8')).decode('ascii')


def unseal(text):
    if isinstance(text, str) and text.startswith('plain:'):
        return base64.b64decode(text[6:]).decode('utf-8')
    import win32crypt
    return win32crypt.CryptUnprotectData(base64.b64decode(text), None, None, None, 1)[1].decode('utf-8')


def atomic_json(path, value):
    from Libs.stability import durable_json
    durable_json(path, value)


def physical_interfaces():
    if sys.platform != 'win32':
        return ['eth0']
    script = (
        "[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false); "
        "@(Get-NetAdapter -Physical -ErrorAction Stop | Where-Object Status -eq 'Up' | "
        "Select-Object -ExpandProperty Name) | ConvertTo-Json -Compress"
    )
    ps = str(Path(os.environ.get('WINDIR', 'C:/Windows')) / 'System32/WindowsPowerShell/v1.0/powershell.exe')
    result = subprocess.run(
        [ps, '-NoProfile', '-NonInteractive', '-Command', script],
        capture_output=True,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        timeout=12,
    )
    if result.returncode:
        raise RuntimeError('无法读取真实网卡，请检查网络适配器权限；不会改用系统代理')
    value = json.loads(result.stdout.decode('utf-8-sig'))
    return [value] if isinstance(value, str) else value or []


def require_remote_node(node):
    host = node['server'].lower().rstrip('.')
    if host == 'localhost' or host.endswith(('.localhost', '.local')):
        raise ValueError('为隔离电脑代理软件，请导入远端节点，不使用 localhost 或本机代理端口')
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return
    if (
        address.is_loopback
        or address.is_unspecified
        or address.is_link_local
        or (address.version == 4 and address in ipaddress.ip_network('198.18.0.0/15'))
    ):
        raise ValueError('为隔离电脑代理软件，不接受本机回环地址或 TUN 假 IP')


def config_for(node, port, user, password, interface='', log_path=None):
    log_cfg = (
        {'level': 'warn', 'output': str(log_path), 'timestamp': False}
        if log_path
        else {'disabled': True}
    )
    if interface:
        node = copy.deepcopy(node)
        node['bind_interface'] = interface
        return {
            'log': log_cfg,
            'dns': {
                'servers': [
                    {
                        'type': 'udp',
                        'tag': 'bootstrap',
                        'server': '223.5.5.5',
                        'server_port': 53,
                        'detour': 'physical-dns',
                    }
                ]
            },
            'inbounds': [
                {
                    'type': 'mixed',
                    'listen': '127.0.0.1',
                    'listen_port': port,
                    'users': [{'username': user, 'password': password}],
                    'set_system_proxy': False,
                }
            ],
            'outbounds': [node, {'type': 'direct', 'tag': 'physical-dns', 'bind_interface': interface}],
            'route': {'final': 'account-node', 'default_domain_resolver': 'bootstrap'},
        }
    return {
        'log': log_cfg,
        'dns': {'servers': [{'type': 'local', 'tag': 'bootstrap'}]},
        'inbounds': [
            {
                'type': 'mixed',
                'listen': '127.0.0.1',
                'listen_port': port,
                'users': [{'username': user, 'password': password}],
                'set_system_proxy': False,
            }
        ],
        'outbounds': [node],
        'route': {'final': 'account-node', 'default_domain_resolver': 'bootstrap'},
    }


def diagnose_singbox_log(log_text: str, *, node: dict | None = None, secrets_to_redact=()) -> str:
    """Translate raw sing-box warn/error output into a concise Chinese hint with secrets redacted."""
    text = str(log_text or '').strip()
    if not text:
        return ''
    lower = text.lower()
    if any(k in lower for k in ('x509:', 'bad certificate', 'unknown authority', 'certificate is valid for', 'tls: handshake')):
        return '远端节点 TLS 证书校验失败（若为自建 Hysteria2/VLESS 节点，请在分享链接中加上 insecure=1 或核对 SNI）'
    if any(k in lower for k in ('authentication', 'wrong password', 'invalid user', 'auth failed', 'status 407', 'status 403')):
        return '节点密码或认证信息错误，请核对分享链接'
    if any(k in lower for k in ('no recent network activity', 'i/o timeout', 'deadline exceeded', 'handshake timeout')):
        node_type = (node or {}).get('type', '')
        if node_type in ('hysteria2', 'tuic'):
            return 'Hysteria2/TUIC 节点 UDP 握手超时（当前宽带或防火墙可能拦截了 UDP，建议改用 VLESS/Trojan/SOCKS5 等 TCP 节点）'
        return '连接远端节点超时，请检查节点是否在线或物理网卡网络'
    if 'connection refused' in lower:
        return '远端节点端口拒绝连接，请检查服务器端口或服务端是否已启动'
    if any(k in lower for k in ('no such host', 'lookup ', 'dns')):
        return '节点域名 DNS 解析失败，请检查物理网卡网络或改用 IP 地址节点'
    if 'bind_interface' in lower or 'no such network interface' in lower:
        return '绑定物理网卡失败，请在「节点管理」中重新选择当前联网网卡'
    redacted = text
    for secret in secrets_to_redact:
        if secret:
            redacted = redacted.replace(str(secret), '[redacted]')
    lines = [line.strip() for line in redacted.splitlines() if line.strip()]
    return lines[-1][:180] if lines else ''


class NodeRuntime:
    def __init__(self, core, profile, node, interface=''):
        self.core = Path(core)
        self.profile = Path(profile)
        self.node = node
        self.interface = interface
        self.process = None
        self.config_path = self.profile / 'node-running.json'
        self.log_path = self.profile / 'logs' / 'sing-box.log'
        self.username = 'tk-' + secrets.token_hex(8)
        self.password = secrets.token_hex(24)
        with socket.socket() as s:
            s.bind(('127.0.0.1', 0))
            self.port = s.getsockname()[1]

    @property
    def http_url(self):
        return f'http://{self.username}:{self.password}@127.0.0.1:{self.port}'

    def diagnose_log(self) -> str:
        try:
            if not self.log_path.is_file():
                return ''
            raw = self.log_path.read_text(encoding='utf-8', errors='replace')[-4000:]
        except OSError:
            return ''
        secrets_list = [
            self.node.get('server', ''),
            self.node.get('password', ''),
            self.node.get('uuid', ''),
            (self.node.get('obfs') or {}).get('password', ''),
            self.password,
        ]
        return diagnose_singbox_log(raw, node=self.node, secrets_to_redact=secrets_list)

    def start(self):
        self.profile.mkdir(parents=True, exist_ok=True)
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.log_path.write_text('', encoding='utf-8')
        except OSError:
            pass
        from Libs.local_security import private_json

        private_json(
            self.config_path,
            config_for(self.node, self.port, self.username, self.password, self.interface, log_path=self.log_path),
        )
        flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        result = subprocess.run(
            [str(self.core), 'check', '-c', str(self.config_path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
            timeout=15,
        )
        if result.returncode:
            self.stop()
            raise RuntimeError('节点配置校验失败，此链接可能包含暂不支持的参数')
        self.process = subprocess.Popen(
            [str(self.core), 'run', '-c', str(self.config_path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
        )
        for _ in range(60):
            if self.process.poll() is not None:
                hint = self.diagnose_log()
                self.stop()
                raise RuntimeError('账号节点进程启动失败' + (f'：{hint}' if hint else ''))
            try:
                with socket.create_connection(('127.0.0.1', self.port), timeout=0.2):
                    return
            except OSError:
                time.sleep(0.1)
        self.stop()
        raise RuntimeError('账号节点启动超时')

    def stop(self):
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(4)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(3)
        self.config_path.unlink(missing_ok=True)
