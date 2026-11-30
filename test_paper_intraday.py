import unittest
from unittest.mock import Mock
from decimal import Decimal
import pandas as pd

from paper_intraday import parse_quote, intraday_fill_quote


class IntradayTests(unittest.TestCase):
    now = pd.Timestamp('2026-11-30T05:00:00Z')

    def data(self, **changes):
        return dict(itemCode='005930', closePrice='100,000', localTradedAt=self.now.isoformat(),
                    marketStatus='OPEN', tradeStopType={'name':'TRADING'}, tradableStatus='tradable',
                    stockExchangeType={'delayTime':0}, **changes)

    def order(self, side='buy', price=100001, kind='limit'):
        return dict(id='test', region='kr', symbol='005930', side=side, order_kind=kind,
                    limit_price=price, placed_at='2026-11-30T04:59:00Z')

    def test_limit_uses_observed_better_price_and_side_boundaries(self):
        q=parse_quote(self.data(),'kr','005930',self.now)
        self.assertEqual(intraday_fill_quote(self.order(),q,self.now)['p_price'],'100000')
        self.assertIsNone(intraday_fill_quote(self.order(price=99999),q,self.now))
        self.assertEqual(intraday_fill_quote(self.order('sell',100000),q,self.now)['p_price'],'100000')
        self.assertIsNone(intraday_fill_quote(self.order('sell',100001),q,self.now))

    def test_quote_before_order_or_expired_cannot_fill(self):
        q=parse_quote(self.data(),'kr','005930',self.now)
        order=self.order();order['placed_at']='2026-11-30T05:00:01Z'
        self.assertIsNone(intraday_fill_quote(order,q,self.now))
        self.assertIsNone(intraday_fill_quote(self.order(),q,self.now+pd.Timedelta(seconds=181)))

    def test_closed_holiday_halted_delayed_and_future_ticks_cannot_fill(self):
        for changes,now in [({'marketStatus':'CLOSE'},self.now),
                            ({'tradeStopType':{'name':'STOP'}},self.now),
                            ({'stockExchangeType':{'delayTime':15}},self.now),
                            ({'stockExchangeType':{}},self.now),
                            ({'localTradedAt':'2026-11-30T05:01:00Z'},self.now),
                            ({'localTradedAt':'2026-11-30T04:56:59Z'},self.now),
                            ({'localTradedAt':'2026-12-25T05:00:00Z'},pd.Timestamp('2026-12-25T05:00:00Z'))]:
            data=self.data();data.update(changes)
            q=parse_quote(data,'kr','005930',now)
            self.assertFalse(q['eligible'], changes)

    def test_wrong_symbol_and_bad_price_rejected(self):
        with self.assertRaises(ValueError):parse_quote(self.data(),'kr','000000',self.now)
        data=self.data();data['closePrice']='0'
        with self.assertRaises(ValueError):parse_quote(data,'kr','005930',self.now)

    def test_us_dst_session_and_previous_day_fx(self):
        now=pd.Timestamp('2026-11-30T15:00:00Z')
        data=self.data();data.update(reutersCode='AAPL.O',localTradedAt=now.isoformat(),closePrice='200.25')
        q=parse_quote(data,'us','AAPL.O',now)
        self.assertTrue(q['eligible'])
        order=dict(self.order(kind='market'),region='us',symbol='AAPL.O',placed_at='2026-11-30T14:59:00Z')
        fx=Mock(return_value=(Decimal('1300'),pd.Timestamp('2026-11-27').date()))
        result=intraday_fill_quote(order,q,now,fx)
        fx.assert_called_once_with(pd.Timestamp('2026-11-29').date())
        self.assertEqual(result['p_fx'],'1300')
