"""Maintain two forward paper simulations after the daily archive completes."""

import json
import logging
from dataclasses import asdict, replace

import pandas as pd

from minute_replay import DOWN, INV, PSQ_OPEN, UP, Settings, bounds, replay
from minute_report import metrics
from minute_store import CAL, ETF, KR_ETF, KR_SOURCE, ROOT, read, session_calendar

START = "2026-12-18"
BASE = Settings(
    capital=10_000_000,
    allocation=500_000,
    reserve=15,
    target=2,
    stop=1,
    maturity=20,
    fee=0.05,
    slip=0.05,
)
CASES = {"기존 기준": BASE, "상단 재확인": replace(BASE, upper_retest=True)}
REBOUND_START = "2026-12-21"
REBOUND_BASE = replace(BASE, strategies=(DOWN,))
REBOUND_CASES = {
    "1R 전량 매도": REBOUND_BASE,
    "1R 절반 매도": replace(REBOUND_BASE, rebound_partial=True),
}
PORTFOLIO_START = REBOUND_START
PORTFOLIO_BASE = replace(BASE, upper_retest=True)
PORTFOLIO_CASES = {
    "상단 재확인 + 반등 전량": PORTFOLIO_BASE,
    "상단 재확인 + 반등 절반": replace(PORTFOLIO_BASE, rebound_partial=True),
    "상단 재확인 + 반등 전량 + PSQ": replace(
        PORTFOLIO_BASE, strategies=(UP, DOWN, INV), psq_reference=PSQ_OPEN
    ),
    "상단 재확인 + 반등 절반 + PSQ": replace(
        PORTFOLIO_BASE,
        strategies=(UP, DOWN, INV),
        psq_reference=PSQ_OPEN,
        rebound_partial=True,
    ),
}
LOG = logging.getLogger(__name__)


def checkpoint_root():
    return ROOT / "forward-retest-v1"


def rebound_root():
    return ROOT / "forward-rebound-exit-v1"


def portfolio_root():
    return ROOT / "forward-portfolio-v1"


def atomic_json(path, value):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False), encoding="utf8")
    temp.replace(path)


def initial_state():
    return {
        "cash": BASE.capital,
        "marks": {},
        "lots": [],
        "waiting": [],
        "base": None,
        "sessions": 0,
    }


def load_json(path):
    return json.loads(path.read_text(encoding="utf8"))


def universe_for(day, source="yahoo", *, fallback=None):
    kr = source == KR_SOURCE
    directory = "universes-kr" if kr else "universes"
    etfs = KR_ETF if kr else ETF
    snapshots = [
        p
        for p in (ROOT / directory).glob("????-??-??.json")
        if p.stem <= str(day.date())
    ]
    if not snapshots:
        if fallback is None:
            raise ValueError("해당 거래일 이전 종목 목록 없음")
        snapshots = [ROOT / directory / f"{fallback}.json"]
    snapshot = max(snapshots)
    return sorted(set(load_json(snapshot)) - set(etfs)), snapshot.stem


def completed(root):
    return sorted(p.parent for p in root.glob("????-??-??/done"))


def report(root=None, *, cases=CASES):
    root = root or checkpoint_root()
    batches = completed(root)
    rows, daily, trades = [], [], []
    if not batches:
        return {}
    for i, label in enumerate(cases):
        curves = []
        fills = []
        for folder in batches:
            curve = pd.read_parquet(folder / f"curve{i}.parquet")
            fill = pd.read_parquet(folder / f"fills{i}.parquet")
            curves.append(curve)
            if len(fill):
                fills.append(fill.assign(조건=label))
            daily.append(
                {
                    "day": folder.name,
                    "조건": label,
                    "asset": curve.asset.iloc[-1],
                    "cash": curve.cash.iloc[-1],
                    "QQQ": curve.QQQ.iloc[-1],
                    **load_json(folder / "coverage.json"),
                }
            )
        all_fills = pd.concat(fills, ignore_index=True) if fills else pd.DataFrame()
        state = load_json(batches[-1] / f"state{i}.json")
        perf = metrics(
            {
                "curve": pd.concat(curves, ignore_index=True),
                "fills": all_fills,
                "positions": state["lots"],
                "settings": pd.DataFrame([asdict(cases[label])]),
            }
        )
        buys = int(all_fills["side"].eq("매수").sum()) if len(all_fills) else 0
        rows.append({"조건": label, "매수": buys, **perf})
        trades.extend(fills)
    trade_table = pd.concat(trades, ignore_index=True) if trades else pd.DataFrame()
    daily_table = pd.DataFrame(daily)
    if next(iter(cases.values())).source == KR_SOURCE:
        trade_table = trade_table.rename(columns={"price": "가격(원)"})
        if "time" in trade_table:
            trade_table["time"] = trade_table["time"].dt.tz_localize(None)
            trade_table = trade_table.rename(columns={"time": "체결 시각(한국)"})
        daily_table = daily_table.rename(columns={"QQQ": "KODEX 200(원)"})
    return {
        "누적 성과": pd.DataFrame(rows),
        "거래일별 자산": daily_table,
        "체결": trade_table,
        "실행 조건": pd.DataFrame(
            [dict(asdict(cfg), 조건=label) for label, cfg in cases.items()]
        ),
    }


def advance(through, root=None, *, cases=CASES, start=None, universe_fallback=None):
    root = root or checkpoint_root()
    root.mkdir(parents=True, exist_ok=True)
    manifest = root / "study.json"
    start = start or START
    settings = {
        "start": start,
        "cases": {
            name: {
                **{
                    k: v
                    for k, v in asdict(cfg).items()
                    if k
                    not in (
                        "five_case",
                        "rebound_partial",
                        "min_turnover_usd",
                        "upper_alignment_120",
                        "rebound_wick_cap",
                        "upper_repeated_resistance",
                    )
                    or v != getattr(Settings(), k)
                },
                "strategies": list(cfg.strategies),
            }
            for name, cfg in cases.items()
        },
    }
    if universe_fallback is not None:
        settings["universe_fallback"] = universe_fallback
    if manifest.exists():
        if load_json(manifest) != settings:
            raise ValueError(
                "자동 비교 설정이 기존 기록과 다름. 비교 저장 경로를 새로 지정해야 함"
            )
    else:
        atomic_json(manifest, settings)
    folders = completed(root)
    last = pd.Timestamp(folders[-1].name) if folders else None
    source = next(iter(cases.values())).source
    calendar = session_calendar(source) if source == KR_SOURCE else CAL
    benchmark = KR_ETF[0] if source == KR_SOURCE else "QQQ"
    first = calendar.next_session(last) if last is not None else pd.Timestamp(start)
    if first > through:
        return
    previous = folders[-1] if folders else None
    for day in calendar.sessions_in_range(first, through):
        dirname = str(day.date())
        if universe_fallback is not None:
            symbols, snapshot = universe_for(day, source, fallback=universe_fallback)
        else:
            symbols, snapshot = universe_for(day, source) if source == KR_SOURCE else universe_for(day)
        qqq = read(benchmark, source=source)
        opened, closed = bounds(day, source)
        if qqq.empty or (qqq.loc[(qqq.index >= opened) & (qqq.index < closed)].empty):
            raise ValueError(
                f"{dirname} {benchmark} 정규장 분봉 없음. 해당 거래일 보관 후 재시도함"
            )
        dest = root / dirname
        dest.mkdir(exist_ok=True)
        for i, (label, cfg) in enumerate(cases.items()):
            state = (
                load_json(previous / f"state{i}.json") if previous else initial_state()
            )
            result = replay(symbols, day, day, cfg, state=state)
            for name in ("curve", "fills", "issues"):
                result[name].to_parquet(dest / f"{name}{i}.parquet", index=False)
            atomic_json(dest / f"state{i}.json", state)
            LOG.info("%s %s 새 체결 %s건", dirname, label, len(result["fills"]))
        issues = pd.read_parquet(dest / "issues0.parquet")
        counts = issues[issues.symbol.isin(symbols)].issue.value_counts()
        atomic_json(
            dest / "coverage.json",
            {
                "목록 기준일": snapshot,
                "대상 종목": len(symbols),
                "분봉 확보": len(symbols) - int(counts.get("분봉 없음", 0)),
                "선행 일봉 부족": int(counts.get("선행 일봉 부족", 0)),
            },
        )
        (dest / "done").touch()
        previous = dest
