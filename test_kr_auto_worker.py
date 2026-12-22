import unittest
from decimal import Decimal as D

import pandas as pd

from kr_auto_worker import entry_signals


class KoreanEntryTests(unittest.TestCase):
    def test_regular_cross_needs_adjacent_quote_and_rejects_duplicates(self):
        levels = (D("100"), D("110"), None, True, False)
        first = {"observed_at": "2026-12-22T10:00:14+09:00", "price": D("111")}
        before, found = entry_signals(None, first, levels)
        self.assertFalse(found)
        self.assertEqual(entry_signals(before, first, levels), (before, []))
        late = {"observed_at": "2026-12-22T10:03:14+09:00", "price": D("113")}
        self.assertFalse(entry_signals(before, late, levels)[1])
        next_minute = dict(late, observed_at="2026-12-22T10:01:14+09:00")
        self.assertEqual(entry_signals(before, next_minute, levels)[1], [
            ("상단 돌파", D("100"), D("110"))
        ])

    def test_lower_wick_progresses_to_existing_confirmed_rebound(self):
        levels = (D("100"), D("110"), D("98"), False, True)
        start = pd.Timestamp("2026-12-22T10:00:00+09:00")
        before = None
        for minute, price in enumerate(("98.1", "98.8", "99.0", "99.1")):
            quote = dict(observed_at=(start + pd.Timedelta(minutes=minute)).isoformat(), price=D(price))
            before, found = entry_signals(before, quote, levels)
            self.assertEqual(bool(found), minute == 3)
        self.assertEqual(found, [("하단 반등", D("98"), D("110"))])
