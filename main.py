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
  depth required shrinks as the trend strengthens), and only while the
  average trend across the three assets is at least +0.3%: dips taken while
  the broader alt complex is flat-to-falling against BTC are the main source
  of losing round trips, so breadth must confirm the single-asset signal.
  Dip entries keep the
  initial adverse excursion shallow, which matters because the score
  multiplies final BTC by (1 - worst drawdown). A dip whose 24-bar momentum
  is below -1% is skipped (a falling knife, not a pullback) unless the dip
  itself is capitulation-deep, which exempts it.
- Exit on a wide trailing stop from the peak close since entry, a hard stop
  below the entry fill, or a break of the slow EMA with the fast EMA already
  below it. At +5% gain, sell half the position and let the rest ride.
- Every position may scale up once, on a pullback or a breakout, and banks
  half at +5% gain.
- Late-window participation: if no dip entry has filled by step 156 and the
  strongest asset is in a confirmed, broad-based uptrend, take one small
  20% momentum position (volatility-scaled stop). Smooth rallies offer no
  dips; this is how the bot participates in them without chasing early
  strength.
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
PCT_BASE = 45          # position size (% of total holdings) for a dip entry
PCT_STRONG = 65        # size for a deep dip in a strong trend
TRAIL = 0.045          # trailing stop from peak close since entry
STOP = 0.025           # hard stop below entry fill price
COOLDOWN = 6           # bars before re-entering an asset after an exit
MAX_ENTRIES = 12
DD_CUT = 0.025         # stop opening new positions beyond this drawdown
DD_STOP = 0.05         # exit everything beyond this drawdown
LAST_ENTRY_STEP = 252
FALLBACK_BUY_STEP = 268
FALLBACK_SELL_STEP = 270
R24_FLOOR = -0.01      # skip dips while 24-bar momentum is below this...
DEEP_EXEMPT = -2.5     # ...unless the dip (3-bar min dipz) is this deep
MARKET_MIN = 0.003     # entries need the 3-asset average trend at least this
TP_GAIN = 0.05         # sell half the position at this gain
# late-window momentum position (only when no dip entry has filled yet)
LM_MIN_STEP = 156
LM_PCT = 20
LM_TREND = 0.012
LM_R96 = 0.05
LM_R24 = 0.015
LM_DIPZ_LO = -0.5
LM_DIPZ_HI = 8.0
LM_VOL_MAX = 0.006
LM_MARKET_MIN = 0.005
LM_ADD_DIP = 25        # scale-up size on a pullback
LM_ADD_BREAK = 20      # scale-up size on a 48-bar breakout

HOLD = {"action": "hold"}


class AssetState:
    __slots__ = ("closes", "ema_fast", "ema_slow", "qty", "latest_close",
                 "entry_price", "peak_close", "entry_step", "exit_step",
                 "added", "last_t", "probe", "tp_done", "dipz_hist")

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
        self.probe = False        # position is the late-window momentum probe
        self.tp_done = False      # half-position take-profit already taken
        self.dipz_hist = []       # recent dipz values (for the deep-dip exempt)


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
        self.probes_used = 0      # late-window momentum probes filled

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
                            st.tp_done = False
                            st.probe = bool(order.get("probe"))
                            if st.probe:
                                self.probes_used += 1
                        else:
                            st.added = True
                            st.probe = False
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
                            st.probe = False
                            st.tp_done = False
            elif t < order["t"] + STEP_MS:
                keep.append(order)
            # else: the fill step had no candle for this asset; order rejected
        self.pending = keep

    def place_buy(self, asset, t, pct, fresh, probe=False):
        e = self.equity()
        spend = e * pct // 100
        if spend <= 0 or spend > self.btc - self.pending_buy_spend:
            return HOLD
        self.pending_buy_spend += spend
        self.pending.append({"asset": asset, "side": "buy", "spend": spend,
                               "t": t, "fresh": fresh, "probe": probe})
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
        hi48 = max(cs[-49:-1]) if n > 49 else max(cs[:-1])
        return {
            "px": px, "ef": ef, "es": es,
            "trend": (ef - es) / es,
            "r12": ret(12), "r24": ret(24), "r96": ret(96),
            "vol": vol, "dipz": (px - ef) / (vol * px), "hi48": hi48,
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
        if f is not None:
            st.dipz_hist.append(f["dipz"])
            if len(st.dipz_hist) > 8:
                st.dipz_hist = st.dipz_hist[-8:]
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
            stop = STOP
            if st.probe and f is not None:
                stop = max(0.015, min(0.03, 4.0 * f["vol"]))
            if dd >= DD_STOP:
                return self.place_sell(asset, t, 100)
            if st.peak_close > 0 and px < st.peak_close * (1 - TRAIL):
                return self.place_sell(asset, t, 100)
            if st.entry_price > 0 and px < st.entry_price * (1 - stop):
                return self.place_sell(asset, t, 100)
            if (f is not None and px < f["es"] * 0.995 and f["trend"] < 0
                    and self.step - st.entry_step >= 16):
                return self.place_sell(asset, t, 100)
            # take half off at +5%; the rest rides the trailing stop
            if (not st.tp_done and st.entry_price > 0
                    and px > st.entry_price * (1 + TP_GAIN)):
                st.tp_done = True
                share = st.qty * st.latest_close / SCALE / eq * 100 if eq > 0 else 100.0
                return self.place_sell(asset, t, int(max(20, min(100, share * 0.5))))
            # scale the position up once: on a pullback, or on a breakout
            if (not st.added and f is not None
                    and self.step <= LAST_ENTRY_STEP and dd < DD_CUT
                    and close_p > open_p):
                if f["dipz"] < -1.2 and f["trend"] > 0.004:
                    return self.place_buy(asset, t, LM_ADD_DIP, fresh=False)
                if px > f["hi48"] and f["trend"] > 0.006 and f["r24"] > 0.005:
                    return self.place_buy(asset, t, LM_ADD_BREAK, fresh=False)
            return HOLD

        # entries: one position at a time, strongest asset only, dips only
        if f is None or self.step > LAST_ENTRY_STEP or self.entries >= MAX_ENTRIES:
            return HOLD
        if dd >= DD_CUT or self.step - st.exit_step < COOLDOWN:
            return HOLD
        if any(self.assets[a].qty > 0 for a in ASSETS):
            return HOLD
        if self.market_trend() < MARKET_MIN:
            return HOLD

        # the dip depth required shrinks as the trend strengthens
        if f["trend"] > 0.010 and f["r96"] > 0.03:
            dip_need = -0.7
        elif f["trend"] > 0.005:
            dip_need = -1.3
        else:
            dip_need = -1.9
        uptrend = f["trend"] > 0.002 and f["r96"] > 0.008 and px > f["es"] * 0.99
        if not uptrend:
            return HOLD
        if self.strongest_asset() != asset:
            return HOLD

        dip = f["dipz"] < dip_need and close_p > open_p
        if dip and f["r24"] < R24_FLOOR:
            # a dip in freefall is a falling knife, unless it is deep enough
            # to be capitulation (3-bar minimum dipz), which bounces
            dipz_min = min(st.dipz_hist[-3:]) if st.dipz_hist else f["dipz"]
            if dipz_min >= DEEP_EXEMPT:
                dip = False
        if dip:
            strong = f["trend"] > 0.012 and f["dipz"] < -2.2
            pct = PCT_STRONG if strong else PCT_BASE
            return self.place_buy(asset, t, pct, fresh=True)

        # late-window momentum: one small position if no dip entry has filled
        # yet and the strongest asset is in a confirmed broad uptrend
        if (self.entries == 0 and self.probes_used == 0
                and self.step >= LM_MIN_STEP
                and f["trend"] > LM_TREND and f["r96"] > LM_R96
                and f["r24"] > LM_R24 and f["r12"] > 0
                and px > f["ef"] and LM_DIPZ_LO <= f["dipz"] <= LM_DIPZ_HI
                and close_p > open_p and f["vol"] <= LM_VOL_MAX
                and self.market_trend() > LM_MARKET_MIN):
            return self.place_buy(asset, t, LM_PCT, fresh=True, probe=True)
        return HOLD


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
