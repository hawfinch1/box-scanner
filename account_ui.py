"""선택형 로그인, 가상계좌, 관심종목과 관리자 화면."""
import datetime as dt
import copy
import math
import uuid
import hashlib
from decimal import Decimal

import pandas as pd
import requests
import streamlit as st
from exchange_calendars import get_calendar

from auto_strategy import AUTO_BUY_ORDER, LOWER_CONFIRMATION, TARGETS, rebound_levels
from paper_client import AccountClient, AccountError, configuration
from paper_market import closed_market_quote, confirmed_prices, exchange_rate, next_order_date, sync_orders
from paper_portfolio import estimate_order, position_totals, order_rows

ACCOUNT_UI_VERSION = 26
ACCOUNT_SECTIONS = ["계좌 현황", "주문하기", "주문·체결내역", "관심종목·설정", "나스닥 자동매매", "국내 자동매매"]

def enter_account(symbol=None, section="계좌 현황", force_side=None):
    st.session_state["paper_current_settings"] = saved_settings()
    st.session_state["account_view"] = True
    st.session_state["paper_section"] = section
    if symbol:
        st.session_state["paper_order_symbol"] = symbol
    if section == "주문하기":
        st.session_state["paper_order_mode"] = "강제매수·청산" if force_side else "일반 주문"
        if force_side:
            st.session_state["paper_force_side"] = force_side


def leave_account():
    st.session_state.pop("account_view", None)
    st.session_state["paper_leave_requested"] = True


SETTING_DEFAULTS = {
    "history_count": 1250, "history_chart_ma": [5, 20, 60, 120],
    "show_chart_alignment": True, "chart_alignment120": True,
    "scan_region": "kr", "scan_markets": ["KOSPI", "KOSDAQ"],
    "scan_min_days": 10, "scan_max_days": 60, "scan_max_width": 10.0,
    "scan_recent_band": 3.0, "scan_min_touches": 2, "scan_basis": "종가",
    "min_value_kr": 10.0, "min_value_us": 5.0, "scan_no_pinned": True,
    "scan_drop_provisional": True, "scan_ma_periods": [5, 20, 60],
    "scan_cluster": False, "scan_max_spread": 3.0,
    "scan_ref_opt": "사용 안 함", "scan_ref_side": "above",
}


def saved_settings():
    settings = copy.deepcopy(SETTING_DEFAULTS)
    settings.update(st.session_state.get("chart_preferences", {}))
    for key in SETTING_DEFAULTS:
        if key in st.session_state:
            settings[key] = st.session_state[key]
    return settings


def restore_settings(settings):
    from search_presets import initial_settings
    st.session_state["paper_condition_document"] = copy.deepcopy(settings) if isinstance(settings, dict) else {}
    apply_settings(initial_settings(settings))


def apply_settings(settings):
    clean = copy.deepcopy(SETTING_DEFAULTS)
    if not isinstance(settings, dict):
        settings = {}
    ranges = {"scan_min_days": (5, 60), "scan_max_days": (20, 120),
              "scan_max_width": (3, 30), "scan_recent_band": (1, 5),
              "scan_min_touches": (1, 5), "min_value_kr": (0, 100000),
              "min_value_us": (0, 100000), "scan_max_spread": (.5, 10)}
    enums = {"history_count": (120, 250, 500, 1250, 2500, 5000, 0), "scan_region": ("kr", "us"),
             "scan_basis": ("종가", "고가·저가(꼬리 포함)"), "scan_ref_side": ("above", "below"),
             "scan_ref_opt": ("사용 안 함", "5일선", "10일선", "20일선", "60일선", "120일선")}
    lists = {"history_chart_ma": (5, 10, 20, 60, 120, 240), "scan_ma_periods": (5, 10, 20, 60, 120),
             "scan_markets": ("KOSPI", "KOSDAQ")}
    for key, default in clean.items():
        value = settings.get(key)
        if type(default) is bool and type(value) is bool:
            clean[key] = value
        elif key in enums and value in enums[key]:
            clean[key] = value
        elif key in lists and isinstance(value, list) and all(v in lists[key] for v in value):
            clean[key] = list(dict.fromkeys(value))
        elif key in ranges and type(value) in (int, float) and math.isfinite(value):
            low, high = ranges[key]
            if low <= value <= high:
                clean[key] = int(value) if type(default) is int else float(value)
    for key in ("scan_max_width", "scan_recent_band", "scan_max_spread"):
        clean[key] = round(clean[key]*2)/2
    clean["scan_max_days"] = max(clean["scan_max_days"], clean["scan_min_days"])
    if clean["scan_ref_opt"] not in ["사용 안 함"] + [f"{n}일선" for n in clean["scan_ma_periods"]]:
        clean["scan_ref_opt"] = "사용 안 함"
    for key, value in clean.items():
        st.session_state[key] = value
    st.session_state["chart_preferences"] = clean


def request_id(action, signature):
    draft = st.session_state.get(action)
    if not draft or draft["signature"] != signature:
        draft = {"signature": signature, "id": str(uuid.uuid4())}
        st.session_state[action] = draft
    return draft["id"]


def save_favorite(region, symbol, code, name):
    favorite = dict(region=region, symbol=symbol, code=code, name=name)
    if not st.session_state.get("paper_auth"):
        st.session_state["pending_favorite"] = favorite
        enter_account(symbol)
        return
    try:
        client = AccountClient(configuration(), st.session_state["paper_auth"])
        user = client.user()
        client.rpc("paper_ensure_account")
        client.favorite(user["id"], **favorite)
        st.session_state["favorite_feedback"] = "관심종목에 저장했습니다."
    except AccountError as exc:
        st.session_state["favorite_feedback"] = str(exc)


def stock_actions(region, symbol, code, name):
    a, b, c, d = st.columns(4)
    a.button("관심종목 저장", key=f"favorite_{region}_{symbol}",
             on_click=save_favorite, args=(region, symbol, code, name))
    b.button("이 종목 주문하기", key=f"trade_{region}_{symbol}", on_click=enter_account, args=(symbol, "주문하기"))
    if st.session_state.get("paper_auth"):
        c.button("내 계좌·수익", key=f"balance_{region}_{symbol}", on_click=enter_account)
        d.button("주문·체결내역", key=f"orders_{region}_{symbol}", on_click=enter_account,
                 args=(None, "주문·체결내역"))
    feedback = st.session_state.pop("favorite_feedback", None)
    if feedback:
        st.caption(feedback)


def login_form(client):
    st.caption("차트와 스캔은 바로 이용할 수 있습니다. 로그인하면 가상계좌와 관심종목을 저장합니다.")
    notice = st.session_state.pop("auth_notice", None)
    if notice:
        st.info(notice)
    login, signup = st.tabs(["로그인", "회원가입"])
    with login, st.form("paper_login", clear_on_submit=True):
        email = st.text_input("이메일", key="paper_login_email")
        password = st.text_input("비밀번호", type="password", key="paper_login_password")
        remember = st.checkbox("이 브라우저에서 30일 로그인 유지", value=True, key="paper_login_remember")
        st.caption("공용 PC에서는 해제하세요. 해제하면 새로고침·접속 종료 후 다시 로그인합니다.")
        submit = st.form_submit_button("로그인")
    if submit:
        try:
            auth = client.login(email.strip(), password)
            st.session_state["paper_auth"] = auth
            import browser_auth
            browser_auth.queue_login(auth, remember)
            client.rpc("paper_ensure_account")
            preferences = client.rows("paper_preferences")
            # Sidebar widgets are already drawn. Restore settings on the next rerun.
            st.session_state["paper_restore_settings"] = preferences[0]["settings"] if preferences else {}
            pending = st.session_state.get("pending_favorite")
            if pending:
                client.favorite(auth["user"]["id"], **pending)
                st.session_state.pop("pending_favorite", None)
            st.rerun()
        except AccountError as exc:
            st.error(str(exc))
    with signup, st.form("paper_signup", clear_on_submit=True):
        email_new = st.text_input("가입 이메일")
        password_new = st.text_input("가입 비밀번호 (8자 이상)", type="password")
        again = st.text_input("비밀번호 확인", type="password")
        accepted = st.checkbox("가상매매 서비스 이용과 계정·거래내역 저장에 동의함")
        signup_submit = st.form_submit_button("회원가입")
    if signup_submit:
        if not accepted or len(password_new) < 8 or password_new != again or "@" not in email_new:
            st.error("이메일·비밀번호·동의 항목을 확인하세요.")
        else:
            try:
                client.signup(email_new.strip(), password_new)
                st.success("가입 요청을 접수했습니다. 확인 이메일이 도착하면 인증 후 로그인하세요.")
            except AccountError as exc:
                st.error(str(exc))


@st.cache_data(ttl=60, show_spinner=False)
def reference_quote(region, symbol, epoch):
    # 공개 시세만 캐시함. 인증 정보와 사용자 잔고는 넣지 않음.
    frame = confirmed_prices(region, symbol)
    date = frame.index[-1].date()
    price = Decimal(str(frame.Close.iloc[-1]))
    rate, fx_date = exchange_rate(date) if region == "us" else (Decimal(1), date)
    estimate_order(price, rate, 1, 0)
    return {"date": date, "price": price, "rate": rate, "fx_date": fx_date}


def quote_for(region, symbol):
    import box
    try:
        return current_quote(region, symbol)
    except (requests.RequestException, ValueError, KeyError):
        quote = reference_quote(region, symbol, str(box.provisional_date(region)))
        return dict(quote, eligible=False, reason="장중 시세 조회 실패 · 확정 종가 참고", source="확정 종가")


@st.cache_data(ttl=5, show_spinner=False)
def current_quote(region, symbol):
    from paper_intraday import live_quote
    quote = live_quote(region, symbol)
    rate, date = (exchange_rate(quote["date"]-dt.timedelta(days=1)) if region == "us"
                  else (Decimal(1), quote["date"]))
    return dict(quote, rate=rate, fx_date=date)


def valuation(positions):
    rows, complete = [], True
    for item in positions:
        row = {"종목": f"{item['name']} ({item['code']})", "수량": item["quantity"],
               "취득금액(원)": float(item["total_cost_krw"])}
        try:
            quote = quote_for(item["region"], item["symbol"])
            date, price, rate, fx_date = (quote[k] for k in ("date", "price", "rate", "fx_date"))
            row.update({"기준일": str(date), "평가 가격": float(price), "시세 기준 시각": quote.get("observed_at", str(date)),
                        "시세 상태": quote.get("reason", "확정 종가"), "환율 기준일": str(fx_date),
                        "통화": "KRW" if item["region"] == "kr" else "USD",
                        **position_totals(item["total_cost_krw"], item["quantity"], price, rate)})
        except (ValueError, requests.RequestException, KeyError):
            complete = False
            row["자료 상태"] = "평가 시세·환율 확인 필요"
        rows.append(row)
    return rows, complete


def open_history(symbol):
    st.session_state["history_stock"] = symbol
    st.session_state["direct_search"] = True
    st.session_state.pop("account_view", None)
    st.session_state["paper_leave_requested"] = True


def render_positions_table(marks, positions, user_id):
    # 선택 인덱스는 원본 행 기준임. 종목 순서/사용자가 바뀌면 선택을 초기화함.
    identity = repr([(p["region"], p["symbol"]) for p in positions])
    signature = hashlib.sha256(identity.encode()).hexdigest()[:16]
    event = st.dataframe(pd.DataFrame(marks), hide_index=True,
        key=f"paper_holdings_{user_id}_{signature}", on_select="rerun", selection_mode="single-row",
        column_config={
            "수익률(%)": st.column_config.NumberColumn(format="%+.2f%%"),
            "평가손익(원)": st.column_config.NumberColumn(format="%,.0f"),
            "취득금액(원)": st.column_config.NumberColumn(format="%,.0f"),
            "평균 매입단가(원)": st.column_config.NumberColumn(format="%,.2f"),
            "평가금액(원)": st.column_config.NumberColumn(format="%,.0f")})
    selected = event.selection.rows
    index = selected[0] if selected else None
    holding = positions[index] if index is not None and 0 <= index < len(positions) else None
    if holding:
        st.caption(f"선택 종목 · {holding['name']} ({holding['code']})")
    else:
        st.caption("보유 종목 행을 선택하면 해당 종목의 차트를 열거나 주문할 수 있습니다.")
    symbol = holding["symbol"] if holding else None
    chart, order = st.columns(2)
    chart.button("선택 종목 차트·과거 박스 보기", key="paper_holding_chart",
                 disabled=holding is None, on_click=open_history, args=(symbol,))
    order.button("선택 종목 주문하기", key="paper_holding_order",
                 disabled=holding is None, on_click=enter_account, args=(symbol, "주문하기"))
    buy, sell = st.columns(2)
    buy.button("선택 종목 강제매수", key="paper_holding_force_buy", disabled=holding is None,
               on_click=enter_account, args=(symbol, "주문하기", "buy"))
    sell.button("선택 종목 강제매도 · 전량 청산", key="paper_holding_force_sell", disabled=holding is None,
                on_click=enter_account, args=(symbol, "주문하기", "sell"))


def render_preferences(client, user_id):
    with st.expander("관심종목·설정 저장", expanded=True):
        favorites = client.rows("paper_watchlist", params={"order": "name.asc"})
        if not favorites:
            st.caption("종목 상세의 관심종목 저장 버튼으로 추가할 수 있습니다.")
        for item in favorites:
            a, b = st.columns([4, 1])
            a.button(f"{item['name']} ({item['code']}) · 차트 열기",
                     key=f"favorite_open_{item['region']}_{item['symbol']}",
                     on_click=open_history, args=(item["symbol"],))
            if b.button("삭제", key=f"favorite_delete_{item['region']}_{item['symbol']}"):
                client.request("DELETE", "/rest/v1/paper_watchlist", token=client.token(),
                               params={"region": f"eq.{item['region']}", "symbol": f"eq.{item['symbol']}"})
                st.rerun()
        if st.button("현재 차트 설정 저장"):
            from preset_ui import save_current
            save_current(client, user_id, st.session_state.get("paper_current_settings", saved_settings()))
            st.success("검색 조건·표시 기간·이평선 설정을 계정에 저장했습니다.")


def render_order_form(client, account, positions, live_enabled=True, *, user_id=None):
    import stock_history
    listing, unavailable = stock_history.catalog()
    for label in unavailable:
        st.warning(f"{label} 전체 종목 목록 조회 대기 · 보유 종목은 선택할 수 있습니다.")
    held = pd.DataFrame(
        [{"Key": item["symbol"], "Name": item["name"], "Code": item["code"], "Region": item["region"]}
         for item in positions if item["symbol"] not in listing.index],
        columns=["Key", "Name", "Code", "Region"],
    ).drop_duplicates("Key").set_index("Key")
    if not held.empty:
        listing = pd.concat([listing, held])
    requested = st.session_state.pop("paper_order_symbol", None)
    if requested is not None:
        st.session_state["paper_stock"] = requested if requested in listing.index else None
        if requested not in listing.index:
            st.warning(f"선택한 종목({requested})을 주문 가능 목록에서 찾지 못했습니다.")
    elif st.session_state.get("paper_stock") not in listing.index:
        st.session_state.pop("paper_stock", None)
    if listing.empty:
        return
    symbol = st.selectbox("가상매매 종목", listing.index, index=None, key="paper_stock",
                          format_func=lambda k: f"{listing.at[k,'Name']} ({listing.at[k,'Code']})")
    if symbol is None:
        return
    region = listing.at[symbol, "Region"]
    owned = sum(int(p["quantity"]) for p in positions if p["region"] == region and p["symbol"] == symbol)
    quote = None
    try:
        with st.spinner("주문 기준 가격 확인 중…"):
            quote = quote_for(region, symbol)
        price_text = f"{quote['price']:,.0f}원" if region == "kr" else f"${quote['price']:,.2f}"
        a, b, c = st.columns(3)
        a.metric("조회 가격", price_text)
        b.metric("주문 가능 현금", f"{float(account['cash_krw']):,.0f}원")
        c.metric("보유 수량", f"{owned:,}주")
        st.caption(f"시세 기준 {quote.get('observed_at', quote['date'])} · {quote.get('reason', '확정 종가 참고')}")
        st.caption("현재가는 관측된 최근 거래 가격이며, 호가·잔량·체결 우선순위를 재현하지 않는 가상 체결입니다.")
        if region == "us":
            st.caption(f"예상 환산 환율: 1 USD = {quote['rate']:,.2f}원 · 환율 기준일 {quote['fx_date']}")
    except (requests.RequestException, ValueError, KeyError):
        st.warning("기준 가격·환율을 조회하지 못했습니다. 예상 금액 확인 후 주문할 수 있습니다.")
    mode = st.radio("주문 화면", ["일반 주문", "강제매수·청산"], horizontal=True, key="paper_order_mode")
    if mode == "강제매수·청산":
        render_force_order(client, user_id, region, symbol, listing.at[symbol, "Code"],
                           listing.at[symbol, "Name"], owned, quote)
        return
    # form 밖에 두어 수량·매매 방향을 바꾸면 예상 금액도 즉시 갱신됨.
    side = st.radio("주문 방향", ["buy", "sell"], horizontal=True, key="paper_order_side",
                    format_func=lambda x: "매수" if x == "buy" else "매도")
    kind = st.radio("주문 방식", ["limit", "market", "next_open"], horizontal=True, key="paper_order_kind",
                    format_func=lambda x: {"limit": "지정가", "market": "장중 현재가", "next_open": "다음 거래일 시가"}[x])
    limit = None
    estimate_price = quote["price"] if quote else None
    if kind == "limit":
        limit = st.number_input("주문 가격(원)" if region == "kr" else "주문 가격(USD)",
                                min_value=1.0 if region == "kr" else .000001,
                                max_value=1000000000000.0,
                                value=float(estimate_price) if estimate_price else (1.0 if region == "kr" else .01),
                                step=1.0 if region == "kr" else .01, format="%.0f" if region == "kr" else "%.6f",
                                key=f"paper_limit_{region}_{symbol}")
        estimate_price = Decimal(str(limit))
    quantity = st.number_input("수량(주)", 1, 1000000, 1, key="paper_order_quantity")
    estimate = None
    if quote:
        estimate = estimate_order(estimate_price, quote["rate"], quantity, account["cash_krw"])
        a, b = st.columns(2)
        a.metric("예상 매수금액" if side == "buy" else "예상 매도금액", f"{estimate['krw_amount']:,.0f}원")
        b.metric("기준 가격으로 매수 가능한 수량" if side == "buy" else "매도 가능한 보유 수량",
                 f"{estimate['buying_power'] if side == 'buy' else owned:,}주")
        if region == "us":
            st.caption(f"달러 기준 예상 금액 ${estimate['local_amount']:,.2f}")
        if side == "buy" and estimate["krw_amount"] > Decimal(str(account["cash_krw"])):
            st.warning("현재 기준 가격으로는 현금이 부족합니다. 체결 시에도 현금이 부족하면 거절됩니다.")
    unavailable_sell = side == "sell" and quantity > owned
    if unavailable_sell:
        st.warning("매도 수량이 보유 수량보다 많습니다.")
    if kind == "limit":
        st.info("매수는 관측 가격이 지정가 이하, 매도는 지정가 이상일 때 관측 가격으로 가상 체결합니다. 조건 미충족·장외 시간에는 취소할 때까지 대기합니다.")
    elif kind == "market":
        st.info("정규장의 최신 관측 가격으로 가상 체결합니다. 주문 이후 시각의 새로운 시세가 확인될 때 처리하며, 화면 가격과 체결가는 달라질 수 있습니다.")
    else:
        st.info("다음 거래일 시가 예약 주문입니다. 예상 금액과 실제 체결가·환율·금액은 달라집니다.")
    if kind != "next_open" and not live_enabled:
        st.warning("지정가·장중 거래 DB 업데이트가 필요합니다: sql/002_intraday_orders.sql")
    closed_market = kind == "market" and (not quote or not quote.get("eligible", False))
    if closed_market:
        st.warning("현재 정규장 최신 시세로 체결할 수 없습니다. 지정가 대기 주문을 이용하거나 장중에 다시 확인하세요.")
    with st.form("paper_order"):
        approved = st.checkbox("선택한 주문 방식과 체결 시 잔고 확인을 이해함")
        submit = st.form_submit_button("매수 주문" if side == "buy" else "매도 주문",
                                       disabled=not client.service_key or quote is None or unavailable_sell or closed_market
                                       or (kind != "next_open" and not live_enabled))
    st.caption("수동 주문은 ‘수동 주문 체결 확인’을 누를 때 처리합니다. 장중 주문은 확인 당시의 최신 시세로 판단합니다. "
               "현금·수량은 예약으로 묶지 않으며 체결 시 부족하면 거절합니다. 비용은 0 가정입니다.")
    st.caption("미국 종목은 체결일 전 공시 환율로 원화 환산합니다. 환율 기준일은 거래내역에 남습니다.")
    if st.button("새 주문 시작"):
        st.session_state.pop("paper_order_request", None)
        st.success("새 주문을 작성할 수 있습니다.")
    if submit:
        if not approved:
            st.error("예약 체결 안내를 확인해 주세요.")
            return
        signature = (region, symbol, side, int(quantity), kind, str(limit))
        nonce = request_id("paper_order_request", signature)
        payload = {
            "p_id": nonce, "p_region": signature[0], "p_symbol": symbol,
            "p_code": str(listing.at[symbol, "Code"]), "p_name": listing.at[symbol, "Name"],
            "p_side": side, "p_quantity": int(quantity)}
        if kind != "next_open":
            payload.update(p_kind=kind, p_limit_price=str(limit) if kind == "limit" else None)
        order = client.rpc("paper_place_order" if kind == "next_open" else "paper_place_live_order", payload)
        if kind == "next_open":
            message = f"{next_order_date(order)} 시가 예정"
        else:
            message = "수동 주문 체결 확인 버튼으로 장중 가격 조건 확인"
        st.session_state["paper_notice"] = f"주문 접수: {message} · 주문번호 {order['id']}"
        st.rerun()
    st.caption("같은 내용으로 다시 누르면 동일 주문을 확인합니다. 추가 주문은 새 주문 시작을 누르세요.")


def render_force_order(client, user_id, region, symbol, code, name, owned, quote):
    from paper_intraday import intraday_fill_quote, live_quote

    side = st.radio("강제 주문 방향", ["buy", "sell"], horizontal=True, key="paper_force_side",
                    format_func=lambda value: "강제매수" if value == "buy" else "강제매도 · 전량 청산")
    st.caption("강제매도는 보유분 전체를 청산하며 자동매매 보유분도 포함합니다.")
    live = bool(quote and quote.get("eligible"))
    close = None
    if side == "sell" and owned and not live:
        try:
            close = closed_market_quote(region, symbol)
        except (requests.RequestException, ValueError, KeyError):
            st.info("최근 확정 거래일 종가나 환율을 확인하지 못했습니다.")
    if close:
        price = f"{close['price']:,.0f}원" if region == "kr" else f"${close['price']:,.2f}"
        total = close["price"] * close["rate"] * owned
        st.info(f"장외 가상 청산 · {close['date']} 정규장 종가 {price} · 예상 매도금액 {total:,.0f}원")
    with st.form("paper_force_order"):
        quantity = st.number_input("매수 수량(주)", 1, 1000000, 1) if side == "buy" else owned
        if side == "sell":
            st.write(f"청산 수량 **{owned:,}주**")
        approved = st.checkbox(f"{name} ({code}) 가상 주문을 확인함")
        submitted = st.form_submit_button(
            "종가로 전량 청산" if close else ("강제매수 체결" if side == "buy" else "강제매도 체결"),
            key=f"paper_close_{region}_{symbol}_{owned}_{close['observed_at']}_{close['price']}_{close['rate']}" if close else None,
            disabled=not client.service_key or not user_id or quantity == 0 or not (live or close),
        )
    if not (live or close):
        st.caption("최신 정규장 시세를 확인하면 장중 체결할 수 있습니다.")
    if not submitted:
        return
    if not approved:
        st.warning("가상 주문 확인에 체크해 주세요.")
        return
    try:
        order_terms = (user_id, region, symbol, side, int(quantity))
        if close:
            if closed_market_quote(region, symbol) != close:
                st.warning("청산 기준이 바뀌었습니다. 가격과 기준일을 다시 확인해 주세요.")
                return
            order_terms += (close["observed_at"], close["price"], close["rate"])
            nonce = request_id("paper_force_request", order_terms)
            fill = {"p_price": str(close["price"]), "p_fx": str(close["rate"]),
                    "p_fx_date": str(close["fx_date"]), "p_trade_date": str(close["date"]),
                    "p_quote_at": close["observed_at"]}
        else:
            nonce = request_id("paper_force_request", order_terms)
            current = live_quote(region, symbol)
            fill = intraday_fill_quote(
                {"id": nonce, "region": region, "symbol": symbol, "order_kind": "market",
                 "placed_at": current["observed_at"]}, current)
        if fill is None:
            st.warning("새로운 정규장 시세를 확인하지 못했습니다.")
            return
        order = client.rpc("paper_force_trade", {"p": {
            "user": user_id, "id": nonce, "region": region, "symbol": symbol, "code": str(code),
            "name": name, "side": side, "quantity": int(quantity),
            "price": fill["p_price"], "fx": fill["p_fx"], "fx_date": fill["p_fx_date"],
            "trade_date": fill["p_trade_date"], "quote_at": fill["p_quote_at"],
            "at_previous_close": close is not None,
        }}, service=True)
    except (AccountError, requests.RequestException, ValueError, KeyError) as exc:
        st.warning(f"가상 강제 주문을 확인하지 못했습니다. {exc}")
        return
    st.session_state.pop("paper_force_request", None)
    if order["status"] == "filled":
        st.session_state["paper_notice"] = f"{name} {quantity:,}주 · {order['message']} 체결"
        st.rerun()
    st.warning(order.get("message") or "가상 주문을 체결하지 못했습니다.")


def render_orders(client, orders):
    st.subheader("주문·체결내역")
    status = st.radio("내역 구분", ["전체", "예약", "체결", "취소·거절"], horizontal=True)
    allowed = {"전체": {"pending", "filled", "cancelled", "rejected"}, "예약": {"pending"},
               "체결": {"filled"}, "취소·거절": {"cancelled", "rejected"}}[status]
    selected = [o for o in orders if o["status"] in allowed]
    display = pd.DataFrame(order_rows(selected))
    if display.empty:
        st.info("해당 주문·체결 내역이 없습니다.")
    else:
        placed_at = pd.to_datetime(display["접수 시각(KST)"], format="ISO8601", utc=True, errors="coerce")
        display["접수 시각(KST)"] = placed_at.dt.tz_convert("Asia/Seoul").dt.strftime("%Y-%m-%d %H:%M:%S").fillna("확인 불가")
        st.dataframe(display, hide_index=True, column_config={
            "체결금액(원)": st.column_config.NumberColumn(format="%,.0f"),
            "실현손익(원)": st.column_config.NumberColumn(format="%,.0f")})
    st.caption("최근 주문 200건 · 체결가·수량·체결금액·환율·실현손익을 표시합니다. 예약 주문은 체결 전이므로 체결가가 없습니다.")
    for order in selected:
        if order["status"] == "pending" and st.button(
                f"{order['name']} · {order['quantity']}주 예약 취소", key=f"cancel_{order['id']}"):
            client.rpc("paper_cancel_order", {"p_id": order["id"]})
            st.rerun()


def render_admin(client):
    if not client.rpc("paper_is_admin"):
        return
    with st.expander("관리자 · 가상계좌 관리"):
        accounts = client.rpc("paper_admin_accounts")
        st.dataframe(pd.DataFrame(accounts), hide_index=True)
        if not accounts:
            return
        lookup = {a["user_id"]: a for a in accounts}
        selected_id = st.selectbox("조정할 계정", list(lookup),
                                   format_func=lambda uid: f"{lookup[uid]['email']} · {uid}")
        with st.form("paper_admin_adjust"):
            amount = st.number_input("가상 현금 조정(원)", -1000000000, 1000000000, 0)
            reason = st.text_input("조정 사유 (3자 이상)")
            submit = st.form_submit_button("관리자 조정 기록")
        if submit:
            nonce = request_id("paper_admin_request", (selected_id, amount, reason))
            client.rpc("paper_admin_adjust", {"p_id": nonce, "p_user_id": selected_id,
                                              "p_amount": amount, "p_reason": reason})
            st.session_state["paper_notice"] = "조정과 변경 기록을 저장했습니다."
            st.rerun()


def render():
    if st.session_state.pop("paper_leave_requested", False):
        st.rerun(scope="app")
    st.subheader("가상매매 · 내 계좌")
    notice = st.session_state.pop("paper_notice", None)
    if notice:
        st.success(notice)
    st.button("차트·스캔으로 돌아가기", on_click=leave_account)
    config = configuration()
    if not config["url"] or not config["anon_key"]:
        st.info("계좌 서버 연결 설정을 준비 중입니다. 차트와 스캔은 계속 이용할 수 있습니다.")
        st.caption("최초 가상자금 10,000,000원 · 이메일 로그인 · 다음 거래일 시가 예약")
        return
    try:
        import browser_auth
        if browser_auth.logout_pending():
            st.info("브라우저에 저장한 로그인 정보를 삭제하는 중입니다.")
            return
        client = AccountClient(config, st.session_state.get("paper_auth"))
        if not client.auth:
            login_form(client)
            return
        user = client.user()
        st.caption(f"로그인 계정 · {user['email']}")
        if st.button("로그아웃"):
            try:
                client.request("POST", "/auth/v1/logout", token=client.token(), params={"scope":"local"})
            except AccountError:
                st.session_state["auth_notice"] = "이 브라우저에서 로그아웃했습니다. 서버의 세션 종료 응답은 확인하지 못했습니다."
            for key in list(st.session_state):
                if key.startswith("paper_") or key in ("pending_favorite", "favorite_feedback"):
                    st.session_state.pop(key, None)
            browser_auth.queue_logout()
            st.rerun()
        if st.session_state.get("paper_section") == "전체 스캔 자동매매":
            st.session_state["paper_section"] = "나스닥 자동매매"
        section = st.radio("가상계좌 메뉴", ACCOUNT_SECTIONS, horizontal=True, key="paper_section")
        if section == "나스닥 자동매매":
            render_auto_settings(client, user["id"])
        elif section == "국내 자동매매":
            from kr_auto_ui import render as render_kr_auto
            render_kr_auto(client)
        elif section == "관심종목·설정":
            render_preferences(client, user["id"])
        else:
            render_manual_account(client, user["id"], section)
        st.caption("분할·배당·합병에 따른 보유 수량과 현금 자동 조정은 추후 반영합니다.")
        render_admin(client)
    except (AccountError, ValueError, KeyError) as exc:
        st.error(str(exc))


def render_manual_account(client, user_id, section):
    if not client.service_key:
        st.warning("서버 체결 설정이 준비되면 가상 주문을 사용할 수 있습니다.")
    elif st.button("수동 주문 체결 확인", key="paper_check_manual_orders"):
        try:
            with st.spinner("수동 주문의 체결 조건 확인 중…"):
                errors = sync_orders(client, user_id)
            if errors:
                st.warning(" / ".join(errors[:5]))
            else:
                st.info("대기 주문을 확인했습니다. 체결 결과는 주문·체결내역에서 볼 수 있습니다.")
        except (AccountError, ValueError, KeyError) as exc:
            st.warning(f"수동 주문 체결 확인 실패 · {exc}")
    try:
        if section == "주문·체결내역":
            orders = client.rows("paper_orders", params={"order": "placed_at.desc", "limit": "200"})
            render_orders(client, orders)
            return
        account = client.rpc("paper_ensure_account")
        positions = client.rows("paper_positions")
        if section == "계좌 현황":
            marks, complete = valuation(positions)
            cash = float(account["cash_krw"])
            assets = cash + sum(r.get("평가금액(원)", 0) for r in marks)
            capital = float(account["net_capital_krw"])
            a, b, c = st.columns(3)
            a.metric("주문 가능 현금", f"{cash:,.0f}원")
            b.metric("총 평가자산", f"{assets:,.0f}원" if complete else "시세 확인 필요")
            c.metric("누적 수익률", f"{(assets/capital-1)*100:+.2f}%" if complete and capital > 0 else "계산 불가")
            # 전체 체결 매도의 실현손익임. 화면의 최근 200건 제한과 분리함.
            sales = client.rows("paper_orders", params={"status": "eq.filled", "side": "eq.sell", "select": "realized_pnl"})
            realized = sum(float(o.get("realized_pnl") or 0) for o in sales)
            a, b, c = st.columns(3)
            a.metric("누적 총손익", f"{assets-capital:+,.0f}원" if complete else "시세 확인 필요")
            b.metric("보유 종목 평가손익", f"{sum(r.get('평가손익(원)',0) for r in marks):+,.0f}원" if complete else "시세 확인 필요")
            c.metric("매도 실현손익", f"{realized:+,.0f}원")
            st.caption("평가손익: 보유 중인 종목의 현재 평가 차익 · 실현손익: 매도 체결로 확정된 차익 · 최초 자금 10,000,000원, 관리자 입출금은 원금에 반영")
            pending = client.rows("paper_orders", params={"status": "eq.pending", "select": "id"})
            pending_count = len(pending)
            st.caption(f"대기 중 {pending_count}건 · 평가 시세 기준은 종목별 표에 표시 · 수수료·세금·슬리피지 0 가정")
            st.subheader("보유 종목 · 수익 현황")
            if marks:
                render_positions_table(marks, positions, user_id)
            else:
                st.info("보유 종목이 없습니다. 주문하기에서 종목·예상 금액을 확인하고 예약할 수 있습니다.")
            st.button("주문·체결내역 보기", on_click=enter_account, args=(None, "주문·체결내역"))
        elif section == "주문하기":
            try:
                live_enabled = client.rpc("paper_trading_version") == "intraday-v1"
            except AccountError:
                live_enabled = False
            render_order_form(client, account, positions, live_enabled, user_id=user_id)
    except (AccountError, ValueError, KeyError) as exc:
        st.error(str(exc))


def render_auto_settings(client, user_id):
    configs = client.rows("paper_auto_config")
    cfg = configs[0] if configs else {}
    st.write("나스닥 전체 · 1분 스캔 · 상단 돌파 박스 30~120거래일 · 폭 15% 이하 · 양쪽 3회 터치")
    st.caption("거래대금 250만 달러 이상 · 상단 5 > 20 > 60일선 · 하단 D 반복 지지선 · 1회 50만 원 · 현금 15% 유지")
    st.write("신규 진입 설정: " + ("활성" if cfg.get("enabled") else "꺼짐"))
    saved_target = float(cfg.get("target", 3))
    target = st.radio("상단 돌파 1차 익절률(%)", TARGETS, index=TARGETS.index(saved_target), horizontal=True)
    st.caption("익절률 변경은 이후 상단 돌파 매수분부터 적용됩니다.")
    st.caption("시작하면 백그라운드 작업기가 정규장에 매수 조건을 감시합니다. 중지하면 기존 보유분의 매도 감시는 계속됩니다.")
    enabled = bool(cfg.get("enabled"))
    actions, settings = st.columns(2)
    if settings.button("익절률 저장", disabled=target == saved_target):
        client.rpc("paper_auto_enable", {"p_enabled": enabled, "p_target": target})
        st.rerun()
    if actions.button("신규 진입 중지" if enabled else "전체 후보 가상 자동매매 시작"):
        client.rpc("paper_auto_enable", {"p_enabled": not enabled, "p_target": target})
        st.rerun()
    from preset_ui import read_document, write_document
    from rebound_live import QQQ_FILTER_KEY

    preferences = read_document(client)
    saved_filter = preferences.get(QQQ_FILTER_KEY) is True
    with st.form("nasdaq_qqq_filter"):
        use_filter = st.toggle("하단 반등 매수에 QQQ 상대강도 적용", value=saved_filter)
        st.caption("직전 확정 1분봉 기준으로 종목의 시가 대비 수익률이 QQQ보다 높을 때만 신규 하단 반등 매수함. 시세가 없으면 해당 매수는 대기함.")
        save_filter = st.form_submit_button("QQQ 상대강도 설정 저장")
    if save_filter:
        if saved_filter != use_filter:
            write_document(client, user_id, dict(read_document(client), **{QQQ_FILTER_KEY: use_filter}))
        st.success("QQQ 상대강도 필터 " + ("켜짐" if use_filter else "꺼짐"))
    render_auto_report(client, user_id)
    render_auto_scan(client, enabled)


@st.fragment
def render_auto_report(client, user_id):
    from paper_auto_report import report_xlsx, trade_report

    with st.expander("전체 자동매매 분석 · Excel 내보내기"):
        key = f"paper_auto_report_{user_id}"
        if st.button("전체 체결 불러오기"):
            with st.spinner("자동매매 체결 내역을 집계 중입니다…"):
                try:
                    st.session_state[key] = trade_report(client.rpc("paper_auto_history"))
                except AccountError as exc:
                    st.warning(str(exc))
        if key not in st.session_state:
            return
        summary, strategy, reasons, fills = st.session_state[key]
        if not fills:
            st.info("자동매매 체결 내역이 없습니다.")
            return
        st.caption(f"전체 체결 {len(fills):,}건 · 매도 {summary['매도 체결']:,}건 · 매도 체결 기준 원화 실현손익")
        a, b, c = st.columns(3)
        a.metric("실현손익", f"{summary['실현손익(원)']:+,.0f}원")
        b.metric("수익 · 손실 · 보합", f"{summary['수익']:,} · {summary['손실']:,} · {summary['보합']:,}건")
        c.metric("수익 체결 비율", f"{summary['수익']/summary['매도 체결']:.1%}" if summary["매도 체결"] else "—")
        st.caption("미청산 평가손익은 제외합니다. 강제청산에 수동 보유분이 섞이면 주문 손익을 자동매매 수량 비율로 배분합니다.")
        st.download_button("Excel 내려받기", report_xlsx(summary, strategy, reasons, fills),
                           "자동매매_전체_체결_분석.xlsx",
                           mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", on_click="ignore")
        money = {"실현손익(원)": st.column_config.NumberColumn(format="%+,.0f")}
        tabs = st.tabs(["전략별", "매도 사유별", "전체 체결"])
        tabs[0].dataframe(strategy, hide_index=True, column_config=money)
        tabs[1].dataframe(reasons, hide_index=True, column_config=money)
        tabs[2].dataframe(fills, hide_index=True, column_config={
            "자동매매 실현손익(원)": st.column_config.NumberColumn(format="%+,.0f"),
            "전체 주문 실현손익(원)": st.column_config.NumberColumn(format="%+,.0f"),
        })


@st.fragment(run_every="30s")
def render_auto_scan(client, enabled):
    try:
        status = client.rows("paper_auto_status")
        lots = client.rows("paper_auto_lots", params={"closed": "is.null", "order": "bought.desc",
                           "select": f"symbol,strategy,entry,qty,bought,lo,hi,extended,target,rebound_half_r,{AUTO_BUY_ORDER}"})
    except AccountError as exc:
        st.warning(str(exc))
        return
    now = pd.Timestamp.now(tz="UTC")
    calendar = get_calendar("XNYS")
    market_open = calendar.is_open_on_minute(now.floor("min"))
    session = calendar.minute_to_session(now.floor("min"), direction="previous")
    row = status[0] if status else {}
    connected = bool(row) and now-pd.Timestamp(row["updated"]) <= pd.Timedelta(minutes=2)
    scan_at = pd.Timestamp(row["scan_at"]) if row.get("scan_at") else None
    scan_current = scan_at is not None and now-scan_at <= pd.Timedelta(minutes=3)
    st.subheader("감시 종목")
    if not connected:
        st.warning("감시 프로세스 연결을 확인할 수 없습니다.")
    elif not market_open:
        st.caption("정규장 대기 중")
    elif not scan_current:
        st.caption("이번 정규장의 최신 전체 스캔 대기 중")
    if not enabled:
        st.caption("신규 진입 중지 · 전략 보유분의 매도 감시는 계속됩니다.")
    if scan_at is not None:
        st.caption(f"최근 스캔 {_auto_kst(scan_at)} KST · 최신 시세 {row['fresh']}/{row['universe']}종목 · "
                   f"현재 조건 충족 {row['candidates']}종목 · {row['elapsed']}초")
    snapshots = row.get("candidate_rows") or []
    st.caption("하단 D 반복 지지선은 20~120거래일 · 폭 15% 이하 · 양쪽 2회 터치 · 평균 거래대금 125만 달러 이상. 지지선 위 0.5% 반등이 2분 연속 확인되면 매수를 검토함.")
    st.caption("나스닥 D 신규 매수는 지지선 −1.5% 손절 · +1R 전량 익절. 기존 보유분은 매수 당시 기준 적용.")
    if snapshots:
        price_column = st.column_config.NumberColumn(format="$%.2f")
        st.dataframe([_auto_watch_row(snapshot, now, connected and market_open and scan_current, enabled)
                      for snapshot in snapshots], hide_index=True, column_config={
                          label: price_column for label in ("관측가", "고정 하단", "고정 상단", "상단 매수 기준",
                                                           "반등 기준선", "하단 전략 상단", "반등 확인선")
                      })
    else:
        st.info("최근 스캔에서 등록된 감시 후보가 없습니다." if scan_at is not None
                else "첫 전체 스캔이 끝나면 감시 후보가 표시됩니다.")

    st.subheader("자동매매 보유 현황")
    if lots:
        quotes = {item.get("symbol") or f"{item.get('code')}.O": item for item in snapshots}
        st.caption("수익률은 달러 주가 기준이며, 거래일은 매수일을 포함합니다.")
        holdings = [_auto_lot_row(lot, quotes.get(lot["symbol"], {}), calendar, session, now)
                    for lot in lots]
        cost, value = st.columns(2)
        cost.metric("보유 매수금액 합계", f"${sum(row['매수금액'] for row in holdings):,.2f}")
        marked = [row["평가금액"] for row in holdings if row["평가금액"] is not None]
        value.metric("보유 평가금액 합계", f"${sum(marked):,.2f}" if len(marked) == len(holdings) else "시세 확인 중")
        st.dataframe(holdings, hide_index=True, column_config={
                          "매수금액": st.column_config.NumberColumn(format="$%.2f"),
                          "평가금액": st.column_config.NumberColumn(format="$%.2f"),
                          "매수가": st.column_config.NumberColumn(format="$%.2f"),
                          "관측가": st.column_config.NumberColumn(format="$%.2f"),
                          "수익률(%)": st.column_config.NumberColumn(format="%+.2f%%"),
                      })
    else:
        st.info("자동매매 보유 종목이 없습니다.")

    st.subheader("최근 자동매매 체결")
    try:
        fills = _auto_fills(client)
    except AccountError:
        st.warning("자동매매 체결 내역을 불러오지 못했습니다. 다음 갱신 때 다시 확인합니다.")
        return
    if fills:
        st.dataframe(fills, hide_index=True, column_config={
            "체결가": st.column_config.NumberColumn(format="$%.2f"),
            "체결금액": st.column_config.NumberColumn(format="$%.2f"),
            "실현손익(원)": st.column_config.NumberColumn(format="%,.0f"),
        })
    else:
        st.info("자동매매 체결 내역이 없습니다.")


def _auto_kst(value):
    return pd.Timestamp(value).tz_convert("Asia/Seoul").strftime("%Y-%m-%d %H:%M:%S") if value else "—"


def _auto_watch_row(snapshot, now, scanning, enabled):
    price, low, high = snapshot.get("price"), snapshot["lower"], snapshot["upper"]
    observed = snapshot.get("observed_at")
    upper = float(Decimal(str(high)) * Decimal("1.02")) if snapshot["upper_ready"] else None
    support = snapshot.get("rebound_low")
    rebound = float(Decimal(str(support)) * LOWER_CONFIRMATION) if support is not None and snapshot["lower_ready"] else None
    if not scanning:
        state = "최근 스캔 참고"
    elif not enabled:
        state = "신규 진입 중지"
    elif not observed or now-pd.Timestamp(observed) > pd.Timedelta(seconds=180):
        state = "최신 시세 대기"
    elif upper is None and rebound is None:
        state = "진입 조건 미충족"
    else:
        state = "진입 교차 감시"
    return {"종목": f"{snapshot.get('name') or snapshot['code']} ({snapshot['code']})",
            "박스": "최근 스캔 충족" if snapshot.get("candidate", True) else "등록 후 추적 중",
            "관측가": price, "고정 하단": low, "고정 상단": high, "상단 매수 기준": upper,
            "상단 기준까지(%)": round((upper / price - 1) * 100, 2) if upper and price else None,
            "반등 기준선": support, "하단 전략 상단": snapshot.get("rebound_upper"), "반등 확인선": rebound,
            "상태": state, "관측 시각(KST)": _auto_kst(observed)}


def _auto_lot_row(lot, quote, calendar, session, now):
    price = quote.get("price")
    observed = quote.get("observed_at")
    price = price if observed and now-pd.Timestamp(observed) <= pd.Timedelta(seconds=180) else None
    price_basis = _auto_kst(observed) + " KST" if price is not None else "시세 확인 대기"
    if price is None:
        try:
            market_quote = quote_for("us", lot["symbol"]) if calendar.is_open_on_minute(now.floor("min")) else {}
            if market_quote.get("eligible"):
                price = float(market_quote["price"])
                price_basis = _auto_kst(market_quote["observed_at"]) + " KST"
            else:
                close = reference_quote("us", lot["symbol"], str(session.date()))
                price = float(close["price"])
                price_basis = f"{close['date']} 확정 종가"
        except (ValueError, requests.RequestException, KeyError, ArithmeticError):
            pass
    entry = float(lot["entry"])
    sessions = len(calendar.sessions_in_range(lot["bought"], session))
    if lot["strategy"] == "상단 돌파":
        threshold = f"${float(lot['hi']):,.2f} 박스 재진입 · +10% 익절"
        floor = min(3.0, float(lot["target"]))
        threshold += f" · +{floor:g}% 아래 또는 거래량 유지 실패" if lot["extended"] else f" · +{lot['target']}%에서 거래량 확인"
    elif lot["strategy"] == "하단 반등" and lot.get("rebound_half_r") is not None:
        stop, half_r, take_profit = rebound_levels(lot)
        threshold = f"${take_profit:,.2f} +1R 익절 · ${stop:,.2f} 손절"
        if not lot["rebound_half_r"]:
            threshold += f" · 3거래일 내 ${half_r:,.2f} 미도달 시 다음 정규장 청산"
    else:
        threshold = f"${float(lot['hi']):,.2f} 상단 도달"
        if lot["strategy"] == "하단 반등":
            threshold += f" · ${float(lot['lo']) * .99:,.2f} 손절"
    return {"종목": quote.get("name") or lot["symbol"].split(".")[0], "매수 전략": lot["strategy"],
            "수량": lot["qty"], "매수가": entry, "매수금액": entry * lot["qty"],
            "관측가": price, "평가금액": price * lot["qty"] if price is not None else None, "가격 기준": price_basis,
            "수익률(%)": (price / entry - 1) * 100 if price else None,
            "보유 거래일": sessions, "매도 조건": threshold + " · 20거래일 만기"}


def _auto_fills(client):
    fills = []
    for side, fk in (("buy", "id"), ("sell", "closed")):
        rows = client.rows("paper_orders", params={
            "select": "name,code,quantity,price,realized_pnl,quote_fetched_at,message,"
                      f"lot:paper_auto_lots!paper_auto_lots_{fk}_fkey!inner(strategy)",
            "status": "eq.filled", "side": f"eq.{side}", "order": "quote_fetched_at.desc,id.desc", "limit": "20",
        })
        for order in rows:
            lot = order["lot"]
            strategy = " · ".join(dict.fromkeys(item["strategy"] for item in (lot if isinstance(lot, list) else [lot])))
            fills.append({"시각(KST)": _auto_kst(order["quote_fetched_at"]), "종목": f"{order['name']} ({order['code']})",
                          "구분": "매수" if side == "buy" else "매도", "전략": strategy, "수량": order["quantity"],
                          "체결가": float(order["price"]), "체결금액": float(order["price"]) * order["quantity"], "사유": order["message"],
                          "실현손익(원)": round(float(order["realized_pnl"])) if order["realized_pnl"] is not None else None})
    return sorted(fills, key=lambda fill: fill["시각(KST)"], reverse=True)[:20]
