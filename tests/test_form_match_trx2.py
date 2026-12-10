"""Форма випуску: капсули/комплекс TRX2 не матчаться з лосьйоном."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "cosmyparser"))

from catalog_report import classify  # noqa: E402
from cosmy_parse import (  # noqa: E402
    candidate_score,
    extract_volumes,
    kinds_compatible,
)


QUERY = "Oxford Biolabs TRX2 Молекулярний комплекс проти випадіння волосся 101738"
LOTION = "Лосьйон Oxford Biolabs TRX2 Hair Revitalizing Lotion"
CAPSULES = "Молекулярний комплекс проти випадіння волосся Oxford Biolabs TRX2 90 шт"


def test_trx2_capsules_reject_lotion_score():
    assert candidate_score(QUERY, {"title": LOTION, "url": "https://beautis.com.ua/x"}) == 0.0
    assert candidate_score(QUERY, {"title": CAPSULES, "url": "https://ds.ua/x"}) >= 0.8


def test_trx2_kinds_and_capsule_volume():
    assert kinds_compatible(QUERY, LOTION) is False
    assert kinds_compatible(QUERY, CAPSULES) is True
    assert extract_volumes("90 капсул") == [(90.0, "pcs")]
    assert extract_volumes("60 мл") == [(60.0, "ml")]


def test_trx2_classify_lotion_is_not_match():
    product = {
        "query": QUERY,
        "name": "Oxford Biolabs TRX2",
        "name_uk": "Молекулярний комплекс проти випадіння волосся",
        "option_value": "90 шт",
        "our_price": 2720,
    }
    assert classify(product, {"title": LOTION, "price": 1590, "match": 0.84}, (90.0, "pcs")) == "low_match"
    assert (
        classify(
            product,
            {"title": CAPSULES, "price": 2720, "match": 1.0, "volume": "90 шт"},
            (90.0, "pcs"),
        )
        == "match"
    )


def test_pcs_vs_ml_units_zero_score():
    score = candidate_score(
        QUERY + " 90 шт",
        {"title": LOTION + " 60 мл", "url": "https://krasota.shop/x"},
    )
    assert score == 0.0


def test_stick_is_not_cream():
    q = "Colorescience Sunforgettable Total Protection Sport Stick SPF 50"
    cream = "Colorescience Sunforgettable Total Protection Face Cream SPF 50"
    stick = "Colorescience Sunforgettable Total Protection Sport Stick SPF 50"
    assert candidate_score(q, {"title": cream, "url": "https://x.com/a"}) == 0.0
    assert candidate_score(q, {"title": stick, "url": "https://x.com/b"}) >= 0.7


def test_catchup_seals_deadline_after_attempts():
    import web.parser_service as ps
    from datetime import date, timedelta

    row = {
        "id": 1,
        "attempts": ps.PARSE_ATTEMPTS,
        "parsed_at": (date.today() - timedelta(days=1)).isoformat(),
        "shops": {
            "A": {"status": "unavailable", "reason": "не відповів за 85 с"},
            "B": {"status": "unavailable", "reason": "не відповів за 85 с"},
        },
    }
    assert ps.row_needs_catchup(row, today=date.today(), days=5) is False
    row_old = dict(row)
    row_old["parsed_at"] = (date.today() - timedelta(days=6)).isoformat()
    assert ps.row_needs_catchup(row_old, today=date.today(), days=5) is True
