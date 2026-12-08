"""Імпорт історії залишків із бекапів products.db."""

import sqlite3
import zipfile
from datetime import date
from pathlib import Path

from bot.services.stock_history_from_backups import (
    discover_backup_product_dbs,
    parse_backup_date,
    parse_backup_sort_key,
    read_stock_snapshot_from_db,
)


def _build_products_db(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as conn:
        conn.executescript(
            """
            CREATE TABLE products (
                id INTEGER PRIMARY KEY,
                product_id INTEGER,
                has_options INTEGER,
                stock_qty INTEGER,
                purchase_price REAL,
                selling_price_catalog REAL,
                product_data_mode TEXT
            );
            CREATE TABLE product_options (
                id INTEGER PRIMARY KEY,
                product_id INTEGER,
                product_option_value_id INTEGER,
                stock_qty INTEGER,
                purchase_price REAL,
                selling_price_catalog REAL
            );
            INSERT INTO products (id, product_id, has_options, stock_qty, purchase_price, selling_price_catalog)
            VALUES (1, 1001, 0, 10, 50.0, 100.0);
            INSERT INTO products (id, product_id, has_options, stock_qty, purchase_price, selling_price_catalog)
            VALUES (2, 1002, 1, 0, 0, 0);
            INSERT INTO product_options (id, product_id, product_option_value_id, stock_qty, purchase_price, selling_price_catalog)
            VALUES (11, 2, 9001, 7, 80.0, 160.0);
            """
        )
        conn.commit()


def test_parse_backup_date_from_zip_name():
    path = Path("/tmp/cosmy_db_backup_20261115_013000.zip")
    assert parse_backup_date(path) == date(2026, 11, 15)
    assert parse_backup_sort_key(path) == "20261115_013000"


def test_read_stock_snapshot_skips_option_parents(tmp_path: Path):
    db = tmp_path / "products.db"
    _build_products_db(db)
    rows = read_stock_snapshot_from_db(db)
    by = {(r["cosmy_product_id"], r["product_option_value_id"]): r for r in rows}
    assert (1001, None) in by
    assert by[(1001, None)]["stock_qty"] == 10
    assert by[(1001, None)]["purchase_price"] == 50.0
    assert (1002, None) not in by
    assert (1002, 9001) in by
    assert by[(1002, 9001)]["stock_qty"] == 7
    assert by[(1002, 9001)]["purchase_price"] == 80.0


def test_discover_picks_latest_zip_per_day(tmp_path: Path):
    older = tmp_path / "cosmy_db_backup_20261001_010000.zip"
    newer = tmp_path / "cosmy_db_backup_20261001_020000.zip"
    db = tmp_path / "products.db"
    _build_products_db(db)
    for archive in (older, newer):
        with zipfile.ZipFile(archive, "w") as zf:
            zf.write(db, arcname="products/products.db")
    found = discover_backup_product_dbs(tmp_path)
    assert len(found) == 1
    day, key, path = found[0]
    assert day == date(2026, 10, 1)
    assert key == "20261001_020000"
    assert path == newer


def test_discover_reads_pre_restore_folder(tmp_path: Path):
    pre = tmp_path / "pre_restore_20260920_183621" / "products"
    db = pre / "products.db"
    _build_products_db(db)
    found = discover_backup_product_dbs(tmp_path)
    assert len(found) == 1
    assert found[0][0] == date(2026, 9, 20)
    assert found[0][2] == db
