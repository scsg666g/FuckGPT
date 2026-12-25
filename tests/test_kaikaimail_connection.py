import httpx
import pytest

from api.provider_settings import _test_kaikaimai
from core import kaikaimail as kai

CONFIG = {"kaikaimai_api_key": "dummy-key", "kaikaimai_base_url": "https://example.invalid"}


@pytest.mark.parametrize("mode,proxy", [
    ("system", None), ("direct", None), ("custom", "http://127.0.0.1:7890"),
    ("custom", "socks5://localhost:9000"),
])
def test_client_only_uses_selected_route(mode, proxy, monkeypatch):
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: kwargs)
    options = kai._client({"kaikaimai_proxy_mode": mode, "kaikaimai_proxy_url": proxy or "ignored"})
    assert options == {"trust_env": mode == "system", "proxy": proxy, "timeout": 15, "follow_redirects": False}


@pytest.mark.parametrize("config", [
    {"kaikaimai_proxy_mode": "custom"},
    {"kaikaimai_proxy_mode": "custom", "kaikaimai_proxy_url": "http://invalid:70000"},
    {"kaikaimai_proxy_mode": "custom", "kaikaimai_proxy_url": "ftp://localhost:300"},
    {"kaikaimai_proxy_mode": "invalid"},
    {"kaikaimai_retries": "6"},
    {"kaikaimai_retry_seconds": "0"},
])
def test_reject_invalid_network_options(config):
    with pytest.raises(kai.KaikaiMailError) as exc:
        kai.connection_options(config)
    assert exc.value.status == 400


@pytest.mark.parametrize("failure,method,expected,reason", [
    (httpx.ConnectTimeout("secret"), "GET", 3, "建立连接超时"),
    (httpx.ConnectError("CERTIFICATE_VERIFY_FAILED secret"), "GET", 1, "证书校验失败"),
    (httpx.ProxyError("407 secret"), "GET", 1, "代理鉴权失败"),
    (httpx.ConnectError("UNEXPECTED_EOF secret"), "GET", 3, "TLS 握手"),
    (httpx.ReadError("secret"), "POST", 1, "连接中断"),
    (503, "POST", 1, "503"),
    (503, "GET", 3, "503"),
    (401, "GET", 1, "拒绝鉴权"),
    (429, "GET", 1, "429"),
])
def test_retry_only_temporary_reads(failure, method, expected, reason, monkeypatch, caplog):
    calls, waits = [], []

    def handler(request):
        calls.append(request.method)
        if isinstance(failure, Exception):
            raise failure
        return httpx.Response(failure)

    monkeypatch.setattr(kai, "sleep", waits.append)
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(kai.KaikaiMailError) as exc:
            result = kai.request_kaikaimail(CONFIG, method, "/balance" if method == "GET" else "/exports", client=client)
            kai.read_kaikaimail_json(result, "balance")
    assert calls == [method] * expected
    assert waits == [3] * (expected - 1)
    assert reason in str(exc.value)
    for private in ("dummy-key", "secret"):
        assert private not in caplog.text + str(exc.value)


def test_connection_test_reports_retry_and_duration(monkeypatch):
    attempts = []

    def handler(request):
        attempts.append(request.url.path)
        if len(attempts) == 1:
            raise httpx.ConnectError("temporarily down")
        return httpx.Response(200, json={"ok": True, "balance": {"available_points": 1}})

    monkeypatch.setattr(kai, "_client", lambda _: httpx.Client(transport=httpx.MockTransport(handler)))
    monkeypatch.setattr(kai, "sleep", lambda _: None)
    result = _test_kaikaimai(CONFIG)
    assert result["ok"]
    assert "第 2 次请求" in result["message"] and "耗时" in result["message"]
    assert attempts == ["/user/api/v1/balance"] * 2
