"""Arunika Momentum Desk - live paper-trading bot for predicted-stocks-week-01.

Strategy in one paragraph: rank a basket of leveraged long ETFs (and, when
the tape turns down hard, inverse ETFs) by short-horizon momentum built
from 5-minute bars, hold the strongest names at a gross exposure that
scales with how decisive the SPY/QQQ trend is, and let three daily risk
rails - a -1.6% brake, a +2.8% profit lock, and a 1.2% trailing give-back
after a +1.5% day - flatten the book and end the session early. The book
is always flat overnight. That shape is deliberate: the race scores
annualized MPPM at gamma=10 over five daily splits, so a steady small
positive split beats a volatile big one, and a single ugly day is very
expensive.

Runs on the entrant's own machine (cron, ONCE=1 per 10-minute tick)
against https://api.predicted.gg with CT_API_KEY. Paper trading only.
Every race order is tagged mf1.<RACE_COMMIT8>.<n> with a persistent
counter in the state file. Standard library only.
"""

import http.client
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

API_BASE = (os.environ.get("CT_API_URL") or os.environ.get("PREDICTED_API_URL")
            or "https://api.predicted.gg").rstrip("/")
API_KEY = os.environ.get("CT_API_KEY", "")
COMMIT8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
STATE_PATH = os.environ.get("STATE_PATH", os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "state.json"))

LONG_BASKET = ["TQQQ", "UPRO", "SOXL", "SPXL", "TECL", "FNGU", "TNA", "LABU"]
INVERSE_BASKET = ["SQQQ", "SPXU", "SOXS", "SDOW"]
BENCHMARKS = ["SPY", "QQQ"]
UNIVERSE = LONG_BASKET + INVERSE_BASKET + BENCHMARKS

# Session window in UTC (NYSE regular hours in December: 14:30-21:00 UTC).
# Start five minutes after the open so the first bars exist; flatten from
# 20:45 so nothing is held overnight.
TRADE_START_MIN = 14 * 60 + 35
FLATTEN_MIN = 20 * 60 + 45
SESSION_END_MIN = 21 * 60

DAILY_BRAKE = -0.016        # flatten + stop for the day
PROFIT_LOCK = 0.028         # flatten + stop, bank the split
TRAIL_ARM = 0.015           # trailing rail arms once the day is +1.5%
TRAIL_GIVEBACK = 0.012      # ...and fires on a 1.2% fall from the peak
MAX_POSITION_FRAC = 0.55    # per-name cap, fraction of equity
ORDER_SLICE_FRAC = 0.20     # per-order slice; venue cap is 25% of equity
                            # and the 0.2% limit collar pushes a 25% slice
                            # over it (size_cap rejects, 2026-12-28)
REBALANCE_BAND_FRAC = 0.03  # ignore target drifts under 3% of equity
MIN_ORDER_USD = 250.0


def log(msg):
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"[{stamp}] {msg}", flush=True)


# --------------------------------------------------------------------------
# predicted.gg API
# --------------------------------------------------------------------------

def api(method, path, body=None):
    """One JSON call to predicted.gg; returns (status, parsed_json_or_None).

    GETs are idempotent: retry with backoff, then fall back to curl (the
    proxy path sometimes breaks urllib with IncompleteRead while curl to
    the same endpoint succeeds). Writes keep a single attempt.
    """
    headers = {
        "Authorization": f"Bearer {API_KEY}",
        "Content-Type": "application/json",
        "User-Agent": "arunika-momentum-desk/1.0",
    }
    attempts = 4 if method == "GET" else 1
    last = None
    for attempt in range(attempts):
        req = urllib.request.Request(
            API_BASE + path,
            method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers=headers,
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                try:
                    raw = resp.read()
                except http.client.IncompleteRead as err:
                    raw = err.partial
                return resp.status, json.loads(raw.decode() or "{}")
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read().decode() or "{}")
            except Exception:
                return exc.code, None
        except Exception as exc:  # network, DNS, timeout
            last = exc
            if attempt + 1 < attempts:
                time.sleep(1.5 * (attempt + 1))
    if method == "GET":
        try:
            cmd = ["curl", "-sS", "--max-time", "20", "-w", "\n%{http_code}"]
            for key, value in headers.items():
                cmd += ["-H", f"{key}: {value}"]
            cmd.append(API_BASE + path)
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            if out.returncode == 0:
                text, _, code = out.stdout.rpartition("\n")
                return int(code), json.loads(text or "{}")
            last = RuntimeError(f"curl failed ({out.returncode})")
        except Exception as exc:
            last = exc
    log(f"api {method} {path} failed: {last}")
    return 0, None


def as_float(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


# --------------------------------------------------------------------------
# State: order counter + per-session risk bookkeeping, persisted as JSON.
# --------------------------------------------------------------------------

def load_state():
    try:
        with open(STATE_PATH) as fh:
            state = json.load(fh)
        if isinstance(state, dict):
            return state
    except Exception:
        pass
    return {"counter": 0, "session": None}


def save_state(state):
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(state, fh, indent=1, sort_keys=True)
    os.replace(tmp, STATE_PATH)


def next_client_order_id(state):
    state["counter"] = int(state.get("counter", 0)) + 1
    return f"mf1.{COMMIT8}.{state['counter']}"


# --------------------------------------------------------------------------
# External prices. predicted.gg serves no quotes, so momentum comes from
# Yahoo's chart API (5-minute bars, 5 days) with stooq daily bars as a
# degraded fallback. If both fail for the benchmarks we skip the tick
# rather than trade blind.
# --------------------------------------------------------------------------

def fetch_yahoo(symbol):
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
           f"?interval=5m&range=5d")
    req = urllib.request.Request(url, headers={
        "User-Agent": ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                       "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"),
        "Accept": "application/json",
    })
    with urllib.request.urlopen(req, timeout=15) as resp:
        payload = json.loads(resp.read().decode())
    result = payload["chart"]["result"][0]
    stamps = result["timestamp"]
    closes = result["indicators"]["quote"][0]["close"]
    bars = [(int(t), float(c)) for t, c in zip(stamps, closes) if c]
    if len(bars) < 10:
        raise ValueError(f"too few bars for {symbol}")
    return bars


def fetch_stooq(symbol):
    url = f"https://stooq.com/q/d/l/?s={symbol.lower()}.us&i=d"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        lines = resp.read().decode().strip().splitlines()
    bars = []
    for line in lines[1:][-30:]:
        parts = line.split(",")
        if len(parts) >= 5:
            day = datetime.strptime(parts[0], "%Y-%m-%d").replace(
                tzinfo=timezone.utc)
            bars.append((int(day.timestamp()), float(parts[4])))
    if len(bars) < 3:
        raise ValueError(f"too few stooq bars for {symbol}")
    return bars


def fetch_bars(symbol):
    try:
        return fetch_yahoo(symbol)
    except Exception as exc:
        log(f"yahoo {symbol} failed ({exc}); trying stooq")
        return fetch_stooq(symbol)


def ema(values, span):
    k = 2.0 / (span + 1.0)
    out = values[0]
    for v in values[1:]:
        out = v * k + out * (1.0 - k)
    return out


def momentum(bars, today):
    """Blend of today's intraday return, EMA trend, and 2-session return.

    Returns (score, last_price). Bars are (epoch, close). Sessions are
    grouped by UTC date, which matches the NYSE date in December hours.
    """
    closes = [c for _, c in bars]
    last = closes[-1]
    by_day = {}
    for t, c in bars:
        day = datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d")
        by_day.setdefault(day, []).append(c)
    days = sorted(by_day)
    todays = by_day.get(today) or by_day[days[-1]]
    intraday = last / todays[0] - 1.0 if todays[0] else 0.0
    trend = ema(closes, 12) / ema(closes, 36) - 1.0 if len(closes) >= 36 else 0.0
    if len(days) >= 3:
        two_day = last / by_day[days[-3]][-1] - 1.0
    elif len(days) >= 2:
        two_day = last / by_day[days[-2]][-1] - 1.0
    else:
        two_day = 0.0
    score = 0.55 * intraday + 0.30 * trend + 0.15 * two_day
    return score, last


# --------------------------------------------------------------------------
# Orders
# --------------------------------------------------------------------------

def fmt_qty(qty):
    text = f"{qty:.4f}".rstrip("0").rstrip(".")
    return text if text else "0"


def place_order(state, symbol, side, qty, ref_price=None):
    """Marketable-limit order when we have a reference price, else market.

    The 0.2% collar crosses the spread without leaving a resting order
    that could fill stale later in the session. Orders are day TIF.
    """
    if qty <= 0:
        return False
    # The venue also caps an order at 10% of the last minute's traded
    # volume (or the touch size): a 20%-of-equity slice in a quiet name
    # can breach that (TECL 2026-12-28: 202.6 vs cap 140.7, http 422).
    # The rejection names the current cap, so retry under it (95%, the
    # cap moves with volume) instead of losing the whole slice; the
    # caller treats the slice as placed and tops up next tick.
    for _attempt in range(4):
        body = {
            "client_order_id": next_client_order_id(state),
            "symbol": symbol,
            "asset_class": "stock",
            "side": side,
            "qty": fmt_qty(qty),
            "time_in_force": "day",
        }
        if ref_price and ref_price > 0:
            collar = 1.002 if side == "buy" else 0.998
            body["type"] = "limit"
            body["limit_price"] = f"{ref_price * collar:.2f}"
        else:
            body["type"] = "market"
        status, resp = api("POST", "/v1/orders", body)
        order = (resp or {}).get("order") or {}
        detail = (order.get("reason") or (resp or {}).get("reason")
                  or (resp or {}).get("error") or (resp or {}).get("message")
                  or "")
        log(f"order {body['client_order_id']} {side} {body['qty']} {symbol} "
            f"{body['type']} -> http {status} {order.get('status', '')} "
            f"{detail}".rstrip())
        save_state(state)  # counter must survive even if we die mid-tick
        # A 2xx can still carry a rejected order (e.g. size_cap); counting
        # it as placed burns the rebalance budget without any fill.
        if order.get("status") in ("rejected", "cancelled", "canceled",
                                   "expired"):
            return False
        if 200 <= status < 300:
            return True
        if status == 0:
            # Ambiguous transport failure: the order may still have
            # landed (2026-12-29 mf1.deeb246d.56 filled despite http 0,
            # while .58 never reached the venue). Counting a landed
            # order as failed leaves the caller's buying-power budget
            # undecremented and the next buy overshoots into a 422.
            # Verify by client_order_id before deciding.
            ostatus, oresp = api("GET", "/v1/orders?limit=20")
            if ostatus == 200 and oresp:
                for item in oresp.get("items", []):
                    if item.get("client_order_id") != body["client_order_id"]:
                        continue
                    landed = item.get("status") not in (
                        "rejected", "cancelled", "canceled", "expired")
                    log(f"order {body['client_order_id']} verify after "
                        f"http 0: venue status {item.get('status')}")
                    return landed
                log(f"order {body['client_order_id']} verify after "
                    f"http 0: not at venue, treated as lost")
            return False
        # Buying-power rejection names the available power; retry under
        # it (95%) instead of losing the slice, same as the volume cap.
        bp = re.search(r"account has \$([0-9,]*\.?[0-9]+)", str(detail))
        if bp and side == "buy" and ref_price and ref_price > 0:
            available = float(bp.group(1).replace(",", ""))
            capped = available * 0.95 / (ref_price * 1.002)
            if capped <= 0 or capped >= qty or capped * ref_price < MIN_ORDER_USD:
                return False
            log(f"buying power {symbol}: retry {fmt_qty(qty)} -> "
                f"{fmt_qty(capped)} (available ${available:.2f})")
            qty = capped
            continue
        cap = re.search(r"at most 10%.*?[:]\s*([0-9]*\.?[0-9]+)\s+now",
                        str(detail))
        if not cap:
            return False
        capped = min(qty, float(cap.group(1))) * 0.95
        if capped <= 0 or capped >= qty:
            return False
        log(f"volume cap {symbol}: retry {fmt_qty(qty)} -> "
            f"{fmt_qty(capped)}")
        qty = capped
    return False


def current_positions():
    status, resp = api("GET", "/v1/positions")
    if status != 200 or not resp:
        return None
    positions = {}
    for item in resp.get("items", []):
        if item.get("asset_class") != "stock":
            continue
        qty = as_float(item.get("qty"))
        if qty == 0:
            continue
        value = as_float(item.get("market_value"),
                         qty * as_float(item.get("mark_price")))
        positions[item["symbol"]] = {"qty": qty, "value": value,
                                     "mark": as_float(item.get("mark_price"))}
    return positions


def flatten(state, positions, prices, equity, reason):
    """Sell every long (cover any stray short) in <=20%-of-equity slices."""
    if not positions:
        log(f"flatten ({reason}): already flat")
        return
    log(f"flatten ({reason}): {sorted(positions)}")
    slice_usd = max(ORDER_SLICE_FRAC * equity, MIN_ORDER_USD)
    for symbol, pos in sorted(positions.items()):
        qty = abs(pos["qty"])
        side = "sell" if pos["qty"] > 0 else "buy"
        ref = prices.get(symbol) or pos["mark"] or None
        remaining = qty
        while remaining > 1e-9:
            if ref:
                chunk = min(remaining, slice_usd / ref)
            else:
                chunk = remaining  # no price: one market order, whole lot
            if not place_order(state, symbol, side, chunk, ref):
                break
            remaining -= chunk


# --------------------------------------------------------------------------
# Target book
# --------------------------------------------------------------------------

def target_weights(scores):
    """Map momentum scores to target weights (fraction of equity).

    Market direction comes from the unlevered benchmarks. A decisive
    uptrend holds the top-4 leveraged longs at 180% gross; a decisive
    downtrend holds the top-3 inverse ETFs instead (never short stock);
    a murky tape holds a small 35% book in whichever direction leans.
    Within the basket, weight follows score, capped per name.
    """
    bench = [scores[s] for s in BENCHMARKS if s in scores]
    if not bench:
        return {}, 0.0
    mkt = sum(bench) / len(bench)
    if mkt >= 0.0035:
        basket, gross, keep = LONG_BASKET, 1.80, 4
    elif mkt >= 0.0015:
        basket, gross, keep = LONG_BASKET, 0.90, 4
    elif mkt <= -0.0035:
        basket, gross, keep = INVERSE_BASKET, 1.50, 3
    elif mkt <= -0.0015:
        basket, gross, keep = INVERSE_BASKET, 0.90, 3
    elif mkt > 0:
        basket, gross, keep = LONG_BASKET, 0.35, 2
    else:
        basket, gross, keep = INVERSE_BASKET, 0.35, 2
    ranked = sorted((s for s in basket if s in scores),
                    key=lambda s: scores[s], reverse=True)
    # Only hold names actually trending our way; a positive-score filter
    # keeps a falling leveraged ETF out of a long book on a mixed day.
    picked = [s for s in ranked if scores[s] > 0][:keep]
    if not picked:
        return {}, mkt
    raw = {s: max(scores[s], 0.0005) for s in picked}
    total = sum(raw.values())
    weights = {s: gross * raw[s] / total for s in picked}
    # Cap per name and hand the overflow to the uncapped names, twice is
    # plenty for a 2-4 name book.
    for _ in range(2):
        overflow = sum(max(0.0, w - MAX_POSITION_FRAC) for w in weights.values())
        if overflow <= 0:
            break
        weights = {s: min(w, MAX_POSITION_FRAC) for s, w in weights.items()}
        room = {s: MAX_POSITION_FRAC - w for s, w in weights.items()
                if w < MAX_POSITION_FRAC}
        if not room:
            break
        room_total = sum(room.values())
        for s in room:
            weights[s] += overflow * room[s] / room_total
    return weights, mkt


def rebalance(state, positions, prices, weights, equity, buying_power):
    """Trade the gap between current and target values, sells first."""
    symbols = sorted(set(positions) | set(weights))
    sells, buys = [], []
    for symbol in symbols:
        current = positions.get(symbol, {}).get("value", 0.0)
        target = weights.get(symbol, 0.0) * equity
        gap = target - current
        if abs(gap) < REBALANCE_BAND_FRAC * equity and symbol in weights:
            continue
        if symbol not in weights and abs(current) < MIN_ORDER_USD:
            continue
        (buys if gap > 0 else sells).append((symbol, abs(gap)))
    slice_usd = ORDER_SLICE_FRAC * equity
    for symbol, usd in sells:
        ref = prices.get(symbol)
        held = positions.get(symbol, {}).get("qty", 0.0)
        if held <= 0:
            continue
        remaining = min(usd, held * ref) if ref else usd
        while remaining >= MIN_ORDER_USD:
            chunk_usd = min(remaining, slice_usd)
            if not ref or not place_order(state, symbol, "sell",
                                          chunk_usd / ref, ref):
                break
            remaining -= chunk_usd
    budget = buying_power
    for symbol, usd in buys:
        ref = prices.get(symbol)
        if not ref:
            log(f"skip buy {symbol}: no reference price")
            continue
        remaining = min(usd, budget)
        while remaining >= MIN_ORDER_USD:
            chunk_usd = min(remaining, slice_usd)
            if not place_order(state, symbol, "buy", chunk_usd / ref, ref):
                break  # this symbol only; other buys may still fill
            remaining -= chunk_usd
            budget -= chunk_usd
        if budget < MIN_ORDER_USD:
            log("buying power budget exhausted for this tick")
            break


# --------------------------------------------------------------------------
# One tick
# --------------------------------------------------------------------------

def tick(state):
    now = datetime.now(timezone.utc)
    today = now.strftime("%Y-%m-%d")
    minute = now.hour * 60 + now.minute
    if now.weekday() >= 5:
        log("weekend: NYSE closed, no trade")
        return
    if minute < TRADE_START_MIN:
        log("before 14:35 UTC: waiting for the session to settle, no trade")
        return
    if minute >= SESSION_END_MIN:
        log("session over (21:00 UTC): no trade")
        return
    if not API_KEY:
        log("CT_API_KEY not set: cannot trade")
        return
    if len(COMMIT8) != 8 or any(c not in "0123456789abcdef" for c in COMMIT8):
        log("RACE_COMMIT8 missing/invalid: refusing untagged orders")
        return

    status, account = api("GET", "/v1/account")
    if status != 200 or not account:
        log(f"account fetch failed (http {status}): skip tick")
        return
    equity = as_float(account.get("equity"))
    buying_power = as_float(account.get("buying_power"))
    positions = current_positions()
    if positions is None:
        log("positions fetch failed: skip tick")
        return
    if equity <= 0:
        log(f"equity {equity:.2f}: skip tick")
        return

    # Per-session risk bookkeeping. The book is flat overnight, so the
    # first equity seen in a session is (to the cent) the split's start.
    session = state.get("session") or {}
    if session.get("date") != today:
        session = {"date": today, "start_equity": equity,
                   "peak_equity": equity, "stopped": None}
        state["session"] = session
    session["peak_equity"] = max(session.get("peak_equity", equity), equity)
    day_ret = equity / session["start_equity"] - 1.0
    peak_ret = session["peak_equity"] / session["start_equity"] - 1.0
    log(f"equity {equity:.2f} day {day_ret:+.2%} peak {peak_ret:+.2%} "
        f"bp {buying_power:.0f} positions {sorted(positions)}")

    # Risk rails first: they need no price feed, and a flatten on a rail
    # or on the clock goes out as market orders if prices are unavailable.
    stop_reason = session.get("stopped")
    if not stop_reason:
        if day_ret <= DAILY_BRAKE:
            stop_reason = f"daily brake {day_ret:.2%}"
        elif day_ret >= PROFIT_LOCK:
            stop_reason = f"profit lock {day_ret:.2%}"
        elif (peak_ret >= TRAIL_ARM
              and equity <= session["peak_equity"] * (1.0 - TRAIL_GIVEBACK)):
            stop_reason = f"trailing give-back from peak {peak_ret:.2%}"
        if stop_reason:
            session["stopped"] = stop_reason
    if minute >= FLATTEN_MIN:
        flatten(state, positions, {}, equity, "flat overnight 20:45 UTC")
        save_state(state)
        return
    if stop_reason:
        flatten(state, positions, {}, equity, stop_reason)
        save_state(state)
        return

    # Momentum from external bars. Benchmarks are mandatory; a missing
    # basket name just drops out of the ranking for this tick.
    scores, prices = {}, {}
    for symbol in UNIVERSE:
        try:
            scores[symbol], prices[symbol] = momentum(fetch_bars(symbol), today)
        except Exception as exc:
            log(f"price feed {symbol} failed: {exc}")
    if not all(s in scores for s in BENCHMARKS):
        log("benchmark feed down: skip tick, no blind trading")
        save_state(state)
        return

    weights, mkt = target_weights(scores)
    log(f"market score {mkt:+.4f} targets " +
        (", ".join(f"{s} {w:.0%}" for s, w in sorted(weights.items()))
         or "flat"))
    if not weights and not positions:
        save_state(state)
        return
    rebalance(state, positions, prices, weights, equity, buying_power)
    save_state(state)


def main():
    state = load_state()
    if os.environ.get("ONCE") == "1":
        tick(state)
        return 0
    log("loop mode: tick every 600s (set ONCE=1 for cron use)")
    while True:
        try:
            tick(state)
        except Exception as exc:  # a bad tick must not kill the bot
            log(f"tick error: {exc!r}")
        time.sleep(600)


if __name__ == "__main__":
    sys.exit(main())
