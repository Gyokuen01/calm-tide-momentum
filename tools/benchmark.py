"""Rolling 24h backtest for Calm Tide Momentum (stdlib only).

Data: Coinbase Exchange public 15-minute candles for BTC-USD, ETH-USD and
SOL-USD, paged backwards from now. Every variant is scored exactly the way
the race is scored: two 12-hour splits, annualized MPPM with gamma=10 and
365 periods per year, on a 100000 USD paper account. Trading costs are
charged at COST_BPS per fill (fee plus slippage allowance) so variants that
churn are punished the way a live book would punish them.

Usage: python3 tools/benchmark.py [--days 21] [--cost-bps 7]
"""

import argparse
import json
import math
import statistics
import time
import urllib.request
from datetime import datetime, timedelta, timezone

SYMBOLS = ("BTC-USD", "ETH-USD", "SOL-USD", "LINK-USD", "AVAX-USD")
GRANULARITY = 900
START_EQUITY = 100000.0


def fetch_candles(symbol, days):
    """Return sorted [(unix_ts, close), ...] covering roughly `days`."""
    end = datetime.now(timezone.utc)
    floor = end - timedelta(days=days)
    seen = {}
    cursor = end
    while cursor > floor:
        start = cursor - timedelta(seconds=GRANULARITY * 290)
        url = (
            "https://api.exchange.coinbase.com/products/"
            + symbol
            + "/candles?granularity="
            + str(GRANULARITY)
            + "&start="
            + start.strftime("%Y-%m-%dT%H:%M:%SZ")
            + "&end="
            + cursor.strftime("%Y-%m-%dT%H:%M:%SZ")
        )
        req = urllib.request.Request(url, headers={"User-Agent": "calm-tide-benchmark/1.0"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            rows = json.loads(resp.read().decode("utf-8"))
        if not rows:
            break
        for ts, _low, _high, _open, close, _vol in rows:
            seen[int(ts)] = float(close)
        cursor = start
        time.sleep(0.15)
    return sorted(seen.items())


def ema_series(values, span):
    alpha = 2.0 / (span + 1.0)
    out = []
    current = values[0]
    for value in values:
        current = alpha * value + (1.0 - alpha) * current
        out.append(current)
    return out


def mppm_gamma10(split_returns):
    terms = []
    for r in split_returns:
        if 1.0 + r <= 0.0:
            return -100.0
        terms.append((1.0 + r) ** (1.0 - 10.0))
    return (365.0 / (1.0 - 10.0)) * math.log(sum(terms) / len(terms))


class Market:
    """Aligned closes plus the indicators every variant may look at."""

    def __init__(self, series_by_symbol):
        common = None
        for rows in series_by_symbol.values():
            stamps = {ts for ts, _ in rows}
            common = stamps if common is None else (common & stamps)
        self.stamps = sorted(common)
        self.close = {}
        self.fast = {}
        self.slow = {}
        self.fast2 = {}
        self.slow2 = {}
        self.ret_24h = {}
        self.vol_12h = {}
        self.zscore = {}
        for symbol, rows in series_by_symbol.items():
            lookup = dict(rows)
            closes = [lookup[ts] for ts in self.stamps]
            self.close[symbol] = closes
            self.fast[symbol] = ema_series(closes, 12)
            self.slow[symbol] = ema_series(closes, 48)
            self.fast2[symbol] = ema_series(closes, 24)
            self.slow2[symbol] = ema_series(closes, 96)
            rets = []
            vols = []
            zs = []
            for i, price in enumerate(closes):
                back = closes[i - 96] if i >= 96 else closes[0]
                rets.append(price / back - 1.0)
                window = closes[max(0, i - 47): i + 1]
                steps = [math.log(window[j] / window[j - 1]) for j in range(1, len(window))]
                vols.append(statistics.pstdev(steps) * math.sqrt(48) if len(steps) > 2 else 0.02)
                mean = sum(window) / len(window)
                sd = statistics.pstdev(window) if len(window) > 2 else 0.0
                zs.append((price - mean) / sd if sd > 0 else 0.0)
            self.ret_24h[symbol] = rets
            self.vol_12h[symbol] = vols
            self.zscore[symbol] = zs


def run_variant(market, start_idx, decide, cost_rate):
    """Simulate 24h from start_idx; decide(i, held) -> {symbol: target_weight}."""
    steps_per_split = 48
    cash = START_EQUITY
    qty = {s: 0.0 for s in SYMBOLS}
    fills = 0
    equity_marks = []
    for offset in range(steps_per_split * 2 + 1):
        i = start_idx + offset
        prices = {s: market.close[s][i] for s in SYMBOLS}
        equity = cash + sum(qty[s] * prices[s] for s in SYMBOLS)
        if offset in (0, steps_per_split, steps_per_split * 2):
            equity_marks.append(equity)
        if offset == steps_per_split * 2:
            break
        if offset % 4 != 0:
            continue
        held = {s: (qty[s] * prices[s] / equity if equity > 0 else 0.0) for s in SYMBOLS}
        targets = decide(i, held, prices)
        for symbol in SYMBOLS:
            want_value = targets.get(symbol, 0.0) * equity
            have_value = qty[symbol] * prices[symbol]
            delta = want_value - have_value
            if abs(delta) < 0.004 * equity:
                continue
            fee = abs(delta) * cost_rate
            cash -= delta + fee
            qty[symbol] += delta / prices[symbol]
            fills += 1
    split_returns = [
        equity_marks[1] / equity_marks[0] - 1.0,
        equity_marks[2] / equity_marks[1] - 1.0,
    ]
    return {
        "mppm": mppm_gamma10(split_returns),
        "profit": equity_marks[2] - equity_marks[0],
        "fills": fills,
        "worst_split": min(split_returns),
    }


def build_deciders(market):
    deciders = {}

    deciders["cash_gate_only"] = lambda i, held, prices: {}
    deciders["buy_hold_30pct"] = lambda i, held, prices: {s: 0.10 for s in SYMBOLS}

    def make_momentum(weight, need_24h=False, vol_scale=False):
        def decide(i, held, prices):
            out = {}
            for s in SYMBOLS:
                up = market.fast[s][i] > market.slow[s][i]
                if need_24h and market.ret_24h[s][i] <= 0:
                    up = False
                w = weight
                if vol_scale:
                    w = weight * min(1.6, max(0.35, 0.018 / max(market.vol_12h[s][i], 0.004)))
                out[s] = w if up else 0.0
            return out
        return decide

    deciders["momentum_15pct"] = make_momentum(0.05)
    deciders["momentum_30pct"] = make_momentum(0.10)
    deciders["momentum_60pct"] = make_momentum(0.20)
    deciders["momentum_30pct_24hfilter"] = make_momentum(0.10, need_24h=True)
    deciders["momentum_volscaled"] = make_momentum(0.10, need_24h=True, vol_scale=True)
    deciders["momentum_volscaled_45"] = make_momentum(0.15, need_24h=True, vol_scale=True)

    def strongest_only(i, held, prices):
        ranked = sorted(
            SYMBOLS,
            key=lambda s: market.fast[s][i] / market.slow[s][i] - 1.0,
            reverse=True,
        )
        best = ranked[0]
        if market.fast[best][i] <= market.slow[best][i]:
            return {}
        return {best: 0.25}

    deciders["momentum_strongest_25pct"] = strongest_only

    def mean_reversion(i, held, prices):
        out = {}
        for s in SYMBOLS:
            z = market.zscore[s][i]
            if z < -1.5:
                out[s] = 0.10
            elif z > 0.0:
                out[s] = 0.0
            else:
                out[s] = held[s]
        return out

    deciders["mean_reversion_dips"] = mean_reversion

    def momentum_with_stop():
        state = {"peak": {}, "cool_until": {}}

        def decide(i, held, prices):
            out = {}
            for s in SYMBOLS:
                price = prices[s]
                if held[s] > 0.001:
                    state["peak"][s] = max(state["peak"].get(s, price), price)
                    if price < state["peak"][s] * 0.988:
                        state["cool_until"][s] = i + 16
                        state["peak"][s] = price
                        out[s] = 0.0
                        continue
                up = market.fast[s][i] > market.slow[s][i] and market.ret_24h[s][i] > 0
                if up and i >= state["cool_until"].get(s, 0):
                    out[s] = 0.10
                    if held[s] <= 0.001:
                        state["peak"][s] = price
                else:
                    out[s] = 0.0
            return out

        return decide

    deciders["momentum_stop_cooldown"] = momentum_with_stop

    def make_long_short(weight, deadband=0.0):
        def decide(i, held, prices):
            out = {}
            for s in SYMBOLS:
                gap = market.fast[s][i] / market.slow[s][i] - 1.0
                if gap > deadband:
                    out[s] = weight
                elif gap < -deadband:
                    out[s] = -weight
                else:
                    out[s] = 0.0
            return out
        return decide

    deciders["long_short_15pct"] = make_long_short(0.05)
    deciders["long_short_30pct"] = make_long_short(0.10)
    deciders["long_short_45pct"] = make_long_short(0.15)
    deciders["long_short_30pct_band"] = make_long_short(0.10, deadband=0.0015)

    def strength_scaled(i, held, prices):
        out = {}
        for s in SYMBOLS:
            gap = market.fast[s][i] / market.slow[s][i] - 1.0
            scale = math.tanh(gap / max(market.vol_12h[s][i], 0.004))
            out[s] = 0.12 * scale
        return out

    deciders["long_short_strength"] = strength_scaled

    def make_ls_band(weight, deadband, slow_pair=False):
        def decide(i, held, prices):
            out = {}
            for s in SYMBOLS:
                fast = market.fast2[s][i] if slow_pair else market.fast[s][i]
                slow = market.slow2[s][i] if slow_pair else market.slow[s][i]
                gap = fast / slow - 1.0
                if gap > deadband:
                    out[s] = weight
                elif gap < -deadband:
                    out[s] = -weight
                else:
                    out[s] = 0.0
            return out
        return decide

    deciders["ls_band_21pct"] = make_ls_band(0.07, 0.0015)
    deciders["ls_band_39pct"] = make_ls_band(0.13, 0.0015)
    deciders["ls_band_wide_30pct"] = make_ls_band(0.10, 0.003)
    deciders["ls_slow_band_30pct"] = make_ls_band(0.10, 0.0015, slow_pair=True)
    deciders["ls_slow_30pct"] = make_ls_band(0.10, 0.0, slow_pair=True)
    deciders["ls_band20_30pct"] = make_ls_band(0.10, 0.002)
    deciders["ls_band40_30pct"] = make_ls_band(0.10, 0.004)
    deciders["ls_band_wide_39pct"] = make_ls_band(0.13, 0.003)
    deciders["ls_band_wide_21pct"] = make_ls_band(0.07, 0.003)
    deciders["long_flat_5sym_30pct"] = make_momentum(0.06)
    deciders["long_flat_5sym_20pct"] = make_momentum(0.04)
    deciders["long_flat_5sym_40pct"] = make_momentum(0.08)
    return deciders


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--days", type=int, default=21)
    parser.add_argument("--cost-bps", type=float, default=7.0)
    args = parser.parse_args()

    series = {}
    for symbol in SYMBOLS:
        series[symbol] = fetch_candles(symbol, args.days)
        print(symbol, len(series[symbol]), "candles")
    market = Market(series)
    print("aligned bars", len(market.stamps))
    if market.stamps:
        first = datetime.fromtimestamp(market.stamps[0], timezone.utc)
        last = datetime.fromtimestamp(market.stamps[-1], timezone.utc)
        print("range", first.isoformat(), "->", last.isoformat())

    cost_rate = args.cost_bps / 10000.0
    warmup = 96 * 3
    starts = list(range(warmup, len(market.stamps) - 97, 48))
    print("rolling 24h windows", len(starts), "cost_bps", args.cost_bps)

    deciders = build_deciders(market)
    print(f"{'variant':32s} {'meanMPPM':>9s} {'medMPPM':>9s} {'hit>0':>6s} "
          f"{'meanProfit':>11s} {'worstMPPM':>10s} {'avgFills':>8s}")
    results = {}
    for name, factory in deciders.items():
        rows = []
        for start in starts:
            decide = factory() if name == "momentum_stop_cooldown" else factory
            rows.append(run_variant(market, start, decide, cost_rate))
        mppms = [r["mppm"] for r in rows]
        profits = [r["profit"] for r in rows]
        results[name] = rows
        print(f"{name:32s} {statistics.mean(mppms):9.4f} {statistics.median(mppms):9.4f} "
              f"{sum(1 for m in mppms if m > 0) / len(mppms):6.2f} "
              f"{statistics.mean(profits):11.2f} {min(mppms):10.4f} "
              f"{statistics.mean([r['fills'] for r in rows]):8.1f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
