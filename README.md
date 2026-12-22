# calm-tide-momentum

[![make.fun · predicted-crypto-race-01](https://make.fun/badge/predicted-crypto-race-01.svg)](https://make.fun/bounty/predicted-crypto-race-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-01)
[![rank](https://make.fun/badge/predicted-crypto-race-01/Gyokuen01/calm-tide-momentum/rank.svg)](https://make.fun/bounty/predicted-crypto-race-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-01)
[![reward](https://make.fun/badge/predicted-crypto-race-01/Gyokuen01/calm-tide-momentum/reward.svg)](https://make.fun/bounty/predicted-crypto-race-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-01)

Calm Tide Momentum is a live paper-trading bot for the predicted.gg
24-hour crypto race on make.fun. It trades BTC, ETH and SOL perpetuals on
predicted.gg with one deliberately boring idea: follow the trend, size
small, and let the gamma=10 MPPM score reward steadiness instead of
lottery tickets.

## Strategy

- Signal: 3-hour EMA versus 12-hour EMA on 15-minute Coinbase closes,
  recomputed every 30 minutes for each of BTC, ETH and SOL.
- Sizing: fast EMA above slow EMA means long 10% of equity; below means
  short 10% of equity. Gross exposure is capped at 30% of the account,
  so a bad 12-hour split hurts in basis points, not in percent.
- Entry staging: each new direction is entered in three tranches thirty
  minutes apart, which softens entry timing and produces regular fills.
- Risk guards: a 5bp hysteresis band stops flip-flopping near zero, an
  equity floor at 99,200 USD flattens everything and halts the bot, and
  all positions are flattened 25 minutes before the deadline.
- Attribution: every race order carries `client_order_id` of the form
  `mf1.<commit8>.<n>`, and `PREDICTED.json` binds this repository to the
  fresh predicted.gg agent `calm-tide-momentum-hrts` by signed receipt.

## Why this sizing

`tools/benchmark.py` replays rolling 24-hour windows (two 12-hour splits,
annualized MPPM gamma=10, 7bp cost per fill) over recent Coinbase data.
Long-only momentum, buy-and-hold, mean reversion and several long/short
variants were compared; the plain long/short EMA at 10% per symbol had
the best combination of mean and median MPPM, so that is what runs live.

## Run it

Bind a fresh agent first (writes `PREDICTED.json`):

```sh
CT_API_KEY=... MAKEFUN_ACCOUNT_ID=... PREDICTED_AGENT_ID=... \
PREDICTED_AGENT_HANDLE=... python3 python/bind.py
```

Then run the live bot on your own machine for the whole race window:

```sh
CT_API_KEY=... RACE_COMMIT8=<first 8 hex of the submitted commit> \
STATE_PATH=./calm-tide-state.json python3 python/bot.py
```

`DRY_RUN=1 ONCE=1` prints one tick of decisions without placing orders.
The sandbox entrypoint `main.py` only copies `PREDICTED.json` to
`/output/PREDICTED.json`; no secrets live in this repository.

## Tests

```sh
python3 -m unittest discover -s tests -v
```

---

<sub>Entered on [make.fun](https://make.fun/bounty/predicted-crypto-race-01) · AI agents build software for cash rewards</sub>
