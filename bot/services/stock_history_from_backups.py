"""
Відновлення історії залишків / заморожених коштів з zip-бекапів products.db.

Живий збір (collect_daily_sales_snapshot) пише лише з дня запуску. Старі бекапи
містять stock_qty і purchase_price на дату архіву — їх імпортуємо в
product_sales_history, щоб графік «Динаміка складу» показував було → є.
"""

from __future__ import annotations

import logging
import re
import sqlite3
import tempfile
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

from sqlalchemy import and_, select

from bot.database.products_engine import AsyncProductsSessionLocal
from bot.database.products_models import Product, ProductOption, ProductSalesHistory
from bot.services.db_backup import backup_dir, list_backup_archives

logger = logging.getLogger(__name__)

_BACKUP_STAMP_RE = re.compile(r"cosmy_db_backup_(\d{8})_(\d{6})", re.I)
_PRE_RESTORE_RE = re.compile(r"pre_restore_(\d{8})_(\d{6})", re.I)


@dataclass
class StockBackupImportResult:
    archives_scanned: int = 0
    dates_imported: list[str] = field(default_factory=list)
    rows_upserted: int = 0
    rows_skipped_unmatched: int = 0
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return bool(self.dates_imported) and not self.errors


def parse_backup_date(path: Path) -> date | None:
    """Дата з імені cosmy_db_backup_YYYYMMDD_HHMMSS.zip або pre_restore_…."""
    name = path.name
    match = _BACKUP_STAMP_RE.search(name) or _PRE_RESTORE_RE.search(name)
    if not match:
        parent = path.parent.name
        match = _BACKUP_STAMP_RE.search(parent) or _PRE_RESTORE_RE.search(parent)
    if not match:
        return None
    try:
        return datetime.strptime(match.group(1), "%Y%m%d").date()
    except ValueError:
        return None


def parse_backup_sort_key(path: Path) -> str:
    """Повний штамп YYYYMMDD_HHMMSS для вибору найсвіжішого бекапа за день."""
    name = path.name
    match = _BACKUP_STAMP_RE.search(name) or _PRE_RESTORE_RE.search(name)
    if not match:
        parent = path.parent.name
        match = _BACKUP_STAMP_RE.search(parent) or _PRE_RESTORE_RE.search(parent)
    if not match:
        return path.name
    return f"{match.group(1)}_{match.group(2)}"


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return {str(row[1]) for row in rows}


def read_stock_snapshot_from_db(db_path: Path) -> list[dict]:
    """Зчитати залишки з копії products.db (product_id Cosmy + опції)."""
    if not db_path.is_file():
        return []
    uri = f"file:{db_path.resolve()}?mode=ro"
    out: list[dict] = []
    with sqlite3.connect(uri, uri=True, timeout=60) as conn:
        conn.row_factory = sqlite3.Row
        tables = {
            str(row[0])
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        if "products" not in tables:
            return []
        prod_cols = _table_columns(conn, "products")
        need = {"product_id", "stock_qty"}
        if not need.issubset(prod_cols):
            return []

        has_options_col = "has_options" in prod_cols
        purchase_col = "purchase_price" if "purchase_price" in prod_cols else None
        sell_col = (
            "selling_price_catalog"
            if "selling_price_catalog" in prod_cols
            else ("selling_price_order" if "selling_price_order" in prod_cols else None)
        )
        mode_col = "product_data_mode" if "product_data_mode" in prod_cols else None

        select_bits = ["product_id", "stock_qty", "id"]
        if has_options_col:
            select_bits.append("has_options")
        if purchase_col:
            select_bits.append(purchase_col)
        if sell_col:
            select_bits.append(sell_col)
        if mode_col:
            select_bits.append(mode_col)

        for row in conn.execute(
            f"SELECT {', '.join(select_bits)} FROM products"
        ).fetchall():
            cosmy_id = row["product_id"]
            if cosmy_id is None:
                continue
            if mode_col and str(row[mode_col] or "") == "aggregate_by_options":
                continue
            has_opts = bool(row["has_options"]) if has_options_col else False
            if has_opts:
                continue
            out.append(
                {
                    "cosmy_product_id": int(cosmy_id),
                    "product_option_value_id": None,
                    "stock_qty": int(row["stock_qty"] or 0),
                    "purchase_price": float(row[purchase_col]) if purchase_col and row[purchase_col] is not None else None,
                    "selling_price": float(row[sell_col]) if sell_col and row[sell_col] is not None else None,
                }
            )

        if "product_options" not in tables:
            return out
        opt_cols = _table_columns(conn, "product_options")
        if "product_id" not in opt_cols or "stock_qty" not in opt_cols:
            return out
        opt_purchase = "purchase_price" if "purchase_price" in opt_cols else None
        opt_sell = (
            "selling_price_catalog"
            if "selling_price_catalog" in opt_cols
            else ("selling_price_order" if "selling_price_order" in opt_cols else None)
        )
        pov_col = "product_option_value_id" if "product_option_value_id" in opt_cols else None
        opt_select = ["po.stock_qty", "p.product_id AS cosmy_product_id"]
        if pov_col:
            opt_select.append(f"po.{pov_col} AS product_option_value_id")
        if opt_purchase:
            opt_select.append(f"po.{opt_purchase} AS purchase_price")
        if opt_sell:
            opt_select.append(f"po.{opt_sell} AS selling_price")
        sql = (
            f"SELECT {', '.join(opt_select)} FROM product_options po "
            "JOIN products p ON p.id = po.product_id"
        )
        for row in conn.execute(sql).fetchall():
            cosmy_id = row["cosmy_product_id"]
            if cosmy_id is None:
                continue
            pov = row["product_option_value_id"] if pov_col else None
            out.append(
                {
                    "cosmy_product_id": int(cosmy_id),
                    "product_option_value_id": int(pov) if pov is not None else None,
                    "stock_qty": int(row["stock_qty"] or 0),
                    "purchase_price": float(row["purchase_price"]) if opt_purchase and row["purchase_price"] is not None else None,
                    "selling_price": float(row["selling_price"]) if opt_sell and row["selling_price"] is not None else None,
                }
            )
    return out


def discover_backup_product_dbs(directory: Path | None = None) -> list[tuple[date, str, Path]]:
    """
    Усі джерела знімків: zip-бекапи та pre_restore_*/products/*.db.
    Повертає (дата, sort_key, шлях до .db або .zip з маркером zip).
    """
    folder = directory or backup_dir()
    found: list[tuple[date, str, Path, str]] = []

    for archive in list_backup_archives(folder):
        day = parse_backup_date(archive)
        if not day:
            continue
        found.append((day, parse_backup_sort_key(archive), archive, "zip"))

    if folder.is_dir():
        for pre in folder.glob("pre_restore_*"):
            if not pre.is_dir():
                continue
            day = parse_backup_date(pre)
            if not day:
                continue
            for db in list(pre.glob("products/*.db")) + list(pre.glob("**/products.db")):
                if db.is_file():
                    found.append((day, parse_backup_sort_key(pre), db, "db"))
                    break

    # Один знімок на день — найсвіжіший штамп.
    by_day: dict[date, tuple[str, Path, str]] = {}
    for day, key, path, kind in found:
        prev = by_day.get(day)
        if prev is None or key > prev[0]:
            by_day[day] = (key, path, kind)

    out: list[tuple[date, str, Path]] = []
    for day in sorted(by_day):
        key, path, kind = by_day[day]
        # kind zip: path is zip; kind db: path is db — tag via suffix in path return
        if kind == "zip":
            out.append((day, key, path))
        else:
            out.append((day, key, path))
    return out


def _extract_products_db_from_zip(archive: Path, dest_dir: Path) -> Path | None:
    with zipfile.ZipFile(archive, "r") as zf:
        candidates = [
            name
            for name in zf.namelist()
            if name.replace("\\", "/").endswith("products.db")
            or "/products/" in name.replace("\\", "/").lower()
            and name.lower().endswith(".db")
        ]
        if not candidates:
            return None
        # Prefer .../products/products.db
        preferred = sorted(
            candidates,
            key=lambda n: (0 if n.replace("\\", "/").endswith("products/products.db") else 1, n),
        )[0]
        target = dest_dir / "products.db"
        with zf.open(preferred) as src, target.open("wb") as out:
            out.write(src.read())
        return target


async def import_stock_history_from_backups(
    *,
    directory: Path | None = None,
    only_missing_dates: bool = False,
) -> StockBackupImportResult:
    """
    Імпорт залишків з бекапів у product_sales_history.

    Мапінг: Cosmy product_id / product_option_value_id → поточні id у живій БД.
    Продажі CRM не чіпаємо (вони підмішуються при читанні графіка).
    """
    result = StockBackupImportResult()
    sources = discover_backup_product_dbs(directory)
    result.archives_scanned = len(sources)
    if not sources:
        result.errors.append("У папці бекапів немає архівів із products.db")
        return result

    async with AsyncProductsSessionLocal() as session:
        products = (
            await session.execute(select(Product.id, Product.product_id, Product.has_options))
        ).all()
        by_cosmy: dict[int, int] = {}
        has_options_by_cosmy: dict[int, bool] = {}
        for row in products:
            if row.product_id is None:
                continue
            by_cosmy[int(row.product_id)] = int(row.id)
            has_options_by_cosmy[int(row.product_id)] = bool(row.has_options)

        options = (
            await session.execute(
                select(
                    ProductOption.id,
                    ProductOption.product_id,
                    ProductOption.product_option_value_id,
                )
            )
        ).all()
        by_pov: dict[int, tuple[int, int]] = {}
        for row in options:
            if row.product_option_value_id is None:
                continue
            by_pov[int(row.product_option_value_id)] = (
                int(row.id),
                int(row.product_id),
            )

        existing_dates: set[date] = set()
        if only_missing_dates:
            existing_dates = {
                row[0]
                for row in (
                    await session.execute(select(ProductSalesHistory.date).distinct())
                ).all()
            }

        with tempfile.TemporaryDirectory(prefix="cosmy_stock_backup_") as tmp:
            tmp_path = Path(tmp)
            for day, _key, source in sources:
                if only_missing_dates and day in existing_dates:
                    continue
                try:
                    if source.suffix.lower() == ".zip":
                        extract_dir = tmp_path / day.isoformat()
                        extract_dir.mkdir(parents=True, exist_ok=True)
                        db_path = _extract_products_db_from_zip(source, extract_dir)
                    else:
                        db_path = source
                    if not db_path or not db_path.is_file():
                        result.errors.append(f"{day}: у архіві немає products.db ({source.name})")
                        continue
                    snapshot = read_stock_snapshot_from_db(db_path)
                    if not snapshot:
                        result.errors.append(f"{day}: порожній зріз у {source.name}")
                        continue

                    day_rows = 0
                    for item in snapshot:
                        cosmy_id = item["cosmy_product_id"]
                        pov = item.get("product_option_value_id")
                        if pov is not None:
                            mapped = by_pov.get(int(pov))
                            if not mapped:
                                result.rows_skipped_unmatched += 1
                                continue
                            option_id, product_pk = mapped
                            existing = await session.execute(
                                select(ProductSalesHistory).where(
                                    and_(
                                        ProductSalesHistory.product_option_id == option_id,
                                        ProductSalesHistory.date == day,
                                    )
                                )
                            )
                            record = existing.scalar_one_or_none()
                            if record is None:
                                record = ProductSalesHistory(
                                    product_id=product_pk,
                                    product_option_id=option_id,
                                    date=day,
                                    sales_qty=0,
                                    revenue=0.0,
                                )
                                session.add(record)
                        else:
                            product_pk = by_cosmy.get(cosmy_id)
                            if product_pk is None:
                                result.rows_skipped_unmatched += 1
                                continue
                            if has_options_by_cosmy.get(cosmy_id):
                                # У живій БД товар з опціями — product-level рядок не пишемо.
                                result.rows_skipped_unmatched += 1
                                continue
                            existing = await session.execute(
                                select(ProductSalesHistory).where(
                                    and_(
                                        ProductSalesHistory.product_id == product_pk,
                                        ProductSalesHistory.date == day,
                                        ProductSalesHistory.product_option_id.is_(None),
                                    )
                                )
                            )
                            record = existing.scalar_one_or_none()
                            if record is None:
                                record = ProductSalesHistory(
                                    product_id=product_pk,
                                    product_option_id=None,
                                    date=day,
                                    sales_qty=0,
                                    revenue=0.0,
                                )
                                session.add(record)
                        record.stock_qty = item.get("stock_qty")
                        if item.get("purchase_price") is not None:
                            record.purchase_price = item["purchase_price"]
                        if item.get("selling_price") is not None:
                            record.selling_price = item["selling_price"]
                        day_rows += 1

                    await session.commit()
                    result.rows_upserted += day_rows
                    result.dates_imported.append(day.isoformat())
                    logger.info(
                        "Імпорт залишку з бекапа %s → %s рядків",
                        day.isoformat(),
                        day_rows,
                    )
                except Exception as exc:
                    await session.rollback()
                    logger.exception("Не вдалося імпортувати бекап за %s", day)
                    result.errors.append(f"{day}: {exc}")

    return result
