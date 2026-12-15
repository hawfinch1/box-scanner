"""Nasdaq paper strategy. Prices are Decimal so equality at a trigger is exact."""
from decimal import Decimal as D

import pandas as pd
import box
from indicators import indicators

TARGETS = (1.5, 2.0, 3.0, 3.5)
RULES_VERSION = "lower-rebound-wick-v3"

LOWER_CONFIRMATION = D('1.005')


def candidate(history, day, price, volume):
    # history is immutable, pre-filtered to sessions strictly before day.
    if len(history) < 120 or volume is None:
        return None
    recent = history.Close.iloc[-29:]
    if max(recent.max(), price) > min(recent.min(), price) * 1.15 + 1e-9:
        return None
    bar = pd.DataFrame([dict(Close=price, High=price, Low=price, Open=price, Volume=volume)],
                       index=[pd.Timestamp(day)])
    frame = pd.concat([history.tail(119), bar])
    found = box.detect_box(frame, box.BoxParams(min_days=30, max_days=120, max_width_pct=15,
                           min_touches=3, min_daily_vol_pct=.3))
    if found and found['avg_value'] >= 5_000_000:
        lower, upper = found['lower'], found['upper']
        completed = history.loc[history.index >= pd.Timestamp(found['start'])]
        # The live bar is used for the close-based scan, never as a confirmed wick.
        wicks = completed.Low[(completed.Low > 0) & (completed.Low < lower)
                              & (completed.Low < completed[['Open', 'Close']].min(axis=1))]
        return lower, upper, wicks.min() if not wicks.empty else None


def trends(history):
    flags = indicators(history, include_120=True)
    rising = flags['Supertrend'].startswith('상승')
    upper = rising and flags['골든크로스'] in ('오늘 완성','유지') and all(
        flags[f'{n}일선 방향']=='상승' for n in (20,60))
    lower = rising and flags['데드크로스']=='미충족'
    return upper, lower


def entries(previous, price, lo, hi, flags, rebound_low):
    upper, lower = flags
    if upper and previous < hi*D('1.02') <= price:
        yield '상단 돌파'
    line = lo*LOWER_CONFIRMATION
    if lower and previous > line >= price > lo:
        yield '하단 접근'
    if lower and rebound_low is not None:
        rebound_line = rebound_low*LOWER_CONFIRMATION
        if rebound_low <= previous < rebound_line <= price < hi:
            yield '하단 반등'


def decision(lot, price, volume, prior_volume, volume_failed, last_session):
    if last_session:
        return '20거래일 만기'
    if lot['strategy'] != '상단 돌파':
        if lot['strategy'] == '하단 반등' and price <= D(str(lot['lo']))*D('.99'):
            return '하단 1% 이탈'
        return '박스 상단 도달' if price >= D(str(lot['hi'])) else None
    ratio = price/D(str(lot['entry']))
    if ratio >= D('1.10'):
        return '10% 익절'
    if price <= D(str(lot['hi'])):
        return '박스 재진입'
    if lot['extended']:
        floor = min(D('3'), D(str(lot['target'])))
        if ratio < 1+floor/100:
            return f'{floor:g}% 수익 방어'
        return '거래량 유지 실패' if volume_failed else None
    if ratio >= 1+D(str(lot['target']))/100:
        if volume is None or not prior_volume:
            return None
        return '익절 보류' if volume >= D('2.5')*int(prior_volume) else '1차 익절'
