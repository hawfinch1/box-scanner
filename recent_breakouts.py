"""직전 박스 대비 최신 확정 종가 이탈 검색."""
from math import isfinite

import box
from history_cases import _thresholds


def base_breakout_metrics(prices, box_days, ma_days):
    """돌파일까지의 시세로 박스 형성 전 낙폭, 이평선 방향, 상대 거래량을 계산."""
    start = len(prices) - 1 - box_days
    if start < 60 or len(prices) < ma_days + 20:
        return None
    close = prices.Close
    peak = close.iloc[start - 60:start].max()
    box_start = close.iloc[start]
    current_ma = close.iloc[-ma_days:].mean()
    past_ma = close.iloc[-ma_days - 20:-20].mean()
    usual_volume = prices.Volume.iloc[-21:-1].mean()
    if not all(isfinite(value) and value > 0 for value in
               (peak, box_start, current_ma, past_ma, usual_volume, close.iloc[-1], prices.Volume.iloc[-1])):
        return None
    return {
        "decline": (1 - box_start / peak) * 100,
        "ma_change": (current_ma / past_ma - 1) * 100,
        "ma": current_ma,
        "volume_ratio": prices.Volume.iloc[-1] / usual_volume,
    }


def base_breakouts(rows, prices_by_code, ma_days, min_decline, min_volume_ratio):
    found = []
    for row in rows:
        prices = prices_by_code.get(row["종목코드"])
        if row["방향"] != "상방" or prices is None:
            continue
        metrics = base_breakout_metrics(prices, row["직전 박스기간"], ma_days)
        if (metrics and metrics["decline"] + 1e-9 >= min_decline and metrics["ma_change"] >= -1.0 - 1e-9
                and row["확정 종가"] >= metrics["ma"] and metrics["volume_ratio"] >= min_volume_ratio):
            found.append({**row, "박스 전 낙폭(%)": round(metrics["decline"], 2),
                          f"{ma_days}일선 20일 변화(%)": round(metrics["ma_change"], 2),
                          "돌파 거래량(배)": round(metrics["volume_ratio"], 2)})
    return found


def latest_breakouts(histories, listing, params, ma, min_value, value_div, previous, latest, band):
    names = listing.set_index("Key")
    rows = []
    for key, df in histories.items():
        if len(df) < params.min_days + 1 or tuple(df.index[-2:]) != (previous, latest):
            continue
        before = df.iloc[:-1]
        close = df.Close.iloc[-1]
        # 직전 종가는 반드시 직전 박스 안에 있으므로 작은 등락은 미리 제외 가능.
        _, _, possible_up, possible_down = _thresholds(before.Close.iloc[-1], before.Close.iloc[-1], "v2", band)
        if not (possible_up(close) or possible_down(close)):
            continue
        case = box.detect_box(before, params)
        if not case or case["avg_value"] < min_value * value_div or box.ma_check(before, ma) is None:
            continue
        upper, lower = case["upper"], case["lower"]
        _, _, up, down = _thresholds(upper, lower, "v2", band)
        if up(close) or down(close):
            boundary = upper if up(close) else lower
            rows.append({"종목명": names.at[key,"Name"], "종목코드": names.at[key,"Code"],
                         "방향": "상방" if up(close) else "하방", "돌파일": latest.date(),
                         "직전 박스기간": case["days"], "상단": upper, "하단": lower,
                         "확정 종가": close, "경계 대비(%)": round((close/boundary-1)*100, 2)})
    return sorted(rows, key=lambda row: abs(row["경계 대비(%)"]), reverse=True)
