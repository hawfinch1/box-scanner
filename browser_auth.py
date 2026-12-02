"""브라우저 기억 로그인 연결. 서버 키·비밀번호는 컴포넌트에 전달하지 않음."""
import hashlib
import time
import uuid
from pathlib import Path

import streamlit as st
import streamlit.components.v2 as components

from paper_client import AccountClient, AccountError, AuthRefreshPending, configuration


@st.cache_resource
def _component():
    return components.component('box_scanner_remember_login_v1',
        js=(Path(__file__).parent/'ui'/'auth_bridge.bundle.js').read_text(encoding='utf-8'))


def queue_login(auth, remember):
    st.session_state['browser_auth_command'] = {
        'id': str(uuid.uuid4()), 'action': 'seed', 'remember': bool(remember),
        'session': {key: auth[key] for key in ('access_token', 'refresh_token')}}


def queue_logout():
    st.session_state['browser_auth_command'] = {'id': str(uuid.uuid4()), 'action': 'logout'}


def logout_pending():
    return st.session_state.get('browser_auth_command', {}).get('action') == 'logout'


def clear_account_state():
    # Remove the previous user's saved UI state before accepting a different user.
    for key in list(st.session_state):
        if key.startswith('paper_') or key in ('pending_favorite', 'favorite_feedback'):
            st.session_state.pop(key, None)


def process_event(event, config):
    if not isinstance(event, dict) or not event.get('id'):
        return False
    if event['id'] == st.session_state.get('browser_auth_event_id'):
        return False
    command = st.session_state.get('browser_auth_command')
    if command and event.get('command_id') != command['id']:
        return False  # A delayed initial-session event must not undo a new login/logout.
    status = event.get('status')
    if status == 'error':
        st.session_state['browser_auth_notice'] = event.get('message', '로그인 유지 연결 확인 필요')
        return False
    if status == 'signed_out':
        clear_account_state()
    elif status == 'signed_in':
        raw = event.get('session') or {}
        if (not all(isinstance(raw.get(k), str) and 0 < len(raw[k]) < 20000
                    for k in ('access_token', 'refresh_token'))
                or type(raw.get('expires_at')) not in (int, float)
                or not time.time()-60 < raw['expires_at'] < time.time()+86400*2):
            raise AccountError('브라우저 인증 정보를 확인할 수 없습니다.')
        auth = {k: raw[k] for k in ('access_token', 'refresh_token', 'expires_at')}
        auth['_browser_managed'] = True
        client = AccountClient(config, auth)
        user = client.user()  # Never trust the browser's user ID/email or decoded JWT alone.
        auth['user'] = user
        previous = (st.session_state.get('paper_auth') or {}).get('user', {}).get('id')
        if previous != user['id']:
            preferences = client.rows('paper_preferences')
            # Login already stored the pending favorite. Initial restore has none.
            clear_account_state()
            st.session_state['paper_restore_settings'] = preferences[0]['settings'] if preferences else {}
        st.session_state['paper_auth'] = auth
        st.session_state['browser_auth_remembered'] = bool(event.get('remembered'))
        if event.get('storage_blocked'):
            st.session_state['browser_auth_notice'] = '브라우저 저장이 차단돼 현재 접속에서만 로그인됩니다.'
    else:
        return False
    st.session_state['browser_auth_event_id'] = event['id']
    st.session_state.pop('browser_auth_command', None)
    if status != 'signed_in' or not event.get('storage_blocked'):
        st.session_state.pop('browser_auth_notice', None)
    return True


def sync():
    config = configuration()
    if not config.get('url') or not config.get('anon_key'):
        return
    scope = hashlib.sha256(config['url'].encode()).hexdigest()[:16]
    connection = st.session_state.setdefault('browser_auth_connection', str(uuid.uuid4()))
    event = _component()(key='browser_auth_bridge', height=0,
        data={'url': config['url'], 'public_key': config['anon_key'],
              'connection_id': connection,
              'storage_key': 'box-scanner-auth-'+scope,
              'command': st.session_state.get('browser_auth_command')},
        default={'event': None}, on_event_change=lambda: None).event
    try:
        process_event(event, config)
    except AuthRefreshPending:
        pass  # Browser SDK owns refresh and will deliver the updated tokens.
    except AccountError as exc:
        if exc.status in (401, 403):
            clear_account_state()
            queue_logout()
            st.session_state['auth_notice'] = '로그인 인증이 만료되거나 취소됐습니다. 다시 로그인하세요.'
            st.rerun()
        else:
            st.caption('로그인 복원 확인 대기 · 서버 연결이 회복되면 다시 시도하세요.')
    notice = st.session_state.get('browser_auth_notice')
    if notice:
        st.caption(notice)
        if st.session_state.get('browser_auth_command') and st.button('로그인 유지 다시 연결'):
            command = dict(st.session_state['browser_auth_command'])
            command['id'] = str(uuid.uuid4())
            st.session_state['browser_auth_command'] = command
            st.rerun()
