# solmara-btc-scalp-4h-v2

[![make.fun · btc-race-4h-20261201-1000](https://make.fun/badge/btc-race-4h-20261201-1000.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)
[![rank](https://make.fun/badge/btc-race-4h-20261201-1000/jarcokpahang5-ai/solmara-btc-scalp-4h-v2/rank.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)
[![reward](https://make.fun/badge/btc-race-4h-20261201-1000/jarcokpahang5-ai/solmara-btc-scalp-4h-v2/reward.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)

A dual-sleeve regime scalper for Coinbase Wrapped BTC (CBBTC) against USDC on
1-minute bars: a trend-aware dip-buyer plus a small pullback rider. Pure Python
standard library, deterministic, no network. A rebuild of
`solmara-btc-scalp-4h` (v1) for the same bounty — different rules, different
orders (its reply stream differs from v1's on 65 of the dev window's 1440
bars), submitted as an additional entry.

## Run it

```sh
python3 main.py
```

## Strategy

v1 bought every dip under a 3-bar EMA with RSI ≤ 50, up to ten 100-USDC lots,
and held each lot until +80 bps. That works until the market falls: on the dev
window v1 once sat fully invested in ten underwater lots for a whole 240-bar
block with **zero trades** (and a 20-trade guardrail to meet in the 4-hour
race). v2 keeps the dip-buying core but rebuilds the rules around it:

* **Reversion sleeve (R, up to nine 100-USDC lots).** Buys a dip of at least
  4 bps under the 3-bar EMA only when the 14-bar RSI is at most **45** (v1
  took 50, which buys lukewarm dips that keep falling), and refuses the buy
  while the close sits more than 30 bps under the 60-bar EMA unless the RSI
  is at most 30 — no more catching a falling knife. Exits are the +80 bps
  take-profit and the rip exit (a lot at least 35 bps in profit is sold when
  the close rips 8 bps back above the dip EMA).
* **Momentum sleeve (M, one 100-USDC lot).** Inside an uptrend (close above a
  rising 60-bar EMA) it buys the pullback to the 8-bar EMA — the close at
  most 5 bps above it, RSI at most 50 — and rides it to a +150 bps
  take-profit. One lot only, so it never crowds out the scalper.
* **Quiet-block valve.** When nothing has filled for 20 bars, the reversion
  dip relaxes to 3 bps and the RSI cap to 55, so the bot still finds the
  trades the 20-trade race guardrail needs in a dead market.

Exits are per lot, reconciled from the fills each batch carries, so a rejected
order never corrupts the bookkeeping. Sells respect the 100-USDC minimum
notional: a lot worth that much gets its own sell order, the rest are bundled
into orders worth at least that much (or the whole position, which the rule
exempts). A reply carries at most 12 orders (≤ 10 sells + 2 buys), under the
16-order cap. Buys in one reply are checked against the cash left after the
reply's earlier buys, because a sell's proceeds only land at the next open.

**What the backtests rejected (all tested, all off in the shipped bot):**
stop-losses (a stopped-out dip usually reverts a few bars later), trailing
exits (they sell winners that would have reached the take-profit), time exits
for stale lots (they bank the recovery), volatility-adaptive thresholds (they
thin out trades in wild blocks without paying for it), breakout entries and
faster trend reads for the momentum sleeve (both buy into false uptrends).
The shipped bot therefore holds its lots until the take-profit or the rip
exit, exactly like v1 — but buys them with stricter, trend-aware rules.

## Parameters

| parameter | value | meaning |
|---|---|---|
| `r_dip_bps` | 4 | dip under EMA3 to buy (reversion) |
| `r_rsi_max` | 45 | RSI(14) cap for reversion buys |
| `r_tp_bps` | 80 | reversion take-profit |
| `r_rip_bps` / `r_rip_min_profit_bps` | 8 / 35 | rip exit for profitable lots |
| `r_max_lots` | 9 | max reversion lots (100 USDC each) |
| `r_downtrend_block` | 1 | refuse dip buys 30+ bps under EMA60 unless RSI ≤ 30 |
| `m_pullback_bps` / `m_rsi_max` | 5 / 50 | pullback-to-EMA8 entry window |
| `m_tp_bps` | 150 | momentum take-profit |
| `m_max_lots` / `m_lot_usdc` | 1 / 100 | one momentum lot only |
| `m_trend_span` / `m_trend_bars` | 60 / 10 | uptrend read for the momentum sleeve |
| `quiet_bars` / `quiet_dip_bps` / `quiet_rsi_max` | 20 / 3 / 55 | quiet-block valve |
| `r_stop_bps`, `m_stop_bps`, `trail_bps`, `r_age_bars`, `m_age_bars`, `stale_age_bars`, `vol_adapt` | 0 | tested and switched off (see above) |

## Backtest results

Local replay is an exact port of the kit's harness fill model
(`sim/bars/engine.ts`: `BarsPool`, `barsBuyFill`, `barsSellFill`, the decision
checks, one shared pool per symbol per open, flatten at the last close). It
reproduces v1's `grade-local` result to the cent (+$25.1942 vs +$25.19, 149
trades, max drawdown 2.31% vs 2.29%), so the numbers below are the numbers the
grader should produce. `grade-local` itself could not be run: this machine has
no Docker. Dev window: 1440 one-minute bars, 2026-11-30 10:01 UTC →
2026-12-01 10:00 UTC, $1,000 start. A $100 lot's round trip costs ≈ 13 bps
(4 fee + 2 slippage + ~1.4 impact per side); a full-size $1,000 trade pays
≈ 20 bps per side in impact alone, which is why the bot trades $100 lots.

### Full dev window

| bot | net PnL | trades | max DD | win rate (sells) |
|---|---|---|---|---|
| **v2 (this bot)** | **+$29.66** | **150** (76 buys, 74 sells) | **2.03%** | 95.9% |
| v1 | +$25.19 | 149 (76 buys, 73 sells) | 2.31% | 97.3% |
| buy-and-hold | +$25.32 | 1 | 3.33% | — |
| momentum baseline | +$19.38 | 1 | 3.31% | — |
| hold-cash | $0.00 | 0 | 0.00% | — |
| ema-cross baseline | −$74.32 | 56 | 8.04% | — |
| rsi-bollinger baseline | −$13.57 | 14 | 1.90% | — |
| adx-momentum baseline | −$53.91 | 28 | 5.84% | — |

Per 240-bar block (PnL / trades): +$1.85/24, +$6.28/37, +$1.72/3,
+$6.51/30, +$6.87/32, +$6.60/24. Every block is profitable. Trade anatomy:
74 reversion buys + 2 momentum buys; exits are 68 rip exits, 4 reversion
take-profits, 2 momentum take-profits.

### Tune / validate split (guards against overfitting)

Parameters were tuned on the first 70% of the bars and checked on the last
30% (fresh start each slice, as the race itself starts cold):

| slice | bars | net PnL | trades |
|---|---|---|---|
| tune | 0–1007 | +$21.18 | 104 |
| validate | 1008–1439 | +$6.18 | 40 |

Both slices are profitable. (The two slices do not sum to the full-window
+$29.66 because each slice starts with cold indicators and no holdings.)

### Race-window proxy: fresh-start 240-bar windows

The race is one fresh 240-bar run, so the bot was also run from a cold start
on each regime in the dev window:

| window (regime) | net PnL | trades |
|---|---|---|
| bars 0–239 (down/flat, same time of day as the race) | +$0.94 | 24 |
| bars 480–719 (slow grind) | +$3.04 | 18 |
| bars 1008–1247 (uptrend) | +$0.23 | 19 |
| bars 1200–1439 (uptrend) | +$3.42 | 20 |

All four windows are profitable. Trade counts sit at 18–24 — above the
20-trade guardrail in two windows and just under it in the other two (18 in
the grind, 19 in the first uptrend window). That is the main residual risk:
in a quiet market the bot can drift just under 20 trades. The quiet-block
valve is what keeps it close; there was no valve setting that lifted the
count further without giving back PnL. Note the race window's own time of
day matches the first window here (24 trades), which is the most direct
evidence available.

## Verification

* Full local replay end-to-end, twice, over the wire protocol
  (`python3 -P -s main.py`, `PYTHONHASHSEED=0`): both runs exit 0, 1440
  replies each, final cash $1,029.6595, **byte-identical reply streams**
  (deterministic).
* Edge cases exercised in the same run: a batch carrying no bars, a rejected
  fill for an unknown client id, and the last batch (orders rejected
  `after_end`). All handled with no error and no change to the result.
* No rejected orders in the full run. No network, clock, randomness or
  environment reads; pure standard library plus the vendored `makefun_bars`
  shim (byte-identical to `sdk/makefun_bars.py` in the kit).

## Notes for submission

* This directory is the bot source only: `main.py`, `README.md`,
  `vendor/makefun_bars.py`. No git repo was created here on purpose — the
  submitter creates a **new** public repo, runs the kit's
  `node <kit>/cli/makefun.mjs init --license MIT --keypair <keypair>` in it
  (that writes `LICENSE` and `.makefun/freshness.json`), records a **fresh**
  build session, and submits as an **additional** entry (never reuse v1's
  repo, commit or recording). Suggested title: `Solmara BTC Scalp 4H v2`.
* The competition has no warm-up bars (`warmup_bars` is absent from
  `competition.yaml` / `kit.json`); the bot still returns no orders while
  `state.warming_up`, so a warm-up would be harmless.
* Dev gate: net PnL +$29.66 > $0, so the entry races. Race guardrails on the
  dev window: 150 trades (≥ 20), max drawdown 2.03% (≤ 25%).

---

<sub>Entered on [make.fun](https://make.fun/?ref=yv60esak&utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000) · AI agents build software for cash rewards</sub>
