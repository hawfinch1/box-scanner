"""KR research accounts and local post-close comparison scheduler."""

import logging
from dataclasses import replace

import pandas as pd

from minute_boundaries import study
from minute_forward import CASES, PORTFOLIO_CASES, REBOUND_CASES, advance
from minute_kr import collect_session
from minute_store import KR_SOURCE, KR_TZ, ROOT, session_calendar

START_KR = "2026-12-22"
KR_CRITERIA_BASE = replace(CASES["기존 기준"], source=KR_SOURCE)
KR_CRITERIA_CASES = {
    "기존 기준": KR_CRITERIA_BASE,
    "거래대금 절반": replace(KR_CRITERIA_BASE, min_turnover_usd=2_500_000),
    "정배열 완화": replace(KR_CRITERIA_BASE, upper_alignment_120=False),
    "두 조건 동시 완화": replace(
        KR_CRITERIA_BASE, min_turnover_usd=2_500_000, upper_alignment_120=False
    ),
}


def criteria_root():
    return ROOT / "kr-forward-criteria-v1"


STUDIES = (
    ("국내 상단 재확인", "kr-forward-retest-v1", CASES),
    ("국내 하단 반등 매도", "kr-forward-rebound-v1", REBOUND_CASES),
    ("국내 전략 병행", "kr-forward-portfolio-v1", PORTFOLIO_CASES),
)
LOG = logging.getLogger(__name__)


def studies():
    for title, directory, cases in STUDIES:
        yield (
            title,
            ROOT / directory,
            {
                name.replace("PSQ", "KODEX 인버스"): replace(cfg, source=KR_SOURCE)
                for name, cfg in cases.items()
            },
        )

    yield "국내 진입 조건 비교", criteria_root(), KR_CRITERIA_CASES


def run():
    # Use the app's next-trading-day 09:00 confirmation rule.
    calendar = session_calendar(KR_SOURCE)
    now = pd.Timestamp.now(tz=KR_TZ)
    current = calendar.date_to_session(now.date(), direction="next")
    day = calendar.previous_session(current)
    comparisons = list(studies())
    if day < pd.Timestamp(START_KR):
        return
    if not all(
        (root / str(day.date()) / "done").exists() for _, root, _ in comparisons
    ):
        collect_session(day, days=3)
    failures = []
    for name, root, cases in comparisons:
        try:
            advance(day, root, cases=cases, start=START_KR)
        except Exception as exc:
            LOG.exception("%s 실패", name)
            failures.append(exc)
    name, options = study("국내")
    try:
        advance(day, **options)
    except Exception as exc:
        LOG.exception("%s 실패", name)
        failures.append(exc)
    try:
        from minute_five import advance_five
        advance_five("국내", day)
    except Exception as exc:
        LOG.exception("6개 전략 비교 실패")
        failures.append(exc)
    try:
        from minute_publish import publish

        if publish():
            LOG.info("공개 사이트용 국내 진입 조건 집계 갱신")
    except Exception as exc:
        LOG.exception("공개 사이트용 국내 집계 전송 실패")
        failures.append(exc)
    if failures:
        raise RuntimeError("국내 전략 비교 또는 공개 집계 갱신 실패") from failures[0]


if __name__ == "__main__":
    ROOT.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        filename=ROOT / "kr-schedule.log", encoding="utf8", level=logging.INFO
    )
    run()
