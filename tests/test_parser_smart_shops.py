"""Розумний відбір магазинів: бренд лишається, товарний skip не ріже пошук."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "cosmyparser"))

import catalog_report as cr
import cosmy_parse as cp


def _sites():
    return [
        cp.SiteConfig(name="Krasota.shop", base_url="https://krasota.example"),
        cp.SiteConfig(name="Makeup", base_url="https://makeup.example"),
        cp.SiteConfig(name="EmptyShop", base_url="https://empty.example"),
        cp.SiteConfig(name="DeadShop", base_url="https://dead.example"),
        cp.SiteConfig(name="NewShop", base_url="https://new.example"),
    ]


def test_prior_map_keeps_brand_carry_and_known_urls():
    report = {
        "rows": [
            {
                "id": 1,
                "shops": {
                    "Krasota.shop": {
                        "status": "match",
                        "url": "https://krasota.example/a",
                    },
                    "EmptyShop": {"status": "no_brand"},
                    "DeadShop": {"status": "unavailable"},
                    "Makeup": {"status": "not_found"},
                },
            },
            {
                "id": 2,
                "shops": {
                    "Krasota.shop": {"status": "not_found"},
                    "EmptyShop": {"status": "no_brand"},
                    "DeadShop": {"status": "unavailable"},
                    "Makeup": {"status": "not_found"},
                },
            },
        ]
    }
    prior = cr.build_prior_shop_map(report)
    assert prior["roles"]["Krasota.shop"] == "carry"
    assert prior["roles"]["EmptyShop"] == "absent"
    assert prior["roles"]["DeadShop"] == "dead"
    assert prior["roles"]["Makeup"] == "empty"
    assert prior["urls"]["1"]["Krasota.shop"] == "https://krasota.example/a"
    assert "2" not in prior["urls"]


def test_product_only_skip_would_drop_carry_shop_for_other_sku():
    prior = cr.build_prior_shop_map({
        "rows": [
            {"id": 1, "shops": {"Krasota.shop": {"status": "match", "url": "https://k/a"}}},
            {"id": 2, "shops": {"Krasota.shop": {"status": "not_found"}}},
        ]
    })
    assert prior["roles"]["Krasota.shop"] == "carry"
    assert "Krasota.shop" not in (prior["urls"].get("2") or {})


def test_prepare_skips_confirmed_absent_and_dead(monkeypatch):
    monkeypatch.setattr(cr, "SITES", _sites())

    def carries(site, query, samples=(), debug=False):
        if site.name == "EmptyShop":
            return False
        if site.name == "DeadShop":
            return None
        if site.name == "Makeup":
            return None
        return True

    monkeypatch.setattr(cr, "site_carries_brand", carries)
    plan = cr.prepare_brand_shops(
        {
            "roles": {
                "Krasota.shop": "carry",
                "EmptyShop": "absent",
                "DeadShop": "dead",
                "Makeup": "empty",
            },
            "urls": {},
        },
        [{"id": 1, "query": "Atache Cream 50 ml"}],
    )
    assert "EmptyShop" in plan["skip_absent"]
    assert "DeadShop" not in plan["skip_dead"]
    assert "Makeup" not in plan["skip_absent"]
    assert "Krasota.shop" not in plan["skip_absent"]
    assert "NewShop" not in plan["skip_absent"]


def test_absent_prior_skips_even_when_probe_is_unsure(monkeypatch):
    monkeypatch.setattr(cr, "SITES", _sites())
    monkeypatch.setattr(cr, "site_carries_brand", lambda *_a, **_k: None)
    plan = cr.prepare_brand_shops(
        {"roles": {"EmptyShop": "absent"}, "urls": {}},
        [{"query": "Atache Cream 50 ml"}],
    )
    assert "EmptyShop" in plan["skip_absent"]


def test_search_refreshes_known_url_and_still_searches_carry_shop(monkeypatch):
    monkeypatch.setattr(cr, "SITES", _sites())
    searched = []

    def refresh(site, url, query, our_price=None):
        if site.name == "Krasota.shop" and url.endswith("/a"):
            return {
                "site": site.name,
                "status": "ok",
                "title": query,
                "price": 500,
                "url": url,
                "match": 0.9,
                "in_stock": True,
            }
        return None

    def search_all(query, **kwargs):
        searched.append(tuple(kwargs.get("site_names") or ()))
        return {
            "results": [],
            "misses": [
                {"site": name, "status": "not_found", "reason": "товар не знайдено"}
                for name in (kwargs.get("site_names") or ())
            ],
        }

    monkeypatch.setattr(cr, "refresh_known_product", refresh)
    monkeypatch.setattr(cr, "search_all", search_all)
    monkeypatch.setattr(cr, "cached_brand_presence", lambda *_a, **_k: None)

    payload = cr.search_catalog_product(
        {"id": 2, "query": "Atache Serum 30 ml", "our_price": 400},
        plan={
            "skip_absent": {"EmptyShop"},
            "skip_dead": {"DeadShop"},
            "urls": {"1": {"Krasota.shop": "https://krasota.example/a"}},
        },
    )
    assert searched == [("Krasota.shop", "Makeup", "NewShop")]
    misses = {row["site"]: row for row in payload["misses"]}
    assert misses["EmptyShop"]["status"] == "no_brand"
    assert misses["DeadShop"]["status"] == "unavailable"
    assert "Krasota.shop" in misses

    payload_known = cr.search_catalog_product(
        {"id": 1, "query": "Atache Cream 50 ml", "our_price": 400},
        plan={
            "skip_absent": {"EmptyShop"},
            "skip_dead": {"DeadShop"},
            "urls": {"1": {"Krasota.shop": "https://krasota.example/a"}},
        },
    )
    assert searched[-1] == ("Makeup", "NewShop")
    hits = {row["site"]: row for row in payload_known["results"]}
    assert hits["Krasota.shop"]["price"] == 500


def test_failed_url_refresh_falls_back_to_search(monkeypatch):
    monkeypatch.setattr(cr, "SITES", _sites()[:1])
    searched = []
    monkeypatch.setattr(cr, "refresh_known_product", lambda *_a, **_k: None)
    monkeypatch.setattr(cr, "cached_brand_presence", lambda *_a, **_k: None)

    def search_all(query, **kwargs):
        searched.append(tuple(kwargs.get("site_names") or ()))
        return {"results": [], "misses": []}

    monkeypatch.setattr(cr, "search_all", search_all)
    cr.search_catalog_product(
        {"id": 1, "query": "Atache Cream 50 ml"},
        plan={"urls": {"1": {"Krasota.shop": "https://krasota.example/gone"}}},
    )
    assert searched == [("Krasota.shop",)]
