# finra-report

Daily FINRA CNMS short-sale volume, ingested into DuckDB and summarized.

It downloads FINRA's public daily file, validates it completely before
inserting anything, stores one row per `(trade_date, symbol)`, recomputes
rolling metrics in one window-function update, and exports a JSON summary:
top 5 by short volume, top 5 by short %, top 5 by combined score
(total volume × short ratio) for the last 3 trading days, plus forecast
top-10s from the same calendar dates a year earlier.

> CNMS is short-**sale** volume (flow), not short interest.

## Data source

Public, no keys:
`https://cdn.finra.org/equity/regsho/daily/CNMSshvolYYYYMMDD.txt`
(pipe-delimited `Date|Symbol|ShortVolume|ShortExemptVolume|TotalVolume|Market`,
posted around 18:00 ET on the report day; non-report days answer 403/404
and are logged as skips, not errors).

## Run it

```bash
cd app
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python finra_ingest.py            # gap-fill, then yesterday
.venv/bin/python finra_ingest.py --date 2026-11-06
.venv/bin/python finra_ingest.py --export-only
```

Database: `db/finra_data.duckdb` (created on first run; not in this repo).
Summary: `exports/latest_summary.json`. Schema: see [SCHEMAS.md](SCHEMAS.md).

## Schedule on macOS (optional)

```bash
bash app/install.sh     # launchd agent, Tue–Sat 05:00 local
bash app/uninstall.sh   # removes the agent, keeps your data
```

Each run loads the previous trading day's file and first gap-fills any
missed weekday after the database's max date. It is idempotent per date:
re-running a date replaces it in one transaction.

## Notes

- Missing/invalid data fails closed: nothing is inserted for a date whose
  file does not parse and validate completely.
- `short_exempt_volume` and `market` are validated, then dropped;
  rows are aggregated across market codes.
- This is a data tool, not investment advice.

## License

MIT — see [LICENSE](LICENSE).
