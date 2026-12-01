"""驱动回归分析模型（analysis_regression，2026-11-19 P2）。

多元线性回归（最小二乘，纯 Python 高斯消元解正规方程，≤10 因子）：
回答「哪些指标驱动了目标指标、各贡献多少」——输出各因子系数、标准化重要性
（|βi·std(xi)|/std(y)，可比）与 R²。

只依赖 `{columns, rows}`；时间列自动排除；恒定列（std=0）自动剔除（否则正规
方程奇异）。**相关 ≠ 因果**：回归系数描述线性关联，答复中禁止因果表述（与
correlation 同一纪律，方案 §9.2）。

样本门槛：行数 ≥ max(5, 因子数 + 2)；X'X 奇异（多重共线）返回 ok=false 如实说明。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from dmf_agent.analysis.base import (
    AnalysisResult,
    AnalysisModel,
    column_values,
    numeric_columns,
    register_model,
)

_MAX_FACTORS = 10
_MIN_ROWS = 5


def _solve_linear(a: List[List[float]], b: List[float]) -> Optional[List[float]]:
    """高斯消元（列主元）解 Ax=b；奇异矩阵返回 None。"""
    n = len(a)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(m[r][col]))
        if abs(m[pivot][col]) < 1e-12:
            return None
        m[col], m[pivot] = m[pivot], m[col]
        for r in range(n):
            if r != col and m[r][col] != 0:
                factor = m[r][col] / m[col][col]
                for c in range(col, n + 1):
                    m[r][c] -= factor * m[col][c]
    return [m[i][n] / m[i][i] for i in range(n)]


def _mean(values: List[float]) -> float:
    return sum(values) / len(values)


def _std(values: List[float]) -> float:
    n = len(values)
    if n < 2:
        return 0.0
    m = _mean(values)
    return (sum((v - m) ** 2 for v in values) / (n - 1)) ** 0.5


def _lstsq(
    x_rows: List[List[float]], y: List[float]
) -> Tuple[Optional[List[float]], float]:
    """最小二乘：返回 (系数列表含截距首位, R²)；奇异返回 (None, 0)。"""
    n = len(y)
    # 设计矩阵 [1, x1..xk]
    design = [[1.0, *row] for row in x_rows]
    k = len(design[0])
    # 正规方程 A = X'X, b = X'y
    a = [[sum(design[i][p] * design[i][q] for i in range(n)) for q in range(k)] for p in range(k)]
    bv = [sum(design[i][p] * y[i] for i in range(n)) for p in range(k)]
    beta = _solve_linear(a, bv)
    if beta is None:
        return None, 0.0
    y_hat = [sum(design[i][p] * beta[p] for p in range(k)) for i in range(n)]
    mean_y = _mean(y)
    ss_tot = sum((v - mean_y) ** 2 for v in y)
    ss_res = sum((y[i] - y_hat[i]) ** 2 for i in range(n))
    r2 = max(0.0, 1 - ss_res / ss_tot) if ss_tot else 0.0
    return beta, r2


class RegressionModel(AnalysisModel):
    name = "analysis_regression"
    description = (
        "驱动回归：以一个指标为目标、其余指标为因子做多元线性回归（最小二乘），"
        "输出各因子系数与标准化重要性。适用于「哪个指标驱动了它/各指标影响多大」类问题；"
        "相关 ≠ 因果，需要 ≥5 行且因子列数 ≤10。"
    )
    input_schema = {
        "type": "object",
        "properties": {
            "metric": {"type": "string", "description": "目标数值列名；缺省取首个数值列"},
            "factors": {
                "type": "array",
                "description": "因子列名列表；缺省取其余全部数值列（≤10 个）",
            },
        },
    }

    def analyze(self, query_result: Dict[str, Any], params: Dict[str, Any]) -> AnalysisResult:
        columns = numeric_columns(query_result)
        target = str(params.get("metric") or "")
        if not target:
            if not columns:
                return AnalysisResult(
                    ok=False, model=self.name, summary="", error="结果集中无可分析的数值列"
                )
            target = columns[0]
        if target not in columns:
            return AnalysisResult(
                ok=False, model=self.name, summary="", error=f"目标列[{target}]不在结果集中或无数值"
            )
        requested = [str(f) for f in (params.get("factors") or []) if str(f) in columns]
        factor_cols = requested or [c for c in columns if c != target]
        factor_cols = [c for c in factor_cols if c != target][:_MAX_FACTORS]
        if not factor_cols:
            return AnalysisResult(
                ok=False, model=self.name, summary="", error="无可用因子列（需要目标列之外的数值列）"
            )

        y_all = column_values(query_result, target)
        factor_vals = {c: column_values(query_result, c) for c in factor_cols}
        n = len(y_all)
        if n < _MIN_ROWS:
            return AnalysisResult(
                ok=False,
                model=self.name,
                summary="",
                error=f"样本不足（{n} 行，驱动回归需要 ≥{_MIN_ROWS}）",
            )
        # 剔除恒定因子（std=0 会让正规方程奇异），并按最短序列对齐
        usable = [c for c in factor_cols if _std(factor_vals[c][:n]) > 1e-12]
        dropped = [c for c in factor_cols if c not in usable]
        if not usable:
            return AnalysisResult(
                ok=False, model=self.name, summary="", error="全部因子列取值恒定，无法回归"
            )
        n = min([n] + [len(factor_vals[c]) for c in usable])
        y = y_all[:n]
        x_rows = [[factor_vals[c][i] for c in usable] for i in range(n)]
        if n < max(_MIN_ROWS, len(usable) + 2):
            return AnalysisResult(
                ok=False,
                model=self.name,
                summary="",
                error=f"有效样本不足（{n} 行 vs {len(usable)} 个因子，需要 ≥{max(_MIN_ROWS, len(usable) + 2)}）",
            )

        beta, r2 = _lstsq(x_rows, y)
        if beta is None:
            return AnalysisResult(
                ok=False,
                model=self.name,
                summary="",
                error="正规方程奇异（因子间多重共线），无法求解；建议减少因子后重试",
            )
        intercept = beta[0]
        std_y = _std(y)
        items: List[Dict[str, Any]] = []
        for idx, col in enumerate(usable):
            std_x = _std(factor_vals[col][:n])
            importance = abs(beta[idx + 1] * std_x / std_y) if std_y else 0.0
            items.append(
                {
                    "factor": col,
                    "coefficient": round(beta[idx + 1], 6),
                    "importance": round(importance, 4),
                }
            )
        items.sort(key=lambda x: x["importance"], reverse=True)
        top = items[0]
        summary = (
            f"{target} 的驱动回归（R²={round(r2, 4)}，n={n}）：重要性最高的是 {top['factor']}"
            f"（标准化重要性 {top['importance']}，系数 {top['coefficient']}）"
            + (f"，其次 {items[1]['factor']}（{items[1]['importance']}）" if len(items) > 1 else "")
            + "。"
        )
        insight_lines = [summary]
        for it in items[:3]:
            direction = "正向" if it["coefficient"] > 0 else "负向"
            insight_lines.append(
                f"{it['factor']}：{direction}关联（系数 {it['coefficient']}，重要性 {it['importance']}）"
                "——回归系数描述线性关联，不构成因果结论。"
            )
        if dropped:
            insight_lines.append(f"已剔除恒定列：{'、'.join(dropped)}（取值无波动，无法估计）。")
        warnings: List[str] = []
        if r2 < 0.3:
            warnings.append(f"拟合优度较低（R²={round(r2, 4)}），所选因子对目标的线性解释力有限。")
        return AnalysisResult(
            ok=True,
            model=self.name,
            summary=summary,
            data={
                "type": "regression",
                "target": target,
                "factors": items,
                "intercept": round(intercept, 6),
                "r2": round(r2, 4),
                "n": n,
                "dropped_constant": dropped,
            },
            insight_lines=insight_lines,
            warnings=warnings,
        )


regression_model = RegressionModel()
register_model(regression_model)
