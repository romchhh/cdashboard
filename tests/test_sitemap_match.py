# -*- coding: utf-8 -*-
"""Unit tests for sitemap URL matching and search fallback (no network)."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "cosmyparser"))
import cosmy_parse as cp  # noqa: E402


def _site(name: str):
    return next(s for s in cp.SITES if s.name == name)


def test_sitemap_product_url_filters():
    eos = _site("EOS")
    assert cp._is_sitemap_product_url(
        "https://eos.kiev.ua/ua/osvezhayushchiy-shampun-anillo-lime-sunday-refresh-shampoo-450-ml/",
        eos,
    )
    assert not cp._is_sitemap_product_url(
        "https://eos.kiev.ua/ua/osvezhayushchiy-shampun-anillo-lime-sunday-refresh-shampoo-450-ml/sostav/",
        eos,
    )
    assert not cp._is_sitemap_product_url(
        "https://eos.kiev.ua/ua/category/novinki/",
        eos,
    )
    fabo = _site("Fabo")
    assert cp._is_sitemap_product_url(
        "https://fabo.ua/product/anillo-lime-sunday-refresh-shampoo-osvizhayuchiy-shampun-dlya-volossya",
        fabo,
    )
    assert not cp._is_sitemap_product_url("https://fabo.ua/catalog/hair/", fabo)


def test_sitemap_brand_rejects_weak_fragments():
    ses = cp._sitemap_brand_patterns("Sesderma C-Vit Liposomal Serum 30 мл")
    assert any(c == "sesderma" for c, _ in ses)
    oil = cp._sitemap_brand_patterns("Moroccanoil Treatment 100 мл")
    assert any(c == "moroccanoil" for c, _ in oil)
    assert not cp._sitemap_url_has_brand(
        "https://fabo.ua/product/dermalogica-biolumin-c-serum",
        ses,
    )
    assert not cp._sitemap_url_has_brand(
        "https://fabo.ua/product/davroe-argan-oil-instant-treatment",
        oil,
    )
    assert cp._sitemap_url_has_brand(
        "https://shop.example/ua/sesderma-c-vit-liposomal-serum-30-ml/",
        ses,
    )
    assert cp._sitemap_url_has_brand(
        "https://shop.example/product/moroccanoil-treatment-100ml",
        oil,
    )


def test_sitemap_holy_land_needs_compact_or_both_parts():
    patterns = cp._sitemap_brand_patterns("Holy Land Lactolan Peeling Cream 250 мл")
    assert any(c == "holyland" for c, _ in patterns)
    assert cp._sitemap_url_has_brand(
        "https://shop.example/product/holy-land-lactolan-peeling-cream",
        patterns,
    )
    assert not cp._sitemap_url_has_brand(
        "https://shop.example/product/bodyologist-softening-foot-cream",
        patterns,
    )


def test_find_sitemap_results_offline(monkeypatch):
    site = _site("Fabo")
    urls = [
        "https://fabo.ua/product/anillo-lime-sunday-refresh-shampoo-osvizhayuchiy-shampun-dlya-volossya",
        "https://fabo.ua/product/anillo-lime-sunday-refresh-hair-conditioner",
        "https://fabo.ua/product/anillo-lime-sunday-refresh-kit-nabir-testeriv-zasobiv",
        "https://fabo.ua/product/other-brand-shampoo-xyz",
        "https://fabo.ua/product/dermalogica-biolumin-serum-s-vitaminom-s",
    ]
    monkeypatch.setattr(cp, "load_site_sitemap_urls", lambda s: urls)
    hits = cp.find_sitemap_results(
        site, "Anillo Lime Sunday Refresh Shampoo 450 мл", limit=5
    )
    assert hits
    assert hits[0]["from_sitemap"] is True
    assert "shampoo" in hits[0]["url"]
    assert all("anillo" in h["url"] for h in hits)
    assert all("conditioner" not in h["url"] for h in hits)
    assert all("kit" not in h["url"] for h in hits)


def test_find_sitemap_results_rejects_wrong_brand(monkeypatch):
    site = _site("Fabo")
    urls = [
        "https://fabo.ua/product/dermalogica-biolumin-serum-s-vitaminom-s-dlya-glaz",
        "https://fabo.ua/product/davroe-argan-oil-instant-treatment",
    ]
    monkeypatch.setattr(cp, "load_site_sitemap_urls", lambda s: urls)
    assert cp.find_sitemap_results(site, "Sesderma C-Vit Liposomal Serum 30 мл") == []
    assert cp.find_sitemap_results(site, "Moroccanoil Treatment 100 мл") == []


def test_american_crew_brand_extract():
    assert cp.extract_brand("American Crew Fiber 85 г") == "americancrew"


def test_sitemap_compact_preserves_token_order():
    patterns = cp._sitemap_brand_patterns("American Crew Fiber 85 г")
    url = "https://luxmarafet.com/ua/american-crew-fiber/"
    assert cp._sitemap_url_has_brand(url, patterns)
    tokens, joined, _ = cp._sitemap_url_tokens(url)
    assert "americancrew" in joined
    assert "fiber" in tokens


def test_sitemap_dedupe_ua_and_root():
    assert cp._sitemap_dedupe_key("https://luxmarafet.com/ua/american-crew-fiber/") == cp._sitemap_dedupe_key(
        "https://luxmarafet.com/american-crew-fiber/"
    )


def test_search_needs_sitemap_fallback():
    site = _site("VBeauty")
    q = "Anillo Lime Sunday Refresh Shampoo 450 мл"
    assert cp._search_needs_sitemap_fallback(site, q, None) is True
    assert cp._search_needs_sitemap_fallback(site, q, []) is True
    junk = [{"title": "Other Brand Cream", "url": "https://vbeauty.com.ua/other.html"}]
    assert cp._search_needs_sitemap_fallback(site, q, junk) is True
    good = [{
        "title": "ANILLO Lime Sunday Refresh Shampoo 450 мл",
        "url": "https://vbeauty.com.ua/anillo-lime-sunday-refresh-shampoo-450ml.html",
        "price": 1590,
    }]
    assert cp._search_needs_sitemap_fallback(site, q, good) is False


def test_find_search_results_sitemap_fallback(monkeypatch):
    site = _site("VBeauty")
    assert site.sitemap_prefer is False
    q = "Anillo Lime Sunday Refresh Shampoo 450 мл"
    monkeypatch.setattr(cp, "_find_primary_search_results", lambda *a, **k: [])
    monkeypatch.setattr(
        cp,
        "find_sitemap_results",
        lambda *a, **k: [{"title": "anillo shampoo", "url": "https://vbeauty.com.ua/x.html", "from_sitemap": True}],
    )
    hits = cp.find_search_results(site, q)
    assert hits and hits[0].get("from_sitemap") is True


def test_find_search_results_prefer_uses_sitemap_first(monkeypatch):
    site = _site("Fabo")
    assert site.sitemap_prefer is True
    q = "Anillo Lime Sunday Refresh Shampoo 450 мл"
    called = {"primary": 0}

    def primary(*a, **k):
        called["primary"] += 1
        return [{"title": "noise", "url": "https://fabo.ua/product/noise"}]

    monkeypatch.setattr(cp, "_find_primary_search_results", primary)
    monkeypatch.setattr(
        cp,
        "find_sitemap_results",
        lambda *a, **k: [{"title": "anillo shampoo", "url": "https://fabo.ua/product/anillo-shampoo", "from_sitemap": True}],
    )
    hits = cp.find_search_results(site, q)
    assert hits[0]["from_sitemap"] is True
    assert called["primary"] == 0


def test_prefer_confirmed_miss_drops_noisy_primary(monkeypatch):
    """Якщо prefer-sitemap завантажився і SKU немає — не віддаємо шум HTML-пошуку."""
    site = _site("Fabo")
    q = "Sesderma C-Vit Liposomal Serum 30 мл"
    monkeypatch.setattr(cp, "find_sitemap_results", lambda *a, **k: [])
    monkeypatch.setattr(
        cp,
        "_find_primary_search_results",
        lambda *a, **k: [{"title": "Dermalogica Serum", "url": "https://fabo.ua/product/dermalogica"}],
    )
    assert cp.find_search_results(site, q) == []


def test_prefer_sitemap_fail_keeps_primary(monkeypatch):
    """Якщо sitemap впав (None) — лишаємо результат звичайного пошуку."""
    site = _site("Fabo")
    q = "Anillo Lime Sunday Refresh Shampoo 450 мл"
    primary = [{
        "title": "ANILLO Lime Sunday Refresh Shampoo",
        "url": "https://fabo.ua/product/anillo-lime-sunday-refresh-shampoo",
        "price": 1590,
    }]
    monkeypatch.setattr(cp, "find_sitemap_results", lambda *a, **k: None)
    monkeypatch.setattr(cp, "_find_primary_search_results", lambda *a, **k: primary)
    assert cp.find_search_results(site, q) == primary


def test_sitemap_score_prefers_volume_match():
    q = "Anillo Lime Sunday Refresh Shampoo 450 мл"
    patterns = cp._sitemap_brand_patterns(q)
    compacts = {c for c, _ in patterns}
    name = cp._sitemap_name_tokens(q, compacts)
    line = cp._sitemap_line_tokens(name)
    u450 = "https://eos.kiev.ua/ua/osvezhayushchiy-shampun-anillo-lime-sunday-refresh-shampoo-450-ml/"
    u55 = "https://vbeauty.com.ua/anillo-lime-sunday-55ml-osvizhaiuchyi-shampun.html"
    s450 = cp._sitemap_score_url(q, u450, name, line)
    s55 = cp._sitemap_score_url(q, u55, name, line)
    assert s450 > s55


def test_sitemap_brand_presence_strict(monkeypatch):
    site = _site("Fabo")
    monkeypatch.setattr(
        cp,
        "load_site_sitemap_urls",
        lambda s: [
            "https://fabo.ua/product/dermalogica-biolumin-c-serum",
            "https://fabo.ua/product/anillo-lime-sunday-refresh-shampoo",
        ],
    )
    assert cp.sitemap_brand_presence(site, "anillo") is True
    assert cp.sitemap_brand_presence(site, "sesderma") is False


def test_conditioner_not_matched_as_shampoo(monkeypatch):
    site = _site("Fabo")
    monkeypatch.setattr(
        cp,
        "load_site_sitemap_urls",
        lambda s: [
            "https://fabo.ua/product/anillo-lime-sunday-refresh-hair-conditioner-osvizhayuchij",
            "https://fabo.ua/product/anillo-lime-sunday-refresh-shampoo-osvizhayuchiy",
        ],
    )
    hits = cp.find_sitemap_results(site, "Anillo Lime Sunday Refresh Shampoo 450 мл")
    assert hits
    assert "shampoo" in hits[0]["url"]
    assert all("conditioner" not in h["url"] for h in hits)
