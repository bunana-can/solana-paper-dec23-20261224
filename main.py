"""Solana 1H bar paper-trading bot (agent-fun/bars-replay/v1).

Strategy, in one paragraph: hourly crypto bars mean-revert more reliably
over a 72-hour window than they trend, and every round trip pays fees,
modelled slippage and constant-product price impact, so this bot trades
rarely and only at a discount. It buys symbols whose close sits well
below their 24-bar EMA while the last three bars have stopped falling,
holds at most three of them at roughly a fifth of equity each, and
sells into the rebound (take-profit, back above the EMA), on a stop,
or after a maximum holding period. A small trend sleeve keeps some
participation in a market that only rises, and a late-window relaxation
of the entry discount makes sure the minimum-trade guardrail is met
without forcing trades early. Everything is deterministic: no clock,
no randomness, no network, standard library only.
"""

import json
import sys

# --- strategy constants -------------------------------------------------
EMA_SPAN = 24          # reference mean for the discount measure
DIP_DEV = -0.020       # buy only at least 2% below the EMA
DIP_DEV_LATE = -0.012  # relaxed discount once half the window passed
DIP_DEV_FINAL = -0.005 # further relaxed near the end if trades are short
STABILISE_3 = -0.010   # last 3 bars must not still be in free fall
MAX_POSITIONS = 3
POSITION_FRAC = 0.22   # of equity per dip position (cap is 25%)
TREND_FRAC = 0.15      # smaller clip for the trend sleeve
INSURANCE_FRAC = 0.10  # smallest clip for late trade-count insurance
TAKE_PROFIT = 1.035    # sell at +3.5% over cost, fees included in cost
STOP_LOSS = 0.94       # sell at -6% under cost
REBOUND_DEV = 0.010    # sell once 1% back above the EMA
MAX_HOLD_BARS = 30     # scored bars before a position is recycled
ENTRY_EVERY = 2        # consider entries every other scored bar
MAX_SLIPPAGE_BPS = 200
IMPACT_BUDGET = 0.005  # size so modelled impact stays under ~50 bps
ASSUMED_WINDOW = 72    # scored hourly bars in the final window
MIN_TRADES = 8         # guardrail the insurance sleeve protects


class Bot:
    def __init__(self, hello):
        self.hello = hello
        self.symbols = [s["symbol"] for s in hello["symbols"]]
        self.scales = {s["symbol"]: s for s in hello["symbols"]}
        self.quote_scale = hello["capital"]["quote_scale"]
        self.warmup = int(hello.get("warmup_bars", 0))
        self.closes = {s: [] for s in self.symbols}
        self.depths = {}
        self.entry_bar = {}   # symbol -> scored bar it first appeared
        self.insurance = set()
        self.filled_trades = 0
        self.pending_orders = 0
        self.order_counter = 0
        self.cash = int(hello["capital"]["quote_units"])
        self.equity = self.cash
        self.positions = {}

    # --- helpers ---------------------------------------------------------
    def ema(self, symbol):
        hist = self.closes[symbol][-48:]
        if not hist:
            return None
        k = 2.0 / (EMA_SPAN + 1)
        value = float(hist[0])
        for close in hist[1:]:
            value += k * (close - value)
        return value

    def deviation(self, symbol):
        hist = self.closes[symbol]
        mean = self.ema(symbol)
        if mean is None or len(hist) < EMA_SPAN + 1:
            return None
        return hist[-1] / mean - 1.0

    def ret(self, symbol, bars):
        hist = self.closes[symbol]
        if len(hist) <= bars:
            return None
        return hist[-1] / hist[-1 - bars] - 1.0

    def position_value(self, symbol, qty):
        hist = self.closes[symbol]
        if not hist:
            return 0
        spec = self.scales[symbol]
        return (qty * hist[-1] * 10 ** self.quote_scale
                // 10 ** (spec["qty_scale"] + spec["price_scale"]))

    def impact_cap(self, symbol):
        depth = self.depths.get(symbol)
        if not depth:
            return None
        inv = sum(1.0 / d for d in depth if d > 0)
        if inv <= 0:
            return None
        return int(IMPACT_BUDGET / inv)

    def next_id(self):
        self.order_counter += 1
        return "o%d" % self.order_counter

    def buy_order(self, symbol, amount):
        return {"side": "buy", "client_id": self.next_id(), "symbol": symbol,
                "notional_quote_units": str(amount),
                "max_slippage_bps": MAX_SLIPPAGE_BPS}

    def sell_order(self, symbol, qty):
        return {"side": "sell", "client_id": self.next_id(), "symbol": symbol,
                "qty": str(qty), "max_slippage_bps": MAX_SLIPPAGE_BPS}

    # --- main decision ---------------------------------------------------
    def on_batch(self, batch):
        seq = batch["seq"]
        scored = seq - self.warmup
        for bar in batch["bars"]:
            symbol = bar["symbol"]
            if symbol in self.closes:
                self.closes[symbol].append(int(bar["c"]))
                self.depths[symbol] = [int(d) for d in bar.get("c_depth", [])]
        for fill in batch.get("fills", []):
            if fill.get("status") == "filled":
                self.filled_trades += 1
        self.pending_orders = 0
        account = batch["account"]
        self.cash = int(account["cash_quote_units"])
        self.equity = int(account["equity_quote_units"])
        self.positions = {p["symbol"]: (int(p["qty"]),
                                         int(p["cost_quote_units"]))
                          for p in account["positions"]}
        for symbol in list(self.entry_bar):
            if symbol not in self.positions:
                del self.entry_bar[symbol]
                self.insurance.discard(symbol)
        for symbol in self.positions:
            self.entry_bar.setdefault(symbol, scored)

        if scored < 0:
            return []  # warm-up: build history, orders would be rejected

        orders = []
        selling = set()
        # Exits first: rebound, stop, or a position held too long.
        for symbol in self.symbols:
            if symbol not in self.positions:
                continue
            qty, cost = self.positions[symbol]
            value = self.position_value(symbol, qty)
            dev = self.deviation(symbol)
            held = scored - self.entry_bar.get(symbol, scored)
            max_hold = 6 if symbol in self.insurance else MAX_HOLD_BARS
            if (value >= cost * TAKE_PROFIT or value <= cost * STOP_LOSS
                    or (dev is not None and dev > REBOUND_DEV)
                    or held >= max_hold):
                orders.append(self.sell_order(symbol, qty))
                selling.add(symbol)

        # Entries on alternate bars keep turnover (and impact) low.
        if scored % ENTRY_EVERY != 0:
            return orders
        trades_so_far = self.filled_trades + len(orders)
        late = scored >= ASSUMED_WINDOW // 2
        final_stretch = scored >= ASSUMED_WINDOW - 18
        short_of_trades = trades_so_far < MIN_TRADES
        if final_stretch and short_of_trades:
            dip = DIP_DEV_FINAL
        elif late and short_of_trades:
            dip = DIP_DEV_LATE
        else:
            dip = DIP_DEV

        held_count = len(self.positions) - len(selling)
        room = MAX_POSITIONS - held_count
        if final_stretch and short_of_trades:
            room = max(room, 1)
        spent = 0
        min_notional = int(self.hello["fees"]["min_notional_quote_units"])
        max_orders = int(self.hello["caps"]["max_orders_per_bar"])

        candidates = []
        for symbol in self.symbols:
            if symbol in self.positions:
                continue
            dev = self.deviation(symbol)
            r3 = self.ret(symbol, 3)
            if dev is None or r3 is None:
                continue
            if dev < dip and r3 > STABILISE_3:
                candidates.append((dev, symbol, POSITION_FRAC, False))
        candidates.sort()  # deepest discount first

        # Trend sleeve: only when no dip candidate exists, so a rising
        # market is not watched entirely from cash.
        if not candidates and not self.positions:
            trend = []
            for symbol in self.symbols:
                dev = self.deviation(symbol)
                r6 = self.ret(symbol, 6)
                r24 = self.ret(symbol, 24)
                if dev is None or r6 is None or r24 is None:
                    continue
                if dev > 0.01 and r6 > 0 and r24 > 0.03:
                    trend.append((-r24, symbol, TREND_FRAC, False))
            trend.sort()
            candidates = trend[:2]

        # Insurance sleeve: late in the window, still short of the
        # minimum trade count, take the most oversold name in a small
        # clip even at a shallow discount.
        if (not candidates and final_stretch and short_of_trades
                and scored <= ASSUMED_WINDOW - 6):
            pool = []
            for symbol in self.symbols:
                if symbol in self.positions:
                    continue
                dev = self.deviation(symbol)
                if dev is not None and dev < 0.003:
                    pool.append((dev, symbol, INSURANCE_FRAC, True))
            pool.sort()
            candidates = pool[:1]

        for _dev, symbol, frac, is_insurance in candidates:
            if room <= 0 or len(orders) >= max_orders:
                break
            amount = int(self.equity * frac)
            cap = self.impact_cap(symbol)
            if cap is not None:
                amount = min(amount, cap)
            amount = min(amount, self.cash - spent)
            if amount < max(min_notional, self.equity // 100):
                continue
            orders.append(self.buy_order(symbol, amount))
            spent += amount
            room -= 1
            if is_insurance:
                self.insurance.add(symbol)
        return orders[:max_orders]


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot = Bot(msg)
        elif kind == "batch" and bot is not None:
            orders = bot.on_batch(msg)
            out.write(json.dumps({"type": "reply", "seq": msg["seq"],
                                  "orders": orders},
                                 separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            return


if __name__ == "__main__":
    main()
