"""검색 화면에서 계정별 조건 저장·불러오기. 자동 스캔을 실행하지 않음."""
import json
import streamlit as st

import search_presets as presets
from paper_client import AccountClient, AccountError, configuration


def read_document(client):
    rows = client.rows("paper_preferences")
    document = rows[0].get("settings", {}) if rows else {}
    return document if isinstance(document, dict) else {}


def write_document(client, user_id, document):
    if len(json.dumps(document, ensure_ascii=False).encode("utf-8")) > 16000:
        raise ValueError("계정 설정 저장 용량이 부족합니다. 기존 이름을 덮어쓰거나 조건 이름을 줄이세요.")
    client.save_settings(user_id, document)
    # Failed writes must leave the local copy and selected condition unchanged.
    st.session_state["paper_condition_document"] = document


def save_current(client, user_id, settings):
    write_document(client, user_id, presets.merge_current(read_document(client), settings))


def render():
    import account_ui
    auth = st.session_state.get("paper_auth")
    if not auth:
        st.caption("로그인하면 검색조건을 이름별로 저장하고 다음 접속에서 불러올 수 있습니다.")
        st.button("검색조건 저장 · 로그인", key="preset_login", on_click=account_ui.enter_account)
        return
    client = AccountClient(configuration(), auth)
    try:
        if "paper_condition_document" not in st.session_state:
            st.session_state["paper_condition_document"] = read_document(client)
        book = presets.library(st.session_state["paper_condition_document"])
        default = next((x["name"] for x in book["items"] if x["id"] == book["default_id"]), None)
        if default:
            st.caption(f"접속 시 기본 조건: {default}")
        feedback = st.session_state.pop("paper_condition_feedback", None)
        if feedback:
            st.success(feedback)
        with st.popover("내 조건 저장", use_container_width=True):
            st.caption("현재 검색조건·차트 표시 기간·이평선을 계정에 저장합니다. 최대 10개입니다.")
            with st.form("preset_save_form"):
                name = st.text_input("조건 이름", max_chars=40, placeholder="예: 국내 하단후보")
                overwrite = st.checkbox("같은 이름이 있으면 덮어쓰기")
                make_default = st.checkbox("다음 접속 시 기본 조건으로 사용")
                save = st.form_submit_button("현재 조건 저장")
            if save:
                document = presets.save_named(read_document(client), name, account_ui.saved_settings(),
                    overwrite=overwrite, make_default=make_default)
                write_document(client, auth["user"]["id"], document)
                st.session_state["paper_condition_feedback"] = f"‘{name.strip()}’ 조건을 저장했습니다."
                st.rerun()
        with st.popover("저장한 조건 불러오기", use_container_width=True):
            if not book["items"]:
                st.caption("저장한 이름별 조건이 없습니다. ‘내 조건 저장’으로 먼저 저장하세요.")
            else:
                names = {x["id"]: x["name"] for x in book["items"]}
                selected = st.selectbox("저장한 조건", list(names), format_func=names.get, key="paper_condition_choice")
                item = next(x for x in book["items"] if x["id"] == selected)
                values = item["settings"]
                region = "미국" if values.get("scan_region") == "us" else "국내"
                st.caption(f"{region} · 최소 {values.get('scan_min_days', 10)}거래일 · 박스 폭 {values.get('scan_max_width', 10)}% 이하")
                st.caption("불러오기는 조건만 변경합니다. 결과를 갱신하려면 ‘스캔하기’를 누르세요.")
                if st.button("선택 조건 불러오기", key="preset_apply"):
                    st.session_state["paper_apply_condition"] = item["settings"]
                    st.session_state["paper_condition_feedback"] = f"‘{item['name']}’ 적용 완료 · 스캔하기를 눌러 결과를 갱신하세요."
                    st.rerun()
                if st.button("선택 조건을 기본으로", key="preset_default"):
                    write_document(client, auth["user"]["id"], presets.set_default(read_document(client), selected))
                    st.session_state["paper_condition_feedback"] = "다음 접속 시 사용할 기본 조건을 저장했습니다."
                    st.rerun()
                if book["default_id"] and st.button("기본 지정 해제", key="preset_clear_default"):
                    write_document(client, auth["user"]["id"], presets.set_default(read_document(client), None))
                    st.session_state["paper_condition_feedback"] = "기본 지정을 해제했습니다. 기존 단일 저장 설정을 사용합니다."
                    st.rerun()
    except (AccountError, ValueError) as exc:
        st.error(str(exc))
