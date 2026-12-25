from __future__ import annotations

import base64
import select
import socket
import struct
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import MagicMock, patch

import pytest
import requests

from core.config_store import config_store
from core.proxy_chain import (
    chain_proxy_url,
    get_front_proxy_url,
    is_chain_proxy_url,
    proxy_chain_traffic_snapshot,
    proxy_chain_traffic_totals,
    validate_front_proxy_url,
)
from core.proxy_resolution import mask_proxy_url, resolve_proxy_by_mode


def _read_until(sock: socket.socket, marker: bytes) -> bytes:
    buffer = b""
    while marker not in buffer:
        chunk = sock.recv(4096)
        if not chunk:
            return b""
        buffer += chunk
    return buffer


def _recv_exact(sock: socket.socket, count: int) -> bytes:
    data = b""
    while len(data) < count:
        chunk = sock.recv(count - len(data))
        if not chunk:
            raise RuntimeError("connection closed")
        data += chunk
    return data


def _relay(sockets: list[socket.socket], timeout: float = 5.0) -> None:
    remaining = list(sockets)
    while remaining:
        readable, _, _ = select.select(remaining, [], [], timeout)
        if not readable:
            return
        for sock in readable:
            try:
                data = sock.recv(65536)
            except OSError:
                data = b""
            peer = sockets[1] if sock is sockets[0] else sockets[0]
            if not data:
                remaining.remove(sock)
                try:
                    peer.shutdown(socket.SHUT_WR)
                except OSError:
                    pass
            else:
                try:
                    peer.sendall(data)
                except OSError:
                    return


class FakeHTTPProxy:
    def __init__(self, *, username: str = "", password: str = ""):
        self.username = username
        self.password = password
        self.calls: list[tuple[str, int]] = []
        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._listener.bind(("127.0.0.1", 0))
        self._listener.listen(16)
        self.port = int(self._listener.getsockname()[1])
        threading.Thread(target=self._accept_loop, daemon=True).start()

    def _accept_loop(self) -> None:
        while True:
            try:
                client, _addr = self._listener.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(client,), daemon=True).start()

    def _handle(self, client: socket.socket) -> None:
        target: socket.socket | None = None
        try:
            client.settimeout(5)
            raw = _read_until(client, b"\r\n\r\n")
            if not raw:
                return
            head = raw.split(b"\r\n\r\n", 1)[0].decode("latin-1")
            lines = head.split("\r\n")
            method, address, _version = lines[0].split(" ", 2)
            if method.upper() != "CONNECT":
                raise RuntimeError("expected CONNECT")
            host, port_text = address.rsplit(":", 1)
            port = int(port_text)
            headers = {}
            for line in lines[1:]:
                if ":" in line:
                    key, value = line.split(":", 1)
                    headers[key.strip().lower()] = value.strip()
            if self.username or self.password:
                expected = "Basic " + base64.b64encode(
                    f"{self.username}:{self.password}".encode()
                ).decode()
                if headers.get("proxy-authorization") != expected:
                    client.sendall(
                        b"HTTP/1.1 407 Proxy Authentication Required\r\n"
                        b"Proxy-Authenticate: Basic realm=\"test\"\r\n"
                        b"Content-Length: 0\r\nConnection: close\r\n\r\n"
                    )
                    return
            self.calls.append((host, port))
            target = socket.create_connection((host, port), timeout=5)
            client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            _relay([client, target])
        except Exception:
            try:
                client.sendall(
                    b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n"
                )
            except OSError:
                pass
        finally:
            for sock in (target, client):
                if sock is not None:
                    try:
                        sock.close()
                    except OSError:
                        pass

    def close(self) -> None:
        try:
            self._listener.close()
        except OSError:
            pass


class FakeSocks5Proxy:
    def __init__(self, *, username: str = "", password: str = ""):
        self.username = username
        self.password = password
        self.calls: list[tuple[str, int]] = []
        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._listener.bind(("127.0.0.1", 0))
        self._listener.listen(16)
        self.port = int(self._listener.getsockname()[1])
        threading.Thread(target=self._accept_loop, daemon=True).start()

    def _accept_loop(self) -> None:
        while True:
            try:
                client, _addr = self._listener.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(client,), daemon=True).start()

    def _handle(self, client: socket.socket) -> None:
        target: socket.socket | None = None
        try:
            client.settimeout(5)
            version, method_count = _recv_exact(client, 2)
            methods = _recv_exact(client, method_count)
            if version != 5:
                raise RuntimeError("bad socks version")
            if self.username or self.password:
                if 0x02 not in methods:
                    client.sendall(b"\x05\xff")
                    return
                client.sendall(b"\x05\x02")
                auth_version, ulen = _recv_exact(client, 2)
                username = _recv_exact(client, ulen).decode()
                plen = _recv_exact(client, 1)[0]
                password = _recv_exact(client, plen).decode()
                if auth_version != 1 or username != self.username or password != self.password:
                    client.sendall(b"\x01\x01")
                    return
                client.sendall(b"\x01\x00")
            else:
                if 0x00 not in methods:
                    client.sendall(b"\x05\xff")
                    return
                client.sendall(b"\x05\x00")
            header = _recv_exact(client, 4)
            if header[0] != 5 or header[1] != 1:
                raise RuntimeError("bad socks request")
            address_type = header[3]
            if address_type == 0x01:
                host = socket.inet_ntoa(_recv_exact(client, 4))
            elif address_type == 0x03:
                length = _recv_exact(client, 1)[0]
                host = _recv_exact(client, length).decode()
            elif address_type == 0x04:
                host = socket.inet_ntop(socket.AF_INET6, _recv_exact(client, 16))
            else:
                raise RuntimeError("bad address type")
            port = struct.unpack(">H", _recv_exact(client, 2))[0]
            self.calls.append((host, port))
            target = socket.create_connection((host, port), timeout=5)
            client.sendall(b"\x05\x00\x00\x01\x00\x00\x00\x00\x00\x00")
            _relay([client, target])
        except Exception:
            try:
                client.sendall(b"\x05\x01\x00\x01\x00\x00\x00\x00\x00\x00")
            except OSError:
                pass
        finally:
            for sock in (target, client):
                if sock is not None:
                    try:
                        sock.close()
                    except OSError:
                        pass

    def close(self) -> None:
        try:
            self._listener.close()
        except OSError:
            pass


class _TargetHandler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        body = b"chain-ok"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def _start_http_target():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _TargetHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class _EchoServer:
    def __init__(self):
        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._listener.bind(("127.0.0.1", 0))
        self._listener.listen(8)
        self.port = int(self._listener.getsockname()[1])
        threading.Thread(target=self._accept_loop, daemon=True).start()

    def _accept_loop(self):
        while True:
            try:
                client, _addr = self._listener.accept()
            except OSError:
                return
            threading.Thread(target=self._echo, args=(client,), daemon=True).start()

    @staticmethod
    def _echo(client):
        try:
            while True:
                chunk = client.recv(4096)
                if not chunk:
                    return
                client.sendall(chunk)
        except OSError:
            pass
        finally:
            try:
                client.close()
            except OSError:
                pass

    def close(self):
        try:
            self._listener.close()
        except OSError:
            pass


def test_front_proxy_config_api_validation(client):
    invalid = client.put("/api/config", json={"data": {"front_proxy_url": "127.0.0.1:7890"}})
    assert invalid.status_code == 422

    valid = client.put(
        "/api/config",
        json={"data": {"front_proxy_url": "http://127.0.0.1:7890"}},
    )
    assert valid.status_code == 200
    assert client.get("/api/config").json()["front_proxy_url"] == "http://127.0.0.1:7890"

    cleared = client.put("/api/config", json={"data": {"front_proxy_url": ""}})
    assert cleared.status_code == 200
    assert client.get("/api/config").json()["front_proxy_url"] == ""


def test_validate_front_proxy_url_accepts_socks5_with_credentials():
    assert (
        validate_front_proxy_url("socks5://user:pass@127.0.0.1:1080")
        == "socks5://user:pass@127.0.0.1:1080"
    )
    assert validate_front_proxy_url("  ") == ""
    with pytest.raises(ValueError):
        validate_front_proxy_url("socks4://127.0.0.1:1080")


def test_chain_proxy_http_request_through_front_and_upstream():
    front = FakeHTTPProxy(username="front-user", password="front-pass")
    upstream = FakeHTTPProxy(username="up-user", password="up-pass")
    target = _start_http_target()
    upstream_url = f"http://up-user:up-pass@127.0.0.1:{upstream.port}"
    try:
        config_store.set("front_proxy_url", f"http://front-user:front-pass@127.0.0.1:{front.port}")
        assert get_front_proxy_url().startswith("http://front-user")

        chained = chain_proxy_url(upstream_url)
        assert chained is not None
        assert chained.startswith("http://127.0.0.1:")
        assert "@" not in chained
        assert is_chain_proxy_url(chained) is True
        assert chain_proxy_url(chained) == chained
        assert mask_proxy_url(chained) == f"前置代理 → http://***:***@127.0.0.1:{upstream.port}"
        assert resolve_proxy_by_mode("manual", manual_proxy=upstream_url) == chained
        assert resolve_proxy_by_mode("direct", manual_proxy=upstream_url) is None

        before = proxy_chain_traffic_totals()
        session = requests.Session()
        session.trust_env = False
        response = session.get(
            f"http://127.0.0.1:{target.server_port}/ping",
            proxies={"http": chained, "https": chained},
            timeout=5,
        )
        session.close()
        after = proxy_chain_traffic_totals()
        assert response.status_code == 200
        assert response.text == "chain-ok"
        assert ("127.0.0.1", upstream.port) in front.calls
        assert ("127.0.0.1", target.server_port) in upstream.calls
        assert after["upload_bytes"] - before["upload_bytes"] > 0
        assert after["download_bytes"] - before["download_bytes"] > 0
        assert after["connections"] - before["connections"] >= 1
        snapshot = proxy_chain_traffic_snapshot()
        assert any(
            item["upstream"] == upstream_url and item["upload_bytes"] > 0
            for item in snapshot
        )
    finally:
        target.shutdown()
        target.server_close()
        front.close()
        upstream.close()


def test_chain_proxy_connect_tunnel_through_front_and_upstream():
    front = FakeHTTPProxy()
    upstream = FakeHTTPProxy()
    echo = _EchoServer()
    upstream_url = f"http://127.0.0.1:{upstream.port}"
    try:
        config_store.set("front_proxy_url", f"http://127.0.0.1:{front.port}")
        chained = chain_proxy_url(upstream_url)
        assert chained is not None
        host, port_text = chained.removeprefix("http://").rsplit(":", 1)

        client = socket.create_connection((host, int(port_text)), timeout=5)
        try:
            client.sendall(
                f"CONNECT 127.0.0.1:{echo.port} HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{echo.port}\r\n\r\n".encode()
            )
            head = _read_until(client, b"\r\n\r\n")
            assert head.startswith(b"HTTP/1.1 200")
            client.sendall(b"hello-chain")
            assert _recv_exact(client, len(b"hello-chain")) == b"hello-chain"
        finally:
            client.close()

        assert front.calls[0] == ("127.0.0.1", upstream.port)
        assert upstream.calls[0] == ("127.0.0.1", echo.port)
    finally:
        echo.close()
        front.close()
        upstream.close()


def test_chain_proxy_supports_socks5_front_and_upstream():
    front_http = FakeHTTPProxy()
    upstream_socks = FakeSocks5Proxy(username="sock-user", password="sock-pass")
    front_socks = FakeSocks5Proxy(username="front-user", password="front-pass")
    target = _start_http_target()
    upstream_url = f"socks5://sock-user:sock-pass@127.0.0.1:{upstream_socks.port}"
    try:
        config_store.set("front_proxy_url", f"http://127.0.0.1:{front_http.port}")
        chained = chain_proxy_url(upstream_url)
        assert chained is not None

        session = requests.Session()
        session.trust_env = False
        try:
            first = session.get(
                f"http://127.0.0.1:{target.server_port}/first",
                proxies={"http": chained, "https": chained},
                timeout=5,
            )
            assert first.status_code == 200
            assert first.text == "chain-ok"

            config_store.set(
                "front_proxy_url",
                f"socks5://front-user:front-pass@127.0.0.1:{front_socks.port}",
            )
            second = session.get(
                f"http://127.0.0.1:{target.server_port}/second",
                proxies={"http": chained, "https": chained},
                timeout=5,
            )
            assert second.status_code == 200
            assert second.text == "chain-ok"
        finally:
            session.close()

        assert front_http.calls
        assert front_socks.calls[0] == ("127.0.0.1", upstream_socks.port)
        assert upstream_socks.calls.count(("127.0.0.1", target.server_port)) == 2
    finally:
        target.shutdown()
        target.server_close()
        front_http.close()
        upstream_socks.close()
        front_socks.close()


def test_api_extract_fetches_via_front_proxy():
    from core.proxy_providers import ApiExtractProvider

    calls = []

    def fake_get(url, **kwargs):
        calls.append((url, kwargs))
        response = MagicMock()
        response.text = "1.2.3.4:8080"
        response.raise_for_status = lambda: None
        return response

    config_store.set("front_proxy_url", "socks5://front:pass@127.0.0.1:1080")
    provider = ApiExtractProvider(api_url="http://api.example/list")
    with patch("core.proxy_providers.requests.get", side_effect=fake_get):
        assert provider.get_proxy() == "http://1.2.3.4:8080"

    assert calls[0][1]["proxies"] == {
        "http": "socks5://front:pass@127.0.0.1:1080",
        "https": "socks5://front:pass@127.0.0.1:1080",
    }


def test_probe_proxy_uses_chained_url_when_front_proxy_configured(monkeypatch):
    from core import worker_proxy

    config_store.set("front_proxy_url", "http://front-user:front-pass@127.0.0.1:7890")
    seen = {}

    class Response:
        text = "ip=203.0.113.9\n"

        def raise_for_status(self):
            pass

        def json(self):
            raise ValueError

    def fake_get(url, **kwargs):
        seen.update(kwargs)
        return Response()

    monkeypatch.setattr("core.worker_proxy.requests.get", fake_get)
    policy = worker_proxy.WorkerProxyPolicy(
        preflight_urls=("https://www.cloudflare.com/cdn-cgi/trace",),
    )
    result = worker_proxy.probe_proxy("http://up-user:up-pass@127.0.0.1:9000", policy=policy)

    assert result.exit_ip == "203.0.113.9"
    proxies = seen["proxies"]
    assert proxies["http"] == proxies["https"]
    assert proxies["https"].startswith("http://127.0.0.1:")


def test_worker_proxy_lease_uses_chained_url_and_reports_upstream(monkeypatch):
    from core.worker_proxy import WorkerProxyManager, WorkerProxyPolicy

    config_store.set("front_proxy_url", "http://front-user:front-pass@127.0.0.1:7890")
    manager = WorkerProxyManager()
    monkeypatch.setattr(manager, "_provider_key", lambda: "api_extract")
    upstream_url = "http://up-user:up-pass@1.2.3.4:1001"
    lease = manager.acquire(
        scope_id="task-chain",
        getter=lambda: upstream_url,
        policy=WorkerProxyPolicy(acquire_max_attempts=1, acquire_retry_delay=0, preflight_enabled=False),
    )
    try:
        assert lease.url.startswith("http://127.0.0.1:")
        assert lease.upstream_url == upstream_url
        assert mask_proxy_url(lease.url) == "前置代理 → http://***:***@1.2.3.4:1001"
    finally:
        lease.release()
