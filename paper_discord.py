"""Send owner-scoped paper fills from a separate scheduled process."""

import datetime as dt
import json
import logging
import os
import re
import sqlite3
from contextlib import closing
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

from paper_client import AccountClient, AccountError, configuration

ROOT = Path(os.getenv("BOX_LAB_DIR", "D:/박스권스캐너_시세DB"))
KST = ZoneInfo("Asia/Seoul")
LOOKBACK = dt.timedelta(minutes=5)
LOG = logging.getLogger(__name__)


def fills(client, owner, since):
    client_user = {"user_id": "eq." + owner}
    orders = client.rows("paper_orders", params={
        **client_user, "status": "eq.filled", "placed_at": "gte." + since.isoformat(),
        "select": "id,region,code,name,side,quantity,price,realized_pnl,placed_at,message",
        "order": "placed_at.asc,id.asc",
    }, service=True)
    orders = [o for o in orders if not (o.get("message") or "").startswith("가상 강제")]
    ids = [o["id"] for o in orders]
    related = {}
    for first in range(0, len(ids), 50):
        chunk = ",".join(ids[first:first + 50])
        rows = client.rows("paper_auto_lots", params={
            **client_user, "or": f"(id.in.({chunk}),closed.in.({chunk}))",
            "select": "id,closed,strategy", "order": "id.asc",
        }, service=True)
        for lot in rows:
            for oid in (lot["id"], lot["closed"]):
                related.setdefault(oid, set()).add(lot["strategy"])
    found = [(o, sorted(related[o["id"]])) for o in orders if o["id"] in related]
    try:
        domestic = client.rows("paper_kr_auto_fills", params={
            **client_user, "placed_at": "gte." + since.isoformat(),
            "select": "id,code,side,quantity,price,realized_pnl,placed_at,strategy,message,paper_kr_auto_lots(name,lo,hi)",
            "order": "placed_at.asc,id.asc",
        }, service=True)
    except AccountError as exc:
        if exc.code not in ("PGRST205", "42P01"):
            raise
        domestic = []
    for row in domestic:
        lot = row.get("paper_kr_auto_lots") or {}
        found.append((dict(row, region="kr", name=lot.get("name"),
                           lower=lot.get("lo"), upper=lot.get("hi")), [row["strategy"]]))
    return sorted(found, key=lambda item: (dt.datetime.fromisoformat(item[0]["placed_at"]), item[0]["id"]))


def card(order, strategies):
    buy = order["side"] == "buy"
    action = "매수" if buy else "매도"
    domestic = order["region"] == "kr"
    market = "국내" if domestic else "나스닥"
    value = Decimal(str(order["price"]))
    price = f"{value:,.0f}원" if domestic else f"${value:,.2f}"
    name = (order.get("name") or "").strip()
    title = name if name and name != order["code"] else f"종목명 미등록 ({order['code']})"
    gross = value * int(order["quantity"])
    gross_text = f"{gross:,.0f}원" if domestic else f"${gross:,.2f}"
    fields = [
        {"name": "수량", "value": f"{order['quantity']:,}주", "inline": True},
        {"name": "체결가", "value": price, "inline": True},
        {"name": "체결금액", "value": gross_text, "inline": True},
        {"name": "전략", "value": " / ".join(strategies), "inline": True},
    ]
    reason = order.get("message")
    if reason:
        fields.append({"name": f"{action} 근거", "value": reason[:1024]})
    if domestic and buy and reason and "D 반복 지지선" in reason:
        lower, upper = order.get("lower"), order.get("upper")
        if lower is not None and upper is not None:
            fields.append({"name": "매수 당시 박스", "value":
                           f"반복 지지선 {Decimal(str(lower)):,.0f}원 · 상단 {Decimal(str(upper)):,.0f}원"})
    pnl = order.get("realized_pnl")
    if not buy and pnl is not None:
        fields.append({"name": "실현손익", "value": f"{Decimal(str(pnl)):+,.0f}원"})
    when = dt.datetime.fromisoformat(order["placed_at"]).astimezone(KST)
    return {
        "title": f"{title} · {action} 체결",
        "description": f"{market} 모의 자동매매 · {order['code']}",
        "color": 0xC64A46 if buy else 0x2965B8,
        "fields": fields,
        "footer": {"text": when.strftime("%Y-%m-%d %H:%M:%S KST")},
    }


def deliver(client, url, owner, state, enabled_at, now):
    state.execute("CREATE TABLE IF NOT EXISTS delivery (id TEXT PRIMARY KEY)")
    state.execute("CREATE TABLE IF NOT EXISTS discord_receipts (id TEXT PRIMARY KEY, "
                  "message_id TEXT NOT NULL, channel_id TEXT NOT NULL)")
    state.execute("CREATE TABLE IF NOT EXISTS cursor_state (id INTEGER PRIMARY KEY, start TEXT, checked TEXT)")
    state.execute("INSERT OR IGNORE INTO cursor_state VALUES (1, ?, ?)",
                  (enabled_at.isoformat(), enabled_at.isoformat()))
    state.commit()
    start, checked = map(dt.datetime.fromisoformat,
                         state.execute("SELECT start, checked FROM cursor_state").fetchone())
    for order, strategies in fills(client, owner, max(start, checked - LOOKBACK)):
        oid = order["id"]
        if state.execute("SELECT 1 FROM delivery WHERE id=?", (oid,)).fetchone():
            continue
        response = requests.post(url, params={"wait": "true"}, json={
            "embeds": [card(order, strategies)], "allowed_mentions": {"parse": []},
        }, timeout=(5, 10), allow_redirects=False)
        if response.status_code == 429:
            retry = float(response.json().get("retry_after", 60))
            return max(0, retry)
        if not 200 <= response.status_code < 300:
            LOG.warning("Discord 전송 실패 HTTP %s", response.status_code)
            return 60
        state.execute("INSERT INTO delivery VALUES (?)", (oid,))
        try:
            receipt = response.json()
        except ValueError:
            receipt = {}
        if isinstance(receipt, dict) and receipt.get("id") and receipt.get("channel_id"):
            state.execute("INSERT INTO discord_receipts VALUES (?, ?, ?)",
                          (oid, receipt["id"], receipt["channel_id"]))
        state.commit()
    state.execute("UPDATE cursor_state SET checked=? WHERE id=1", (now.isoformat(),))
    state.commit()
    return None


def run():
    secret = ROOT / "discord-webhook.txt"
    if not secret.exists():
        return
    url = secret.read_text(encoding="utf-8-sig").strip()
    if not url:
        return
    if not re.fullmatch(r"https://discord\.com/api/webhooks/[0-9]+/[A-Za-z0-9_-]+", url):
        LOG.warning("Discord 웹훅 URL 형식 확인 필요")
        return
    owner = json.loads((ROOT / "owner.json").read_text(encoding="utf8"))
    client = AccountClient(configuration())
    if client.url != owner["url"]:
        raise ValueError("계정 프로젝트 확인 필요")
    now = dt.datetime.now(dt.timezone.utc)
    enabled_at = min(now, dt.datetime.fromtimestamp(secret.stat().st_mtime, dt.timezone.utc))
    with closing(sqlite3.connect(ROOT / "discord-delivery.sqlite3")) as state:
        state.execute("CREATE TABLE IF NOT EXISTS retry (id INTEGER PRIMARY KEY, until TEXT)")
        retry = state.execute("SELECT until FROM retry WHERE id=1").fetchone()
        if retry and now < dt.datetime.fromisoformat(retry[0]):
            return
        delay = deliver(client, url, owner["uid"], state, enabled_at, now)
        if delay is not None:
            until = dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=delay)
            state.execute("INSERT OR REPLACE INTO retry VALUES (1, ?)", (until.isoformat(),))
            state.commit()


if __name__ == "__main__":
    logging.basicConfig(filename=ROOT / "discord-alert.log", encoding="utf8", level=logging.INFO)
    try:
        run()
    except (AccountError, requests.RequestException, OSError, ValueError, sqlite3.Error) as exc:
        LOG.error("알림 확인 실패 (%s)", type(exc).__name__)
        raise SystemExit(1)
