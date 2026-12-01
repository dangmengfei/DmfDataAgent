"""归因节点：主指标概况 + 维度值归因 + 规则总结（P1/P2 增强）。

迁移自老 plugin/diagnosis/ 的 Diagnosis 编排核心
（get_metric_info_output / get_dim_cause_data / get_contribution_list /
get_smart_summary_rule）。复用 execute_query 已取回的明细做纯 Python 归因，
输出写入 state.diagnosis 供 synthesize_answer 引用。

P1 增强（2026-11-12，见 doc/归因分析优化方案.md，DMF_DIAGNOSIS-* 可整体关闭回退旧行为）：
- 期间对比：本期（时间轴后半段）vs 上期（前半段）替代端点对比（compare_mode=endpoint
  时保留旧行为；时间点不足两个时自动回落端点逻辑）；
- 异动前置：先判定波动是否显著（significant/mild/noise/insufficient，纯 Python），
  noise 只输出趋势描述、跳过维度归因，避免把随机波动解释成业务原因；
- 自动补维度：取数结果缺时间列或没有任何维度分组时，从语义层取该指标可用维度
  自动补发一次 GROUP BY 查询（走 harness 白名单工具 `diagnose_fetch`），
  LLM 可规划优先维度（结构化输出），失败降级用原始数据、如实说明；
- 结构变化标注：维度成员新增（added）/消失（removed）单独列示，不与涨跌混排。

P2 增强（2026-11-16，方案 §6）：
- 两维交叉归因（`diagnosis/core.py::cross_attribution`）：结果含 ≥2 个业务维度且
  期间口径时，输出 (主维度 × 第二维度) 的交叉贡献矩阵——纯计算零取数；
- 递归下钻（`_drilldown`）：对贡献 TOP 维值用**新维度**再切一刀（depth ≤
  max_drill_depth，每层一次 `diagnose_fetch` 补取数，下钻取数 DSL 会**过滤到父维值**）；
  路径规划 LLM 优先（`diagnosis_plan` prompt + DiagnosisPlanStep，模型驱动），
  无 LLM/失败/非法动作回落规则兜底（固定一层：贡献最大维值 + 声明顺序首个候选维度）；
  仅在异动判定 significant 时触发（轻度波动不值得额外取数）；
- 行动建议接知识库（`_advice_docs`）：以「指标 + TOP 维值」调 harness 工具
  `retrieve_knowledge`，命中片段供答复组织建议；无命中/无权限/降级保留模板建议。

因子归因与指标树归因已在 P3 落地（见 diagnosis/factors.py、diagnosis/tree.py），由 diagnose_parts 实现。
"""

from __future__ import annotations

import logging
from typing import Any, Dict

from dmf_agent.agents.metric_agent.deps import AgentDeps
from dmf_agent.core.state import AgentState
from dmf_agent.harness import HarnessContext, HarnessState
from dmf_agent.agents.metric_agent.nodes.diagnose_parts.advice import _advice_docs
from dmf_agent.agents.metric_agent.nodes.diagnose_parts.drill import _drilldown
from dmf_agent.agents.metric_agent.nodes.diagnose_parts.factor_tree import (
    _factor_attribution,
    _tree_attribution,
)
from dmf_agent.agents.metric_agent.nodes.diagnose_parts.fetch import _fetch_diagnosis_data
from dmf_agent.agents.metric_agent.nodes.diagnose_parts.pure import (  # noqa: F401 - 测试与兼容路径直接引用
    _compute_cross,
    _diagnose,
    _metric_relations,
)

logger = logging.getLogger(__name__)


def build_diagnose_node(deps: AgentDeps):
    async def diagnose(state: AgentState) -> Dict[str, Any]:
        ds = deps.diagnosis_settings
        # harness 计数器贯穿 P1 补取数 / P2 下钻与建议召回，预算累计与 execute_query 同口径
        harness_state_raw = state.get("harness_state") or {}
        hstate = HarnessState(
            rounds=harness_state_raw.get("rounds", 0),
            tool_calls=harness_state_raw.get("tool_calls", 0),
            tokens_used=harness_state_raw.get("tokens_used", 0),
        )
        hctx = HarnessContext(
            session_id=state.get("session_id") or "",
            user_id=state.get("user_id") or "",
            tenant_id=state.get("tenant_id") or "",
            round_id=state.get("round_id") or "",
            user_permissions=list(state.get("user_permissions") or []),
        )
        initial_tool_calls = hstate.tool_calls

        # P1：自动补时间/维度取数（缺时间轴/无业务维度时）
        query_result = await _fetch_diagnosis_data(state, deps, hstate, hctx)
        dsl = dict(state.get("dsl") or {})
        # 补取数成功时，归因口径以**补取数的 DSL** 为准（维度列在补取数结果里，
        # 仍用原 DSL 会导致维度归因读不到列）；失败/未触发时透传原始 DSL。
        fetch_dsl = query_result.get("_diagnosis_fetch_dsl")
        if fetch_dsl:
            dsl["dimensions"] = list(fetch_dsl.get("dimensions") or [])
        # 期间/端点口径（P1）：settings 可整体关闭或显式 endpoint
        if ds.enabled and ds.compare_mode == "period":
            dsl.setdefault("compare_mode", "period")
        else:
            dsl["compare_mode"] = "endpoint"
        result = _diagnose(query_result, dsl)
        warnings = [w for w in (query_result.get("_diagnosis_warnings") or []) if w]

        # ---- P2：交叉归因（零取数）+ 递归下钻（补取数）+ 行动建议召回（均不阻断） ----
        if result.get("ok") and ds.enabled:
            cross = _compute_cross(query_result, dsl, ds, result)
            if cross:
                result["cross"] = cross
            drilldown, drill_warnings = await _drilldown(
                state, deps, result, dsl, hstate, hctx
            )
            if drilldown:
                result["drilldown"] = drilldown
            warnings.extend(drill_warnings)
            advice = await _advice_docs(state, deps, result, hstate, hctx)
            if advice:
                result["advice_docs"] = advice

            # ---- P3：因子归因（每个因子一次补取数）+ 指标树归因（每个子指标一次） ----
            if result.get("anomaly", {}).get("status") == "significant":
                factors, f_warnings = await _factor_attribution(
                    state, deps, result, dsl, hstate, hctx
                )
                if factors:
                    result["factors"] = factors
                warnings.extend(f_warnings)
                tree, t_warnings = await _tree_attribution(
                    state, deps, result, dsl, hstate, hctx
                )
                if tree:
                    result["tree"] = tree
                warnings.extend(t_warnings)

        if warnings:
            result["warnings"] = warnings
        if fetch_dsl:
            result["fetched_dsl"] = fetch_dsl
        logger.info("归因结果：%s", result)
        update: Dict[str, Any] = {"diagnosis": result}
        # 补取数/下钻/召回经 harness 消耗轮次/工具调用计数 -> 回写预算
        if hstate.tool_calls > initial_tool_calls:
            update["harness_state"] = hstate.snapshot()
        return update

    return diagnose

