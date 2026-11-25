"""归因因子与指标树：因子替换法归因、指标树单层分解（P3）。
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Tuple

from dmf_agent.agents.metric_agent.deps import AgentDeps
from dmf_agent.core.state import AgentState
from dmf_agent.harness import HarnessContext, HarnessState

from dmf_agent.agents.metric_agent.nodes.diagnose_parts.fetch import _attribution_fetch_dsl, _attribution_period_totals, _invoke_fetch


logger = logging.getLogger(__name__)

async def _factor_attribution(
    state: AgentState,
    deps: AgentDeps,
    base_result: Dict[str, Any],
    dsl: Dict[str, Any],
    hstate: HarnessState,
    hctx: HarnessContext,
) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    """因子归因（P3 §7.1）：逐因子替换法，每个因子一次补取数。

    前提：语义层 metric 声明 factors 公式（expr + factors 映射）。因子值按
    因子自身口径取数（同指标/过滤/时间窗，无维度分组——因子是总量口径的拆解），
    本期/上期值由 P1 的期间对半分口径从因子取数结果计算。

    任一因子取数失败 / 因子值无效：整体跳过因子归因（返回 None）并在 warnings
    说明——部分因子缺失时替换法无法闭合恒等式，宁缺毋滥。
    """
    from dmf_agent.diagnosis.factors import factor_contribution, parse_factor_expr

    ds = deps.diagnosis_settings
    warnings: List[str] = []
    metric = base_result.get("metric")
    layer = deps.semantic_layer
    engine = deps.metric_engine
    if not ds.enabled or not ds.factors_enabled or not metric or layer is None or engine is None:
        return None, []
    metric_obj = layer.resolve_metric(metric)
    if metric_obj is None or not metric_obj.factors:
        return None, []

    factor_map = metric_obj.factors.get("factors") or {}
    expr = str(metric_obj.factors.get("expr") or "")
    ordered = parse_factor_expr(expr, factor_map)
    if not ordered:
        warnings.append(
            f"因子公式不可解析（expr={expr or '空'}），已跳过因子归因。"
        )
        return None, warnings

    # 逐因子取数：因子值 = 因子指标在归因口径（过滤/时间窗）下的期间总量
    baseline: Dict[str, float] = {}
    current: Dict[str, float] = {}
    for key in ordered:
        ref = str(factor_map[key])
        fetch_dsl = _attribution_fetch_dsl(dsl, [], )
        fetch_dsl["metrics"] = [{"name": ref}]
        async def _raw():
            return await engine.query(fetch_dsl)
        try:
            fetched = await _invoke_fetch(deps, state, hctx, hstate, fetch_dsl, _raw)
        except Exception as exc:  # noqa: BLE001 - 因子取数失败：整体跳过
            warnings.append(f"因子[{key}]（{ref}）取数失败（{exc}），已跳过因子归因。")
            return None, warnings
        totals = _attribution_period_totals(fetched, ref)
        if totals is None:
            warnings.append(f"因子[{key}]（{ref}）未返回有效期间数据，已跳过因子归因。")
            return None, warnings
        current[key], baseline[key] = totals  # (本期, 上期)

    result = factor_contribution(baseline, current, ordered)
    result["metric"] = metric
    result["expr"] = expr
    result["factor_refs"] = dict(factor_map)
    return result, warnings


async def _tree_attribution(
    state: AgentState,
    deps: AgentDeps,
    base_result: Dict[str, Any],
    dsl: Dict[str, Any],
    hstate: HarnessState,
    hctx: HarnessContext,
) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    """指标树归因（P3 §7.2）：单层分解，各子指标一次补取数。

    前提：清单声明 metrics_tree 且含以当前指标为父节点的边。子指标按自身口径
    取数，期间变化量与根指标同口径（P1 对半分）；子指标取数失败仅该子项标记
    不可用（share 在可用子集内归一），不整体跳过——树分解容错性优于因子恒等式。
    """
    from dmf_agent.diagnosis.tree import tree_attribution

    ds = deps.diagnosis_settings
    warnings: List[str] = []
    metric = base_result.get("metric")
    layer = deps.semantic_layer
    engine = deps.metric_engine
    if not ds.enabled or not ds.tree_enabled or not metric or layer is None or engine is None:
        return None, []
    tree = layer.manifest.metrics_tree if layer is not None else []
    if not tree or not any(e.get("parent") == metric for e in tree):
        return None, []

    period_by_metric: Dict[str, Dict[str, Any]] = {}
    root_totals = _attribution_period_totals(
        state.get("query_result") or {}, metric
    )
    if root_totals is None:
        # 根指标总量可能要靠补取数结果（P1 补了时间轴），优先用 base_result.change
        change = base_result.get("change") or {}
        if change.get("metrics_value") is not None:
            root_totals = (
                float(change.get("metrics_value") or 0.0),
                float(change.get("compare_metrics_value") or 0.0),
            )
    if root_totals is None:
        warnings.append("根指标缺少期间总量数据，已跳过指标树归因。")
        return None, warnings
    period_by_metric[metric] = {
        "metrics_value": root_totals[0],
        "compare_metrics_value": root_totals[1],
        "change_value": root_totals[0] - root_totals[1],
    }

    for edge in [e for e in tree if e.get("parent") == metric]:
        child = str(edge.get("child") or "")
        fetch_dsl = _attribution_fetch_dsl(dsl, [])
        fetch_dsl["metrics"] = [{"name": child}]
        async def _raw():
            return await engine.query(fetch_dsl)
        try:
            fetched = await _invoke_fetch(deps, state, hctx, hstate, fetch_dsl, _raw)
            totals = _attribution_period_totals(fetched, child)
        except Exception as exc:  # noqa: BLE001 - 单子指标失败只标记不可用
            logger.warning("指标树子指标[%s]取数失败：%s", child, exc)
            warnings.append(f"树子指标[{child}]取数失败，该项未计入分解。")
            continue
        if totals is None:
            warnings.append(f"树子指标[{child}]未返回有效期间数据，该项未计入分解。")
            continue
        period_by_metric[child] = {
            "metrics_value": totals[0],
            "compare_metrics_value": totals[1],
            "change_value": totals[0] - totals[1],
        }

    result = tree_attribution(tree, metric, period_by_metric)
    return result, warnings

