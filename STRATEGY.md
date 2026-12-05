# Strategy: dip-entry trend rider with a drawdown guard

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
- Momentum: 24-bar and 96-bar close returns.
- Volatility: root-mean-square of the last 32 log returns.
- Dip depth: dipz = (close − EMA24) / (vol × close), the distance below the
  fast EMA in per-bar volatility units.

## Entry

One position at a time, in the single strongest asset (ranked by
3 × trend + 96-bar momentum), and only on a dip inside an uptrend:

- Uptrend gate: trend > 0.2%, 96-bar momentum > 0.8%, close above
  0.99 × EMA96, and the average trend across the three assets above −0.2%
  (no entries while the whole alt complex falls against BTC).
- Dip: dipz below a threshold that shrinks as the trend strengthens
  (−1.8 normally, −1.2 when trend > 0.5%, −0.6 when trend > 1.0% and
  96-bar momentum > 3%), with the candle closing up (close > open) so the
  dip is already turning.
- Size: 70% of total holdings, or 90% for a deep dip (dipz < −2.2) in a
  strong trend (trend > 1.2%).

Buying dips rather than chasing strength keeps the initial adverse
excursion — and therefore the worst drawdown — shallow, while the uptrend
gate keeps the bot out of falling knives.

## Exit

- Trailing stop: sell all when the close falls 5% below the highest close
  since entry.
- Hard stop: sell all 2.5% below the entry fill price.
- Trend break: sell all when the close falls below 0.995 × EMA96 after at
  least 16 bars in the position.
- Drawdown guard: no new entries while equity is more than 2.5% below its
  peak; exit everything at 5% drawdown. A 6-bar cooldown follows each exit,
  entries stop after step 252, and at most 12 entries are made.

## Eligibility fallback

If nothing has traded by step 268, the bot buys 20% on the next line and
sells it two steps later: one small round trip (about 0.12% in fees) so the
entry has a filled trade of its own instead of ranking below every traded
entry with a bare 1.0.

## Validation

Parameters were selected on 120 days of public 15-minute candles (OKX
BTC/ETH/SOL/RAY vs USDT, re-quoted in BTC the same way the harness quotes
them) over 235 rolling 288-step windows, scored with an exact replica of
the market rules. Naive trend-following and the kit's one-candle momentum
baseline lost heavily to fees and drawdown (medians 0.60–0.97); the
dip-entry rider was the most robust family (median 0.984, 6.8% of windows
above 1.03, worst drawdown median 1.7%). On the kit's practice window the
bot scores 0.9960 (final BTC 0.9980, worst drawdown 0.20%, 2 trades): the
practice window is a smooth alt rally with almost no qualifying dips, so
the eligibility fallback is what trades. The bot is deterministic (the
local grader's two executions reproduce byte for byte), uses only the
Python standard library, and answers every input line — malformed lines,
missing candles and gaps included — with exactly one decision line.
