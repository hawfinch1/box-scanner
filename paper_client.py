"""Supabase 인증과 계좌 API. 인증 토큰은 각 Streamlit 세션에서만 보관한다."""
import os
import time

import requests
import streamlit as st


class AccountError(Exception):
    def __init__(self, message, *, status=None, code=None):
        super().__init__(message)
        self.status = status
        self.code = code


class AuthRefreshPending(AccountError):
    pass


def configuration():
    try:
        values = dict(st.secrets.get("paper_trading", {}))
    except (FileNotFoundError, KeyError):
        values = {}
    for field, env in (("url", "SUPABASE_URL"), ("anon_key", "SUPABASE_ANON_KEY"),
                       ("service_role_key", "SUPABASE_SERVICE_ROLE_KEY")):
        modern = "publishable_key" if field == "anon_key" else "secret_key" if field == "service_role_key" else field
        modern_env = "SUPABASE_PUBLISHABLE_KEY" if field == "anon_key" else "SUPABASE_SECRET_KEY" if field == "service_role_key" else env
        values[field] = os.environ.get(modern_env) or os.environ.get(env) or values.get(modern) or values.get(field, "")
    return values


class AccountClient:
    def __init__(self, config, auth=None):
        self.url = config["url"].rstrip("/")
        self.key = config["anon_key"]
        self.service_key = config.get("service_role_key", "")
        self.auth = auth
        if not self.url.startswith("https://") or not self.key:
            raise AccountError("Supabase 접속 설정이 필요합니다.")

    def request(self, method, path, *, data=None, params=None, token=None, service=False, prefer="return=representation"):
        key = self.service_key if service else self.key
        if not key:
            raise AccountError("서버 체결 키 설정이 필요합니다.")
        headers = {"apikey": key, "Prefer": prefer}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        elif not key.startswith("sb_"):
            headers["Authorization"] = f"Bearer {key}"
        try:
            response = requests.request(method, self.url + path, headers=headers, json=data,
                                        params=params, timeout=(5, 20))
        except requests.RequestException as exc:
            raise AccountError("서버 응답을 확인하지 못했습니다. 같은 요청으로 다시 시도하세요.") from exc
        try:
            result = response.json() if response.content else None
        except ValueError as exc:
            raise AccountError("계좌 서버 응답 형식을 확인할 수 없습니다.") from exc
        if response.status_code >= 400:
            error = result if isinstance(result, dict) else {}
            messages = {"invalid_credentials": "이메일과 비밀번호를 확인하세요.",
                        "email_not_confirmed": "이메일 인증을 완료한 뒤 로그인하세요.",
                        "refresh_token_not_found": "로그인 기한이 끝났습니다. 다시 로그인하세요."}
            message = messages.get(error.get("error_code")) or error.get("msg") or error.get("message") or "요청을 처리하지 못했습니다."
            raise AccountError(str(message)[:250], status=response.status_code, code=error.get('error_code') or error.get('code'))
        return result

    def login(self, email, password):
        auth = self.request("POST", "/auth/v1/token", params={"grant_type": "password"},
                            data={"email": email, "password": password})
        auth["expires_at"] = time.time() + auth["expires_in"]
        self.auth = auth
        return auth

    def signup(self, email, password):
        return self.request("POST", "/auth/v1/signup", data={"email": email, "password": password})

    def token(self):
        if not self.auth:
            raise AccountError("로그인이 필요합니다.")
        if self.auth.get('_browser_managed'):
            if self.auth.get('expires_at', 0) <= time.time()+5:
                raise AuthRefreshPending('로그인 인증을 자동 갱신 중입니다. 잠시 후 다시 시도하세요.')
            return self.auth['access_token']
        if self.auth.get("expires_at", 0) < time.time() + 60:
            refreshed = self.request("POST", "/auth/v1/token", params={"grant_type": "refresh_token"},
                                     data={"refresh_token": self.auth["refresh_token"]})
            refreshed["expires_at"] = time.time() + refreshed["expires_in"]
            self.auth.update(refreshed)
        return self.auth["access_token"]

    def user(self):
        return self.request("GET", "/auth/v1/user", token=self.token())

    def rpc(self, function, data=None, *, service=False):
        return self.request("POST", "/rest/v1/rpc/" + function, data=data or {},
                            token=None if service else self.token(), service=service)

    def rows(self, table, *, params=None, service=False):
        query = dict(params or {})
        result = []
        while True:
            page = self.request("GET", "/rest/v1/" + table, params=query,
                                token=None if service else self.token(), service=service)
            if not isinstance(page, list):
                raise AccountError("계좌 목록 응답을 확인할 수 없습니다.")
            result.extend(page)
            if "limit" in query or len(page) < 1000:
                return result
            query["offset"] = len(result)

    def save_settings(self, user_id, settings):
        return self.request("POST", "/rest/v1/paper_preferences", params={"on_conflict": "user_id"},
                            data={"user_id": user_id, "settings": settings}, token=self.token(),
                            prefer="resolution=merge-duplicates,return=representation")

    def favorite(self, user_id, region, symbol, code, name):
        # 같은 종목을 반복 추가해도 하나의 행으로 유지한다.
        return self.request("POST", "/rest/v1/paper_watchlist", token=self.token(),
                            params={"on_conflict": "user_id,region,symbol"},
                            prefer="resolution=ignore-duplicates,return=representation",
                            data={"user_id": user_id, "region": region, "symbol": symbol, "code": code, "name": name})
