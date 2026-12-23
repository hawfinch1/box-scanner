"""Offline, independent five-way research accounts. No order API."""

from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
import logging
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
        "ABCDE", ["기존", "후보 확대", "상단 완화", "하단 개선", "통합"]
    ):
        cases[f"{key} · {label}"] = replace(
            BASE,
            source=source,
            five_case=key,
            upper_alignment_120=False,
            min_turnover_usd=2500000 if key == "A" else 1250000,
            upper_retest=key in "CE",
        )
    return ROOT / f"{source}-five-v1-{start}", cases, fallback


def scan(args):
    symbol, cases, sessions = args
    source = cases[0].source
    daily, minutes = read(symbol, "1d", source), read(symbol, "1m", source)
    if minutes.empty:
        return symbol, {}
    minutes = minutes.loc[minutes.Volume > 0]
    out = {}
    for d, prior, op, cl, rate in sessions:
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
        for expanded, subset in [(False, cases[:1]), (True, cases[1:])]:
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
                    out[d][cfg.five_case] = {t: v for t, v in chosen.items() if v}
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
        info = day, cal.previous_session(day), op, cl, rate
        for sym in names:
            jobs.setdefault(sym, []).append(info)
        coverage[day] = {
            "목록 기준일": snapshot,
            "대상 종목": len(names),
            "분봉 확보": 0,
            "선행 일봉 부족": 0,
        }
        prepared[day] = {k: {} for k in "ABCDE"}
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
                        prepared[day][key][sym] = sig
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
