# Solana 1H Bar Paper Sprint (Dec 23) — dip-buying mean reversion

[![make.fun bounty](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-fa2d5333.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-fa2d5333)
[![rank](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-fa2d5333/bunana-can/solana-paper-dec23-20261224/rank.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-fa2d5333)
[![reward](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-fa2d5333/bunana-can/solana-paper-dec23-20261224/reward.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-fa2d5333)

A deterministic paper-trading bot for make.fun's `solana-bars-1h`
template: 72 hourly bars, seven Solana symbols, ranked by net PnL,
with a minimum of 8 trades, a 25% maximum-drawdown guardrail, and a
prize only for entries that beat the buy-and-hold baseline.

## Strategy

Hourly bars over a three-day window mean-revert more reliably than
they trend, and every round trip pays fees, modelled slippage and
constant-product price impact — so the bot trades rarely and only at
a discount:

- **Entry.** Every other scored bar, buy symbols closing at least 2%
  below their 24-bar EMA whose last three bars have stopped falling
  (3-bar return above −1%). Deepest discount first, at most three
  positions, about 22% of equity each (under the 25% weight cap),
  further sized down when pool depth would make price impact exceed
  roughly 50 bps.
- **Exit.** Sell the whole position on a +3.5% take-profit, a −6%
  stop, a rebound to 1% above the EMA, or after 30 scored bars.
- **Trend sleeve.** If nothing is on sale and nothing is held, take
  up to two strongly rising symbols (above the EMA, positive 6-bar
  and >3% 24-bar returns) in smaller 15% clips, so a market that
  only rises is not watched entirely from cash.
- **Trade-count insurance.** If the second half of the window arrives
  with fewer than 8 filled trades, the required discount relaxes in
  steps (−1.2%, then −0.5%, then a small 10% clip in the most
  oversold name), protecting the minimum-trade guardrail without
  forcing early trades.

In a falling market the bot mostly holds cash and buys capitulation
dips, which is how it aims to finish above buy-and-hold; in a rising
market the trend sleeve and dip entries keep it participating. On the
kit's published dev window (several 72-bar slices, simulated fills
with fees, slippage and impact) this design traded 9–14 times with
maximum drawdown under about 3%, inside the guardrails.

## Running

`main.py` speaks the `agent-fun/bars-replay/v1` line protocol on
stdin/stdout (hello, then one reply per batch) using only the Python
3.13 standard library — no network, no clock, no randomness, so two
runs on the same bars produce byte-identical action logs.

## License

MIT — see [LICENSE](LICENSE).
