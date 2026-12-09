import unittest

from streamlit.testing.v1 import AppTest


class OrderHistoryTests(unittest.TestCase):
    def test_fill_history_accepts_mixed_timestamp_precision(self):
        app = AppTest.from_string("""
from account_ui import render_orders

fill = dict(region="us", name="Apple", code="AAPL", side="buy",
            status="filled", quantity=1, price="201.25", fx_rate="1334.9")
render_orders(None, [
    dict(fill, id="a", placed_at="2026-12-08T16:20:00.123456+00:00"),
    dict(fill, id="b", placed_at="2026-12-08T16:19:48+00:00"),
    dict(fill, id="c", placed_at=None),
])
""").run()
        app.radio[0].set_value("체결").run()

        self.assertFalse(app.exception)
        self.assertEqual(app.dataframe[0].value["접수 시각(KST)"].tolist(), [
            "2026-12-09 01:20:00", "2026-12-09 01:19:48", "확인 불가",
        ])
