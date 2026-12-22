import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd
from openpyxl import load_workbook

import minute_replay as lab
import minute_store as store
from minute_report import excursions, metrics, workbook


def bars(day, n=6):
    t = store.bounds(pd.Timestamp(day))[0]
    p = np.full(n, 100.0)
    return pd.DataFrame(
        {"Open": p, "Close": p, "High": p + 1, "Low": p - 1, "Volume": p * 10},
        index=pd.date_range(t, periods=n, freq="min"),
    )


class LabTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = patch.object(store, "ROOT", Path(self.tmp.name))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.d = "2026-12-10"
        self.b = bars(self.d)
        self.h = pd.DataFrame(index=store.CAL.sessions_window(self.d, -151)[:-1])
        self.h["Close"] = 100 + np.sin(np.arange(150) * 0.32) * 4
        self.h["Open"] = self.h.Close
        self.h["Low"] = self.h.Close - 1
        self.h["High"] = self.h.Close + 1
        self.h["Volume"] = 500000

    def test_calendar(self):
        b = bars("2026-11-27", 390)
        data = store.normalize(pd.concat([b, b]), "1m", b.index[-1])
        self.assertEqual(len(data), 210)
        self.assertEqual(len(store.normalize(b, "1m", b.index[2])), 2)
        b.loc[b.index[0], "Low"] = 0
        self.assertEqual(len(store.normalize(b, "1m", b.index[2])), 1)

    def test_repeat(self):
        with patch.object(store, "fetch", side_effect=lambda s, a, b, k, src: self.b):
            store.collect("AAA")
            store.collect("AAA")
        self.assertEqual(len(store.read("AAA")), 6)
        self.assertEqual(store.catalog().bars.sum(), 6)
        with self.assertRaises(ValueError):
            store.path("../escape")

    def test_first_box_and_future(self):
        b = self.b.copy()
        b["Close"] = [65, 70, 100, 101, 102, 103]
        found = lab.first_box(self.h, b)
        self.assertIsNotNone(found)
        self.assertEqual(found[0], b.index[2])
        self.assertEqual(
            found[1], lab.rules.candidate(self.h, b.index[2].date(), 100, 3000)
        )
        b.loc[b.index[3] :, "Close"] = 1000
        self.assertEqual(found, lab.first_box(self.h, b))

    def test_two_consecutive(self):
        b = self.b.copy()
        b["Close"] = [100, 100.6, 100.8, 100.9, 101, 102]
        with (
            patch.object(lab, "first_box", return_value=(b.index[0], (101, 105, 100))),
            patch.object(lab.rules, "trends", return_value=(False, True)),
        ):
            self.assertIn(b.index[2], lab.signals(self.h, b, [], lab.Settings()))
            self.assertFalse(
                lab.signals(self.h, b.drop(b.index[1]), [], lab.Settings())
            )

    def test_wick_cap_changes_signal_but_preserves_stop_reference(self):
        b = self.b.assign(Close=[99, 99.6, 99.8, 99.9, 100, 100.5])
        with (
            patch.object(lab, "first_box", return_value=(b.index[0], (100, 110, 95))),
            patch.object(lab.rules, "trends", return_value=(False, True)),
        ):
            baseline = lab.signals(self.h, b, [], lab.Settings())
            result = lab.signals(self.h, b, [], lab.Settings(rebound_wick_cap=True))
        self.assertFalse(baseline)
        self.assertEqual(result[b.index[2]][0][:3], (lab.DOWN, 95, 110))

    def test_resistance_uses_distinct_visits_within_registered_box(self):
        history = self.h.copy()
        history.loc[history.index[-7:], "Close"] = [108, 109, 103, 109, 103, 110, 103]
        self.assertEqual(lab.repeated_resistance(history.Close.tail(7), 100, 110), 109)
        self.assertEqual(lab.repeated_resistance(history.Close.tail(4), 100, 110), 110)
        b = self.b.assign(Close=[110, 111.3, 111.5, 90, 80, 200])
        with (
            patch.object(lab, "first_box", return_value=(b.index[0], (100, 110, 95), 8)),
            patch.object(lab.rules, "trends", return_value=(True, False)),
        ):
            cfg = lab.Settings(upper_repeated_resistance=True)
            signals = lab.signals(history, b, [], cfg)
            self.assertEqual(signals[b.index[1]][0][:3], (lab.UP, 100, 109))
            self.assertEqual(lab.signals(history, b.iloc[:2], [], cfg),
                             {b.index[1]: signals[b.index[1]]})

    def test_volume_window(self):
        b = self.b.copy()
        b["Close"] = [99, 102, 103, 104, 104, 103]
        cfg = lab.Settings(enhanced=True)
        with (
            patch.object(lab, "first_box", return_value=(b.index[0], (90, 100, None))),
            patch.object(lab.rules, "trends", return_value=(True, False)),
        ):
            self.assertFalse(lab.signals(self.h, b, [], cfg))
            hist = [b.assign(Volume=500)] * 20
            self.assertIn(b.index[3], lab.signals(self.h, b, hist, cfg))

    def run_mock(self, b, min_r=0, partial=False, capital=1000000):
        for s in ("AAA", "QQQ"):
            store.save(store.path(s), b)
            store.save(store.path(s, "1d"), self.h)
        with patch.object(
            lab, "signals", return_value={b.index[0]: [(lab.DOWN, 99, 110, 70)]}
        ):
            return lab.replay(
                ["AAA"],
                self.d,
                self.d,
                lab.Settings(
                    capital=capital,
                    allocation=1000000,
                    reserve=30,
                    fixed_fx=1000,
                    rebound_min_r=min_r,
                    rebound_partial=partial,
                    fee=0,
                    slip=0,
                ),
            )

    def test_fill_risk_and_costs(self):
        b = self.b.copy()
        b.loc[b.index[1], ["High", "Low"]] = [106, 95]
        b.loc[b.index[2], "Open"] = 96.0
        result = self.run_mock(b)
        f = result["fills"]
        self.assertEqual(f.time.tolist(), list(b.index[1:3]))
        self.assertEqual(f.qty.tolist(), [7, 7])
        self.assertEqual(f.reason.iloc[1], "하단 이탈")
        self.assertEqual(metrics(result)["실현손익(원)"], -28000)
        self.assertEqual(result["curve"].cash.iloc[-1], 972000)
        b.loc[b.index[3] :, "Close"] = 1500
        self.assertTrue(f.equals(self.run_mock(b)["fills"]))
        wb = load_workbook(BytesIO(workbook(result)))
        self.assertEqual(wb["fills"].max_row, 3)

    def test_no_fill_over_gap(self):
        self.assertTrue(self.run_mock(self.b.drop(self.b.index[1]))["fills"].empty)

    def test_report_unobserved(self):
        store.save(store.path("AAA"), self.b)
        f = excursions(
            [
                {
                    "symbol": "AAA",
                    "sell": self.b.index[2],
                    "buy": self.b.index[0],
                    "fill": self.d,
                    "price": 100,
                    "exit": 99,
                    "lo": 99,
                    "qty": 1,
                    "reason": "하단 이탈",
                }
            ]
        )
        self.assertTrue(f.reclaim.iloc[0])
        self.assertNotIn("d5", f)
        self.assertEqual(f.post_bars.iloc[0], 3)

    def test_inverse(self):
        l = {"entry": 100, "limit": 5, "strategy": lab.INV, "lo": 90}
        cfg = lab.Settings()
        self.assertEqual(
            lab.exit_reason(l, self.b.iloc[0], cfg, 100, 1, 91), "QQQ 박스 복귀"
        )
        self.assertIsNone(lab.exit_reason(l, self.b.iloc[0], cfg, 100, 1, 89))

    def test_rebound_checks_actual_next_open(self):
        b = self.b.copy()
        b.loc[b.index[1], "Open"] = 107
        self.assertFalse(self.run_mock(b)["fills"].empty)
        self.assertTrue(self.run_mock(b, min_r=2)["fills"].empty)
        b.loc[b.index[1], "Open"] = 100
        self.assertFalse(self.run_mock(b, min_r=2)["fills"].empty)

    def test_retest_requires_new_confirmation_after_touch(self):
        b = self.b.assign(
            Close=[100, 103, 100.4, 101.1, 102, 102],
            Low=[99, 101, 100.2, 100.6, 101, 101],
            High=[101, 104, 100.8, 101.5, 103, 103],
        )
        self.assertEqual(lab.retest_entries(b, 100), {b.index[3]: 100.2})
        self.assertFalse(lab.retest_entries(b.drop(b.index[2]), 100))
        b.loc[b.index[2], "Low"] = 99.9
        self.assertFalse(lab.retest_entries(b, 100))

    def test_psq_reference_requires_complete_opening_range(self):
        b = bars(self.d, 34)
        b.loc[b.index[29], "Low"] = 98
        b.loc[b.index[30:32], "Close"] = [97.8, 97.7]
        d = store.CAL.previous_session(self.d)
        h = pd.DataFrame({"Low": [98]}, index=[d])
        for ref in (lab.PSQ_PRIOR, lab.PSQ_OPEN):
            signals = lab.psq_entries(b, h, d, b.index[0], ref)
            self.assertEqual(next(iter(signals)), b.index[31])
            self.assertEqual(signals[b.index[31]][0][1], 98)
        self.assertFalse(
            lab.psq_entries(b.drop(b.index[4]), h, d, b.index[0], lab.PSQ_OPEN)
        )

    def test_partial_rebound_preserves_cost_and_exits_remaining_shares(self):
        b = self.b.copy()
        b.loc[b.index[1], ["High", "Low"]] = [103, 99.5]
        b.loc[b.index[2], ["Open", "High", "Low"]] = [103, 110.5, 100.5]
        b.loc[b.index[3], "Open"] = 110
        result = self.run_mock(b, partial=True)
        trades = result["fills"]
        self.assertEqual(trades.qty.tolist(), [7, 3, 4])
        self.assertEqual(
            trades.reason.tolist()[1:], [lab.PARTIAL_TAKE, "잔여분 박스 상단 익절"]
        )
        self.assertEqual(trades.pnl.dropna().tolist(), [9000, 40000])
        self.assertTrue(result["positions"].empty)

        b.loc[b.index[2], "Low"] = 99.5
        b.loc[b.index[3], "Open"] = 99
        trades = self.run_mock(b, partial=True)["fills"]
        self.assertEqual(trades.reason.iloc[-1], "잔여분 본전 손절")
        self.assertEqual(trades.pnl.dropna().tolist(), [9000, -4000])

        trades = self.run_mock(b, partial=True, capital=200000)["fills"]
        self.assertEqual(trades.qty.tolist(), [1, 1])
        self.assertEqual(trades.reason.iloc[-1], "+1R 익절")
