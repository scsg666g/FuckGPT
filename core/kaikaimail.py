import logging
import re
import socket
import ssl
from contextlib import nullcontext
from time import monotonic, sleep
from urllib.parse import urlsplit

import httpx

EXPORT_ID_PATTERN = r"^uex_[A-Za-z0-9_-]{1,100}$"
EXPORT_STATUSES = {"queued", "running", "writing", "completed", "failed", "reversed"}
ROUTES = {"system": "跟随系统", "direct": "直连", "custom": "自定义代理"}
logger = logging.getLogger(__name__)


class KaikaiMailError(Exception):
    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


class TemporaryQueryError(KaikaiMailError):
    """A read failed transiently. Never raised for purchase requests."""


def connection_options(config: dict):
    mode = config.get("kaikaimai_proxy_mode", "system")
    if mode not in ROUTES:
        raise KaikaiMailError("请选择有效的 KaikaiMail 连接方式", 400)
    proxy = None
    if mode == "custom":
        proxy = config.get("kaikaimai_proxy_url", "").strip()
        try:
            parts = urlsplit(proxy)
            if (parts.scheme not in {"http", "https", "socks5"} or not parts.hostname or not parts.port
                    or parts.query or parts.fragment or parts.path not in {"", "/"}
                    or any(c.isspace() or c == "\\" for c in proxy)):
                raise ValueError
            httpx.Proxy(proxy)
        except (ValueError, httpx.InvalidURL):
            raise KaikaiMailError("请输入带协议和端口的 HTTP、HTTPS 或 SOCKS5 代理地址", 400) from None

    def integer(key, label, default, low, high):
        raw = str(config.get(key, default)).strip()
        if not re.fullmatch(r"[0-9]{1,3}", raw) or not low <= int(raw) <= high:
            raise KaikaiMailError(f"{label}须为 {low} 到 {high} 的整数", 400)
        return int(raw)

    retries = integer("kaikaimai_retries", "查询重试次数", 2, 0, 5)
    delay = integer("kaikaimai_retry_seconds", "重试间隔", 3, 1, 60)
    return mode, proxy, retries, delay


def _client(config):
    mode, proxy, _, _ = connection_options(config)
    try:
        return httpx.Client(proxy=proxy, trust_env=mode == "system", timeout=15, follow_redirects=False)
    except (ValueError, ImportError, OSError, httpx.InvalidURL):
        raise KaikaiMailError("无法初始化 KaikaiMail 连接，请检查代理和证书配置", 400) from None


def _failure(exc):
    # Avoid forwarding raw exception messages: proxy URLs and headers may contain credentials.
    message = str(exc).upper()
    cause = exc
    while cause.__cause__ is not None:
        cause = cause.__cause__
    if isinstance(cause, ssl.SSLCertVerificationError) or "CERTIFICATE_VERIFY_FAILED" in message:
        return "TLS 证书校验失败，请检查证书和系统时间", False
    if isinstance(cause, socket.gaierror) or "GETADDRINFO" in message:
        return "DNS 域名解析失败", True
    if isinstance(exc, httpx.ProxyError):
        return ("代理鉴权失败", False) if "407" in message else ("代理隧道连接失败", True)
    if isinstance(exc, httpx.ConnectTimeout):
        return "建立连接超时", True
    if isinstance(exc, httpx.TimeoutException):
        return "请求读写超时", True
    if isinstance(exc, httpx.ConnectError):
        if "UNEXPECTED_EOF" in message or isinstance(cause, ssl.SSLEOFError):
            return "TLS 握手时连接被关闭", True
        if "SSL" in message or isinstance(cause, ssl.SSLError):
            return "TLS 握手失败", True
        return "建立网络连接失败", True
    if isinstance(exc, (httpx.NetworkError, httpx.RemoteProtocolError)):
        return "连接中断或响应不完整", True
    return "请求配置或协议错误，请检查地址、密钥和代理", False


def request_kaikaimail(config: dict, method: str, path: str, *, client=None, log=None, stop=None, **kwargs) -> httpx.Response:
    api_key = config.get("kaikaimai_api_key", "").strip()
    if not api_key:
        raise KaikaiMailError("请填写 KaikaiMail API Key", 400)

    base_url = config.get("kaikaimai_base_url", "").strip().rstrip("/")
    api_prefix = "/user/api/v1"
    try:
        parsed = urlsplit(base_url)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.query
            or parsed.fragment
            or any(character.isspace() or character == "\\" for character in parsed.netloc)
            or parsed.path not in {"", api_prefix}
        ):
            raise ValueError
        address = httpx.URL(f"{parsed.scheme}://{parsed.netloc}{api_prefix}{path}")
    except (ValueError, httpx.InvalidURL):
        raise KaikaiMailError("请输入有效的 KaikaiMail API 地址", 400) from None

    headers = {"Authorization": f"Bearer {api_key}", **kwargs.pop("headers", {})}
    mode, _, retries, delay = connection_options(config)
    action = {"/balance": "余额查询", "/inventory": "库存查询", "/exports": "提交订单"}.get(
        path, "文件下载" if path.endswith("/download") else "订单查询"
    )
    attempts = 1 + retries if method == "GET" else 1
    started = monotonic()
    with nullcontext(client) if client is not None else _client(config) as session:
        for attempt in range(1, attempts + 1):
            if stop is not None and stop.is_set():
                raise TemporaryQueryError("查询已取消")
            try:
                response = session.request(method, address, headers=headers, **kwargs)
                if response.status_code not in {408, 500, 502, 503, 504}:
                    elapsed = monotonic() - started
                    response.extensions["kaikai_info"] = f"{ROUTES[mode]}，第 {attempt} 次请求，耗时 {elapsed:.1f} 秒"
                    if log and response.is_success and (attempt > 1 or method == "POST"):
                        log(f"{action}成功（{response.extensions['kaikai_info']}）")
                    return response
                reason, transient, status = f"平台返回 HTTP {response.status_code}", True, 502
            except (httpx.HTTPError, ValueError, OSError) as exc:
                reason, transient = _failure(exc)
                status = 504 if isinstance(exc, httpx.TimeoutException) else 502

            detail = f"KaikaiMail {action}失败，{reason}（{ROUTES[mode]}，第 {attempt} 次请求，耗时 {monotonic() - started:.1f} 秒）"
            logger.warning("%s", detail)
            if not transient or method != "GET":
                raise KaikaiMailError(detail, status)
            if attempt == attempts:
                raise TemporaryQueryError(detail, status)
            if log:
                log(f"{detail}，{delay} 秒后重试")
            if stop is None:
                sleep(delay)
            elif stop.wait(delay):
                raise TemporaryQueryError("查询已取消")


def read_kaikaimail_json(response: httpx.Response, field: str) -> dict:
    if response.status_code in {401, 403}:
        raise KaikaiMailError("KaikaiMail 拒绝鉴权，请检查 API Key", 400)
    if response.status_code == 409 and field == "export":
        raise KaikaiMailError("KaikaiMail 可用积分不足", 409)
    if response.status_code == 404 and field == "export":
        raise KaikaiMailError("找不到提取任务，或文件已过期", 404)
    if not response.is_success:
        raise KaikaiMailError(f"KaikaiMail 返回 HTTP {response.status_code}")
    try:
        data = response.json()
    except ValueError:
        raise KaikaiMailError("无法读取 KaikaiMail 响应") from None
    if not isinstance(data, dict) or data.get("ok") is not True or not isinstance(data.get(field), dict):
        raise KaikaiMailError("KaikaiMail 返回的数据格式有误")
    return data[field]


def export_summary(response: httpx.Response) -> dict:
    result = read_kaikaimail_json(response, "export")
    export_id, status = result.get("id"), result.get("status")
    if not isinstance(export_id, str) or not re.fullmatch(EXPORT_ID_PATTERN, export_id):
        raise KaikaiMailError("KaikaiMail 未返回有效的提取任务编号")
    if not isinstance(status, str) or status not in EXPORT_STATUSES:
        raise KaikaiMailError("KaikaiMail 未返回有效的任务状态")
    return {key: result.get(key) for key in ("id", "status", "actual_count", "charged_cents")}


def download_export_content(config: dict, export_id: str, *, log=None) -> bytes:
    response = request_kaikaimail(config, "GET", f"/exports/{export_id}/download", log=log)
    if not response.is_success:
        read_kaikaimail_json(response, "export")
    content_type = response.headers.get("content-type", "").split(";", 1)[0].lower()
    if content_type not in {"text/plain", "application/octet-stream"}:
        raise KaikaiMailError("KaikaiMail 未返回 TXT 文件")
    return response.content


def platform_overview(config: dict, *, log=None, stop=None) -> dict[str, int]:
    with _client(config) as client:
        def get(field):
            response = request_kaikaimail(config, "GET", f"/{field}", client=client, log=log, stop=stop)
            return read_kaikaimail_json(response, field)

        balance = get("balance")
        inventory = get("inventory")
    values = {key: balance.get(key) for key in ("balance_cents", "held_points_cents", "available_points_cents")}
    values.update({key: inventory.get(key) for key in ("child", "mother", "child_cost_cents", "mother_cost_cents")})
    if any(type(n) is not int or n < 0 for n in values.values()):
        raise KaikaiMailError("KaikaiMail 返回的积分或库存数据无效")
    if not values["child_cost_cents"] or not values["mother_cost_cents"]:
        raise KaikaiMailError("KaikaiMail 返回的邮箱单价无效")
    return values
