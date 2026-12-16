# Bagholder 50 in Tick Stock Panel

TSP keeps the upstream project at a pinned revision inside packages/bagholder50/.
The upstream MIT license is retained in LICENSE. NOTICE records the source
revision and the small TSP integration changes.

## Available functions

- Fetch all required Tushare tables, resume completed trading-date partitions,
  and preserve empty top_list trading dates.
- Build the frozen four-factor Bagholder 50 signal, Top50 selection, theoretical
  open-to-open return vector, index series, NAV, metrics, metadata, and hashes.
- Verify the complete output bundle and fail on changed, incomplete, or
  malformed files.
- Optionally export the latest valid full-market scores and the historical
  Top50 factor percentiles with --research-exports.
- Use the publisher's public Bagholder 50 skill for the daily published index
  summary, today's holdings, and next-session avoidance view.
- Load compatible private CSV/Parquet input through --data-root instead of
  fetching a second copy of the input tables.

The index computation still uses the upstream methodology. --research-exports
only exposes intermediate values already computed by that model. The standard
selection.csv keeps the upstream column layout.

## Run from the repository root

The standard market data libraries already used by TSP satisfy the compute
dependencies. The downloader uses Python's standard-library HTTPS client and
Tushare's documented REST format. It does not install or import the Tushare SDK.

For a new history range, first fetch all required tables. The request window
must begin early enough for the model's 20/120-day warm-up and stock age filter.

    $env:TUSHARE_TOKEN = 'token entered in this PowerShell process'
    $python = 'backend/.venv/Scripts/python.exe'
    $package = 'packages/bagholder50'
    & $python "$package/scripts/fetch_tushare.py" --start 20150501 --end 20261216 --output-dir "$package/data/raw"

Build and verify with the same endpoint date. The additional exports are
opt-in. TSP uses them to show the latest whole-market rank and historical
component values.

    & $python "$package/scripts/build_index.py" --data-root "$package/data/raw" --start 20160104 --end 20261216 --output-dir "$package/outputs/bagholder50" --research-exports
    & $python "$package/scripts/verify_output.py" --output-dir "$package/outputs/bagholder50"

For already prepared compatible data, skip the downloader and point --data-root
at its documented table layout. The downloader can also be called in-process
with scripts.fetch_tushare.fetch(..., token=...) so an integration worker can
pass a token from its protected credential store without writing it to process
environment, files, or logs. A normal command-line call reads the token only
from TUSHARE_TOKEN.

## Input requirements and permissions

The full index rebuild needs Tushare Pro access to daily, adj_factor,
daily_basic, stk_limit, moneyflow, top_list, stock_basic, namechange, and
trade_cal. The repository does not contain vendor data or credentials.
Each daily partition is requested separately. Existing non-empty partitions
are skipped unless --force is provided. An empty top_list date is stored as
an empty Parquet partition to distinguish it from a date never fetched.

The REST adapter only posts to https://api.tushare.pro, disables redirects,
sets a per-request timeout and a 32 MiB response limit, and retries a failed
table call up to three times. New data files are written to temporary files in
their target directory and atomically replaced after the write succeeds. Token
values are never printed or stored in the output manifest.

Tushare quotas, permissions, endpoint availability, data revisions, and data
redistribution terms are controlled by Tushare. Generating or redistributing
raw input snapshots remains subject to the user's data permissions.

## Research output files

When --research-exports is enabled:

- scores_latest.csv contains all valid scores for the last requested signal
  date, in descending score order. Its columns are signal_date, rank,
  ts_code, score, and name.
- selection_factors.csv joins each historical Top50 row to its four
  cross-sectional percentile inputs. Its columns are signal_date, rank,
  ts_code, score, price_chase_20, turn_spike, toplist_cnt_20,
  elg_net_20, and name.
- Both optional files are hashed in manifest.json; the verifier checks their
  ranks, contents, dates, factor range, composite-score identity, and equality
  with the official selection.

Files are scoped to the configured history end date. A historical latest score
table is not a current intraday scan. At the requested end date, require a
complete Top50 and four valid factors before accepting the build.
