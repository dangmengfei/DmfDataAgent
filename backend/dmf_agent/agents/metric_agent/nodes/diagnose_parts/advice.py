"""归因行动建议：以指标与 TOP 维值调知识库召回（retrieve_knowledge）。
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List

from dmf_agent.agents.metric_agent.deps import AgentDeps
from dmf_agent.core.state import AgentState
from dmf_agent.harness import HarnessContext, HarnessState



logger = logging.getLogger(__name__)

async def _advice_docs(
    state: AgentState,
    deps: AgentDeps,
    base_result: Dict[str, Any],
    hstate: HarnessState,
    hctx: HarnessContext,
) -> List[Dict[str, Any]]:
    """行动建议知识召回（P2，方案 §6.4）：以「指标 + TOP 维值」检索口径/运营文档。

    走 harness 白名单工具 `retrieve_knowledge`（无 knowledge 权限会被拒——
    属预期降级）。无命中 / RAG 降级 / 检索器未装配一律返回空列表，
    保留既有模板 action_hints，不阻断主链路。
    """
    ds = deps.diagnosis_settings
    if not ds.enabled or not ds.advice_rag_enabled:
        return []
    retriever = deps.retriever
    if retriever is None or not base_result.get("ok"):
        return []
    same = base_result.get("same_contribution_list") or []
    opposite = base_result.get("opposite_contribution_list") or []
    terms = [str(base_result.get("metric") or "")]
    for item in list(opposite[:1]) + list(same[:1]):
        if item:
            terms.append(f"{item.get('dim_name')}={item.get('dim_value')}")
    query = " ".join(t for t in terms if t).strip()
    if not query:
        return []

    tenant_id = state.get("tenant_id") or None
    owner_id = state.get("user_id") or None

    async def _raw():
        try:
            return await retriever.retrieve(query, tenant_id=tenant_id, owner_id=owner_id)
        except TypeError:
            # 自定义检索器实现未跟上租户参数：降级为不隔离调用
            return await retriever.retrieve(query)

    harness = getattr(deps, "harness", None)
    try:
        if harness is not None:
            docs = await harness.invoke(
                "retrieve_knowledge", {"query": query}, hctx, hstate, _raw
            )
        else:
            docs = await _raw()
    except Exception as exc:  # noqa: BLE001 - 无权限/RAG 降级：保留模板建议，不阻断
        logger.info("归因行动建议知识召回未生效（保留模板建议）：%s", exc)
        return []

    out: List[Dict[str, Any]] = []
    for d in (docs or [])[:3]:
        if isinstance(d, dict) and d.get("content"):
            out.append(
                {
                    "title": str(d.get("title") or d.get("source") or "")[:80],
                    "content": str(d.get("content") or "")[:400],
                    "source": str(d.get("source") or "")[:80],
                    "score": d.get("score"),
                }
            )
    return out

