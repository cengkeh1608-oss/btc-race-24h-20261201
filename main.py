"""Washout Swing — cbBTC dip-buy bot for the 24h BTC race (agent-fun/bars-replay/v1).

Strategy, from final-leaderboard research on earlier 24h races (winners ran one
patient round trip: buy the washout, ride the recovery, bank with a wide trail):

Entries (causal, closes only):
  A washout:  drawdown from the 240-bar peak <= -120 bps plus a bounce
              (two-uptick + SMA5 reclaim in an uptrend; two-uptick + SMA10
              reclaim in a downtrend) -> full-equity buy, impact-capped.
  B add:      drawdown <= -230 bps plus bounce while holding -> top up.
  C pullback: uptrend (close > SMA240) and deviation from SMA60 <= -35 bps
              plus bounce -> 60% buy.
  D moderate: deviation from SMA60 <= -70 bps plus bounce -> 60% buy.
Exits:
  - bank half at +150 bps over cost, full take-profit at +400 bps;
  - smoothed trailing stop: close <= peak(SMA10 since entry) * (1 - 160 bps),
    armed once the position has been +40 bps;
  - hard stop at -220 bps over cost; time stop after 1100 bars.
After an exit, a fresh washout is required before re-entry (drawdown must
recover above -70 bps first), with a longer cooldown after a losing exit.
Late-window entries are halved; a fallback guarantees at least one trade.

Deterministic: pure functions of the bars seen so far. No clock, no random,
no environment reads. Amounts are integer quote units throughout.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars as mb

SYMBOL = "CBBTC"
WINDOW_BARS = 1440          # 24h of 1-minute bars, per RULES
MIN_NOTIONAL = 1_000_000    # 1 USDC in quote units

SMA_N = 60
TREND_N = 240
PEAK_N = 240
D1 = 120                    # washout drawdown trigger (bps)
D2 = 230                    # add-on drawdown trigger (bps)
D3 = 35                     # uptrend pullback deviation trigger (bps)
D4 = 70                     # moderate dip deviation trigger (bps)
S1 = 1.0                    # washout entry size (fraction of equity)
S3 = 0.6
S4 = 0.6
TRAIL = 160                 # trailing stop distance (bps under SMA10 peak)
ARM = 40                    # trail arms once ret >= ARM bps
TP1 = 150                   # partial bank trigger (bps over cost)
BANK_FRAC = 0.5
TP = 400                    # full take-profit (bps over cost)
SL = 220                    # hard stop (bps under cost)
MAXHOLD = 1100              # bars
COOL = 25                   # cooldown after a winning exit (bars)
COOL_LOSS = 70              # cooldown after a losing exit (bars)
MAXCYCLES = 3
RESET_BPS = 70              # drawdown must recover above -RESET_BPS to re-arm
IMPACT_CAP = 20             # cap buy notional at this impact (bps vs depth)
NO_ENTRY_TAIL = 150         # no new entries in the last this-many bars
LATE_START = 0.78           # fraction of window where sizing halves
LATE_SCALE = 0.5
FB_FRAC = 0.87              # fallback entry point (fraction of window)
FB_SIZE = 0.5
SLIP_BUY = 200
SLIP_SELL = 250

closes = []
peak10 = None
entry_k = None
added = False
banked = False
armed = False
cycles = 0
cool_until = -1
was_holding = False
traded = False
dip_ready = True


def _mean(xs):
    return sum(xs) / len(xs)


def _impact_cap_notional(state):
    """Largest buy notional whose modelled impact stays within IMPACT_CAP bps
    against the latest close depth (M = 1 + a * sum(1/Di) over hops)."""
    depth = state.depth_at(SYMBOL)
    if not depth:
        return None
    prod = 1
    for d in depth:
        prod *= d
    total = 0
    for i in range(len(depth)):
        other = 1
        for j, d in enumerate(depth):
            if j != i:
                other *= d
        total += other
    # impact_bps(a) = a * 10000 * total / prod (quote_scale 6) <= IMPACT_CAP
    return IMPACT_CAP * prod // (10000 * total)


def on_batch(state, batch):
    global peak10, entry_k, added, banked, armed
    global cycles, cool_until, was_holding, traded, dip_ready

    k = state.seq - state.warmup_bars
    bar_here = any(b["symbol"] == SYMBOL for b in batch["bars"])
    c = state.close(SYMBOL)
    if c is None:
        return []
    if bar_here:
        closes.append(c)

    holding_obj = state.positions.get(SYMBOL)
    qty_now = holding_obj.qty if holding_obj else 0
    cost_basis = holding_obj.cost if holding_obj else 0
    holding = qty_now > 0
    sma10 = _mean(closes[-10:]) if len(closes) >= 10 else float(c)

    if holding and not was_holding:
        peak10 = sma10
        entry_k = k
        added = False
        banked = False
        armed = False
        traded = True
    if holding and (peak10 is None or sma10 > peak10):
        peak10 = sma10
    if not holding and was_holding:
        cycles += 1
        dip_ready = False
        peak10 = None
        entry_k = None
    was_holding = holding

    if state.warming_up or len(closes) < 20 or not bar_here:
        return []

    sma = _mean(closes[-SMA_N:])
    dev_bps = (c / sma - 1.0) * 10000.0
    peak240 = max(closes[-PEAK_N:])
    dd_bps = (c / peak240 - 1.0) * 10000.0
    if dd_bps > -RESET_BPS:
        dip_ready = True
    trend = _mean(closes[-TREND_N:]) if len(closes) >= 60 else None
    uptrend = trend is not None and c > trend
    uptick = len(closes) >= 3 and closes[-1] > closes[-2] and closes[-2] >= closes[-3]
    sma5_now = _mean(closes[-5:])
    sma5_prev = _mean(closes[-6:-1]) if len(closes) >= 6 else sma5_now
    cross5 = closes[-2] <= sma5_prev and c > sma5_now
    bounce = (uptick and cross5) if uptrend else (uptick and c > sma10)
    scale = LATE_SCALE if k >= LATE_START * WINDOW_BARS else 1.0

    def buy_order(frac):
        notional = int(frac * scale * state.equity)
        cap = _impact_cap_notional(state)
        if cap is not None and notional > cap:
            notional = cap
        if notional > state.cash:
            notional = state.cash
        if notional < MIN_NOTIONAL:
            return None
        return {"side": "buy", "symbol": SYMBOL,
                "notional_quote_units": notional, "max_slippage_bps": SLIP_BUY}

    def sell_order(q):
        return {"side": "sell", "symbol": SYMBOL,
                "qty": q, "max_slippage_bps": SLIP_SELL}

    if holding:
        pos_val = state.value(SYMBOL, qty_now, c)
        ret_bps = (pos_val / cost_basis - 1.0) * 10000.0 if cost_basis > 0 else 0.0
        held = k - (entry_k if entry_k is not None else k)
        if ret_bps >= ARM:
            armed = True
        if not banked and ret_bps >= TP1:
            q = int(qty_now * BANK_FRAC)
            if q > 0 and state.value(SYMBOL, q, c) >= MIN_NOTIONAL:
                banked = True
                return [sell_order(q)]
        exit_now = False
        if ret_bps <= -SL or ret_bps >= TP or held >= MAXHOLD:
            exit_now = True
        elif armed and peak10 is not None and c <= peak10 * (1.0 - TRAIL / 10000.0):
            exit_now = True
        if exit_now:
            cool_until = k + (COOL_LOSS if ret_bps < 0 else COOL)
            return [sell_order(qty_now)]
        if not added and dd_bps <= -D2 and bounce:
            o = buy_order(1.0 / max(scale, 0.01))
            if o is not None:
                added = True
                return [o]
        return []

    if k < cool_until or cycles >= MAXCYCLES:
        return []
    if k >= WINDOW_BARS - NO_ENTRY_TAIL and traded:
        return []
    if dip_ready and dd_bps <= -D1 and bounce:
        o = buy_order(S1)
        return [o] if o is not None else []
    if dip_ready and dev_bps <= -D4 and bounce:
        o = buy_order(S4)
        return [o] if o is not None else []
    if uptrend and dev_bps <= -D3 and bounce:
        o = buy_order(S3)
        return [o] if o is not None else []
    if not traded and k >= FB_FRAC * WINDOW_BARS:
        if uptrend or (dev_bps <= -25 and bounce):
            o = buy_order(FB_SIZE / max(scale, 0.01))
            return [o] if o is not None else []
        if k >= WINDOW_BARS - 60:
            o = buy_order(0.3 / max(scale, 0.01))
            return [o] if o is not None else []
    return []


if __name__ == "__main__":
    mb.run(on_batch)
