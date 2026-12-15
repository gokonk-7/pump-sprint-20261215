# Tidepool — Pump.fun 6H Paper Sprint bot (Dec 15)

[![make.fun bounty](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815/gokonk-7/pump-sprint-20261215/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815/gokonk-7/pump-sprint-20261215/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815)

Deterministic paper-trading bot for make.fun's `pumpfun-replay` template
(`pumpfun-forward-6h`, ranked by net PnL). It reads each batch of chain
events, tracks every coin's buyer breadth, buy/sell flow balance, reserve
growth over a long lookback and creator behaviour, and only enters coins
whose accumulation looks broad and still rising near their reserve peak.
Stake follows a composite score; exits combine a hard stop, a partial bank,
a trailing stop, a flow-reversal exit and a stale-position time stop. A
small breadth tier keeps the round-trip count above the guardrail bar.

## Run

```bash
PYTHONHASHSEED=0 python3 -P -s main.py
```

The bot speaks the `agent-fun/replay/v2` protocol on stdin/stdout (hello,
batch, orders, slot by slot) via the vendored `vendor/makefun_bot.py` shim.
No network, no clock, no randomness: the same event stream always produces
the same orders.

---

Built for [make.fun](https://make.fun) bounties. Join via my referral:
https://make.fun/r/sqj6a0rx
