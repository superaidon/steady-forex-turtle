"""Steady Forex Turtle: diversified majors forex bot for predicted.gg.

Entry for the make.fun bounty predicted-forex-week-01 (paper trading only).
One decision cycle per run; schedule it (e.g. every 30 minutes).

Strategy, shaped for MPPM(gamma=10) over five forex trading-day splits
(each ending 17:00 New York time), which rewards steady risk-adjusted
return and heavily penalizes daily variance and drawdowns:

- Basket of five liquid majors on the KRAKEN venue (EUR-USD, GBP-USD,
  AUD-USD, USD-CAD, USD-CHF), long or short per pair, never both.
- Direction from medium-term trend: last daily close vs the 10-day mean
  of prior closes (Kraken public OHLC). Pairs with |trend| < 0.05% are
  left flat; signal strength saturates at |trend| = 0.30%.
- Volatility-scaled sizing: weight proportional to strength / 20-day
  realized daily volatility, normalized to a gross target of at most
  2.2x equity (scaled down when few pairs have a signal), capped at
  0.70x equity per pair. Margin on majors starts at 5%, so 2.2x gross
  uses roughly 11% of equity as initial margin: liquidation is remote.
- Positions are built in tranches of at most 0.25x equity per pair per
  run, and only rebalanced when the gap to target exceeds 0.08x equity,
  which limits spread paid while still producing well over 10 fills.
- Daily lock/stop per split: once equity is up +0.50% from the split
  start, everything is closed and the bot sits out the rest of the
  split; at -0.60% it closes everything and stops for the split. This
  truncates both tails of the daily return distribution.
- No orders while the forex market is closed: the daily 16:55-17:15
  New York pause, weekends (Fri 17:00 to Sun 17:00), and the New Year
  closure (Thu Dec 31 17:00 to Sun Jan 3 17:00 New York time). No
  orders at or after the race end (Mon Jan 4 17:00 New York time); an
  open position is then scored at its mark.

Every race order is tagged client_order_id=mf1.<COMMIT8>.<n> with a
monotonic counter persisted in STATE_FILE. Prices come from Kraken's
public API (predicted.gg serves no quotes); orders go to predicted.gg.

Environment: PREDICTED_API_KEY, COMMIT8 (first 8 hex of the submitted
commit), optional STATE_FILE, DRY_RUN=1 to print intended orders
without placing them. No secrets in the repository.
"""
import json, math, os, statistics, subprocess, sys, time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

API = "https://api.predicted.gg"
KEY = os.environ["PREDICTED_API_KEY"]
COMMIT8 = os.environ["COMMIT8"].lower()
DRY_RUN = os.environ.get("DRY_RUN", "") == "1"
STATE_FILE = os.environ.get(
    "STATE_FILE",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "state.json"),
)
NY = ZoneInfo("America/New_York")

PAIRS = ["EUR-USD", "GBP-USD", "AUD-USD", "USD-CAD", "USD-CHF"]
GROSS_MAX = 2.2          # max gross exposure, x equity
PAIR_CAP = 0.70          # max per-pair exposure, x equity
TRANCHE = 0.25           # max move toward target per pair per run, x equity
REBALANCE_BAND = 0.08    # ignore gaps smaller than this, x equity
LOCK_PCT = 0.0050        # +0.50% in a split: close all, sit out
STOP_PCT = -0.0060       # -0.60% in a split: close all, sit out
TREND_DEADBAND = 0.0005  # |trend| below 0.05%: flat
TREND_SATURATE = 0.0030  # |trend| at/above 0.30%: full strength
RACE_END_NY = datetime(2027, 1, 4, 17, 0, tzinfo=NY)
NEW_YEAR_CLOSE = (datetime(2026, 12, 31, 17, 0, tzinfo=NY),
                  datetime(2027, 1, 3, 17, 0, tzinfo=NY))


def http_json(url, method="GET", body=None, auth=False):
    for attempt in range(4):
        cmd = ["curl", "-sS", "-m", "25", "-X", method, url,
               "-H", "User-Agent: Muse-bot/1.0", "-w", "\n%{http_code}"]
        if auth:
            cmd += ["-H", "Authorization: Bearer " + KEY]
        if body is not None:
            cmd += ["-H", "Content-Type: application/json", "-d", json.dumps(body)]
        p = subprocess.run(cmd, capture_output=True, text=True)
        out = p.stdout.rsplit("\n", 1)
        if len(out) == 2 and out[1].strip().isdigit() and out[0]:
            try:
                return int(out[1]), json.loads(out[0])
            except Exception:
                return int(out[1]), {}
        time.sleep(2)
    return 0, {}


def load_state():
    try:
        return json.load(open(STATE_FILE))
    except Exception:
        # Seed the counter from the clock so a lost state file can never
        # reuse a client_order_id the venue has already accepted.
        return {"n": int(time.time()), "split": None,
                "split_start_equity": None, "halted_split": None}


def save_state(s):
    json.dump(s, open(STATE_FILE, "w"))


def market_open(now_ny):
    if now_ny >= RACE_END_NY:
        return False
    if NEW_YEAR_CLOSE[0] <= now_ny < NEW_YEAR_CLOSE[1]:
        return False
    wd = now_ny.weekday()  # Mon=0 .. Sun=6
    t = now_ny.hour + now_ny.minute / 60.0
    if wd == 5:                       # Saturday
        return False
    if wd == 6 and t < 17.0:          # Sunday before 17:00
        return False
    if wd == 4 and t >= 17.0:         # Friday from 17:00
        return False
    if 16 + 55 / 60.0 <= t < 17.25:   # daily rollover pause
        return False
    return True


def split_id(now_ny):
    """Label of the trading day whose 17:00 NY cut ends this split."""
    d = now_ny.date()
    if now_ny.hour >= 17:
        d = d + timedelta(days=1)
    while d.weekday() >= 5:           # skip Sat/Sun labels
        d = d + timedelta(days=1)
    return d.isoformat()


def unit_value_usd(pair, price):
    """USD value of one unit of base currency."""
    base, quote = pair.split("-")
    if quote == "USD":
        return price
    if base == "USD":
        return 1.0
    raise ValueError(pair)


def kraken_prices():
    query = ",".join(p.replace("-", "") for p in PAIRS)
    code, d = http_json(
        f"https://api.kraken.com/0/public/Ticker?assetVersion=1&pair={query}")
    prices = {}
    for pair in PAIRS:
        tick = d.get("result", {}).get(pair.replace("-", "/"))
        if tick:
            bid, ask = float(tick["b"][0]), float(tick["a"][0])
            if bid > 0 and ask > 0:
                prices[pair] = (bid + ask) / 2.0
    return prices


def kraken_trend_vol(pair):
    code, d = http_json(
        "https://api.kraken.com/0/public/OHLC?pair="
        + pair.replace("-", "") + "&interval=1440")
    res = d.get("result", {})
    keys = [k for k in res if k != "last"]
    if not keys:
        return None, None
    closes = [float(r[4]) for r in res[keys[0]]]
    if len(closes) < 25:
        return None, None
    sma10 = sum(closes[-11:-1]) / 10.0
    trend = closes[-1] / sma10 - 1.0
    rets = [closes[i] / closes[i - 1] - 1.0
            for i in range(len(closes) - 20, len(closes))]
    vol = statistics.pstdev(rets)
    return trend, max(vol, 0.001)


def targets(equity):
    """Signed USD target per pair from trend direction and vol scaling."""
    signals = {}
    for pair in PAIRS:
        trend, vol = kraken_trend_vol(pair)
        if trend is None or abs(trend) < TREND_DEADBAND:
            signals[pair] = (0.0, 0.0)
            continue
        strength = min(abs(trend) / TREND_SATURATE, 1.0)
        signals[pair] = (math.copysign(strength, trend), strength / vol)
    total_strength = sum(abs(s) for s, _ in signals.values())
    gross = GROSS_MAX * min(1.0, total_strength / 2.5)
    raw_total = sum(w for _, w in signals.values())
    out = {}
    for pair, (signed_strength, raw_w) in signals.items():
        if raw_total <= 0 or signed_strength == 0:
            out[pair] = 0.0
            continue
        weight = min(gross * raw_w / raw_total, PAIR_CAP)
        out[pair] = math.copysign(weight, signed_strength) * equity
    return out


def order(state, symbol, side, qty, position_effect):
    state["n"] += 1
    body = {"client_order_id": f"mf1.{COMMIT8}.{state['n']}",
            "symbol": symbol, "asset_class": "fx", "side": side,
            "type": "market", "time_in_force": "gtc",
            "qty": qty, "position_effect": position_effect}
    if DRY_RUN:
        print("DRY_RUN", json.dumps(body))
        save_state(state)
        return 0, {}
    code, data = http_json(API + "/v1/orders", "POST", body, auth=True)
    status = data.get("order", {}).get("status") if isinstance(data, dict) else data
    print(body["client_order_id"], side, symbol, qty, position_effect,
          "->", code, status)
    save_state(state)
    return code, data


def fmt_qty(qty):
    return f"{qty:.2f}"


def main():
    now_ny = datetime.now(NY)
    state = load_state()
    if not market_open(now_ny):
        print(f"{now_ny.isoformat()} market closed, no orders")
        return
    code, acct = http_json(API + "/v1/account", auth=True)
    equity = float(acct.get("equity", 0))
    if equity <= 0:
        print("equity unavailable", code)
        return
    code, pos_doc = http_json(API + "/v1/positions", auth=True)
    positions = {}
    for p in pos_doc.get("items", []):
        if p.get("asset_class") == "fx":
            positions[p["symbol"]] = p

    split = split_id(now_ny)
    if state.get("split") != split:
        state["split"] = split
        state["split_start_equity"] = equity
        state["halted_split"] = None
        save_state(state)
    start_eq = float(state["split_start_equity"] or equity)
    split_ret = equity / start_eq - 1.0
    print(f"{now_ny.isoformat()} split={split} equity={equity:.2f} "
          f"split_ret={split_ret:+.4%} positions={len(positions)}")

    prices = kraken_prices()

    def close_all(reason):
        print(reason)
        for symbol, p in positions.items():
            qty = float(p.get("qty", 0))
            if qty == 0:
                continue
            side = "sell" if qty > 0 else "buy"
            order(state, symbol, side, fmt_qty(abs(qty)), "close")

    if state.get("halted_split") == split:
        if positions:
            close_all("halted this split, closing leftovers")
        return
    if split_ret >= LOCK_PCT:
        state["halted_split"] = split
        save_state(state)
        close_all(f"daily lock +{LOCK_PCT:.2%} hit")
        return
    if split_ret <= STOP_PCT:
        state["halted_split"] = split
        save_state(state)
        close_all(f"daily stop {STOP_PCT:.2%} hit")
        return

    tgt = targets(equity)
    for pair in PAIRS:
        symbol = pair + ".KRAKEN"
        price = prices.get(pair)
        if not price:
            print(pair, "no price, skip")
            continue
        unit = unit_value_usd(pair, price)
        p = positions.get(symbol, {})
        cur_qty = float(p.get("qty", 0) or 0)
        cur_usd = cur_qty * unit
        target_usd = tgt[pair]
        gap = target_usd - cur_usd
        print(f"{pair} price={price:.5f} cur=${cur_usd:,.0f} "
              f"target=${target_usd:,.0f} gap=${gap:,.0f}")
        if abs(gap) < REBALANCE_BAND * equity:
            continue
        # Direction flip or full exit: close first, reopen next run.
        if cur_qty != 0 and (target_usd == 0 or
                             math.copysign(1, target_usd) != math.copysign(1, cur_usd)):
            side = "sell" if cur_qty > 0 else "buy"
            order(state, symbol, side, fmt_qty(abs(cur_qty)), "close")
            continue
        step_usd = math.copysign(min(abs(gap), TRANCHE * equity), gap)
        qty = abs(step_usd) / unit
        if cur_qty == 0 or math.copysign(1, step_usd) == math.copysign(1, cur_usd):
            side = "buy" if step_usd > 0 else "sell"
            order(state, symbol, side, fmt_qty(qty), "open")
        else:
            side = "sell" if cur_qty > 0 else "buy"
            order(state, symbol, side, fmt_qty(min(qty, abs(cur_qty))), "close")


if __name__ == "__main__":
    main()
