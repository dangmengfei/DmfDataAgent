"""归因递归下钻：下钻路径规划（LLM 优先、规则兜底）与每层补取数。
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Tuple

from dmf_agent.agents.metric_agent.deps import AgentDeps
from dmf_agent.core.state import AgentState, user_query
from dmf_agent.diagnosis.core import (
    dim_attribution,
    period_dim_attribution,
    rows_to_dicts,
)
from dmf_agent.harness import HarnessContext, HarnessState

from dmf_agent.agents.metric_agent.nodes.diagnose_parts.fetch import _attribution_fetch_dsl
from dmf_agent.agents.metric_agent.nodes.diagnose_parts.pure import _MAX_DIM_DETAIL, _detect_time_column


logger = logging.getLogger(__name__)

def _rule_drill_step(
    parent_options: List[Dict[str, Any]], candidates: List[str], path: List[Dict[str, Any]]
) -> Optional[Dict[str, Any]]:
    """规则兜底下钻动作：只在**首层**执行（贡献最大维值 + 声明顺序首个候选维度）。

    parent_options 已按 |变化量| 降序（period_dim_attribution 的输出顺序），
    取首位即贡献最大的维值；更深层级没有确定性依据，不猜（返回 None = 停止）。
    """
    if path or not parent_options or not candidates:
        return None
    top = parent_options[0]
    return {
        "action": "drill",
        "parent_dim": str(top.get("dim_name") or ""),
        "value": top.get("dim_value"),
        "dim": candidates[0],
        "reason": "规则兜底：贡献最大维值 + 声明顺序首个候选维度",
    }


async def _plan_next_drill(
    llm: Any,
    state: AgentState,
    base_result: Dict[str, Any],
    path: List[Dict[str, Any]],
    parent_dim: str,
    parent_options: List[Dict[str, Any]],
    candidates: List[str],
) -> Optional[Dict[str, Any]]:
    """LLM 规划下一步下钻动作（diagnosis_plan prompt + DiagnosisPlanStep）。

    失败/无 LLM 返回 None（调用方走规则兜底）。返回的动作**未校验**，
    合法性（维度在候选内、维值在已知集合、父维度正确）由调用方判定。
    """
    from langchain_core.messages import HumanMessage, SystemMessage

    from dmf_agent.agents.prompt_loader import load_prompt
    from dmf_agent.llm.structured import astructured_invoke
    from dmf_agent.schemas.agent import DiagnosisPlanStep

    primary_dim = base_result.get("primary_dim")
    primary_list = (base_result.get("dimensions") or {}).get(primary_dim) or []
    kept = [r for r in primary_list if r.get("presence", "kept") == "kept"]
    primary_summary = (
        "、".join(f"{r.get('dim_value')}={r.get('change_value')}" for r in kept[:5])
        or "（无）"
    )
    anomaly = base_result.get("anomaly") or {}
    if path:
        path_text = "\n".join(
            "{}={} → {}：{}".format(
                node.get("parent_dim"),
                node.get("parent_value"),
                node.get("dim"),
                "、".join(
                    f"{c.get('dim_value')}={c.get('change_value')}"
                    for c in (node.get("children") or [])[:3]
                )
                or "（无）",
            )
            for node in path
        )
    else:
        path_text = "（无）"
    option_values = [str(o.get("dim_value")) for o in parent_options[:10]]

    try:
        step: DiagnosisPlanStep = await astructured_invoke(
            llm,
            DiagnosisPlanStep,
            [
                SystemMessage(content=load_prompt("diagnosis_plan")["system"]),
                HumanMessage(
                    content=(
                        f"用户问题：{user_query(state)}\n"
                        f"异动判定：{anomaly.get('message', '')}\n"
                        f"主维度归因（{primary_dim}，按|变化量|降序）：{primary_summary}\n"
                        f"已下钻路径：\n{path_text}\n"
                        f"可下钻维值（parent={parent_dim}）："
                        f"{'、'.join(option_values) or '（无）'}\n"
                        f"候选维度：{candidates}\n"
                        "输出："
                    )
                ),
            ],
        )
    except Exception as exc:  # noqa: BLE001 - LLM 规划失败回落规则兜底
        logger.warning("归因下钻规划 LLM 失败，回落规则兜底：%s", exc)
        return None
    return {
        "action": step.action,
        "parent_dim": step.parent_dim,
        "value": step.value,
        "dim": step.dim,
        "reason": step.reason,
    }


def _drilldown_precheck(
    deps: AgentDeps, base_result: Dict[str, Any], dsl: Dict[str, Any]
) -> tuple:
    """下钻前置守卫。返回 (False,) 表示不应下钻；否则返回
    (True, ds, primary_dim, layer, engine, time_dim, candidates, parent_options)。"""
    ds = deps.diagnosis_settings
    if not ds.enabled or not ds.drilldown_enabled or ds.max_drill_depth <= 0:
        return (False,)
    if not base_result.get("ok"):
        return (False,)
    if (base_result.get("anomaly") or {}).get("status") != "significant":
        return (False,)
    primary_dim = base_result.get("primary_dim")
    metric = base_result.get("metric")
    layer = deps.semantic_layer
    engine = deps.metric_engine
    if not primary_dim or not metric or layer is None or engine is None:
        return (False,)

    time_dim = layer.time_dimension_name()
    if not time_dim:
        return (False,)
    metric_obj = layer.resolve_metric(metric)
    if metric_obj is None:
        return (False,)

    # 候选下钻维度 = 指标可用维度 - 时间维度 - 结果已有维度（下钻要引入新维度才有信息增量；
    # 已在结果里的维度组合走 cross_attribution，无需取数）
    used = [d for d in (dsl.get("dimensions") or []) if d != time_dim]
    candidates = [
        d for d in layer.supported_dimensions(metric_obj)
        if d != time_dim and d not in used
    ]
    primary_list = (base_result.get("dimensions") or {}).get(primary_dim) or []
    parent_options = [r for r in primary_list if r.get("presence", "kept") == "kept"]
    if not candidates or not parent_options:
        return (False,)
    return (True, ds, primary_dim, layer, engine, time_dim, candidates, parent_options)


async def _drilldown(
    state: AgentState,
    deps: AgentDeps,
    base_result: Dict[str, Any],
    dsl: Dict[str, Any],
    hstate: HarnessState,
    hctx: HarnessContext,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """递归下钻（P2，方案 §6.2）：对贡献 TOP 维值用新维度再切一刀。

    编排（模型驱动优先，对齐 FR14）：
    - 每层先问 LLM（diagnosis_plan）：drill / stop；返回 stop 或非法动作
      （dim 不在候选、value 不在已知维值、parent 链断裂）回落规则兜底；
    - 规则兜底只在首层动作（贡献最大维值 + 声明顺序候选维度），此后停止；
    - 每层一次 `diagnose_fetch` 补取数：DSL 过滤到父维值 + 时间维度 + 新维度
      （剥离排序/TopN/二次分析），预算计数入 hstate；
    - 任一层取数失败/无有效数据：记录 warning 并停止（部分路径仍然可用）。

    触发门槛：异动判定 significant（轻度波动不值得额外取数深挖）。
    返回 (drilldown 路径, warnings)。
    """
    pre = _drilldown_precheck(deps, base_result, dsl)
    if not pre[0]:
        return [], []
    _, ds, primary_dim, layer, engine, time_dim, candidates, parent_options = pre
    warnings: List[str] = []
    metric = base_result.get("metric")

    llm = deps.get_chat_model() if ds.plan_model_driven else None
    harness = getattr(deps, "harness", None)
    use_period = base_result.get("compare_mode") == "period"

    path: List[Dict[str, Any]] = []
    drill_dims_used: List[str] = []
    filters = list(dsl.get("filters") or [])
    parent_dim = primary_dim

    while len(path) < ds.max_drill_depth and candidates and parent_options:
        step: Optional[Dict[str, Any]] = None
        if llm is not None:
            step = await _plan_next_drill(
                llm, state, base_result, path, parent_dim, parent_options, candidates
            )
        if step is not None and step.get("action") == "stop":
            break
        # 合法性校验：LLM 只能在候选维度 / 已知维值 / 正确父链内决策
        valid = (
            step is not None
            and step.get("dim") in candidates
            and str(step.get("parent_dim")) == str(parent_dim)
            and any(str(o.get("dim_value")) == str(step.get("value")) for o in parent_options)
        )
        if not valid:
            step = _rule_drill_step(parent_options, candidates, path)
            if step is None:
                break

        drill_filter = {
            "dimension": str(step["parent_dim"]),
            "dimension_value": [step["value"]],
            "filter_operator": "in",
        }
        fetch_dsl = _attribution_fetch_dsl(
            dsl, [time_dim, step["dim"]], extra_filters=filters + [drill_filter]
        )

        async def _raw():
            return await engine.query(fetch_dsl)

        try:
            if harness is not None:
                fetched = await harness.invoke(
                    "diagnose_fetch", {"dsl": fetch_dsl}, hctx, hstate, _raw
                )
            else:
                fetched = await _raw()
        except Exception as exc:  # noqa: BLE001 - 下钻取数失败：保留已完成路径并停止
            logger.warning(
                "归因下钻取数失败（%s=%s × %s）：%s",
                step["parent_dim"], step["value"], step["dim"], exc,
            )
            warnings.append(
                f"下钻取数失败（{step['parent_dim']}={step['value']} × {step['dim']}），"
                f"已停止继续下钻，以上为已完成的归因路径。"
            )
            break

        fetched_rows = rows_to_dicts(fetched)
        fetched_columns = fetched.get("columns") or []
        time_col, has_time = _detect_time_column(fetched_columns, fetched_rows)
        if not fetched.get("rows") or not has_time:
            warnings.append(
                f"下钻取数未返回有效数据（{step['parent_dim']}={step['value']} × "
                f"{step['dim']}），已停止继续下钻。"
            )
            break

        if use_period:
            children = period_dim_attribution(fetched_rows, time_col, step["dim"], metric)
        else:
            children = dim_attribution(fetched_rows, time_col, step["dim"], metric)
        if not children:
            break

        parent_change = next(
            (
                o.get("change_value")
                for o in parent_options
                if str(o.get("dim_value")) == str(step["value"])
            ),
            None,
        )
        node: Dict[str, Any] = {
            "parent_dim": str(step["parent_dim"]),
            "parent_value": step["value"],
            "parent_change": parent_change,
            "dim": str(step["dim"]),
            "children": children[:_MAX_DIM_DETAIL],
        }
        if step.get("reason"):
            node["reason"] = str(step["reason"])
        path.append(node)
        drill_dims_used.append(str(step["dim"]))
        candidates = [d for d in candidates if d not in drill_dims_used]
        filters = filters + [drill_filter]
        # 下一层：父维度换成本次下钻维度，可下钻维值 = 本次 children 的 kept 段
        parent_dim = str(step["dim"])
        parent_options = [c for c in children if c.get("presence", "kept") == "kept"]

    return path, warnings

