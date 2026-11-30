"""정배열 완성일의 차트 표시. 이동평균 계산은 관찰 목록과 공유한다."""
import plotly.graph_objects as go

from indicators import alignment_series


def add_alignment_markers(fig, full, visible_dates, boxes, include_120=True):
    series = alignment_series(full, include_120)
    dates = series.index[series["정배열 완성"] & series.index.isin(visible_dates)]
    if not len(dates):
        return
    columns = [c for c in series if c.startswith("MA")]
    details = []
    for date in dates:
        close = float(full.at[date, "Close"])
        in_box = any(date in frame.index and lower <= close <= upper for frame, upper, lower in boxes)
        details.append([*(float(series.at[date, c]) for c in columns),
                        "박스 영역 안" if in_box else "박스 영역 밖"])
    fields = "".join(f"<br>{column[2:]}일선 %{{customdata[{i}]:,.2f}}" for i, column in enumerate(columns))
    hover = ("정배열 최초 완성<br>%{x|%Y-%m-%d}<br>종가 %{y:,.2f}" + fields
             + f"<br>%{{customdata[{len(columns)}]}} (차트 영역과 사후 비교)<extra></extra>")
    fig.add_trace(go.Scatter(
        x=dates, y=full.loc[dates, "Close"], mode="markers+text", text=["G"]*len(dates),
        textfont=dict(color="white", size=9), textposition="middle center",
        marker=dict(symbol="circle", size=15, color="#087f5b", line=dict(color="white", width=1)),
        line=dict(color="#087f5b"), name="정배열 완성", showlegend=True,
        customdata=details, hovertemplate=hover), row=1, col=1)
