import unittest

import pandas as pd

from recent_breakouts import base_breakout_metrics, base_breakouts


class BaseBreakoutTests(unittest.TestCase):
    def setUp(self):
        self.prices = pd.DataFrame({
            "Close": [101.0] * 159 + [125.0] + [101.0] * 39 + [100.0] * 20 + [104.0],
            "Volume": [100.0] * 219 + [150.0],
        })
        self.row = {"종목코드": "TEST", "방향": "상방", "직전 박스기간": 20, "확정 종가": 104.0}

    def test_filter_accepts_both_exact_thresholds_and_uses_prior_volume(self):
        rows = base_breakouts([self.row], {"TEST": self.prices}, 200, 20, 1.5)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["박스 전 낙폭(%)"], 20.0)
        self.assertEqual(rows[0]["돌파 거래량(배)"], 1.5)
        self.assertNotIn("돌파 거래량(배)", self.row)

    def test_filter_excludes_downside_and_unmet_conditions(self):
        data = {"TEST": self.prices}
        self.assertFalse(base_breakouts([{**self.row, "방향": "하방"}], data, 200, 20, 1.5))
        self.assertFalse(base_breakouts([self.row], data, 200, 21, 1.5))
        self.assertFalse(base_breakouts([self.row], data, 200, 20, 1.6))
        self.assertFalse(base_breakouts([{**self.row, "확정 종가": 100.0}], data, 200, 20, 1.5))
        declining = self.prices.copy()
        declining.loc[80:99, "Close"] = 150.0
        self.assertFalse(base_breakouts([self.row], {"TEST": declining}, 120, 20, 1.5))

    def test_insufficient_history_does_not_imply_flatness(self):
        self.assertIsNone(base_breakout_metrics(self.prices.tail(219), 20, 200))
        self.assertIsNone(base_breakout_metrics(self.prices.tail(130), 80, 120))
