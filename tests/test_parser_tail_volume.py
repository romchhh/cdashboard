"""Хвіст бренду допарсюється, а чужий мілілітраж не стає ціною."""

from __future__ import annotations

import asyncio
import sys
import time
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
    monkeypatch.setattr(ps, "parser_auto_rotation_allowed", lambda: False)
    items = [{"id": i, "brand": "Curaprox"} for i in range(292)]
    pending, offset = ps.products_for_brand_run("Curaprox", items, fresh=False)
    assert offset == 120
    assert [item["id"] for item in pending] == list(range(120, 292))
    again, fresh_offset = ps.products_for_brand_run("Curaprox", items, fresh=True)
    assert fresh_offset == 0
    assert len(again) == 292


def test_night_rotation_takes_only_a_brand_chunk(monkeypatch):
    import web.parser_service as ps

    rows = [_finished(i) for i in range(120)] + [_open(i) for i in range(120, 292)]
    monkeypatch.setattr(ps, "load_brand_report", lambda brand: {"rows": rows})
    monkeypatch.setattr(ps, "parser_auto_rotation_allowed", lambda: True)
    items = [{"id": i, "brand": "Curaprox"} for i in range(292)]
    pending, offset = ps.products_for_brand_run("Curaprox", items, fresh=False)
    assert offset == 120
    assert [item["id"] for item in pending] == list(range(120, 120 + ps.BRAND_CHUNK_SIZE))
    fresh_chunk, fresh_offset = ps.products_for_brand_run("Curaprox", items, fresh=True)
    assert fresh_offset == 0
    assert [item["id"] for item in fresh_chunk] == list(range(ps.BRAND_CHUNK_SIZE))


def test_saved_attempts_let_the_tail_finish(tmp_path, monkeypatch):
    import web.parser_service as ps

    monkeypatch.setattr(ps.store, "DB_PATH", tmp_path / "parser.db")
    monkeypatch.setattr(ps.store, "JSON_DIR", tmp_path / "no-json")
    monkeypatch.setattr(ps, "parser_auto_rotation_allowed", lambda: True)
    ps.store.save_report(
        "davroe",
        {
            "generated_at": "2026-12-04T10:00:00",
            "rows": [_dead_row(i) for i in range(30)],
        },
    )
    items = [{"id": i, "brand": "Davroe"} for i in range(60)]
    pending, _offset = ps.products_for_brand_run(
        "Davroe", items, fresh=False, rotate_chunks=True, restart_if_complete=False,
    )
    # Спочатку SKU без проходу (30–59), далі хвіст з обрізом (0–29); хвиля ≤ BRAND_CHUNK_SIZE.
    expected = (list(range(30, 60)) + list(range(0, 30)))[: ps.BRAND_CHUNK_SIZE]
    assert [item["id"] for item in pending] == expected
    assert ps.chunk_is_first_pass("Davroe", pending) is True
    report = ps.load_brand_report("Davroe")
    for row in report["rows"]:
        row["attempts"] = ps.PARSE_ATTEMPTS
    ps.store.save_report("davroe", report)
    done, _offset = ps.products_for_brand_run(
        "Davroe", items[:30], fresh=False, rotate_chunks=False, restart_if_complete=False,
    )
    assert done == []


def test_unparsed_products_run_before_retries(monkeypatch):
    import web.parser_service as ps

    rows = [_dead_row(i) for i in range(30)]
    monkeypatch.setattr(ps, "load_brand_report", lambda brand: {"rows": rows})
    monkeypatch.setattr(ps, "parser_auto_rotation_allowed", lambda: True)
    items = [{"id": i, "brand": "Davroe"} for i in range(60)]
    pending, _offset = ps.products_for_brand_run(
        "Davroe", items, fresh=False, rotate_chunks=True,
    )
    expected = (list(range(30, 60)) + list(range(0, 30)))[: ps.BRAND_CHUNK_SIZE]
    assert [item["id"] for item in pending] == expected


def test_next_wave_continues_the_same_brand(monkeypatch):
    import web.parser_service as ps

    done_n = ps.BRAND_CHUNK_SIZE
    rows = [_finished(i) for i in range(done_n)]
    monkeypatch.setattr(ps, "load_brand_report", lambda brand: {"rows": rows})
    rest = 50
    items = [{"id": i, "brand": "Curaprox"} for i in range(done_n + rest)]
    pending, offset = ps.products_for_brand_run(
        "Curaprox", items, fresh=False, rotate_chunks=True,
    )
    assert offset == done_n
    assert [item["id"] for item in pending] == list(
        range(done_n, done_n + min(rest, ps.BRAND_CHUNK_SIZE))
    )


def test_finished_brand_parses_again(monkeypatch):
    import web.parser_service as ps

    monkeypatch.setattr(
        ps,
        "load_brand_report",
        lambda brand: {"rows": [_finished(i) for i in range(3)]},
    )
    monkeypatch.setattr(ps, "parser_auto_rotation_allowed", lambda: True)
    items = [{"id": i} for i in range(3)]
    pending, offset = ps.products_for_brand_run("Atache", items, fresh=False)
    assert offset == 0
    assert len(pending) == 3
    wave, wave_offset = ps.products_for_brand_run(
        "Atache", items, fresh=False, restart_if_complete=False,
    )
    assert wave == []
    assert wave_offset == 3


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


def test_chunk_done_puts_the_brand_at_the_end(monkeypatch):
    import web.parser_service as ps

    saved: dict = {}
    monkeypatch.setattr(ps, "parser_auto_rotation_allowed", lambda: True)
    monkeypatch.setattr(
        ps,
        "_load_rotation",
        lambda: {"pending": ["Rituals", "Atache"], "current": "Curaprox", "done": []},
    )
    monkeypatch.setattr(ps, "_save_rotation", lambda state: saved.update(state))
    monkeypatch.setattr(ps, "append_parse_event", lambda **kwargs: None)
    ps._requeue_unfinished_brand("Curaprox", at_front=False)
    assert saved["pending"] == ["Rituals", "Atache", "Curaprox"]
    assert saved["current"] is None


def _dead_row(product_id: int, shops: int = 6) -> dict:
    return {
        "id": product_id,
        "shops": {
            f"Shop{i}": {"status": "unavailable", "reason": "не відповів за 85 с"}
            for i in range(shops)
        },
    }


def test_all_timeouts_count_as_unfinished():
    import web.parser_service as ps

    row = _dead_row(77)
    assert ps.row_was_deadline_cut(row)
    assert ps.row_shop_coverage_failed(row)
    ps.mark_row_coverage_state(row)
    assert row["unfinished"] is True
    assert ps.row_search_finished(row) is False


def test_deadline_cut_with_no_brand_stays_unparsed():
    import web.parser_service as ps

    row = {
        "id": 61,
        "shops": {
            "Makeup": {"status": "no_brand"},
            "Beautis": {"status": "unavailable", "reason": "не відповів за 85 с"},
        },
    }
    assert ps.row_was_deadline_cut(row)
    ps.mark_row_coverage_state(row)
    assert row["unfinished"] is True
    priced = {
        "id": 1,
        "shops": {
            "Makeup": {"status": "match", "price": 100, "url": "https://makeup.example/p"},
            "Beautis": {"status": "unavailable", "reason": "не відповів за 85 с"},
        },
    }
    assert ps.row_was_deadline_cut(priced) is False
    ps.mark_row_coverage_state(priced)
    assert priced["unfinished"] is False


def test_deadline_and_hang_count_as_attempts():
    import web.parser_service as ps

    cut = _dead_row(5)
    ps.note_search_attempt(cut)
    assert cut["attempts"] == 1
    hung = {
        "id": 6,
        "shops": {"A": {"status": "unavailable", "reason": "магазин завис під час запиту"}},
    }
    ps.note_search_attempt(hung)
    assert hung["attempts"] == 1
    asked = {
        "id": 7,
        "shops": {"A": {"status": "unavailable", "reason": "сайт не відповів"}},
    }
    ps.note_search_attempt(asked)
    assert asked["attempts"] == 1
    # Після PARSE_ATTEMPTS дедлайн більше не «unfinished».
    cut2 = _dead_row(8)
    cut2["attempts"] = ps.PARSE_ATTEMPTS - 1
    ps.note_search_attempt(cut2)
    assert cut2["attempts"] == ps.PARSE_ATTEMPTS
    assert cut2.get("parsed_at")
    ps.mark_row_coverage_state(cut2)
    assert cut2["unfinished"] is False
    assert ps.row_search_finished(cut2) is True


def test_deadline_cut_rows_queue_before_retries(monkeypatch):
    import web.parser_service as ps

    rows = [
        _finished(1),
        _dead_row(2),
        {
            "id": 4,
            "shops": {
                "Makeup": {"status": "match", "price": 10, "url": "https://makeup.example/p"},
                "B": {"status": "unavailable", "reason": "магазин завис під час запиту"},
            },
        },
    ]
    monkeypatch.setattr(ps, "load_brand_report", lambda brand: {"rows": rows})
    items = [{"id": i, "brand": "Elemis"} for i in (1, 2, 3, 4)]
    pending = ps.pending_brand_products("Elemis", items)
    assert [item["id"] for item in pending] == [3, 2, 4]


def test_only_unparsed_skips_products_that_already_answered(monkeypatch):
    import web.parser_service as ps

    rows = [
        _finished(1),
        _dead_row(2),
        {
            "id": 4,
            "shops": {
                "Makeup": {"status": "match", "price": 10, "url": "https://makeup.example/p"},
                "B": {"status": "unavailable", "reason": "магазин завис під час запиту"},
            },
        },
    ]
    monkeypatch.setattr(ps, "load_brand_report", lambda brand: {"rows": rows})
    items = [{"id": i, "brand": "Elemis"} for i in (1, 2, 3, 4)]
    pending, offset = ps.products_for_brand_run(
        "Elemis", items, only_unparsed=True, rotate_chunks=False, restart_if_complete=False,
    )
    assert [item["id"] for item in pending] == [2, 3, 4]
    assert offset == 1
    done, _offset = ps.products_for_brand_run(
        "Elemis",
        [{"id": 1, "brand": "Elemis"}],
        only_unparsed=True,
        rotate_chunks=False,
        restart_if_complete=True,
    )
    assert done == []


def test_catchup_keeps_fresh_prices_and_takes_stale_or_missed(monkeypatch):
    import web.parser_service as ps
    from datetime import date

    today = date(2026, 12, 4)
    monkeypatch.setattr(ps, "_kyiv_today", lambda: today)
    rows = [
        {
            "id": 1,
            "parsed_at": "2026-12-03T10:00:00",
            "shops": {"Makeup": {"status": "not_found"}},
        },
        {
            "id": 2,
            "parsed_at": "2026-11-01T10:00:00",
            "shops": {"Makeup": {"status": "match", "price": 10, "url": "https://makeup.example/p"}},
        },
        _dead_row(3),
        {
            "id": 5,
            "shops": {"Makeup": {"status": "not_found"}},
        },
    ]
    monkeypatch.setattr(
        ps,
        "load_brand_report",
        lambda brand: {"rows": rows, "generated_at": "2026-12-04T12:00:00"},
    )
    items = [{"id": i, "brand": "Elemis"} for i in (1, 2, 3, 4, 5)]
    pending = ps.catchup_brand_products("Elemis", items, today=today)
    assert [item["id"] for item in pending] == [2, 3, 4]
    wave, _offset = ps.products_for_brand_run(
        "Elemis", items, catchup_days=5, rotate_chunks=False, restart_if_complete=True,
    )
    assert [item["id"] for item in wave] == [2, 3, 4]


def test_priced_row_with_skipped_shops_stays_in_catchup(monkeypatch):
    import web.parser_service as ps
    from datetime import date

    today = date(2026, 12, 5)
    rows = [
        {
            "id": 1,
            "parsed_at": "2026-12-05T19:00:00",
            "shops": {
                "Makeup": {"status": "match", "price": 100, "url": "https://makeup.example/p"},
                "B": {"status": "unavailable", "reason": "не відповів за 230 с"},
                "C": {"status": "unavailable", "reason": "не відповів за 30 с"},
            },
        },
        {
            "id": 2,
            "parsed_at": "2026-12-05T19:00:00",
            "shops": {
                "Makeup": {"status": "match", "price": 80, "url": "https://makeup.example/q"},
                "B": {"status": "unavailable", "reason": "магазин завис під час запиту"},
            },
        },
        {
            "id": 3,
            "shops": {
                "A": {"status": "unavailable", "reason": "сайт не відповів"},
                "B": {"status": "unavailable", "reason": "сайт не відповів"},
            },
        },
        {
            "id": 4,
            "parsed_at": "2026-12-05T10:00:00",
            "shops": {"Makeup": {"status": "not_found"}},
        },
    ]
    monkeypatch.setattr(
        ps,
        "load_brand_report",
        lambda brand: {"rows": rows, "generated_at": "2026-12-05T19:29:00"},
    )
    pending = ps.catchup_brand_products("Davroe", [{"id": i, "brand": "Davroe"} for i in (1, 2, 3, 4)], today=today)
    assert [item["id"] for item in pending] == [1, 2, 3]
    wall = dict(rows[2])
    ps.stamp_row_parsed_at(wall, None, fresh=True, previous_report_at="2026-12-05T19:29:00")
    assert not wall.get("parsed_at")
    assert ps.row_parsed_day(wall, report_at="2026-12-05T19:29:00") is None
    sealed = dict(rows[2])
    sealed["attempts"] = ps.PARSE_ATTEMPTS
    assert ps.row_needs_catchup(sealed, today=today, report_at="2026-12-05T19:29:00") is False


def test_fresh_pass_stamps_today_and_old_rows_keep_their_date():
    import web.parser_service as ps

    fresh = {"id": 1, "shops": {"Makeup": {"status": "not_found"}}}
    ps.stamp_row_parsed_at(fresh, None, fresh=True)
    assert str(fresh["parsed_at"]).startswith(ps._kyiv_today().isoformat())
    old = {"id": 2, "shops": {"Makeup": {"status": "not_found"}}}
    ps.stamp_row_parsed_at(old, None, fresh=False, previous_report_at="2026-11-01T00:00:00")
    assert old["parsed_at"] == "2026-11-01T00:00:00"
    cut = _dead_row(3)
    ps.stamp_row_parsed_at(cut, {"parsed_at": "2026-11-01T00:00:00"}, fresh=True)
    assert ps.row_needs_catchup(cut, today=ps._kyiv_today(), report_at="2026-12-04") is True


def test_catchup_finish_leaves_the_main_queue(monkeypatch):
    import web.parser_service as ps

    saved: dict = {}
    monkeypatch.setattr(
        ps,
        "_load_rotation",
        lambda: {"pending": ["Sesderma"], "current": "Sesderma", "catchup": "Elemis", "done": []},
    )
    monkeypatch.setattr(ps, "_save_rotation", lambda payload: saved.update(payload))
    ps._rotation_mark_finished("Elemis", ok=True)
    assert saved["pending"] == ["Sesderma"]
    assert saved["current"] == "Sesderma"
    assert saved["catchup"] is None


def test_deadline_cut_wave_is_a_first_pass(monkeypatch):
    import web.parser_service as ps

    monkeypatch.setattr(ps, "load_brand_report", lambda brand: {"rows": [_dead_row(i) for i in range(5)]})
    assert ps.chunk_is_first_pass("Elemis", [{"id": i} for i in range(5)]) is True


class _SlowSite:
    name = "Slow"


def _slow_not_found(site, query, debug, our_price, samples):
    time.sleep(0.25)
    return {"site": site.name, "status": "not_found", "reason": "товар не знайдено в пошуку"}


def test_catalog_search_ignores_a_product_deadline(monkeypatch):
    monkeypatch.setattr(cp, "SITES", [_SlowSite()])
    monkeypatch.setattr(cp, "search_one_site", _slow_not_found)
    started = time.monotonic()
    payload = cp.search_all("Elemis cream", deadline=0.05)
    assert time.monotonic() - started >= 0.2
    reasons = [row.get("reason") or "" for row in payload["results"] + payload["misses"]]
    assert all("не відповів за" not in reason for reason in reasons)
    assert payload["misses"][0]["status"] == "not_found"
    plain = cp.search_all("Elemis cream")
    plain_reasons = [row.get("reason") or "" for row in plain["results"] + plain["misses"]]
    assert all("не відповів за 85" not in reason for reason in plain_reasons)
    repair = cp.search_all("Elemis cream", deadline=0.05, site_names=("Slow",), catalog=True)
    repair_reasons = [row.get("reason") or "" for row in repair["results"] + repair["misses"]]
    assert all("не відповів за" not in reason for reason in repair_reasons)
    assert repair["misses"][0]["status"] == "not_found"
    assert cp.CATALOG_PRODUCT_DEADLINE is None


def test_single_shop_retry_may_use_a_deadline(monkeypatch):
    monkeypatch.setattr(cp, "SITES", [_SlowSite()])
    monkeypatch.setattr(cp, "search_one_site", _slow_not_found)
    payload = cp.search_all("Elemis cream", deadline=0.05, site_names=("Slow",))
    assert any("не відповів за" in (row.get("reason") or "") for row in payload["misses"])


def test_supplier_out_stays_visible_and_leaves_price_stats(monkeypatch):
    import web.parser_service as ps

    row = ps._catalog_row(
        item_id=1,
        brand="Elemis",
        name="Cream",
        name_uk="",
        query="Elemis cream",
        model="100",
        our_price=100,
        stock_qty=0,
        stock_status="Немає в наявності",
    )
    assert row["supplier_out"] is True
    instock = ps._catalog_row(
        item_id=2,
        brand="Elemis",
        name="Serum",
        name_uk="",
        query="Elemis serum",
        model="200",
        our_price=80,
        stock_qty=4,
        stock_status="В наявності",
    )
    assert instock["supplier_out"] is False
    status_only = {"stock_qty": None, "stock_status": "немає в наявності"}
    assert ps.supplier_out_of_stock(status_only) is True
    assert ps.supplier_out_of_stock({"stock_qty": None, "stock_status": None}) is False
    # qty=0 + «1-3 дні» — легко з постачальника → парсимо
    lead = {"stock_qty": 0, "stock_status": "1-3 дні"}
    assert ps.supplier_out_of_stock(lead) is False
    assert ps.supplier_out_of_stock({"stock_qty": 0, "stock_status": "1–3 дні"}) is False
    assert ps.supplier_out_of_stock({"stock_qty": 0, "stock_status": "2-5 днів"}) is False
    assert ps.supplier_out_of_stock({"stock_qty": 0, "stock_status": "В наявності"}) is False
    # qty=0 без sellable-статусу — справді немає
    assert ps.supplier_out_of_stock({"stock_qty": 0, "stock_status": None}) is True
    # живий lead-time перебиває старий parse_skipped
    assert (
        ps.supplier_out_of_stock(
            {"stock_qty": 0, "stock_status": "1-3 дні", "parse_skipped": "out_of_stock"}
        )
        is False
    )

    monkeypatch.setattr(ps, "catalog_for_brand", lambda brand: [row, instock])
    merged = ps.merge_brand_rows(
        "Elemis",
        {
            "rows": [
                {
                    "id": 1,
                    "shops": {"Makeup": {"status": "match", "price": 120, "url": "https://makeup.example/a"}},
                    "diff_min_pct": 20,
                    "position": "дорожче за ринок",
                    "from_report": True,
                },
                {
                    "id": 2,
                    "shops": {"Makeup": {"status": "match", "price": 70, "url": "https://makeup.example/b"}},
                    "diff_min_pct": -12,
                    "position": "дешевше за всіх",
                    "from_report": True,
                },
            ]
        },
    )
    by_id = {item["id"]: item for item in merged}
    assert by_id[1]["supplier_out"] is True
    assert by_id[1]["stock_qty"] == 0
    assert by_id[1]["shops"] == {}
    assert by_id[1]["parse_skipped"] == ps.PARSE_SKIP_OOS
    assert by_id[1]["found_label"] == ps.PARSE_SKIP_OOS_LABEL
    assert by_id[1]["unfinished"] is False
    assert by_id[2]["supplier_out"] is False
    assert by_id[2]["shops"]["Makeup"]["price"] == 70
    stats = ps.compute_price_stats(merged)
    assert stats["dearer_count"] == 0
    assert stats["cheaper_count"] == 1
    assert stats["avg_diff_min_pct"] == -12
    assert stats["oos_skipped"] == 1
    assert stats["parsed"] == 1
    slim = ps.slim_row(by_id[1])
    assert slim["supplier_out"] is True
    assert slim["parse_skipped"] == ps.PARSE_SKIP_OOS
    assert slim["found_label"] == ps.PARSE_SKIP_OOS_LABEL
    assert slim["stock_status"] == "Немає в наявності"


def test_products_for_brand_run_skips_our_out_of_stock(monkeypatch):
    import web.parser_service as ps

    monkeypatch.setattr(ps, "load_brand_report", lambda brand: None)
    monkeypatch.setattr(ps, "parser_auto_rotation_allowed", lambda: False)
    items = [
        {"id": 1, "brand": "Elemis", "stock_qty": 0, "stock_status": "Немає в наявності"},
        {"id": 2, "brand": "Elemis", "stock_qty": 3, "stock_status": "В наявності"},
        {"id": 3, "brand": "Elemis", "stock_qty": None, "stock_status": "немає у наявності"},
        {"id": 4, "brand": "Elemis", "stock_qty": 1, "stock_status": "В наявності"},
    ]
    pending, offset = ps.products_for_brand_run("Elemis", items, fresh=True)
    assert offset == 0
    assert [p["id"] for p in pending] == [2, 4]
    empty, _ = ps.products_for_brand_run(
        "Elemis",
        [items[0], items[2]],
        fresh=True,
    )
    assert empty == []


def test_run_catalog_skips_our_out_of_stock(monkeypatch):
    import cosmyparser.catalog_report as cr

    seen = []

    def fake_search_all(query, **kwargs):
        seen.append(query)
        return {"results": [], "misses": [], "query": query, "our_price": None}

    monkeypatch.setattr(cr, "search_all", fake_search_all)
    monkeypatch.setattr(cr, "clear_http_memory_cache", lambda: None)
    monkeypatch.setattr(cr, "_save_report", lambda *a, **k: None)
    monkeypatch.setattr(cr, "_load_saved_report", lambda *a, **k: None)
    monkeypatch.setattr(cr, "write_excel", lambda *a, **k: None)
    catalog = [
        {
            "id": 1,
            "brand": "Elemis",
            "query": "Elemis Cream 50 мл",
            "our_price": 100,
            "stock_qty": 0,
            "stock_status": "Немає в наявності",
        },
        {
            "id": 2,
            "brand": "Elemis",
            "query": "Elemis Serum 30 мл",
            "our_price": 80,
            "stock_qty": 2,
            "stock_status": "В наявності",
        },
    ]
    report = cr.run_catalog(catalog=catalog, write_excel_file=False, workers=1)
    assert report["oos_skipped"] == 1
    assert report["total"] == 2
    assert len(seen) == 1
    assert "Serum" in seen[0]
    by_id = {r["id"]: r for r in report["rows"]}
    assert by_id[1]["parse_skipped"] == cr.PARSE_SKIP_OOS
    assert by_id[1]["found_label"] == cr.PARSE_SKIP_OOS_LABEL
    assert by_id[1]["shops"] == {}


def test_health_marks_catalog_without_a_product_deadline(monkeypatch):
    root = Path(__file__).resolve().parents[1] / "ParserService"
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    from app import bootstrap
    from app.routes_v1 import health

    monkeypatch.setattr(bootstrap, "_READY", True)
    body = asyncio.run(health())
    assert body["catalog_product_deadline"] is None
    assert body["engine"]["catalog_product_deadline"] is None
    monkeypatch.setattr(bootstrap, "_READY", False)
    assert bootstrap.catalog_product_deadline() == 85.0


def test_unanswered_shop_stays_open_until_the_second_pass():
    import web.parser_service as ps

    row = {
        "id": 1,
        "shops": {
            "A": {"status": "match", "price": 100},
            "B": {"status": "unavailable"},
            "C": {"status": "not_found"},
        },
    }
    assert ps.row_shop_coverage_failed(row)
    ps.mark_row_coverage_state(row)
    assert row["unfinished"] is False
    assert ps.row_search_finished(row) is False
    row["attempts"] = ps.PARSE_ATTEMPTS
    ps.mark_row_coverage_state(row)
    assert row["unfinished"] is False
    assert ps.row_search_finished(row) is True


def test_missed_priority_shop_is_not_a_finished_miss():
    import web.parser_service as ps

    row = {
        "id": 8,
        "shops": {
            "Makeup": {"status": "unavailable", "reason": "магазин завис під час запиту"},
            "ShopB": {"status": "not_found"},
            "ShopC": {"status": "not_found"},
        },
    }
    assert ps.row_shop_coverage_failed(row)
    ps.mark_row_coverage_state(row)
    assert row["unfinished"] is False
    assert ps.row_search_finished(row) is False


def test_incomplete_pass_keeps_the_previous_shop_price(monkeypatch):
    import web.parser_service as ps

    monkeypatch.setattr(ps, "site_names", lambda: [f"Shop{i}" for i in range(40)])
    prev = {
        "shops": {
            "Makeup": {
                "status": "match",
                "price": 2790,
                "url": "https://makeup.example/algae",
                "title": "Thalgo Micronized Marine Algae",
            }
        }
    }
    row = {
        "id": 4,
        "our_price": 2790,
        "found": 0,
        "shops": {
            "Lullaby": {"status": "no_brand"},
            "Top Beauty": {"status": "no_brand"},
            "DeadSea": {"status": "no_brand"},
        },
    }
    assert ps.retain_previous_shop_hits(row, prev, parsed_at="2026-12-01T01:00:00") is True
    assert row["shops"]["Makeup"]["status"] == "match"
    assert row["shops"]["Makeup"]["price"] == 2790
    assert row["found"] == 1


def test_miss_does_not_keep_the_previous_shop_price():
    import web.parser_service as ps

    prev = {
        "shops": {
            "Makeup": {
                "status": "match",
                "price": 1000,
                "url": "https://makeup.example/p",
                "title": "Davroe Oil 125 мл",
            },
            "Beautis": {"status": "not_found"},
        }
    }
    row = {
        "id": 3,
        "our_price": 1407,
        "shops": {
            "Makeup": {"status": "not_found", "reason": "товар не знайдено в пошуку"},
            "Beautis": {"status": "unavailable", "reason": "не відповів за 50 с"},
        },
    }
    assert ps.retain_previous_shop_hits(row, prev, parsed_at="2026-12-01T01:00:00") is False
    assert row["shops"]["Makeup"]["status"] == "not_found"
    assert row["shops"]["Makeup"].get("price") is None
    assert row["shops"]["Beautis"]["status"] == "unavailable"
    fresh_hit = {
        "id": 3,
        "our_price": 1407,
        "shops": {"Makeup": {"status": "match", "price": 990, "url": "https://makeup.example/new"}},
    }
    assert ps.retain_previous_shop_hits(fresh_hit, prev, parsed_at="2026-12-01T01:00:00") is False
    assert fresh_hit["shops"]["Makeup"]["price"] == 990


def test_real_not_found_stays_finished():
    import web.parser_service as ps

    row = {
        "id": 9,
        "shops": {
            "Makeup": {"status": "not_found", "reason": "товар не знайдено в пошуку"},
            "Beautis": {"status": "not_found"},
            "ShopC": {"status": "not_found"},
        },
    }
    assert ps.row_shop_coverage_failed(row) is False
    assert ps.row_search_finished(row) is True


def test_thin_no_brand_coverage_stays_unfinished(monkeypatch):
    import web.parser_service as ps

    monkeypatch.setattr(ps, "site_names", lambda: [f"Shop{i}" for i in range(40)])
    row = {
        "id": 13,
        "shops": {
            "Lullaby": {"status": "no_brand"},
            "Top Beauty": {"status": "no_brand"},
            "DeadSea": {"status": "no_brand"},
        },
    }
    assert ps.row_brand_absent_coverage_thin(row) is True
    ps.mark_row_coverage_state(row)
    assert row["unfinished"] is True
    assert ps.row_search_finished(row) is False

    full = {
        "id": 14,
        "shops": {f"Shop{i}": {"status": "no_brand"} for i in range(40)},
    }
    assert ps.row_brand_absent_coverage_thin(full) is False
    ps.mark_row_coverage_state(full)
    assert full["unfinished"] is False
    assert ps.row_search_finished(full) is True


def test_incomplete_brand_stays_partial(tmp_path, monkeypatch):
    import web.parser_service as ps

    monkeypatch.setattr(ps.store, "DB_PATH", tmp_path / "parser.db")
    monkeypatch.setattr(ps.store, "JSON_DIR", tmp_path / "no-json")
    monkeypatch.setattr(
        ps,
        "load_catalog",
        lambda force=False: [{"id": i, "brand": "Thalgo"} for i in range(3)],
    )
    ps.store.save_report(
        "thalgo",
        {
            "generated_at": "2027-01-02T02:25:17",
            "rows": [_finished(0), _finished(1)],
        },
    )
    ps._update_brand_status("Thalgo", state="done", last_parsed_at="2027-01-02T02:25:17")
    assert ps.sync_brand_coverage_status("Thalgo") == "partial"
    assert ps.load_brand_status()["Thalgo"]["state"] == "partial"


def test_brand_still_has_unfinished_after_chunk(monkeypatch):
    import web.parser_service as ps

    items = [{"id": i} for i in range(90)]
    report = {"rows": [_finished(i) for i in range(40)]}
    assert ps.brand_still_has_unfinished("X", items, report) is True
    report_done = {"rows": [_finished(i) for i in range(90)]}
    assert ps.brand_still_has_unfinished("X", items, report_done) is False
    report_dead = {"rows": [_dead_row(i) for i in range(90)]}
    assert ps.brand_still_has_unfinished("X", items, report_dead) is True
    # Навіть якщо каталог «закритий» по id — дедлайн у звіті лишає хвіст.
    assert ps.report_has_coverage_gaps(report_dead) is True
    assert ps.brand_still_has_unfinished("X", [{"id": i} for i in range(90)], report_dead) is True


def test_requeue_unfinished_outside_night_still_queues(monkeypatch):
    import web.parser_service as ps

    saved = {}

    monkeypatch.setattr(ps, "parser_auto_rotation_allowed", lambda now=None: False)
    monkeypatch.setattr(ps, "_load_rotation", lambda: {"pending": ["A"], "done": ["Curaprox"], "current": None})
    monkeypatch.setattr(ps, "_save_rotation", lambda state: saved.update(state))
    monkeypatch.setattr(ps, "append_parse_event", lambda **kwargs: None)
    ps._requeue_unfinished_brand("Curaprox", at_front=True)
    assert saved["pending"][0] == "Curaprox"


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


def test_one_sheet_mask_ml_is_not_another_volume():
    query = "Thalgo Masque Anti-Soif Зволожуюча маска 101116-6201 1шт"
    title = "Thalgo Thirst Quenching Shot Mask 20 мл"
    ref = reference_volume(
        {"query": query, "option_value": "1шт", "name": query, "our_price": 648},
        [],
    )
    status = classify(
        {"query": query, "option_value": "1шт", "name": query, "our_price": 648},
        {"title": title, "url": "https://shop.example/mask", "price": 648, "match": 0.86},
        ref,
    )
    assert status == "match"
    pack = "Thalgo Masque Shot Booster dEnergie Маска проти втоми 101117-6206 5шт"
    pack_ref = reference_volume(
        {"query": pack, "option_value": "5шт", "name": pack, "our_price": 3216},
        [],
    )
    pack_status = classify(
        {"query": pack, "option_value": "5шт", "name": pack, "our_price": 3216},
        {"title": "Thalgo Energy Booster Shot Mask 20 мл", "url": "https://shop.example/one", "price": 648, "match": 0.86},
        pack_ref,
    )
    assert pack_status == "other_volume"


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


def test_paradise_variations_keep_each_size_price():
    from bs4 import BeautifulSoup

    html = """
    <div class="product">
      <div class="product-variation">
        <a class="product-link-wrapper" href="/uk/product/113322?v=74064">
          <div class="product-ttl"><p>Dermalogica MediBac Clearing Skin Wash</p></div>
        </a>
        <div class="price final-price new-price">1 820 грн</div>
        <div class="product-sizes"><div>volume</div><div>250 мл</div></div>
      </div>
      <div class="product-variation">
        <a class="product-link-wrapper" href="/uk/product/113322?v=74065">
          <div class="product-ttl"><p>Dermalogica MediBac Clearing Skin Wash</p></div>
        </a>
        <div class="price final-price new-price">2 583 грн</div>
        <div class="product-sizes"><div>volume</div><div>500 мл</div></div>
      </div>
    </div>
    """
    site = next(item for item in cp.SITES if item.name == "Paradise Fruit")
    cards = cp.parse_cards(site, BeautifulSoup(html, "lxml"))
    assert len(cards) == 1
    product = cp._preloaded_product(cards[0], f"{WASH} 500 мл")
    assert product["volume_match"] == "exact"
    assert product["price"] == 2583
    assert "500" in (product.get("volume") or "")


def test_amoris_selected_size_keeps_the_shown_price():
    from bs4 import BeautifulSoup

    html = """
    <select id="input-option21292">
      <option value="38085" selected>250ml</option>
      <option value="38086">500ml</option>
    </select>
    """
    options = cp.volume_choices(BeautifulSoup(html, "lxml"))
    ours_500 = cp._preloaded_product(
        {"title": WASH, "url": "https://amoris.com.ua/product/18301", "price": 2130, "options": options},
        f"{WASH} 500 мл",
    )
    assert ours_500["volume_match"] == "mismatch"
    assert ours_500["price"] == 2130
    assert "250" in (ours_500.get("volume") or "")
    ours_250 = cp._preloaded_product(
        {"title": WASH, "url": "https://amoris.com.ua/product/18301", "price": 2130, "options": options},
        f"{WASH} 250 мл",
    )
    assert ours_250["volume_match"] == "exact"
    assert ours_250["price"] == 2130


def test_bonvivant_sale_price_is_not_the_old_price():
    from bs4 import BeautifulSoup

    html = """
    <select>
      <option data-minprice="1820" data-price="2600" selected>250 мл</option>
      <option data-minprice="2583" data-price="3690">500 мл</option>
    </select>
    """
    options = cp.volume_choices(BeautifulSoup(html, "lxml"))
    product = cp._preloaded_product(
        {"title": WASH, "url": "https://bonvivant.ua/ua-clearing-skin-wash/", "price": 1820, "options": options},
        f"{WASH} 500 мл",
    )
    assert product["price"] == 2583
    assert product["volume_match"] == "exact"


def test_makeup_hidden_name_sets_the_card_size():
    from bs4 import BeautifulSoup

    html = """
    <script>{"url":"/ua/product/757768/#/option/1","meta":{"name":"Dermalogica Clearing Skin Wash 250ml"}}</script>
    <div class="ProductCard__card">
      <a class="ProductCard__link" href="/ua/product/757768/">Очищувальний гель для обличчя</a>
      <div class="ProductCard__subTitle">Dermalogica Clearing Skin Wash</div>
      <div class="Price__priceCurrent">1820 ₴</div>
    </div>
    """
    site = next(item for item in cp.SITES if item.name == "Makeup")
    cards = cp.parse_cards(site, BeautifulSoup(html, "lxml"))
    assert cards and "250" in cards[0]["title"]
    product = cp._preloaded_product(cards[0], f"{WASH} 500 мл")
    assert product["volume_match"] == "mismatch"


def test_page_options_ignore_sizes_of_other_products():
    from bs4 import BeautifulSoup

    html = """
    <div class="product-info">
      <select><option selected>250 мл</option></select>
    </div>
    <select><option>500 мл</option></select>
    """
    options = cp.extract_options(BeautifulSoup(html, "lxml"))
    volumes = {item.get("volume") for item in options}
    assert "250 мл" in volumes
    assert "500 мл" not in volumes


def test_beautis_sku_list_uses_750_not_the_selected_250():
    from bs4 import BeautifulSoup

    html = """
    <div class="product-slider-item">
      <a href="/ua/bjorn-axen-moisture-conditioner/">
        <div class="eng-title">Moisture Conditioner</div>
      </a>
      <div class="sku-list">
        <button class="selected" data-sku-id="24223" type="button">250 мл</button>
        <button data-sku-id="24224" type="button">750 мл</button>
      </div>
      <div class="prices">
        <div class="price-sku_24223"><span class="new-price">1205 ₴</span></div>
        <div class="price-sku_24224 hidden"><span class="new-price">3195 ₴</span></div>
      </div>
    </div>
    """
    options = cp.volume_choices(BeautifulSoup(html, "lxml"))
    product = cp._preloaded_product(
        {
            "title": "Bjorn Axen Moisture Conditioner",
            "url": "https://beautis.com.ua/ua/bjorn-axen-moisture-conditioner/",
            "price": 1205,
            "options": options,
        },
        "Bjorn Axen Volume Conditioner 750ml",
    )
    assert product["price"] == 3195
    assert product["volume_match"] == "exact"
    assert "750" in (product.get("volume") or "")


def test_volume_conditioner_is_not_moisture_conditioner():
    query = "Bjorn Axen Volume Conditioner Кондиціонер для об'єму волосся 113659-77 750ml"
    title = "Зволожуючий кондиціонер для волосся Bjorn Axen Moisture Conditioner"
    assert cp.candidate_score(query, {"title": title, "url": "https://beautis.com.ua/ua/bjorn-axen-moisture-conditioner/"}) == 0


def test_sizeless_option_does_not_replace_the_750_price():
    query = "Bjorn Axen Volume Conditioner 750ml"
    merged = cp.merge_site_matches(query, [{
        "title": "Bjorn Axen Volume Conditioner",
        "url": "https://beautis.com.ua/ua/bjorn-axen-volume-conditioner/",
        "price": 1205,
        "volume": "250 мл",
        "options": [
            {"volume": "250 мл", "volume_raw": (250.0, "ml"), "price": 1205, "label": "250 мл"},
            {"volume": "750 мл", "volume_raw": (750.0, "ml"), "price": 3195, "label": "750 мл"},
        ],
    }])
    assert merged["price"] == 3195
    assert "750" in (merged.get("volume") or "")


def test_notino_offer_name_carries_the_size():
    from bs4 import BeautifulSoup

    html = """
    <script type="application/ld+json">
    {"@type":"Product","name":"Dermalogica Clearing Skin Wash",
     "offers":{"@type":"Offer","name":"Dermalogica Clearing Skin Wash 250 мл","price":3050,
               "url":"https://www.notino.ua/dermalogica/clearing-skin-wash/p-1/"}}
    </script>
    """
    soup = BeautifulSoup(html, "lxml")
    name, price, _image = cp.extract_jsonld_product(soup)
    assert "250" in name
    assert price == 3050
    site = next(item for item in cp.SITES if item.name == "Notino")
    cards = cp.parse_jsonld_list(site, soup)
    assert cards and "250" in cards[0]["title"]
    product = cp._preloaded_product(cards[0], f"{WASH} 500 мл")
    assert product["volume_match"] == "mismatch"


def test_notino_lists_each_offer_price():
    from bs4 import BeautifulSoup

    html = """
    <script type="application/ld+json">
    {"@type":"Product","name":"Bjorn Axen Volume Conditioner",
     "offers":[
       {"@type":"Offer","name":"Bjorn Axen Volume Conditioner 250 мл","price":964,"url":"https://www.notino.ua/p/250"},
       {"@type":"Offer","name":"Bjorn Axen Volume Conditioner 750 мл","price":2014,"url":"https://www.notino.ua/p/750"}
     ]}
    </script>
    """
    site = next(item for item in cp.SITES if item.name == "Notino")
    cards = cp.parse_jsonld_list(site, BeautifulSoup(html, "lxml"))
    product = cp._preloaded_product(cards[0], "Bjorn Axen Volume Conditioner 750 мл")
    assert product["price"] == 2014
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


def test_option_codes_do_not_block_size_disambiguation():
    """Фід додає різні id опцій у query — 100 мл і 250 мл усе одно одна картка."""
    url = "https://beautis.com.ua/ua/curly-shyll-after-salon-care-hairpack-treatment/"
    shop = {"status": "match", "price": 815, "url": url, "title": "After Salon Care Hair pack"}
    small = {
        "name": "Curly Shyll After Salon Care Hair pack Treatment",
        "query": "Curly Shyll After Salon Care Hair pack Treatment 105697 8591 100ml",
        "ref_volume": "100 мл",
        "our_price": 815,
        "shops": {"Beautis": dict(shop)},
    }
    large = {
        "name": "Curly Shyll After Salon Care Hair pack Treatment",
        "query": "Curly Shyll After Salon Care Hair pack Treatment 105697 8592 250ml",
        "ref_volume": "250 мл",
        "our_price": 1290,
        "shops": {"Beautis": dict(shop)},
    }
    disambiguate_shared_cards([small, large])
    assert small["shops"]["Beautis"]["status"] == "match"
    assert large["shops"]["Beautis"]["status"] == "other_volume"
    assert large["shops"]["Beautis"]["reason"] == "та сама картка ближче до іншої фасовки"


def test_volume_on_one_side_still_splits_shared_card():
    """Якщо в 250 мл volume уже є, а в 100 мл — ні, 100 мл не лишається match."""
    url = "https://bonvivant.ua/ua-after-salon/"
    small = {
        "name": "Curly Shyll After Salon Care Hair pack Treatment",
        "ref_volume": "100 мл",
        "our_price": 815,
        "shops": {"Bonvivant": {"status": "match", "price": 1290, "url": url}},
    }
    large = {
        "name": "Curly Shyll After Salon Care Hair pack Treatment",
        "ref_volume": "250 мл",
        "our_price": 1290,
        "shops": {
            "Bonvivant": {
                "status": "match",
                "price": 1290,
                "url": url,
                "volume": "250 мл",
            }
        },
    }
    disambiguate_shared_cards([small, large])
    assert large["shops"]["Bonvivant"]["status"] == "match"
    assert small["shops"]["Bonvivant"]["status"] == "other_volume"
