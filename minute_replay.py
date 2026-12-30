"""Offline simulation only. No imports from the account/order client."""

from collections import defaultdict
from dataclasses import asdict, dataclass
from decimal import Decimal as D
from itertools import pairwise

import numpy as np
import pandas as pd
import requests

import auto_strategy as rules
from indicators import indicators
from minute_store import (
    CAL,
    ETF,
    KR_ETF,
    KR_SOURCE,
    ROOT,
    bounds,
    read,
    save,
    session_calendar,
)

UP, DOWN, OLD, INV = "상단 돌파", "하단 반등", "하단 접근(비교)", "인버스 PSQ"
VERSION = "minute-lab-v2"
PSQ_BOX = "20일 거래량 박스 이탈"
PSQ_PRIOR = "전 거래일 저점"
PSQ_OPEN = "개장 30분 저점"
PSQ_REFERENCES = (PSQ_BOX, PSQ_PRIOR, PSQ_OPEN)
MIN = pd.Timedelta(minutes=1)
PARTIAL_TAKE = "+1R 절반 익절"


@dataclass(frozen=True)
class Settings:
    strategies: tuple = (UP, DOWN)
    capital: int = 10000000
    allocation: int = 500000
    reserve: float = 15
    target: float = 2
    stop: float = 1
    maturity: int = 20
    fee: float = 0.05
    slip: float = 0.05
    enhanced: bool = False
    score: int = 0
    trail: float = 0
    fixed_fx: float = 0
    source: str = "yahoo"
    rebound_min_r: float = 0
    upper_retest: bool = False
    psq_reference: str = PSQ_BOX
    rebound_partial: bool = False
    min_turnover_usd: float = 5_000_000
    upper_alignment_120: bool = True
    rebound_wick_cap: bool = False
    upper_repeated_resistance: bool = False
    five_case: str = ""
    research_exit: str = ""


def exchange(start, end):
    p = ROOT / "rates.parquet"
    a = pd.Timestamp(start) - pd.Timedelta(days=10)
    b = pd.Timestamp(end) - pd.Timedelta(days=1)
    rates = pd.read_parquet(p) if p.exists() else pd.DataFrame()
    if (
        rates.empty
        or rates.index.min() > a + pd.Timedelta(days=4)
        or rates.index.max() < b - pd.Timedelta(days=2)
    ):
        r = requests.get(
            f"https://api.frankfurter.dev/v1/{a.date()}..{b.date()}",
            params={"base": "USD", "symbols": "KRW"},
            timeout=20,
        )
        r.raise_for_status()
        extra = pd.DataFrame.from_dict(r.json()["rates"], orient="index")
        extra.index = pd.to_datetime(extra.index)
        rates = pd.concat([rates, extra]).sort_index()
        rates = rates[~rates.index.duplicated(keep="last")]
        save(p, rates)
    return rates.KRW


def expanded_candidate(hist, day, price, volume, min_value):
    from box import BoxParams, detect_box
    bar = pd.DataFrame([dict(Close=price, Volume=volume)], index=[pd.Timestamp(day)])
    found = detect_box(pd.concat([hist.tail(119), bar]), BoxParams(
        min_days=20, max_days=120, max_width_pct=15, min_touches=2, min_daily_vol_pct=.3))
    if found and found["avg_value"] >= min_value:
        lo = found["lower"]
        h = hist.loc[hist.index >= pd.Timestamp(found["start"])]
        lows = h.Low[(h.Low > 0) & (h.Low < lo) & (h.Low < h[["Open","Close"]].min(axis=1))]
        return lo, found["upper"], lows.min() if len(lows) else None


def repeated_support(closes, lo, hi):
    touch = closes <= lo + .2 * (hi - lo)
    lows = closes[touch].groupby((~touch).cumsum()[touch]).min()
    return float(lows.median()) if len(lows) >= 2 else None


def first_box(hist, bars, min_value=5_000_000, *, with_length=False, expanded=False):
    """Filter impossible prices by width and slope before applying live detector."""
    if len(hist) < 120 or bars.empty:
        return None
    minimum, touches = (20, 2) if expanded else (30, 3)
    offset = minimum - 2
    c = hist.Close.to_numpy(dtype=float)[-119:][::-1]
    if c[:minimum-1].max() > c[:minimum-1].min() * 1.15 + 1e-9:
        return None
    x = bars.Close.to_numpy()
    volumes = bars.Volume.cumsum().to_numpy()
    past_value = (hist.Close * hist.Volume).to_numpy()[-119:][::-1].cumsum()
    n = np.arange(minimum, 121)[:, None]
    upper = np.maximum(np.maximum.accumulate(c)[offset:, None], x)
    lower = np.minimum(np.minimum.accumulate(c)[offset:, None], x)
    width = upper - lower
    # Least squares in reverse order, today's provisional close at index 0.
    drift = np.abs(
        (
            np.cumsum(c * np.arange(1, 120))[offset:, None]
            - (n - 1) / 2 * (np.cumsum(c)[offset:, None] + x)
        )
        * 12
        / (n * (n + 1))
    )
    valid = (width > 0) & (upper <= lower * 1.15 + 1e-9) & (drift <= width * 0.5 + 1e-8)
    if not ((past_value[offset:] + x.max() * volumes[-1]) / n[:, 0] >= min_value).any():
        return None
    for i in np.flatnonzero(valid.any(axis=1)):
        indices = np.flatnonzero(valid[i])
        a = c[: i + minimum - 1, None]
        for line, sign in (
            (upper[i] - 0.2 * width[i], 1),
            (lower[i] + 0.2 * width[i], -1),
        ):
            thresholds, lookup = np.unique(line[indices], return_inverse=True)
            mask = a * sign >= thresholds * sign
            cnt = (mask[-1].astype(int) + (mask[:-1] & ~mask[1:]).sum(axis=0))[lookup]
            cnt += (x[indices] * sign >= line[indices] * sign) & ~mask[0, lookup]
            valid[i, indices] &= cnt >= touches
    # The detector uses the longest geometrically valid box, then checks
    # liquidity and daily volatility. Reject impossible minutes in one pass.
    eligible = np.flatnonzero(valid.any(axis=0))
    if not len(eligible):
        return None
    longest = len(n) - 1 - valid[::-1, eligible].argmax(axis=0)
    count = longest + minimum
    avg_value = (past_value[count - 2] + x[eligible] * volumes[eligible]) / count
    prior_returns = c[:-1] / c[1:] - 1
    latest = x[eligible] / c[0] - 1
    totals = prior_returns.cumsum()[count - 3] + latest
    squares = (prior_returns**2).cumsum()[count - 3] + latest**2
    variance = (squares - totals**2 / (count - 1)) / (count - 2)
    for i in eligible[(avg_value >= min_value - 1e-5) & (variance >= 0.003**2 - 1e-12)]:
        detector = expanded_candidate if expanded else rules.candidate
        box = detector(
            hist, bars.index[i].date(), x[i], volumes[i], min_value=min_value
        )
        if box:
            if with_length:
                return bars.index[i], box, int(count[np.searchsorted(eligible, i)])
            return bars.index[i], box
    return None


def repeated_resistance(closes, lower, upper):
    """Median of independent visits to the upper fifth of the fixed box."""
    touches = closes >= upper - 0.2 * (upper - lower)
    visits = (~touches).cumsum()
    peaks = closes[touches].groupby(visits[touches]).max()
    return float(peaks.median()) if len(peaks) >= 3 else upper


def quality(h, lo, hi):
    f = h.tail(30)
    c = f.Close
    low = c <= lo + 0.2 * (hi - lo)
    up = c >= hi - 0.2 * (hi - lo)
    return int(
        20 * bool((low & ~low.shift(fill_value=False)).sum() >= 3)
        + 20 * bool(f.Volume[c.diff() > 0].mean() > f.Volume[c.diff() < 0].mean())
        + 15 * bool(f.Low.tail(10).min() > f.Low.head(10).min())
        + 15 * bool(c.iloc[-1] > c.iloc[-21])
        + 15
        * bool(
            ((f[["Open", "Close"]].min(axis=1) - f.Low) > (f.High - f.Low) * 0.5)[
                low
            ].any()
        )
        + 10 * bool(c.tail(10).std() < c.head(10).std())
        + 5 * bool((up & ~up.shift(fill_value=False)).sum() >= 3)
    )


def retest_entries(bars, upper, factor=1.02):
    """Find a breakout, a later successful retest, then a separate confirmation."""
    deadline = retest = previous = None
    entries = {}
    for bar in bars.itertuples():
        t = bar.Index
        if (
            previous is None
            or t - previous.Index != MIN
            or (deadline is not None and t > deadline)
        ):
            deadline = retest = None
        if deadline is not None:
            if bar.Low < upper:
                deadline = retest = None
            elif retest is not None and bar.Close > retest.High:
                entries[t] = retest.Low
                deadline = retest = None
            elif retest is None and bar.Low <= upper * 1.005:
                retest = bar
        elif (
            previous is not None
            and t - previous.Index == MIN
            and previous.Close < upper * factor <= bar.Close
        ):
            deadline = t + 30 * MIN
        previous = bar
    return entries


def psq_entries(bars, daily, prior_day, opened, reference):
    if reference == PSQ_PRIOR:
        if prior_day not in daily.index:
            return {}
        level = float(daily.at[prior_day, "Low"])
    else:
        opening = bars.loc[bars.index < opened + 30 * MIN]
        if not opening.index.equals(pd.date_range(opened, periods=30, freq="min")):
            return {}
        level = float(opening.Low.min())
        bars = bars.loc[bars.index >= opened + 30 * MIN]
    below = bars.Close < level
    adjacent = bars.index.to_series().diff().eq(MIN)
    confirmed = below & below.shift(fill_value=False) & adjacent
    return {t: [(INV, level, level, 0)] for t in bars.index[confirmed]}


def signals(hist, bars, previous, cfg, inverse=False, *, min_value=None, detected=None):
    options = {} if min_value is None else {"min_value": min_value}
    if cfg.upper_repeated_resistance and not inverse:
        options["with_length"] = True
    if cfg.five_case in ("D", "E"):
        options.update(expanded=True, with_length=True)
    found = detected or first_box(hist, bars, **options)
    if not found:
        return {}
    t0, (lo, hi, wick), *length = found
    upper_line = repeated_resistance(hist.Close.tail(length[0] - 1), lo, hi) if cfg.upper_repeated_resistance and length else hi
    anchor = max(wick, 0.99 * lo) if wick is not None and cfg.rebound_wick_cap else wick
    if cfg.five_case in ("D", "E"):
        anchor = wick = repeated_support(hist.Close.tail(length[0]-1), lo, hi)
    score = quality(hist, lo, hi)
    if score < cfg.score:
        return {}
    upper, lower = rules.trends(hist)
    if not inverse and not cfg.upper_alignment_120:
        flags = indicators(hist, include_120=False)
        upper = (
            flags["Supertrend"].startswith("상승")
            and flags["골든크로스"] in ("오늘 완성", "유지")
            and all(flags[f"{n}일선 방향"] == "상승" for n in (20, 60))
        )
    if cfg.five_case == "E":
        upper = (flags["Supertrend"].startswith("상승") and flags["20일선 방향"] == "상승"
                 and hist.Close.tail(5).mean() > hist.Close.tail(20).mean())
    if inverse:
        flags = indicators(hist, include_120=True)
        if not (
            flags["데드크로스"] in ("오늘 완성", "유지")
            and flags["Supertrend"].startswith("하락")
            and all(flags[f"{n}일선 방향"] == "하락" for n in (20, 60))
        ):
            return {}
    v = bars.Volume.cumsum()
    rel = pd.Series(np.nan, index=bars.index)
    if len(previous) == 20 and (inverse or cfg.enhanced):
        avg = pd.concat(
            [b.Volume.cumsum().set_axis(b.index.time) for b in previous], axis=1
        ).mean(axis=1, skipna=False)
        rel = v / avg.reindex(bars.index.time).set_axis(bars.index).replace(0, np.nan)
    close = bars.Close.loc[t0:]
    retests = (
        retest_entries(bars.loc[t0:], upper_line, 1.01 if cfg.five_case else 1.02)
        if upper and cfg.upper_retest and not inverse
        else {}
    )
    out = defaultdict(list)
    prev = None
    arm = False
    consecutive = run = 0
    for t, x in close.items():
        if prev is None or prev[0] + MIN != t:
            prev, arm, consecutive, run = None, False, 0, 0
        if upper and cfg.upper_retest and not inverse:
            if t in retests:
                out[t].append((UP, retests[t], upper_line, score))
        elif inverse or (upper and cfg.enhanced):
            outside = x <= lo * 0.98 if inverse else x >= upper_line * 1.02
            if not outside:
                run = 0
            elif run or prev:
                run += 1
            if run == 3 and rel[t] >= 1.5 and (inverse or x <= upper_line * 1.05):
                out[t].append((INV if inverse else UP, lo, upper_line, score))
        elif upper and prev and prev[1] < upper_line * 1.02 <= x:
            out[t].append((UP, lo, upper_line, score))
        if not inverse and lower:
            if prev and prev[1] > lo * 1.005 and lo < x <= lo * 1.005:
                out[t].append((OLD, lo, hi, score))
            if anchor is not None:
                if x < anchor * 1.005:
                    arm, consecutive = x >= anchor, 0
                elif arm:
                    consecutive += 1
                    if consecutive == 2:
                        if x < hi:
                            out[t].append((DOWN, wick, hi, score))
                        arm = False
        prev = t, x
    return out


def upper_exit(lot, bar, mode):
    entry = lot["entry"]
    if mode == "upper1":
        if bar.Low <= lot["hi"]:
            return "저항선 재이탈"
        if bar.High >= entry + (entry - lot["hi"]):
            return "+1R 익절"
        return None
    if mode == "upper4" and lot.get("partial_done"):
        if bar.Low <= max(entry, lot["peak"] * .993):
            return "잔여분 본전 또는 고점 대비 0.7% 추적"
        return None
    stop = .99 if mode == "upper2" else .985
    if bar.Low <= entry * stop:
        return "고정 손절"
    target = 1.02 if mode == "upper3" else 1.015
    if bar.High >= entry * target:
        if mode == "upper4" and lot["qty"] >= 2:
            return PARTIAL_TAKE
        return "고정 익절"
    return None


def exit_reason(lot, bar, cfg, volume, age, qqq):
    entry = lot["entry"]
    px = bar.Close
    if age > lot["limit"]:
        return "보유 만기"
    if lot["strategy"] == INV:
        if cfg.psq_reference != PSQ_BOX:
            return "QQQ 기준선 회복" if qqq is not None and qqq >= lot["lo"] else None
        if bar.Low <= entry * 0.985:
            return "인버스 손절"
        if qqq is not None and qqq >= lot["lo"]:
            return "QQQ 박스 복귀"
        if bar.High >= entry * 1.02:
            return "인버스 익절"
    elif lot["strategy"] == UP:
        if cfg.research_exit in ("upper1", "upper2", "upper3", "upper4"):
            return upper_exit(lot, bar, cfg.research_exit)
        if cfg.upper_retest and bar.Low <= lot["lo"]:
            return "재확인 저점 이탈"
        if bar.Low <= lot["hi"]:
            return "박스 재진입"
        why = rules.decision(
            lot, D(str(px)), volume, lot["prior"], lot["failed"], False
        )
        if why == "익절 보류":
            lot["extended"] = True
        elif why:
            return why
    else:
        if lot["strategy"] == DOWN and cfg.rebound_partial and lot.get("partial_done"):
            if bar.Low <= entry:
                return "잔여분 본전 손절"
            if bar.High >= lot["hi"]:
                return "잔여분 박스 상단 익절"
            return None
        stop = lot["lo"] * (1 - cfg.stop / 100)
        if bar.Low <= stop:
            return "하단 이탈"
        if lot["strategy"] == DOWN and cfg.research_exit:
            risk = entry - stop
            if cfg.research_exit == "support":
                minute = bar.Index
                consecutive = lot.get("last_minute")
                lot["under"] = (lot.get("under", 0) if consecutive and
                                pd.Timestamp(consecutive) + MIN == minute else 0) + 1 if px < lot["lo"] else 0
                lot["last_minute"] = minute.isoformat()
                if lot["under"] >= 3:
                    return "지지선 아래 3분 마감"
            elif cfg.research_exit == "time" and age == 1:
                if bar.High >= entry + risk * .3:
                    lot["progress"] = True
                if bar.Index >= pd.Timestamp(lot["entered"]) + 59 * MIN and not lot.get("progress"):
                    return "60분 내 0.3R 미달"
            elif cfg.research_exit == "trail" and lot["peak"] >= entry + risk:
                if px <= lot["peak"] * .993:
                    return "1R 이후 최고가 대비 0.7% 하락"
        if lot["strategy"] == OLD:
            if bar.High >= lot["hi"]:
                return "상단 도달"
        else:
            risk = entry - stop
            if age <= 3 and bar.High >= entry + risk * 0.5:
                lot["half"] = True
            if age > 3 and not lot["half"]:
                return "3거래일 0.5R 미달"
            if bar.High >= entry + risk and cfg.research_exit != "trail":
                return (
                    PARTIAL_TAKE
                    if cfg.rebound_partial
                    and lot["strategy"] == DOWN
                    and lot.get("qty", 1) >= 2
                    else "+1R 익절"
                )
    if cfg.trail and lot["peak"] > entry and px <= lot["peak"] * (1 - cfg.trail / 100):
        return "추적 매도"


def replay(symbols, start, end, cfg=Settings(), progress=None, *, state=None, prepared=None):
    if (
        cfg.rebound_min_r < 0
        or not np.isfinite(cfg.min_turnover_usd)
        or cfg.min_turnover_usd <= 0
        or cfg.psq_reference not in PSQ_REFERENCES
        or cfg.fixed_fx < 0
        or cfg.fee < 0
        or cfg.slip < 0
        or not cfg.capital > 0
        or not 0 <= cfg.reserve < 100
        or cfg.allocation <= 0
        or cfg.stop <= 0
        or cfg.maturity < 1
    ):
        raise ValueError("자금 및 전략 조건 확인 필요")
    market_kr = cfg.source == KR_SOURCE
    calendar = session_calendar(cfg.source) if market_kr else CAL
    benchmark, inverse_etf = KR_ETF if market_kr else ETF
    market_etfs = {benchmark, inverse_etf}
    days = calendar.sessions_in_range(start, end)
    if not len(days):
        raise ValueError("거래일 없음")
    rates = None if cfg.fixed_fx else exchange(start, end)
    candidates = (set(symbols) if set(cfg.strategies) - {INV} else set()) | market_etfs
    cash = cfg.capital if state is None else state["cash"]
    lots = (
        {}
        if state is None
        else {
            tuple(key): dict(lot, day=pd.Timestamp(lot["day"]))
            for key, lot in state["lots"]
        }
    )
    marks = {} if state is None else dict(state["marks"])
    waiting = (
        {}
        if state is None
        else {tuple(key): reason for key, reason in state["waiting"]}
    )
    names = sorted(candidates | {key[0] for key in lots})
    fills, curve, issues = [], [], []
    fee, slip = cfg.fee / 100, cfg.slip / 100

    def equity():
        return cash + sum(marks[s] * fx * l["qty"] for (s, _), l in lots.items())

    # Bounded working set per symbol group, cached for small research runs.
    from functools import lru_cache

    # Cache one month of the universe without creating a DataFrame per session.
    # Longer experiments keep the working set bounded.
    need_volume_history = cfg.enhanced or (
        INV in cfg.strategies and cfg.psq_reference == PSQ_BOX
    )
    first_day = (
        calendar.session_offset(days[0], -20) if need_volume_history else days[0]
    )
    first_minute = bounds(first_day, cfg.source)[0]
    last_minute = bounds(days[-1], cfg.source)[1]

    @lru_cache(maxsize=len(names) if len(days) <= 23 else 128)
    def load(s):
        minutes = read(s, "1m", cfg.source)
        offsets = {}
        if len(minutes):
            minutes = minutes.loc[
                (minutes.Volume > 0)
                & (minutes.index >= first_minute)
                & (minutes.index < last_minute)
            ]
            dates = minutes.index.tz_localize(None).normalize()
            changes = np.r_[0, np.flatnonzero(dates[1:] != dates[:-1]) + 1, len(dates)]
            offsets = {dates[a]: (a, b) for a, b in pairwise(changes) if a < b}
        return read(s, "1d", cfg.source), minutes, offsets

    has_data = prepared is not None
    base = None if state is None else state["base"]
    elapsed_sessions = 0 if state is None else state["sessions"]
    for j, d in enumerate(days, start=elapsed_sessions):
        if progress:
            progress(j - elapsed_sessions, len(days))
        op, cl = bounds(d, cfg.source)
        usdkrw = cfg.fixed_fx or float(rates.loc[rates.index < d].iloc[-1])
        fx = 1 if market_kr else usdkrw
        events = defaultdict(dict)
        triggers = defaultdict(list)
        prior = calendar.previous_session(d)
        inverse_intraday = cfg.psq_reference != PSQ_BOX
        inverse_entered = False
        kr_closes = {}
        for s in names:
            h, minutes, offsets = load(s)
            if d not in offsets:
                issues.append((s, d, "분봉 없음", 0))
                continue
            if market_kr and d in h.index:
                kr_closes[s] = float(h.at[d, "Close"])
            begin, end_offset = offsets[d]
            b = minutes.iloc[begin:end_offset]
            if s not in market_etfs or (s == inverse_etf and INV in cfg.strategies):
                has_data = True
            if len(b) != (cl - op) // MIN:
                issues.append((s, d, "미관측 분 존재", len(b)))
            hist = h.loc[h.index < d].tail(250) if len(h) else h
            good = len(hist) >= 120 and hist.index[-1] == prior
            if not good and not (s in market_etfs and inverse_intraday):
                issues.append((s, d, "선행 일봉 부족", len(hist)))
            sig = {}
            if prepared is not None:
                sig = prepared.get(s, {})
            elif s == benchmark and INV in cfg.strategies and inverse_intraday:
                sig = psq_entries(b, hist, prior, op, cfg.psq_reference)
                if cfg.psq_reference == PSQ_PRIOR and prior not in hist.index:
                    issues.append((s, d, "전 거래일 저점 자료 없음", 0))
                if (
                    cfg.psq_reference == PSQ_OPEN
                    and len(b.loc[b.index < op + 30 * MIN]) != 30
                ):
                    issues.append((s, d, "개장 30분 자료 부족", 0))
            elif (
                good and s != inverse_etf and (s != benchmark or INV in cfg.strategies)
            ):
                past = []
                if cfg.enhanced or s == benchmark:
                    sessions = calendar.sessions_window(d, -21)[:-1]
                    for day in sessions:
                        if day in offsets:
                            start_offset, stop_offset = offsets[day]
                            past.append(minutes.iloc[start_offset:stop_offset])
                if (cfg.enhanced or s == benchmark) and len(past) < 20:
                    issues.append((s, d, "거래량 비교 20일 부족", len(past)))
                if market_kr or cfg.min_turnover_usd != 5_000_000:
                    params = {
                        "min_value": cfg.min_turnover_usd * (usdkrw if market_kr else 1)
                    }
                else:
                    params = {}
                sig = signals(hist, b, past[-20:], cfg, s == benchmark, **params)
            target = inverse_etf if s == benchmark else s
            for t, choices in sig.items() if s in candidates else ():
                for st, lo, hi, score in choices:
                    last_entry = cl - MIN if st == INV and inverse_intraday else cl
                    if st in cfg.strategies and t + MIN < last_entry:
                        triggers[t + MIN].append((target, st, lo, hi, score))
            if s == inverse_etf and INV not in cfg.strategies:
                continue
            if not sig and s not in market_etfs and not any(k[0] == s for k in lots):
                continue
            prev = float(hist.Volume.iloc[-1]) if good else None
            for (sym, _), lot in lots.items():
                if sym == s:
                    lot["prior"] = prev
                    if (
                        good
                        and lot["extended"]
                        and lot["day"] in hist.index
                        and len(hist) > 1
                    ):
                        lot["failed"] |= (
                            prev <= hist.Volume.iloc[-2]
                            and prev < 0.7 * hist.at[lot["day"], "Volume"]
                        )
            active = b.assign(Cum=b.Volume.cumsum())
            if s not in market_etfs and not any(k[0] == s for k in lots):
                active = active.loc[min(sig) + MIN :]
            for bar in active.itertuples():
                events[bar.Index][s] = (bar, prev)
        for t, rows in sorted(events.items()):
            for s, (bar, _) in rows.items():
                marks[s] = bar.Open

            def close_lot(key, price, why, stamp, fx=fx):
                nonlocal cash
                s, st = key
                l = lots[key]
                waiting.pop(key, None)
                partial = why == PARTIAL_TAKE
                quantity = l["qty"] // 2 if partial else l["qty"]
                allocated_cost = (
                    l["cost"] * quantity / l["qty"] if partial else l["cost"]
                )
                price *= 1 - slip
                proceeds = price * quantity * fx * (1 - fee)
                cash += proceeds
                fills.append(
                    {
                        "time": stamp,
                        "symbol": s,
                        "strategy": st,
                        "side": "매도",
                        "qty": quantity,
                        "price": price,
                        "fx": fx,
                        "pnl": proceeds - allocated_cost,
                        "usd": (price * (1 - fee) - l["entry"] * (1 + fee)) * quantity,
                        "reason": why,
                        "score": l["score"],
                        "peak": l["peak"] / l["entry"] - 1,
                        "trough": l["trough"] / l["entry"] - 1,
                    }
                )
                if partial:
                    l["qty"] -= quantity
                    l["cost"] -= allocated_cost
                    l["partial_done"] = True
                else:
                    del lots[key]

            for key, l in list(lots.items()):
                s, st = key
                if s not in rows:
                    continue
                if j - l["j"] >= l["limit"]:
                    if waiting.get(key) == PARTIAL_TAKE:
                        waiting.pop(key)
                    waiting.setdefault(key, "보유 만기")
                if key in waiting:
                    close_lot(key, marks[s], waiting[key], t)
            for s, st, lo, hi, score in sorted(
                triggers.get(t, []), key=lambda x: (-x[-1], x[0], x[1])
            ):
                if cfg.five_case and any(k[0] == s for k in lots):
                    continue
                if (s, st) in lots or s not in rows:
                    continue
                if st == INV and inverse_intraday and inverse_entered:
                    continue
                price = marks[s] * (1 + slip)
                if st == DOWN and cfg.rebound_min_r:
                    risk = price - lo * (1 - cfg.stop / 100)
                    if hi - price + 1e-9 < cfg.rebound_min_r * risk:
                        continue
                if st == UP and cfg.upper_retest and price <= lo:
                    continue
                if (st in (DOWN, OLD) and not lo < price < hi) or (
                    st == UP and (price <= hi or (cfg.enhanced and price > hi * 1.05))
                ):
                    continue
                unit = price * fx * (1 + fee)
                qty = int(
                    min(cfg.allocation, cash - equity() * cfg.reserve / 100) // unit
                )
                if qty < 1:
                    continue
                cash -= unit * qty
                if st == INV:
                    inverse_entered = True
                lots[s, st] = {
                    "day": d,
                    "j": j,
                    "strategy": st,
                    "lo": lo,
                    "hi": hi,
                    "entry": price,
                    "entered": t.isoformat(),
                    "qty": qty,
                    "cost": unit * qty,
                    "score": score,
                    "peak": price,
                    "trough": price,
                    "extended": False,
                    "failed": False,
                    "prior": rows[s][1],
                    "target": cfg.target,
                    "half": False,
                    "limit": (1 if inverse_intraday else 5)
                    if st == INV
                    else cfg.maturity,
                }
                fills.append(
                    {
                        "time": t,
                        "symbol": s,
                        "strategy": st,
                        "side": "매수",
                        "qty": qty,
                        "price": price,
                        "fx": fx,
                        "reason": st,
                        "score": score,
                    }
                )
            for s, (bar, _) in rows.items():
                marks[s] = bar.Close
            qqq = rows[benchmark][0].Close if benchmark in rows else None
            if base is None and qqq:
                base = rows[benchmark][0].Open * fx
            for key, l in lots.items():
                if key[0] in rows:
                    bar = rows[key[0]][0]
                    why = exit_reason(l, bar, cfg, bar.Cum, j - l["j"] + 1, qqq)
                    if why and market_kr:
                        why = why.replace("QQQ", "KODEX 200")
                    l["peak"] = max(l["peak"], bar.High)
                    l["trough"] = min(l["trough"], bar.Low)
                    if why:
                        waiting.setdefault(key, why)
            if not market_kr and t + MIN == cl:
                for key, l in list(lots.items()):
                    if key[0] in rows and j - l["j"] + 1 >= l["limit"]:
                        reason = (
                            "당일 종가 청산"
                            if key[1] == INV and inverse_intraday
                            else "보유 만기"
                        )
                        close_lot(key, marks[key[0]], reason, cl)
            curve.append(
                {
                    "time": t,
                    "asset": equity(),
                    "cash": cash,
                    "QQQ": cfg.capital * marks[benchmark] * fx / base
                    if base
                    else np.nan,
                }
            )
        # On KRX the closing auction is published at 15:30. Use the completed
        # daily close for pre-scheduled day/term exits and end-of-day marks only.
        if market_kr and events:
            for key, lot in list(lots.items()):
                sym, strategy = key
                if sym in kr_closes:
                    marks[sym] = kr_closes[sym]
                    if j - lot["j"] + 1 >= lot["limit"]:
                        reason = (
                            "당일 종가 청산"
                            if strategy == INV and inverse_intraday
                            else "보유 만기"
                        )
                        close_lot(key, kr_closes[sym], reason, cl)
            if benchmark in kr_closes:
                marks[benchmark] = kr_closes[benchmark]
            curve.append(
                {
                    "time": cl,
                    "asset": equity(),
                    "cash": cash,
                    "QQQ": cfg.capital * marks[benchmark] / base if base else np.nan,
                }
            )
    if not has_data:
        raise ValueError("선택 종목의 해당 기간 분봉이 없음")
    result = {
        "fills": pd.DataFrame(fills),
        "curve": pd.DataFrame(curve),
        "issues": pd.DataFrame(issues, columns=["symbol", "day", "issue", "rows"]),
        "positions": pd.DataFrame([dict(symbol=k[0], **v) for k, v in lots.items()]),
        "settings": pd.DataFrame(
            [
                {
                    **asdict(cfg),
                    "version": VERSION,
                    "rules": rules.RULES_VERSION,
                    "start": str(start),
                    "end": str(end),
                }
            ]
        ),
    }
    if market_kr and not result["fills"].empty:
        result["fills"]["strategy"] = result["fills"]["strategy"].replace(
            INV, "KODEX 인버스"
        )
        result["fills"]["reason"] = result["fills"]["reason"].replace(
            INV, "KODEX 인버스"
        )
        result["fills"] = result["fills"].drop(columns=["usd", "fx"], errors="ignore")
    if state is not None:
        state.update(
            cash=cash,
            marks={s: marks[s] for s, _ in sorted(lots)},
            lots=[
                (key, dict(lot, day=lot["day"].date().isoformat()))
                for key, lot in sorted(lots.items())
            ],
            waiting=sorted(waiting.items()),
            base=base,
            sessions=elapsed_sessions + len(days),
        )
    return result
