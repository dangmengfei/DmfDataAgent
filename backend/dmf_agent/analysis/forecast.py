"""趋势预测模型（analysis_forecast，2026-11-19 P2）。

二次指数平滑（Holt 线性趋势，纯 Python）：水平项 + 趋势项双分量递推，
外推未来 N 期点估计。只依赖 `{columns, rows}`。

**估算纪律**：summary/insight_lines 必须含「估算」字样，data 带 `estimated: true`；
置信区间零依赖不可靠，只给点估计 + 平滑参数透明的模型说明；样本 < 4 期返回 ok=false
（趋势分量无法稳定初始化）。
"""

from __future__ import annotations

from typing import Any, Dict, List, Tuple

from dmf_agent.analysis.base import (
    AnalysisResult,
    AnalysisModel,
    column_values,
    numeric_columns,
    register_model,
)

_MIN_POINTS = 4
# Holt 平滑系数（固定值：零依赖下不做网格搜索，参数透明优于伪自动）
_ALPHA = 0.5  # 水平项
_BETA = 0.3   # 趋势项
_MAX_HORIZON = 12


def _holt(values: List[float], horizon: int) -> Tuple[float, List[float]]:
    """Holt 线性趋势：返回 (末水平, 未来 horizon 期预测列表)。"""
    level = values[0]
    trend = values[1] - values[0] if len(values) > 1 else 0.0
    for v in values[1:]:
        prev_level = level
        level = _ALPHA * v + (1 - _ALPHA) * (level + trend)
        trend = _BETA * (level - prev_level) + (1 - _BETA) * trend
    return level, [
        level + trend * (i + 1) for i in range(horizon)
    ]


class ForecastModel(AnalysisModel):
    name = "analysis_forecast"
    description = (
        "趋势预测：用 Holt 二次指数平滑外推指标未来 N 期（点估算，非精确预测）。"
        "适用于「未来会怎样/下期大概多少」类问题；需要 ≥4 期历史，输出必须视为估算。"
    )
    input_schema = {
        "type": "object",
        "properties": {
            "metric": {"type": "string", "description": "目标数值列名；缺省取首个数值列"},
            "horizon": {"type": "integer", "description": "预测期数（默认 3，上限 12）"},
        },
    }

    def analyze(self, query_result: Dict[str, Any], params: Dict[str, Any]) -> AnalysisResult:
        metric = str(params.get("metric") or "")
        if not metric:
            cols = numeric_columns(query_result)
            if not cols:
                return AnalysisResult(
                    ok=False, model=self.name, summary="", error="结果集中无可分析的数值列"
                )
            metric = cols[0]
        values = column_values(query_result, metric)
        if len(values) < _MIN_POINTS:
            return AnalysisResult(
                ok=False,
                model=self.name,
                summary="",
                error=f"样本不足（{len(values)} 期，预测需要 ≥{_MIN_POINTS} 期历史）",
            )
        horizon = max(1, min(int(params.get("horizon") or 3), _MAX_HORIZON))
        level, forecasts = _holt(values, horizon)
        rounded = [round(v, 4) for v in forecasts]
        change_note = ""
        if forecasts and values:
            delta = forecasts[-1] - values[-1]
            change_note = f"，末一期估算较当前{'上升' if delta > 0 else '下降'}约 {round(abs(delta), 4)}"
        summary = (
            f"{metric} 未来 {horizon} 期估算（Holt 平滑，α={_ALPHA}/β={_BETA}，历史 {len(values)} 期）："
            f"{rounded}。这是基于历史趋势的**估算**，不是承诺值{change_note}。"
        )
        insight_lines = [
            summary,
            f"估算方法：Holt 二次指数平滑（水平 α={_ALPHA}，趋势 β={_BETA}），"
            "假设历史趋势延续；结构性变化（促销/政策）不在估算范围内。",
        ]
        return AnalysisResult(
            ok=True,
            model=self.name,
            summary=summary,
            data={
                "type": "forecast",
                "metric": metric,
                "estimated": True,
                "history": [round(v, 4) for v in values],
                "forecast": rounded,
                "alpha": _ALPHA,
                "beta": _BETA,
                "level": round(level, 4),
            },
            insight_lines=insight_lines,
            warnings=[
                "预测为零依赖统计估算（Holt 平滑），未含置信区间；重大外部事件会使估算失效。",
            ],
        )


forecast_model = ForecastModel()
register_model(forecast_model)
