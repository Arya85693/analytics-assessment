"""Online Retail analytics pipeline: source validation, raw snapshot, dbt build.

Modes:
  (default)      Full run: replace the raw snapshot, run the repository dbt build
                 (models and data tests), verify cross-layer reconciliations, and
                 only then mark the run 'succeeded'.
  --audit-only   Validate and profile the source in an in-memory DuckDB database.
                 The persistent warehouse is not opened or modified.
  --ingest-only  Validate the source and atomically replace the raw snapshot
                 (raw.source_transactions), recording the attempt in
                 raw.ingestion_runs. Leaves the run 'raw_loaded' (not reportable).

This module handles structure and orchestration only. It validates and preserves
source rows; it does not classify merchandise or calculate business metrics.
Those belong to the dbt models.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import json
import math
import os
import subprocess
import sys
import time
import uuid
import zipfile
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Iterator

import duckdb
import pandas as pd

REPO_ROOT = Path(__file__).resolve().parent

SOURCE_ENV_VAR = "ANALYTICS_SOURCE_PATH"
DB_ENV_VAR = "ANALYTICS_DB_PATH"
DEFAULT_SOURCE = "Online Retail.xlsx"
DEFAULT_DB = "data/warehouse.duckdb"

EXPECTED_SHEET = "Online Retail"
EXPECTED_COLUMNS = (
    "InvoiceNo",
    "StockCode",
    "Description",
    "Quantity",
    "InvoiceDate",
    "UnitPrice",
    "CustomerID",
    "Country",
)
SUPPORTED_FORMATS = {".xlsx": "xlsx", ".csv": "csv"}

# UnitPrice is stored as DECIMAL(18,6): at most 6 decimal places and 12 integer digits.
PRICE_SCALE = 6
PRICE_QUANTUM = Decimal(1).scaleb(-PRICE_SCALE)
PRICE_LIMIT = Decimal(10) ** 12
QUANTITY_LIMIT = 2**63

CHUNK_ROWS = 50_000
MAX_REPORTED_ERRORS = 20
LOADER_VERSION = "1.0"

RAW_SCHEMA = "raw"
RAW_TABLE = "raw.source_transactions"
RUNS_TABLE = "raw.ingestion_runs"

ANALYTICS_SCHEMA = "analytics"  # dbt target schema (profiles.yml)

# Build states recorded in raw.ingestion_runs. Only the latest run counts, and only a
# 'succeeded' latest run whose run_id matches the raw snapshot is reportable.
STATE_STARTED = "started"  # attempt in progress or interrupted: not reportable
STATE_RAW_LOADED = "raw_loaded"  # raw snapshot committed; no dbt build yet: not reportable
STATE_BUILDING = "building"  # dbt build / reconciliation in progress or interrupted: not reportable
STATE_FAILED = "failed"  # attempt failed: not reportable
STATE_SUCCEEDED = "succeeded"  # full run: snapshot + dbt build + reconciliation all passed

# dbt is run in a subprocess with the same interpreter, so it uses this environment's
# dbt installation regardless of PATH. This is the entry point dbt's own CLI uses.
DBT_COMMAND = [sys.executable, "-c", "import sys; from dbt.cli.main import cli; sys.exit(cli())"]

RAW_TABLE_DDL = f"""
CREATE OR REPLACE TABLE {RAW_TABLE} (
    source_row_number   BIGINT        NOT NULL PRIMARY KEY,
    "InvoiceNo"         VARCHAR       NOT NULL,
    "StockCode"         VARCHAR       NOT NULL,
    "Description"       VARCHAR,
    "Quantity"          BIGINT        NOT NULL,
    "InvoiceDate"       TIMESTAMP     NOT NULL,
    "UnitPrice"         DECIMAL(18,6) NOT NULL,
    "CustomerID"        VARCHAR,
    "Country"           VARCHAR,
    source_file_sha256  VARCHAR       NOT NULL,
    run_id              VARCHAR       NOT NULL
)
"""

RUNS_TABLE_DDL = f"""
CREATE TABLE IF NOT EXISTS {RUNS_TABLE} (
    run_id               VARCHAR   NOT NULL,
    pipeline_mode        VARCHAR   NOT NULL,
    build_state          VARCHAR   NOT NULL,
    loader_version       VARCHAR   NOT NULL,
    source_file_name     VARCHAR   NOT NULL,
    source_format        VARCHAR   NOT NULL,
    source_file_sha256   VARCHAR   NOT NULL,
    source_file_bytes    BIGINT    NOT NULL,
    row_count            BIGINT,
    min_invoice_date     TIMESTAMP,
    max_invoice_date     TIMESTAMP,
    started_at_utc       TIMESTAMP NOT NULL,
    raw_loaded_at_utc    TIMESTAMP,
    completed_at_utc     TIMESTAMP,
    ingest_seconds       DOUBLE,
    loader_stats         VARCHAR,
    source_profile       VARCHAR,
    error_message        VARCHAR,
    dbt_seconds          DOUBLE,
    reconciliation       VARCHAR
)
"""
# Columns added after the first release; applied to existing warehouses.
RUNS_TABLE_MIGRATIONS = (
    f"ALTER TABLE {RUNS_TABLE} ADD COLUMN IF NOT EXISTS dbt_seconds DOUBLE",
    f"ALTER TABLE {RUNS_TABLE} ADD COLUMN IF NOT EXISTS reconciliation VARCHAR",
)


# --------------------------------------------------------------------------- errors


class PipelineError(Exception):
    """A pipeline failure with a message meant for the operator."""


class SourceUnavailableError(PipelineError):
    """The source file is missing, unreadable or of an unsupported format."""


class SchemaValidationError(PipelineError):
    """The source does not have the expected sheet or columns."""


class RowValidationError(PipelineError):
    """One or more source rows failed structural validation."""

    def __init__(self, error_count: int, examples: list[str]):
        self.error_count = error_count
        self.examples = examples
        shown = "\n  ".join(examples)
        super().__init__(
            f"{error_count} invalid source row value(s); no rows were loaded. "
            f"First {len(examples)}:\n  {shown}"
        )


class BuildError(PipelineError):
    """The dbt build (models or data tests) failed."""


class ReconciliationError(PipelineError):
    """A cross-layer reconciliation check failed after the dbt build."""


class _ValueError(Exception):
    """Internal: a single cell failed validation."""


# --------------------------------------------------------------------------- paths


def resolve_path(value: str | os.PathLike[str]) -> Path:
    """Resolve a path; relative paths are anchored to the repository root."""
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = REPO_ROOT / path
    return path.resolve()


def resolve_source_path(cli_value: str | None = None) -> Path:
    """CLI argument, then ANALYTICS_SOURCE_PATH, then the default workbook."""
    return resolve_path(cli_value or os.environ.get(SOURCE_ENV_VAR) or DEFAULT_SOURCE)


def resolve_db_path(cli_value: str | None = None) -> Path:
    """CLI argument, then ANALYTICS_DB_PATH, then data/warehouse.duckdb."""
    return resolve_path(cli_value or os.environ.get(DB_ENV_VAR) or DEFAULT_DB)


# --------------------------------------------------------------------------- source


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def check_source(path: Path) -> str:
    """Return the source format, or raise SourceUnavailableError."""
    if not path.exists():
        raise SourceUnavailableError(
            f"Source file not found: {path}. Place the original workbook at "
            f"'{DEFAULT_SOURCE}' in the repository root, or pass --source / set {SOURCE_ENV_VAR}."
        )
    if not path.is_file():
        raise SourceUnavailableError(f"Source path is not a file: {path}")
    source_format = SUPPORTED_FORMATS.get(path.suffix.lower())
    if source_format is None:
        raise SourceUnavailableError(
            f"Unsupported source format '{path.suffix}': expected .xlsx (original workbook) "
            f"or .csv (test fixture)."
        )
    return source_format


def _validate_header(header: tuple[Any, ...] | list[Any] | None) -> int:
    """Check the header row matches the original eight columns; return its width."""
    if header is None:
        raise SchemaValidationError("Source has no header row.")
    cells = list(header)
    while cells and (cells[-1] is None or str(cells[-1]).strip() == ""):
        cells.pop()  # ignore trailing empty header cells
    names = tuple("" if c is None else str(c).strip() for c in cells)
    if names != EXPECTED_COLUMNS:
        missing = [c for c in EXPECTED_COLUMNS if c not in names]
        unexpected = [c for c in names if c not in EXPECTED_COLUMNS]
        raise SchemaValidationError(
            "Source columns do not match the expected schema "
            f"{list(EXPECTED_COLUMNS)}; found {list(names)} "
            f"(missing: {missing}; unexpected: {unexpected})."
        )
    return len(cells)


def _iter_xlsx(path: Path) -> Iterator[tuple[int, tuple[Any, ...]]]:
    import openpyxl
    from openpyxl.utils.exceptions import InvalidFileException

    try:
        workbook = openpyxl.load_workbook(path, read_only=True, data_only=True)
    except (zipfile.BadZipFile, InvalidFileException, KeyError, OSError) as exc:
        raise SourceUnavailableError(f"Cannot open workbook {path.name}: {exc}") from exc
    try:
        if EXPECTED_SHEET not in workbook.sheetnames:
            raise SchemaValidationError(
                f"Workbook has no sheet named '{EXPECTED_SHEET}'; found {workbook.sheetnames}."
            )
        rows = workbook[EXPECTED_SHEET].iter_rows(values_only=True)
        _validate_header(next(rows, None))
        # In read-only mode openpyxl yields every physical row, including empty
        # ones, so the enumeration index is the Excel row number.
        for row_number, values in enumerate(rows, start=2):
            yield row_number, values
    finally:
        workbook.close()


def _iter_csv(path: Path) -> Iterator[tuple[int, tuple[Any, ...]]]:
    try:
        handle = path.open("r", encoding="utf-8-sig", newline="")
    except OSError as exc:
        raise SourceUnavailableError(f"Cannot open CSV {path.name}: {exc}") from exc
    with handle:
        try:
            reader = csv.reader(handle)
            _validate_header(next(reader, None))
            # Row number = record ordinal + 1, matching the Excel convention
            # (header is row 1, first data record is row 2).
            for row_number, record in enumerate(reader, start=2):
                yield row_number, tuple(None if v == "" else v for v in record)
        except UnicodeDecodeError as exc:
            raise SchemaValidationError(f"CSV is not valid UTF-8: {exc}") from exc
        except csv.Error as exc:
            raise SchemaValidationError(f"Malformed CSV: {exc}") from exc


def iter_source_rows(path: Path, source_format: str) -> Iterator[tuple[int, tuple[Any, ...]]]:
    return _iter_xlsx(path) if source_format == "xlsx" else _iter_csv(path)


# --------------------------------------------------------------------------- cell normalization


def _is_blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and value.strip() == "")


def normalize_identifier(value: Any, required: bool) -> str | None:
    """InvoiceNo, StockCode, CustomerID as text. Integer-valued numbers lose any '.0'.

    Strings are preserved exactly (including whitespace); trimming and case
    normalization happen in dbt staging.
    """
    if _is_blank(value):
        if required:
            raise _ValueError("required value is missing")
        return None
    if isinstance(value, bool):
        raise _ValueError(f"unexpected boolean {value!r}")
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if math.isfinite(value) and value.is_integer():
            return str(int(value))
        raise _ValueError(f"non-integral numeric identifier {value!r}")
    if isinstance(value, str):
        return value
    raise _ValueError(f"unexpected type {type(value).__name__}")


def normalize_text(value: Any) -> str | None:
    """Description, Country: preserved exactly; empty string becomes NULL."""
    if value is None or value == "":
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        raise _ValueError(f"unexpected boolean {value!r}")
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float) and math.isfinite(value):
        return str(int(value)) if value.is_integer() else repr(value)
    raise _ValueError(f"unexpected type {type(value).__name__}")


def normalize_quantity(value: Any) -> int:
    if _is_blank(value):
        raise _ValueError("required value is missing")
    if isinstance(value, bool):
        raise _ValueError(f"unexpected boolean {value!r}")
    if isinstance(value, int):
        number = value
    elif isinstance(value, float):
        if not (math.isfinite(value) and value.is_integer()):
            raise _ValueError(f"non-integral quantity {value!r}")
        number = int(value)
    elif isinstance(value, str):
        try:
            parsed = Decimal(value.strip())
        except InvalidOperation:
            raise _ValueError(f"non-numeric quantity {value!r}") from None
        if not parsed.is_finite() or parsed != parsed.to_integral_value():
            raise _ValueError(f"non-integral quantity {value!r}")
        number = int(parsed)
    else:
        raise _ValueError(f"unexpected type {type(value).__name__}")
    if abs(number) >= QUANTITY_LIMIT:
        raise _ValueError(f"quantity out of range {value!r}")
    return number


def normalize_price(value: Any) -> str:
    """UnitPrice as an exact decimal string with at most 6 decimal places.

    Excel stores numbers as IEEE-754 doubles. repr() gives the shortest decimal
    string that round-trips to the stored double (2.55, not
    2.54999999999999982236431605997495353221893310546875), which is the value
    Excel displays. A value that needs more than 6 decimal places is rejected
    rather than silently rounded.
    """
    if _is_blank(value):
        raise _ValueError("required value is missing")
    if isinstance(value, bool):
        raise _ValueError(f"unexpected boolean {value!r}")
    if isinstance(value, int):
        number = Decimal(value)
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise _ValueError(f"non-finite price {value!r}")
        number = Decimal(repr(value))
    elif isinstance(value, str):
        try:
            number = Decimal(value.strip())
        except InvalidOperation:
            raise _ValueError(f"non-numeric price {value!r}") from None
        if not number.is_finite():
            raise _ValueError(f"non-finite price {value!r}")
    else:
        raise _ValueError(f"unexpected type {type(value).__name__}")
    if number.quantize(PRICE_QUANTUM) != number:
        raise _ValueError(f"price {value!r} has more than {PRICE_SCALE} decimal places")
    if abs(number) >= PRICE_LIMIT:
        raise _ValueError(f"price out of range {value!r}")
    return format(number, "f")


def normalize_timestamp(value: Any, stats: dict[str, int]) -> dt.datetime:
    """InvoiceDate as a timezone-naive datetime (the source has no timezone).

    Excel stores datetimes as fractional day serials, so converted values can
    land a few microseconds off a whole second; those are rounded to the
    nearest second and counted in loader_stats.
    """
    if _is_blank(value):
        raise _ValueError("required value is missing")
    if isinstance(value, dt.datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = dt.datetime.fromisoformat(value.strip())
        except ValueError:
            raise _ValueError(f"unparseable timestamp {value!r} (expected ISO 8601)") from None
    elif isinstance(value, dt.date):
        raise _ValueError(f"date without a time of day {value!r}")
    else:
        raise _ValueError(f"not a timestamp: {type(value).__name__} {value!r}")
    if parsed.tzinfo is not None:
        raise _ValueError(f"timezone-aware timestamp {value!r}; source timestamps are naive")
    if parsed.microsecond:
        stats["timestamps_rounded_to_second"] += 1
        parsed = (parsed + dt.timedelta(microseconds=500_000)).replace(microsecond=0)
    return parsed


def normalize_row(values: tuple[Any, ...], width: int, stats: dict[str, int]) -> tuple[Any, ...]:
    """Validate one source row; return the eight normalized values."""
    cells = list(values)
    if len(cells) > width:
        if any(not _is_blank(v) for v in cells[width:]):
            raise _ValueError("value found outside the eight source columns")
        cells = cells[:width]
    if len(cells) < width:
        cells.extend([None] * (width - len(cells)))
    invoice, stock, description, quantity, invoice_date, price, customer, country = cells
    fields = (
        ("InvoiceNo", lambda: normalize_identifier(invoice, required=True)),
        ("StockCode", lambda: normalize_identifier(stock, required=True)),
        ("Description", lambda: normalize_text(description)),
        ("Quantity", lambda: normalize_quantity(quantity)),
        ("InvoiceDate", lambda: normalize_timestamp(invoice_date, stats)),
        ("UnitPrice", lambda: normalize_price(price)),
        ("CustomerID", lambda: normalize_identifier(customer, required=False)),
        ("Country", lambda: normalize_text(country)),
    )
    out = []
    for name, convert in fields:
        try:
            out.append(convert())
        except _ValueError as exc:
            raise _ValueError(f"{name}: {exc}") from None
    return tuple(out)


# --------------------------------------------------------------------------- loading


_CHUNK_COLUMNS = ("source_row_number",) + EXPECTED_COLUMNS

_INSERT_CHUNK_SQL = f"""
INSERT INTO {RAW_TABLE}
SELECT
    CAST(source_row_number AS BIGINT),
    CAST("InvoiceNo" AS VARCHAR),
    CAST("StockCode" AS VARCHAR),
    CAST("Description" AS VARCHAR),
    CAST("Quantity" AS BIGINT),
    CAST("InvoiceDate" AS TIMESTAMP),
    CAST("UnitPrice" AS DECIMAL(18,6)),   -- exact text-to-decimal conversion
    CAST("CustomerID" AS VARCHAR),
    CAST("Country" AS VARCHAR),
    ?,
    ?
FROM _source_chunk
"""


def _insert_chunk(con: duckdb.DuckDBPyConnection, rows: list[tuple[Any, ...]], sha: str, run_id: str) -> None:
    frame = pd.DataFrame.from_records(rows, columns=_CHUNK_COLUMNS)
    frame["Quantity"] = frame["Quantity"].astype("int64")
    con.register("_source_chunk", frame)
    try:
        con.execute(_INSERT_CHUNK_SQL, [sha, run_id])
    finally:
        con.unregister("_source_chunk")


def load_source_rows(
    con: duckdb.DuckDBPyConnection, path: Path, source_format: str, sha: str, run_id: str
) -> dict[str, int]:
    """Stream, validate and insert every source row into raw.source_transactions.

    The caller owns the transaction. Fully empty rows are skipped and counted;
    any other invalid row aborts the load with RowValidationError after the
    whole source has been scanned, so the report covers every problem.
    """
    stats = {"rows_read": 0, "rows_loaded": 0, "blank_rows_skipped": 0, "timestamps_rounded_to_second": 0}
    errors: list[str] = []
    error_count = 0
    buffer: list[tuple[Any, ...]] = []
    width = len(EXPECTED_COLUMNS)

    for row_number, values in iter_source_rows(path, source_format):
        if all(_is_blank(v) for v in values):
            stats["blank_rows_skipped"] += 1
            continue
        stats["rows_read"] += 1
        try:
            buffer.append((row_number,) + normalize_row(values, width, stats))
        except _ValueError as exc:
            error_count += 1
            if len(errors) < MAX_REPORTED_ERRORS:
                errors.append(f"row {row_number}: {exc}")
            continue
        if len(buffer) >= CHUNK_ROWS and not error_count:
            _insert_chunk(con, buffer, sha, run_id)
            stats["rows_loaded"] += len(buffer)
            buffer = []
        elif error_count:
            buffer = []  # the load will be rejected; stop holding rows

    if error_count:
        raise RowValidationError(error_count, errors)
    if buffer:
        _insert_chunk(con, buffer, sha, run_id)
        stats["rows_loaded"] += len(buffer)
    if stats["rows_loaded"] == 0:
        raise SchemaValidationError("Source contains a header but no data rows.")
    return stats


# --------------------------------------------------------------------------- profiling


_PROFILE_SQL = f"""
WITH t AS (SELECT * FROM {RAW_TABLE}),
inv AS (
    SELECT "InvoiceNo",
           COUNT(DISTINCT "CustomerID")  AS customers,
           COUNT(DISTINCT "Country")     AS countries,
           COUNT(DISTINCT "InvoiceDate") AS timestamps
    FROM t GROUP BY "InvoiceNo"
),
dup AS (
    SELECT COUNT(*) AS n FROM t
    GROUP BY "InvoiceNo", "StockCode", "Description", "Quantity",
             "InvoiceDate", "UnitPrice", "CustomerID", "Country"
)
SELECT
    (SELECT COUNT(*) FROM t)                                             AS row_count,
    (SELECT COUNT(DISTINCT source_row_number) FROM t)                    AS distinct_source_row_numbers,
    (SELECT MIN(source_row_number) FROM t)                               AS min_source_row_number,
    (SELECT MAX(source_row_number) FROM t)                               AS max_source_row_number,
    (SELECT COUNT(*) FROM t WHERE "CustomerID" IS NULL)                  AS missing_customer_id,
    (SELECT COUNT(*) FROM t WHERE "Description" IS NULL)                 AS missing_description,
    (SELECT COUNT(*) FROM t WHERE "Country" IS NULL)                     AS missing_country,
    (SELECT COUNT(*) FROM t WHERE "Quantity" < 0)                        AS negative_quantity,
    (SELECT COUNT(*) FROM t WHERE "Quantity" = 0)                        AS zero_quantity,
    (SELECT COUNT(*) FROM t WHERE "UnitPrice" = 0)                       AS zero_unit_price,
    (SELECT COUNT(*) FROM t WHERE "UnitPrice" < 0)                       AS negative_unit_price,
    (SELECT COUNT(*) FROM t WHERE "UnitPrice" <> ROUND("UnitPrice", 2))  AS sub_penny_unit_price,
    (SELECT COUNT(*) FROM t WHERE "InvoiceNo" LIKE 'C%')                 AS invoice_c_prefix,
    (SELECT COUNT(*) FROM t
      WHERE NOT regexp_full_match("InvoiceNo", '[0-9]+'))                AS invoice_non_numeric,
    (SELECT COALESCE(SUM(n - 1), 0) FROM dup)                            AS duplicate_extra_occurrences,
    (SELECT COUNT(*) FROM dup WHERE n > 1)                               AS duplicate_groups,
    (SELECT COUNT(*) FROM inv)                                           AS distinct_invoices,
    (SELECT COUNT(*) FROM inv WHERE customers > 1)                       AS invoices_multi_customer,
    (SELECT COUNT(*) FROM inv WHERE countries > 1)                       AS invoices_multi_country,
    (SELECT COUNT(*) FROM inv WHERE timestamps > 1)                      AS invoices_multi_timestamp,
    (SELECT COUNT(DISTINCT "StockCode") FROM t)                          AS distinct_stock_codes,
    (SELECT COUNT(DISTINCT "CustomerID") FROM t)                         AS distinct_customer_ids,
    (SELECT COUNT(DISTINCT "Country") FROM t)                            AS distinct_countries,
    (SELECT MIN("InvoiceDate") FROM t)                                   AS min_invoice_date,
    (SELECT MAX("InvoiceDate") FROM t)                                   AS max_invoice_date,
    (SELECT SUM(CAST("Quantity" AS DECIMAL(18,0)) * "UnitPrice") FROM t) AS raw_signed_quantity_x_price
"""

_MONTHS_SQL = f"""
SELECT strftime(date_trunc('month', "InvoiceDate"), '%Y-%m') AS month,
       COUNT(*) AS rows,
       COUNT(DISTINCT CAST("InvoiceDate" AS DATE)) AS active_days,
       strftime(MIN("InvoiceDate"), '%Y-%m-%d %H:%M:%S') AS first_timestamp,
       strftime(MAX("InvoiceDate"), '%Y-%m-%d %H:%M:%S') AS last_timestamp
FROM {RAW_TABLE}
GROUP BY 1 ORDER BY 1
"""


def _jsonable(value: Any) -> Any:
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, (dt.datetime, dt.date)):
        return value.isoformat(sep=" ") if isinstance(value, dt.datetime) else value.isoformat()
    return value


def profile_raw(con: duckdb.DuckDBPyConnection) -> dict[str, Any]:
    """Structural source profile of raw.source_transactions.

    Descriptive counts only. raw_signed_quantity_x_price is an exploratory sum
    over every row and is NOT a revenue figure.
    """
    cursor = con.execute(_PROFILE_SQL)
    names = [d[0] for d in cursor.description]
    profile = {n: _jsonable(v) for n, v in zip(names, cursor.fetchone())}
    cursor = con.execute(_MONTHS_SQL)
    names = [d[0] for d in cursor.description]
    profile["months"] = [dict(zip(names, row)) for row in cursor.fetchall()]
    return profile


# --------------------------------------------------------------------------- commands


def _utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)


def _log(message: str) -> None:
    print(f"[pipeline {dt.datetime.now():%H:%M:%S}] {message}", file=sys.stderr, flush=True)


def audit_source(source_path: Path) -> dict[str, Any]:
    """Validate and profile the source without touching the persistent warehouse."""
    source_format = check_source(source_path)
    started = time.perf_counter()
    sha = file_sha256(source_path)
    _log(f"Auditing {source_path.name} ({source_format}, sha256 {sha[:12]}...) in memory")
    con = duckdb.connect(":memory:")
    try:
        con.execute(f"CREATE SCHEMA {RAW_SCHEMA}")
        con.execute(RAW_TABLE_DDL)
        stats = load_source_rows(con, source_path, source_format, sha, run_id="audit")
        profile = profile_raw(con)
    finally:
        con.close()
    return {
        "mode": "audit_only",
        "source_file_name": source_path.name,
        "source_format": source_format,
        "source_file_sha256": sha,
        "source_file_bytes": source_path.stat().st_size,
        "seconds": round(time.perf_counter() - started, 2),
        "loader_stats": stats,
        "profile": profile,
    }


def ensure_metadata(con: duckdb.DuckDBPyConnection) -> None:
    con.execute(f"CREATE SCHEMA IF NOT EXISTS {RAW_SCHEMA}")
    con.execute(RUNS_TABLE_DDL)
    for statement in RUNS_TABLE_MIGRATIONS:
        con.execute(statement)


def ingest_source(source_path: Path, db_path: Path, pipeline_mode: str = "ingest_only") -> dict[str, Any]:
    """Validate the source and atomically replace the raw snapshot.

    1. Check the source exists (before the warehouse is touched) and hash it.
    2. Record a 'started' run and commit it. The latest run is now not
       reportable, so any earlier successful build stops counting as current.
    3. In one transaction: replace raw.source_transactions, load and validate
       every row, profile it and mark the run 'raw_loaded'. On any failure the
       transaction rolls back (the previous raw snapshot is untouched) and the
       run is marked 'failed'.
    """
    source_format = check_source(source_path)
    started = time.perf_counter()
    sha = file_sha256(source_path)
    size = source_path.stat().st_size
    run_id = str(uuid.uuid4())

    db_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        con = duckdb.connect(str(db_path))
    except duckdb.Error as exc:
        raise PipelineError(f"Cannot open warehouse {db_path}: {exc}") from exc
    try:
        ensure_metadata(con)
        con.execute(
            f"""INSERT INTO {RUNS_TABLE} (run_id, pipeline_mode, build_state, loader_version,
                    source_file_name, source_format, source_file_sha256, source_file_bytes, started_at_utc)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [run_id, pipeline_mode, STATE_STARTED, LOADER_VERSION, source_path.name,
             source_format, sha, size, _utc_now()],
        )
        _log(f"Run {run_id}: loading {source_path.name} ({source_format}, sha256 {sha[:12]}...) into {db_path}")
        try:
            con.execute("BEGIN TRANSACTION")
            con.execute(RAW_TABLE_DDL)
            stats = load_source_rows(con, source_path, source_format, sha, run_id)
            profile = profile_raw(con)
            if profile["row_count"] != stats["rows_loaded"]:
                raise PipelineError(
                    f"Loaded {profile['row_count']} rows but validated {stats['rows_loaded']}."
                )
            seconds = round(time.perf_counter() - started, 2)
            loaded_at = _utc_now()
            con.execute(
                f"""UPDATE {RUNS_TABLE}
                    SET build_state = ?, row_count = ?,
                        min_invoice_date = (SELECT MIN("InvoiceDate") FROM {RAW_TABLE}),
                        max_invoice_date = (SELECT MAX("InvoiceDate") FROM {RAW_TABLE}),
                        raw_loaded_at_utc = ?, completed_at_utc = ?, ingest_seconds = ?,
                        loader_stats = ?, source_profile = ?
                    WHERE run_id = ?""",
                [STATE_RAW_LOADED, profile["row_count"], loaded_at, loaded_at, seconds,
                 json.dumps(stats), json.dumps(profile), run_id],
            )
            con.execute("COMMIT")
        except BaseException as exc:
            try:
                con.execute("ROLLBACK")
            except duckdb.Error:
                pass
            try:
                con.execute(
                    f"UPDATE {RUNS_TABLE} SET build_state = ?, completed_at_utc = ?, error_message = ? WHERE run_id = ?",
                    [STATE_FAILED, _utc_now(), f"{type(exc).__name__}: {exc}"[:4000], run_id],
                )
            except duckdb.Error:
                pass  # the run stays 'started', which is equally not reportable
            raise
    finally:
        con.close()

    _log(f"Run {run_id}: {profile['row_count']} rows committed in {seconds}s (state {STATE_RAW_LOADED})")
    return {
        "mode": pipeline_mode,
        "run_id": run_id,
        "build_state": STATE_RAW_LOADED,
        "database": str(db_path),
        "source_file_name": source_path.name,
        "source_format": source_format,
        "source_file_sha256": sha,
        "source_file_bytes": size,
        "seconds": seconds,
        "loader_stats": stats,
        "profile": profile,
    }


# --------------------------------------------------------------------------- full run


def _echo(text: str) -> None:
    """Write subprocess output to stderr without failing on unencodable characters."""
    if not text:
        return
    encoding = getattr(sys.stderr, "encoding", None) or "utf-8"
    sys.stderr.write(text.encode(encoding, errors="replace").decode(encoding, errors="replace"))
    sys.stderr.flush()


def _update_run(db_path: Path, run_id: str, sql_set: str, params: list[Any]) -> int:
    con = duckdb.connect(str(db_path))
    try:
        return con.execute(f"UPDATE {RUNS_TABLE} SET {sql_set} WHERE run_id = ?", params + [run_id]).fetchone()[0]
    finally:
        con.close()


def _mark_failed(db_path: Path, run_id: str, exc: BaseException) -> None:
    try:
        _update_run(db_path, run_id, "build_state = ?, completed_at_utc = ?, error_message = ?",
                    [STATE_FAILED, _utc_now(), f"{type(exc).__name__}: {exc}"[:4000]])
    except duckdb.Error:
        pass  # the run stays 'building', which is equally not reportable


def run_dbt_build(db_path: Path) -> float:
    """Run `dbt build` (seeds, models and data tests) against db_path; return seconds.

    The warehouse connection must be closed before this is called: DuckDB allows a
    single writing process per database file.
    """
    env = dict(os.environ)
    env[DB_ENV_VAR] = str(db_path)  # absolute, so dbt does not depend on its cwd
    env.setdefault("DBT_SEND_ANONYMOUS_USAGE_STATS", "false")
    env["DBT_USE_COLORS"] = "false"
    env["PYTHONIOENCODING"] = "utf-8"
    command = DBT_COMMAND + ["build", "--profiles-dir", str(REPO_ROOT), "--project-dir", str(REPO_ROOT)]
    _log(f"Running dbt build against {db_path}")
    started = time.perf_counter()
    try:
        completed = subprocess.run(command, cwd=REPO_ROOT, env=env, capture_output=True,
                                   text=True, encoding="utf-8", errors="replace")
    except OSError as exc:
        raise BuildError(f"Could not start dbt: {exc}") from exc
    seconds = round(time.perf_counter() - started, 2)
    _echo(completed.stdout)
    _echo(completed.stderr)
    if completed.returncode != 0:
        raise BuildError(f"dbt build failed with exit code {completed.returncode} after {seconds}s (output above).")
    return seconds


_RECONCILIATION_SQL = f"""
SELECT
    (SELECT COUNT(*) FROM {RAW_TABLE})                                              AS raw_rows,
    (SELECT COUNT(DISTINCT run_id) FROM {RAW_TABLE})                                AS raw_run_ids,
    (SELECT MIN(run_id) FROM {RAW_TABLE})                                           AS raw_run_id,
    (SELECT MIN(source_file_sha256) FROM {RAW_TABLE})                               AS raw_sha256,
    (SELECT SUM(CAST("Quantity" AS DECIMAL(38,0)) * "UnitPrice") FROM {RAW_TABLE})  AS raw_signed_value,
    (SELECT COUNT(*) FROM {ANALYTICS_SCHEMA}.stg_transactions)                      AS stg_rows,
    (SELECT COUNT(DISTINCT source_run_id) FROM {ANALYTICS_SCHEMA}.stg_transactions) AS stg_run_ids,
    (SELECT MIN(source_run_id) FROM {ANALYTICS_SCHEMA}.stg_transactions)            AS stg_run_id,
    (SELECT SUM(row_count) FROM {ANALYTICS_SCHEMA}.audit_transactions)              AS audit_rows,
    (SELECT SUM(signed_line_value) FROM {ANALYTICS_SCHEMA}.audit_transactions)      AS audit_signed_value,
    (SELECT COALESCE(SUM(signed_line_value), 0) FROM {ANALYTICS_SCHEMA}.audit_transactions
      WHERE contributes_to_net_revenue)                                             AS audit_eligible_value,
    (SELECT COALESCE(SUM(signed_line_value), 0) FROM {ANALYTICS_SCHEMA}.audit_transactions
      WHERE NOT contributes_to_net_revenue)                                         AS audit_excluded_value,
    (SELECT COUNT(*) FROM {ANALYTICS_SCHEMA}.int_revenue_events)                    AS event_rows,
    (SELECT COALESCE(SUM(gross_sales_amount), 0) FROM {ANALYTICS_SCHEMA}.int_revenue_events) AS event_gross,
    (SELECT COALESCE(SUM(return_amount_abs), 0) FROM {ANALYTICS_SCHEMA}.int_revenue_events)  AS event_returns,
    (SELECT COALESCE(SUM(revenue_amount), 0) FROM {ANALYTICS_SCHEMA}.int_revenue_events)     AS event_net,
    (SELECT COALESCE(SUM(net_merchandise_revenue), 0) FROM {ANALYTICS_SCHEMA}.monthly_revenue
      WHERE scope_type = 'ALL')                                                     AS monthly_all_net,
    (SELECT COALESCE(SUM(net_merchandise_revenue), 0) FROM {ANALYTICS_SCHEMA}.monthly_revenue
      WHERE scope_type = 'COUNTRY')                                                 AS monthly_country_net,
    (SELECT COUNT(DISTINCT source_run_id) FROM {ANALYTICS_SCHEMA}.monthly_revenue)  AS monthly_run_ids,
    (SELECT MIN(source_run_id) FROM {ANALYTICS_SCHEMA}.monthly_revenue)             AS monthly_run_id,
    (SELECT COALESCE(SUM(revenue_amount), 0) FROM {ANALYTICS_SCHEMA}.int_revenue_events
      WHERE is_identified_customer)                                                 AS event_identified_net,
    (SELECT COUNT(*) FILTER (WHERE event_type = 'sale') FROM {ANALYTICS_SCHEMA}.int_revenue_events) AS event_sale_rows,
    (SELECT COUNT(DISTINCT invoice_no) FROM {ANALYTICS_SCHEMA}.int_revenue_events
      WHERE event_type = 'sale')                                                    AS event_sale_invoices,
    (SELECT COUNT(*) FROM {ANALYTICS_SCHEMA}.fct_orders)                            AS order_rows,
    (SELECT COALESCE(SUM(order_value), 0) FROM {ANALYTICS_SCHEMA}.fct_orders)       AS order_value_sum,
    (SELECT COALESCE(SUM(sale_line_count), 0) FROM {ANALYTICS_SCHEMA}.fct_orders)   AS order_sale_lines,
    (SELECT COALESCE(SUM(order_count), 0) FROM {ANALYTICS_SCHEMA}.order_value
      WHERE scope_type = 'ALL')                                                     AS aov_all_orders,
    (SELECT COALESCE(SUM(order_value_total), 0) FROM {ANALYTICS_SCHEMA}.order_value
      WHERE scope_type = 'ALL')                                                     AS aov_all_value,
    (SELECT COALESCE(SUM(order_value_total), 0) FROM {ANALYTICS_SCHEMA}.order_value
      WHERE scope_type = 'COUNTRY')                                                 AS aov_country_value,
    (SELECT COALESCE(SUM(net_revenue), 0) FROM {ANALYTICS_SCHEMA}.fct_customer_month) AS customer_month_net,
    (SELECT COALESCE(SUM(net_revenue), 0) FROM {ANALYTICS_SCHEMA}.customer_revenue)   AS customer_net,
    (SELECT COALESCE(SUM(identified_customer_net_revenue), 0) FROM {ANALYTICS_SCHEMA}.monthly_revenue
      WHERE scope_type = 'ALL')                                                     AS monthly_identified_net,
    (SELECT COALESCE(SUM(net_revenue), 0) FROM {ANALYTICS_SCHEMA}.product_revenue
      WHERE scope_type = 'ALL')                                                     AS product_all_net,
    (SELECT COALESCE(SUM(net_revenue), 0) FROM {ANALYTICS_SCHEMA}.product_revenue
      WHERE scope_type = 'COUNTRY')                                                 AS product_country_net,
    (SELECT COUNT(*) - COUNT(DISTINCT stock_code) FROM {ANALYTICS_SCHEMA}.dim_products) AS product_dim_duplicates,
    (SELECT COUNT(DISTINCT source_run_id) FROM (
        SELECT source_run_id FROM {ANALYTICS_SCHEMA}.fct_orders
        UNION ALL SELECT source_run_id FROM {ANALYTICS_SCHEMA}.fct_customer_month
        UNION ALL SELECT source_run_id FROM {ANALYTICS_SCHEMA}.dim_products
        UNION ALL SELECT source_run_id FROM {ANALYTICS_SCHEMA}.order_value
        UNION ALL SELECT source_run_id FROM {ANALYTICS_SCHEMA}.monthly_retention
        UNION ALL SELECT source_run_id FROM {ANALYTICS_SCHEMA}.customer_revenue
        UNION ALL SELECT source_run_id FROM {ANALYTICS_SCHEMA}.product_revenue))   AS metric_run_ids,
    (SELECT MIN(source_run_id) FROM (
        SELECT source_run_id FROM {ANALYTICS_SCHEMA}.fct_orders
        UNION ALL SELECT source_run_id FROM {ANALYTICS_SCHEMA}.fct_customer_month
        UNION ALL SELECT source_run_id FROM {ANALYTICS_SCHEMA}.dim_products
        UNION ALL SELECT source_run_id FROM {ANALYTICS_SCHEMA}.order_value
        UNION ALL SELECT source_run_id FROM {ANALYTICS_SCHEMA}.monthly_retention
        UNION ALL SELECT source_run_id FROM {ANALYTICS_SCHEMA}.customer_revenue
        UNION ALL SELECT source_run_id FROM {ANALYTICS_SCHEMA}.product_revenue))   AS metric_run_id
"""


def verify_build(db_path: Path, run_id: str, sha: str) -> dict[str, Any]:
    """Cross-layer checks after dbt build: provenance and the money bridge.

    These compare totals between layers; they do not define any business metric.
    The dbt data tests check the same identities inside the graph; repeating the
    essentials here ties them to this run's run_id and source fingerprint.
    """
    con = duckdb.connect(str(db_path), read_only=True)
    try:
        cursor = con.execute(_RECONCILIATION_SQL)
        names = [d[0] for d in cursor.description]
        r = dict(zip(names, cursor.fetchone()))
    except duckdb.Error as exc:
        raise ReconciliationError(f"Reconciliation query failed: {exc}") from exc
    finally:
        con.close()

    checks = {
        "raw snapshot belongs to this run": r["raw_run_ids"] == 1 and r["raw_run_id"] == run_id,
        "raw snapshot has this source fingerprint": r["raw_sha256"] == sha,
        "staging built from this run": r["stg_run_ids"] == 1 and r["stg_run_id"] == run_id,
        "monthly_revenue built from this run": r["monthly_run_ids"] == 1 and r["monthly_run_id"] == run_id,
        "staging rows = raw rows": r["stg_rows"] == r["raw_rows"],
        "classified rows = raw rows": r["audit_rows"] == r["raw_rows"],
        "classified signed value = raw signed value": r["audit_signed_value"] == r["raw_signed_value"],
        "eligible + excluded = raw signed value":
            r["audit_eligible_value"] + r["audit_excluded_value"] == r["raw_signed_value"],
        "eligible classified value = revenue events": r["audit_eligible_value"] == r["event_net"],
        "gross - returns = net": r["event_gross"] - r["event_returns"] == r["event_net"],
        "monthly ALL scope = net": r["monthly_all_net"] == r["event_net"],
        "monthly COUNTRY scope = net": r["monthly_country_net"] == r["event_net"],
        "metric models built from this run": r["metric_run_ids"] == 1 and r["metric_run_id"] == run_id,
        "orders = qualifying sale invoices":
            r["order_rows"] == r["event_sale_invoices"] and r["order_sale_lines"] == r["event_sale_rows"],
        "order value = gross sales": r["order_value_sum"] == r["event_gross"],
        "AOV inputs (ALL and COUNTRY) = orders":
            r["aov_all_orders"] == r["order_rows"] and r["aov_all_value"] == r["order_value_sum"]
            and r["aov_country_value"] == r["order_value_sum"],
        "customer revenue = identified net":
            r["customer_net"] == r["event_identified_net"] and r["customer_month_net"] == r["event_identified_net"]
            and r["monthly_identified_net"] == r["event_identified_net"],
        "product revenue (ALL and COUNTRY) = net":
            r["product_all_net"] == r["event_net"] and r["product_country_net"] == r["event_net"],
        "one dim_products row per stock code": r["product_dim_duplicates"] == 0,
    }
    failed = [name for name, ok in checks.items() if not ok]
    values = {k: _jsonable(v) for k, v in r.items()}
    if failed:
        raise ReconciliationError(f"Reconciliation failed: {failed}; values: {json.dumps(values)}")
    return {"checks_passed": list(checks), "values": values}


def _mark_succeeded(db_path: Path, run_id: str, sha: str, dbt_seconds: float, reconciliation: dict[str, Any]) -> None:
    """Write 'succeeded' only if this run is still the latest attempt and still owns the snapshot."""
    con = duckdb.connect(str(db_path))
    try:
        updated = con.execute(
            f"""UPDATE {RUNS_TABLE}
                SET build_state = ?, completed_at_utc = ?, dbt_seconds = ?, reconciliation = ?
                WHERE run_id = ?
                  AND build_state = ?
                  AND source_file_sha256 = ?
                  AND run_id = (SELECT run_id FROM {RUNS_TABLE} ORDER BY started_at_utc DESC LIMIT 1)
                  AND run_id = (SELECT MIN(run_id) FROM {RAW_TABLE})
                  AND (SELECT COUNT(DISTINCT run_id) FROM {RAW_TABLE}) = 1""",
            [STATE_SUCCEEDED, _utc_now(), dbt_seconds, json.dumps(reconciliation),
             run_id, STATE_BUILDING, sha],
        ).fetchone()[0]
    finally:
        con.close()
    if updated != 1:
        raise PipelineError(f"Run {run_id} could not be marked succeeded: it is no longer the latest "
                            f"attempt or no longer owns the raw snapshot.")


def run_pipeline(source_path: Path, db_path: Path) -> dict[str, Any]:
    """Full run: snapshot -> dbt build -> reconciliation -> 'succeeded'.

    ingest_source commits a 'started' row before touching data (invalidating any earlier
    success) and closes its connection before dbt runs. Any failure or interruption after
    that marks the run 'failed'; a crash leaves it 'building'. Neither is reportable.
    """
    result = ingest_source(source_path, db_path, pipeline_mode="full")
    run_id, sha = result["run_id"], result["source_file_sha256"]
    try:
        _update_run(db_path, run_id, "build_state = ?", [STATE_BUILDING])
        dbt_seconds = run_dbt_build(db_path)
        reconciliation = verify_build(db_path, run_id, sha)
        _mark_succeeded(db_path, run_id, sha, dbt_seconds, reconciliation)
    except BaseException as exc:
        _mark_failed(db_path, run_id, exc)
        raise
    _log(f"Run {run_id}: dbt build and {len(reconciliation['checks_passed'])} reconciliation checks "
         f"passed (state {STATE_SUCCEEDED})")
    result.update(mode="full", build_state=STATE_SUCCEEDED, dbt_seconds=dbt_seconds, reconciliation=reconciliation)
    return result


def reportable_run(con: duckdb.DuckDBPyConnection) -> dict[str, Any] | None:
    """The latest run if it is reportable (succeeded and owns the raw snapshot), else None."""
    row = con.execute(
        f"""SELECT run_id, source_file_sha256, completed_at_utc FROM {RUNS_TABLE}
            WHERE run_id = (SELECT run_id FROM {RUNS_TABLE} ORDER BY started_at_utc DESC LIMIT 1)
              AND build_state = ?
              AND run_id = (SELECT MIN(run_id) FROM {RAW_TABLE})
              AND (SELECT COUNT(DISTINCT run_id) FROM {RAW_TABLE}) = 1""",
        [STATE_SUCCEEDED],
    ).fetchone()
    return None if row is None else {"run_id": row[0], "source_file_sha256": row[1], "completed_at_utc": row[2]}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Online Retail analytics pipeline. With no mode flag: validate the source, "
            "replace the raw DuckDB snapshot, run the repository dbt build (models and data "
            "tests), verify reconciliations, then mark the run 'succeeded'. Relative paths "
            "resolve against the repository root."
        ),
    )
    parser.add_argument(
        "--source",
        help=f"Source file (.xlsx original workbook or .csv test fixture). "
        f"Default: ${SOURCE_ENV_VAR}, else '{DEFAULT_SOURCE}'.",
    )
    parser.add_argument(
        "--db",
        help=f"DuckDB warehouse path. Overrides ${DB_ENV_VAR}; default '{DEFAULT_DB}'.",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--audit-only",
        action="store_true",
        help="Validate and profile the source in memory; do not open or modify the warehouse.",
    )
    mode.add_argument(
        "--ingest-only",
        action="store_true",
        help="Validate the source and replace the raw snapshot; do not run dbt.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        source_path = resolve_source_path(args.source)
        if args.audit_only:
            result = audit_source(source_path)
        elif args.ingest_only:
            result = ingest_source(source_path, resolve_db_path(args.db))
        else:
            result = run_pipeline(source_path, resolve_db_path(args.db))
    except PipelineError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
