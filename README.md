# Analyst consensus dashboard

Target Radar screens the full Nasdaq and NYSE universe by default. A fresh membership download queries each exchange separately and requires at least $2 billion in market cap. The app flags pre-upgrade caches without exchange metadata.

## Discovery defaults

- Use the latest opinion per research firm within 90 days. Require usable targets on 20 distinct companies per firm, capped at the size of the universe. This measures breadth, not forecasting skill. The source does not identify individual analysts.
- Require five usable firms per company and a strict majority implying more than 10% upside. Adjust these independently in Screen settings.
- Rank by 25th-percentile upside so that a small number of high forecasts has less influence. Review the median, spread, sample size and firm details before interpreting the result.
- Filter by latest valid target or rank by Newest targets to find recent coverage. The Overview shows agreement, downside counts and the latest valid target.
- The Firms tab shows excluded targets and firms outside the panel. Coverage is calculated before search or stock-level filtering.

## Run

```powershell
uv sync
uv run streamlit run app.py
```

Click **Refresh data**, or run `uv run analyst-refresh`. The full universe requires many Yahoo requests and can take time. Progress and per-ticker errors are shown. Nasdaq failures retain the last saved universe; no fixed sample is substituted. Stocks without recent opinions are counted separately.

## Consensus

Each research firm's latest opinion counts once within the chosen 30-, 90-, or 180-day window. A newer opinion without a target replaces its older target. Positive/neutral/negative ratings are informational.

Bullish share is the percentage of valid targets strictly above the current share-class price. Support above the configurable hurdle uses the same valid-target denominator. Missing or split-ambiguous targets are shown separately. The summary includes median implied upside, the middle 50% (25th to 75th percentiles), coverage and median opinion age. These describe published opinions, not probabilities of future returns; target horizons can differ.

A company passes the screen with more than 50% of valid firms above the hurdle and the chosen minimum valid coverage. Sorting supports directional share, median upside, 25th-percentile upside and lowest dispersion. The Sensitivity tab compares 30/90/180-day windows, the chosen panel versus all firms, and bounds assuming every unavailable target is below or above the hurdle. The bounds are not confidence intervals.

GOOG and GOOGL appear as one Alphabet company. Targets are first validated against their own share-class quotes and split histories, then converted to implied upside. The latest opinion per firm across both classes counts once; GOOGL wins exact timestamp ties. Dollar prices and targets are not averaged across classes. The temporary limit counts companies and includes both Alphabet classes when eligible; market caps are not summed.

Click a stock button to inspect it. All firms, the firms covering the most companies, or a custom panel can be selected. The distribution chart shows individual targets, a median line and the middle-50% band; hover for the source class, firm, price, target and date.

## Split and freshness policy

Yahoo does not provide a verified split basis for each historical target. Targets dated on or before the latest split are excluded rather than mechanically divided and potentially adjusted twice. This covers forward, reverse and repeated splits; same-day targets are conservatively excluded. These firms appear in the sensitivity bounds when in the selected panel, outside the valid-target denominator. Post-split opinions can qualify normally.

One year of corporate-action history covers the 180-day opinion window. Failed or missing split checks prevent targets from being used. Quotes and split checks are fetched together; quotes older than four days, stale price history, and opinions newer than their quote are excluded. Prices use Nasdaq USD last sales when available, falling back to Yahoo USD daily closes. Both can be delayed. Fetch time is shown, not represented as an exchange timestamp.

Data is stored in `data/sentiment.sqlite3`. Old sample data is retained but never enters the ranking unless its ticker belongs to the saved Nasdaq universe. Provider availability and research coverage may be incomplete.

## Tests

```powershell
uv run pytest
```

## Events and historical data

A refresh records the most recent absolute daily close change of at least 10% (excluding split sessions) and the most recent past earnings date with reported EPS. Opinions on or before either known event date are excluded. This conservative rule can discard same-day updates and miss gradual declines or intraday reversals. Missing earnings dates are flagged. Enable Require confirmed earnings history to exclude such stocks. Older caches lack both checks until refreshed.

When the newest quote fetch is over four days old, the app explicitly labels the view historical and anchors the analysis to that fetch. A snapshot can have partial coverage. Failed ticker updates retain the prior complete record. This local cache is not a point-in-time backtest archive.

Use Screen settings to test the largest ten companies or run `uv run analyst-refresh --limit 10`. Limited refreshes preserve full membership. The dashboard runs one background job per Streamlit process and polls progress every two seconds. The CLI runs independently. Avoid running both at once.

## Refresh behavior

- Each run reloads exchange membership and USD last sales together. Listing names and ticker suffixes help exclude preferred securities, warrants, debt, corporate units and identifiable funds. The heuristic can miss ambiguous securities.
- Research requests run with four workers in groups of 32. Yahoo history is batched through `yf.download`, which still requests individual symbols internally. Missing bulk prices use a separate currency-checked Yahoo history request. A bulk price differing by at least 10% from the latest Yahoo close fails validation.
- After a successful refresh, skip Yahoo for 15 minutes. Reuse analyst and earnings checks for six hours while updating prices and corporate actions. New reports may be absent until that cache expires. Confirmed missing analyst coverage is retried after 12 hours. Use **Bypass refresh cache** or `uv run analyst-refresh --force` for immediate rechecks.
- The refresh log distinguishes unavailable research, unavailable earnings and request failures. Missing earnings dates alone do not establish delisting. Use `--verbose` for per-symbol CLI output. If Yahoo reports a rate limit, let the provider recover before restarting.

## Architecture

Streamlit and Altair provide a local interactive screen. SQLite stores membership, events and quote checks together without requiring a database server. Pandas computes grouped statistics in one pass per metric. A production feed would benefit from stable issuer and analyst identifiers, explicit target split basis, audited earnings timestamps and bulk updates. The current data can have delayed quotes, incomplete coverage and duplicate issuer listings beyond Alphabet.
