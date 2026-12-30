"""Archive KRX bar data into the research store using the Naver chart feed."""

import argparse
import json
import logging
from urllib.error import URLError
from concurrent.futures import ThreadPoolExecutor

import pandas as pd
import requests

from minute_store import (
    KR_ETF,
    KR_SOURCE,
    KR_TZ,
    ROOT,
    bounds,
    fetch,
    kr_universe,
    normalize,
    path,
    read,
    save,
    session_calendar,
)

LOG = logging.getLogger(__name__)


def latest_closed(now):
    cal = session_calendar(KR_SOURCE)
    day = cal.date_to_session(now.tz_convert(KR_TZ).date(), direction="previous")
    return (
        cal.previous_session(day)
        if now < bounds(day, KR_SOURCE)[1] + pd.Timedelta(minutes=20)
        else day
    )


def collect_kr(symbol, day, days):
    cal = session_calendar(KR_SOURCE)
    now = pd.Timestamp.now(tz="UTC")
    first, _ = bounds(cal.session_offset(day, -days + 1), KR_SOURCE)
    _, close = bounds(day, KR_SOURCE)
    end = close + pd.Timedelta(minutes=1)
    counts = {}
    for kind, start in (("1m", first), ("1d", first - pd.Timedelta(days=470))):
        old = read(symbol, kind, KR_SOURCE)
        if kind == "1d" and len(old):
            start = max(
                start, (old.index[-1] - pd.Timedelta(days=5)).tz_localize(KR_TZ)
            )
        try:
            frame = fetch(symbol, start, end, kind, KR_SOURCE)
            if frame is None:
                counts[kind] = 0
                continue
            frame = normalize(frame, kind, now, KR_SOURCE)
            counts[kind] = len(frame)
            if counts[kind]:
                merged = pd.concat([old, frame]) if len(old) else frame
                save(
                    path(symbol, kind, KR_SOURCE),
                    merged[~merged.index.duplicated(keep="last")].sort_index(),
                )
        except (
            requests.RequestException,
            ValueError,
            TypeError,
            KeyError,
            IndexError,
        ) as exc:
            counts[kind] = (
                getattr(getattr(exc, "response", None), "status_code", None)
                or type(exc).__name__
            )
            counts[kind + "_error"] = True
    return symbol, counts


def collect_session(day, *, days=1, symbols=None):
    snapshot = ROOT / "universes-kr" / f"{day.date()}.json"
    snapshot.parent.mkdir(parents=True, exist_ok=True)
    # Initialize the exchange calendar before starting concurrent downloads.
    bounds(day, KR_SOURCE)
    if symbols is None:
        try:
            symbols = kr_universe()
            if not symbols:
                raise ValueError("국내 종목 목록 없음")
        except (URLError, requests.RequestException, ValueError, KeyError):
            backups = [p for p in snapshot.parent.glob("????-??-??.json") if p.stem <= snapshot.stem]
            if not backups:
                raise
            backup = max(backups)
            LOG.warning("국내 종목 목록 조회 실패, %s 목록 사용", backup.stem)
            symbols = json.loads(backup.read_text(encoding="utf8"))
            if not symbols:
                raise ValueError("국내 종목 백업 없음")
        else:
            snapshot.write_text(json.dumps(symbols), encoding="utf8")
    symbols = sorted(set(symbols) | set(KR_ETF))
    with (
        ThreadPoolExecutor(max_workers=4) as pool,
        (ROOT / "kr-collection.jsonl").open("a", encoding="utf8") as log,
    ):
        for index, (sym, counts) in enumerate(
            pool.map(lambda s: collect_kr(s, day, days), symbols), 1
        ):
            log.write(
                json.dumps({"day": str(day.date()), "symbol": sym, **counts}) + "\n"
            )
            log.flush()
            if index % 100 == 0 or index == len(symbols):
                LOG.info("국내 분봉 수집 %d/%d · %s", index, len(symbols), day.date())
    return symbols


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--days", type=int, choices=range(1, 6), default=3)
    parser.add_argument("symbols", nargs="*")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    collect_session(
        latest_closed(pd.Timestamp.now(tz="UTC")),
        days=args.days,
        symbols=args.symbols or None,
    )
