"""评测用例（迁移自老系统 sa_utils/tuner.py + auto_test*.py 的回归问题集）。

v2 以意图 + 要素（指标/技能）为断言维度，mock 模式下可离线回归；
真实 LLM 配置后同一套用例做准确率回归（Phase 1 遗留的意图回归在此持续化）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List


@dataclass
class EvalCase:
    name: str
    query: str
    expected_intent: str
    expected_metrics: List[str] = field(default_factory=list)
    expected_skills: List[str] = field(default_factory=list)
    # 期望触发的分析模型（2026-11-19 P2，数据分析能力提升）：问句含分析诉求时断言
    # analysis.results 中出现了哪些模型（子集匹配——结果中至少包含这些模型，允许多）
    expected_models: List[str] = field(default_factory=list)


DEFAULT_CASES: List[EvalCase] = [
    EvalCase(name="metric_simple", query="查一下近7天的GMV趋势",
             expected_intent="metric_query", expected_metrics=["GMV"]),
    EvalCase(name="metric_with_skill", query="查一下近7天的GMV趋势，画个图",
             expected_intent="metric_query", expected_metrics=["GMV"],
             expected_skills=["chart_visualization"]),
    EvalCase(name="diagnosis", query="近7天GMV为什么下降了，帮我做个归因分析",
             expected_intent="diagnosis", expected_metrics=["GMV"]),
    EvalCase(name="knowledge", query="什么是北极星指标，文档里有说明吗",
             expected_intent="knowledge_qa"),
    EvalCase(name="dimension", query="北京有哪些门店",
             expected_intent="dimension_query"),
    EvalCase(name="chitchat", query="你好呀",
             expected_intent="chitchat"),
    # ---- 分析模型用例（2026-11-19 P2）：断言 analysis.results 触发了期望模型 ----
    EvalCase(name="analysis_trend", query="近7天GMV走势怎么样，帮我分析下趋势",
             expected_intent="metric_query", expected_metrics=["GMV"],
             expected_models=["analysis_trend"]),
    EvalCase(name="analysis_anomaly", query="近7天GMV有没有异常波动",
             expected_intent="metric_query", expected_metrics=["GMV"],
             expected_models=["analysis_anomaly"]),
    EvalCase(name="analysis_pareto", query="各门店GMV做个二八分析，看头部贡献",
             expected_intent="metric_query", expected_metrics=["GMV"],
             expected_models=["analysis_pareto"]),
]
