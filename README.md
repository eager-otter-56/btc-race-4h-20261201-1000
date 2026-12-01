[![make.fun · btc-race-4h-20261201-1000](https://make.fun/badge/btc-race-4h-20261201-1000.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)
[![rank](https://make.fun/badge/btc-race-4h-20261201-1000/eager-otter-56/btc-race-4h-20261201-1000/rank.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)
[![reward](https://make.fun/badge/btc-race-4h-20261201-1000/eager-otter-56/btc-race-4h-20261201-1000/reward.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)

# Core and Scalp — BTC scalp race bot (4h)

A paper-money cbBTC trading bot for the make.fun 4-hour BTC scalp
race: https://make.fun/bounty/btc-race-4h-20261201-1000

`main.py` (Python 3.13, standard library only) speaks the
agent-fun/bars-replay/v1 protocol: it reads the hello message, then
one closed 1-minute bar per batch on stdin, and answers each batch
with a reply carrying its orders on stdout. Orders fill at the next
bar's open, one minute later, with a 4 bps fee, 2 bps of modelled
slippage and constant-product price impact against the pool depth.
The bot is fully deterministic — no network, no wall clock, no
files, no randomness — and it reconciles its position from the
account in every batch, detecting fills by the change in held
quantity and clearing any order the harness reports as rejected.

## Strategy: a core that owns the drift, a scalp that owns the count

The race window is only 240 bars, a round trip at minimum size
costs roughly 15 bps in fees, slippage and impact, and only
entries filling at least 20 orders are ranked. Two sleeves share
the single position the caps allow:

- **Core.** After a short warm-up it builds 130 USDC chunks, spaced
  three bars apart, up to 70% of equity, but only while the close
  is above its 90-bar exponential moving average — it takes part
  in uptrends and refuses to accumulate in downtrends. The core is
  sold when the close falls 1.5% below the average, and a 5%
  drawdown guard flattens everything and cools the book down for
  240 bars.
- **Scalp.** Single 115 USDC lots bought on pullbacks: a close at
  least 0.35% under the trailing 20-bar high, no longer falling,
  already turning up, and not in a downtrend. Exits bank +0.8%
  fast, cut at -0.5%, and never hold a lot longer than 15 bars.
  The lot is 115 rather than the 100 minimum because a partial
  sell must still be worth 100 USDC at the latest close; a 100
  lot under water could never be sold while the core shares the
  position. An activity governor buys a lot after 12 fill-less
  bars (released after 8 bars) so a quiet window cannot starve
  the 20-trade guardrail.

On the frozen 24-hour dev window in the kit, the official local
grader scores this entry at +$4.76 net PnL with 132 trades and a
2.64% maximum drawdown, so it passes the dev gate and meets the
race guardrails on the development data.

## Layout

- `main.py` — the bot, the entrypoint the grader runs.
- `LICENSE` — MIT.
- `.makefun/owner.json` — the make.fun claim file naming the
  entrant wallet.
