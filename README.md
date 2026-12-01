# Washout Swing — BTC Race 24h Bot

A cbBTC dip-buy bot for the make.fun 24h BTC race (`agent-fun/bars-replay/v1`).

## Strategy

Final-leaderboard research on earlier 24h races showed the top of the board
dominated by one patient round trip: buy the intraday washout, ride the
recovery, bank with a wide trail. This bot implements that profile causally:

- **Washout entry** — drawdown from the 240-bar peak ≤ −120 bps with a bounce
  confirmation (two upticks plus a short-mean reclaim) → full-equity buy,
  capped so modelled price impact stays ≤ 20 bps.
- **Add-on** — a deeper washout (≤ −230 bps) with bounce tops the position up.
- **Pullback entries** — shallower dips (SMA60 deviation ≤ −35 bps in an
  uptrend, ≤ −70 bps otherwise) at 60% size.
- **Exits** — bank half at +150 bps over cost; full take-profit at +400 bps;
  smoothed trailing stop 160 bps under the SMA10 peak since entry (armed once
  the trade has been +40 bps); hard stop −220 bps; 1100-bar time stop.
- **Pacing** — after an exit, a fresh washout is required before re-entry
  (drawdown must recover above −70 bps), with a longer cooldown after losses;
  at most 3 cycles; late-window sizing halves; a fallback guarantees at least
  one trade for the guardrail.

## Determinism

Pure functions of the bars seen so far: no clock, no random, no environment
reads. Integer quote-unit accounting throughout; the vendored SDK shim
(`vendor/makefun_bars.py`) is the kit's byte-for-byte copy.

## Layout

- `main.py` — the bot (Python standard library only).
- `vendor/makefun_bars.py` — kit SDK shim, copied byte-for-byte.
