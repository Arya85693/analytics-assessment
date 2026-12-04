# Metrics documentation

This file defines the implemented business metrics, their exact calculation and lineage. Metrics that are not implemented yet are listed at the end.

All money is GBP. The dataset carries no currency field; GBP is the source's stated currency.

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
- **Manual reversals:** some merchandise sales were reversed with the non-merchandise code `M`. Those reversals are excluded, so some revenue is overstated, for example £38,970 in June 2011. Details are in `docs/data_quality_findings.md` §5.
- **Same-month cancellations:** very large orders cancelled within minutes inflate gross sales and returns, but not net revenue, in December 2011 and January 2011.

## Not yet implemented

Customer Retention Rate, Average Order Value, Observed Customer Revenue and Top Products by Revenue are planned. They will reuse `stg_transactions` and `int_revenue_events`, and no definitions exist yet.
