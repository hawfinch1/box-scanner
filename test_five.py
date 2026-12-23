import unittest
from unittest.mock import patch
import pandas as pd
import numpy as np
import minute_replay as lab
from minute_five import study, volume_ok, market_ok
from minute_store import KR_SOURCE


class FiveTests(unittest.TestCase):
    def test_cases(self):
        for market, source in [("국내", KR_SOURCE), ("나스닥", "yahoo")]:
            root, cases, _ = study(market)
            self.assertIn(source, root.name)
            self.assertEqual([c.five_case for c in cases.values()], list("ADEFGH"))
            for cfg in cases.values():
                self.assertEqual(cfg.upper_retest, cfg.five_case == "E")
                self.assertEqual(
                    cfg.min_turnover_usd,
                    2500000 if cfg.five_case in "AFGH" else 1250000,
                )
                self.assertEqual(cfg.rebound_min_r, 2 if cfg.five_case == "H" else 0)
                self.assertEqual(cfg.strategies, (lab.UP, lab.DOWN))
                self.assertEqual(cfg.capital, 10000000)

    def test_market_uses_only_prior_sessions(self):
        closes = pd.Series(range(1, 22), index=pd.bdate_range("2026-01-01", periods=21))
        self.assertTrue(market_ok(closes, closes.index[:20]))
        closes.iloc[20] = -999
        self.assertTrue(market_ok(closes, closes.index[:20]))
        self.assertFalse(market_ok(closes * 0 + 5, closes.index[:20]))
        with self.assertRaises(ValueError):
            market_ok(closes, closes.index[:19])

    def test_same_time_volume(self):
        days = pd.bdate_range("2026-01-01 09:00", periods=21, tz="Asia/Seoul")
        m = pd.Timedelta(minutes=1)
        windows = [(t, t + 3 * m) for t in days[:20]]
        bars = pd.DataFrame(
            {"Volume": [3, 7, 999] * 20},
            index=[t + i * m for t in days[:20] for i in range(3)],
        )
        self.assertTrue(volume_ok(bars, windows, days[-1] + m, 15))
        self.assertFalse(volume_ok(bars, windows, days[-1] + m, 14))
        self.assertIsNone(volume_ok(bars, windows[1:], days[-1] + m, 15))
        self.assertIsNone(volume_ok(bars.drop(days[0] + m), windows, days[-1] + m, 15))

    def test_support(self):
        self.assertIsNone(lab.repeated_support(pd.Series([100, 101, 104]), 100, 110))
        self.assertEqual(
            lab.repeated_support(pd.Series([100, 101, 104, 102, 108]), 100, 110), 101
        )

    def test_retest(self):
        b = pd.DataFrame(
            dict(
                Close=[100, 101.2, 100.4, 100.9],
                High=[100, 101.5, 100.6, 101],
                Low=[99, 100, 100.1, 100.3],
            ),
            index=pd.date_range("2026-12-15", periods=4, freq="min"),
        )
        self.assertFalse(lab.retest_entries(b, 100))
        self.assertEqual(lab.retest_entries(b, 100, 1.01), {b.index[-1]: 100.1})
        self.assertFalse(lab.retest_entries(b.drop(b.index[2]), 100, 1.01))

    def test_fixed_support_and_future(self):
        h = pd.DataFrame({"Close": [103] * 116 + [100, 104, 102, 104]})
        b = pd.DataFrame(
            {"Close": [101, 101.7, 101.8, 99], "Volume": [1] * 4},
            index=pd.date_range("2026-12-15", periods=4, freq="min"),
        )
        cfg = list(study("국내")[1].values())[1]
        with (
            patch.object(lab, "quality", return_value=0),
            patch.object(lab.rules, "trends", return_value=(False, True)),
            patch.object(lab, "indicators", return_value={"Supertrend": "하락"}),
        ):
            for bars in [b, b.iloc[:3]]:
                sig = lab.signals(
                    h, bars, [], cfg, detected=(b.index[0], (100, 110, 90), 5)
                )
                self.assertEqual(sig[b.index[2]], [("하단 반등", 101, 110, 0)])

    def test_expanded_detector(self):
        c = np.array(
            [200] * 101
            + [
                100,
                102,
                104,
                106,
                104,
                102,
                100,
                102,
                104,
                106,
                104,
                102,
                100,
                102,
                104,
                106,
                104,
                102,
                100,
            ]
        )
        h = pd.DataFrame(
            dict(Close=c, Open=c, High=c + 1, Low=c - 1, Volume=500000),
            index=pd.date_range("2026-01-01", periods=120),
        )
        b = pd.DataFrame(
            dict(Close=[102, 101], Volume=[1000, 2000]),
            index=pd.date_range("2026-12-15", periods=2, freq="min"),
        )
        self.assertIsNone(lab.first_box(h, b))
        self.assertEqual(lab.first_box(h, b, expanded=True, with_length=True)[2], 20)
