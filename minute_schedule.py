"""Unattended local archive. Daily bars, plus optional read-only status snapshots."""

import contextlib
import datetime as dt
import json
import logging
import shutil
import sys
import time

import pandas as pd

from minute_store import CAL, NY, ROOT, batch, bounds, catalog, save, universe

LOG = logging.getLogger(__name__)


def archive():
    if shutil.disk_usage(ROOT).free < 5 * 1024**3:
        raise RuntimeError("시세 저장 디스크 여유 공간 5GB 미만")
    now = pd.Timestamp.now(tz=NY)
    day = CAL.date_to_session(now.date(), direction="previous")
    if now < bounds(day)[1] + pd.Timedelta(minutes=20):
        day = CAL.previous_session(day)
    target = ROOT / "universes" / (str(day.date()) + ".json")
    try:
        codes = universe()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(codes), encoding="utf8")
    except Exception:
        LOG.exception("목록 갱신 실패, 기존 종목으로 진행")
        codes = catalog().symbol.tolist()
    batch(codes)
    cat = catalog()
    last = pd.to_datetime(cat.last_bar, utc=True).dt.tz_convert(NY)
    stale = cat.loc[last.dt.date < day.date(), "symbol"].tolist()
    stale += sorted(set(codes) - set(cat.symbol))
    if stale:
        LOG.warning("최근 거래일 자료 없음 %s", len(stale))
        batch(stale, refresh=True)
    save(ROOT / "status.parquet", catalog())
    return day


def observe():
    # Independent sparse quotes. Never presented to replay as OHLCV bars.
    from paper_client import AccountClient, configuration

    client = AccountClient(configuration())
    LOG.info("관찰 저장 대기 %s", dt.datetime.now())
    while True:
        now = pd.Timestamp.now(tz=NY)
        day = pd.Timestamp(now.date())
        if CAL.is_session(day) and bounds(day)[0] <= now < bounds(day)[1]:
            try:
                data = client.rows(
                    "paper_auto_status",
                    params={"id": "eq.1", "select": "scan_at,candidate_rows"},
                    service=True,
                )
                if (
                    data
                    and data[0]["scan_at"]
                    and abs(now - pd.Timestamp(data[0]["scan_at"]))
                    < pd.Timedelta(minutes=3)
                ):
                    frame = pd.DataFrame(data[0]["candidate_rows"])
                    if len(frame):
                        frame["scan_at"] = data[0]["scan_at"]
                        save(
                            ROOT
                            / "observations"
                            / str(day.date())
                            / (now.strftime("%H%M") + ".parquet"),
                            frame,
                        )
            except Exception:
                LOG.exception("관찰 시세 누락")
        time.sleep(max(1, 60 - (pd.Timestamp.now(tz=NY) - now).total_seconds()))


if __name__ == "__main__":
    ROOT.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        filename=ROOT / "schedule.log", encoding="utf8", level=logging.INFO
    )
    if "--observe" in sys.argv:
        observe()
    else:
        try:
            LOG.info("수집 시작 %s", dt.datetime.now())
            with (
                (ROOT / "latest.log").open("w", encoding="utf8") as log,
                contextlib.redirect_stdout(log),
            ):
                day = archive()
            LOG.info("수집 종료 %s", dt.datetime.now())
        except Exception:
            LOG.exception("수집 실패")
            raise

        from minute_boundaries import study
        from minute_forward import (
            PORTFOLIO_CASES,
            PORTFOLIO_START,
            REBOUND_CASES,
            REBOUND_START,
            advance,
            portfolio_root,
            rebound_root,
        )

        failures = []
        for label, options in (
            ("상단 재확인", {}),
            (
                "하단 반등 매도",
                {
                    "root": rebound_root(),
                    "cases": REBOUND_CASES,
                    "start": REBOUND_START,
                },
            ),
            (
                "전략 병행",
                {
                    "root": portfolio_root(),
                    "cases": PORTFOLIO_CASES,
                    "start": PORTFOLIO_START,
                },
            ),
            study("나스닥"),
        ):
            try:
                advance(day, **options)
            except Exception as exc:
                LOG.exception(
                    "%s 비교 실패. 다음 수집 후 미완료 거래일부터 이어서 처리", label
                )
                failures.append(exc)
        try:
            from minute_five import advance_five
            advance_five("나스닥", day)
            advance_five("나스닥", day, "2026-11-18")
        except Exception as exc:
            LOG.exception("6개 전략 비교 실패")
            failures.append(exc)
        try:
            from minute_publish import publish

            if publish():
                LOG.info("공개 사이트용 전략 비교 집계 갱신")
        except Exception as exc:
            LOG.exception("공개 사이트용 집계 전송 실패. 다음 수집 후 재시도")
            failures.append(exc)
        if failures:
            raise RuntimeError("전략 자동 비교 또는 공개 집계 갱신 실패") from failures[
                0
            ]
