#!/usr/bin/env python3
"""CLI: імпорт історії залишків з databases/backups у product_sales_history.

  .venv/bin/python scripts/import_stock_history_from_backups.py
  .venv/bin/python scripts/import_stock_history_from_backups.py --only-missing
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


async def _main() -> int:
    parser = argparse.ArgumentParser(description="Імпорт залишків з бекапів products.db")
    parser.add_argument(
        "--dir",
        type=Path,
        default=None,
        help="Папка з cosmy_db_backup_*.zip (за замовчуванням DB_BACKUP_DIR)",
    )
    parser.add_argument(
        "--only-missing",
        action="store_true",
        help="Не перезаписувати дні, які вже є в product_sales_history",
    )
    args = parser.parse_args()

    from bot.services.stock_history_from_backups import import_stock_history_from_backups

    result = await import_stock_history_from_backups(
        directory=args.dir,
        only_missing_dates=args.only_missing,
    )
    print(f"scanned={result.archives_scanned}")
    print(f"dates={len(result.dates_imported)} {result.dates_imported}")
    print(f"rows_upserted={result.rows_upserted}")
    print(f"skipped_unmatched={result.rows_skipped_unmatched}")
    for err in result.errors:
        print(f"error: {err}")
    return 0 if result.dates_imported or result.archives_scanned == 0 else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_main()))
