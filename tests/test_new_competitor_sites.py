"""Живий smoke для нових UA-конкурентів під слабке покриття брендів."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "cosmyparser"))

import cosmy_parse as cp

NEW_SITES = (
    "Beauty Family",
    "Kabani",
    "LaCrema",
    "Everyday Pretty",
    "Beauty Factory",
    "Stepen",
)

# бренд → (магазин, запит з назвою бренду, мінімум карток)
LIVE_CASES = (
    ("Beauty Family", "Valmont Prime Renewing Pack", 1),
    ("Kabani", "Valmont Hydra3", 1),
    ("LaCrema", "Sesderma Azelac", 1),
    ("Everyday Pretty", "Terrazen Age Control", 1),
    ("Beauty Factory", "Moroccanoil Treatment", 1),
    ("Stepen", "Sesderma", 1),
)


def test_new_competitor_sites_are_registered():
    names = {site.name for site in cp.SITES}
    missing = [name for name in NEW_SITES if name not in names]
    assert not missing, f"missing sites: {missing}"


@pytest.mark.parametrize("site_name,query,min_cards", LIVE_CASES)
def test_new_competitor_live_search_returns_priced_cards(site_name, query, min_cards):
    site = next(item for item in cp.SITES if item.name == site_name)
    cards = cp.find_card_results(site, query, debug=False)
    assert cards is not None, f"{site_name}: search failed"
    assert len(cards) >= min_cards, f"{site_name}: got {len(cards)} cards for {query!r}"
    priced = [card for card in cards if card.get("price")]
    assert priced, f"{site_name}: no priced cards for {query!r}"
    brand = query.split()[0].lower()
    titled = [
        card
        for card in priced
        if brand in (card.get("title") or "").lower() or brand in (card.get("url") or "").lower()
    ]
    assert titled, f"{site_name}: no brand hit among {[(c.get('title'), c.get('price')) for c in priced[:5]]}"
