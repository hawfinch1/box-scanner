import unittest
from decimal import Decimal

from paper_portfolio import estimate_order, position_totals, order_rows


class PortfolioTests(unittest.TestCase):
    def test_us_estimate_converts_once_and_floors_buying_power(self):
        result = estimate_order('201.25', '1334.9', 3, 1000000)
        self.assertEqual(result['local_amount'], Decimal('603.75'))
        self.assertEqual(result['krw_amount'], Decimal('805945.875'))
        self.assertEqual(result['buying_power'], 3)

    def test_position_profit_and_average_cost(self):
        result = position_totals(900000, 10, 100, 1000)
        self.assertEqual(result['평균 매입단가(원)'], 90000)
        self.assertEqual(result['평가손익(원)'], 100000)
        self.assertAlmostEqual(result['수익률(%)'], 100/9)

    def test_zero_cash_is_valid_and_invalid_quotes_rejected(self):
        self.assertEqual(estimate_order(100, 1, 1, 0)['buying_power'], 0)
        for price in [0, -1, 'NaN', 'Infinity']:
            with self.assertRaises(ValueError):
                estimate_order(price, 1, 1, 100)

    def test_order_currency_amount_and_pending_is_not_zero_fill(self):
        order = dict(id='a', region='us', name='Apple', code='AAPL', side='buy',
                     status='filled', quantity=3, price='201.25', fx_rate='1334.9',
                     placed_at='2026-11-30T00:00:00Z')
        rows = order_rows([order, dict(order, status='pending', price=None, fx_rate=None)])
        self.assertEqual(rows[0]['체결가'], '$201.25')
        self.assertAlmostEqual(rows[0]['체결금액(원)'], 805945.875)
        self.assertIsNone(rows[1]['체결금액(원)'])
        self.assertEqual(rows[1]['체결가'], '미체결')
