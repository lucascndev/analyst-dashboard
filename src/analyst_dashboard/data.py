"""Fetch and persist Yahoo Finance recommendation trends."""

from __future__ import annotations

import re
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import sqlite3
import math
import json
from urllib.request import Request, urlopen
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import yfinance as yf

COUNTS = ("strongBuy", "buy", "hold", "sell", "strongSell")
DB_PATH = Path(__file__).resolve().parents[2] / "data" / "sentiment.sqlite3"


def normalize_recommendations(ticker: str, frame: pd.DataFrame, as_of: datetime) -> list[tuple]:
    """Turn Yahoo's relative month rows into calendar-month observations."""
    if frame is None or frame.empty or not {"period", *COUNTS}.issubset(frame.columns):
        return []

    current_month = pd.Period(as_of.strftime("%Y-%m"), freq="M")
    observed_at = as_of.astimezone(timezone.utc).isoformat()
    rows = []
    for _, row in frame.iterrows():
        match = re.fullmatch(r"(-?\d+)m", str(row["period"]))
        if not match:
            continue
        offset = int(match.group(1))
        if offset > 0:
            continue
        try:
            counts = [int(row[column]) for column in COUNTS]
        except (ValueError, TypeError):
            continue
        if any(count < 0 for count in counts) or sum(counts) == 0:
            continue
        month = str(current_month + offset)
        score = (2 * counts[0] + counts[1] - counts[3] - 2 * counts[4]) / sum(counts)
        rows.append((ticker, month, *counts, score, observed_at))
    return rows


def normalize_events(ticker: str, frame: pd.DataFrame | None) -> list[tuple]:
    """Keep dated, firm-level analyst grades and target changes."""
    if frame is None or frame.empty or not {"Firm", "ToGrade"}.issubset(frame.columns):
        return []
    rows = []
    for grade_date, event in frame.iterrows():
        date = pd.to_datetime(grade_date, errors="coerce", utc=True)
        firm = str(event["Firm"]).strip()
        grade = str(event["ToGrade"]).strip()
        if pd.isna(date) or not firm or firm.lower() == "nan" :
            continue
        try:
            target = float(event.get("currentPriceTarget"))
            if not math.isfinite(target) or target <= 0:
                target = None
        except (TypeError, ValueError):
            target = None
        rows.append((
            ticker, date.isoformat(), firm, grade,
            str(event.get("FromGrade", "") or "").strip(),
            str(event.get("Action", "") or "").strip(),
            target,
        ))
    return rows


def connect(path: Path = DB_PATH) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    connection.execute(
        """CREATE TABLE IF NOT EXISTS recommendations (
            ticker TEXT NOT NULL,
            month TEXT NOT NULL,
            strong_buy INTEGER NOT NULL,
            buy INTEGER NOT NULL,
            hold INTEGER NOT NULL,
            sell INTEGER NOT NULL,
            strong_sell INTEGER NOT NULL,
            score REAL NOT NULL,
            observed_at TEXT NOT NULL,
            PRIMARY KEY (ticker, month)
        )"""
    )
    connection.execute(
        """CREATE TABLE IF NOT EXISTS price_targets (
            ticker TEXT NOT NULL,
            observed_date TEXT NOT NULL,
            current_price REAL NOT NULL,
            target_mean REAL NOT NULL,
            target_median REAL,
            observed_at TEXT NOT NULL,
            PRIMARY KEY (ticker, observed_date)
        )"""
    )
    connection.execute(
        """CREATE TABLE IF NOT EXISTS analyst_events (
            ticker TEXT NOT NULL,
            grade_at TEXT NOT NULL,
            firm TEXT NOT NULL,
            to_grade TEXT NOT NULL,
            from_grade TEXT NOT NULL,
            action TEXT NOT NULL,
            price_target REAL,
            PRIMARY KEY (ticker, firm, grade_at)
        )"""
    )
    connection.executescript("""
        CREATE TABLE IF NOT EXISTS refresh_cache (
            ticker TEXT PRIMARY KEY, checked_at TEXT, status TEXT);
        CREATE TABLE IF NOT EXISTS listing_exchange (
            ticker TEXT PRIMARY KEY, exchange TEXT);
        CREATE TABLE IF NOT EXISTS resets (
            ticker TEXT PRIMARY KEY, last_move TEXT, move_return REAL, earnings TEXT);
        CREATE TABLE IF NOT EXISTS quotes (
            ticker TEXT PRIMARY KEY, current_price REAL, observed_at TEXT);
        CREATE TABLE IF NOT EXISTS universe (
            ticker TEXT PRIMARY KEY, name TEXT, market_cap REAL, observed_at TEXT);
        CREATE TABLE IF NOT EXISTS split_checks (
            ticker TEXT PRIMARY KEY, checked_at TEXT, last_split TEXT);
    """)
    return connection


def save_rows(connection: sqlite3.Connection, rows: list[tuple]) -> None:
    connection.executemany(
        """INSERT INTO recommendations VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(ticker, month) DO UPDATE SET
            strong_buy=excluded.strong_buy, buy=excluded.buy,
            hold=excluded.hold, sell=excluded.sell,
            strong_sell=excluded.strong_sell, score=excluded.score,
            observed_at=excluded.observed_at""",
        rows,
    )
    connection.commit()


def save_events(connection: sqlite3.Connection, rows: list[tuple]) -> None:
    connection.executemany(
        """INSERT INTO analyst_events VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(ticker, firm, grade_at) DO UPDATE SET
            to_grade=excluded.to_grade, from_grade=excluded.from_grade,
            action=excluded.action, price_target=excluded.price_target""",
        rows,
    )
    connection.commit()


def load_events(connection: sqlite3.Connection, since=None) -> pd.DataFrame:
    return pd.read_sql_query(
        "SELECT * FROM analyst_events WHERE grade_at >= ? ORDER BY grade_at DESC, ticker, firm",
        connection, params=(since.date().isoformat() if since is not None else "",)
    )


def load_data(connection: sqlite3.Connection) -> pd.DataFrame:
    return pd.read_sql_query(
        "SELECT * FROM recommendations ORDER BY month, ticker", connection
    )


def normalize_price_targets(ticker: str, targets: dict | None, as_of: datetime) -> tuple | None:
    """Keep comparable current and analyst target prices from one fetch."""
    if not targets:
        return None
    try:
        current = float(targets["current"])
        mean = float(targets["mean"])
        median = float(targets["median"]) if targets.get("median") is not None else None
    except (KeyError, TypeError, ValueError):
        return None
    if not all(math.isfinite(value) and value > 0 for value in (current, mean)):
        return None
    if median is not None and (not math.isfinite(median) or median <= 0):
        median = None
    observed_at = as_of.astimezone(timezone.utc)
    return ticker, observed_at.date().isoformat(), current, mean, median, observed_at.isoformat()


def save_price_target(connection: sqlite3.Connection, row: tuple) -> None:
    connection.execute(
        """INSERT INTO price_targets VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(ticker, observed_date) DO UPDATE SET
            current_price=excluded.current_price, target_mean=excluded.target_mean,
            target_median=excluded.target_median, observed_at=excluded.observed_at""",
        row,
    )
    connection.commit()


def load_latest_price_targets(connection: sqlite3.Connection) -> pd.DataFrame:
    legacy = pd.read_sql_query(
        """SELECT p.* FROM price_targets p
        JOIN (SELECT ticker, MAX(observed_at) AS observed_at FROM price_targets GROUP BY ticker) latest
        ON p.ticker = latest.ticker AND p.observed_at = latest.observed_at
        ORDER BY p.ticker""",
        connection,
    )
    quotes = pd.read_sql_query("SELECT * FROM quotes", connection)
    return pd.concat([legacy[~legacy.ticker.isin(quotes.ticker)], quotes], ignore_index=True)


NON_EQUITY = re.compile(
    r"\b(preferred|preference shares?|warrants?|debentures?|notes? due|bonds?|"
    r"senior notes?|subordinated notes?|equity units?|corporate units?|"
    r"contingent value rights|etfs?|zones|strats trust|closed.end fund)\b|"
    r"\bfund(?:,? inc\.?)?(?: common| shares|$)|\d+(?:\.\d+)?%.*\bnotes?\b",
    re.I,
)


def eligible(ticker, name):
    return not (NON_EQUITY.search(str(name)) or re.search(r"[./-]WS$|\^", ticker))


def normalize_universe(rows: list[dict], as_of: datetime) -> list[tuple]:
    result = {}
    for row in rows:
        ticker = str(row.get("symbol", "")).strip()
        try:
            cap = float(str(row.get("marketCap", "")).replace(",", "").replace("$", ""))
        except ValueError:
            continue
        if ticker and eligible(ticker, row.get("name")) and math.isfinite(cap) and cap >= 2_000_000_000:
            result[ticker] = (ticker, row.get("name", ticker), cap, as_of.isoformat())
    return list(result.values())


def fetch_universe(as_of: datetime) -> list[tuple]:
    """Read every page of Nasdaq's screener, then apply the exact USD cap floor."""
    listings = {}
    for exchange in ("nasdaq", "nyse"):
        rows = fetch_exchange(exchange, as_of)
        for row in rows:
            if row[0] in listings:
                raise ValueError("Exchange filters returned overlapping symbols")
            listings[row[0]] = (*row[:4], exchange.upper(), *row[4:])
    return list(listings.values())


def fetch_exchange(exchange, as_of):
    rows = []
    offset = 0
    while True:
        url = f"https://api.nasdaq.com/api/screener/stocks?exchange={exchange}&tableonly=true&limit=1000&offset={offset}"
        request = Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json", "Origin": "https://www.nasdaq.com"})
        with urlopen(request, timeout=30) as response:
            data = json.load(response)["data"]
        page = data["table"]["rows"]
        total = int(str(data["totalrecords"]).replace(",", ""))
        if not page:
            raise ValueError("Nasdaq returned an incomplete screener")
        if any(str(item.get("exchange") or exchange).lower() != exchange for item in page):
            raise ValueError("Unexpected exchange in screener")
        rows.extend(page)
        offset += len(page)
        if offset >= total:
            break
    result = normalize_universe(rows, as_of)
    if not result:
        raise ValueError("Nasdaq returned no stocks with market cap >= $2B")
    # Nasdaq already returns USD prices with each page of listings.
    prices = {}
    for item in rows:
        raw = str(item.get("lastsale") or item.get("lastSale") or "").strip()
        if raw.startswith("$"):
            try:
                price = float(raw[1:].replace(",", ""))
                if math.isfinite(price) and price > 0:
                    prices[item["symbol"]] = price
            except (ValueError, KeyError):
                continue
    return [(*row, prices.get(row[0])) for row in result]


def load_universe(connection: sqlite3.Connection) -> pd.DataFrame:
    frame = pd.read_sql_query("SELECT * FROM universe LEFT JOIN listing_exchange USING(ticker) ORDER BY ticker", connection)
    return frame.loc[[eligible(t, n) for t, n in zip(frame.ticker, frame.name)]]


def load_split_checks(connection: sqlite3.Connection) -> pd.DataFrame:
    return pd.read_sql_query("SELECT split_checks.*, resets.ticker AS move_checked, last_move, move_return, earnings FROM split_checks LEFT JOIN resets USING(ticker)", connection)


def select_universe(universe: pd.DataFrame, limit: int | None = None) -> pd.DataFrame:
    """Use the largest eligible companies for a repeatable temporary sample."""
    if limit is not None and limit < 1:
        raise ValueError("Universe limit must be positive")
    if limit is None:
        return universe
    ordered = universe.sort_values(["market_cap", "ticker"], ascending=[False, True]).copy()
    groups = ordered.ticker.replace({"GOOG": "GOOG/GOOGL", "GOOGL": "GOOG/GOOGL"})
    chosen = groups.drop_duplicates().head(limit)
    return ordered[groups.isin(chosen)]


def latest_move(history):
    """Use split-adjusted closes. Ignore the split session itself."""
    closes = pd.to_numeric(history["Close"], errors="coerce")
    if not closes.map(lambda x: math.isfinite(x) and x > 0).all() or history["Stock Splits"].isna().any():
        raise ValueError("Incomplete price or split history")
    changes = closes.pct_change(fill_method=None)
    shocks = changes[changes.abs().ge(.10 - 1e-10) & history["Stock Splits"].eq(0)]
    if shocks.empty:
        return None, None
    return shocks.index[-1].date().isoformat(), float(shocks.iloc[-1])


def latest_earnings(stock, as_of):
    frame = stock.get_earnings_dates(limit=12)
    if frame is None or frame.empty:
        return None
    dates = pd.to_datetime(frame.dropna(subset=["Reported EPS"]).index, utc=True)
    latest = dates[dates <= as_of].max()
    return None if pd.isna(latest) else latest.tz_convert("America/New_York").date().isoformat()


def refresh(connection: sqlite3.Connection, as_of: datetime | None = None, progress=None, limit: int | None = None, *, force=False) -> dict[str, str]:
    """Refresh the Nasdaq universe and save each ticker independently."""
    if limit is not None and limit < 1:
        raise ValueError("Universe limit must be positive")
    as_of = as_of or datetime.now(timezone.utc)
    results = {}
    bulk = {}
    try:
        universe = fetch_universe(as_of)
        bulk = {row[0]:row[5] for row in universe if len(row)>5 and row[5]}
        with connection:
            connection.execute("DELETE FROM universe")
            connection.execute("DELETE FROM listing_exchange")
            connection.executemany("INSERT INTO universe VALUES (?, ?, ?, ?)", [row[:4] for row in universe])
            connection.executemany("INSERT INTO listing_exchange VALUES (?, ?)",
                                   [(row[0], row[4]) for row in universe if len(row) >= 5])
    except Exception as exc:
        bulk = {}
        results["Nasdaq"] = f"Universe refresh failed; using saved universe: {exc}"
    universe = select_universe(load_universe(connection), limit)
    cache = {t: (datetime.fromisoformat(d), status) for t,d,status in
             connection.execute("SELECT ticker,checked_at,status FROM refresh_cache")}
    saved = {t: (datetime.fromisoformat(d), earnings) for t,d,earnings in connection.execute(
        "SELECT ticker,observed_at,earnings FROM quotes JOIN resets USING(ticker)")}
    pending = []

    def report(ticker, status):
        results[ticker] = status
        if progress:
            progress(len(results) - int("Nasdaq" in results), len(universe), ticker)

    for ticker in universe.ticker:
        checked, status = cache.get(ticker, (None, None))
        age = as_of - checked if checked and not force else timedelta.max
        quote, earnings = saved.get(ticker, (None, None))
        if status == "missing" and timedelta(0) <= age < timedelta(hours=12):
            report(ticker, "No analyst coverage (cached)")
        elif status == "ok" and quote and timedelta(0) <= age < timedelta(hours=6):
            if timedelta(0) <= as_of - quote < timedelta(minutes=15):
                report(ticker, "Cached" if earnings else "Cached / earnings unavailable")
            else:
                pending.append((ticker, True, earnings))
        else:
            pending.append((ticker, False, None))

    # Network workers never access SQLite or Streamlit. Bound the outstanding
    # work so a rate limit stops the run before queuing the rest of the market.
    logger = logging.getLogger("yfinance")
    notices = CoverageFilter()
    logger.addFilter(notices)
    try:
        with ThreadPoolExecutor(max_workers=4, thread_name_prefix="analyst") as pool:
            for start in range(0, len(pending), 32):
                batch = pending[start:start+32]
                research = list(pool.map(lambda task: fetch_research(task, as_of, notices), batch))
                if any(row[2] == "Rate limited" for row in research):
                    results["Provider"] = "Rate limited by Yahoo. Refresh paused. Retry later."
                    break
                symbols = [symbol(t) for (t,_,_), (_,_,error) in zip(batch,research)
                           if not error and t in bulk]
                try:
                    histories = download_histories(symbols)
                except Exception as exc:
                    results["Provider"] = f"Batch history failed. Refresh paused. {exc}"
                    break
                if notices.throttled.is_set():
                    results["Provider"] = "Rate limited by Yahoo. Refresh paused. Retry later."
                    break
                tasks = []
                for (ticker,_,_), (events, earnings, error) in zip(batch, research):
                    if error:
                        if error == "No analyst coverage":
                            with connection:
                                connection.execute("INSERT OR REPLACE INTO refresh_cache VALUES (?,?,?)",
                                                   (ticker, as_of.isoformat(), "missing"))
                        report(ticker, error)
                        continue
                    future = pool.submit(price_snapshot, ticker, histories.get(symbol(ticker)),
                                         bulk.get(ticker), as_of)
                    tasks.append((ticker, events, earnings, future))
                for ticker, events, earnings, future in tasks:
                    try:
                        current, last_split, move, change = future.result()
                    except Exception as exc:
                        if rate_limited(exc):
                            results["Provider"] = "Rate limited by Yahoo. Refresh paused. Retry later."
                            return results
                        report(ticker, f"Price check failed: {exc}")
                        continue
                    stamp = as_of.isoformat()
                    with connection:
                        connection.execute("INSERT OR REPLACE INTO resets VALUES (?,?,?,?)", (ticker, move, change, earnings))
                        connection.execute("INSERT OR REPLACE INTO split_checks VALUES (?,?,?)", (ticker, stamp, last_split))
                        connection.execute("INSERT OR REPLACE INTO quotes VALUES (?,?,?)", (ticker, current, stamp))
                        if events is not None:
                            connection.execute("INSERT OR REPLACE INTO refresh_cache VALUES (?,?,?)", (ticker, stamp, "ok"))
                            connection.execute("DELETE FROM analyst_events WHERE ticker = ?", (ticker,))
                            save_events(connection, events)
                    label = "Updated" if events is not None else "Price updated / cached research"
                    report(ticker, label if earnings else label + " / earnings unavailable")
    finally:
        logger.removeFilter(notices)
    return results


def symbol(ticker):
    return ticker.replace("/", "-").replace(".", "-")


class CoverageFilter(logging.Filter):
    """Route expected Yahoo coverage gaps into the current worker's result."""
    def __init__(self):
        super().__init__()
        self.local = threading.local()
        self.throttled = threading.Event()
        self.owner = threading.get_ident()

    def filter(self, record):
        active = getattr(self.local, "active", False)
        if not active and threading.get_ident() != self.owner:
            return True
        message = record.getMessage()
        if rate_limited(message):
            self.throttled.set()
        if not active:
            return True
        if "404" in message and ("No fundamentals data found" in message or "Quote not found" in message):
            self.local.missing = True
            return False
        return "No earnings dates found" not in message


def rate_limited(exc):
    return bool(re.search(r"\b429\b|rate.?limit|too many requests", f"{type(exc).__name__} {exc}", re.I))


def fetch_research(task, as_of, notices):
    ticker, reuse, earnings = task
    if reuse:
        return None, earnings, None
    if notices.throttled.is_set():
        return None, None, "Rate limited"
    notices.local.active = True
    notices.local.missing = False
    try:
        stock = yf.Ticker(symbol(ticker))
        events = normalize_events(ticker, stock.get_upgrades_downgrades())
        if notices.throttled.is_set():
            return None, None, "Rate limited"
        if not events:
            return None, None, "No analyst coverage" if notices.local.missing else "Empty analyst response"
        try:
            earnings = latest_earnings(stock, as_of)
        except Exception as exc:
            if rate_limited(exc):
                raise
            earnings = None
        return events, earnings, None
    except Exception as exc:
        if rate_limited(exc):
            notices.throttled.set()
            return None, None, "Rate limited"
        if notices.local.missing or "No upgrade/downgrade history" in str(exc):
            return None, None, "No analyst coverage"
        return None, None, f"Research failed: {exc}"
    finally:
        notices.local.active = False


def download_histories(symbols):
    if not symbols:
        return {}
    frame = yf.download(symbols, period="1y", auto_adjust=False, actions=True,
                        group_by="ticker", threads=4, progress=False, timeout=12,
                        multi_level_index=True)
    if frame is None or frame.empty:
        return {}
    return {s: frame[s].dropna(how="all") for s in symbols if s in frame.columns.get_level_values(0)}


def price_snapshot(ticker, history, current, as_of):
    if current is not None and (history is None or history.empty):
        raise ValueError("Batch history unavailable")
    if history is None or history.empty:
        # Cached membership or missing bulk quote. Verify Yahoo's currency.
        stock = yf.Ticker(symbol(ticker))
        history = stock.history(period="1y", auto_adjust=False, actions=True, raise_errors=True, timeout=12)
        if stock.fast_info["currency"] != "USD":
            raise ValueError("Non-USD quote")
        current = float(history["Close"].iloc[-1])
    if not math.isfinite(current) or current <= 0:
        raise ValueError("Invalid quote")
    if not 0 <= (as_of.date() - history.index[-1].date()).days <= 4:
        raise ValueError("Stale history")
    move, change = latest_move(history)
    splits = history[history["Stock Splits"].ne(0)]
    last_split = splits.index[-1].date().isoformat() if not splits.empty else None
    if abs(current / history["Close"].iloc[-1] - 1) >= .10:
        raise ValueError("Bulk quote and Yahoo history disagree by 10% or more")
    if len(history) > 1:
        latest = current / history["Close"].iloc[-2] - 1
        if abs(latest) >= .10 and not history["Stock Splits"].iloc[-1]:
            move, change = history.index[-1].date().isoformat(), float(latest)
    return current, last_split, move, change
