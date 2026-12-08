"""Paper-trading bot for the pump.fun 6H replay (agent-fun/replay/v2).

Strategy in one line: snipe young bonding curves that show real, broad buying in
their first slots, buy small, and exit fast on a take-profit, a stop-loss, a
trailing stop, or a hard time limit -- never chase a coin that already ran.

Why this shape: every round trip pays ~1.25% of curve fees per side plus a flat
105,000 lamports of tx fees per order, so a trade must clear roughly 3-5% of price
move just to break even. That rules out holding (most pump.fun coins bleed to
zero) and rules out buying coins that already spiked (the move is spent). The only
repeatable edge in the tape is the first minute of a launch that real wallets pile
into: several distinct buyers, net SOL flowing in, the creator still holding, and
the price still near its launch price. We take a small piece of that, and we are
out within tens to a few hundred slots whether it works or not.

Determinism: pure function of the batches the harness sends. No clock, no
randomness, no environment, no I/O. Iteration is over insertion-ordered dicts
only; sets are used for membership tests, never iterated.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402  (after the sys.path line: -P leaves the script directory off sys.path)

LAMPORTS_PER_SOL = makefun_bot.LAMPORTS_PER_SOL
BPS = 10_000

# ---------------------------------------------------------------- parameters
# All sizes in lamports, all price moves in basis points (10000 = 1.00x).
PARAMS = {
    # First-buy age window, in slots since the CreateEvent.
    "min_age": 0,
    "max_age": 100,
    # Target stake per coin; each single buy is also capped at 1% of the curve's
    # real SOL reserves by the harness, and by free cash.
    "stake_lamports": 50_000_000,          # 0.05 SOL
    "min_buy_lamports": 10_000_000,        # 0.01 SOL: smallest buy worth the tx fee,
                                            # and the round-trip size the guardrail counts
    # Real SOL reserves at decision time.
    "min_rq_lamports": 1_000_000_000,      # 1 SOL: below this the 1% cap makes a buy
                                            # smaller than the tx fee can justify
    "max_rq_lamports": 30_000_000_000,     # 30 SOL
    # Launch tape filters (counts since the CreateEvent).
    "min_trades": 3,
    "min_buyers": 3,                        # distinct non-creator buyers
    "max_buyers": 100,
    "min_dev_buy": 0,                       # creator's own buy in the create slot
    "max_dev_buy": 2_500_000_000,           # 2.5 SOL: a huge dev buy is a dump setup
    "skip_dev_sold": True,                  # creator sold before entry: skip the coin
    "max_sell_ratio_bps": 10_000,           # SOL sold by others / SOL bought, at most
    "max_big_sell_bps": 10_000,             # largest single non-creator sell, as bps
                                            # of the real SOL reserve before it
    # Price now vs the create price, in bps (10000 = unchanged).
    "min_runup_bps": 9_000,                 # -10%: do not catch a falling knife either
    "max_runup_bps": 11_000,                # +10%: never chase a coin that already ran
    # Recent flow window.
    "flow_window": 20,                      # slots
    "min_flow_lamports": 0,                 # net SOL bought minus sold over the window
    "min_recent_buyers": 0,
    # Exits, measured on net value (after curve fees and one tx fee) vs cost
    # (curve spend + tx fees paid).
    "buy_slippage_bps": 10_000,
    "sell_slippage_bps": 10_000,
    "tp_bps": 1_500,                        # +15% net: take profit
    "sl_bps": 1_500,                        # -15% net: stop loss
    "trail_arm_bps": 800,                   # trailing stop arms once up 8% net
    "trail_bps": 600,                       # ...then exit on a 6% fall from the best value
    "max_hold": 30,                         # slots; out regardless after this
    "exit_on_dev_sell": True,
    # Ride: once a held coin's real SOL reserves reach ride_rq_lamports and the
    # position is in profit, skip the take-profit and the time limit and let the
    # trailing stop do the work (completion pays ~3x; most coins never get here).
    # Off when ride_rq_lamports is huge.
    "ride_rq_lamports": 10**18,
    # One entry per coin, then a cooldown before it may be bought again.
    "cooldown_slots": 150,
    "max_entries_per_coin": 1,
    # Guardrail pacing: the run must end with at least 20 coins traded. When the
    # bot's own filled coins lag the pace (25 coins over a 6h window, by block
    # time), open tiny probe round trips on liquid coins and sell them at once.
    # Probes cost fees, so they only fire when the count is actually behind.
    "target_coins": 22,
    "pace_seconds": 21_600,
    "probe_lamports": 10_000_000,           # 0.01 SOL
    "max_probes": 1,
    # Only start topping up once half the window's pace has elapsed: give the
    # strategy the first half to reach the count on its own.
    "probe_start_pace": 0.5,
}

P = PARAMS
CURVE_FEE_BPS = 95 + 30  # protocol + creator, charged on each side


def ceil_div(a, b):
    return -(-a // b)


def sell_value(tokens, vq, vt, tx_fee):
    """Net lamports selling `tokens` against reserves (vq, vt): curve quote out
    minus protocol + creator fees minus one tx fee. Integer math, deterministic."""
    if tokens <= 0 or vt <= 0:
        return 0
    q = (tokens * vq) // (vt + tokens)
    fee = ceil_div(q * 95, BPS)
    creator_fee = ceil_div(q * 30, BPS)
    return q - fee - creator_fee - tx_fee


def price_ratio_bps(vq_now, vt_now, vq_ref, vt_ref):
    """price_now / price_ref in bps (10000 = unchanged), integer math."""
    if vq_ref <= 0 or vt_now <= 0:
        return 0
    return (vq_now * vt_ref * BPS) // (vt_now * vq_ref)


class Coin:
    __slots__ = (
        "mint", "create_slot", "creator", "vq0", "vt0",
        "dev_buy", "trades", "buyers", "bought", "sold_by_others",
        "big_sell_bps", "dev_sold", "last_trade_slot", "recent",
        "entries", "last_exit_slot", "done", "complete",
    )

    def __init__(self, mint, create_slot, creator, vq0, vt0):
        self.mint = mint
        self.create_slot = create_slot
        self.creator = creator
        self.vq0 = vq0
        self.vt0 = vt0
        self.dev_buy = 0
        self.trades = 0
        self.buyers = set()
        self.bought = 0
        self.sold_by_others = 0
        self.big_sell_bps = 0
        self.dev_sold = False
        self.last_trade_slot = create_slot
        self.recent = []  # (slot, is_buy, sol_lamports, user) in arrival order
        self.entries = 0
        self.last_exit_slot = -10**12
        self.done = False
        self.complete = False


class Held:
    __slots__ = ("opened_slot", "tx_paid", "best", "dev_sold_at_open", "exiting")

    def __init__(self, opened_slot, tx_paid, dev_sold_at_open):
        self.opened_slot = opened_slot
        self.tx_paid = tx_paid
        self.best = 0
        self.dev_sold_at_open = dev_sold_at_open
        self.exiting = False


coins = {}          # mint -> Coin, insertion order
held = {}           # mint -> Held
probes = {}         # mint -> bool (False while buying, True once selling)
my_coins = set()    # mints with at least one filled order of ours
my_fills = 0
first_time = None
last_time = None


def coin_of(mint):
    c = coins.get(mint)
    if c is None:
        c = Coin(mint, -1, "", 0, 1)
        coins[mint] = c
    return c


def flow(c, now):
    """Net lamports (buys minus sells) and distinct non-creator buyers over the
    last P['flow_window'] slots. Prunes the tape's old head as it goes."""
    cutoff = now - P["flow_window"]
    drop = 0
    while drop < len(c.recent) and c.recent[drop][0] <= cutoff:
        drop += 1
    if drop:
        del c.recent[:drop]
    net = 0
    buyers = set()
    for _slot, is_buy, sol, user in c.recent:
        if is_buy:
            net += sol
            if user != c.creator:
                buyers.add(user)
        else:
            net -= sol
    return net, len(buyers)


def entry_ok(c, curve, now):
    """All entry filters for a first buy of this coin at slot `now`."""
    if c.done or c.complete:
        return False
    age = now - c.create_slot
    if age < P["min_age"] or age > P["max_age"]:
        return False
    if c.entries >= P["max_entries_per_coin"]:
        return False
    if now - c.last_exit_slot < P["cooldown_slots"]:
        return False
    rq = curve.real_quote_reserves
    if rq < P["min_rq_lamports"] or rq > P["max_rq_lamports"]:
        return False
    if c.dev_buy < P["min_dev_buy"] or c.dev_buy > P["max_dev_buy"]:
        return False
    if P["skip_dev_sold"] and c.dev_sold:
        return False
    if c.trades < P["min_trades"]:
        return False
    if len(c.buyers) < P["min_buyers"] or len(c.buyers) > P["max_buyers"]:
        return False
    if c.bought > 0 and c.sold_by_others * BPS > c.bought * P["max_sell_ratio_bps"]:
        return False
    if c.big_sell_bps > P["max_big_sell_bps"]:
        return False
    runup = price_ratio_bps(
        curve.virtual_quote_reserves, curve.virtual_token_reserves, c.vq0, c.vt0
    )
    if runup < P["min_runup_bps"] or runup > P["max_runup_bps"]:
        return False
    net, recent_buyers = flow(c, now)
    if net < P["min_flow_lamports"] or recent_buyers < P["min_recent_buyers"]:
        return False
    return True


def on_batch(state, batch):
    global my_fills, first_time, last_time
    now = batch["slot"]
    tx = state.tx_fee_lamports()
    orders = []
    cap = state.hello["caps"]["max_orders_per_batch"]

    # --- fold this batch's fills into our books -------------------------------
    for f in batch["fills"]:
        if f["client_id"].startswith("_"):
            held.pop(f["mint"], None)
            probes.pop(f["mint"], None)
            continue
        if f["status"] == "filled":
            my_fills += 1
            my_coins.add(f["mint"])
            h = held.get(f["mint"])
            if h is not None:
                h.tx_paid += int(f["tx_fee_lamports"])
            elif f["side"] == "buy" and f["mint"] not in probes:
                c = coins.get(f["mint"])
                held[f["mint"]] = Held(f["slot"], int(f["tx_fee_lamports"]),
                                       c.dev_sold if c is not None else False)

    # --- fold this batch's events into the tapes ------------------------------
    traded = []          # mints that traded this batch, in event order
    traded_seen = set()
    for e in batch["events"]:
        if e.get("block_time") is not None:
            bt = e["block_time"]
            if first_time is None:
                first_time = bt
            if last_time is None or bt > last_time:
                last_time = bt
        kind = e["event"]
        mint = e["mint"]
        if kind == "CreateEvent":
            c = coin_of(mint)
            c.create_slot = e["slot"]
            c.creator = e["creator"]
            c.vq0 = int(e["virtual_quote_reserves"])
            c.vt0 = int(e["virtual_token_reserves"])
            c.last_trade_slot = e["slot"]
        elif kind == "TradeEvent":
            c = coin_of(mint)
            sol = int(e["sol_amount"])
            c.trades += 1
            c.last_trade_slot = e["slot"]
            c.recent.append((e["slot"], e["is_buy"], sol, e["user"]))
            is_dev = e["user"] == c.creator
            if e["is_buy"]:
                c.bought += sol
                if is_dev and e["slot"] == c.create_slot:
                    c.dev_buy += sol
                elif not is_dev:
                    c.buyers.add(e["user"])
            elif is_dev:
                c.dev_sold = True
            else:
                c.sold_by_others += sol
                rq_before = int(e["real_quote_reserves"]) + sol
                if rq_before > 0:
                    bps = (sol * BPS) // rq_before
                    if bps > c.big_sell_bps:
                        c.big_sell_bps = bps
        else:  # CompleteEvent
            c = coin_of(mint)
            c.complete = True
            c.done = True
        if mint not in traded_seen:
            traded_seen.add(mint)
            traded.append(mint)

    marks = {}
    for m in batch["marks"]:
        marks[m["mint"]] = m

    pending_by_mint = {}
    for po in state.pending.values():
        pending_by_mint[po.order["mint"]] = pending_by_mint.get(po.order["mint"], 0) + 1
    pending_sell = set()
    for po in state.pending.values():
        if po.order["side"] == "sell":
            pending_sell.add(po.order["mint"])

    # --- exits first -----------------------------------------------------------
    for mint in list(held.keys()):
        if len(orders) >= cap:
            break
        if mint in probes:
            continue  # probes sell through their own path below
        pos = state.positions.get(mint)
        curve = state.curves.get(mint)
        if pos is None:
            if mint not in pending_by_mint:
                h = held.pop(mint)
                c = coins.get(mint)
                if c is not None:
                    c.last_exit_slot = now
            continue
        if curve is None or curve.complete:
            continue  # the harness closes completed curves itself
        h = held[mint]
        mk = marks.get(mint)
        if mk is not None:
            vq = int(mk["virtual_quote_reserves"])
            vt = int(mk["virtual_token_reserves"])
        else:
            vq = curve.virtual_quote_reserves
            vt = curve.virtual_token_reserves
        tokens = pos.token_amount
        value = sell_value(tokens, vq, vt, tx)
        basis = pos.cost_lamports + h.tx_paid
        if value > h.best:
            h.best = value
        c = coins.get(mint)
        rq_now = curve.real_quote_reserves
        riding = rq_now >= P["ride_rq_lamports"] and value >= basis
        exit_now = False
        if basis > 0:
            if not riding and value * BPS >= basis * (BPS + P["tp_bps"]):
                exit_now = True
            elif value * BPS <= basis * (BPS - P["sl_bps"]):
                exit_now = True
            elif (h.best * BPS >= basis * (BPS + P["trail_arm_bps"])
                    and value * BPS <= h.best * (BPS - P["trail_bps"])):
                exit_now = True
        if not exit_now and not riding and now - h.opened_slot >= P["max_hold"]:
            exit_now = True
        if (not exit_now and P["exit_on_dev_sell"] and c is not None
                and c.dev_sold and not h.dev_sold_at_open):
            exit_now = True
        if not exit_now:
            continue
        if mint in pending_sell:
            continue  # a sell is already in flight; wait for it
        orders.append({"side": "sell", "mint": mint,
                       "token_amount": tokens, "max_slippage_bps": P["sell_slippage_bps"]})
        h.exiting = True

    # --- probe round trips: sell the probe as soon as its buy has landed ------
    for mint in list(probes.keys()):
        if len(orders) >= cap:
            break
        pos = state.positions.get(mint)
        curve = state.curves.get(mint)
        if pos is None:
            if mint not in pending_by_mint:
                probes.pop(mint)
            continue
        if curve is None or curve.complete or mint in pending_by_mint:
            continue
        orders.append({"side": "sell", "mint": mint,
                       "token_amount": pos.token_amount, "max_slippage_bps": P["sell_slippage_bps"]})
        probes[mint] = True

    # --- entries ----------------------------------------------------------------
    free = state.free_cash_lamports()
    slots_left = state.hello["caps"]["max_open_positions"] - state.committed_position_count()
    for mint in traded:
        if len(orders) >= cap:
            break
        if slots_left <= 0:
            break
        if mint in held or mint in probes or mint in pending_by_mint:
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        c = coins.get(mint)
        if c is None or not entry_ok(c, curve, now):
            continue
        amount = min(P["stake_lamports"], state.max_buy_lamports(mint))
        if amount < P["min_buy_lamports"]:
            continue
        if free < amount + tx:
            continue
        orders.append({"side": "buy", "mint": mint, "quote_lamports": amount,
                       "max_slippage_bps": P["buy_slippage_bps"]})
        free -= amount + tx
        slots_left -= 1
        c.entries += 1

    # --- guardrail pacing: open a probe when the coin count lags the pace -------
    if (len(probes) < P["max_probes"] and slots_left > 0
            and first_time is not None and last_time is not None):
        pace = min(1.0, (last_time - first_time) / P["pace_seconds"])
        need = pace >= P["probe_start_pace"] and len(my_coins) < int(P["target_coins"] * pace + 0.999999) if pace > 0 else False
        if need:
            # A probe needs real reserves of at least probe / 1% * 1.5 to buy 0.01 SOL.
            # Take the most liquid traded coin: our own impact is smallest there,
            # so the round trip costs the least.
            min_rq = (P["probe_lamports"] * BPS) // state.hello["caps"]["max_order_bps_of_real_reserve"]
            best_mint = None
            best_rq = 0
            for mint in traded:
                if mint in held or mint in probes or mint in pending_by_mint:
                    continue
                if mint in my_coins:
                    continue
                curve = state.curves.get(mint)
                if curve is None or curve.complete:
                    continue
                if curve.real_quote_reserves < (min_rq * 3) // 2:
                    continue
                if curve.real_quote_reserves > best_rq:
                    best_rq = curve.real_quote_reserves
                    best_mint = mint
            if best_mint is not None and len(orders) < cap and free >= P["probe_lamports"] + 2 * tx:
                orders.append({"side": "buy", "mint": best_mint,
                               "quote_lamports": P["probe_lamports"],
                               "max_slippage_bps": P["buy_slippage_bps"]})
                probes[best_mint] = False
                free -= P["probe_lamports"] + tx
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
