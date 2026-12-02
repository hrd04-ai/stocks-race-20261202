"""Breakout-ride bot for the make.fun tokenized-stock race (bars-replay/v1).

Strategy, in one paragraph: for each of the four xStocks, wait for a slow
trend (close above its 240-bar EMA) and a fresh 220-bar high, then ride the
move with a split entry (half now, half once the ride is +40 bps in profit),
bank a fifth of the position at each of five profit rungs, and let a
volatility-scaled trailing stop (or a 200 bps hard stop) end the ride. A
late-window activity floor adds small dip-scalps on the two volatile names
only if the filled-order count is still short of the race guardrail.

Deterministic by construction: no clock, no environment, no randomness;
the same bars always produce the same orders.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

# --- strategy constants -------------------------------------------------------
BREAKOUT_BARS = 220          # Donchian lookback for a fresh high
TREND_EMA = 240              # slow trend filter
FAST_EMA = 20                # scalp reference line
VOL_BARS = 60                # realised-vol window (1m returns)
WEIGHTS = {"NVDAX": 0.30, "TSLAX": 0.30, "QQQX": 0.20, "SPYX": 0.20}
DEFAULT_WEIGHT = 0.25
SECOND_HALF_GAIN_BPS = 40.0  # add the second entry tranche once winning
LADDER_BPS = (40.0, 90.0, 150.0, 240.0, 360.0)   # bank 1/5 at each rung
LADDER_FRACTION_DEN = 5
TRAIL_MULT = 12.0            # trailing stop = max(TRAIL_MIN, TRAIL_MULT * vol)
TRAIL_MIN_BPS = 80.0
HARD_STOP_BPS = 200.0
COOLDOWN_BARS = 30           # per-symbol pause after a full exit
MAX_SLIPPAGE_BPS = 350
MAX_IMPACT_BPS = 60          # skip a buy whose own impact exceeds this
WINDOW_BARS = 1440           # both windows are 1,440 one-minute bars
NO_NEW_ENTRY_AFTER = 1350    # scored-bar index; exits still run
# activity floor (guardrail insurance, only fires if fills are scarce)
FLOOR_FROM_BAR = 1000
FLOOR_MIN_FILLS = 14
SCALP_SYMBOLS = ("NVDAX", "TSLAX")
SCALP_FRACTION = 0.06        # of starting capital per scalp
SCALP_DIP_SIGMA = 3.0        # dip below FAST_EMA, in units of 1m vol
SCALP_TAKE_BPS = 45.0
SCALP_STOP_BPS = 70.0
SCALP_MAX_BARS = 25
SCALP_COOLDOWN = 10


class SymbolBook:
    """Per-symbol rolling state: closes, EMAs, vol, and ride bookkeeping."""

    __slots__ = ("closes", "returns", "ema_trend", "ema_fast", "bars_seen",
                 "peak_close", "stage", "second_half", "last_exit_bar",
                 "mode", "scalp_entry_bar", "scalp_last_exit_bar")

    def __init__(self):
        self.closes = []
        self.returns = []
        self.ema_trend = None
        self.ema_fast = None
        self.bars_seen = 0
        self.peak_close = 0
        self.stage = 0
        self.second_half = False
        self.last_exit_bar = -10 ** 9
        self.mode = None            # None | "core" | "scalp"
        self.scalp_entry_bar = -1
        self.scalp_last_exit_bar = -10 ** 9

    def ingest(self, close):
        if self.closes:
            prev = self.closes[-1]
            if prev > 0:
                self.returns.append(close / prev - 1.0)
                if len(self.returns) > VOL_BARS:
                    self.returns.pop(0)
        self.closes.append(close)
        if len(self.closes) > BREAKOUT_BARS + 80:
            self.closes.pop(0)
        k_trend = 2.0 / (TREND_EMA + 1)
        k_fast = 2.0 / (FAST_EMA + 1)
        self.ema_trend = close if self.ema_trend is None else close * k_trend + self.ema_trend * (1 - k_trend)
        self.ema_fast = close if self.ema_fast is None else close * k_fast + self.ema_fast * (1 - k_fast)
        self.bars_seen += 1

    def vol_bps(self):
        n = len(self.returns)
        if n < 5:
            return 0.0
        mean = sum(self.returns) / n
        var = sum((r - mean) ** 2 for r in self.returns) / n
        return var ** 0.5 * 10000.0

    def breakout_high(self):
        """Highest close of the BREAKOUT_BARS bars before the latest one."""
        if len(self.closes) <= BREAKOUT_BARS:
            return None
        return max(self.closes[-BREAKOUT_BARS - 1:-1])


class Bot:
    def __init__(self, state):
        self.books = {name: SymbolBook() for name in state.symbols}
        self.capital = int(state.hello["capital"]["quote_units"])
        fees = state.hello.get("fees") or {}
        self.min_notional = int(fees.get("min_notional_quote_units") or 0)
        caps = state.hello.get("caps") or {}
        self.max_orders = int(caps.get("max_orders_per_bar") or 16)
        self.fills = 0

    # -- helpers ---------------------------------------------------------------
    def slice_units(self, symbol):
        weight = WEIGHTS.get(symbol, DEFAULT_WEIGHT)
        return int(self.capital * weight)

    def gain_bps(self, state, symbol, holding):
        if holding.cost <= 0:
            return 0.0
        value = state.value(symbol, holding.qty)
        return (value / holding.cost - 1.0) * 10000.0

    def sell_order(self, state, symbol, qty):
        holding = state.positions[symbol]
        if qty >= holding.qty or state.value(symbol, qty) < self.min_notional:
            qty = holding.qty
        return {"side": "sell", "symbol": symbol, "qty": qty,
                "max_slippage_bps": MAX_SLIPPAGE_BPS}

    def buy_order(self, state, symbol, amount, cash_left):
        amount = min(amount, state.weight_room(symbol), cash_left)
        if amount < max(self.min_notional, 1):
            return None, cash_left
        # Skip buys whose own price impact would eat the edge: on a thin
        # pool the modelled fill can cost more than the move we are chasing.
        impact = state.impact_bps(symbol, amount)
        if impact is not None and impact > MAX_IMPACT_BPS:
            return None, cash_left
        order = {"side": "buy", "symbol": symbol,
                 "notional_quote_units": amount,
                 "max_slippage_bps": MAX_SLIPPAGE_BPS}
        return order, cash_left - amount

    # -- main callback -----------------------------------------------------------
    def on_batch(self, state, batch):
        for fill in batch.get("fills") or ():
            if fill.get("status") == "filled":
                self.fills += 1
        for bar in batch.get("bars") or ():
            book = self.books.get(bar["symbol"])
            if book is not None:
                book.ingest(int(bar["c"]))
        if state.warming_up:
            return []

        scored = state.seq - state.warmup_bars
        orders = []
        cash_left = state.cash
        for symbol in state.symbols:
            book = self.books[symbol]
            close = state.close(symbol)
            if close is None or book.bars_seen == 0:
                continue
            holding = state.positions.get(symbol)
            if holding is not None and holding.qty > 0:
                cash_left = self._manage(state, symbol, book, holding, close,
                                         orders, cash_left)
            else:
                if book.mode is not None:
                    book.mode = None
                    book.stage = 0
                    book.second_half = False
                    book.peak_close = 0
                cash_left = self._enter(state, symbol, book, close, scored,
                                        orders, cash_left)
        # The harness rejects every order past the per-bar cap; trim to it.
        return orders[: self.max_orders]

    def _manage(self, state, symbol, book, holding, close, orders, cash_left):
        gain = self.gain_bps(state, symbol, holding)
        if book.mode == "scalp":
            aged = book.bars_seen - book.scalp_entry_bar
            if gain >= SCALP_TAKE_BPS or gain <= -SCALP_STOP_BPS or aged >= SCALP_MAX_BARS:
                orders.append(self.sell_order(state, symbol, holding.qty))
                book.mode = None
                book.scalp_last_exit_bar = book.bars_seen
            return cash_left

        book.peak_close = max(book.peak_close, close)
        give_back = (book.peak_close / close - 1.0) * 10000.0 if close > 0 else 0.0
        trail = max(TRAIL_MIN_BPS, TRAIL_MULT * book.vol_bps())
        if give_back >= trail or gain <= -HARD_STOP_BPS:
            orders.append(self.sell_order(state, symbol, holding.qty))
            book.mode = None
            book.stage = 0
            book.second_half = False
            book.peak_close = 0
            book.last_exit_bar = book.bars_seen
            return cash_left
        if book.stage < len(LADDER_BPS) and gain >= LADDER_BPS[book.stage]:
            orders.append(self.sell_order(state, symbol,
                                          holding.qty // LADDER_FRACTION_DEN))
            book.stage += 1
            return cash_left
        if book.second_half and gain >= SECOND_HALF_GAIN_BPS:
            order, cash_left = self.buy_order(state, symbol,
                                              self.slice_units(symbol) // 2,
                                              cash_left)
            if order is not None:
                orders.append(order)
                book.second_half = False
        return cash_left

    def _enter(self, state, symbol, book, close, scored, orders, cash_left):
        if scored >= NO_NEW_ENTRY_AFTER:
            return cash_left
        # core breakout entry
        if (book.bars_seen > BREAKOUT_BARS
                and book.bars_seen - book.last_exit_bar >= COOLDOWN_BARS
                and book.ema_trend is not None and close > book.ema_trend):
            high = book.breakout_high()
            if high is not None and close > high:
                order, cash_left = self.buy_order(state, symbol,
                                                  self.slice_units(symbol) // 2,
                                                  cash_left)
                if order is not None:
                    orders.append(order)
                    book.mode = "core"
                    book.peak_close = close
                    book.stage = 0
                    book.second_half = True
                    return cash_left
        # activity floor: small dip-scalps, only when fills are scarce late on
        if (symbol in SCALP_SYMBOLS and scored >= FLOOR_FROM_BAR
                and self.fills < FLOOR_MIN_FILLS
                and book.bars_seen - book.scalp_last_exit_bar >= SCALP_COOLDOWN
                and book.ema_fast is not None and len(book.closes) >= 2):
            dip_bps = (book.ema_fast / close - 1.0) * 10000.0 if close > 0 else 0.0
            turning_up = book.closes[-1] > book.closes[-2]
            if dip_bps >= SCALP_DIP_SIGMA * book.vol_bps() and turning_up:
                amount = int(self.capital * SCALP_FRACTION)
                order, cash_left = self.buy_order(state, symbol, amount, cash_left)
                if order is not None:
                    orders.append(order)
                    book.mode = "scalp"
                    book.scalp_entry_bar = book.bars_seen
        return cash_left


_bot = None


def on_hello(state):
    global _bot
    _bot = Bot(state)


def on_batch(state, batch):
    return _bot.on_batch(state, batch)


if __name__ == "__main__":
    makefun_bars.run(on_batch, on_hello=on_hello)
