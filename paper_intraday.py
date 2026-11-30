"""정규장 관측 시세로만 지정가·현재가 가상 체결을 판정함."""
import datetime as dt
from decimal import Decimal
from zoneinfo import ZoneInfo

import pandas as pd
import requests
from exchange_calendars import get_calendar

from paper_market import exchange_rate
from paper_portfolio import positive


def parse_quote(data, region, symbol, now=None):
    now = pd.Timestamp(now or dt.datetime.now(dt.timezone.utc))
    if now.tzinfo is None:
        raise ValueError("서버 시각에 시간대가 필요합니다.")
    identity = data.get("itemCode") if region == "kr" else data.get("reutersCode")
    if identity != symbol:
        raise ValueError("시세 종목 코드가 다릅니다.")
    observed = pd.Timestamp(data["localTradedAt"])
    if observed.tzinfo is None:
        raise ValueError("시세 시각에 시간대가 없습니다.")
    price = positive(str(data["closePrice"]).replace(",", ""))
    delay = data.get("delayTime", data.get("stockExchangeType", {}).get("delayTime"))
    age = (now - observed).total_seconds()
    calendar = get_calendar("XKRX" if region == "kr" else "XNYS")
    open_now = calendar.is_open_on_minute(now.floor("min"), ignore_breaks=False)
    open_at_quote = calendar.is_open_on_minute(observed.floor("min"), ignore_breaks=False)
    eligible = (bool(open_now) and bool(open_at_quote) and data.get("marketStatus") == "OPEN"
                and data.get("tradeStopType", {}).get("name") == "TRADING"
                and data.get("tradableStatus") == "tradable" and delay == 0 and 0 <= age <= 180)
    if not open_now or data.get("marketStatus") != "OPEN":
        reason = "정규장 마감·개장 전: 장중 체결 대기"
    elif delay != 0:
        reason = "지연 여부를 확인할 수 없거나 지연 시세: 체결 대기"
    elif not 0 <= age <= 180:
        reason = "시세가 180초보다 오래됐거나 시각 오류: 체결 대기"
    elif not eligible:
        reason = "거래정지·시세 상태 확인 대기"
    else:
        reason = "정규장 최신 관측 시세"
    return {"price": price, "observed_at": observed.isoformat(), "date": observed.date(),
            "eligible": eligible, "reason": reason, "delay_minutes": delay,
            "source": "네이버 정규장 시세", "region": region, "symbol": symbol}


def live_quote(region, symbol):
    market = "domestic" if region == "kr" else "worldstock"
    response = requests.get(f"https://polling.finance.naver.com/api/realtime/{market}/stock/{symbol}",
                            headers={"User-Agent": "Mozilla/5.0"}, timeout=(5, 10))
    response.raise_for_status()
    items = response.json().get("datas", [])
    if len(items) != 1:
        raise ValueError("종목의 현재 시세를 확인할 수 없습니다.")
    return parse_quote(items[0], region, symbol)


def intraday_fill_quote(order, quote, now=None, fx_provider=exchange_rate):
    now = pd.Timestamp(now or dt.datetime.now(dt.timezone.utc))
    observed = pd.Timestamp(quote["observed_at"])
    if (not quote["eligible"] or quote["symbol"] != order["symbol"] or quote["region"] != order["region"]
            or observed < pd.Timestamp(order["placed_at"]) or not 0 <= (now-observed).total_seconds() <= 180):
        return None
    price = positive(quote["price"])
    if order["order_kind"] == "limit":
        limit = positive(order["limit_price"])
        if (order["side"] == "buy" and price > limit) or (order["side"] == "sell" and price < limit):
            return None
    trade_date = observed.tz_convert(ZoneInfo("Asia/Seoul" if order["region"] == "kr" else "America/New_York")).date()
    rate, fx_date = (fx_provider(trade_date-dt.timedelta(days=1)) if order["region"] == "us"
                     else (Decimal(1), trade_date))
    return {"p_id": order["id"], "p_price": str(price), "p_fx": str(rate),
            "p_fx_date": str(fx_date), "p_trade_date": str(trade_date), "p_quote_at": observed.isoformat()}
