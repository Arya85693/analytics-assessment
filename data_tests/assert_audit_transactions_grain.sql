select transaction_class, stock_code_group, count(*) as n
from {{ ref('audit_transactions') }}
group by 1, 2
having count(*) > 1
