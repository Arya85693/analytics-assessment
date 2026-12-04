-- A seeded special code must not also match a merchandise allow-pattern; otherwise the
-- pattern would silently override the audited exclusion.
select stock_code
from {{ ref('special_stock_codes') }}
where regexp_full_match(stock_code, '[0-9]{5}[A-Z]*')
   or regexp_full_match(stock_code, 'DCGS(SGIRL|SBOY|[0-9]{4}[A-Z]*)')
   or stock_code <> upper(trim(stock_code))
