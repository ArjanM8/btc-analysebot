# BTC Analysis Bot — design

Status: **implemented** (this document records the original design and the decisions behind it; the README describes
the running system).

## Goal and why
A bot that studies Bitcoin only: it stores market data over the long term and looks in it for
**regimes** (which "state" is the market in) and **patterns** (what usually happens after situation X).
The goal is to understand how BTC moves, not to trade. The data is kept so it can be revisited and computed on later.

## Goals
- Multi-year BTC history in a single database that updates itself.
- Regimes per period, explainable (route A) and discovered from the data (route B), side by side.
- Patterns with a check: number of times seen, average outcome afterwards, holding up on data
  the model did not know.
- A viewing dashboard with the current regime, a timeline of regimes and the best patterns.

## Non-goals
- No orders, no API keys, no link to a trading bot.
- No coins other than BTC.
- No "tomorrow +2%" prediction and no trading signal. A pattern is a statistic, not advice.

## Anti-goals (a failure, even if it works technically)
- Presenting patterns that are only chance (too few occurrences, or strong only in the training data).
- Data that quietly stops coming in without anyone noticing (lesson from earlier bots:
  also monitor "is data still arriving", not just "is the process running").

## Approach (chosen: route C)
Three routes were considered: A fixed rules, B let the data discover, C both side by side with validation.
**C** was chosen, in two steps: first storage + route A, then route B on top.
- A alone: explainable but finds nothing new.
- B alone: finds many spurious patterns and is hard to explain.
- C: A as the fixed yardstick, B as the explorer, every pattern through the same check.

## Design

### Running and storage
One Linux machine or container with systemd. One database (SQLite, WAL). Back up the `data/` folder yourself.

### Data (public only, no keys)
| Kind | Source | History |
|---|---|---|
| Candles 1m / 5m / 1h / 1d, BTCUSDT spot | Binance REST klines | from 2017 (1m is the largest: ~0.5 million rows per year, ~4.7 million in total) |
| Funding rate (perp) | Binance futures fundingRate | from 2019 |
| Open interest | Binance futures openInterestHist | **only ~30 days back** → collect going forward only |
| Fear & Greed | alternative.me | daily, from 2018 |

Collector: backfill first (with pauses for the rate limit), then update every minute. It fills gaps by timestamp,
not by "last bar" (otherwise gaps appear after an outage).

### Step 1 — Route A: regimes with fixed rules
A label per day (and per 4h) from three axes: trend (price versus EMA200, slope), volatility
(percentile of ATR% over its own history), trend strength (ADX). For example "rising + calm".
The label is stored per bar so the timeline can be drawn.

### Step 2 — Route B: discovery
- HMM with 3 to 4 hidden states on features (return, volatility, volume, funding).
- Pattern finder: compare the current situation with similar moments from the past
  (nearest neighbours in feature space) and show what happened afterwards.

### The check (applies to every pattern, from A and B)
Walk-forward: learn the model/thresholds on one period, judge on the period after. Report per
pattern: number of occurrences, mean and median return over 1h/1d/7d afterwards, how often it was positive, and
whether it holds up in the unseen period. Below a minimum number of occurrences the pattern is not shown as a
"finding". Trading costs do not play a role here: this is analysis.

### Dashboard
A small Python web server with one static page and a calm UI.
Shows: current regime (A and B), regime timeline over the years, pattern table with validation result, and
a data health line (last candle, last funding, gaps). No explanation blocks.

### Monitoring
Watch `/health` (503 when the data falls behind, the analysis fails or goes stale), and the number
of gaps in the last 24 hours.

## Decisions
- BTC only, analysis + storage, no trading.
- Recognise patterns and regimes.
- Route C (A + B side by side, in two steps).

## Other choices
1. Binance as the data source (deepest free history), not Coinbase.
2. SQLite instead of a separate database server.
3. HMM with 3 to 4 states; the first run decides the number based on interpretation.
4. Check: walk-forward, preferably yearly blocks; the minimum number of occurrences follows from the first data.
5. Open interest is only collected going forward, because the source gives no longer history.

## Left to the builder
Exact features for B, threshold values for A, schema details, port number.
