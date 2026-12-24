from decimal import Decimal

import pandas as pd
import requests


def fetch_rebound_bars(symbol):
    ticker = symbol.removesuffix(".O").replace(".", "-")
    if not ticker or not all(c.isalnum() or c == "-" for c in ticker):
        return None
    try:
        response = requests.get(
            f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}",
            params={"range": "1d", "interval": "1m", "includePrePost": "false"},
            headers={"User-Agent": "Mozilla/5.0"}, timeout=(2, 3),
        )
        response.raise_for_status()
        result = response.json()["chart"]["result"][0]
        frame = pd.DataFrame(result["indicators"]["quote"][0],
                             index=pd.to_datetime(result["timestamp"], unit="s", utc=True))
        return frame.loc[~frame.index.duplicated(keep="last")].sort_index()
    except (requests.RequestException, ValueError, KeyError, IndexError, TypeError):
        return None


def confirm_rebound_high(pending, minute, price, support, upper, bars):
    """Evaluate only the immediately preceding completed bar."""
    start, processed = pending
    one = pd.Timedelta(minutes=1)
    end = minute - one
    cap = support * Decimal("1.015")
    if end > start + 9 * one or not support <= price <= cap or price >= upper:
        return None, False
    if end < start or end <= processed:
        return pending, False
    if end != processed + one:
        return None, False
    if bars is None:
        return pending, False
    fields = ["high", "low", "close"]
    window = bars.reindex(index=pd.date_range(end - 5 * one, end, freq="min"), columns=fields)
    if window.isna().any().any():
        return pending, False
    candle = window.iloc[-1]
    close = Decimal(str(candle["close"]))
    if Decimal(str(candle["low"])) < support or close > cap or close >= upper:
        return None, False
    if close > Decimal(str(window["high"].iloc[:-1].max())):
        return None, True
    return (start, end), False
