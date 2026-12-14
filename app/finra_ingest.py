#!/usr/bin/env python3
"""FINRA CNMS daily short-volume ingest — Finra report project.

Standalone app, no package dependency. One file on purpose:
parse -> aggregate -> upsert -> rolling metrics -> summary export.

Data source (public, no keys):
  https://cdn.finra.org/equity/regsho/daily/CNMSshvolYYYYMMDD.txt
Pipe-delimited: Date|Symbol|ShortVolume|ShortExemptVolume|TotalVolume|Market
Posted by FINRA around 18:00 ET on the report day. This app is scheduled
05:00 ET Tuesday-Saturday (launchd) to load the previous day's file:
Tue<-Mon, Wed<-Tue, Thu<-Wed, Fri<-Thu, Sat<-Fri.

Database: ../db/finra_data.duckdb (DuckDB), tables finra_short_daily +
ingest_log (see ../SCHEMAS.md).

Design rules:
  - One row per (trade_date, symbol), aggregated across market codes.
    short_exempt_volume and market are validated, then dropped.
  - CNMS is short-SALE volume (flow), not short interest.
  - Idempotent per date: DELETE that date + INSERT in one transaction
    (safe to re-run a date).
  - Rolling metrics are recomputed with ONE DuckDB window-function UPDATE
    (fast, one statement).
  - Non-report days: FINRA answers 403 or 404. Both are logged as
    skip_403 / skip_404 in ingest_log and are NOT errors.
  - Missing/invalid data fails closed: nothing is inserted for a date
    whose file does not parse and validate completely.

Usage:
  finra_ingest.py                  # gap-fill from DB max date, then yesterday
  finra_ingest.py --date 2026-11-06
  finra_ingest.py --backfill       # gap-fill only (DB max date -> yesterday)
  finra_ingest.py --export-only    # rebuild exports/latest_summary.json only
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import sys
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
PROJECT_DIR = APP_DIR.parent
DB_PATH = PROJECT_DIR / "db" / "finra_data.duckdb"
LOG_DIR = PROJECT_DIR / "logs"
EXPORT_DIR = PROJECT_DIR / "exports"
SUMMARY_PATH = EXPORT_DIR / "latest_summary.json"

CDN_TEMPLATE = "https://cdn.finra.org/equity/regsho/daily/CNMSshvol{yyyymmdd}.txt"
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
)
Z_WINDOW = 20

try:
    from zoneinfo import ZoneInfo

    ET = ZoneInfo("America/New_York")
except Exception:  # pragma: no cover - macOS ships zoneinfo data
    ET = timezone.utc


# --------------------------------------------------------------------------
# Schema
# --------------------------------------------------------------------------

def ensure_schema(con) -> None:
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS finra_short_daily (
            trade_date DATE NOT NULL,
            symbol VARCHAR NOT NULL,
            short_volume BIGINT,
            total_volume BIGINT,
            short_ratio DOUBLE,
            short_volume_pct DOUBLE,
            short_avg_5d DOUBLE,
            short_avg_20d DOUBLE,
            z_score DOUBLE,
            z_score_window INTEGER,
            PRIMARY KEY (trade_date, symbol)
        );
        """
    )
    con.execute(
        "CREATE INDEX IF NOT EXISTS idx_finra_short_symbol_date "
        "ON finra_short_daily (symbol, trade_date);"
    )
    con.execute(
        "CREATE INDEX IF NOT EXISTS idx_finra_short_trade_date "
        "ON finra_short_daily (trade_date);"
    )
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS ingest_log (
            trade_date DATE PRIMARY KEY, status VARCHAR, rows_loaded BIGINT,
            source_url VARCHAR, message VARCHAR, ingested_at_utc TIMESTAMP
        );
        """
    )


# --------------------------------------------------------------------------
# Download + parse
# --------------------------------------------------------------------------

def download_cnms(trade_date: date):
    """Return (status, text_or_none, url). status: ok | skip_403 | skip_404 | error

    Uses `requests` when available, else urllib. Note: FINRA answers 403 (not just 404) on non-report days."""
    url = CDN_TEMPLATE.format(yyyymmdd=trade_date.strftime("%Y%m%d"))
    try:
        import requests

        resp = requests.get(url, headers={"User-Agent": USER_AGENT},
                            timeout=120)
        if resp.status_code in (403, 404):
            return f"skip_{resp.status_code}", None, url
        resp.raise_for_status()
        return "ok", resp.text, url
    except ImportError:
        pass
    except Exception as exc:
        if "403" in str(exc):
            return "skip_403", None, url
        if "404" in str(exc):
            return "skip_404", None, url
        return "error", f"{type(exc).__name__}: {exc}", url
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            body = resp.read().decode("utf-8", errors="replace")
        return "ok", body, url
    except urllib.error.HTTPError as exc:
        if exc.code in (403, 404):
            return f"skip_{exc.code}", None, url
        return "error", f"HTTP {exc.code}", url
    except Exception as exc:  # network down, DNS, timeout
        return "error", f"{type(exc).__name__}: {exc}", url


def parse_cnms(text: str, trade_date: date):
    """Aggregate a CNMS file body to [(trade_date, symbol, short, total), ...]."""
    if not text or text.lstrip().startswith("<") or text.lstrip().startswith("{"):
        raise ValueError("CNMS body looks like HTML/JSON/empty")
    rows_iter = list(csv.reader(io.StringIO(text), delimiter="|"))
    if not rows_iter:
        raise ValueError("CNMS file empty")
    header = [h.strip().lower() for h in rows_iter[0]]
    joined = "|".join(header).replace(" ", "").replace("_", "")
    if "symbol" not in joined or "shortvolume" not in joined:
        raise ValueError(f"Unrecognized CNMS header: {rows_iter[0]}")

    expected = trade_date.strftime("%Y%m%d")
    agg = {}
    order = []
    raw_count = 0
    trailer_count = None
    for raw in rows_iter[1:]:
        if not raw or all(not c.strip() for c in raw):
            continue
        first = raw[0].strip().upper()
        if len(raw) == 1 and raw[0].strip().replace(".", "", 1).isdigit():
            trailer_count = int(float(raw[0].strip()))
            continue
        if first.startswith("TRAILER") or first == "END":
            for part in raw:
                if part.strip().replace(".", "", 1).isdigit():
                    trailer_count = int(float(part.strip()))
            continue
        if len(raw) != 6:
            raise ValueError(f"Expected 6 fields, got {len(raw)}: {raw[:3]}")
        d_s, sym, short_s, exempt_s, total_s, _market = [c.strip() for c in raw]
        if d_s != expected:
            raise ValueError(f"Date mismatch {d_s} != {expected}")
        if not sym:
            raise ValueError("Empty symbol")
        short_v = int(round(float(short_s)))
        exempt_v = int(round(float(exempt_s)))
        total_v = int(round(float(total_s)))
        if short_v < 0 or exempt_v < 0 or total_v < 0:
            raise ValueError(f"Negative volume for {sym}")
        if not (exempt_v <= short_v <= total_v):
            raise ValueError(
                f"Volume inequality fail {sym}: exempt={exempt_v} "
                f"short={short_v} total={total_v}"
            )
        raw_count += 1
        sym = sym.upper()
        if sym not in agg:
            agg[sym] = [0, 0]
            order.append(sym)
        agg[sym][0] += short_v
        agg[sym][1] += total_v
    if trailer_count is not None and trailer_count != raw_count:
        raise ValueError(f"Trailer count {trailer_count} != rows {raw_count}")
    return [(trade_date, sym, agg[sym][0], agg[sym][1]) for sym in order]


# --------------------------------------------------------------------------
# Store
# --------------------------------------------------------------------------

def _log(con, trade_date, status, rows_loaded, url, message):
    con.execute("DELETE FROM ingest_log WHERE trade_date = ?", [trade_date])
    con.execute(
        "INSERT INTO ingest_log (trade_date, status, rows_loaded, source_url,"
        " message, ingested_at_utc) VALUES (?, ?, ?, ?, ?, ?)",
        [trade_date, status, rows_loaded, url, message,
         datetime.now(timezone.utc).replace(tzinfo=None)],
    )


def recompute_metrics(con, symbols=None):
    """One window-function UPDATE. Rolling defs match the old analytics.py:
    avg_5d / avg_20d = mean of last up-to-5 / up-to-20 ratios (inclusive);
    z = (ratio - mean20) / pop_std20 when >= 20 observations, else 0."""
    where = ""
    params = []
    if symbols:
        placeholders = ",".join("?" for _ in symbols)
        where = f"WHERE symbol IN ({placeholders})"
        params = list(symbols)
    con.execute(
        f"""
        UPDATE finra_short_daily AS t
        SET short_avg_5d = m.a5, short_avg_20d = m.a20,
            z_score = m.z, z_score_window = {Z_WINDOW}
        FROM (
            SELECT trade_date, symbol,
                avg(short_ratio) OVER w5  AS a5,
                avg(short_ratio) OVER w20 AS a20,
                CASE
                    WHEN count(*) OVER w20 >= {Z_WINDOW}
                         AND stddev_pop(short_ratio) OVER w20 > 0
                    THEN (short_ratio - avg(short_ratio) OVER w20)
                         / stddev_pop(short_ratio) OVER w20
                    ELSE 0.0
                END AS z
            FROM finra_short_daily
            {where}
            WINDOW
              w5  AS (PARTITION BY symbol ORDER BY trade_date
                      ROWS BETWEEN 4 PRECEDING AND CURRENT ROW),
              w20 AS (PARTITION BY symbol ORDER BY trade_date
                      ROWS BETWEEN 19 PRECEDING AND CURRENT ROW)
        ) AS m
        WHERE t.trade_date = m.trade_date AND t.symbol = m.symbol
        """,
        params,
    )


def ingest_one(con, trade_date: date, recompute: bool = True) -> str:
    """Download + upsert one date. Returns the ingest status string."""
    status, body, url = download_cnms(trade_date)
    if status != "ok":
        if status.startswith("skip_"):
            con.execute("BEGIN TRANSACTION")
            _log(con, trade_date, status, 0, url,
                 "non-report day (FINRA answered %s)" % status[-3:])
            con.execute("COMMIT")
            print(f"{trade_date} {status} (non-report day)")
            return status
        print(f"{trade_date} ERROR {body}", file=sys.stderr)
        return "error"
    try:
        rows = parse_cnms(body, trade_date)
    except Exception as exc:
        print(f"{trade_date} PARSE ERROR {exc}", file=sys.stderr)
        return "error"
    con.execute("BEGIN TRANSACTION")
    try:
        con.execute("DELETE FROM finra_short_daily WHERE trade_date = ?",
                    [trade_date])
        con.executemany(
            "INSERT INTO finra_short_daily (trade_date, symbol, short_volume,"
            " total_volume, short_ratio, short_volume_pct, short_avg_5d,"
            " short_avg_20d, z_score, z_score_window)"
            " VALUES (?, ?, ?, ?, ?, ?, NULL, NULL, NULL, ?)",
            [
                (td, sym, sv, tv, (sv / tv if tv > 0 else 0.0),
                 (sv / tv * 100.0 if tv > 0 else 0.0), Z_WINDOW)
                for td, sym, sv, tv in rows
            ],
        )
        _log(con, trade_date, "ok", len(rows), url, f"merged={len(rows)}")
        if recompute:
            recompute_metrics(con, symbols=sorted({r[1] for r in rows}))
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    print(f"{trade_date} ok rows={len(rows)}")
    return "ok"


# --------------------------------------------------------------------------
# Summary export (feeds the Muse Space + Muse's morning verification)
# --------------------------------------------------------------------------

def _entries(con, sql, params):
    out = []
    for sym, sv, tv, pct in con.execute(sql, params).fetchall():
        out.append(
            {
                "symbol": sym,
                "short_volume": int(sv or 0),
                "total_volume": int(tv or 0),
                "short_pct": round(float(pct or 0.0), 1),
            }
        )
    return out


def _day_lists(con, d):
    base = (
        "SELECT symbol, short_volume, total_volume, short_volume_pct"
        " FROM finra_short_daily WHERE trade_date = ?"
    )
    return {
        "date": str(d),
        "top5_short_volume": _entries(
            con, base + " ORDER BY short_volume DESC LIMIT 5", [d]),
        "top5_short_pct": _entries(
            con, base + " ORDER BY short_volume_pct DESC, short_volume DESC"
            " LIMIT 5", [d]),
        # Q5-C combined score = total_volume * short_ratio (== short_volume,
        # kept as its own list because the project spec asks for it).
        "top5_combined_score": _entries(
            con, base + " ORDER BY total_volume * short_ratio DESC LIMIT 5",
            [d]),
    }


def _forecast(con, monday: date):
    """Top 10 by summed short volume for the Mon-Fri week starting `monday`,
    using the SAME CALENDAR DATES one year earlier (project decision Q8-B).
    Dates with no data in the DB are simply absent and reported."""
    used = []
    rows = {}
    for offset in range(5):
        d_this_year = monday + timedelta(days=offset)
        try:
            d_last_year = d_this_year.replace(year=d_this_year.year - 1)
        except ValueError:  # Feb 29
            d_last_year = d_this_year.replace(year=d_this_year.year - 1, day=28)
        found = con.execute(
            "SELECT symbol, short_volume, total_volume FROM finra_short_daily"
            " WHERE trade_date = ?",
            [d_last_year],
        ).fetchall()
        if not found:
            continue
        used.append(str(d_last_year))
        for sym, sv, tv in found:
            r = rows.setdefault(sym, [0, 0])
            r[0] += int(sv or 0)
            r[1] += int(tv or 0)
    top = sorted(rows.items(), key=lambda kv: kv[1][0], reverse=True)[:10]
    return {
        "week_of": str(monday),
        "last_year_dates_used": used,
        "top10_short_volume": [
            {
                "symbol": sym,
                "short_volume": vals[0],
                "total_volume": vals[1],
                "short_pct": round(100.0 * vals[0] / vals[1], 1)
                if vals[1] > 0 else 0.0,
            }
            for sym, vals in top
        ],
    }


def write_summary(con) -> dict:
    max_date, total_rows, distinct_days = con.execute(
        "SELECT max(trade_date), count(*), count(DISTINCT trade_date)"
        " FROM finra_short_daily"
    ).fetchone()
    last3 = [
        r[0]
        for r in con.execute(
            "SELECT DISTINCT trade_date FROM finra_short_daily"
            " ORDER BY trade_date DESC LIMIT 3"
        ).fetchall()
    ]
    last_ingest = con.execute(
        "SELECT trade_date, status, rows_loaded FROM ingest_log"
        " ORDER BY trade_date DESC LIMIT 1"
    ).fetchone()
    today_et = datetime.now(ET).date()
    this_monday = today_et - timedelta(days=today_et.weekday())
    summary = {
        "generated_at_et": datetime.now(ET).isoformat(timespec="seconds"),
        "db_path": str(DB_PATH),
        "db_max_date": str(max_date) if max_date else None,
        "db_total_rows": int(total_rows or 0),
        "db_distinct_days": int(distinct_days or 0),
        "last_ingest": {
            "trade_date": str(last_ingest[0]) if last_ingest else None,
            "status": last_ingest[1] if last_ingest else None,
            "rows_loaded": int(last_ingest[2] or 0) if last_ingest else None,
        },
        "last_3_days": [_day_lists(con, d) for d in last3],
        "forecast_this_week": _forecast(con, this_monday),
        "forecast_next_week": _forecast(con, this_monday + timedelta(days=7)),
    }
    EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    SUMMARY_PATH.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", help="single date YYYY-MM-DD")
    parser.add_argument("--backfill", action="store_true",
                        help="gap-fill only (DB max date -> yesterday)")
    parser.add_argument("--export-only", action="store_true",
                        help="rebuild the summary export and exit")
    parser.add_argument("--db", default=str(DB_PATH), help="DB path override")
    args = parser.parse_args()

    import duckdb

    db_path = Path(args.db)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(db_path))
    try:
        ensure_schema(con)
        if args.export_only:
            s = write_summary(con)
            print(f"summary written: max_date={s['db_max_date']} "
                  f"rows={s['db_total_rows']}")
            return 0

        today_et = datetime.now(ET).date()
        yesterday = today_et - timedelta(days=1)

        if args.date:
            target = date.fromisoformat(args.date)
            status = ingest_one(con, target)
            write_summary(con)
            return 0 if status in ("ok", "skip_403", "skip_404") else 1

        # Gap fill: every weekday after the DB's max date, up to yesterday.
        # This is the Q3-A backfill (2026-09-29 -> 2026-11-06 on first run)
        # and the self-heal if a scheduled run is ever missed.
        max_date = con.execute(
            "SELECT max(trade_date) FROM finra_short_daily").fetchone()[0]
        failures = 0
        if max_date is not None and max_date < yesterday:
            pending = []
            d = max_date + timedelta(days=1)
            while d <= yesterday:
                if d.weekday() < 5:  # Mon-Fri only; weekends have no file
                    pending.append(d)
                d += timedelta(days=1)
            if pending:
                print(f"gap fill: {len(pending)} weekdays "
                      f"{pending[0]} -> {pending[-1]}")
                touched = False
                for d in pending:
                    status = ingest_one(con, d, recompute=False)
                    if status == "error":
                        failures += 1
                    elif status == "ok":
                        touched = True
                if touched:
                    print("recomputing rolling metrics (one pass)...")
                    recompute_metrics(con)
        elif not args.backfill:
            status = ingest_one(con, yesterday)
            if status == "error":
                failures += 1

        s = write_summary(con)
        print(f"done: max_date={s['db_max_date']} rows={s['db_total_rows']} "
              f"days={s['db_distinct_days']} failures={failures}")
        return 0 if failures == 0 else 1
    finally:
        con.close()


if __name__ == "__main__":
    raise SystemExit(main())
