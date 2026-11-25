"""同期群/留存分析模型（analysis_cohort，2026-11-19 P2）。

按「首触周期」分组计算后续周期留存：输入为**预聚合的分组数据**（分组列 + 时间列 +
指标列，例如按「注册周 × 活动周」预聚合的用户数），输出留存率矩阵。

数据前提（warnings 如实声明）：
- 需要语义层提供「首触周期 × 后续周期」的预聚合底表（如 dws_retention）；
- 明细行受 MAX_ROWS 截断时矩阵不完整（truncated）；
- 事件级明细的精确留存分析应走 Skill 包或专用底表，本模型不做明细展开。

分组键约定：params.cohort_column（首触周期列）+ params.period_column（活动周期列）+
params.metric（规模列，如用户数）；活动周期相对首触周期的偏移由时间列差值计算。
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from dmf_agent.analysis.base import AnalysisResult, AnalysisModel, register_model

_DATE_RE = re.compile(r"(\d{4})[-/](\d{1,2})(?:[-/](\d{1,2}))?")
_MIN_ROWS = 3


def _parse_period(value: Any) -> Optional[Tuple[int, int]]:
    """解析周期值 'YYYY-MM[-DD]' 为 (年, 月)；无法解析返回 None。"""
    m = _DATE_RE.match(str(value or ""))
    if not m:
        return None
    return int(m.group(1)), int(m.group(2))


def _month_offset(start: Tuple[int, int], cur: Tuple[int, int]) -> Optional[int]:
    """cur 相对 start 的月偏移；早于 start 返回 None。"""
    months = (cur[0] - start[0]) * 12 + (cur[1] - start[1])
    return months if months >= 0 else None


class CohortModel(AnalysisModel):
    name = "analysis_cohort"
    description = (
        "同期群/留存分析：按首触周期分组，计算各后续周期的留存率矩阵。"
        "需要预聚合的「首触周期 × 活动周期」分组数据（cohort_column/period_column/metric）；"
        "事件级明细的精确留存请走 Skill 包或专用底表。"
    )
    input_schema = {
        "type": "object",
        "properties": {
            "cohort_column": {"type": "string", "description": "首触周期列名（如 首次访问周）"},
            "period_column": {"type": "string", "description": "活动周期列名（如 活动月）"},
            "metric": {"type": "string", "description": "规模数值列名（如 用户数）"},
        },
    }

    def analyze(self, query_result: Dict[str, Any], params: Dict[str, Any]) -> AnalysisResult:
        columns: List[Any] = query_result.get("columns") or []
        names = [str(c) for c in columns]
        rows: List[List[Any]] = query_result.get("rows") or []
        cohort_col = str(params.get("cohort_column") or "")
        period_col = str(params.get("period_column") or "")
        metric_col = str(params.get("metric") or "")

        missing = [c for c in (cohort_col, period_col, metric_col) if c not in names]
        if missing:
            return AnalysisResult(
                ok=False,
                model=self.name,
                summary="",
                error=(
                    f"缺少必需列：{'、'.join(missing)}。留存分析需要预聚合的"
                    f"「首触周期 × 活动周期」分组数据（含规模数值列）"
                ),
            )
        if len(rows) < _MIN_ROWS:
            return AnalysisResult(
                ok=False, model=self.name, summary="", error=f"样本不足（{len(rows)} 行）"
            )

        ci, pi, mi = names.index(cohort_col), names.index(period_col), names.index(metric_col)
        # (首触周期, 月偏移) -> 汇总规模
        cells: Dict[Any, Dict[int, float]] = {}
        for r in rows:
            if ci >= len(r) or pi >= len(r) or mi >= len(r):
                continue
            start = _parse_period(r[ci])
            cur = _parse_period(r[pi])
            v = r[mi]
            if start is None or cur is None or not isinstance(v, (int, float)) or isinstance(v, bool):
                continue
            offset = _month_offset(start, cur)
            if offset is None:
                continue
            # 注意求值顺序：赋值语句先算右侧，必须先 setdefault 建键再取值累加
            series = cells.setdefault(r[ci], {})
            series[offset] = series.get(offset, 0.0) + float(v)
        if not cells:
            return AnalysisResult(
                ok=False,
                model=self.name,
                summary="",
                error="未能解析出有效的「首触周期 × 活动周期」组合（周期列需为 YYYY-MM 格式）",
            )

        # 留存率矩阵：以每个群组的 offset=0（首触当期规模）为分母
        matrix: List[Dict[str, Any]] = []
        max_offset = 0
        for cohort in sorted(cells, key=str):
            series = cells[cohort]
            base = series.get(0)
            if not base:
                continue  # 无首触当期数据，无法作为分母
            row = {"cohort": cohort, "base": round(base, 2), "retention": {}}
            for offset in sorted(series):
                if offset > max_offset:
                    max_offset = offset
                row["retention"][str(offset)] = round(series[offset] / base, 4)
            matrix.append(row)
        if not matrix:
            return AnalysisResult(
                ok=False, model=self.name, summary="", error="各群组均缺少首触当期数据，无法计算留存"
            )

        # 确定性结论：次月留存均值（offset=1 可用的群组）
        insights = [
            f"共 {len(matrix)} 个同期群（{cohort_col}），跟踪至第 {max_offset} 期。"
        ]
        next_rates = [
            r["retention"]["1"] for r in matrix if "1" in r["retention"]
        ]
        if next_rates:
            avg_next = sum(next_rates) / len(next_rates)
            insights.append(
                f"次期留存（{len(next_rates)} 个群组平均）：{round(avg_next * 100, 2)}%。"
            )
        best = max(
            (r for r in matrix if "1" in r["retention"]),
            key=lambda r: r["retention"]["1"],
            default=None,
        )
        if best:
            insights.append(f"次期留存最高：{best['cohort']}（{round(best['retention']['1'] * 100, 2)}%）。")
        return AnalysisResult(
            ok=True,
            model=self.name,
            summary=" ".join(insights),
            data={
                "type": "cohort",
                "cohort_column": cohort_col,
                "period_column": period_col,
                "metric": metric_col,
                "max_offset": max_offset,
                "matrix": matrix,
            },
            insight_lines=insights,
            warnings=[
                "留存矩阵基于已取回的预聚合数据；明细行受查询上限截断时矩阵可能不完整。",
            ],
        )


cohort_model = CohortModel()
register_model(cohort_model)
