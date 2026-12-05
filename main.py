#!/usr/bin/env python3
"""BTC Ledger bot: capital-first trend sniper for ETH/SOL/RAY quoted in BTC.

Protocol (agent-fun/btc-ledger/v1): one JSON candle line in on stdin, exactly one
decision line out on stdout, in lockstep, until stdin closes. Prices are integer
strings in pBTC (10^-12 BTC) per whole unit.

Strategy (see STRATEGY.md for the full description):
- Mirror the ledger exactly in integer pBTC: BTC balance, per-asset quantities,
  pending orders that fill at the next candle's open with the 0.3% fee, and total
  holdings E valued at latest closes. Every sizing decision uses that mirror.
- Stay in BTC by default. Enter only the single strongest asset, and only on a
  volatility-scaled dip inside an uptrend that is already turning up (the dip
  depth required shrinks as the trend strengthens). Dip entries keep the
  initial adverse excursion shallow, which matters because the score
  multiplies final BTC by (1 - worst drawdown). Deep dips in strong trends
  get the largest position.
- Exit on a wide trailing stop from the peak close since entry, a hard stop
  below the entry fill, or a break of the slow EMA.
- Drawdown guard: no new entries once equity is 2.5% below its peak, and exit
  everything at 5% drawdown.
- If nothing has traded by step 268, make one small round trip so the entry
  has a filled trade of its own (an entry with none takes no prize).

Deterministic: no randomness, no clock, no network, standard library only.
"""

import json
import math
import sys

STEP_MS = 15 * 60_000
SCALE = 10 ** 12
START_PBTC = 10 ** 12
FEE_NUM = 9970  # 0.3% fee: keep 9970/10000
FEE_DEN = 10000
ASSETS = ("ETH", "SOL", "RAY")

# --- strategy parameters (selected on 120 days of public 15m candles over
# --- rolling 288-step windows; see STRATEGY.md) ---
PCT_BASE = 70          # position size (% of total holdings) for a dip entry
PCT_STRONG = 90        # size for a deep dip in a strong trend
TRAIL = 0.05           # trailing stop from peak close since entry
STOP = 0.025           # hard stop below entry fill price
COOLDOWN = 6           # bars before re-entering an asset after an exit
MAX_ENTRIES = 12
DD_CUT = 0.025         # stop opening new positions beyond this drawdown
DD_STOP = 0.05         # exit everything beyond this drawdown
LAST_ENTRY_STEP = 252
FALLBACK_BUY_STEP = 268
FALLBACK_SELL_STEP = 270

HOLD = {"action": "hold"}


class AssetState:
    __slots__ = ("closes", "ema_fast", "ema_slow", "qty", "latest_close",
                 "entry_price", "peak_close", "entry_step", "exit_step",
                 "added", "last_t")

    def __init__(self):
        self.closes = []          # float BTC prices, one per candle seen
        self.ema_fast = None      # EMA24 of closes
        self.ema_slow = None      # EMA96 of closes
        self.qty = 0              # position, 10^-12 units (exact int)
        self.latest_close = 0     # pBTC int
        self.entry_price = 0.0    # weighted fill price (float BTC)
        self.peak_close = 0.0
        self.entry_step = -10 ** 9
        self.exit_step = -10 ** 9
        self.added = False        # pyramid add already used for this position
        self.last_t = None


class Bot:
    def __init__(self):
        self.btc = START_PBTC
        self.assets = {a: AssetState() for a in ASSETS}
        self.pending = []         # orders awaiting next-step fills, in decision order
        self.step = -1            # index of the current 15-minute step
        self.step_t = None
        self.pending_buy_spend = 0  # buy spend decided this step, not yet filled
        self.trades = 0           # filled orders of our own
        self.entries = 0          # filled buys
        self.peak_equity = float(START_PBTC)
        self.fallback_state = 0   # 0 idle, 1 buy sent, 2 done

    # ---------- exact ledger mirror ----------
    def equity(self):
        e = self.btc
        for a in ASSETS:
            st = self.assets[a]
            if st.qty > 0 and st.latest_close > 0:
                e += st.qty * st.latest_close // SCALE
        return e

    def apply_fills(self, asset, t, open_pbtc):
        """Fill this asset's pending orders at this candle's open when it is the
        very next step after the decision; drop orders whose fill step passed."""
        keep = []
        for order in self.pending:
            if order["asset"] != asset:
                keep.append(order)
                continue
            if t == order["t"] + STEP_MS:
                st = self.assets[asset]
                if order["side"] == "buy":
                    spend = order["spend"]
                    qty = (spend * FEE_NUM // FEE_DEN) * SCALE // open_pbtc
                    if qty > 0:
                        self.btc -= spend
                        # weighted entry price across adds
                        old_val = st.qty * st.entry_price
                        st.qty += qty
                        st.entry_price = (old_val + qty * (open_pbtc / SCALE)) / st.qty
                        if st.entry_step < 0 or order.get("fresh"):
                            st.entry_step = self.step
                            st.peak_close = open_pbtc / SCALE
                            st.added = False
                        self.trades += 1
                        self.entries += 1
                else:
                    qty = min(order["qty"], st.qty)
                    if qty > 0:
                        proceeds = (qty * open_pbtc // SCALE) * FEE_NUM // FEE_DEN
                        self.btc += proceeds
                        st.qty -= qty
                        self.trades += 1
                        if st.qty == 0:
                            st.entry_price = 0.0
                            st.peak_close = 0.0
                            st.exit_step = self.step
                            st.added = False
            elif t < order["t"] + STEP_MS:
                keep.append(order)
            # else: the fill step had no candle for this asset; order rejected
        self.pending = keep

    def place_buy(self, asset, t, pct, fresh):
        e = self.equity()
        spend = e * pct // 100
        if spend <= 0 or spend > self.btc - self.pending_buy_spend:
            return HOLD
        self.pending_buy_spend += spend
        self.pending.append({"asset": asset, "side": "buy", "spend": spend,
                               "t": t, "fresh": fresh})
        return {"action": "buy", "pct": pct}

    def place_sell(self, asset, t, pct):
        st = self.assets[asset]
        if st.qty <= 0 or st.latest_close <= 0:
            return HOLD
        e = self.equity()
        qty = min(st.qty, (e * pct // 100) * SCALE // st.latest_close)
        if qty <= 0:
            return HOLD
        self.pending.append({"asset": asset, "side": "sell", "qty": qty, "t": t})
        return {"action": "sell", "pct": pct}

    # ---------- indicators ----------
    def features(self, asset):
        st = self.assets[asset]
        cs = st.closes
        n = len(cs)
        if n < 40 or st.ema_fast is None or st.ema_slow is None:
            return None
        px = cs[-1]
        ef, es = st.ema_fast, st.ema_slow

        def ret(k):
            return px / cs[-1 - k] - 1.0 if n > k else px / cs[0] - 1.0

        m = min(32, n - 1)
        var = 0.0
        for j in range(n - m, n):
            r = math.log(cs[j] / cs[j - 1])
            var += r * r
        vol = max(math.sqrt(var / m), 1e-4) if m > 0 else 1e-4
        return {
            "px": px, "ef": ef, "es": es,
            "trend": (ef - es) / es,
            "r24": ret(24), "r96": ret(96),
            "vol": vol, "dipz": (px - ef) / (vol * px),
        }

    def market_trend(self):
        vals = []
        for a in ASSETS:
            f = self.features(a)
            if f is not None:
                vals.append(f["trend"])
        return sum(vals) / len(vals) if vals else 0.0

    def strongest_asset(self):
        best, best_key = None, None
        for a in ASSETS:
            f = self.features(a)
            if f is None:
                continue
            key = f["trend"] * 3.0 + f["r96"]
            if best_key is None or key > best_key:
                best_key, best = key, a
        return best

    # ---------- decision ----------
    def decide(self, candle):
        asset = candle["asset"]
        t = candle["t"]
        open_p = candle["open"]
        close_p = candle["close"]
        st = self.assets[asset]

        if self.step_t is None or t != self.step_t:
            self.step += 1
            self.step_t = t
            self.pending_buy_spend = 0

        # fills land before this step's lines are answered
        self.apply_fills(asset, t, open_p)

        st.latest_close = close_p
        st.last_t = t
        px = close_p / SCALE
        st.closes.append(px)
        kf = 2.0 / (24 + 1)
        ks = 2.0 / (96 + 1)
        st.ema_fast = px if st.ema_fast is None else px * kf + st.ema_fast * (1 - kf)
        st.ema_slow = px if st.ema_slow is None else px * ks + st.ema_slow * (1 - ks)

        eq = float(self.equity())
        if eq > self.peak_equity:
            self.peak_equity = eq
        dd = (self.peak_equity - eq) / self.peak_equity if self.peak_equity > 0 else 0.0

        f = self.features(asset)
        held = st.qty > 0

        # eligibility fallback: one small round trip if nothing has traded
        if self.trades == 0 and self.fallback_state == 0 and self.step >= FALLBACK_BUY_STEP:
            self.fallback_state = 1
            return self.place_buy(asset, t, 20, fresh=True)
        if self.fallback_state == 1 and self.step >= FALLBACK_SELL_STEP and held:
            self.fallback_state = 2
            return self.place_sell(asset, t, 100)

        # exits first: risk rules run on every line of a held asset
        if held:
            if px > st.peak_close:
                st.peak_close = px
            if dd >= DD_STOP:
                return self.place_sell(asset, t, 100)
            if st.peak_close > 0 and px < st.peak_close * (1 - TRAIL):
                return self.place_sell(asset, t, 100)
            if st.entry_price > 0 and px < st.entry_price * (1 - STOP):
                return self.place_sell(asset, t, 100)
            if f is not None and px < f["es"] * 0.995 and self.step - st.entry_step >= 16:
                return self.place_sell(asset, t, 100)
            return HOLD

        # entries: one position at a time, strongest asset only, dips only
        if f is None or self.step > LAST_ENTRY_STEP or self.entries >= MAX_ENTRIES:
            return HOLD
        if dd >= DD_CUT or self.step - st.exit_step < COOLDOWN:
            return HOLD
        if any(self.assets[a].qty > 0 for a in ASSETS):
            return HOLD
        if self.market_trend() < -0.002:
            return HOLD

        # the dip depth required shrinks as the trend strengthens
        if f["trend"] > 0.010 and f["r96"] > 0.03:
            dip_need = -0.6
        elif f["trend"] > 0.005:
            dip_need = -1.2
        else:
            dip_need = -1.8
        uptrend = f["trend"] > 0.002 and f["r96"] > 0.008 and px > f["es"] * 0.99
        dip = f["dipz"] < dip_need and close_p > open_p
        if not (uptrend and dip):
            return HOLD
        if self.strongest_asset() != asset:
            return HOLD

        strong = f["trend"] > 0.012 and f["dipz"] < -2.2
        pct = PCT_STRONG if strong else PCT_BASE
        return self.place_buy(asset, t, pct, fresh=True)


def parse_candle(line):
    try:
        c = json.loads(line)
    except (ValueError, RecursionError):
        return None
    if not isinstance(c, dict):
        return None
    asset, t = c.get("asset"), c.get("t")
    if asset not in ASSETS or type(t) is not int:
        return None
    vals = {}
    for k in ("open", "high", "low", "close"):
        v = c.get(k)
        if not (isinstance(v, str) and v.isascii() and v.isdigit() and len(v) <= 20):
            return None
        vals[k] = int(v)
    if vals["open"] <= 0 or vals["close"] <= 0:
        return None
    return {"asset": asset, "t": t, "open": vals["open"], "close": vals["close"]}


def main():
    bot = Bot()
    src = sys.stdin.buffer
    out = sys.stdout
    while True:
        raw = src.readline()
        if not raw:
            return
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        candle = parse_candle(line)
        if candle is None:
            answer = HOLD
        else:
            try:
                answer = bot.decide(candle)
            except Exception:
                answer = HOLD
        out.write(json.dumps(answer, separators=(",", ":")) + "\n")
        out.flush()


main()
