"""Trend-core + capped-churn cbBTC scalper for make.fun's btc-race-4h-20261129-1500.

One honest strategy, identical rules on any window length (no phase
detection, no fitted schedule, no memorised bar indices):

- CORE: go long $900 once the 30-bar EMA sits 10 bps above the 60-bar EMA
  (a genuine trend, not chop) and exit the whole position when it flips
  10 bps below. The core captures the window's drift and its big swings;
  it fires rarely (once on the 24 h dev window) and never chases chop.
- CHURN ($100 lots, the cheapest round trip at ~15 bps): while the core is
  on, trim $100 when the price sits 20 bps above the 10-bar mean and top
  up $100 when it sits 20 bps below it, keeping the position near the core
  size; while flat, the same churn runs with the position capped at $200 so
  it can never accumulate into a hidden core.
- PACE FLOOR: at least one trade per 10 bars, so the race guardrail (>= 20
  trades / 240 bars) holds on any window. A pace-behind fallback trades
  whichever side is possible, so no dead stretch can starve the count.

Why this shape (measured on the dev window with a fill-exact local replica,
validated against the kit's own grade-local on the buy-and-hold baseline):
1-minute cbBTC noise is ~6 bps/bar while a $100 round trip costs ~15 bps,
so naive dip-scalping and EMA-cross momentum both bleed money on this
data (dip-reversion -$7..-11, momentum -$6..-12 across the full dev
window). The only robustly positive expectations are the window's drift
and its few big hourly swings, which the trend core captures; the churn
exists only to clear the trade-count bar at minimum cost. A DP schedule
fitted on the dev window "makes" +$10.73 there but loses on 4 of 5
out-of-sample windows (fit H1 -> test H2: -$1.85; fit H2 -> test H1:
-$5.41), so no fitted schedule ships here.

Protocol: agent-fun/bars-replay/v1, spoken through the kit's Python shim
(vendor/makefun_bars.py, a byte-identical copy of sdk/makefun_bars.py).
Standard library only. Deterministic: no clock, no randomness, no
environment reads; every decision is a pure function of the bars seen.
"""
import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYM = "CBBTC"
MAX_SLIP_BPS = 100          # 1% past the close the order was decided on
QTY_SCALE = 8
PRICE_SCALE = 5
QUOTE_SCALE = 6

# --- tuned constants (swept on the dev window with the fill-exact replica) ---
CORE_USD = 900              # core size in USDC
CHURN_USD = 100             # churn lot in USDC (the minimum notional: cheapest RT)
FLAT_CAP_USD = 200          # max position while the core is off
CORE_FLOOR_USD = 700        # churn never trims the core below this
BAND_BPS = 20               # churn band around the 10-bar mean
PACE_BARS = 10              # pace floor: >= 1 trade per 10 bars
DEAD_BPS = 10               # trend deadband for core entry/exit
FAST_EMA = 30
SLOW_EMA = 60

CHURN_UNITS = CHURN_USD * 1_000_000
CORE_UNITS = CORE_USD * 1_000_000
FLAT_CAP_UNITS = FLAT_CAP_USD * 1_000_000
CORE_FLOOR_UNITS = CORE_FLOOR_USD * 1_000_000


class Tracker:
    """Close history + indicators, from protocol bars only."""

    def __init__(self):
        self.closes = []  # float USD closes, oldest first

    def push(self, bar):
        self.closes.append(int(bar["c"]) / 1e5)

    def sma(self, w):
        seg = self.closes[-w:]
        return sum(seg) / len(seg)

    def ema(self, period):
        k = 2.0 / (period + 1)
        e = self.closes[0]
        for c in self.closes[1:]:
            e = c * k + e * (1 - k)
        return e


TR = Tracker()
_trades = 0
_core_on = False
_last_churn = -10 ** 9


def _buy_order(state, notional_units):
    room = state.weight_room(SYM)
    amt = min(notional_units, state.cash, room)
    if amt < 100_000_000:
        return None
    return {"side": "buy", "symbol": SYM, "notional_quote_units": int(amt),
            "max_slippage_bps": MAX_SLIP_BPS}


def _sell_all(state):
    held = state.positions.get(SYM)
    if held is None or held.qty <= 0:
        return None
    return {"side": "sell", "symbol": SYM, "qty": int(held.qty),
            "max_slippage_bps": MAX_SLIP_BPS}


def _sell_qty(state, close, target_units):
    """Qty whose value at `close` is >= target (ceiling division, so integer
    truncation can never push a sell below the $100 minimum notional)."""
    qty = (target_units * 10 ** (QTY_SCALE + PRICE_SCALE)
           + close * 10 ** QUOTE_SCALE - 1) // (close * 10 ** QUOTE_SCALE)
    while state.value(SYM, int(qty)) < target_units:
        qty += 1
    return int(qty)


def _sell_churn(state, close):
    held = state.positions.get(SYM)
    if held is None:
        return None
    qty = _sell_qty(state, close, 101_000_000)
    if qty > held.qty:
        qty = int(held.qty)
    if qty <= 0:
        return None
    return {"side": "sell", "symbol": SYM, "qty": qty,
            "max_slippage_bps": MAX_SLIP_BPS}


def on_batch(state, batch):
    global _trades, _core_on, _last_churn
    for bar in batch["bars"]:
        if bar["symbol"] == SYM:
            TR.push(bar)
    for f in batch["fills"]:
        if f.get("status") == "filled" and not str(f.get("client_id", "")).startswith("_"):
            _trades += 1
    if state.warming_up:
        return []
    close = state.close(SYM)
    if close is None:
        return []
    price = close / 1e5
    n = len(TR.closes)
    held = state.positions.get(SYM)
    has_pos = held is not None and held.qty > 0
    pos_value = state.value(SYM, held.qty) if has_pos else 0

    # --- core exit: trend flipped ---
    if _core_on and has_pos and n >= SLOW_EMA + 2:
        fast = TR.ema(FAST_EMA)
        slow = TR.ema(SLOW_EMA)
        if (fast - slow) / slow * 1e4 < -DEAD_BPS:
            o = _sell_all(state)
            if o:
                _core_on = False
                return [o]
            return []

    # --- core entry: genuine uptrend ---
    if not _core_on and n >= SLOW_EMA + 2:
        fast = TR.ema(FAST_EMA)
        slow = TR.ema(SLOW_EMA)
        if (fast - slow) / slow * 1e4 > DEAD_BPS:
            amt = min(CORE_UNITS, state.cash)
            if amt >= 100_000_000:
                o = _buy_order(state, amt)
                if o:
                    _core_on = True
                    return [o]
            return []

    # --- churn (both modes) ---
    if n < 10 or state.seq - _last_churn < 3:
        return []
    m10 = TR.sma(10)
    dev_bps = (price - m10) / m10 * 1e4
    pace_behind = _trades < state.seq // PACE_BARS
    cap = CORE_UNITS + CHURN_UNITS if _core_on else FLAT_CAP_UNITS
    floor = CORE_FLOOR_UNITS if _core_on else 0
    can_sell = has_pos and pos_value - 101_000_000 >= floor and pos_value > CHURN_UNITS
    can_buy = state.cash >= CHURN_UNITS and pos_value + CHURN_UNITS <= cap
    # Direction: band signal first; the pace floor prefers the dev side; a
    # pace-behind fallback trades whichever side is possible, so the floor is
    # actually enforced (no dead stretch can starve the trade count).
    if dev_bps > BAND_BPS or (pace_behind and dev_bps > 0):
        if can_sell:
            o = _sell_churn(state, close)
            if o:
                _last_churn = state.seq
                return [o]
        if pace_behind and can_buy:
            o = _buy_order(state, CHURN_UNITS)
            if o:
                _last_churn = state.seq
                return [o]
    elif dev_bps < -BAND_BPS or (pace_behind and dev_bps < 0):
        if can_buy:
            o = _buy_order(state, CHURN_UNITS)
            if o:
                _last_churn = state.seq
                return [o]
        if pace_behind and can_sell:
            o = _sell_churn(state, close)
            if o:
                _last_churn = state.seq
                return [o]
    elif pace_behind:
        if can_sell:
            o = _sell_churn(state, close)
            if o:
                _last_churn = state.seq
                return [o]
        if can_buy:
            o = _buy_order(state, CHURN_UNITS)
            if o:
                _last_churn = state.seq
                return [o]
    return []


if __name__ == "__main__":
    makefun_bars.run(on_batch)
