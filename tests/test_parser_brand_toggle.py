"""Вимикання бренду і звіти парсера живуть у SQLite."""

from web import parser_service as ps


def _paths(tmp_path, monkeypatch):
    monkeypatch.setattr(ps.store, "DB_PATH", tmp_path / "parser.db")
    monkeypatch.setattr(ps.store, "JSON_DIR", tmp_path / "no-json")
    monkeypatch.setattr(ps, "load_catalog", lambda: [])


def test_two_disables_both_stick(tmp_path, monkeypatch):
    _paths(tmp_path, monkeypatch)
    ps.set_brand_enabled("Cos De Baha", False)
    ps.set_brand_enabled("Hadat Cosmetics", False)
    assert ps.disabled_brand_set() == {"cos de baha", "hadat cosmetics"}
    assert not ps.is_brand_enabled("Cos De Baha")
    assert not ps.is_brand_enabled("Hadat Cosmetics")
    assert ps.is_brand_enabled("Cosmy")


def test_save_settings_does_not_reenable_brands(tmp_path, monkeypatch):
    _paths(tmp_path, monkeypatch)
    ps.set_brand_enabled("Cos De Baha", False)
    ps.save_settings({"sku_workers": 4, "disabled_brands": []})
    assert not ps.is_brand_enabled("COS  DE   BAHA")
    assert "Cos De Baha" in ps.load_settings()["disabled_brands"]


def test_explicit_empty_sites_stay_off(tmp_path, monkeypatch):
    _paths(tmp_path, monkeypatch)
    ps.save_settings({"enabled_sites": []})
    assert ps.load_settings()["enabled_sites"] == []


def test_missing_sites_key_means_all_except_blocked(tmp_path, monkeypatch):
    _paths(tmp_path, monkeypatch)
    ps.store.write_settings({"sku_workers": 3}, None, update_sites=False)
    loaded = ps.load_settings()
    assert loaded["sku_workers"] == 3
    assert loaded["enabled_sites"]
    assert len(loaded["enabled_sites"]) > 1
    for name in ps.DEFAULT_DISABLED_SITES:
        assert name not in loaded["enabled_sites"]


def test_disable_blocked_sites_persists(tmp_path, monkeypatch):
    _paths(tmp_path, monkeypatch)
    all_names = ps.site_names()
    ps.save_settings({"enabled_sites": all_names})
    removed = ps.disable_blocked_sites()
    assert set(removed) == set(ps.DEFAULT_DISABLED_SITES)
    loaded = ps.load_settings()["enabled_sites"]
    for name in ps.DEFAULT_DISABLED_SITES:
        assert name not in loaded
    assert "Makeup" in loaded


def test_brand_toggle_does_not_wipe_settings(tmp_path, monkeypatch):
    _paths(tmp_path, monkeypatch)
    ps.save_settings({"sku_workers": 7, "enabled_sites": []})
    ps.set_brand_enabled("Hadat Cosmetics", False)
    loaded = ps.load_settings()
    assert loaded["sku_workers"] == 7
    assert loaded["enabled_sites"] == []
    assert not ps.is_brand_enabled("Hadat Cosmetics")


def test_seed_does_not_clobber_running_but_heals_error(tmp_path, monkeypatch):
    _paths(tmp_path, monkeypatch)
    ps._update_brand_status("Academie", state="running", error=None)
    ps._update_brand_status(
        "Sesderma",
        state="error",
        error="timeout",
        last_parsed_at="2026-10-10T12:00:00",
    )
    ps._update_brand_status("Erayba", state="done", total=2, last_parsed_at="2026-10-20T12:00:00")
    ps._seed_brand_status_from_report({
        "generated_at": "2026-10-14T12:00:00",
        "rows": [{"brand": "Academie"}, {"brand": "Sesderma"}, {"brand": "Erayba"}],
    })
    status = ps.load_brand_status()
    assert status["Academie"]["state"] == "running"
    assert status["Sesderma"]["state"] == "done"
    assert status["Sesderma"].get("error") is None
    assert status["Erayba"]["state"] == "done"
    assert status["Erayba"]["last_parsed_at"] == "2026-10-20T12:00:00"


def test_effective_brand_state_hides_stale_error(tmp_path, monkeypatch):
    _paths(tmp_path, monkeypatch)
    ps._update_brand_status(
        "Academie",
        state="error",
        error="worker timeout",
        last_parsed_at="2026-10-16T13:52:00",
    )
    ps.store.save_report(
        "full",
        {
            "generated_at": "2026-10-23T11:00:00",
            "rows": [{"brand": "Academie", "from_report": True, "found": 3, "diff_min_pct": 1.0}],
        },
    )
    monkeypatch.setattr(
        ps,
        "load_catalog",
        lambda: [{"brand": "Academie"}, {"brand": "Academie"}, {"brand": "Academie"}],
    )
    row = next(b for b in ps.list_brands() if b["name"] == "Academie")
    # Стара error не липне в UI: є новіший звіт → done (або partial, якщо ще хвіст SKU).
    assert row["state"] in ("done", "partial")
    assert row.get("error") is None
    assert row["state"] != "error"


def test_report_roundtrip_keeps_shops(tmp_path, monkeypatch):
    _paths(tmp_path, monkeypatch)
    ps.store.save_report(
        "academie",
        {
            "generated_at": "2026-10-14T12:00:00",
            "total": 1,
            "sites": ["Makeup"],
            "rows": [
                {
                    "id": 7,
                    "brand": "Academie",
                    "name": "Cream",
                    "our_price": 100,
                    "position": "в ринку",
                    "shops": {
                        "Makeup": {
                            "status": "match",
                            "price": 90,
                            "title": "Cream",
                            "url": "https://example.test/p",
                            "match": 0.91,
                            "in_stock": True,
                            "near": [{"title": "інший", "price": 80, "match": 0.4}],
                        }
                    },
                }
            ],
        },
    )
    loaded = ps.load_brand_report("Academie")
    assert loaded["rows"][0]["id"] == 7
    shop = loaded["rows"][0]["shops"]["Makeup"]
    assert shop["price"] == 90
    assert shop["in_stock"] is True
    assert shop["near"][0]["title"] == "інший"
    assert loaded["rows"][0]["position"] == "в ринку"


def test_saved_attempt_closes_a_timed_out_row(tmp_path, monkeypatch):
    _paths(tmp_path, monkeypatch)
    ps.store.save_report(
        "davroe",
        {
            "generated_at": "2026-12-04T10:00:00",
            "total": 1,
            "rows": [
                {
                    "id": 4,
                    "brand": "Davroe",
                    "name": "Oil",
                    "attempts": 2,
                    "shops": {
                        "Makeup": {
                            "status": "match",
                            "price": 1000,
                            "url": "https://makeup.example/p",
                            "parsed_at": "2026-12-01",
                            "kept": True,
                        },
                        "Beautis": {"status": "unavailable", "reason": "не відповів за 50 с"},
                    },
                }
            ],
        },
    )
    loaded = ps.load_brand_report("Davroe")
    row = loaded["rows"][0]
    assert row["attempts"] == 2
    assert row["shops"]["Makeup"]["parsed_at"] == "2026-12-01"
    assert row["shops"]["Makeup"]["kept"] is True
    assert ps.row_search_finished(row) is True


def test_full_report_stats_override_older_brand_scope(tmp_path, monkeypatch):
    _paths(tmp_path, monkeypatch)
    ps.store.save_report(
        "academie",
        {
            "generated_at": "2026-10-16T13:52:00",
            "rows": [
                {
                    "brand": "Academie",
                    "from_report": True,
                    "found": 1,
                    "diff_min_pct": 2.0,
                }
            ],
        },
    )
    ps.store.save_report(
        ps.store.FULL_SCOPE,
        {
            "generated_at": "2026-10-23T11:00:00",
            "rows": [
                {
                    "brand": "Academie",
                    "from_report": True,
                    "found": 5,
                    "diff_min_pct": 1.0,
                }
            ],
        },
    )
    idx = ps._reports_stats_by_brand()
    assert idx["Academie"]["last_parsed_at"] == "2026-10-23T11:00:00"
    assert idx["Academie"]["stats"]["with_diff"] == 1


def test_reconcile_keeps_done_brands_after_full_catalog_fail(tmp_path, monkeypatch):
    _paths(tmp_path, monkeypatch)
    ps._update_brand_status("Academie", state="error", error="worker down")
    ps._update_brand_status("Anua", state="running", error=None)
    ps.store.save_report(
        ps.store.FULL_SCOPE,
        {
            "generated_at": "2026-10-23T11:00:00",
            "rows": [
                {
                    "brand": "Academie",
                    "from_report": True,
                    "found": 2,
                    "diff_min_pct": 1.0,
                }
            ],
        },
    )
    monkeypatch.setattr(
        ps,
        "load_catalog",
        lambda: [{"brand": "Academie"}, {"brand": "Anua"}],
    )
    monkeypatch.setattr(ps, "report_status", lambda: {"state": "error", "error": "fail"})
    ps._reconcile_brand_status(
        ps._reports_stats_by_brand(),
        {"Academie": 1, "Anua": 1},
        brands=["Academie", "Anua"],
        job_error="fail",
    )
    status = ps.load_brand_status()
    assert status["Academie"]["state"] == "done"
    assert status["Academie"].get("error") is None
    assert status["Anua"]["state"] == "never"
    assert status["Anua"].get("error") is None


def test_error_without_report_shows_never(tmp_path, monkeypatch):
    _paths(tmp_path, monkeypatch)
    ps._update_brand_status("FreshBrand", state="error", error="mass fail")
    monkeypatch.setattr(
        ps,
        "load_catalog",
        lambda: [{"brand": "FreshBrand"}, {"brand": "FreshBrand"}],
    )
    row = next(b for b in ps.list_brands() if b["name"] == "FreshBrand")
    assert row["state"] == "never"
    assert row.get("error") is None
    assert ps.load_brand_status()["FreshBrand"]["state"] == "never"


def test_search_history_roundtrip(tmp_path, monkeypatch):
    _paths(tmp_path, monkeypatch)
    items = ps.append_history(
        {
            "id": "abc",
            "query": "крем",
            "our_price": 10,
            "found": 1,
            "results": [{"site": "Makeup", "title": "крем", "price": 12, "match": 1, "url": "https://example.test"}],
        }
    )
    assert items[0]["query"] == "крем"
    again = ps.load_history()
    assert again[0]["results"][0]["site"] == "Makeup"
    assert again[0]["results"][0]["price"] == 12
    ps.save_history([])
    assert ps.load_history() == []


def test_list_brands_skips_partial_report_loads(tmp_path, monkeypatch):
    _paths(tmp_path, monkeypatch)
    monkeypatch.setattr(
        ps,
        "load_catalog",
        lambda force=False: [{"brand": "Academie", "id": 1}, {"brand": "Anua", "id": 2}],
    )
    ps.store.save_report(
        "academie",
        {
            "generated_at": "2026-12-21T10:00:00",
            "rows": [{"id": 1, "brand": "Academie", "shops": {"Makeup": {"status": "match", "price": 10}}}],
        },
    )
    ps._update_brand_status("Academie", state="partial", total=1)
    ps._update_brand_status("Anua", state="running")
    ps.store.save_job({"state": "running", "brand": "Anua", "lane": "local", "updated_epoch": 1})
    calls = {"n": 0}
    original = ps.load_brand_report

    def _count(brand):
        calls["n"] += 1
        return original(brand)

    monkeypatch.setattr(ps, "load_brand_report", _count)
    ps._BRANDS_CACHE["items"] = None
    ps._BRANDS_CACHE["at"] = 0.0
    ps._STATS_CACHE["index"] = None
    ps._STATS_CACHE["at"] = 0.0
    rows = ps.list_brands()
    assert {row["name"] for row in rows} == {"Academie", "Anua"}
    assert calls["n"] == 0
    assert ps.load_brand_status()["Academie"]["state"] == "partial"


def test_brand_report_cache_reloads_after_save(tmp_path, monkeypatch):
    _paths(tmp_path, monkeypatch)
    ps._BRAND_REPORT_CACHE.clear()
    ps.store.save_report(
        "academie",
        {
            "generated_at": "2026-12-21T10:00:00",
            "rows": [{"id": 7, "brand": "Academie", "name": "Cream", "shops": {}}],
        },
    )
    first = ps.load_brand_report("Academie")
    second = ps.load_brand_report("Academie")
    assert first is second
    assert first["rows"][0]["name"] == "Cream"
    ps.store.save_report(
        "academie",
        {
            "generated_at": "2026-12-21T11:00:00",
            "rows": [{"id": 7, "brand": "Academie", "name": "Serum", "shops": {}}],
        },
    )
    fresh = ps.load_brand_report("Academie")
    assert fresh["rows"][0]["name"] == "Serum"
    assert fresh is not first
