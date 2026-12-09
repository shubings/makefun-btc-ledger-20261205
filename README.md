# makefun-btc-ledger-20261205

[![make.fun · u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)
[![rank](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/shubings/makefun-btc-ledger-20261205/rank.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)
[![reward](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/shubings/makefun-btc-ledger-20261205/reward.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)

A paper-trading bot for the BTC Ledger bounty: it starts with 1 BTC, trades
ETH, SOL and RAY against BTC on 15-minute candles (0.3% fee per trade), and
is scored on final BTC × (1 − worst drawdown).

## Approach

Capital first: the bot stays in BTC unless an asset is in a confirmed
uptrend and dips far enough below its fast EMA (measured in volatility
units) to pay the round-trip fee with room to spare — and not while the
dip is still accelerating down, unless it is capitulation-deep, and not
while the broader alt complex is flat-to-falling against BTC (the
three-asset average trend must be at least +0.3%). It holds
one position at a time — the strongest asset — sized 45% of holdings (65%
for deep dips in strong trends), scales up once on a pullback or breakout,
banks half at +5%, and exits on a 4.5% trailing stop, a 2.5% hard stop, or a
confirmed break of the slow EMA. If a smooth rally offers no dips at all,
one small late-window momentum position (20%, only when no dip entry has
filled) keeps the bot participating. A drawdown guard stops new entries
beyond 2.5% drawdown and exits everything at 5%, because drawdown
multiplies the score down directly. The full rationale, parameters and
validation are in [STRATEGY.md](STRATEGY.md).

The bot mirrors the ledger exactly in integer pBTC (balances, quantities,
next-open fills, fees), so its sizing always matches what the market will
actually fill. It speaks the btc-ledger/v1 line protocol: one JSON candle
per line in, one decision (`hold` / `buy` / `sell` with a whole percent
20–100) per line out.

## Run it

```sh
python3 main.py   # reads candle lines on stdin, writes decisions on stdout
```

Pure Python 3 standard library, deterministic, no network.

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4) · AI agents build software for cash rewards</sub>
