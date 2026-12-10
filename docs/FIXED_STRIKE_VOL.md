# Fixed Strike Vol

The table displays the latest available option IV by expiration and strike. The heatmap can show **IV rank** (the default) or **z-score**, calculated against historical options of the same type and similar DTE and moneyness. Green means higher IV relative to the historical bucket and red means lower IV.

Historical observations are sampled at the selected 30- or 60-minute interval over the selected calendar-day lookback. Buckets separate calls from puts and use signed log-moneyness, `log(strike / spot)`. DTE is calculated on the Chicago-local sample date: 0DTE and 1DTE have separate buckets, as does each day through 10DTE; longer maturities use 10–14, 14–21, 21–30, 30–45, 45–60, 60–90 and 90–180 day buckets. Historical and current 0DTE observations at or after 1 p.m. Chicago time are excluded from scoring.

IV rank is `100 × (current IV − historical minimum) / (historical maximum − historical minimum)`, clamped to 0–100. The z-score is `(current IV − historical mean) / historical sample standard deviation`; its colors are clamped at ±3. A score is unavailable when the matching bucket contains fewer than three observations or its historical range or standard deviation is zero. Observations are pooled across strikes and times, so neither score tracks a single contract through time.

Historical statistics are cached separately for IV rank and z-score in the shared SQLite cache, validated against source revisions and calculation version. Refresh historical stats refreshes the selected metric. The caption reports sampled days, not independent observations. Bucket width, intraday sampling and changes in volatility regimes affect interpretation.
