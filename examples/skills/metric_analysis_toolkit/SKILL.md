---
name: metric_analysis_toolkit
description: 指标深度分析工具包：按「趋势 → 异动 → 帕累托」三步分析指标，输出结构化结论
version: 1
triggers: [深度分析, 分析工具包, 趋势加异动, 工具包分析]
tools: [execute_query, run_analysis, retrieve_knowledge]
inputs:
  - name: metric
    description: 指标名，如 GMV
    required: true
  - name: dimension
    description: 分析维度名，如 渠道（可选，默认由取数结果推断）
    required: false
  - name: horizon
    description: 预测期数（可选，默认 3）
    required: false
steps:
  - tool: execute_query
    arguments: {dsl: {metrics: [{name: "${metric}"}], dimensions: ["${dimension}"], time_range: {start: "2026-01-01", end: "2026-12-31", granularity: "day"}}}
  - tool: run_analysis
    arguments: {model: "analysis_trend", params: {metric: "${metric}"}, query_result: "${steps.0.result}"}
  - tool: run_analysis
    arguments: {model: "analysis_anomaly", params: {metric: "${metric}"}, query_result: "${steps.0.result}"}
  - tool: run_analysis
    arguments: {model: "analysis_pareto", params: {metric: "${metric}", dimension: "${dimension}"}, query_result: "${steps.0.result}"}
  - tool: retrieve_knowledge
    optional: true
    arguments: {query: "${metric} 口径说明"}
---
# 指标深度分析工具包

按 **趋势 → 异动 → 帕累托** 三步分析指标：

1. **趋势**：线性回归斜率与拟合优度，判断指标整体走向（上升/下降/平稳）；
2. **异动**：判定波动是否显著（significant/mild/noise），并列出 3σ 离群点；
3. **帕累托**：按维度成员降序，给出贡献 80% 的头部成员清单。

## 输出要求

1. 先给一句结论（指标整体走势 + 是否存在显著异动）；
2. 再按三步分节列出**确定性计算结果**（数值照抄工具输出，不要改写）；
3. 异动为 `noise`（正常波动）时，**不要**编造业务原因，如实说明「未发现显著异动」；
4. 帕累托部分说明「头部 N 个成员贡献了 X%」，并列出具体成员；
5. 若召回了口径文档，用它解释指标定义，但不要用文档内容覆盖计算结果；
6. 相关性、回归类结论只表述「关联」，不要表述为「导致」。
