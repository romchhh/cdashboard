"""Хвіст бренду допарсюється, а чужий мілілітраж не стає ціною."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "cosmyparser"))

import cosmy_parse as cp
from catalog_report import classify, disambiguate_shared_cards, reference_volume


WASH = "Dermalogica Clearing Skin Wash"
CLAY_150 = (
    "https://krasota.shop/ua/brendy/dermalogica-1/"
    "dermalogica-active-clay-cleanser-glinyanyj-ochistitel-150-ml-16.html"
)
MAKEUP = "https://makeup.com.ua/ua/product/757768/"


def _finished(product_id: int) -> dict:
    return {
        "id": product_id,
        "partial": False,
        "shops": {"Makeup": {"status": "not_found"}},
    }


def _open(product_id: int) -> dict:
    return {
        "id": product_id,
        "partial": True,
        "shops": {"Makeup": {"status": "unavailable", "reason": "не відповів за 85 с"}},
    }


def test_resume_starts_at_the_unfinished_tail(monkeypatch):
    import web.parser_service as ps

    rows = [_finished(i) for i in range(120)] + [_open(i) for i in range(120, 292)]
    monkeypatch.setattr(ps, "load_brand_report", lambda brand: {"rows": rows})
    items = [{"id": i, "brand": "Curaprox"} for i in range(292)]
    pending, offset = ps.products_for_brand_run("Curaprox", items, fresh=False)
    assert offset == 120
    assert [item["id"] for item in pending] == list(range(120, 292))
    again, fresh_offset = ps.products_for_brand_run("Curaprox", items, fresh=True)
    assert fresh_offset == 0
    assert len(again) == 292


def test_finished_brand_parses_again(monkeypatch):
    import web.parser_service as ps

    monkeypatch.setattr(
        ps,
        "load_brand_report",
        lambda brand: {"rows": [_finished(i) for i in range(3)]},
    )
    items = [{"id": i} for i in range(3)]
    pending, offset = ps.products_for_brand_run("Atache", items, fresh=False)
    assert offset == 0
    assert len(pending) == 3


def test_timeout_puts_the_brand_back_first(monkeypatch):
    import web.parser_service as ps

    saved: dict = {}
    monkeypatch.setattr(ps, "parser_auto_rotation_allowed", lambda: True)
    monkeypatch.setattr(
        ps,
        "_load_rotation",
        lambda: {"pending": ["Rituals"], "current": "Curaprox", "done": ["Curaprox"]},
    )
    monkeypatch.setattr(ps, "_save_rotation", lambda state: saved.update(state))
    monkeypatch.setattr(ps, "append_parse_event", lambda **kwargs: None)
    assert ps._wait_limit_hit(RuntimeError("Worker job 9 перевищив ліміт очікування (7200с)"))
    ps._requeue_unfinished_brand("Curaprox")
    assert saved["pending"][0] == "Curaprox"
    assert saved["pending"][1] == "Rituals"
    assert saved["done"] == []
    assert saved["current"] is None


def test_url_150ml_is_not_a_500ml_price():
    product = cp._preloaded_product(
        {"title": WASH, "url": CLAY_150, "price": 1820},
        f"{WASH} 500 мл",
    )
    assert "150" in (product.get("volume") or "")
    assert product["volume_match"] == "mismatch"
    ref = reference_volume(
        {"query": f"{WASH} 500ml", "option_value": "500ml", "name": WASH, "our_price": 2910},
        [],
    )
    status = classify(
        {"query": f"{WASH} 500ml", "option_value": "500ml", "name": WASH, "our_price": 2910},
        {"title": WASH, "url": CLAY_150, "price": 1820, "match": 0.9},
        ref,
    )
    assert status == "other_volume"


def test_listing_without_volume_opens_one_product_page(monkeypatch):
    calls = []

    def page(url, query="", preloaded=None):
        calls.append(url)
        return {
            "volume": "250 мл",
            "volume_match": "mismatch",
            "price": 1820,
            "title": f"{WASH} 250 мл",
        }

    monkeypatch.setattr(cp, "extract_product_from_page", page)
    product = {
        "title": WASH,
        "url": MAKEUP,
        "volume_match": "unknown",
        "match": 0.91,
        "price": 1820,
    }
    cp._confirm_missing_volume(f"{WASH} 500 мл", [product], trust_brand=False)
    assert calls == [MAKEUP]
    assert product["volume"] == "250 мл"
    assert product["volume_match"] == "mismatch"


def test_known_url_volume_does_not_open_a_page(monkeypatch):
    monkeypatch.setattr(cp, "extract_product_from_page", lambda *args, **kwargs: pytest.fail("pdp"))
    product = cp._preloaded_product(
        {"title": WASH, "url": CLAY_150, "price": 1820},
        f"{WASH} 500 мл",
    )
    cp._confirm_missing_volume(f"{WASH} 500 мл", [product], trust_brand=False)


def test_krasota_dropdown_uses_the_size_we_asked_for():
    from bs4 import BeautifulSoup

    html = """
    <select class="product-buy-select" data-title="Обʼєм">
      <option value="3341" data-price="1820 грн" selected>250 мл</option>
      <option value="3342" data-price="2583 грн">500 мл</option>
    </select>
    """
    options = cp.volume_choices(BeautifulSoup(html, "lxml"))
    product = cp._preloaded_product(
        {
            "title": WASH,
            "url": "https://krasota.shop/ua/p/clearing-skin-wash",
            "price": 1820,
            "options": options,
        },
        f"{WASH} 500 мл",
    )
    assert product["volume_match"] == "exact"
    assert product["price"] == 2583
    assert "500" in (product.get("volume") or "")


def test_beautis_sku_tabs_keep_both_prices():
    from bs4 import BeautifulSoup

    html = """
    <div class="sku-tabs-header__item active">
      <a href="#sku-tab-1">250 мл</a><input data-price="2600" checked>
    </div>
    <div class="sku-tabs-header__item">
      <a href="#sku-tab-2">500 мл</a><input data-price="3690">
    </div>
    """
    options = cp.volume_choices(BeautifulSoup(html, "lxml"))
    assert {item["volume"] for item in options} == {"250 мл", "500 мл"}
    assert {item["price"] for item in options} == {2600, 3690}
    product = cp._preloaded_product(
        {"title": WASH, "url": "https://beautis.com.ua/ua/dermalogica-clearing-skin-wash/", "price": 2600, "options": options},
        f"{WASH} 500 мл",
    )
    assert product["price"] == 3690
    assert product["volume_match"] == "exact"


def test_one_card_cannot_price_two_sizes():
    url = MAKEUP
    shop = {
        "status": "match",
        "price": 1820,
        "url": url,
        "title": WASH,
    }
    small = {
        "name": WASH,
        "query": WASH,
        "ref_volume": "250 мл",
        "our_price": 1820,
        "shops": {"Makeup": dict(shop)},
    }
    large = {
        "name": WASH,
        "query": WASH,
        "ref_volume": "500 мл",
        "our_price": 2910,
        "shops": {"Makeup": dict(shop)},
    }
    disambiguate_shared_cards([small, large])
    assert small["shops"]["Makeup"]["status"] == "match"
    assert large["shops"]["Makeup"]["status"] == "other_volume"
    assert large["found"] == 0
