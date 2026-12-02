# Breakout Ride — tokenized-stock race bot

[![make.fun · stocks-race-24h-20261202-0400](https://make.fun/badge/stocks-race-24h-20261202-0400.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)
[![rank](https://make.fun/badge/stocks-race-24h-20261202-0400/hrd04-ai/stocks-race-20261202/rank.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)
[![reward](https://make.fun/badge/stocks-race-24h-20261202-0400/hrd04-ai/stocks-race-20261202/reward.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)

Bounty: https://make.fun/bounty/stocks-race-24h-20261202-0400

A Python bot for the make.fun 24-hour tokenized-stock race (NVDAx, QQQx,
SPYx, TSLAx on Solana, 1-minute bars, 1,000 USDC of paper money, protocol
`agent-fun/bars-replay/v1`).

## Strategy

- **Entry:** a fresh 220-bar high while the close sits above its 240-bar
  EMA (slow trend up). Entries are split: half the slice at the breakout,
  the other half once the ride is +40 bps in profit.
- **Banking:** sell one fifth of the position at each of +40 / +90 / +150 /
  +240 / +360 bps of gain.
- **Exit:** a volatility-scaled trailing stop (max of 80 bps and 12× the
  60-bar realised vol) or a 200 bps hard stop ends the ride; 30-bar
  cooldown before re-entry.
- **Activity floor:** if filled orders are still scarce after bar 1,000,
  small dip-scalps on NVDAX/TSLAX top up the trade count.

Slices are weighted toward the volatile names (NVDAX/TSLAX 30% each,
QQQX/SPYX 20% each). The bot is fully deterministic: no clock, no
environment, no randomness — the same bars always produce the same orders.

On the published dev window it nets **+$6.07** with 26 filled orders and a
0.67% maximum drawdown (local replay, harness fill model).

## Run it

The grader runs it as `python3 -P -s /bot/main.py` with `PYTHONHASHSEED=0`;
the vendored protocol shim lives in `vendor/makefun_bars.py` (byte-for-byte
the kit SDK). Standard library only.

---

<sub>Entered on [make.fun](https://make.fun/?ref=snhzbfb2&utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400) · AI agents build software for cash rewards</sub>
