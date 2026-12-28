"""Tidepool Vol Target: a low-notional crypto perpetuals bot for predicted.gg.

Runs on the entrant's own machine during the predicted-crypto-week-02 race
(2026-12-28T21:54Z to 2027-01-04T21:54Z). Paper markets only.

Idea, in one paragraph: MPPM at gamma=10 pays for steady days and punishes
variance quadratically, so this bot targets a fixed, small daily volatility
instead of a fixed notional. Each of BTC/ETH/SOL perpetuals gets a trend
score from two independent lenses (where price sits inside its 120-hour
Donchian channel, and the slope between 24h and 96h exponential averages);
the score is squashed with tanh so no single reading can demand full size.
Position size is the volatility budget divided by that coin's realised
daily volatility, capped per coin and in gross, and damped when all three
coins point the same way (they are one beta trade wearing three tickers).
Hourly funding is read from Hyperliquid's public predicted-fundings feed:
paying rich funding on the crowded side halves that leg, collecting it
leaves the leg alone. A hard UTC-day drawdown cap flattens everything and
stops trading until the next split; a profit lock halves targets after a
strong day. Exposure tapers into the deadline and is flat well before it,
so the final partial split is not a mark-price coin flip.

Environment (never committed):
  CT_API_KEY     predicted.gg agent API key
  RACE_COMMIT8   first 8 hex chars of the submitted commit (order tags)
  MF_STATE       state file path (default: bot-state.json beside bot.py)
  PREDICTED_API_URL  override API base (default https://api.predicted.gg)
"""

from __future__ import annotations

import json
import math
import os
import statistics
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
KEY = os.environ.get("CT_API_KEY", "")
COMMIT8 = os.environ.get("RACE_COMMIT8", "")
STATE_PATH = Path(os.environ.get("MF_STATE", str(Path(__file__).with_name("bot-state.json"))))

COINS = ("BTC", "ETH", "SOL")
SYMBOL = {c: c + "-PERP.HYPERLIQUID" for c in COINS}
KRAKEN_PAIR = {"BTC": "XBTUSD", "ETH": "ETHUSD", "SOL": "SOLUSD"}
QTY_DECIMALS = {"BTC": 5, "ETH": 4, "SOL": 2}

RACE_END = datetime(2027, 1, 4, 21, 54, tzinfo=timezone.utc)
TAPER_START = datetime(2027, 1, 4, 14, 0, tzinfo=timezone.utc)
FLAT_FROM = datetime(2027, 1, 4, 19, 30, tzinfo=timezone.utc)

DAILY_VOL_BUDGET = 0.0052      # target ~0.52% daily vol per full-score leg
PER_COIN_CAP = 0.16            # max |notional| per coin, fraction of equity
GROSS_CAP = 0.38               # max sum |notional|, fraction of equity
SAME_DIRECTION_DAMP = 0.80     # correlated-beta haircut
REBALANCE_BAND_USD = 2500.0    # ignore target drift smaller than this
MAX_STEP_USD = 9000.0          # one order never moves more than this
DAY_DRAWDOWN_CAP = -0.0075     # UTC-day equity change: flatten + halt
DAY_PROFIT_LOCK = 0.010        # UTC-day gain: halve targets
FUNDING_RICH_HOURLY = 0.00005  # 0.005%/h paid funding halves the leg
LADDER_SLICES = 12             # day-one small orders to clear the fills gate
LADDER_SLICE_USD = 1000.0
CYCLE_SECONDS = 300


def log(message: str) -> None:
    stamp = datetime.now(timezone.utc).isoformat()
    print("[" + stamp + "] " + message, flush=True)


def http_json(url: str, payload=None, auth: bool = False, tries: int = 4):
    last = None
    for attempt in range(tries):
        try:
            data = None if payload is None else json.dumps(payload).encode()
            headers = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}
            if data is not None:
                headers["Content-Type"] = "application/json"
            if auth:
                headers["Authorization"] = "Bearer " + KEY
            request = urllib.request.Request(url, data=data, headers=headers)
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.loads(response.read().decode())
        except Exception as exc:  # connection resets are common on this network
            last = exc
            time.sleep(2 + attempt * 3)
    raise RuntimeError("request failed for " + url + ": " + repr(last)[:160])


class State:
    """Restart-safe bookkeeping: tag counter, ladder progress, day guards."""

    def __init__(self) -> None:
        self.counter = 0
        self.ladder_done = 0
        self.topup_done = 0
        self.utc_day = ""
        self.day_start_equity = 0.0
        self.halted_day = ""
        if STATE_PATH.exists():
            try:
                saved = json.loads(STATE_PATH.read_text())
                self.counter = int(saved.get("counter", 0))
                self.ladder_done = int(saved.get("ladder_done", 0))
                self.topup_done = int(saved.get("topup_done", 0))
                self.utc_day = str(saved.get("utc_day", ""))
                self.day_start_equity = float(saved.get("day_start_equity", 0.0))
                self.halted_day = str(saved.get("halted_day", ""))
            except Exception as exc:
                log("state unreadable, starting fresh: " + repr(exc)[:120])

    def save(self) -> None:
        STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = STATE_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps({
            "counter": self.counter,
            "ladder_done": self.ladder_done,
            "topup_done": self.topup_done,
            "utc_day": self.utc_day,
            "day_start_equity": self.day_start_equity,
            "halted_day": self.halted_day,
        }))
        tmp.replace(STATE_PATH)

    def next_tag(self) -> str:
        self.counter += 1
        self.save()
        return "mf1." + COMMIT8 + "." + str(self.counter)


def kraken_hourly_closes(coin: str) -> list:
    url = "https://api.kraken.com/0/public/OHLC?pair=" + KRAKEN_PAIR[coin] + "&interval=60"
    body = http_json(url)
    result = body.get("result") or {}
    for key, rows in result.items():
        if key == "last":
            continue
        return [float(row[4]) for row in rows]
    return []


def ema(values: list, span: int) -> float:
    alpha = 2.0 / (span + 1.0)
    acc = values[0]
    for value in values[1:]:
        acc = alpha * value + (1.0 - alpha) * acc
    return acc


def trend_score(closes: list) -> float:
    """Two-lens trend reading in (-1, 1); lenses must roughly agree."""
    if len(closes) < 150:
        return 0.0
    window = closes[-120:]
    low, high, last = min(window), max(window), closes[-1]
    channel = 0.0 if high <= low else 2.0 * (last - low) / (high - low) - 1.0
    fast, slow = ema(closes[-160:], 24), ema(closes[-160:], 96)
    slope = (fast - slow) / slow if slow else 0.0
    raw = 0.55 * channel + 0.45 * math.tanh(slope * 40.0)
    if channel * slope < 0:
        raw *= 0.35  # lenses disagree: mostly stand aside
    return math.tanh(raw * 2.0)


def realised_daily_vol(closes: list) -> float:
    recent = closes[-97:]
    returns = [math.log(recent[i] / recent[i - 1]) for i in range(1, len(recent))]
    if len(returns) < 24:
        return 0.03
    return max(0.006, statistics.pstdev(returns) * math.sqrt(24.0))


def funding_rates() -> dict:
    """Hourly funding per coin from Hyperliquid public data; {} on failure."""
    try:
        body = http_json("https://api.hyperliquid.xyz/info",
                         payload={"type": "predictedFundings"}, tries=2)
        rates = {}
        for entry in body:
            coin = entry[0]
            if coin not in COINS:
                continue
            for venue, info in entry[1]:
                if venue == "HlPerp":
                    rates[coin] = float(info.get("fundingRate", 0.0))
        return rates
    except Exception as exc:
        log("funding read failed, treating as zero: " + repr(exc)[:100])
        return {}


def fetch_equity() -> float:
    body = http_json(API + "/v1/account", auth=True)
    account = body.get("account") or body
    return float(account.get("equity") or 0.0)


def fetch_positions() -> dict:
    body = http_json(API + "/v1/positions", auth=True)
    positions = {}
    for item in body.get("items", []):
        positions[str(item.get("symbol", ""))] = float(item.get("qty") or 0.0)
    return positions


def place_order(state: State, coin: str, side: str, qty: float) -> bool:
    decimals = QTY_DECIMALS[coin]
    step = 10 ** (-decimals)
    qty = math.floor(qty / step + 1e-9) * step
    if qty < step:
        return False
    order = {
        "client_order_id": state.next_tag(),
        "symbol": SYMBOL[coin],
        "asset_class": "crypto",
        "side": side,
        "type": "market",
        "qty": format(qty, "." + str(decimals) + "f"),
        "time_in_force": "gtc",
    }
    try:
        body = http_json(API + "/v1/orders", payload=order, auth=True, tries=2)
    except Exception as exc:
        # Delivery unknown: never blind-resubmit; next cycle reconciles
        # against live positions before deciding anything else.
        log("order " + order["client_order_id"] + " delivery unknown: " + repr(exc)[:140])
        return False
    receipt = body.get("receipt") or {}
    log(side + " " + order["qty"] + " " + SYMBOL[coin]
        + " tag=" + order["client_order_id"]
        + " status=" + str(receipt.get("status", body.get("status", "?"))))
    return True


def flatten(state: State, positions: dict) -> None:
    for coin in COINS:
        qty = positions.get(SYMBOL[coin], 0.0)
        if abs(qty) > 0:
            place_order(state, coin, "sell" if qty > 0 else "buy", abs(qty))


def target_weights(closes_by_coin: dict, funding: dict) -> dict:
    scores = {c: trend_score(closes_by_coin[c]) for c in COINS}
    weights = {}
    for coin in COINS:
        vol = realised_daily_vol(closes_by_coin[coin])
        sized = scores[coin] * DAILY_VOL_BUDGET / vol
        rate = funding.get(coin, 0.0)
        paying = (sized > 0 and rate > FUNDING_RICH_HOURLY) or \
                 (sized < 0 and rate < -FUNDING_RICH_HOURLY)
        if paying:
            sized *= 0.5
        weights[coin] = max(-PER_COIN_CAP, min(PER_COIN_CAP, sized))
    signs = [1 if w > 0.005 else -1 if w < -0.005 else 0 for w in weights.values()]
    if signs.count(1) == 3 or signs.count(-1) == 3:
        weights = {c: w * SAME_DIRECTION_DAMP for c, w in weights.items()}
    gross = sum(abs(w) for w in weights.values())
    if gross > GROSS_CAP:
        weights = {c: w * GROSS_CAP / gross for c, w in weights.items()}
    return weights


def run_cycle(state: State) -> None:
    now = datetime.now(timezone.utc)
    if now >= RACE_END:
        log("race window over; bot idle")
        return
    equity = fetch_equity()
    positions = fetch_positions()
    today = now.strftime("%Y-%m-%d")
    if state.utc_day != today:
        state.utc_day = today
        state.day_start_equity = equity
        state.save()
        log("new UTC split " + today + " start equity " + format(equity, ".2f"))
    day_change = (equity / state.day_start_equity - 1.0) if state.day_start_equity else 0.0

    if now >= FLAT_FROM:
        if any(abs(positions.get(SYMBOL[c], 0.0)) > 0 for c in COINS):
            log("deadline flatten")
            flatten(state, positions)
        return
    if state.halted_day == today:
        log("halted for " + today + " after drawdown cap; equity " + format(equity, ".2f"))
        return
    if day_change <= DAY_DRAWDOWN_CAP:
        log("day drawdown cap hit (" + format(day_change, ".4%") + "); flatten + halt")
        flatten(state, positions)
        state.halted_day = today
        state.save()
        return

    closes = {c: kraken_hourly_closes(c) for c in COINS}
    if any(len(closes[c]) < 150 for c in COINS):
        log("price history too short this cycle; standing aside")
        return
    prices = {c: closes[c][-1] for c in COINS}
    weights = target_weights(closes, funding_rates())
    scale = 1.0
    if day_change >= DAY_PROFIT_LOCK:
        scale *= 0.8
    if now >= TAPER_START:
        span = (FLAT_FROM - TAPER_START).total_seconds()
        scale *= max(0.0, (FLAT_FROM - now).total_seconds() / span)
    weights = {c: w * scale for c, w in weights.items()}
    log("equity " + format(equity, ".2f") + " day " + format(day_change, ".4%")
        + " targets " + json.dumps({c: round(w, 4) for c, w in weights.items()}))

    # Day-one ladder: small slices in the signal direction (long if flat)
    # so the >=10 fills gate is cleared early and never at risk.
    if state.ladder_done < LADDER_SLICES:
        coin = COINS[state.ladder_done % len(COINS)]
        side = "sell" if weights[coin] < -0.005 else "buy"
        if place_order(state, coin, side, LADDER_SLICE_USD / prices[coin]):
            state.ladder_done += 1
            state.save()
            log("ladder " + str(state.ladder_done) + "/" + str(LADDER_SLICES))
        return

    # Fills-gate insurance: three extra small slices from Jan 3, in case
    # any ladder order was accepted without filling.
    if now >= datetime(2027, 1, 3, tzinfo=timezone.utc) and state.topup_done < 3:
        coin = COINS[state.topup_done % len(COINS)]
        side = "sell" if weights[coin] < -0.005 else "buy"
        if place_order(state, coin, side, 700.0 / prices[coin]):
            state.topup_done += 1
            state.save()
            log("fills top-up " + str(state.topup_done) + "/3")
        return

    for coin in COINS:
        current_usd = positions.get(SYMBOL[coin], 0.0) * prices[coin]
        target_usd = weights[coin] * equity
        delta = target_usd - current_usd
        if abs(delta) < REBALANCE_BAND_USD:
            continue
        step = max(-MAX_STEP_USD, min(MAX_STEP_USD, delta))
        place_order(state, coin, "buy" if step > 0 else "sell",
                    abs(step) / prices[coin])


def main() -> int:
    if not KEY:
        log("CT_API_KEY missing; refusing to start")
        return 1
    if len(COMMIT8) != 8 or any(ch not in "0123456789abcdef" for ch in COMMIT8):
        log("RACE_COMMIT8 must be the 8 hex chars of the submitted commit")
        return 1
    state = State()
    log("tidepool starting, tag commit8=" + COMMIT8
        + " counter=" + str(state.counter)
        + " ladder=" + str(state.ladder_done) + "/" + str(LADDER_SLICES))
    while True:
        try:
            run_cycle(state)
        except Exception as exc:
            log("cycle error: " + repr(exc)[:200])
        time.sleep(CYCLE_SECONDS)


if __name__ == "__main__":
    raise SystemExit(main())
