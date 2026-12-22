"""Account-scoped HTTP/WebSocket transports and signed RTMP egress tunnels."""
import os
import socket
import ssl
import threading
from urllib.parse import unquote, urlsplit, urlunsplit

_TUNNELS = {}


def proxy_url():
    url = os.environ.get('TK_ACCOUNT_PROXY', '')
    p = urlsplit(url)
    if (
        p.scheme != 'http'
        or p.hostname != '127.0.0.1'
        or not p.port
        or not p.username
        or not p.password
    ):
        raise RuntimeError('账号专属节点未就绪，已阻止联网')
    return url


def socks_connection(host, port, timeout=15):
    import socks

    p = urlsplit(proxy_url())
    s = socks.socksocket()
    s.set_proxy(
        socks.SOCKS5,
        '127.0.0.1',
        p.port,
        rdns=True,
        username=unquote(p.username),
        password=unquote(p.password),
    )
    s.settimeout(timeout)
    try:
        s.connect((host, port))
        return s
    except Exception:
        s.close()
        raise


def install_transports():
    # Explicit settings on every call prevent ambient NO_PROXY and app overrides.
    proxy = proxy_url()
    from PySide6.QtNetwork import QNetworkProxy

    p = urlsplit(proxy)
    qt_proxy = QNetworkProxy(
        QNetworkProxy.HttpProxy,
        '127.0.0.1',
        p.port,
        unquote(p.username),
        unquote(p.password),
    )
    QNetworkProxy.setApplicationProxy(qt_proxy)
    for name in list(os.environ):
        if name.lower() in ('http_proxy', 'https_proxy', 'all_proxy', 'no_proxy'):
            os.environ.pop(name, None)

    import requests

    original = requests.sessions.Session.request
    if not getattr(original, '_account_routed', False):
        def request(self, method, url, **kwargs):
            self.trust_env = False
            kwargs['proxies'] = {'http': proxy, 'https': proxy}
            return original(self, method, url, **kwargs)

        request._account_routed = True
        requests.sessions.Session.request = request

    from curl_cffi import CurlOpt
    from curl_cffi.requests import Session

    original_curl = Session.request
    if not getattr(original_curl, '_account_routed', False):
        def curl_request(self, method, url, *args, **kwargs):
            self.trust_env = False
            self.curl_options[CurlOpt.NOPROXY] = b''
            kwargs.pop('proxy', None)
            kwargs['proxies'] = {'http': proxy, 'https': proxy}
            return original_curl(self, method, url, *args, **kwargs)

        curl_request._account_routed = True
        Session.request = curl_request

    import websockets.sync.client as ws

    connect = ws.connect
    if not getattr(connect, '_account_routed', False):
        def routed_connect(url, **kwargs):
            parsed = urlsplit(str(url or ''))
            if parsed.scheme == 'ws' and parsed.hostname in ('127.0.0.1', 'localhost', '::1'):
                kwargs['proxy'] = None
                return connect(url, **kwargs)
            if kwargs.get('sock') is not None:
                raise RuntimeError('不接受绕过账号节点的聊天连接')
            kwargs['proxy'] = proxy
            return connect(url, **kwargs)

        routed_connect._account_routed = True
        ws.connect = routed_connect

    import webbrowser

    def no_external_browser(*args, **kwargs):
        raise RuntimeError('独立节点模式请使用扫码登录或导入会话；系统浏览器不能保证使用本账号节点')

    webbrowser.open = no_external_browser


class StreamTunnel:
    def __init__(self, url):
        p = urlsplit(url)
        if p.scheme not in ('rtmp', 'rtmps') or not p.hostname or p.username or p.password:
            raise RuntimeError('不支持此推流地址，已阻止直连')
        self.target = p
        self.listener = socket.socket()
        self.listener.bind(('127.0.0.1', 0))
        self.listener.listen(4)
        self.port = self.listener.getsockname()[1]
        self.rewritten = urlunsplit(('rtmp', f'127.0.0.1:{self.port}', p.path, p.query, p.fragment))
        app = p.path.rsplit('/', 1)[0]
        self.tcurl = urlunsplit((p.scheme, p.netloc, app, '', ''))
        threading.Thread(target=self.serve, daemon=True, name='account-stream-tunnel').start()

    def serve(self):
        while True:
            try:
                client, _ = self.listener.accept()
            except OSError:
                return
            threading.Thread(target=self.forward, args=(client,), daemon=True).start()

    def forward(self, client):
        upstream = None
        try:
            p = self.target
            upstream = socks_connection(p.hostname, p.port or (443 if p.scheme == 'rtmps' else 1935))
            if p.scheme == 'rtmps':
                upstream = ssl.create_default_context().wrap_socket(upstream, server_hostname=p.hostname)
            upstream.settimeout(None)
            client.settimeout(None)

            def pump(src, dst):
                try:
                    while True:
                        data = src.recv(65536)
                        if not data:
                            break
                        dst.sendall(data)
                except OSError:
                    pass
                finally:
                    for connection in (src, dst):
                        try:
                            connection.shutdown(socket.SHUT_RDWR)
                        except OSError:
                            pass

            t = threading.Thread(target=pump, args=(client, upstream), daemon=True)
            t.start()
            pump(upstream, client)
            t.join(2)
        except Exception:
            # No fallback route. Closing makes FFmpeg report a connection error.
            pass
        finally:
            client.close()
            if upstream:
                upstream.close()

    def close(self):
        self.listener.close()


def route_ffmpeg(ffmpeg, url, *, startup_metadata=None):
    if url not in _TUNNELS:
        _TUNNELS[url] = StreamTunnel(url)
    tunnel = _TUNNELS[url]
    metadata_options = (
        ['-metadata', 'signResult=' + startup_metadata] if startup_metadata is not None else []
    )
    return [
        ffmpeg,
        '-hide_banner',
        '-loglevel',
        'info',
        '-stats_period',
        '5',
        '-f',
        'flv',
        '-i',
        'pipe:0',
        '-map',
        '0:v:0',
        '-map',
        '0:a:0?',
        '-c',
        'copy',
        *metadata_options,
        '-f',
        'flv',
        '-rtmp_tcurl',
        tunnel.tcurl,
        tunnel.rewritten,
    ]
