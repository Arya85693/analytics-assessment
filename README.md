# analytics-assessment
Reproducible retail analytics pipeline using Python, DuckDB and dbt, with validated data models, reusable business metrics and stakeholder reporting

> Work in progress. Implemented so far: validated ingestion, the dbt classification and staging layer, and the five business KPIs (monthly net merchandise revenue, customer retention, average order value, observed customer revenue, top products) with financial reconciliation. The dashboard is not built yet.

## Setup

Requires Python 3.13. A fresh virtual environment is recommended:

    python -m venv .venv
    .venv\Scripts\activate            # Windows (macOS/Linux: source .venv/bin/activate)
    pip install -r requirements.txt

The source data is the UCI **Online Retail** dataset (https://archive.ics.uci.edu/dataset/352/online+retail). It is not included in this repository. Download it and save the workbook as `Online Retail.xlsx` in the repository root, or point `ANALYTICS_SOURCE_PATH` / `--source` at it.

## Run

Run all commands from the repository root.

    python pipeline.py                 # full run: validate, load raw snapshot, dbt build, reconcile
    python pipeline.py --audit-only    # validate and profile the source; touches no database
    python pipeline.py --ingest-only   # load the raw snapshot only (not reportable)

The warehouse is `data/warehouse.duckdb`. Override it with `--db` or `ANALYTICS_DB_PATH`.

A full run marks itself `succeeded` in `raw.ingestion_runs` only after the dbt models, the dbt data tests and the reconciliation checks have all passed.

To rebuild the models from the existing raw snapshot:

    dbt build --profiles-dir . --project-dir .

## Tests

    python -m pytest -q

The tests run the real pipeline and dbt graph on a small synthetic fixture (`tests/fixtures/retail_fixture.csv`), using temporary databases. To also check the original workbook against its reference profile (takes about a minute), set `RUN_FULL_SOURCE_TESTS=1`.

## Documentation

- `metrics_documentation.md`: KPI definitions, lineage, limitations and validation evidence
- `metrics_definitions.sql`: canonical executable query for each KPI (run against the built warehouse)
- `docs/data_quality_findings.md`: source findings, transaction classification and the financial bridge
