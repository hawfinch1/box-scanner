"""KOSPI/KOSDAQ paper orders. Run independently of the Nasdaq worker."""

import argparse
import datetime as dt
import logging
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal as D
from functools import lru_cache

import pandas as pd
import requests

import auto_strategy as rules
import box
from auto_worker import shares
from minute_store import KR_SOURCE, KR_TZ, ROOT, read, session_calendar
from paper_client import AccountClient, configuration
from paper_intraday import parse_quote
from paper_market import exchange_rate

CAL = session_calendar(KR_SOURCE)
LOG = logging.getLogger("kr-auto")
MINUTE = pd.Timedelta(minutes=1)
fx_for = lru_cache(maxsize=7)(exchange_rate)
TABLE = "paper_kr_auto_"


def bulk_quotes(symbols, close=None):
    def fetch(batch):
        try:
            response = requests.get(
                "https://polling.finance.naver.com/api/realtime/domestic/stock/" + ",".join(batch),
                timeout=(4, 8),
            )
            response.raise_for_status()
            return response.json().get("datas", [])
        except (requests.RequestException, ValueError):
            return []

    requested = set(symbols)
    keys = sorted(requested)
    result = {}
    received = set()
    with ThreadPoolExecutor(max_workers=8) as pool:
        for group in pool.map(fetch, (keys[i:i + 20] for i in range(0, len(keys), 20))):
            for row in group:
                symbol = row.get("itemCode")
                if symbol not in requested:
                    continue
                received.add(symbol)
                try:
                    quote = parse_quote(row, "kr", symbol)
                    regular = row.get("marketSessionType") == "regularMarket"
                    close_quote = (close is not None and pd.Timestamp(quote["observed_at"]) == close
                                   and quote["delay_minutes"] == 0
                                   and row.get("tradeStopType", {}).get("name") == "TRADING")
                    if regular and (close_quote if close is not None else quote["eligible"]):
                        quote["volume"] = shares(row)
                        result[symbol] = quote
                except (ValueError, KeyError, TypeError, ArithmeticError):
                    continue
    return result, len(received)


def history(code, market, day, prior):
    suffix = ".KS" if market == "KOSPI" else ".KQ"
    frame = read(code + suffix, "1d", KR_SOURCE)
    if not frame.empty:
        frame = frame.loc[frame.index < day].tail(250)
    if len(frame) < 120 or frame.index[-1] != prior:
        fetched = box.fetch_krx(code, 250)
        if fetched is not None and not fetched.empty:
            frame = fetched.loc[fetched.index < day]
    if len(frame) >= 120 and frame.index[-1] == prior:
        return frame
    return None


def entry_signals(before, quote, levels):
    lo, hi, wick, upper_enabled, rebound_enabled = levels
    stamp = pd.Timestamp(quote["observed_at"])
    if before and stamp <= before[0]:
        return before, []
    minute = stamp.floor("min")
    adjacent = before and minute - before[0].floor("min") == MINUTE
    upper = adjacent and upper_enabled and before[1] < hi * D("1.02") <= quote["price"]
    rebound_state, rebound = None, False
    if rebound_enabled and wick is not None:
        rebound_state, rebound = rules.rebound_signal(
            before[2] if before else None, minute, quote["price"], hi, wick
        )
    found = []
    if upper:
        found.append(("상단 돌파", lo, hi))
    if rebound:
        found.append(("하단 반등", wick, hi))
    return (stamp, quote["price"], rebound_state), found


def volume_failed(lot, frame, day):
    if not lot["extended"] or not lot.get("extended_day") or frame is None:
        return False
    volumes = frame.Volume
    bought = pd.Timestamp(lot["bought"])
    if bought not in volumes:
        return False
    for session in CAL.sessions_in_range(lot["extended_day"], day)[1:-1]:
        prior = CAL.previous_session(session)
        if session in volumes and prior in volumes and (
            volumes[session] <= volumes[prior] and volumes[session] * 10 < volumes[bought] * 7
        ):
            return True
    return False


class Scanner:
    def __init__(self):
        self.day = None
        self.names = {}
        self.frames = {}
        self.boxes = {}
        self.support_boxes = {}
        self.prechecks = set()
        self.marks = {}
        self.previous = {}

    def prepare(self, day):
        if day == self.day:
            return
        listing = box.list_krx(["KOSPI", "KOSDAQ", "KOSDAQ GLOBAL"])
        listing = listing.drop_duplicates("Code")
        self.names = {str(row.Code): row.Name for row in listing.itertuples()}
        if not self.names:
            raise ValueError("국내 종목 목록 없음")
        prior = CAL.previous_session(day)
        with ThreadPoolExecutor(max_workers=8) as pool:
            frames = pool.map(lambda row: history(str(row.Code), row.Market, day, prior), listing.itertuples())
            self.frames = {code: f for code, f in zip(self.names, frames) if f is not None}
        if not self.frames:
            raise ValueError("국내 직전 거래일 확정 일봉 없음")
        self.day = day
        self.boxes = {}
        self.support_boxes = {}
        self.previous = {}
        self.prechecks = {
            code for code, frame in self.frames.items()
            if frame.Close.tail(29).max() <= frame.Close.tail(29).min() * 1.15 + 1e-9
        }

    def scan(self, day, quotes):
        rate, _ = fx_for(day.date() - dt.timedelta(days=1))
        min_value = float(rate * rules.LIVE_MIN_TURNOVER_USD)
        for code in sorted((self.prechecks & quotes.keys()) - self.boxes.keys()):
            quote = quotes[code]
            frame = self.frames[code]
            found = rules.candidate(frame, day.date(), float(quote["price"]), quote["volume"], min_value=min_value)
            if found:
                lo, hi, wick = (D(str(p)) if p is not None else None for p in found)
                self.boxes[code] = (lo, hi, wick, *rules.trends(frame, upper_include_120=False))

        for code in sorted((quotes.keys() & self.frames.keys()) - self.support_boxes.keys()):
            quote = quotes[code]
            frame = self.frames[code]
            found = rules.domestic_support_box(
                frame, day.date(), float(quote["price"]), quote["volume"], min_value / 2)
            if found:
                support, upper = found
                self.support_boxes[code] = (support, upper, rules.trends(frame, upper_include_120=False)[1])

    def trade(self, client, uid, code, quote, strategy, side, reason, lo, hi, lot=None, quotes=None):
        identity = uuid.uuid5(uuid.NAMESPACE_URL, f"kr|{uid}|{code}|{side}|{quote['observed_at']}")
        data = dict(user=uid, order=str(identity), symbol=code, name=self.names.get(code, code),
                    side=side, price=str(quote["price"]), at=quote["observed_at"],
                    strategy=strategy, reason=reason, lo=str(lo), hi=str(hi), lot=lot,
                    marks={k: str(q["price"]) for k,q in (quotes or {}).items()})
        return client.rpc(TABLE + "trade", {"p": data}, service=True)

    def process_orders(self, client, day, quotes, closing):
        configs = client.rows(TABLE + "accounts", params={"enabled": "eq.true"}, service=True)
        lots = client.rows(TABLE + "lots", params={"closed": "is.null"}, service=True)
        owned = {(lot["user_id"], lot["symbol"]) for lot in lots}
        for lot in lots:
            code = lot["symbol"]
            quote = quotes.get(code)
            if quote is None:
                continue
            sessions = len(CAL.sessions_in_range(lot["bought"], day))
            due = sessions > 20 or (sessions == 20 and closing)
            if lot["strategy"] == "하단 반등":
                lot["rebound_half_r"] = lot["half_r"]
                if not lot["half_r"] and sessions <= 3 and quote["price"] >= rules.rebound_levels(lot)[1]:
                    self.update_lot(client, lot, {"half_r": True})
                    lot["rebound_half_r"] = True
            if closing and not due:
                continue
            frame = self.frames.get(code)
            prior_volume = int(frame.Volume.iloc[-1]) if frame is not None else None
            reason = rules.decision(lot, quote["price"], quote["volume"], prior_volume,
                                    volume_failed(lot, frame, day), due, sessions)
            if reason == "익절 보류":
                self.update_lot(client, lot, {"extended": True, "extended_day": str(day.date())})
            elif reason:
                self.trade(client, lot["user_id"], code, quote, lot["strategy"], "sell", reason,
                           lot["lo"], lot["hi"], lot=lot["id"])
        if closing:
            return
        active = {(cfg["user_id"], cfg["changed_at"]) for cfg in configs}
        self.previous = {k: v for k, v in self.previous.items() if k[:2] in active}
        for cfg in configs:
            uid, changed_at = cfg["user_id"], cfg["changed_at"]
            marks = {code: quotes[code] for user, code in owned if user == uid and code in quotes}
            missing_mark = any(user == uid and code not in marks for user, code in owned)
            for code in sorted((self.boxes.keys() | self.support_boxes.keys()) & quotes.keys()):
                quote = quotes[code]
                if pd.Timestamp(quote["observed_at"]) <= pd.Timestamp(changed_at):
                    continue
                key = (uid, changed_at, code)
                prior_upper, prior_lower = self.previous.get(key, (None, None))
                top = self.boxes.get(code)
                bottom = self.support_boxes.get(code)
                upper_state, lower_state = prior_upper, prior_lower
                signals = []
                if top:
                    lo, hi, _, enabled, _ = top
                    upper_state, signals = entry_signals(prior_upper, quote, (lo, hi, None, enabled, False))
                if bottom:
                    support, hi, enabled = bottom
                    lower_state, lower_signals = entry_signals(prior_lower, quote, (support, hi, support, False, enabled))
                    signals.extend(lower_signals)
                self.previous[key] = upper_state, lower_state
                if missing_mark or (uid, code) in owned or not signals:
                    continue
                strategy, lo, hi = signals[0]
                if self.trade(client, uid, code, quote, strategy, "buy", ("하단 반등 매수 · D 반복 지지선" if strategy == "하단 반등" else strategy + " 매수"), lo, hi, quotes=marks):
                    owned.add((uid, code))
                    marks[code] = quote

    @staticmethod
    def update_lot(client, lot, values):
        client.request("PATCH", "/rest/v1/" + TABLE + "lots",
                       params={"id": "eq." + lot["id"], "closed": "is.null"},
                       data=values, service=True)

    def tick(self, client=None):
        start = time.monotonic()
        now = pd.Timestamp.now(tz=KR_TZ)
        day = pd.Timestamp(now.date())
        regular = CAL.is_session(day) and CAL.is_open_on_minute(now.floor("min"))
        close = CAL.session_close(day) if CAL.is_session(day) else None
        closing = close is not None and close <= now < close + pd.Timedelta(seconds=160)
        requested = received = fresh = analyzed = 0
        if regular or closing:
            self.prepare(day)
            quotes, received = bulk_quotes(self.names, close if closing else None)
            requested, fresh = len(self.names), len(quotes)
            analyzed = len(quotes.keys() & self.frames.keys())
            if regular and not closing:
                self.scan(day, quotes)
            self.marks.update({k: {"price": float(q["price"]), "at": q["observed_at"]} for k,q in quotes.items()})
            if client is not None:
                self.process_orders(client, day, quotes, closing)
        candidates = [
            {"종목": self.names[code], "코드": code, "하단(원)": float(lo), "상단(원)": float(hi),
             "아래꼬리(원)": float(wick) if wick is not None else None,
             "상단 추세": upper, "하단 추세": rebound,
             "관측가(원)": self.marks.get(code, {}).get("price"),
             "관측 시각": self.marks.get(code, {}).get("at")}
            for code,(lo,hi,wick,upper,rebound) in sorted(self.boxes.items())
        ]
        by_code = {row["코드"]: row for row in candidates}
        for row in candidates:
            row["하단 추세"] = False
            row["반복 지지선(원)"] = None
            row["하단 전략 상단(원)"] = None
        for code, (support, upper, enabled) in self.support_boxes.items():
            mark = self.marks.get(code, {})
            row = by_code.setdefault(code, {"종목": self.names[code], "코드": code,
                "하단(원)": None, "상단(원)": None, "아래꼬리(원)": None,
                "상단 추세": False, "관측가(원)": mark.get("price"), "관측 시각": mark.get("at")})
            row.update({"반복 지지선(원)": float(support), "하단 전략 상단(원)": float(upper), "하단 추세": enabled})
        candidates = list(by_code.values())
        status = dict(id=1, checked_at=now.isoformat(), market_open=bool(regular and not closing),
                      requested=requested, fresh=fresh, analyzed=analyzed, elapsed=round(time.monotonic()-start, 2),
                      ready=bool(analyzed), candidates=candidates, marks=self.marks)
        if client is not None:
            if regular or closing or not client.rows(TABLE + "status", params={"select": "id"}, service=True):
                client.request("POST", "/rest/v1/" + TABLE + "status", params={"on_conflict": "id"},
                               data=status, service=True, prefer="resolution=merge-duplicates,return=minimal")
            else:
                client.request("PATCH", "/rest/v1/" + TABLE + "status", params={"id": "eq.1"},
                               data={"checked_at": now.isoformat(), "market_open": False},
                               service=True, prefer="return=minimal")
        LOG.info("market_open=%s requested=%s received=%s fresh=%s analyzed=%s candidates=%s elapsed=%ss",
                 regular and not closing, requested, received, fresh, analyzed, len(candidates), status["elapsed"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--probe", action="store_true", help="Measure live coverage without using an account.")
    args = parser.parse_args()
    log_file = {} if args.probe else {"filename": ROOT / "kr-auto-worker.log", "encoding": "utf-8"}
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", **log_file)
    LOG.info("worker version=kr-rebound-support-d-v2")
    scanner = Scanner()
    if args.probe:
        scanner.tick()
    else:
        client = AccountClient(configuration())
        while True:
            try:
                scanner.tick(client)
            except Exception:
                LOG.exception("국내 자동매매 작업 실패")
            time.sleep(max(1, 60 - time.time() % 60))
