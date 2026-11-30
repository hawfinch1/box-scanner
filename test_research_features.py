import datetime as dt
import unittest
from decimal import Decimal
from unittest.mock import patch, Mock

import numpy as np
import pandas as pd
from plotly.subplots import make_subplots

from alignment_chart import add_alignment_markers
from indicators import alignment_series
from breakout_returns import breakout_returns
from paper_market import next_order_date, fill_quote
from paper_client import AccountClient, AccountError
from test_history_cases import history


class ResearchTests(unittest.TestCase):
    def test_alignment_first_day_and_future_independence(self):
        frame = history([100]*120+[101,102,103])
        original = alignment_series(frame, True)
        frame.loc[frame.index[-1], "Close"] = 1
        changed = alignment_series(frame, True)
        pd.testing.assert_frame_equal(original.iloc[:-1], changed.iloc[:-1])
        self.assertEqual(list(original.index[original["정배열 완성"]]), [frame.index[120]])
        fig = make_subplots(rows=2, cols=1)
        add_alignment_markers(fig, history([100]*120+[101,102,103]), frame.index, [], True)
        self.assertEqual(list(fig.data[0].y), [101])
        self.assertEqual(fig.data[0].customdata[0][-1], "박스 영역 밖")

    def example(self, direction="상방"):
        frame = history([100,110,120,130,140,150])
        frame.iloc[1, frame.columns.get_loc("Open")] = 200
        frame.iloc[1, frame.columns.get_loc("High")] = 205
        cases = pd.DataFrame([{"종료여부": True, "종료일": frame.index[0].date(), "방향": direction, "Key": "A", "사례ID": "test"}])
        return frame, cases

    def test_return_uses_next_open_and_counts_entry_day_as_day_one(self):
        frame, cases = self.example()
        records = breakout_returns(cases, {"A": frame}, frame.index[-1].date(), horizons=(1,2,20))
        self.assertAlmostEqual(records.iloc[0]["비용전 등락률(%)"], -45)
        self.assertAlmostEqual(records.iloc[1]["비용전 등락률(%)"], -40)
        self.assertEqual(records.iloc[2]["판정"], "자료 부족")

    def test_costs_and_downside_are_separate(self):
        frame, cases = self.example()
        row = breakout_returns(cases, {"A": frame}, frame.index[-1].date(), horizons=(2,),
                               buy_fee=1,sell_fee=2,sell_tax=.3,slippage=.5).iloc[0]
        expected = (120*.995*.977/(200*1.005*1.01)-1)*100
        self.assertAlmostEqual(row["비용후 매수수익률(%)"], expected)
        cases["방향"] = "하방"
        row = breakout_returns(cases, {"A": frame}, frame.index[-1].date(), horizons=(2,)).iloc[0]
        self.assertTrue(np.isnan(row["비용후 매수수익률(%)"]))

    def test_return_excludes_unobserved_future_and_bad_prices(self):
        frame,cases = self.example()
        row = breakout_returns(cases, {"A": frame}, frame.index[1].date(), horizons=(2,)).iloc[0]
        self.assertEqual(row["판정"], "자료 부족")
        frame.loc[frame.index[1],"Open"] = 0
        self.assertEqual(breakout_returns(cases,{"A":frame},frame.index[-1].date(),horizons=(2,)).iloc[0]["판정"],"가격 오류")


class PaperMarketTests(unittest.TestCase):
    def test_korean_holiday(self):
        order = {"region": "kr", "placed_at": "2026-02-27T08:00:00Z"}
        self.assertEqual(next_order_date(order), dt.date(2026,3,3))

    def test_us_date_and_fx_are_before_fill_day(self):
        order = {"id":"test","region":"us","placed_at":"2026-03-06T20:00:00Z"}
        date = next_order_date(order)
        self.assertEqual(date,dt.date(2026,3,9))
        frame = pd.DataFrame({"Open":[123,999]},index=pd.to_datetime(["2026-03-09","2026-03-10"]))
        fx = Mock(return_value=(Decimal("1300"),dt.date(2026,3,6)))
        result=fill_quote(order,frame,fx_provider=fx)
        fx.assert_called_once_with(dt.date(2026,3,8))
        self.assertEqual(result["p_price"],"123")
        self.assertEqual(result["p_fx"],"1300")
        self.assertIsNone(fill_quote(order,frame.iloc[1:],fx_provider=fx))

    def test_invalid_open_rejected(self):
        order = {"id":"test","region":"kr","placed_at":"2026-02-27T08:00:00Z"}
        frame=pd.DataFrame({"Open":[float("nan")]},index=pd.to_datetime(["2026-03-03"]))
        with self.assertRaises(ValueError):
            fill_quote(order,frame)


class AccountClientTests(unittest.TestCase):
    def client(self, token):
        return AccountClient({"url":"https://example.supabase.co","anon_key":"public"},
                             {"access_token":token,"expires_at":float("inf")})

    def test_tokens_are_per_user(self):
        response=Mock(status_code=200,content=b"{}",json=lambda:{"id":"x"})
        with patch("paper_client.requests.request",return_value=response) as request:
            self.client("user-A").user()
            self.assertEqual(request.call_args.kwargs["headers"]["Authorization"],"Bearer user-A")
            self.client("user-B").user()
            self.assertEqual(request.call_args.kwargs["headers"]["Authorization"],"Bearer user-B")

    def test_settings_upsert_and_favorite_repeat(self):
        response=Mock(status_code=200,content=b"[]",json=lambda:[])
        with patch("paper_client.requests.request",return_value=response) as request:
            client=self.client("user-A")
            client.save_settings("x",{"history_count":500})
            self.assertIn("merge-duplicates",request.call_args.kwargs["headers"]["Prefer"])
            client.favorite("x","kr","005930","005930","Samsung")
            self.assertIn("ignore-duplicates",request.call_args.kwargs["headers"]["Prefer"])

    def test_service_fill_requires_server_key(self):
        client=self.client("user-A")
        with self.assertRaises(AccountError):
            client.rpc("paper_fill_order",{},service=True)
