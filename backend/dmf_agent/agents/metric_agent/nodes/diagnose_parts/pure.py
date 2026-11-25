"""归因纯计算：期间/端点对比、异动判定辅助、交叉归因与结构变化（无取数）。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from dmf_agent.diagnosis.anomaly import detect_anomaly
from dmf_agent.diagnosis.core import (
    contribution_top,
    cross_attribution,
    dim_attribution,
    global_summary,
    metric_change,
    period_change,
    period_dim_attribution,
    period_global_summary,
    period_smart_summary,
    rows_to_dicts,
    smart_summary,
)
from dmf_agent.analysis import is_time_column



_MAX_DIM_DETAIL = 50


def _compact_metric_entry(single: Dict[str, Any], max_top: int = 3) -> Dict[str, Any]:
    """次要指标的紧凑归因结果（进 per_metric / trace；不带完整维度明细防膨胀）。"""
    anomaly = single.get("anomaly") or {}
    return {
        "ok": True,
        "metric": single.get("metric"),
        "compare_mode": single.get("compare_mode"),
        "change": single.get("change"),
        "anomaly": {"status": anomaly.get("status"), "message": anomaly.get("message")},
        "primary_dim": single.get("primary_dim"),
        "same_contribution_list": (single.get("same_contribution_list") or [])[:max_top],
        "opposite_contribution_list": (single.get("opposite_contribution_list") or [])[:max_top],
        "added_members": single.get("added_members") or [],
        "removed_members": single.get("removed_members") or [],
        "global_summary": single.get("global_summary", ""),
        "smart_summary": single.get("smart_summary", ""),
    }


def _metric_relations(
    primary_name: str,
    primary_change: Optional[Dict[str, Any]],
    secondaries: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """各次要指标与主指标的**方向关系**（确定性判定，联合归因的「联」）。

    同向 = 与主指标变化方向一致；背离 = 方向相反；次要指标零变化记「持平」。
    只描述方向事实，不做因果推断（因果归 P3 因子/树归因）。
    """
    p_change = (primary_change or {}).get("change_value")
    if p_change is None:
        return []
    relations: List[Dict[str, Any]] = []
    for entry in secondaries:
        if not entry.get("ok"):
            continue
        s_change = (entry.get("change") or {}).get("change_value")
        if s_change is None:
            continue
        if s_change == 0:
            relation = "持平"
        else:
            relation = "同向" if (p_change > 0) == (s_change > 0) else "背离"
        relations.append(
            {
                "metric": entry.get("metric"),
                "change_value": s_change,
                "change_rate": (entry.get("change") or {}).get("change_rate"),
                "relation": relation,
                "vs": primary_name,
            }
        )
    return relations


def _detect_time_column(
    columns: List[str], rows: List[Dict[str, Any]]
) -> Tuple[Optional[str], bool]:
    """探测时间列：优先复用 analysis.stats 的识别规则（名称 + 日期样例）。

    返回 (列名, 是否找到)。真实编译器在 dimensions 不含时间维度时输出列为
    维度+指标（无时间列），此时返回 (None, False)。
    """
    for col in columns:
        values = [r.get(col) for r in rows if r.get(col) is not None]
        if is_time_column(col, values):
            return str(col), True
    return None, False


def _time_point_totals(
    rows: List[Dict[str, Any]], time_col: str, metric_col: str
) -> List[float]:
    """按时间排序的各时间点指标总量（异动判定的输入序列）。"""
    totals: Dict[Any, float] = {}
    for r in rows:
        t = r.get(time_col)
        v = r.get(metric_col)
        if t is None or not isinstance(v, (int, float)):
            continue
        totals[t] = totals.get(t, 0.0) + v
    return [totals[t] for t in sorted(totals, key=str)]


def _trim_dims(dim_results: Dict[str, List[Dict[str, Any]]]) -> Dict[str, List[Dict[str, Any]]]:
    """维值明细截断（每维度最多 _MAX_DIM_DETAIL 条，防大基数维度撑爆 node_trace）。"""
    return {d: items[:_MAX_DIM_DETAIL] for d, items in dim_results.items() if items}


def _build_action_hints(
    change: Dict[str, Any],
    same: List[Dict[str, Any]],
    opposite: List[Dict[str, Any]],
    primary_dim: Optional[str],
) -> List[str]:
    """基于确定性贡献 TOP 生成行动建议线索（FR3，无知识库依赖）。

    仅从已计算的归因结果组织可执行的排查/复用建议，不臆造数据外事实。
    """
    hints: List[str] = []
    if opposite:
        top = opposite[0]
        dim_desc = f"{top.get('dim_name')}={top.get('dim_value')}" if primary_dim else str(top)
        hints.append(
            f"优先排查反向贡献 TOP：{dim_desc}（影响值 {top.get('change_value')}），"
            f"定位其业务动作是否异常或存在外部冲击。"
        )
    if same:
        top = same[0]
        dim_desc = f"{top.get('dim_name')}={top.get('dim_value')}" if primary_dim else str(top)
        hints.append(
            f"复用同向贡献 TOP 经验：{dim_desc}（正向影响 {top.get('change_value')}），"
            f"评估能否复制到其它维度值以放大整体收益。"
        )
    if opposite and same:
        hints.append(
            "整体指标由同向维度值拉动、被反向维度值拖累，建议资源向正向单元倾斜、"
            "对反向单元做专项诊断。"
        )
    return hints


def _diagnose(
    query_result: Dict[str, Any],
    dsl: Dict[str, Any],
    multi_metric: bool = True,
) -> Dict[str, Any]:
    """纯归因计算（可单测）：返回 state.diagnosis 结构。

    P1 期间对比：compare_mode 由 DSL 上游（build_diagnose_result）写入 dsl["compare_mode"]；
    缺省 period，时间点不足 2 个自动回落 endpoint。

    多指标联合归因（2026-11-17）：问句带多个指标时，除主指标（metrics[0]，占顶层字段，
    向后兼容）外，其余指标在**同一份取数结果**上各自独立归因（期间/异动/维度归因均为
    纯计算，零额外取数），写入 per_metric；metric_relations 记录各指标与主指标的
    同向/背离关系。P2 下钻与 P3 因子/树仍只对主指标做（逐指标展开会让补取数次数爆炸）。
    """
    columns = query_result.get("columns") or []
    rows = rows_to_dicts(query_result)
    if not rows or not columns:
        return {"ok": False, "message": "无可用取数数据，无法进行归因"}

    compare_mode = str(dsl.get("compare_mode") or "period")
    time_col, has_time = _detect_time_column(columns, rows)
    requested = [m.get("name") for m in (dsl.get("metrics") or []) if m.get("name")]
    # 时间列不是业务维度：不能作为归因下钻对象（否则会输出「某日期为本期新增成员」这类
    # 无意义结论）。仅保留真实的业务维度列。
    dims = [
        d for d in (dsl.get("dimensions") or []) if d in columns and d != time_col
    ]

    present = list(dict.fromkeys(m for m in requested if m in columns))
    missing = [m for m in requested if m not in columns]
    if not present:
        return {"ok": False, "message": "取数结果中缺少指标列，无法进行归因"}

    if not has_time:
        # 无时间列：无法划分期间/端点，明确报缺（不猜、不编造）——
        # 真实编译器在 dimensions 不含时间维度时只输出维度+指标列，此时应由
        # 上游自动补时间取数（_fetch_diagnosis_data）拿到时间轴后再进本函数。
        return {
            "ok": False,
            "message": "取数结果缺少时间列，无法划分对比期间，无法进行归因",
            "needs_time_fetch": True,
        }

    use_period = compare_mode == "period"
    primary_name = present[0]
    primary = _diagnose_single(rows, time_col, primary_name, dims, use_period)
    if primary is None:
        return {
            "ok": False,
            "message": f"指标【{primary_name}】在取数范围内不足两个有数据的时间点，无法进行归因",
        }
    result = primary

    # 多指标联合归因：次要指标各自独立归因 + 与主指标的方向关系（零额外取数）
    if multi_metric and (len(present) > 1 or missing):
        secondaries: List[Dict[str, Any]] = []
        for name in present[1:]:
            single = _diagnose_single(rows, time_col, name, dims, use_period)
            if single is None:
                secondaries.append(
                    {
                        "ok": False,
                        "metric": name,
                        "message": f"指标【{name}】在取数范围内不足两个有数据的时间点，无法进行归因",
                    }
                )
            else:
                secondaries.append(_compact_metric_entry(single))
        for name in missing:
            secondaries.append(
                {"ok": False, "metric": name, "message": "取数结果中缺少该指标列"}
            )
        if secondaries:
            result["per_metric"] = secondaries
            result["metric_relations"] = _metric_relations(
                primary_name, primary.get("change"), secondaries
            )
    return result


def _diagnose_single(
    rows: List[Dict[str, Any]],
    time_col: str,
    metric: str,
    dims: List[str],
    use_period: bool,
) -> Optional[Dict[str, Any]]:
    """单指标的完整归因计算（期间/端点 + 异动 + 维度归因 + 规则总结）。

    时间点不足两个（期间与端点均不可算）返回 None；异动为 noise 时返回
    仅含趋势描述的结果（跳过维度归因）。主指标与次要指标共用本函数。
    """
    change: Optional[Dict[str, Any]] = None
    used_period = use_period
    if used_period:
        change = period_change(rows, time_col, metric)
        if change is None:
            # 期间划分不可行（< 2 个时间点）：回落端点口径
            used_period = False
    if not used_period:
        change = metric_change(rows, time_col, metric)
    if change is None:
        return None

    # 异动前置判定：本期时间点序列 + 期间变化率
    time_values = _time_point_totals(rows, time_col, metric)
    anomaly = detect_anomaly(time_values, change.get("change_rate"))

    # noise（波动处于正常范围）：只输出趋势描述，**不计算**维度归因——
    # 避免把随机波动解释成业务原因（问题清单 #2）。
    if anomaly["status"] == "noise":
        global_text = (
            period_global_summary(change) if used_period else global_summary(change)
        )
        return {
            "ok": True,
            "metric": metric,
            "global_summary": global_text,
            "change": change,
            "compare_mode": "period" if used_period else "endpoint",
            "anomaly": anomaly,
            "dimensions": {},
            "same_contribution_list": [],
            "opposite_contribution_list": [],
            "added_members": [],
            "removed_members": [],
            "smart_summary": f"{global_text}{anomaly['message']}",
            "primary_dim": None,
            "action_hints": [],
            "skipped_dimensions": list(dims),
        }

    dim_results: Dict[str, List[Dict[str, Any]]] = {}
    for dim in dims:
        if used_period:
            dim_results[dim] = period_dim_attribution(rows, time_col, dim, metric)
        else:
            dim_results[dim] = dim_attribution(rows, time_col, dim, metric)

    # 首个有结果的维度作为主维度，产出同向/反向 TOP 与规则总结
    primary_dim = next((d for d in dims if dim_results.get(d)), None)
    primary_results = dim_results.get(primary_dim, []) if primary_dim else []
    # added/removed 成员不参与同向/反向 TOP（单独列示，避免结构变化混入涨跌归因）
    kept_only = [r for r in primary_results if r.get("presence", "kept") == "kept"]
    contrib = contribution_top(kept_only, change.get("change_value"))

    if used_period:
        added = [r for r in primary_results if r.get("presence") == "added"]
        removed = [r for r in primary_results if r.get("presence") == "removed"]
        global_text = period_global_summary(change)
        summary = period_smart_summary(
            change, contrib["same"], contrib["opposite"], global_text, added, removed
        )
    else:
        added, removed = [], []
        global_text = global_summary(change)
        summary = smart_summary(change, contrib["same"], contrib["opposite"], global_text)

    return {
        "ok": True,
        "metric": metric,
        "global_summary": global_text,
        "change": change,
        "compare_mode": "period" if used_period else "endpoint",
        "anomaly": anomaly,
        "dimensions": _trim_dims(dim_results),
        "same_contribution_list": contrib["same"],
        "opposite_contribution_list": contrib["opposite"],
        "added_members": added,
        "removed_members": removed,
        "smart_summary": summary,
        "primary_dim": primary_dim,
        # FR3：基于确定性贡献 TOP 生成的行动建议线索（无知识库依赖，供 LLM 组织建议）
        "action_hints": _build_action_hints(
            change, contrib["same"], contrib["opposite"], primary_dim
        ),
    }


def _compute_cross(
    query_result: Dict[str, Any],
    dsl: Dict[str, Any],
    ds: Any,
    base_result: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    """两维交叉归因：结果含 ≥2 个业务维度且期间口径时计算 (主维度 × 第二维度)。

    纯 Python 计算、不取数（材料已在手）；endpoint 口径 / 维度不足 / 开关关闭
    返回 None（跳过交叉段，不阻断）。
    """
    if not ds.enabled or not ds.cross_enabled:
        return None
    if not base_result.get("ok") or base_result.get("compare_mode") != "period":
        return None
    if (base_result.get("anomaly") or {}).get("status") not in ("significant", "mild"):
        return None
    columns = query_result.get("columns") or []
    rows = rows_to_dicts(query_result)
    if not rows:
        return None
    time_col, has_time = _detect_time_column(columns, rows)
    if not has_time:
        return None
    metric = base_result.get("metric")
    if not metric:
        return None
    dims = [d for d in (dsl.get("dimensions") or []) if d in columns and d != time_col]
    if len(dims) < 2:
        return None
    dim_a = base_result.get("primary_dim") or dims[0]
    if dim_a not in dims:
        dim_a = dims[0]
    dim_b = next((d for d in dims if d != dim_a), None)
    if dim_b is None:
        return None
    return cross_attribution(rows, time_col, dim_a, dim_b, metric, ds.max_cross_combos)

