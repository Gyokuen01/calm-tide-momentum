"""Calm Tide Momentum: live paper-trading bot for predicted-crypto-race-01.

Strategy in one paragraph: for BTC, ETH and SOL, compare a 3-hour EMA with a
12-hour EMA on 15-minute Coinbase closes. Fast above slow means hold a long
perpetual position worth 10% of equity; fast below slow means hold the same
size short. Gross exposure therefore never exceeds 30% of the 100k paper
account, which keeps the gamma=10 MPPM variance penalty small while still
letting a real trend move the score. Entries are staged in three tranches
thirty minutes apart to soften timing risk, positions are flattened shortly
before the deadline, and a hard equity floor flattens everything and halts
the bot if the race goes badly wrong.

Every order is tagged mf1.<commit8>.<n> for repo-to-tape attribution. The
API key comes from the environment and is never written to disk or logs.
State (order counter, tranche progress, halt flag) lives in a JSON file so
a restart resumes instead of double-trading.

Environment:
  CT_API_KEY        predicted.gg agent key (required unless DRY_RUN=1)
  RACE_COMMIT8      first 8 hex chars of the submitted commit SHA
  PREDICTED_API_URL API base, default https://api.predicted.gg
  STATE_PATH        state JSON path, default ./calm-tide-state.json
  POLL_SEC          seconds between ticks, default 1800
  WEIGHT            per-symbol target weight, default 0.10
  DEADLINE_ISO      race end, default 2026-12-23T12:00:00Z
  DRY_RUN           1 = print decisions, place nothing
  ONCE              1 = single tick then exit
"""

import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

API_BASE = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
COMMIT8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
STATE_PATH = os.environ.get("STATE_PATH", "./calm-tide-state.json")
POLL_SEC = max(60, int(os.environ.get("POLL_SEC", "1800")))
WEIGHT = float(os.environ.get("WEIGHT", "0.10"))
DEADLINE_ISO = os.environ.get("DEADLINE_ISO", "2026-12-23T12:00:00Z")
DRY_RUN = os.environ.get("DRY_RUN", "") == "1"
ONCE = os.environ.get("ONCE", "") == "1"
EQUITY_FLOOR = 99200.0
MIN_TRADE_USD = 150.0
HYSTERESIS = 0.0005
TRANCHES = 3
FLATTEN_BEFORE_SEC = 25 * 60

# spot symbol -> (perp symbol on predicted.gg, coinbase product)
UNIVERSE = {
    "BTC": ("BTC-PERP.HYPERLIQUID", "BTC-USD"),
    "ETH": ("ETH-PERP.HYPERLIQUID", "ETH-USD"),
    "SOL": ("SOL-PERP.HYPERLIQUID", "SOL-USD"),
}


def log(message):
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"[{stamp}] {message}", flush=True)


def http_json(url, payload=None, api_key=None, timeout=25):
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {"Accept": "application/json", "User-Agent": "calm-tide-momentum/1.0"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    if api_key:
        headers["Authorization"] = "Bearer " + api_key
    request = urllib.request.Request(
        url, data=body, headers=headers, method="GET" if body is None else "POST"
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:300]
        raise RuntimeError(f"HTTP {exc.code} {url}: {detail}") from exc


def coinbase_closes(product):
    url = (
        "https://api.exchange.coinbase.com/products/"
        + product
        + "/candles?granularity=900"
    )
    rows = http_json(url, timeout=20)
    rows = sorted(rows, key=lambda row: row[0])
    return [float(row[4]) for row in rows]


def ema_last(values, span):
    alpha = 2.0 / (span + 1.0)
    current = values[0]
    for value in values[1:]:
        current = alpha * value + (1.0 - alpha) * current
    return current


def signal_gap(closes):
    """Relative gap between the 3h and 12h EMAs; sign is the direction."""
    fast = ema_last(closes, 12)
    slow = ema_last(closes, 48)
    return fast / slow - 1.0


def target_direction(gap, current_direction):
    if gap > HYSTERESIS:
        return 1
    if gap < -HYSTERESIS:
        return -1
    if current_direction == 0:
        # Flat with a near-zero gap: still take the sign of the gap so the
        # staged entry runs and the race activity gate is met honestly.
        return 1 if gap >= 0 else -1
    return current_direction


def load_state():
    try:
        with open(STATE_PATH, "r", encoding="utf-8") as handle:
            state = json.load(handle)
    except (OSError, ValueError):
        state = {}
    state.setdefault("seq", 0)
    state.setdefault("orders", 0)
    state.setdefault("halted", False)
    state.setdefault("flattened", False)
    state.setdefault("perp_ok", True)
    state.setdefault("direction", {})
    state.setdefault("tranches", {})
    return state


def save_state(state):
    tmp_path = STATE_PATH + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as handle:
        json.dump(state, handle, indent=2, sort_keys=True)
    os.replace(tmp_path, STATE_PATH)


def parse_deadline():
    text = DEADLINE_ISO.replace("Z", "+00:00")
    return datetime.fromisoformat(text)


def place_order(state, api_key, symbol, side, qty):
    state["seq"] += 1
    client_id = f"mf1.{COMMIT8}.{state['seq']}"
    save_state(state)
    payload = {
        "client_order_id": client_id,
        "symbol": symbol,
        "asset_class": "crypto",
        "side": side,
        "type": "market",
        "qty": f"{qty:.6f}",
        "time_in_force": "gtc",
    }
    if DRY_RUN:
        log(f"DRY {side} {qty:.6f} {symbol} id={client_id}")
        state["orders"] += 1
        save_state(state)
        return {"status": "dry-run"}
    accepted = http_json(API_BASE + "/v1/orders", payload=payload, api_key=api_key)
    order = accepted.get("order", {}) if isinstance(accepted, dict) else {}
    state["orders"] += 1
    save_state(state)
    log(
        f"{side} {qty:.6f} {symbol} id={client_id} "
        f"status={order.get('status', 'accepted')} "
        f"filled={order.get('filled_qty', '?')} fees={order.get('fees', '?')}"
    )
    return order


def fetch_account_and_positions(api_key):
    if DRY_RUN and not api_key:
        return 100000.0, {}
    account = http_json(API_BASE + "/v1/account", api_key=api_key)
    equity = float(account.get("equity") or 0.0)
    listing = http_json(API_BASE + "/v1/positions", api_key=api_key)
    positions = {}
    for item in listing.get("items", []):
        positions[str(item.get("symbol"))] = float(item.get("qty") or 0.0)
    return equity, positions


def trade_toward(state, api_key, base, perp_symbol, price, equity, held_qty, target_weight):
    """Move one symbol toward its target weight; returns True if an order went out."""
    target_value = target_weight * equity
    held_value = held_qty * price
    delta = target_value - held_value
    closing = target_weight == 0.0 and held_qty != 0.0
    if abs(delta) < MIN_TRADE_USD and not closing:
        return False
    if abs(delta) < 25.0:
        return False
    qty = abs(delta) / price
    side = "buy" if delta > 0 else "sell"
    symbol = perp_symbol if state["perp_ok"] else base + "-USD"
    if not state["perp_ok"] and target_weight < 0:
        # Spot fallback cannot short: a short signal simply means flat.
        if held_qty <= 0:
            return False
        qty = held_qty
        side = "sell"
    try:
        place_order(state, api_key, symbol, side, qty)
    except RuntimeError as exc:
        if state["perp_ok"] and symbol == perp_symbol:
            log(f"perp order refused ({exc}); falling back to spot long/flat")
            state["perp_ok"] = False
            save_state(state)
            return trade_toward(state, api_key, base, perp_symbol, price, equity, held_qty, target_weight)
        raise
    return True


def run_tick(state, api_key):
    equity, positions = fetch_account_and_positions(api_key)
    if equity <= 0:
        raise RuntimeError("equity unavailable")
    now = datetime.now(timezone.utc)
    seconds_left = (parse_deadline() - now).total_seconds()
    log(f"tick equity={equity:.2f} orders={state['orders']} halted={state['halted']}")

    must_flatten = state["halted"] or equity <= EQUITY_FLOOR or seconds_left <= FLATTEN_BEFORE_SEC
    if equity <= EQUITY_FLOOR and not state["halted"]:
        log(f"equity floor hit ({equity:.2f} <= {EQUITY_FLOOR}); flattening and halting")
        state["halted"] = True
        save_state(state)

    for base, (perp_symbol, product) in UNIVERSE.items():
        closes = coinbase_closes(product)
        price = closes[-1]
        gap = signal_gap(closes)
        held_qty = positions.get(perp_symbol, 0.0) + positions.get(base + "-USD", 0.0)
        current_direction = 0
        if held_qty > 0:
            current_direction = 1
        elif held_qty < 0:
            current_direction = -1
        direction = target_direction(gap, current_direction)
        previous = state["direction"].get(base, 0)
        if direction != previous:
            state["tranches"][base] = 0
            state["direction"][base] = direction
        log(f"{base} price={price:.2f} gap={gap:+.5f} dir={direction:+d} held={held_qty:.6f}")

        if must_flatten:
            target_weight = 0.0
        else:
            done = state["tranches"].get(base, 0)
            staged = min(done + 1, TRANCHES)
            target_weight = direction * WEIGHT * staged / TRANCHES
            if abs(held_qty * price) >= abs(direction * WEIGHT * equity) * 0.92:
                target_weight = direction * WEIGHT
        traded = trade_toward(
            state, api_key, base, perp_symbol, price, equity, held_qty, target_weight
        )
        if traded and not must_flatten:
            state["tranches"][base] = min(state["tranches"].get(base, 0) + 1, TRANCHES)
            save_state(state)

    if must_flatten and seconds_left <= FLATTEN_BEFORE_SEC:
        state["flattened"] = True
        save_state(state)
    return equity


def main():
    if not re.fullmatch(r"[0-9a-f]{8}", COMMIT8):
        print("RACE_COMMIT8 must be 8 lowercase hex chars", file=sys.stderr)
        return 2
    api_key = os.environ.get("CT_API_KEY", "").strip()
    if not api_key and not DRY_RUN:
        print("CT_API_KEY is required", file=sys.stderr)
        return 2
    if not math.isfinite(WEIGHT) or not 0 < WEIGHT <= 0.2:
        print("WEIGHT must be in (0, 0.2]", file=sys.stderr)
        return 2
    state = load_state()
    log(f"calm tide starting commit8={COMMIT8} weight={WEIGHT} dry={DRY_RUN}")
    while True:
        try:
            run_tick(state, api_key)
        except Exception as exc:  # keep the race bot alive through API hiccups
            log(f"tick error: {exc}")
        if ONCE:
            break
        if state.get("flattened"):
            log("flattened before deadline; exiting")
            break
        time.sleep(POLL_SEC)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
