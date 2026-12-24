"""Account page for the independently funded Korean paper scanner."""

import pandas as pd
import streamlit as st

from paper_client import AccountError

TABLE = "paper_kr_auto_"


def show_time(value):
    if not value:
        return "—"
    return pd.Timestamp(value).tz_convert("Asia/Seoul").strftime("%m-%d %H:%M:%S")


def won(value):
    return f"{value:,.0f}원"


def render(client):
    st.subheader("국내 자동매매 · 코스피·코스닥")
    st.caption("국내 전용 원화 모의계좌 · 최초 1,000만원 · 1회 최대 50만원 · 현금 15% 유지")
    st.caption("정규장 1분 간격 스캔 · 최신 관측 시세로 모의 체결 · 비용 0 가정")
    try:
        account = client.rpc(TABLE + "settings", {"p_enabled": None, "p_target": None})
    except AccountError as exc:
        if exc.code == "PGRST202" or exc.status == 404:
            st.warning("국내 자동매매 데이터베이스 연결을 준비 중임.")
            return
        raise
    status = next(iter(client.rows(TABLE + "status")), None)
    lots = client.rows(TABLE + "lots", params={"closed": "is.null", "order": "bought.desc,id"})
    fills = client.rows(TABLE + "fills", params={"order": "placed_at.desc,id.desc", "select": "*,paper_kr_auto_lots(name)"})
    marks = (status or {}).get("marks", {})
    known = [(lot, marks.get(lot["symbol"])) for lot in lots]
    missing = sum(mark is None for _, mark in known)
    realized = sum(float(row["realized_pnl"]) for row in fills if row["realized_pnl"] is not None)
    unrealized = sum((mark["price"] - lot["entry"]) * lot["qty"] for lot,mark in known if mark is not None)
    cash, result, valuation = st.columns(3)
    cash.metric("현금", won(account["cash_krw"]))
    result.metric("실현손익", won(realized))
    valuation.metric("평가손익", "시세 확인 중" if missing else won(unrealized))

    healthy = bool(status and pd.Timestamp.now(tz="UTC") - pd.Timestamp(status["checked_at"]) < pd.Timedelta(minutes=3))
    if not healthy:
        st.warning("국내 작업기 연결을 기다리는 중임. 신규 진입을 시작하려면 작업기 상태 확인이 필요함.")
    elif status["market_open"]:
        st.write("정규장 스캔 중" if status["ready"] else "정규장 시세 수집 중")
    else:
        st.write("국내 정규장 대기 중")
    if status:
        st.caption(
            f"작업기 확인 {show_time(status['checked_at'])} KST · 최근 스캔 "
            f"대상 {status['requested']:,} · 최신 시세 {status['fresh']:,} · "
            f"분석 {status['analyzed']:,} · {status['elapsed']:.1f}초"
        )

    enabled = account["enabled"]
    st.write("신규 진입 활성" if enabled else "신규 진입 중지")
    targets = [1.5, 2.0, 3.0, 3.5]
    selected = st.radio("상단 돌파 1차 익절률(%)", targets, horizontal=True,
                        index=targets.index(float(account["target"])), key="kr_auto_target")
    toggle, save = st.columns(2)
    new_state = None
    if toggle.button("국내 신규 진입 중지" if enabled else "국내 신규 진입 시작", disabled=not healthy and not enabled):
        new_state = not enabled
    if save.button("국내 익절률 저장", disabled=float(account["target"]) == selected):
        new_state = enabled
    if new_state is not None:
        client.rpc(TABLE + "settings", {"p_enabled": new_state, "p_target": selected})
        st.rerun()
    st.caption("하단 D 반복 지지선 · 최소 20거래일 · 양쪽 2회 터치 · 거래대금 125만 달러 상당 · 0.5% 반등 확인")
    st.caption("신규 진입을 중지하면 기존 국내 자동매매 보유 종목의 매도 감시는 계속됨.")
    if st.button("국내 자동매매 현황 새로고침"):
        st.rerun()

    st.markdown("#### 국내 감시 종목")
    candidates = (status or {}).get("candidates", [])
    if candidates:
        frame = pd.DataFrame(candidates)
        for column in ("하단(원)", "상단(원)", "아래꼬리(원)", "관측가(원)", "반복 지지선(원)", "하단 전략 상단(원)"):
            if column not in frame:
                continue
            frame[column] = frame[column].map(lambda value: won(value) if pd.notna(value) else "—")
        frame["관측 시각"] = frame["관측 시각"].map(show_time)
        st.dataframe(frame, hide_index=True)
    else:
        st.info("최근 스캔에서 표시할 감시 종목이 없음.")
    st.markdown("#### 국내 자동매매 보유 현황")
    if known:
        cost = sum(lot["entry"] * lot["qty"] for lot, _ in known)
        invested, marked = st.columns(2)
        invested.metric("보유 매수금액 합계", won(cost))
        marked.metric("보유 평가금액 합계", "시세 확인 중" if missing else won(cost + unrealized))
        st.dataframe(pd.DataFrame([
            {"종목": f"{lot['name']} ({lot['symbol']})", "전략": lot["strategy"],
             "수량": lot["qty"], "매수가": won(lot["entry"]),
             "매수금액": won(lot["entry"] * lot["qty"]),
             "평가금액": won(mark["price"] * lot["qty"]) if mark else "—",
             "수익률": f"{(mark['price'] / lot['entry'] - 1):+.2%}" if mark else "—",
             "관측가": won(mark["price"]) if mark else "—",
             "관측 시각": show_time(mark["at"]) if mark else "—",
             "평가손익": won((mark["price"]-lot["entry"])*lot["qty"]) if mark else "—"}
            for lot,mark in known
        ]), hide_index=True)
    else:
        st.info("국내 자동매매 보유 종목이 없음.")
    st.markdown("#### 국내 자동매매 체결")
    if fills:
        st.dataframe(pd.DataFrame([
            {"체결 시각(KST)": show_time(row["placed_at"]), "종목": f"{(row.get('paper_kr_auto_lots') or {}).get('name') or row['code']} ({row['code']})",
             "구분": "매수" if row["side"] == "buy" else "매도", "전략": row["strategy"],
             "수량": row["quantity"], "체결가": won(row["price"]), "체결금액": won(row["price"] * row["quantity"]), "사유": row["message"],
             "실현손익": won(row["realized_pnl"]) if row["realized_pnl"] is not None else "—"}
            for row in fills[:100]
        ]), hide_index=True)
    else:
        st.info("국내 자동매매 체결 내역이 없음.")
