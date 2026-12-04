-- Staging must come from exactly one raw run, and it must be the latest pipeline attempt.
with stg as (select count(distinct source_run_id) as runs, min(source_run_id) as run_id from {{ ref('stg_transactions') }}),
latest as (
    select run_id from {{ source('raw', 'ingestion_runs') }}
    order by started_at_utc desc limit 1
)
select 'staging spans ' || stg.runs || ' runs, or is not from the latest run' as failure
from stg left join latest on stg.run_id = latest.run_id
where stg.runs <> 1 or latest.run_id is null
