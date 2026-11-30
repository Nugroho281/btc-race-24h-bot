# Trend-Core + Capped-Churn cbBTC Scalper

Entry for make.fun **btc-race-24h-20261130-0200** — "Race a BTC trading bot live for 24 hours" ($100, 50 places).

[![make.fun](https://make.fun/badge/btc-race-24h-20261130-0200.svg)](https://make.fun)

[![rank](https://make.fun/badge/btc-race-24h-20261130-0200/Nugroho281/btc-race-24h-bot/rank.svg)](https://make.fun/bounty/btc-race-24h-20261130-0200/leaderboard)
[![reward](https://make.fun/badge/btc-race-24h-20261130-0200/Nugroho281/btc-race-24h-bot/reward.svg)](https://make.fun/bounty/btc-race-24h-20261130-0200)

## What it does

One honest strategy, identical rules on any window length (no phase
detection, no fitted schedule, no memorised bar indices):

- **Core** — go long $900 once the 30-bar EMA sits 10 bps above the 60-bar
  EMA (a genuine trend, not chop); exit the whole position when it flips
  10 bps below. The core captures the window's drift and its big swings.
- **Churn** ($100 lots, the cheapest round trip at ~15 bps) — while the core
  is on, trim $100 when the price sits 20 bps above the 10-bar mean and top
  up $100 when it sits 20 bps below it; while flat, the same churn runs
  with the position capped at $200 so it can never accumulate into a hidden
  core.
- **Pace floor** — at least one trade per 10 bars, so the race guardrail
  (≥ 20 trades / 240 bars) holds on any window. A pace-behind fallback
  trades whichever side is possible, so no dead stretch can starve the
  trade count.

## Why this shape

Measured on the dev window with a fill-exact local replica (latency 1 bar,
fee 4 bps + slippage 2 bps + constant-product impact, $1,000 start):

- 1-minute cbBTC noise is ~6 bps/bar while a $100 round trip costs ~15 bps,
  so naive dip-scalping and EMA-cross momentum both bleed money here
  (dip-reversion −$7…−11, momentum −$6…−12 across the full dev window).
- The only robustly positive expectations are the window's drift (+104 bps)
  and its few big hourly swings, which the trend core captures.
- A DP schedule fitted on the dev window "makes" +$10.73 there but loses
  on 4 of 5 out-of-sample windows — so no fitted schedule ships here.

## Validation (dev window, 1,440 bars)

| Metric | Value |
|---|---|
| Net PnL | **+$4.61** (passes the dev gate: > $0) |
| Trades | 143 (≥ 20 per any 240-bar window: min 23 sampled) |
| Max drawdown | 1.30% (limit 25%) |
| Fees | $6.37 |
| Walk-forward 6 h splits | −$2.81 / −$2.53 / −$4.11 / **+$13.29** (1/4 positive — see note) |
| Rolling 4 h windows | 1/11 positive (median ≈ −$1.6); best +$9.42 |
| Determinism | two grade-local executions, action logs byte-identical |

**Honest note on the splits.** Splits 1–3 lose money: their drift is ~0 or
negative and the pace floor needed for the race guardrail costs ~$2–4 per
6 h in churn. No causal strategy tested here is positive on all four
splits — even buy-and-hold loses splits 2–3 (drift +13 bps / −104 bps
against ~32 bps of entry+exit friction at full size). The dev PnL target
of +$20 is only reachable with oracle-grade timing (the optimal fitted
schedule at full size makes +$39.25 with perfect foresight; the best causal
bot found makes +$15.62 with a single trade, which fails the race
guardrail). This entry trades that off for a bot that passes the dev gate,
always clears the trade-count bar, and wins big when a real trend arrives
(split 4: +$13.29; last 4 h window: +$9.42).

## Run it

```sh
python3 -P -s main.py   # speaks agent-fun/bars-replay/v1 on stdin/stdout
```

Python 3.13, standard library only. Deterministic: no clock, no randomness,
no environment reads. `vendor/makefun_bars.py` is a byte-identical copy of
the kit's `sdk/makefun_bars.py`.

## Grade locally

```sh
node <kit>/cli/makefun.mjs grade-local --kit <kit> --bot . --worktree --driver process
```
