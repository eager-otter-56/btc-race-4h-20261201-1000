#!/usr/bin/env python3
"""Core and Scalp - a two-sleeve bot for the 4-hour cbBTC scalp race.

Design intent
-------------
Two measured facts drive this design. On the frozen dev window a
bot that simply bought and held earned more than every active
baseline, while every pure one-minute scalper bled fees: a round
trip at minimum size costs roughly 15 basis points in fee,
slippage and pool impact, and one-minute signals carry only a few
basis points of conditional edge. Yet this race only ranks entries
that fill at least 20 orders on the 240-bar race window, which a
held position never does. So the book is split into two sleeves
sharing the single CBBTC position the caps allow.

The core sleeve owns the drift. Once a 90-bar exponential moving
average has settled, the bot builds a core in 130 USDC chunks,
spaced a few bars apart, up to 70 percent of equity, but only
while the close sits above that average - it takes part in an
uptrend and refuses to accumulate in a downtrend. The core is
sold when the close falls 1.5 percent below the average, a
break, not a wobble. A drawdown guard sits behind it: equity
down 5 percent from its peak flattens everything and cools the
book down for 240 bars, one full race window.

The scalp sleeve owns the trade count. It trades single 130 USDC
lots on pullbacks: a close at least 0.35 percent under the
trailing 20-bar high, no longer falling over the last 3 bars,
and not in a downtrend, because a dip in a downtrend is a falling
knife, not a pullback, and the dip must already be turning: the
latest close above the previous one. The lot is 115, not the
100 USDC minimum buy, for a reason the first harness grade
taught: a sell that does not empty the whole position must
still be worth 100 USDC at the latest close, so a 100 USDC lot
trading under water can never be sold while the core shares its
position - its exit orders are rejected as below the minimum
notional and the sleeve wedges. At 115 the lot stays saleable
through any exit the strategy will ever ask for, and the extra
impact is negligible against a pool three quarters of a million
deep. Its exits are the winner pattern for a
window this short: bank +0.8 percent fast, cut at -0.5 percent,
and never hold a lot longer than 15 bars. An activity governor
backs the signal up: 12 bars without any fill while the book has
no scalp lot open buys one lot on the same exits, except that a
governor lot is released after 8 bars instead of 15: it exists
to keep the count moving, not to ride a move, and the shorter
hold is what guarantees the cycle stays fast enough in a quiet
window for the 20-trade guardrail. Its bleed in a falling window
is bounded by the same stop. The core may
start building after 30 bars, long before the 90-bar average has
fully settled, because a race window is only 240 bars and a core
that waits for a perfect average never gets built.

The sleeves are tracked as tranches of the one position. Every
order the bot sends is tagged by sleeve; when the account carried
by the next batch shows the held quantity changed, the delta is
credited to the sleeve whose order was pending. A scalp exit sells
exactly the scalp tranche, a core exit sells the core tranche, and
if the account ever shows zero, both tranches reset. The fills each
batch carries are watched as well: if the harness rejected the
pending order - a buy that jumped past its slippage cap, say -
the pending tag is cleared at once, because an order that will
never fill must not wedge the book waiting for a quantity change
that is not coming. The bot trusts the account, never its own
order list, reads no clock, no files and no environment, and uses
no randomness, so two runs over the same bars reply byte for byte
identically.
"""

import json
import sys

SYMBOL = "CBBTC"
CORE_CHUNK_USDC = 130.0
CORE_TARGET_WEIGHT = 0.70
CORE_GAP_BARS = 3
CORE_CASH_RESERVE = 115.0
EMA_SPAN = 90
TREND_BREAK_DROP = 0.015
DD_LIMIT = 0.05
COOLDOWN_BARS = 240
SCALP_USDC = 115.0
TRAIL_HIGH_BARS = 20
DIP_TRIGGER = 0.0035
STABLE_FLOOR_3 = -0.002
TAKE_PROFIT = 0.008
STOP_LOSS = -0.005
MAX_HOLD_BARS = 15
IDLE_FORCE_BARS = 12
SCALP_TREND_FLOOR = -0.002
CORE_WARMUP_BARS = 30
GOV_MAX_HOLD_BARS = 8
MAX_SLIPPAGE_BPS = 300


class CoreAndScalp:
    """One instance runs the whole window."""

    def __init__(self):
        self.closes = []
        self.ema = None
        self.alpha = 2.0 / (EMA_SPAN + 1.0)
        self.order_seq = 0
        self.prev_qty = 0
        self.core_qty = 0
        self.scalp_qty = 0
        self.last_fill_bar = -1000
        self.last_core_bar = -1000
        self.peak_equity = 1000.0
        self.cooldown_until = -1
        self.pending_kind = None
        self.pending_price = None
        self.pending_bar = None
        self.pending_cid = None
        self.scalp_entry_price = None
        self.scalp_entry_bar = None
        self.scalp_is_gov = False
        self.sell_pending = False

    def _next_id(self, tag):
        self.order_seq += 1
        return "%s%d" % (tag, self.order_seq)

    def _buy(self, usdc, kind, close, seq):
        units = int(round(usdc * 1000000.0))
        cid = self._next_id("b")
        self.pending_kind = kind
        self.pending_price = close
        self.pending_bar = seq + 1
        self.pending_cid = cid
        return {
            "side": "buy",
            "client_id": cid,
            "symbol": SYMBOL,
            "notional_quote_units": str(units),
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }

    def _sell(self, qty_raw, kind):
        cid = self._next_id("s")
        self.pending_kind = kind
        self.pending_cid = cid
        self.sell_pending = True
        return {
            "side": "sell",
            "client_id": cid,
            "symbol": SYMBOL,
            "qty": str(qty_raw),
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }

    def _trailing_return(self, bars_back):
        if len(self.closes) <= bars_back:
            return None
        past = self.closes[-1 - bars_back]
        if past <= 0:
            return None
        return self.closes[-1] / past - 1.0

    def on_batch(self, batch):
        seq = batch["seq"]
        account = batch["account"]
        cash = int(account["cash_quote_units"]) / 1000000.0
        equity = int(account["equity_quote_units"]) / 1000000.0
        qty_raw = 0
        for pos in account["positions"]:
            if pos["symbol"] == SYMBOL:
                qty_raw = int(pos["qty"])
        bar = None
        for cand in batch["bars"]:
            if cand["symbol"] == SYMBOL:
                bar = cand
        if bar is None:
            return []
        close = int(bar["c"]) / 100000.0
        self.closes.append(close)
        if self.ema is None:
            self.ema = close
        else:
            self.ema = self.ema + self.alpha * (close - self.ema)

        # A rejected pending order will never fill: clear its tag
        # now, or the book wedges waiting for a fill that is not
        # coming. The quantity reconciliation below confirms fills.
        if self.pending_cid is not None:
            for fill in batch.get("fills", []):
                if fill.get("client_id") == self.pending_cid \
                        and fill.get("status") == "rejected":
                    self.pending_kind = None
                    self.pending_price = None
                    self.pending_bar = None
                    self.pending_cid = None
                    self.sell_pending = False
                    break

        # Reconcile the fill the account reports, by quantity delta.
        if qty_raw != self.prev_qty:
            self.last_fill_bar = seq
            self.sell_pending = False
            delta = qty_raw - self.prev_qty
            if delta > 0:
                if self.pending_kind in ("scalp", "gov"):
                    self.scalp_qty += delta
                    self.scalp_entry_price = self.pending_price
                    self.scalp_entry_bar = self.pending_bar
                    self.scalp_is_gov = self.pending_kind == "gov"
                else:
                    self.core_qty += delta
                    self.last_core_bar = seq
            else:
                if self.pending_kind == "exit_scalp":
                    self.scalp_qty = max(0, self.scalp_qty + delta)
                    if self.scalp_qty == 0:
                        self.scalp_entry_price = None
                        self.scalp_entry_bar = None
                        self.scalp_is_gov = False
                elif self.pending_kind == "exit_core":
                    self.core_qty = max(0, self.core_qty + delta)
                else:
                    self.core_qty = max(0, self.core_qty + delta)
                    self.scalp_qty = max(0, self.scalp_qty + delta)
                    if self.scalp_qty == 0:
                        self.scalp_entry_price = None
                        self.scalp_entry_bar = None
                        self.scalp_is_gov = False
            self.pending_kind = None
            self.pending_price = None
            self.pending_bar = None
            self.pending_cid = None
        if qty_raw == 0:
            self.core_qty = 0
            self.scalp_qty = 0
            self.scalp_entry_price = None
            self.scalp_entry_bar = None
            self.scalp_is_gov = False
        self.prev_qty = qty_raw

        if equity > self.peak_equity:
            self.peak_equity = equity
        holding = qty_raw > 0

        # Drawdown guard: flatten everything, then cool down.
        if holding and self.peak_equity > 0:
            if equity <= self.peak_equity * (1.0 - DD_LIMIT):
                if not self.sell_pending:
                    self.cooldown_until = seq + COOLDOWN_BARS
                    return [self._sell(qty_raw, "exit_core")]
                return []

        # Core regime exit: the trend broke, not just a wobble.
        if self.core_qty > 0 and not self.sell_pending:
            if close < self.ema * (1.0 - TREND_BREAK_DROP):
                return [self._sell(self.core_qty, "exit_core")]

        # Scalp exit: take-profit, stop, or time stop on the lot;
        # a governor lot's time stop is the shorter one.
        if self.scalp_qty > 0 and self.scalp_entry_price \
                and not self.sell_pending:
            change = close / self.scalp_entry_price - 1.0
            held = seq - (self.scalp_entry_bar or seq)
            max_hold = GOV_MAX_HOLD_BARS if self.scalp_is_gov \
                else MAX_HOLD_BARS
            if change >= TAKE_PROFIT or change <= STOP_LOSS \
                    or held >= max_hold:
                return [self._sell(self.scalp_qty, "exit_scalp")]

        if self.sell_pending or self.pending_kind is not None:
            return []
        if seq <= self.cooldown_until:
            return []

        # Scalp entry: a stabilised pullback outside a downtrend,
        # with the latest bar already turning up off the dip.
        if self.scalp_qty == 0 and len(self.closes) > TRAIL_HIGH_BARS:
            high = max(self.closes[-TRAIL_HIGH_BARS:])
            ret3 = self._trailing_return(3)
            if close <= high * (1.0 - DIP_TRIGGER) \
                    and ret3 is not None and ret3 >= STABLE_FLOOR_3 \
                    and close > self.closes[-2] \
                    and close >= self.ema * (1.0 + SCALP_TREND_FLOOR) \
                    and cash >= SCALP_USDC + CORE_CASH_RESERVE:
                return [self._buy(SCALP_USDC, "scalp", close, seq)]

        # Core building: chunks into strength, up to the target.
        if len(self.closes) > CORE_WARMUP_BARS and close > self.ema:
            if seq - self.last_core_bar >= CORE_GAP_BARS:
                position_value = equity - cash
                room = CORE_TARGET_WEIGHT * equity - position_value
                spend = min(CORE_CHUNK_USDC, room,
                            cash - CORE_CASH_RESERVE)
                if spend >= CORE_CHUNK_USDC:
                    return [self._buy(spend, "core", close, seq)]

        # Activity governor: keep the trade count alive when quiet.
        if self.scalp_qty == 0 \
                and seq - self.last_fill_bar >= IDLE_FORCE_BARS \
                and len(self.closes) > TRAIL_HIGH_BARS \
                and cash >= SCALP_USDC + CORE_CASH_RESERVE:
            return [self._buy(SCALP_USDC, "gov", close, seq)]
        return []


def main():
    bot = CoreAndScalp()
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            continue
        if kind == "batch":
            orders = bot.on_batch(msg)
            reply = {"type": "reply", "seq": msg["seq"], "orders": orders}
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            break


if __name__ == "__main__":
    main()
