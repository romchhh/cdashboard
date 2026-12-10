#!/usr/bin/env python3
"""Послідовний локальний fresh-парсинг кількох брендів у databases/parser.db."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
os.chdir(ROOT)
os.environ.setdefault("PARSER_CATALOG_SQLITE_ONLY", "1")
os.environ.setdefault("PYTHONUNBUFFERED", "1")

BRANDS = [
    "Holy Land",
    "Academie",
    "Oxford Biolabs",
    "Colorescience",
    "Thalgo",
    "L'anza",
    "Hugs",
]

SCRIPT = ROOT / "cosmyparser" / "scripts" / "run_brand_job.py"
PYTHON = str(ROOT / ".venv" / "bin" / "python")
LOG = ROOT / "databases" / "parser" / "jobs" / "local_brands_queue.log"


def main() -> int:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    started = time.strftime("%Y-%m-%d %H:%M:%S")
    print(f"=== local brand queue {started} brands={len(BRANDS)} ===", flush=True)
    failures: list[str] = []
    for i, brand in enumerate(BRANDS, 1):
        print(f"\n[{i}/{len(BRANDS)}] START {brand}", flush=True)
        t0 = time.time()
        proc = subprocess.run(
            [PYTHON, "-u", str(SCRIPT), brand, "local", "fresh"],
            cwd=str(ROOT),
            env={**os.environ, "PARSER_CATALOG_SQLITE_ONLY": "1", "PARSER_LOCAL_URL": ""},
        )
        sec = round(time.time() - t0, 1)
        if proc.returncode != 0:
            failures.append(brand)
            print(f"[{i}/{len(BRANDS)}] FAIL {brand} code={proc.returncode} {sec}s", flush=True)
        else:
            print(f"[{i}/{len(BRANDS)}] DONE {brand} {sec}s", flush=True)
    print(f"\n=== queue finished fails={failures or 'none'} ===", flush=True)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
