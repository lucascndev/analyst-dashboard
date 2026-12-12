"""Latest firm opinions and conservative, split-aware target consensus."""
from datetime import datetime
import math
import pandas as pd

POSITIVE_GRADES = {"buy", "strong buy", "strongbuy", "overweight", "outperform", "market outperform"}
NEGATIVE_GRADES = {"sell", "strong sell", "underweight", "underperform", "reduce"}
NEUTRAL_GRADES = {"hold", "neutral", "equal-weight", "equal weight", "market perform", "sector perform", "peer perform"}


def sentiment(grade):
    grade = str(grade).strip().casefold()
    return "Positive" if grade in POSITIVE_GRADES else "Negative" if grade in NEGATIVE_GRADES else "Neutral" if grade in NEUTRAL_GRADES else "Unclassified"


def recent_firm_events(events: pd.DataFrame, as_of: datetime, window_days=None) -> pd.DataFrame:
    if events.empty:
        return events.copy()
    reference = pd.Timestamp(as_of)
    reference = reference.tz_localize("UTC") if reference.tzinfo is None else reference.tz_convert("UTC")
    recent = events.copy()
    recent["grade_at"] = pd.to_datetime(recent["grade_at"], utc=True, errors="coerce")
    recent = recent[recent["grade_at"].between((reference - pd.Timedelta(days=window_days) if window_days else reference - pd.DateOffset(months=6)), reference)].copy()
    recent["firm_key"] = recent["firm"].astype(str).str.strip().str.casefold().str.replace(r"\s+", " ", regex=True)
    return recent.sort_values("grade_at", kind="stable").drop_duplicates(["ticker", "firm_key"], keep="last").drop(columns="firm_key")


def comparable_events(events, prices, split_checks, as_of, window_days=None):
    recent = recent_firm_events(events, as_of, window_days).reset_index(drop=True)
    recent["comparable_target"] = pd.to_numeric(recent["price_target"], errors="coerce")
    recent["target_status"] = "Comparable"
    quotes = prices.drop_duplicates("ticker").set_index("ticker")
    checks = split_checks.drop_duplicates("ticker").set_index("ticker")
    observed = pd.to_datetime(quotes.reindex(columns=["observed_at"]).observed_at,
                              format="mixed", utc=True, errors="coerce")
    checked = pd.to_datetime(checks.checked_at, format="mixed", utc=True, errors="coerce")
    observed = observed.reindex(recent.ticker).reset_index(drop=True)
    checked = checked.reindex(recent.ticker).reset_index(drop=True)
    reference = pd.to_datetime(as_of, utc=True)
    target = recent.comparable_target

    def reject(mask, reason):
        mask = mask & recent.target_status.eq("Comparable")
        recent.loc[mask, "target_status"] = reason

    reject(target.isna() | target.le(0) | target.eq(float("inf")), "Missing target")
    reject(~recent.ticker.isin(quotes.index) | ~recent.ticker.isin(checks.index),
           "Quote or split check unavailable")
    reject(checked.isna() | observed.isna() | checked.lt(observed) | observed.gt(reference)
           | observed.lt(reference - pd.Timedelta(days=4)), "Stale quote or split check")
    reject(recent.grade_at.gt(observed), "Opinion newer than quote")
    split = pd.to_datetime(recent.ticker.map(checks.last_split), utc=True, errors="coerce")
    reject(recent.grade_at.dt.normalize().le(split), "Split basis unverified")
    local_day = recent.grade_at.dt.tz_convert("America/New_York").dt.tz_localize(None).dt.normalize()
    for field, reason in [("last_move", "Large move"), ("earnings", "Earnings")]:
        recent[field] = recent.ticker.map(checks[field]) if field in checks else None
        cutoff = pd.to_datetime(recent[field], errors="coerce")
        reject(local_day.le(cutoff), reason + " on " + recent[field].astype(str))
    recent.loc[recent.target_status.ne("Comparable"), "comparable_target"] = float("nan")
    return recent


def company_key(ticker):
    return "GOOG/GOOGL" if ticker in {"GOOG", "GOOGL"} else ticker


def company_events(events, prices, split_checks, as_of, window_days=180):
    """Validate each share class against its own quote before combining opinions."""
    rows = comparable_events(events, prices, split_checks, as_of, window_days)
    if rows.empty:
        return rows
    quotes = prices.drop_duplicates("ticker").set_index("ticker").current_price
    rows["source_ticker"] = rows.ticker
    rows["current_price"] = pd.to_numeric(rows.ticker.map(quotes), errors="coerce")
    valid_price = rows.current_price.map(lambda value: pd.notna(value) and math.isfinite(value) and value > 0)
    rows.loc[~valid_price, "comparable_target"] = float("nan")
    rows.loc[~valid_price, "target_status"] = "Quote unavailable"
    rows["implied_upside"] = rows.comparable_target / rows.current_price - 1
    rows["ticker"] = rows.ticker.map(company_key)
    rows["firm_key"] = rows.firm.astype(str).str.strip().str.casefold().str.replace(r"\s+", " ", regex=True)
    # Deterministic same-time tie: GOOGL wins; never count the same firm twice.
    return rows.sort_values(["grade_at", "source_ticker"], kind="stable").drop_duplicates(["ticker", "firm_key"], keep="last").drop(columns="firm_key")


def consensus_table(events, prices, *, as_of, min_firms, split_checks=None, hurdle=0.0, window_days=180):
    if min_firms < 1:
        raise ValueError("min_firms must be positive")
    if events.empty:
        return pd.DataFrame()
    if split_checks is None:
        split_checks = pd.DataFrame(columns=["ticker", "checked_at", "last_split"])
    recent = company_events(events, prices, split_checks, as_of, window_days)
    return summarize_events(recent, as_of=as_of, min_firms=min_firms, hurdle=hurdle)


def summarize_events(recent, *, as_of, min_firms, hurdle=0.0):
    """Aggregate already validated company opinions without repeating split checks."""
    if min_firms < 1:
        raise ValueError("min_firms must be positive")
    reference = pd.Timestamp(as_of)
    if reference.tzinfo is None:
        reference = reference.tz_localize("UTC")
    if recent.empty:
        return pd.DataFrame()
    rows = recent.assign(above=recent.implied_upside.round(12).gt(hurdle),
                         valid_at=recent.grade_at.where(recent.implied_upside.notna()),
                         bullish=recent.implied_upside.gt(0),
                         positive=recent.to_grade.map(sentiment).eq("Positive"),
                         age=(reference-recent.grade_at).dt.total_seconds()/86400)
    groups = rows.groupby("ticker")
    table = groups.agg(latest_target=("valid_at","max"), firm_count=("firm","size"), target_firms=("implied_upside","count"),
                       upside_firms=("above","sum"), bullish_firms=("bullish","sum"),
                       positive_firms=("positive","sum"), median_age_days=("age","median"),
                       median_target=("comparable_target","median"), current_price=("current_price","first"))
    table.loc[table.index == "GOOG/GOOGL", ["median_target","current_price"]] = float("nan")
    table["unavailable"] = table.firm_count-table.target_firms
    table["coverage_share"] = table.target_firms/table.firm_count
    table["positive_share"] = table.positive_firms/table.firm_count
    table["upside_share"] = table.upside_firms/table.target_firms
    table["bullish_share"] = table.bullish_firms/table.target_firms
    table["support_low"] = table.upside_firms/table.firm_count
    table["support_high"] = (table.upside_firms+table.unavailable)/table.firm_count
    for q, column in [(.25,"q25_upside"),(.5,"target_above_price_pct"),(.75,"q75_upside")]:
        table[column] = groups.implied_upside.quantile(q)*100
    table["dispersion"] = table.q75_upside-table.q25_upside
    table["qualifies"] = table.target_firms.ge(min_firms) & table.upside_share.gt(.5)
    return table.reset_index().sort_values(["qualifies","upside_share","target_firms","ticker"],
                                           ascending=[False,False,False,True])
