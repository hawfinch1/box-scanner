"""Update the public rebound comparison after the daily archive jobs."""
import base64
import json
import logging

import requests

from minute_forward import atomic_json, completed, report
from minute_publish import BRANCH, credential, URL
from minute_rebound_matrix import advance_matrix, study
from minute_store import ROOT
from minute_five import study as archive_study


def results(market, study=study):
    root, start, cases, _ = study(market)
    folders = completed(root)
    data = report(root, cases=cases)
    if not data:
        return None
    latest = data["거래일별 자산"].iloc[-1]
    performance = data["누적 성과"]
    rows = performance.astype(object).where(performance.notna(), None).to_dict("records")
    trades = data["체결"]
    for row in rows:
        sales = trades.loc[trades["조건"].eq(row["조건"]), "pnl"].dropna() if "pnl" in trades else []
        row["체결"] = row["매수"] + row["매도"]
        row["최대 수익 체결 제외 실현손익(원)"] = (
            round(sales.sum() - max(0, sales.max())) if len(sales) else None
        )
    return {
        "market": market, "start": start, "through": folders[-1].name,
        "sessions": len(folders), "requested": int(latest["대상 종목"]),
        "covered": int(latest["분봉 확보"]), "rows": rows,
    }


def publish():
    body = {"version": 1, "groups": [g for market in ("국내", "나스닥") if (g := results(market))]}
    publish_matrix(body, "rebound", "Refresh rebound entry and exit comparison")


def publish_matrix(body, kind, message):
    atomic_json(ROOT / f"{kind}-matrix-public.json", body)
    content = json.dumps(body, ensure_ascii=False, allow_nan=False, indent=2)
    url = URL.rsplit("/", 1)[0] + f"/strategy_{kind}_matrix.json"
    with requests.Session() as client:
        client.headers.update({"Authorization": f"Bearer {credential()}", "Accept": "application/vnd.github+json"})
        old = client.get(url, params={"ref": BRANCH}, timeout=15)
        payload = {"branch": BRANCH, "message": message,
                   "content": base64.b64encode(content.encode("utf8")).decode("ascii")}
        if old.status_code != 404:
            old.raise_for_status()
            previous = old.json()
            old_text = base64.b64decode(previous["content"]).decode("utf8")
            if old_text == content:
                return
            current = {row["market"]: row["through"] for row in body["groups"]}
            if any(current.get(row["market"], "") < row["through"] for row in json.loads(old_text)["groups"]):
                raise ValueError("기존 공개 집계보다 오래된 결과")
            payload["sha"] = previous["sha"]
        client.put(url, json=payload, timeout=25).raise_for_status()


def run():
    failures = []
    for market, since in (("국내", "2026-12-15"), ("나스닥", "2026-11-18")):
        archive, _, _ = archive_study(market, since)
        folders = completed(archive)
        if folders:
            try:
                advance_matrix(market, folders[-1].name)
            except Exception as exc:
                failures.append(exc)
                logging.exception("%s 하단 조합 비교 실패", market)
    publish()
    if failures:
        raise RuntimeError("하단 조합 비교 실패") from failures[0]


if __name__ == "__main__":
    logging.basicConfig(filename=ROOT / "rebound-matrix-schedule.log", encoding="utf8", level=logging.INFO)
    run()
