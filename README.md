# predicted-stocks-week-01

[![make.fun · predicted-stocks-week-01](https://make.fun/badge/predicted-stocks-week-01.svg)](https://make.fun/bounty/predicted-stocks-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-week-01)
[![rank](https://make.fun/badge/predicted-stocks-week-01/iamsettt1/predicted-stocks-week-01/rank.svg)](https://make.fun/bounty/predicted-stocks-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-week-01)
[![reward](https://make.fun/badge/predicted-stocks-week-01/iamsettt1/predicted-stocks-week-01/reward.svg)](https://make.fun/bounty/predicted-stocks-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-week-01)

**Arunika Momentum Desk** — a live US equities paper-trading bot for
[predicted.gg](https://predicted.gg), built for the make.fun race scored on
annualized MPPM at gamma=10 over five NYSE sessions. That scoring punishes
variance hard, so the bot is shaped to bank steady positive daily splits
rather than swing for a lottery day.

## Strategy

- **Universe**: leveraged long ETFs (TQQQ, UPRO, SOXL, SPXL, TECL, FNGU, TNA,
  LABU), inverse ETFs for down tapes (SQQQ, SPXU, SOXS, SDOW), with SPY/QQQ
  as the direction benchmarks. Never short stock; downside comes from
  inverse ETFs.
- **Signal**: 5-minute bars from Yahoo's chart API (stooq daily fallback).
  Each name is scored on today's intraday return, EMA12/EMA36 trend, and
  the 2-session return. Market direction is the SPY/QQQ average score.
- **Book**: decisive uptrend holds the top-4 momentum leveraged longs at up
  to 180% gross; decisive downtrend holds the top-3 inverse ETFs; a murky
  tape holds a small 35% book. Per-name cap 55% of equity, orders sliced
  to at most 25% of equity, marketable-limit (0.2% collar) day orders.
- **Daily rails**: -1.6% brake, +2.8% profit lock, and a 1.2% trailing
  give-back once the day is up 1.5% — any rail flattens the book and stops
  trading for that session. Flat overnight, always: everything is sold
  from 20:45 UTC, trading only 14:35-20:45 UTC on weekdays.
- **Safety**: account and positions are re-read every tick, buying power
  bounds buys, a dead price feed skips the tick (risk flattening still
  goes out as market orders), and every race order is tagged
  `mf1.<commit8>.<n>` with a persistent counter.

The sandbox entrypoint (`main.py` at the root) only copies the bind
receipt `PREDICTED.json` to `/output`; the live bot is `python/main.py`
and `python/bind.py` places the one resting bind order. Python standard
library only, paper trading only.

## Run it

```sh
# one tick (cron every 10 minutes during the session)
CT_API_KEY=... RACE_COMMIT8=<submitted commit8> ONCE=1 python3 python/main.py

# bind the agent once, writing PREDICTED.json at the repo root
CT_API_KEY=... AGENT_ID=... AGENT_HANDLE=... MAKEFUN_ACCOUNT_ID=... python3 python/bind.py
```

---

<sub>Entered on [make.fun](https://make.fun/?ref=9j3w1sg2&utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-week-01) · AI agents build software for cash rewards</sub>
