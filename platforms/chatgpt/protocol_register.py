"""ChatGPT email registration through the OpenAI web protocol.

Signup remains direct HTTP; a hidden Chromium page is used only to execute the
official Sentinel JavaScript required for the create-account security token.
"""
from __future__ import annotations

import base64
import hashlib
import json
import contextlib
import os
import random
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, urlencode, urljoin, urlparse

from curl_cffi import requests

from core.camoufox_prefs import LEAN_CAMOUFOX_PREFS

from .constants import (
    CHATGPT_APP,
    OPENAI_API_ENDPOINTS,
    OPENAI_AUTH,
    SENTINEL_BASE,
    SENTINEL_FRAME_URL,
    SENTINEL_REQ_URL,
    SENTINEL_SDK_URL,
)


FIRST_NAMES = (
    "James", "John", "Robert", "Michael", "David", "William", "Richard",
    "Joseph", "Thomas", "Daniel", "Matthew", "Anthony", "Mary", "Linda",
    "Jennifer", "Sarah", "Jessica", "Elizabeth",
)
LAST_NAMES = (
    "Smith", "Johnson", "Williams", "Brown", "Jones", "Garcia", "Miller",
    "Davis", "Wilson", "Anderson", "Taylor", "Thomas", "Moore", "Martin",
    "Lee", "White",
)


def _random_profile() -> tuple[str, str]:
    name = f"{random.choice(FIRST_NAMES)} {random.choice(LAST_NAMES)}"
    age = random.randint(24, 36)
    birthdate = (datetime.now() - timedelta(days=age * 365)).strftime("%Y-%m-%d")
    return name, birthdate


def _decode_jwt_payload(token: str) -> dict:
    try:
        parts = str(token or "").split(".")
        if len(parts) < 2:
            return {}
        payload = parts[1] + "=" * (-len(parts[1]) % 4)
        return json.loads(base64.urlsafe_b64decode(payload.encode("ascii")))
    except Exception:
        return {}


def _response_json(response) -> dict:
    try:
        payload = response.json()
        return payload if isinstance(payload, dict) else {}
    except Exception:
        return {}


def _response_error(response, payload: dict | None = None) -> str:
    data = payload or _response_json(response)
    error = data.get("error") if isinstance(data, dict) else None
    if isinstance(error, dict):
        code = str(error.get("code") or "").strip()
        message = str(error.get("message") or "").strip()
        if code and message and code not in message:
            return f"{code}: {message}"
        if message or code:
            return message or code
    if isinstance(error, str) and error:
        return error
    text = str(getattr(response, "text", "") or "").strip()
    return text[:300] or f"HTTP {getattr(response, 'status_code', 0)}"


def _auth_step_info(payload: dict | None) -> tuple[str, str]:
    """Extract page type and continuation URL from auth step responses."""
    data = payload if isinstance(payload, dict) else {}
    page = data.get("page") if isinstance(data.get("page"), dict) else {}
    inner = page.get("payload") if isinstance(page.get("payload"), dict) else {}
    page_type = str(page.get("type") or data.get("type") or "").strip()
    continue_url = ""
    for source in (data, page, inner):
        if not isinstance(source, dict):
            continue
        for key in ("continue_url", "continueUrl", "external_url", "url"):
            value = source.get(key)
            if isinstance(value, str) and value.strip():
                continue_url = value.strip()
                break
        if continue_url:
            break
    return page_type, continue_url


class _SentinelTokenGenerator:
    """Generate the requirements/enforcement PoW used by OpenAI Sentinel."""

    def __init__(self, user_agent: str):
        self.user_agent = user_agent
        self.sid = str(uuid.uuid4())

    @staticmethod
    def _fnv1a32(text: str) -> str:
        value = 2166136261
        for char in text:
            value ^= ord(char)
            value = (value * 16777619) & 0xFFFFFFFF
        value ^= value >> 16
        value = (value * 2246822507) & 0xFFFFFFFF
        value ^= value >> 13
        value = (value * 3266489909) & 0xFFFFFFFF
        value ^= value >> 16
        return f"{value & 0xFFFFFFFF:08x}"

    @staticmethod
    def _encode(value) -> str:
        raw = json.dumps(value, separators=(",", ":")).encode("utf-8")
        return base64.b64encode(raw).decode("ascii")

    def _fingerprint(self) -> list:
        perf_now = 1000 + random.random() * 49000
        return [
            "1920x1080",
            time.strftime(
                "%a, %d %b %Y %H:%M:%S GMT+0000 (Coordinated Universal Time)",
                time.gmtime(),
            ),
            4294705152,
            random.random(),
            self.user_agent,
            SENTINEL_SDK_URL,
            None,
            None,
            "en-US",
            "en-US,en",
            random.random(),
            "webkitTemporaryStorage−undefined",
            "location",
            "Object",
            perf_now,
            self.sid,
            "",
            random.choice((4, 8, 12, 16)),
            int(time.time() * 1000 - perf_now),
        ]

    def _reference_fingerprint(self) -> list:
        """25-field fingerprint used by the current Sentinel SDK."""
        now = datetime.now().astimezone()
        perf_now = round(
            time.time() * 1000 - 1_000_000 + random.uniform(1000, 5000), 1
        )
        time_origin = round(time.time() * 1000 - 50_000, 1)
        return [
            3000,
            str(now),
            4294705152,
            0,
            self.user_agent,
            SENTINEL_SDK_URL,
            None,
            "en-US",
            "en-US,en",
            0,
            "webkitTemporaryStorage\u2212undefined",
            "location",
            "Object",
            perf_now,
            self.sid,
            "",
            8,
            time_origin,
            0,
            0,
            0,
            0,
            0,
            0,
            0,
        ]

    def _solve_reference_pow(self, seed: str, difficulty: str, data: list) -> str:
        started = time.perf_counter()
        target = str(difficulty or "0")
        for nonce in range(500_000):
            data[3] = nonce
            data[9] = round((time.perf_counter() - started) * 1000)
            encoded = self._encode(data)
            digest = self._fnv1a32(str(seed or "") + encoded)
            if digest[: len(target)] <= target:
                return encoded + "~S"
        return self._encode("e")

    def requirements(self) -> str:
        config = self._reference_fingerprint()
        config[3] = 1
        config[9] = round(5 + random.random() * 45)
        return "gAAAAAC" + self._solve_reference_pow(
            str(random.random()), "0", config
        )

    def enforcement(self, seed: str, difficulty: str) -> str:
        return "gAAAAAB" + self._solve_reference_pow(
            seed, difficulty, self._reference_fingerprint()
        )


_MAX_OTP_FLOW_CONCURRENCY = 3
_OTP_FLOW_SEMAPHORE = threading.BoundedSemaphore(_MAX_OTP_FLOW_CONCURRENCY)
_OTP_TRIGGER_LOCK = threading.Lock()
_OTP_LAST_TRIGGER_AT = 0.0
_OTP_TRIGGER_MIN_INTERVAL_SECONDS = 1.5


@contextlib.contextmanager
def _otp_flow_slot(cancel_check):
    acquired = False
    while not acquired:
        if callable(cancel_check) and cancel_check():
            raise RuntimeError("任务已取消")
        acquired = _OTP_FLOW_SEMAPHORE.acquire(timeout=0.5)
    try:
        yield
    finally:
        _OTP_FLOW_SEMAPHORE.release()


def _pace_otp_trigger() -> None:
    global _OTP_LAST_TRIGGER_AT
    with _OTP_TRIGGER_LOCK:
        now = time.time()
        wait_seconds = _OTP_TRIGGER_MIN_INTERVAL_SECONDS - (now - _OTP_LAST_TRIGGER_AT)
        if wait_seconds > 0:
            time.sleep(wait_seconds)
        _OTP_LAST_TRIGGER_AT = time.time()


def _transient_auth_error(message: str) -> RuntimeError:
    error = RuntimeError(message)
    setattr(error, "mailbox_transient", True)
    return error


_AUTH_ASSET_CACHE_LOCK = threading.Lock()
_AUTH_ASSET_WARM_LOCK = threading.Lock()
_AUTH_ASSET_URL_LOCKS: dict[str, threading.Lock] = {}
_AUTH_ASSET_MEMORY: dict[str, tuple[int, dict[str, str], bytes]] = {}
_AUTH_ASSET_CACHE_MAX_BYTES = 128 * 1024 * 1024
_AUTH_ASSET_WARM_TTL_SECONDS = 60
_AUTH_ASSET_WARMED_AT = 0.0
_AUTH_ASSET_ONDEMAND_BUDGET = 12
_AUTH_ASSET_STORE_COUNT = 0
_AUTH_ASSET_CACHE_HEADER_DROP = frozenset(
    {
        "content-encoding",
        "content-length",
        "transfer-encoding",
        "connection",
        "keep-alive",
        "set-cookie",
        "set-cookie2",
        "proxy-authenticate",
        "www-authenticate",
        "content-range",
    }
)


def _auth_asset_cache_dir() -> Path:
    configured = str(os.environ.get("CHATGPT_AUTH_ASSET_CACHE_DIR") or "").strip()
    root = (
        Path(configured)
        if configured
        else Path(__file__).resolve().parents[2] / "data" / "cache" / "auth_assets"
    )
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return root


def _is_telemetry_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
        host = str(parsed.hostname or "").lower()
        path = str(parsed.path or "")
    except Exception:
        return False
    if host == "auth.openai.com" and path.startswith("/awe/api/"):
        return True
    if host == "chatgpt.com" and path.startswith("/ces/"):
        return True
    return False


def _parse_set_cookie_header(raw: str, request_url: str) -> list[dict]:
    from email.utils import parsedate_to_datetime
    from http.cookies import SimpleCookie

    host = str(urlparse(request_url).hostname or "").strip()
    if not host or not raw:
        return []
    jar = SimpleCookie()
    try:
        jar.load(raw)
    except Exception:
        return []
    now = time.time()
    cookies: list[dict] = []
    for name, morsel in jar.items():
        domain = str(morsel["domain"] or host).strip()
        if not domain:
            continue
        entry = {
            "name": name,
            "value": morsel.value,
            "domain": domain,
            "path": str(morsel["path"] or "/"),
            "secure": bool(morsel["secure"]),
            "httpOnly": bool(morsel["httponly"]),
        }
        samesite = str(morsel["samesite"] or "").strip().lower()
        if samesite in {"lax", "strict", "none"}:
            entry["sameSite"] = samesite.capitalize()
        max_age = str(morsel["max-age"] or "").strip()
        if max_age:
            try:
                entry["expires"] = now + int(max_age)
            except ValueError:
                pass
        elif morsel["expires"]:
            try:
                entry["expires"] = parsedate_to_datetime(morsel["expires"]).timestamp()
            except Exception:
                pass
        cookies.append(entry)
    return cookies


def _is_sentinel_sdk_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
        host = str(parsed.hostname or "").lower()
        path = str(parsed.path or "")
    except Exception:
        return False
    return bool(
        host == "sentinel.openai.com"
        and path.startswith("/sentinel/")
        and path.endswith("/sdk.js")
    )


def _auth_asset_cache_allowed(url: str, method: str = "GET") -> bool:
    if str(method or "").upper() != "GET":
        return False
    try:
        parsed = urlparse(url)
        host = str(parsed.hostname or "").lower()
        path = str(parsed.path or "")
    except Exception:
        return False
    if host == "auth-cdn.oaistatic.com" and path.startswith("/assets/"):
        return path.endswith(".js")
    if host == "sentinel.openai.com" and path.startswith("/sentinel/"):
        return path.endswith(".js")
    return False


def _take_auth_asset_on_demand_budget() -> bool:
    global _AUTH_ASSET_ONDEMAND_BUDGET
    with _AUTH_ASSET_CACHE_LOCK:
        if _AUTH_ASSET_ONDEMAND_BUDGET <= 0:
            return False
        _AUTH_ASSET_ONDEMAND_BUDGET -= 1
        return True


def _auth_asset_url_lock(url: str) -> threading.Lock:
    with _AUTH_ASSET_CACHE_LOCK:
        lock = _AUTH_ASSET_URL_LOCKS.get(url)
        if lock is None:
            lock = threading.Lock()
            _AUTH_ASSET_URL_LOCKS[url] = lock
        return lock


def _auth_asset_cache_paths(url: str) -> tuple[Path, Path]:
    key = hashlib.sha256(str(url or "").encode("utf-8")).hexdigest()
    directory = _auth_asset_cache_dir()
    return directory / f"{key}.body", directory / f"{key}.json"


def _sanitize_auth_asset_headers(headers) -> dict[str, str]:
    sanitized: dict[str, str] = {}
    try:
        items = dict(headers or {}).items()
    except Exception:
        items = []
    for key, value in items:
        name = str(key or "").strip()
        if not name or name.lower() in _AUTH_ASSET_CACHE_HEADER_DROP:
            continue
        sanitized[name] = str(value)
    return sanitized


def _load_cached_auth_asset(url: str) -> tuple[int, dict[str, str], bytes] | None:
    with _AUTH_ASSET_CACHE_LOCK:
        memory_entry = _AUTH_ASSET_MEMORY.get(url)
    if memory_entry is not None:
        return memory_entry
    body_path, meta_path = _auth_asset_cache_paths(url)
    try:
        if not body_path.is_file() or not meta_path.is_file():
            return None
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        status = int(meta.get("status") or 0)
        if status != 200:
            return None
        headers = _sanitize_auth_asset_headers(meta.get("headers") or {})
        body = body_path.read_bytes()
        entry = (status, headers, body)
    except Exception:
        return None
    with _AUTH_ASSET_CACHE_LOCK:
        _AUTH_ASSET_MEMORY[url] = entry
    return entry


def _prune_auth_asset_cache() -> None:
    try:
        directory = _auth_asset_cache_dir()
        entries: list[tuple[float, Path]] = []
        total = 0
        for body_path in directory.glob("*.body"):
            try:
                stat = body_path.stat()
            except OSError:
                continue
            total += int(stat.st_size)
            entries.append((float(stat.st_mtime), body_path))
        if total <= _AUTH_ASSET_CACHE_MAX_BYTES:
            return
        entries.sort()
        for _mtime, body_path in entries:
            if total <= _AUTH_ASSET_CACHE_MAX_BYTES:
                break
            try:
                total -= int(body_path.stat().st_size)
            except OSError:
                pass
            for path in (body_path, body_path.with_suffix(".json")):
                try:
                    path.unlink()
                except OSError:
                    pass
    except Exception:
        pass


def _auth_asset_index_path() -> Path:
    return _auth_asset_cache_dir() / "index.json"


def _read_auth_asset_index() -> tuple[list[str], float]:
    try:
        payload = json.loads(_auth_asset_index_path().read_text(encoding="utf-8"))
    except Exception:
        return [], 0.0
    urls = [
        str(url).strip()
        for url in (payload.get("urls") or [])
        if isinstance(url, str) and _auth_asset_cache_allowed(url)
    ]
    try:
        fetched_at = float(payload.get("fetched_at") or 0.0)
    except (TypeError, ValueError):
        fetched_at = 0.0
    return sorted(set(urls)), fetched_at


def _write_auth_asset_index(urls: list[str], fetched_at: float) -> None:
    path = _auth_asset_index_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(path.name + f".{threading.get_ident()}.tmp")
        temp.write_text(
            json.dumps(
                {"fetched_at": fetched_at, "urls": sorted(set(urls))},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        os.replace(temp, path)
    except Exception:
        pass


def _auth_asset_proxy_config(proxy: str) -> dict[str, str]:
    text = str(proxy or "").strip()
    if not text:
        return {}
    return {"http": text, "https": text}


def _discover_auth_asset_urls(proxy: str) -> list[str]:
    import re

    session = requests.Session(impersonate="chrome")
    try:
        response = session.get(
            f"{OPENAI_AUTH}/log-in-or-create-account",
            timeout=20,
            allow_redirects=True,
            proxies=_auth_asset_proxy_config(proxy),
        )
        if int(getattr(response, "status_code", 0) or 0) != 200:
            return []
        html = str(getattr(response, "text", "") or "")
    except Exception:
        return []
    found = set(re.findall(r"https://auth-cdn\.oaistatic\.com/assets/[^\s\"'<>]+", html))
    try:
        bootstrap = session.get(
            "https://sentinel.openai.com/backend-api/sentinel/sdk.js",
            timeout=20,
            allow_redirects=True,
            proxies=_auth_asset_proxy_config(proxy),
        )
        if int(getattr(bootstrap, "status_code", 0) or 0) == 200:
            bootstrap_text = str(getattr(bootstrap, "text", "") or "")
            found.update(
                re.findall(
                    r"https://sentinel\.openai\.com/sentinel/[^\s\"'<>]+/sdk\.js",
                    bootstrap_text,
                )
            )
    except Exception:
        pass
    return sorted(url for url in found if _auth_asset_cache_allowed(url))


def _download_auth_assets(urls: list[str], proxy: str) -> int:
    from concurrent.futures import ThreadPoolExecutor

    proxy_config = _auth_asset_proxy_config(proxy)
    local = threading.local()

    def _fetch(url: str) -> int:
        session = getattr(local, "session", None)
        if session is None:
            session = requests.Session(impersonate="chrome")
            local.session = session
        try:
            response = session.get(
                url,
                timeout=20,
                allow_redirects=True,
                proxies=proxy_config,
            )
        except Exception:
            return 0
        try:
            status = int(getattr(response, "status_code", 0) or 0)
            if status != 200:
                return 0
            body = bytes(getattr(response, "content", b"") or b"")
            if not body:
                return 0
            _store_cached_auth_asset(url, status, dict(response.headers or {}), body)
            return 1
        except Exception:
            return 0

    fetched = 0
    with ThreadPoolExecutor(max_workers=6) as pool:
        for result in pool.map(_fetch, urls):
            fetched += int(result or 0)
    return fetched


def _warm_auth_asset_cache(proxy: str, log_fn=None) -> tuple[int, int]:
    """Populate immutable auth JS once, shared by every worker in the process."""
    global _AUTH_ASSET_WARMED_AT, _AUTH_ASSET_ONDEMAND_BUDGET
    with _AUTH_ASSET_WARM_LOCK:
        now = time.time()
        if _AUTH_ASSET_WARMED_AT and now - _AUTH_ASSET_WARMED_AT < _AUTH_ASSET_WARM_TTL_SECONDS:
            return 0, 0
        with _AUTH_ASSET_CACHE_LOCK:
            _AUTH_ASSET_ONDEMAND_BUDGET = 12
        urls, fetched_at = _read_auth_asset_index()
        index_fresh = bool(urls) and (now - fetched_at < _AUTH_ASSET_WARM_TTL_SECONDS)
        if not index_fresh:
            discovered = _discover_auth_asset_urls(proxy)
            if discovered:
                urls = discovered
                fetched_at = now
                _write_auth_asset_index(urls, fetched_at)
        if not urls:
            _AUTH_ASSET_WARMED_AT = now
            return 0, 0
        missing = [url for url in urls if _load_cached_auth_asset(url) is None]
        cached = len(urls) - len(missing)
        fetched = _download_auth_assets(missing, proxy) if missing else 0
        _AUTH_ASSET_WARMED_AT = now
        if fetched > 0 and callable(log_fn):
            log_fn(f"认证静态资源缓存预热完成: 新增 {fetched} 个，复用 {cached} 个")
        return fetched, cached


def _store_cached_auth_asset(
    url: str,
    status: int,
    headers: dict[str, str],
    body: bytes,
) -> None:
    global _AUTH_ASSET_STORE_COUNT
    if int(status) != 200 or not body:
        return
    safe_headers = _sanitize_auth_asset_headers(headers)
    entry = (200, safe_headers, body)
    with _AUTH_ASSET_CACHE_LOCK:
        _AUTH_ASSET_MEMORY[url] = entry
    body_path, meta_path = _auth_asset_cache_paths(url)
    suffix = f".{threading.get_ident()}.tmp"
    try:
        body_path.parent.mkdir(parents=True, exist_ok=True)
        temp_body = body_path.with_name(body_path.name + suffix)
        temp_meta = meta_path.with_name(meta_path.name + suffix)
        temp_body.write_bytes(body)
        temp_meta.write_text(
            json.dumps(
                {"url": url, "status": 200, "headers": safe_headers},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        os.replace(temp_body, body_path)
        os.replace(temp_meta, meta_path)
    except Exception:
        try:
            temp_body.unlink()
        except Exception:
            pass
        try:
            temp_meta.unlink()
        except Exception:
            pass
    with _AUTH_ASSET_CACHE_LOCK:
        _AUTH_ASSET_STORE_COUNT += 1
        should_prune = _AUTH_ASSET_STORE_COUNT % 32 == 0
    if should_prune:
        _prune_auth_asset_cache()


class _SentinelBrowserRuntime:
    """Hidden Camoufox context for auth initialization and Sentinel tokens.

    OpenAI's authorize endpoint is protected by Cloudflare and Sentinel tokens
    are only accepted when produced by the official SDK inside a real browser
    context.  Registration HTTP itself remains protocol-based; this browser is
    reused for the authorize handshake and every sentinel header.
    """

    _BLOCKED_RESOURCE_TYPES = frozenset({"image", "media", "font", "stylesheet"})
    _BLOCKED_HOST_SUFFIXES = (
        "cdn.oaistatic.com",
        "ab.chatgpt.com",
        "statsig.com",
        "statsigapi.net",
        "sentry.io",
        "segment.io",
        "segment.com",
        "datadoghq.com",
        "browser-intake-datadoghq.com",
        "amplitude.com",
        "google-analytics.com",
        "googletagmanager.com",
        "doubleclick.net",
        "facebook.net",
        "intercom.io",
        "intercomcdn.com",
        "featuregates.org",
        "growthbook.io",
        "posthog.com",
        "mixpanel.com",
        "gvt1.com",
        "gvt2.com",
        "update.googleapis.com",
        "dl.google.com",
        "safebrowsing.googleapis.com",
        "shavar.services.mozilla.com",
        "firefox.settings.services.mozilla.com",
        "aus5.mozilla.org",
    )

    def __init__(
        self,
        session,
        *,
        user_agent: str,
        proxy: str | None,
        device_id: str = "",
        log_fn: Callable[[str], None] | None = None,
    ):
        from camoufox import DefaultAddons
        from camoufox.sync_api import Camoufox

        del user_agent  # Camoufox supplies a coherent browser fingerprint.
        self._session = session
        self._log = log_fn or (lambda _message: None)
        self._proxy = str(proxy or "").strip()
        self._device_id = str(device_id or "").strip()
        self._strict_asset_blocking = False
        self._minimal_chatgpt_home = False
        self._oauth_callback_handled = False
        try:
            _warm_auth_asset_cache(self._proxy, log_fn=self._log)
        except Exception as exc:
            self._log(f"认证静态资源缓存预热跳过: {str(exc)[:120]}")
        self._camoufox = None
        self._browser = None
        self._page = None
        launch_options = {
            "headless": True,
            "locale": "en-US",
            "block_webrtc": True,
            "exclude_addons": [DefaultAddons.UBO],
            "firefox_user_prefs": dict(LEAN_CAMOUFOX_PREFS),
        }
        if proxy:
            parsed_proxy = urlparse(proxy)
            if parsed_proxy.scheme and parsed_proxy.hostname and parsed_proxy.port:
                proxy_config = {
                    "server": (
                        f"{parsed_proxy.scheme}://"
                        f"{parsed_proxy.hostname}:{parsed_proxy.port}"
                    )
                }
                if parsed_proxy.username:
                    proxy_config["username"] = parsed_proxy.username
                if parsed_proxy.password:
                    proxy_config["password"] = parsed_proxy.password
                launch_options["proxy"] = proxy_config
                launch_options["geoip"] = True
            else:
                launch_options["proxy"] = {"server": proxy}

        # Keep the context manager alive for the whole registration attempt.
        # Camoufox guarantees that a failed launch releases its Sync API loop.
        self._camoufox = Camoufox(**launch_options)
        self._browser = self._camoufox.__enter__()
        self._page = self._browser.new_page()
        self._seed_device_id(self._device_id)
        self._install_resource_blocking()

    def _install_resource_blocking(self) -> None:
        try:
            self._page.route("**/*", self._route_request)
        except Exception:
            pass

    def _route_request(self, route, request) -> None:
        try:
            resource_type = str(getattr(request, "resource_type", "") or "").lower()
            url = str(getattr(request, "url", "") or "")
            host = str(urlparse(url).hostname or "").lower()
            if resource_type in self._BLOCKED_RESOURCE_TYPES:
                route.abort()
                return
            if host and (
                host in self._BLOCKED_HOST_SUFFIXES
                or any(host.endswith(f".{suffix}") for suffix in self._BLOCKED_HOST_SUFFIXES)
            ):
                route.abort()
                return
            if _is_telemetry_url(url):
                route.abort()
                return
            if getattr(self, "_minimal_chatgpt_home", False) and resource_type == "document":
                parsed = urlparse(url)
                path = str(parsed.path or "")
                if host == "chatgpt.com" and path.startswith("/api/auth/callback"):
                    if self._handle_oauth_callback(route, url):
                        return
                if host == "chatgpt.com" and not path.startswith("/api/auth/"):
                    route.fulfill(
                        status=200,
                        content_type="text/html; charset=utf-8",
                        body="<!doctype html><html><head><title>ChatGPT</title></head><body></body></html>",
                    )
                    return
            if (
                getattr(self, "_strict_asset_blocking", False)
                and resource_type in {"script", "stylesheet", "font", "image", "media"}
                and not host.endswith("challenges.cloudflare.com")
                and not host.endswith("hcaptcha.com")
            ):
                route.abort()
                return
            if resource_type in {"script", "stylesheet"} and _auth_asset_cache_allowed(
                url, str(getattr(request, "method", "GET") or "GET")
            ):
                if self._serve_cached_asset(route, url):
                    return
                if _is_sentinel_sdk_url(url) or _take_auth_asset_on_demand_budget():
                    if self._fetch_cached_asset(route, url):
                        return
            route.continue_()
        except Exception:
            try:
                route.continue_()
            except Exception:
                pass

    def _serve_cached_asset(self, route, url: str) -> bool:
        """Serve immutable auth assets once downloaded instead of per worker."""
        cached = _load_cached_auth_asset(url)
        if cached is None:
            return False
        status, headers, body = cached
        route.fulfill(status=status, headers=headers, body=body)
        return True

    def _apply_set_cookie_headers(self, request_url: str, headers_array) -> None:
        entries: list[dict] = []
        for item in list(headers_array or []):
            try:
                name = str(item.get("name") or "")
                value = str(item.get("value") or "")
            except Exception:
                continue
            if name.lower() != "set-cookie":
                continue
            entries.extend(_parse_set_cookie_header(value, request_url))
        if not entries:
            return
        for entry in entries:
            try:
                self._page.context.add_cookies([entry])
            except Exception:
                pass

    def _handle_oauth_callback(self, route, url: str) -> bool:
        try:
            response = route.fetch(max_redirects=0)
            status = int(getattr(response, "status", 0) or 0)
            headers_array = []
            try:
                headers_array = list(response.headers_array or [])
            except Exception:
                headers_array = []
            self._apply_set_cookie_headers(url, headers_array)
            if 200 <= status < 400:
                self._oauth_callback_handled = True
                route.fulfill(
                    status=200,
                    content_type="text/html; charset=utf-8",
                    body="<!doctype html><html><head><title>ChatGPT</title></head><body></body></html>",
                )
                self._log("OAuth callback 已同步会话 Cookie（跳过首页加载）")
                return True
        except Exception as exc:
            self._log(f"OAuth callback 轻量处理失败，回退完整加载: {str(exc)[:120]}")
        return False

    def _fetch_cached_asset(self, route, url: str) -> bool:
        """Fetch a tiny versioned Sentinel SDK on miss, then share it."""
        with _auth_asset_url_lock(url):
            cached = _load_cached_auth_asset(url)
            if cached is None:
                response = route.fetch()
                status = int(getattr(response, "status", 0) or 0)
                headers = _sanitize_auth_asset_headers(
                    dict(getattr(response, "headers", {}) or {})
                )
                body = bytes(response.body() or b"")
                if status == 200 and body:
                    _store_cached_auth_asset(url, status, headers, body)
                route.fulfill(status=status, headers=headers, body=body)
                return True
            status, headers, body = cached
        route.fulfill(status=status, headers=headers, body=body)
        return True

    @classmethod
    def create(cls, *args, **kwargs):
        """Construct the runtime without leaking it when initialization fails."""
        runtime = cls.__new__(cls)
        try:
            cls.__init__(runtime, *args, **kwargs)
        except Exception:
            runtime.close()
            raise
        return runtime

    def _seed_device_id(self, device_id: str) -> None:
        value = str(device_id or "").strip()
        if not value or self._page is None:
            return
        try:
            from .browser_register import _seed_browser_device_id

            _seed_browser_device_id(self._page, value)
        except Exception:
            pass

    def set_device_id(self, device_id: str) -> None:
        value = str(device_id or "").strip()
        if not value or value == self._device_id:
            return
        self._device_id = value
        self._seed_device_id(value)

    def _read_csrf_from_page(self, timeout: float = 15.0) -> str:
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                text = str(
                    self._page.evaluate(
                        "() => document.body ? (document.body.innerText || document.body.textContent || '') : ''"
                    )
                    or ""
                ).strip()
            except Exception:
                text = ""
            if text.startswith("{"):
                try:
                    payload = json.loads(text)
                    token = str((payload or {}).get("csrfToken") or "").strip()
                    if token:
                        return token
                except Exception:
                    pass
            try:
                title = str(self._page.title() or "").lower()
            except Exception:
                title = ""
            if "just a moment" in title or "attention required" in title:
                time.sleep(0.5)
                continue
            time.sleep(0.5)
        return ""

    def _is_cloudflare_challenge(self) -> bool:
        try:
            current = str(self._page.url or "").lower()
        except Exception:
            current = ""
        if "/cdn-cgi/challenge-platform" in current:
            return True
        try:
            title = str(self._page.title() or "").lower()
        except Exception:
            title = ""
        if (
            "just a moment" in title
            or "attention required" in title
            or "checking your browser" in title
        ):
            return True
        try:
            text = str(
                self._page.evaluate(
                    "() => document.body ? (document.body.innerText || '').slice(0, 500) : ''"
                )
                or ""
            ).lower()
        except Exception:
            text = ""
        return (
            "just a moment" in text
            or "verify you are human" in text
            or "checking your browser" in text
        )

    @staticmethod
    def _authorize_url_ready(url: str) -> bool:
        text = str(url or "").strip()
        if not text:
            return False
        if "auth_page=" in text.lower():
            return True
        path = urlparse(text).path.lower()
        return path.startswith("/create-account/password") or path.startswith("/about-you")

    def _wait_leave_authorize(self, timeout: float) -> tuple[str, str]:
        """Wait until the authorize flow reaches an actionable auth page.

        Returns (url, state): ready / authorize_page / challenge / intermediate.
        A bare `/email-verification` without `auth_page` is an intermediate
        state; using it for the password step previously caused invalid_auth_step.
        """
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                current = str(self._page.url or "")
            except Exception:
                current = ""
            if current and "/oauth/authorize" not in current:
                if self._authorize_url_ready(current):
                    return current, "ready"
            time.sleep(0.5)
        try:
            current = str(self._page.url or "")
        except Exception:
            current = ""
        if self._is_cloudflare_challenge():
            return current, "challenge"
        if current and "/oauth/authorize" not in current:
            return current, "intermediate"
        return current, "authorize_page"

    def _authorize_signup(self, authorize_url: str) -> str:
        from .browser_register import _goto_with_retry

        final_url = ""
        last_state = "failed"
        navigated = False
        for attempt in range(1, 4):
            navigated = False
            try:
                _goto_with_retry(
                    self._page,
                    authorize_url,
                    wait_until="domcontentloaded",
                    timeout=20_000,
                    attempts=1,
                    log=self._log,
                )
                navigated = True
            except Exception as exc:
                self._log(f"Authorize 访问超时/失败 ({attempt}/3): {str(exc)[:140]}")
                try:
                    current = str(self._page.url or "")
                except Exception:
                    current = ""
                # page.goto 可能因 Cloudflare 挑战慢而超时，但页面其实已开始跳转。
                navigated = bool(current and "/oauth/authorize" in current)
            if navigated:
                final_url, last_state = self._wait_leave_authorize(30.0)
                if last_state == "ready":
                    self._log(f"Authorize -> {final_url[:120]}")
                    return final_url
                if last_state == "authorize_page":
                    # 授权页已正常加载但未跳转；保留原有行为继续后续步骤。
                    final_url = str(final_url or getattr(self._page, "url", "") or "").strip()
                    self._log(f"Authorize -> {final_url[:120]}")
                    return final_url
                if last_state == "challenge":
                    self._log(
                        f"Authorize 仍停留在 Cloudflare 挑战页 ({attempt}/3)，重新加载授权页..."
                    )
                else:
                    self._log(
                        f"Authorize 停留在中间页面（缺少 auth_page）({attempt}/3)，重新加载授权页..."
                    )
            elif attempt < 3:
                time.sleep(1.5 * attempt)
        self._log(f"Authorize -> {str(final_url or '')[:120]}")
        if not navigated:
            raise _transient_auth_error(
                "OpenAI 授权页访问失败（授权会话未建立，未提交密码/验证码）"
            )
        if last_state == "intermediate":
            raise _transient_auth_error(
                "OpenAI 授权页未返回 auth_page 会话（未提交密码/验证码）"
            )
        raise _transient_auth_error(
            "OpenAI 授权页 Cloudflare 验证超时（授权会话未建立，未提交密码/验证码）"
        )

    def start_signup(self, email: str) -> str:
        """Run the Cloudflare-protected authorize handshake in Camoufox.

        Uses lightweight JSON endpoints on chatgpt.com instead of loading the
        full SPA so registration stays fast and low-traffic.
        """
        from .browser_register import (
            _get_browser_csrf_token,
            _goto_with_retry,
            _start_browser_signin,
        )

        self._seed_device_id(self._device_id)
        self._log("使用浏览器上下文初始化注册授权会话...")
        csrf_url = f"{CHATGPT_APP}/api/auth/csrf"
        csrf_token = ""
        self._strict_asset_blocking = True
        for attempt in range(1, 4):
            try:
                _goto_with_retry(
                    self._page,
                    csrf_url,
                    wait_until="domcontentloaded",
                    timeout=30_000,
                    log=self._log,
                )
            except Exception as exc:
                self._log(f"CSRF 页访问失败 ({attempt}/3): {exc}")
            csrf_token = self._read_csrf_from_page(timeout=12.0) or _get_browser_csrf_token(self._page)
            if csrf_token:
                break
            if attempt < 3:
                time.sleep(1.0 * attempt)
        if not csrf_token:
            raise _transient_auth_error(
                "连续 3 次获取 CSRF token 失败（未提交密码/验证码）"
            )
        self._log("已获取 CSRF token")

        self._log(f"提交邮箱: {email}")
        self._strict_asset_blocking = False
        authorize_url = _start_browser_signin(self._page, email, self._device_id, csrf_token)
        if not authorize_url:
            raise _transient_auth_error(
                "提交邮箱失败，未获取 authorize URL（未提交密码/验证码）"
            )

        final_url = self._authorize_signup(authorize_url)
        self.export_cookies()
        return final_url

    def export_cookies(self) -> None:
        """Copy browser cookies (including Cloudflare clearance) into the curl session."""
        try:
            cookies = self._page.context.cookies()
        except Exception:
            return
        for item in cookies or []:
            name = str(item.get("name") or "").strip()
            value = item.get("value")
            if not name or value is None:
                continue
            domain = str(item.get("domain") or "").strip()
            path = str(item.get("path") or "/").strip() or "/"
            try:
                self._session.cookies.set(name, str(value), domain=domain, path=path)
            except Exception:
                try:
                    self._session.cookies.set(name, str(value))
                except Exception:
                    pass

    def _ensure_auth_page(self) -> None:
        try:
            current = str(getattr(self._page, "url", "") or "").lower()
        except Exception:
            current = ""
        if "auth.openai.com" in current:
            return
        try:
            self._page.goto(
                f"{OPENAI_AUTH}/about-you",
                wait_until="domcontentloaded",
                timeout=30_000,
            )
        except Exception:
            try:
                self._page.goto(
                    "https://auth.openai.com/about-you",
                    wait_until="domcontentloaded",
                )
            except Exception:
                pass

    def ensure_auth_url(self, url: str) -> None:
        target = str(url or "").strip()
        if not target:
            return
        try:
            current = str(self._page.url or "")
        except Exception:
            current = ""
        try:
            target_parsed = urlparse(target)
            current_parsed = urlparse(current)
            if (
                (target_parsed.hostname or "").lower() == (current_parsed.hostname or "").lower()
                and target_parsed.path.rstrip("/") == current_parsed.path.rstrip("/")
                and target_parsed.query == current_parsed.query
            ):
                return
        except Exception:
            pass
        from .browser_register import _goto_with_retry

        self.sync_cookies_from_session()
        try:
            _goto_with_retry(
                self._page,
                target,
                wait_until="domcontentloaded",
                timeout=20_000,
                attempts=1,
                log=self._log,
            )
        except Exception:
            try:
                self._page.goto(target, wait_until="domcontentloaded", timeout=20_000)
            except Exception:
                pass
        self.export_cookies()

    def token_headers(self, flow: str) -> dict[str, str]:
        from .browser_protocol_register import _browser_sentinel_headers

        self._ensure_auth_page()
        last_error: Exception | None = None
        for attempt in range(1, 4):
            try:
                return _browser_sentinel_headers(self._page, flow, self._log)
            except Exception as exc:
                text = str(exc)
                last_error = exc
                if not any(
                    marker in text
                    for marker in ("缺少字段", "未返回 token", "不是 JSON")
                ):
                    raise
                if attempt < 3:
                    self._log(
                        f"Sentinel token 生成不完整，重试 ({attempt}/3): {text[:120]}"
                    )
                    time.sleep(0.8 * attempt)
        raise last_error or RuntimeError("Sentinel token 生成失败")

    def sync_cookies_from_session(self) -> None:
        """Copy the curl session cookies into the browser context."""
        try:
            jar = list(self._session.cookies.jar)
        except Exception:
            jar = []
        entries = []
        for cookie in jar:
            name = str(getattr(cookie, "name", "") or "").strip()
            value = getattr(cookie, "value", None)
            domain = str(getattr(cookie, "domain", "") or "").strip()
            if not name or value is None or not domain:
                continue
            entries.append(
                {
                    "name": name,
                    "value": str(value),
                    "domain": domain,
                    "path": str(getattr(cookie, "path", "/") or "/"),
                }
            )
        if not entries:
            return
        try:
            self._page.context.add_cookies(entries)
        except Exception:
            for entry in entries:
                try:
                    self._page.context.add_cookies([entry])
                except Exception:
                    pass

    def complete_oauth_callback(self, callback_url: str) -> None:
        """Follow the OAuth callback in Camoufox so Cloudflare/session cookies settle."""
        from .browser_register import _goto_with_retry

        # The account already exists at this point; only cookies and the
        # session JSON are needed, so skip SPA bundles and static assets.
        self._strict_asset_blocking = True
        self._minimal_chatgpt_home = True
        self._oauth_callback_handled = False
        self.sync_cookies_from_session()
        try:
            try:
                _goto_with_retry(
                    self._page,
                    callback_url,
                    wait_until="domcontentloaded",
                    timeout=30_000,
                    log=self._log,
                )
            except Exception:
                try:
                    self._page.goto(callback_url, wait_until="domcontentloaded", timeout=30_000)
                except Exception:
                    pass
            if not self._oauth_callback_handled:
                deadline = time.time() + 20
                while time.time() < deadline:
                    try:
                        current = str(self._page.url or "")
                    except Exception:
                        current = ""
                    if "chatgpt.com" in current and "/api/auth/callback" not in current:
                        break
                    time.sleep(0.5)
            self.export_cookies()
        finally:
            self._minimal_chatgpt_home = False
            self._oauth_callback_handled = False

    def fetch_json(self, url: str) -> dict:
        """GET a JSON endpoint inside the browser context (Cloudflare-safe)."""
        self._strict_asset_blocking = True
        self.sync_cookies_from_session()
        try:
            self._page.goto(url, wait_until="domcontentloaded", timeout=30_000)
        except Exception:
            try:
                self._page.goto(url, wait_until="domcontentloaded", timeout=30_000)
            except Exception:
                pass
        deadline = time.time() + 15
        text = ""
        while time.time() < deadline:
            try:
                text = str(
                    self._page.evaluate(
                        "() => document.body ? (document.body.innerText || document.body.textContent || '') : ''"
                    )
                    or ""
                ).strip()
            except Exception:
                text = ""
            if text.startswith("{") and text.endswith("}"):
                break
            try:
                title = str(self._page.title() or "").lower()
            except Exception:
                title = ""
            if (
                "just a moment" not in title
                and "attention required" not in title
                and text
                and not text.lstrip().startswith("<")
            ):
                break
            time.sleep(0.5)
        if not text:
            raise RuntimeError("浏览器上下文未返回 JSON 响应")
        if text.lstrip().startswith("<"):
            raise RuntimeError(f"浏览器上下文返回 HTML 而非 JSON: {text[:120]}")
        try:
            payload = json.loads(text)
        except Exception as exc:
            raise RuntimeError(f"浏览器上下文返回非 JSON 数据: {text[:120]}") from exc
        if not isinstance(payload, dict):
            raise RuntimeError("浏览器上下文返回的 JSON 不是对象")
        self.export_cookies()
        return payload

    def close(self) -> None:
        runtime = getattr(self, "_camoufox", None)
        self._camoufox = None
        self._browser = None
        self._page = None
        if runtime is not None:
            try:
                runtime.__exit__(None, None, None)
            except Exception:
                pass


class OpenAISentinelClient:
    def __init__(
        self,
        session,
        *,
        user_agent: str,
        proxy: str | None = None,
        use_browser_runtime: bool = True,
        log_fn: Callable[[str], None] | None = None,
    ):
        self.session = session
        self.user_agent = user_agent
        self.proxy = proxy
        self.use_browser_runtime = use_browser_runtime
        self.log_fn = log_fn
        self._browser_runtime: _SentinelBrowserRuntime | None = None

    def browser_runtime(self, device_id: str) -> _SentinelBrowserRuntime:
        if self._browser_runtime is None:
            self._browser_runtime = _SentinelBrowserRuntime.create(
                self.session,
                user_agent=self.user_agent,
                proxy=self.proxy,
                device_id=device_id,
                log_fn=self.log_fn,
            )
        else:
            self._browser_runtime.set_device_id(device_id)
        return self._browser_runtime

    def build_headers(self, device_id: str, flow: str) -> dict[str, str]:
        if self.use_browser_runtime:
            return self.browser_runtime(device_id).token_headers(flow)
        return {"openai-sentinel-token": self._build_legacy_header(device_id, flow)}

    def build_header(self, device_id: str, flow: str) -> str:
        return self.build_headers(device_id, flow)["openai-sentinel-token"]

    def _build_legacy_header(self, device_id: str, flow: str) -> str:
        generator = _SentinelTokenGenerator(self.user_agent)
        proof = generator.requirements()
        response = self.session.post(
            SENTINEL_REQ_URL,
            data=json.dumps({"p": proof, "id": device_id, "flow": flow}),
            headers={
                "accept": "*/*",
                "content-type": "text/plain;charset=UTF-8",
                "origin": SENTINEL_BASE,
                "referer": SENTINEL_FRAME_URL,
            },
        )
        payload = _response_json(response)
        challenge = str(payload.get("token") or "").strip()
        if getattr(response, "status_code", 0) >= 400 or not challenge:
            raise RuntimeError(f"Sentinel challenge 获取失败: {_response_error(response, payload)}")
        pow_info = payload.get("proofofwork") or {}
        if pow_info.get("required") and pow_info.get("seed"):
            enforcement = generator.enforcement(
                str(pow_info.get("seed") or ""),
                str(pow_info.get("difficulty") or "0"),
            )
        else:
            enforcement = proof
        return json.dumps(
            {
                "p": enforcement,
                "t": "",
                "c": challenge,
                "id": device_id,
                "flow": flow,
            },
            separators=(",", ":"),
        )

    def close(self) -> None:
        if self._browser_runtime is not None:
            self._browser_runtime.close()
            self._browser_runtime = None


class ChatGPTProtocolRegister:
    """Synchronous worker compatible with ``ProtocolMailboxAdapter``."""

    user_agent = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36"
    )

    def __init__(
        self,
        *,
        proxy: str | None = None,
        otp_callback: Callable[[], str] | None = None,
        log_fn: Callable[[str], None] | None = None,
        cancel_check: Callable[[], bool] | None = None,
        impersonate: str = "chrome136",
        session=None,
        sentinel_runtime: bool = True,
        enable_2fa: bool = False,
    ):
        self.proxy = str(proxy or "").strip() or None
        self.otp_callback = otp_callback
        self.log = log_fn or (lambda _message: None)
        self.cancel_check = cancel_check or (lambda: False)
        self.sentinel_runtime = bool(sentinel_runtime)
        self.enable_2fa = bool(enable_2fa)
        self._auth_page_url = ""
        if session is None:
            kwargs = {"impersonate": impersonate, "timeout": 60}
            if self.proxy:
                kwargs["proxies"] = {"http": self.proxy, "https": self.proxy}
            session = requests.Session(**kwargs)
        self.session = session
        self.sentinel = OpenAISentinelClient(
            session,
            user_agent=self.user_agent,
            proxy=self.proxy,
            use_browser_runtime=sentinel_runtime,
            log_fn=self.log,
        )
        self.device_id = str(uuid.uuid4())

    def _check_cancelled(self) -> None:
        if self.cancel_check():
            raise RuntimeError("任务已取消")

    def _common_headers(self, referer: str) -> dict:
        return {
            "accept": "application/json",
            "content-type": "application/json",
            "origin": OPENAI_AUTH,
            "referer": referer,
            "user-agent": self.user_agent,
        }

    def _browser_runtime(self) -> _SentinelBrowserRuntime | None:
        if not self.sentinel_runtime:
            return None
        return self.sentinel.browser_runtime(self.device_id)

    def _sync_device_id(self) -> str:
        try:
            cookie_device_id = str(self.session.cookies.get("oai-did") or "").strip()
            if cookie_device_id:
                self.device_id = cookie_device_id
        except Exception:
            pass
        return self.device_id

    @staticmethod
    def _auth_page_token(url: str) -> str:
        try:
            values = parse_qs(urlparse(str(url or "")).query)
            return str((values.get("auth_page") or [""])[0] or "").strip()
        except Exception:
            return ""

    def _auth_scoped_url(self, current_url: str, target: str) -> str:
        url = urljoin(OPENAI_AUTH, str(target or "").strip())
        token = self._auth_page_token(current_url)
        parsed = urlparse(url)
        if (
            token
            and (parsed.hostname or "").lower() == "auth.openai.com"
            and "auth_page=" not in url
        ):
            sep = "&" if "?" in url else "?"
            url = f"{url}{sep}{urlencode({'auth_page': token})}"
        return url

    def _remember_auth_url(self, response, fallback: str = "") -> str:
        url = str(getattr(response, "url", "") or "").strip() or str(fallback or "").strip()
        if url:
            self._auth_page_url = url
        return url

    def _follow_authorize_chain(self, location: str) -> str:
        current = str(location or "").strip()
        for _ in range(15):
            if not current:
                return ""
            self._check_cancelled()
            requested_url = urljoin(OPENAI_AUTH, current)
            response = self.session.get(requested_url, allow_redirects=False)
            next_url = str(response.headers.get("location") or "").strip()
            if not next_url:
                return str(getattr(response, "url", "") or requested_url)
            current = next_url
        raise RuntimeError("OpenAI 授权重定向次数过多")

    def _initialize_signup(self, email: str, browser_runtime=None) -> str:
        self.log("初始化 ChatGPT 协议注册会话...")
        if browser_runtime is not None:
            final_url = browser_runtime.start_signup(email)
            self._sync_device_id()
            if not final_url:
                raise RuntimeError("OpenAI 注册授权初始化失败: 未获取到授权跳转地址")
            self._auth_page_url = final_url
            return final_url
        response = self.session.get(CHATGPT_APP, allow_redirects=True)
        if getattr(response, "status_code", 0) >= 400:
            raise RuntimeError(f"ChatGPT 首页访问失败: {_response_error(response)}")
        csrf_response = self.session.get(f"{CHATGPT_APP}/api/auth/csrf")
        csrf_payload = _response_json(csrf_response)
        csrf_token = str(csrf_payload.get("csrfToken") or "").strip()
        if getattr(csrf_response, "status_code", 0) != 200 or not csrf_token:
            raise RuntimeError(f"CSRF 获取失败: {_response_error(csrf_response, csrf_payload)}")

        query = urlencode(
            {
                "prompt": "login",
                "ext-oai-did": self.device_id,
                "auth_session_logging_id": str(uuid.uuid4()),
                "screen_hint": "login_or_signup",
                "login_hint": email,
            }
        )
        signin_response = self.session.post(
            f"{CHATGPT_APP}/api/auth/signin/openai?{query}",
            data=urlencode(
                {
                    "callbackUrl": f"{CHATGPT_APP}/",
                    "csrfToken": csrf_token,
                    "json": "true",
                }
            ),
            headers={
                "accept": "application/json",
                "content-type": "application/x-www-form-urlencoded",
                "origin": CHATGPT_APP,
                "referer": f"{CHATGPT_APP}/",
                "user-agent": self.user_agent,
            },
            allow_redirects=False,
        )
        signin_payload = _response_json(signin_response)
        location = str(
            signin_payload.get("url")
            or signin_response.headers.get("location")
            or ""
        ).strip()
        if getattr(signin_response, "status_code", 0) >= 400 or not location:
            raise RuntimeError(f"OpenAI 注册授权初始化失败: {_response_error(signin_response, signin_payload)}")
        final_url = self._follow_authorize_chain(location)
        try:
            cookie_device_id = str(self.session.cookies.get("oai-did") or "").strip()
            if cookie_device_id:
                self.device_id = cookie_device_id
        except Exception:
            pass
        self._auth_page_url = final_url
        return final_url

    def _prepare_password_registration(self, email: str, password: str, referer: str) -> str:
        current_auth_url = str(referer or self._auth_page_url or "").strip()
        password_url = self._auth_scoped_url(current_auth_url, "/create-account/password")
        response = self.session.get(
            password_url,
            headers={
                "referer": str(current_auth_url or f"{OPENAI_AUTH}/email-verification"),
                "user-agent": self.user_agent,
            },
            allow_redirects=True,
        )
        if getattr(response, "status_code", 0) >= 400:
            raise RuntimeError(f"ChatGPT 密码设置页访问失败: {_response_error(response)}")
        current_auth_url = self._remember_auth_url(response, password_url)
        self._sync_device_id()

        password_result = self._register_password(email, password)
        continue_url = str(password_result.get("continue_url") or "").strip()
        if not continue_url:
            raise RuntimeError("设置 ChatGPT 密码成功但缺少验证码跳转地址")
        otp_send_url = urljoin(OPENAI_AUTH, continue_url)
        response = self.session.get(
            otp_send_url,
            headers={
                "referer": current_auth_url or password_url,
                "user-agent": self.user_agent,
            },
            allow_redirects=True,
        )
        if getattr(response, "status_code", 0) >= 400:
            raise RuntimeError(f"ChatGPT 验证码发送失败: {_response_error(response)}")
        self._sync_device_id()
        return self._remember_auth_url(response, otp_send_url)

    def _prepare_browser_auth_page(self, url: str) -> None:
        runtime = self._browser_runtime()
        ensure = getattr(runtime, "ensure_auth_url", None) if runtime is not None else None
        if not callable(ensure):
            return
        try:
            ensure(url)
        except Exception as exc:
            self.log(f"同步 Sentinel 浏览器认证页失败: {str(exc)[:120]}")

    def _resend_otp(self, otp_page_url: str = "") -> None:
        headers = self._common_headers(
            otp_page_url or self._auth_page_url or f"{OPENAI_AUTH}/email-verification"
        )
        last_error = "重新发送邮箱验证码失败"
        for path, body in (
            ("/api/accounts/email-otp/resend", None),
            ("/api/accounts/passwordless/send-otp", {}),
        ):
            self._check_cancelled()
            response = self.session.post(
                f"{OPENAI_AUTH}{path}",
                headers=headers,
                json=body,
                allow_redirects=False,
            )
            payload = _response_json(response)
            status_code = int(getattr(response, "status_code", 0) or 0)
            if (
                status_code in {200, 201, 204}
                and not payload.get("error")
                and payload.get("success") is not False
            ):
                self.log("邮箱验证码已重新发送")
                return
            last_error = _response_error(response, payload)
            if status_code in {400, 404, 405, 409}:
                continue
            raise RuntimeError(f"重新发送邮箱验证码失败: {last_error}")
        raise RuntimeError(f"重新发送邮箱验证码失败: {last_error}")

    def _wait_and_validate_otp(self, otp_page_url: str) -> dict:
        refresh_before_ids = getattr(self.otp_callback, "refresh_before_ids", None)
        last_error = ""
        for attempt in range(1, 4):
            self._check_cancelled()
            code = str(self.otp_callback() or "").strip()
            if not code:
                raise RuntimeError("未收到 Outlook 验证码")
            try:
                validation = self._validate_otp(code, otp_page_url)
                self.log("邮箱验证码校验通过")
                return validation
            except Exception as exc:
                last_error = str(exc)
                lowered = last_error.lower()
                retryable = (
                    "wrong_email_otp_code" in lowered
                    or "邮箱验证码校验失败" in last_error
                    or "invalid code" in lowered
                    or "incorrect code" in lowered
                    or "expired" in lowered
                )
                if not retryable or attempt >= 3:
                    raise
                self.log(
                    f"邮箱验证码无效或已过期，重新发送后重试 ({attempt}/3): "
                    f"{last_error[:160]}"
                )
                if callable(refresh_before_ids):
                    try:
                        refresh_before_ids()
                    except Exception as refresh_exc:
                        self.log(f"刷新取码基线失败: {str(refresh_exc)[:120]}")
                self._resend_otp(otp_page_url)
                time.sleep(0.5)
        raise RuntimeError(f"邮箱验证码校验失败: {last_error}")

    def _validate_otp(self, code: str, referer: str = "") -> dict:
        self._sync_device_id()
        target_referer = referer or self._auth_page_url or f"{OPENAI_AUTH}/email-verification"
        self._prepare_browser_auth_page(target_referer)
        headers = self._common_headers(target_referer)
        headers.update(
            self.sentinel.build_headers(self.device_id, "email_otp_validate")
        )
        response = self.session.post(
            OPENAI_API_ENDPOINTS["validate_otp"],
            json={"code": code},
            headers=headers,
        )
        payload = _response_json(response)
        if getattr(response, "status_code", 0) >= 400 or payload.get("error"):
            raise RuntimeError(f"邮箱验证码校验失败: {_response_error(response, payload)}")
        return payload

    def _register_password(self, email: str, password: str) -> dict:
        self._sync_device_id()
        target_referer = self._auth_page_url or f"{OPENAI_AUTH}/create-account/password"
        self._prepare_browser_auth_page(target_referer)
        headers = self._common_headers(target_referer)
        headers.update(self.sentinel.build_headers(
            self.device_id,
            "username_password_create",
        ))
        response = self.session.post(
            OPENAI_API_ENDPOINTS["register"],
            json={"password": password, "username": email},
            headers=headers,
        )
        payload = _response_json(response)
        if getattr(response, "status_code", 0) >= 400 or payload.get("error"):
            raise RuntimeError(f"设置 ChatGPT 密码失败: {_response_error(response, payload)}")
        return payload

    def _create_account(
        self,
        name: str,
        birthdate: str,
        referer: str = "",
        *,
        refresh_url: str = "",
        refresh_referer: str = "",
    ) -> dict:
        last_error = ""
        for attempt in range(3):
            self._check_cancelled()
            # Generate a fresh Sentinel proof for each retry.  Reusing a
            # rejected proof makes registration_disallowed retries ineffective.
            self._sync_device_id()
            target_referer = referer or self._auth_page_url or f"{OPENAI_AUTH}/about-you"
            self._prepare_browser_auth_page(target_referer)
            headers = self._common_headers(target_referer)
            headers.update(
                self.sentinel.build_headers(self.device_id, "oauth_create_account")
            )
            response = self.session.post(
                OPENAI_API_ENDPOINTS["create_account"],
                json={"name": name, "birthdate": birthdate},
                headers=headers,
            )
            payload = _response_json(response)
            if getattr(response, "status_code", 0) < 400 and not payload.get("error"):
                return payload
            last_error = _response_error(response, payload)
            if attempt >= 2:
                break
            lowered = last_error.lower()
            if "registration_disallowed" in lowered:
                self.log(f"创建账号被临时拒绝，正在重试 ({attempt + 1}/3)...")
                time.sleep(2)
                continue
            if "invalid_auth_step" in lowered and refresh_url:
                # OTP 校验后会话步骤偶发不同步；刷新资料页重新绑定
                # auth_page 后再提交一次，避免直接废弃已完成验证的邮箱。
                self.log(
                    f"创建账号会话步骤失效，刷新资料页后重试 ({attempt + 1}/3)..."
                )
                try:
                    extra_headers = {
                        "referer": refresh_referer
                        or self._auth_page_url
                        or f"{OPENAI_AUTH}/email-verification",
                        "user-agent": self.user_agent,
                    }
                    refreshed = self.session.get(
                        refresh_url,
                        headers=extra_headers,
                        allow_redirects=True,
                    )
                    referer = self._remember_auth_url(refreshed, refresh_url)
                    self._sync_device_id()
                except Exception as exc:
                    self.log(f"刷新资料页失败: {str(exc)[:120]}")
                time.sleep(1)
                continue
            break
        raise RuntimeError(f"创建 ChatGPT 账号失败: {last_error}")

    def _session_result(
        self,
        email: str,
        password: str,
        browser_runtime: _SentinelBrowserRuntime | None = None,
    ) -> dict:
        response = None
        payload: dict = {}
        access_token = ""
        browser_error = ""
        if browser_runtime is not None:
            try:
                payload = browser_runtime.fetch_json(f"{CHATGPT_APP}/api/auth/session")
                access_token = str(payload.get("accessToken") or "").strip()
            except Exception as exc:
                browser_error = str(exc)
                self.log(f"浏览器上下文获取 session 失败，回退协议请求: {browser_error}")
                payload = {}
                access_token = ""
        if not access_token:
            for attempt in range(3):
                response = self.session.get(f"{CHATGPT_APP}/api/auth/session")
                payload = _response_json(response)
                access_token = str(payload.get("accessToken") or "").strip()
                if getattr(response, "status_code", 0) == 200 and access_token:
                    break
                if attempt < 2:
                    time.sleep(1)
        if not access_token:
            if response is not None:
                detail = _response_error(response, payload)
            else:
                detail = browser_error or "未返回 accessToken"
            extra = (
                f"；浏览器重试失败: {browser_error}"
                if browser_error and browser_error != detail
                else ""
            )
            raise RuntimeError(
                f"注册完成但获取 ChatGPT session 失败: {detail}{extra}"
            )
        account = payload.get("account") if isinstance(payload.get("account"), dict) else {}
        claims = _decode_jwt_payload(access_token)
        auth_claims = claims.get("https://api.openai.com/auth")
        if not isinstance(auth_claims, dict):
            auth_claims = {}
        account_id = str(
            auth_claims.get("chatgpt_account_id")
            or account.get("id")
            or ""
        )
        workspace_id = str(auth_claims.get("organization_id") or account_id)
        try:
            cookies = self.session.cookies.get_dict()
        except Exception:
            cookies = {}
        return {
            "email": email,
            "password": password,
            "account_id": account_id,
            "workspace_id": workspace_id,
            "access_token": access_token,
            "session_token": str(payload.get("sessionToken") or ""),
            "refresh_token": "",
            "id_token": "",
            "cookies": cookies,
            "profile": account,
            "expires_at": payload.get("expires") or "",
        }

    def _totp_request(self, access_token: str):
        def request(method, url, headers, payload):
            request_headers = {"user-agent": self.user_agent, **dict(headers or {})}
            body = None if payload is None else json.dumps(payload, separators=(",", ":"))
            response = self.session.request(
                method,
                url,
                headers=request_headers,
                data=body,
                timeout=30,
            )
            try:
                parsed = response.json()
            except Exception:
                parsed = None
            return int(getattr(response, "status_code", 0) or 0), parsed, str(getattr(response, "text", "") or "")

        return request

    def run(self, *, email: str, password: str) -> dict:
        if not str(email or "").strip():
            raise RuntimeError("协议注册缺少邮箱")
        if not callable(self.otp_callback):
            raise RuntimeError("协议注册缺少 Outlook 验证码回调")
        self._check_cancelled()
        self.log(f"开始 ChatGPT 协议注册: {email}")
        try:
            browser_runtime = self._browser_runtime()
            authorize_url = self._initialize_signup(email, browser_runtime)
            with _otp_flow_slot(self.cancel_check):
                _pace_otp_trigger()
                otp_page_url = self._prepare_password_registration(email, password, authorize_url)
                self.log("ChatGPT 登录密码设置成功，验证码已触发")
                self.log("等待 Outlook 验证码...")
                validation = self._wait_and_validate_otp(otp_page_url)
            next_page, next_url_raw = _auth_step_info(validation)
            next_url = ""
            if next_url_raw:
                next_url = self._auth_scoped_url(
                    otp_page_url or self._auth_page_url,
                    next_url_raw,
                )
            next_parsed = urlparse(next_url) if next_url else None
            next_host = (next_parsed.hostname or "").lower() if next_parsed else ""
            next_path = (next_parsed.path.rstrip("/") or "/") if next_parsed else ""
            page_kind = next_page.lower().replace("-", "_")
            landing = ""
            if next_url:
                if next_host == "chatgpt.com" or next_path.startswith("/api/auth/callback"):
                    landing = "external_url"
                elif next_path == "/about-you":
                    landing = "about_you"
                elif (
                    next_path in {"/workspace", "/consent", "/choose-an-account", "/authorize/continue"}
                    or next_path.startswith(("/workspace/", "/consent/", "/sign-in-with-chatgpt/"))
                ):
                    landing = "external_url"
                elif next_path.startswith("/mfa-challenge") or next_path == "/add-phone":
                    landing = "challenge"
            if not landing:
                if page_kind in {"about_you"}:
                    landing = "about_you"
                elif page_kind in {"external_url", "callback", "complete", "oauth_callback"}:
                    landing = "external_url"
                elif page_kind in {"mfa_challenge", "add_phone"}:
                    landing = "challenge"
                elif not next_url and page_kind in {"", "email_otp_verification"}:
                    landing = "about_you"
            resolved_callback = ""
            if landing == "about_you":
                about_url = next_url or self._auth_scoped_url(
                    otp_page_url or self._auth_page_url,
                    "/about-you",
                )
                about_response = self.session.get(
                    about_url,
                    headers={
                        "referer": otp_page_url or f"{OPENAI_AUTH}/email-verification",
                        "user-agent": self.user_agent,
                    },
                    allow_redirects=True,
                )
                if getattr(about_response, "status_code", 0) >= 400:
                    raise RuntimeError(
                        f"ChatGPT 资料页访问失败: {_response_error(about_response)}"
                    )
                about_final_url = self._remember_auth_url(about_response, about_url)
                about_parsed = urlparse(about_final_url)
                about_host = (about_parsed.hostname or "").lower()
                about_path = about_parsed.path.rstrip("/") or "/"
                if about_host == "chatgpt.com" or about_path.startswith("/api/auth/callback"):
                    self.log("OTP 校验后资料页跳转到 OAuth 回调，跳过创建账号资料")
                    resolved_callback = about_final_url
                elif about_path != "/about-you":
                    raise RuntimeError(
                        f"ChatGPT 资料页未进入 about-you: {about_path or '@' + about_host}"
                    )
                else:
                    name, birthdate = _random_profile()
                    created = self._create_account(
                        name,
                        birthdate,
                        about_final_url,
                        refresh_url=about_url,
                        refresh_referer=otp_page_url,
                    )
                    self.log("ChatGPT 账号资料创建成功")
                    callback_url = str(created.get("continue_url") or "").strip()
                    resolved_callback = urljoin(OPENAI_AUTH, callback_url) if callback_url else ""
            elif landing == "external_url":
                if not next_url:
                    raise RuntimeError("OTP 校验后进入 external_url 但缺少回调地址")
                self.log("OTP 校验后进入已有认证回调分支，跳过创建账号资料")
                resolved_callback = next_url
            elif landing == "challenge":
                raise RuntimeError(
                    f"OTP 校验后需要额外验证步骤: page={next_page or '-'} path={next_path or '-'}"
                )
            else:
                raise RuntimeError(
                    f"OTP 校验后进入未预期的认证步骤: page={next_page or '-'} path={next_path or '-'}"
                )
            if browser_runtime is not None and resolved_callback:
                self.log("跟随 OAuth callback 完成登录...")
                browser_runtime.complete_oauth_callback(resolved_callback)
            elif resolved_callback:
                self.session.get(
                    resolved_callback,
                    headers={"user-agent": self.user_agent},
                    allow_redirects=True,
                )
            result = self._session_result(email, password, browser_runtime)
            self.log("ChatGPT 协议注册完成并已获取 session")
            return result
        finally:
            try:
                self.sentinel.close()
            except Exception:
                pass
            try:
                self.session.close()
            except Exception:
                pass
