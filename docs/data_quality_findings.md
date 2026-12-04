# Data quality findings and transaction classification

All figures below come from the original `Online Retail.xlsx` (SHA-256 `43465a06…424676d`). They were measured on the loaded snapshot and checked with independent SQL against the raw table. Monetary values are GBP.

## 1. Source profile

| Measure | Value |
|---|---:|
| Source rows | 541,909 (all loaded; none dropped or deduplicated) |
| Exact duplicate rows (all 8 fields identical) | 5,268 extra occurrences in 4,879 groups (kept) |
| Missing CustomerID (anonymous rows) | 135,080 |
| Missing Description | 1,454 |
| Negative Quantity | 10,624 |
| Zero / negative UnitPrice | 2,515 / 2 |
| InvoiceNo starting with `C` (cancellation) | 9,288 |
| Other non-numeric InvoiceNo | 3 (`A563185`–`A563187`, bad-debt adjustments) |
| Invoices with more than one customer / country / timestamp | 0 / 0 / 43 |
| Date range | 2010-12-01 08:26 to 2011-12-09 12:50 |
| Raw signed Σ Quantity × UnitPrice | 9,747,747.934 |

Cleaning applied in `stg_transactions`:
- **Normalization:** InvoiceNo and StockCode are trimmed and upper-cased. 1,977 StockCodes contain lowercase letters, such as `85123a` and `gift_0001_10`.
- **Trimming:** Description is trimmed. 113,452 Descriptions have leading or trailing whitespace, and blank values become NULL.
- **Kept as observed:** Country values are kept as recorded, including `Unspecified` (446 rows) and `European Community`.

## 2. Merchandise classification

A row is merchandise when its normalized StockCode matches one of two allow-patterns: `^[0-9]{5}[A-Z]*$` (3,926 codes) or `^DCGS(SGIRL|SBOY|[0-9]{4}[A-Z]*)$` (16 codes). These patterns are heuristics fitted to this dataset, not a retailer product catalog.

Every other code is non-merchandise. The 16 such codes in the source were each reviewed (descriptions and signed value) and are listed in `seeds/special_stock_codes.csv` with a reason. A future code that matches no pattern and isn't in the seed would be classified `unrecognized_code`. There are none in this source.

| StockCode | Most common description | Rows | Signed value | Category | Why excluded |
|---|---|---:|---:|---|---|
| `POST` | POSTAGE | 1,256 | 66,230.64 | shipping | Delivery charge |
| `DOT` | DOTCOM POSTAGE | 710 | 206,245.48 | shipping | Delivery charge |
| `M` | Manual | 572 | -68,671.64 | manual_adjustment | Manual adjustment with no identifiable product (see §5) |
| `C2` | CARRIAGE | 144 | 6,986.00 | shipping | Delivery charge |
| `D` | Discount | 77 | -5,696.22 | discount | Separately recorded discount |
| `S` | SAMPLES | 63 | -3,049.39 | samples | Samples write-off, mostly on cancellation invoices |
| `BANK CHARGES` | Bank Charges | 37 | -7,175.639 | fee | Financial fee |
| `AMAZONFEE` | AMAZON FEE | 34 | -221,520.50 | fee | Marketplace fee |
| `CRUK` | CRUK Commission | 16 | -7,933.43 | fee | Charity commission |
| `GIFT_0001_10`…`_50` (5 codes) | Dotcomgiftshop Gift Voucher £10–£50 | 34 | 685.81 | gift_voucher | Stored value, not merchandise |
| `PADS` | PADS TO MATCH ALL CUSHIONS | 4 | 0.003 | nominal_placeholder | Priced at 0.001; not a paid product |
| `B` | Adjust bad debt | 3 | -11,062.06 | bad_debt | Accounting adjustment |
| **Total** | | **2,950** | **-44,960.946** | | |

**Long codes that match the patterns:** only three merchandise codes have 7 or more characters.
- `15056BL` is a real product (EDWARDIAN PARASOL BLACK).
- `79323GR` and `79323LP` are zero-priced write-offs ("Unsaleable, destroyed."), so they fall into `zero_value`.

## 3. Transaction classes

Classes are assigned in a fixed order, and the first rule that matches wins:

1. `non_merchandise`
2. `negative_price_adjustment`
3. `zero_value`
4. `sale`: price > 0, quantity > 0, numeric invoice
5. `return`: price > 0, quantity < 0, `C` invoice
6. `inventory_adjustment`
7. `unclassified`

| Class | Rows | Signed value | In net revenue |
|---|---:|---:|---|
| `sale` | 527,758 | 10,271,433.06 | yes |
| `return` | 8,704 | -478,724.18 | yes |
| `non_merchandise` | 2,950 | -44,960.946 | no |
| `zero_value` | 2,497 | 0.00 | no |
| `negative_price_adjustment` | 0 | 0.00 | no |
| `inventory_adjustment` | 0 | 0.00 | no |
| `unclassified` | 0 | 0.00 | no |

What this shows about the source:
- **Negative prices:** both negative-price rows have StockCode `B`, so they classify as non-merchandise before the price rule is reached.
- **Negative quantities on normal invoices:** there are 1,336 such rows, all merchandise and all zero-priced. Their descriptions are stock notes, not products: 862 are blank, and others include "check", "damages", "damaged", "?" and "Unsaleable, destroyed.". They classify as `zero_value`, not `inventory_adjustment`.
- **`C` invoices:** none contains a positive-quantity line.

The `inventory_adjustment` and `unclassified` classes remain in the logic so other datasets are handled. dbt raises a warning (`warn_unclassified_rows`) if any row is unclassified.

## 4. Financial bridge (exact, DECIMAL)

| Component | GBP |
|---|---:|
| Gross paid merchandise sales | 10,271,433.06 |
| − Recorded merchandise returns (magnitude) | 478,724.18 |
| **= Net paid merchandise revenue** | **9,792,708.88** |
| + Excluded signed value (non-merchandise; zero-price rows contribute 0) | -44,960.946 |
| **= Raw signed Σ Quantity × UnitPrice** | **9,747,747.934** |

| Split | GBP |
|---|---:|
| Net revenue, identified customers | 8,286,663.32 |
| Net revenue, anonymous rows (no CustomerID) | 1,506,045.56 |

How the bridge is enforced:
- dbt data tests assert these identities on every build.
- `pipeline.py` asserts them again for the current run.
- They were also reproduced with independent SQL written directly against `raw.source_transactions`.

## 5. Findings that affect interpretation

1. **Manual (`M`) reversals of merchandise sales.**
   - **The case:** a sale of 60 × PICNIC BASKET WICKER (invoice 556444, £38,970.00, 2011-06-10) is followed 3 minutes later by cancellation invoice C556445, which carries a single `M` line of exactly -£38,970.00 for the same customer instead of a product-code return.
   - **Effect:** under the approved policy the sale counts as revenue but the `M` line does not, so June 2011 net revenue includes a £38,970 sale that heuristic matching indicates may have been reversed.
   - **Scale:** `M` lines on cancellation invoices total -£146,784.46 (244 lines). Heuristic matching (same customer, same day, a sale line whose amount equals the `M` amount) pairs 7 of them, -£39,007.61 in total, with merchandise sales:
     - 3 lines each match exactly one candidate sale line: C556445 (£38,970.00, product 22502), C578073 (£20.16, product 22712) and C567867 (£4.00, product 16045).
     - 4 lines (C546870 £5.00, C565428 £4.25, C558712 £2.95, C580510 £1.25) each match 2–6 candidate sale lines on one invoice, so the reversed product cannot be identified.
   - **Interpretation:** £39,007.61 is the **value of the potential reversals identified by heuristic matching**. It is not a proven lower or upper bound on the total economic discrepancy:
     - equal same-day amounts are consistent with a reversal but do not prove one, so some matched lines may not be reversals;
     - other `M` lines may also reverse merchandise without matching, and 69 of them (-£34,619.07) have no CustomerID and cannot be matched at all.
   - **Implications if the matched lines are reversals:**
     - *Net paid merchandise revenue* includes the £39,007.61 of matched sales, almost all in June 2011. Net revenue should be read as merchandise sales minus merchandise returns recorded with a product code.
     - *Customer revenue:* customer 15098 shows £39,619.50 observed revenue (rank 20 of 4,362), of which £38,970 is the matched sale. The average observed revenue (£1,899.74) would fall by about £8.94.
     - *Product revenue:* StockCode 22502 (canonical description PICNIC BASKET WICKER SMALL; the matched sale line reads PICNIC BASKET WICKER 60 PIECES) ranks 9th at £51,041.37. Without invoice 556444 it would be £12,071.37 and outside the top 10.
     - *AOV:* the canonical AOV is purchase-order value before subsequent returns, so order 556444 is correctly a qualifying order and the canonical AOV (£484.43 for June 2011, £519.47 for the full period) is unchanged. As an **alternative interpretation only**, treating that order as cancelled and removing it would give £459.17 and £517.52. This is not a correction to the canonical AOV.
     - *Retention:* unaffected (customer 15098 has other June 2011 purchases).
   - **Status (owner decision, Phase 3):** the classification is kept as is (`M`, `PADS` and `S` unchanged), and no reversal-to-order matching is implemented. Financial totals and benchmarks are unchanged. The limitation is disclosed in `metrics_documentation.md`.
2. **Large same-day offsetting pairs.** Two very large orders were cancelled within minutes using the product code, so they net to zero within their month.
   - 80,995 × PAPER CRAFT, LITTLE BIRDIE (£168,469.60, 2011-12-09)
   - 74,215 × MEDIUM CERAMIC TOP STORAGE JAR (£77,183.60, 2011-01-18)

   They still inflate gross sales and returns for December 2011 and January 2011.
3. **Calendar coverage.**
   - December 2010 has activity from Dec 1 to Dec 23. The source starts on Dec 1, so the month counts as calendar-complete under the reporting convention. This does not prove every transaction was collected.
   - December 2011 ends on Dec 9 and is flagged partial.
4. **Anonymous activity.** 165 returns (-£4,320.85) have no CustomerID. They are included in net revenue but cannot be attributed to a customer.
5. **Multi-timestamp invoices.** 43 invoices carry more than one timestamp. In every case the timestamps differ by at most 1 minute and fall on the same day, so monthly revenue is unaffected. Phase 3 decision: an order's timestamp is its earliest eligible sale line (`fct_orders.order_ts`); 42 of these invoices are qualifying orders, and none spans two months.
6. **Order attribution.** Every qualifying sale invoice has at most one non-null CustomerID and exactly one country, and no invoice mixes identified and anonymous sale lines. `fct_orders` still records `conflicted` / `'__CONFLICTED__'` sentinels so any future conflict is visible instead of silently assigned (0 on the original workbook).
7. **Product descriptions.** 641 of 3,942 merchandise StockCodes carry more than one description, and 144 have no non-blank description on any eligible sale. `dim_products` picks one canonical description per StockCode (latest eligible sale, else the StockCode), and descriptions are never used as keys.
