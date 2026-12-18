# Observed Order Flow Patterns (Research Notes)

## 1. The CVD Pattern (Bullish CVD Support Divergence)
- **Observation (2026-12-16):** When a low-float runner experiences a sharp price dip, yet **Cumulative Volume Delta (CVD)** remains mostly stable/flat rather than dumping proportionally, price tends to bounce off support and produce additional parabolic spikes.
- **Microstructure Interpretation:** Aggressive selling / stop-runs push price down through thin pockets, while passive limit buyers absorb supply at support without sustained net market-sell pressure breaking CVD.
- **Candidate Quantitative Definition (for Stage 1 Odds Testing):**
  - Rolling price pullback from recent N-bar high: `(close - rolling_high_N) / rolling_high_N <= -dip_threshold_pct`
  - Normalized CVD stability over the same window: `(cvd - cvd_at_high) / (rolling_mean_vol * N)` remains near `0` or positive (above a small negative tolerance).
  - Next step when ready: register a `cvd_pattern` state in `StateDetectorRegistry` and measure `long_win_rate_pct` and `avg_long_mfe_pct` in the Long/Short Odds Matrix.

## 2. At 15 (15-Minute OHLC Support Bounce in Skippy Tape)
- **Observation (2026-12-17):** One of the most stable intraday support zones is the **Open, High, Low, or Close** of **15-minute candles**. When Time & Sales is "skippy" enough—showing frequent **3%–4% fluctuations**—entering off a 15m OHLC support level carries strong statistical odds at a **1.25 R/R**.
- **Success Definition:** A bounce of **at least 4%–5%** off the 15m OHLC support level.
- **Tape / Microstructure Conditions to Track:**
  - Proximity to prior completed 15m candle `open`, `high`, `low`, or `close` levels.
  - "Skippiness" metric from `tbbo` ticks / `10s` bars: frequent `3%–4%` price swings and elevated spread/print jumpiness (e.g., rolling tick-to-tick or `10s` `range_pct` / swing frequency).
- **Next Steps:** Incorporate personal trade logs/examples when provided, and add 15m OHLC proximity + skippy-tape tagging to evaluate exact `1.25 R/R` (`4%–5%` target vs `~3.2%–4%` stop) win odds across cached runners.
- **Confirmed Chart Examples (from cached 6-venue ticks):**
  - `AUUD` (`2026-12-15`, ~`09:14–09:16 ET`): Dipped to `2.75` (`09:00` 15m low/close `2.75`/`2.77`) then `2.68`, while CVD held/climbed (`676k → 738k`, `09:14` `OF Score +36.21`) before ripping `2.68 → 3.40` (`+26.9%`).
  - `HUBC` (`2026-12-09`, ~`09:23–09:29 ET`): Pulled back in skippy tape (`10%–24%` 1m ranges) to `0.7254` / `0.80` near the `09:15` 15m close (`0.8258`), while CVD stayed positive and climbed (`+111k → +263k`) before bouncing `0.80 → 1.45` (`+81%`).

## 3. Consolidation Breakout, Box-Top Retest & Rising CVD Bounce
- **Observation (2026-12-17):** Stock consolidates in a tight range while **CVD begins uptrending** (often accompanied by `HMM: High-Speed Chop / Absorption`), breaks above the range, pulls back to **hold the top of the prior consolidation as support** with CVD staying elevated, and then launches another ~`10%+` bounce.
- **Confirmed Chart Example (`AUUD` `2026-12-15`, `11:07–12:14 ET`):**
  - **Consolidation (`11:07–11:50 ET`):** Box `1.92–2.06` (`1.94–2.05` core). From `11:46–11:51`, HMM shifted into `chop_absorption` while CVD climbed `653,125 → 687,270` (`OF Score +52.8` to `+86.0`) inside `1.98–2.06`.
  - **Breakout (`11:52–11:53 ET`):** `bull_tape_surge` pushed `2.06 → 2.16` (`CVD 743,889`).
  - **Retest & Hold (`11:56–12:01 ET`):** Pulled back to **`2.05`** (prior box top) while CVD stayed elevated (`712,759 → 720,227`) in `chop_absorption`.
  - **Bounce (`12:08–12:14 ET`):** Rallied **`2.05 → 2.30`** (**`+12.2%`**) as CVD climbed to `770,339`.
- **Candidate Quantitative Definition (for Stage 1 Odds Testing):**
  - Detect tight N-bar consolidation box `[box_low, box_high]` with rising CVD slope (`chop_absorption` / `consolidating`).
  - Trigger on breakout `close > box_high`, followed by pullback `low` within tolerance of `box_high` while `cvd` stays above pre-breakout levels (`> cvd_at_breakout - tol`), measuring forward `10%+` bounce odds.

### Failure Case & Cross-Pattern Invalidation Criteria (`AUUD` `10:05–10:45 ET`)
- **Observation (2026-12-17):** From `10:05–10:44 ET` on `AUUD` (`2026-12-15`), price consolidated sideways (`2.62–2.85`), **yet failed violently at `10:45 ET` (`2.70 → 2.17`, `-19.6%`)**.
- **What Separated This Failure from the `11:07–11:50 ET` Success:**
  1. **Slowly Leaking CVD Inside Sideways Box:** Although CVD looked broadly "sideways" on a full-day scale, it actually bled **`931,894 → 850,513` (`-81,381` net shares sold)** across `10:21–10:44 ET` (with consecutive negative Order Flow Scores `-60.87`, `-27.94`, `-66.02` right before breakdown).
  2. **No Tape-Speed / Absorption Shift:** The HMM state remained **`quiet_consolidation`** for all 40 minutes (`10:00–10:44`)—unlike `11:46–11:51`, where HMM shifted into **`chop_absorption`** with rising CVD *before* breaking out.
  3. **Tiny Red Candles & Volatility Compression Under SMA9:** From `10:37–10:44 ET`, candles shrank (`range_pct` down to `0.36%`–`0.37%`) into tiny red bars compressed directly beneath a declining **`SMA9`** (`2.7600 → 2.7322`), right before the `10:45` flush (`2.70 → 2.17`).
- **Cross-Pattern Failure Rule to Track (Applies to Patterns 1, 2 & 3):**
  - Beware consolidations or bounces where **CVD drifts slowly downward** (`negative CVD slope` over `10–30` bars) while price holds flat—that signals **stealth distribution**, not absorption.
  - Watch for **volatility contraction via tiny red candles pinned under `SMA9`** alongside `quiet_consolidation` as a bearish breakdown warning rather than a bullish coil.
  - Require either **rising/flat-to-positive CVD slope** AND/OR an active shift out of `quiet_consolidation` (into `chop_absorption` / positive `orderflow_score`) before treating consolidation or support holds as high-odds Longs.

## 4. Behavioral Hypothesis: `chop_absorption` as Hidden Short Covering (Afternoon / EOD Cover)
- **Observation (2026-12-17):** After a low-float runner is heavily shorted off its morning highs and cracks lower, later consolidations followed by breakouts (e.g., `AUUD` `2026-12-15` around `1:00 PM`–`2:30 PM ET`: `1.69–1.79` base at `13:15–14:15`, then breaking above `2.00` to `2.09` at `14:30–14:45` as CVD climbed `682,783 → 792,058`, and retesting `2.05` at `15:30` with CVD `820,451`; as well as the `11:07–12:14` `1.92–2.06 → 2.30` bounce) match a **short-cover human behavioral pattern**—morning shorts covering size into late-day / EOD liquidity.
- **Hypothesis on `HMM: High-Speed Chop / Absorption` (`chop_absorption`):**
  - When `chop_absorption` appears after a steep morning crack and base, it may frequently reflect **large short covers** (passive/iceberg or TWAP-style buying lifting offers without immediately spiking price until supply clears).
  - *Caveat:* Not guaranteed on every `chop_absorption` segment—must be validated statistically across many runners.
- **How to Test Edge in Stage 1/2:**
  - Compare `chop_absorption` forward Long win rates conditioned on **time-of-day** (midday/afternoon/EOD vs morning), **prior drawdown from intraday high** (heavily shorted & cracked runners), and **CVD slope / sweep imbalance**.
