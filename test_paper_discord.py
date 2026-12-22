import datetime as dt
import sqlite3
import unittest
from contextlib import closing
from unittest.mock import Mock, patch

import paper_discord as alerts


class DiscordTests(unittest.TestCase):
    def test_filter_retry_and_restart_deduplication(self):
        start = dt.datetime(2026, 12, 22, tzinfo=dt.timezone.utc)
        order = dict(id="fill", code="AAPL", region="us", side="sell", quantity=2,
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
        with closing(sqlite3.connect(":memory:")) as state, patch.object(
            alerts.requests, "post", side_effect=[limited, Mock(status_code=200)]
        ) as post:
            self.assertEqual(alerts.deliver(client, "endpoint", "owner", state, start, start), 25.5)
            self.assertIsNone(alerts.deliver(client, "endpoint", "owner", state, start, start))
            self.assertIsNone(alerts.deliver(client, "endpoint", "owner", state, start, start))
            self.assertEqual(post.call_count, 2)
            payload = post.call_args.kwargs["json"]
            self.assertIn("2주 × $111.40", payload["content"])
            self.assertIn("실현손익 -4,312원", payload["content"])
            self.assertEqual(payload["allowed_mentions"], {"parse": []})

    def test_domestic_fill_is_labelled_and_uses_whole_won(self):
        client = Mock()
        stamp = dt.datetime(2026, 12, 22, tzinfo=dt.timezone.utc)
        client.rows.side_effect = [[], [dict(id="kr", code="005930", side="buy", quantity=2,
                                             price=89300, placed_at=stamp.isoformat(),
                                             strategy="하단 반등", message="하단 반등 매수")]]
        order, strategies = alerts.fills(client, "owner", stamp)[0]
        self.assertIn("국내 모의 자동매매 매수 체결", alerts.message(order, strategies))
        self.assertIn("2주 × 89,300원", alerts.message(order, strategies))
