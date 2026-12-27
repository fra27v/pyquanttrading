# Market data policy

Keep every observed minute. Decide separately whether the available fields support a market statistic, a model prediction, a new entry or an exit. A missing input can prevent a new prediction while an existing position still reaches its stop.

Sections 1 and 2 describe the current [collector](../collector.py) and [benchmark](../benchmark.py). Section 3 covers the implemented timeframe and indicator snapshots. Section 4 describes future datasets. The indicator CSV contains no future outcomes or training labels.

## 1. Preserve and verify the source

- Use [instruments.csv](../instruments.csv) to locate the archive. Keep contracts, expiries and feed selections separate. Keep market data, derived datasets and personal settings out of Git.
- Preserve the original M1 CSV and its matching report together. Each report identifies the contract, requested range and CSV checksum. The folder's `job.json` describes only the latest accepted download request. Write derived data separately.
- Use `ts` (UTC minute start in seconds) for ordering and joins. The collector takes the union of observed TRADES, BID and ASK minutes. A blank is unknown. A reported volume of zero is a measurement. A minute absent from every feed has no row. Never insert synthetic prices or overwrite blanks with zero.
- Verify archives before use. A matching checksum confirms file integrity. Review coverage, gaps, missing feeds, inconsistent OHLC and crossed quotes separately. A verified file can still lack the inputs for a specific study.

```powershell
python collector.py verify XNAS
python benchmark.py XNAS --year 2025 --levels 2
```

The benchmark processes each CSV independently. The year filter selects the start year in its filename. Positions do not cross file boundaries. For future multi-file datasets, verify contract and feed identity first, collapse identical overlapping observations by instrument and timestamp, and stop on conflicting values. Never count an overlapping minute twice.

## 2. Current benchmark decisions

Use the configured local session and time zone. The default window is 09:00 inclusive to 17:30 exclusive in Europe/Rome. Session boundaries follow local time, including daylight saving changes. The benchmark has no exchange holiday calendar. The snapshot builder uses the separate schedule described in section 3. A wholly absent date cannot be classified from the CSV alone.

| Decision | Required observations | If unavailable |
| --- | --- | --- |
| Spread and midpoint | Valid positive BID and ASK OHLC with BID no higher than ASK for each corresponding field | Omit the quote from these statistics. Count valid volume independently. |
| Daily change and overnight gap | Full session minute count and valid two-sided first and last bars | Exclude the incomplete session and break comparisons across it. |
| Open LONG or SHORT | Positive finite BID and ASK opens with BID ≤ ASK | Skip entry. Never use later extrema, close, trades or volume to decide eligibility. |
| Manage LONG | BID open, high and low for normal processing | Apply the exit rules below. Missing ASK or TRADES alone does not block the exit. |
| Manage SHORT | ASK open, high and low for normal processing | Apply the same rules with sides reversed. |

### Price and continuity

Enter LONG at ASK and SHORT at BID. Evaluate exits from the entry minute onward. Use symmetric TP and SL distances from the entry price. Spread is already reflected in the two sides. Fees are separate.

1. A known exit-side open at or beyond a barrier settles at that open, including after an overnight gap. The realized gain or loss can differ from the nominal distance.
2. Otherwise a single touch fills at the barrier. If both barriers are touched and the open is inside, record `ambiguous`. With a missing open and a valid range strictly inside both levels, continue. A touched level with an unknown open cannot be priced.
3. Under the default `bridge-invalid` policy, apply the exceptions below. Process the first returning bar normally. Never infer a missing price from the other side. Continuation assumes no unseen touch and must remain visible in diagnostics.

| Disruption while a position is open | Default behavior |
| --- | --- |
| One missing intraday timestamp or one absent exit side between usable observations | Continue across the isolated minute. Longer intraday timestamp gaps invalidate the trial. |
| Consecutive absent exit-side opens, highs and lows | Allow up to five minutes by default, including at the scheduled open, with consecutive timestamps, usable opposite-side open/high/low throughout and a usable return in the same session. See `--max-side-gap`. |
| One damaged exit range | If immediately surrounded by complete same-side bars in the same session, continue only when all available positive finite OHLC observations lie strictly inside the barriers. A known opening fill still takes priority. |
| Early session end | Carry to the next observed session if its first timestamp is the scheduled open. A late start blocks the carried trial. Orders are inactive outside the window. |

Record blocked transitions as `invalid_gap` and insufficient exit data as `invalid_exit`. An otherwise unresolved trial at file end is `pending`. Only TP and SL enter the win-rate denominator. Review `with_anomaly`, `bridged`, `partial_trials`, `post_gap_exits` and `exit_quality` separately. A flagged quote alone does not determine the outcome. Compare with [stricter policies](../README.md#missing-minutes-and-short-sessions) to measure sensitivity.

**Example from XNAS.** Suppose 09:00–09:03 have usable BID only and both sides return at 09:04. No new position opens during the four minutes. An existing LONG can exit on BID at any of them. A carried SHORT can wait under the one-sided rule. If ASK opens beyond its stop at 09:04, use that opening ASK. Do not reconstruct the four missing ASK bars.

## 3. Timeframes and model decisions

### Timeframe snapshots

[timeframes.py](../timeframes.py) writes one shift-zero snapshot per observed in-session M1 row. Each snapshot becomes available at the end of the source minute. Use the [timestamp lookup example](../README.md#reading-shift-zero) to retrieve previous closed candles. No later row can complete an earlier snapshot.

Aggregate each timeframe directly from available M1 observations. Validate positive finite and internally consistent OHLC separately for TRADES, BID and ASK. Skip missing or malformed bars for that feed alone. Use the first usable open, maximum high, minimum low and last usable close. Sum available volumes independently, including zeros. A failed lower timeframe never removes M1 observations from a higher one. Never synthesize rows or substitute one feed for another.

Publish each source only when `2 * usable_M1_count > scheduled_M1_slots`. Apply this independently to TRADES, BID, ASK and volume. Count scheduled minutes even when no row exists. Never use the observed row count as the denominator. Preserve the running aggregate and counts when coverage fails so a later snapshot can recover.

- For shift zero, use `elapsed` through the completed M1. Future minutes cannot affect eligibility. For a closed candle, use `expected`, including any missing tail. At exactly 50% the source is unavailable.
- The flag `closed = 1` identifies an observed last scheduled minute. If that minute is absent, use `closed_value` on the last snapshot from the same interval once the decision time reaches `end_ts`. A snapshot valid at 2/2 during formation fails at 2/5 after closure. Entirely unobserved intervals remain missing.
- For example, two missing M1 bars leave 3/5 valid for M5. Five missing M1 bars in one M10 invalidate that M10, while 55/60 still qualifies for H1. On a regular XNAS schedule, D1 requires 256/510 and W1 requires 1,276/2,550. Truncated intervals use their scheduled duration.

A partial range may miss an extreme, the close may be stale and volume may be understated. Never use an aggregate to replace an executable M1 quote. The benchmark rules in section 2 still apply.

### Session calendar and quality

Derive expected minutes from the calendar known before the session. A missing tail alone cannot establish that the exchange closed early. Clip every interval to the scheduled end. For a 09:00–14:15 session this yields 15 minutes for the final H1, 75 for the final H4 and 315 for D1. Apply the same strict majority to each shortened duration. Scheduled holidays contribute zero minutes. W1 opens on the first trading day and ends at the last scheduled close of the Monday–Friday week. On a midweek file boundary include earlier M1 observations from verified neighboring archives, deduplicated by timestamp.

The [XNAS profile](../config/calendars/XNAS.toml) uses Xetra dates as a research assumption for the EUR SMART contract. The normal research window is 09:00–17:30 Europe/Rome. The following Deutsche Börse publications provide the calendar inputs.

| Year | Trading days | Year-end schedule |
| --- | --- | --- |
| 2022 | [Calendar](https://www.cashmarket.deutsche-boerse.com/resource/blob/2833162/2b3b8cd1230955e9b416c5ce6e3b5bf2/data/xetra-trading-calendar-2022.pdf) | [30 December](https://deutsche-boerse.com/resource/blob/3317552/ef392d7e63636f8cbb7bdb2093e8477e/data/Final-trading-session-2022.pdf) |
| 2023 | [Calendar](https://www.deutsche-boerse.com/resource/blob/3317408/4c8fbfbfeea62fd44600f6fe3f14f84e/data/xetra-trading-calendar-2023.pdf) | [29 December](https://www.cashmarket.deutsche-boerse.com/resource/blob/3735758/83ffe5ee9c0c2db8ed9337cf450871b4/data/Bekanntmachung%20zur%20Jahresschlussb%C3%B6rse%202023.pdf) |
| 2024 | [Calendar](https://www.cashmarket.deutsche-boerse.com/resource/blob/3559262/98ebe1fde231df56c9f116bc766533b2/data/xetra-trading-calendar-2024.pdf) | [30 December](https://www.cashmarket.deutsche-boerse.com/resource/blob/4064962/e053ab895d8def7014d5dc5d416963b6/data/Bekanntmachung%20zur%20Jahresschlussb%C3%B6rse%202024.pdf) |
| 2025 | [Calendar](https://www.cashmarket.deutsche-boerse.com/resource/blob/4064968/4079a2d5a9fec324905942b807b398ed/data/xetra-trading-calendar-2025.pdf) | [30 December](https://cashmarket.deutsche-boerse.com/resource/blob/4581502/1cc9337246b65e3e7ace96f6b88d861e/data/Bekanntmachung%20FWB%20zur%20Jahresschlussb%C3%B6rse%202025n.pdf) |
| 2026 | [Calendar](https://www.cashmarket.deutsche-boerse.com/resource/blob/4580826/3e974decb414d6769cc2bc8e601f6c9a/data/xetra-trading-calendar-2026.pdf) | [30 December](https://www.cashmarket.deutsche-boerse.com/resource/blob/5673884/504fb44d9e6b8a8601d2974ad8609067/data/Bekanntmachung%20zur%20Jahresschlussb%C3%B6rse%202026.pdf) |

For 2022–2025 the model includes the year-end Trade-at-Close window through 14:15. For 2026 the notice lists a 14:00 auction call and a subsequent window for specified index constituents. The profile uses 14:00 for XNAS pending comparison with the archive. January 1, 2027 is included for the final 2026 week. Add future calendars before processing later years. Rows outside the calendar but inside regular hours are counted as excluded and preserved in the raw archive. Inspect discrepancies before training.

Count completed intervals by scheduled end within the archive request, even when the last M1 or the entire interval is absent. A week ending outside the file is pending. A shortened interval has fewer scheduled minutes than its nominal frame, even on a normal day. A partial feed has at least one usable minute but fewer than expected and can be either valid or invalid. Coverage is the unweighted mean or minimum of per-interval ratios. Entirely absent intervals contribute zero. A valid volume sum of zero counts separately. Crossed opening and closing endpoints are counted separately for raw rows and for aggregates with both sides valid. Quote endpoints can come from different minutes. Snapshot usability is measured over emitted M1 rows, independent of the requirements of any future indicator.

### Indicator snapshots

[The indicator builder](../indicators.py) produces normalized higher-timeframe price and volume features at the current M1 open. The raw timeframe snapshots remain end-of-minute observations. Indicator rows use `available_ts = ts` under the assumption that the first BID is observed at the minute boundary. Check execution prices and latency separately.

1. Finalize the prior candle once at the transition. Use its last eligible aggregate BID close and the full scheduled denominator. Commit the raw state, including values needed during warm-up. Never feed an earlier preview or a normalized value into the recursion.
2. Use the current positive finite BID open as the provisional price. Count previously completed usable M1 bars in this interval plus that opening observation against elapsed slots. Neither the final quality nor the high, low, close or volume of this M1 can affect the decision. A missing BID open leaves the price preview blank without suppressing a previous final.
3. For each period N, SMA averages N prices and EMA starts at that same mean before applying weight `2/(N+1)`. RSI uses N changes and needs N+1 prices. Seed with the average gains and losses, then use Wilder smoothing with weight `1/N`.
4. Divide RSI by 100 and use 0.5 for a flat initialized series. For SMA and EMA let `d = price / average - 1`. Store `0.5 + 0.5*d/(scale + abs(d))`. The default scale is the square root of the mean of the last 30 squared finalized gaps for that frame, type and period. Compute a final with its closing price and previous scale before adding its gap. An incomplete or zero RMS gives a blank. With uninterrupted nonflat history the first SMA14 preview is on candle 44 and EMA50 on candle 80. The optional fixed scale is 0.01.
5. For [technical indicators](indicators.md), extend the known higher-frame BID range with the current opening BID. Use the opening BID as provisional close. Only completed M1 volume may enter the current total. Commit recursive state once per closed candle. No normalization uses full-archive extrema or annual diagnostics.

The [price calculations](../lib/price_indicators.py) and [volume calculations](../lib/volume_indicators.py) maintain separate histories. The [frame coordinator](../lib/indicators.py) reads only current opening quotes, scheduled boundaries and prior state in the opening phase. The dataset script writes that row before staging end-of-minute observations.

- RVOL uses the last N eligible completed candle totals. RVOL-TOD uses the last N eligible historical cumulative volumes at the same local candle start time and elapsed trading-minute count. For W1 this compares trading progress across prior weeks. Holidays can shift the matching weekday. Short sessions supply only offsets they reached.
- For either measure let V be the accumulated volume before the decision and B the reference mean. Publish `V / (V + B)` only if B is positive and all N references exist. At the start of the interval V is zero and the time-matched comparison is undefined. Retain observed zeros. A partial sum requires more than half of the completed slots and is used without extrapolation.
- Final values use the full scheduled denominator and the reference history preceding the candle. Insert its observations into history only after computing the final value. A valid partial path can supply earlier matched offsets even if its final total fails coverage. A missing BID does not invalidate available volume or vice versa.

Warm-up values stay blank. A missing or invalid completed price candle restarts price warm-up for that timeframe alone. Missing M1 slots inside a higher candle still follow the majority rule. Session breaks and scheduled holidays preserve state. With no calendar, weekday sessions are assumed for overnight continuity.

Keep the chronological CSV intact when using the zero-based links. The first row of each new candle carries the previous normalized values in sparse `_final` columns. Resolve shifts with `lookup` or `lookup_at` before sampling. The last M1 opening preview of a higher candle is never its finalized value.

### Proposed rules for model decisions

- Keep the time axis intact. Track validity by field and by feature. Do not drop a minute globally, compress time, interpolate across gaps or carry a stale value forward as a fresh observation.
- Declare each feature's source, timeframe, session alignment, lookback, warm-up and missing-data rule. By default require all inputs used by the calculation. A missing volume affects a volume feature independently of a BID price feature. A zero volume remains valid unless the formula is undefined, for example division by zero.
- Build higher timeframes from scheduled intervals within the selected session. Track expected and observed coverage per source. Use available aggregates by default. Document any stricter feature-specific coverage requirement and reproduce it in live use.
- At decision time use only observations available by then. At 09:05 the completed 09:00–09:05 M5 interval uses M1 bars starting at 09:00 through 09:04. Its final high, low and close are unavailable at 09:03. If a strategy uses a forming bar, reconstruct only its observed portion and apply the same update timing in research and live trading.
- Evaluate readiness per model using only its selected features. If any required input is unavailable, skip that prediction and any entry or level adjustment that depends on it. Keep monitoring existing stops and targets independently. Resume predictions once the required history is valid again. Never wait for unrelated indicators.

## 4. Proposed rules for training, validation and simulation

Sample candidate entries every five minutes by default for dataset generation. The current benchmark uses the same default sampling interval. Future strategy simulations and live decisions can run at every available decision point, subject to data resolution and readiness.

- Use the same feature definitions and readiness checks in training, validation, testing, simulation and live operation. Record skipped candidates by reason. Compare candidate models on coverage as well as performance.
- Keep future outcomes separate from inputs. For binary first-touch labels use TP and SL only. Retain ambiguous, invalid and pending outcomes for audit. Preserve flags on resolved trials that crossed gaps so results can be compared with and without those assumptions.
- Split chronologically. Exclude training examples whose outcomes depend on prices in the next partition. Apply the same boundary rule between validation and test. Fit normalization parameters on training data only and freeze them for evaluation. Overlapping positions are dependent observations.
- Record source checksums, instrument, session, feature definitions, policy settings, sampling interval, costs, split dates and code revision with each derived dataset. Keep enough information to reproduce exclusions and outcomes.

Before accepting the first enrichment implementation, check that changing future bars cannot alter earlier features, a missing ASK does not disable BID-only features, an incomplete M5 bar cannot leak its final values, and a skipped model prediction never suppresses a valid protective exit.
