"""돌파 후 움직임 조회 화면."""
import streamlit as st

from breakout_returns import breakout_returns, return_summary, RETURN_RULE


def render(cases, histories, as_of, label, key):
    with st.expander("돌파 후 5·10·20봉 움직임", expanded=True):
        st.caption(f"{label} · 돌파 다음 관측 봉의 시가를 1일째로 하여 5·10·20번째 관측 봉 종가를 비교합니다.")
        a, b, c, d = st.columns(4)
        buy = a.number_input("매수 수수료(%)", 0.0, 10.0, 0.0, .01, key=f"{key}_buyfee")
        sell = b.number_input("매도 수수료(%)", 0.0, 10.0, 0.0, .01, key=f"{key}_sellfee")
        tax = c.number_input("매도 세금(%)", 0.0, 10.0, 0.0, .01, key=f"{key}_tax")
        slip = d.number_input("편도 슬리피지(%)", 0.0, 10.0, 0.0, .01, key=f"{key}_slip",
                              help="매수는 가격을 높이고 매도는 가격을 낮춰 체결 차이를 반영합니다.")
        result = breakout_returns(cases, histories, as_of, buy_fee=buy, sell_fee=sell,
                                  sell_tax=tax, slippage=slip)
        if result.empty:
            st.info("돌파가 종료된 과거 사례가 없습니다.")
            return
        st.caption("비용 미반영" if not any((buy, sell, tax, slip)) else "위 입력 비용을 적용한 모의 계산")
        st.caption("상방은 비용후 매수 수익률, 하방은 이후 주가 등락률(비용전)을 요약합니다. "
                   "표의 관측 비중은 과거 표본 요약입니다. 최대 상승·하락은 일봉 고저가 범위입니다.")
        st.dataframe(return_summary(result), hide_index=True)
        with st.expander("사례별 가격 움직임"):
            st.dataframe(result, hide_index=True)
        st.download_button("움직임 CSV", result.to_csv(index=False).encode("utf-8-sig"),
                           file_name="돌파후움직임.csv", mime="text/csv", key=f"{key}_returncsv")
        st.caption(f"규칙 {RETURN_RULE} · 분할 반영·배당 미반영 시세. 거래정지·누락일은 관측 봉수에서 빠집니다.")
