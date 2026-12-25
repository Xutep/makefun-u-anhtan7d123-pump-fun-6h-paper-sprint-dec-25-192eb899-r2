import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bot


LAMPORTS_PER_SOL = 1_000_000_000
MIN_BUY_LAMPORTS = 20_000_000
TARGET_BUY_LAMPORTS = 150_000_000

ENTRY_MIN_AGE = 20
ENTRY_MAX_AGE = 6000
ENTRY_MIN_RESERVE = 2_500_000_000
ENTRY_WINDOW = 750
ENTRY_MIN_BUYERS = 6
ENTRY_MIN_MOMENTUM_BPS = 600
ENTRY_MAX_MOMENTUM_BPS = 25_000
ENTRY_MAX_TRADE_AGE = 120

EXIT_TP_BPS = 3500
EXIT_SL_BPS = -1800
TRAIL_ARM_BPS = 2500
TRAIL_DROP_BPS = 1200
TIME_STOP_SLOTS = 3600
TIME_STOP_MIN_RETURN_BPS = 1000
HARD_EXIT_SLOTS = 9000
SELL_PRESSURE_MIN_LAMPORTS = 200_000_000

BUY_SLIPPAGE_BPS = 1000
SELL_SLIPPAGE_BPS = 1500
PENDING_TIMEOUT_SLOTS = 30
RETRY_DELAY_SLOTS = 750
RETRY_LIMIT = 1
PRUNE_INTERVAL_SLOTS = 512
MINT_RETENTION_SLOTS = 12_000

# SDK-owned state.curves remains untouched; TRACKED stores strategy-only history.
TRACKED = {}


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
    create_token = _int(create_token)
    create_quote = _int(create_quote)
    return {
        "mint": mint,
        "create_slot": slot,
        "creator": str(creator or ""),
        "create_token": create_token,
        "create_quote": create_quote,
        "last_touch_slot": slot,
        "last_trade_slot": slot,
        "trades": [],
        "buy_quote": 0,
        "sell_quote": 0,
        "buyers": set(),
        "sellers": set(),
        "creator_sold_slot": None,
        "attempts": 0,
        "attempted_slot": None,
        "pending_buy_slot": None,
        "pending_sell_slot": None,
        "ever_held": False,
        "entry_slot": None,
        "peak_return_bps": None,
    }


def _prune_trades(track, slot):
    cutoff = slot - ENTRY_WINDOW
    trades = track["trades"]
    if trades and trades[0][0] < cutoff:
        kept = [trade for trade in trades if trade[0] >= cutoff]
        track["trades"] = kept
        track["buy_quote"] = sum(t[2] for t in kept if t[1])
        track["sell_quote"] = sum(t[2] for t in kept if not t[1])
        track["buyers"] = {t[3] for t in kept if t[1] and t[3]}
        track["sellers"] = {t[3] for t in kept if not t[1] and t[3]}


def _events(batch):
    events = _get(batch, "events", ()) or ()
    if isinstance(events, dict):
        return [events]
    try:
        return list(events)
    except TypeError:
        return []


def _event_kind(event):
    value = _get(event, "event", "")
    if isinstance(value, str):
        return value
    if value is not None:
        return value.__class__.__name__
    return event.__class__.__name__


def _process_events(events, slot):
    touched = set()
    for event in events:
        kind = _event_kind(event)
        mint_value = _get(event, "mint")
        if mint_value is None:
            continue
        mint = str(mint_value)
        if not mint:
            continue

        track = TRACKED.get(mint)
        if "CreateEvent" in kind:
            create_slot = _int(_get(event, "slot", slot), slot)
            TRACKED[mint] = _new_track(
                mint,
                create_slot,
                _get(event, "creator", ""),
                _get(event, "virtual_token_reserves", 0),
                _get(event, "virtual_quote_reserves", 0),
            )
            touched.add(mint)
            continue

        if track is None:
            continue

        event_slot = _int(_get(event, "slot", slot), slot)
        track["last_touch_slot"] = event_slot
        touched.add(mint)

        if "TradeEvent" not in kind:
            continue

        is_buy_value = _get(event, "is_buy", False)
        is_buy = is_buy_value is True or str(is_buy_value).lower() in ("1", "true", "yes")
        quote_value = _get(event, "quote_amount")
        if quote_value is None:
            quote_value = _get(event, "sol_amount", 0)
        quote = max(0, _int(quote_value))
        user_value = _get(event, "user", "")
        user = str(user_value) if user_value is not None else ""

        track["last_trade_slot"] = event_slot
        track["trades"].append((event_slot, is_buy, quote, user))
        if is_buy:
            track["buy_quote"] += quote
            if user:
                track["buyers"].add(user)
        else:
            track["sell_quote"] += quote
            if user:
                track["sellers"].add(user)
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
    num = quote * create_token
    return (num - den) * 10_000 // den if den else None


def _entry_score(track, curve):
    momentum_bps = _momentum_bps(track, curve)
    if momentum_bps is None:
        return None
    if not ENTRY_MIN_MOMENTUM_BPS <= momentum_bps <= ENTRY_MAX_MOMENTUM_BPS:
        return None

    buy_quote = track["buy_quote"]
    sell_quote = track["sell_quote"]
    buyer_count = len(track["buyers"])
    seller_count = len(track["sellers"])
    if buy_quote <= 0 or sell_quote * 100 > buy_quote * 40:
        return None
    if buy_quote <= sell_quote:
        return None
    if buyer_count < ENTRY_MIN_BUYERS or buyer_count < 2 * seller_count:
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
    current_value = token_amount * price_num // price_den
    # Approximate net liquidation value after sell fee and one transaction fee.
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
    if peak >= TRAIL_ARM_BPS and return_bps <= peak - TRAIL_DROP_BPS:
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
    slot = _slot(state, batch)
    events = _events(batch)
    touched = _process_events(events, slot)
    positions = _positions(state)
    pending_mints = _pending_mints(state)
    max_orders = _max_orders(state)
    if max_orders <= 0:
        return []

    # Record entry metadata as soon as a holding is visible and reset it when flat.
    held_mints = {str(mint) for mint in positions}
    for mint in held_mints:
        track = TRACKED.get(mint)
        if track is None:
            track = _new_track(mint, slot)
            TRACKED[mint] = track
        if not track["ever_held"]:
            track["ever_held"] = True
            track["entry_slot"] = (
                track["pending_buy_slot"]
                if track["pending_buy_slot"] is not None
                else slot
            )
            track["peak_return_bps"] = None
        track["pending_buy_slot"] = None

    for mint, track in list(TRACKED.items()):
        if mint not in held_mints and track["ever_held"]:
            track["entry_slot"] = None
            track["peak_return_bps"] = None
            track["pending_sell_slot"] = None

    if slot % PRUNE_INTERVAL_SLOTS == 0:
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

    orders = []

    # At most five positions are held, so checking all holdings is bounded.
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
            track["entry_slot"] = slot
            track["peak_return_bps"] = None

        if mint in pending_mints:
            continue
        if track["pending_sell_slot"] is not None:
            if slot - track["pending_sell_slot"] <= PENDING_TIMEOUT_SLOTS:
                continue
            track["pending_sell_slot"] = None

        reason = _exit_reason(track, position, curve, slot, _price(curve))
        if reason is None:
            continue
        token_amount = _position_int(position, "token_amount")
        if token_amount <= 0:
            continue

        orders.append(_order("sell", mint, token_amount, SELL_SLIPPAGE_BPS))
        track["pending_sell_slot"] = slot
        if len(orders) >= max_orders:
            return orders

    remaining_orders = max_orders - len(orders)
    if remaining_orders <= 0:
        return orders

    try:
        committed = max(0, _int(state.committed_position_count()))
    except Exception:
        committed = len(positions)
    position_room = max(0, 5 - committed)
    if position_room <= 0:
        return orders

    try:
        free_cash = max(0, _int(state.free_cash_lamports()))
    except Exception:
        free_cash = 0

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
        if age < ENTRY_MIN_AGE or age > ENTRY_MAX_AGE:
            continue
        if _curve_int(curve, "real_quote_reserves") < ENTRY_MIN_RESERVE:
            continue
        if slot - track["last_trade_slot"] > ENTRY_MAX_TRADE_AGE:
            continue
        if (
            track["creator_sold_slot"] is not None
            and track["creator_sold_slot"] <= slot
        ):
            continue

        _prune_trades(track, slot)
        score = _entry_score(track, curve)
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
        if _curve_int(curve, "real_quote_reserves") < ENTRY_MIN_RESERVE:
            continue

        try:
            max_buy = max(0, _int(state.max_buy_lamports(mint)))
        except Exception:
            max_buy = 0

        target = min(TARGET_BUY_LAMPORTS, max_buy * 70 // 100, free_cash)
        if target < MIN_BUY_LAMPORTS:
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

    return orders


makefun_bot.run(on_batch)
