# Indicator catalog

The default configuration covers the input families in the [MQL tracers](https://github.com/fra27v/ai4finance/tree/e6c3db84d2c7c49d94bff29cbc7e547bd6d46498/Include). The Python implementation uses IBKR BID bars and reported trade volume. Differences in feeds, initialization, normalization and session boundaries can change numerical values. Retrain models on the new inputs.

Each higher timeframe has its own history. For example, `M5_percent_b_close_20` uses the latest 19 closed M5 candles and the current provisional M5 close. At 09:06 the provisional range includes completed observations from 09:05 and the 09:06 opening BID. The 09:06 high, low, close and volume become available after the decision. See the [timing and coverage policy](data-policy.md#indicator-snapshots).

## Period lists

Under `[indicators]`, the defaults are SMA14, EMA10/14/50, RSI14, RVOL20 and RVOL-TOD20. The MQL 10MA and 14MA functions used exponential averages. The adaptive RMS setting applies to SMA and EMA only. The shared `norm_time` field rounds local minutes since midnight divided by 1440 to the nearest 0.05.

## Technical groups

Each entry in `[technical].groups` enables the outputs below. Prefix each name with its frame and append `_final` for sparse finalized values. All outputs are bounded to [0, 1]. The typical price is (high + low + close) / 3.

| Group | Outputs | Calculation |
| --- | --- | --- |
| levels | open_14, high_14, low_14, close_14 | Position in the 14-bar high-low range including this bar |
| sar | psar_02_20 | Parabolic SAR seeded from two bars, step 0.02 and cap 0.20, transformed signed stop distance |
| sar_level | sar_close_15, sar_high_15, sar_low_15 | MQL SARLevel or PercSar, logistic position against the preceding 15 closed bars |
| percent_b | percent_b_close_20, percent_b_high_20, percent_b_low_20 | Bollinger %B on each separate series, mean ± two population standard deviations, clipped outside the bands and 0.5 for flat bands |
| demarker | demarker_13 | Positive high changes divided by positive high and negative low change magnitudes |
| cci | cci_12 | Logistic of typical-price CCI divided by 100 |
| stochastic | stoch_k_5_3_3, stoch_d_5_3_3 | Five-bar range, three-bar ratio of sums and three-bar signal mean |
| power | bears_13, bulls_13 | Signed low and high distances from EMA13 |
| rvi | rvi_10 | Ten-bar relative vigor with 1,2,2,1 smoothing |
| macd | macd_12_26_9, macd_signal_12_26_9 | EMA12 minus EMA26 and its nine-bar simple average |
| wpr | wpr_14 | Negative Williams %R divided by 100, equal to 1 minus close_14 |
| adx | adx_14, di_plus_14, di_minus_14 | EMA of directional movement ratios and EMA of directional strength |
| momentum | momentum_14 | Logistic of ten times the 14-bar fractional return |
| hurst | hurst_20 | Single-window MQL-style rescaled range on closes, log(range / (1.253314 × population SD)) / log(20) |
| atr | atr_14 | Mean true range over 14 changes relative to the preceding 200 ATRs, logistic transform. First possible value on bar 215 |
| mfi | mfi_14 | Positive share of directional typical-price money flow using IBKR trade volume in place of MQL tick volume |
| cmf | cmf_20 | Chaikin money flow mapped to the unit interval |
| obv | obv_20 | Signed 20-bar volume change in OBV divided by total volume and mapped to the unit interval |
| vwap | vwap_20 | Distance from rolling volume-weighted BID typical price with 1% scale. This is a bar proxy for trade VWAP |
| volume_osc | volume_osc_5_20 | Five-bar mean volume divided by the sum of five- and twenty-bar means |

See [technical_indicators.py](../lib/technical_indicators.py) for the signed double-log and logistic transforms used by SAR, power and MACD. Volume-dependent price features require usable BID history and volume for all contributing bars. Missing features can warm up independently. Select the columns needed by a model before filtering incomplete samples. In particular, requiring W1 ATR14 everywhere would discard over four years of initial observations.
