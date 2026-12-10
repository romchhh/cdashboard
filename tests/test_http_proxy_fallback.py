"""Проксі Webshare: детект блоку + sticky на хост + повтор через проксі."""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "cosmyparser"))

import cosmy_parse as cp  # noqa: E402
import http_proxy as hp  # noqa: E402


def test_response_looks_blocked_markers():
    assert hp.response_looks_blocked(403, "ok") is True
    assert hp.response_looks_blocked(429, "") is True
    assert hp.response_looks_blocked(200, "Just a moment... cf-challenge") is True
    assert hp.response_looks_blocked(200, "перевірка безпеки магазину") is True
    assert hp.response_looks_blocked(200, "<html>товар у наявності</html>") is False


def test_requests_proxies_shape():
    assert hp.requests_proxies(None) is None
    assert hp.requests_proxies("") is None
    assert hp.requests_proxies("http://u:p@host:80") == {
        "http": "http://u:p@host:80",
        "https": "http://u:p@host:80",
    }


def test_host_prefer_proxy_sticky():
    hp.clear_host_proxy_preference()
    assert hp.host_prefers_proxy("notino.ua") is False
    hp.mark_host_needs_proxy("notino.ua")
    assert hp.host_prefers_proxy("notino.ua") is True
    assert hp.host_prefers_proxy("www.other.com") is False
    hp.clear_host_proxy_preference("notino.ua")
    assert hp.host_prefers_proxy("notino.ua") is False


def test_fetch_retries_via_proxy_on_403(monkeypatch):
    calls = {"n": 0, "proxies": []}
    hp.clear_host_proxy_preference()

    class FakeResp:
        def __init__(self, status, text="ok", content=None):
            self.status_code = status
            self.text = text
            self.content = content if content is not None else text.encode()
            self.cookies = []
            self.headers = {"content-type": "text/html; charset=utf-8"}
            self.encoding = "utf-8"

        def json(self):
            return {"ok": True}

    def fake_get(url, headers=None, timeout=None, proxies=None):
        calls["n"] += 1
        calls["proxies"].append(proxies)
        if proxies:
            return FakeResp(200, "<html>товар знайдено</html>")
        return FakeResp(403, "Access Denied")

    monkeypatch.setattr(cp, "_curl_cffi_available", lambda: False)
    monkeypatch.setattr(cp, "proxy_configured", lambda: True)
    monkeypatch.setattr(
        cp, "acquire_proxy", lambda sticky=True, rotate=False, host="": "http://u:p@proxy:80"
    )
    monkeypatch.setattr(cp, "invalidate_sticky_proxy", lambda host=None: None)
    monkeypatch.setattr(cp.requests, "get", fake_get)
    monkeypatch.setattr(cp, "_host_attempt_budget", lambda host: 2)
    monkeypatch.setattr(cp, "_bounded_io", lambda fn, sem: fn())
    monkeypatch.setattr(cp, "_site_budget_exceeded", lambda: False)
    cp.clear_http_cache()

    body = cp.fetch_text("https://blocked.example/search?q=test")
    assert body and "товар знайдено" in body
    assert calls["n"] >= 2
    assert any(calls["proxies"])
    assert hp.host_prefers_proxy("blocked.example") is True


def test_host_sticky_isolation(monkeypatch):
    """Різні хости тримають різні sticky IP; invalidate одного не чіпає інший."""
    hp.clear_host_proxy_preference()
    pool = [
        "http://u:p@1.1.1.1:80",
        "http://u:p@2.2.2.2:80",
        "http://u:p@3.3.3.3:80",
    ]
    hp._list_cache = (time.monotonic(), pool)
    monkeypatch.setattr(hp, "_proxy_mode", lambda: "direct")
    monkeypatch.setattr(hp, "_explicit_proxy_url", lambda: None)
    monkeypatch.setattr(hp, "_webshare_api_key", lambda: "test-key")
    monkeypatch.setattr(hp, "_webshare_direct_urls", lambda force=False: list(pool))

    picks = {"n": 0}

    def fake_pick(urls, *, exclude=None):
        blocked = exclude or set()
        available = [u for u in urls if u not in blocked]
        assert available
        picks["n"] += 1
        # a → 1.1.1.1, b → 2.2.2.2, далі по черзі
        return available[min(picks["n"] - 1, len(available) - 1)] if picks["n"] <= 2 else available[0]

    monkeypatch.setattr(hp, "_pick_direct_url", fake_pick)

    a = hp.acquire_proxy(sticky=True, host="shop-a.ua")
    b = hp.acquire_proxy(sticky=True, host="shop-b.ua")
    assert a == "http://u:p@1.1.1.1:80"
    assert b == "http://u:p@2.2.2.2:80"
    a2 = hp.acquire_proxy(sticky=True, host="shop-a.ua")
    assert a2 == a  # без нового pick
    assert picks["n"] == 2
    hp.invalidate_sticky_proxy("shop-a.ua")  # cooldown лише 1.1.1.1
    a3 = hp.acquire_proxy(sticky=True, host="shop-a.ua")
    assert a3 != a
    b2 = hp.acquire_proxy(sticky=True, host="shop-b.ua")
    assert b2 == b  # 2.2.2.2 живий — sticky b лишається


def test_second_request_goes_proxy_first(monkeypatch):
    """Після блоку наступний GET на той самий хост одразу з проксі."""
    calls = {"proxies": []}
    hp.clear_host_proxy_preference()
    hp.mark_host_needs_proxy("shop.example")

    class FakeResp:
        status_code = 200
        text = "ok-via-proxy"
        content = b"ok-via-proxy"
        cookies = []
        headers = {"content-type": "text/html; charset=utf-8"}
        encoding = "utf-8"

    def fake_get(url, headers=None, timeout=None, proxies=None):
        calls["proxies"].append(proxies)
        return FakeResp()

    monkeypatch.setattr(cp, "_curl_cffi_available", lambda: False)
    monkeypatch.setattr(cp, "proxy_configured", lambda: True)
    monkeypatch.setattr(
        cp, "acquire_proxy", lambda sticky=True, rotate=False, host="": "http://u:p@proxy:80"
    )
    monkeypatch.setattr(cp.requests, "get", fake_get)
    monkeypatch.setattr(cp, "_bounded_io", lambda fn, sem: fn())
    monkeypatch.setattr(cp, "_site_budget_exceeded", lambda: False)
    monkeypatch.setattr(cp, "_host_attempt_budget", lambda host: 1)
    cp.clear_http_cache()

    assert cp.fetch_text("https://shop.example/p/1") == "ok-via-proxy"
    assert calls["proxies"][0] is not None  # без прямого першого удару


def test_proxy_not_used_when_not_configured(monkeypatch):
    calls = {"proxies": []}
    hp.clear_host_proxy_preference()

    class FakeResp:
        status_code = 200
        text = "plain"
        content = b"plain"
        cookies = []
        headers = {"content-type": "text/html; charset=utf-8"}
        encoding = "utf-8"

    def fake_get(url, headers=None, timeout=None, proxies=None):
        calls["proxies"].append(proxies)
        return FakeResp()

    monkeypatch.setattr(cp, "_curl_cffi_available", lambda: False)
    monkeypatch.setattr(cp, "proxy_configured", lambda: False)
    monkeypatch.setattr(cp.requests, "get", fake_get)
    monkeypatch.setattr(cp, "_bounded_io", lambda fn, sem: fn())
    monkeypatch.setattr(cp, "_site_budget_exceeded", lambda: False)
    monkeypatch.setattr(cp, "_host_attempt_budget", lambda host: 1)
    cp.clear_http_cache()
    assert cp.fetch_text("https://ok.example/") == "plain"
    assert calls["proxies"] == [None]


def test_merge_cookies_from_curl_cffi_dict_and_strings():
    class RespDict:
        cookies = {"sid": "abc", "cart": "1"}

    class RespStrJar:
        cookies = ["sid=xyz", "x=1"]

    class CookieObj:
        def __init__(self, name, value):
            self.name = name
            self.value = value

    class RespObjJar:
        cookies = [CookieObj("sid", "obj")]

    cp._HOST_COOKIES.clear()
    cp._merge_host_cookies("shop.test", RespDict())
    assert "sid=abc" in cp._HOST_COOKIES["shop.test"]
    cp._merge_host_cookies("shop.test", RespStrJar())
    assert "sid=xyz" in cp._HOST_COOKIES["shop.test"]
    cp._merge_host_cookies("shop2.test", RespObjJar())
    assert cp._HOST_COOKIES["shop2.test"] == "sid=obj"
