from decimal import Decimal as D
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
import pandas as pd
import auto_strategy as r
import auto_worker as w


class StrategyRules(unittest.TestCase):
    def test_confirmed_day_and_live_append(self):
        history=pd.DataFrame({'Close':100.,'Open':100.,'High':103.,'Low':100.,'Volume':90000},
                             index=pd.bdate_range('2026-01-01',periods=121))
        history.loc[history.index[-31], 'Low'] = 80
        history.loc[history.index[-5], ['Open','Low']] = [90,90]  # No lower wick.
        history.loc[history.index[-3], 'Low'] = 97
        day=history.index[-1]+pd.Timedelta(days=1)
        found = {'avg_value':5000000,'lower':98,'upper':102,'start':history.index[-29].date()}
        with patch.object(r.box,'detect_box',return_value=found) as detect:
            self.assertEqual(r.candidate(history,day,96.,100), (98,102,97))
            self.assertTrue(detect.call_args.args[1].use_close)
            self.assertEqual(detect.call_args.args[0].Close.iloc[-1],96.)
            self.assertTrue((history.Close==100.).all())
            history.loc[history.index[-3], 'Low'] = 100
            self.assertEqual(r.candidate(history,day,96.,100), (98,102,None))

    def test_relaxed_live_filters_keep_lower_trend_and_exit_rules(self):
        history = pd.DataFrame({"Close": 100., "Open": 100., "High": 101., "Low": 99., "Volume": 30000},
                               index=pd.bdate_range("2026-01-01", periods=121))
        date = history.index[-1] + pd.Timedelta(days=1)
        found = {"avg_value": 3_000_000, "lower": 98, "upper": 103, "start": history.index[-30].date()}
        with patch.object(r.box, "detect_box", return_value=found):
            self.assertIsNone(r.candidate(history, date, 100., 10))
            self.assertIsNotNone(r.candidate(history, date, 100., 10, min_value=r.LIVE_MIN_TURNOVER_USD))

        def flags(_, include_120):
            return {"Supertrend":"상승","골든크로스":"미충족" if include_120 else "유지",
                    "20일선 방향":"상승","60일선 방향":"상승",
                    "데드크로스":"미충족" if include_120 else "유지"}
        with patch.object(r, "indicators", side_effect=flags):
            self.assertEqual(r.trends(history), (False, True))
            self.assertEqual(r.trends(history, upper_include_120=False), (True, True))

    def test_daily_volume_after_extension(self):
        frame=pd.DataFrame({'Volume':[100,300,100,70,69]},index=pd.bdate_range('2026-11-30',periods=5))
        lot={'extended':True,'extended_day':'2026-12-01','bought':'2026-11-30'}
        self.assertFalse(w.final_volume_failed(lot,frame,'2026-12-04'))
        self.assertTrue(w.final_volume_failed(lot,frame,'2026-12-07'))

    def test_rebound_confirmation_requires_two_completed_consecutive_minutes(self):
        state = None
        start = pd.Timestamp('2026-12-07T15:00Z')
        for second, price, expected in ((0,'98',False),(15,'98.5',False),(40,'98.6',False),
                                        (61,'98.7',False),(122,'98.6',True),(125,'98.6',False)):
            state, signal = r.rebound_signal(state,start+pd.Timedelta(seconds=second).floor('min'),
                                             D(price),D('110'),D('98'))
            self.assertEqual(signal,expected)

    def test_rebound_1r_and_time_exit(self):
        lot = dict(strategy='하단 반등',entry=100,lo=100,hi=110,rebound_half_r=False)
        self.assertEqual(r.rebound_levels(lot),(D('99'),D('100.5'),D('101')))
        self.assertEqual(r.decision(lot,D('101'),None,None,False,False,1),'+1R 전량 익절')
        self.assertEqual(r.decision(lot,D('99'),None,None,False,False,4),'하단 1% 이탈')
        self.assertIsNone(r.decision(lot,D('100'),None,None,False,False,3))
        self.assertEqual(r.decision(lot,D('100'),None,None,False,False,4),'3거래일 +0.5R 미도달')
        lot['rebound_half_r'] = True
        self.assertIsNone(r.decision(lot,D('100'),None,None,False,False,4))

    def test_volume_and_price_priority(self):
        lot = dict(strategy='상단 돌파',entry=100,target=3,hi=98,extended=False)
        def action(px,vol,failed=False,due=False):
            return r.decision(lot,D(px),vol,100,failed,due)
        self.assertEqual(action('103',250),'익절 보류')
        self.assertEqual(action('103',249),'1차 익절')
        lot['extended']=True
        self.assertIsNone(action('103',0))
        self.assertEqual(action('102.99',1000),'3% 수익 방어')
        self.assertEqual(action('110',1000),'10% 익절')
        self.assertEqual(action('104',1,True),'거래량 유지 실패')
        self.assertEqual(action('104',1,False,True),'20거래일 만기')

    def test_lower_approach_exits_at_top_or_maturity(self):
        lot = {"strategy": "하단 접근", "lo": 100, "hi": 110}
        self.assertIsNone(r.decision(lot, D("99"), None, None, False, False))
        self.assertEqual(r.decision(lot, D("110"), None, None, False, False), "박스 상단 도달")
        self.assertEqual(r.decision(lot, D("99"), None, None, False, True), "20거래일 만기")
        lot["strategy"] = "하단 반등"
        self.assertEqual(r.decision(lot, D("99"), None, None, False, False), "하단 1% 이탈")

    def test_lower_profit_targets_support_volume_extension(self):
        for target in (1.5, 2.0):
            with self.subTest(target=target):
                limit = D("100") + D(str(target))
                lot = dict(strategy="상단 돌파", entry=100, target=target, hi=98, extended=False)
                self.assertEqual(r.decision(lot, limit, 249, 100, False, False), "1차 익절")
                self.assertEqual(r.decision(lot, limit, 250, 100, False, False), "익절 보류")
                lot["extended"] = True
                self.assertIsNone(r.decision(lot, limit, 250, 100, False, False))
                self.assertTrue(r.decision(lot, limit-D(".01"), 250, 100, False, False).endswith("수익 방어"))

    def test_d_stop_is_fixed_by_entry_reason(self):
        legacy = {"entry": 101, "lo": 100, "strategy": "하단 반등", "rebound_half_r": False}
        new = dict(legacy, entry_order={"message": f"하단 반등 매수 · D 반복 지지선 · {r.D_STOP_TAG} · QQQ 상대강도 통과"})
        self.assertEqual(r.rebound_levels(legacy), (D("99"), D("102"), D("103")))
        self.assertEqual(r.rebound_levels(new), (D("98.5"), D("102.25"), D("103.5")))
        self.assertIsNone(r.decision(new, D("99"), None, None, False, False, 2))
        self.assertEqual(r.decision(new, D("98.5"), None, None, False, False, 2), "하단 1.5% 이탈")
        self.assertEqual(r.decision(new, D("103.5"), None, None, False, False, 2), "+1R 전량 익절")

    def test_worker_scanned_symbol_crosses_then_exits(self):
        client = Mock()
        day = pd.Timestamp('2026-12-07').date()
        clock = pd.Timestamp('2026-12-07 10:00', tz=w.NY)
        symbol = 'AAPL.O'
        scanner = w.Scanner()
        listing = pd.DataFrame([{'Key': symbol, 'Code': 'AAPL', 'Name': 'Apple'}])
        history = pd.DataFrame({'Volume': [400]*120}, index=pd.bdate_range(end='2026-12-04', periods=120))
        first_quote = {symbol: {'price': D('112.19'), 'volume': 1000}}
        with TemporaryDirectory() as directory:
            scanner.state_path = Path(directory) / 'watch.sqlite3'
            with patch.object(w.box, 'list_nasdaq', return_value=listing), \
                    patch.object(w.box, 'fetch_many', return_value={symbol: history}), \
                    patch.object(w, 'bulk_quotes', return_value=first_quote), \
                    patch.object(r, 'candidate', return_value=(100, 110, 98)), \
                    patch.object(r, 'repeated_support_box', return_value=(D('98'), D('108'))), \
                    patch.object(r, 'trends', return_value=(True, True)):
                scanner.scan(day)
                self.assertEqual(scanner.stats['candidate_rows'][0]['code'], 'AAPL')
        cfg = {'enabled': True, 'changed_at': (clock-pd.Timedelta(minutes=10)).isoformat(),
               'user_id': 'user-1'}
        records = {'paper_auto_config': [cfg], 'paper_auto_lots': [], 'paper_positions': [], 'paper_preferences': []}
        client.rows.side_effect = lambda table, **kwargs: records[table]
        previous = {}

        def tick(price, minute):
            now = clock + pd.Timedelta(minutes=minute)
            feed = {symbol: {'price': D(price), 'volume': 1000, 'observed_at': now.isoformat()}}
            with patch.object(w.pd.Timestamp, 'now', return_value=now), \
                    patch.object(w, 'bulk_quotes', return_value=feed), \
                    patch.object(w, 'fx_for', return_value=(D('1400'), day)):
                w.watch_tick(client, scanner, previous)

        tick('112.19', 0)
        client.rpc.assert_not_called()
        scanner.watched_quotes['PRIVATE.O'] = {'price': D('42'), 'observed_at': clock.isoformat()}
        snapshot = scanner.status_payload()['candidate_rows']
        self.assertEqual([row['symbol'] for row in snapshot], [symbol])
        self.assertEqual(snapshot[0]['observed_at'], clock.isoformat())
        tick('112.20', 1)
        buy = client.rpc.call_args.args[1]['p']
        self.assertEqual((buy['symbol'], buy['side'], buy['strategy'], buy['hi']),
                         (symbol, 'buy', '상단 돌파', '110'))
        tick('112.20', 1)
        self.assertEqual(client.rpc.call_count, 1)
        records['paper_auto_lots'] = [{
            'user_id': 'user-1', 'symbol': symbol, 'id': buy['order'], 'strategy': '상단 돌파',
            'bought': str(day), 'lo': 100, 'hi': 110, 'entry': 112.20, 'extended': False, 'target': 3,
        }]
        cfg['enabled'] = False
        tick('109.99', 2)
        sell = client.rpc.call_args.args[1]['p']
        self.assertEqual((sell['side'], sell['lot'], sell['reason']),
                         ('sell', buy['order'], '박스 재진입'))

        records['paper_auto_lots'] = []
        cfg['enabled'] = True
        client.rpc.reset_mock()
        # D-only candidates still receive quotes and can trade independently.
        scanner.watch.clear()
        tick('97.99', 3)
        tick('98.00', 4)
        tick('98.48', 5)
        tick('98.50', 6)
        tick('98.51', 7)
        client.rpc.assert_not_called()
        setup = previous.copy()
        opening = w.CAL.session_open(pd.Timestamp(day))
        signal = clock + pd.Timedelta(minutes=7)
        session_bars = pd.DataFrame({"open": [100, 98.50], "close": [100, 98.51]}, index=[opening,signal])
        qqq = pd.DataFrame({"open": [100, 100], "close": [100, 101]}, index=[opening,signal])
        records["paper_preferences"] = [{"settings": {w.QQQ_FILTER_KEY: True}}]
        with patch.object(w, "fetch_rebound_bars", side_effect=lambda key: qqq if key == "QQQ" else session_bars):
            tick('98.52', 8)
        client.rpc.assert_not_called()
        previous.clear()
        previous.update(setup)
        qqq.iloc[-1, qqq.columns.get_loc("close")] = 97
        with patch.object(w, "fetch_rebound_bars", side_effect=lambda key: qqq if key == "QQQ" else session_bars):
            tick('98.52', 8)
        self.assertIn(f"D 반복 지지선 · {r.D_STOP_TAG} · QQQ 상대강도 통과", client.rpc.call_args.args[1]["p"]["reason"])
        client.rpc.reset_mock()
        previous.clear()
        previous.update(setup)
        records["paper_preferences"] = []
        with patch.object(w, "fetch_rebound_bars") as fetch:
            tick('98.52', 8)
        fetch.assert_not_called()
        client.rpc.assert_called_once()
        rebound = client.rpc.call_args.args[1]['p']
        self.assertEqual((rebound['strategy'], rebound['lo'], rebound['hi']),
                         ('하단 반등', '98', '108'))
        self.assertTrue(rebound['confirmed_rebound'])
