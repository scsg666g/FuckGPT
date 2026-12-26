"""Local HTTP proxy relay that measures traffic for one stage/attempt.

All clients (Camoufox, curl_cffi, requests) can point at ``local_url``.  The
relay forwards through:

* an upstream proxy URL (proxy service or front proxy), or
* a direct connection when ``upstream_proxy`` is empty.

It counts bytes at the client/tunnel boundary and never depends on the global
proxy-chain counters, so concurrent workers can be attributed separately.
"""
from __future__ import annotations

import logging
import socket
import threading
from urllib.parse import urlsplit

from core.proxy_chain import (
    _HANDSHAKE_TIMEOUT,
    _parse_host_port,
    _proxy_connect,
    _recv_until,
    _relay_bidirectional,
    _rewrite_plain_http_request,
    _wrap_tls,
    get_front_proxy_url,
    is_chain_proxy_url,
    parse_proxy_endpoint,
)

logger = logging.getLogger(__name__)


def classify_proxy_route(
    proxy_url: str | None,
    *,
    requested_mode: str = "",
) -> tuple[str, bool]:
    """Return ``(egress_mode, via_front_proxy)`` for a concrete proxy URL.

    ``egress_mode`` is one of ``proxy_service``, ``front_proxy``, ``direct`` or
    ``manual``.  ``via_front_proxy`` marks a proxy-service route that is
    forwarded through the configured front proxy (it is still counted once as
    proxy-service traffic).
    """
    text = str(proxy_url or "").strip()
    mode = str(requested_mode or "").strip().lower()
    front_url = str(get_front_proxy_url() or "").strip()
    if mode in {"proxy_service", "service"}:
        return "proxy_service", bool(text and is_chain_proxy_url(text))
    if not text or mode in {"direct", "none", "off"}:
        return "direct", False
    if mode in {"front_proxy", "front"}:
        return "front_proxy", False
    if front_url and text == front_url:
        return "front_proxy", False
    via_chain = bool(is_chain_proxy_url(text))
    if via_chain:
        return "proxy_service", True
    return "manual", False


def classify_2fa_egress(
    resolved_mode: str,
    resolved_proxy: str | None,
    *,
    registration_proxy_mode: str = "",
) -> tuple[str, bool]:
    """Classify the post-registration 2FA egress after proxy resolution."""
    mode = str(resolved_mode or "").strip().lower()
    if mode == "direct":
        return "direct", False
    if mode == "front_proxy":
        return "front_proxy", False
    # follow_platform: inherit the registration proxy route.
    if not resolved_proxy:
        return "direct", False
    return classify_proxy_route(resolved_proxy, requested_mode=registration_proxy_mode)


class StageTrafficMeter:
    """Per-stage local proxy relay with isolated byte counters."""

    def __init__(self, upstream_proxy: str | None = None, *, label: str = ""):
        self.upstream_proxy = str(upstream_proxy or "").strip() or None
        self.label = str(label or "")
        self._upstream_endpoint = (
            parse_proxy_endpoint(self.upstream_proxy) if self.upstream_proxy else None
        )
        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._listener.bind(("127.0.0.1", 0))
        self._listener.listen(128)
        self.port = int(self._listener.getsockname()[1])
        self._closed = threading.Event()
        self._lock = threading.Lock()
        self.upload_bytes = 0
        self.download_bytes = 0
        self.connection_count = 0
        self.target_traffic: dict[str, dict[str, int]] = {}
        self._thread = threading.Thread(
            target=self._accept_loop,
            name=f"traffic-meter:{self.port}",
            daemon=True,
        )
        self._thread.start()

    @property
    def local_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def close(self) -> None:
        self._closed.set()
        try:
            self._listener.close()
        except OSError:
            pass

    def snapshot(self) -> dict:
        with self._lock:
            upload = int(self.upload_bytes)
            download = int(self.download_bytes)
            return {
                "upload_bytes": upload,
                "download_bytes": download,
                "total_bytes": upload + download,
                "connections": int(self.connection_count),
                "targets": {
                    host: dict(values)
                    for host, values in self.target_traffic.items()
                },
            }

    def _accept_loop(self) -> None:
        while not self._closed.is_set():
            try:
                client, _address = self._listener.accept()
            except OSError:
                return
            with self._lock:
                self.connection_count += 1
            threading.Thread(
                target=self._serve_client,
                args=(client,),
                name="traffic-meter-conn",
                daemon=True,
            ).start()

    def _record_traffic(self, target: str, upload: int, download: int) -> None:
        with self._lock:
            self.upload_bytes += int(upload or 0)
            self.download_bytes += int(download or 0)
            entry = self.target_traffic.get(target)
            if entry is None:
                entry = {"upload_bytes": 0, "download_bytes": 0}
                self.target_traffic[target] = entry
            entry["upload_bytes"] += int(upload or 0)
            entry["download_bytes"] += int(download or 0)

    def _open_tunnel(self, target_host: str, target_port: int) -> socket.socket:
        if not self.upstream_proxy:
            sock = socket.create_connection(
                (target_host, target_port),
                timeout=_HANDSHAKE_TIMEOUT,
            )
            sock.settimeout(None)
            return sock
        endpoint = self._upstream_endpoint
        if endpoint is None:
            raise RuntimeError("计量中转缺少上游代理配置")
        sock = socket.create_connection(
            (endpoint.host, endpoint.port),
            timeout=_HANDSHAKE_TIMEOUT,
        )
        try:
            if endpoint.scheme == "https":
                sock = _wrap_tls(sock, endpoint.host)
            _proxy_connect(sock, endpoint, target_host, target_port)
            sock.settimeout(None)
            return sock
        except Exception:
            try:
                sock.close()
            except OSError:
                pass
            raise

    def _serve_client(self, client: socket.socket) -> None:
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
                target_port = int(
                    parsed_target.port
                    or (443 if parsed_target.scheme == "https" else 80)
                )
            tunnel = self._open_tunnel(target_host, target_port)

            def record(upload: int, download: int) -> None:
                self._record_traffic(target_host, upload, download)

            if is_connect:
                client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                if leftover:
                    tunnel.sendall(leftover)
                    record(len(leftover), 0)
            else:
                forwarded = _rewrite_plain_http_request(head, leftover)
                tunnel.sendall(forwarded)
                record(len(forwarded), 0)
            client.settimeout(None)
            _relay_bidirectional(client, tunnel, record)
        except Exception as exc:
            logger.debug("计量中转转发失败 (%s): %s", self.label, exc)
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
