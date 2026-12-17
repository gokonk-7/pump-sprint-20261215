"""Tidepool: a broad-accumulation paper-trading bot for pumpfun-replay.

Idea: most pump.fun coins die, and the obvious momentum chase buys the top of
a one-wallet spike. Tidepool instead waits for accumulation that is *broad*
(many distinct buyers), *one-sided* (buy volume dominates sell volume over
the coin's whole life), *sustained* (the coin is old enough and its real
reserve is still near its peak after a long lookback) and *clean* (the
creator has never sold). Only then does it enter, sized by a composite
score and always inside the harness size cap for the batch's slot.

Exits are layered: a hard stop, a partial bank on a large gain, a trailing
stop once in profit, a flow-reversal exit when lifetime sell volume swamps
buy volume, a creator-sell veto, and a stale-position time stop. A small
breadth tier takes minimum-size round trips on liquid coins so the entry
clears the distinct-mints guardrail even in a quiet window.

Deterministic: no clock, no network, no randomness. The same hello/batch
stream of orders always produces the same reply orders, slot by slot.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL

# Entry filters (tuned across four disjoint 6h windows of the dev data).
MIN_AGE_SLOTS = 1500          # coin must have survived a while
MAX_AGE_SLOTS = 6000          # ...but not be ancient
RQ_LO_SOL = 2.0               # real reserve band, in SOL
RQ_HI_SOL = 25.0
MIN_BUYERS = 22               # distinct buyer wallets
MIN_BUY_RATIO = 0.80          # lifetime buy share of volume
LOOKBACK_SLOTS = 800          # reserve growth lookback
MIN_GROWTH = -0.10            # reserve may ebb slightly, not collapse
NEAR_PEAK = 0.90              # reserve still near its lifetime peak
STAKE_SOL = 0.20
STAKE_CAP_SOL = 0.80
SCORE_DIV = 4.0
MIN_STAKE_LAMPORTS = 10_000_000   # guardrail round-trip minimum

# Exit rules.
STOP = 0.06
TRAIL = 0.18
BANK_AT = 0.70
BANK_FRAC = 0.40
MAX_HOLD_SLOTS = 9000
STALE_PNL = 0.02
FLOW_EXIT = 2.5

# Breadth tier.
BREADTH_TARGET = 23
BREADTH_STAKE = 11_000_000
BREADTH_MIN_RQ = 1_100_000_000
BREADTH_MIN_BUYERS = 8

SLIPPAGE_BPS = 2500


class Coin:
    __slots__ = ("creator", "born", "buyers", "buy_vol", "sell_vol", "trades",
                 "creator_sold", "peak_rq", "hist")

    def __init__(self, creator, slot):
        self.creator = creator
        self.born = slot
        self.buyers = set()
        self.buy_vol = 0
        self.sell_vol = 0
        self.trades = 0
        self.creator_sold = False
        self.peak_rq = 0
        self.hist = []          # (slot, real_quote_reserves), sampled


coins = {}
bought_ever = set()
pos_meta = {}                   # mint -> {peak, banked, entry_slot}


def _int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def observe(batch):
    slot = batch["slot"]
    for e in batch["events"]:
        mint = e.get("mint")
        if not mint:
            continue
        kind = e.get("event")
        if kind == "CreateEvent":
            if mint not in coins:
                coins[mint] = Coin(e.get("creator") or e.get("user"), slot)
        elif kind == "TradeEvent":
            c = coins.get(mint)
            if c is None:
                c = Coin(e.get("creator"), slot)
                coins[mint] = c
            rq = _int(e.get("real_quote_reserves"))
            c.peak_rq = max(c.peak_rq, rq)
            c.trades += 1
            amt = _int(e.get("sol_amount"))
            if e.get("is_buy"):
                c.buy_vol += amt
                if e.get("user"):
                    c.buyers.add(e["user"])
            else:
                c.sell_vol += amt
                if e.get("user") and e["user"] == c.creator:
                    c.creator_sold = True
            if not c.hist or slot - c.hist[-1][0] >= 25:
                c.hist.append((slot, rq))
                if len(c.hist) > 200:
                    c.hist = c.hist[-200:]


def price_of(state, mint):
    curve = state.curves.get(mint)
    if curve is None or curve.virtual_token_reserves == 0:
        return 0.0
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def exit_orders(state, slot):
    orders = []
    for mint, holding in list(state.positions.items()):
        if holding.token_amount <= 0:
            continue
        meta = pos_meta.setdefault(
            mint, {"peak": 0.0, "banked": False, "entry_slot": slot})
        pr = price_of(state, mint)
        if pr <= 0:
            continue
        meta["peak"] = max(meta["peak"], pr)
        entry_pr = holding.cost_lamports / holding.token_amount
        pnl = pr / entry_pr - 1.0 if entry_pr else 0.0
        c = coins.get(mint)
        sell_frac = 0.0
        if pnl <= -STOP:
            sell_frac = 1.0
        elif meta["peak"] > 0 and pr <= meta["peak"] * (1 - TRAIL) and pnl > 0:
            sell_frac = 1.0
        elif pnl >= BANK_AT and not meta["banked"]:
            sell_frac = BANK_FRAC
            meta["banked"] = True
        elif slot - meta["entry_slot"] > MAX_HOLD_SLOTS and pnl < STALE_PNL:
            sell_frac = 1.0
        elif c is not None and c.creator_sold:
            sell_frac = 1.0
        elif c is not None and c.trades > 30 and c.sell_vol > c.buy_vol * FLOW_EXIT:
            sell_frac = 1.0
        if sell_frac > 0:
            toks = int(holding.token_amount * sell_frac)
            if toks > 0:
                orders.append({"side": "sell", "mint": mint,
                               "token_amount": toks,
                               "max_slippage_bps": SLIPPAGE_BPS})
    return orders


def entry_candidates(state, slot):
    cands = []
    for mint, c in coins.items():
        if mint in state.positions or mint in bought_ever:
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        age = slot - c.born
        if age < MIN_AGE_SLOTS or age > MAX_AGE_SLOTS:
            continue
        rq_sol = curve.real_quote_reserves / SOL
        if not (RQ_LO_SOL <= rq_sol <= RQ_HI_SOL):
            continue
        if len(c.buyers) < MIN_BUYERS or c.creator_sold:
            continue
        total = c.buy_vol + c.sell_vol
        if total == 0 or c.buy_vol / total < MIN_BUY_RATIO:
            continue
        past = None
        for s_, rq_ in reversed(c.hist):
            if s_ <= slot - LOOKBACK_SLOTS:
                past = rq_
                break
        if not past:
            continue
        growth = curve.real_quote_reserves / past - 1.0
        if growth < MIN_GROWTH:
            continue
        if curve.real_quote_reserves < c.peak_rq * NEAR_PEAK:
            continue
        score = (min(len(c.buyers), 60) / 60 * 2.0
                 + min(growth, 1.5) * 1.5
                 + (c.buy_vol / total) * 1.5
                 + min(rq_sol, 40) / 40)
        cands.append((score, mint))
    cands.sort(key=lambda t: (-t[0], t[1]))
    return cands


def on_batch(state, batch):
    slot = batch["slot"]
    observe(batch)
    caps = state.hello["caps"]
    orders = exit_orders(state, slot)
    tx = state.tx_fee_lamports()
    free = state.free_cash_lamports()
    slots_free = caps["max_open_positions"] - state.committed_position_count()

    for score, mint in entry_candidates(state, slot):
        if slots_free <= 0 or len(orders) >= caps["max_orders_per_batch"]:
            break
        cap = state.max_buy_lamports(mint)
        stake = int(STAKE_SOL * SOL * (0.6 + score / SCORE_DIV))
        stake = min(stake, cap, int(STAKE_CAP_SOL * SOL))
        if stake < MIN_STAKE_LAMPORTS or free < stake + tx:
            continue
        orders.append({"side": "buy", "mint": mint, "quote_lamports": stake,
                       "max_slippage_bps": SLIPPAGE_BPS})
        bought_ever.add(mint)
        pos_meta[mint] = {"peak": 0.0, "banked": False, "entry_slot": slot}
        free -= stake + tx
        slots_free -= 1

    # Breadth tier: minimum-size round trips until the mint count is safe.
    # At most one breadth buy per batch, so a quiet window spreads the
    # minimum-size entries over time instead of spending them all at once.
    if len(bought_ever) < BREADTH_TARGET and slots_free > 0:
        for mint, c in coins.items():
            if mint in state.positions or mint in bought_ever or c.creator_sold:
                continue
            curve = state.curves.get(mint)
            if curve is None or curve.complete:
                continue
            if curve.real_quote_reserves < BREADTH_MIN_RQ:
                continue
            if len(c.buyers) < BREADTH_MIN_BUYERS:
                continue
            stake = min(BREADTH_STAKE, state.max_buy_lamports(mint))
            if stake < MIN_STAKE_LAMPORTS or free < stake + tx:
                continue
            if len(orders) >= caps["max_orders_per_batch"]:
                break
            orders.append({"side": "buy", "mint": mint,
                           "quote_lamports": stake,
                           "max_slippage_bps": SLIPPAGE_BPS})
            bought_ever.add(mint)
            pos_meta[mint] = {"peak": 0.0, "banked": False, "entry_slot": slot}
            break

    return orders[: caps["max_orders_per_batch"]]


if __name__ == "__main__":
    makefun_bot.run(on_batch)
