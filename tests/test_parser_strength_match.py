"""Сила SKU в назві: 24 ↔ 0,24%, варіанти концентрації, кирилична лінійка."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "cosmyparser"))

import cosmy_parse as cp  # noqa: E402


def _score(query: str, title: str) -> float:
    product = cp.finalize_product(
        {
            "title": title,
            "price": 1000,
            "url": "https://shop.example/p",
            "options": [],
            "spf": cp.extract_specs(title)["spf"],
            "volume_match": "unknown",
        },
        query,
    )
    return cp.candidate_score(query, product)


def test_retinal_number_matches_percent():
    assert _score("Medik8 Crystal Retinal 24", "Medik8 Crystal Retinal 0,24%") >= 0.58
    assert _score("Medik8 Crystal Retinal 10", "Medik8 Crystal Retinal 0,1%") >= 0.58
    assert _score("Medik8 Crystal Retinal 6", "Medik8 Crystal Retinal 0.06%") >= 0.58
    assert _score("Medik8 Crystal Retinal 24", "Medik8 Crystal Retinal 0,2%") < 0.58
    assert _score("Medik8 Crystal Retinal 24", "Medik8 Crystal Retinal 20") < 0.58


def test_retinal_cyrillic_and_night_serum_titles():
    assert _score("Medik8 Crystal Retinal 24", "Medik8 Кристал Ретиналь 24") >= 0.58
    assert _score("Medik8 Crystal Retinal 24", "MEDIK8 CRYSTAL RETINAL 24 Night Serum") >= 0.58
    assert (
        _score(
            "Medik8 Crystal Retinal Day Serum",
            "Medik8 Crystal Retinal – Нічна сироватка з ретиналем",
        )
        < 0.58
    )


def test_percent_in_title_keeps_plain_strength_number():
    assert _score("Sesderma C-Vit 5 Liposome Serum", "Sesderma C-Vit 5% Liposomal Serum 30ml") >= 0.58
    assert _score("Sesderma C-Vit 5 Liposome Serum", "Sesderma C-Vit Liposomal Serum 30ml") < 0.58
    assert (
        _score(
            "SeSDerma Retises 0,5% Cream Forte",
            "Регенеруючий крем Sesderma Retises 1% Antiwrinkle Regenerative Cream Forte",
        )
        < 0.58
    )


def test_parent_card_without_strength_stays_below_threshold():
    assert _score("Medik8 Crystal Retinal 24", "Medik8 Crystal Retinal") < 0.58


def test_apply_matching_strength_picks_percent_variant():
    product = {
        "title": "Medik8 Crystal Retinal",
        "url": "https://fabo.ua/product/crystal-retinal",
        "price": 2800.0,
        "options": [
            {"label": "0,01%", "strength_label": "0,01%", "price": 2800.0, "active": True},
            {"label": "0,2%", "strength_label": "0,2%", "price": 6250.0, "url": "https://fabo.ua/p?variant=20"},
            {"label": "0,24%", "strength_label": "0,24%", "price": 6750.0, "url": "https://fabo.ua/p?variant=24"},
        ],
    }
    matched = cp.apply_matching_strength(product, "Medik8 Crystal Retinal 24")
    assert matched["strength_match"] == "exact"
    assert matched["price"] == 6750.0
    assert "0,24%" in matched["title"]
    missed = cp.apply_matching_strength(
        {
            "title": "Medik8 Crystal Retinal",
            "url": "https://fabo.ua/product/crystal-retinal",
            "price": 2800.0,
            "options": [
                {"label": "0,01%", "strength_label": "0,01%", "price": 2800.0},
                {"label": "0,2%", "strength_label": "0,2%", "price": 6250.0},
            ],
        },
        "Medik8 Crystal Retinal 24",
    )
    assert missed["strength_match"] == "mismatch"
    assert cp.candidate_score("Medik8 Crystal Retinal 24", missed) == 0.0


def test_query_variants_include_strength_aliases():
    percent_q = cp.query_variants("Medik8 Crystal Retinal 0,24%")
    assert any(v.endswith(" 24") or v.endswith(" retinal 24") for v in percent_q)
    number_q = cp.query_variants("Medik8 Crystal Retinal 24")
    assert any("0,24%" in v or "0.24%" in v for v in number_q)
    feed_q = cp.query_variants(
        "Medik8 Crystal Retinal 3 Нічна крем-сироватка з ретиналем 0,03% 08520"
    )
    assert any("0,03%" in v or "0.03%" in v for v in feed_q)


def test_parse_price_ignores_volume_before_currency():
    assert cp.parse_price("30 мл 3 250 ₴") == 3250.0
    assert cp.parse_price("15 мл 2 650 ₴") == 2650.0
    assert cp.parse_price("1 600 грн") == 1600.0


def test_feed_cream_serum_matches_shop_serum_title():
    assert (
        _score(
            "Medik8 Crystal Retinal 3 Нічна крем-сироватка з ретиналем 0,03% 08520",
            "Medik8 Crystal Retinal 3 Night Serum 30ml",
        )
        >= 0.58
    )
    assert cp.kinds_compatible(
        "Medik8 Crystal Retinal 3 Нічна крем-сироватка з ретиналем 0,03%",
        "Нічна сироватка Medik8 Crystal Retinal 3",
    )
    assert not cp.kinds_compatible(
        "Sesderma Reti Age Facial Antiaging Cream",
        "Sesderma Reti Age Facial Antiaging Serum",
    )


def test_prefer_option_keeps_strength_price():
    chosen = cp.prefer_option(
        "Medik8 Crystal Retinal 20",
        [
            {"volume": "30 мл", "price": 2800.0, "strength_label": "0,01%", "label": "30 мл · 0,01%"},
            {"volume": "30 мл", "price": 6250.0, "strength_label": "0,2%", "label": "30 мл · 0,2%"},
        ],
    )
    assert chosen is not None
    assert chosen["price"] == 6250.0
