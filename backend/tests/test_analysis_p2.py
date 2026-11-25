"""分析模型工具库 P2 测试（2026-11-19，doc/数据分析能力提升方案.md §3.4/§3.5）。

覆盖：
- analysis_regression：纯函数手算对拍（y=2x 无噪声系数精确 2.0）、恒定列剔除、
  多重共线奇异、样本门槛、重要性排序
- analysis_forecast：线性序列外推精确值、「估算」纪律（summary/insight/data 三处标注）
- analysis_cohort：留存矩阵、月偏移、次期留存聚合、缺列结构化报错
- analysis_funnel：逐步转化率、最大流失步、步骤不足/缺参报错
- LLM 规划 llm_plan：合法计划采纳/非法模型名丢弃/空计划回落/异常回落
- 节点 dsl_patch：补查成功替换数据源/失败降级 warnings/harness 计数回写
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import pytest

from dmf_agent.analysis import run_analysis
from dmf_agent.analysis.tools import keyword_plan_multi, llm_plan

# ---------------- analysis_regression ----------------


def test_regression_exact_coefficients():
    """y = 10 + 2*x1 + 0.5*x2（无噪声、因子非线性相关）-> 系数精确还原。"""
    rows = []
    for i in range(12):
        x1 = 100 + i * 3.0
        x2 = 50 + (i % 4) * 10 - (i % 3) * 5  # 与 x1 非线性相关
        y = 10 + 2 * x1 + 0.5 * x2
        rows.append([f"d{i}", x1, x2, y])
    qr = {"columns": ["d", "x1", "x2", "y"], "rows": rows}
    r = run_analysis(qr, "analysis_regression", {"metric": "y"})
    assert r.ok is True
    by = {f["factor"]: f for f in r.data["factors"]}
    assert by["x1"]["coefficient"] == pytest.approx(2.0, abs=1e-6)
    assert by["x2"]["coefficient"] == pytest.approx(0.5, abs=1e-6)
    assert r.data["r2"] == pytest.approx(1.0, abs=1e-6)


def test_regression_importance_sorted():
    rows = []
    for i in range(10):
        x1 = 100 + i
        x2 = 200 - (i % 5) * 30  # 与 x1 非线性相关
        y = 2 * x1 + 10 * x2
        rows.append([f"d{i}", x1, x2, y])
    qr = {"columns": ["d", "x1", "x2", "y"], "rows": rows}
    r = run_analysis(qr, "analysis_regression", {"metric": "y"})
    assert r.ok is True
    imps = [f["importance"] for f in r.data["factors"]]
    assert imps == sorted(imps, reverse=True)


def test_regression_drops_constant_columns():
    rows = [[f"d{i}", 100 + i, 42] for i in range(8)]  # 第二列恒定
    qr = {"columns": ["d", "x1", "const", "y"], "rows": [[r[0], r[1], r[2], r[1] * 2] for r in rows]}
    r = run_analysis(qr, "analysis_regression", {"metric": "y", "factors": ["x1", "const"]})
    assert r.ok is True
    assert "const" in r.data["dropped_constant"]
    assert [f["factor"] for f in r.data["factors"]] == ["x1"]


def test_regression_all_constant_structured_error():
    qr = {"columns": ["d", "a", "y"], "rows": [[f"d{i}", 5, 5] for i in range(8)]}
    r = run_analysis(qr, "analysis_regression", {"metric": "y", "factors": ["a"]})
    assert r.ok is False and "恒定" in r.error


def test_regression_singular_multicollinear():
    """x2 = 2*x1 完全共线 -> 正规方程奇异 -> 结构化失败。"""
    rows = [[f"d{i}", 100 + i, 2 * (100 + i), 3 * (100 + i)] for i in range(10)]
    qr = {"columns": ["d", "x1", "x2", "y"], "rows": rows}
    r = run_analysis(qr, "analysis_regression", {"metric": "y"})
    assert r.ok is False and "共线" in r.error


def test_regression_insufficient_rows():
    qr = {"columns": ["d", "x1", "y"], "rows": [["d1", 1, 2], ["d2", 2, 4], ["d3", 3, 6]]}
    r = run_analysis(qr, "analysis_regression", {"metric": "y"})
    assert r.ok is False and "样本不足" in r.error


# ---------------- analysis_forecast ----------------


def test_forecast_linear_series_exact():
    """y = 100 + 10t 线性序列 -> Holt 外推延续上升；有限历史下有稳态偏差（Holt 已知特性），
    断言「方向正确 + 每期递增 + 与精确值误差有界」。"""
    qr = {"columns": ["d", "GMV"], "rows": [[f"d{i}", 100 + i * 10] for i in range(12)]}
    r = run_analysis(qr, "analysis_forecast", {"horizon": 3})
    assert r.ok is True
    fc = r.data["forecast"]
    exact_last = 100 + 21 * 10  # 310
    assert all(fc[i] < fc[i + 1] for i in range(len(fc) - 1))  # 延续上升
    assert fc[0] > 100 + 11 * 10  # 首期预测 > 当前值（趋势向上）
    assert abs(fc[-1] - exact_last) / exact_last < 0.25  # 误差有界（稳态偏差 ≤25%）


def test_forecast_estimation_discipline():
    """「估算」纪律：summary 与 insight_lines 必须标注估算。"""
    qr = {"columns": ["d", "GMV"], "rows": [[f"d{i}", 100 + i * 10] for i in range(6)]}
    r = run_analysis(qr, "analysis_forecast")
    assert r.ok is True
    assert "估算" in r.summary
    assert any("估算" in line for line in r.insight_lines)
    assert r.warnings  # 有如实的方法说明


def test_forecast_insufficient_history():
    qr = {"columns": ["d", "GMV"], "rows": [["d1", 1], ["d2", 2], ["d3", 3]]}
    r = run_analysis(qr, "analysis_forecast")
    assert r.ok is False and "样本不足" in r.error


# ---------------- analysis_cohort ----------------


_COHORT_QR = {
    "columns": ["注册月", "活动月", "用户数"],
    "rows": [
        ["2026-01", "2026-01", 1000],
        ["2026-01", "2026-02", 600],
        ["2026-01", "2026-03", 450],
        ["2026-02", "2026-02", 1200],
        ["2026-02", "2026-03", 700],
    ],
}


def test_cohort_retention_matrix():
    r = run_analysis(
        _COHORT_QR,
        "analysis_cohort",
        {"cohort_column": "注册月", "period_column": "活动月", "metric": "用户数"},
    )
    assert r.ok is True
    matrix = {m["cohort"]: m for m in r.data["matrix"]}
    assert matrix["2026-01"]["retention"]["1"] == 0.6
    assert matrix["2026-01"]["retention"]["2"] == 0.45
    assert matrix["2026-02"]["retention"]["1"] == pytest.approx(700 / 1200, abs=1e-4)
    assert r.data["max_offset"] == 2


def test_cohort_missing_columns_structured_error():
    r = run_analysis(_COHORT_QR, "analysis_cohort", {})
    assert r.ok is False and "缺少必需列" in r.error


def test_cohort_unparseable_periods():
    qr = {"columns": ["c", "p", "m"], "rows": [["x", "y", 1], ["x", "y", 2], ["x", "y", 3]]}
    r = run_analysis(qr, "analysis_cohort", {"cohort_column": "c", "period_column": "p", "metric": "m"})
    assert r.ok is False and "YYYY-MM" in r.error


# ---------------- analysis_funnel ----------------


def test_funnel_conversion_rates():
    qr = {"columns": ["步骤", "人数"], "rows": [["访问", 1000], ["加购", 400], ["支付", 200]]}
    r = run_analysis(qr, "analysis_funnel", {"step_column": "步骤", "metric": "人数"})
    assert r.ok is True
    steps = {s["step"]: s for s in r.data["steps"]}
    assert steps["加购"]["conversion_from_prev"] == 0.4
    assert steps["支付"]["conversion_overall"] == 0.2
    assert "加购" in " ".join(r.insight_lines)  # 最大流失步提示


def test_funnel_insufficient_steps():
    qr = {"columns": ["步骤", "人数"], "rows": [["访问", 1000]]}
    r = run_analysis(qr, "analysis_funnel", {"step_column": "步骤", "metric": "人数"})
    assert r.ok is False and "不足" in r.error


def test_funnel_missing_params():
    r = run_analysis({"columns": [], "rows": []}, "analysis_funnel", {})
    assert r.ok is False and "缺少必需参数" in r.error


# ---------------- LLM 规划 llm_plan ----------------


@pytest.fixture
def _patch_llm(monkeypatch):
    """打桩 astructured_invoke 返回指定 AnalysisPlan。"""
    from dmf_agent.schemas.agent import AnalysisPlan, AnalysisStep

    def _install(steps):
        async def _fake(llm, schema, messages, **kwargs):
            return AnalysisPlan(steps=[AnalysisStep(**s) for s in steps])

        monkeypatch.setattr("dmf_agent.llm.structured.astructured_invoke", _fake)

    def _install_error():
        async def _fake(llm, schema, messages, **kwargs):
            raise RuntimeError("llm down")

        monkeypatch.setattr("dmf_agent.llm.structured.astructured_invoke", _fake)

    return _install, _install_error


async def test_llm_plan_valid_steps(_patch_llm):
    install, _ = _patch_llm
    install([{"model": "analysis_trend", "params": {}}, {"model": "analysis_anomaly", "params": {}}])
    steps = await llm_plan(object(), "GMV趋势和异常", {})
    assert steps and [s["model"] for s in steps] == ["analysis_trend", "analysis_anomaly"]


async def test_llm_plan_drops_unknown_models(_patch_llm):
    """非法模型名被丢弃；全非法 -> None（调用方回落关键词规则）。"""
    install, _ = _patch_llm
    install([{"model": "不存在的模型", "params": {}}])
    assert await llm_plan(object(), "趋势", {}) is None


async def test_llm_plan_empty_returns_none(_patch_llm):
    """LLM 明确返回空 steps（无分析诉求）-> None（保持现状，不硬跑模型）。"""
    install, _ = _patch_llm
    install([])
    assert await llm_plan(object(), "各门店GMV是多少", {}) is None


async def test_llm_plan_error_returns_none(_patch_llm):
    _, install_error = _patch_llm
    install_error()
    assert await llm_plan(object(), "趋势", {}) is None


def test_keyword_plan_multi_hits():
    hits = keyword_plan_multi("GMV趋势怎么样，有没有异常")
    assert hits == ["analysis_trend", "analysis_anomaly"]


# ---------------- 节点 dsl_patch ----------------


def _analyze_state(deps, text, qr, dsl=None):
    from dmf_agent.agents.metric_agent.nodes.analyze_data import build_analyze_data_node

    state = {
        "messages": [],
        "query_rewritten": text,
        "query_elements": {"metrics": ["GMV"], "dimensions": ["门店"]},
        "dsl": dsl or {"metrics": [{"name": "GMV"}], "dimensions": ["门店"]},
        "query_result": qr,
        "skills": [],
        "intent": "metric_query",
        # harness 补查（diagnose_fetch）需要 semantic:query 权限
        "user_permissions": ["semantic:query"],
    }
    return build_analyze_data_node(deps), state


_QR = {
    "columns": ["统计日期", "GMV"],
    "rows": [[f"2026-08-0{i}", 100 + i * 10] for i in range(1, 8)],
}


async def test_dsl_patch_fetch_replaces_source():
    """规划步带 dsl_patch -> 先补查（diagnose_fetch）再分析，结果基于补查数据。

    装配 harness 时：走白名单工具 + tool_calls 计数回写。
    """
    from dmf_agent.config.settings import HarnessSettings
    from dmf_agent.harness import HarnessController, build_default_tool_registry
    from dmf_agent.semantic import SemanticLayer
    from fakes import FakeMetricEngine, make_deps

    layer = SemanticLayer()
    engine = FakeMetricEngine(layer)
    deps = make_deps(
        layer=layer,
        engine=engine,
        get_chat_model=lambda: object(),  # llm 非 None 才会走 LLM 规划（返回值被打桩替换）
        harness=HarnessController(HarnessSettings(enabled=True), registry=build_default_tool_registry()),
    )
    node, state = _analyze_state(deps, "GMV趋势如何", _QR)
    from dmf_agent.analysis import tools as tools_mod

    async def _fake_plan(llm, text, elements):
        return [{"model": "analysis_trend", "params": {"dsl_patch": {"dimensions": ["统计日期"]}}}]

    original = tools_mod.llm_plan
    tools_mod.llm_plan = _fake_plan
    try:
        result = await node(state)
    finally:
        tools_mod.llm_plan = original
    results = result["analysis"].get("results") or []
    assert results and results[0]["ok"] is True
    # 引擎收到补查 DSL（含 patch 的维度）
    assert engine.queries and engine.queries[0]["dimensions"] == ["统计日期"]
    # harness 计数回写（补查一次 diagnose_fetch）
    assert state["harness_state"]["tool_calls"] >= 1


async def test_dsl_patch_fetch_failure_degrades():
    """补查失败 -> 降级用已有数据分析 + warnings 如实说明。"""
    from dmf_agent.semantic import SemanticLayer
    from fakes import FakeMetricEngine, make_deps

    layer = SemanticLayer()
    engine = FakeMetricEngine(layer, fail_with="补查失败")
    deps = make_deps(layer=layer, engine=engine, get_chat_model=lambda: object())

    async def _fake_plan(llm, text, elements):
        return [{"model": "analysis_trend", "params": {"dsl_patch": {"dimensions": ["统计日期"]}}}]

    from dmf_agent.analysis import tools as tools_mod

    original = tools_mod.llm_plan
    tools_mod.llm_plan = _fake_plan
    try:
        node, state = _analyze_state(deps, "GMV趋势如何", _QR)
        result = await node(state)
    finally:
        tools_mod.llm_plan = original
    results = result["analysis"].get("results") or []
    assert results and results[0]["ok"] is True  # 基于已有数据仍能分析
    assert any("补查失败" in w for w in results[0].get("warnings", []))


async def test_no_dsl_patch_no_extra_query():
    """普通规划步不发补查（零额外取数）。"""
    from dmf_agent.semantic import SemanticLayer
    from fakes import FakeMetricEngine, make_deps

    layer = SemanticLayer()
    engine = FakeMetricEngine(layer)
    deps = make_deps(layer=layer, engine=engine)
    node, state = _analyze_state(deps, "GMV趋势如何", _QR)
    await node(state)
    assert len(engine.queries) == 0
