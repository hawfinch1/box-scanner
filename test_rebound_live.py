import unittest

import pandas as pd

from rebound_live import beats_qqq


class RelativeStrengthTests(unittest.TestCase):
    def test_same_completed_minute_and_regular_open(self):
        opening = pd.Timestamp("2026-12-23 14:30Z")
        signal = opening + pd.Timedelta(minutes=8)
        future = signal + pd.Timedelta(minutes=1)
        stock = pd.DataFrame({"open": [100, 101, 50], "close": [100, 99.7, 50]}, index=[opening, signal, future])
        qqq = pd.DataFrame({"open": [600, 599, 700], "close": [600, 594, 700]}, index=stock.index)
        self.assertTrue(beats_qqq(stock, qqq, opening, signal))
        self.assertFalse(beats_qqq(qqq, stock, opening, signal))
        self.assertFalse(beats_qqq(stock, stock, opening, signal))
        self.assertFalse(beats_qqq(stock, qqq.drop(signal), opening, signal))
        self.assertFalse(beats_qqq(stock.drop(opening), qqq, opening, signal))
        self.assertFalse(beats_qqq(stock, None, opening, signal))

if __name__ == "__main__":
    unittest.main()
