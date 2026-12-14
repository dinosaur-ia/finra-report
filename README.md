# finra-report 📉

**Your own local Short Sale report — built to work beautifully with
[Meta Muse](https://muse.ai).**

Every trading day, FINRA publishes how much of each stock's volume was
short sales. This little project keeps that history for you, on your own
computer: it downloads FINRA's public daily file, checks it carefully,
stores it in a local DuckDB database, and writes a friendly JSON summary
you (or your Muse) can read in seconds.

What you get in the summary:

- 🏆 **Top 5 by short volume** — where the most short selling happened
- 📊 **Top 5 by short %** — where shorts were the biggest share of volume
- 🎯 **Top 5 by combined score** — high volume *and* high short %
  (total volume × short ratio)
- 🔮 **Forecast top-10s** — the same calendar dates a year earlier,
  for this week and next week

…shown for each of the last 3 trading days, across all ~12,300 symbols.

> CNMS is short-**sale** volume (the day's flow), not short interest
> (the total position). That distinction matters, and this report
> keeps it honest.

## Why local? Why Meta Muse?

Your database lives **on your machine** — no account, no API key, no
cloud bill, and your history grows every day whether or not anyone is
watching. That makes it ideal to use with **Meta Muse**: let the
ingest run on a schedule (for example early each morning), and let
Muse verify the run, read `exports/latest_summary.json`, and turn it
into a report, a dashboard/Space, or a plain-English answer to
*"what was heavily shorted this week?"* — while the data itself stays
yours, locally.

A simple daily rhythm that works well:

1. **05:00 Tue–Sat** — this app loads yesterday's FINRA file
   (see the macOS schedule below).
2. **A little later** — Muse checks the summary: right date,
   sensible row count, no gaps.
3. **You ask, Muse answers** — top shorts, a symbol's history,
   this week vs. last year — from your local repository of record.

## ⚠️ It must be deployed on a local PC or Mac

This GitHub repository is the **code**, not a running service. Nothing
downloads, stores, or updates by itself in the cloud. To use it with
Muse, deploy it on a **local PC or Mac that has the Muse app**:

1. Install/open the **Muse app on that same computer**.
2. Clone or download this repo onto that computer.
3. Run the ingest once (below) so the local database is created.
4. Schedule it — macOS: `bash app/install.sh` (launchd, Tue–Sat 05:00);
   Windows/Linux: run `finra_ingest.py` from Task Scheduler / cron.
5. Point Muse at the project folder. Muse reads
   `exports/latest_summary.json` (and can query the local DuckDB
   database) on that machine and builds your report from it.

Keep that computer on and awake for the scheduled run — if it is off,
that day is simply gap-filled on the next run, so no data is lost.
No Muse app on the machine = no Muse report; the ingest alone still
works as a plain local Short Sale database.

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
