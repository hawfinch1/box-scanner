"""Local research store. No account or order privileges."""

import argparse
import json
import os
import re
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path

import duckdb
import exchange_calendars as xc
import numpy as np
import pandas as pd
import requests

ROOT = Path(os.getenv("BOX_LAB_DIR", "D:/박스권스캐너_시세DB"))
NY = "America/New_York"
CAL = xc.get_calendar("XNYS", start="2014-01-01")
COLS = ["Open", "High", "Low", "Close", "Volume"]
ETF = ["QQQ", "PSQ"]
KR_SOURCE = "naver-kr"
KR_TZ = "Asia/Seoul"
KR_ETF = ["069500.KS", "114800.KS"]


@lru_cache(maxsize=2)
def session_calendar(source):
    return xc.get_calendar("XKRX", start="2014-01-01") if source == KR_SOURCE else CAL


def ticker(s):
    s = s.upper().strip()
    if not re.fullmatch(r"(?:[A-Z][A-Z0-9.-]{0,13}|[0-9][0-9A-Z]{5}\.K[QS])", s):
        raise ValueError("종목코드 확인 필요")
    return s


def path(sym, kind="1m", source="yahoo"):
    prefix = "KR_" if source == KR_SOURCE else "US_"
    return ROOT / source / kind / (prefix + ticker(sym) + ".parquet")


def read(sym, kind="1m", source="yahoo"):
    p = path(sym, kind, source)
    if not p.exists():
        return pd.DataFrame(columns=COLS)
    return pd.read_parquet(p).sort_index()


def save(p, frame):
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix("." + uuid.uuid4().hex + ".tmp")
    try:
        frame.to_parquet(tmp, compression="zstd")
        tmp.replace(p)
    finally:
        tmp.unlink(missing_ok=True)


@lru_cache(maxsize=4096)
def bounds(d, source="yahoo"):
    calendar = session_calendar(source)
    timezone = KR_TZ if source == KR_SOURCE else NY
    return calendar.session_open(d).tz_convert(timezone), calendar.session_close(
        d
    ).tz_convert(timezone)


def normalize(df, kind, now, source="yahoo"):
    calendar = session_calendar(source)
    df = df[COLS].apply(pd.to_numeric, errors="coerce").dropna()
    df = df[
        np.isfinite(df).all(axis=1)
        & (df.Low > 0)
        & (df.Volume >= 0)
        & (df.High >= df[["Open", "Close"]].max(axis=1))
        & (df.Low <= df[["Open", "Close"]].min(axis=1))
    ]
    df = df[~df.index.duplicated(keep="last")].sort_index()
    idx = df.index.tz_convert(KR_TZ if source == KR_SOURCE else NY)
    day = idx.tz_localize(None).normalize()
    if kind == "1d":
        df.index = day.rename(None)
        # Include only completed sessions.
        return df[df.index.isin(calendar.sessions[calendar.closes <= now])]
    df.index = idx.rename(None)
    opens = calendar.opens.reindex(day).array
    closes = calendar.closes.reindex(day).array
    return df[
        (idx >= opens)
        & (idx < closes)
        & (idx == idx.floor("min"))
        & (idx + pd.Timedelta(minutes=1) <= now)
    ]


def fetch(sym, start, end, kind, source):
    if source == KR_SOURCE:
        period = "minute" if kind == "1m" else "day"
        response = requests.get(
            f"https://api.stock.naver.com/chart/domestic/item/{ticker(sym).split('.')[0]}/{period}",
            params={
                "startDateTime": start.tz_convert(KR_TZ).strftime("%Y%m%d%H%M"),
                "endDateTime": end.tz_convert(KR_TZ).strftime("%Y%m%d%H%M"),
            },
            headers={
                "User-Agent": "Mozilla/5.0",
                "Referer": "https://m.stock.naver.com/",
            },
            timeout=12,
        )
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, list) or not data:
            return None
        minute = kind == "1m"
        frame = pd.DataFrame(data)
        stamp = frame.pop("localDateTime" if minute else "localDate")
        frame.index = pd.DatetimeIndex(
            pd.to_datetime(stamp, format="%Y%m%d%H%M%S" if minute else "%Y%m%d")
        ).tz_localize(KR_TZ)
        return frame.rename(
            columns={
                "openPrice": "Open",
                "highPrice": "High",
                "lowPrice": "Low",
                "currentPrice" if minute else "closePrice": "Close",
                "accumulatedTradingVolume": "Volume",
            }
        )
    if source == "yahoo":
        r = requests.get(
            "https://query1.finance.yahoo.com/v8/finance/chart/"
            + sym.replace(".", "-"),
            params={
                "period1": int(start.timestamp()),
                "period2": int(end.timestamp()),
                "interval": kind,
            },
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=15,
        )
        r.raise_for_status()
        x = r.json()["chart"]["result"][0]
        if not x.get("timestamp"):
            return None
        return pd.DataFrame(
            x["indicators"]["quote"][0],
            index=pd.to_datetime(x["timestamp"], unit="s", utc=True),
        ).rename(columns=str.title)
    headers = {
        "APCA-API-KEY-ID": os.environ["APCA_API_KEY_ID"],
        "APCA-API-SECRET-KEY": os.environ["APCA_API_SECRET_KEY"],
    }
    params = {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "feed": "sip",
        "adjustment": "split",
        "timeframe": "1Min" if kind == "1m" else "1Day",
        "limit": 10000,
    }
    rows = []
    while True:
        time.sleep(0.35)
        r = requests.get(
            "https://data.alpaca.markets/v2/stocks/" + sym + "/bars",
            headers=headers,
            params=params,
            timeout=25,
        )
        r.raise_for_status()
        data = r.json()
        rows.extend(data.get("bars") or [])
        if not data.get("next_page_token"):
            break
        params["page_token"] = data["next_page_token"]
    if rows:
        df = pd.DataFrame(rows).set_index("t")
        df.index = pd.to_datetime(df.index, utc=True)
        return df.rename(columns=dict(zip("ohlcv", COLS)))


def collect(sym, source="yahoo", start=None, refresh=False):
    sym = ticker(sym)
    now = pd.Timestamp.now(tz="UTC")
    end = now - pd.Timedelta(minutes=17)
    first = now - pd.Timedelta(days=30) + pd.Timedelta(minutes=5)
    if source == "alpaca" and not all(
        os.getenv(k) for k in ("APCA_API_KEY_ID", "APCA_API_SECRET_KEY")
    ):
        raise ValueError("Alpaca API 키가 설정되지 않음")
    if start:
        first = pd.Timestamp(start, tz=NY).tz_convert("UTC")
        if source == "yahoo":
            first = max(first, now - pd.Timedelta(days=30) + pd.Timedelta(minutes=5))
    errors = []
    for kind in ["1d", "1m"]:
        old = read(sym, kind, source)
        begin = first if kind == "1m" else first - pd.Timedelta(days=450)
        if not refresh and len(old) and not start:
            latest = old.index[-1]
            if kind == "1d":
                latest = latest.tz_localize(NY)
            begin = max(begin, latest - pd.Timedelta(days=2))
        blocks = [old] if len(old) else []
        changed = False
        while begin < end:
            until = min(end, begin + pd.Timedelta(days=7 if kind == "1m" else 1200))
            for attempt in range(3):
                try:
                    part = fetch(sym, begin, until, kind, source)
                    if part is not None:
                        part = normalize(part, kind, end)
                        if len(part):
                            blocks.append(part)
                            changed = True
                    break
                except (
                    requests.RequestException,
                    ValueError,
                    KeyError,
                    IndexError,
                    TypeError,
                ) as exc:
                    if (
                        getattr(getattr(exc, "response", None), "status_code", None)
                        == 429
                    ):
                        time.sleep(30 * (attempt + 1))
                    if attempt == 2:
                        errors.append(
                            [kind, str(begin), str(until), type(exc).__name__]
                        )
                    else:
                        time.sleep(2**attempt)
            begin = until
        if changed:
            data = pd.concat(blocks).sort_index(kind="stable")
            save(path(sym, kind, source), data[~data.index.duplicated(keep="last")])
        if not blocks:
            errors.append([kind, "no data"])
    return {"symbol": sym, "errors": errors, "at": str(now), "source": source}


def kr_universe():
    import box

    frame = box.list_krx(["KOSPI", "KOSDAQ", "KOSDAQ GLOBAL"])
    return sorted(
        {
            str(row.Code) + (".KS" if row.Market == "KOSPI" else ".KQ")
            for row in frame.itertuples()
        }
    )


def universe():
    import box

    return sorted(set(box.list_nasdaq().Code) | set(ETF))


def latest_universe():
    snapshots = sorted((ROOT / "universes").glob("????-??-??.json"))
    return (
        json.loads(snapshots[-1].read_text(encoding="utf8"))
        if snapshots
        else universe()
    )


def catalog(source="yahoo"):
    files = list(
        (ROOT / source / "1m").glob(
            "KR_*.parquet" if source == KR_SOURCE else "US_*.parquet"
        )
    )
    if not files:
        return pd.DataFrame()
    with duckdb.connect() as db:
        db.execute("SET TimeZone='America/New_York'")
        return db.execute(
            """select regexp_extract(filename, '(?:KR|US)_([^/\\\\]+)[.]parquet$', 1) symbol,
            min("__index_level_0__") as first_bar, max("__index_level_0__") as last_bar,
            count(*) as bars from read_parquet(?, filename=true) group by filename order by symbol""",
            [[str(p) for p in files]],
        ).df()


def batch(symbols, source="yahoo", start=None, refresh=False):
    ROOT.mkdir(parents=True, exist_ok=True)
    if start is None and source == "yahoo":
        # Refresh failed splits on the next daily pass while still in reach.
        refresh = refresh or pd.Timestamp.now(tz=NY).weekday() == 5
    with ThreadPoolExecutor(3 if source == "yahoo" else 1) as pool:

        def safe(s):
            try:
                return collect(s, source, start, refresh)
            except (ValueError, OSError, KeyError, IndexError, TypeError) as exc:
                return {"symbol": s, "errors": [type(exc).__name__], "source": source}

        failures = 0
        for result in pool.map(safe, sorted(set(symbols) | set(ETF))):
            failures += int(bool(result["errors"]))
            with (ROOT / "collection.jsonl").open("a", encoding="utf8") as f:
                print(json.dumps(result), file=f)
            print(result, flush=True)
    return failures


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("symbols", nargs="*")
    parser.add_argument("--nasdaq", action="store_true")
    parser.add_argument("--refresh", action="store_true")
    parser.add_argument("--start")
    parser.add_argument("--source", choices=["alpaca", "yahoo"], default="yahoo")
    a = parser.parse_args()
    batch(universe() if a.nasdaq else a.symbols, a.source, a.start, a.refresh)
