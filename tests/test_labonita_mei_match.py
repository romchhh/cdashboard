"""Labonita на MEI: українська назва, англійський SKU в URL, повний Shopify-каталог."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "cosmyparser"))

import cosmy_parse as cp


SERUM_QUERY = "Серум для обличчя з гіалуроновою кислотою - Labonita Vital Hyaluronic Acid Serum"
SERUM_TITLE = "Сироватка для обличчя з 7 видами гіалуронової кислоти корейська Labonita Vital"
SERUM_URL = (
    "https://meibeautycode.com.ua/products/"
    "serum-dlia-oblychchia-z-hialuronovoiu-kyslotoiu-labonita-vital-hyaluronic-acid-serum-50-ml"
)
CREAM_TITLE = "Зволожуючий корейський крем для обличчя з 7 видами гіалуронової кислоти Labonita Vital"
CREAM_URL = (
    "https://meibeautycode.com.ua/products/"
    "krem-dlia-oblychchia-z-hialuronovoiu-kyslotoiu-labonita-vital-hyaluronic-acid-50-ml"
)


WRINKLE_QUERY = "Крем для обличчя проти зморшок - Labonita Wrinkle Delete Cream"
WRINKLE_TITLE = "Крем для обличчя проти зморшок корейський з аргіреліном Labonita Wrinkle Delete"
WRINKLE_URL = (
    "https://meibeautycode.com.ua/products/"
    "antyvikovyi-krem-dlia-oblychchia-proty-zmorshok-labonita-wrinkle-delete-50-ml"
)
CREAM_QUERY = (
    "Зволожуючий крем для обличчя з гіалуроновою кислотою - "
    "Labonita Vital Hyaluronic Acid Cream"
)


def test_mei_serum_matches_from_ukrainian_title_and_english_slug():
    cp.register_brand("Labonita")
    product = {
        "title": SERUM_TITLE,
        "url": SERUM_URL,
        "price": 1870,
        "volume_match": "exact",
    }
    score = cp.candidate_score(SERUM_QUERY, product)
    assert score >= 0.58
    cream = {
        "title": CREAM_TITLE,
        "url": CREAM_URL,
        "price": 1250,
        "volume_match": "exact",
    }
    assert cp.candidate_score(SERUM_QUERY, cream) < 0.58


def test_mei_creams_match_when_english_sku_lives_in_the_slug():
    cp.register_brand("Labonita")
    wrinkle = {
        "title": WRINKLE_TITLE,
        "url": WRINKLE_URL,
        "price": 2900,
        "volume_match": "exact",
    }
    vital_cream = {
        "title": CREAM_TITLE,
        "url": CREAM_URL,
        "price": 1250,
        "volume_match": "exact",
    }
    serum = {
        "title": SERUM_TITLE,
        "url": SERUM_URL,
        "price": 1870,
        "volume_match": "exact",
    }
    assert cp.candidate_score(WRINKLE_QUERY, wrinkle) >= 0.58
    assert cp.candidate_score(CREAM_QUERY, vital_cream) >= 0.58
    assert cp.candidate_score(CREAM_QUERY, serum) < 0.58
    assert cp.candidate_score("Labonita Wrinkle Delete Cream", wrinkle) >= 0.58


def test_nmn_eye_duo_does_not_collapse_into_the_single_roller():
    cp.register_brand("Labonita")
    single_q = "Роллер-крем під очі - Labonita NMN Roller Eye Cream"
    duo_q = "Крем-ролер під очі від набряків та зморшок з NMN 2в1 - Labonita NMN Roller Eye Cream"
    single = {
        "title": "Крем для очей з лімфодренажним ролером від набряків та зморшок з NMN корейський Labonita",
        "url": "https://meibeautycode.com.ua/products/roller-krem-pid-ochi-labonita-nmn-roller-eye-cream",
        "price": 1990,
        "volume_match": "exact",
    }
    duo = {
        "title": "Крем-ролер під очі від набряків та зморшок з NMN корейський Labonita 2в1",
        "url": "https://meibeautycode.com.ua/products/eye-cream-roller-for-puffiness-and-wrinkles-with-nmn-labonita-2in1",
        "price": 3700,
        "volume_match": "exact",
    }
    assert cp.candidate_score(duo_q, duo) >= 0.58
    assert cp.candidate_score(duo_q, single) < cp.candidate_score(duo_q, duo)
    assert cp.candidate_score(single_q, duo) < 0.58


def test_latin_c_in_cyrillic_serum_keeps_kind_conflict():
    cp.register_brand("Labonita")
    query = "Відновлююча маска для обличчя - Labonita Vital Panthenol Repair Plus Mask"
    serum = {
        "title": "Заспокійлива корейська cироватка для відновлення бар'єра з пантенолом Labonita Vital",
        "url": "https://meibeautycode.com.ua/products/vidnovliuiucha-ampula-dlia-oblychchia-labonita-vital-panthenol-repair-amoule-50ml",
        "price": 1600,
        "volume_match": "unknown",
    }
    assert cp.candidate_score(query, serum) == 0.0


def test_shopify_collection_listing_reads_full_brand_catalog(monkeypatch):
    site = next(item for item in cp.SITES if item.name == "MEI Beauty Code")
    payload = {
        "products": [
            {
                "title": SERUM_TITLE,
                "handle": "serum-dlia-oblychchia-z-hialuronovoiu-kyslotoiu-labonita-vital-hyaluronic-acid-serum-50-ml",
                "variants": [{"price": "1870.00", "available": True}],
                "images": [{"src": "https://cdn.example/serum.webp"}],
            },
            {
                "title": "Корейський крем для обличчя від куперозу з вітаміном K Labonita Vita K Repair",
                "handle": "krem-dlia-oblychchia-vidnovliuiuchyi-krem-dlia-oblychchia-labonita-vita-k-repair-cream-30-ml",
                "variants": [{"price": "1950.00", "available": True}],
                "images": [],
            },
        ]
    }

    def fake_fetch(url, debug=False, extra_headers=None, as_json=False):
        assert "collections/labonita/products.json" in url
        return payload

    monkeypatch.setattr(cp, "fetch_text", fake_fetch)
    cp.clear_listing_cache()
    rows = cp.brand_listing(site, "labonita")
    assert rows is not None
    assert len(rows) == 2
    assert rows[0]["price"] == 1870.0
    assert rows[0]["url"].endswith("labonita-vital-hyaluronic-acid-serum-50-ml")
    cp.clear_listing_cache()
