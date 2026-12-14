# Schemas

## finra_short_daily
One row per `(trade_date, symbol)`, aggregated across market codes.

| column | type | notes |
|---|---|---|
| trade_date | DATE | primary key with symbol |
| symbol | VARCHAR | |
| short_volume | BIGINT | short-sale volume (flow) |
| total_volume | BIGINT | |
| short_ratio | DOUBLE | short / total |
| short_volume_pct | DOUBLE | short_ratio × 100 |
| short_avg_5d | DOUBLE | rolling mean, 5 trading days |
| short_avg_20d | DOUBLE | rolling mean, 20 trading days |
| z_score | DOUBLE | vs 20-day window |
| z_score_window | INTEGER | days in the window |

Indexes: `(symbol, trade_date)`, `(trade_date)`.

## ingest_log
One row per attempted date: `trade_date` (PK), `status`
(`ok` / `skip_403` / `skip_404` / `error`), `rows_loaded`,
`source_url`, `message`, `ingested_at_utc`.
