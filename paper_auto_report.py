"""Account-scoped automatic trade analysis and Excel download."""
from collections import defaultdict
from decimal import Decimal
from io import BytesIO

import pandas as pd
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter


def trade_report(orders):
    fills = []
    for order in orders:
        sold = order["side"] == "sell"
        quantity, auto_quantity = int(order["quantity"]), int(order["auto_quantity"])
        price, rate = Decimal(str(order["price"])), Decimal(str(order["fx_rate"]))
        pnl = Decimal(str(order["realized_pnl"])) if order["realized_pnl"] is not None else None
        auto_pnl = (pnl * auto_quantity / quantity).quantize(Decimal("0.0001")) if pnl is not None else None
        fills.append({
            "체결 시각(KST)": pd.Timestamp(order["placed_at"]).tz_convert("Asia/Seoul").to_pydatetime().replace(tzinfo=None),
            "종목명": order["name"], "종목코드": order["code"],
            "구분": "매도" if sold else "매수", "전략": " · ".join(order["strategies"]),
            "체결 수량": quantity, "자동매매 수량": auto_quantity, "체결가(USD)": price,
            "적용 환율": rate, "환율 기준일": order["fx_date"], "체결금액(원)": price * rate * quantity,
            "자동매매 실현손익(원)": auto_pnl, "전체 주문 실현손익(원)": pnl,
            "체결 사유": order["reason"] or "사유 미기록", "주문번호": order["id"],
        })
    by_strategy, by_reason = defaultdict(list), defaultdict(list)
    sales = []
    for fill in fills:
        pnl = fill["자동매매 실현손익(원)"]
        if pnl is None:
            continue
        sales.append(pnl)
        by_strategy[fill["전략"]].append(pnl)
        by_reason[fill["체결 사유"]].append(pnl)
    strategy = [{"전략": label, **_summary(values)} for label, values in sorted(by_strategy.items())]
    reasons = [{"체결 사유": label, **_summary(values)} for label, values in
               sorted(by_reason.items(), key=lambda group: (-len(group[1]), group[0]))]
    return _summary(sales), strategy, reasons, fills


def _summary(values):
    wins, losses = sum(value > 0 for value in values), sum(value < 0 for value in values)
    return {"매도 체결": len(values), "수익": wins, "손실": losses, "보합": len(values)-wins-losses,
            "실현손익(원)": sum(values, Decimal(0))}


def report_xlsx(summary, strategy, reasons, fills):
    workbook = Workbook()
    workbook.remove(workbook.active)
    for name, rows in (("전체 요약", [summary]), ("전략별", strategy), ("매도 사유별", reasons), ("전체 체결", fills)):
        sheet = workbook.create_sheet(name)
        if not rows:
            sheet.append(["해당 체결 없음"])
            continue
        headers = list(rows[0])
        sheet.append(headers)
        for record in rows:
            sheet.append([record[header] for header in headers])
        sheet.freeze_panes = "B2"
        sheet.auto_filter.ref = sheet.dimensions
        for column, header in enumerate(headers, 1):
            sheet.column_dimensions[get_column_letter(column)].width = (
                39 if header == "주문번호" else 28 if header in ("체결 사유", "종목명", "전략") else 24
            )
            heading = sheet.cell(1, column)
            heading.fill = PatternFill("solid", fgColor="284862")
            heading.font = Font(bold=True, color="FFFFFF")
            for row in range(2, sheet.max_row + 1):
                cell = sheet.cell(row, column)
                if isinstance(cell.value, str):
                    cell.data_type = "s"
                elif header.endswith("(원)"):
                    cell.number_format = "#,##0;[Red]-#,##0;0"
                elif header in ("체결가(USD)", "적용 환율"):
                    cell.number_format = "#,##0.00##"
                elif header == "체결 시각(KST)":
                    cell.number_format = "yyyy-mm-dd hh:mm:ss"
    workbook["전체 요약"].append([])
    workbook["전체 요약"].append(["자동매매 수량이 섞인 강제청산은 주문 손익을 자동매매 수량 비율로 배분함."])
    workbook["전체 요약"].append(["미청산 보유분의 평가손익은 제외함. 복수 전략이 함께 청산되면 묶어서 집계함."])
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()
