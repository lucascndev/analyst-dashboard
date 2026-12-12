"""A compact workspace for analyst price-target consensus."""
from base64 import b64encode
from contextlib import closing
from datetime import datetime, timezone
from html import escape
from pathlib import Path
import re

import pandas as pd
import streamlit as st
from analyst_dashboard.consensus import company_events, company_key, summarize_events, sentiment
from analyst_dashboard.data import (connect, load_events, load_latest_price_targets,
    load_split_checks, load_universe, select_universe)
from analyst_dashboard.jobs import job
from analyst_dashboard.presentation import target_chart, opportunity_chart

@st.cache_data(ttl=60, max_entries=8, show_spinner=False)
def validated_opinions(events, prices, checks, as_of):
    return company_events(events, prices, checks, as_of, 180)


@st.cache_data(ttl=60, max_entries=32, show_spinner=False)
def ranked_opinions(details, as_of, minimum, hurdle):
    return summarize_events(details, as_of=as_of, min_firms=minimum, hurdle=hurdle)


theme_css = Path(__file__).with_name("tokens.css").read_text(encoding="utf-8")
# Vega and the browser favicon need resolved colors, not CSS custom properties.
colors = dict(re.findall(r"--color-([\w-]+):\s*(#[\da-fA-F]{6});", theme_css))
radar = f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32" color="{colors['accent']}">
<path fill="none" stroke="currentColor" stroke-width="2.4"
      d="M29.5 13A14 14 0 1 1 19 2.4M23.8 15A8 8 0 1 1 17 8M16 16L28 4"/>
<circle cx="16" cy="16" r="2.5" fill="currentColor"/></svg>"""
radar_url = "data:image/svg+xml;base64," + b64encode(radar.encode()).decode()
st.set_page_config(page_title="Target Radar", page_icon=radar, layout="wide")
for stylesheet in ("tokens.css", "base.css", "dashboard.css"):
    st.html(Path(__file__).with_name(stylesheet))
with st.container(key="toolbar"):
    brand, lookup, timestamp, refresh = st.columns([3, 2, 1.5, 1], vertical_alignment="center")
    brand.html(f'<h1 class="brand"><img class="radar" src="{radar_url}" alt="" width="28" height="28">Opportunity screener</h1>')
    metadata = brand.container(key="market_scope")
progress = st.container(key="progress")
with st.container(key="workspace"):
    rail, main = st.columns([1, 4], gap=None)
with rail.container(key="filter_rail"):
    st.html('<details class="filter-toggle"><summary>Screen settings</summary></details>')
    criteria = st.container(key="filters")
with criteria:
    st.html('<h2 class="section">Screen settings</h2>')
    minimum = st.number_input("Minimum firms per stock", min_value=1, value=5, step=1,
                              help="Only firms with a usable price target count.")
    hurdle_pct = st.number_input("Upside threshold (%)", min_value=0.0, max_value=100.0, value=10.0, step=1.0)
    only_consensus = st.checkbox("Majority above threshold", value=True,
                                 help="More than half of valid targets must exceed your upside threshold.")
    window = st.selectbox("Opinion history", [30, 90, 180], index=1, format_func=lambda days: f"{days} days")
    freshness = st.selectbox("Latest valid target", [None, 7, 14, 30],
                             format_func=lambda days: f"Last {days} days" if days else "Any time in window")
    firm_controls = st.container()
    require_earnings = st.checkbox("Confirmed earnings only", help="Exclude companies without a confirmed earnings date.")
    st.html('<h3 class="subsection">Data settings</h3>')
    limit = 10 if st.checkbox("Largest 10 companies only") else None
    force = st.checkbox("Bypass refresh cache", help="Request fresh research even for recently checked firms.")
running, _, _, generation = job.snapshot()
with refresh:
    if st.button("Refreshing" if running else "Refresh data", icon=":material/refresh:", type="primary", width="stretch", disabled=running):
        job.start(limit, force)
        st.rerun()


@st.fragment(run_every=2 if running else None)
def refresh_status():
    active, (done, total, ticker), results, completed = job.snapshot()
    if completed != generation or active != running:
        st.rerun()
    if active:
        label = f"{done:,} / {total:,} listings processed, {ticker}" if total else ticker
        st.progress(done / total if total else 0, text=label)
        st.caption("Refreshing in the background. Results update automatically when complete.")
    elif results:
        for key in ("Nasdaq", "Provider"):
            if key in results:
                st.warning(results[key])
        rows = [(t, r) for t, r in results.items() if t not in ("Nasdaq", "Provider")]
        gaps = sum("coverage" in r or "Empty analyst" in r for _, r in rows)
        errors = sum("failed" in r for _, r in rows)
        unknown = sum("earnings unavailable" in r for _, r in rows)
        with st.expander(f"Refresh log / {len(rows):,} processed / {gaps} missing research / {unknown} missing earnings / {errors} errors"):
            st.dataframe(pd.DataFrame(rows,columns=["Symbol","Result"]),hide_index=True,width="stretch")


with progress:
    refresh_status()
hurdle = hurdle_pct / 100
with closing(connect()) as connection:
    connection.execute("BEGIN")
    universe = select_universe(load_universe(connection), limit)
    prices = load_latest_price_targets(connection)
    checks = load_split_checks(connection)
    last_fetch = pd.to_datetime(prices.loc[prices.ticker.isin(universe.ticker),"observed_at"],utc=True,errors="coerce").max()
    events = load_events(connection, since=None if pd.isna(last_fetch) else last_fetch-pd.Timedelta(days=181))
if universe.empty:
    main.info("No saved universe. Refresh data to load stocks.")
    st.stop()
names = {company_key(row.ticker):row.name for row in universe.itertuples()}
if "GOOG/GOOGL" in names:
    names["GOOG/GOOGL"] = "Alphabet"
search = lookup.selectbox("Find a stock", sorted(names), index=None, key="stock_lookup",
                          format_func=lambda symbol: f"{symbol}  -  {names[symbol]}",
                          placeholder="Type a ticker or company name", label_visibility="collapsed")
now = datetime.now(timezone.utc)
if st.session_state.get("generation") != generation or "analysis_time" not in st.session_state or (now-st.session_state.analysis_time).total_seconds() >= 60:
    st.session_state.generation = generation
    st.session_state.analysis_time = now
as_of = st.session_state.analysis_time
prices = prices[prices.ticker.isin(universe.ticker)]
latest = last_fetch
if pd.isna(latest):
    main.info("No quotes saved for this universe. Refresh data to start.")
    st.stop()
historical = pd.Timestamp(as_of)-latest > pd.Timedelta(days=4)
if historical:
    as_of = latest.to_pydatetime()
legacy = "exchange" not in universe or universe.exchange.isna().any()
scope = "Legacy screener, exchanges unverified" if legacy else "NASDAQ + NYSE"
if limit:
    scope = "Test sample / " + scope
metadata.html(f'<div class="scope">{scope} / Analyst price targets</div>')
timestamp.html(f'<div class="timestamp">Quotes fetched <time>{latest:%d %b %Y, %H:%M} UTC</time></div>')
if historical:
    progress.html(f'<div class="note">Historical snapshot as of {latest:%d %b %Y}. Refresh for current results.</div>')
events = events[events.ticker.isin(universe.ticker)].copy()
if events.empty:
    main.info("No opinions saved for these listings.")
    st.stop()
firm_labels = {" ".join(str(name).split()).casefold(): " ".join(str(name).split()) for name in events.firm}
events["firm"] = events.firm.astype(str).str.strip().str.replace(r"\s+", " ", regex=True).str.casefold()
# Count company coverage after share-class deduplication.
history_details = validated_opinions(events, prices, checks, as_of)
if history_details.empty:
    main.info("No opinions in the last 180 days for this snapshot.")
    st.stop()
all_details = history_details[history_details.grade_at >= pd.Timestamp(as_of)-pd.Timedelta(days=window)]
if require_earnings:
    history_details = history_details.copy()
    missing = history_details.earnings.isna() & history_details.implied_upside.notna()
    history_details.loc[missing, ["comparable_target","implied_upside"]] = float("nan")
    history_details.loc[missing, "target_status"] = "No confirmed earnings"
    all_details = history_details.loc[all_details.index]
coverage = all_details.dropna(subset=["implied_upside"]).groupby("firm").ticker.nunique().sort_values(ascending=False, kind="stable")
coverage = coverage.reindex(all_details.firm.unique(),fill_value=0).sort_values(ascending=False,kind="stable")
with firm_controls:
    firm_mode = st.radio("Research firms", ["Broad coverage", "All firms", "Most coverage", "Choose firms"],
                         help="Coverage counts companies with valid targets in this window. Each firm counts once per company.")
    if firm_mode == "Broad coverage":
        floor = st.number_input("Minimum companies per firm", min_value=1, value=min(20,len(set(universe.ticker.map(company_key)))))
        chosen = coverage[coverage >= floor].index.tolist()
    elif firm_mode == "Most coverage" and len(coverage):
        top_n = st.number_input("Number of firms", min_value=1, max_value=len(coverage), value=min(10,len(coverage)))
        chosen = coverage.head(int(top_n)).index.tolist()
    elif firm_mode == "Choose firms":
        chosen = st.multiselect("Firms", coverage.index.tolist(), format_func=lambda f:f"{firm_labels.get(f,f)} / {coverage[f]} companies")
    else:
        chosen = coverage.index.tolist()
if not chosen:
    main.info("No firms meet this selection. Try All firms or a longer opinion history.")
    st.stop()

panel = all_details[all_details.firm.isin(chosen)]
ranking = ranked_opinions(panel, as_of, int(minimum), hurdle)
# Older Streamlit sessions can still have a cached summary without target dates.
if not ranking.empty and "latest_target" not in ranking:
    dates = panel.dropna(subset=["implied_upside"]).groupby("ticker").grade_at.max()
    ranking = ranking.assign(latest_target=ranking.ticker.map(dates))
if ranking.empty:
    main.info("No recent opinions for this selection.")
    st.stop()
ranking["low_upside"] = ranking.ticker.map(panel.groupby("ticker").implied_upside.min()) * 100
# Field, preferred ascending order, explanation.
sorts = {
    "25th percentile upside": ("q25_upside", False, "About three quarters of valid targets imply at least this much upside. A few high targets have less influence here."),
    "Median upside": ("target_above_price_pct", False, "The midpoint of the upside estimates. Half fall on either side."),
    "Agreement above threshold": ("upside_share", False, f"The share of valid targets implying more than +{hurdle_pct:g}% upside. The table shows the count out of all valid targets."),
    "Lowest target upside": ("low_upside", False, "The lowest estimate relative to the share price. A negative value means at least one firm sees downside."),
    "Newest targets": ("latest_target", False, "The date of the latest valid target from any selected firm. A recent report can sit alongside older estimates."),
    "Target spread": ("dispersion", True, "The gap between the 25th and 75th percentiles in percentage points. A smaller gap means closer agreement."),
    "Ticker": ("ticker", True, "Alphabetical order by stock symbol."),
}
matches = ranking[ranking.target_firms >= minimum]
if freshness:
    matches = matches[matches.latest_target >= pd.Timestamp(as_of) - pd.Timedelta(days=freshness)]
if only_consensus:
    matches = matches[matches.upside_share > .5]
if search:
    outside = search not in matches.ticker.values
    matches = ranking[ranking.ticker.eq(search) & ranking.target_firms.gt(0)]
    if matches.empty:
        main.info(f"{search} has no valid targets from these firms in this window. Try All firms or a longer opinion history.")
        st.stop()
    if outside:
        main.info(f"{search} falls outside your screen. Showing it for research. Clear the search to return to matches.")
if matches.empty:
    main.info("No matches. Try fewer firms, a lower threshold or a wider date range.")
    st.stop()

def change_order(method=None):
    if method is None:
        st.session_state.dropdown_order = st.session_state.rank_method
    else:
        st.session_state.header_order = method


def apply_order():
    # A single fragment update can deliver both a stale dropdown change and a
    # button click. Resolve them after all callbacks, regardless of their order.
    state = st.session_state
    current = state.setdefault("active_sort", next(iter(sorts)))
    header = state.pop("header_order", None)
    dropdown = state.pop("dropdown_order", None)
    method = header or dropdown or current
    if header or method != current:
        state.rank_ascending = not state.rank_ascending if header == current else sorts[method][1]
        state.active_sort = method
        state.selected_ticker = None
        state.company_page = 1
    if state.get("rank_method") != method:
        state.rank_method = method
    return method


def pick(ticker):
    st.session_state.selected_ticker = ticker

def pct(value):
    return f"{value:+.1f}%" if pd.notna(value) else "--"

# Keep stock selection and pagination local so the toolbar, market scope and
# filters stay mounted while the research panel changes.
@st.fragment
def render_results():
    with st.container(key="rank_controls"):
        summary, ordering, direction = st.columns([2, 1, .2], vertical_alignment="center")
    method = apply_order()
    ordering.selectbox("Rank opportunities by", list(sorts), key="rank_method", on_change=change_order)
    sort_column, default_order, explanation = sorts[method]
    ascending = st.session_state.setdefault("rank_ascending", default_order)
    arrow = "↑" if ascending else "↓"
    order_label = ("A to Z" if ascending else "Z to A") if sort_column == "ticker" else (
        ("Oldest first" if ascending else "Newest first") if sort_column == "latest_target"
        else ("Lowest first" if ascending else "Highest first"))
    direction.button(order_label, icon=":material/arrow_upward:" if ascending else ":material/arrow_downward:",
                     key="reverse_order", on_click=change_order, args=(method,),
                     help="Reverse ranking order", width="stretch")
    columns = [sort_column] if sort_column == "ticker" else [sort_column, "target_firms", "ticker"]
    filtered = matches.sort_values(columns, ascending=[ascending, False, True][:len(columns)])
    title = "Stock lookup" if search else f"{len(filtered):,} matches"
    summary.html(f'<div class="summary"><h2 class="section">{title}</h2>'
                 f'<span>{len(names):,} companies screened / {len(chosen):,} research firms</span></div>')
    if st.session_state.get("selected_ticker") not in filtered.ticker.values:
        pick(filtered.ticker.iloc[0])
    with st.container(key="analysis"):
        panels = st.columns([1.12, 1], gap=None)
    left, right = [panel.container(key=key)
                   for panel, key in zip(panels, ["rankings", "details"])]
    with left:
        rows_tab, map_tab = st.tabs(["Shortlist", "Opportunity map"])
        with rows_tab:
            status = st.container(key="sort_description")
            page_size = 12
            page_count = (len(filtered) + page_size - 1) // page_size
            table = st.container(key="results")
            page = 1
            if page_count > 1:
                if st.session_state.get("page_count_context") != tuple(matches.ticker):
                    st.session_state.page_count_context = tuple(matches.ticker)
                    st.session_state.company_page = 1
                with st.container(key="pagination"):
                    label, selector = st.columns([1, 1], vertical_alignment="center")
                    page = selector.number_input("Company page", min_value=1, max_value=page_count,
                                                 key="company_page", label_visibility="collapsed")
                    label.html(f'<div class="footnote">Showing {(page-1)*page_size+1}-{min(page*page_size,len(filtered))} of {len(filtered):,}</div>')
            page_rows = filtered.iloc[(page-1)*page_size:page*page_size]
            if st.session_state.selected_ticker not in page_rows.ticker.values:
                pick(page_rows.ticker.iloc[0])
            ticker = escape(st.session_state.selected_ticker)
            company = escape(names.get(st.session_state.selected_ticker, st.session_state.selected_ticker))
            status.html(f'<div class="sorting"><span>{company}</span>'
                        f'<a href="#consensus" target="_self">View {ticker}</a></div>')
            with table:
                widths = [1.25, 1.12, 1.1, 1.1, 1.1]
                with st.container(key="sort_headers"):
                    header = st.columns(widths)
                    headings = [("Stock", "Ticker"), (f"\\>{hurdle_pct:g}%", "Agreement above threshold"),
                                ("Median", "Median upside"), ("25th", "25th percentile upside"),
                                ("Low", "Lowest target upside")]
                    for col, (label, metric) in zip(header, headings):
                        col.button(label + (f" {arrow}" if method == metric else ""),
                                   key="order_" + sorts[metric][0], on_click=change_order,
                                   args=(metric,), width="stretch", help=sorts[metric][2],
                                   type="primary" if method == metric else "secondary")
                for item in page_rows.itertuples():
                    active = item.ticker == st.session_state.selected_ticker
                    with st.container(key="row_"+item.ticker):
                        cells = st.columns(widths, vertical_alignment="center")
                        cells[0].button("Alphabet" if item.ticker=="GOOG/GOOGL" else item.ticker,
                            key="stock_"+item.ticker, on_click=pick, args=(item.ticker,),
                            type="primary" if active else "secondary",
                            width="stretch", help=names.get(item.ticker,item.ticker))
                        share = item.upside_share
                        if pd.notna(share):
                            cells[1].html(f'<div class="support">{item.upside_firms}/{item.target_firms}<div class="bar">'
                                          f'<div style="width:{share:.1%}"></div></div></div>')
                        else:
                            cells[1].html("—")
                        for cell, field in zip(cells[2:], ("target_above_price_pct", "q25_upside", "low_upside")):
                            value = getattr(item, field)
                            tone = "gain" if value > 0 else "loss" if value < 0 else ""
                            emphasis = "ranked" if field == sort_column else ""
                            cell.html(f'<span class="return {tone} {emphasis}">{pct(value)}</span>')
        with map_tab:
            if filtered.target_above_price_pct.notna().any():
                st.altair_chart(opportunity_chart(filtered, hurdle, colors=colors), width="stretch", theme=None)
        with st.expander("How to read the rankings"):
            st.caption(f"{method}. {explanation}")
            st.caption(f"Click a heading to sort, then click again to reverse. "
                       f">{hurdle_pct:g}% shows firms above your threshold out of all valid targets. "
                       "Median, 25th and Low show the midpoint, lower quartile and lowest implied upside. "
                       "Ties favor more valid targets, then ticker.")
    with right:
        selected = st.session_state.selected_ticker
        row = ranking.set_index("ticker").loc[selected]
        details = all_details[all_details.ticker.eq(selected) & all_details.firm.isin(chosen)].copy()
        details["firm"] = details.firm.map(lambda f:firm_labels.get(f,f))
        details["sentiment"] = details.to_grade.map(sentiment)
        listings = universe[universe.ticker.map(company_key).eq(selected)]
        cap = listings.market_cap.max()
        selected_checks = checks.set_index("ticker").reindex(listings.ticker).reset_index()
        exchanges = ", ".join(listings["exchange"].dropna().unique()) if "exchange" in listings else ""

        market = f"${cap/1e9:,.1f}B market cap" if pd.notna(cap) else ""
        listing = " / ".join(part for part in (escape(exchanges), market) if part)
        st.markdown(f'<div id="consensus" class="identity"><h2><span class="stock">{escape(selected)}</span></h2>'
                    f'<span>{listing}</span></div><div class="company">{company}</div>', unsafe_allow_html=True)
        if not search:
            position = (page - 1) * page_size + page_rows.ticker.tolist().index(selected) + 1
            metric_value = {
                "ticker": escape(selected),
                "q25_upside": pct(row.q25_upside),
                "target_above_price_pct": pct(row.target_above_price_pct),
                "low_upside": pct(row.low_upside),
                "upside_share": f"{row.upside_share:.1%}",
                "latest_target": f"{row.latest_target:%d %b %Y}",
                "dispersion": f"{row.dispersion:.1f} percentage points",
            }[sort_column]
            st.html(f'<div class="rank"><span>Rank {position:,} of {len(filtered):,}</span>'
                    f'<span>{method} <b>{metric_value}</b></span></div>')
        tone = "gain" if row.target_above_price_pct > 0 else "loss" if row.target_above_price_pct < 0 else ""
        price = f"${row.current_price:,.2f}" if pd.notna(row.current_price) else "—"
        target = f"${row.median_target:,.2f}" if pd.notna(row.median_target) else "—"
        if selected == "GOOG/GOOGL":
            price, target = "By class", "By class"
        st.html(f'<div class="prices"><div>Share price<strong>{price}</strong></div>'
                f'<div>Median target<strong>{target}</strong></div>'
                f'<div>Median upside<strong class="{tone}">{pct(row.target_above_price_pct)}</strong></div></div>')
        chart_tab, overview, opinions_tab, evidence_tab = st.tabs(["Chart", "Overview", "Firms", "Sensitivity"])
        with overview:
            valid = details.dropna(subset=["implied_upside"])
            latest_opinion = valid.sort_values("grade_at").iloc[-1]
            downside = int(valid.implied_upside.lt(0).sum())
            st.html(f'<div class="readout"><h3>Analyst agreement</h3>'
                    f'<b>{int(row.upside_firms)} of {int(row.target_firms)} firms</b> imply more than +{hurdle_pct:g}% upside.'
                    f'<div class="bar"><div style="width:{row.upside_share:.2%}"></div></div>'
                    f'<h3>Range of estimates</h3>The middle half of targets imply <b>{pct(row.q25_upside)} to {pct(row.q75_upside)}</b>. '
                    f'{downside} of {len(valid)} targets are below the share price.'
                    f'<h3>Latest valid opinion, {latest_opinion.grade_at:%d %b %Y}</h3>'
                    f'{escape(str(latest_opinion.firm))} / {escape(str(latest_opinion.source_ticker))} '
                    f'${float(latest_opinion.price_target):,.2f} target ({pct(latest_opinion.implied_upside*100)})</div>')
            ends = valid.sort_values("implied_upside").iloc[[0, -1]]
            bounds = "".join(
                f'<div><small>{label}</small><strong>${float(item.price_target):,.2f} ({pct(item.implied_upside*100)})</strong>'
                f'{escape(str(item.firm))} / {escape(item.source_ticker)}</div>'
                for label, item in zip(["Lowest upside", "Highest upside"], ends.itertuples())
            )
            ratings = details.sentiment.value_counts()
            st.html(f'<div class="extremes">{bounds}</div>'
                    f'<div class="readout"><h3>Latest ratings from {len(details)} firms</h3>'
                    + ", ".join(f"{count} {escape(label.lower())}" for label, count in ratings.items())
                    + "</div>")
            st.caption("Targets can cover different time periods. Agreement measures published opinions, not the probability of a gain.")
        with chart_tab:
            if row.target_firms:
                st.altair_chart(target_chart(details, hurdle=hurdle, colors=colors), width="stretch", theme=None)
                st.html('<div class="legend"><span>Median</span><span>Middle 50%</span>'
                        + ('<span>Hurdle</span>' if hurdle else '') + '</div>')
            else:
                st.info("No valid targets. See Firms for exclusions.")
            if selected=="GOOG/GOOGL":
                st.caption("Share classes combined using target / same-class price. Latest opinion per firm; GOOGL wins same-time ties.")
        with opinions_tab:
            st.caption("Selected firms, including unavailable targets. Coverage counts companies across this screen before search.")
            details["coverage"] = details.firm.str.casefold().map(coverage)
            details["implied_upside"] *= 100
            st.dataframe(details.sort_values("implied_upside",ascending=False),column_order=["firm","source_ticker","grade_at","price_target","implied_upside","target_status","coverage","current_price","sentiment"],
                column_config={"coverage":"Companies","implied_upside":st.column_config.NumberColumn("Upside",format="%+.1f%%"),"firm":"Firm","source_ticker":"Class","grade_at":st.column_config.DatetimeColumn("Opinion",format="DD MMM YY"),
                "price_target":st.column_config.NumberColumn("Target",format="$%.2f"),"current_price":st.column_config.NumberColumn("Price",format="$%.2f"),"sentiment":"Rating","target_status":"Status"},
                height=300,hide_index=True,width="stretch")
            excluded = all_details[all_details.ticker.eq(selected) & ~all_details.firm.isin(chosen)].copy()
            if not excluded.empty:
                with st.expander(f"{len(excluded)} firms outside the panel"):
                    excluded["Companies"] = excluded.firm.map(coverage)
                    excluded["Firm"] = excluded.firm.map(firm_labels)
                    st.dataframe(excluded[["Firm","Companies","source_ticker","price_target","target_status"]],
                                 hide_index=True,width="stretch")
        with evidence_tab:
            st.markdown(f"**Above +{hurdle_pct:g}%: {int(row.upside_firms)}/{int(row.target_firms)} valid firms**")
            st.caption(f"Unknown-target bounds: {row.support_low:.0%} to {row.support_high:.0%} across {int(row.firm_count)} latest firms. Assumes all unavailable targets fall below or above the hurdle; not a confidence interval.")
            comparisons = []
            for days in [30,90,180]:
                sample = history_details[history_details.ticker.eq(selected) & history_details.firm.isin(chosen) & (history_details.grade_at >= pd.Timestamp(as_of)-pd.Timedelta(days=days))]
                table = ranked_opinions(sample, as_of, int(minimum), hurdle)
                found = table[table.ticker.eq(selected)] if not table.empty else table
                r = found.iloc[0] if not found.empty else None
                comparisons.append({"Window":f"{days} days","Above hurdle":f"{r.upside_share:.0%}" if r is not None and pd.notna(r.upside_share) else "--","Valid firms":int(r.target_firms) if r is not None else 0,"Median upside":pct(r.target_above_price_pct) if r is not None else "--"})
            st.dataframe(pd.DataFrame(comparisons),hide_index=True,width="stretch")
            full = ranked_opinions(all_details[all_details.ticker.eq(selected)], as_of, int(minimum), hurdle)
            full_row = full[full.ticker.eq(selected)].iloc[0]
            st.caption(f"All firms: {full_row.upside_share:.0%} above hurdle / {int(full_row.target_firms)} valid. Selected panel: {row.upside_share:.0%} / {int(row.target_firms)} valid." if row.target_firms else "Selected panel has no comparable targets.")
        st.html(f'<div class="facts"><span>{int(row.unavailable)} unavailable targets</span>'
                f'<span>Median opinion age {row.median_age_days:.0f} days</span></div>')
        for check in selected_checks.to_dict("records"):
            move = "Unchecked" if pd.isna(check.get("move_checked")) else "None recorded"
            if pd.notna(check.get("last_move")):
                move = str(check["last_move"])
                if pd.notna(check.get("move_return")):
                    move += f' ({check["move_return"]:+.1%})'
            earnings = check["earnings"] if pd.notna(check.get("earnings")) else "Unconfirmed"
            split = check["last_split"] if pd.notna(check.get("last_split")) else "None recorded"
            if pd.isna(check.get("checked_at")):
                split = "Unchecked"
            st.html(f'<dl class="checks"><dt>{escape(check["ticker"])} earnings</dt><dd>{escape(str(earnings))}</dd>'
                    f'<dt>Large move</dt><dd>{escape(move)}</dd><dt>Split</dt><dd>{escape(str(split))}</dd></dl>')
        st.markdown('<a href="#research-history" target="_self">View complete research history</a>', unsafe_allow_html=True)

    with st.container(key="research"):
        # Streamlit derives its own heading ID from the ticker. Keep a stable jump target.
        st.markdown(f'<div id="research-history"><h2 class="section">{escape(selected)} research history</h2></div>',
                    unsafe_allow_html=True)
        symbols = listings.ticker.tolist()
        with closing(connect()) as connection:
            history = pd.read_sql_query(
                "SELECT * FROM analyst_events WHERE ticker IN (" + ",".join("?" for _ in symbols) + ")",
                connection, params=symbols)
        history["grade_at"] = pd.to_datetime(history.grade_at, utc=True, errors="coerce")
        history = history[history.grade_at <= pd.Timestamp(as_of)].sort_values("grade_at")
        if history.empty:
            st.caption("No archived reports for this company.")
        else:
            history["firm_key"] = history.firm.str.strip().str.replace(r"\s+", " ", regex=True).str.casefold()
            history["prior"] = history.groupby(["ticker", "firm_key"]).price_target.transform(lambda values: values.ffill().shift())
            history["change"] = history.price_target - history.prior
            history["action"] = history.action.replace({"main":"Maintained", "up":"Upgrade", "down":"Downgrade",
                                                      "init":"Initiated", "reit":"Reiterated", "rec":"Reiterated"})
            history = history.sort_values("grade_at", ascending=False)
            st.caption(f"{len(history):,} saved reports from {history.firm_key.nunique()} firms since {history.grade_at.min():%d %b %Y}. "
                       "Includes firms and older reports outside the screen. Changes compare each firm's previous published target for the same share class, before split adjustments.")
            revisions = history[history.change.notna() & history.change.ne(0)]
            recent = revisions[revisions.grade_at >= pd.Timestamp(as_of) - pd.Timedelta(days=window)]
            st.markdown(f"**{int(recent.change.gt(0).sum())} target increases** and **{int(recent.change.lt(0).sum())} cuts** in the last {window} days across all firms.")
            changes_only = st.checkbox("Only show target changes")
            st.dataframe(revisions if changes_only else history, hide_index=True, width="stretch", height=350,
                         column_order=["grade_at","firm","ticker","action","from_grade","to_grade","prior","price_target","change"],
                         column_config={"grade_at":st.column_config.DatetimeColumn("Report",format="DD MMM YYYY"),
                                        "firm":"Firm","ticker":"Class","action":"Action","from_grade":"Previous rating",
                                        "to_grade":"Rating","prior":st.column_config.NumberColumn("Previous target",format="$%.2f"),
                                        "price_target":st.column_config.NumberColumn("Target",format="$%.2f"),
                                        "change":st.column_config.NumberColumn("Change ($)",format="%+.2f")})
    with st.popover("Sources & freshness"):
        checks_in_scope = checks.set_index("ticker").reindex(universe.ticker)
        for field, label in [("move_checked","Price moves checked"), ("earnings","Earnings dates confirmed")]:
            count = checks_in_scope[field].notna().sum() if field in checks_in_scope else 0
            st.caption(f"{label} for {count:,} of {len(universe):,} listings.")
        st.caption("Nasdaq listings and last sales / Yahoo Finance history, research and fallback prices / USD. Published targets can have different horizons. Opinion shares are not probabilities of a stock rising.")
        st.dataframe(prices[prices.ticker.map(company_key).eq(st.session_state.selected_ticker)][["ticker","observed_at"]],hide_index=True)
        st.dataframe(checks[checks.ticker.map(company_key).eq(selected)],hide_index=True)
        st.caption("Opinions on or before a split, reported earnings or a daily move of at least 10% are excluded when known. Earnings require a reported EPS. Missing checks can leave outdated targets.")



with main:
    render_results()
