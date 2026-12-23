"""Publish only the public aggregate comparison; run after the archive."""

import base64
import json
import os
import subprocess

import requests

from minute_forward import (
    CASES,
    PORTFOLIO_CASES,
    PORTFOLIO_START,
    REBOUND_CASES,
    REBOUND_START,
    START,
    checkpoint_root,
    portfolio_root,
    rebound_root,
    report,
)

REPO = "hawfinch1/box-scanner"
BRANCH = "strategy-research-data"
URL = f"https://api.github.com/repos/{REPO}/contents/strategy_research_daily.json"
COLUMNS = (
    "조건",
    "총수익률(%)",
    "매수",
    "매도",
    "실현손익(원)",
    "평가손익(원)",
    "MDD(%)",
    "미청산",
)


def group(title, start, root, cases):
    results = report(root, cases=cases)
    result = {"title": title, "start": start, "through": None, "rows": []}
    if not results:
        return result
    daily = results["거래일별 자산"].sort_values("day")
    last = daily.iloc[-1]
    result.update(
        through=str(last["day"]),
        requested=int(last["대상 종목"]),
        covered=int(last["분봉 확보"]),
        rows=results["누적 성과"].loc[:, list(COLUMNS)].to_dict("records"),
    )
    return result


def five_group(market, since=None):
    from minute_five import study, START
    from minute_forward import completed, load_json
    root, cases, _ = study(market, since or START)
    label = market + (" 장기 비교" if since else "")
    data = group(f"{label} 6개 전략 비교", since or START, root, cases)
    data.update(market=label, kind="five", sessions=len(completed(root)))
    if data["rows"]:
        days = [load_json(folder / "coverage.json") for folder in completed(root)]
        eligible = sum(d["G준비"] for d in days)
        passed, missed, missing = (sum(d[k] for d in days) for k in ("통과","미달","부족"))
        trend = sum(d["F시장"] for d in days)
        data["note"] = (
            f"F 시장 통과 {trend}/{len(days)}일 · G 선행 20일 확보 기간 {eligible}/{len(days)}일 · "
            f"상단 신호 중 거래량 통과 {passed}건, 미달 {missed}건, 자료 부족 {missing}건"
        )
        if not eligible or not (passed+missed):
            data["note"] += " · G는 하단 반등만 반영됨. 상단 거래량 효과는 평가 보류"
        for row in data["rows"]:
            row["체결"] = row["매수"] + row["매도"]
    return data


def public_body():
    from minute_boundaries import MARKETS, study
    from minute_kr_schedule import KR_CRITERIA_CASES, START_KR, criteria_root

    return {
        "version": 1,
        "groups": [
            group("상단 재확인", START, checkpoint_root(), CASES),
            group("하단 반등 매도", REBOUND_START, rebound_root(), REBOUND_CASES),
            group("전략 병행", PORTFOLIO_START, portfolio_root(), PORTFOLIO_CASES),
            {
                **group("국내 진입 조건", START_KR, criteria_root(), KR_CRITERIA_CASES),
                "market": "국내",
            },
            *[boundary_group(market, study(market)) for market in MARKETS],
            *[five_group(market) for market in reversed(MARKETS)],
            five_group("나스닥", "2026-11-18"),
        ],
    }


def boundary_group(market, specification):
    title, options = specification
    return {**group(title, options["start"], options["root"], options["cases"]),
            "market": market, "kind": "box-boundaries"}


def credential():
    proc = subprocess.run(
        ["git", "credential", "fill"],
        input=f"protocol=https\nhost=github.com\npath={REPO}.git\n\n",
        capture_output=True,
        text=True,
        timeout=15,
        env=dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never"),
        check=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    fields = dict(
        line.split("=", 1) for line in proc.stdout.splitlines() if "=" in line
    )
    return fields["password"]


def publish():
    from minute_forward import atomic_json
    from minute_store import ROOT
    public = public_body()
    atomic_json(ROOT / "five-public.json", [g for g in public["groups"] if g.get("kind") == "five"])
    body = json.dumps(public, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
    headers = {
        "Authorization": f"Bearer {credential()}",
        "Accept": "application/vnd.github+json",
    }
    with requests.Session() as client:
        client.headers.update(headers)
        old = client.get(URL, params={"ref": BRANCH}, timeout=15)
        if old.status_code != 404:
            old.raise_for_status()
        payload = {
            "branch": BRANCH,
            "message": "Refresh daily strategy research totals",
            "content": base64.b64encode(body.encode("utf8")).decode("ascii"),
        }
        if old.ok:
            previous = old.json()
            previous_body = base64.b64decode(previous["content"]).decode("utf8")
            if previous_body == body:
                return False
            old_groups = {
                r["title"]: r.get("through")
                for r in json.loads(previous_body)["groups"]
            }
            for row in public["groups"]:
                if (old_groups.get(row["title"]) or "") > (row.get("through") or ""):
                    raise ValueError("기존 공개 결과보다 오래된 내용은 덮어쓰지 않음")
            payload["sha"] = previous["sha"]
        response = client.put(URL, json=payload, timeout=20)
        response.raise_for_status()
        return True


if __name__ == "__main__":
    print("공개 집계 갱신" if publish() else "공개 집계 동일")
