"""Веб-розділ парсера цін конкурентів (інтеграція cosmyparser)."""

from __future__ import annotations

import asyncio
import json
from urllib.parse import quote, unquote

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from web.auth import get_current_user
from web.deps import templates, verify_csrf_dependency
from web.security import verify_csrf_header_dependency
from web import parser_service as ps
from web.parser_worker_client import worker_enabled

router = APIRouter(
    prefix="/parser",
    tags=["parser"],
    dependencies=[Depends(get_current_user)],
)

def _ctx(request: Request, **extra):
    """Спільний контекст парсера.

    Прапорці (через extra):
      need_sites / need_site_meta / need_settings / need_brands / need_rotation
    За замовчуванням — легкий набір для списку брендів (без site_meta).
    """
    page = extra.get("page") or ""
    need_brands = extra.pop("need_brands", True)
    need_sites = extra.pop("need_sites", page in ("brand", "search", "settings"))
    need_site_meta = extra.pop("need_site_meta", page == "settings")
    need_settings = extra.pop("need_settings", page == "settings")
    need_rotation = extra.pop("need_rotation", page in ("brands", "brand", None, ""))

    try:
        brands = extra.pop("brands", None)
        if brands is None and need_brands:
            brands = ps.list_brands()
        elif brands is None:
            brands = []
        sites = ps.site_names() if need_sites else []
        site_meta = ps.site_meta() if need_site_meta else []
        settings = ps.load_settings() if need_settings else {}
        report_status = extra.pop("report_status", None)
        if report_status is None:
            report_status = ps.report_status()
        catalog_count = extra.pop("catalog_count", None)
        if catalog_count is None:
            catalog_count = sum(int(b.get("catalog_count") or 0) for b in brands)
        parsed_sum = sum(int(b.get("parsed_count") or 0) for b in brands)
        log_error_count = ps.recent_log_error_count(120)
        rotation = extra.pop("rotation", None)
        if rotation is None and need_rotation:
            rotation = ps.rotation_overview()
        elif rotation is None:
            rotation = {}
        load_error = None
    except Exception as exc:  # noqa: BLE001
        sites, site_meta, brands = [], [], []
        settings = {}
        report_status = {"state": "error", "error": str(exc), "has_file": False}
        catalog_count = 0
        parsed_sum = 0
        log_error_count = 0
        rotation = {}
        load_error = str(exc)

    base = {
        "request": request,
        "sites": sites,
        "site_meta": site_meta,
        "settings": settings,
        "report_status": report_status,
        "brands": brands,
        "format_parsed_at": ps.format_parsed_at,
        "parsed_at_timestamp": ps.parsed_at_timestamp,
        "catalog_count": catalog_count,
        "parsed_sum": parsed_sum,
        "log_error_count": log_error_count,
        "rotation": rotation,
        "load_error": load_error,
        "parser_worker": worker_enabled(),
    }
    base.update(extra)
    return base


@router.get("", response_class=HTMLResponse)
@router.get("/", response_class=HTMLResponse)
async def parser_home(request: Request):
    """Головна парсера = список брендів."""
    return RedirectResponse(url="/parser/brands", status_code=302)


@router.get("/brands", response_class=HTMLResponse)
async def parser_brands(request: Request):
    sort = (request.query_params.get("sort") or "name").strip()
    if sort not in ("name", "recent", "stale"):
        sort = "name"
    parsed_since = (request.query_params.get("parsed") or "all").strip()
    if parsed_since not in ("all", "today", "7d", "30d", "stale", "never"):
        parsed_since = "all"
    notice = request.query_params.get("notice")
    error = request.query_params.get("error")

    def _build():
        brands = list(ps.list_brands())
        if sort == "recent":
            brands.sort(key=lambda b: ps.parsed_at_timestamp(b.get("last_parsed_at")) or 0, reverse=True)
        elif sort == "stale":
            brands.sort(key=lambda b: ps.parsed_at_timestamp(b.get("last_parsed_at")) or 0)
        return _ctx(
            request,
            page="brands",
            brands=brands,
            brand_sort=sort,
            brand_parsed_filter=parsed_since,
            notice=notice,
            error=error,
        )

    return templates.TemplateResponse("parser/brands.html", await asyncio.to_thread(_build))


@router.get("/search", response_class=HTMLResponse)
async def parser_search_page(request: Request):
    return templates.TemplateResponse(
        "parser/search.html",
        await asyncio.to_thread(
            lambda: _ctx(request, page="search", history=[ps.history_preview(i) for i in ps.load_history()]),
        ),
    )


@router.get("/logs", response_class=HTMLResponse)
async def parser_logs_page(request: Request):
    level = (request.query_params.get("level") or "all").strip()
    if level not in ("all", "error", "schedule"):
        level = "all"
    notice = request.query_params.get("notice")

    def _build():
        events = ps.load_parse_log(250)
        if level == "error":
            events = [item for item in events if item.get("level") == "error"]
        elif level == "schedule":
            events = [item for item in events if item.get("kind") == "schedule"]
        return _ctx(
            request,
            page="logs",
            events=events,
            level=level,
            brand_slug=ps.brand_slug,
            notice=notice,
        )

    return templates.TemplateResponse("parser/logs.html", await asyncio.to_thread(_build))


@router.post("/logs/clear")
async def parser_logs_clear(_csrf: None = Depends(verify_csrf_dependency)):
    ps.clear_parse_log()
    return RedirectResponse(url="/parser/logs?notice=cleared", status_code=302)


@router.get("/settings", response_class=HTMLResponse)
async def parser_settings_page(request: Request):
    notice = request.query_params.get("notice")
    return templates.TemplateResponse(
        "parser/settings.html",
        await asyncio.to_thread(lambda: _ctx(request, page="settings", notice=notice)),
    )


@router.get("/brands/{brand_slug}", response_class=HTMLResponse)
async def parser_brand_detail(request: Request, brand_slug: str):
    notice = request.query_params.get("notice")
    error = request.query_params.get("error")

    def _build():
        brand_names = ps.catalog_brand_names()
        brand = ps.brand_from_slug(brand_slug, brand_names)
        if not brand:
            return None
        report = ps.load_brand_report(brand)
        brand_info = ps.brand_page_info(brand)
        rows = ps.merge_brand_rows(brand, report)
        shop_cols = list(ps.site_names())
        return _ctx(
            request,
            page="brand",
            need_brands=False,
            brands=[{"name": name} for name in brand_names],
            brand=brand,
            brand_info=brand_info,
            report={"ok": True} if report and report.get("rows") else None,
            has_rows=bool(rows),
            rows_json_raw=json.dumps([ps.slim_row(r) for r in rows], ensure_ascii=False).replace("<", "\\u003c"),
            shop_cols=shop_cols,
            price_stats=ps.compute_price_stats(rows),
            notice=notice,
            error=error,
            report_status=ps.report_status_for_brand(brand),
            rotation=ps.rotation_overview(brand=brand),
        )

    ctx = await asyncio.to_thread(_build)
    if ctx is None:
        return RedirectResponse(url="/parser/brands?error=not_found", status_code=302)
    return templates.TemplateResponse("parser/brand_detail.html", ctx)


@router.post("/settings")
async def parser_save_settings(
    _csrf: None = Depends(verify_csrf_dependency),
    sku_workers: int = Form(8),
    price_low_ratio: float = Form(0.45),
    price_high_ratio: float = Form(2.2),
    at_market_pct: float = Form(3.0),
    suspicious_gap_pct: float = Form(35.0),
    min_similarity: float = Form(0.52),
    enabled_sites: list[str] = Form(default=[]),
):
    ps.save_settings(
        {
            "sku_workers": sku_workers,
            "price_low_ratio": price_low_ratio,
            "price_high_ratio": price_high_ratio,
            "at_market_pct": at_market_pct,
            "suspicious_gap_pct": suspicious_gap_pct,
            "min_similarity": min_similarity,
            "enabled_sites": list(enabled_sites or []),
        }
    )
    return RedirectResponse(url="/parser/settings?notice=settings_saved", status_code=302)


@router.post("/search")
async def parser_search_api(
    request: Request,
    _csrf: None = Depends(verify_csrf_header_dependency),
):
    payload = {}
    ctype = (request.headers.get("content-type") or "").lower()
    if "application/json" in ctype:
        payload = await request.json()
    else:
        form = await request.form()
        payload = {"query": form.get("query"), "our_price": form.get("our_price")}
    query = (payload.get("query") or "").strip()
    if not query:
        return JSONResponse({"error": "Введіть назву товару"}, status_code=400)
    status, code = ps.start_search(query, payload.get("our_price"))
    return JSONResponse(status, status_code=code)


@router.get("/api/search/status")
async def parser_search_status():
    return JSONResponse(ps.search_status())


@router.get("/api/history")
async def parser_history_api():
    items = [ps.history_preview(i) for i in ps.load_history()]
    return JSONResponse({"items": items})


@router.get("/api/history/{item_id}")
async def parser_history_item(item_id: str):
    item = ps.get_history_item(item_id)
    if not item:
        return JSONResponse({"error": "Запис не знайдено"}, status_code=404)
    return JSONResponse(item)


@router.post("/api/history/clear")
async def parser_history_clear(_csrf: None = Depends(verify_csrf_dependency)):
    ps.save_history([])
    return RedirectResponse(url="/parser/search", status_code=302)


@router.get("/api/report/status")
async def parser_report_status():
    payload = await asyncio.to_thread(ps.report_status)
    return JSONResponse(payload)


@router.get("/api/brands/{brand_slug}/live")
async def parser_brand_live(brand_slug: str, known: str = ""):
    brand = ps.brand_from_slug(unquote(brand_slug))
    if not brand:
        return JSONResponse({"error": "not_found"}, status_code=404)
    known_ids = {x for x in (known or "").split(",") if x}
    payload = await asyncio.to_thread(ps.live_brand_snapshot, brand, known_ids)
    return JSONResponse(payload)


@router.post("/api/report/run")
async def parser_report_run(
    _csrf: None = Depends(verify_csrf_dependency),
    brand: str | None = Form(None),
):
    brand_name = (brand or "").strip() or None
    status, code = await asyncio.to_thread(ps.start_report, brand=brand_name)
    return JSONResponse(status, status_code=code)


@router.post("/brands/{brand_slug}/run")
async def parser_brand_run(
    brand_slug: str,
    _csrf: None = Depends(verify_csrf_dependency),
    fresh: str = Form(""),
    only_unparsed: str = Form(""),
    catchup: str = Form(""),
):
    brand = ps.brand_from_slug(unquote(brand_slug))
    if not brand:
        return RedirectResponse(url="/parser/brands?error=not_found", status_code=302)
    status, code = await asyncio.to_thread(
        ps.start_report,
        brand=brand,
        fresh=(fresh or "").strip().lower() in ("1", "true", "yes", "on"),
        only_unparsed=(only_unparsed or "").strip().lower() in ("1", "true", "yes", "on"),
        catchup=(catchup or "").strip().lower() in ("1", "true", "yes", "on"),
    )
    if code == 409 and (status.get("brand") or "").strip().lower() == (brand or "").strip().lower():
        return RedirectResponse(
            url=f"/parser/brands/{ps.brand_slug(brand)}?notice=started",
            status_code=302,
        )
    if code >= 400:
        raw = status.get("error") or ""
        err = "disabled" if "вимкнено" in raw else quote(raw or "Не вдалося запустити парсинг", safe="")
        return RedirectResponse(
            url=f"/parser/brands/{ps.brand_slug(brand)}?error={err}",
            status_code=302,
        )
    return RedirectResponse(
        url=f"/parser/brands/{ps.brand_slug(brand)}?notice=started",
        status_code=302,
    )


@router.post("/stop")
async def parser_stop_job(
    brand: str = Form(""),
    lane: str = Form(""),
    _csrf: None = Depends(verify_csrf_dependency),
):
    status, code = await asyncio.to_thread(
        ps.stop_report,
        brand=(brand or "").strip() or None,
        lane=(lane or "").strip() or None,
    )
    if code >= 400:
        err = quote(status.get("error") or "Не вдалося зупинити парсер", safe="")
        return RedirectResponse(url=f"/parser/brands?error={err}", status_code=302)
    return RedirectResponse(url="/parser/brands?notice=stopped", status_code=302)


@router.post("/restart")
async def parser_restart_job(
    brand: str = Form(""),
    lane: str = Form(""),
    _csrf: None = Depends(verify_csrf_dependency),
):
    status, code = await asyncio.to_thread(
        ps.restart_report,
        brand=(brand or "").strip() or None,
        lane=(lane or "").strip() or None,
    )
    if code >= 400:
        err = quote(status.get("error") or "Не вдалося перезапустити парсер", safe="")
        return RedirectResponse(url=f"/parser/brands?error={err}", status_code=302)
    return RedirectResponse(url="/parser/brands?notice=restarted", status_code=302)


@router.post("/brands/{brand_slug}/stop")
async def parser_brand_stop(
    brand_slug: str,
    _csrf: None = Depends(verify_csrf_dependency),
):
    brand = ps.brand_from_slug(unquote(brand_slug))
    if not brand:
        return RedirectResponse(url="/parser/brands?error=not_found", status_code=302)
    status, code = await asyncio.to_thread(ps.stop_report, brand=brand)
    if code >= 400:
        err = quote(status.get("error") or "Не вдалося зупинити парсер", safe="")
        return RedirectResponse(
            url=f"/parser/brands/{ps.brand_slug(brand)}?error={err}",
            status_code=302,
        )
    return RedirectResponse(
        url=f"/parser/brands/{ps.brand_slug(brand)}?notice=stopped",
        status_code=302,
    )


@router.post("/brands/{brand_slug}/toggle")
async def parser_brand_toggle(
    brand_slug: str,
    request: Request,
    _csrf: None = Depends(verify_csrf_dependency),
    enabled: str | None = Form(None),
):
    brand = ps.brand_from_slug(unquote(brand_slug))
    if not brand:
        accept = request.headers.get("accept", "")
        if "application/json" in accept:
            return JSONResponse({"error": "not_found"}, status_code=404)
        return RedirectResponse(url="/parser/brands?error=not_found", status_code=302)
    want_enabled = str(enabled or "").strip().lower() in ("1", "true", "on", "yes")
    result = ps.set_brand_enabled(brand, want_enabled)
    accept = request.headers.get("accept", "")
    if "application/json" in accept or request.headers.get("x-requested-with") == "fetch":
        return JSONResponse(result)
    # з картки бренду — назад на ту ж сторінку
    referer = request.headers.get("referer") or ""
    if f"/parser/brands/{ps.brand_slug(brand)}" in referer:
        return RedirectResponse(
            url=f"/parser/brands/{ps.brand_slug(brand)}",
            status_code=302,
        )
    return RedirectResponse(url="/parser/brands", status_code=302)


@router.get("/api/report/download")
async def parser_report_download(brand: str | None = None):
    from fastapi.responses import Response

    data, name = await asyncio.to_thread(ps.get_report_excel, brand)
    if data is None:
        return JSONResponse({"error": name or "Звіт ще не згенеровано"}, status_code=404)
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )
