"""Offline, independent six-way research accounts. No order API."""

from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
import logging
import requests
import re
import pandas as pd
from minute_boundaries import MARKETS, START
from minute_forward import (
    BASE,
    atomic_json,
    completed,
    initial_state,
    load_json,
    universe_for,
    report,
)
from minute_replay import first_box, signals, replay, exchange
from minute_store import ROOT, KR_SOURCE, read, bounds, session_calendar, ETF, KR_ETF


def study(market, start=START):
    source, fallback = MARKETS[market]
    cases = {}
    for key, label in zip(
        "ADEFGH",
        ["기존", "하단 개선", "통합", "시장 추세", "거래량 돌파", "손익비 선별"],
    ):
        cases[f"{key} · {label}"] = replace(
            BASE,
            source=source,
            five_case=key,
            upper_alignment_120=False,
            min_turnover_usd=2500000 if key in "AFGH" else 1250000,
            upper_retest=key == "E",
            rebound_min_r=2 if key == "H" else 0,
        )
    return ROOT / f"{source}-six-v2-{start}", cases, fallback


def market_closes(source, through):
    if source != KR_SOURCE:
        return read("QQQ", "1d", source).Close
    cache = ROOT / "kospi-daily-research.parquet"
    saved = pd.read_parquet(cache).Close if cache.exists() else pd.Series(dtype=float)
    if saved.empty or saved.index.max() < through:
        response = requests.get(
            "https://fchart.stock.naver.com/sise.nhn",
            params=dict(symbol="KOSPI", timeframe="day", count=600, requestType=0),
            timeout=15,
        )
        response.raise_for_status()
        items = re.findall(
            r'<item data="([0-9]{8})[|][^|]+[|][^|]+[|][^|]+[|]([0-9.]+)[|]',
            response.text,
        )
        if not items:
            raise ValueError("KOSPI 종가 자료 없음")
        fresh = pd.Series({pd.Timestamp(day): float(close) for day, close in items})
        saved = (pd.concat([saved, fresh]) if len(saved) else fresh).sort_index()
        saved = saved[~saved.index.duplicated(keep="last")]
        from minute_store import save

        save(cache, saved.rename("Close").to_frame())
    return saved


def market_ok(closes, prior):
    prices = closes.reindex(prior)
    if len(prices) != 20 or prices.isna().any() or (prices <= 0).any():
        raise ValueError("시장 20거래일 종가 부족")
    return bool(prices.iloc[-1] > prices.mean())


def volume_ok(minutes, windows, stamp, current):
    totals = []
    for op, cl in windows:
        end = op + (stamp - stamp.normalize()) - (op - op.normalize())
        if end >= cl:
            return None
        idx = minutes.index
        a, b = idx.searchsorted(op), idx.searchsorted(end, side="right")
        if b <= a or idx[b - 1] != end:
            return None
        totals.append(minutes.Volume.iloc[a:b].sum())
    if len(totals) != 20 or min(totals) <= 0:
        return None
    return bool(current * 20 >= sum(totals) * 1.5)


def scan(args):
    symbol, cases, sessions = args
    source = cases[0].source
    daily, minutes = read(symbol, "1d", source), read(symbol, "1m", source)
    if minutes.empty:
        return symbol, {}
    minutes = minutes.loc[minutes.Volume > 0]
    out = {}
    for d, prior, op, cl, rate, trend, windows in sessions:
        b = minutes.iloc[
            minutes.index.searchsorted(op) : minutes.index.searchsorted(cl)
        ]
        if b.empty:
            continue
        h = daily.iloc[: daily.index.searchsorted(d)].tail(250) if len(daily) else daily
        if len(h) < 120 or h.index[-1] != prior:
            out[d] = None
            continue
        out[d] = {}
        c = h.Close.values[-19:]
        if c.max() > c.min() * 1.15 + 1e-9:
            continue
        for expanded, subset in [(False, cases[:1]), (True, cases[1:3])]:
            found = first_box(
                h,
                b,
                subset[0].min_turnover_usd * rate,
                expanded=expanded,
                with_length=True,
            )
            if not found:
                continue
            for cfg in subset:
                sig = signals(h, b, [], cfg, detected=found)
                chosen = {
                    t: [z for z in vals if z[0] in cfg.strategies]
                    for t, vals in sig.items()
                }
                if any(chosen.values()):
                    chosen = {t: v for t, v in chosen.items() if v}
                    out[d][cfg.five_case] = chosen
                    if cfg.five_case == "A":
                        if trend:
                            out[d]["F"] = chosen
                        out[d]["H"] = chosen
                        g = {}
                        for stamp, choices in chosen.items():
                            for choice in choices:
                                if choice[0] == "상단 돌파":
                                    ok = volume_ok(
                                        minutes,
                                        windows,
                                        stamp,
                                        b.Volume.loc[:stamp].sum(),
                                    )
                                    field = (
                                        "부족"
                                        if ok is None
                                        else ("통과" if ok else "미달")
                                    )
                                    out[d][field] = out[d].get(field, 0) + 1
                                    if not ok:
                                        continue
                                g.setdefault(stamp, []).append(choice)
                        if g:
                            out[d]["G"] = g
    return symbol, out


def advance_five(market, through, start=START):
    root, cases, fallback = study(market, start)
    source = MARKETS[market][0]
    cal = session_calendar(source)
    folders = completed(root)
    previous = folders[-1] if folders else None
    first = (
        cal.next_session(pd.Timestamp(previous.name))
        if previous
        else pd.Timestamp(start)
    )
    if first > through:
        return
    root.mkdir(parents=True, exist_ok=True)
    days = cal.sessions_in_range(first, through)
    rates = exchange(first, through)
    benchmark = read((KR_ETF if source == KR_SOURCE else ETF)[0], source=source)
    index_prices = market_closes(source, cal.previous_session(through))
    jobs, coverage, prepared = {}, {}, {}
    for day in days:
        names, snapshot = universe_for(day, source, fallback=fallback)
        op, cl = bounds(day, source)
        if (
            benchmark.empty
            or benchmark.loc[(benchmark.index >= op) & (benchmark.index < cl)].empty
        ):
            raise ValueError(f"{day} 기준 분봉 없음")
        rate = (
            float(rates.loc[rates.index < day].iloc[-1]) if source == KR_SOURCE else 1
        )
        prior_days = cal.sessions_window(day, -21)[:-1]
        trend = market_ok(index_prices, prior_days)
        windows = [bounds(t, source) for t in prior_days]
        warm = benchmark.index.min() < windows[0][1]
        info = (
            day,
            cal.previous_session(day),
            op,
            cl,
            rate,
            trend,
            windows if warm else [],
        )
        for sym in names:
            jobs.setdefault(sym, []).append(info)
        coverage[day] = {
            "목록 기준일": snapshot,
            "F시장": trend,
            "G준비": bool(warm),
            "부족": 0,
            "미달": 0,
            "통과": 0,
            "대상 종목": len(names),
            "분봉 확보": 0,
            "선행 일봉 부족": 0,
        }
        prepared[day] = {k: {} for k in "ADEFGH"}
    if not jobs:
        return
    with ProcessPoolExecutor(max_workers=3) as pool:
        for n, (sym, results) in enumerate(
            pool.map(
                scan,
                ((s, list(cases.values()), v) for s, v in jobs.items()),
                chunksize=8,
            )
        ):
            if n % 250 == 0:
                logging.info("%s %s/%s", market, n, len(jobs))
            for day, by_case in results.items():
                coverage[day]["분봉 확보"] += 1
                if by_case is None:
                    coverage[day]["선행 일봉 부족"] += 1
                else:
                    for key, sig in by_case.items():
                        if key in prepared[day]:
                            prepared[day][key][sym] = sig
                        else:
                            coverage[day][key] += sig
    for day in days:
        if coverage[day]["분봉 확보"] <= coverage[day]["선행 일봉 부족"]:
            raise ValueError(f"{day} 분석 자료 없음")
        dest = root / str(day.date())
        dest.mkdir(exist_ok=True)
        for i, cfg in enumerate(cases.values()):
            state = (
                load_json(previous / f"state{i}.json") if previous else initial_state()
            )
            selected = prepared[day][cfg.five_case]
            result = replay(
                list(selected), day, day, cfg, state=state, prepared=selected
            )
            for name in ("curve", "fills", "issues"):
                result[name].to_parquet(dest / f"{name}{i}.parquet", index=False)
            atomic_json(dest / f"state{i}.json", state)
        atomic_json(dest / "coverage.json", coverage[day])
        (dest / "done").touch()
        previous = dest
        logging.info("%s %s %s", market, day, coverage[day])


if __name__ == "__main__":
    import sys

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    market = {"kr": "국내", "us": "나스닥"}[sys.argv[1]]
    start = sys.argv[3] if len(sys.argv) > 3 else START
    advance_five(market, pd.Timestamp(sys.argv[2]), start)
    root, cases, _ = study(market, start)
    print(report(root, cases=cases)["누적 성과"].to_string(index=False))
