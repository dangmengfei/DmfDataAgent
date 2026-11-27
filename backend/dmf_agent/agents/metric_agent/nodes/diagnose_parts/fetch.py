"""归因取数：归因用 DSL 构造、补维度取数（diagnose_fetch）与期间总量取数。
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Tuple

from dmf_agent.agents.metric_agent.deps import AgentDeps
from dmf_agent.core.state import AgentState, user_query
from dmf_agent.diagnosis.core import (
    period_change,
    rows_to_dicts,
)
from dmf_agent.harness import HarnessContext, HarnessState

from dmf_agent.agents.metric_agent.nodes.diagnose_parts.pure import _detect_time_column


logger = logging.getLogger(__name__)

_FETCH_DROP_KEYS = (
    "order_by",
    "limit",
    "rank_scope",
    "advanced",
    "period_comparison",
    "period_comparison_type",
    "period_comparison_types",
    "compare_mode",
)


def _attribution_fetch_dsl(
    dsl: Dict[str, Any],
    dims: List[str],
    extra_filters: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """归因取数 DSL：沿用指标/过滤/时间窗，剥离排序/TopN/二次分析/同环比。

    归因需要该口径下的**全量分组明细**（先算后说的「算」的材料），任何会截行、
    改列、加列的指令都不带——下钻/补维度取数与首次自动补取数共用本函数。
    """
    out = {k: v for k, v in dsl.items() if k not in _FETCH_DROP_KEYS}
    out["dimensions"] = list(dims)
    filters = list(dsl.get("filters") or [])
    if extra_filters:
        filters = filters + [f for f in extra_filters if f]
    if filters:
        out["filters"] = filters
    return out


async def _available_dims(
    layer, dsl: Dict[str, Any], business_dims: List[str], time_dim: Optional[str],
) -> tuple:
    """可用维度候选与首个指标名。返回 (available, metric_name)；语义层失败按无候选。"""
    metric_name = ""
    for m in dsl.get("metrics") or []:
        if isinstance(m, dict) and m.get("name"):
            metric_name = str(m["name"])
            break
    available: List[str] = []
    if layer is not None and metric_name:
        try:
            metric = layer.resolve_metric(metric_name)
            if metric is not None:
                available = [
                    d
                    for d in layer.supported_dimensions(metric)
                    if d != time_dim and d not in business_dims
                ]
        except Exception:  # noqa: BLE001 - 语义层解析失败按无候选处理
            available = []
    return available, metric_name


async def _fetch_diagnosis_data(
    state: AgentState,
    deps: AgentDeps,
    hstate: HarnessState,
    hctx: HarnessContext,
) -> Dict[str, Any]:
    """自动补时间/维度取数：走 harness 白名单工具 `diagnose_fetch`。

    触发条件（settings.diagnosis.auto_fetch_dims）：
    - 取数结果无可用时间列（真实编译器在 dimensions 不含时间维度时无时间轴）；
    - 或没有任何维度分组（用户问句未带维度，归因无米下锅）。

    补取数策略：在原 DSL 上**追加**维度（时间维度 + 语义层该指标的可用维度，
    LLM 可规划优先级），指标/过滤/时间窗沿用原 DSL（排序/TopN/二次分析剥离，
    见 _attribution_fetch_dsl）；重复取数同口径，保证可对比。
    取数失败 / 引擎不可用 / 开关关闭时返回原 query_result（降级不阻断，warnings 如实标注）。

    hstate/hctx 由节点创建并贯穿 P1/P2 全部补取数（预算累计与 execute_query 同口径）。
    """
    qr = state.get("query_result") or {}
    dsl = state.get("dsl") or {}
    ds = deps.diagnosis_settings
    warnings: List[str] = []
    if not ds.enabled or not ds.auto_fetch_dims:
        return qr

    columns = qr.get("columns") or []
    rows = rows_to_dicts(qr)
    time_col_name, has_time = _detect_time_column(columns, rows)
    layer = deps.semantic_layer
    time_dim = layer.time_dimension_name() if layer is not None else None
    # 业务维度 = dsl 声明且落在结果列里、且不是时间列（时间维度不算归因维度：
    # 「每天 GMV 为什么跌」只有时间轴时仍需要补业务维度下钻）
    business_dims = [
        d for d in (dsl.get("dimensions") or []) if d in columns and d != time_col_name
    ]

    if has_time and business_dims:
        return qr

    engine = deps.metric_engine
    if engine is None:
        if not has_time:
            warnings.append("语义引擎未装配，无法自动补充时间/维度取数")
            return {**qr, "_diagnosis_warnings": warnings}
        return qr

    if not time_dim:
        if not has_time:
            warnings.append("语义层未声明时间维度，无法补充时间轴取数")
            return {**qr, "_diagnosis_warnings": warnings}
        return qr

    available, metric_name = await _available_dims(layer, dsl, business_dims, time_dim)
    planned = await _plan_dims(
        deps.get_chat_model(), metric_name, available, user_query(state)
    )

    existing_dims = list(dsl.get("dimensions") or [])
    add_dims = ([time_dim] if not has_time else []) + [
        d for d in planned[: max(0, ds.max_auto_dims)] if d not in existing_dims
    ]
    if not add_dims:
        return qr

    new_dsl = _attribution_fetch_dsl(dsl, existing_dims + add_dims)
    harness = getattr(deps, "harness", None)

    async def _raw():
        return await engine.query(new_dsl)

    try:
        if harness is not None:
            fetched = await harness.invoke(
                "diagnose_fetch", {"dsl": new_dsl}, hctx, hstate, _raw
            )
        else:
            fetched = await _raw()
    except Exception as exc:  # noqa: BLE001 - 补取数失败降级用原始结果
        logger.warning("归因补维度取数失败，降级用原始取数结果：%s", exc)
        warnings.append(f"自动补充维度取数失败（{exc}），以下归因基于原始查询结果。")
        return {**qr, "_diagnosis_warnings": warnings}

    fetched_columns = fetched.get("columns") or []
    if not fetched.get("rows") or not fetched_columns:
        warnings.append("自动补充维度取数未返回数据，以下归因基于原始查询结果。")
        return {**qr, "_diagnosis_warnings": warnings}

    logger.info("归因补维度取数成功：追加维度=%s rows=%s", add_dims, fetched.get("row_count"))
    return {
        **fetched,
        "_diagnosis_warnings": warnings,
        "_diagnosis_fetch_dsl": new_dsl,
    }


async def _invoke_fetch(
    deps: AgentDeps,
    state: AgentState,
    hctx: HarnessContext,
    hstate: HarnessState,
    fetch_dsl: Dict[str, Any],
    raw_fn,
) -> Dict[str, Any]:
    """归因补取数的统一入口：harness 在则走白名单，否则直连引擎。"""
    harness = getattr(deps, "harness", None)
    if harness is not None:
        return await harness.invoke("diagnose_fetch", {"dsl": fetch_dsl}, hctx, hstate, raw_fn)
    return await raw_fn()


def _attribution_period_totals(
    query_result: Dict[str, Any], metric: str
) -> Optional[Tuple[float, float]]:
    """从既有取数结果取某指标的（本期总量, 上期总量）——复用 P1 的对半分口径。"""
    columns = query_result.get("columns") or []
    rows = rows_to_dicts(query_result)
    if not rows:
        return None
    time_col, has_time = _detect_time_column(columns, rows)
    if not has_time:
        return None
    if metric not in columns:
        return None
    change = period_change(rows, time_col, metric)
    if change is None:
        return None
    return float(change.get("metrics_value") or 0.0), float(
        change.get("compare_metrics_value") or 0.0
    )


async def _plan_dims(
    llm: Any, metric: str, available_dims: List[str], user_text: str
) -> List[str]:
    """规划归因下钻维度：LLM 优先（模型驱动），失败/无 LLM 按传入候选顺序兜底。

    返回截断到 3 个的维度名列表（已过滤不支持项）。LLM 只做「排序」，
    不产生候选之外的任何内容；返回非法值一律回落候选顺序（对齐 FR14 惯用法）。
    """
    if not available_dims:
        return []
    limit = 3
    candidate = available_dims[:limit]
    if llm is None:
        return candidate
    try:
        from langchain_core.messages import HumanMessage, SystemMessage

        from dmf_agent.llm.structured import astructured_invoke
        from dmf_agent.schemas.agent import DiagnosisDimPlan

        plan: DiagnosisDimPlan = await astructured_invoke(
            llm,
            DiagnosisDimPlan,
            [
                SystemMessage(
                    content=(
                        "你是数据分析专家。用户在做指标归因，需要选择下钻维度。"
                        "请从候选维度中选出最能解释指标变化的 1~3 个维度，"
                        "按解释力从强到弱排序。只输出 JSON。"
                    )
                ),
                HumanMessage(
                    content=(
                        f"用户问题：{user_text}\n"
                        f"归因指标：{metric}\n"
                        f"候选维度：{available_dims}\n"
                        '输出格式：{"dimensions": ["维度1", "维度2"]}'
                    )
                ),
            ],
        )
        picked = [d for d in plan.dimensions if d in available_dims][:limit]
        return picked or candidate
    except Exception as exc:  # noqa: BLE001 - LLM 规划失败回落声明顺序
        logger.warning("归因维度规划 LLM 失败，回落声明顺序：%s", exc)
        return candidate

