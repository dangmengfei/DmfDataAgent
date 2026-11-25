"""漏斗转化分析模型（analysis_funnel，2026-11-19 P2）。

按步骤顺序计算各步转化率与流失：输入为**各步骤已聚合的规模值**（params.steps 有序
列表，元素 {label, value}，来自 skill 编排/上游步骤），或从结果集按 params.step_column
有序维值 + params.metric 聚合。

口径纪律：转化率 = 后一步 / 前一步（漏斗假设**同一批对象**逐级过滤——步骤数据来自
不同查询时，跨步骤对象一致性由调用方保证，warnings 如实声明）；不做路径展开（事件级
路径分析走 Skill 包或专用底表）。
"""

from __future__ import annotations

from typing import Any, Dict, List

from dmf_agent.analysis.base import AnalysisResult, AnalysisModel, register_model

_MIN_STEPS = 2


class FunnelModel(AnalysisModel):
    name = "analysis_funnel"
    description = (
        "漏斗转化分析：按步骤顺序计算各步转化率与流失。输入有序步骤值"
        "（step_column+metric 从结果集聚合，或直接给各步规模）；"
        "步骤口径须为同一批对象的逐级过滤。"
    )
    input_schema = {
        "type": "object",
        "properties": {
            "step_column": {"type": "string", "description": "步骤列名（维值即步骤，有序）"},
            "metric": {"type": "string", "description": "规模数值列名"},
            "step_order": {
                "type": "array",
                "description": "步骤维值的顺序（缺省按首次出现顺序）",
            },
        },
    }

    def analyze(self, query_result: Dict[str, Any], params: Dict[str, Any]) -> AnalysisResult:
        columns: List[Any] = query_result.get("columns") or []
        names = [str(c) for c in columns]
        rows: List[List[Any]] = query_result.get("rows") or []
        step_col = str(params.get("step_column") or "")
        metric_col = str(params.get("metric") or "")
        order = [str(o) for o in (params.get("step_order") or [])]

        if not step_col or not metric_col or step_col not in names or metric_col not in names:
            return AnalysisResult(
                ok=False,
                model=self.name,
                summary="",
                error=(
                    "缺少必需参数：step_column（步骤列）与 metric（规模列）须都在结果集中"
                    "（漏斗需要各步骤已聚合的规模数据）"
                ),
            )
        si, mi = names.index(step_col), names.index(metric_col)
        agg: Dict[str, float] = {}
        seen_order: List[str] = []
        for r in rows:
            if si >= len(r) or mi >= len(r):
                continue
            step = r[si]
            v = r[mi]
            if step is None or not isinstance(v, (int, float)) or isinstance(v, bool):
                continue
            key = str(step)
            agg[key] = agg.get(key, 0.0) + float(v)
            if key not in seen_order:
                seen_order.append(key)
        if not order:
            order = seen_order
        order = [s for s in order if s in agg]
        if len(order) < _MIN_STEPS:
            return AnalysisResult(
                ok=False,
                model=self.name,
                summary="",
                error=f"有效步骤不足（{len(order)} 个，漏斗需要 ≥{_MIN_STEPS} 个步骤）",
            )

        first = agg[order[0]]
        if first <= 0:
            return AnalysisResult(
                ok=False, model=self.name, summary="", error="首步规模 ≤ 0，无法计算转化率"
            )
        steps_out: List[Dict[str, Any]] = []
        prev = first
        for i, step in enumerate(order):
            v = agg[step]
            conv = v / prev if prev else 0.0
            overall = v / first
            steps_out.append(
                {
                    "step": step,
                    "value": round(v, 4),
                    "conversion_from_prev": round(conv, 4) if i > 0 else 1.0,
                    "conversion_overall": round(overall, 4),
                    "drop_from_prev": round(prev - v, 4) if i > 0 else 0.0,
                }
            )
            prev = v
        # 最大流失步（排除首步）
        worst = max(steps_out[1:], key=lambda s: s["drop_from_prev"], default=None)
        end_rate = steps_out[-1]["conversion_overall"]
        summary = (
            f"漏斗共 {len(order)} 步（{step_col}={order[0]} → {' → '.join(order[1:])}）："
            f"首步 {round(first, 2)}，末步转化率 {round(end_rate * 100, 2)}%。"
        )
        insight_lines = [summary]
        for s in steps_out[1:]:
            insight_lines.append(
                f"{s['step']}：较上一步转化 {round(s['conversion_from_prev'] * 100, 2)}%"
                f"（流失 {s['drop_from_prev']}）"
            )
        if worst:
            insight_lines.append(
                f"最大流失发生在「→ {worst['step']}」（流失 {worst['drop_from_prev']}），优先排查。"
            )
        return AnalysisResult(
            ok=True,
            model=self.name,
            summary=summary,
            data={
                "type": "funnel",
                "step_column": step_col,
                "metric": metric_col,
                "steps": steps_out,
                "end_rate": end_rate,
            },
            insight_lines=insight_lines,
            warnings=[
                "各步须为同一批对象的逐级过滤；步骤数据来自不同查询时，口径一致性由调用方保证。",
            ],
        )


funnel_model = FunnelModel()
register_model(funnel_model)
