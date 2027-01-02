"""Обгортка над standalone cosmyparser для веб-розділу «Парсер»."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote, unquote, urlparse

from web import parser_store as store

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent
PARSER_ROOT = ROOT / "cosmyparser"
DATA_DIR = ROOT / "databases" / "parser"
BRANDS_DIR = DATA_DIR / "brands"
REPORT_XLSX = DATA_DIR / "price_report.xlsx"
JOBS_DIR = DATA_DIR / "jobs"
JOB_LOG = JOBS_DIR / "job.log"
# Увімкнені бренди оновлюються не рідше ніж раз на 7 днів.
CYCLE_DAYS = 7
CATCHUP_DAYS = 5
KYIV_TZ = ZoneInfo("Europe/Kiev")
# Автопарсинг щодня (Київ): черга з 01:00 і далі до 22:00.
ROTATION_NIGHT_START_HOUR = 1   # з 01:00 — черга і доробка
ROTATION_NIGHT_END_HOUR = 22    # до 22:00 (не включно), включно з днем
ROTATION_QUEUE_HOUR = 1
MAX_HISTORY = 40
# option SKU ids must not collide with product_id from the Cosmy feed
_OPTION_ID_OFFSET = 1_000_000_000
_CATALOG_CACHE_TTL = 600.0

_REPORT_LOCK = threading.Lock()
_SEARCH_LOCK = threading.Lock()
_SEARCH_THREAD: threading.Thread | None = None
_ROTATION_LOCK = threading.Lock()
_JOB_LOCK = threading.Lock()
_REMOTE_POLL_LOCK = threading.Lock()
_REMOTE_POLL_THREADS: dict[str, threading.Thread] = {}
_REPORT_STATUS: dict[str, Any] = {"state": "idle"}
_LIVE_ROWS: dict[Any, dict] = {}  # id → slim row під час поточного прогону
_LIVE_BRAND: str | None = None
_ACTIVE_LANE = "remote"
LANE_LABELS = {"remote": "віддалений", "local": "локальний"}
_LAST_FLUSH = 0.0
_LAST_LIVE_FLUSH = 0.0
_JOB_LOG_HANDLE = None
_CATALOG_CACHE: dict[str, Any] = {"at": 0.0, "items": None}
_STATS_CACHE: dict[str, Any] = {"at": 0.0, "index": None}
_BRANDS_CACHE: dict[str, Any] = {"at": 0.0, "items": None}
_LOG_COUNT_CACHE: dict[str, Any] = {"at": 0.0, "n": None}
_READ_CACHE_TTL = 120.0  # список брендів / KPI — рідше перераховувати (менше «глюків» UI)
_BRAND_REPORT_CACHE: OrderedDict[str, dict[str, Any]] = OrderedDict()
_BRAND_REPORT_CACHE_MAX = 6
_BRAND_REPORT_CACHE_DB = ""
_BRAND_REPORT_LOCK = threading.Lock()
_ASYNC_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="parser-async")
_JOB_FLUSH_INTERVAL = 0.6
_LIVE_FLUSH_INTERVAL = 1.25
_JOB_LOG_MAX_BYTES = 2_000_000

def _parse_sku_workers(settings: dict | None) -> int:
    """Кілька товарів одночасно. 4 — стеля: далі ті самі магазини лише таймаутять."""
    try:
        raw = int((settings or {}).get("sku_workers") or 4)
    except (TypeError, ValueError):
        raw = 4
    return max(2, min(raw, 4))


_DEFAULT_SETTINGS = {
    "sku_workers": 4,
    "price_low_ratio": 0.45,
    "price_high_ratio": 2.2,
    "at_market_pct": 3.0,
    "suspicious_gap_pct": 35.0,
    "min_similarity": 0.52,
    "enabled_sites": [],  # відсутній ключ у файлі = усі крім DEFAULT_DISABLED_SITES; збережений [] = усі вимкнені
    "disabled_brands": [],  # brand names excluded from parsing
}

# Канали з CF/капчею — за замовчуванням не парсимо (можна знову увімкнути в /parser/settings).
# Pleka дає багато збігів — лишаємо в ротації. Notino/слабкі вітрини — за замовчуванням вимкнені.
DEFAULT_DISABLED_SITES = frozenset({"Notino", "ByBeauty", "Makoko", "Ptashuni", "Skinkits"})
SITE_BLOCK_HINTS = {
    "Notino": "Cloudflare",
    "ByBeauty": "перевірка безпеки",
    "Pleka": "перевірка безпеки",
    "Makoko": "капча / блок",
    "Ptashuni": "перевірка безпеки",
    "Skinkits": "перевірка безпеки",
}


def _ensure_parser_path() -> None:
    root = str(PARSER_ROOT)
    if root not in sys.path:
        sys.path.insert(0, root)


def _pid_alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        os.kill(int(pid), 0)
    except OSError:
        return False
    return True


def _process_cmdline(pid: int | None) -> str | None:
    """Текст команди процесу або None, якщо ps недоступний / pid зник."""
    if not pid:
        return None
    for fmt in ("args=", "command=", "comm="):
        try:
            out = subprocess.check_output(
                ["ps", "-p", str(int(pid)), "-o", fmt],
                text=True,
                stderr=subprocess.DEVNULL,
            )
        except (OSError, subprocess.CalledProcessError, ValueError):
            continue
        lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
        # перший рядок інколи заголовок ARGS/COMMAND
        if not lines:
            continue
        cmd = lines[-1] if len(lines) == 1 else (lines[1] if lines[0].upper() in {"ARGS", "COMMAND", "COMM"} else lines[0])
        if cmd.upper() in {"ARGS", "COMMAND", "COMM"}:
            continue
        return cmd
    return None


def _parser_cmdline_ours(pid: int | None) -> bool | None:
    """True — наш воркер; False — явно чужий pid; None — не вдалося прочитати cmdline."""
    cmd = _process_cmdline(pid)
    if cmd is None:
        return None
    if "run_brand_job" in cmd:
        return True
    lower = cmd.lower()
    # Під час старту ps інколи показує лише «python3» / короткий comm.
    if "python" in lower:
        return True
    return False


def _parser_process_alive(pid: int | None) -> bool:
    """Чи живий фоновий парсер. Якщо pid живий, а ps мовчить — вважаємо живим (без хибних «зупинився»)."""
    if not _pid_alive(pid):
        return False
    ours = _parser_cmdline_ours(pid)
    if ours is False:
        return False
    return True


def _dead_job_error(data: dict) -> dict:
    return {
        **data,
        "state": "error",
        "error": data.get("error")
        or "Фоновий процес зупинився. Запустіть моніторинг ще раз.",
        "updated_epoch": time.time(),
    }


# Прогін без жодного готового товару і без живих рядків довше цього часу — завис, не «шукає».
STUCK_ZERO_SEC = 20 * 60


def _stuck_at_zero(data: dict) -> bool:
    if data.get("state") != "running":
        return False
    if int(data.get("current") or 0) > 0:
        return False
    if int(data.get("visible") or data.get("live_count") or 0) > 0:
        return False
    started = float(data.get("started_epoch") or 0)
    return bool(started) and time.time() - started > STUCK_ZERO_SEC


def _resolve_job_payload(data: dict, *, persist: bool = False) -> dict:
    """Для state=running: помилка лише коли pid реально мертвий довше grace period.

    Якщо є remote_job_id — скрейп на worker-і; вихід зі сторінки / смерть локального
    poller-а НЕ зупиняє job. Замість error — підхоплюємо опитування знову.
    """
    if data.get("state") != "running":
        return data
    if _stuck_at_zero(data):
        remote_id = (data.get("remote_job_id") or "").strip()
        lane = data.get("lane") or "remote"
        if remote_id:
            try:
                from web.parser_worker_client import cancel_catalog_job

                cancel_catalog_job(remote_id, base_url=_lane_base_url(lane) or None)
            except Exception:
                logger.exception("Failed to cancel stuck parser job %s", remote_id)
        resolved = {
            **data,
            "state": "error",
            "phase": "error",
            "error": "Прогін завис на першому товарі. Запустіть бренд ще раз.",
            "updated_epoch": time.time(),
        }
        try:
            store.save_job({k: v for k, v in resolved.items() if k != "row"}, lane=lane)
        except Exception:
            logger.exception("Failed to persist stuck parser job")
        return resolved
    remote_id = (data.get("remote_job_id") or "").strip()
    pid = data.get("pid")
    age = time.time() - float(data.get("updated_epoch") or 0)
    grace = 25.0
    if remote_id:
        # Scrape на worker: сторінка/вкладка нічого не скасовує.
        # Підхоплюємо poll лише якщо локальний воркер реально зник.
        local_ok = _parser_process_alive(pid)
        if not local_ok and age > grace:
            _ensure_remote_poller(data)
        return data
    resolved: dict | None = None
    if _pid_alive(pid):
        # Підозра на reuse PID: процес живий, cmdline чужий, статус давно не оновлювався.
        if age > 90 and _parser_cmdline_ours(pid) is False:
            resolved = _dead_job_error(data)
    elif age > grace:
        resolved = _dead_job_error(data)
    if resolved is None:
        return data
    if persist:
        try:
            store.save_job({k: v for k, v in resolved.items() if k != "row"})
        except Exception:
            logger.exception("Failed to persist dead parser job")
    return resolved


def _ensure_remote_poller(job: dict) -> None:
    """Якщо remote catalog ще running, а локальний poller зник — підхопити дочитування."""
    remote_id = (job.get("remote_job_id") or "").strip()
    if not remote_id or job.get("state") != "running":
        return
    with _REMOTE_POLL_LOCK:
        alive = {
            jid: th
            for jid, th in _REMOTE_POLL_THREADS.items()
            if th is not None and th.is_alive()
        }
        _REMOTE_POLL_THREADS.clear()
        _REMOTE_POLL_THREADS.update(alive)
        existing = _REMOTE_POLL_THREADS.get(remote_id)
        if existing and existing.is_alive():
            return
        brand = job.get("brand")
        lane = job.get("lane") or "remote"
        total = int(job.get("total") or 0)
        seen = int(job.get("live_count") or 0)

        def _reattach() -> None:
            try:
                from web.parser_worker_client import poll_catalog_job

                base = _lane_base_url(lane)
                if not base:
                    return
                logger.info("Reattach parser job %s brand=%s lane=%s", remote_id, brand, lane)

                def progress(status: dict) -> None:
                    status = dict(status)
                    row = status.pop("row", None)
                    if brand:
                        status["brand"] = brand
                    status["remote_job_id"] = remote_id
                    status["lane"] = lane
                    _publish_status(status, row=row if isinstance(row, dict) else None)

                report = poll_catalog_job(
                    remote_id,
                    products_total=total,
                    brand=brand,
                    on_progress=progress,
                    since_rows=seen,
                    base_url=base,
                )
                # Фіналізація як у _run_report_job (мінімум — зберегти звіт і done).
                try:
                    scope = brand_slug(brand) if brand else store.FULL_SCOPE
                    store.save_report(scope, report)
                    if brand:
                        _json_path, out_xlsx = brand_report_paths(brand)
                    else:
                        out_xlsx = REPORT_XLSX
                    try:
                        _ensure_parser_path()
                        from catalog_report import write_excel  # type: ignore

                        out_xlsx.parent.mkdir(parents=True, exist_ok=True)
                        write_excel(report, out_xlsx)
                    except Exception:
                        logger.exception("Reattach: excel write failed")
                    generated = report.get("generated_at")
                    if brand:
                        _update_brand_status(
                            brand,
                            state="done",
                            last_parsed_at=generated,
                            total=report.get("total"),
                            source="brand_report",
                            error=None,
                        )
                        sync_brand_coverage_status(brand, report)
                        _rotation_mark_finished(brand, ok=True)
                    _publish_status(
                        {
                            "state": "done",
                            "phase": "done",
                            "current": report.get("total"),
                            "total": report.get("total"),
                            "brand": brand,
                            "product": "готово",
                            "generated_at": generated,
                            "remote_job_id": remote_id,
                        },
                        force=True,
                    )
                    _schedule_night_chain()
                except Exception as exc:
                    logger.exception("Reattach finalize failed")
                    _publish_status(
                        {
                            "state": "error",
                            "error": str(exc),
                            "brand": brand,
                            "remote_job_id": remote_id,
                        },
                        force=True,
                    )
                    if brand:
                        _rotation_mark_finished(brand, ok=False, error=str(exc))
                    _schedule_night_chain()
            except Exception as exc:
                msg = str(exc)
                # Worker OOM/restart — job мертвий, фіксуємо error у БД.
                if "перезапустився" in msg.lower() or "OOM" in msg or "job not found" in msg.lower():
                    logger.error("Reattach: remote job %s lost: %s", remote_id, exc)
                    _publish_status(
                        {
                            "state": "error",
                            "error": msg,
                            "brand": brand,
                            "remote_job_id": remote_id,
                        },
                        force=True,
                    )
                    if brand:
                        _rotation_mark_finished(brand, ok=False, error=msg)
                    _schedule_night_chain()
                else:
                    # Worker ще може бути running — не гасимо одразу, лише лог.
                    logger.warning("Reattach poll failed for %s: %s", remote_id, exc)
            finally:
                with _REMOTE_POLL_LOCK:
                    cur = _REMOTE_POLL_THREADS.get(remote_id)
                    if cur is threading.current_thread():
                        _REMOTE_POLL_THREADS.pop(remote_id, None)

        thread = threading.Thread(
            target=_reattach,
            name=f"parser-reattach-{remote_id[:8]}",
            daemon=True,
        )
        _REMOTE_POLL_THREADS[remote_id] = thread
        thread.start()


def _write_job_status(status: dict) -> None:
    lane = status.get("lane") or _ACTIVE_LANE
    body = {k: v for k, v in status.items() if k != "row"}
    body["lane"] = lane
    store.save_job(body, lane=lane)


def _write_live_rows() -> None:
    store.save_live_rows(list(_LIVE_ROWS.values()), lane=_ACTIVE_LANE)


def _write_job_files(status: dict) -> None:
    """Повний flush (job + live) — для фіналу / force."""
    _write_job_status(status)
    _write_live_rows()


def _merge_running_job_fields(status: dict) -> dict:
    """Heartbeat воркера не повинен затирати total / started_epoch з батьківського старту."""
    if status.get("state") != "running":
        return status
    prev = _REPORT_STATUS if isinstance(_REPORT_STATUS, dict) else {}
    if prev.get("state") != "running":
        disk = store.load_job(status.get("lane") or _ACTIVE_LANE) or {}
        if disk.get("state") == "running":
            prev = disk
    if prev.get("state") != "running":
        return status
    for key in ("total", "started_epoch", "started_at", "brand", "remote_job_id"):
        if status.get(key) in (None, "") and prev.get(key) not in (None, ""):
            status[key] = prev[key]
    return status


def _publish_status(status: dict, *, row: dict | None = None, force: bool = False) -> None:
    """Памʼять процесу-воркера + файл, який читає веб (навіть інший процес).

    Job-статус і live-рядки пишемо окремо: повний rewrite live у SQLite дорогий,
    тому лише коли зʼявився/оновився рядок (або force/фінал).
    """
    global _REPORT_STATUS, _LAST_FLUSH, _LAST_LIVE_FLUSH
    status = dict(status)
    status.pop("row", None)
    with _JOB_LOCK:
        row_changed = False
        complete = False
        if isinstance(row, dict) and row.get("id") is not None:
            mark_row_coverage_state(row)
            slim = _slim_live_row(row)
            if row.get("partial") or row.get("unfinished"):
                slim["partial"] = True
                slim["unfinished"] = True
            else:
                complete = True
            _LIVE_ROWS[row["id"]] = slim
            row_changed = True
        status = _merge_running_job_fields(status)
        status["live_count"] = len(_LIVE_ROWS)
        status["visible"] = len(_LIVE_ROWS)
        status["pid"] = os.getpid()
        status["updated_epoch"] = time.time()
        terminal = status.get("state") in ("done", "error")
        _REPORT_STATUS = status
        now = time.time()
        flush_job = force or terminal or complete or now - _LAST_FLUSH >= _JOB_FLUSH_INTERVAL
        flush_live = force or terminal or complete or (
            row_changed and now - _LAST_LIVE_FLUSH >= _LIVE_FLUSH_INTERVAL
        )
        if flush_job:
            _LAST_FLUSH = now
            _write_job_status(status)
        if flush_live:
            _LAST_LIVE_FLUSH = now
            _write_live_rows()


def _job_from_disk(lane: str | None = None) -> dict | None:
    data = store.load_job(lane)
    if not isinstance(data, dict) or not data.get("state"):
        return None
    state = data.get("state")
    age = time.time() - float(data.get("updated_epoch") or 0)
    if state == "running":
        return _resolve_job_payload(data, persist=True)
    if state in ("done", "error", "cancelled") and age < 90:
        return data
    return None


def _live_rows_from_disk(lane: str | None = None) -> list[dict]:
    return [r for r in store.load_live_rows(lane) if isinstance(r, dict)]


def _lane_base_url(lane: str) -> str:
    from config import PARSER_LOCAL_URL, PARSER_SERVICE_URL

    if lane == "local":
        return PARSER_LOCAL_URL
    return PARSER_SERVICE_URL


def _running_parser_jobs() -> list[dict]:
    """Живі прогони. Старий remote id без пульсу слот не тримає — інакше черга стоїть всю ніч."""
    now = time.time()
    out = []
    for job in store.load_all_jobs():
        if job.get("state") != "running":
            continue
        age = now - float(job.get("updated_epoch") or 0)
        alive = _parser_process_alive(job.get("pid"))
        if alive or age < 25 or ((job.get("remote_job_id") or "").strip() and age < 8 * 60):
            out.append(job)
    return out


def _configured_lanes() -> list[str]:
    from config import PARSER_LOCAL_URL, PARSER_SERVICE_URL

    lanes = []
    if PARSER_SERVICE_URL:
        lanes.append("remote")
    if PARSER_LOCAL_URL:
        lanes.append("local")
    if not lanes:
        lanes.append("local")
    return lanes


def _free_lane_name(running: list[dict] | None = None) -> str | None:
    """Вільний слот без мережевої перевірки. Спочатку віддалений, потім локальний."""
    running = _running_parser_jobs() if running is None else running
    busy = {(job.get("lane") or "remote") for job in running}
    for lane in _configured_lanes():
        if lane not in busy:
            return lane
    return None


def _pick_lane(running: list[dict] | None = None) -> tuple[str | None, str]:
    """Вільний і живий парсер: спочатку віддалений API, потім локальний ParserService."""
    from web.parser_worker_client import worker_reachable

    running = _running_parser_jobs() if running is None else running
    busy = {(job.get("lane") or "remote") for job in running}
    candidates = [lane for lane in _configured_lanes() if lane not in busy]
    if not candidates:
        brands = ", ".join(
            f"«{job.get('brand') or 'каталог'}» ({LANE_LABELS.get(job.get('lane') or 'remote', '')})"
            for job in running
        )
        if len(running) > 1:
            return None, f"Обидва парсери зайняті: {brands}."
        return None, f"Зараз іде {brands}. Другий парсер не налаштований."
    from web.parser_worker_client import settle_worker_slot

    notes = []
    for lane in candidates:
        url = _lane_base_url(lane)
        if not url:
            return lane, ""
        ok, reason = worker_reachable(url, timeout=4)
        if (
            not ok
            and lane == "local"
            and reason in {"не запущений", "не відповідає", "недоступний"}
            and _ensure_local_parser()
        ):
            ok, reason = worker_reachable(url, timeout=4)
        if not ok:
            note = f"{LANE_LABELS.get(lane, lane)}: {reason}"
            if lane == "local" and reason in {"не запущений", "не відповідає", "недоступний"}:
                note += f" ({_local_parser_start_hint()})"
            notes.append(note)
            continue
        slot, detail = settle_worker_slot(url, timeout=4)
        if slot == "busy":
            notes.append(f"{LANE_LABELS.get(lane, lane)}: {detail}")
            continue
        return lane, ""
    busy_txt = ", ".join(
        f"«{job.get('brand') or 'каталог'}» ({LANE_LABELS.get(job.get('lane') or 'remote', '')})"
        for job in running
    )
    if busy_txt and notes:
        return None, f"Зараз іде {busy_txt}. Другий парсер не відповів: " + "; ".join(notes) + "."
    return None, "Вільний парсер недоступний. " + "; ".join(notes)


def _loopback_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host in {"127.0.0.1", "localhost", "::1"}


_LOCAL_PARSER_LOCK = threading.Lock()


def _local_parser_start_hint() -> str:
    log = ROOT / "ParserService" / "logs" / "parser.log"
    if log.is_file():
        try:
            lines = [ln.strip() for ln in log.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
            if lines:
                return "Останній рядок логу: " + lines[-1][:180]
        except OSError:
            pass
    return "Запустіть вручну: cd ParserService && ./start.sh"


def _ensure_local_parser() -> bool:
    """Підняти ParserService на цій машині, якщо другий слот ще не слухає порт."""
    url = _lane_base_url("local")
    if not url or not _loopback_url(url):
        return False
    script = ROOT / "ParserService" / "start.sh"
    if not script.is_file():
        return False
    with _LOCAL_PARSER_LOCK:
        from web.parser_worker_client import worker_reachable

        ok, _reason = worker_reachable(url, timeout=2)
        if ok:
            return True
        logger.info("Starting local ParserService via %s", script)
        try:
            from config import PARSER_API_KEY

            env = os.environ.copy()
            if PARSER_API_KEY:
                env["PARSER_API_KEY"] = PARSER_API_KEY
            proc = subprocess.Popen(
                ["bash", str(script), "start"],
                cwd=str(script.parent),
                start_new_session=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                env=env,
            )
        except OSError:
            logger.exception("Failed to start local ParserService")
            return False
        try:
            out, _ = proc.communicate(timeout=25)
        except subprocess.TimeoutExpired:
            # watchdog лишається в фоні — далі чекаємо /health
            out = ""
        if out:
            logger.info("local ParserService start: %s", out.strip()[:500])
        deadline = time.time() + 25
        while time.time() < deadline:
            ok, reason = worker_reachable(url, timeout=2)
            if ok:
                return True
            # Процес уже слухає порт, але ключ не збігається — рестарт не допоможе в циклі.
            if "PARSER_API_KEY" in reason:
                logger.warning("local ParserService up but key mismatch: %s", reason)
                break
            time.sleep(1)
        logger.warning("local ParserService did not become healthy: %s", _local_parser_start_hint())
    return False


def _first_reachable_lane() -> str | None:
    """Перший живий парсер, навіть якщо на ньому вже висить job. Новий старт його замінить."""
    from web.parser_worker_client import worker_reachable

    for lane in _configured_lanes():
        url = _lane_base_url(lane)
        if not url:
            return lane
        ok, _reason = worker_reachable(url, timeout=4)
        if ok:
            return lane
    return None


def brand_slug(name: str) -> str:
    raw = (name or "").strip() or "unknown"
    slug = re.sub(r"[^\w\-]+", "-", raw, flags=re.UNICODE).strip("-").lower()
    return slug or quote(raw, safe="")


def catalog_brand_names() -> list[str]:
    """Імена брендів з каталогу без seed/mutate SQLite — безпечно для live-poll."""
    names: set[str] = set()
    for item in load_catalog():
        brand = (item.get("brand") or "").strip() or "—"
        names.add(brand)
    return sorted(names, key=str.lower)


def brand_from_slug(slug: str, brands: list[str] | None = None) -> str | None:
    decoded = unquote(slug or "")
    known = brands or catalog_brand_names()
    for name in known:
        if brand_slug(name) == slug or name == decoded or name.lower() == decoded.lower():
            return name
    return decoded if decoded in known else None


def brand_page_info(brand: str) -> dict:
    """Легкий рядок бренду для сторінки деталей — без list_brands і без усіх звітів."""
    name = (brand or "").strip()
    status = load_brand_status().get(name) or {}
    catalog_count = len(catalog_for_brand(name))
    last_at = status.get("last_parsed_at")
    if not last_at:
        header = store.load_report_header(brand_slug(name)) or {}
        last_at = header.get("generated_at")
    disabled = disabled_brand_set()
    return {
        "name": name,
        "slug": brand_slug(name),
        "catalog_count": catalog_count,
        "parsed_count": status.get("total"),
        "last_parsed_at": last_at,
        "state": (status.get("state") or "").strip() or "never",
        "error": status.get("error"),
        "enabled": name.lower() not in disabled,
        "url": f"/parser/brands/{quote(brand_slug(name), safe='')}",
    }


def _brand_key(name: str) -> str:
    text = (name or "").replace("\u00a0", " ").strip().lower()
    return re.sub(r"\s+", " ", text)


def _read_disabled_names() -> list[str]:
    return store.read_disabled_brands()


def default_enabled_sites(all_names: list[str] | None = None) -> list[str]:
    """Усі канали крім заблокованих CF/капчею."""
    if all_names is None:
        _ensure_parser_path()
        from cosmy_parse import SITES  # type: ignore

        all_names = [s.name for s in SITES]
    return [n for n in all_names if n not in DEFAULT_DISABLED_SITES]


def load_settings() -> dict:
    data = store.read_settings()
    out = dict(_DEFAULT_SETTINGS)
    if isinstance(data, dict):
        out.update({k: data[k] for k in _DEFAULT_SETTINGS if k in data and k != "enabled_sites"})
    _ensure_parser_path()
    from cosmy_parse import SITES  # type: ignore

    all_names = [s.name for s in SITES]
    # Немає збереженого списку — усі робочі канали. Порожній список після збереження — усі вимкнені.
    if not isinstance(data, dict) or "enabled_sites" not in data or data.get("enabled_sites") is None:
        out["enabled_sites"] = default_enabled_sites(all_names)
    else:
        saved = data.get("enabled_sites") or []
        if isinstance(saved, str):
            saved = [x.strip() for x in saved.split(",") if x.strip()]
        known = [n for n in saved if n in all_names]
        if saved and not known:
            out["enabled_sites"] = default_enabled_sites(all_names)
        else:
            out["enabled_sites"] = known
    out["disabled_brands"] = _read_disabled_names()
    return out


def disable_blocked_sites(*, persist: bool = True) -> list[str]:
    """Вимкнути DEFAULT_DISABLED_SITES у поточних налаштуваннях. Повертає що саме вимкнули."""
    current = load_settings()
    enabled = list(current.get("enabled_sites") or [])
    removed = [n for n in enabled if n in DEFAULT_DISABLED_SITES]
    if not removed:
        return []
    kept = [n for n in enabled if n not in DEFAULT_DISABLED_SITES]
    if persist:
        save_settings({**{k: current[k] for k in _DEFAULT_SETTINGS if k != "disabled_brands"}, "enabled_sites": kept})
    return removed


def save_settings(payload: dict) -> dict:
    current = load_settings()
    update_sites = False
    for key in _DEFAULT_SETTINGS:
        if key not in payload or key == "disabled_brands":
            continue
        val = payload[key]
        if key == "enabled_sites":
            if isinstance(val, str):
                val = [x.strip() for x in val.split(",") if x.strip()]
            current[key] = [str(x).strip() for x in (val or []) if str(x).strip()]
            update_sites = True
        elif key in ("sku_workers",):
            current[key] = max(1, min(16, int(val)))
        else:
            current[key] = float(val)
    scalars = {
        key: current[key]
        for key in _DEFAULT_SETTINGS
        if key not in ("enabled_sites", "disabled_brands")
    }
    store.write_settings(scalars, current.get("enabled_sites") or [], update_sites=update_sites)
    current["disabled_brands"] = _read_disabled_names()
    return current


def disabled_brand_set() -> set[str]:
    return {_brand_key(b) for b in _read_disabled_names()}


def is_brand_enabled(brand: str) -> bool:
    name = _brand_key(brand)
    if not name:
        return False
    return name not in disabled_brand_set()


def set_brand_enabled(brand: str, enabled: bool) -> dict:
    """Увімкнути/вимкнути бренд у парсингу. Повертає {name, enabled, slug}."""
    name = (brand or "").strip()
    if not name:
        raise ValueError("бренд не вказано")
    # канонічна назва з каталогу
    for item in load_catalog():
        b = (item.get("brand") or "").strip()
        if _brand_key(b) == _brand_key(name):
            name = b
            break

    def _apply(disabled: list[str]) -> list[str]:
        key = _brand_key(name)
        if enabled:
            return [b for b in disabled if _brand_key(b) != key]
        if key not in {_brand_key(b) for b in disabled}:
            disabled.append(name)
        return disabled

    store.mutate_disabled_brands(_apply)
    logger.info("parser brand %s enabled=%s", name, enabled)
    return {"name": name, "enabled": enabled, "slug": brand_slug(name)}


def _split_feed_name(name: str) -> tuple[str, str]:
    """«Укр назва - English Name» → (english, ukrainian)."""
    raw = (name or "").strip()
    if " - " in raw:
        left, right = raw.split(" - ", 1)
        uk, en = left.strip(), right.strip()
        if en:
            return en, uk
    return raw, ""


def _cosmy_product_url(
    product_id: int | None,
    *,
    product_option_value_id: int | None = None,
) -> str | None:
    """Сторінка товару на Cosmy з преселектом варіанту (обʼєм).

    На вітрині JS читає ``product_option_value_id`` і клікає ``[data-ov="…"]``.
    Без параметра відкривається перша опція (часто не той обʼєм, що в моніторингу).
    """
    try:
        pid = int(product_id)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if pid <= 0:
        return None
    url = f"https://cosmy.com.ua/index.php?route=product/product&product_id={pid}"
    try:
        pov = int(product_option_value_id)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        pov = 0
    if pov > 0:
        url += f"&product_option_value_id={pov}"
    return url


def _infer_product_option_value_id(model: str | None) -> int | None:
    """У фіді Cosmy суфікс моделі (04906-2712) часто = product_option_value_id на вітрині."""
    import re

    if not model:
        return None
    match = re.search(r"-(\d{3,8})$", str(model).strip())
    if not match:
        return None
    try:
        return int(match.group(1))
    except ValueError:
        return None


def _catalog_item_product_url(item: dict) -> str | None:
    pov = item.get("product_option_value_id")
    if pov is None:
        pov = _infer_product_option_value_id(item.get("model"))
    return _cosmy_product_url(item.get("product_id"), product_option_value_id=pov)


def _normalize_catalog_items(items: list[dict]) -> list[dict]:
    out: list[dict] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        row = dict(item)
        pov = row.get("product_option_value_id")
        if pov is None:
            pov = _infer_product_option_value_id(row.get("model"))
            if pov is not None:
                row["product_option_value_id"] = pov
        row["product_url"] = _catalog_item_product_url(row)
        out.append(row)
    return out


def _build_parser_query(
    *,
    en_name: str,
    uk_name: str = "",
    volume: str = "",
    model: str | None = None,
) -> str:
    """Латиниця + укр. назва + артикул — щоб UA-магазини знаходили товар без французького ключа."""
    import re

    parts: list[str] = []
    en = (en_name or "").strip()
    uk = (uk_name or "").strip()
    vol = (volume or "").strip()
    if en:
        parts.append(en)
    if uk:
        en_l, uk_l = en.lower(), uk.lower()
        if uk_l not in en_l and en_l not in uk_l:
            parts.append(uk)
    code = (model or "").strip()
    if code and re.fullmatch(r"\d{4,8}(?:-\d{2,8})?", code):
        blob = " ".join(parts).lower()
        if code.lower() not in blob:
            parts.append(code)
    if vol:
        blob = " ".join(parts).lower()
        if vol.lower() not in blob:
            parts.append(vol)
    return " ".join(parts).strip()


def _catalog_row(
    *,
    item_id: int,
    brand: str,
    name: str,
    name_uk: str,
    query: str,
    model: str | None,
    our_price: float | None,
    product_id: int | None = None,
    option_value: str | None = None,
    product_option_value_id: int | None = None,
    image_url: str | None = None,
    stock_qty: int | float | None = None,
    stock_status: str | None = None,
) -> dict:
    pov = product_option_value_id
    row = {
        "id": item_id,
        "product_id": product_id,
        "model": (model or "").strip() or None,
        "brand": brand,
        "name": name,
        "name_uk": name_uk or None,
        "query": query,
        "our_price": our_price,
        "option_value": option_value,
        "product_option_value_id": pov,
        "image_url": image_url,
        "product_url": _cosmy_product_url(product_id, product_option_value_id=pov),
        "stock_qty": stock_qty,
        "stock_status": stock_status or None,
    }
    row["supplier_out"] = supplier_out_of_stock(row)
    return row


PARSE_SKIP_OOS = "out_of_stock"
PARSE_SKIP_OOS_LABEL = "не парсився — немає в наявності"

# Та сама логіка, що в catalog_report, але без імпорту парсера:
# сторінка брендів не повинна тягнути cosmy_parse.
_SELLABLE_LEAD_TIME_RE = re.compile(
    r"(?:\d+\s*[-–—]\s*\d+\s*дн)|(?:\b\d+\s*дн)|(?:\d+\s*[-–—]\s*\d+\s*day)|(?:\b\d+\s*days?\b)",
    re.I,
)


def _stock_status_unavailable(status: str) -> bool:
    s = (status or "").strip().lower()
    return (
        "немає в наявності" in s
        or "немає у наявності" in s
        or "нет в наличии" in s
        or "out of stock" in s
    )


def _stock_status_sellable(status: str) -> bool:
    s = (status or "").strip().lower()
    if not s or _stock_status_unavailable(s):
        return False
    if "в наявності" in s or "у наявності" in s or "in stock" in s:
        return True
    return bool(_SELLABLE_LEAD_TIME_RE.search(s))


def _row_out_of_stock(row: dict) -> bool:
    status = str(row.get("stock_status") or "")
    if _stock_status_sellable(status):
        return False
    if _stock_status_unavailable(status):
        return True
    qty = row.get("stock_qty")
    if qty is not None and qty != "":
        try:
            if float(qty) <= 0:
                return True
        except (TypeError, ValueError):
            pass
    return False


def supplier_out_of_stock(row: dict | None) -> bool:
    """Справді немає в Cosmy: «немає в наявності» або qty ≤ 0 без lead-time статусу.

    «1-3 дні» / «в наявності» рахуємо в наявності (парсимо), навіть якщо qty=0.
    Живі поля фіда важливіші за старий parse_skipped.
    """
    if not isinstance(row, dict):
        return False
    status = str(row.get("stock_status") or "").strip()
    qty = row.get("stock_qty")
    has_stock_signal = bool(status) or (qty is not None and qty != "")
    if has_stock_signal:
        return _row_out_of_stock(row)
    return row.get("parse_skipped") == PARSE_SKIP_OOS


def apply_supplier_oos_skip(row: dict) -> dict:
    """Маркер: не парсили через відсутність у нашому залишку (фід / Діловод)."""
    if not isinstance(row, dict):
        return row
    row["supplier_out"] = True
    row["parse_skipped"] = PARSE_SKIP_OOS
    row["found"] = 0
    row["found_label"] = PARSE_SKIP_OOS_LABEL
    row["shops_with_brand"] = 0
    row["position"] = "немає в наявності"
    row["advice"] = "Парсинг пропущено: немає в нашому залишку (фід / Діловод)"
    row["diff_min_pct"] = None
    row["diff_min_uah"] = None
    row["diff_median_pct"] = None
    row["market_min"] = None
    row["market_median"] = None
    row["market_max"] = None
    row["min_site"] = None
    row["min_url"] = None
    row["shops"] = {}
    row["unfinished"] = False
    row["partial"] = False
    row["from_report"] = True
    return row


async def load_catalog_from_feed() -> list[dict]:
    """Каталог для парсера = товари з Cosmy XML-фіда (та сама БД, що й «Товари»)."""
    from sqlalchemy import select
    from sqlalchemy.orm import selectinload

    from bot.database.products_engine import AsyncProductsSessionLocal
    from bot.database.products_models import Product

    rows: list[dict] = []
    async with AsyncProductsSessionLocal() as session:
        result = await session.execute(
            select(Product)
            .options(selectinload(Product.options), selectinload(Product.brand))
            .order_by(Product.brand_name, Product.name, Product.product_id)
        )
        products = result.scalars().all()

    for product in products:
        brand = (product.brand_name or "").strip()
        if not brand and product.brand is not None:
            brand = (product.brand.name or "").strip()
        brand = brand or "—"
        en_name, uk_name = _split_feed_name(product.name or "")
        options = list(product.options or [])
        use_options = bool(product.has_options and options)

        if use_options:
            for opt in options:
                price = opt.selling_price_catalog or opt.selling_price_order or product.selling_price_catalog
                if price is not None:
                    try:
                        price = float(price)
                    except (TypeError, ValueError):
                        price = None
                vol = (opt.option_value_name or "").strip()
                model = opt.option_model or product.model or product.model_internal
                query = _build_parser_query(
                    en_name=en_name,
                    uk_name=uk_name,
                    volume=vol,
                    model=model,
                )
                pov = opt.product_option_value_id
                item_id = (_OPTION_ID_OFFSET + int(pov)) if pov is not None else (_OPTION_ID_OFFSET + int(opt.id))
                rows.append(
                    _catalog_row(
                        item_id=item_id,
                        brand=brand,
                        name=en_name,
                        name_uk=uk_name,
                        query=query,
                        model=model,
                        our_price=price,
                        product_id=product.product_id,
                        option_value=vol or None,
                        product_option_value_id=opt.product_option_value_id,
                        image_url=opt.option_image_url or product.image_url,
                        stock_qty=opt.stock_qty if opt.stock_qty is not None else product.stock_qty,
                        stock_status=opt.stock_status or product.stock_status,
                    )
                )
            continue

        price = product.selling_price_catalog or product.selling_price_order
        if price is not None:
            try:
                price = float(price)
            except (TypeError, ValueError):
                price = None
        model = product.model or product.model_internal or product.sku
        en = en_name or (product.name or "").strip()
        rows.append(
            _catalog_row(
                item_id=int(product.product_id),
                brand=brand,
                name=en,
                name_uk=uk_name,
                query=_build_parser_query(en_name=en, uk_name=uk_name, model=model),
                model=model,
                our_price=price,
                product_id=product.product_id,
                image_url=product.image_url,
                stock_qty=product.stock_qty,
                stock_status=product.stock_status,
            )
        )
    return rows


def _run_coro_sync(coro):
    """Запуск async з sync-контексту (фоновий потік парсера / sync helpers)."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    return _ASYNC_POOL.submit(asyncio.run, coro).result()


def load_catalog(*, force: bool = False) -> list[dict]:
    """Каталог моніторингу з фіда Cosmy; fallback на локальний catalog.json."""
    now = time.monotonic()
    cached = _CATALOG_CACHE.get("items")
    if (
        not force
        and cached is not None
        and (now - float(_CATALOG_CACHE.get("at") or 0)) < _CATALOG_CACHE_TTL
    ):
        return list(cached)

    # На мікросервісі без products DB — лише синхронізований каталог у SQLite.
    if os.getenv("PARSER_CATALOG_SQLITE_ONLY", "").strip().lower() in ("1", "true", "yes", "on"):
        data = store.load_catalog_products()
        fallback = _normalize_catalog_items(data if isinstance(data, list) else [])
        _CATALOG_CACHE["items"] = fallback
        _CATALOG_CACHE["at"] = now
        return list(fallback)

    try:
        items = _run_coro_sync(load_catalog_from_feed())
        if items:
            normalized = _normalize_catalog_items(items)
            _CATALOG_CACHE["items"] = normalized
            _CATALOG_CACHE["at"] = now
            return list(normalized)
    except Exception:
        logger.exception("Failed to load parser catalog from products feed DB")

    data = store.load_catalog_products()
    fallback = _normalize_catalog_items(data if isinstance(data, list) else [])
    _CATALOG_CACHE["items"] = fallback
    _CATALOG_CACHE["at"] = now
    return list(fallback)


def replace_catalog(products: list[dict]) -> dict:
    """Повна заміна каталогу (для синхронізації з веб-сервера на мікросервіс)."""
    rows = _normalize_catalog_items([p for p in (products or []) if isinstance(p, dict)])
    store.save_catalog_products(rows)
    _CATALOG_CACHE["items"] = list(rows)
    _CATALOG_CACHE["at"] = time.monotonic()
    _invalidate_read_caches()
    return {"ok": True, "count": len(rows)}


def get_report_excel(brand: str | None = None) -> tuple[bytes | None, str]:
    """Байти Excel + імʼя файлу. (None, msg) якщо звіту немає."""
    if brand:
        brand_name = brand_from_slug(brand) or brand
        xlsx = ensure_brand_excel(brand_name)
        if xlsx is None or not Path(xlsx).is_file():
            return None, "Звіт цього бренду ще не зібрано"
        return Path(xlsx).read_bytes(), f"cosmy-price-{brand_slug(brand_name)}.xlsx"
    if not REPORT_XLSX.exists():
        return None, "Звіт ще не згенеровано"
    return REPORT_XLSX.read_bytes(), "cosmy-price-report.xlsx"


def catalog_for_brand(brand: str) -> list[dict]:
    brand_l = (brand or "").strip().lower()
    return [p for p in load_catalog() if (p.get("brand") or "").strip().lower() == brand_l]


def merge_brand_rows(brand: str, report: dict | None) -> list[dict]:
    """Усі товари бренду з фіда + дані останнього парсингу (якщо є)."""
    catalog = catalog_for_brand(brand)
    report_rows = (report or {}).get("rows") or []
    by_id: dict[Any, dict] = {}
    by_model: dict[str, dict] = {}
    by_query: dict[str, dict] = {}
    for row in report_rows:
        if row.get("id") is not None:
            by_id[row["id"]] = row
        model = (row.get("model") or "").strip()
        if model:
            by_model.setdefault(model, row)
        q = (row.get("query") or row.get("name") or "").strip().lower()
        if q:
            by_query.setdefault(q, row)

    try:
        _ensure_parser_path()
        from catalog_report import disambiguate_shared_cards  # type: ignore

        disambiguate_shared_cards([r for r in report_rows if isinstance(r, dict)])
    except Exception:
        logger.exception("Size disambiguation failed for brand %s", brand)

    merged: list[dict] = []
    seen_report_ids: set[Any] = set()
    for item in catalog:
        match = by_id.get(item.get("id"))
        if not match:
            model = (item.get("model") or "").strip()
            if model:
                match = by_model.get(model)
        if not match:
            q = (item.get("query") or item.get("name") or "").strip().lower()
            if q:
                match = by_query.get(q)
        if match:
            seen_report_ids.add(match.get("id"))
            row = dict(match)
            row.setdefault("brand", brand)
            row["name"] = row.get("name") or item.get("name")
            row["name_uk"] = row.get("name_uk") or item.get("name_uk")
            row["model"] = row.get("model") or item.get("model")
            row["our_price"] = row.get("our_price") if row.get("our_price") is not None else item.get("our_price")
            row["option_value"] = item.get("option_value") or row.get("option_value")
            row["image_url"] = item.get("image_url") or row.get("image_url")
            row["product_url"] = _catalog_item_product_url({**row, **item})
            row["product_id"] = item.get("product_id") or row.get("product_id")
            row["stock_qty"] = item.get("stock_qty")
            row["stock_status"] = item.get("stock_status")
            row["supplier_out"] = supplier_out_of_stock(item)
            row["from_report"] = True
            if row["supplier_out"]:
                apply_supplier_oos_skip(row)
            else:
                row.pop("parse_skipped", None)
                mark_row_coverage_state(row)
            merged.append(row)
        else:
            stub = {
                **item,
                "shops": {},
                "found": 0,
                "found_label": "ще не парсився",
                "position": None,
                "advice": "Запустіть моніторинг бренду, щоб порівняти ціни",
                "diff_min_pct": None,
                "market_min": None,
                "from_report": False,
            }
            if supplier_out_of_stock(item):
                apply_supplier_oos_skip(stub)
            merged.append(stub)

    # рядки зі старого звіту, яких уже немає у фіді
    for row in report_rows:
        if row.get("id") in seen_report_ids:
            continue
        extra = dict(row)
        extra["from_report"] = True
        extra["orphan"] = True
        merged.append(extra)

    merged.sort(
        key=lambda r: (
            0 if r.get("from_report") and r.get("diff_min_pct") is not None else 1,
            float(r.get("diff_min_pct") or 0) if r.get("diff_min_pct") is not None else 0,
            (r.get("name") or r.get("query") or "").lower(),
        )
    )
    return merged


def load_history() -> list[dict]:
    return store.load_history()


def get_history_item(item_id: str) -> dict | None:
    for item in load_history():
        if item.get("id") == item_id:
            return item
    return None


def save_history(items: list) -> None:
    store.save_history(list(items), limit=MAX_HISTORY)


def append_history(record: dict) -> list[dict]:
    """Додає запис під транзакцією — паралельні пошуки не затирають одне одного."""
    return store.append_history(record, limit=MAX_HISTORY)


def history_preview(item: dict) -> dict:
    return {
        "id": item.get("id"),
        "query": item.get("query"),
        "our_price": item.get("our_price"),
        "created_at": item.get("created_at"),
        "found": item.get("found"),
        "market_avg": item.get("market_avg"),
        "market_min": item.get("market_min"),
        "market_max": item.get("market_max"),
        "position": item.get("position"),
    }


def site_names() -> list[str]:
    _ensure_parser_path()
    from cosmy_parse import SITES  # type: ignore

    return [s.name for s in SITES]


def site_meta() -> list[dict]:
    _ensure_parser_path()
    from catalog_report import SITE_KINDS  # type: ignore
    from cosmy_parse import SITES  # type: ignore

    settings = load_settings()
    enabled = set(settings.get("enabled_sites") or [])
    return [
        {
            "name": s.name,
            "kind": getattr(s, "kind", ""),
            "kind_label": SITE_KINDS.get(getattr(s, "kind", ""), getattr(s, "kind", "")),
            "base_url": getattr(s, "base_url", ""),
            "enabled": s.name in enabled,
            "default_off": s.name in DEFAULT_DISABLED_SITES,
            "block_hint": SITE_BLOCK_HINTS.get(s.name, ""),
        }
        for s in SITES
    ]


def load_brand_status() -> dict:
    return store.load_brand_status()


def _invalidate_read_caches() -> None:
    _STATS_CACHE["at"] = 0.0
    _BRANDS_CACHE["at"] = 0.0
    _LOG_COUNT_CACHE["at"] = 0.0


def _update_brand_status(brand: str, **fields: Any) -> None:
    def _apply(status: dict) -> None:
        row = dict(status.get(brand) or {})
        row.update(fields)
        row["brand"] = brand
        status[brand] = row

    store.mutate_brand_status(_apply)
    _invalidate_read_caches()


def _fail_brand_status(brand: str, error: str) -> None:
    """Помилка прогону лише якщо бренд уже мав звіт; інакше лишається «ще не парсився»."""
    name = (brand or "").strip()
    if not name:
        return
    rep = _reports_stats_by_brand().get(name) or {}
    st = load_brand_status().get(name) or {}
    parsed = int(rep.get("parsed_count") or st.get("total") or 0)
    if _brand_ever_parsed(st, rep, parsed_count=parsed):
        _update_brand_status(name, state="error", error=error)
    else:
        _update_brand_status(name, state="never", error=None)


_LAST_BRAND_SEED_AT = 0.0
_BRAND_SEED_TTL = 300.0  # не частіше раз на 5 хв з list_brands / live


def _brand_ever_parsed(st: dict, rep: dict, *, parsed_count: int) -> bool:
    """Чи є збережений звіт або минулий успішний прогін (не лише запис про fail)."""
    if int(parsed_count or 0) > 0:
        return True
    if (rep.get("last_parsed_at") or "").strip():
        return True
    if (st.get("state") or "").strip() == "done":
        return True
    last = (st.get("last_parsed_at") or "").strip()
    if last:
        return True
    return False


def _effective_brand_state(
    st: dict,
    rep: dict,
    *,
    catalog_count: int,
    parsed_count: int,
) -> str:
    """UI-стан: без звіту — «ще не парсився», не «помилка»."""
    state = (st.get("state") or "").strip() or "never"
    if state == "error" and not _brand_ever_parsed(st, rep, parsed_count=parsed_count):
        return "never"
    if state != "error":
        return state
    rep_at = (rep.get("last_parsed_at") or "").strip()
    st_at = (st.get("last_parsed_at") or "").strip()
    if rep_at and (not st_at or rep_at >= st_at):
        return "done"
    if catalog_count and parsed_count >= catalog_count:
        return "done"
    return "error"


def _brand_row_from_report(
    rep: dict,
    *,
    catalog_count: int,
    parsed_count: int,
) -> dict:
    """Поля brand_status після успішного звіту або reconcile."""
    last_at = (rep.get("last_parsed_at") or "").strip()
    total = int(parsed_count or rep.get("parsed_count") or 0)
    return {
        "state": "done",
        "error": None,
        "last_parsed_at": last_at or None,
        "total": total or None,
        "source": "reconciled",
    }


def _reconcile_brand_status(
    report_index: dict[str, dict],
    catalog_counts: dict[str, int],
    *,
    brands: list[str] | None = None,
    job_error: str | None = None,
    check_partial: bool = False,
) -> None:
    """Скидає залиплі running/error, якщо у SQLite уже є звіт або job не активний.

    Partial з повним load_brand_report тут не чіпаємо: під час прогону 134 хвости
    вантажили ~530 тис. магазинів і сторінка бренду чекала десятки секунд.
    """
    running_brands = {
        (job.get("brand") or "").strip().lower()
        for job in _running_parser_jobs()
        if (job.get("brand") or "").strip()
    }
    targets = brands if brands is not None else list(catalog_counts.keys())

    def _apply(status: dict) -> None:
        for brand in targets:
            count = int(catalog_counts.get(brand) or 0)
            st = dict(status.get(brand) or {})
            prev_state = (st.get("state") or "").strip()
            if prev_state not in ("running", "error", "partial"):
                continue
            if prev_state == "partial" and not check_partial:
                continue
            rep = report_index.get(brand) or {}
            parsed = int(rep.get("parsed_count") or st.get("total") or 0)
            brand_l = brand.strip().lower()
            if prev_state == "running" and brand_l in running_brands:
                continue
            # «хвіст у черзі»: зняти, якщо покриття вже зібране; інакше лишити.
            if prev_state == "partial" and brand_l not in running_brands:
                try:
                    saved = load_brand_report(brand)
                except Exception:
                    saved = None
                has_gaps = report_has_coverage_gaps(saved)
                if not has_gaps and not brand_still_has_unfinished(
                    brand, catalog_for_brand(brand), saved
                ):
                    st.update(_brand_row_from_report(rep, catalog_count=count, parsed_count=parsed))
                    st["brand"] = brand
                    status[brand] = st
                continue
            if prev_state not in ("running", "error"):
                continue
            eff = _effective_brand_state(
                st, rep, catalog_count=count, parsed_count=parsed
            )
            gaps = False
            # Список брендів не вантажить повний звіт. Хвіст перевіряємо після job.
            if check_partial:
                try:
                    saved = load_brand_report(brand)
                except Exception:
                    saved = None
                if saved:
                    gaps = (
                        report_has_coverage_gaps(saved)
                        or brand_still_has_unfinished(brand, catalog_for_brand(brand), saved)
                    )
            if gaps:
                st.update(
                    state="partial",
                    error=None,
                    source="coverage_sync",
                    last_parsed_at=(saved or {}).get("generated_at") or st.get("last_parsed_at"),
                    total=(saved or {}).get("catalog_total") or st.get("total") or count or None,
                )
            elif eff == "done" or rep.get("last_parsed_at"):
                st.update(_brand_row_from_report(rep, catalog_count=count, parsed_count=parsed))
            elif prev_state == "running":
                if _brand_ever_parsed(st, rep, parsed_count=parsed):
                    st.update(
                        state="error",
                        error=job_error or st.get("error") or "прогін перервано",
                    )
                else:
                    st.update(state="never", error=None)
            elif prev_state == "error":
                if not _brand_ever_parsed(st, rep, parsed_count=parsed):
                    st.update(state="never", error=None)
                else:
                    continue
            else:
                continue
            st["brand"] = brand
            status[brand] = st

    try:
        store.mutate_brand_status(_apply)
    except sqlite3.OperationalError as exc:
        if "locked" in str(exc).lower():
            logger.warning("Skip brand status reconcile: database is locked")
            return
        raise


def _seed_brand_status_from_report(report: dict | None = None, *, force: bool = False) -> None:
    """Підсів статусів з full-звіту. На read-шляхах — throttled, щоб не лочити SQLite."""
    global _LAST_BRAND_SEED_AT
    explicit = report is not None
    if not explicit and not force and time.time() - _LAST_BRAND_SEED_AT < _BRAND_SEED_TTL:
        return
    report = report if explicit else store.load_report(store.FULL_SCOPE)
    if not isinstance(report, dict):
        return
    generated = report.get("generated_at")
    rows = report.get("rows") or []
    if not generated or not rows:
        return
    by_brand: dict[str, list] = {}
    for row in rows:
        brand = (row.get("brand") or "").strip() or "—"
        by_brand.setdefault(brand, []).append(row)

    changed = False

    def _apply(status: dict) -> None:
        nonlocal changed
        for brand, brand_rows in by_brand.items():
            prev = status.get(brand) or {}
            if prev.get("state") == "running":
                continue
            prev_at = (prev.get("last_parsed_at") or "").strip()
            if prev.get("state") == "done" and prev_at and generated and prev_at >= generated:
                continue
            if prev.get("state") == "error" and prev_at and generated and prev_at > generated:
                continue
            status[brand] = {
                "brand": brand,
                "last_parsed_at": generated,
                "total": len(brand_rows),
                "state": "done",
                "source": "full_report",
                "error": None,
            }
            changed = True

    try:
        store.mutate_brand_status(_apply)
    except sqlite3.OperationalError as exc:
        # Під час активного парсингу write-lock — пропускаємо seed, не валимо live API.
        if "locked" in str(exc).lower():
            logger.warning("Skip brand status seed: database is locked")
            return
        raise
    _LAST_BRAND_SEED_AT = time.time()


def compute_price_stats(rows: list[dict] | None) -> dict:
    """Загальна статистика цін по рядках звіту / merged-таблиці бренду."""
    rows = rows or []
    oos_skipped = sum(1 for r in rows if supplier_out_of_stock(r))
    active = [r for r in rows if not supplier_out_of_stock(r)]
    parsed = [
        r
        for r in active
        if r.get("from_report")
        or r.get("shops")
        or r.get("diff_min_pct") is not None
        or (isinstance(r.get("found"), int) and r.get("found") > 0)
    ]
    # якщо це чистий звіт без from_report — усі активні рядки зпаршені
    if not parsed and active and any(r.get("position") or r.get("diff_min_pct") is not None for r in active):
        parsed = list(active)
    priced = list(parsed)

    diffs: list[float] = []
    for r in priced:
        v = r.get("diff_min_pct")
        if v is None:
            continue
        try:
            diffs.append(float(v))
        except (TypeError, ValueError):
            continue

    cheaper = sum(1 for d in diffs if d < -0.5)  # ми дешевші за мін. ринку
    at_min = sum(1 for d in diffs if -0.5 <= d <= 3)
    dearer = sum(1 for d in diffs if d > 3)
    no_market = len(priced) - len(diffs)

    positions: dict[str, int] = {}
    for r in priced:
        pos = (r.get("position") or "").strip()
        if pos:
            positions[pos] = positions.get(pos, 0) + 1

    avg_diff = round(sum(diffs) / len(diffs), 1) if diffs else None
    med_diff = None
    if diffs:
        s = sorted(diffs)
        mid = len(s) // 2
        med_diff = round(s[mid] if len(s) % 2 else (s[mid - 1] + s[mid]) / 2, 1)

    return {
        "parsed": len(parsed),
        "oos_skipped": oos_skipped,
        "with_diff": len(diffs),
        "avg_diff_min_pct": avg_diff,
        "median_diff_min_pct": med_diff,
        "cheaper_count": cheaper,
        "at_market_count": at_min,
        "dearer_count": dearer,
        "no_market_count": no_market,
        "positions": positions,
        "best_count": positions.get("дешевше за всіх", 0),
        "min_level_count": positions.get("на рівні мінімуму", 0),
        "in_market_count": positions.get("в ринку", 0),
        "overpriced_count": positions.get("дорожче за ринок", 0),
    }


def _reports_stats_by_brand() -> dict[str, dict]:
    """Бренд → лічильники зі звітів. Без завантаження магазинів."""
    now = time.monotonic()
    cached = _STATS_CACHE.get("index")
    if cached is not None and (now - float(_STATS_CACHE.get("at") or 0)) < _READ_CACHE_TTL:
        return cached

    grouped: dict[str, dict] = {}
    for row in store.load_report_stat_rows():
        scope = str(row.get("scope") or "")
        bucket = grouped.setdefault(
            scope,
            {"generated_at": row.get("generated_at"), "report_brand": row.get("report_brand"), "rows": []},
        )
        brand = (row.get("brand") or row.get("report_brand") or "").strip() or "—"
        bucket["rows"].append(
            {
                "brand": brand,
                "diff_min_pct": row.get("diff_min_pct"),
                "position": row.get("position"),
                "found": row.get("found"),
                "from_report": True,
            }
        )

    index: dict[str, dict] = {}

    def _ingest(brand: str, rows: list, generated_at: str | None) -> None:
        brand = (brand or "").strip() or "—"
        stats = compute_price_stats(rows)
        prev = index.get(brand)
        if prev and prev.get("last_parsed_at") and generated_at and prev["last_parsed_at"] >= generated_at:
            return
        index[brand] = {
            "parsed_count": stats["parsed"] or len(rows),
            "last_parsed_at": generated_at,
            "stats": stats,
        }

    full_later: list[tuple] = []
    for scope, bucket in grouped.items():
        rows = bucket["rows"]
        if not rows:
            continue
        generated = bucket.get("generated_at")
        if scope == store.FULL_SCOPE:
            by_brand: dict[str, list] = {}
            for row in rows:
                by_brand.setdefault(row["brand"], []).append(row)
            for brand, brand_rows in by_brand.items():
                full_later.append((generated, brand, brand_rows))
            continue
        brand = next((r.get("brand") for r in rows if r.get("brand")), None) or bucket.get("report_brand") or "—"
        _ingest(str(brand), rows, generated)
    for generated, brand, brand_rows in full_later:
        _ingest(brand, brand_rows, generated)

    _STATS_CACHE["index"] = index
    _STATS_CACHE["at"] = now
    return index


def list_brands() -> list[dict]:
    now = time.monotonic()
    cached = _BRANDS_CACHE.get("items")
    if cached is not None and (now - float(_BRANDS_CACHE.get("at") or 0)) < _READ_CACHE_TTL:
        return list(cached)

    catalog = load_catalog()
    counts: dict[str, int] = {}
    for item in catalog:
        brand = (item.get("brand") or "").strip() or "—"
        counts[brand] = counts.get(brand, 0) + 1
    report_index = _reports_stats_by_brand()
    status = load_brand_status()
    # Лише залиплі running/error. Partial і повні звіти — після job / у ротації,
    # інакше під час прогону кожен список брендів вантажить усі хвости.
    if any((row.get("state") or "") in ("running", "error") for row in status.values()):
        _reconcile_brand_status(report_index, counts, check_partial=False)
        status = load_brand_status()
    disabled = disabled_brand_set()
    out = []
    for brand, total in sorted(counts.items(), key=lambda x: x[0].lower()):
        st = status.get(brand) or {}
        rep = report_index.get(brand) or {}
        enabled = brand.lower() not in disabled
        parsed_count = rep.get("parsed_count")
        if parsed_count is None:
            parsed_count = st.get("total")
        last_at = rep.get("last_parsed_at") or st.get("last_parsed_at")
        parsed_n = int(parsed_count or 0)
        state = _effective_brand_state(
            st,
            rep,
            catalog_count=total,
            parsed_count=parsed_n,
        )
        if state == "never" and last_at:
            state = "done"
        out.append(
            {
                "name": brand,
                "slug": brand_slug(brand),
                "catalog_count": total,
                "parsed_count": parsed_n,
                "last_parsed_at": last_at,
                "state": state,
                "error": st.get("error") if state == "error" else None,
                "enabled": enabled,
                "stats": rep.get("stats") or {},
                "url": f"/parser/brands/{quote(brand_slug(brand), safe='')}",
            }
        )
    _BRANDS_CACHE["items"] = out
    _BRANDS_CACHE["at"] = now
    return list(out)


def recent_log_error_count(limit: int = 120) -> int:
    now = time.monotonic()
    cached = _LOG_COUNT_CACHE.get("n")
    if cached is not None and (now - float(_LOG_COUNT_CACHE.get("at") or 0)) < _READ_CACHE_TTL:
        return int(cached)
    try:
        n = store.count_recent_error_events(limit)
    except Exception:
        logger.exception("Failed to count parser log errors")
        n = 0
    _LOG_COUNT_CACHE["n"] = n
    _LOG_COUNT_CACHE["at"] = now
    return n


def brand_report_paths(brand: str) -> tuple[Path, Path]:
    slug = brand_slug(brand)
    folder = BRANDS_DIR / slug
    return folder / "report.json", folder / "report.xlsx"


def ensure_brand_excel(brand: str) -> Path | None:
    """Файл Excel одного бренду. Якщо його ще немає — збирає зі збереженого звіту."""
    _slug_path, xlsx_path = brand_report_paths(brand)
    report = load_brand_report(brand)
    if not report or not report.get("rows"):
        return xlsx_path if xlsx_path.is_file() else None
    saved_at = float(report.get("_saved_at") or 0)
    if xlsx_path.is_file() and xlsx_path.stat().st_mtime >= saved_at:
        return xlsx_path
    _ensure_parser_path()
    from catalog_report import write_excel  # type: ignore

    xlsx_path.parent.mkdir(parents=True, exist_ok=True)
    write_excel(report, xlsx_path)
    return xlsx_path


# Одна хвиля бренду. job не віддає слот іншому бренду, поки SKU не зібрані:
# хвиля → пауза для магазинів → наступна хвиля того самого бренду.
BRAND_CHUNK_SIZE = 80
BRAND_WAVE_PAUSE_SEC = 3.0
BRAND_JOB_BUDGET_SEC = 100 * 60
_DEAD_SHOP_STATUSES = frozenset({"unavailable", "error"})
_UNANSWERED_REASON_BITS = ("завис", "пропущено", "не відповів", "повільно")


def _shop_unanswered(info: dict) -> bool:
    status = str(info.get("status") or "")
    if status in _DEAD_SHOP_STATUSES:
        return True
    reason = str(info.get("reason") or "")
    return any(bit in reason for bit in _UNANSWERED_REASON_BITS)


# Скільки живих проходів даємо зірваним магазинам, перш ніж закрити товар і йти далі.
PARSE_ATTEMPTS = 2


def row_has_unanswered_shop(row: dict) -> bool:
    shops = row.get("shops") if isinstance(row, dict) else None
    if not isinstance(shops, dict):
        return False
    return any(_shop_unanswered(info) for info in shops.values() if isinstance(info, dict))


def row_has_skipped_shop(row: dict) -> bool:
    """Дедлайн, зависання або «сайт не відповів» — магазин ще треба добрати."""
    return row_has_unanswered_shop(row)


def _shop_unasked(info: dict) -> bool:
    """Запит до магазину обірвали, перш ніж він встиг відповісти."""
    reason = str(info.get("reason") or "")
    if "занадто повільно" in reason:
        return False
    if "не відповів за" in reason or "завис" in reason:
        return True
    return reason.strip() == "не відповів"


def row_has_unasked_shop(row: dict | None) -> bool:
    shops = row.get("shops") if isinstance(row, dict) else None
    if not isinstance(shops, dict):
        return False
    return any(_shop_unasked(info) for info in shops.values() if isinstance(info, dict))


def _shop_deadline_cut(info: dict) -> bool:
    return "не відповів за" in str(info.get("reason") or "")


def row_was_deadline_cut(row: dict) -> bool:
    """Немає збігу, а ціни обрізані дедлайном товару. Такий прохід ще не зібраний.

    no_brand лишається поруч: це лише перевірка бренду, не пошук ціни.
    """
    shops = row.get("shops") if isinstance(row, dict) else None
    if not isinstance(shops, dict) or not shops:
        return False
    saw_deadline = False
    for info in shops.values():
        if not isinstance(info, dict):
            return False
        if _shop_has_saved_hit(info):
            return False
        status = str(info.get("status") or "")
        if status == "no_brand":
            continue
        if status == "not_found":
            return False
        if _shop_deadline_cut(info):
            saw_deadline = True
            continue
        return False
    return saw_deadline


def note_search_attempt(row: dict) -> None:
    """Живий прохід, де магазин мовчав / обрізало дедлайном — рахуємо спробу.

    Після PARSE_ATTEMPTS UI більше не показує «ще не парсилось»; catchup повернеться
    за CATCHUP_DAYS, а не крутитиме той самий хвіст безкінечно.
    """
    if not isinstance(row, dict):
        return
    if not (
        row_has_unanswered_shop(row)
        or row_was_deadline_cut(row)
        or row_has_unasked_shop(row)
    ):
        return
    try:
        attempts = int(row.get("attempts") or 0)
    except (TypeError, ValueError):
        attempts = 0
    row["attempts"] = attempts + 1
    if row["attempts"] >= PARSE_ATTEMPTS and not row.get("parsed_at"):
        # Фіксуємо день проходу, щоб age-catchup не бачив рядок як «ніколи».
        row["parsed_at"] = _kyiv_now().isoformat(timespec="seconds")


def row_shop_coverage_failed(row: dict) -> bool:
    """Магазин не відповів — товар ще в черзі, але не довше ніж PARSE_ATTEMPTS проходів."""
    if not isinstance(row, dict) or not row.get("shops"):
        return False
    if not (
        row_has_unanswered_shop(row)
        or row_was_deadline_cut(row)
        or row_has_unasked_shop(row)
    ):
        return False
    try:
        attempts = int(row.get("attempts") or 0)
    except (TypeError, ValueError):
        attempts = 0
    return attempts < PARSE_ATTEMPTS


_SAVED_HIT_STATUSES = frozenset({"match", "other_volume", "low_match", "odd_price", "out_of_stock"})
_MISS_STATUSES = frozenset({"not_found", "unavailable", "error", "timeout"})


def _shop_has_saved_hit(info: dict | None) -> bool:
    if not isinstance(info, dict):
        return False
    if str(info.get("status") or "") not in _SAVED_HIT_STATUSES:
        return False
    return info.get("price") is not None or bool(info.get("url"))


_REAL_ANSWER_STATUSES = frozenset({"not_found", "no_brand"})


def row_has_real_answer(row: dict | None) -> bool:
    """Збіг, not_found або no_brand. Стіна пропусків відповіддю не є."""
    shops = row.get("shops") if isinstance(row, dict) else None
    if not isinstance(shops, dict):
        return False
    for info in shops.values():
        if not isinstance(info, dict):
            continue
        if _shop_has_saved_hit(info):
            return True
        if str(info.get("status") or "") in _REAL_ANSWER_STATUSES:
            return True
    return False


def _shop_pass_incomplete(info: dict | None) -> bool:
    if not isinstance(info, dict):
        return True
    status = str(info.get("status") or "")
    if status in ("match", "low_match", "other_volume", "odd_price", "out_of_stock", "not_found"):
        return False
    reason = str(info.get("reason") or "")
    if status in ("unavailable", "error", "timeout", ""):
        return True
    return "завис" in reason or "не відповів" in reason or "старті бренду" in reason


def _row_pass_incomplete(row: dict | None) -> bool:
    if not isinstance(row, dict):
        return False
    if row_brand_absent_coverage_thin(row):
        return True
    shops = row.get("shops")
    if not isinstance(shops, dict) or not shops:
        return True
    unanswered = sum(1 for info in shops.values() if _shop_pass_incomplete(info if isinstance(info, dict) else None))
    return unanswered >= 8


def _recount_kept_matches(row: dict) -> None:
    shops = row.get("shops") or {}
    matched = [
        info for info in shops.values()
        if isinstance(info, dict) and info.get("status") == "match" and info.get("price") is not None
    ]
    prices = sorted(float(info["price"]) for info in matched)
    carrying = [info for info in shops.values() if isinstance(info, dict) and info.get("status") != "no_brand"]
    row["found"] = len(prices)
    row["shops_with_brand"] = len(carrying)
    row["found_label"] = f"{len(prices)} з {len(carrying) or len(shops)}"
    if not prices:
        row["market_min"] = row["market_median"] = row["market_avg"] = row["market_max"] = None
        row["min_site"] = row["min_url"] = None
        return
    min_info = min(matched, key=lambda info: float(info["price"]))
    row["market_min"] = prices[0]
    row["min_site"] = next(site for site, info in shops.items() if info is min_info)
    row["min_url"] = min_info.get("url")
    row["market_max"] = prices[-1]


def retain_previous_shop_hits(row: dict, prev: dict | None, *, parsed_at: str | None = None) -> bool:
    """Обірваний прохід не затирає ціну, яку магазин минулого разу вже віддав.

    Свіже «не знайдено» лишається: магазин відповів, старої картки більше немає.
    """
    del parsed_at
    if not isinstance(row, dict) or not isinstance(prev, dict):
        return False
    if not _row_pass_incomplete(row):
        return False
    prev_shops = prev.get("shops")
    shops = row.get("shops")
    if not isinstance(prev_shops, dict) or not isinstance(shops, dict):
        return False
    kept = False
    saved = {"match", "low_match", "other_volume", "odd_price", "out_of_stock"}
    for site, old in prev_shops.items():
        if not isinstance(old, dict) or str(old.get("status") or "") not in saved:
            continue
        current = shops.get(site)
        if isinstance(current, dict) and not _shop_pass_incomplete(current):
            continue
        restored = dict(old)
        restored["kept"] = True
        shops[site] = restored
        kept = True
    if kept:
        row["shops"] = shops
        _recount_kept_matches(row)
    return kept


def row_brand_absent_coverage_thin(row: dict | None) -> bool:
    """Кілька no_brand і жодного магазину з брендом — обхід зірвався, це не «бренду немає»."""
    if not isinstance(row, dict):
        return False
    shops = row.get("shops")
    if not isinstance(shops, dict) or not shops:
        return False
    try:
        expected = len(site_names())
    except Exception:
        expected = 0
    if expected < 10:
        return False
    if len(shops) >= max(12, int(expected * 0.45)):
        return False
    return all(
        isinstance(info, dict) and str(info.get("status") or "") == "no_brand"
        for info in shops.values()
    )


def mark_row_coverage_state(row: dict) -> dict:
    """Порожній рядок і обріз дедлайном ще не парсились. Живі відповіді вже в таблиці."""
    if not isinstance(row, dict):
        return row
    if supplier_out_of_stock(row):
        apply_supplier_oos_skip(row)
        return row
    shops = row.get("shops")
    searched = isinstance(shops, dict) and bool(shops)
    if not searched:
        row["unfinished"] = True
        row["partial"] = True
        return row
    try:
        attempts = int(row.get("attempts") or 0)
    except (TypeError, ValueError):
        attempts = 0
    if row_was_deadline_cut(row) and attempts < PARSE_ATTEMPTS:
        row["unfinished"] = True
        row["partial"] = False
        return row
    if row_brand_absent_coverage_thin(row):
        row["unfinished"] = True
        row["partial"] = False
        return row
    row["unfinished"] = False
    row["partial"] = False
    return row


def row_search_finished(row: dict) -> bool:
    """Товар уже обійшов магазини. Порожні shops і зірване покриття — ще в черзі."""
    if not isinstance(row, dict) or row.get("id") is None:
        return False
    # Без нашого залишку в чергу не ставимо — вважаємо «закритим» для парсера.
    if supplier_out_of_stock(row):
        return True
    shops = row.get("shops")
    if not isinstance(shops, dict) or not shops:
        return False
    if row_brand_absent_coverage_thin(row):
        return False
    return not row_shop_coverage_failed(row)


def pending_brand_products(brand: str, items: list[dict]) -> list[dict]:
    """Спочатку SKU без проходу і обрізані дедлайном, потім повтори з живою відповіддю."""
    report = load_brand_report(brand) if brand else None
    if not report:
        return list(items)
    by_id: dict[Any, dict] = {}
    for row in report.get("rows") or []:
        if isinstance(row, dict) and row.get("id") is not None:
            by_id[row.get("id")] = row
            by_id[str(row.get("id"))] = row
    fresh: list[dict] = []
    cutoff: list[dict] = []
    retry: list[dict] = []
    for item in items:
        row = by_id.get(item.get("id"))
        if row is None:
            row = by_id.get(str(item.get("id")))
        if row_search_finished(row):
            continue
        shops = row.get("shops") if isinstance(row, dict) else None
        if not isinstance(shops, dict) or not shops:
            fresh.append(item)
        elif row_was_deadline_cut(row) or row_has_unasked_shop(row):
            cutoff.append(item)
        else:
            retry.append(item)
    return fresh + cutoff + retry


def unparsed_brand_products(brand: str, items: list[dict]) -> list[dict]:
    """SKU без живого проходу і ті, де магазини обрізало, навіть якщо одна ціна вже є."""
    report = load_brand_report(brand) if brand else None
    if not report:
        return list(items)
    by_id: dict[Any, dict] = {}
    for row in report.get("rows") or []:
        if isinstance(row, dict) and row.get("id") is not None:
            by_id[row.get("id")] = row
            by_id[str(row.get("id"))] = row
    pending: list[dict] = []
    for item in items:
        row = by_id.get(item.get("id"))
        if row is None:
            row = by_id.get(str(item.get("id")))
        shops = row.get("shops") if isinstance(row, dict) else None
        if (
            not isinstance(shops, dict)
            or not shops
            or row_was_deadline_cut(row)
            or row_has_unasked_shop(row)
        ):
            pending.append(item)
    return pending


def row_parsed_day(row: dict | None, *, report_at: str | None = None) -> date | None:
    """День живого проходу. Обріз, пропуск і порожній рядок дати не мають."""
    if not isinstance(row, dict) or row_was_deadline_cut(row) or not row_has_real_answer(row):
        return None
    shops = row.get("shops")
    if not isinstance(shops, dict) or not shops:
        return None
    found: list[date] = []
    own = _parse_parsed_day(row.get("parsed_at"))
    if own:
        found.append(own)
    for info in shops.values():
        if not isinstance(info, dict):
            continue
        day = _parse_parsed_day(info.get("parsed_at"))
        if day:
            found.append(day)
    if found:
        return max(found)
    return _parse_parsed_day(report_at)


def _row_attempts(row: dict | None) -> int:
    if not isinstance(row, dict):
        return 0
    try:
        return int(row.get("attempts") or 0)
    except (TypeError, ValueError):
        return 0


def row_needs_catchup(
    row: dict | None,
    *,
    today: date,
    report_at: str | None = None,
    days: int = CATCHUP_DAYS,
) -> bool:
    if not isinstance(row, dict):
        return True
    silent = (
        row_has_unasked_shop(row)
        or row_was_deadline_cut(row)
        or row_has_unanswered_shop(row)
    )
    if silent:
        attempts = _row_attempts(row)
        if attempts < PARSE_ATTEMPTS:
            return True
        # Після ліміту спроб — лише періодичний catchup за віком, не вічний хвіст.
        if not row_has_real_answer(row):
            parsed = row_parsed_day(row, report_at=report_at) or _parse_parsed_day(
                row.get("parsed_at")
            ) or _parse_parsed_day(report_at)
            if parsed is None:
                return True
            return (today - parsed).days >= int(days)
    parsed = row_parsed_day(row, report_at=report_at)
    if parsed is None:
        return True
    return (today - parsed).days >= int(days)


def catchup_brand_products(
    brand: str,
    items: list[dict],
    *,
    today: date | None = None,
    days: int = CATCHUP_DAYS,
) -> list[dict]:
    """SKU без живого проходу за останні `days` днів, плюс те, що основний парсер пропустив."""
    report = load_brand_report(brand) if brand else None
    report_at = report.get("generated_at") if isinstance(report, dict) else None
    by_id: dict[Any, dict] = {}
    for row in (report or {}).get("rows") or []:
        if isinstance(row, dict) and row.get("id") is not None:
            by_id[row.get("id")] = row
            by_id[str(row.get("id"))] = row
    moment = today or _kyiv_today()
    pending: list[dict] = []
    for item in items:
        row = by_id.get(item.get("id"))
        if row is None:
            row = by_id.get(str(item.get("id")))
        if row_needs_catchup(row, today=moment, report_at=report_at, days=days):
            pending.append(item)
    return pending


def stamp_row_parsed_at(
    row: dict,
    previous: dict | None,
    *,
    fresh: bool,
    previous_report_at: str | None = None,
) -> None:
    """Живий прохід отримує сьогоднішню дату. Старі рядки лишають свою, щоб новий звіт їх не омолодив."""
    if not isinstance(row, dict):
        return
    real = row_has_real_answer(row)
    if fresh and real:
        row["parsed_at"] = _kyiv_now().isoformat(timespec="seconds")
        return
    if row.get("parsed_at"):
        return
    if isinstance(previous, dict) and previous.get("parsed_at"):
        row["parsed_at"] = previous.get("parsed_at")
        return
    if real and previous_report_at and not fresh:
        row["parsed_at"] = previous_report_at


def products_for_brand_run(
    brand: str,
    items: list[dict],
    *,
    fresh: bool = False,
    only_unparsed: bool = False,
    catchup_days: int | None = None,
    chunk_size: int | None = BRAND_CHUNK_SIZE,
    rotate_chunks: bool | None = None,
    restart_if_complete: bool = True,
) -> tuple[list[dict], int]:
    """Повертає (хвиля що парсити, скільки вже зібрано попереду).

    rotate_chunks ріже pending на BRAND_CHUNK_SIZE. Job сам крутить хвилі
    одного бренду, поки список не закінчиться.

    SKU без нашого залишку (фід / Діловод) у чергу не потрапляють.
    """
    if not items:
        return [], 0
    items = [p for p in items if not supplier_out_of_stock(p)]
    if not items:
        return [], 0
    if fresh:
        pending = list(items)
        offset = 0
    elif catchup_days:
        pending = catchup_brand_products(brand, items, days=int(catchup_days))
        if not pending:
            return [], len(items)
        offset = len(items) - len(pending) if len(pending) < len(items) else 0
    elif only_unparsed:
        pending = unparsed_brand_products(brand, items)
        if not pending:
            return [], len(items)
        offset = len(items) - len(pending) if len(pending) < len(items) else 0
    else:
        pending = pending_brand_products(brand, items)
        if not pending:
            if not restart_if_complete:
                return [], len(items)
            pending = list(items)
            offset = 0
        elif len(pending) < len(items):
            offset = len(items) - len(pending)
        else:
            offset = 0
    limit = int(chunk_size or 0)
    if rotate_chunks is None:
        rotate_chunks = parser_auto_rotation_allowed()
    if rotate_chunks and limit > 0 and len(pending) > limit:
        pending = pending[:limit]
    return pending, offset


def chunk_is_first_pass(brand: str, items: list[dict]) -> bool:
    """У хвилі є товар без живого проходу. Таку хвилю не обриваємо по бюджету."""
    report = load_brand_report(brand) if brand else None
    by_id: dict[Any, dict] = {}
    for row in (report or {}).get("rows") or []:
        if isinstance(row, dict) and row.get("id") is not None:
            by_id[row.get("id")] = row
            by_id[str(row.get("id"))] = row
    for item in items:
        row = by_id.get(item.get("id"))
        if row is None:
            row = by_id.get(str(item.get("id")))
        shops = row.get("shops") if isinstance(row, dict) else None
        if not isinstance(shops, dict) or not shops or row_was_deadline_cut(row):
            return True
    return False


def report_has_coverage_gaps(report: dict | None) -> bool:
    """У звіті лишилися SKU без повного проходу (дедлайн / мовчання магазинів)."""
    if not isinstance(report, dict):
        return False
    for row in report.get("rows") or []:
        if not isinstance(row, dict):
            continue
        marked = mark_row_coverage_state(dict(row))
        if marked.get("unfinished") or not row_search_finished(marked):
            return True
    return False


def brand_still_has_unfinished(brand: str, items: list[dict], report: dict | None = None) -> bool:
    """Чи лишилися SKU після цього чанка (для requeue в кінець черги)."""
    if report is None:
        return bool(pending_brand_products(brand, items))
    if report_has_coverage_gaps(report):
        return True
    done: set[Any] = set()
    for row in report.get("rows") or []:
        if row_search_finished(mark_row_coverage_state(dict(row))):
            done.add(row.get("id"))
            done.add(str(row.get("id")))
    return any(
        not supplier_out_of_stock(item)
        and item.get("id") not in done
        and str(item.get("id")) not in done
        for item in items
    )


_PRIOR_POSITIVE = frozenset({"match", "low_match", "other_volume", "odd_price", "out_of_stock"})
_PRIOR_DEAD = frozenset({"unavailable", "error"})
_PRIOR_URL_STATUSES = frozenset({"match", "low_match", "other_volume", "odd_price", "out_of_stock"})


def build_prior_shop_map(report: dict | None) -> dict:
    """Попередній звіт бренду для worker: ролі магазинів і відомі URL. Без імпорту catalog_report."""
    roles: dict[str, str] = {}
    urls: dict[str, dict[str, str]] = {}
    by_site: dict[str, list] = {}
    for row in (report or {}).get("rows") or []:
        if not isinstance(row, dict) or row.get("parse_skipped"):
            continue
        pid = row.get("id")
        if pid is None:
            pid = row.get("product_id")
        for site, info in (row.get("shops") or {}).items():
            info = info or {}
            by_site.setdefault(site, []).append(info.get("status"))
            href = (info.get("url") or "").strip()
            if pid is not None and href and info.get("status") in _PRIOR_URL_STATUSES:
                urls.setdefault(str(pid), {})[site] = href
    for site, statuses in by_site.items():
        if any(status in _PRIOR_POSITIVE for status in statuses):
            roles[site] = "carry"
        elif statuses and all(status == "no_brand" for status in statuses):
            roles[site] = "absent"
        elif statuses and all(status in _PRIOR_DEAD for status in statuses):
            roles[site] = "dead"
        elif statuses and all(status in ("not_found", "no_brand") for status in statuses):
            roles[site] = "empty"
        else:
            roles[site] = "unknown"
    return {"roles": roles, "urls": urls}


def prior_shop_map_for_parse(brand: str | None) -> dict:
    report = load_brand_report(brand) if brand else store.load_report(store.FULL_SCOPE)
    if not isinstance(report, dict):
        return {"roles": {}, "urls": {}}
    return build_prior_shop_map(report)


def _reset_brand_report_cache_if_needed() -> None:
    global _BRAND_REPORT_CACHE_DB
    key = str(store.DB_PATH)
    if key != _BRAND_REPORT_CACHE_DB:
        _BRAND_REPORT_CACHE.clear()
        _BRAND_REPORT_CACHE_DB = key


def _cached_brand_report(slug: str, saved_at: float) -> dict | None:
    with _BRAND_REPORT_LOCK:
        _reset_brand_report_cache_if_needed()
        item = _BRAND_REPORT_CACHE.get(slug)
        if not item or float(item.get("saved_at") or 0) != float(saved_at or 0):
            return None
        _BRAND_REPORT_CACHE.move_to_end(slug)
        report = item.get("report")
        return report if isinstance(report, dict) else None


def _store_brand_report_cache(slug: str, report: dict) -> None:
    with _BRAND_REPORT_LOCK:
        _reset_brand_report_cache_if_needed()
        _BRAND_REPORT_CACHE[slug] = {
            "saved_at": float(report.get("_saved_at") or 0),
            "report": report,
        }
        _BRAND_REPORT_CACHE.move_to_end(slug)
        while len(_BRAND_REPORT_CACHE) > _BRAND_REPORT_CACHE_MAX:
            _BRAND_REPORT_CACHE.popitem(last=False)


def load_brand_report(brand: str) -> dict | None:
    slug = brand_slug(brand)
    saved_at = store.report_saved_at(slug)
    cached = _cached_brand_report(slug, saved_at) if saved_at else None
    if cached is not None:
        return cached
    data = store.load_report(slug)
    if isinstance(data, dict) and data.get("rows"):
        _store_brand_report_cache(slug, data)
        return data
    full_saved = store.report_saved_at(store.FULL_SCOPE)
    full_key = f"{store.FULL_SCOPE}:{slug}"
    cached = _cached_brand_report(full_key, full_saved) if full_saved else None
    if cached is not None:
        return cached
    full = store.load_report(store.FULL_SCOPE)
    if not isinstance(full, dict):
        return None
    rows = [r for r in (full.get("rows") or []) if (r.get("brand") or "").strip() == brand]
    if not rows:
        return None
    sliced = {
        "generated_at": full.get("generated_at"),
        "started_at": full.get("started_at"),
        "total": len(rows),
        "sites": full.get("sites") or [],
        "rows": rows,
        "source": "full_report",
        "_saved_at": full.get("_saved_at") or 0,
    }
    _store_brand_report_cache(full_key, sliced)
    return sliced


def _slim_near(items: Any, limit: int = 2) -> list[dict]:
    out: list[dict] = []
    for it in (items or [])[:limit]:
        if isinstance(it, dict) and (it.get("title") or it.get("url")):
            out.append(
                {
                    "title": it.get("title"),
                    "url": it.get("url"),
                    "price": it.get("price"),
                    "match": it.get("match"),
                    "volume": it.get("volume"),
                }
            )
    return out


def slim_row(row: dict) -> dict:
    """Стиснутий рядок для таблиці бренду та live-API (без raw, з найближчими кандидатами)."""
    shops_out: dict[str, dict] = {}
    for site, info in (row.get("shops") or {}).items():
        if not isinstance(info, dict):
            continue
        status = info.get("status")
        shop = {
            "status": status,
            "price": info.get("price"),
            "url": info.get("url") or info.get("best_url"),
            "diff_pct": info.get("diff_pct"),
            "note": info.get("note"),
            "title": info.get("title") or info.get("best_title"),
            "volume": info.get("volume"),
            "reason": info.get("reason"),
            "match": info.get("match"),
            "in_stock": info.get("in_stock"),
        }
        if status not in ("match", "no_brand"):
            shop["near"] = _slim_near(info.get("near") or info.get("alternatives"))
        shops_out[site] = {k: v for k, v in shop.items() if v not in (None, [], "")}
    return {
        "id": row.get("id"),
        "model": row.get("model"),
        "brand": row.get("brand"),
        "name": row.get("name"),
        "name_uk": row.get("name_uk"),
        "query": row.get("query"),
        "our_price": row.get("our_price"),
        "option_value": row.get("option_value"),
        "ref_volume": row.get("ref_volume"),
        "image_url": row.get("image_url"),
        "product_url": _catalog_item_product_url(row),
        "diff_min_pct": row.get("diff_min_pct"),
        "diff_min_uah": row.get("diff_min_uah"),
        "diff_median_pct": row.get("diff_median_pct"),
        "market_min": row.get("market_min"),
        "market_median": row.get("market_median"),
        "market_max": row.get("market_max"),
        "min_site": row.get("min_site"),
        "min_url": row.get("min_url"),
        "found": row.get("found"),
        "found_label": row.get("found_label"),
        "shops_with_brand": row.get("shops_with_brand"),
        "position": row.get("position"),
        "advice": row.get("advice"),
        "shops": shops_out,
        "from_report": row.get("from_report", True),
        "partial": bool(row.get("partial")),
        "unfinished": bool(row.get("unfinished")),
        "stock_qty": row.get("stock_qty"),
        "stock_status": row.get("stock_status"),
        "supplier_out": bool(row.get("supplier_out")) or supplier_out_of_stock(row),
        "parse_skipped": row.get("parse_skipped"),
    }


_slim_live_row = slim_row


def _resolved_jobs() -> list[dict]:
    jobs = []
    for raw in store.load_all_jobs():
        lane = raw.get("lane") or "remote"
        payload = _resolve_job_payload({k: v for k, v in raw.items() if k != "row"})
        payload["lane"] = lane
        payload["lane_label"] = LANE_LABELS.get(lane, lane)
        if payload.get("state"):
            jobs.append(payload)
    return jobs


def _lane_board(jobs: list[dict]) -> list[dict]:
    """Обидва парсери: хто зараз зайнятий і хто вільний."""
    running = {
        (job.get("lane") or "remote"): job
        for job in jobs
        if job.get("state") == "running"
    }
    board = []
    for lane in _configured_lanes():
        job = running.get(lane) or {}
        board.append(
            {
                "lane": lane,
                "lane_label": LANE_LABELS.get(lane, lane),
                "state": "running" if job else "free",
                "brand": job.get("brand"),
                "current": job.get("current"),
                "total": job.get("total"),
                "product": job.get("product"),
                "slug": brand_slug(job.get("brand") or "") if (job.get("brand") or "").strip() else "",
            }
        )
    return board


def _jobs_brief(jobs: list[dict]) -> list[dict]:
    return [
        {
            "brand": job.get("brand"),
            "state": job.get("state"),
            "lane": job.get("lane"),
            "lane_label": job.get("lane_label"),
            "current": job.get("current"),
            "total": job.get("total"),
            "product": job.get("product"),
            "phase": job.get("phase"),
            "started_epoch": job.get("started_epoch"),
            "error": job.get("error"),
            "pid": job.get("pid"),
            "remote_job_id": job.get("remote_job_id"),
            "slug": brand_slug(job.get("brand") or "") if (job.get("brand") or "").strip() else "",
        }
        for job in jobs
    ]


def report_status() -> dict:
    global _REPORT_STATUS
    jobs = _resolved_jobs()
    running = [job for job in jobs if job.get("state") == "running"]
    if running:
        payload = dict(running[0])
    elif jobs:
        payload = dict(jobs[0])
        if payload.get("state") in ("done", "error", "cancelled"):
            _REPORT_STATUS = dict(payload)
    else:
        payload = {k: v for k, v in _REPORT_STATUS.items() if k != "row"}
        payload["live_count"] = len(_LIVE_ROWS)
        if _LIVE_BRAND:
            payload["brand"] = payload.get("brand") or _LIVE_BRAND
        payload = _resolve_job_payload(payload)
        if payload.get("state") == "error" and "Фоновий процес зупинився" in (payload.get("error") or ""):
            payload = {**payload, "state": "idle"}
            payload.pop("error", None)
            _REPORT_STATUS = dict(payload)
    payload["jobs"] = _jobs_brief(jobs)
    payload["lanes"] = _lane_board(jobs)
    payload["has_file"] = REPORT_XLSX.exists()
    if payload.get("state") != "running":
        data = store.load_report(store.FULL_SCOPE) or {}
        if isinstance(data, dict):
            payload.setdefault("generated_at", data.get("generated_at"))
            payload.setdefault("total", data.get("total"))
    return payload


def report_status_for_brand(brand: str | None) -> dict:
    """Статус для сторінки бренду: чужий прогін не показуємо як свій."""
    status = report_status()
    if not brand:
        return status
    needle = brand.strip().lower()
    for job in status.get("jobs") or []:
        if (job.get("brand") or "").strip().lower() == needle and job.get("state") == "running":
            full = dict(status)
            full.update(job)
            return full
    job_brand = (status.get("brand") or "").strip()
    if job_brand and job_brand.lower() != needle and status.get("state") in ("running", "error", "done", "cancelled"):
        clean = {**status, "state": "idle"}
        clean.pop("error", None)
        clean.pop("phase", None)
        clean.pop("product", None)
        return clean
    return status


def live_brand_snapshot(brand: str, known: set | None = None) -> dict:
    """Статус + зібрані рядки для бренду. Незавершені рядки віддаємо знову, щоб дописати магазини.

    Коли парсинг не running — лише статус (без важкого load_brand_report), щоб poll не вішав UI.
    """
    brand_l = (brand or "").strip().lower()
    status = report_status_for_brand(brand)
    rows: list[dict] = []
    sites: list[str] = []
    state = (status.get("state") or "").strip()

    if state == "running":
        try:
            sites = site_names()
        except Exception:
            sites = []
        lane = status.get("lane") or "remote"
        disk_rows = _live_rows_from_disk(lane)
        if disk_rows:
            rows = [
                r for r in disk_rows
                if not (r.get("brand") or "").strip() or (r.get("brand") or "").strip().lower() == brand_l
            ]
        elif _LIVE_BRAND and _LIVE_BRAND.strip().lower() == brand_l and _LIVE_ROWS:
            rows = list(_LIVE_ROWS.values())
        if known:
            rows = [r for r in rows if r.get("partial") or str(r.get("id")) not in known]
        # Обмеження fan-out: UI не повинен парсити сотні рядків за один poll.
        if len(rows) > 80:
            partials = [r for r in rows if r.get("partial")]
            rest = [r for r in rows if not r.get("partial")]
            rows = (partials + rest)[:80]
    elif state in ("done", "cancelled", "error") and known is not None and len(known) == 0:
        # Перший запит після фінішу — можна підтягнути фінальні рядки один раз.
        report = load_brand_report(brand)
        if report and report.get("rows"):
            rows = [_slim_live_row(r) for r in report["rows"][:120]]
            sites = list(report.get("sites") or [])

    return {
        "status": status,
        "brand": brand,
        "rows": rows,
        "sites": sites,
    }


def _apply_runtime_settings(settings: dict) -> None:
    _ensure_parser_path()
    import catalog_report as cr  # type: ignore
    import cosmy_parse as cp  # type: ignore

    cr.SKU_WORKERS = _parse_sku_workers(settings)
    cr.PRICE_LOW_RATIO = float(settings.get("price_low_ratio") or cr.PRICE_LOW_RATIO)
    cr.PRICE_HIGH_RATIO = float(settings.get("price_high_ratio") or cr.PRICE_HIGH_RATIO)
    cr.AT_MARKET_PCT = float(settings.get("at_market_pct") or cr.AT_MARKET_PCT)
    cr.SUSPICIOUS_GAP_PCT = float(settings.get("suspicious_gap_pct") or cr.SUSPICIOUS_GAP_PCT)
    min_sim = float(settings.get("min_similarity") or 0.52)

    if not getattr(cp, "_ALL_SITES", None):
        cp._ALL_SITES = list(cp.SITES)
    enabled_names = settings.get("enabled_sites")
    if enabled_names is None:
        active = list(cp._ALL_SITES)
    else:
        enabled = set(enabled_names)
        active = [s for s in cp._ALL_SITES if s.name in enabled]
    for site in cp._ALL_SITES:
        site.min_similarity = min_sim
    cp.SITES = active
    cr.SITE_NAMES = [s.name for s in active]
    cr.SITES = active
    # Підвантажити Webshare Proxy List до першого SKU — без stampede з воркерів.
    try:
        if hasattr(cp, "warm_proxy_pool") and getattr(cp, "proxy_configured", lambda: False)():
            warmed = cp.warm_proxy_pool()
            logger.info("Parser proxy pool warmed: %s endpoints, sites=%s", warmed, len(active))
    except Exception:
        logger.exception("Proxy pool warm-up failed")


def search_product(query: str, our_price: Any = None) -> dict:
    _ensure_parser_path()
    from cosmy_parse import parse_price, search_all  # type: ignore

    price = parse_price(our_price)
    result = search_all(query.strip(), our_price=price, debug=False)
    record = {
        "id": uuid.uuid4().hex[:12],
        "created_at": datetime.now(timezone.utc).isoformat(),
        **result,
    }
    history = append_history(record)
    record["history"] = [history_preview(item) for item in history]
    return record


def _read_search_status() -> dict:
    data = store.load_search()
    return data if isinstance(data, dict) else {"state": "idle"}


def search_status() -> dict:
    data = _read_search_status()
    if data.get("state") != "running":
        if data.get("state") == "done":
            data["history"] = [history_preview(item) for item in load_history()]
        return data
    alive = _SEARCH_THREAD is not None and _SEARCH_THREAD.is_alive()
    age = time.time() - float(data.get("updated_epoch") or 0)
    if not alive and age > 20:
        data["state"] = "error"
        data["error"] = "Фоновий пошук зупинився. Запустіть ще раз."
        store.save_search(data)
    return data


def _write_search_status(payload: dict) -> None:
    payload["updated_epoch"] = time.time()
    store.save_search(payload)


def _run_search_job(job_id: str, query: str, our_price: Any) -> None:
    settings = load_settings()
    try:
        _apply_runtime_settings(settings)
    except Exception:
        logger.exception("Search settings were not applied")

    def _finish_ok(result: dict) -> None:
        record = {
            "id": job_id,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "state": "done",
            **result,
        }
        history = append_history({k: v for k, v in record.items() if k != "state"})
        record["history"] = [history_preview(item) for item in history]
        current = _read_search_status()
        if current.get("id") == job_id:
            current.update(record)
            _write_search_status(current)

    def _finish_err(exc: Exception) -> None:
        logger.exception("Background product search failed")
        append_parse_event(level="error", kind="job", message=f"Пошук «{query}» зупинився: {exc}")
        current = _read_search_status()
        if current.get("id") == job_id:
            current["state"] = "error"
            current["error"] = str(exc)
            _write_search_status(current)

    try:
        from config import PARSER_FALLBACK_LOCAL
        from web.parser_worker_client import search_on_worker, worker_enabled, worker_reachable

        if worker_enabled():
            ok, reason = worker_reachable()
            if not ok and not PARSER_FALLBACK_LOCAL:
                _finish_err(RuntimeError(reason))
                return

            def on_remote_progress(info: dict) -> None:
                current = _read_search_status()
                if current.get("id") != job_id:
                    return
                current["results"] = list(info.get("results") or [])
                current["misses"] = list(info.get("misses") or [])
                current["found"] = int(info.get("found") or len(current["results"]))
                current["sites_done"] = int(
                    info.get("sites_done")
                    or (len(current["results"]) + len(current["misses"]))
                )
                current["updated_epoch"] = time.time()
                _write_search_status(current)

            if ok:
                result = search_on_worker(
                    query,
                    our_price,
                    settings=settings,
                    on_progress=on_remote_progress,
                )
                _finish_ok(result)
                return
            append_parse_event(
                level="warn",
                kind="job",
                message=f"Worker пошу недоступний ({reason}), локальний пошук",
            )
    except Exception as exc:
        logger.exception("Remote search worker failed")
        from config import PARSER_FALLBACK_LOCAL, PARSER_SERVICE_URL

        if PARSER_SERVICE_URL and not PARSER_FALLBACK_LOCAL:
            _finish_err(exc)
            return
        append_parse_event(
            level="warn",
            kind="job",
            message=f"Worker пошу недоступний ({exc}), локальний пошук",
        )

    _ensure_parser_path()
    from cosmy_parse import parse_price, search_all  # type: ignore

    price = parse_price(our_price)
    bucket = {"results": [], "misses": []}
    last_flush = 0.0

    def publish(*, final: dict | None = None) -> None:
        nonlocal last_flush
        now = time.time()
        if final is None and now - last_flush < 0.4:
            return
        last_flush = now
        current = _read_search_status()
        if current.get("id") != job_id:
            return
        if final is not None:
            current.update(final)
        else:
            current["results"] = list(bucket["results"])
            current["misses"] = list(bucket["misses"])
            current["found"] = len(bucket["results"])
            current["sites_done"] = len(bucket["results"]) + len(bucket["misses"])
        _write_search_status(current)

    def on_site(item: dict) -> None:
        if item.get("status") == "ok":
            bucket["results"].append(item)
        else:
            bucket["misses"].append(item)
        publish()

    try:
        result = search_all(query, our_price=price, debug=False, on_site=on_site)
        record = {
            "id": job_id,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "state": "done",
            **result,
        }
        history = append_history({k: v for k, v in record.items() if k != "state"})
        record["history"] = [history_preview(item) for item in history]
        publish(final=record)
    except Exception as exc:
        _finish_err(exc)


def start_search(query: str, our_price: Any = None) -> tuple[dict, int]:
    """Пошук у фоновому потоці: запит до сайту повертається одразу і не блокує решту адмінки."""
    global _SEARCH_THREAD
    query = (query or "").strip()
    with _SEARCH_LOCK:
        current = search_status()
        if (
            current.get("state") == "running"
            and _SEARCH_THREAD is not None
            and _SEARCH_THREAD.is_alive()
        ):
            return current, 409
        job_id = uuid.uuid4().hex[:12]
        status = {
            "state": "running",
            "id": job_id,
            "query": query,
            "our_price": our_price,
            "results": [],
            "misses": [],
            "found": 0,
            "sites_done": 0,
            "started_epoch": time.time(),
            "updated_epoch": time.time(),
        }
        _write_search_status(status)
        thread = threading.Thread(
            target=_run_search_job,
            args=(job_id, query, our_price),
            name="parser-search",
            daemon=True,
        )
        _SEARCH_THREAD = thread
        thread.start()
        return dict(status), 200


_CHECKPOINT_LAST: dict[str, float] = {}


def build_merged_brand_report(
    scope: str,
    catalog: list[dict],
    fresh_by_id: dict[Any, dict],
    *,
    partial: bool = True,
    started_at: str | None = None,
) -> dict:
    """Злитий звіт бренду: нові рядки + попередній збережений (не губити при обриві)."""
    prev = store.load_report(scope) or {}
    saved_at = prev.get("generated_at")
    prev_by_id: dict[Any, dict] = {}
    for r in (prev.get("rows") or []):
        if isinstance(r, dict) and r.get("id") is not None:
            prev_by_id[r["id"]] = r
            prev_by_id[str(r["id"])] = r
    merged: list[dict] = []
    seen: set[Any] = set()
    for item in catalog:
        pid = item.get("id")
        if pid is None:
            continue
        if supplier_out_of_stock(item):
            base = dict(prev_by_id.get(pid) or {})
            base.update({k: v for k, v in item.items() if v is not None})
            merged.append(apply_supplier_oos_skip(base))
            seen.add(pid)
            continue
        if pid in fresh_by_id:
            row = {k: v for k, v in fresh_by_id[pid].items() if k != "raw"}
            previous = prev_by_id.get(pid)
            if isinstance(previous, dict):
                try:
                    kept = int(previous.get("attempts") or 0)
                except (TypeError, ValueError):
                    kept = 0
                try:
                    current = int(row.get("attempts") or 0)
                except (TypeError, ValueError):
                    current = 0
                if kept or current:
                    row["attempts"] = max(kept, current)
            retain_previous_shop_hits(row, previous, parsed_at=saved_at)
            row = mark_row_coverage_state(row)
            stamp_row_parsed_at(row, previous if isinstance(previous, dict) else None, fresh=True, previous_report_at=saved_at)
            merged.append(row)
            seen.add(pid)
        elif pid in prev_by_id:
            old = mark_row_coverage_state(dict(prev_by_id[pid]))
            # Актуальний stock з каталогу (міг стати OOS після минулого прогону).
            old["stock_qty"] = item.get("stock_qty")
            old["stock_status"] = item.get("stock_status")
            if supplier_out_of_stock(item):
                apply_supplier_oos_skip(old)
            else:
                stamp_row_parsed_at(old, prev_by_id[pid], fresh=False, previous_report_at=saved_at)
            merged.append(old)
            seen.add(pid)
    for pid, row in fresh_by_id.items():
        if pid not in seen:
            fresh = {k: v for k, v in row.items() if k != "raw"}
            retain_previous_shop_hits(fresh, prev_by_id.get(pid), parsed_at=saved_at)
            fresh = mark_row_coverage_state(fresh)
            stamp_row_parsed_at(fresh, prev_by_id.get(pid), fresh=True, previous_report_at=saved_at)
            merged.append(fresh)
    try:
        _ensure_parser_path()
        from catalog_report import disambiguate_shared_cards  # type: ignore

        disambiguate_shared_cards(merged)
    except Exception:
        logger.exception("Size disambiguation failed")
    generated = datetime.now(KYIV_TZ).isoformat(timespec="seconds")
    return {
        "generated_at": generated,
        "started_at": started_at or prev.get("started_at") or generated,
        "total": len(catalog),
        "catalog_total": len(catalog),
        "sites": site_names(),
        "rows": merged,
        "partial": partial,
    }


def _flush_brand_checkpoint(
    brand: str,
    scope: str,
    catalog: list[dict],
    fresh_by_id: dict[Any, dict],
    *,
    started_at: str | None = None,
    force: bool = False,
) -> None:
    if not brand or not fresh_by_id:
        return
    now = time.time()
    key = scope
    n = len(fresh_by_id)
    if not force and n != 1 and n % 5 != 0 and (now - _CHECKPOINT_LAST.get(key, 0)) < 25:
        return
    _CHECKPOINT_LAST[key] = now
    try:
        report = build_merged_brand_report(
            scope, catalog, fresh_by_id, partial=True, started_at=started_at
        )
        store.save_report(scope, report)
        logger.info(
            "Brand checkpoint %s: %d fresh, %d rows saved",
            brand,
            n,
            len(report.get("rows") or []),
        )
    except Exception:
        logger.exception("Brand checkpoint save failed for %s", brand)


def _run_report_job(
    *,
    brand: str | None = None,
    lane: str = "remote",
    fresh: bool = False,
    only_unparsed: bool = False,
    catchup_days: int | None = None,
) -> None:
    global _REPORT_STATUS, _LIVE_ROWS, _LIVE_BRAND, _ACTIVE_LANE
    _ACTIVE_LANE = lane if lane in ("remote", "local") else "remote"
    _LIVE_ROWS.clear()
    _CHECKPOINT_LAST.clear()
    try:
        from cosmyparser.cosmy_parse import clear_brand_presence_cache

        clear_brand_presence_cache()
    except Exception:
        try:
            import cosmy_parse as _cp  # type: ignore

            _cp.clear_brand_presence_cache()
        except Exception:
            logger.exception("Failed to clear brand presence cache at job start")
    settings = load_settings()
    try:
        _apply_runtime_settings(settings)
    except Exception as exc:
        logger.exception("Failed to apply parser settings")
        append_parse_event(level="error", kind="job", brand=brand, message=f"Налаштування парсера: {exc}")
        _publish_status({"state": "error", "error": f"Налаштування парсера: {exc}", "brand": brand}, force=True)
        if brand:
            _fail_brand_status(brand, str(exc))
        return

    catalog = load_catalog(force=True)
    disabled = disabled_brand_set()
    ids = None
    job_catalog = catalog
    out_xlsx = REPORT_XLSX
    report_scope = store.FULL_SCOPE
    brands_to_touch: list[str] = []

    full_catalog = catalog
    resume_offset = 0
    if brand:
        brand_l = brand.strip().lower()
        brand_items = [p for p in catalog if (p.get("brand") or "").strip().lower() == brand_l]
        full_catalog = brand_items
        oos_skipped = sum(1 for p in brand_items if supplier_out_of_stock(p))
        job_catalog, resume_offset = products_for_brand_run(
            brand,
            brand_items,
            fresh=fresh,
            only_unparsed=only_unparsed and not fresh and not catchup_days,
            catchup_days=None if fresh else catchup_days,
            rotate_chunks=False,
        )
        if oos_skipped:
            append_parse_event(
                level="info",
                kind="job",
                brand=brand,
                message=(
                    f"«{brand}»: пропускаю {oos_skipped} SKU без нашого залишку "
                    f"(фід / Діловод)"
                ),
            )
        if catchup_days and not fresh:
            append_parse_event(
                level="info",
                kind="job",
                brand=brand,
                message=(
                    f"Допарсер «{brand}»: {len(job_catalog)} товарів без проходу за {int(catchup_days)} дн."
                ),
            )
        elif only_unparsed and not fresh:
            append_parse_event(
                level="info",
                kind="job",
                brand=brand,
                message=(
                    f"Допарсюю не пропаршені «{brand}»: {len(job_catalog)} з {len(brand_items)}"
                ),
            )
        if len(job_catalog) > BRAND_CHUNK_SIZE:
            append_parse_event(
                level="info",
                kind="job",
                brand=brand,
                message=(
                    f"«{brand}»: {len(job_catalog)} SKU хвилями по {BRAND_CHUNK_SIZE}"
                    f" (зібрано {resume_offset}/{len(brand_items)})"
                ),
            )
        elif resume_offset:
            append_parse_event(
                level="info",
                kind="job",
                brand=brand,
                message=f"Продовжую хвіст «{brand}»: ще {len(job_catalog)} з {len(brand_items)}",
            )
        ids = {p.get("id") for p in job_catalog if p.get("id") is not None}
        _json_path, out_xlsx = brand_report_paths(brand)
        report_scope = brand_slug(brand)
        brands_to_touch = [brand]
        _LIVE_BRAND = brand
        _update_brand_status(brand, state="running", error=None)
    else:
        job_catalog = [
            p for p in catalog if (p.get("brand") or "").strip().lower() not in disabled
        ]
        brands_to_touch = sorted(
            {(p.get("brand") or "").strip() or "—" for p in job_catalog}
        )
        _LIVE_BRAND = None

    checkpoint_rows: dict[Any, dict] = {}
    parse_started_at: str | None = None

    def progress(status: dict) -> None:
        nonlocal parse_started_at
        status = dict(status)
        row = status.pop("row", None)
        if brand:
            status["brand"] = brand
        if status.get("started_at") and not parse_started_at:
            parse_started_at = str(status["started_at"])
        if resume_offset:
            if status.get("current") is not None:
                status["current"] = int(status.get("current") or 0) + resume_offset
            status["total"] = len(full_catalog)
        if brand and isinstance(row, dict) and row.get("id") is not None:
            mark_row_coverage_state(row)
            # Проміжний partial (ще шукає) не пишемо; unfinished після таймаутів — пишемо.
            if not row.get("partial") or row.get("unfinished"):
                checkpoint_rows[row["id"]] = row
                cur = int(status.get("current") or len(checkpoint_rows))
                _flush_brand_checkpoint(
                    brand,
                    report_scope,
                    full_catalog,
                    checkpoint_rows,
                    started_at=parse_started_at,
                    force=cur == 1 or cur % 5 == 0,
                )
        _publish_status(status, row=row if isinstance(row, dict) else None)

    def _merged_report(report: dict, *, partial: bool) -> dict:
        if not brand:
            return report
        by_id: dict[Any, dict] = {}
        for row in report.get("rows") or []:
            if isinstance(row, dict) and row.get("id") is not None:
                by_id[row["id"]] = row
        by_id.update(checkpoint_rows)
        return build_merged_brand_report(
            report_scope,
            full_catalog,
            by_id,
            partial=partial,
            started_at=parse_started_at,
        )

    def _persist_report(report: dict) -> None:
        """Зберегти звіт і Excel у локальній БД основного софта."""
        store.save_report(report_scope, report)
        try:
            _ensure_parser_path()
            from catalog_report import write_excel  # type: ignore

            out_xlsx.parent.mkdir(parents=True, exist_ok=True)
            write_excel(report, out_xlsx)
        except Exception:
            logger.exception("Failed to write report excel for scope %s", report_scope)

    def _finalize_ok(report: dict) -> None:
        report = _merged_report(report, partial=False)
        for row in report.get("rows") or []:
            if isinstance(row, dict):
                mark_row_coverage_state(row)
        if brand and not catchup_days and brand_still_has_unfinished(brand, full_catalog, report):
            _finalize_partial_saved(report, resume=True, at_front=True)
            return
        try:
            _persist_report(report)
        except Exception:
            logger.exception("Failed to persist finished report")
        generated = report.get("generated_at")
        for row in report.get("rows") or []:
            if isinstance(row, dict) and row.get("id") is not None:
                _LIVE_ROWS[row["id"]] = _slim_live_row(row)
        if brand and not catchup_days:
            _update_brand_status(
                brand,
                state="done",
                last_parsed_at=generated,
                total=report.get("total"),
                source="brand_report",
                error=None,
            )
            sync_brand_coverage_status(brand, report)
        elif brand:
            _update_brand_status(
                brand,
                state="done",
                total=report.get("total"),
                source="brand_report",
                error=None,
            )
            sync_brand_coverage_status(brand, report)
        else:
            _seed_brand_status_from_report(report)
            for b in brands_to_touch:
                _update_brand_status(
                    b,
                    state="done",
                    last_parsed_at=generated,
                    source="full_report",
                    error=None,
                )
        _publish_status({
            "state": "done",
            "phase": "done",
            "current": report.get("total"),
            "total": report.get("total"),
            "brand": brand,
            "product": "готово",
            "generated_at": generated,
        }, force=True)
        _log_report_problems(report, brand)
        if brand:
            _rotation_mark_finished(brand, ok=True)
        _schedule_night_chain()

    def _finalize_partial_saved(
        report: dict,
        *,
        cancelled: bool = False,
        resume: bool = False,
        at_front: bool = True,
    ) -> None:
        report = _merged_report(report, partial=True)
        for row in report.get("rows") or []:
            if isinstance(row, dict):
                mark_row_coverage_state(row)
        try:
            _persist_report(report)
        except Exception:
            logger.exception("Failed to persist partial report")
        generated = report.get("generated_at")
        parsed_n = sum(
            1
            for r in (report.get("rows") or [])
            if isinstance(r, dict) and row_search_finished(r)
        )
        if brand:
            if resume:
                _update_brand_status(
                    brand,
                    state="partial",
                    total=report.get("catalog_total") or report.get("total"),
                    source="brand_report",
                    error=None,
                )
            else:
                _update_brand_status(
                    brand,
                    state="done",
                    last_parsed_at=generated,
                    total=report.get("catalog_total") or report.get("total"),
                    source="brand_report",
                    error=None,
                )
                sync_brand_coverage_status(brand, report)
        if resume and catchup_days:
            tail_note = " · допарсер візьме решту, коли парсер звільниться"
        elif resume and not at_front:
            tail_note = " · наступний чанк у кінці черги"
        elif resume:
            tail_note = " · хвіст знову перший у черзі"
        elif cancelled:
            tail_note = " · зупинено"
        else:
            tail_note = ""
        append_parse_event(
            level="warn",
            kind="job",
            brand=brand,
            message=f"Збережено частковий звіт ({parsed_n or len(report.get('rows') or [])} рядків)"
            + tail_note,
        )
        _publish_status(
            {
                "state": "cancelled" if cancelled else "done",
                "phase": "cancelled" if cancelled else "partial",
                "current": parsed_n or len(report.get("rows") or []),
                "total": report.get("catalog_total") or report.get("total"),
                "brand": brand,
                "product": "збережено частково",
                "generated_at": generated,
            },
            force=True,
        )
        if brand:
            if resume and catchup_days:
                _rotation_mark_finished(brand, ok=False)
            elif resume:
                _requeue_unfinished_brand(brand, at_front=at_front)
            else:
                _rotation_mark_finished(brand, ok=True)
        _schedule_night_chain(delay=2.0 if resume and not at_front else 0.4)

    def _finalize_err(exc: Exception) -> None:
        logger.exception("Parser report failed")
        if brand and (checkpoint_rows or _LIVE_ROWS):
            try:
                by_id = dict(checkpoint_rows)
                for rid, slim in _LIVE_ROWS.items():
                    if rid not in by_id and isinstance(slim, dict):
                        by_id[rid] = slim
                partial = build_merged_brand_report(
                    report_scope,
                    full_catalog,
                    by_id,
                    partial=True,
                    started_at=parse_started_at,
                )
                stopped = "зупин" in str(exc).lower()
                _finalize_partial_saved(
                    partial,
                    cancelled=stopped,
                    resume=bool(brand) and not stopped,
                )
                return
            except Exception:
                logger.exception("Failed to save partial report after error")
        append_parse_event(
            level="error",
            kind="job",
            brand=brand,
            message=f"Прогін зупинився: {exc}",
        )
        _publish_status({"state": "error", "error": str(exc), "brand": brand}, force=True)
        if brand:
            _fail_brand_status(brand, str(exc))
        else:
            counts = {
                (b or "").strip() or "—": 0
                for b in brands_to_touch
            }
            for item in job_catalog:
                bname = (item.get("brand") or "").strip() or "—"
                counts[bname] = counts.get(bname, 0) + 1
            _reconcile_brand_status(
                _reports_stats_by_brand(),
                counts,
                brands=brands_to_touch,
                job_error=str(exc),
                check_partial=True,
            )
        if brand:
            _rotation_mark_finished(brand, ok=False, error=str(exc))
        _schedule_night_chain()

    def _persist_wave(report: dict) -> dict:
        fresh_ids = {
            row.get("id")
            for row in (report.get("rows") or [])
            if isinstance(row, dict) and row.get("id") is not None
        }
        fresh_ids |= {str(item) for item in fresh_ids}
        merged = _merged_report(report, partial=True)
        for row in merged.get("rows") or []:
            if not isinstance(row, dict):
                continue
            if row.get("id") in fresh_ids or str(row.get("id")) in fresh_ids:
                note_search_attempt(row)
            mark_row_coverage_state(row)
        try:
            _persist_report(merged)
        except Exception:
            logger.exception("Failed to persist brand wave")
        return merged

    def _seal_stalled(ids: set) -> None:
        """Ці SKU вже питали двічі і магазини мовчать. Закрити їх і брати наступні."""
        report = load_brand_report(brand) or {"rows": [], "total": len(full_catalog)}
        wanted = set(ids) | {str(item) for item in ids}
        for row in report.get("rows") or []:
            if not isinstance(row, dict):
                continue
            if row.get("id") in wanted or str(row.get("id")) in wanted:
                if row_was_deadline_cut(row) or row_has_unasked_shop(row):
                    mark_row_coverage_state(row)
                    continue
                row["attempts"] = PARSE_ATTEMPTS
                mark_row_coverage_state(row)
        _persist_report(report)

    def _accept_report(report: dict) -> bool:
        """True — job завершено. False — у бренда ще є SKU, беремо наступну хвилю."""
        if not brand:
            if report.get("partial"):
                _finalize_partial_saved(report, cancelled=True)
            else:
                _finalize_ok(report)
            return True
        # Часткова хвиля не зупиняє бренд: зберегли і беремо наступні SKU.
        saved = _persist_wave(report)
        if catchup_days:
            if catchup_brand_products(brand, full_catalog, days=int(catchup_days)):
                return False
            _finalize_ok(saved)
            return True
        if only_unparsed:
            if unparsed_brand_products(brand, full_catalog):
                return False
            _finalize_ok(saved)
            return True
        if report_has_coverage_gaps(saved) or brand_still_has_unfinished(
            brand, full_catalog, saved
        ):
            return False
        _finalize_ok(saved)
        return True

    # --- scrape через ParserService API (віддалений або локальний). БД лишається тут. ---
    wave_clock = time.monotonic()
    wave_index = 0
    wave_fresh = bool(fresh)
    last_wave_ids: tuple | None = None
    stall_hits = 0
    while True:
        if brand:
            job_catalog, resume_offset = products_for_brand_run(
                brand,
                full_catalog,
                fresh=wave_fresh,
                only_unparsed=only_unparsed and not wave_fresh and not catchup_days,
                catchup_days=None if wave_fresh else catchup_days,
                chunk_size=BRAND_CHUNK_SIZE,
                rotate_chunks=True,
                restart_if_complete=False,
            )
            wave_fresh = False
            ids = {p.get("id") for p in job_catalog if p.get("id") is not None}
            wave_ids = tuple(p.get("id") for p in job_catalog)
            if not job_catalog:
                # Усі SKU або вже пройдені, або без наявності — фіксуємо OOS-маркери в звіті.
                saved = build_merged_brand_report(
                    report_scope,
                    full_catalog,
                    {},
                    partial=False,
                    started_at=parse_started_at,
                )
                _persist_report(saved)
                _finalize_ok(saved)
                return
            if last_wave_ids is not None and wave_ids == last_wave_ids:
                stall_hits += 1
                if stall_hits >= PARSE_ATTEMPTS:
                    append_parse_event(
                        level="warn",
                        kind="job",
                        brand=brand,
                        message=(
                            f"«{brand}»: {len(wave_ids)} SKU уже питали двічі, "
                            "закриваю їх і переходжу до наступних"
                        ),
                    )
                    try:
                        _seal_stalled(set(wave_ids))
                    except Exception:
                        logger.exception("Failed to seal stalled brand wave")
                        _finalize_partial_saved(
                            load_brand_report(brand) or {"rows": []},
                            resume=True,
                            at_front=True,
                        )
                        return
                    again, _again_offset = products_for_brand_run(
                        brand,
                        full_catalog,
                        fresh=False,
                        only_unparsed=only_unparsed and not catchup_days,
                        catchup_days=catchup_days,
                        chunk_size=BRAND_CHUNK_SIZE,
                        rotate_chunks=True,
                        restart_if_complete=False,
                    )
                    again_ids = tuple(p.get("id") for p in again)
                    if again_ids == wave_ids:
                        append_parse_event(
                            level="warn",
                            kind="job",
                            brand=brand,
                            message=(
                                f"«{brand}»: {len(wave_ids)} SKU обрізані дедлайном, "
                                "не закриваю їх і ставлю бренд першим"
                            ),
                        )
                        _finalize_partial_saved(
                            load_brand_report(brand) or {"rows": []},
                            resume=True,
                            at_front=True,
                        )
                        return
                    last_wave_ids = None
                    stall_hits = 0
                    continue
                append_parse_event(
                    level="info",
                    kind="job",
                    brand=brand,
                    message=(
                        f"«{brand}»: ті самі {len(wave_ids)} SKU ще без відповіді, "
                        "пауза і ще один прохід"
                    ),
                )
                time.sleep(max(BRAND_WAVE_PAUSE_SEC, 5.0))
            else:
                stall_hits = 0
            last_wave_ids = wave_ids
            if (
                wave_index
                and time.monotonic() - wave_clock > BRAND_JOB_BUDGET_SEC
                and not chunk_is_first_pass(brand, job_catalog)
            ):
                append_parse_event(
                    level="warn",
                    kind="job",
                    brand=brand,
                    message=f"«{brand}»: пауза після {wave_index} хвиль, хвіст знову перший у черзі",
                )
                _finalize_partial_saved(
                    load_brand_report(brand) or {"rows": []},
                    resume=True,
                    at_front=True,
                )
                return
            if wave_index:
                append_parse_event(
                    level="info",
                    kind="job",
                    brand=brand,
                    message=(
                        f"Хвиля {wave_index + 1} «{brand}»: ще {len(job_catalog)} SKU"
                        f" (зібрано {resume_offset}/{len(full_catalog)})"
                    ),
                )
                time.sleep(BRAND_WAVE_PAUSE_SEC)
            wave_index += 1

        lane_url = _lane_base_url(_ACTIVE_LANE)
        try:
            from config import PARSER_FALLBACK_LOCAL
            from web.parser_worker_client import (
                run_catalog_on_worker,
                worker_reachable,
            )

            if lane_url:
                ok, reason = worker_reachable(lane_url)
                if not ok:
                    append_parse_event(
                        level="error",
                        kind="job",
                        brand=brand,
                        message=f"Worker недоступний: {reason}",
                    )
                    if not PARSER_FALLBACK_LOCAL:
                        _finalize_err(RuntimeError(reason))
                        return
                    append_parse_event(
                        level="warn",
                        kind="job",
                        brand=brand,
                        message=f"Worker недоступний ({reason}), локальний прогін (PARSER_FALLBACK_LOCAL=1)",
                    )
                else:
                    report = None
                    try:
                        remote_job_holder: dict[str, str] = {}

                        def on_started(job_id: str) -> None:
                            remote_job_holder["id"] = job_id
                            _publish_status(
                                {
                                    "state": "running",
                                    "phase": "products",
                                    "brand": brand,
                                    "remote_job_id": job_id,
                                    "lane": _ACTIVE_LANE,
                                    "current": resume_offset,
                                    "total": len(full_catalog),
                                    "product": "продовжую хвіст…" if resume_offset else "worker scrape…",
                                },
                                force=True,
                            )

                        def progress_remote(status: dict) -> None:
                            status = dict(status)
                            if brand:
                                status["brand"] = brand
                            if remote_job_holder.get("id"):
                                status["remote_job_id"] = remote_job_holder["id"]
                            status["lane"] = _ACTIVE_LANE
                            progress(status)

                        report = run_catalog_on_worker(
                            products=job_catalog,
                            settings={**settings, "sku_workers": _parse_sku_workers(settings)},
                            brand=brand,
                            prior=prior_shop_map_for_parse(brand),
                            on_progress=progress_remote,
                            on_started=on_started,
                            base_url=lane_url,
                        )
                    except Exception as exc:
                        logger.exception("Remote catalog worker failed")
                        append_parse_event(
                            level="error",
                            kind="job",
                            brand=brand,
                            message=f"Worker scrape помилка: {exc}",
                        )
                        if _wait_limit_hit(exc) and remote_job_holder.get("id"):
                            try:
                                from web.parser_worker_client import cancel_catalog_job

                                cancel_catalog_job(remote_job_holder["id"], base_url=lane_url)
                            except Exception:
                                logger.exception("Failed to cancel worker after wait limit")
                        if not PARSER_FALLBACK_LOCAL:
                            _finalize_err(exc)
                            return
                        append_parse_event(
                            level="warn",
                            kind="job",
                            brand=brand,
                            message=f"Worker scrape помилка ({exc}), локальний прогін",
                        )
                    else:
                        try:
                            if _accept_report(report):
                                return
                        except Exception as exc:
                            _finalize_err(exc)
                            return
                        continue
        except Exception:
            logger.exception("Worker client import failed")
            from config import PARSER_FALLBACK_LOCAL, PARSER_SERVICE_URL

            if PARSER_SERVICE_URL and not PARSER_FALLBACK_LOCAL:
                _finalize_err(RuntimeError("Не вдалося підключити клієнт ParserService"))
                return

        _ensure_parser_path()
        try:
            from catalog_report import run_catalog  # type: ignore
        except Exception as exc:
            logger.exception("Failed to import catalog_report")
            append_parse_event(
                level="error",
                kind="job",
                brand=brand,
                message=f"Не вдалося завантажити парсер: {exc}",
            )
            _publish_status({
                "state": "error",
                "error": f"Не вдалося завантажити парсер (перевірте залежності cosmyparser): {exc}",
                "brand": brand,
            }, force=True)
            if brand:
                _fail_brand_status(brand, str(exc))
            return

        try:
            report = run_catalog(
                progress=progress,
                ids=ids,
                workers=_parse_sku_workers(settings),
                report_scope=report_scope,
                output_xlsx=out_xlsx,
                write_excel_file=True,
                catalog=job_catalog,
            )
            if _accept_report(report):
                return
            continue
        except Exception as exc:
            _finalize_err(exc)
            return


def _kyiv_now() -> datetime:
    return datetime.now(KYIV_TZ)


def _kyiv_today() -> date:
    return _kyiv_now().date()


def _kyiv_moment(now: datetime | None = None) -> datetime:
    moment = now or _kyiv_now()
    if moment.tzinfo is None:
        return moment.replace(tzinfo=KYIV_TZ)
    return moment.astimezone(KYIV_TZ)


def is_weekend_kyiv(now: datetime | None = None) -> bool:
    """Субота/неділя за Києвом (для підписів у UI; автопарсинг уже не блокує)."""
    return _kyiv_moment(now).weekday() >= 5


def in_rotation_night(now: datetime | None = None) -> bool:
    """Вікно автопарсингу 01:00–22:00 за Києвом (без урахування вихідних)."""
    moment = _kyiv_moment(now)
    return ROTATION_NIGHT_START_HOUR <= moment.hour < ROTATION_NIGHT_END_HOUR


def parser_auto_rotation_allowed(now: datetime | None = None) -> bool:
    """Автопарсинг: вікно 01:00–22:00 щодня (включно з вихідними) — більше брендів/тиждень."""
    return in_rotation_night(now)


def _next_weekday_on_or_after(day: date) -> date:
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return day


def brands_for_rotation_day(names: list[str], day: int, cycle: int = CYCLE_DAYS) -> list[str]:
    """Рівна частка брендів на один день циклу. Лише для підказки в UI."""
    ordered = sorted(
        {(name or "").strip() for name in names if (name or "").strip() and (name or "").strip() != "—"},
        key=str.lower,
    )
    slot = day % cycle
    return [name for index, name in enumerate(ordered) if index % cycle == slot]


def _parse_parsed_day(value: str | None) -> date | None:
    raw = (value or "").strip()
    if not raw:
        return None
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        return None


def refresh_age_limit(day: date) -> int:
    """П’ятниця забирає бренди, які за вихідні перетнуть CYCLE_DAYS."""
    if day.weekday() == 4:
        return max(1, CYCLE_DAYS - 2)
    return CYCLE_DAYS


def brands_due_for_refresh(
    names: list[str],
    today: date,
    last_parsed: dict[str, str | None] | None = None,
) -> list[str]:
    """Бренди без дати або старші за ліміт. Найдавніші — першими."""
    ordered = sorted(
        {(name or "").strip() for name in names if (name or "").strip() and (name or "").strip() != "—"},
        key=str.lower,
    )
    limit = refresh_age_limit(today)
    lookup = {str(k).strip().lower(): v for k, v in (last_parsed or {}).items()}
    due: list[tuple[date, str, str]] = []
    for name in ordered:
        parsed = _parse_parsed_day(lookup.get(name.lower()))
        age = 10**6 if parsed is None else (today - parsed).days
        if age >= limit:
            due.append((parsed or date.min, name.lower(), name))
    due.sort()
    return [name for _parsed, _key, name in due]


def _last_parsed_map() -> dict[str, str | None]:
    out: dict[str, str | None] = {}
    try:
        for name, row in load_brand_status().items():
            if isinstance(row, dict) and row.get("last_parsed_at"):
                out[name] = row.get("last_parsed_at")
    except Exception:
        logger.exception("Failed to read brand parse dates for rotation")
    return out


def brand_rotation_day(name: str, names: list[str], cycle: int = CYCLE_DAYS) -> int | None:
    ordered = sorted(
        {(item or "").strip() for item in names if (item or "").strip() and (item or "").strip() != "—"},
        key=str.lower,
    )
    needle = (name or "").strip()
    for index, item in enumerate(ordered):
        if item.lower() == needle.lower():
            return index % cycle
    return None


def next_date_for_rotation_day(slot: int, today: date | None = None, cycle: int = CYCLE_DAYS) -> date:
    start = today or _kyiv_today()
    slot = slot % cycle
    for offset in range(0, cycle + 1):
        candidate = start + timedelta(days=offset)
        if candidate.toordinal() % cycle == slot:
            return candidate
    return start


def plan_rotation_update(
    state: dict,
    today: date,
    names: list[str],
    last_parsed: dict[str, str | None] | None = None,
) -> dict | None:
    """Черга на сьогодні: усе, що не парсилось 10+ днів, плюс хвіст учорашньої черги.

    Свіжу чергу з нуля збираємо лише коли pending порожній і built_for != сьогодні.
    """
    today_s = today.isoformat()
    pending = list(state.get("pending") or [])
    built = state.get("built_for")
    due = brands_due_for_refresh(names, today, last_parsed)

    if pending:
        if built == today_s:
            return None
        seen = {(b or "").strip().lower() for b in pending if (b or "").strip()}
        for brand in due:
            key = (brand or "").strip().lower()
            if key and key not in seen:
                pending.append(brand)
                seen.add(key)
        return {
            **state,
            "built_for": today_s,
            "day": 0,
            "cycle_days": CYCLE_DAYS,
            "pending": pending,
            "done": list(state.get("done") or []),
            "skipped": list(state.get("skipped") or []),
            "current": state.get("current"),
            "start_retries": dict(state.get("start_retries") or {}),
            "run_retries": dict(state.get("run_retries") or {}),
        }

    if built == today_s:
        return None

    return {
        "built_for": today_s,
        "day": 0,
        "cycle_days": CYCLE_DAYS,
        "pending": due,
        "done": [],
        "skipped": [],
        "current": None,
        "start_retries": {},
        "run_retries": {},
    }


def _format_kyiv(moment: datetime) -> str:
    local = moment.astimezone(KYIV_TZ) if moment.tzinfo else moment.replace(tzinfo=KYIV_TZ)
    return local.strftime("%d.%m.%Y %H:%M")


def next_rotation_info(
    *,
    brand: str | None = None,
    now: datetime | None = None,
    state: dict | None = None,
    names: list[str] | None = None,
) -> dict:
    """Коли наступне автооновлення і що саме буде в черзі."""
    moment = now or _kyiv_now()
    today = moment.date()
    enabled = names if names is not None else _enabled_brand_names()
    parsed = _last_parsed_map() if names is None else None
    rot = state if state is not None else _load_rotation()
    pending = list(rot.get("pending") or [])
    night = in_rotation_night(moment)
    weekend = is_weekend_kyiv(moment)
    auto_allowed = parser_auto_rotation_allowed(moment)
    live_jobs = _running_parser_jobs()
    running = bool(live_jobs)
    current = (rot.get("current") or "").strip() or None
    if running:
        labels = [
            f"«{job.get('brand') or 'прогін'}» ({LANE_LABELS.get(job.get('lane') or 'remote', '')})"
            for job in live_jobs
        ]
        current = ", ".join(labels)
    night_label = f"{ROTATION_NIGHT_START_HOUR:02d}:00–{ROTATION_NIGHT_END_HOUR:02d}:00"

    def night_start_on(day: date) -> datetime:
        return datetime(
            day.year,
            day.month,
            day.day,
            ROTATION_QUEUE_HOUR,
            20,
            tzinfo=KYIV_TZ,
        )

    brand_slot = brand_rotation_day(brand, enabled) if brand else None
    brand_next_day = None
    if brand:
        last_day = _parse_parsed_day((parsed or {}).get(brand) if parsed else None)
        if last_day is None and parsed is None:
            last_day = _parse_parsed_day(_last_parsed_map().get(brand))
        if last_day is None:
            brand_next_day = _next_weekday_on_or_after(today)
        else:
            brand_next_day = _next_weekday_on_or_after(last_day + timedelta(days=CYCLE_DAYS))

    if running:
        nxt = {
            "kind": "running",
            "at": None,
            "at_label": "зараз",
            "summary": f"Зараз іде {current or 'прогін'}",
            "brands": pending[:8],
            "pending_count": len(pending),
        }
    elif auto_allowed and pending:
        nxt = {
            "kind": "drain",
            "at": moment,
            "at_label": "протягом ~10 хв",
            "summary": f"Наступний у вікні: «{pending[0]}»",
            "brands": pending[:8],
            "pending_count": len(pending),
        }
    elif auto_allowed and moment.hour >= ROTATION_QUEUE_HOUR and rot.get("built_for") != today.isoformat():
        planned = brands_due_for_refresh(enabled, today, parsed)
        at = night_start_on(today)
        if moment > at:
            at = moment
        nxt = {
            "kind": "build",
            "at": at,
            "at_label": _format_kyiv(at),
            "summary": f"Сьогодні в чергу: {len(planned)} бренд(ів) старше {CYCLE_DAYS} дн.",
            "brands": planned[:8],
            "pending_count": len(planned),
        }
    else:
        # День, або ніч уже розібрана / ще до збору черги.
        built_today = rot.get("built_for") == today.isoformat()
        if moment.hour < ROTATION_NIGHT_START_HOUR:
            target_day = today
        elif night and not built_today and moment.hour < ROTATION_QUEUE_HOUR:
            target_day = today
        elif night and built_today and not pending:
            target_day = today + timedelta(days=1)
        elif not night:
            target_day = today + timedelta(days=1)
        else:
            target_day = today
        at = night_start_on(target_day)
        if moment >= at and target_day == today and not built_today:
            at = moment
        planned = brands_due_for_refresh(enabled, target_day, parsed)
        nxt = {
            "kind": "tonight" if target_day == today else "next_night",
            "at": at,
            "at_label": _format_kyiv(at),
            "summary": (
                f"Наступне автооновлення {at.strftime('%d.%m.%Y')} о {at.strftime('%H:%M')} "
                f"(вікно {night_label})"
            ),
            "brands": planned[:8],
            "pending_count": len(planned),
        }

    brand_info = None
    if brand and brand_slot is not None and brand_next_day is not None:
        brand_at = night_start_on(brand_next_day)
        # Якщо бренд уже в сьогоднішній незавершеній черзі — він ще в цьому вікні.
        if brand in pending or (running and current and current.lower() == brand.lower()):
            brand_summary = (
                f"«{brand}» у сьогоднішній черзі"
                + (" — зараз іде" if running and current and current.lower() == brand.lower() else "")
            )
            brand_at_label = "сьогодні"
        elif brand_next_day == today and auto_allowed and moment.hour < ROTATION_NIGHT_END_HOUR:
            brand_summary = f"«{brand}» заплановано на сьогодні"
            brand_at_label = _format_kyiv(brand_at)
        else:
            brand_summary = (
                f"«{brand}» оновлюється кожні {CYCLE_DAYS} дн. — наступне не пізніше "
                f"{brand_next_day.strftime('%d.%m.%Y')}"
            )
            brand_at_label = _format_kyiv(brand_at)
        brand_info = {
            "day": brand_slot + 1,
            "date": brand_next_day.isoformat(),
            "at_label": brand_at_label,
            "summary": brand_summary,
        }

    return {
        "night_label": night_label,
        "in_night": night,
        "weekend": weekend,
        "auto_rotation_allowed": auto_allowed,
        "queue_hour": ROTATION_QUEUE_HOUR,
        "next": {
            **nxt,
            "at_iso": nxt["at"].isoformat(timespec="minutes") if isinstance(nxt.get("at"), datetime) else None,
        },
        "brand": brand_info,
    }


def append_parse_event(
    *,
    level: str,
    message: str,
    brand: str | None = None,
    site: str | None = None,
    kind: str = "job",
) -> None:
    store.append_parse_event(
        ts=datetime.now(KYIV_TZ).isoformat(timespec="seconds"),
        level=level,
        kind=kind,
        brand=brand or None,
        site=site or None,
        message=message,
    )
    _LOG_COUNT_CACHE["at"] = 0.0


def load_parse_log(limit: int = 250) -> list[dict]:
    return store.load_parse_events(limit)


def clear_parse_log() -> None:
    store.clear_parse_events()


def _log_report_problems(report: dict, brand: str | None) -> None:
    buckets: dict[tuple, int] = {}
    rows = [row for row in (report.get("rows") or []) if isinstance(row, dict)]
    for row in rows:
        row_brand = brand or (row.get("brand") or "").strip() or None
        for site, info in (row.get("shops") or {}).items():
            if not isinstance(info, dict):
                continue
            status = info.get("status")
            if status not in ("unavailable", "error"):
                continue
            reason = (info.get("reason") or status or "").strip()
            key = (row_brand, site, reason)
            buckets[key] = buckets.get(key, 0) + 1
    for (row_brand, site, reason), count in sorted(buckets.items(), key=lambda item: ((item[0][0] or ""), item[0][1])):
        append_parse_event(
            level="error",
            kind="shop",
            brand=row_brand,
            site=site,
            message=f"«{site}»: {count} товарів — {reason}",
        )
    total = report.get("total") or len(rows)
    label = brand or "каталог"
    shops = len({key[1] for key in buckets})
    if buckets:
        append_parse_event(
            level="warn",
            kind="job",
            brand=brand,
            message=f"«{label}» зібрано ({total} товарів), магазини з помилками: {shops}",
        )
    else:
        append_parse_event(
            level="info",
            kind="job",
            brand=brand,
            message=f"«{label}» зібрано без помилок магазинів ({total} товарів)",
        )


def _load_rotation() -> dict:
    return store.load_rotation()


def _save_rotation(state: dict) -> None:
    store.save_rotation(state)


def _enabled_brand_names() -> list[str]:
    disabled = disabled_brand_set()
    return [
        name
        for name in catalog_brand_names()
        if name != "—" and name.lower() not in disabled
    ]


def _rotation_busy() -> bool:
    """Немає вільного слота. Мережу тут не чіпаємо — це ще й прапорець для сторінок."""
    return _free_lane_name() is None and bool(_running_parser_jobs())


def _wait_limit_hit(exc: BaseException) -> bool:
    return "ліміт очікування" in str(exc)


def _requeue_unfinished_brand(brand: str, *, at_front: bool = True) -> None:
    """Незавершений бренд знову в нічній черзі, без позначки «зібрано».

    at_front=True — терміново (таймаут 7200с). False — після чанка в кінець,
    щоб між брендами була пауза для магазинів.
    Поза вікном ротації все одно ставимо в pending — advance підхопить уночі.
    """
    brand = (brand or "").strip()
    if not brand:
        return
    try:
        with _ROTATION_LOCK:
            state = _load_rotation()
            pending = [
                item for item in (state.get("pending") or [])
                if (item or "").strip().lower() != brand.lower()
            ]
            if at_front:
                pending.insert(0, brand)
            else:
                pending.append(brand)
            state["pending"] = pending
            state["done"] = [
                item for item in (state.get("done") or [])
                if (item or "").strip().lower() != brand.lower()
            ]
            if (state.get("current") or "").strip().lower() == brand.lower():
                state["current"] = None
            _save_rotation(state)
        place = "перший" if at_front else "в кінці"
        night = " (чекає нічного вікна)" if not parser_auto_rotation_allowed() else ""
        append_parse_event(
            level="warn",
            kind="schedule",
            brand=brand,
            message=f"«{brand}» зібрано не до кінця — знову {place} у черзі{night}",
        )
    except Exception:
        logger.exception("Failed to requeue unfinished brand %s", brand)


def brand_unfinished_count(brand: str, report: dict | None = None) -> int:
    """Скільки SKU ще з «ще не парсилось» (дедлайн / обірваний прохід)."""
    saved = report if isinstance(report, dict) else load_brand_report(brand)
    if not isinstance(saved, dict):
        return 0
    n = 0
    for row in saved.get("rows") or []:
        if not isinstance(row, dict):
            continue
        marked = mark_row_coverage_state(dict(row))
        if marked.get("unfinished") or not row_search_finished(marked):
            n += 1
    return n


def sync_brand_coverage_status(brand: str, report: dict | None = None) -> str | None:
    """done→partial при хвості дедлайнів; partial→done коли покриття зібране."""
    brand = (brand or "").strip()
    if not brand:
        return None
    saved = report if isinstance(report, dict) else load_brand_report(brand)
    status = load_brand_status().get(brand) or {}
    state = (status.get("state") or "").strip()
    if state == "running":
        return state or None
    unfinished = brand_unfinished_count(brand, saved)
    try:
        items = catalog_for_brand(brand)
    except Exception:
        items = []
    has_gaps = unfinished > 0 or report_has_coverage_gaps(saved) or (
        bool(items)
        and isinstance(saved, dict)
        and brand_still_has_unfinished(brand, items, saved)
    )
    if has_gaps and state in ("done", "", "never"):
        _update_brand_status(
            brand,
            state="partial",
            error=None,
            source="coverage_sync",
            total=(status.get("total") or (saved or {}).get("catalog_total")
                   or (saved or {}).get("total")),
        )
        return "partial"
    if not has_gaps and state == "partial":
        _update_brand_status(
            brand,
            state="done",
            error=None,
            source="coverage_sync",
            last_parsed_at=(saved or {}).get("generated_at") or status.get("last_parsed_at"),
            total=(status.get("total") or (saved or {}).get("catalog_total")
                   or (saved or {}).get("total")),
        )
        return "done"
    return state or None


_COVERAGE_SYNC_AT = 0.0
_COVERAGE_SYNC_TTL = 120.0


def reconcile_all_coverage_statuses(*, force: bool = False) -> dict:
    """Масово виставляє partial брендам із хвостом; знімає partial без прогалин.

    Throttled: на list_brands/ротації не частіше ніж раз на 2 хв.
    """
    global _COVERAGE_SYNC_AT
    now = time.monotonic()
    if not force and now - _COVERAGE_SYNC_AT < _COVERAGE_SYNC_TTL:
        return {"skipped": True}
    _COVERAGE_SYNC_AT = now
    flipped_partial = 0
    flipped_done = 0
    unfinished_ranks: list[tuple[int, str]] = []
    try:
        names = _enabled_brand_names()
    except Exception:
        logger.exception("coverage sync: failed to list brands")
        return {"ok": False}
    running = {
        (job.get("brand") or "").strip().lower()
        for job in _running_parser_jobs()
        if (job.get("brand") or "").strip()
    }
    for brand in names:
        if brand.strip().lower() in running:
            continue
        try:
            report = load_brand_report(brand)
            unfinished = brand_unfinished_count(brand, report)
            if unfinished:
                unfinished_ranks.append((unfinished, brand))
            prev = ((load_brand_status().get(brand) or {}).get("state") or "").strip()
            nxt = sync_brand_coverage_status(brand, report)
            if prev != "partial" and nxt == "partial":
                flipped_partial += 1
            elif prev == "partial" and nxt == "done":
                flipped_done += 1
        except Exception:
            logger.exception("coverage sync failed for %s", brand)
    unfinished_ranks.sort(reverse=True)
    if flipped_partial or flipped_done:
        append_parse_event(
            level="info",
            kind="schedule",
            message=(
                f"Синхронізація хвостів: +partial {flipped_partial}, "
                f"готово {flipped_done}, з прогалинами {len(unfinished_ranks)}"
            ),
        )
    return {
        "ok": True,
        "partial": flipped_partial,
        "done": flipped_done,
        "unfinished_brands": unfinished_ranks[:30],
    }


def prioritize_unfinished_in_rotation(state: dict, *, limit: int = 12) -> dict:
    """Ставить бренди з найбільшим хвостом «ще не парсилось» на початок нічної черги."""
    try:
        summary = reconcile_all_coverage_statuses(force=True)
    except Exception:
        logger.exception("Failed to reconcile coverage before prioritize")
        summary = {}
    ranks = list(summary.get("unfinished_brands") or [])
    if not ranks:
        # Якщо throttle скинув — швидко зберемо топ з partial-статусів.
        status = load_brand_status()
        for brand, row in status.items():
            if (row or {}).get("state") != "partial":
                continue
            try:
                n = brand_unfinished_count(brand)
            except Exception:
                n = 0
            if n:
                ranks.append((n, brand))
        ranks.sort(reverse=True)
    if not ranks:
        return state
    pending = list(state.get("pending") or [])
    seen = {(b or "").strip().lower() for b in pending if (b or "").strip()}
    head: list[str] = []
    for _n, brand in ranks[:limit]:
        key = brand.strip().lower()
        if not key or key in seen:
            continue
        head.append(brand)
        seen.add(key)
    if not head:
        return state
    # Прибрати дублікати з хвоста pending, якщо вже були далі в черзі.
    head_l = {b.lower() for b in head}
    rest = [b for b in pending if (b or "").strip().lower() not in head_l]
    new_state = {**state, "pending": head + rest}
    append_parse_event(
        level="info",
        kind="schedule",
        message=(
            "Пріоритет хвостів у черзі: "
            + ", ".join(f"{b}({n})" for n, b in ranks[: min(limit, 8)])
        ),
    )
    return new_state


def _rotation_mark_finished(brand: str, *, ok: bool, error: str | None = None) -> None:
    """Після успіху — у done. Після помилки skipped не чіпаємо (retry робить advance)."""
    brand = (brand or "").strip()
    if not brand:
        return
    try:
        with _ROTATION_LOCK:
            state = _load_rotation()
            current = (state.get("current") or "").strip()
            catchup = (state.get("catchup") or "").strip()
            if catchup.lower() == brand.lower() and current.lower() != brand.lower():
                state["catchup"] = None
                _save_rotation(state)
                return
            if catchup.lower() == brand.lower():
                state["catchup"] = None
            pending = [
                b for b in (state.get("pending") or [])
                if (b or "").strip().lower() != brand.lower()
            ]
            state["pending"] = pending
            if ok:
                done = [
                    b for b in (state.get("done") or [])
                    if (b or "").strip().lower() != brand.lower()
                ]
                done.append(brand)
                skipped = [
                    item for item in (state.get("skipped") or [])
                    if ((item.get("brand") if isinstance(item, dict) else str(item)) or "").strip().lower()
                    != brand.lower()
                ]
                state["done"] = done
                state["skipped"] = skipped
            elif error and current.lower() == brand.lower():
                state["current"] = None
            if ok and current.lower() == brand.lower():
                state["current"] = None
            _save_rotation(state)
    except Exception:
        logger.exception("Failed to mark rotation finished for %s", brand)


def _schedule_night_chain(*, delay: float = 0.4) -> None:
    """Після завершення бренда одразу тягнемо наступний з нічної черги."""
    if not parser_auto_rotation_allowed():
        return

    def _run() -> None:
        time.sleep(delay)
        try:
            result = advance_parser_rotation()
            action = (result or {}).get("action")
            if action == "started":
                logger.info(
                    "Парсер: ланцюжок ночі → «%s», ще %s",
                    result.get("brand"),
                    result.get("left"),
                )
        except Exception:
            logger.exception("Парсер: нічний ланцюжок не вдався")

    threading.Thread(target=_run, name="parser-night-chain", daemon=True).start()


def _trim_job_log() -> None:
    try:
        if not JOB_LOG.is_file() or JOB_LOG.stat().st_size <= _JOB_LOG_MAX_BYTES:
            return
        text = JOB_LOG.read_text(encoding="utf-8", errors="replace")
        JOB_LOG.write_text(text[-_JOB_LOG_MAX_BYTES // 2 :], encoding="utf-8")
    except OSError:
        logger.exception("Failed to trim parser job.log")


def _requeue_failed_night_brand(state: dict, job: dict) -> dict:
    """Якщо нічний бренд упав після старту — один повтор у черзі (не чекати повний цикл)."""
    current = (state.get("current") or "").strip()
    if not current:
        return state
    if job.get("state") != "error":
        return state
    job_brand = (job.get("brand") or "").strip()
    if not job_brand or job_brand.lower() != current.lower():
        return state
    pending = list(state.get("pending") or [])
    if any((b or "").strip().lower() == current.lower() for b in pending):
        return state
    retries = dict(state.get("run_retries") or {})
    used = int(retries.get(current) or 0)
    if used >= 1:
        return state
    retries[current] = used + 1
    pending.insert(0, current)
    state = dict(state)
    state["pending"] = pending
    state["run_retries"] = retries
    append_parse_event(
        level="warn",
        kind="schedule",
        brand=current,
        message=f"«{current}» упав уночі — повтор у черзі (спроба {used + 1})",
    )
    return state


def _note_start_retry(state: dict, brand: str, *, max_retries: int = 2) -> tuple[dict, bool]:
    """Повернути бренд у кінець черги при тимчасовій помилці старту. True = ще буде retry."""
    retries = dict(state.get("start_retries") or {})
    used = int(retries.get(brand) or 0)
    if used >= max_retries:
        return state, False
    retries[brand] = used + 1
    pending = list(state.get("pending") or [])
    pending.append(brand)
    state = dict(state)
    state["pending"] = pending
    state["start_retries"] = retries
    return state, True


def rotation_overview(*, brand: str | None = None) -> dict:
    today = _kyiv_today()
    slot = today.toordinal() % CYCLE_DAYS
    try:
        names = _enabled_brand_names()
    except Exception:
        logger.exception("Failed to list brands for parser rotation")
        names = []
    state = _load_rotation()
    running = _rotation_busy()
    schedule = next_rotation_info(brand=brand, state=state, names=names)
    return {
        "cycle_days": CYCLE_DAYS,
        "day": slot + 1,
        "today": today.isoformat(),
        "today_brands": brands_for_rotation_day(names, slot),
        "per_day": [
            {
                "day": index + 1,
                "count": len(brands_for_rotation_day(names, index)),
                "active": index == slot,
            }
            for index in range(CYCLE_DAYS)
        ],
        "pending": list(state.get("pending") or []),
        "current": state.get("current"),
        "catchup": state.get("catchup"),
        "catchup_days": CATCHUP_DAYS,
        "built_for": state.get("built_for"),
        "running": running,
        "enabled_total": len(names),
        "night_label": schedule["night_label"],
        "in_night": schedule["in_night"],
        "weekend": schedule.get("weekend"),
        "auto_rotation_allowed": schedule.get("auto_rotation_allowed"),
        "queue_hour": schedule["queue_hour"],
        "next": schedule["next"],
        "brand_schedule": schedule.get("brand"),
    }


def next_catchup_brand(
    names: list[str],
    *,
    skip: set[str] | None = None,
    today: date | None = None,
) -> tuple[str | None, int]:
    """Бренд із найбільшим хвостом: unfinished×3 + catchup SKU."""
    blocked = {item.strip().lower() for item in (skip or set()) if (item or "").strip()}
    moment = today or _kyiv_today()
    catalog = load_catalog()
    best_name: str | None = None
    best_count = 0
    for name in names:
        if not (name or "").strip() or name.strip().lower() in blocked:
            continue
        needle = name.strip().lower()
        items = [p for p in catalog if (p.get("brand") or "").strip().lower() == needle]
        try:
            unfinished = brand_unfinished_count(name)
        except Exception:
            unfinished = 0
        catchup_n = len(catchup_brand_products(name, items, today=moment))
        # Дедлайн-хвіст важливіший за звичайний age-catchup.
        count = catchup_n + unfinished * 3
        if count > best_count:
            best_name, best_count = name, count
    return best_name, best_count


def _maybe_start_catchup(state: dict, names: list[str]) -> str | None:
    """Вільний парсер добирає те, що основний прогін пропустив за останні 5 днів."""
    try:
        lane, _why = _pick_lane()
        if not lane:
            return None
        skip: set[str] = set()
        for job in _running_parser_jobs():
            brand = (job.get("brand") or "").strip().lower()
            if brand:
                skip.add(brand)
        current = (state.get("current") or "").strip().lower()
        if current:
            skip.add(current)
        recorded = (state.get("catchup") or "").strip()
        if recorded and recorded.lower() in skip:
            return None
        try:
            reconcile_all_coverage_statuses(force=False)
        except Exception:
            logger.exception("catchup: coverage sync failed")
        brand, count = next_catchup_brand(names, skip=skip)
        if not brand:
            if recorded:
                state["catchup"] = None
                _save_rotation(state)
            return None
        try:
            sync_brand_coverage_status(brand)
        except Exception:
            logger.exception("catchup: failed to mark %s partial", brand)
        status, code = start_report(brand=brand, catchup=True)
        if code != 200:
            return None
        state["catchup"] = brand
        _save_rotation(state)
        append_parse_event(
            level="info",
            kind="schedule",
            brand=brand,
            message=(
                f"Допарсер «{brand}» ({LANE_LABELS.get(status.get('lane') or lane, lane)}): "
                f"пріоритет {count} (хвіст + catchup {CATCHUP_DAYS} дн.)"
            ),
        )
        return brand
    except Exception:
        logger.exception("Catch-up parser did not start")
        return None


def advance_parser_rotation() -> dict:
    """Щодня 01:00–22:00: черга дня і один бренд, коли парсер вільний."""
    try:
        return _advance_parser_rotation_locked()
    except Exception as exc:
        logger.exception("advance_parser_rotation failed")
        try:
            append_parse_event(
                level="error",
                kind="schedule",
                message=f"Планувальник парсера: {exc}",
            )
        except Exception:
            pass
        return {"action": "error", "error": str(exc)}


def _advance_parser_rotation_locked() -> dict:
    with _ROTATION_LOCK:
        state = _load_rotation()
        now = _kyiv_now()
        if not in_rotation_night(now):
            return {
                "action": "daytime",
                "next": next_rotation_info(state=state, now=now).get("next"),
            }
        # Спочатку reclaim зомбі running → error, інакше черга може «висити».
        job = report_status()
        if not _rotation_busy():
            resolved = _resolve_job_payload(
                {k: v for k, v in job.items() if k != "row"},
                persist=True,
            )
            if resolved.get("state") != job.get("state"):
                job = resolved
        state = _requeue_failed_night_brand(state, job)
        _save_rotation(state)
        if _rotation_busy():
            live = report_status()
            return {"action": "busy", "brand": live.get("brand") or state.get("current")}
        today = now.date()
        today_s = today.isoformat()
        names = _enabled_brand_names()
        parsed_map = _last_parsed_map()
        if int(state.get("cycle_days") or 0) != CYCLE_DAYS:
            state["built_for"] = None
            state["cycle_days"] = CYCLE_DAYS
        pending_before = list(state.get("pending") or [])
        built = state.get("built_for")
        planned = None
        if pending_before and built != today_s:
            planned = plan_rotation_update(state, today, names, parsed_map)
        elif not pending_before and built != today_s and now.hour >= ROTATION_QUEUE_HOUR:
            planned = plan_rotation_update(state, today, names, parsed_map)
        if planned is not None:
            carry = bool(pending_before and built != today_s)
            prev = state.get("built_for")
            if not carry and prev:
                try:
                    gap = (today - date.fromisoformat(str(prev))).days
                except ValueError:
                    gap = 0
                if gap > 1:
                    append_parse_event(
                        level="warn",
                        kind="schedule",
                        message=(
                            f"Попередня черга завершилась із запізненням на {gap} дн. "
                            "Незавершені бренди доповнюються в наступні ночі."
                        ),
                    )
            state = prioritize_unfinished_in_rotation(planned, limit=15)
            _save_rotation(state)
            pending_n = len(state.get("pending") or [])
            msg = (
                f"Черга парсера на {today.isoformat()}: бренди старше {CYCLE_DAYS} дн., "
                f"брендів {pending_n} (вікно {ROTATION_NIGHT_START_HOUR:02d}:00–"
                f"{ROTATION_NIGHT_END_HOUR:02d}:00)"
            )
            if carry:
                msg = f"Доробка черги + слот дня: {pending_n} бренд(ів). " + msg
            append_parse_event(level="info", kind="schedule", message=msg)
        pending = list(state.get("pending") or [])
        if not pending:
            caught = _maybe_start_catchup(state, names)
            if caught:
                return {"action": "catchup", "brand": caught}
            return {"action": "empty"}
        attempts = 0
        while pending and attempts < 8:
            attempts += 1
            brand = pending.pop(0)
            state["pending"] = pending
            state["current"] = brand
            _save_rotation(state)
            status, code = start_report(brand=brand)
            if code == 200:
                append_parse_event(
                    level="info",
                    kind="schedule",
                    brand=brand,
                    message=(
                        f"Автозапуск «{brand}» ({LANE_LABELS.get(status.get('lane') or '', '')}). "
                        f"У черзі ще {len(pending)}"
                    ),
                )
                more, _why = _pick_lane()
                caught = _maybe_start_catchup(state, names) if more else None
                if caught:
                    return {
                        "action": "started",
                        "brand": brand,
                        "left": len(pending),
                        "catchup": caught,
                    }
                more, _why = _pick_lane()
                if more and pending:
                    continue
                return {"action": "started", "brand": brand, "left": len(pending)}
            if code == 409:
                pending.insert(0, brand)
                state["pending"] = pending
                state["current"] = status.get("brand") or state.get("current")
                _save_rotation(state)
                return {"action": "busy", "brand": state.get("current")}
            # 5xx / раптовий краш старту — не викидаємо бренд з ночі одразу.
            if code >= 500:
                state, again = _note_start_retry(state, brand, max_retries=2)
                pending = list(state.get("pending") or [])
                _save_rotation(state)
                if again:
                    append_parse_event(
                        level="warn",
                        kind="schedule",
                        brand=brand,
                        message=(
                            f"Старт «{brand}» не вдався — буде повтор у черзі. "
                            f"{status.get('error') or ''}"
                        ).strip(),
                    )
                    continue
            skipped = list(state.get("skipped") or [])
            skipped.append({"brand": brand, "error": status.get("error")})
            state["skipped"] = skipped[-40:]
            state["pending"] = pending
            _save_rotation(state)
            append_parse_event(
                level="warn",
                kind="schedule",
                brand=brand,
                message=status.get("error") or f"Пропущено «{brand}»",
            )
        return {"action": "skipped"}


def _kill_parser_process(pid: int | None) -> None:
    """Зупинити фоновий run_brand_job. Чужий процес не чіпаємо."""
    if not pid or int(pid) == os.getpid() or not _parser_process_alive(pid):
        return
    pid = int(pid)
    try:
        pgid = os.getpgid(pid)
    except OSError:
        pgid = pid
    same_group = False
    try:
        same_group = pgid == os.getpgrp()
    except OSError:
        same_group = True
    sig = signal.SIGTERM
    try:
        if same_group:
            os.kill(pid, sig)
        else:
            os.killpg(pgid, sig)
    except OSError:
        return
    deadline = time.time() + 2.0
    while time.time() < deadline and _pid_alive(pid):
        time.sleep(0.1)
    if not _pid_alive(pid):
        return
    try:
        if same_group:
            os.kill(pid, signal.SIGKILL)
        else:
            os.killpg(pgid, signal.SIGKILL)
    except OSError:
        pass


def _save_stopped_brand_report(brand: str | None, lane: str | None = None) -> None:
    """Зберегти вже зібрані ціни, щоб зупинка не стирала таблицю."""
    if not brand:
        return
    catalog = catalog_for_brand(brand)
    scope = brand_slug(brand)
    by_id: dict[Any, dict] = {}
    for r in store.load_live_rows(lane):
        if isinstance(r, dict) and r.get("id") is not None:
            by_id[r["id"]] = r
    for r in _LIVE_ROWS.values():
        if isinstance(r, dict) and r.get("id") is not None:
            by_id[r["id"]] = r
    if not by_id:
        prev = store.load_report(scope)
        if prev and (prev.get("rows") or []):
            return
        return
    report = build_merged_brand_report(
        scope,
        catalog,
        by_id,
        partial=True,
    )
    report["stopped"] = True
    store.save_report(scope, report)
    _update_brand_status(
        brand,
        state="done",
        last_parsed_at=report.get("generated_at"),
        total=report.get("catalog_total") or len(catalog),
        source="brand_report",
        error=None,
    )
    sync_brand_coverage_status(brand, report)


def stop_report(*, brand: str | None = None, lane: str | None = None) -> tuple[dict, int]:
    """Зупинити поточний прогін: локальний процес і scrape на worker."""
    jobs = [job for job in store.load_all_jobs() if job.get("state") == "running"]
    if brand:
        jobs = [job for job in jobs if (job.get("brand") or "").strip().lower() == brand.strip().lower()]
    elif lane:
        jobs = [job for job in jobs if (job.get("lane") or "remote") == lane]
    if not jobs:
        return {"state": "idle", "error": "Парсер зараз не працює"}, 409
    job = jobs[0]
    job_brand = (job.get("brand") or "").strip()
    lane = job.get("lane") or "remote"

    remote_id = (job.get("remote_job_id") or "").strip()
    if remote_id:
        try:
            from web.parser_worker_client import cancel_catalog_job

            cancelled_remote = cancel_catalog_job(remote_id, base_url=_lane_base_url(lane) or None)
        except Exception:
            logger.exception("Failed to cancel remote parser job %s", remote_id)
            cancelled_remote = False
        if not cancelled_remote:
            # Воркер не відповів (рестарт, мережа). Локальний статус все одно знімаємо,
            # інакше UI вічно лишається «running» після Stop.
            logger.warning(
                "Stop %s: worker не підтвердив cancel job %s — знімаємо локальний прогін",
                job_brand or lane,
                remote_id,
            )
    _kill_parser_process(job.get("pid"))
    stopped = {
        **{k: v for k, v in job.items() if k != "row"},
        "state": "cancelled",
        "phase": "cancelled",
        "error": "Зупинено вручну",
        "product": "зупинено",
        "lane": lane,
        "updated_epoch": time.time(),
    }
    store.save_job(stopped, lane=lane)
    global _REPORT_STATUS
    _REPORT_STATUS = dict(stopped)
    try:
        _save_stopped_brand_report(job_brand or brand, lane)
    except Exception:
        logger.exception("Failed to save report after parser stop")
    try:
        rot = _load_rotation()
        current = (rot.get("current") or "").strip()
        if not job_brand or current.lower() == job_brand.lower():
            rot["current"] = None
            _save_rotation(rot)
    except Exception:
        logger.exception("Failed to clear rotation after parser stop")
    append_parse_event(
        level="warn",
        kind="job",
        brand=job_brand or brand,
        message="Парсинг зупинено вручну",
    )
    return dict(stopped), 200


def restart_report(*, brand: str | None = None, lane: str | None = None) -> tuple[dict, int]:
    """Зупинити поточний прогін цього бренда і одразу запустити його знову."""
    status, code = stop_report(brand=brand, lane=lane)
    if code >= 500 or (code >= 400 and code != 409):
        return status, code
    return start_report(
        brand=brand or (status.get("brand") or None),
        lane=lane,
        replace_busy=True,
        fresh=True,
    )


def _release_running_for_new_start() -> bool:
    """Зняти живі прогони, щоб ручний старт не впирався в зайнятий worker."""
    from web.parser_worker_client import cancel_catalog_job

    freed = False
    for job in list(store.load_all_jobs()):
        if job.get("state") != "running":
            continue
        remote_id = (job.get("remote_job_id") or "").strip()
        lane = job.get("lane") or "remote"
        cancelled = False
        if remote_id:
            cancelled = cancel_catalog_job(remote_id, base_url=_lane_base_url(lane) or None)
        if not cancelled and not remote_id:
            cancelled = True
        if not cancelled:
            continue
        _kill_parser_process(job.get("pid"))
        store.save_job(
            {
                **{k: v for k, v in job.items() if k != "row"},
                "state": "cancelled",
                "phase": "cancelled",
                "error": "Зупинено перед новим запуском",
                "product": "зупинено",
                "lane": lane,
                "updated_epoch": time.time(),
            },
            lane=lane,
        )
        freed = True
    return freed


def start_report(
    *,
    brand: str | None = None,
    lane: str | None = None,
    replace_busy: bool = False,
    fresh: bool = False,
    only_unparsed: bool = False,
    catchup: bool = False,
) -> tuple[dict, int]:
    """Запускає парсинг окремим процесом. Віддалений і локальний парсери можуть іти разом."""
    global _REPORT_STATUS, _LIVE_ROWS, _LIVE_BRAND, _JOB_LOG_HANDLE
    with _REPORT_LOCK:
        running = _running_parser_jobs()
        if brand is None and running:
            message = "Повний каталог не запускається, поки вже йде збір бренду."
            return {"state": "running", "error": message}, 409
        if any(not (job.get("brand") or "").strip() for job in running):
            message = "Зараз іде повний каталог. Зачекайте, поки він завершиться."
            return {"state": "running", "error": message}, 409
        if brand and any((job.get("brand") or "").strip().lower() == brand.strip().lower() for job in running):
            message = f"«{brand}» уже парситься."
            return {"state": "running", "error": message, "brand": brand}, 409
        if lane:
            if any((job.get("lane") or "remote") == lane for job in running):
                message = f"Парсер «{LANE_LABELS.get(lane, lane)}» уже зайнятий."
                return {"state": "running", "error": message}, 409
            picked, why = lane, ""
            url = _lane_base_url(lane)
            if url:
                from web.parser_worker_client import settle_worker_slot, worker_reachable

                ok, reason = worker_reachable(url, timeout=4)
                if not ok:
                    picked, why = None, f"{LANE_LABELS.get(lane, lane)}: {reason}"
                else:
                    slot, detail = settle_worker_slot(url, timeout=4)
                    if slot == "busy":
                        picked, why = None, f"{LANE_LABELS.get(lane, lane)}: {detail}"
        else:
            picked, why = _pick_lane(running)
        if not picked and replace_busy:
            released = _release_running_for_new_start()
            running = _running_parser_jobs()
            picked, why = _pick_lane(running)
            if not picked and (released or not running):
                picked = _first_reachable_lane()
        if not picked:
            append_parse_event(level="warn", kind="job", brand=brand, message=why)
            return {"state": "running", "error": why or "Немає вільного парсера"}, 409
        lane = picked
        catalog = load_catalog(force=True)
        disabled = disabled_brand_set()
        if brand:
            if brand.strip().lower() in disabled:
                message = f"Бренд «{brand}» вимкнено з парсингу. Увімкніть його в списку брендів."
                append_parse_event(level="warn", kind="job", brand=brand, message=message)
                return {"state": "error", "error": message}, 400
            brand_l = brand.strip().lower()
            items = [p for p in catalog if (p.get("brand") or "").strip().lower() == brand_l]
            total = len(items)
            if total == 0:
                message = f"У каталозі немає товарів бренду «{brand}»"
                append_parse_event(level="error", kind="job", brand=brand, message=message)
                return {"state": "error", "error": message}, 400
            if catchup and not fresh:
                pending = catchup_brand_products(brand, items)
                if not pending:
                    message = f"У «{brand}» немає товарів без проходу за {CATCHUP_DAYS} днів"
                    append_parse_event(level="info", kind="job", brand=brand, message=message)
                    return {"state": "done", "error": message, "brand": brand}, 400
                total = len(pending)
            elif only_unparsed and not fresh:
                pending = unparsed_brand_products(brand, items)
                if not pending:
                    message = f"У «{brand}» немає товарів, які ще не парсились"
                    append_parse_event(level="info", kind="job", brand=brand, message=message)
                    return {"state": "done", "error": message, "brand": brand}, 400
                total = len(pending)
        else:
            items = [p for p in catalog if (p.get("brand") or "").strip().lower() not in disabled]
            total = len(items)
            if total == 0:
                message = "Немає увімкнених брендів для парсингу"
                append_parse_event(level="error", kind="job", brand=brand, message=message)
                return {"state": "error", "error": message}, 400
        script = PARSER_ROOT / "scripts" / "run_brand_job.py"
        now = time.time()
        status = {
            "state": "running",
            "phase": "starting",
            "current": 0,
            "total": total,
            "brand": brand,
            "lane": lane,
            "lane_label": LANE_LABELS.get(lane, lane),
            "product": "запуск у фоні…",
            "visible": 0,
            "live_count": 0,
            "started_epoch": now,
            "updated_epoch": now,
        }
        try:
            JOBS_DIR.mkdir(parents=True, exist_ok=True)
            store.clear_live_rows(lane)
            _trim_job_log()
            if _JOB_LOG_HANDLE is not None:
                try:
                    _JOB_LOG_HANDLE.close()
                except OSError:
                    pass
            _JOB_LOG_HANDLE = open(JOB_LOG, "a", encoding="utf-8")
            _JOB_LOG_HANDLE.write(f"\n--- start {datetime.now().isoformat(timespec='seconds')} brand={brand or '*'} ---\n")
            _JOB_LOG_HANDLE.flush()
            def _low_priority() -> None:
                try:
                    os.nice(12)
                except OSError:
                    pass

            cmd = [sys.executable, "-u", str(script), brand or "", lane]
            if fresh:
                cmd.append("fresh")
            elif catchup:
                cmd.append("catchup")
            elif only_unparsed:
                cmd.append("unparsed")
            proc = subprocess.Popen(
                cmd,
                cwd=str(ROOT),
                start_new_session=True,
                stdout=_JOB_LOG_HANDLE,
                stderr=subprocess.STDOUT,
                preexec_fn=_low_priority,
            )
        except OSError as exc:
            logger.exception("Failed to start parser process")
            append_parse_event(
                level="error",
                kind="job",
                brand=brand,
                message=f"Не вдалося запустити фоновий парсинг: {exc}",
            )
            return {"state": "error", "error": f"Не вдалося запустити фоновий парсинг: {exc}"}, 500
        status["pid"] = proc.pid
        store.save_job(status)
        _LIVE_ROWS = {}
        _LIVE_BRAND = brand
        _REPORT_STATUS = dict(status)
        boot_error = _confirm_worker_started(proc, status, lane=lane)
        if boot_error:
            err_status = {
                **status,
                "state": "error",
                "phase": "error",
                "error": boot_error,
                "updated_epoch": time.time(),
            }
            store.save_job(err_status)
            _REPORT_STATUS = dict(err_status)
            append_parse_event(level="error", kind="job", brand=brand, message=boot_error)
            return dict(err_status), 500
        # Щоб у блоці розкладу було видно актуальний бренд (не застарілий з ротації).
        if brand:
            try:
                rot = _load_rotation()
                if (rot.get("current") or "").strip() != brand:
                    rot["current"] = brand
                    _save_rotation(rot)
            except Exception:
                logger.exception("Failed to sync rotation.current after manual start")
    return dict(status), 200


def _job_log_tail(lines: int = 40) -> str:
    try:
        if not JOB_LOG.is_file():
            return ""
        text = JOB_LOG.read_text(encoding="utf-8", errors="replace")
        parts = text.strip().splitlines()
        return "\n".join(parts[-lines:])
    except OSError:
        return ""


def _confirm_worker_started(proc: subprocess.Popen, status: dict, *, timeout: float = 5.0, lane: str | None = None) -> str | None:
    """None = воркер живий. Інакше текст помилки (процес упав під час буту)."""
    expected_pid = int(status.get("pid") or 0)
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            break
        disk = store.load_job(lane or status.get("lane")) or {}
        disk_pid = int(disk.get("pid") or 0)
        if disk.get("state") == "error" and disk_pid == expected_pid:
            return str(disk.get("error") or "Воркер завершився з помилкою під час старту")
        if disk_pid == expected_pid and disk.get("state") == "running":
            product = (disk.get("product") or "").strip()
            phase = (disk.get("phase") or "").strip()
            # Heartbeat з run_brand_job або вже products.
            if product == "воркер стартував…" or phase in {"products", "brand_check", "done"}:
                return None
            if float(disk.get("updated_epoch") or 0) > float(status.get("updated_epoch") or 0) + 0.05:
                return None
        time.sleep(0.2)
    if proc.poll() is None and _pid_alive(expected_pid):
        # Повільний імпорт — процес ще живий, вважаємо старт успішним.
        return None
    tip = _job_log_tail(40)
    message = "Фоновий процес зупинився одразу після старту. Перевірте логи парсера."
    if tip:
        message = f"{message} Останні рядки: {tip[-280:]}"
    return message


def parsed_at_datetime(value: str | None) -> datetime | None:
    """Останній парсинг бренду (Europe/Kyiv для наївних дат з БД)."""
    if not value or not str(value).strip():
        return None
    try:
        raw = str(value).replace("Z", "+00:00")
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=KYIV_TZ)
        else:
            dt = dt.astimezone(KYIV_TZ)
        return dt
    except ValueError:
        return None


def parsed_at_timestamp(value: str | None) -> int | None:
    dt = parsed_at_datetime(value)
    return int(dt.timestamp()) if dt else None


def format_parsed_at(value: str | None) -> str:
    dt = parsed_at_datetime(value)
    if not dt:
        return "Ще не парсився" if not value else str(value)
    return dt.strftime("%d.%m.%Y %H:%M")
