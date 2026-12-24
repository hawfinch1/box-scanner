"""Market-specific rebound entry and exit comparisons on archived minute bars."""
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
import logging

import pandas as pd

from minute_boundaries import MARKETS
from minute_forward import BASE, atomic_json, completed, initial_state, load_json, universe_for
from minute_replay import DOWN, MIN, exchange, first_box, replay, signals
from minute_store import ETF, KR_ETF, KR_SOURCE, ROOT, bounds, read, session_calendar

ENTRIES = ("시장별 기준", "거래량 회복", "지지선 재진입", "저점 상승", "시장 상대강도", "VWAP 회복")
EXITS = ("1R 전량", "1R 절반·잔여 본전/상단", "1R 이후 추적", "60분 시간 손절", "지지선 3분 이탈")


def study(market):
    source, fallback = MARKETS[market]
    kr = source == KR_SOURCE
    start = "2026-12-15" if kr else "2026-11-18"
    base = replace(BASE, source=source, strategies=(DOWN,), five_case="D" if kr else "A",
                   upper_alignment_120=False, min_turnover_usd=1_250_000 if kr else 2_500_000)
    cases = {
        f"{entry} / {exit_name}": replace(base, rebound_partial=i == 1,
                                        research_exit=("", "", "trail", "time", "support")[i])
        for entry in ENTRIES for i, exit_name in enumerate(EXITS)
    }
    return ROOT / f"{source}-rebound-matrix-v1", start, cases, fallback


def entry_variants(bars, stamp, choice, relative, kr):
    _, support, upper, _ = choice
    end = stamp + 10 * MIN
    span = bars.loc[stamp:end]
    stamps = span.index
    for i in range(1, len(stamps)):
        if stamps[i] - stamps[i-1] != MIN:
            span = span.iloc[:i]
            break
    if span.empty:
        return {}
    prior_high = bars.High.rolling(5, min_periods=5).max().shift()
    consecutive = bars.index.to_series().diff().eq(MIN).rolling(5).sum().eq(5)
    confirm = (bars.Close > prior_high) & consecutive
    eligible = span.Close.between(support * 1.005, min(support * 1.015, upper), inclusive="left")
    stay_above = span.Low.ge(support).cummin()
    base = eligible & stay_above & confirm.reindex(span.index)
    base.iloc[0] = False
    if kr:
        base[:] = False
        base.iloc[0] = True
    avg_volume = bars.Volume.shift().rolling(20, min_periods=20).mean()
    typical = (bars.High + bars.Low + bars.Close) / 3
    vwap = (typical * bars.Volume).cumsum() / bars.Volume.cumsum()
    old_low = bars.Low.shift(3).rolling(3).min()
    new_low = bars.Low.shift().rolling(3).min()
    earlier_high = bars.High.shift().rolling(3).max()
    relative_strength = bars.Close / bars.Open.iloc[0] - 1 - relative
    window = bars.Low.loc[stamp - 5 * MIN:stamp]
    breached = False
    if len(window) == 6:
        breached = support * .99 <= window.min() < support
    reclaim = eligible & span.Close.shift().lt(support)
    if breached and span.Close.iloc[0] >= support:
        reclaim.iloc[0] = True
    # Allow a shallow breach during the confirmation window, followed by a close back above support.
    shallow = span.Low.cummin().ge(support * .99)
    tests = (
        base,
        base & bars.Volume.ge(1.5 * avg_volume).reindex(span.index),
        reclaim & shallow,
        eligible & stay_above & (new_low.gt(old_low) & bars.Close.gt(earlier_high)).reindex(span.index),
        base & relative_strength.gt(0).reindex(span.index),
        eligible & stay_above & (bars.Close.gt(vwap) & bars.Close.shift().le(vwap.shift())).reindex(span.index),
    )
    return {i: mask.index[mask][0] for i, mask in enumerate(tests) if mask.any()}


def scan(args):
    symbol, cfg, sessions = args
    source = cfg.source
    kr = source == KR_SOURCE
    daily, minutes = read(symbol, "1d", source), read(symbol, "1m", source)
    out = {}
    if minutes.empty:
        return symbol, out
    minutes = minutes.loc[minutes.Volume > 0]
    for day, prior, op, cl, rate, relative in sessions:
        bars = minutes.iloc[minutes.index.searchsorted(op):minutes.index.searchsorted(cl)]
        if bars.empty:
            continue
        hist = daily.loc[daily.index < day].tail(250) if len(daily) else daily
        if len(hist) < 120 or hist.index[-1] != prior:
            out[day] = None
            continue
        out[day] = {}
        found = first_box(hist, bars, cfg.min_turnover_usd * (rate if kr else 1),
                          with_length=True, expanded=kr)
        if not found:
            continue
        for stamp, choices in signals(hist, bars, [], cfg, detected=found).items():
            for choice in choices:
                if choice[0] != DOWN:
                    continue
                for i, signal_time in entry_variants(bars, stamp, choice, relative, kr).items():
                    out[day].setdefault(i, {})[signal_time] = [choice]
    return symbol, out


def advance_matrix(market, through):
    root, start, cases, fallback = study(market)
    cfg = next(iter(cases.values()))
    source = cfg.source
    cal = session_calendar(source)
    folders = completed(root)
    previous = folders[-1] if folders else None
    first = cal.next_session(pd.Timestamp(previous.name)) if previous else pd.Timestamp(start)
    through = pd.Timestamp(through)
    if first > through:
        return
    days = cal.sessions_in_range(first, through)
    rates = exchange(first, through)
    benchmark = read((KR_ETF if source == KR_SOURCE else ETF)[0], "1m", source)
    coverage, jobs, prepared, fx = {}, {}, {}, {}
    for day in days:
        op, cl = bounds(day, source)
        market_bars = benchmark.loc[(benchmark.index >= op) & (benchmark.index < cl)]
        if market_bars.empty:
            raise ValueError(f"{day.date()} 시장 분봉 없음")
        names, snapshot = universe_for(day, source, fallback=fallback)
        fx[day] = float(rates.loc[rates.index < day].iloc[-1])
        relative = market_bars.Close / market_bars.Open.iloc[0] - 1
        info = (day, cal.previous_session(day), op, cl, fx[day], relative)
        for symbol in names:
            jobs.setdefault(symbol, []).append(info)
        coverage[day] = {"대상 종목": len(names), "분봉 확보": 0, "선행 일봉 부족": 0, "목록 기준일": snapshot}
        prepared[day] = [{} for _ in ENTRIES]
    with ProcessPoolExecutor(max_workers=3) as pool:
        for n, (symbol, outputs) in enumerate(pool.map(scan, ((s, cfg, v) for s, v in jobs.items()), chunksize=12)):
            if n % 250 == 0:
                logging.info("%s 후보 준비 %s/%s", market, n, len(jobs))
            for day, output in outputs.items():
                coverage[day]["분봉 확보"] += 1
                if output is None:
                    coverage[day]["선행 일봉 부족"] += 1
                    continue
                for i, choices in output.items():
                    prepared[day][i][symbol] = choices
    for day in days:
        if coverage[day]["분봉 확보"] <= coverage[day]["선행 일봉 부족"]:
            raise ValueError(f"{day.date()} 분석 가능한 종목 없음")
        dest = root / str(day.date())
        dest.mkdir(parents=True, exist_ok=True)
        for i, config in enumerate(cases.values()):
            state = load_json(previous / f"state{i}.json") if previous else initial_state()
            selected = prepared[day][i // len(EXITS)]
            result = replay(selected, day, day, replace(config, fixed_fx=fx[day]), state=state, prepared=selected)
            for name in ("curve", "fills"):
                result[name].to_parquet(dest / f"{name}{i}.parquet", index=False)
            atomic_json(dest / f"state{i}.json", state)
        atomic_json(dest / "coverage.json", coverage[day])
        (dest / "done").touch()
        previous = dest
        logging.info("%s %s 완료 %s", market, day.date(), coverage[day])


if __name__ == "__main__":
    import sys
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    advance_matrix({"kr": "국내", "us": "나스닥"}[sys.argv[1]], sys.argv[2])
