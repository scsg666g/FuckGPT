from __future__ import annotations

from application.tasks import _resolve_registration_proxy_for_platform


def test_chatgpt_registration_uses_explicit_proxy_without_proxy_pool():
    calls = []
    proxy = _resolve_registration_proxy_for_platform(
        "chatgpt",
        explicit_proxy="http://explicit-proxy.example:8080",
        proxy_getter=lambda: calls.append("called") or "http://pool-proxy.example:8080",
    )
    assert proxy == "http://explicit-proxy.example:8080"
    assert calls == []


def test_chatgpt_registration_uses_local_network_when_proxy_is_blank():
    calls = []
    proxy = _resolve_registration_proxy_for_platform(
        "chatgpt",
        explicit_proxy="  ",
        proxy_getter=lambda: calls.append("called") or "http://pool-proxy.example:8080",
    )
    assert proxy is None
    assert calls == []


def test_post_registration_2fa_proxy_modes(monkeypatch):
    import pytest

    from application.tasks import _resolve_post_registration_2fa_proxy

    assert _resolve_post_registration_2fa_proxy(
        "",
        registration_proxy="http://registration.example:8080",
    ) == ("http://registration.example:8080", "follow_platform")
    assert _resolve_post_registration_2fa_proxy(
        "direct",
        registration_proxy="http://registration.example:8080",
    ) == (None, "direct")

    monkeypatch.setattr(
        "core.proxy_chain.get_front_proxy_url",
        lambda: "http://front-proxy.example:7890",
    )
    assert _resolve_post_registration_2fa_proxy("front_proxy", registration_proxy=None) == (
        "http://front-proxy.example:7890",
        "front_proxy",
    )

    monkeypatch.setattr("core.proxy_chain.get_front_proxy_url", lambda: "")
    with pytest.raises(RuntimeError, match="未配置前置代理"):
        _resolve_post_registration_2fa_proxy("front_proxy", registration_proxy=None)
    with pytest.raises(RuntimeError, match="不支持"):
        _resolve_post_registration_2fa_proxy("bogus", registration_proxy=None)
