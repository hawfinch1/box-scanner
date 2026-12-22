"""Account scoped post-trade research. All time columns in New York local time."""

from io import BytesIO

import pandas as pd
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from minute_replay import MIN
from minute_store import CAL, NY, bounds, read


def account_rows(client, user_id):
    orders = {o["id"]: o for o in client.rpc("paper_auto_history")}
    lots = client.rows(
        "paper_auto_lots", params={"user_id": "eq." + user_id, "closed": "not.is.null"}
    )
    return joined(orders, lots)


def joined(orders, lots):
    out = []
    for lot in lots:
        b, o = orders.get(lot["id"]), orders.get(lot["closed"])
        if not b or not o:
            continue
        out.append(
            {
                "symbol": b["code"],
                "buy": b["placed_at"],
                "sell": o["placed_at"],
                "price": lot["entry"],
                "exit": o["price"],
                "lo": lot["lo"],
                "strategy": lot["strategy"],
                "reason": o.get("reason") or o.get("message") or "",
                "qty": lot["qty"],
                "pnl": o["realized_pnl"] * lot["qty"] / o["quantity"],
                "fill": o["fill_date"],
                "version": "반등 v5"
                if lot.get("rebound_half_r") is not None
                else {"하단 반등": "v5 이전", "하단 접근": "폐지된 하단 접근"}.get(
                    lot["strategy"], "세부 버전 미기록"
                ),
            }
        )
    return out


def excursions(trades, source="yahoo"):
    records = []
    for lot in trades:
        s = lot["symbol"]
        bars = read(s, "1m", source)
        t = pd.Timestamp(lot["sell"]).tz_convert(NY).floor("min")
        start = pd.Timestamp(lot["buy"]).tz_convert(NY).floor("min")
        d = pd.Timestamp(lot["fill"])
        op, cl = bounds(d)
        forced = "강제" in lot["reason"] or "청산" in lot["reason"]
        if not op <= t < cl:
            t = cl - MIN
        row = dict(
            **lot,
            forced=forced,
            weekday=start.day_name(),
            hour=start.hour,
            usd=(lot["exit"] - lot["price"]) * lot["qty"],
            minutes=0,
        )
        if len(bars):
            occupied = bars.loc[(bars.index > start) & (bars.index < t)]
            row["minutes"] = len(occupied)
            if len(occupied):
                row.update(
                    peak=occupied.High.max() / lot["price"] - 1,
                    trough=occupied.Low.min() / lot["price"] - 1,
                    giveback=(occupied.High.max() - lot["exit"]) / lot["price"],
                )
            after = bars.loc[(bars.index > t) & (bars.index < cl)]
            row["post_bars"] = len(after)
            row["expected"] = int((cl - t) // MIN) - 1
            if len(after):
                row.update(
                    reclaim=bool(after.Close.max() >= lot["lo"]),
                    recover=bool(after.Close.max() >= lot["price"]),
                    adverse=after.Low.min() / lot["exit"] - 1,
                )
            times = {"30min": t + 30 * MIN, "close": cl - MIN}
            for n in (1, 3, 5):
                times[f"d{n}"] = bounds(CAL.session_offset(d, n))[1] - MIN
            for label, stamp in times.items():
                if label == "30min" and stamp >= cl or stamp <= t:
                    continue
                if stamp in bars.index:
                    row[label] = bars.at[stamp, "Close"] / lot["exit"] - 1
        records.append(row)
    df = pd.DataFrame(records)
    for k in ("buy", "sell"):
        if k in df:
            df[k] = pd.to_datetime(df[k], format="mixed", utc=True)
    return df


def metrics(result):
    curve = result["curve"]
    if curve.empty:
        raise ValueError("해당 기간의 정규장 분봉이 없음")
    cap = result["settings"].capital.iloc[0]
    pnl = result["fills"].get("pnl", pd.Series(dtype=float)).dropna()
    wins, losses = pnl[pnl > 0].sum(), -pnl[pnl < 0].sum()
    asset = curve.asset
    return {
        "총수익률(%)": round((asset.iloc[-1] / cap - 1) * 100, 3),
        "매도": len(pnl),
        "승률(%)": round((pnl > 0).mean() * 100, 2) if len(pnl) else None,
        "실현손익(원)": round(pnl.sum()),
        "평가손익(원)": round(asset.iloc[-1] - cap - pnl.sum()),
        "MDD(%)": round((asset / asset.cummax().clip(lower=cap) - 1).min() * 100, 3),
        "Profit Factor": round(wins / losses, 3) if losses else None,
        "미청산": len(result["positions"]),
    }


def breakdown(df, keys):
    if "pnl" not in df:
        return {}
    sold = df.dropna(subset=["pnl"]).copy()
    if "time" in sold:
        sold["month"] = sold.time.dt.strftime("%Y-%m")
        sold["weekday"] = sold.time.dt.day_name()
        sold["hour"] = sold.time.dt.hour
    aggregations = {
        "건수": ("pnl", "size"),
        "승률_pct": ("pnl", lambda a: 100 * (a > 0).mean()),
        "원화손익": ("pnl", "sum"),
    }
    if "usd" in sold:
        aggregations["달러가격손익"] = ("usd", "sum")
    return {
        k: sold.groupby(k, dropna=False).agg(**aggregations).reset_index()
        for k in keys
        if k in sold
    }


LABELS = {
    "symbol": "종목",
    "price": "가격($)",
    "exit": "매도가($)",
    "buy": "매수 시각",
    "sell": "매도 시각",
    "fill": "매도일",
    "day": "거래일",
    "qty": "수량",
    "strategy": "전략",
    "version": "버전",
    "reason": "사유",
    "time": "체결 시각",
    "forced": "정리매도",
    "pnl": "실현손익(원)",
    "usd": "달러 가격손익",
    "peak": "최대상승률",
    "trough": "최대하락률",
    "giveback": "고점 대비 반납",
    "minutes": "보유 관측분",
    "post_bars": "이후 관측분",
    "expected": "이후 전체분",
    "reclaim": "하단회복",
    "recover": "매수가회복",
    "adverse": "매도후 최대하락률",
    "close": "당일 종가",
    "d1": "1일 후",
    "d3": "3일 후",
    "d5": "5일 후",
    "weekday": "요일",
    "hour": "시간대",
    "score": "품질점수",
    "side": "구분",
    "asset": "총자산",
    "cash": "현금",
    "lo": "하단",
    "hi": "상단",
    "issue": "상태",
    "rows": "행 수",
    "fx": "환율",
    "month": "월",
    "30min": "30분 후",
    "limit": "최대 보유일",
    "cost": "취득금액(원)",
    "entry": "진입가($)",
    "start": "시작일",
    "end": "종료일",
    "capital": "초기 자산",
    "allocation": "매수 한도",
    "target": "익절(%)",
    "reserve": "현금(%)",
    "stop": "손절(%)",
    "maturity": "보유일",
    "fee": "수수료(%)",
    "slip": "체결 오차(%)",
    "trail": "추적(%)",
    "enhanced": "돌파 강화",
    "strategies": "전략 구성",
    "rebound_partial": "1R 절반 매도",
    "min_turnover_usd": "최소 거래대금($)",
    "upper_alignment_120": "정배열 120일선 포함",
    "rebound_min_r": "최소 기대손익비(R)",
    "upper_retest": "상단 재확인",
    "psq_reference": "PSQ 하락 기준",
}


KRW_COLUMNS = {
    "가격(원)",
    "진입가(원)",
    "하단(원)",
    "상단(원)",
    "KODEX 200(원)",
    "asset",
    "cash",
    "pnl",
    "원화손익",
    "QQQ",
    "cost",
    "capital",
    "allocation",
    "실현손익(원)",
    "평가손익(원)",
    "fx",
    "fixed_fx",
}
USD_COLUMNS = {
    "price",
    "exit",
    "entry",
    "usd",
    "달러가격손익",
    "lo",
    "hi",
    "Open",
    "High",
    "Low",
    "Close",
}


def display(frame):
    frame = frame.copy()
    for col in frame:
        if isinstance(frame[col].dtype, pd.DatetimeTZDtype):
            frame[col] = frame[col].dt.tz_convert(NY).dt.tz_localize(None)
    return frame.rename(columns=LABELS)


def workbook(tables):
    stream = BytesIO()
    with pd.ExcelWriter(stream, engine="openpyxl") as writer:
        for name, frame in tables.items():
            if not len(frame.columns):
                continue
            public = display(frame)
            for i in range(0, max(len(public), 1), 1000000):
                title = name[:24] + (str(i // 1000000 + 1) if i else "")
                public.iloc[i : i + 1000000].to_excel(
                    writer, index=False, sheet_name=title
                )
                sheet = writer.sheets[title]
                sheet.freeze_panes = "B2"
                sheet.auto_filter.ref = sheet.dimensions
                for cell in sheet[1]:
                    cell.fill = PatternFill("solid", fgColor="193854")
                    cell.font = Font(color="FFFFFF", bold=True)
                    sheet.column_dimensions[get_column_letter(cell.column)].width = {
                        "설명": 90,
                        "사유": 36,
                        "전략 구성": 42,
                        "상태": 35,
                    }.get(cell.value, 23)
                for row in sheet.iter_rows(min_row=2):
                    for cell in row:
                        if cell.data_type == "f":
                            cell.data_type = "s"
                        if frame.columns[cell.column - 1] in (
                            "peak",
                            "trough",
                            "giveback",
                            "adverse",
                            "30min",
                            "close",
                            "d1",
                            "d3",
                            "d5",
                        ):
                            cell.number_format = "0.00%"
                        elif frame.columns[cell.column - 1] in KRW_COLUMNS:
                            cell.number_format = "#,##0"
                        elif frame.columns[cell.column - 1] in USD_COLUMNS:
                            cell.number_format = "#,##0.00"
    return stream.getvalue()
