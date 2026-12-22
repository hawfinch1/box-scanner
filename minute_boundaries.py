"""Forward studies for entry boundaries, isolated from the trading worker."""

import argparse
from dataclasses import replace

import pandas as pd

from minute_forward import BASE, advance, report
from minute_replay import DOWN, UP
from minute_store import KR_SOURCE, ROOT

START = "2026-12-15"
MARKETS = {"나스닥": ("yahoo", "2026-12-18"), "국내": (KR_SOURCE, "2026-12-21")}


def study(market):
    source, fallback = MARKETS[market]
    base = replace(BASE, source=source, min_turnover_usd=2_500_000, upper_alignment_120=False)
    lower, upper = replace(base, strategies=(DOWN,)), replace(base, strategies=(UP,))
    return f"{market} 박스 경계 비교", dict(
        root=ROOT / f"{source}-forward-boundaries-v1",
        cases={
            "하단 반등 · 기존 꼬리": lower,
            "하단 반등 · 꼬리 깊이 최대 1%": replace(lower, rebound_wick_cap=True),
            "상단 돌파 · 기존 최고 종가": upper,
            "상단 돌파 · 반복 저항선": replace(upper, upper_repeated_resistance=True),
        },
        start=START,
        universe_fallback=fallback,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("market", choices=("us", "kr"))
    parser.add_argument("through")
    args = parser.parse_args()
    _, options = study("국내" if args.market == "kr" else "나스닥")
    advance(pd.Timestamp(args.through), **options)
    print(report(options["root"], cases=options["cases"])["누적 성과"].to_string(index=False))
