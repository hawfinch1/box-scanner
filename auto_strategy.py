"""Nasdaq paper strategy. Prices are Decimal so equality at a trigger is exact."""
from decimal import Decimal as D

import pandas as pd
import box
from indicators import indicators

TARGETS = (1.5, 2.0, 3.0, 3.5)
RULES_VERSION = "nasdaq-d-support-v10"
LIVE_MIN_TURNOVER_USD = 2_500_000
D_MIN_TURNOVER_USD = 1_250_000
D_STOP_TAG = "지지선 −1.5% 손절"
AUTO_BUY_ORDER = "entry_order:paper_orders!paper_auto_lots_id_fkey(message)"

LOWER_CONFIRMATION = D('1.005')


def candidate(history, day, price, volume, *, min_value=5_000_000):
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
    if found and found['avg_value'] >= min_value:
        lower, upper = found['lower'], found['upper']
        completed = history.loc[history.index >= pd.Timestamp(found['start'])]
        # The live bar is used for the close-based scan, never as a confirmed wick.
        wicks = completed.Low[(completed.Low > 0) & (completed.Low < lower)
                              & (completed.Low < completed[['Open', 'Close']].min(axis=1))]
        return lower, upper, wicks.min() if not wicks.empty else None


def repeated_support(closes, lower, upper):
    touch = closes <= lower + .2 * (upper - lower)
    lows = closes[touch].groupby((~touch).cumsum()[touch]).min()
    return float(lows.median()) if len(lows) >= 2 else None


def repeated_support_box(history, day, price, volume, min_value):
    if len(history) < 120 or volume is None:
        return None
    recent = history.Close.tail(19)
    if max(recent.max(), price) > min(recent.min(), price) * 1.15 + 1e-9:
        return None
    bar = pd.DataFrame([dict(Close=price, Volume=volume)], index=[pd.Timestamp(day)])
    found = box.detect_box(pd.concat([history.tail(119), bar]), box.BoxParams(
        min_days=20, max_days=120, max_width_pct=15, min_touches=2, min_daily_vol_pct=.3))
    if found and found["avg_value"] >= min_value:
        closes = history.loc[history.index >= pd.Timestamp(found["start"]), "Close"]
        support = repeated_support(closes, found["lower"], found["upper"])
        if support is not None:
            return D(str(support)), D(str(found["upper"]))


# Preserve the domestic worker's established entry point.
domestic_support_box = repeated_support_box


def trends(history, *, upper_include_120=True):
    flags = indicators(history, include_120=True)
    upper_flags = flags if upper_include_120 else indicators(history, include_120=False)
    rising = flags['Supertrend'].startswith('상승')
    upper = rising and upper_flags['골든크로스'] in ('오늘 완성','유지') and all(
        flags[f'{n}일선 방향']=='상승' for n in (20,60))
    lower = rising and flags['데드크로스']=='미충족'
    return upper, lower


def rebound_signal(before, minute, price, high, low):
    """Confirm two consecutive minutes using the last observed price in each."""
    line = low * LOWER_CONFIRMATION
    if before is None:
        return (minute, price, low <= price < line, 0), False
    last_minute, last_price, armed, closes = before
    if price < low:
        return (minute, price, False, 0), False
    if price < line:
        return (minute, price, True, 0), False
    if minute == last_minute:
        return (minute, price, armed, closes), False
    consecutive = minute - last_minute == pd.Timedelta(minutes=1)
    closes = (closes + 1 if last_price >= line else 0) if armed and consecutive else 0
    if not consecutive or closes >= 2:
        return (minute, price, False, 0), consecutive and closes == 2 and price < high
    return (minute, price, armed, closes), False


def rebound_stop_pct(lot):
    message = (lot.get("entry_order") or {}).get("message") or ""
    return D("1.5") if D_STOP_TAG in message.split(" · ") else D("1")


def rebound_stop(lot):
    return D(str(lot['lo'])) * (1 - rebound_stop_pct(lot) / 100)


def rebound_levels(lot):
    entry = D(str(lot['entry']))
    stop = rebound_stop(lot)
    risk = entry - stop
    return stop, entry + risk/2, entry + risk


def decision(lot, price, volume, prior_volume, volume_failed, last_session, sessions=None):
    if last_session:
        return '20거래일 만기'
    if lot['strategy'] != '상단 돌파':
        if lot['strategy'] == '하단 반등' and price <= rebound_stop(lot):
            return f'하단 {rebound_stop_pct(lot):g}% 이탈'
        if lot['strategy'] == '하단 반등' and lot.get('rebound_half_r') is not None:
            _, _, take_profit = rebound_levels(lot)
            if price >= take_profit:
                return '+1R 전량 익절'
            if sessions is not None and sessions > 3 and not lot['rebound_half_r']:
                return '3거래일 +0.5R 미도달'
            return None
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
