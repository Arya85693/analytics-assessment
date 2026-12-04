"""Phase 1 tests: source validation and raw snapshot ingestion.

Every test writes to a temporary database under pytest's tmp_path. The module
fixture `project_warehouse_untouched` fails the run if the project warehouse
(data/warehouse.duckdb) is created or modified while the tests run.
"""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import json
import os
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import duckdb
import openpyxl
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

import pipeline  # noqa: E402

FIXTURE = REPO_ROOT / "tests" / "fixtures" / "retail_fixture.csv"
FIXTURE_ROWS = 23

# Reference values for the original workbook, from the independent OOXML audit
# recorded in PROJECT_MASTER.md section 3.
ORIGINAL_SHA256 = "43465a06f2ccf7c8b5bd2892bc7defb52f97487934fe93b16ae4c3936424676d"


@pytest.fixture(scope="module", autouse=True)
def project_warehouse_untouched():
    warehouse = REPO_ROOT / pipeline.DEFAULT_DB

    def state():
        return (warehouse.stat().st_mtime_ns, warehouse.stat().st_size) if warehouse.exists() else None

    before = state()
    yield
    assert state() == before, "tests modified the project warehouse"


@pytest.fixture()
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "test_warehouse.duckdb"


def read_fixture() -> list[dict[str, str]]:
    with FIXTURE.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def query(db: Path, sql: str, params: list | None = None) -> list[tuple]:
    con = duckdb.connect(str(db), read_only=True)
    try:
        return con.execute(sql, params or []).fetchall()
    finally:
        con.close()


def write_csv(path: Path, rows: list[dict[str, str]], columns=pipeline.EXPECTED_COLUMNS) -> Path:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(columns), extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    return path


def run_cli(*args: str, cwd: Path, env_overrides: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k not in (pipeline.DB_ENV_VAR, pipeline.SOURCE_ENV_VAR)}
    env.update(env_overrides or {})
    return subprocess.run(
        [sys.executable, str(REPO_ROOT / "pipeline.py"), *args],
        cwd=cwd, env=env, capture_output=True, text=True, timeout=120,
    )


# --------------------------------------------------------------------------- ingestion


def test_fixture_ingestion_preserves_every_row_and_value(db_path: Path):
    result = pipeline.ingest_source(FIXTURE, db_path)
    source = read_fixture()

    assert result["build_state"] == "raw_loaded"
    assert result["profile"]["row_count"] == FIXTURE_ROWS == len(source)

    rows = query(db_path, """
        SELECT source_row_number, "InvoiceNo", "StockCode", "Description", "Quantity",
               "InvoiceDate", "UnitPrice", "CustomerID", "Country", source_file_sha256, run_id
        FROM raw.source_transactions ORDER BY source_row_number""")
    assert [r[0] for r in rows] == list(range(2, FIXTURE_ROWS + 2))  # physical row identity
    sha = hashlib.sha256(FIXTURE.read_bytes()).hexdigest()
    for row, src in zip(rows, source):
        assert row[1] == src["InvoiceNo"]
        assert row[2] == src["StockCode"]  # exact text, including trailing spaces
        assert row[3] == (src["Description"] or None)
        assert row[4] == int(src["Quantity"])
        assert row[5] == dt.datetime.fromisoformat(src["InvoiceDate"])
        assert row[6] == Decimal(src["UnitPrice"])  # exact decimal, no rounding
        assert row[7] == (src["CustomerID"] or None)
        assert row[8] == src["Country"]
        assert row[9] == sha
        assert row[10] == result["run_id"]


def test_raw_schema_types(db_path: Path):
    pipeline.ingest_source(FIXTURE, db_path)
    types = dict(query(db_path, """
        SELECT column_name, data_type FROM information_schema.columns
        WHERE table_schema = 'raw' AND table_name = 'source_transactions'"""))
    assert types == {
        "source_row_number": "BIGINT",
        "InvoiceNo": "VARCHAR",
        "StockCode": "VARCHAR",
        "Description": "VARCHAR",
        "Quantity": "BIGINT",
        "InvoiceDate": "TIMESTAMP",
        "UnitPrice": "DECIMAL(18,6)",
        "CustomerID": "VARCHAR",
        "Country": "VARCHAR",
        "source_file_sha256": "VARCHAR",
        "run_id": "VARCHAR",
    }


def test_edge_cases_are_preserved_not_dropped(db_path: Path):
    profile = pipeline.ingest_source(FIXTURE, db_path)["profile"]
    assert profile["duplicate_extra_occurrences"] == 1  # duplicate-looking pair kept
    assert profile["missing_customer_id"] == 5
    assert profile["missing_description"] == 1
    assert profile["negative_quantity"] == 5
    assert profile["zero_unit_price"] == 2
    assert profile["negative_unit_price"] == 2
    assert profile["invoice_c_prefix"] == 4
    assert profile["invoice_non_numeric"] == 5
    assert profile["sub_penny_unit_price"] == 3
    assert profile["distinct_invoices"] == 20
    assert profile["min_invoice_date"] == "2010-12-01 09:00:00"
    assert profile["max_invoice_date"] == "2011-03-06 09:00:00"
    assert [m["month"] for m in profile["months"]] == ["2010-12", "2011-01", "2011-02", "2011-03"]
    expected_sum = sum(Decimal(r["Quantity"]) * Decimal(r["UnitPrice"]) for r in read_fixture())
    assert Decimal(profile["raw_signed_quantity_x_price"]) == expected_sum


def test_run_metadata_recorded(db_path: Path):
    result = pipeline.ingest_source(FIXTURE, db_path)
    (run,) = query(db_path, """
        SELECT run_id, pipeline_mode, build_state, source_file_name, source_format,
               source_file_sha256, source_file_bytes, row_count, min_invoice_date, max_invoice_date,
               started_at_utc <= raw_loaded_at_utc, error_message, source_profile
        FROM raw.ingestion_runs""")
    assert run[:8] == (
        result["run_id"], "ingest_only", "raw_loaded", "retail_fixture.csv", "csv",
        hashlib.sha256(FIXTURE.read_bytes()).hexdigest(), FIXTURE.stat().st_size, FIXTURE_ROWS,
    )
    assert run[8] == dt.datetime(2010, 12, 1, 9, 0)
    assert run[9] == dt.datetime(2011, 3, 6, 9, 0)
    assert run[10] is True
    assert run[11] is None
    assert json.loads(run[12])["row_count"] == FIXTURE_ROWS


def test_reingestion_replaces_rather_than_appends(db_path: Path):
    snapshot_sql = """SELECT source_row_number, "InvoiceNo", "StockCode", "Description", "Quantity",
                             "InvoiceDate", "UnitPrice", "CustomerID", "Country"
                      FROM raw.source_transactions ORDER BY source_row_number"""
    first = pipeline.ingest_source(FIXTURE, db_path)
    first_rows = query(db_path, snapshot_sql)
    second = pipeline.ingest_source(FIXTURE, db_path)

    assert query(db_path, snapshot_sql) == first_rows
    assert query(db_path, "SELECT COUNT(*) FROM raw.source_transactions") == [(FIXTURE_ROWS,)]
    assert query(db_path, "SELECT DISTINCT run_id FROM raw.source_transactions") == [(second["run_id"],)]
    runs = query(db_path, "SELECT run_id, build_state FROM raw.ingestion_runs ORDER BY started_at_utc")
    assert runs == [(first["run_id"], "raw_loaded"), (second["run_id"], "raw_loaded")]
    assert first["profile"] == second["profile"]


# --------------------------------------------------------------------------- failure behavior


def test_invalid_row_rolls_back_and_keeps_previous_snapshot(db_path: Path, tmp_path: Path, monkeypatch):
    good = pipeline.ingest_source(FIXTURE, db_path)
    rows = read_fixture()
    rows[-1]["InvoiceDate"] = "not-a-date"  # last row, so earlier chunks are already inserted
    bad = write_csv(tmp_path / "bad.csv", rows)
    monkeypatch.setattr(pipeline, "CHUNK_ROWS", 5)

    with pytest.raises(pipeline.RowValidationError) as excinfo:
        pipeline.ingest_source(bad, db_path)
    assert excinfo.value.error_count == 1
    assert "row 24: InvoiceDate: unparseable timestamp" in str(excinfo.value)

    # Previous snapshot untouched; latest run is 'failed' (not reportable).
    assert query(db_path, "SELECT COUNT(*), MIN(run_id), MAX(run_id) FROM raw.source_transactions") == [
        (FIXTURE_ROWS, good["run_id"], good["run_id"])
    ]
    latest = query(db_path, """SELECT build_state, error_message FROM raw.ingestion_runs
                               ORDER BY started_at_utc DESC LIMIT 1""")[0]
    assert latest[0] == "failed"
    assert "RowValidationError" in latest[1]
    assert query(db_path, "SELECT COUNT(*) FROM raw.ingestion_runs WHERE build_state = 'succeeded'") == [(0,)]


@pytest.mark.parametrize(
    ("column", "value", "message"),
    [
        ("Quantity", "1.5", "Quantity: non-integral quantity"),
        ("Quantity", "", "Quantity: required value is missing"),
        ("UnitPrice", "abc", "UnitPrice: non-numeric price"),
        ("UnitPrice", "1.0000001", "UnitPrice: price '1.0000001' has more than 6 decimal places"),
        ("InvoiceNo", "", "InvoiceNo: required value is missing"),
        ("StockCode", "   ", "StockCode: required value is missing"),
        ("InvoiceDate", "2011-01-01T09:00:00+01:00", "InvoiceDate: timezone-aware timestamp"),
    ],
)
def test_malformed_values_are_rejected(db_path: Path, tmp_path: Path, column: str, value: str, message: str):
    rows = read_fixture()
    rows[0][column] = value
    with pytest.raises(pipeline.RowValidationError, match="row 2: " + message.replace("(", r"\(")):
        pipeline.ingest_source(write_csv(tmp_path / "bad.csv", rows), db_path)
    assert query(db_path, "SELECT build_state FROM raw.ingestion_runs") == [("failed",)]
    # No raw snapshot was ever committed to this database.
    assert query(db_path, """SELECT COUNT(*) FROM information_schema.tables
                             WHERE table_schema = 'raw' AND table_name = 'source_transactions'""") == [(0,)]


def test_all_invalid_rows_are_counted(db_path: Path, tmp_path: Path):
    rows = read_fixture()
    for row in rows[:3]:
        row["Quantity"] = "x"
    with pytest.raises(pipeline.RowValidationError) as excinfo:
        pipeline.ingest_source(write_csv(tmp_path / "bad.csv", rows), db_path)
    assert excinfo.value.error_count == 3


def test_schema_mismatch_is_rejected(db_path: Path, tmp_path: Path):
    columns = [c for c in pipeline.EXPECTED_COLUMNS if c != "Country"]
    bad = write_csv(tmp_path / "missing_column.csv", read_fixture(), columns=columns)
    with pytest.raises(pipeline.SchemaValidationError, match=r"missing: \['Country'\]"):
        pipeline.ingest_source(bad, db_path)
    assert query(db_path, "SELECT build_state FROM raw.ingestion_runs") == [("failed",)]


def test_missing_source_does_not_touch_database(db_path: Path, tmp_path: Path):
    with pytest.raises(pipeline.SourceUnavailableError, match="Source file not found"):
        pipeline.ingest_source(tmp_path / "absent.xlsx", db_path)
    assert not db_path.exists()


def test_unsupported_format_is_rejected(db_path: Path, tmp_path: Path):
    other = tmp_path / "data.json"
    other.write_text("{}")
    with pytest.raises(pipeline.SourceUnavailableError, match="Unsupported source format"):
        pipeline.ingest_source(other, db_path)
    assert not db_path.exists()


# --------------------------------------------------------------------------- Excel reader


def make_workbook(path: Path, sheet: str = pipeline.EXPECTED_SHEET) -> Path:
    workbook = openpyxl.Workbook()
    ws = workbook.active
    ws.title = sheet
    ws.append(list(pipeline.EXPECTED_COLUMNS))
    # Mirrors the cell types openpyxl returns for the original workbook:
    # numeric invoice/stock/customer cells, string cancellation invoices and
    # alphanumeric codes, float prices, datetime cells, empty CustomerID.
    ws.append([536365, 71053, "WHITE METAL LANTERN", 6, dt.datetime(2010, 12, 1, 8, 26), 3.39, 17850, "United Kingdom"])
    ws.append(["C536379", "85123A", "WHITE HANGING HEART", -1, dt.datetime(2010, 12, 1, 9, 41), 2.55, 14527.0, "United Kingdom"])
    ws.append([536370, "POST", "POSTAGE", 3, dt.datetime(2010, 12, 1, 8, 45), 18, None, "France"])
    # openpyxl rounds serials to milliseconds on read; a .996 s residue survives
    # and must be rounded to the nearest second by the loader.
    ws.append([536371, 22423, None, 1, dt.datetime(2010, 12, 1, 9, 0, 0, 996_000), 0.001, None, "France"])
    ws.append([None] * 8)  # fully empty physical row: skipped, but row numbering continues
    ws.append([536372, 22423, "REGENCY CAKESTAND", 2, dt.datetime(2010, 12, 1, 9, 1), 12.75, 13047, "United Kingdom"])
    workbook.save(path)
    return path


def test_xlsx_ingestion_normalizes_excel_types(db_path: Path, tmp_path: Path):
    result = pipeline.ingest_source(make_workbook(tmp_path / "mini.xlsx"), db_path)
    assert result["source_format"] == "xlsx"
    assert result["loader_stats"]["blank_rows_skipped"] == 1
    assert result["loader_stats"]["timestamps_rounded_to_second"] == 1
    rows = query(db_path, """SELECT source_row_number, "InvoiceNo", "StockCode", "Description",
                                    "InvoiceDate", "UnitPrice", "CustomerID"
                             FROM raw.source_transactions ORDER BY 1""")
    assert rows == [
        (2, "536365", "71053", "WHITE METAL LANTERN", dt.datetime(2010, 12, 1, 8, 26), Decimal("3.39"), "17850"),
        (3, "C536379", "85123A", "WHITE HANGING HEART", dt.datetime(2010, 12, 1, 9, 41), Decimal("2.55"), "14527"),
        (4, "536370", "POST", "POSTAGE", dt.datetime(2010, 12, 1, 8, 45), Decimal("18"), None),
        (5, "536371", "22423", None, dt.datetime(2010, 12, 1, 9, 0, 1), Decimal("0.001"), None),
        (7, "536372", "22423", "REGENCY CAKESTAND", dt.datetime(2010, 12, 1, 9, 1), Decimal("12.75"), "13047"),
    ]


def test_xlsx_wrong_sheet_is_rejected(db_path: Path, tmp_path: Path):
    with pytest.raises(pipeline.SchemaValidationError, match="no sheet named 'Online Retail'"):
        pipeline.ingest_source(make_workbook(tmp_path / "mini.xlsx", sheet="Sheet1"), db_path)


def test_corrupt_xlsx_is_rejected(db_path: Path, tmp_path: Path):
    corrupt = tmp_path / "corrupt.xlsx"
    corrupt.write_bytes(b"not a zip archive")
    with pytest.raises(pipeline.SourceUnavailableError, match="Cannot open workbook"):
        pipeline.ingest_source(corrupt, db_path)


@pytest.mark.parametrize(
    ("value", "expected"),
    [(2.55, "2.55"), (2.5499999999999998, "2.55"), (0.001, "0.001"), (18, "18"), ("1.234567", "1.234567"), (1e-05, "0.00001")],
)
def test_price_normalization_is_exact(value, expected):
    assert pipeline.normalize_price(value) == expected


@pytest.mark.parametrize(("value", "expected"), [(17850, "17850"), (17850.0, "17850"), ("C536379", "C536379"), (" 85123A ", " 85123A ")])
def test_identifier_normalization(value, expected):
    assert pipeline.normalize_identifier(value, required=True) == expected


def test_non_integral_identifier_rejected():
    with pytest.raises(pipeline._ValueError):
        pipeline.normalize_identifier(17850.5, required=False)


# --------------------------------------------------------------------------- CLI and paths


def test_path_resolution(monkeypatch):
    monkeypatch.delenv(pipeline.DB_ENV_VAR, raising=False)
    monkeypatch.delenv(pipeline.SOURCE_ENV_VAR, raising=False)
    assert pipeline.resolve_db_path() == (REPO_ROOT / "data" / "warehouse.duckdb").resolve()
    assert pipeline.resolve_source_path() == (REPO_ROOT / "Online Retail.xlsx").resolve()
    monkeypatch.setenv(pipeline.DB_ENV_VAR, "elsewhere/x.duckdb")
    assert pipeline.resolve_db_path() == (REPO_ROOT / "elsewhere" / "x.duckdb").resolve()
    assert pipeline.resolve_db_path("cli.duckdb") == (REPO_ROOT / "cli.duckdb").resolve()  # CLI wins


def test_cli_help(tmp_path: Path):
    result = run_cli("--help", cwd=tmp_path)
    assert result.returncode == 0
    for flag in ("--source", "--db", "--audit-only", "--ingest-only"):
        assert flag in result.stdout


def test_cli_full_run_with_missing_source_fails_before_touching_database(tmp_path: Path):
    # No mode flag = full run (exercised end to end in test_dbt_pipeline.py). A missing
    # source must still fail before the warehouse is created or dbt is invoked.
    db = tmp_path / "w.duckdb"
    result = run_cli("--source", str(tmp_path / "absent.xlsx"), "--db", str(db), cwd=tmp_path)
    assert result.returncode == 1
    assert "Source file not found" in result.stderr
    assert "dbt" not in result.stderr.lower()
    assert not db.exists()


def test_cli_audit_only_does_not_create_database(tmp_path: Path):
    db = tmp_path / "w.duckdb"
    # Relative --source resolves against the repository root, not the cwd.
    result = run_cli("--source", "tests/fixtures/retail_fixture.csv", "--audit-only",
                     cwd=tmp_path, env_overrides={pipeline.DB_ENV_VAR: str(db)})
    assert result.returncode == 0, result.stderr
    output = json.loads(result.stdout)
    assert output["mode"] == "audit_only"
    assert output["profile"]["row_count"] == FIXTURE_ROWS
    assert not db.exists()


def test_cli_ingest_only_uses_env_database(tmp_path: Path):
    db = tmp_path / "env.duckdb"
    result = run_cli("--source", "tests/fixtures/retail_fixture.csv", "--ingest-only",
                     cwd=tmp_path, env_overrides={pipeline.DB_ENV_VAR: str(db)})
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["database"] == str(db.resolve())
    assert query(db, "SELECT COUNT(*) FROM raw.source_transactions") == [(FIXTURE_ROWS,)]


def test_cli_missing_source_exit_code(tmp_path: Path):
    db = tmp_path / "w.duckdb"
    result = run_cli("--source", str(tmp_path / "absent.xlsx"), "--ingest-only", "--db", str(db), cwd=tmp_path)
    assert result.returncode == 1
    assert "Source file not found" in result.stderr
    assert not db.exists()


# --------------------------------------------------------------------------- original workbook (opt-in)


@pytest.mark.skipif(os.environ.get("RUN_FULL_SOURCE_TESTS") != "1",
                    reason="full workbook audit takes ~2 minutes; set RUN_FULL_SOURCE_TESTS=1")
def test_original_workbook_audit_matches_reference():
    source = REPO_ROOT / pipeline.DEFAULT_SOURCE
    if not source.exists():
        pytest.skip("original workbook not present")
    if pipeline.file_sha256(source) != ORIGINAL_SHA256:
        pytest.skip("workbook differs from the verified original; exact assertions do not apply")
    profile = pipeline.audit_source(source)["profile"]
    assert profile["row_count"] == 541_909
    assert profile["missing_customer_id"] == 135_080
    assert profile["negative_quantity"] == 10_624
    assert profile["zero_unit_price"] == 2_515
    assert profile["negative_unit_price"] == 2
    assert profile["invoice_c_prefix"] == 9_288
    assert profile["duplicate_extra_occurrences"] == 5_268
    assert profile["distinct_invoices"] == 25_900
    assert profile["invoices_multi_customer"] == 0
    assert profile["invoices_multi_country"] == 0
    assert profile["invoices_multi_timestamp"] == 43
