"""Webshare-проксі для парсера (той самий пул, що в Carbot).

Синхронний шар під requests: на 403/капчу/блок міняємо IP і повторюємо запит.
Ключ: WEBSHARE_API_KEY або готовий SEARCH_PROXY_URL / PARSER_PROXY_URL.

Оптимізації:
- sticky IP на хост (один магазин не скидає IP іншого);
- один lock на API Webshare (без stampede з 8×N потоків);
- довгий кеш Proxy List;
- warm_proxy_pool() на старті бренду.
"""
from __future__ import annotations

import logging
import os
import random
import threading
import time
from typing import Any, Optional
from urllib.parse import quote, urlparse

import requests

logger = logging.getLogger(__name__)

_WEBSHARE_CONFIG_URL = "https://proxy.webshare.io/api/v2/proxy/config/"
_WEBSHARE_LIST_URL = "https://proxy.webshare.io/api/v2/proxy/list/"
_CRED_TTL_SECONDS = 6 * 3600
_LIST_TTL_SECONDS = 5 * 60
_STICKY_TTL_SECONDS = 10 * 60
_DEAD_TTL_SECONDS = 20 * 60
_HOST_PROXY_TTL = 30 * 60

_rotating_cache: tuple[float, str] | None = None
_list_cache: tuple[float, list[str]] | None = None
_dead_until: dict[str, float] = {}
# Хост → (ts, proxy_url). Різні магазини тримають свої sticky IP.
_host_sticky: dict[str, tuple[float, str]] = {}
# Хости, які вже різали прямий IP у цьому процесі — далі одразу через проксі.
_host_prefer_proxy: dict[str, float] = {}

_api_lock = threading.Lock()
_state_lock = threading.Lock()

_BLOCK_MARKERS = (
    "cf-challenge",
    "just a moment",
    "captcha",
    "access denied",
    "перевірка безпеки",
    "cloudflare",
    "attention required",
    "enable javascript",
    "bot detection",
)


def redact_proxy_url(url: str | None) -> str:
    text = (url or "").strip()
    if not text:
        return ""
    parsed = urlparse(text)
    host = parsed.hostname or ""
    port = f":{parsed.port}" if parsed.port else ""
    return f"{parsed.scheme or 'http'}://***@{host}{port}"


def _env(*names: str) -> str:
    for name in names:
        value = (os.getenv(name) or "").strip()
        if value:
            return value
    return ""


def _explicit_proxy_url() -> str | None:
    text = _env("PARSER_PROXY_URL", "SEARCH_PROXY_URL", "OLX_PROXY_URL")
    return text or None


def _webshare_api_key() -> str:
    return _env("WEBSHARE_API_KEY", "PARSER_WEBSHARE_API_KEY")


def _country_code() -> str:
    return (_env("WEBSHARE_PROXY_COUNTRY", "PARSER_PROXY_COUNTRY") or "UA").lower()


def _proxy_mode() -> str:
    raw = (_env("WEBSHARE_PROXY_MODE", "PARSER_PROXY_MODE") or "direct").lower()
    return "rotate" if raw in {"rotate", "rotating", "backbone"} else "direct"


def proxy_configured() -> bool:
    return bool(_explicit_proxy_url() or _webshare_api_key())


def requests_proxies(proxy_url: str | None) -> dict[str, str] | None:
    text = (proxy_url or "").strip()
    if not text:
        return None
    return {"http": text, "https": text}


def response_looks_blocked(status: int, text: str = "") -> bool:
    # 503 часто тимчасовий у магазину — теж варто спробувати інший IP.
    if status in (401, 403, 407, 429, 503):
        return True
    sample = (text or "")[:4000].lower()
    return any(marker in sample for marker in _BLOCK_MARKERS)


def _norm_host(host: str) -> str:
    return (host or "").strip().lower()


def host_prefers_proxy(host: str) -> bool:
    host = _norm_host(host)
    if not host:
        return False
    with _state_lock:
        until = _host_prefer_proxy.get(host, 0.0)
        if until and time.monotonic() < until:
            return True
        if until:
            _host_prefer_proxy.pop(host, None)
        return False


def mark_host_needs_proxy(host: str) -> None:
    host = _norm_host(host)
    if not host:
        return
    with _state_lock:
        _host_prefer_proxy[host] = time.monotonic() + _HOST_PROXY_TTL
    logger.info("Host %s → наступні запити через проксі (%ss)", host, _HOST_PROXY_TTL)


def clear_host_proxy_preference(host: str | None = None) -> None:
    with _state_lock:
        if host:
            _host_prefer_proxy.pop(_norm_host(host), None)
            _host_sticky.pop(_norm_host(host), None)
        else:
            _host_prefer_proxy.clear()
            _host_sticky.clear()


def invalidate_sticky_proxy(host: str | None = None) -> None:
    """Позначити sticky IP мертвим. Без host — усі sticky цього процесу."""
    with _state_lock:
        if host:
            key = _norm_host(host)
            entry = _host_sticky.pop(key, None)
            if entry:
                _mark_dead_unlocked(entry[1])
            return
        for _h, (_ts, url) in list(_host_sticky.items()):
            _mark_dead_unlocked(url)
        _host_sticky.clear()
        # Старий глобальний список теж скинемо — візьмемо свіжий пул.
        global _list_cache
        _list_cache = None


def _mark_dead_unlocked(url: str) -> None:
    if not url:
        return
    _dead_until[url] = time.monotonic() + _DEAD_TTL_SECONDS
    logger.info("Webshare proxy cooldown %s", redact_proxy_url(url))


def _mark_dead(url: str) -> None:
    with _state_lock:
        _mark_dead_unlocked(url)


def _cooldown_set() -> set[str]:
    now = time.monotonic()
    with _state_lock:
        for url, until in list(_dead_until.items()):
            if until <= now:
                _dead_until.pop(url, None)
        return set(_dead_until)


def _cache_get(cache: tuple[float, Any] | None, ttl: float) -> Any | None:
    if cache and time.monotonic() - cache[0] < ttl:
        return cache[1]
    return None


def _proxy_url(username: str, password: str, host: str, port: int) -> str:
    return f"http://{quote(username, safe='')}:{quote(password, safe='')}@{host}:{int(port)}"


def _pick_direct_url(urls: list[str], *, exclude: set[str] | None = None) -> str | None:
    blocked = exclude or set()
    pool = [item for item in urls if item and item not in blocked]
    return random.choice(pool) if pool else None


def resolve_proxy_url(*, sticky: bool = False, host: str = "") -> str | None:
    """Direct Proxy List (UA), fallback на rotating endpoint. Sticky — на host."""
    explicit = _explicit_proxy_url()
    if explicit:
        return explicit
    if not _webshare_api_key():
        return None

    host_key = _norm_host(host)
    blocked = _cooldown_set()

    if sticky and host_key:
        with _state_lock:
            cached = _host_sticky.get(host_key)
        if cached and time.monotonic() - cached[0] < _STICKY_TTL_SECONDS and cached[1] not in blocked:
            return cached[1]
        if cached:
            blocked.add(cached[1])

    chosen: str | None = None
    if _proxy_mode() == "direct":
        urls = _webshare_direct_urls()
        chosen = _pick_direct_url(urls, exclude=blocked)
        if not chosen:
            urls = _webshare_direct_urls(force=True)
            chosen = _pick_direct_url(urls, exclude=blocked)
    if not chosen:
        chosen = _webshare_rotating_url()

    if sticky and chosen and host_key:
        with _state_lock:
            _host_sticky[host_key] = (time.monotonic(), chosen)
    return chosen


def _webshare_rotating_url() -> str | None:
    global _rotating_cache
    with _api_lock:
        cached = _cache_get(_rotating_cache, _CRED_TTL_SECONDS)
        if cached:
            return cached
        payload = _webshare_json("GET", _WEBSHARE_CONFIG_URL)
        if not isinstance(payload, dict):
            return None
        username = str(payload.get("username") or "").strip()
        password = str(payload.get("password") or "").strip()
        if not username or not password:
            return None
        url = _proxy_url(f"{username}-{_country_code()}-rotate", password, "p.webshare.io", 80)
        _rotating_cache = (time.monotonic(), url)
        logger.info("Webshare rotating proxy ready country=%s", _country_code().upper())
        return url


def _webshare_direct_urls(*, force: bool = False) -> list[str]:
    global _list_cache
    with _api_lock:
        if not force:
            cached = _cache_get(_list_cache, _LIST_TTL_SECONDS)
            if cached:
                return list(cached)
        country = _country_code()
        payload = _webshare_json(
            "GET",
            _WEBSHARE_LIST_URL,
            params={
                "mode": "direct",
                "page": 1,
                "page_size": 100,
                "country_code__in": country.upper(),
            },
        )
        if not isinstance(payload, dict) or not payload.get("results"):
            payload = _webshare_json(
                "GET",
                _WEBSHARE_LIST_URL,
                params={"mode": "direct", "page": 1, "page_size": 100},
            )
        if not isinstance(payload, dict):
            return []
        urls: list[str] = []
        for row in payload.get("results") or []:
            if not isinstance(row, dict) or row.get("valid") is False:
                continue
            row_country = str(row.get("country_code") or "").strip().lower()
            if row_country and row_country != country:
                continue
            host = str(row.get("proxy_address") or "").strip()
            if not host or host == "p.webshare.io":
                continue
            port = row.get("port") or 80
            username = str(row.get("username") or "").strip()
            password = str(row.get("password") or "").strip()
            if not username or not password:
                continue
            urls.append(_proxy_url(username, password, host, int(port)))
        if urls:
            _list_cache = (time.monotonic(), urls)
            logger.info("Webshare Proxy List loaded count=%s country=%s", len(urls), country.upper())
        return list(urls)


def _webshare_json(method: str, url: str, *, params: dict | None = None) -> Any | None:
    key = _webshare_api_key()
    if not key:
        return None
    try:
        # API завжди напряму: trust_env=False ігнорує HTTP(S)_PROXY з оточення/sandbox.
        with requests.Session() as session:
            session.trust_env = False
            response = session.request(
                method,
                url,
                headers={"Authorization": f"Token {key}"},
                params=params,
                timeout=15,
            )
        if response.status_code == 400:
            return None
        response.raise_for_status()
        return response.json()
    except Exception as exc:
        logger.warning("Webshare API request failed url=%s err=%s", url, exc)
        return None


def acquire_proxy(*, sticky: bool = True, rotate: bool = False, host: str = "") -> Optional[str]:
    if rotate:
        invalidate_sticky_proxy(host or None)
    return resolve_proxy_url(sticky=sticky, host=host)


def warm_proxy_pool() -> int:
    """Підвантажити Proxy List один раз на старті бренду. Повертає розмір пулу."""
    if _explicit_proxy_url():
        return 1
    if not _webshare_api_key():
        return 0
    urls = _webshare_direct_urls()
    if not urls:
        rotating = _webshare_rotating_url()
        return 1 if rotating else 0
    return len(urls)


def proxy_pool_size() -> int:
    cached = _cache_get(_list_cache, _LIST_TTL_SECONDS)
    if cached:
        return len(cached)
    if _explicit_proxy_url() or _cache_get(_rotating_cache, _CRED_TTL_SECONDS):
        return 1
    return 0
