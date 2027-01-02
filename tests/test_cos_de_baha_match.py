"""Cos De Baha: короткі коди, пропущені активи й сусідні SKU."""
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


def test_retinol_25_is_not_bakuchiol_line():
    query = "Cos De Baha Retinol 2.5% Serum Омолоджуюча сироватка з ретинолом 104012-87 30ml"
    assert _score(query, "Омолоджувальна сироватка з ретинолом 2.5% Cos De BAHA Retinol 2.5% Serum 30 мл") >= 0.58
    assert _score(query, "Омолоджуюча сироватка з ретинолом Cos De BAHA Retinol 2.5 Serum (RS) 30 ml") >= 0.58
    assert _score(query, "Антивікова сироватка Cos De BAHA L2 Bakuchiol & Retinol Serum") < 0.52
    assert _score(query, "Антивікова сироватка з ретинолом і бакучіолом Cos de Baha") < 0.52
    assert cp.strength_keys(query) == {"p:2.5", "n:2.5"}


def test_bakuchiol_levels_stay_apart():
    l1 = "Cos De Baha L1 Bakuchiol & Retinol Serum Антивікова сироватка"
    assert _score(l1, "Сироватка для обличчя антивікова Cos De Baha L1 Bakuchiol & Retinol Serum 30 мл") >= 0.58
    assert _score(l1, "Cos De BAHA L1 Bakuchiol Retinol 0.15 serum") >= 0.58
    assert _score(l1, "Антивікова сироватка Cos De BAHA L2 Bakuchiol & Retinol Serum") < 0.52
    assert _score(l1, "Антивікова сироватка з ретинолом і бакучіолом Cos de Baha") < 0.52


def test_azelaic_strengths_and_codes():
    az15 = "Cos De Baha AZ15 Serum Сироватка для обличчя з азелеїновою кислотою 15%"
    assert _score(az15, "Cos De BAHA AZ15 Azelaic Acid 15 Сироватка для обличчя") >= 0.58
    assert _score(az15, "Cos De Baha Azelaic Acid 15% Serum 30 ml") >= 0.58
    assert _score(az15, "Cos De BAHA Azelaic Acid 10% Serum (AZ)") < 0.52
    assert _score(az15, "Cos De Baha A5 Azlaic Acid 5% Serum") < 0.52
    assert _score("Cos De Baha A5 Azlaic Acid 5% Serum", "Cos De Baha Azelaic Acid 5% Serum") >= 0.58
    az10 = "Cos De Baha Azelaic Acid 10% Serum Сироватка з азелаїновою кислотою"
    assert _score(az10, "Cos De BAHA Сироватка з азелаїновою кислотою для боротьби з акне і куперозом 30 мл") >= 0.58
    assert _score(az10, "Сироватка з азелаїновою кислотою та хінокітіолом Cos De Baha") < 0.52


def test_niacinamide_toner_panthenol_optional():
    query = "Cos De Baha Niacinamide 5% Toner Panthenol 1% Тонер для проблемної шкіри з ніацинамідом"
    assert _score(query, "Балансуючий тонер з ніацинамідом Cos De Baha Niacinamide Toner 5% 200 ml") >= 0.58
    assert _score(query, "COS DE BAHA NIACINAMIDE 5% FACIAL TONER Тонер з ніацинамідом 5% та пантенолом 1%") >= 0.58
    assert _score(query, "Cos De BAHA Тонер для проблемної шкіри 200 мл") < 0.52


def test_peeling_hydroquinone_and_zinc_siblings():
    peeling = "Cos De Baha AHA BHA AB Peeling Serum Сироватка-пілінг для обличчя"
    assert _score(peeling, "Сироватка-пілінг для обличчя Cos De Baha BHA AB Peeling Serum 30 мл") >= 0.58
    assert _score(peeling, "Cos De Baha AHA/BHA GS 7% Toner 200 мл") < 0.52
    hb = "Cos De Baha HB Hydroquinone Brightening Serum Освітлююча сироватка з гідрохіноном"
    assert _score(hb, "Cos De Baha Hydroquinone 2% Serum 30 мл") >= 0.58
    assert _score(hb, "Інтенсивна сироватка проти пігментації з гідрохіноном Cos de Baha") >= 0.58
    zinc10 = "Cos de Baha 10% Niacinamide Serum With Zinc 1%"
    zinc20 = "Cos De Baha Niacinamide 20% + Zinc 4% Serum"
    omitted = "Cos De BAHA Niacinamide Serum with Zinc 30 мл"
    assert _score(zinc10, omitted) >= 0.58
    assert _score(zinc20, omitted) < 0.52
    assert _score(zinc10, "Cos De BAHA NZ Niacinamide 20 Zinc Pca 4 Serum 30 ml") < 0.52
    assert _score(zinc20, "Cos De BAHA NZ Niacinamide 20 Zinc Pca 4 Serum 30 ml") >= 0.58


def test_short_code_serums_and_ha_siblings():
    assert _score(
        "Cos De Baha CN Serum Сироватка з кофеїном та ніацинамідом",
        "Сироватка з кофеїном та ніацинамідом Cos De Baha",
    ) >= 0.58
    assert _score(
        "Cos De Baha CN Serum Сироватка з кофеїном та ніацинамідом",
        "Cos De BAHA Retinol 2.5 Serum (RS) 30 ml",
    ) < 0.52
    assert _score(
        "Cos De Baha Tranexamic Serum Сироватка для обличчя та шиї",
        "Cos De BAHA Retinol Tranexamic Acid Cica 30 мл",
    ) < 0.52
    assert _score(
        "Cos De Baha Hyaluronic Acid Serum",
        "Cos De Baha Hyaluronic Acid + 4% Vitamin B5 Serum",
    ) < 0.52
    assert _score(
        "Cos De Baha Centella Hyaluronic Acid Serum",
        "Cos De Baha Hyaluronic Acid Serum",
    ) < 0.52
    assert _score(
        "Cos De Baha AHA BHA Facial Toner Відлущуючий тонер з кислотами",
        "Cos De BAHA AHA/BHA GS Toner 200 мл",
    ) >= 0.58
    assert _score(
        "Cos De Baha AHA BHA Facial Toner Відлущуючий тонер з кислотами",
        "Cos De BAHA Тонер для проблемної шкіри 200 мл",
    ) < 0.52


def test_search_aliases_keep_real_strength():
    variants = cp.query_variants("Cos De Baha Retinol 2.5% Serum 60ml")
    blob = " | ".join(variants)
    assert "0,02%" not in blob and "0.02%" not in blob
    assert any("2.5" in variant or "2,5" in variant for variant in variants)
    toner = " | ".join(cp.query_variants("Cos De Baha Niacinamide 5% Toner Panthenol 1%"))
    assert "niacinamide panthenol 1" not in toner
    retinal = cp.query_variants("Medik8 Crystal Retinal 24")
    assert any("0,24%" in variant or "0.24%" in variant for variant in retinal)
