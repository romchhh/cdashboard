"""Магазин, який уже відповів, можна перепитати. Мовчазний — ні.

Перше зависання скидаємо перед наступною пачкою, щоб магазин знову спитали.
Друге зависання лишає хост пропущеним до кінця бренду. Якщо на сусідньому SKU
магазин відповів, повтор для тонкого рядка лишається.
"""

from __future__ import annotations

import json
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "cosmyparser"))

import cosmy_parse as cp


PRODUCTS = (
    "American Crew Daily Conditioner 250 ml",
    "American Crew Classic Forming Cream 50 g",
    "American Crew Deep Moisturizing Shampoo 450 ml",
    "CeraVe Hydrating Cleanser 236 ml",
    "CeraVe Foaming Cleanser 236 ml",
    "CeraVe Moisturising Cream 50 ml",
    "Olaplex No 3 Hair Perfector 100 ml",
    "Olaplex No 4 Bond Maintenance Shampoo 250 ml",
    "Olaplex No 5 Conditioner 250 ml",
    "Sesderma C-Vit Liposomal Serum 30 ml",
    "Sesderma Azelac Ru Gel Cream 50 ml",
    "Elemis Pro-Collagen Marine Cream 50 ml",
)


class _Response:
    def __init__(self, status: int, body):
        self.status_code = status
        self.cookies = []
        self.encoding = "utf-8"
        if isinstance(body, (dict, list)):
            self._json = body
            raw = json.dumps(body)
            self.headers = {"content-type": "application/json"}
        else:
            self._json = None
            raw = body
            self.headers = {"content-type": "text/html; charset=utf-8"}
        self.text = raw
        self.content = raw.encode()

    def json(self):
        if self._json is None:
            raise ValueError("not json")
        return self._json


def _card(title: str, number: int) -> str:
    return (
        "<html><body>"
        f'<div class="card"><a href="/p/{number}">{title}</a>'
        '<span class="price">410 грн</span></div>'
        "</body></html>"
    )


def _woo(title: str, number: int) -> list:
    return [{
        "name": title,
        "permalink": f"https://maska.example/product/{number}",
        "prices": {"price": "41000", "currency_minor_unit": 2},
    }]


def _query_from_url(url: str) -> str:
    qs = parse_qs(urlparse(url).query)
    for key in ("q", "search"):
        if qs.get(key):
            return unquote(qs[key][0])
    return "item"


def _install_network(monkeypatch, *, fail_budget: dict | None = None):
    """GET/POST без мережі. fail_budget — скільки перших запитів хоста впадуть таймаутом."""
    monkeypatch.setattr(cp.time, "sleep", lambda *_args, **_kwargs: None)
    calls = []
    lock = threading.Lock()
    budget = dict(fail_budget or {})
    seq = {"n": 0}

    def _fail_or_title(host: str, title: str):
        with lock:
            left = budget.get(host, 0)
            if left > 0:
                budget[host] = left - 1
                raise cp.requests.Timeout("slow")
            seq["n"] += 1
            number = seq["n"]
        return title, number

    def get(url, headers=None, timeout=None, proxies=None, **kwargs):
        host = urlparse(url).netloc
        with lock:
            calls.append(("GET", host, url, None))
        if host == "makoko.example":
            return _Response(429, "Перевірка безпеки")
        title, number = _fail_or_title(host, _query_from_url(url))
        if host == "maska.example":
            return _Response(200, _woo(title, number))
        return _Response(200, _card(title, number))

    def post(url, data=None, headers=None, timeout=None, proxies=None, **kwargs):
        host = urlparse(url).netloc
        with lock:
            calls.append(("POST", host, url, dict(data or {})))
        if host == "makoko.example":
            return _Response(429, "Перевірка безпеки")
        title = (data or {}).get("q") or "item"
        title, number = _fail_or_title(host, title)
        return _Response(200, _card(title, number))

    monkeypatch.setattr(cp.requests, "get", get)
    monkeypatch.setattr(cp.requests, "post", post)
    # Ізоляція від реального Webshare/curl_cffi у .env розробника.
    monkeypatch.setattr(cp, "_curl_cffi_available", lambda: False)
    monkeypatch.setattr(cp, "proxy_configured", lambda: False)
    return calls


def _reset():
    cp.clear_brand_presence_cache()
    cp.reset_host_state()
    cp.clear_http_cache()


def _sites():
    return [
        cp.SiteConfig(
            name="Makeup",
            base_url="https://makeup.example",
            kind="cards",
            listing_only=True,
            search_url_patterns=["https://makeup.example/search?q={q}"],
            card_selector="div.card",
            card_link="a",
            card_price=".price",
        ),
        cp.SiteConfig(
            name="Krasota.shop",
            base_url="https://krasota.example",
            kind="cards",
            listing_only=True,
            search_url_patterns=["https://krasota.example/search?q={q}"],
            card_selector="div.card",
            card_link="a",
            card_price=".price",
        ),
        cp.SiteConfig(
            name="Maska",
            base_url="https://maska.example",
            kind="woocommerce",
            listing_only=True,
            api_url="https://maska.example/wp-json/wc/store/v1/products?search={q}&per_page=10",
        ),
        cp.SiteConfig(
            name="Estet",
            base_url="https://estet.example",
            kind="cards",
            listing_only=True,
            search_post_url="https://estet.example/search",
            search_post_form={"q": "{q}"},
            card_selector="div.card",
            card_link="a",
            card_price=".price",
        ),
        cp.SiteConfig(
            name="Makoko",
            base_url="https://makoko.example",
            kind="cards",
            listing_only=True,
            search_url_patterns=["https://makoko.example/search?q={q}"],
            card_selector="div.card",
            card_link="a",
            card_price=".price",
        ),
    ]


def test_cooled_host_is_still_requested_and_success_clears_pause(monkeypatch):
    _reset()
    calls = _install_network(monkeypatch)
    host = "makeup.example"
    with cp._HTTP_LOCK:
        cp._HOST_DOWN_UNTIL[host] = cp.time.time() + 40
        cp._HOST_FAILS[host] = cp.HOST_FAIL_LIMIT

    body = cp.fetch_text("https://makeup.example/search?q=american-crew")
    assert body and "american-crew" in body
    assert [item for item in calls if item[1] == host]
    assert host not in cp._HOST_DOWN_UNTIL
    assert cp._HOST_FAILS.get(host, 0) == 0

    # Після успіху магазин знову має право на повтор, а не на одну спробу.
    raised = {"n": 0}
    real_get = cp.requests.get

    def flaky_get(url, headers=None, timeout=None, proxies=None, **kwargs):
        raised["n"] += 1
        if raised["n"] == 1:
            raise cp.requests.Timeout("once")
        return real_get(url, headers=headers, timeout=timeout)

    monkeypatch.setattr(cp.requests, "get", flaky_get)
    second = cp.fetch_text("https://makeup.example/search?q=cerave")
    assert second and "cerave" in second
    assert raised["n"] >= 2


def test_cooled_host_timeout_still_makes_one_request(monkeypatch):
    _reset()
    monkeypatch.setattr(cp.time, "sleep", lambda *_a, **_k: None)
    host = "krasota.example"
    with cp._HTTP_LOCK:
        cp._HOST_DOWN_UNTIL[host] = cp.time.time() + 40
        cp._HOST_FAILS[host] = 9
    calls = {"n": 0}

    def get(url, headers=None, timeout=None, proxies=None, **kwargs):
        calls["n"] += 1
        raise cp.requests.Timeout("down")

    monkeypatch.setattr(cp.requests, "get", get)
    assert cp.fetch_text("https://krasota.example/search?q=1") is None
    assert calls["n"] == 1


def test_security_check_is_not_retried_on_get_or_post(monkeypatch):
    _reset()
    monkeypatch.setattr(cp.time, "sleep", lambda *_a, **_k: None)
    monkeypatch.setattr(cp, "_curl_cffi_available", lambda: False)
    monkeypatch.setattr(cp, "proxy_configured", lambda: False)
    calls = {"get": 0, "post": 0}

    def get(url, headers=None, timeout=None, proxies=None, **kwargs):
        calls["get"] += 1
        return _Response(429, "Перевірка безпеки")

    def post(url, data=None, headers=None, timeout=None, proxies=None, **kwargs):
        calls["post"] += 1
        return _Response(200, "please wait перевірка безпеки")

    monkeypatch.setattr(cp.requests, "get", get)
    monkeypatch.setattr(cp.requests, "post", post)

    urls = [f"https://hold.example/search?q={i}" for i in range(8)]
    assert all(cp.fetch_text(url) is None for url in urls)
    assert calls["get"] == 8
    assert cp._HOST_NOTE["hold.example"] == "магазин показав перевірку безпеки"

    assert cp.fetch_post_text("https://hold.example/search", {"q": "cream"}) is None
    assert calls["post"] == 1


def test_parallel_products_keep_asking_a_paused_host(monkeypatch):
    _reset()
    calls = _install_network(monkeypatch)
    host = "makeup.example"
    with cp._HTTP_LOCK:
        cp._HOST_DOWN_UNTIL[host] = cp.time.time() + 40
        cp._HOST_FAILS[host] = cp.HOST_FAIL_LIMIT

    urls = [
        f"https://makeup.example/search?q={name.replace(' ', '-')}-{idx}"
        for idx, name in enumerate(PRODUCTS)
    ]
    with ThreadPoolExecutor(max_workers=8) as pool:
        bodies = list(pool.map(cp.fetch_text, urls))

    assert all(bodies)
    asked = [url for method, site, url, _data in calls if site == host]
    assert len(asked) == len(PRODUCTS)
    assert host not in cp._HOST_DOWN_UNTIL


def test_hung_http_does_not_hold_the_product_thread(monkeypatch):
    _reset()
    monkeypatch.setattr(cp, "TIMEOUT", 0.2)

    def get(url, headers=None, timeout=None, proxies=None, **kwargs):
        threading.Event().wait(5)
        return _Response(200, "late")

    monkeypatch.setattr(cp.requests, "get", get)
    started = time.monotonic()
    assert cp.fetch_text("https://stuck.example/search?q=1") is None
    assert time.monotonic() - started < 5


def test_one_shop_returns_within_its_budget(monkeypatch):
    _reset()
    monkeypatch.setattr(cp, "SITE_CALL_BUDGET", 0.4)
    monkeypatch.setattr(cp, "TIMEOUT", 0.2)

    def get(url, headers=None, timeout=None, proxies=None, **kwargs):
        threading.Event().wait(5)
        return _Response(200, "<html></html>")

    monkeypatch.setattr(cp.requests, "get", get)
    site = cp.SiteConfig(
        name="SlowShop",
        base_url="https://slowshop.example",
        kind="cards",
        listing_only=True,
        search_url_patterns=["https://slowshop.example/search?q={q}"],
        card_selector="div.card",
        card_link="a",
        card_price=".price",
    )
    started = time.monotonic()
    item = cp.search_one_site(site, "Academie 12h Radiance Serum")
    assert time.monotonic() - started < 3
    assert item["status"] in ("unavailable", "not_found", "no_brand")


def test_running_shop_that_hangs_does_not_block_the_others(monkeypatch):
    _reset()
    cp.reset_hung_sites()
    monkeypatch.setattr(cp, "SITE_HARD_TIMEOUT", 0.4)
    calls = []

    def search_one_site(site, query, debug=False, our_price=None, samples=()):
        calls.append(site.name)
        if site.name == "Slow":
            time.sleep(1.5)
        return {"site": site.name, "status": "ok", "price": 100, "title": query, "url": "https://x/p"}

    monkeypatch.setattr(cp, "search_one_site", search_one_site)
    monkeypatch.setattr(cp, "SITES", [
        cp.SiteConfig(name="Fast", base_url="https://fast.example"),
        cp.SiteConfig(name="Slow", base_url="https://slow.example"),
        cp.SiteConfig(name="Queued", base_url="https://queued.example"),
    ])
    payload = cp.search_all("American Crew Gel", our_price=100, max_workers=2)
    by_site = {row["site"]: row for row in payload["results"] + payload["misses"]}
    assert by_site["Fast"]["status"] == "ok"
    assert by_site["Queued"]["status"] == "ok"
    assert by_site["Slow"]["status"] == "unavailable"
    assert by_site["Slow"]["reason"] == cp.HUNG_SITE_REASON
    assert "не відповів за" not in by_site["Slow"]["reason"]

    calls.clear()
    again = cp.search_all("American Crew Gel", our_price=100, max_workers=2)
    again_sites = {row["site"]: row for row in again["results"] + again["misses"]}
    assert "Slow" not in calls
    assert again_sites["Slow"]["reason"] == cp.HUNG_SITE_REASON
    assert again_sites["Fast"]["status"] == "ok"


def test_catalog_goes_in_batches_of_20(monkeypatch):
    import catalog_report as cr

    seen = []
    resets = []

    def search_all(query, **kwargs):
        seen.append(query)
        return {"results": [], "misses": [], "found": 0}

    def reset(**_kwargs):
        resets.append(len(seen))

    monkeypatch.setattr(cr, "search_all", search_all)
    monkeypatch.setattr(cr, "release_host_pressure", reset)
    monkeypatch.setattr(cr, "_save_report", lambda *args, **kwargs: None)
    monkeypatch.setattr(cr, "_load_saved_report", lambda *args, **kwargs: None)
    products = [
        {"id": i, "query": f"Atache item {i}", "name": f"n{i}", "brand": "Atache"}
        for i in range(45)
    ]
    report = cr.run_catalog(
        catalog=products,
        workers=4,
        write_excel_file=False,
        report_scope="test-atache-batches",
    )
    assert report["total"] == 45
    assert len(seen) == 45
    assert resets == [16, 32]


def test_repeated_empty_search_is_a_missed_shop_not_a_miss(monkeypatch):
    cp.reset_host_state()
    site = cp.SiteConfig(
        name="Makeup",
        base_url="https://makeup.example",
        search_url_patterns=["https://makeup.example/search?q={q}"],
    )
    monkeypatch.setattr(cp, "site_carries_brand", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(cp, "find_search_results", lambda *_args, **_kwargs: [])
    first = cp._search_one_site_body(site, "Atache Cream 50 ml")
    second = cp._search_one_site_body(site, "Atache Serum 30 ml")
    third = cp._search_one_site_body(site, "Atache Mask 100 ml")
    cp.reset_host_state()
    assert first["status"] == "not_found"
    assert second["status"] == "not_found"
    assert third["status"] == "unavailable"
    assert "не відповів" in (third.get("reason") or "")


def test_release_host_pressure_keeps_shop_cookies():
    cp.reset_host_state()
    cp._HOST_COOKIES["makeup.example"] = "a=1"
    cp._HOST_WARMED.add("makeup.example")
    cp._HOST_FAILS["makeup.example"] = 9
    cp._HOST_DOWN_UNTIL["makeup.example"] = time.time() + 100
    cp._note_hung_site("Makeup")
    cp.release_host_pressure()
    assert cp._HOST_COOKIES.get("makeup.example") == "a=1"
    assert "makeup.example" in cp._HOST_WARMED
    assert not cp._HOST_FAILS.get("makeup.example")
    assert "makeup.example" not in cp._HOST_DOWN_UNTIL
    assert not cp._site_is_hung("Makeup")
    cp._note_hung_site("Makeup")
    cp.release_host_pressure(keep_hung=True)
    assert cp._site_is_hung("Makeup")
    cp.retry_hung_sites()
    assert not cp._site_is_hung("Makeup")
    cp._note_hung_site("Makeup")
    cp.retry_hung_sites()
    assert cp._site_is_hung("Makeup")
    cp.reset_host_state()
    assert "makeup.example" not in cp._HOST_COOKIES


def test_batch_repair_reasks_a_shop_that_already_answered(monkeypatch):
    import catalog_report as cr

    calls = []

    def search_all(query, **kwargs):
        calls.append((query, kwargs.get("site_names"), kwargs.get("deadline")))
        return {
            "results": [{
                "site": "Makeup",
                "status": "ok",
                "title": "Atache C Vital Set",
                "price": 7000,
                "url": "https://makeup.example/p",
                "match": 0.91,
                "in_stock": True,
            }],
            "misses": [],
        }

    monkeypatch.setattr(cr, "search_all", search_all)
    monkeypatch.setattr(cr, "release_host_pressure", lambda **_kwargs: None)
    rich = {
        "id": 1,
        "query": "Atache Ampoules",
        "name": "Atache Ampoules",
        "brand": "Atache",
        "our_price": 4320,
        "found": 1,
        "shops": {"Makeup": {"status": "match", "price": 4000, "url": "https://makeup.example/a"}},
    }
    thin = {
        "id": 2,
        "query": "Atache C Vital Set",
        "name": "Atache C Vital Set",
        "brand": "Atache",
        "our_price": 10920,
        "found": 0,
        "shops": {"Makeup": {"status": "unavailable", "reason": "не відповів"}},
    }
    cr._repair_batch([rich, thin], {})
    assert calls == [("Atache C Vital Set", ("Makeup",), None)]
    assert thin["shops"]["Makeup"]["status"] == "match"
    assert thin["found"] == 1


def test_batch_repair_reasks_shops_skipped_without_a_request(monkeypatch):
    import catalog_report as cr

    calls = []

    def search_all(query, **kwargs):
        calls.append(query)
        return {
            "results": [],
            "misses": [{"site": "Makeup", "status": "not_found", "reason": "товар не знайдено в пошуку"}],
        }

    monkeypatch.setattr(cr, "search_all", search_all)
    monkeypatch.setattr(cr, "release_host_pressure", lambda **_kwargs: None)
    rows = [
        {
            "id": i,
            "query": f"Atache item {i}",
            "name": f"Atache item {i}",
            "brand": "Atache",
            "our_price": 1000,
            "found": 0,
            "shops": {"Makeup": {"status": "unavailable", "reason": cr.HUNG_SITE_REASON}},
        }
        for i in range(3)
    ]
    cr._repair_batch(rows, {})
    assert calls == []


def test_batch_repair_reasks_deadline_cuts_even_when_a_price_exists(monkeypatch):
    import catalog_report as cr

    calls = []

    def search_all(query, **kwargs):
        calls.append(kwargs.get("site_names"))
        return {
            "results": [],
            "misses": [{"site": "Beautis", "status": "not_found", "reason": "товар не знайдено в пошуку"}],
        }

    monkeypatch.setattr(cr, "search_all", search_all)
    monkeypatch.setattr(cr, "release_host_pressure", lambda **_kwargs: None)
    row = {
        "id": 30,
        "query": "Davroe Scalp Remedy",
        "name": "Davroe Scalp Remedy",
        "brand": "Davroe",
        "our_price": 900,
        "found": 1,
        "shops": {
            "Makeup": {"status": "match", "price": 850, "url": "https://makeup.example/p"},
            "Beautis": {"status": "unavailable", "reason": "не відповів за 230 с"},
            "Slow": {"status": "unavailable", "reason": "магазин відповідає занадто повільно — пропущено в цьому прогоні"},
        },
    }
    cr._repair_batch([row], {})
    assert calls == []
    assert row["shops"]["Makeup"]["price"] == 850
    assert row["shops"]["Beautis"]["status"] == "unavailable"


def test_catalog_tail_still_reaches_every_shop(monkeypatch):
    _reset()
    calls = _install_network(monkeypatch, fail_budget={
        "krasota.example": 6,
        "estet.example": 3,
    })
    monkeypatch.setattr(cp, "SITES", _sites())

    def one(query: str):
        return query, cp.search_all(query, our_price=400)

    with ThreadPoolExecutor(max_workers=8) as pool:
        reports = list(pool.map(one, PRODUCTS))

    by_site = {name: [] for name in ("Makeup", "Krasota.shop", "Maska", "Estet", "Makoko")}
    for query, payload in reports:
        assert payload["query"] == query
        seen = {}
        for row in payload["results"] + payload["misses"]:
            seen[row["site"]] = row
            reason = row.get("reason") or ""
            assert "не відповів за 85" not in reason
            assert "пропущено в цьому прогоні" not in reason
        assert set(seen) == set(by_site)
        for name, row in seen.items():
            by_site[name].append((query, row))

    def oks(name: str) -> int:
        return sum(1 for _query, row in by_site[name] if row.get("status") == "ok")

    assert oks("Makeup") == len(PRODUCTS)
    assert oks("Maska") == len(PRODUCTS)
    assert oks("Krasota.shop") >= 8
    assert oks("Estet") >= 8
    assert oks("Makoko") == 0
    for query, row in by_site["Makoko"]:
        assert row["status"] == "unavailable"
        assert "безпек" in (row.get("reason") or "")

    def asked(host: str, query: str) -> bool:
        needles = [query.lower(), *(cp.query_variants(query) or [])]
        for method, site, url, data in calls:
            if site != host:
                continue
            blob = f"{url} {data or ''}".lower()
            for needle in needles:
                if (
                    needle in blob
                    or needle.replace(" ", "+") in blob
                    or needle.replace(" ", "%20") in blob
                ):
                    return True
        return False

    for query, _row in by_site["Krasota.shop"]:
        assert asked("krasota.example", query), query
    for query, _row in by_site["Makoko"]:
        assert asked("makoko.example", query), query
    for query, _row in by_site["Estet"]:
        assert asked("estet.example", query), query
