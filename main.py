"""Solmara BTC Scalp 4H v2: a dual-sleeve regime scalper for CBBTC/USDC
(agent-fun/bars-replay/v1).

The harness sends hello once, then one batch per minute bar, then done; the bot
answers every batch with exactly one reply (orders echoing the batch seq), and
every order decided on a bar fills at the next bar's open.

How v2 differs from v1 ("Solmara BTC Scalp 4H", dip-buy under a 3-bar EMA with
RSI <= 50, up to ten 100-USDC lots, +80 bps take-profit, no exits): v1's one
rule buys every dip, including dips inside a falling market, and holds every
lot until it recovers, so on the dev window it once sat fully invested in ten
underwater lots for a whole 240-bar block with zero trades. v2 keeps the
dip-buying core but rebuilds the rules around it:

* Reversion sleeve (R, up to nine 100-USDC lots): it buys a dip of at least
  4 bps under the 3-bar EMA only when the 14-bar RSI is at most 45 (v1 took
  50, which buys lukewarm dips that keep falling), and it refuses the buy
  while the close sits more than 30 bps under the 60-bar EMA unless the RSI
  is at most 30 -- no more catching a falling knife. Exits are the +80 bps
  take-profit and the rip exit (a lot at least 35 bps in profit is sold when
  the close rips 8 bps back above the dip EMA).
* Momentum sleeve (M, one 100-USDC lot): inside an uptrend (close above a
  rising 60-bar EMA) it buys the pullback to the 8-bar EMA -- the close at
  most 5 bps above it, RSI at most 50 -- and rides it to a +150 bps
  take-profit. One lot only, so it never crowds out the scalper.
* Quiet-block valve: when nothing has filled for 20 bars, the reversion dip
  relaxes to 3 bps and the RSI cap to 55, so the bot still finds the trades
  the 20-trade race guardrail needs in a dead market.

What the backtests rejected, and why it is off: stop-losses, trailing exits
and time exits all lost money on the dev window -- on 1-minute bars a dip
that is stopped out is usually a dip that reverts a few bars later, and a
trailing exit sells winners that would have reached the take-profit. The
volatility-adaptive thresholds thinned out trades in wild blocks without
paying for it. So the shipped bot holds its lots until the take-profit or
the rip exit, exactly like v1, but buys them with stricter, trend-aware
rules. Pure Python standard library, deterministic: the only state is the
EMAs, the RSI, the volatility read and the lot list, all computed from the
bars and fills the hello/batch messages carry; no clock, no environment, no
randomness.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"
USDC = 1_000_000  # micro-USDC per USDC
MIN_NOTIONAL = 100 * USDC
MAX_SLIPPAGE_BPS = 100

# --- tunables (the sweep in the build notes varies these; the values here are
# --- the chosen set) -----------------------------------------------------------
PARAMS = {
    # indicators
    "ema_fast": 8,          # momentum trigger EMA
    "ema_slow": 60,         # trend filter EMA
    "ema_dip": 3,           # dip reference EMA (reversion sleeve)
    "rsi_bars": 14,
    "donchian_bars": 20,    # breakout lookback (closes)
    "vol_bars": 30,         # realised-vol lookback (bars)
    # momentum sleeve
    "m_lot_usdc": 100,
    "m_max_lots": 1,
    "m_min_gap": 3,         # bars between momentum buys
    "m_tp_bps": 150,
    "m_stop_bps": 0,        # 0 = off (stops tested: they cut dips that revert)
    "m_age_bars": 0,        # 0 = off (time exits tested: they sell the recovery)
    "m_mode": 1,            # 0 = breakout (new 20-bar high / cross above EMA8),
                            # 1 = pullback to the fast EMA inside an uptrend
    "m_pullback_bps": 5,    # mode 1: buy when the close sits at most this far above EMA8
    "m_rsi_max": 50,
    "m_trend_span": 60,     # EMA span the momentum trend read uses
    "m_trend_bars": 10,     # slope lookback for that trend EMA
    # stale-profit exit (frees capital stuck in a slow grind: a lot held this
    # long that is at least this profitable is sold instead of waiting for TP)
    "stale_age_bars": 0,    # 0 = off (tested: it sells lots that would reach TP)
    "stale_profit_bps": 10,
    # reversion sleeve
    "r_lot_usdc": 100,
    "r_max_lots": 9,
    "r_dip_bps": 4,         # dip under EMA3 to buy
    "r_rsi_max": 45,
    "r_tp_bps": 80,
    "r_stop_bps": 0,        # 0 = off (see m_stop_bps)
    "r_age_bars": 0,        # 0 = off (see m_age_bars)
    "r_rip_bps": 8,         # rip above EMA3 that exits a profitable lot
    "r_rip_min_profit_bps": 35,
    "r_downtrend_block": 1, # 1 = refuse reversion buys in a strong downtrend
    # shared exits
    "trail_bps": 0,         # 0 = off (trailing tested: it sells winners too early)
    "trail_min_profit_bps": 15,
    "time_exit_min_profit_bps": 20,  # sell a stale lot only below this profit
    # volatility adaptation (0 = off; otherwise thresholds scale with vol)
    "vol_adapt": 0,         # 0 = off (tested: it thins out trades in wild blocks)
    "vol_ref_bps": 5.0,     # reference mean |1m move| the fixed thresholds assume
    "dip_min_bps": 4,       # adaptive dip floor
    "dip_max_bps": 16,      # adaptive dip cap
    "trail_min_bps": 20,    # adaptive trailing floor
    "trail_max_bps": 50,    # adaptive trailing cap
    # quiet-block valve (keeps the 20-trade guardrail reachable in dead markets)
    "quiet_bars": 20,       # no fill for this long -> relax the reversion dip
    "quiet_dip_bps": 3,
    "quiet_rsi_max": 55,
}


class Lot:
    """One buy: its filled quantity, fill price (raw price units), the highest
    close seen since the fill, its age in bars, and which sleeve bought it."""

    __slots__ = ("qty", "price", "peak", "age", "sleeve")

    def __init__(self, qty, price, sleeve):
        self.qty = qty
        self.price = price
        self.peak = price
        self.age = 0
        self.sleeve = sleeve

    def ret_bps(self, close):
        return (close - self.price) / self.price * 10000.0

    def giveback_bps(self, close):
        return (self.peak - close) / self.peak * 10000.0


class Bot:
    def __init__(self):
        p = PARAMS
        self.p = p
        self.ema_fast = None
        self.ema_slow = None
        self.ema_dip = None
        self.ema_trend = None
        self.trend_closes = []   # last m_trend_bars+1 trend-EMA values
        self.prev_close = None
        self.rsi_changes = []
        self.rsi_gain = None
        self.rsi_loss = None
        self.closes = []          # last donchian_bars closes
        self.rets = []            # last vol_bars 1-minute log returns (bps)
        self.lots = []
        self.pending_sells = {}   # client_id -> list of (lot, qty)
        self.n = 0
        self.bars_seen = 0
        self.last_fill_bar = -1  # -1 = no fill yet; the quiet valve only arms after a fill
        self.last_m_buy_bar = -10 ** 9
        self.exit_log = []  # (sleeve, reason, ret_bps) per exit decision; debug only

    def on_hello(self, state):
        pass

    def _ema_step(self, ema, span, close):
        if ema is None:
            return float(close)
        return ema + (2.0 / (span + 1)) * (close - ema)

    def rsi(self):
        if self.rsi_gain is None:
            return None
        total = self.rsi_gain + self.rsi_loss
        return 50.0 if total == 0 else 100.0 * self.rsi_gain / total

    def vol_bps(self):
        """Mean absolute 1-minute move over the vol window, in bps."""
        if not self.rets:
            return self.p["vol_ref_bps"]
        return sum(abs(r) for r in self.rets) / len(self.rets)

    def _push_bar(self, close):
        p = self.p
        self.ema_fast = self._ema_step(self.ema_fast, p["ema_fast"], close)
        self.ema_slow = self._ema_step(self.ema_slow, p["ema_slow"], close)
        self.ema_dip = self._ema_step(self.ema_dip, p["ema_dip"], close)
        self.ema_trend = self._ema_step(self.ema_trend, p["m_trend_span"], close)
        self.trend_closes.append(self.ema_trend)
        if len(self.trend_closes) > p["m_trend_bars"] + 1:
            self.trend_closes.pop(0)
        if self.prev_close is not None:
            change = close - self.prev_close
            if self.rsi_gain is None:
                self.rsi_changes.append(change)
                if len(self.rsi_changes) == p["rsi_bars"]:
                    self.rsi_gain = sum(c for c in self.rsi_changes if c > 0) / p["rsi_bars"]
                    self.rsi_loss = sum(-c for c in self.rsi_changes if c < 0) / p["rsi_bars"]
            else:
                self.rsi_gain = (self.rsi_gain * (p["rsi_bars"] - 1) + max(change, 0)) / p["rsi_bars"]
                self.rsi_loss = (self.rsi_loss * (p["rsi_bars"] - 1) + max(-change, 0)) / p["rsi_bars"]
            if self.prev_close > 0:
                self.rets.append(math.log(close / self.prev_close) * 10000.0)
                if len(self.rets) > p["vol_bars"]:
                    self.rets.pop(0)
        self.prev_close = close
        self.closes.append(close)
        if len(self.closes) > p["donchian_bars"]:
            self.closes.pop(0)
        for lot in self.lots:
            lot.age += 1
            if close > lot.peak:
                lot.peak = close

    def _reconcile_fills(self, batch):
        for fill in batch.get("fills", []):
            if fill.get("status") != "filled":
                self.pending_sells.pop(fill.get("client_id", ""), None)
                continue
            cid = fill.get("client_id", "")
            self.last_fill_bar = self.bars_seen
            if cid.startswith("b"):
                sleeve = "m" if cid.startswith("bm") else "r"
                self.lots.append(Lot(int(fill["qty"]), int(fill["price"]), sleeve))
            elif cid.startswith("s"):
                for lot, qty in self.pending_sells.pop(cid, []):
                    lot.qty -= qty
                self.lots = [lot for lot in self.lots if lot.qty > 0]

    def _sell_orders(self, state, close, exiting):
        """Sell orders for the exiting lots: a lot worth the minimum notional
        gets its own order; the rest are bundled into orders worth at least
        that much, or the whole position, which the rule exempts."""
        orders = []
        leftovers = []
        sold_qty = 0
        for lot in exiting:
            if state.value(SYMBOL, lot.qty, close) >= MIN_NOTIONAL:
                self.n += 1
                cid = "s%d" % self.n
                self.pending_sells[cid] = [(lot, lot.qty)]
                sold_qty += lot.qty
                orders.append({"side": "sell", "symbol": SYMBOL, "qty": lot.qty,
                               "max_slippage_bps": MAX_SLIPPAGE_BPS, "client_id": cid})
            else:
                leftovers.append(lot)
        if leftovers:
            leftovers.sort(key=lambda lot: lot.ret_bps(close))
            bundle = []
            bundle_qty = 0
            for lot in leftovers:
                bundle.append(lot)
                bundle_qty += lot.qty
                if state.value(SYMBOL, bundle_qty, close) >= MIN_NOTIONAL:
                    self.n += 1
                    cid = "s%d" % self.n
                    self.pending_sells[cid] = [(lot, lot.qty) for lot in bundle]
                    sold_qty += bundle_qty
                    orders.append({"side": "sell", "symbol": SYMBOL, "qty": bundle_qty,
                                   "max_slippage_bps": MAX_SLIPPAGE_BPS, "client_id": cid})
                    bundle = []
                    bundle_qty = 0
            if bundle:
                held_qty = sum(lot.qty for lot in self.lots if lot.qty > 0)
                if bundle_qty + sold_qty >= held_qty:
                    self.n += 1
                    cid = "s%d" % self.n
                    self.pending_sells[cid] = [(lot, lot.qty) for lot in bundle]
                    orders.append({"side": "sell", "symbol": SYMBOL, "qty": bundle_qty,
                                   "max_slippage_bps": MAX_SLIPPAGE_BPS, "client_id": cid})
        return orders

    def _thresholds(self):
        """Volatility-adapted dip and trailing thresholds (bps)."""
        p = self.p
        if not p["vol_adapt"]:
            return p["r_dip_bps"], p["trail_bps"]
        scale = self.vol_bps() / p["vol_ref_bps"]
        dip = p["r_dip_bps"] * scale
        dip = max(p["dip_min_bps"], min(p["dip_max_bps"], dip))
        trail = p["trail_bps"] * scale
        trail = max(p["trail_min_bps"], min(p["trail_max_bps"], trail))
        return dip, trail

    def on_batch(self, state, batch):
        p = self.p
        self._reconcile_fills(batch)
        bars = [b for b in batch["bars"] if b["symbol"] == SYMBOL]
        if not bars:
            return []
        bar = bars[-1]
        close = int(bar["c"])
        prev_close = self.prev_close
        prev_fast = self.ema_fast
        self._push_bar(close)
        self.bars_seen += 1
        if state.warming_up:
            return []
        rsi = self.rsi()
        if rsi is None or self.ema_slow is None:
            return []
        dip_bps, trail_bps = self._thresholds()

        live = [lot for lot in self.lots if lot.qty > 0]
        m_live = [lot for lot in live if lot.sleeve == "m"]
        r_live = [lot for lot in live if lot.sleeve == "r"]

        # --- Exits: take-profit, trailing give-back, hard stop, time exit,
        # --- and the reversion sleeve's rip exit. ---
        exiting = []
        for lot in live:
            ret = lot.ret_bps(close)
            if lot.sleeve == "m":
                tp, stop, age = p["m_tp_bps"], p["m_stop_bps"], p["m_age_bars"]
            else:
                tp, stop, age = p["r_tp_bps"], p["r_stop_bps"], p["r_age_bars"]
            reason = None
            if ret >= tp:
                reason = "tp"
            elif stop > 0 and ret <= -stop:
                reason = "stop"
            elif trail_bps > 0 and ret >= p["trail_min_profit_bps"] and lot.giveback_bps(close) >= trail_bps:
                reason = "trail"
            elif age > 0 and lot.age >= age and ret < p["time_exit_min_profit_bps"]:
                reason = "time"
            elif (p["stale_age_bars"] > 0 and lot.age >= p["stale_age_bars"]
                    and ret >= p["stale_profit_bps"]):
                reason = "stale"
            elif (lot.sleeve == "r" and ret >= p["r_rip_min_profit_bps"]
                    and close >= self.ema_dip * (1 + p["r_rip_bps"] / 10000.0)):
                reason = "rip"
            if reason is not None:
                exiting.append(lot)
                self.exit_log.append((lot.sleeve, reason, round(ret, 1)))
        orders = self._sell_orders(state, close, exiting)
        live = [lot for lot in self.lots if lot.qty > 0]
        m_live = [lot for lot in live if lot.sleeve == "m"]
        r_live = [lot for lot in live if lot.sleeve == "r"]

        # --- Momentum entry: in an uptrend, either a breakout (mode 0: close
        # --- back above the fast EMA or a new 20-bar high) or a pullback to
        # --- the fast EMA (mode 1), one lot at a time, a few bars apart.
        # --- cash_left tracks this reply's buys: a sell's proceeds land at the
        # --- next open and never fund a buy of the same reply. ---
        cash_left = state.cash
        trend_up = (close > self.ema_trend and len(self.trend_closes) > p["m_trend_bars"]
                    and self.ema_trend > self.trend_closes[0])
        crossed_up = (prev_close is not None and prev_fast is not None
                      and prev_close <= prev_fast and close > self.ema_fast)
        new_high = (len(self.closes) >= p["donchian_bars"]
                    and close >= max(self.closes[:-1]))
        above_fast_bps = (close - self.ema_fast) / self.ema_fast * 10000.0
        if p["m_mode"] == 1:
            m_signal = (trend_up and 0 <= above_fast_bps <= p["m_pullback_bps"]
                        and rsi <= p["m_rsi_max"])
        else:
            m_signal = trend_up and (crossed_up or new_high)
        if (m_signal and len(m_live) < p["m_max_lots"]
                and self.bars_seen - self.last_m_buy_bar >= p["m_min_gap"]
                and cash_left >= p["m_lot_usdc"] * USDC
                and state.weight_room(SYMBOL) >= p["m_lot_usdc"] * USDC):
            self.n += 1
            self.last_m_buy_bar = self.bars_seen
            cash_left -= p["m_lot_usdc"] * USDC
            orders.append({"side": "buy", "symbol": SYMBOL,
                           "notional_quote_units": p["m_lot_usdc"] * USDC,
                           "max_slippage_bps": MAX_SLIPPAGE_BPS,
                           "client_id": "bm%d" % self.n})

        # --- Reversion entry: a dip under the fast dip EMA with the RSI cool,
        # --- not into a strong downtrend, plus the quiet-block valve. ---
        gap_bps = (close - self.ema_dip) / self.ema_dip * 10000.0
        quiet = (self.last_fill_bar >= 0
                 and self.bars_seen - self.last_fill_bar >= p["quiet_bars"])
        dip_need = p["quiet_dip_bps"] if quiet else dip_bps
        rsi_need = p["quiet_rsi_max"] if quiet else p["r_rsi_max"]
        downtrend = close < self.ema_slow * (1 - 30 / 10000.0)
        if (gap_bps <= -dip_need and rsi <= rsi_need and len(r_live) < p["r_max_lots"]
                and (not p["r_downtrend_block"] or not downtrend or rsi <= 30)
                and cash_left >= p["r_lot_usdc"] * USDC
                and state.weight_room(SYMBOL) >= p["r_lot_usdc"] * USDC):
            self.n += 1
            cash_left -= p["r_lot_usdc"] * USDC
            orders.append({"side": "buy", "symbol": SYMBOL,
                           "notional_quote_units": p["r_lot_usdc"] * USDC,
                           "max_slippage_bps": MAX_SLIPPAGE_BPS,
                           "client_id": "br%d" % self.n})
        return orders


if __name__ == "__main__":
    bot = Bot()
    makefun_bars.run(bot.on_batch, on_hello=bot.on_hello)
