"""가상계좌 화면의 가격·예상 주문금액·손익 계산."""
from decimal import Decimal, ROUND_FLOOR


def positive(value):
    number = Decimal(str(value))
    if not number.is_finite() or number <= 0:
        raise ValueError("가격·환율·수량은 0보다 커야 합니다.")
    return number


def estimate_order(price, rate, quantity, cash):
    price, rate, quantity = map(positive, (price, rate, quantity))
    cash = Decimal(str(cash))
    if not cash.is_finite() or cash < 0:
        raise ValueError("현금 잔고를 확인하세요.")
    unit = price * rate
    return {"local_amount": price * quantity, "krw_amount": unit * quantity,
            "buying_power": int((cash / unit).to_integral_value(rounding=ROUND_FLOOR))}


def position_totals(cost, quantity, price, rate):
    cost, quantity = positive(cost), positive(quantity)
    price, rate = positive(price), positive(rate)
    value = quantity * price * rate
    return {"평균 매입단가(원)": float(cost / quantity), "평가금액(원)": float(value),
            "평가손익(원)": float(value - cost), "수익률(%)": float((value / cost - 1) * 100)}


def order_rows(orders):
    """체결 총액은 체결가×수량×환율임. 미체결 금액을 0으로 표시하지 않음."""
    rows = []
    for order in orders:
        region = order["region"]
        filled = order["status"] == "filled"
        price = positive(order["price"]) if filled else None
        rate = positive(order["fx_rate"]) if filled else None
        rows.append({
            "종목": f"{order['name']} ({order['code']})", "시장": "국내" if region == "kr" else "미국",
            "매매": "매수" if order["side"] == "buy" else "매도",
            "상태": {"pending": "예약", "filled": "체결", "cancelled": "취소", "rejected": "거절"}[order["status"]],
            "수량(주)": order["quantity"],
            "주문 방식": {"limit": "지정가", "market": "장중 현재가", "next_open": "다음 거래일 시가",
                       "previous_close": "정규장 종가 청산"}.get(order.get("order_kind", "next_open")),
            "지정가": (f"{Decimal(str(order['limit_price'])):,.0f}원" if region == "kr" else f"${Decimal(str(order['limit_price'])):,.6f}") if order.get("limit_price") is not None else None,
            "체결가": (f"{price:,.0f}원" if region == "kr" else f"${price:,.2f}") if filled else "미체결",
            "체결금액(원)": float(price * rate * order["quantity"]) if filled else None,
            "실현손익(원)": order.get("realized_pnl"),
            "접수 시각(KST)": order["placed_at"], "체결일": order.get("fill_date"),
            "환율": float(rate) if rate else None, "환율 기준일": order.get("fx_date"),
            "안내": order.get("message"), "주문번호": order["id"],
        })
    return rows
