# pyquanttrading

Python tools for quantitative trading research. The first component collects historical one-minute bars for one IBKR contract at a time. It requests TRADES, BID and ASK separately, aligns them by UTC minute and takes volume from trades. It never submits orders.

See the [market data policy](docs/data-policy.md) for missing values, entry and exit decisions, and indicator calculations and proposed model dataset rules.

## Project layout

| Location | Purpose |
| --- | --- |
| `setup_env.py`, `collector.py`, `timeframes.py`, `indicators.py`, `benchmark.py` | Run these commands from the repository root. |
| [instruments.csv](instruments.csv) | Instrument IDs, contracts and data directories |
| [docs/](docs/) | Data handling and research conventions |
| [config/](config/) | IB Gateway defaults and optional local settings |
| [lib/](lib/) | Shared Python modules for the command-line tools |
| [software_tests/](software_tests/) | Offline unit and integration tests for the Python code, separate from model evaluation |
| `data/` | Local market data and benchmark results |

## Set up the Python environment

Use Python 3.11 or newer. Run the commands from the repository root. Each checkout has its own Git-ignored `.venv`. The setup script creates it on first use and reuses it on subsequent runs.

For downloads, install or extract the [official IBKR TWS API](https://download2.interactivebrokers.com/installers/tws-api/index.html) separately from IB Gateway. Locate the `source/pythonclient` folder containing `setup.py` or `pyproject.toml`. Adjust the example path below to match your installation. Keep the vendor files outside this repository.

### Windows PowerShell

```powershell
py -3 setup_env.py --ibapi "C:\TWS API\source\pythonclient"
.\.venv\Scripts\Activate.ps1
```

### macOS and Linux

```bash
python3 setup_env.py --ibapi "$HOME/IBJts/source/pythonclient"
source .venv/bin/activate
```

The script uses the environment's pip to install the local IBKR package and its declared dependencies, checks the collector's IBKR imports and runs `pip check`. Installation may require internet access. Look for `IBKR imports OK` and a successful exit. Rerun setup after updating the vendor package.

**Offline only** — Omit `--ibapi` and its path to create the environment without installing the IBKR client. Tests, JSON import and CSV verification use only the standard library. You can add the client later by running the full setup command.

In a new terminal, repeat just the activation command. Use `deactivate` when finished. If PowerShell blocks activation, replace `python` below with `.\.venv\Scripts\python.exe`. The equivalent on macOS and Linux is `.venv/bin/python`.

### Check your installation

```bash
python -c "import sys; print(sys.executable)"
python -m unittest -v
python collector.py download --help
```

The interpreter path should be inside `.venv`. The tests simulate Gateway and do not check market data permissions.

## Configure IB Gateway

Start IB Gateway on the same machine and sign in. Check **Configure → Settings → API → Settings → Socket port**. The collector connects to `127.0.0.1` and only requests historical data.

[config/config.toml](config/config.toml) sets the shared download defaults. The default **port is 4001** (typically live), the client ID is 71 and the requested feeds are `TRADES,BID,ASK`.

For personal settings, copy [config/config.local.example.toml](config/config.local.example.toml) to `config/config.local.toml`. Git ignores this local file. The example switches to port 4002 for paper sessions. If your Gateway listens on 4001, no local file is needed.

**Upgrading an existing checkout** — The collector still reads `config.local.toml` in the repository root when `config/config.local.toml` is absent. If both files exist, only the one in `config/` is used. Your catalog and data directories stay in place.

Each setting is resolved independently. Command-line options (`--port`, `--client`, `--feeds`) override local settings, which override shared defaults. Only include keys you want to change. For example, to change just the client ID while keeping port 4001 and all three feeds, use this local file.

```toml
client = 72
```

Unknown keys stop the download. Offline import and verification do not read Gateway settings.

## Instrument folders and existing data

[instruments.csv](instruments.csv) is the source of truth for storage. Use the same ID for collection, verification and benchmarking. Paths in the final column are relative to the project root even when running from another directory. Use forward slashes on Windows too.

| ID | data_dir |
|---|---|
| XNAS | `data/etf/XNAS` |
| MNQ_202703 | `data/futures/MNQ/202703` |
| MGC_202702 | `data/futures/MGC/202702` |

### Move existing archives once

After pulling, move the **contents** of each old folder into the corresponding directory above. For example, move the contents of `data/xnas` into `data/etf/XNAS`. The old `data/nasdaq` and `data/gold` examples used MNQ_202703 and MGC_202702 respectively. Check the contract in each report before moving anything. Keep CSVs, reports, job files, cached blocks and the entire `benchmarks/` subfolder together. Do not overwrite conflicting files. No command migrates data automatically. Existing metadata and CSV filenames remain valid.

### Work by instrument ID

```powershell
python collector.py verify XNAS
python collector.py download XNAS --start 2025-01-01 --end 2025-12-31
python collector.py verify XNAS --year 2025
python benchmark.py XNAS
python benchmark.py XNAS --year 2025 --levels 2
```

On a fresh checkout, download before verifying. The collector creates directories as needed. Verify by ID checks every matching archive against its report and catalog contract. Benchmarks go in `data/etf/XNAS/benchmarks/` for XNAS. The optional `--year` on verify and benchmark selects files by the **start year in their names**, without slicing their contents. An ID selects immediate matching M1 files, including legacy `m1.csv` when no year is specified.

Assign each new instrument a unique path under `data/<category>/`. Use `data/futures/<root>/<month>` for individual futures contracts. Classification is explicit because IBKR also uses STK for ETFs. Add `data_dir` to private catalogs to use automatic paths. Both scripts accept `--catalog instruments.local.csv`. Explicit collector `--out` overrides and direct file paths remain supported.

## Download one day of Micro Nasdaq-100 data

```bash
python collector.py download MNQ_202703 --start 2026-12-18 --end 2026-12-18
python collector.py verify MNQ_202703
```

Inspect the three feed counts and flags in `data/futures/MNQ/202703/MNQ_202703_M1_2026-12-18_2026-12-18.report.json`. Verification checks the CSV checksum, schema, timestamps, order and row counts. Contract details are stored in the report. Check session coverage separately against the exchange calendar.

To collect Micro Gold, change the instrument ID and output directory.

```bash
python collector.py download MGC_202702 --start 2026-12-18 --end 2026-12-18
python collector.py verify MGC_202702
```

## Instruments and date ranges

- Add a unique ID to [instruments.csv](instruments.csv) or use `--catalog instruments.local.csv` for a private copy. Confirm `conid`, `exchange`, `sec_type` and `currency` with IBKR. The collector uses those fields for requests. The local labels are `root` and `month`. Leave `month` empty for instruments without expiry.
- Use one contract per expiry. There is no automatic rollover. Both dates are inclusive, completed UTC days. Requests include extended hours.
- Use `--feeds BID,ASK` for quotes only or `--feeds TRADES` for trades only. Coverage depends on the instrument and account permissions.
- Earlier Italian commands and options still work. The bundled catalog has moved from `strumenti.csv` to `instruments.csv`. Update any explicit references to that file.

## Offline import

```bash
python collector.py import MNQ_202703 --json file.json --start 2026-12-18 --end 2026-12-18
```

Offline imports use a separate `imports/<start>_<end>/` subfolder inside the instrument folder. An existing import directory is never overwritten. Pass its path to verify it. The JSON object must include `instrument` matching the catalog entry with numeric `conid`, and `data` with `source="Last"`, `chart_step=60` and equal-length arrays for `time`, `open`, `high`, `low`, `close` and `volume`. Supply ISO 8601 timestamps with a time zone. Last data leaves bid and ask empty.

## Output

File names include the catalog ID, timeframe and inclusive requested UTC dates. For example, `MNQ_202703_M1_2026-12-18_2026-12-21.csv` covers the requested interval even if the market closed over the weekend. Check the report for the first and last actual observation and gaps.

Use the same directory for the same instrument and feed selection. To add a month, request just that month. Each new range creates a CSV and a matching report. Earlier CSVs stay unchanged. A repeated range is verified and reused. An overlapping request produces a full file for the requested interval, so avoid concatenating overlapping files without removing duplicate timestamps.

`job.json` describes the latest accepted download request, including retries. It does not describe the entire archive. Each report records its own interval, instrument metadata and quality counts. Keep each CSV together with its report. The collector reads verified CSVs for overlapping intervals and requests only uncovered intervals with a one-day session buffer. It does not repair internal gaps automatically.

For folders with multiple datasets, verify a specific file. Legacy files with repeated contract metadata remain readable and are left in place. Rerunning a completed range also cleans up its temporary blocks.

```bash
python collector.py verify data/futures/MNQ/202703/MNQ_202703_M1_2026-12-18_2026-12-21.csv
```

| File or column | Contents |
|---|---|
| `<id>_M1_<start>_<end>.csv` | One row per observed minute in ascending order |
| `ts`, `time_utc` | Minute start as Unix seconds and ISO 8601 UTC |
| `trade_o` … `trade_c`, `volume` | Trade OHLC and reported volume |
| `bid_o` … `bid_c`, `ask_o` … `ask_c` | Separate quote bars without order book depth |
| `flags` in the report | Missing feeds or volume, inconsistent OHLC, crossed opening or closing quotes |
| `*.report.json` | Range, counts, gaps and CSV SHA-256 checksum |
| `job.json`, `blocks/` | Latest request and temporary responses for resuming |

Missing values stay blank. Zero volume is distinct from missing volume. Minutes with no observations are omitted. The report lists internal gaps and the time before and after the observed range. Bid and ask extremes can occur at different times.

## Troubleshooting and resuming

- If the connection fails, check the session and socket port. Use `--client 72` if client ID 71 is busy. For data errors check the IBKR message, permissions, contract and dates.
- The collector temporarily caches each successful feed per window. After CSV verification it removes covered blocks and the empty cache directory. Blocks outside the request remain available for interrupted jobs. An empty requested feed stops the job, including over holidays. A missing period-specific `.report.json` means the job is incomplete. Rerun the same command to resume. Older downloads can reuse their existing `blocchi/` cache.
- Completed folders are verified and reused. Choose a new folder to refresh cached data or change the contract or feeds. Never run two jobs in the same folder.
- Keep market data and personal settings out of version control. Git ignores `data/`, `.venv/` and `instruments.local.csv`.

See the IBKR documentation on [historical bars](https://www.interactivebrokers.com/docs/tws-api/doc/md/historical-bars), [data limitations](https://www.interactivebrokers.com/docs/tws-api/doc/md/market-data-limitations) and [expired futures](https://www.interactivebrokers.com/docs/tws-api/contracts/futures).

## Build timeframe snapshots

Run offline on verified collector files. Start with one year, inspect the CSV, then process all years by omitting `--year`.

```powershell
python timeframes.py XNAS --year 2025
python timeframes.py XNAS --year 2025 --frames M5 M15 H1
python timeframes.py XNAS
```

Set the shared list in [config/config.toml](config/config.toml). To change it locally, put a replacement list in `config/config.local.toml`. The command-line `--frames` option takes precedence. M1 is always included as the source.

```toml
timeframes = ["M5", "M15", "M30", "H1", "H4", "D1", "W1"]
```

The input can also be a collector CSV or folder with matching reports. Use `--catalog` for a private catalog. Each input is verified and produces its own output. The year filter selects output sources by start year in the filename.

**W1** uses the first through last scheduled sessions of the local Monday–Friday week. Holidays and early closes in the active calendar reduce expected minutes. Weekend rows retain the other frames and leave W1 blank. When a file begins midweek, the script checks nearby dated archives for the same instrument in the same folder, including those outside `--year`. Earlier observations in that week initialize the running aggregates without adding output rows. The JSON lists contributing archives and checksums. Missing history gives a partial week. Incompatible contracts, sources, feed selections or conflicting history rows stop the build. Rerun after adding earlier data.

Find the derived CSV and its JSON metadata in the adjacent `timeframes/` directory, for example `data/etf/XNAS/timeframes/`. Each name includes the source stem and a hash of the input identity and settings. Repeating the same run replaces its derived files. Original M1 archives stay unchanged.

### Reading shift zero

Each observed session minute retains the original M1 columns. The appended columns show the candle in progress **at the end of that minute**. Use Unix seconds `available_ts = ts + 60` to decide when the values can first be used. Never trade at the open of the same source row using its close. These snapshots cannot reconstruct updates within a minute.

| M1 start, local | First available | M5 interval start | M5_elapsed | M5_closed |
| --- | --- | --- | --- | --- |
| 09:03 | 09:04 | 09:00 | 4 | 0 |
| 09:04 | 09:05 | 09:00 | 5 | 1 |
| 09:05 | 09:06 | 09:05 | 1 | 0 |
| 09:06 | 09:07 | 09:05 | 2 | 0 |

For the 09:06 row, shift 1 normally comes from the 09:04 row. Locate the previous scheduled interval and take its last available snapshot once its `end_ts` has passed. If 09:04 is missing, pass the last observed snapshot of that interval to `lib.timeframes.closed_value(row, "M5", "bid_c", decision_ts)`. It checks the scheduled end and full coverage denominator before returning a value. Never silently substitute an older interval for an entirely missing one. The script stores only shift zero.

- `--session 09:00-17:30 --zone Europe/Rome` sets the default local window. Choose the appropriate session per market. Intraday intervals start at session open and stop at scheduled close. D1 spans that session. The last H1 on XNAS runs 17:00–17:30. Overnight windows are unsupported. See the session calendar below for exceptions.
- Each prefix includes UTC `start_ts` and exclusive `end_ts`, scheduled minutes `expected`, session minutes elapsed `elapsed`, rows `observed` and a `closed` flag for the scheduled last minute. An early end never retroactively changes an earlier snapshot.
- For each of `trade`, `bid` and `ask`, aggregate only usable M1 bars. The suffixes `o/h/l/c` give the first available open, running high, running low and latest available close. The suffix `n` counts usable source bars. Volume is summed separately with its own `volume_n`. Each source needs **strictly more than 50%** of scheduled M1 slots. Use `elapsed` for forming candles and `expected` at close. Below or at 50%, values stay blank and counts remain visible.
- For example, a missing ASK at 09:02 leaves four usable ASK bars in an otherwise complete M5. At 09:05, `M5_ask_n = 4`, `M5_observed = 5` and the aggregate remains available. A partial close can be stale. Use raw M1 quotes for fills. See the [coverage rules](docs/data-policy.md#timeframe-snapshots).

Each timeframe reads M1 directly. A closed M5 qualifies with 3/5 usable minutes. An M10 with 5/10 fails, yet an H1 containing those same five missing minutes qualifies with 55/60. To include M10, add it to the configured list or run `python timeframes.py XNAS --frames M5 M10 H1 D1 W1`.

### Session calendar and quality report

Rebuild existing snapshots with `python timeframes.py XNAS`. Schema 4 uses a new output hash and adds a quality report to each adjacent JSON. Previous CSVs remain intact.

The default XNAS window in Europe/Rome uses [XNAS.toml](config/calendars/XNAS.toml), a Xetra-based research schedule for 2022–2026. The catalog specifies SMART, so check the observed session exceptions against your IBKR archive. For a different instrument with the same standard window, add a file named after its ID under `config/calendars/`. For a custom session or zone, supply a matching calendar explicitly. Without a matching file the standard fixed window applies.

```powershell
python timeframes.py XNAS --year 2025
python timeframes.py XNAS --calendar config/calendars/XNAS.toml
python timeframes.py XNAS --calendar none
```

A scheduled 14:15 close produces a 14:00–14:15 H1 with 15 expected minutes. Eight valid M1 bars suffice. On a regular day the same H1 still expects 60 minutes even if the data stops at 14:15. Missing data can never change the schedule. The benchmark retains its own session rules.

- `calendar` records the file, checksum and years covered. Check `quality.sessions.years_without_calendar` before using new years.
- `quality.sessions` compares scheduled and observed minute histograms. Its `exceptions` list includes planned short sessions, gaps, crossed quotes and excluded observations inside the regular window. Times are local. The last M1 begins one minute before a complete session ends.
- `quality.frames.H1` and the other timeframe entries count completed intervals once, including missing intervals. They report shorter scheduled durations, missing final minutes, valid zero-volume candles, crossed endpoints and pending intervals.
- `quality.frames.H1.feeds.bid` and the corresponding trade, ask and volume entries report valid, invalid and partial counts, mean and minimum coverage, and the percentage of output rows with a usable forming value. See [metric definitions and schedule sources](docs/data-policy.md#session-calendar-and-quality).

## Precompute indicators

Run from the project root after creating the schema 4 timeframe files. The first command is only needed when those files are missing or outdated.

```powershell
python timeframes.py XNAS
python indicators.py XNAS
```

The second command verifies the archives and builds one chronological CSV plus a JSON manifest under `data/etf/XNAS/indicators/`. It processes all available years together. Use `--through-year 2024` to stop after files starting in 2024 while retaining earlier warm-up history. Match any custom `--session`, `--zone`, `--calendar`, `--catalog` or `--frames` options used for the snapshots. Overlapping inputs are rejected. Keep a single non-overlapping set of raw archives in the instrument directory.

Edit the period lists under `[indicators]` in `config/config.toml`, or override individual lists at the end of `config/config.local.toml`. Use distinct integer periods of at least two. An empty list disables that indicator.

```toml
[indicators]
sma = [14]
ema = [10, 14, 50]
rsi = [14]
rvol = [20]
rvol_tod = [20]
```

Run `python indicators.py XNAS` to build indicator schema 5 from existing schema 4 timeframe files. Earlier exports remain separate. The defaults produce 39 features per higher frame, 273 previews and 273 sparse finals in all. Including seven row links, three timestamps and one local time feature gives 557 columns. Allow several GB for multi-year exports. M1 supplies observations only.

See the [indicator catalog](docs/indicators.md) for formulas, MQL mappings and volume assumptions. Override `groups` under `[technical]` to select families, or use `groups = []` for the period lists alone. Local lists replace the corresponding defaults.

At 09:06 the preview uses the 09:06 M1 BID open and the history of completed higher candles. In this **indicator CSV**, `available_ts = ts`. The **timeframe CSV** still describes the end of each minute and has `available_ts = ts + 60`. Never join its full OHLC to a decision at the same minute's open. Execution at the quoted open is a simulation assumption.

- RSI is divided by 100. A flat initialized series maps to 0.5.
- SMA and EMA measure the signed price gap relative to its usual magnitude on that timeframe. The default scale uses the prior 30 finalized gaps for each average. One positive RMS maps to 0.75, zero to 0.5 and one negative RMS to 0.25.
- Warm-up, unavailable inputs and undefined scales produce blanks. Keep zero as a valid value. See [formulas and timing](docs/data-policy.md#indicator-snapshots).

### Compare indicator distributions

```powershell
python indicators.py XNAS --benchmark
python indicators.py XNAS --normalization fixed --benchmark
python indicators.py XNAS --correlate M5_ema_10 M5_ema_14
```

The optional second run uses the previous 1% scale and creates a separate CSV. Add `--through-year 2022` to both runs for a smaller first comparison. Set `method` and `window` under `[normalization]` for persistent defaults. The CLI overrides the method for one run.

The command writes raw distributions to `*.indicators.stats.json` beside each export, keeping one local year of numeric data in memory. Compare percentiles, standard deviation, missing share, concentration in [0.45, 0.55] and share outside [0.05, 0.95]. Previews count every decision row. Finals count linked candle transitions by publication year, excluding terminal manifest values. Repeat `--correlate LEFT RIGHT` for paired Pearson correlations on available previews. Each diagnostic run replaces that CSV's statistics file. Check warm-up differences before comparing samples. These statistics measure variation and redundancy, not predictive performance.

### Relative volume at the decision timestamp

The default dataset has 80 columns. Use the 35 unsuffixed indicator columns as candidate features. Resolve historical shifts through the links before sampling. The sparse final columns are storage for closed values. Never discard an entire row just because a feature is blank.

At 09:03, the 09:00 M5 uses volumes from 09:00, 09:01 and 09:02. The 09:03 volume first enters the calculation at 09:04. The CSV writer emits the decision row before processing the completed minute.

| Column | Reference for the running volume |
| --- | --- |
| `M5_rvol_20` | Mean total of the last 20 eligible completed M5 candles |
| `M5_rvol_tod_20` | Mean volume through the same offset of the last 20 eligible 09:00 M5 candles for this example |

Both use `volume / (volume + reference)`. A value of 0.5 means equal volume. RVOL starts at zero when its reference exists. RVOL-TOD is blank until a minute has elapsed. At 09:05, read `M5_rvol_tod_20_final` for the preceding M5 or use shift 1. This matters when sampling at five-minute boundaries.

A zero reference or insufficient history leaves the result blank. Short sessions can extend warm-up for later slots. The [data policy](docs/data-policy.md#indicator-snapshots) describes partial coverage and W1 matching.

### Retrieve a previous indicator value

Use `lookup` or `lookup_at` on the original chronological rows before filtering. The unsuffixed field is shift zero. Each `<frame>_prev_row` links to the previous candle's last observation, using zero-based data rows. The corresponding `_final` value appears only on the first observation of the next candle, after the close is known.

At 09:05, `M5_rsi_14` uses the new BID open. `M5_rsi_14_final` uses the final BID close of 09:00–09:05. At 09:06 the final column is blank and shift 1 still returns the same finalized RSI. A final candle ending exactly at the archive boundary is recorded under `terminal_closes` in the manifest, outside the decision rows.

```python
import csv
from lib.indicators import lookup, lookup_at

# Read a small prefix of the selected indicator CSV for inspection.
from itertools import islice
with open(csv_path, newline="", encoding="utf-8") as stream:
    rows = list(islice(csv.DictReader(stream), 100))
    # For simulation, select by decision time before reading the signal.
    at_open = lookup_at(rows, int(rows[99]["ts"]), "M5", "rsi_14")
    # For inspection, read the opening preview and the previous final value.
    current = lookup(rows, 99, "M5", "rsi_14")
    previous = lookup(rows, 99, "M5", "rsi_14", shift=1)
```

Rerunning with unchanged inputs and settings verifies and reuses the result. A changed input, period list or algorithm version generates a new file. The manifest records source checksums and the calculation settings. The command operates offline. Live tick processing and strategy execution are separate future steps.

## Offline M1 benchmark

Run inside the project environment. On Windows run `python setup_env.py` once after updating to install the time zone database. On other platforms without system time zone data, run `python -m pip install tzdata`. No Gateway session or upload is needed.

```powershell
python benchmark.py XNAS --year 2025
python benchmark.py XNAS --quantity 30 --fee 3
python benchmark.py XNAS MGC_202702
python benchmark.py MNQ_202703 --zone America/New_York --session 09:30-16:00 --step 10
```

Pass one or more catalog IDs, files or directories. A directory selects its immediate `*_M1_*.csv` children. Use the collector's UTC Unix seconds, ascending unique minutes, volume and bid/ask OHLC. Run `collector.py verify` separately to check the original checksum. Each CSV runs independently. Overlapping files are never pooled and positions do not carry into another file.

Open the HTML file in the adjacent `benchmarks/` folder or the directory selected with `--out`. A matching JSON contains the same results for further processing. The suffix depends on source content, settings and results so different experiments can coexist. Both outputs are ignored by Git.

### Reading the market tables

- Defaults use 09:00 inclusive to 17:30 exclusive in Europe/Rome. Set a single same-day session per market. All measurements and simulated fills use only this window. Local clock hours include partial hours. US overlap follows 09:30–16:00 America/New_York with DST, without a holiday calendar.
- Spreads use ask close minus bid close in price units and basis points of the closing midpoint. These are bar-based estimates because the quotes may update at different times. Missing, nonpositive, inconsistent or crossed quote bars are excluded. Reported volume includes zeros and excludes blanks, independently of quote availability. Percentiles use linear interpolation.
- Intraday volatility is the sample standard deviation of consecutive same-day one-minute midpoint log returns in percent. Daily volatility uses close-to-close log returns in percent. Neither is annualized. Open-to-close changes and overnight gaps use simple percentages. A gap compares the new opening midpoint to the previous closing midpoint. The report includes signed and absolute distributions, nonzero frequency and a count at or above 0.5% in magnitude.
- Daily measures require full minute coverage and valid endpoints. Incomplete sessions break daily comparisons. Whole missing dates are indistinguishable from closures. Weekends count as one transition. Corporate actions and contract changes are not adjusted by the script.

### Reading the baseline

- Every five minutes from session start, simulate an independent long at ask open and short at bid open. Change the interval with `--step`. Targets and stops are equally distant from the entry at 0.5%, 1%, 2%, 3% and 5%. Long exits use bid, short exits use ask. Spread is already reflected in these prices.
- Search from the entry minute onward, carrying across sessions. Orders are assumed inactive outside the selected window. An opening quote beyond a threshold fills at that opening quote. Otherwise assume a fill at the first touched threshold. When both levels are touched inside one bar and the open settles neither, the result is ambiguous.
- Continuity follows the selected policy below. Pending means neither threshold was reached by the end of the file. Inspect these counts before comparing win rates. Time to TP and SL uses elapsed wall-clock minutes including nights, with zero for an entry-bar hit.
- Win percentage is 100 × TP / (TP + SL). It measures first touches before fees. Mean net is average signed price movement times quantity less two per-order fees on resolved trials. Defaults are one unit and zero fees. The example with 30 units and a fee of 3 assumes 6 in total costs per round trip. Set the fee in quote currency. This is a scenario, not an automatic broker tariff. For futures convert quantity to total currency exposure per price point.
- Trials overlap and are statistically dependent. These results do not represent portfolio returns. There is no order book depth, slippage, short availability, financing or capital constraint model. Empty statistics display a dash in HTML and null in JSON.

### Missing minutes and short sessions

```powershell
python benchmark.py XNAS --policy resume
python benchmark.py XNAS --policy strict
python benchmark.py XNAS --policy bridge-invalid
```

- **bridge-invalid** (default) skips one isolated absent minute or a bounded one-sided quote outage as described below. No position opens on a skipped minute.
- **resume** skips only a single absent minute between valid quotes. Missing required exit data invalidates the trial.
- **strict** invalidates trials crossing missing minutes, unavailable exit bars or short sessions.

Both tolerant policies assume no barrier was hit in the skipped minute. This is an assumption, since a price could have touched a barrier and returned unseen. The next valid bar follows the usual execution rules. An open at or beyond a barrier settles the trade at that open. Otherwise a single touch settles at the threshold. If both thresholds are touched with the open inside the interval, the result is ambiguous. With neither touch the position stays open.

Longer gaps in timestamps and late session starts still invalidate carried trials. A short session carries to the next observed session at its scheduled opening minute under both tolerant policies. The simulation uses local dates without an exchange calendar or interpolation. Market statistics remain unchanged. Unresolved positions at file end remain pending.

The continuity table counts trials crossing isolated holes (bridged) and short sessions (early_carry). Counts can overlap. The post_gap_exits column replaces unconfirmed and counts resolved TP or SL on the first valid bar after a skipped minute. These outcomes are included in the win rate.

### Quote quality versus trade outcomes

All policies now use only positive, finite, uncrossed bid and ask opens for entry. High, low, close, volume and trade prices never decide whether to enter. The entry minute itself counts towards the exit search.

- Long positions use only bid open/high/low. Shorts use only ask open/high/low. An unusable opposite quote, a crossed spread during a position or a missing close can flag the market bar without stopping a trial. This assumes the required side remains reliable when the other side disagrees.
- A known opening fill takes priority even with missing extrema. If a valid high/low range stays inside both barriers, a missing open alone does not stop the search. If the range touches a barrier and the open is unknown, the fill cannot be priced. Partial or inconsistent extrema normally invalidate the trial, with the isolated exception below. An entirely absent side can be bridged under the default policy.
- The market tables retain the original two-sided checks. Top-level quality counts describe those checks. Use exit_quality for actual side-specific skipped bars and bridges. The continuity table separates invalid_gap (blocked session or minute transition) from invalid_exit (insufficient exit-side data). Their sum equals invalid. The with_anomaly count includes trials encountering a flagged observed quote. Its subset resolved_with_anomaly reached a priced TP or SL. These counters do not imply that the quote changed the outcome.

For comparisons with older reports, rerun all years under the same benchmark version. Even strict now evaluates exit data separately for each direction.

### Shorter horizons and exit diagnostics

```powershell
python benchmark.py XNAS --levels 0.5 0.75 1 1.5 2 --quantity 100 --fee 3 --fee-rate 0.0005
```

Levels are percentages, symmetric around the entry. They do not impose a time limit. The defaults remain available for historical comparisons. The example uses 100 units and charges the greater of 3 currency units and 0.05% of each order value, separately on entry and exit. It excludes other fees. Use the same command with `--policy resume` to disable partial-bar assumptions.

- **median_minutes** combines all resolved wins and losses in elapsed minutes. **same_day_pct** is the percentage of resolved trades closed on their local entry date.
- **bridge-invalid** can now continue through one partial or inconsistent exit bar between complete same-side bars exactly one minute apart in the same session. Every available positive finite OHLC observation must lie strictly inside the trade thresholds. An unseen touch remains possible. Known opening fills take priority. Consecutive damaged bars do not qualify. No prices are interpolated.
- **partial_trials** counts affected trials once per configuration. **resolved_partial** counts those that later resolve. **exit_issues** lists local timestamps, sides, raw OHLC, causes and impact across all tested levels. The HTML shows the top 20. Invalidations count exit failures, excluding session breaks. Assumed continuations count events and can exceed the number of trials.

### One-sided quote outages

Under `bridge-invalid`, an existing short can wait for up to five consecutive missing ASK minutes while BID continues. Longs use the reverse rule. This includes missing quotes at the scheduled session open. Set `--max-side-gap 10` to test a longer limit or `--max-side-gap 1` for a tighter comparison.

The extension requires consecutive M1 timestamps, a usable opposite open/high/low throughout and a usable exit-side bar returning in the same session. No new entries are made without both opening quotes. An outage above the limit, an unconfirmed return at file end or missing timestamps do not qualify for this extension. The original isolated intraday minute rule still applies independently.

The first returning bar is processed normally, including an opening fill beyond a threshold. No missing price is inferred from the opposite side. A touch during the outage can go unseen. Compare bridged and post_gap_exits with the tighter run. See exit_quality for skipped minutes by side.
