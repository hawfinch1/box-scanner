import datetime as dt
import sqlite3
import unittest
from contextlib import closing
from unittest.mock import Mock, patch

import paper_discord as alerts


class DiscordTests(unittest.TestCase):
    def test_filter_retry_and_restart_deduplication(self):
        start = dt.datetime(2026, 12, 22, tzinfo=dt.timezone.utc)
        order = dict(id="fill", code="AAPL", name="애플", region="us", side="sell", quantity=2,
                     price=111.4, realized_pnl=-4312.12, placed_at=start.isoformat(),
                     message="박스 재진입")
        client = Mock()

        def rows(table, *, params, service):
            self.assertTrue(service)
            self.assertEqual(params["user_id"], "eq.owner")
            if table == "paper_orders":
                self.assertEqual(params["status"], "eq.filled")
                return [order, dict(order, id="manual", message="가상 강제매도 · 종가 청산"),
                        dict(order, id="other")]
            if table == "paper_kr_auto_fills":
                return []
            self.assertNotIn("manual", params["or"])
            return [dict(id="buy", closed="fill", strategy="상단 돌파")]

        client.rows.side_effect = rows
        limited = Mock(status_code=429)
        limited.json.return_value = {"retry_after": 25.5}
        success = Mock(status_code=200)
        success.json.return_value = {"id": "discord-message", "channel_id": "general"}
        with closing(sqlite3.connect(":memory:")) as state, patch.object(
            alerts.requests, "post", side_effect=[limited, success]
        ) as post:
            self.assertEqual(alerts.deliver(client, "endpoint", "owner", state, start, start), 25.5)
            self.assertIsNone(alerts.deliver(client, "endpoint", "owner", state, start, start))
            self.assertIsNone(alerts.deliver(client, "endpoint", "owner", state, start, start))
            self.assertEqual(post.call_count, 2)
            payload = post.call_args.kwargs["json"]
            card = payload["embeds"][0]
            self.assertEqual(card["title"], "애플 · 매도 체결")
            fields = {field["name"]: field["value"] for field in card["fields"]}
            self.assertEqual(fields["수량"], "2주")
            self.assertEqual(fields["체결가"], "$111.40")
            self.assertEqual(fields["실현손익"], "-4,312원")
            self.assertEqual(state.execute("select * from discord_receipts").fetchall(),
                             [("fill", "discord-message", "general")])
            self.assertEqual(payload["allowed_mentions"], {"parse": []})

    def test_domestic_fill_is_labelled_and_uses_whole_won(self):
        client = Mock()
        stamp = dt.datetime(2026, 12, 22, tzinfo=dt.timezone.utc)
        client.rows.side_effect = [[], [dict(id="kr", code="005930", side="buy", quantity=2,
                                             price=89300, placed_at=stamp.isoformat(),
                                             strategy="하단 반등", message="하단 반등 매수 · D 반복 지지선",
                                             paper_kr_auto_lots=dict(name="삼성전자", lo=88800, hi=95000))]]
        order, strategies = alerts.fills(client, "owner", stamp)[0]
        card = alerts.card(order, strategies)
        self.assertEqual(card["title"], "삼성전자 · 매수 체결")
        self.assertEqual(card["description"], "국내 모의 자동매매 · 005930")
        fields = {field["name"]: field["value"] for field in card["fields"]}
        self.assertEqual(fields["체결가"], "89,300원")
        self.assertIn("반복 지지선 88,800원", fields["매수 당시 박스"])
