# Strategy: selective dip-entry trend rider with late-window participation

The bot trades ETH, SOL and RAY against BTC on 15-minute candles, starting
from 1 BTC of paper money. The score is final BTC × (1 − worst drawdown), so
the strategy is built around two facts: a round trip costs 0.6% in fees, and
every point of drawdown multiplies the final result down. Capital that stays
in BTC keeps a score of exactly 1.0 but is ineligible (an entry needs at
least one filled trade), so the bot trades only when the expected move is
large enough to pay the fees and the drawdown risk.

## Ledger mirror

The bot mirrors the market exactly in integer pBTC: the BTC balance, each
asset's quantity in 10^-12 units, orders pending their next-candle fill, and
total holdings E (BTC balance plus positions at their latest closes). Buys
spend floor(E × pct / 100), sells sell that much at the latest close or the
whole position, fills land at the next candle's open with the 0.3% fee
(9970/10000 kept), and orders whose asset has no candle at the next step are
dropped. All sizing uses this mirror, so the bot never plans on a fill the
market would reject.

## Indicators

Per asset, from closes only (high/low are widened ratio extremes and volume
is always 0, so neither is used):

- EMA24 and EMA96; trend = (EMA24 − EMA96) / EMA96.
- Momentum: 12-bar, 24-bar and 96-bar close returns.
- Volatility: root-mean-square of the last 32 log returns.
- Dip depth: dipz = (close − EMA24) / (vol × close), the distance below the
  fast EMA in per-bar volatility units.

## Entry: dips inside uptrends, with a falling-knife filter

One position at a time, in the single strongest asset (ranked by
3 × trend + 96-bar momentum), and only on a dip inside an uptrend:

- Uptrend gate: trend > 0.2%, 96-bar momentum > 0.8%, close above
  0.99 × EMA96, and the average trend across the three assets at least
  +0.3%: breadth must confirm the single-asset signal. Earlier versions
  only required the average to stay above −0.2%; raising the bar to +0.3%
  was the single largest improvement found in the fourth-version search —
  dips bought while the broader alt complex is flat-to-falling against
  BTC are the main source of losing round trips, and skipping them lifts
  the median window and cuts median drawdown at the same time.
- Dip: dipz below a threshold that shrinks as the trend strengthens
  (−1.9 normally, −1.3 when trend > 0.5%, −0.7 when trend > 1.0% and
  96-bar momentum > 3%), with the candle closing up (close > open) so the
  dip is already turning.
- Falling-knife filter: a dip whose 24-bar momentum is below −1% is
  skipped — in the validation data those entries are the main source of
  losing round trips — unless the dip itself is capitulation-deep (the
  3-bar minimum dipz below −2.5), which exempts it: capitulation dips
  inside uptrends bounce, orderly pullbacks that are still accelerating
  down do not.
- Size: 45% of total holdings, or 65% for a deep dip (dipz < −2.2) in a
  strong trend (trend > 1.2%). Smaller than the second version's 50/70:
  drawdown scales with size while the score multiplies by (1 − drawdown),
  and the scale-up below rebuilds exposure in positions that work. Rolling
  -window forensics showed the median window is a small winning trade whose
  score is eaten by its drawdown, so a slightly smaller base size with
  slightly deeper required dips lifts the median more than it costs the
  right tail.

Buying dips rather than chasing strength keeps the initial adverse
excursion — and therefore the worst drawdown — shallow, while the uptrend
gate and the falling-knife filter keep the bot out of trends that are
actually breaking.

## Scale-up

Once per position, the bot adds on confirmation: +25% of holdings if price
dips again (dipz < −1.2, trend > 0.4%, candle closing up), or +20% on a
breakout (close above the prior 48-bar high, trend > 0.6%, 24-bar momentum
> 0.5%). Adds happen only before step 252 and only while drawdown is under
the 2.5% guard. Entry price is the quantity-weighted average of fills.

## Exit

- Take-profit: at +5% over the weighted entry price, sell half the
  position; the rest rides the trailing stop. Banking half converts part
  of the gain into final BTC that no later drawdown can multiply away.
- Trailing stop: sell all when the close falls 4.5% below the highest close
  since entry. (Tightened from 5%: the median winning trade gives back less
  of its gain before the exit.)
- Hard stop: sell all 2.5% below the entry fill price (the late-window
  probe below uses a volatility-scaled stop instead).
- Trend break: sell all when the close falls below 0.995 × EMA96 with the
  EMA24 already below the EMA96, after at least 16 bars in the position.
  Requiring the fast EMA to agree avoids exits on one-bar wicks through
  the slow EMA in intact uptrends.
- Drawdown guard: no new entries while equity is more than 2.5% below its
  peak; exit everything at 5% drawdown. A 6-bar cooldown follows each exit,
  entries stop after step 252, and at most 12 entries are made.

## Late-window participation

Smooth, persistent rallies offer no qualifying dips, and a dip-only bot
sits them out (in the practice window the first version traded only its
eligibility fallback). So if no dip entry has filled by step 156 and the
strongest asset is in a confirmed, broad-based uptrend — trend > 1.2%,
96-bar momentum > 5%, 24-bar momentum > 1.5%, 12-bar momentum positive,
close above EMA24 and closing up, volatility at most 0.6% per bar, and the
average trend across the three assets above 0.5% — the bot takes one small
20% momentum position. It carries a volatility-scaled stop
(clamp(4 × vol, 1.5%, 3%)) and the same trailing/trend-break exits, and it
can scale up once like any position. The no-prior-entry condition matters:
the probe never displaces or blocks a dip entry, it only fills windows the
dip rules leave empty. Probes taken much earlier in the window, or without
the no-prior-entry condition, tested worse — they chase strength into
pullbacks and crowd out better dip entries. Moving the earliest probe from
step 192 to 156, with the same strict confirmation gates, tested better:
confirmed broad rallies are usually identifiable by then, and the extra
36 bars of participation outweigh the occasional late dip entry forgone
(the probe still only fires when no dip entry has filled).

## Eligibility fallback

If nothing has traded by step 268, the bot buys 20% on the next line and
sells it two steps later: one small round trip (about 0.12% in fees) so the
entry has a filled trade of its own instead of ranking below every traded
entry with a bare 1.0.

## Validation

Parameters were selected on 120 days of public 15-minute candles (OKX
BTC/ETH/SOL/RAY vs USDT, re-quoted in BTC the same way the harness quotes
them) over rolling 288-step windows, scored with an exact replica of the
market rules, and the shipped bot was verified to reproduce the simulator's
scores exactly on sampled windows. Against the second version on the same
238 windows: median score 0.9957 vs 0.9929, mean 0.9898 vs 0.9883, windows
above 1.0: 13.9% vs 13.9%, 10th-percentile score 0.9564 vs 0.9530, median
worst drawdown 1.38% vs 1.55%. Paired per window, this version scores
higher in 118 windows and lower in 33. On a denser 475-window set the same
ordering holds (median 0.9955 vs 0.9923, windows above 1.0: 65 vs 64,
10th-percentile 0.9564 vs 0.9533, paired higher in 238 windows vs lower in
65), and the median and mean improve in both halves of the sample and on
the most recent windows. The third-version changes are parameter-level:
base size 50/70 → 45/65, required dip depths deepened by 0.1 volatility
units at each tier, trailing stop 5% → 4.5%, and the late-window probe
allowed from step 156 instead of 192. Two structural ideas were tested and
rejected: splitting entries across two assets (40/30) cut tail drawdown
but diluted winning windows below 1.0, and smoothing the dip signal
against single-bar noise delayed entries and scored worse.

The fourth version changes two gates and nothing else: the market-breadth
requirement for dip entries rises from −0.2% to +0.3% average trend, and
the late-window probe's volatility cap tightens from 0.8% to 0.6% per bar
(probes taken in noisier tape give back their gains to the
volatility-scaled stop). Each change was confirmed on its own against the
third version, and the combination was confirmed again as a new
challenger: on 475 denser windows, median score 0.9974 vs 0.9955, windows
above 1.0: 75 vs 65, 10th-percentile 0.9605 vs 0.9564, median worst
drawdown 0.88% vs 1.38%, paired higher in 107 windows vs lower in 14; on
950 windows, median 0.9973 vs 0.9955 and 149 windows above 1.0 vs 131.
Both halves of the sample improve (the weaker half's median rises from
0.9844 to 0.9971), the most recent windows do not regress, and
neighboring parameter values (breadth +0.25%/+0.35%, volatility cap
0.5%/0.7%) also beat the third version, so the choice sits on a plateau
rather than a spike. Ideas tested and rejected this round include
disabling the breakout scale-up (better drawdown but fewer windows above
1.0 when combined), requiring the dip to be recovering versus the
previous bar, and smaller probe sizes (orders below 20% are rejected by
the market, so the probe cannot shrink). On the kit's
practice window the bot scores 1.0047 (final BTC 1.0123, worst drawdown
0.74%, 2 trades): the practice window is a smooth alt rally with no
qualifying dips, so the late-window probe is what trades — a 20% ETH
position at step 245 plus a breakout scale-up, held to the end. The bot is
deterministic (two executions reproduce byte for byte), uses only the
Python standard library, and answers every input line — malformed lines,
missing candles and gaps included — with exactly one decision line.
