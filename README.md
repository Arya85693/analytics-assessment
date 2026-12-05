# Online Retail Analytics

An end-to-end analytics pipeline for the UCI **Online Retail** dataset (541,909 transaction lines from a UK online retailer, December 2010 to December 2011). It is built with Python, DuckDB, dbt and Streamlit.

- `pipeline.py` validates the source workbook and loads it into a local DuckDB warehouse.
- dbt classifies every row and builds tested models for five business KPIs.
- The KPIs are exposed as reusable SQL queries and as a filterable local dashboard.

Every build is reconciled to the penny against the raw source. Results are only treated as current after the build and every check have passed.

## Dashboard

**[Dashboard PDF: `docs/dashboard.pdf`](docs/dashboard.pdf)**: a static, single-page snapshot of the default view (full period, all countries).

![Online Retail Performance dashboard: full period, all countries](docs/dashboard_preview.png)

The dashboard runs locally with Streamlit; it is not hosted publicly. To use it interactively, run it as described in [Quick start](#quick-start).

- **Filters:**
  - an inclusive calendar-month range and **All Countries** or one country;
  - **Reset filters** restores the full period and all countries.
  - KPI cards, trends and products follow the selected country. The country table always lists every country for the selected months, as labelled comparative context.
- **Revenue chart measure:** switches the chart between net revenue (default), gross sales and returns. The net revenue KPI card is unchanged.
- **CSV downloads:** monthly revenue and the top-10 products for the current selection, with exact GBP values.
- **Themes:**
  - Light (default; used for the PDF);
  - Dark ([preview](docs/dashboard_preview_dark.png)).
  - Switching theme keeps the current filters.
- **Hover:** charts show exact values on hover. Methodology notes are always visible, and an expander links to the full documentation.

## Assessment deliverables

| Deliverable | Status | Where |
|---|---|---|
| Data pipeline: load, clean, validate, type and load to a warehouse | Implemented | [`pipeline.py`](pipeline.py), [`models/staging/stg_transactions.sql`](models/staging/stg_transactions.sql) |
| Five core KPIs as reusable tables plus SQL | Implemented | [`models/marts/`](models/marts/), [`metrics_definitions.sql`](metrics_definitions.sql) |
| Metric documentation: definition, SQL logic, refresh, caveats | Implemented | [`metrics_documentation.md`](metrics_documentation.md) |
| Single-page dashboard: 5 KPIs, revenue and retention trends, top-10 products bar chart, country table, 2 filters | Implemented (local) | [`dashboard.py`](dashboard.py) |
| Shareable dashboard output | Implemented | [`docs/dashboard.pdf`](docs/dashboard.pdf), [`docs/dashboard_preview.png`](docs/dashboard_preview.png) |
| README: setup, architecture, decisions, refresh, time, priorities, next steps | Implemented | This file |
| Runnable code with pinned requirements | Implemented | [`requirements.txt`](requirements.txt) |

Work done beyond the brief:
- the dbt layer with 105 data tests;
- 19 cross-layer reconciliation checks;
- successful-build gating, so stale or failed outputs are never reported;
- a synthetic test fixture run through the real dbt graph;
- a [data-quality investigation](docs/data_quality_findings.md).

## Quick start

Verified on Windows 11 with Python 3.13.7 from a fresh `git clone` and a new virtual environment (see [Testing and reproducibility](#testing-and-reproducibility)). The macOS/Linux commands are standard equivalents and have **not** been tested.

### 1. Clone and install

```powershell
git clone https://github.com/Arya85693/analytics-assessment.git
cd analytics-assessment
py -3.13 -m venv .venv                      # or: python -m venv .venv  (Python 3.13.7)
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

The commands in this README call the virtual environment's interpreter directly (`.\.venv\Scripts\python.exe`), so no activation is needed. This avoids the PowerShell execution-policy error that `.\.venv\Scripts\Activate.ps1` can raise. If activation works on your machine, you can activate the environment and use `python` instead. Activation itself was not tested.

macOS/Linux (untested):

```bash
python3.13 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

### 2. Get the source workbook

The workbook is not committed: it is a third-party dataset, it is about 23 MB, and the pipeline fingerprints whichever copy it loads.

1. Download the dataset from the UCI Machine Learning Repository: <https://archive.ics.uci.edu/dataset/352/online+retail>.
2. Extract `Online Retail.xlsx` from the archive into the repository root, keeping the name exactly.
3. Optionally, confirm it is the verified copy. Its SHA-256 should be `43465a06f2ccf7c8b5bd2892bc7defb52f97487934fe93b16ae4c3936424676d`. On Windows run `Get-FileHash "Online Retail.xlsx" -Algorithm SHA256`; on macOS/Linux run `shasum -a 256 "Online Retail.xlsx"`.

The pipeline reads a local file and does not download the data itself. Only the UCI workbook above has been verified. The Kaggle mirror named in the assessment has not been tested, and the pipeline accepts only `.xlsx` workbooks and UTF-8 `.csv` files.

### 3. Build, explore, test

```powershell
.\.venv\Scripts\python.exe pipeline.py                        # full build (about 1 minute observed)
.\.venv\Scripts\python.exe -m streamlit run dashboard.py      # then open http://localhost:8501
.\.venv\Scripts\python.exe -m pytest -q                       # 81 passed, 1 skipped
```

On macOS/Linux, replace `.\.venv\Scripts\python.exe` with `.venv/bin/python`.

### Run the SQL metric queries

[`metrics_definitions.sql`](metrics_definitions.sql) holds one labelled query per KPI view, `[Q0]` to `[Q10]`. Run `[Q0]` first: it confirms the warehouse is reportable. To print every query result against the built warehouse:

```powershell
.\.venv\Scripts\python.exe -c "import duckdb; c=duckdb.connect('data/warehouse.duckdb', read_only=True); [print(next(l for l in s.query.splitlines() if l.startswith('-- [Q')), c.execute(s.query).fetchall()[:3], sep='\n') for s in duckdb.extract_statements(open('metrics_definitions.sql', encoding='utf-8').read())]"
```

The queries also run in any DuckDB client connected to `data/warehouse.duckdb`.

### Pipeline options

| Command | Effect |
|---|---|
| `pipeline.py` | Full run: validate the source, replace the raw snapshot, `dbt build`, reconcile, then mark the run `succeeded` |
| `pipeline.py --audit-only` | Validate and profile the source in memory. No database is opened or created. |
| `pipeline.py --ingest-only` | Validate and replace the raw snapshot only. The run stays `raw_loaded`, so the dashboard refuses to report until a full run succeeds. |
| `--source PATH` / `ANALYTICS_SOURCE_PATH` | Source file. Default `Online Retail.xlsx` in the repository root. |
| `--db PATH` / `ANALYTICS_DB_PATH` | Warehouse file. Default `data/warehouse.duckdb`. The dashboard and dbt read the same variable. |

A command-line option overrides the environment variable, which overrides the default. Relative paths resolve against the repository root. The warehouse is generated, so `*.duckdb` is git-ignored and nothing in it is committed.

To rebuild and retest only the dbt models from the existing raw snapshot:

```powershell
.\.venv\Scripts\dbt.exe build --profiles-dir . --project-dir .
```

## Architecture

The design is ELT. Python only validates the source and loads it unchanged. All classification and every metric are SQL models in dbt, and the dashboard reads finished marts through parameterized queries.

```mermaid
flowchart TD
    SRC["Online Retail.xlsx<br/>541,909 rows"] --> PY["pipeline.py<br/>validate, type, fingerprint (SHA-256)"]
    PY -->|"atomic snapshot replacement"| RAW[("raw.source_transactions<br/>+ raw.ingestion_runs")]
    SEED["seeds/special_stock_codes.csv"] --> STG
    RAW --> STG["stg_transactions<br/>normalize + classify every row"]
    STG --> EVT["int_revenue_events<br/>sale and return lines"]
    STG --> AUD["audit_transactions<br/>money bridge"]
    STG --> DIM["dim_products"]
    EVT --> ORD["fct_orders"]
    EVT --> FCM["fct_customer_month"]
    EVT --> MR["monthly_revenue"]
    STG --> MR
    FCM --> RET["monthly_retention"]
    MR --> RET
    ORD --> OV["order_value"]
    MR --> OV
    FCM --> CR["customer_revenue"]
    EVT --> PR["product_revenue"]
    DIM --> PR
    MR & RET & OV & CR & PR --> SQL["metrics_definitions.sql"]
    MR & RET & OV & FCM & PR --> RQ["report_queries.py"]
    RQ --> DASH["dashboard.py (Streamlit)"]
    DASH --> PDF["docs/dashboard.pdf"]

    T1{{"105 dbt data tests"}} -.-> STG
    T2{{"19 reconciliation checks"}} -.-> MR
    T3{{"build_state = succeeded<br/>for this raw snapshot"}} -.-> RQ
```

How it works:
1. **Load.** `pipeline.py` validates the header and every cell (types, integral quantities, exact prices, timestamps). It records the file's SHA-256 and replaces `raw.source_transactions` in a single transaction. If any row is invalid, the previous snapshot is kept.
2. **Transform and test.** `dbt build` runs the seed, the 11 models and the 105 data tests in dependency order.
3. **Reconcile.** `pipeline.py` then runs 19 reconciliation checks across layers: provenance, row preservation, and identities such as order value = gross sales and product revenue = net revenue.
4. **Gate.** Only after steps 2 and 3 pass is the run marked `succeeded`. If any step fails, the run is marked `failed`.
5. **Report.** The dashboard and the SQL interface report only the latest run, only if it succeeded and owns the raw snapshot, and only from marts built by that run. Otherwise the dashboard shows why and the recovery command.

## Data models and metrics

| Model | Grain | Purpose | Built from |
|---|---|---|---|
| `stg_transactions` | 1 row per source row | Normalized codes and text, exact `line_amount`, and the single `transaction_class` | raw snapshot, seed |
| `int_revenue_events` | 1 row per eligible sale or return line | Signed `revenue_amount`: the only revenue input to the metrics | `stg_transactions` |
| `audit_transactions` | class × stock-code group | Money bridge from the raw signed total to net revenue | `stg_transactions` |
| `fct_orders` | 1 row per qualifying purchase invoice | Order value, timestamp, customer and country status | `int_revenue_events` |
| `fct_customer_month` | customer × month × country | Identified-customer net revenue and purchase activity | `int_revenue_events` |
| `dim_products` | 1 row per StockCode | One canonical description per product | `stg_transactions` |
| `monthly_revenue` | month × scope × country | **KPI 1**: gross, returns, net, partial-month flag | `int_revenue_events`, `stg_transactions` |
| `monthly_retention` | month × scope × country | **KPI 2**: retained / prior-month customers | `fct_customer_month`, `monthly_revenue` |
| `order_value` | month × scope × country | **KPI 3**: order count and value total (AOV inputs) | `fct_orders`, `monthly_revenue` |
| `customer_revenue` | 1 row per identified customer | **KPI 4**: full-period observed revenue | `fct_customer_month` |
| `product_revenue` | month × scope × country × StockCode | **KPI 5**: net revenue per product | `int_revenue_events`, `dim_products` |

**Scope convention.** Mart rows have `scope_type = 'ALL'` with `country_key = '__ALL__'` for the global scope, or `scope_type = 'COUNTRY'` with the sale-line country.
- Never add ALL rows to COUNTRY rows.
- Never average rates across months or countries. Ratios expose their numerator and denominator, so any selection is `SUM(numerator) / SUM(denominator)`.
- The geographic breakdown reuses `monthly_revenue` (its COUNTRY rows, which sum exactly to the ALL row each month). A separate country model would duplicate it.

**Verified results** (original workbook, run `92771e2f-b976-4386-a99d-a8572544c9e8`):

| Metric | Result |
|---|---:|
| Net paid merchandise revenue | £9,792,708.88 |
| Gross merchandise sales | £10,271,433.06 |
| Eligible return magnitude | £478,724.18 |
| November 2011 customer retention | 45.26% |
| Retained / previous-month customers | 616 / 1,361 |
| Average purchase order value | £519.47 |
| Qualifying purchase orders | 19,773 |
| Average observed identified-customer revenue | £1,899.74 |
| Eligible identified customers | 4,362 |
| Top product | 22423 REGENCY CAKESTAND 3 TIER |
| Top product net revenue | £164,762.19 |

**Metric definitions in brief.** Exact formulas, lineage, filter semantics and caveats are in [`metrics_documentation.md`](metrics_documentation.md).
- **Monthly net merchandise revenue:** eligible paid merchandise sales minus eligible product-coded returns, each in its own transaction month. Not accounting revenue.
- **Customer retention:** identified customers purchasing in both of two consecutive calendar months, divided by identified purchasing customers in the earlier month. Undefined (never 0) when there is no prior month or the prior month has no customers. The global scope deduplicates customers across countries; the country scope requires activity in the same country in both months.
- **Average order value:** gross eligible purchase-order value divided by the number of qualifying purchase orders, before subsequent returns. Aggregated as a weighted ratio, not a mean of monthly AOVs.
- **Observed customer revenue:** signed historical eligible revenue per identified customer, including returns-only and negative customers. A historical proxy, not predictive lifetime value.
- **Top products:** signed eligible revenue aggregated by normalized StockCode, then ranked (`net_revenue DESC, stock_code ASC`), using one canonical description per product.

### Repository map

| Path | Role |
|---|---|
| [`pipeline.py`](pipeline.py) | CLI and orchestration: source validation, raw snapshot, `dbt build`, reconciliation, run states |
| [`dbt_project.yml`](dbt_project.yml), [`profiles.yml`](profiles.yml) | dbt project and repository-local DuckDB profile (no credentials; path from `ANALYTICS_DB_PATH`) |
| [`models/`](models/) | `staging/`, `intermediate/`, `marts/`, `audits/` SQL; `schema.yml` holds the generic tests and column docs |
| [`seeds/special_stock_codes.csv`](seeds/special_stock_codes.csv) | Versioned list of the 16 reviewed non-merchandise codes, with reasons |
| [`data_tests/`](data_tests/) | Singular SQL tests for business invariants and independent recounts |
| [`tests/`](tests/) | pytest suites and the synthetic fixture `tests/fixtures/retail_fixture.csv` |
| [`metrics_definitions.sql`](metrics_definitions.sql) | Canonical executable KPI queries `[Q0]`–`[Q10]` |
| [`metrics_documentation.md`](metrics_documentation.md) | KPI definitions, formulas, lineage, refresh and limitations |
| [`report_queries.py`](report_queries.py) | Thin, parameterized query layer used by the dashboard; enforces the reportable-run gate |
| [`dashboard.py`](dashboard.py) | Streamlit dashboard |
| [`dashboard_style.py`](dashboard_style.py) | Presentation only: Light/Dark palettes, scoped CSS and CSV export formatting |
| [`docs/data_quality_findings.md`](docs/data_quality_findings.md) | Source profile, classification evidence and financial bridge |
| [`docs/dashboard.pdf`](docs/dashboard.pdf) | Shareable dashboard snapshot |

## Engineering decisions and trade-offs

| Decision | Why | Alternative considered / limitation |
|---|---|---|
| **DuckDB** local file warehouse | Zero setup and fast columnar SQL. A reviewer reproduces it with `pip` alone. | A server warehouse such as Postgres or BigQuery would add credentials and setup. Being single-writer and local suits this exercise, not a multi-user deployment. |
| **dbt** for transformations | Modular SQL, `ref()` lineage, documented columns, and tests that run with every build | A Python script would hide lineage and tests. dbt adds a dependency and a run step. |
| **ELT**: Python loads, SQL transforms | Business rules live in one inspectable, testable place | Transforming in pandas is quicker to write but harder to audit and reuse |
| **Keep duplicate-looking rows** (5,268 extra occurrences) | Identical lines are plausible repeat purchases. The source has no line ID that would prove duplication. | Deduplicating would silently change revenue. Kept and documented instead. |
| **Source-row identity + SHA-256 fingerprint** | Every row is traceable, and every model is tied to one exact source file and run | Re-hashes the file on each run (negligible cost) |
| **Exact DECIMAL money** | Totals reconcile to the penny, including fractional prices such as 0.001 | Floats are simpler but drift. Values are rounded for display only. |
| **Dataset-specific merchandise patterns + reviewed seed** | No product catalog exists. Two StockCode patterns plus 16 reviewed special codes classify every row, and unknown codes surface as a dbt warning. | Heuristic, not authoritative. A real catalog would replace it. |
| **Anonymous rows** (135,080) | Kept in revenue, orders and products. Excluded from customer-level metrics, which need an identity. | Revenue is split into identified and anonymous parts so the gap is visible |
| **Explicit grains** (line, order, customer-month, product) | Each KPI has one correct denominator, and dimension joins are tested not to multiply rows | More models than a single wide table, but each one is simpler |
| **Consecutive-calendar-month retention** | Matches the brief and is simple to verify | Ignores customers who return after a gap. Cohort or rolling-window retention is deferred. |
| **Canonical product description** (latest eligible sale) | 641 StockCodes carry several descriptions. One rule keeps rankings stable. | A description may not match every historical label |
| **Manual `M` adjustments excluded** | They cannot be reliably linked to products. Seven heuristic matches (£39,007.61) are documented, not applied. | Net revenue may include some sales that were later reversed manually |
| **Observed revenue as the CLV proxy** | The brief asks for observed revenue. It is deterministic and testable. | Not predictive. No churn, margin or forecast. |
| **Transactional snapshot replacement + full refresh** | Each run replaces the raw snapshot atomically and rebuilds everything, so reruns are idempotent | Incremental loading is unnecessary for a static 23 MB file. It would add state and failure modes. |
| **Successful-build gating** | Failed, partial or stale outputs can never be shown as current | Recovery from a failed run is a rerun |
| **Local Streamlit + PDF snapshot** | Interactive locally and shareable as a static PDF, with no hosting or credentials | Not publicly hosted. The PDF shows one view only. |
| **Reconciliation + synthetic fixture tests** | A 23-row fixture with hand-derived expected values runs through the real pipeline and dbt graph in seconds | Fixture coverage is targeted, not exhaustive |
| **No machine learning** | Not required, and the timebox went to correctness | Predictive CLV and forecasting are possible next steps |

## Testing and reproducibility

The tests check results against values derived independently, not against the models' own output.

| Layer | What it catches | Where |
|---|---|---|
| Ingestion tests | Lost, appended or duplicated rows. Malformed values, wrong schemas, corrupt workbooks. Failed loads that do not roll back. | `tests/test_pipeline.py` |
| dbt generic tests | Duplicate or null keys, invalid scope and status values, broken product relationships (join multiplication) | `models/schema.yml` |
| dbt singular tests | Row loss in staging, misclassification, wrong signs, bridge imbalance. Each KPI recomputed by a different SQL route (for example, retention recounted with `EXISTS`). | `data_tests/` |
| Fixture tests through the real dbt graph | Hand-derived orders, AOV, retention, customer revenue and products. Weighted vs unweighted AOV, cross-country deduplication, zero-denominator NULLs, returns-only customers, retention denominators outside a filter. | `tests/test_dbt_pipeline.py` |
| Build-state tests | dbt failure, interrupted build, stale marts, ingest-only after success, out-of-order success marker | `tests/test_dbt_pipeline.py` |
| Dashboard tests | Query semantics, displayed KPI values, empty and undefined selections, refusal on missing, unreportable or stale warehouses. Also: theme switching keeps filters, reset, chart-measure values, CSV scope (Streamlit `AppTest`, on copies). | `tests/test_dashboard.py` |
| Reconciliation on every build | 19 cross-layer identities and provenance checks. A failure blocks `succeeded`. | `pipeline.py` |

**Verification evidence (December 4, 2026)**
- **Default test suite.** `pytest`: 77 passed, 1 skipped at the verification checkpoint. After the dashboard redesign, 81 passed, 1 skipped (4 new dashboard tests). The skipped test is the opt-in full-workbook audit, which passed separately with `RUN_FULL_SOURCE_TESTS=1`.
- **Production build.** `dbt build` completed 117 nodes (1 seed, 11 models, 105 data tests) with 0 warnings and 0 errors, and all 19 reconciliation checks passed.
- **Row preservation.** Raw and staging each hold 541,909 rows with 541,909 unique source-row identities.
- **Idempotency.** Independently rebuilt warehouses were compared with `EXCEPT ALL` in both directions. All 13 tables were identical row-for-row, excluding run IDs and timestamps, and the run metadata matched.
- **Queries and dashboard.** All 11 queries in `metrics_definitions.sql` reproduced the results above, and 8 representative dashboard selections were checked independently.
- **Fresh checkout.** A new `git clone` with a new virtual environment, a clean `pip check` and the same Python 3.13.7 base passed the test suite and an empty-warehouse build that matched production exactly.
- **Mutation checks.** During development, the classification and retention rules were deliberately broken once each. The dbt tests failed the build, and the files were restored. These were one-off manual checks, not part of the automated suite.

**Not verified:**
- macOS/Linux, other Python versions and other machines;
- downloading the workbook over the network (a local copy matching the SHA above was used);
- PowerShell `Activate.ps1` behaviour;
- screen readers, and narrow or mobile layouts.

The tests target the failure modes above; they do not cover every possible defect.

## Refresh behaviour

- **Source.** The data is a historical 2010–2011 snapshot, not a live feed.
- **Refresh.** `python pipeline.py` performs an on-demand full refresh. Rerun it whenever the source file changes; no schedule, SLA or automated deployment exists.
- **Dashboard.** The dashboard opens the warehouse read-only and never rebuilds it. After a rebuild, reload the page.
- **Failed builds.** If the latest run is failed, incomplete or `raw_loaded`, or any mart is stale, the dashboard refuses to show figures and names the recovery command.
- **Observed runtimes on one Windows laptop.** These are measurements, not guarantees:
  - about 61–66 s for representative full builds;
  - about 61 s in the clean-checkout environment;
  - about 172 s for one production rebuild while the machine was under load.

## Known limitations

- **Partial and edge months.** December 2011 is partial: data ends 2011-12-09, and it is flagged everywhere it appears. December 2010 counts as complete because the source starts on 2010-12-01. That is a reporting convention based on observed coverage, not proof of complete collection.
- **Historical data.** The source is historical; nothing is live.
- **Merchandise identification.** It relies on dataset-specific StockCode heuristics, not an authoritative product catalog.
- **Manual (`M`) adjustments.** Some may reverse merchandise sales but cannot be reliably linked. Seven heuristic matches total £39,007.61. That is neither proof of linkage nor an upper or lower bound on the discrepancy. See [`metrics_documentation.md`](metrics_documentation.md#manual-m-adjustments-identified-potential-reversals).
- **Anonymous transactions** cannot contribute to customer revenue or retention.
- **Returns** reduce revenue in the month they are recorded. They are not matched back to the original purchase month.
- **Observed customer revenue** is not predictive lifetime value.
- **AOV** deliberately measures purchase orders before subsequent returns.
- **Operations.** There is no scheduled refresh, production SLA, CI or deployment.
- **Untested environments.** Cross-platform reproducibility, screen-reader behaviour and narrow or mobile layouts have not been verified.
- **Dark theme.** It is applied with scoped CSS. The country dropdown keeps a light background, and the slider and radio buttons keep the Signal Blue accent.

## Time spent and prioritization

Milestones on December 4, 2026 (EST), from repository creation and commit times:

| Task | Ended (commit) | Elapsed |
|---|---|---:|
| Planning and environment setup | 4:29 PM (`6cbaba5`) | 42 min |
| Ingestion foundation | 5:24 PM (`309a4ad`) | 55 min |
| Classification and financial reconciliation | 5:56 PM (`685119a`) | 32 min |
| Analytical models and business metrics | 6:16 PM (`9a3e974`) | 20 min |
| Dashboard and reporting | 6:40 PM (`f6bc84b`) | 24 min |
| Integrated verification and reproducibility | 7:04 PM (`4f110ab`) | 24 min |
| Documentation and submission readiness | 7:19 PM (Phase 6 commit) | 15 min |
| Dashboard design and interactivity | _to be confirmed_ | _TBC_ |
| **Total** | | **212 min (3 h 32 min) through documentation; final total TBC** |

The repository was created at 3:47 PM (`74d21da`). Elapsed times are measured between commits; active coding time was not tracked separately. They include planning, AI prompting, implementation, review and verification.

**Priorities, in order:**
1. a reproducible environment;
2. preserved and validated source data;
3. a reconciled financial foundation;
4. the five KPIs;
5. the dashboard;
6. integrated verification;
7. documentation.

Correctness came before presentation because every metric and chart inherits the revenue classification. An unreconciled foundation would make a polished dashboard wrong.

## Completed and deferred work

| Completed | Deferred (optional; not assessment requirements) |
|---|---|
| Reproducible ingestion with validation and audit | GitHub Actions CI |
| Modular dbt models with 105 data tests | Scheduled refresh |
| All five KPIs as tables plus reusable SQL | Incremental ingestion and transformation |
| Metric documentation | Hosted dashboard |
| Financial reconciliation (19 checks) | Monitoring and alerting |
| Interactive dashboard (Light/Dark themes, reset, chart measure, CSV export), PDF and preview | Authoritative matching of manual reversals |
| Integrated verification and fresh-checkout reproduction | Predictive customer lifetime value |
| | Production security and access controls |

Nothing in the right-hand column is implemented. Every required deliverable is in the left-hand column.

## AI assistance

AI-assisted development was used throughout, as the assessment encourages:
- **Claude Code** wrote most of the code and tests, debugged failures and ran the verification commands.
- **ChatGPT** helped with architectural planning, engineering decisions, implementation prompts and checkpoint reviews.

I directed the work in incremental, verified checkpoints. I set the priorities and approved metric and policy decisions, reviewed each phase's verification report, and made every commit. I did not write every line by hand or rerun every automated check myself; the verification results above come from the recorded runs.

## Next steps

1. Add CI (GitHub Actions) to run `pytest` and the fixture `dbt build` on every push.
2. Schedule refreshes with freshness monitoring and alerts on failed builds.
3. Replace the StockCode heuristics with a product catalog, and resolve manual reversals with the business.
4. Add cohort retention and a predictive CLV model once the observed-revenue baseline is agreed.
5. Host the dashboard with authentication if stakeholders need live access.
