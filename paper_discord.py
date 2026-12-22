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
        "select": "id,region,code,side,quantity,price,realized_pnl,placed_at,message",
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
            "select": "id,code,side,quantity,price,realized_pnl,placed_at,strategy,message",
            "order": "placed_at.asc,id.asc",
        }, service=True)
    except AccountError as exc:
        if exc.code not in ("PGRST205", "42P01"):
            raise
        domestic = []
    found.extend((dict(row, region="kr"), [row["strategy"]]) for row in domestic)
    return sorted(found, key=lambda item: (dt.datetime.fromisoformat(item[0]["placed_at"]), item[0]["id"]))


def message(order, strategies):
    direction = {"buy": "매수", "sell": "매도"}[order["side"]]
    value = Decimal(str(order["price"]))
    price = f"{value:,.0f}원" if order["region"] == "kr" else f"${value:,.2f}"
    when = dt.datetime.fromisoformat(order["placed_at"]).astimezone(KST)
    market = "국내" if order["region"] == "kr" else "나스닥"
    lines = [f"**{market} 모의 자동매매 {direction} 체결** · {order['code']}",
             f"{' / '.join(strategies)} · {order['quantity']:,}주 × {price}",
             when.strftime("%Y-%m-%d %H:%M:%S KST")]
    if order.get("message"):
        lines.append(order["message"])
    if direction == "매도" and order.get("realized_pnl") is not None:
        pnl = Decimal(str(order["realized_pnl"]))
        lines.append(f"실현손익 {pnl:+,.0f}원")
    return "\n".join(lines)


def deliver(client, url, owner, state, enabled_at, now):
    state.execute("CREATE TABLE IF NOT EXISTS delivery (id TEXT PRIMARY KEY)")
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
            "content": message(order, strategies), "allowed_mentions": {"parse": []},
        }, timeout=(5, 10), allow_redirects=False)
        if response.status_code == 429:
            retry = float(response.json().get("retry_after", 60))
            return max(0, retry)
        if not 200 <= response.status_code < 300:
            LOG.warning("Discord 전송 실패 HTTP %s", response.status_code)
            return 60
        state.execute("INSERT INTO delivery VALUES (?)", (oid,))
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
