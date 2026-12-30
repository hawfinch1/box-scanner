"""Refresh both upper breakout studies from finished local archives."""
import logging
import pandas as pd

from minute_forward import completed, load_json
from minute_rebound_publish import publish_matrix, results
from minute_store import ROOT, KR_SOURCE, KR_ETF, ETF, bounds, read, session_calendar
from minute_upper import MARKETS, run, study


def latest(market):
    source = MARKETS[market][0]
    benchmark = KR_ETF[0] if source == KR_SOURCE else ETF[0]
    minutes = read(benchmark, "1m", source)
    daily = read(benchmark, "1d", source)
    day = min(pd.Timestamp(minutes.index[-1].date()), daily.index[-1])
    calendar = session_calendar(source)
    now = pd.Timestamp.now(tz="UTC")
    if now < bounds(day, source)[1] + pd.Timedelta(minutes=20):
        day = calendar.previous_session(day)
    return day


def group(market):
    data = results(market, study)
    folders = completed(study(market)[0])
    coverage = [load_json(folder / "coverage.json") for folder in folders]
    data["volume_days"] = sum(item["거래량 비교 가능"] > 0 for item in coverage)
    data["snapshot"] = coverage[-1]["목록 기준일"]
    data["eligible"] = data["covered"] - coverage[-1]["선행 일봉 부족"]
    for row in data["rows"]:
        row["총손익(원)"] = row["실현손익(원)"] + row["평가손익(원)"]
        if row["조건"].startswith("D ") and not data["volume_days"]:
            for col in row.keys() - {"조건"}:
                row[col] = None
    data["rows"].sort(key=lambda row: row["총손익(원)"] if row["총손익(원)"] is not None else -float("inf"), reverse=True)
    return data


def update():
    groups, failed = [], []
    for market in ("국내", "나스닥"):
        try:
            run(market, latest(market))
        except Exception:
            logging.exception("%s 상단 비교 갱신 실패", market)
            failed.append(market)
        if completed(study(market)[0]):
            groups.append(group(market))
    if len(groups) == 2:
        publish_matrix({"version": 1, "groups": groups}, "upper", "Refresh upper breakout comparisons")
    if failed:
        raise RuntimeError(f"갱신 실패 {failed}")


if __name__ == "__main__":
    logging.basicConfig(filename=ROOT / "upper-matrix.log", encoding="utf8",
                        level=logging.INFO, format="%(asctime)s %(message)s")
    update()
