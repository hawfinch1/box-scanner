"""개별주 장기 일봉. 전체는 공급처에서 확보한 최대 10,000봉을 뜻함."""
import ast
import datetime as dt
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import requests

import box

HISTORY_LIMIT = 10000
HISTORY_COUNTS = (120, 250, 500, 1250, 2500, 5000, 0)


def parse_kr_history(text):
    # 공급처 응답은 작은따옴표를 쓰는 배열 형식임. eval 대신 리터럴만 허용함.
    records = ast.literal_eval(text.strip())
    if not isinstance(records, list) or len(records) < 2:
        raise ValueError("장기 시세 자료가 없습니다.")
    if records[0][:6] != ['날짜', '시가', '고가', '저가', '종가', '거래량']:
        raise ValueError("장기 시세 응답 형식이 바뀌었습니다.")
    frame = pd.DataFrame([row[:6] for row in records[1:]],
                         columns=['Date', 'Open', 'High', 'Low', 'Close', 'Volume'])
    frame['Date'] = pd.to_datetime(frame.Date.astype(str), format='%Y%m%d', errors='coerce')
    frame = frame.set_index('Date')
    return frame


def clean_history(frame):
    frame = frame.copy().sort_index()
    columns = ['Open', 'High', 'Low', 'Close', 'Volume']
    frame[columns] = frame[columns].apply(pd.to_numeric, errors='coerce')
    valid = (~frame.index.isna() & np.isfinite(frame[columns]).all(axis=1)
             & (frame[columns] > 0).all(axis=1)
             & (frame.High >= frame[['Open','Close']].max(axis=1))
             & (frame.Low <= frame[['Open','Close']].min(axis=1)) & (frame.High >= frame.Low))
    excluded = int((~valid).sum())
    result = frame.loc[valid]
    duplicates = int(result.index.duplicated(keep='last').sum())
    result = result.loc[~result.index.duplicated(keep='last')].tail(HISTORY_LIMIT+250)
    if result.empty:
        raise ValueError("유효한 장기 일봉이 없습니다.")
    result.attrs.update(excluded_bars=excluded, duplicate_bars=duplicates)
    return result


def fetch_long_history(region, key):
    if region == 'kr':
        try:
            response = requests.get('https://api.finance.naver.com/siseJson.naver',
                params={'symbol':key, 'requestType':1, 'startTime':'19700101',
                        'endTime':dt.datetime.now(ZoneInfo('Asia/Seoul')).strftime('%Y%m%d'),
                        'timeframe':'day'},
                headers={'User-Agent':'Mozilla/5.0','Referer':'https://finance.naver.com/'}, timeout=(5,20))
            response.raise_for_status()
            frame = clean_history(parse_kr_history(response.text))
            frame.attrs['history_source'] = '네이버 날짜 범위 일봉'
            return frame
        except (requests.RequestException, ValueError, SyntaxError, TypeError, IndexError):
            frame = box.fetch_krx(key, HISTORY_LIMIT+250)
            source = '네이버 차트 대체 조회 · 장기 자료 조회 실패'
    else:
        frame = box.fetch_us(key, HISTORY_LIMIT+250)
        source = '네이버 해외주식 일봉'
    if frame is None or frame.empty:
        raise ValueError('장기 일봉을 받지 못했습니다. 잠시 후 다시 조회하세요.')
    frame = clean_history(frame)
    frame.attrs['history_source'] = source
    return frame


def shown_history(bars, count):
    if count not in HISTORY_COUNTS:
        raise ValueError('지원하지 않는 표시 기간입니다.')
    return bars if count == 0 else bars.tail(count)
