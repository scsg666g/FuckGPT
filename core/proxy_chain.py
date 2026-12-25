"""前置代理：代理服务商 API 经前置代理访问；注册浏览器/协议流量链式转发。

浏览器、纯协议 HTTP 客户端以及 Playwright 都不支持代理链。这里为每个上游
代理启动一个仅监听 127.0.0.1 的 HTTP 代理中继：客户端 -> 本地中继 -> 前置代理
-> 上游代理 -> 目标地址。中继地址本身不需要认证，兼容所有现有客户端。
"""
from __future__ import annotations

import base64
import ipaddress
import logging
import select
import socket
import ssl
import struct
import threading
import time
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

logger = logging.getLogger(__name__)

FRONT_PROXY_CONFIG_KEY = "front_proxy_url"
SUPPORTED_PROXY_SCHEMES = frozenset({"http", "https", "socks5", "socks5h"})

_CHAIN_RELAY_HOST = "127.0.0.1"
_HANDSHAKE_TIMEOUT = 15.0
_RELAY_IDLE_TIMEOUT = 300.0
_RELAY_IDLE_SECONDS = 300.0
_MAX_CACHED_RELAYS = 128


@dataclass(frozen=True)
class ProxyEndpoint:
    scheme: str
    host: str
    port: int
    username: str = ""
    password: str = ""

    @property
    def is_http(self) -> bool:
        return self.scheme in {"http", "https"}

    @property
    def is_socks5(self) -> bool:
        return self.scheme in {"socks5", "socks5h"}


def parse_proxy_endpoint(
    url: str,
    *,
    allowed_schemes: frozenset[str] = SUPPORTED_PROXY_SCHEMES,
) -> ProxyEndpoint:
    text = str(url or "").strip()
    if not text:
        raise ValueError("代理地址为空")
    parsed = urlsplit(text)
    scheme = str(parsed.scheme or "").strip().lower()
    if scheme not in allowed_schemes:
        raise ValueError(f"不支持的代理协议: {scheme or '(空)'}")
    host = str(parsed.hostname or "").strip()
    if not host:
        raise ValueError("代理地址缺少主机名")
    try:
        port = int(parsed.port or 0)
    except ValueError as exc:
        raise ValueError("代理端口无效") from exc
    if not 1 <= port <= 65535:
        raise ValueError("代理端口无效")
    return ProxyEndpoint(
        scheme=scheme,
        host=host,
        port=port,
        username=unquote(parsed.username or ""),
        password=unquote(parsed.password or ""),
    )


def validate_front_proxy_url(value: object) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        parse_proxy_endpoint(text)
    except ValueError as exc:
        raise ValueError(
            "前置代理地址无效，请填写 http://host:port 或 socks5://user:pass@host:port"
        ) from exc
    return text


def get_front_proxy_url() -> str:
    try:
        from core.config_store import config_store

        return str(config_store.get(FRONT_PROXY_CONFIG_KEY, "") or "").strip()
    except Exception:
        return ""


def front_proxy_requests_map() -> dict[str, str] | None:
    front = get_front_proxy_url()
    return {"http": front, "https": front} if front else None


def _format_authority(host: str, port: int) -> str:
    if ":" in host and not host.startswith("["):
        return f"[{host}]:{port}"
    return f"{host}:{port}"


def _parse_host_port(value: str, *, default_port: int = 0) -> tuple[str, int]:
    text = str(value or "").strip()
    if not text:
        raise ValueError("缺少目标地址")
    if text.startswith("["):
        host, _, rest = text[1:].partition("]")
        port_text = rest.lstrip(":")
        port = int(port_text) if port_text else default_port
    elif text.count(":") == 1:
        host, port_text = text.rsplit(":", 1)
        port = int(port_text)
    else:
        host, port = text, default_port
    if not host or not 1 <= port <= 65535:
        raise ValueError(f"无效的目标地址: {text}")
    return host, port


def _recv_until(
    sock: socket.socket,
    marker: bytes,
    *,
    limit: int = 65536,
) -> tuple[bytes, bytes]:
    buffer = b""
    while marker not in buffer:
        chunk = sock.recv(4096)
        if not chunk:
            raise RuntimeError("连接提前关闭")
        buffer += chunk
        if len(buffer) > limit:
            raise RuntimeError("HTTP 头过大")
    head, rest = buffer.split(marker, 1)
    return head, rest


def _recv_exact(sock: socket.socket, count: int) -> bytes:
    data = b""
    while len(data) < count:
        chunk = sock.recv(count - len(data))
        if not chunk:
            raise RuntimeError("连接提前关闭")
        data += chunk
    return data


def _wrap_tls(sock: socket.socket, host: str) -> ssl.SSLSocket:
    context = ssl.create_default_context()
    return context.wrap_socket(sock, server_hostname=host)


def _http_proxy_connect(
    sock: socket.socket,
    endpoint: ProxyEndpoint,
    host: str,
    port: int,
) -> None:
    authority = _format_authority(host, port)
    lines = [
        f"CONNECT {authority} HTTP/1.1",
        f"Host: {authority}",
        "Proxy-Connection: keep-alive",
    ]
    if endpoint.username or endpoint.password:
        token = base64.b64encode(
            f"{endpoint.username}:{endpoint.password}".encode("utf-8")
        ).decode("ascii")
        lines.append(f"Proxy-Authorization: Basic {token}")
    sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1"))
    head, _rest = _recv_until(sock, b"\r\n\r\n")
    status_line = head.split(b"\r\n", 1)[0].decode("latin-1", "replace")
    parts = status_line.split(" ", 2)
    if len(parts) < 2 or parts[1] != "200":
        raise RuntimeError(f"代理 CONNECT 被拒绝: {status_line[:120]}")


def _socks_address(host: str, port: int) -> bytes:
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        encoded = host.encode("idna")
        if len(encoded) > 255:
            raise ValueError("SOCKS5 目标主机名过长")
        return b"\x03" + bytes([len(encoded)]) + encoded + struct.pack(">H", port)
    if address.version == 4:
        return b"\x01" + address.packed + struct.pack(">H", port)
    return b"\x04" + address.packed + struct.pack(">H", port)


def _socks5_connect(
    sock: socket.socket,
    endpoint: ProxyEndpoint,
    host: str,
    port: int,
) -> None:
    has_credentials = bool(endpoint.username or endpoint.password)
    methods = bytearray([0x00])
    if has_credentials:
        methods.append(0x02)
    sock.sendall(bytes([0x05, len(methods)]) + bytes(methods))
    greeting = _recv_exact(sock, 2)
    if greeting[0] != 0x05:
        raise RuntimeError("SOCKS5 代理握手失败")
    method = greeting[1]
    if method == 0x02:
        if not has_credentials:
            raise RuntimeError("SOCKS5 代理要求账号密码")
        username = endpoint.username.encode("utf-8")
        password = endpoint.password.encode("utf-8")
        if len(username) > 255 or len(password) > 255:
            raise RuntimeError("SOCKS5 账号或密码过长")
        sock.sendall(
            bytes([0x01, len(username)]) + username
            + bytes([len(password)]) + password
        )
        auth_reply = _recv_exact(sock, 2)
        if auth_reply[1] != 0x00:
            raise RuntimeError("SOCKS5 认证失败")
    elif method != 0x00:
        raise RuntimeError(f"SOCKS5 代理不接受认证方式: {method}")

    sock.sendall(b"\x05\x01\x00" + _socks_address(host, port))
    reply = _recv_exact(sock, 4)
    if reply[0] != 0x05:
        raise RuntimeError("SOCKS5 代理响应异常")
    if reply[1] != 0x00:
        raise RuntimeError(f"SOCKS5 代理连接目标失败: code={reply[1]}")
    address_type = reply[3]
    if address_type == 0x01:
        _recv_exact(sock, 4 + 2)
    elif address_type == 0x04:
        _recv_exact(sock, 16 + 2)
    elif address_type == 0x03:
        length = _recv_exact(sock, 1)[0]
        _recv_exact(sock, length + 2)
    else:
        raise RuntimeError(f"SOCKS5 代理返回未知地址类型: {address_type}")


def _proxy_connect(
    sock: socket.socket,
    endpoint: ProxyEndpoint,
    host: str,
    port: int,
) -> None:
    if endpoint.is_http:
        _http_proxy_connect(sock, endpoint, host, port)
    elif endpoint.is_socks5:
        _socks5_connect(sock, endpoint, host, port)
    else:
        raise RuntimeError(f"不支持的代理协议: {endpoint.scheme}")


def _open_chain_tunnel(
    front: ProxyEndpoint,
    upstream: ProxyEndpoint,
    target_host: str,
    target_port: int,
) -> socket.socket:
    sock = socket.create_connection((front.host, front.port), timeout=_HANDSHAKE_TIMEOUT)
    try:
        if front.scheme == "https":
            sock = _wrap_tls(sock, front.host)
        _proxy_connect(sock, front, upstream.host, upstream.port)
        _proxy_connect(sock, upstream, target_host, target_port)
        sock.settimeout(None)
        return sock
    except Exception:
        try:
            sock.close()
        except OSError:
            pass
        raise


def _rewrite_plain_http_request(head: bytes, leftover: bytes) -> bytes:
    lines = head.split(b"\r\n")
    if lines:
        parts = lines[0].decode("latin-1", "replace").split(" ")
        if len(parts) >= 3:
            method, target, version = parts[0], parts[1], parts[2]
            parsed = urlsplit(target)
            if parsed.scheme and parsed.hostname:
                path = parsed.path or "/"
                if parsed.query:
                    path = f"{path}?{parsed.query}"
                lines[0] = f"{method} {path} {version}".encode("latin-1")
    forwarded = [lines[0]] if lines else []
    for line in lines[1:]:
        if not line:
            continue
        name = line.split(b":", 1)[0].strip().lower()
        if name in {b"proxy-authorization", b"proxy-connection", b"connection"}:
            continue
        forwarded.append(line)
    forwarded.append(b"Connection: close")
    return b"\r\n".join(forwarded) + b"\r\n\r\n" + leftover


def _relay_bidirectional(
    client: socket.socket,
    tunnel: socket.socket,
    on_traffic=None,
) -> None:
    sockets = [client, tunnel]
    while True:
        try:
            readable, _, _ = select.select(sockets, [], [], _RELAY_IDLE_TIMEOUT)
        except (OSError, ValueError):
            return
        if not readable:
            return
        for sock in readable:
            try:
                chunk = sock.recv(65536)
            except OSError:
                return
            if not chunk:
                return
            if callable(on_traffic):
                try:
                    if sock is client:
                        on_traffic(len(chunk), 0)
                    else:
                        on_traffic(0, len(chunk))
                except Exception:
                    pass
            peer = tunnel if sock is client else client
            try:
                peer.sendall(chunk)
            except OSError:
                return


def _handle_client_socket(
    client: socket.socket,
    upstream: ProxyEndpoint,
    on_traffic=None,
) -> None:
    tunnel: socket.socket | None = None
    try:
        client.settimeout(_HANDSHAKE_TIMEOUT)
        head, leftover = _recv_until(client, b"\r\n\r\n")
        lines = head.split(b"\r\n")
        if not lines or not lines[0]:
            return
        request_parts = lines[0].decode("latin-1", "replace").split(" ")
        if len(request_parts) < 3:
            raise ValueError("无效的代理请求行")
        method, target, _version = request_parts[0], request_parts[1], request_parts[2]
        is_connect = method.upper() == "CONNECT"
        if is_connect:
            target_host, target_port = _parse_host_port(target, default_port=443)
        else:
            parsed_target = urlsplit(target)
            if not parsed_target.hostname:
                raise ValueError(f"无效的代理目标: {target}")
            target_host = str(parsed_target.hostname)
            target_port = int(parsed_target.port or (443 if parsed_target.scheme == "https" else 80))

        front_url = get_front_proxy_url()
        if not front_url:
            raise RuntimeError("前置代理未配置")
        front = parse_proxy_endpoint(front_url)
        tunnel = _open_chain_tunnel(front, upstream, target_host, target_port)

        target_label = target_host

        def record_traffic(upload: int, download: int) -> None:
            if callable(on_traffic):
                try:
                    on_traffic(target_label, upload, download)
                except Exception:
                    pass

        if is_connect:
            client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            if leftover:
                tunnel.sendall(leftover)
                record_traffic(len(leftover), 0)
        else:
            forwarded = _rewrite_plain_http_request(head, leftover)
            tunnel.sendall(forwarded)
            record_traffic(len(forwarded), 0)

        client.settimeout(None)
        _relay_bidirectional(client, tunnel, record_traffic)
    except Exception as exc:
        logger.debug("前置代理链路转发失败: %s", exc)
        try:
            client.sendall(
                b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
            )
        except OSError:
            pass
    finally:
        for sock in (tunnel, client):
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass


class _UpstreamChainRelay:
    """Listens on 127.0.0.1 for one upstream proxy and chains via the front proxy."""

    def __init__(self, upstream_url: str):
        self.upstream_url = upstream_url
        self.upstream = parse_proxy_endpoint(upstream_url)
        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._listener.bind((_CHAIN_RELAY_HOST, 0))
        self._listener.listen(128)
        self.port = int(self._listener.getsockname()[1])
        self._closed = threading.Event()
        self._active = 0
        self._last_used = time.monotonic()
        self._lock = threading.Lock()
        self.upload_bytes = 0
        self.download_bytes = 0
        self.connection_count = 0
        self.target_traffic: dict[str, dict[str, int]] = {}
        self._thread = threading.Thread(
            target=self._accept_loop,
            name=f"front-proxy-chain:{self.port}",
            daemon=True,
        )
        self._thread.start()

    @property
    def local_url(self) -> str:
        return f"http://{_CHAIN_RELAY_HOST}:{self.port}"

    @property
    def alive(self) -> bool:
        return not self._closed.is_set()

    @property
    def has_active_connections(self) -> bool:
        with self._lock:
            return self._active > 0

    def touch(self) -> None:
        with self._lock:
            self._last_used = time.monotonic()

    def idle_seconds(self) -> float:
        with self._lock:
            return time.monotonic() - self._last_used

    def close(self) -> None:
        self._closed.set()
        try:
            self._listener.close()
        except OSError:
            pass

    def _accept_loop(self) -> None:
        while not self._closed.is_set():
            try:
                client, _address = self._listener.accept()
            except OSError:
                return
            with self._lock:
                self._active += 1
                self._last_used = time.monotonic()
                self.connection_count += 1
            with _traffic_lock:
                global _traffic_connections
                _traffic_connections += 1
            threading.Thread(
                target=self._serve_client,
                args=(client,),
                name="front-proxy-chain-conn",
                daemon=True,
            ).start()

    def _record_traffic(self, target: str, upload: int, download: int) -> None:
        global _traffic_upload_bytes, _traffic_download_bytes
        with self._lock:
            self.upload_bytes += upload
            self.download_bytes += download
            entry = self.target_traffic.get(target)
            if entry is None:
                entry = {"upload_bytes": 0, "download_bytes": 0}
                self.target_traffic[target] = entry
            entry["upload_bytes"] += upload
            entry["download_bytes"] += download
        with _traffic_lock:
            _traffic_upload_bytes += upload
            _traffic_download_bytes += download
            target_entry = _traffic_targets.get(target)
            if target_entry is None:
                target_entry = {"upload_bytes": 0, "download_bytes": 0}
                _traffic_targets[target] = target_entry
            target_entry["upload_bytes"] += upload
            target_entry["download_bytes"] += download

    def _serve_client(self, client: socket.socket) -> None:
        try:
            _handle_client_socket(client, self.upstream, self._record_traffic)
        finally:
            with self._lock:
                self._active = max(self._active - 1, 0)
                self._last_used = time.monotonic()


_relays_lock = threading.Lock()
_relays: dict[str, _UpstreamChainRelay] = {}
_relays_by_port: dict[int, _UpstreamChainRelay] = {}
_relay_janitor_started = False
_traffic_lock = threading.Lock()
_traffic_upload_bytes = 0
_traffic_download_bytes = 0
_traffic_connections = 0
_traffic_targets: dict[str, dict[str, int]] = {}


def proxy_chain_traffic_totals() -> dict:
    with _traffic_lock:
        return {
            "upload_bytes": _traffic_upload_bytes,
            "download_bytes": _traffic_download_bytes,
            "total_bytes": _traffic_upload_bytes + _traffic_download_bytes,
            "connections": _traffic_connections,
            "targets": {host: dict(values) for host, values in _traffic_targets.items()},
        }


def proxy_chain_traffic_snapshot() -> list[dict[str, object]]:
    with _relays_lock:
        relays = list(_relays_by_port.values())
        return [
            {
                "upstream": relay.upstream_url,
                "port": relay.port,
                "upload_bytes": relay.upload_bytes,
                "download_bytes": relay.download_bytes,
                "connections": relay.connection_count,
                "active": relay.has_active_connections,
                "alive": relay.alive,
                "targets": {
                    host: dict(values)
                    for host, values in relay.target_traffic.items()
                },
            }
            for relay in relays
        ]


def _evict_relays_locked(*, idle_threshold: float = _RELAY_IDLE_SECONDS) -> None:
    stale = [
        relay
        for relay in _relays.values()
        if not relay.alive
        or (
            not relay.has_active_connections
            and relay.idle_seconds() >= idle_threshold
        )
    ]
    for relay in stale:
        relay.close()
        _relays.pop(relay.upstream_url, None)
        _relays_by_port.pop(relay.port, None)


def _janitor_loop() -> None:
    while True:
        time.sleep(30.0)
        with _relays_lock:
            _evict_relays_locked()


def _get_relay(upstream_url: str) -> _UpstreamChainRelay:
    global _relay_janitor_started
    with _relays_lock:
        existing = _relays.get(upstream_url)
        if existing is not None and existing.alive:
            existing.touch()
            return existing
        _evict_relays_locked()
        if len(_relays) >= _MAX_CACHED_RELAYS:
            idle_candidates = sorted(
                (relay for relay in _relays.values() if not relay.has_active_connections),
                key=lambda relay: relay.idle_seconds(),
                reverse=True,
            )
            for relay in idle_candidates[: max(len(_relays) - _MAX_CACHED_RELAYS + 1, 1)]:
                relay.close()
                _relays.pop(relay.upstream_url, None)
                _relays_by_port.pop(relay.port, None)
        relay = _UpstreamChainRelay(upstream_url)
        _relays[upstream_url] = relay
        _relays_by_port[relay.port] = relay
        if not _relay_janitor_started:
            _relay_janitor_started = True
            threading.Thread(
                target=_janitor_loop,
                name="front-proxy-chain-janitor",
                daemon=True,
            ).start()
        return relay


def chain_proxy_url(upstream_url: str | None) -> str | None:
    """Return a localhost relay URL chaining front proxy -> upstream proxy.

    Returns the upstream unchanged when no front proxy is configured or the
    upstream cannot be chained.
    """
    upstream = str(upstream_url or "").strip()
    if not upstream:
        return upstream_url
    if is_chain_proxy_url(upstream):
        return upstream
    front_url = get_front_proxy_url()
    if not front_url or upstream == front_url:
        return upstream
    try:
        parse_proxy_endpoint(front_url)
        parse_proxy_endpoint(upstream)
    except ValueError as exc:
        logger.warning("前置代理或上游代理地址无效，跳过链式转发: %s", exc)
        return upstream
    try:
        return _get_relay(upstream).local_url
    except Exception as exc:
        logger.warning("启动前置代理链式转发失败，继续直连上游代理: %s", exc)
        return upstream


def _local_relay_port(url: str | None) -> int | None:
    text = str(url or "").strip()
    if not text:
        return None
    try:
        parsed = urlsplit(text)
    except ValueError:
        return None
    if parsed.scheme not in {"http", "https"}:
        return None
    if str(parsed.hostname or "") not in {_CHAIN_RELAY_HOST, "localhost"}:
        return None
    if parsed.username or parsed.password:
        return None
    try:
        port = int(parsed.port or 0)
    except ValueError:
        return None
    return port or None


def is_chain_proxy_url(url: str | None) -> bool:
    port = _local_relay_port(url)
    if port is None:
        return False
    with _relays_lock:
        relay = _relays_by_port.get(port)
        return bool(relay is not None and relay.alive)


def describe_chain_proxy_url(url: str | None) -> str:
    port = _local_relay_port(url)
    if port is None:
        return ""
    with _relays_lock:
        relay = _relays_by_port.get(port)
        upstream = relay.upstream_url if relay is not None else ""
    if not upstream:
        return ""
    if is_chain_proxy_url(upstream):
        return "前置代理链"
    from core.proxy_resolution import mask_proxy_url

    return f"前置代理 → {mask_proxy_url(upstream)}"
