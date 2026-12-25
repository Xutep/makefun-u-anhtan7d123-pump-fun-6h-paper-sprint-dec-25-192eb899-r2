import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bot


LAMPORTS_PER_SOL = 1_000_000_000

BASE_MIN_BUY_LAMPORTS = 20_000_000
LOOSE_MIN_BUY_LAMPORTS = 12_000_000
TARGET_BUY_LAMPORTS = 150_000_000

BASE_ENTRY_MIN_AGE = 20
BASE_ENTRY_MAX_AGE = 6000
BASE_ENTRY_MIN_RESERVE = 2_500_000_000
LOOSE_ENTRY_MAX_AGE = 12_000
LOOSE_ENTRY_MIN_RESERVE = 1_200_000_000
ENTRY_WINDOW = 750
BASE_ENTRY_MIN_BUYERS = 6
LOOSE_ENTRY_MIN_BUYERS = 4
ENTRY_MIN_FLOW_LAMPORTS = 800_000_000
RELAXED_MIN_FLOW_LAMPORTS = 400_000_000
BASE_ENTRY_MIN_MOMENTUM_BPS = 600
LOOSE_ENTRY_MIN_MOMENTUM_BPS = 300
ENTRY_MAX_MOMENTUM_BPS = 25_000
BASE_MAX_SELL_BUY_PERCENT = 40
LOOSE_MAX_SELL_BUY_PERCENT = 55
ENTRY_MAX_TRADE_AGE = 120

EXIT_TP_BPS = 6000
EXIT_SL_BPS = -1800
TRAIL_ARM_BPS = 3000
TRAIL_DROP_BPS = 1500
TRAIL_TIGHT_ARM_BPS = 8000
TRAIL_TIGHT_DROP_BPS = 1000
TIME_STOP_SLOTS = 3600
TIME_STOP_MIN_RETURN_BPS = 1000
HARD_EXIT_SLOTS = 9000
SELL_PRESSURE_MIN_LAMPORTS = 200_000_000

BUY_SLIPPAGE_BPS = 1000
SELL_SLIPPAGE_BPS = 1500
PENDING_TIMEOUT_SLOTS = 30
RETRY_DELAY_SLOTS = 750
RETRY_LIMIT = 1
PRUNE_INTERVAL_SLOTS = 1024
MINT_RETENTION_SLOTS = 9000
LOOSEN_AFTER_SLOTS = 110_000

TRACKED = {}
PREV_HELD = set()
FIRST_SLOT = None
LAST_PRUNE_SLOT = None
DISTINCT_HELD = set()


def _int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _get(obj, key, default=None):
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _slot(state, batch):
    return _int(_get(state, "slot", _get(batch, "slot", 0)))


def _sdk_curve(state, mint):
    curves = _get(state, "curves", {})
    if isinstance(curves, dict):
        return curves.get(mint)
    try:
        return curves[mint]
    except (KeyError, TypeError, IndexError):
        return None


def _curve_int(curve, name, default=0):
    return _int(_get(curve, name, default), default)


def _new_track(mint, slot, creator="", create_token=0, create_quote=0):
    return {
        "mint": mint,
        "create_slot": slot,
        "creator": str(creator or ""),
        "create_token": _int(create_token),
        "create_quote": _int(create_quote),
        "last_touch_slot": slot,
        "last_trade_slot": slot,
        "trades": deque(),
        "buy_quote": 0,
        "sell_quote": 0,
        "buyers": {},
        "sellers": {},
        "creator_sold_slot": None,
        "attempts": 0,
        "attempted_slot": None,
        "pending_buy_slot": None,
        "pending_sell_slot": None,
        "ever_held": False,
        "entry_slot": None,
        "peak_return_bps": None,
    }


def _count_add(counts, user):
    if user:
        counts[user] = counts.get(user, 0) + 1


def _count_remove(counts, user):
    if not user:
        return
    count = counts.get(user, 0)
    if count <= 1:
        counts.pop(user, None)
    else:
        counts[user] = count - 1


def _prune_trades(track, slot):
    cutoff = slot - ENTRY_WINDOW
    trades = track["trades"]
    while trades and trades[0][0] < cutoff:
        trade_slot, is_buy, quote, user = trades.popleft()
        if is_buy:
            track["buy_quote"] -= quote
            _count_remove(track["buyers"], user)
        else:
            track["sell_quote"] -= quote
            _count_remove(track["sellers"], user)


def _process_events(events, slot):
    touched = set()
    for event in events:
        if not isinstance(event, dict):
            continue
        kind = event.get("event", "")
        if not isinstance(kind, str):
            kind = kind.__class__.__name__
        mint_value = event.get("mint")
        if mint_value is None:
            continue
        mint = str(mint_value)
        if not mint:
            continue

        if "CreateEvent" in kind:
            create_slot = _int(event.get("slot", slot), slot)
            TRACKED[mint] = _new_track(
                mint,
                create_slot,
                event.get("creator", ""),
                event.get("virtual_token_reserves", 0),
                event.get("virtual_quote_reserves", 0),
            )
            touched.add(mint)
            continue

        track = TRACKED.get(mint)
        if track is None:
            continue

        event_slot = _int(event.get("slot", slot), slot)
        track["last_touch_slot"] = event_slot
        touched.add(mint)

        if "TradeEvent" not in kind:
            continue

        is_buy_value = event.get("is_buy", False)
        is_buy = (
            is_buy_value is True
            or str(is_buy_value).lower() in ("1", "true", "yes")
        )
        quote_value = event.get("quote_amount")
        if quote_value is None:
            quote_value = event.get("sol_amount", 0)
        quote = max(0, _int(quote_value))
        user_value = event.get("user", "")
        user = str(user_value) if user_value is not None else ""

        track["last_trade_slot"] = event_slot
        track["trades"].append((event_slot, is_buy, quote, user))
        if is_buy:
            track["buy_quote"] += quote
            _count_add(track["buyers"], user)
        else:
            track["sell_quote"] += quote
            _count_add(track["sellers"], user)
            if user and user == track["creator"]:
                previous = track["creator_sold_slot"]
                if previous is None or event_slot > previous:
                    track["creator_sold_slot"] = event_slot

        _prune_trades(track, slot)

    return touched


def _state_complete(curve):
    value = _get(curve, "complete", False)
    return value is True or str(value).lower() in ("1", "true", "yes")


def _price(curve):
    if curve is None:
        return None
    token = _curve_int(curve, "virtual_token_reserves")
    quote = _curve_int(curve, "virtual_quote_reserves")
    if token <= 0 or quote <= 0:
        return None
    return quote, token


def _momentum_bps(track, curve):
    if curve is None:
        return None
    create_token = track["create_token"]
    create_quote = track["create_quote"]
    token = _curve_int(curve, "virtual_token_reserves")
    quote = _curve_int(curve, "virtual_quote_reserves")
    if min(create_token, create_quote, token, quote) <= 0:
        return None
    den = token * create_quote
    if den <= 0:
        return None
    return (quote * create_token - den) * 10_000 // den


def _entry_score(track, curve, loose):
    momentum_bps = _momentum_bps(track, curve)
    min_momentum = (
        LOOSE_ENTRY_MIN_MOMENTUM_BPS if loose else BASE_ENTRY_MIN_MOMENTUM_BPS
    )
    max_sell_percent = (
        LOOSE_MAX_SELL_BUY_PERCENT if loose else BASE_MAX_SELL_BUY_PERCENT
    )
    min_buyers = LOOSE_ENTRY_MIN_BUYERS if loose else BASE_ENTRY_MIN_BUYERS

    if momentum_bps is None:
        return None
    if momentum_bps < min_momentum or momentum_bps > ENTRY_MAX_MOMENTUM_BPS:
        return None

    buy_quote = track["buy_quote"]
    sell_quote = track["sell_quote"]
    buyer_count = len(track["buyers"])
    seller_count = len(track["sellers"])
    min_flow = RELAXED_MIN_FLOW_LAMPORTS if loose else ENTRY_MIN_FLOW_LAMPORTS
    if buy_quote < min_flow or sell_quote * 100 > buy_quote * max_sell_percent:
        return None
    if buy_quote <= sell_quote:
        return None
    if buyer_count < min_buyers or buyer_count < 2 * seller_count:
        return None

    reserve = max(1, _curve_int(curve, "real_quote_reserves"))
    flow_bps = (buy_quote - sell_quote) * 10_000 // reserve
    return momentum_bps * 1000 + flow_bps * 10 + buyer_count


def _positions(state):
    positions = _get(state, "positions", {})
    return positions if isinstance(positions, dict) else {}


def _position_int(position, name):
    return _int(_get(position, name, 0))


def _pending_mints(state):
    result = set()
    pending = _get(state, "pending", {})
    try:
        values = pending.values() if isinstance(pending, dict) else pending
        for value in values:
            order = _get(value, "order", value)
            mint = _get(order, "mint")
            if mint is not None:
                result.add(str(mint))
    except (TypeError, AttributeError):
        pass
    return result


def _order(side, mint, amount, slippage_bps):
    if side == "buy":
        return {
            "side": "buy",
            "mint": mint,
            "quote_lamports": int(amount),
            "max_slippage_bps": int(slippage_bps),
        }
    return {
        "side": "sell",
        "mint": mint,
        "token_amount": int(amount),
        "max_slippage_bps": int(slippage_bps),
    }


def _exit_reason(track, position, curve, slot, price):
    token_amount = _position_int(position, "token_amount")
    cost = _position_int(position, "cost_lamports")
    if token_amount <= 0 or cost <= 0 or price is None:
        return None

    price_num, price_den = price
    if price_num <= 0 or price_den <= 0:
        return None

    current_value = token_amount * price_num // price_den
    net_value = current_value * 9875 // 10_000
    net_value = max(0, net_value - 105_000)
    return_bps = (net_value - cost) * 10_000 // cost

    if track["entry_slot"] is None:
        pending_slot = track["pending_buy_slot"]
        track["entry_slot"] = pending_slot if pending_slot is not None else slot

    held_slots = max(0, slot - track["entry_slot"])
    peak = track["peak_return_bps"]
    if peak is None or return_bps > peak:
        peak = return_bps
        track["peak_return_bps"] = peak

    if return_bps >= EXIT_TP_BPS:
        return "take_profit"
    if return_bps <= EXIT_SL_BPS:
        return "stop_loss"
    trail_drop_bps = (
        TRAIL_TIGHT_DROP_BPS
        if peak >= TRAIL_TIGHT_ARM_BPS
        else TRAIL_DROP_BPS
    )
    if peak >= TRAIL_ARM_BPS and return_bps <= peak - trail_drop_bps:
        return "trailing_stop"
    if held_slots >= HARD_EXIT_SLOTS:
        return "hard_exit"
    if held_slots >= TIME_STOP_SLOTS and return_bps < TIME_STOP_MIN_RETURN_BPS:
        return "time_stop"

    creator_sold_slot = track["creator_sold_slot"]
    if creator_sold_slot is not None and creator_sold_slot > track["entry_slot"]:
        return "creator_sell"

    _prune_trades(track, slot)
    if (
        track["sell_quote"] > track["buy_quote"]
        and track["sell_quote"] >= SELL_PRESSURE_MIN_LAMPORTS
    ):
        return "sell_pressure"

    return None


def _max_orders(state):
    hello = _get(state, "hello", {})
    caps = _get(hello, "caps", {})
    return max(0, _int(_get(caps, "max_orders_per_batch", 0)))


def on_batch(state, batch):
    global FIRST_SLOT, LAST_PRUNE_SLOT, PREV_HELD

    slot = _int(_get(state, "slot", _get(batch, "slot", 0)))
    if FIRST_SLOT is None:
        FIRST_SLOT = slot

    raw_events = _get(batch, "events", ()) or ()
    if isinstance(raw_events, dict):
        events = (raw_events,)
    else:
        try:
            events = raw_events
        except TypeError:
            events = ()

    touched = _process_events(events, slot)
    positions = _positions(state)
    held_mints = {str(mint) for mint in positions}

    # Reset metadata only for positions that became flat since the last batch.
    for mint in PREV_HELD - held_mints:
        track = TRACKED.get(mint)
        if track is not None:
            track["entry_slot"] = None
            track["peak_return_bps"] = None
            track["pending_sell_slot"] = None

    pending_mints = _pending_mints(state)
    for mint in held_mints:
        track = TRACKED.get(mint)
        if track is None:
            track = _new_track(mint, slot)
            TRACKED[mint] = track
        if not track["ever_held"]:
            track["ever_held"] = True
            DISTINCT_HELD.add(mint)
            track["entry_slot"] = (
                track["pending_buy_slot"]
                if track["pending_buy_slot"] is not None
                else slot
            )
            track["peak_return_bps"] = None
        track["pending_buy_slot"] = None

    if LAST_PRUNE_SLOT is None or slot - LAST_PRUNE_SLOT >= PRUNE_INTERVAL_SLOTS:
        for mint, track in list(TRACKED.items()):
            if mint in touched:
                _prune_trades(track, slot)
            if (
                slot - track["last_touch_slot"] > MINT_RETENTION_SLOTS
                and mint not in held_mints
                and mint not in pending_mints
                and track["pending_buy_slot"] is None
                and track["pending_sell_slot"] is None
            ):
                del TRACKED[mint]
        LAST_PRUNE_SLOT = slot

    max_orders = _max_orders(state)
    if max_orders <= 0:
        PREV_HELD = held_mints
        return []

    orders = []
    for mint_value, position in sorted(positions.items(), key=lambda item: str(item[0])):
        mint = str(mint_value)
        curve = _sdk_curve(state, mint)
        if curve is not None and _state_complete(curve):
            continue

        track = TRACKED.get(mint)
        if track is None:
            track = _new_track(mint, slot)
            TRACKED[mint] = track
            track["ever_held"] = True
            DISTINCT_HELD.add(mint)
            track["entry_slot"] = slot
            track["peak_return_bps"] = None

        if mint in pending_mints:
            continue
        if track["pending_sell_slot"] is not None:
            if slot - track["pending_sell_slot"] <= PENDING_TIMEOUT_SLOTS:
                continue
            track["pending_sell_slot"] = None

        if track["entry_slot"] is None:
            track["entry_slot"] = slot
        reason = _exit_reason(track, position, curve, slot, _price(curve))
        if reason is None:
            continue

        token_amount = _position_int(position, "token_amount")
        if token_amount <= 0:
            continue

        orders.append(_order("sell", mint, token_amount, SELL_SLIPPAGE_BPS))
        track["pending_sell_slot"] = slot
        if len(orders) >= max_orders:
            PREV_HELD = held_mints
            return orders

    remaining_orders = max_orders - len(orders)
    if remaining_orders <= 0:
        PREV_HELD = held_mints
        return orders

    try:
        committed = max(0, _int(state.committed_position_count()))
    except Exception:
        committed = len(positions)
    position_room = max(0, 5 - committed)
    if position_room <= 0:
        PREV_HELD = held_mints
        return orders

    try:
        free_cash = max(0, _int(state.free_cash_lamports()))
    except Exception:
        free_cash = 0

    loose = (
        slot - FIRST_SLOT > LOOSEN_AFTER_SLOTS
        and len(DISTINCT_HELD) < 20
    )
    min_age = BASE_ENTRY_MIN_AGE
    max_age = LOOSE_ENTRY_MAX_AGE if loose else BASE_ENTRY_MAX_AGE
    min_reserve = LOOSE_ENTRY_MIN_RESERVE if loose else BASE_ENTRY_MIN_RESERVE
    min_buy = LOOSE_MIN_BUY_LAMPORTS if loose else BASE_MIN_BUY_LAMPORTS

    candidates = []
    for mint in touched:
        track = TRACKED.get(mint)
        if track is None or track["ever_held"] or mint in held_mints or mint in pending_mints:
            continue

        if track["pending_buy_slot"] is not None:
            if slot - track["pending_buy_slot"] <= PENDING_TIMEOUT_SLOTS:
                continue
            track["pending_buy_slot"] = None

        if track["attempted_slot"] is not None:
            if track["attempts"] > RETRY_LIMIT:
                continue
            if slot - track["attempted_slot"] < RETRY_DELAY_SLOTS:
                continue

        curve = _sdk_curve(state, mint)
        if curve is None or _state_complete(curve):
            continue

        created_slot = _curve_int(curve, "created_slot", track["create_slot"])
        age = slot - created_slot
        if age < min_age or age > max_age:
            continue
        if _curve_int(curve, "real_quote_reserves") < min_reserve:
            continue
        if slot - track["last_trade_slot"] > ENTRY_MAX_TRADE_AGE:
            continue
        if track["creator_sold_slot"] is not None:
            continue

        _prune_trades(track, slot)
        score = _entry_score(track, curve, loose)
        if score is not None:
            candidates.append((score, mint))

    candidates.sort(key=lambda item: (-item[0], item[1]))

    buys_made = 0
    for _, mint in candidates:
        if buys_made >= 2 or remaining_orders <= 0 or position_room <= 0:
            break
        curve = _sdk_curve(state, mint)
        if curve is None or _state_complete(curve):
            continue
        if _curve_int(curve, "real_quote_reserves") < min_reserve:
            continue

        try:
            max_buy = max(0, _int(state.max_buy_lamports(mint)))
        except Exception:
            max_buy = 0

        target = min(TARGET_BUY_LAMPORTS, max_buy * 70 // 100, free_cash)
        if target < min_buy:
            continue

        try:
            tx_fee = max(0, _int(state.tx_fee_lamports()))
        except Exception:
            tx_fee = 105_000
        if free_cash < target + tx_fee:
            continue

        orders.append(_order("buy", mint, target, BUY_SLIPPAGE_BPS))
        track = TRACKED[mint]
        track["pending_buy_slot"] = slot
        track["attempted_slot"] = slot
        track["attempts"] += 1
        free_cash -= target + tx_fee
        position_room -= 1
        remaining_orders -= 1
        buys_made += 1

    PREV_HELD = held_mints
    return orders


makefun_bot.run(on_batch)
