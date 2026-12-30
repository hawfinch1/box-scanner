"""Minute-only upper breakout study. No trading client."""
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
import logging
import sys

import pandas as pd

import box
from indicators import indicators
from minute_boundaries import MARKETS
from minute_five import volume_ok
from minute_forward import BASE, atomic_json, completed, initial_state, load_json, universe_for
from minute_replay import MIN, UP, exchange, first_box, replay, retest_entries
from minute_store import ROOT, KR_SOURCE, bounds, read, session_calendar

ENTRIES = ("A 기존 2%", "B 최고 종가 1%", "C 반복 저항 0.5%", "D 반복 저항·거래량", "E 돌파 후 재지지", "F 갭 상승 5분")
EXITS = ("① 재이탈·1R", "② -1%·+1.5%", "③ -1.5%·+2%", "④ 절반·추적", "⑤ 기존 거래량 연장")
START = {"국내": "2026-12-15", "나스닥": "2026-11-18"}


def study(market):
    source, fallback = MARKETS[market]
    cases = {f"{entry} / {label}": replace(BASE, source=source, strategies=(UP,),
              research_exit=f"upper{i}", upper_alignment_120=False)
             for entry in ENTRIES for i, label in enumerate(EXITS, 1)}
    return ROOT / f"{source}-upper-v1", START[market], cases, fallback


def crossings(bars, threshold):
    close = bars.Close
    consecutive = bars.index.to_series().diff().eq(MIN)
    return bars.index[consecutive & (close.shift() < threshold) & (close >= threshold)]


def entries(hist, bars, minutes, op, windows, rate):
    out = {}
    def add(i, stamp, line):
        out.setdefault(i, {})[stamp] = [(UP, 0., float(line), 0)]

    c = hist.Close.to_numpy(float)
    if c[-20:].mean() <= c[-25:-5].mean() or c[-5:].mean() <= c[-20:].mean():
        return out
    if c[-60:].mean() < c[-65:-5].mean() * .99:
        return out
    if c[-19:].max() > c[-19:].min() * 1.15:
        return out
    if bars.Close.max() < c[-19:].min() * 1.005:
        return out
    flags = indicators(hist, include_120=False)
    if not flags["Supertrend"].startswith("상승"):
        return out
    if flags["골든크로스"] in ("오늘 완성", "유지") and flags["60일선 방향"] == "상승":
        found = first_box(hist, bars, 2_500_000 * rate)
        if found:
            stamp, (_, high, _) = found
            for t in crossings(bars.loc[stamp:], high * 1.02):
                add(0, t, high)
    params = box.BoxParams(min_days=20, max_days=120, max_width_pct=15,
                           min_touches=2, min_daily_vol_pct=.3)
    fixed = box.detect_box(hist, params)
    if not fixed or fixed["avg_value"] < 1_250_000 * rate:
        return out
    high, low = fixed["upper"], fixed["lower"]
    for t in crossings(bars, high * 1.01):
        add(1, t, high)
    closes = hist.Close.tail(fixed["days"])
    touch = closes >= high - .2 * (high - low)
    peaks = closes[touch].groupby((~touch).cumsum()[touch]).max()
    if len(peaks) >= 2:
        line = float(peaks.median())
        for t in crossings(bars, line * 1.005):
            add(2, t, line)
            ok = volume_ok(minutes, windows, t, bars.Volume.loc[:t].sum())
            if ok is not None:
                out["tested"] = True
            if ok:
                add(3, t, line)
    for t in retest_entries(bars, high, 1.01):
        add(4, t, high)
    first = bars.iloc[:5]
    if (len(first) == 5 and first.index[0] == op and first.index[-1] == op + 4 * MIN
            and first.Low.min() > high):
        add(5, first.index[-1], high)
    return out


def scan(args):
    symbol, source, sessions = args
    daily = read(symbol, "1d", source)
    minutes = read(symbol, "1m", source)
    outputs = {}
    if minutes.empty:
        return symbol, outputs
    minutes = minutes.loc[(minutes.Volume > 0) & (minutes[["Open","High","Low","Close"]] > 0).all(axis=1)]
    for day, prior, op, cl, rate, windows in sessions:
        a, b = minutes.index.searchsorted([op, cl])
        if a == b:
            continue
        end = daily.index.searchsorted(day) if len(daily) else 0
        if end < 120 or daily.index[end-1] != prior:
            outputs[day] = None
            continue
        hist = daily.iloc[max(0,end-250):end]
        outputs[day] = entries(hist, minutes.iloc[a:b], minutes, op, windows, rate)
    return symbol, outputs


def prepare(market, through):
    root, start, cases, fallback = study(market)
    source = MARKETS[market][0]
    cal = session_calendar(source)
    folders = completed(root)
    first = cal.next_session(pd.Timestamp(folders[-1].name)) if folders else pd.Timestamp(start)
    if first > through:
        return
    days = cal.sessions_in_range(first, through)
    rates = exchange(first, through)
    jobs, coverage, prepared = {}, {}, {}
    for day in days:
        dest = root / str(day.date())
        if (dest / "signals.pkl").exists():
            continue
        names, snapshot = universe_for(day, source, fallback=fallback)
        op, cl = bounds(day, source)
        fx = float(rates.loc[rates.index < day].iloc[-1])
        windows = [bounds(cal.session_offset(day, -i), source) for i in range(1,21)]
        info = day, cal.previous_session(day), op, cl, fx if source == KR_SOURCE else 1, windows
        for sym in names:
            jobs.setdefault(sym, []).append(info)
        coverage[day] = {"대상 종목": len(names), "분봉 확보": 0, "선행 일봉 부족": 0,
                         "목록 기준일": snapshot, "거래량 비교 가능": 0, "fx": fx}
        prepared[day] = [{} for _ in ENTRIES]
    if not jobs:
        return
    with ProcessPoolExecutor(max_workers=4) as pool:
        tasks = ((s, source, v) for s,v in jobs.items())
        for n, (symbol, outputs) in enumerate(pool.map(scan, tasks, chunksize=10)):
            if n % 500 == 0:
                logging.info("%s %d/%d", market,n,len(jobs))
            for day, output in outputs.items():
                cov = coverage[day]
                cov["분봉 확보"] += 1
                if output is None:
                    cov["선행 일봉 부족"] += 1
                    continue
                cov["거래량 비교 가능"] += int(output.pop("tested", False))
                for i, signals in output.items():
                    prepared[day][i][symbol] = signals
    for day, cov in coverage.items():
        if cov["분봉 확보"] <= cov["선행 일봉 부족"]:
            raise ValueError(f"{day} 분석 불가")
        dest = root / str(day.date())
        dest.mkdir(parents=True, exist_ok=True)
        atomic_json(dest / "coverage.json", cov)
        pd.to_pickle(prepared[day], dest / "signals.tmp")
        (dest / "signals.tmp").replace(dest / "signals.pkl")


def run(market, through):
    through = pd.Timestamp(through)
    prepare(market, through)
    root, start, cases, _ = study(market)
    folders = completed(root)
    previous = folders[-1] if folders else None
    cal = session_calendar(MARKETS[market][0])
    first = cal.next_session(pd.Timestamp(previous.name)) if previous else pd.Timestamp(start)
    if first > through:
        return
    for day in cal.sessions_in_range(first, through):
        dest = root / str(day.date())
        coverage = load_json(dest / "coverage.json")
        prepared = pd.read_pickle(dest / "signals.pkl")
        for i, config in enumerate(cases.values()):
            state = load_json(previous / f"state{i}.json") if previous else initial_state()
            selected = prepared[i // len(EXITS)]
            cfg = replace(config, fixed_fx=coverage["fx"])
            result = replay(selected, day, day, cfg, state=state, prepared=selected)
            for name in ("curve", "fills"):
                result[name].to_parquet(dest / f"{name}{i}.parquet", index=False)
            atomic_json(dest / f"state{i}.json", state)
        (dest / "done").touch()
        previous = dest
        logging.info("%s %s %s", market, day.date(), coverage)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    run(sys.argv[1], sys.argv[2])
