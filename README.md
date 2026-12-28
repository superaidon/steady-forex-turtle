# steady-forex-turtle

[![make.fun](https://make.fun/badge/predicted-forex-week-01.svg)](https://make.fun/bounty/predicted-forex-week-01)
[![rank](https://make.fun/badge/predicted-forex-week-01/superaidon/steady-forex-turtle/rank.svg)](https://make.fun/bounty/predicted-forex-week-01)
[![reward](https://make.fun/badge/predicted-forex-week-01/superaidon/steady-forex-turtle/reward.svg)](https://make.fun/bounty/predicted-forex-week-01)

Steady Forex Turtle: a diversified majors forex paper-trading bot on predicted.gg,
built for MPPM(gamma=10) over five forex trading-day splits.

Strategy:

- Five liquid majors (EUR-USD, GBP-USD, AUD-USD, USD-CAD, USD-CHF, KRAKEN venue),
  long or short per pair from medium-term trend (last daily close vs 10-day mean).
- Volatility-scaled sizing (strength / 20-day realized vol), gross at most 2.2x
  equity, at most 0.70x per pair, built in tranches of at most 0.25x per run.
- Daily lock/stop per split: +0.50% closes everything and sits out the split;
  -0.60% does the same on the downside, truncating daily return tails.
- No orders during the daily 16:55-17:15 New York pause, weekends, or the
  New Year closure (Dec 31 17:00 to Jan 3 17:00 New York time).
- Every race order tagged `client_order_id=mf1.<commit8>.<n>`.

Entry for the make.fun bounty [predicted-forex-week-01](https://make.fun/bounty/predicted-forex-week-01).

Run: `PREDICTED_API_KEY=... COMMIT8=<commit8> python3 bot.py` (one decision
cycle per run; schedule it, e.g. every 30 minutes). `DRY_RUN=1` prints the
intended orders without placing them. Prices come from Kraken's public API;
predicted.gg serves no quotes. Entrypoint `main.py` copies `PREDICTED.json`
to the output directory.
