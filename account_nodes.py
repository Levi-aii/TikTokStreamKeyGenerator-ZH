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


def parse_node(link):
    link = link.strip()
    try:
        if link.startswith('vmess://'):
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
            tls = v.get('tls') == 'tls'
            q = {
                'type': [transport],
                'path': [v.get('path', '/')],
                'host': [v.get('host', '')],
                'sni': [v.get('sni') or v.get('host') or v['add']],
            }
        else:
            u = urlsplit(link)
            scheme = u.scheme.lower()
            q = parse_qs(u.query, keep_blank_values=True)

            def first(k, default=''):
                return q.get(k, [default])[0]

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
                    if first('obfs'):
                        if first('obfs') != 'salamander':
                            raise ValueError('不支持该混淆类型')
                        out['obfs'] = {'type': 'salamander', 'password': first('obfs-password')}
                transport = first('type', 'tcp')
                tls = kind != 'vless' or first('security') in ('tls', 'reality')
            else:
                raise ValueError('支持 SOCKS5、HTTP(S)、VLESS、VMess、Trojan、SS、Hysteria2、TUIC 节点链接')

        def first(k, default=''):
            return q.get(k, [default])[0]

        if not out.get('server') or not 1 <= out['server_port'] <= 65535:
            raise ValueError('节点地址或端口无效')
        if tls:
            t = {'enabled': True, 'server_name': first('sni') or first('peer') or out['server']}
            if first('insecure') in ('1', 'true') or first('allowInsecure') in ('1', 'true'):
                t['insecure'] = True
            if first('alpn'):
                t['alpn'] = first('alpn').split(',')
            if first('fp'):
                t['utls'] = {'enabled': True, 'fingerprint': first('fp')}
            if first('security') == 'reality':
                if not first('pbk'):
                    raise ValueError('Reality 节点缺少公钥')
                t['reality'] = {'enabled': True, 'public_key': first('pbk'), 'short_id': first('sid')}
            out['tls'] = t
        if transport in ('ws', 'grpc', 'httpupgrade'):
            t = {'type': transport}
            if transport == 'grpc':
                t['service_name'] = first('serviceName') or first('path').lstrip('/')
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
        return out
    except ValueError as e:
        if any(word in str(e) for word in ('支持', '节点', 'Reality', '地址', '端口')):
            raise
        raise ValueError('节点链接格式无效，请复制完整分享链接') from None
    except Exception:
        raise ValueError('节点链接格式无效，请复制完整分享链接') from None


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


def config_for(node, port, user, password, interface=''):
    if interface:
        node = copy.deepcopy(node)
        node['bind_interface'] = interface
        return {
            'log': {'disabled': True},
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
        'log': {'disabled': True},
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


class NodeRuntime:
    def __init__(self, core, profile, node, interface=''):
        self.core = Path(core)
        self.profile = Path(profile)
        self.node = node
        self.interface = interface
        self.process = None
        self.config_path = self.profile / 'node-running.json'
        self.username = 'tk-' + secrets.token_hex(8)
        self.password = secrets.token_hex(24)
        with socket.socket() as s:
            s.bind(('127.0.0.1', 0))
            self.port = s.getsockname()[1]

    @property
    def http_url(self):
        return f'http://{self.username}:{self.password}@127.0.0.1:{self.port}'

    def start(self):
        self.profile.mkdir(parents=True, exist_ok=True)
        from Libs.local_security import private_json

        private_json(
            self.config_path,
            config_for(self.node, self.port, self.username, self.password, self.interface),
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
                self.stop()
                raise RuntimeError('账号节点进程启动失败')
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
