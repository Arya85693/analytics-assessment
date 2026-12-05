# Metrics documentation

This file defines the five business KPIs, their exact calculation, lineage and validation evidence. The canonical executable queries are in `metrics_definitions.sql` (labeled `[Q0]`–`[Q10]`).

| KPI | Model(s) | Canonical query |
|---|---|---|
| 1. Monthly Net Merchandise Revenue (global and by country) | `monthly_revenue` | Q1, Q2 |
| 2. Monthly Customer Retention Rate | `monthly_retention` (from `fct_customer_month`) | Q3, Q4 |
| 3. Average Order Value | `order_value` (from `fct_orders`) | Q5, Q6 |
| 4. Observed Customer Revenue | `customer_revenue`, `fct_customer_month` | Q7, Q8 |
| 5. Top Products by Net Revenue | `product_revenue`, `dim_products` | Q9, Q10 |

**Dashboard:** `dashboard.py` reads these marts through `report_queries.py`. Each function applies one canonical query to the selected months and scope, with bound parameters: Q1/Q2 for revenue, Q4 for the retention headline, Q5 for weighted AOV, Q8 for observed customer revenue and Q10 for products. The dashboard defines no metric of its own.

**Before querying:** run `python pipeline.py`, then confirm `[Q0]` returns `is_reportable = true`. Results are certified only for a run that succeeded and owns the current raw snapshot.

**Shared conventions:**
- Every KPI reuses the single classification in `stg_transactions` and the revenue events in `int_revenue_events`. No model redefines eligibility or revenue.
- `scope_type = 'ALL'` with `country_key = '__ALL__'` is the global scope; `scope_type = 'COUNTRY'` uses the sale-line Country. Never add ALL rows to COUNTRY rows, and never average per-country rates or ratios.
- Ratios (retention, AOV) expose their numerator and denominator. Any multi-month or multi-country figure is `SUM(numerator) / SUM(denominator)`.
- Partial months carry `is_partial_month = true` (December 2011) and must be labelled when shown.

All money is GBP. The dataset carries no currency field; GBP is the source's stated currency.

**Filters, anonymous rows and returns by KPI.** The date filter is an inclusive range of calendar months; a month is the month of the transaction or, for orders, of the order.

| KPI | Date filter | Country filter | Missing CustomerID | Returns |
|---|---|---|---|---|
| Net revenue | Revenue month | Sale-line country | Included; also reported as `anonymous_net_revenue` | Subtracted in the month recorded |
| Retention | Activity month. The first selected month still uses the month before it as its denominator. | Purchases in the same country in both months | Excluded (cannot be tracked) | Not activity |
| AOV | Order month (earliest eligible sale line) | Order's sale-line country | Included (1,371 anonymous orders) | Not deducted: AOV is before subsequent returns |
| Observed customer revenue | Customer-month rows in range, summed to one row per customer (`[Q8]`) | Customer-month rows in that country | Excluded (cannot be attributed) | Subtracted; returns-only customers included |
| Top products | Revenue month, aggregated before ranking | Sale-line country | Included | Subtracted from the product in the month recorded |

**Refresh and latency (all five KPIs).**
- **Source.** A static 2010–2011 snapshot. There is no streaming, schedule or freshness SLA.
- **Refresh.** All five KPIs refresh together when `python pipeline.py` is run on demand. The run is a full rebuild: it replaces the raw snapshot and rebuilds every model.
- **Latency.** Observed latency from running the command to updated marts is about one minute on the development laptop. One run took about 172 s while the machine was under load. These are measurements, not a guarantee.
- **Failed builds.** Results are reportable only when the latest run succeeded and owns the raw snapshot (`[Q0]`). A failed or partial build is never served as current; the dashboard refuses to show figures instead.

## Monthly Net Merchandise Revenue

**What it measures:** the value of paid merchandise sold in a calendar month, minus merchandise returns recorded in that month.

This is **net paid merchandise revenue under the selected classification policy**. It is not accounting revenue and not cash received. Postage, discounts, fees, vouchers, manual adjustments and bad-debt entries are excluded by design (see `docs/data_quality_findings.md`).

**Formula (per month and scope):**

    gross_merchandise_sales = Σ line_amount over `sale` rows
    return_amount_abs       = Σ −line_amount over `return` rows      (positive magnitude)
    net_merchandise_revenue = gross_merchandise_sales − return_amount_abs
    line_amount             = Quantity × UnitPrice                    (exact DECIMAL(24,6))

**Eligible rows:** a row is classified once, in `stg_transactions`, using these rules in order; the first match wins.

| Order | Class | Rule | Counts toward revenue |
|---|---|---|---|
| 1 | `non_merchandise` | StockCode matches neither merchandise pattern | no |
| 2 | `negative_price_adjustment` | merchandise, UnitPrice < 0 | no |
| 3 | `zero_value` | merchandise, UnitPrice = 0 | no |
| 4 | `sale` | merchandise, UnitPrice > 0, Quantity > 0, numeric InvoiceNo | **yes** (+) |
| 5 | `return` | merchandise, UnitPrice > 0, Quantity < 0, InvoiceNo starts with `C` | **yes** (−) |
| 6 | `inventory_adjustment` | merchandise, UnitPrice > 0, Quantity < 0, other InvoiceNo | no |
| 7 | `unclassified` | anything else | no |

The merchandise patterns are `^[0-9]{5}[A-Z]*$` and `^DCGS(SGIRL|SBOY|[0-9]{4}[A-Z]*)$`. They are applied to the trimmed, upper-cased StockCode.

**Policy decisions:**
- **Returns** reduce revenue in the month they were recorded. They are not matched back to the original purchase, because the data has no reliable key linking them.
- **Anonymous rows** (no CustomerID) are included. The mart also splits net revenue into `identified_customer_net_revenue` and `anonymous_net_revenue`.
- **Scope:**
  - `scope_type = 'ALL'`, `country_key = '__ALL__'` covers all countries.
  - `scope_type = 'COUNTRY'` uses the country recorded on each sale or return line.
  - A blank country would become `'__UNKNOWN__'`; none occur in the source.
  - Country rows sum exactly to the global row for every month.
- **Partial months:** coverage is computed from the source itself.
  - A month is complete when the source's observed date range spans its first to its last calendar day.
  - For the original workbook, December 2011 is partial (data ends 2011-12-09).
  - December 2010 counts as complete because the source starts on 2010-12-01. That is observed coverage, not proof that every transaction was collected.
  - Partial months are flagged by `is_partial_month` and must be labelled when shown.
- **Precision:**
  - UnitPrice is DECIMAL(18,6); line values and totals are DECIMAL(24,6).
  - Fractional pennies (e.g. 0.001) are kept, and nothing is rounded before aggregation.
  - Round to 2 decimals only for display.

**Grain and lineage:**

    raw.source_transactions        one row per source row (pipeline.py)
      -> stg_transactions          one row per source row; normalization + classification
      -> int_revenue_events        one row per sale/return row; signed revenue_amount
      -> monthly_revenue           one row per revenue_month x scope_type x country_key
         audit_transactions        classification and money bridge (transaction_class x stock_code_group)

The `monthly_revenue` grid is dense: every observed month × (global + every source country), with zeros where no revenue was recorded.

**Example query:**

    SELECT revenue_month, net_merchandise_revenue, is_partial_month
    FROM analytics.monthly_revenue
    WHERE scope_type = 'ALL'
    ORDER BY revenue_month;

**Verified result (original workbook):**
- Gross sales: 10,271,433.06
- Returns: 478,724.18
- Net: **9,792,708.88**
  - identified customers: 8,286,663.32
  - anonymous: 1,506,045.56

dbt data tests and `pipeline.py` reconciliation checks confirm on every build that:
- gross − returns = net
- the monthly global and country totals equal the revenue events
- the classified rows account for every source row and the full raw signed total of 9,747,747.934

**Freshness:** the source is a static 2010–2011 file, refreshed manually by running `python pipeline.py`.
- Results are reportable only when the latest run in `raw.ingestion_runs` has `build_state = 'succeeded'` and owns the current raw snapshot.
- There is no schedule and no freshness SLA.

**Known limitations:**
- **Manual (`M`) reversals:** see [Manual (M) adjustments](#manual-m-adjustments-identified-potential-reversals) below. June 2011 includes a £38,970 sale that heuristic matching indicates may have been reversed with code `M`.
- **Same-month cancellations:** very large orders cancelled within minutes inflate gross sales and returns, but not net revenue, in December 2011 and January 2011.

## Monthly Customer Retention Rate

**What it measures:** of the identified customers who purchased in the previous calendar month, the share who purchased again in the current calendar month.

**Activity definition:** a customer is *active* in a month when they have at least one eligible paid merchandise `sale` line in that month (`fct_customer_month.is_purchase_active`). Returns, zero-value rows and non-merchandise rows are not activity. Anonymous rows cannot be tracked and are excluded.

**Formula (per month m and scope):**

    prior_month_customers (denominator) = active customers in calendar month m − 1
    retained_customers    (numerator)   = of those, customers also active in month m
    retention_rate                      = retained_customers / prior_month_customers

- `retention_rate` is NULL for the first observed month (no prior month exists) and whenever the denominator is 0. It is never reported as 0 in those cases.
- Months are consecutive calendar months. A customer active in December and March but not January or February is not retained in March.
- **Global scope** (`ALL`) counts each customer once per month, regardless of how many countries they bought in.
- **Country scope** requires purchases in the same country in both months. A customer who moves from France to the UK is new in the UK.
- Country rates must not be averaged to get a global rate, and global retention is not the sum of country numerators (a customer can be in several countries).
- The prior month is computed from full history inside the model, so a display filter that starts at month m still uses the correct month m − 1 denominator.
- `is_partial_month` and `prior_month_is_partial` carry the coverage flags. December 2011 is partial, so its 22.3% must not be compared with full months.
- **Headline:** the latest month whose own and prior month are both complete and whose rate is defined (`[Q4]`). On the original workbook this is **November 2011: 616 / 1,361 = 45.26%**.

**Grain and lineage:**

    int_revenue_events -> fct_customer_month   customer_id x activity_month x country_key
                       -> monthly_retention    activity_month x scope_type x country_key (dense, 507 rows)

**Known limitations:**
- Anonymous purchases (no CustomerID) cannot be tracked, so retention describes identified customers only.
- A customer who skips one or more months and then returns counts as not retained. Cohort and rolling-window retention are not implemented.
- December 2011 is partial, so its rate (22.3%) is not comparable with full months.

## Average Order Value

**What it measures:** the average value of a qualifying purchase order, before subsequent returns.

**Order definition (`fct_orders`, one row per invoice):**
- A qualifying order is a normalized InvoiceNo with at least one eligible `sale` line. Return (`C`) invoices, zero-value-only invoices and non-merchandise-only invoices are not orders.
- `order_value` = Σ eligible sale line amounts on the invoice. Postage, fees and other non-merchandise lines on the same invoice are excluded.
- `order_ts` = the earliest eligible sale-line timestamp (42 orders carry more than one timestamp, never more than one minute apart, and none spans two months).
- `customer_id` is set only when the invoice has exactly one non-null CustomerID; `customer_status` is `identified`, `anonymous` or `conflicted`. `order_country_key` is the single sale-line country, or `'__CONFLICTED__'`. On the original workbook there are 0 conflicted customers and 0 conflicted countries; the sentinels exist so a conflict is visible rather than silently assigned.
- Anonymous orders (1,371) are kept.

**Formula:**

    AOV = SUM(order_value_total) / SUM(order_count)

`order_value` exposes both inputs per month × scope. For any selection, sum both and divide once. The unweighted mean of monthly AOVs (£525.80 on the original workbook) is wrong and must not be used.

**Grain and lineage:**

    int_revenue_events (sale) -> fct_orders    one row per qualifying purchase invoice
                              -> order_value   order_month x scope_type x country_key (dense, 507 rows)

**Verified result (original workbook):** 19,773 orders, order value £10,271,433.06 (equal to gross merchandise sales), **AOV £519.47**. December 2011's AOV (£754.28) includes the £168,469.60 order cancelled the same day and is a partial month.

**Known limitations:**
- AOV measures order value before subsequent returns, so orders that were later cancelled still count at full value.
- A few very large orders move monthly AOV noticeably.
- Non-merchandise lines on an invoice (postage, fees) are excluded from its value.

## Observed Customer Revenue

**What it measures:** the signed eligible merchandise revenue (sales minus returns) each identified customer generated during the observed period, and its average across customers.

This is **observed historical revenue, not predictive customer lifetime value.** No churn, margin, discounting or forecast is applied.

**Definition:**
- Population: every identified customer with at least one eligible sale or return. This includes the 28 returns-only customers (a return with no eligible purchase in the observed period); 30 customers have negative net revenue.
- Anonymous transactions are excluded (they cannot be attributed).
- 10 CustomerIDs in the source have only ineligible rows (9 with only manual `M` adjustments, 1 with only a zero-value row) and are not counted.

**Formula:**

    customer net revenue     = Σ revenue_amount over the customer's eligible sale and return lines
    average observed revenue = Σ customer net revenue / number of eligible identified customers

**Interfaces:**
- `customer_revenue`: one row per customer over the full observation period. Use it unfiltered only.
- For a period or country selection, filter `fct_customer_month`, aggregate to one row per customer, then average (`[Q8]`). Filtering `customer_revenue` by month is not possible, and averaging customer-month rows would weight customers by their number of active months.

**Grain and lineage:**

    int_revenue_events (identified) -> fct_customer_month -> customer_revenue (one row per customer)

**Verified result (original workbook):** 4,362 eligible identified customers, total £8,286,663.32 (equal to `identified_customer_net_revenue` in `monthly_revenue`), **average £1,899.74**, median £645.69.

**Known limitations:**
- This is historical revenue within a 12.3-month window, not lifetime value. Customers acquired late in the window look smaller.
- The mean is skewed by large wholesale-like customers (median £645.69).
- Anonymous revenue (£1,506,045.56) cannot be attributed to any customer.
- See the manual-adjustment note below for customer 15098.

## Top Products by Net Revenue

**What it measures:** merchandise products ranked by signed net revenue (sales minus returns) for a selected period and scope.

**Definition:**
- Product identity is the normalized StockCode. Descriptions are never used as a join or grouping key.
- Signed: returns reduce a product's revenue in the month they were recorded. Anonymous transactions are included.
- `product_revenue` is sparse at month × scope × country × stock_code. **Aggregate the selection first, then rank**: `ORDER BY net_revenue DESC, stock_code ASC` (the StockCode makes ties deterministic).
- `product_description` comes from `dim_products`: the description on the most recent eligible sale with a non-blank description (ties broken by the higher source row number), falling back to the StockCode (144 of 3,942 products). 641 products carry more than one description in the source; the canonical one is used everywhere.
- `dim_products` has exactly one row per StockCode, so joining it cannot multiply rows (tested).

**Grain and lineage:**

    stg_transactions (merchandise) -> dim_products      one row per stock_code
    int_revenue_events             -> product_revenue   revenue_month x scope_type x country_key x stock_code

**Verified full-source top 10 (global scope, all months):**

| Rank | StockCode | Description | Net revenue (£) |
|---:|---|---|---:|
| 1 | 22423 | REGENCY CAKESTAND 3 TIER | 164,762.19 |
| 2 | 85123A | CREAM HANGING HEART T-LIGHT HOLDER | 99,846.98 |
| 3 | 47566 | PARTY BUNTING | 98,302.98 |
| 4 | 85099B | JUMBO BAG RED RETROSPOT | 92,356.03 |
| 5 | 23084 | RABBIT NIGHT LIGHT | 66,756.59 |
| 6 | 22086 | PAPER CHAIN KIT 50'S CHRISTMAS | 63,791.94 |
| 7 | 84879 | ASSORTED COLOUR BIRD ORNAMENT | 58,959.73 |
| 8 | 79321 | CHILLI LIGHTS | 53,768.06 |
| 9 | 22502 | PICNIC BASKET WICKER SMALL | 51,041.37 |
| 10 | 22197 | POPCORN HOLDER | 50,987.47 |

The top 10 was reproduced independently from `stg_transactions`. Product totals equal net revenue (£9,792,708.88) in both the global and the country scope.

**Known limitations:**
- Product identity relies on StockCode heuristics, not a catalog.
- The canonical description may differ from some historical labels.
- Rank 9 (22502) depends on one potentially reversed manual adjustment (see below).

## Manual (M) adjustments: identified potential reversals

The classification policy is unchanged: code `M` ("Manual") is non-merchandise, and every `M` line is excluded from revenue.

**What the data shows:** `M` lines on cancellation invoices total −£146,784.46 (244 lines). Heuristic matching (same customer, same day, a sale line whose amount equals the `M` amount) pairs 7 of those lines, −£39,007.61 in total, with merchandise sales:
- 3 lines each match exactly one candidate sale line: C556445 (£38,970.00), C578073 (£20.16) and C567867 (£4.00).
- 4 lines (£13.45) each match several candidate sale lines on one invoice, so the reversed product cannot be identified.

£39,007.61 is the **value of the potential reversals identified by heuristic matching**. It is not a proven lower or upper bound on the total economic discrepancy. An equal amount on the same day is consistent with a reversal but does not prove one, and other `M` lines may also reverse merchandise without matching (69 of them, −£34,619.07, have no CustomerID and cannot be matched at all).

**Implications if the matched lines are reversals:**
- **Net paid merchandise revenue** (`monthly_revenue`) includes the £39,007.61 of matched sales, almost all in June 2011 (£38,970 of £724,991.03). Read net revenue as "merchandise sales minus merchandise returns recorded with a product code".
- **Observed customer revenue:** customer 15098 shows £39,619.50 (rank 20 of 4,362), of which £38,970 is the potentially reversed sale. Average observed revenue would fall by about £8.94 (from £1,899.74).
- **Product revenue:** StockCode 22502 ranks 9th at £51,041.37. Without invoice 556444 (60 × PICNIC BASKET WICKER 60 PIECES) it would be £12,071.37 and outside the top 10, and 23298 SPOTTY BUNTING (£42,700.02) would enter at rank 10.
- **AOV:** the canonical AOV measures purchase-order value *before subsequent returns*, so order 556444 (£38,970) is correctly a qualifying order and the canonical figures (June 2011 £484.43, full period £519.47) stand. As an **alternative interpretation only**, removing that order as if it were cancelled would give £459.17 and £517.52. That is not a correction to the canonical AOV.
- **Retention:** unaffected. Customer 15098 placed 3 orders in June 2011 and is active that month either way.

Full evidence: `docs/data_quality_findings.md` §5.

## Validation evidence

Every build (`python pipeline.py`) runs, and must pass before the run is marked `succeeded`:
- **dbt build** (117 nodes: 1 seed, 11 models, 105 data tests): uniqueness and not-null keys for every model; accepted values for scopes and statuses; `product_revenue.stock_code` → `dim_products` relationships; and singular tests that recompute each KPI by a different route:
  - `assert_orders_reconcile_to_sale_events`: order count, value, timestamps, customer and country status per invoice versus sale events.
  - `assert_order_value_reconciles`: per-scope and per-month totals versus `fct_orders`, AOV = numerator / denominator, NULL for no orders.
  - `assert_customer_month_reconciles`, `assert_customer_revenue_reconciles`: identified net revenue and customer count versus the revenue events and `monthly_revenue`.
  - `assert_retention_matches_independent_recount`: every numerator and denominator recounted from the sale events with `EXISTS` subqueries; bounds and NULL rules.
  - `assert_product_revenue_reconciles`: global and country totals, per-product totals, country split = global, no fan-out.
  - `assert_dim_products_canonical_description`: descriptions recomputed with `arg_max` instead of the model's window function.
- **`pipeline.py` reconciliation** (19 checks): provenance (every metric model built from this run) and the cross-layer identities (orders = qualifying invoices, order value = gross sales, AOV inputs = orders, customer revenue = identified net, product revenue = net, one product row per StockCode).
- **pytest** (`tests/test_dbt_pipeline.py`): the fixture is built through the real CLI and every KPI is compared with values derived by hand, including weighted vs unweighted AOV, cross-country deduplication, zero-denominator NULLs and returns-only customers. Every query in `metrics_definitions.sql` is executed and its result checked.
- **Independent SQL** on the original workbook (outside dbt, from `stg_transactions`): 19,773 orders / £10,271,433.06; 4,362 customers / £8,286,663.32; all 507 retention rows recounted with 0 mismatches; top 10 products identical.
