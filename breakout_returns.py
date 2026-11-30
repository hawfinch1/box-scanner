"""돌파 확정 다음 관측 봉 시가 진입과 기간별 이후 움직임."""
import numpy as np
import pandas as pd

COLUMNS = ["사례ID", "종목코드", "종목명", "방향", "돌파일", "진입일", "기간(봉)", "판정",
           "비용전 등락률(%)", "비용후 매수수익률(%)", "관측 최대 상승(%)", "관측 최대 하락(%)"]
RETURN_RULE = "next-observed-open-close-h-v1"


def breakout_returns(cases, histories, as_of, *, horizons=(5, 10, 20),
                     buy_fee=0.0, sell_fee=0.0, sell_tax=0.0, slippage=0.0):
    costs = (buy_fee, sell_fee, sell_tax, slippage)
    if any(not np.isfinite(x) or not 0 <= x < 100 for x in costs) or sell_fee + sell_tax >= 100:
        raise ValueError("비용은 0 이상 100% 미만이어야 합니다.")
    records = []
    if cases.empty:
        return pd.DataFrame(columns=COLUMNS)
    for _, case in cases[cases["종료여부"].astype(bool)].iterrows():
        end = pd.Timestamp(case["종료일"])
        if end > pd.Timestamp(as_of):
            continue
        frame = histories.get(case["Key"])
        future = pd.DataFrame() if frame is None else frame.loc[(frame.index > end) & (frame.index <= pd.Timestamp(as_of))]
        for horizon in horizons:
            if not isinstance(horizon, int) or horizon <= 0:
                raise ValueError("기간은 양의 정수여야 합니다.")
            record = {"사례ID": case["사례ID"], "종목코드": case.get("종목코드", case["Key"]),
                      "종목명": case.get("종목명", case["Key"]), "방향": case["방향"],
                      "돌파일": end.date(), "진입일": future.index[0].date() if len(future) else None,
                      "기간(봉)": horizon, "판정": "자료 부족"}
            if len(future) >= horizon:
                window = future.iloc[:horizon]
                values = window[["Open", "High", "Low", "Close"]].to_numpy(float)
                valid_range = ((window.High >= window[["Open", "Close"]].max(axis=1)) &
                               (window.Low <= window[["Open", "Close"]].min(axis=1))).all()
                if np.isfinite(values).all() and (values > 0).all() and valid_range:
                    entry, exit_close = float(window.Open.iloc[0]), float(window.Close.iloc[-1])
                    outlay = entry * (1 + slippage/100) * (1 + buy_fee/100)
                    received = exit_close * (1 - slippage/100) * (1 - (sell_fee + sell_tax)/100)
                    record.update({"판정": "완료", "비용전 등락률(%)": (exit_close/entry-1)*100,
                                   "비용후 매수수익률(%)": (received/outlay-1)*100 if case["방향"] == "상방" else np.nan,
                                   "관측 최대 상승(%)": (window.High.max()/entry-1)*100,
                                   "관측 최대 하락(%)": (window.Low.min()/entry-1)*100})
                else:
                    record["판정"] = "가격 오류"
            records.append(record)
    return pd.DataFrame(records, columns=COLUMNS)


def return_summary(records):
    rows = []
    for (direction, horizon), group in records.groupby(["방향", "기간(봉)"]):
        completed = group[group["판정"] == "완료"]
        column = "비용후 매수수익률(%)" if direction == "상방" else "비용전 등락률(%)"
        values = completed[column].dropna()
        rows.append({"방향": direction, "기간(봉)": horizon, "판정 가능": len(values),
                     "자료 부족·오류": len(group)-len(values), "평균(%)": values.mean(),
                     "중앙값(%)": values.median(), "10% 분위(%)": values.quantile(.1),
                     "90% 분위(%)": values.quantile(.9),
                     "플러스 관측 비중(%)": (values > 0).mean()*100 if len(values) else np.nan})
    return pd.DataFrame(rows)
