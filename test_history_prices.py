import unittest
from unittest.mock import patch, Mock
import pandas as pd

from history_prices import parse_kr_history, clean_history, fetch_long_history, shown_history


class LongHistoryTests(unittest.TestCase):
    def test_date_range_payload_and_invalid_bar_exclusion(self):
        text="[['날짜','시가','고가','저가','종가','거래량','외국인소진율'],['20060315',100,110,90,105,10,0],['20060316',0,0,0,100,20,0],['20060317',100,110,90,105,0,0]]"
        frame=clean_history(parse_kr_history(text))
        self.assertEqual(str(frame.index[0].date()),'2006-03-15')
        self.assertEqual(len(frame),1)
        self.assertEqual(frame.attrs['excluded_bars'],2)

    def test_display_can_show_more_than_old_limit_and_all(self):
        bars=pd.DataFrame({'Close':range(5106)},index=pd.bdate_range('2000-01-01',periods=5106))
        self.assertEqual(len(shown_history(bars,2500)),2500)
        self.assertEqual(len(shown_history(bars,5000)),5000)
        self.assertEqual(len(shown_history(bars,0)),5106)
        self.assertEqual(shown_history(bars,0).index[0],bars.index[0])

    def test_extended_kr_fetch_uses_date_range_source(self):
        response=Mock(raise_for_status=lambda:None,text="[['날짜','시가','고가','저가','종가','거래량'],['20060315',100,110,90,105,10]]")
        with patch('history_prices.requests.get',return_value=response) as get:
            frame=fetch_long_history('kr','088980')
        self.assertEqual(len(frame),1)
        self.assertEqual(get.call_args.kwargs['params']['startTime'],'19700101')
        self.assertNotIn('실패',frame.attrs['history_source'])

    def test_failed_long_fetch_discloses_limited_fallback(self):
        frame=pd.DataFrame({'Open':[100],'High':[110],'Low':[90],'Close':[105],'Volume':[10]},index=pd.to_datetime(['2026-01-01']))
        with patch('history_prices.requests.get',side_effect=ValueError('bad')),patch('history_prices.box.fetch_krx',return_value=frame):
            result=fetch_long_history('kr','088980')
        self.assertIn('장기 자료 조회 실패',result.attrs['history_source'])
