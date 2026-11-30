"""가상 주문에 사용할 다음 거래일과 확인된 시가·환율."""
import datetime as dt
from decimal import Decimal
from zoneinfo import ZoneInfo

import pandas as pd
import requests
from exchange_calendars import get_calendar

import box


def next_order_date(order):
    tz = ZoneInfo("Asia/Seoul" if order["region"] == "kr" else "America/New_York")
    placed = pd.Timestamp(order["placed_at"]).tz_convert(tz).date()
    calendar = get_calendar("XKRX" if order["region"] == "kr" else "XNYS")
    return calendar.date_to_session(placed + dt.timedelta(days=1), direction="next").date()


def confirmed_prices(region, symbol, days=300):
    fetch = box.fetch_krx if region == "kr" else box.fetch_us
    frame = fetch(symbol, days)
    if frame is None or frame.empty:
        raise ValueError("종목 시세를 받지 못했습니다.")
    provisional = box.provisional_date(region)
    if provisional:
        frame = frame.loc[frame.index.date < provisional]
    if frame.empty:
        raise ValueError("확정 시세가 없습니다.")
    return frame


def exchange_rate(date):
    response = requests.get(f"https://api.frankfurter.dev/v1/{date}",
                            params={"base": "USD", "symbols": "KRW"}, timeout=10)
    response.raise_for_status()
    result = response.json()
    rate, observed = Decimal(str(result["rates"]["KRW"])), dt.date.fromisoformat(result["date"])
    if not rate.is_finite() or rate <= 0 or observed > date:
        raise ValueError("환율 기준일 또는 값을 확인할 수 없습니다.")
    return rate, observed


def fill_quote(order, frame, fx_provider=exchange_rate):
    date = next_order_date(order)
    stamp = pd.Timestamp(date)
    if stamp not in frame.index:
        return None
    price = Decimal(str(frame.at[stamp, "Open"]))
    if not price.is_finite() or price <= 0:
        raise ValueError("체결 시가를 확인할 수 없습니다.")
    if order["region"] == "us":
        rate, fx_date = fx_provider(date - dt.timedelta(days=1))
    else:
        rate, fx_date = Decimal(1), date
    return {"p_id": order["id"], "p_price": str(price), "p_fx": str(rate),
            "p_fx_date": str(fx_date), "p_trade_date": str(date),
            "p_quote_at": dt.datetime.now(dt.timezone.utc).isoformat()}


def sync_orders(client, user_id):
    from paper_intraday import live_quote, intraday_fill_quote
    pending = client.rows("paper_orders", params={"status": "eq.pending", "user_id": f"eq.{user_id}",
                                                 "order": "placed_at.asc", "limit": "100"}, service=True)
    frames, ticks, ready, errors = {}, {}, [], []
    for order in pending:
        key = order["region"], order["symbol"]
        try:
            if order.get("order_kind", "next_open") != "next_open":
                if key not in ticks:
                    ticks[key] = live_quote(*key)
                quote = intraday_fill_quote(order, ticks[key])
                if quote:
                    ready.append((quote["p_trade_date"], order["placed_at"], quote))
                continue
            date = next_order_date(order)
            if key not in frames:
                days = min(3000, max(300, (dt.date.today()-date).days + 30))
                frames[key] = confirmed_prices(*key, days=days)
            quote = fill_quote(order, frames[key])
            if quote:
                ready.append((quote["p_trade_date"], order["placed_at"], quote))
        except (requests.RequestException, ValueError, KeyError) as exc:
            errors.append(f"{order['code']} · 시세/환율 자료 확인 대기")
    # 같은 날 주문은 접수 순서대로 체결한다.
    for _, _, quote in sorted(ready, key=lambda item: (item[0], item[1])):
        client.rpc("paper_fill_order", quote, service=True)
    return errors
