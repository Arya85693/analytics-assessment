# analytics-assessment
Reproducible retail analytics pipeline using Python, DuckDB and dbt, with validated data models, reusable business metrics and stakeholder reporting

> Work in progress. Implemented so far: validated ingestion, the dbt classification and staging layer, the five business KPIs (monthly net merchandise revenue, customer retention, average order value, observed customer revenue, top products) with financial reconciliation, and a local Streamlit dashboard. The dashboard is not hosted anywhere; a static snapshot is in `docs/dashboard.pdf`.

![Dashboard snapshot: full period, All Countries](docs/dashboard_preview.png)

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

## Dashboard

A single-page Streamlit dashboard, **Online Retail Performance**, reads the verified marts only.

    python pipeline.py                   # build and verify the warehouse first (once per source change)
    python -m streamlit run dashboard.py # then open http://localhost:8501

- **Snapshot:** [`docs/dashboard.pdf`](docs/dashboard.pdf) is a static capture of the default view (full period, All Countries) from the verified build of the original workbook. A PDF cannot be filtered; run the dashboard locally for interactivity.
- **Filters:** an inclusive start/end calendar-month range (a range slider, so the start can never be after the end) and **All Countries** or one sale-line country. The default is the full observed period and All Countries.
  - Every KPI, trend and the product ranking use the selected months and country.
  - The country table always uses the selected months. When one country is selected, it lists all countries as labelled comparative context and highlights the selected one.
  - Retention for the first selected month still compares against the month before it, even if that month is outside the selection.
- **States:** undefined values show as N/A with the reason (never as 0), partial months are flagged, and selections without activity say so.
- **Refresh:** the dashboard never builds or changes the warehouse. It opens `data/warehouse.duckdb` (or `ANALYTICS_DB_PATH`) read-only. It shows figures only when the latest pipeline run succeeded and owns the current raw snapshot, and when every mart was built from that run. Otherwise it shows the reason and the recovery command `python pipeline.py`. After rebuilding, reload the page.
- **Local only:** `.streamlit/config.toml` binds the server to `localhost`, hides developer toolbar controls and disables Streamlit usage statistics.

## Tests

    python -m pytest -q

The tests run the real pipeline and dbt graph on a small synthetic fixture (`tests/fixtures/retail_fixture.csv`), using temporary databases. `tests/test_dashboard.py` checks the reporting queries and runs the dashboard headlessly with Streamlit's `AppTest`, including missing, unreportable and incomplete warehouses. To also check the original workbook against its reference profile (takes about a minute), set `RUN_FULL_SOURCE_TESTS=1`.

## Documentation

- `metrics_documentation.md`: KPI definitions, lineage, limitations and validation evidence
- `metrics_definitions.sql`: canonical executable query for each KPI (run against the built warehouse)
- `docs/data_quality_findings.md`: source findings, transaction classification and the financial bridge
- `dashboard.py` and `report_queries.py`: the dashboard and its thin, parameterized query layer over the marts
