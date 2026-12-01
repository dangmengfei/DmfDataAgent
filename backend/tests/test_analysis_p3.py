"""数据分析能力提升 P3 测试（2026-11，方案 §修订）：scipy 可选 extra + skill 可选步骤。

覆盖：
- stats_backend：探测降级纪律（未装 scipy -> approximate 模式）、welch_t_test 未装返回 None、
  stats_backend 信息完整
- compare 模型：method 字段如实标注（approximate/精确）、未装 scipy 时 warnings 提示安装
- Skill 可选步骤：optional 失败跳过继续（整包 ok）、非 optional 失败仍中止（原语义不变）、
  optional 步骤在 trace 中记 error
- optional 解析：frontmatter `optional: true` 被正确解析
"""

import sys
from pathlib import Path


sys.path.insert(0, str(Path(__file__).parent))

# ---------------- stats_backend（降级纪律） ----------------


def test_stats_backend_info_shape():
    from dmf_agent.analysis.stats_backend import stats_backend

    info = stats_backend()
    assert set(info) == {"scipy", "numpy", "scipy_version", "numpy_version", "mode"}
    assert info["mode"] in ("precise", "approximate")
    # mode 与 scipy 探测一致
    assert (info["mode"] == "precise") == bool(info["scipy"])


def test_welch_t_test_none_without_scipy(monkeypatch):
    """未装 scipy -> welch_t_test 返回 None（调用方走近似），不抛错。"""
    import dmf_agent.analysis.stats_backend as sb

    monkeypatch.setattr(sb, "get_scipy", lambda: None)
    assert sb.welch_t_test([1, 2, 3], [4, 5, 6]) is None


def test_welch_t_test_sample_too_small(monkeypatch):
    import dmf_agent.analysis.stats_backend as sb

    class _FakeScipy:
        class stats:
            @staticmethod
            def ttest_ind(x, y, equal_var):
                raise AssertionError("样本不足不应触达 scipy")

    monkeypatch.setattr(sb, "get_scipy", lambda: _FakeScipy())
    assert sb.welch_t_test([1], [2]) is None


def test_t_critical_none_without_scipy(monkeypatch):
    import dmf_agent.analysis.stats_backend as sb

    monkeypatch.setattr(sb, "get_scipy", lambda: None)
    assert sb.t_critical(8.0) is None


# ---------------- compare 模型的 method 标注 ----------------


def _compare_qr():
    return {
        "columns": ["渠道", "GMV"],
        "rows": [
            ["线上", 100], ["线上", 102], ["线上", 98],
            ["线下", 50], ["线下", 52], ["线下", 48],
        ],
    }


def test_compare_marks_approximate_without_scipy(monkeypatch):
    import dmf_agent.analysis.compare as cmp_mod

    monkeypatch.setattr(cmp_mod, "welch_t_test", lambda a, b: None)
    from dmf_agent.analysis import run_analysis

    r = run_analysis(
        _compare_qr(), "analysis_compare",
        {"group_column": "渠道", "group_a": "线上", "group_b": "线下"},
    )
    assert r.ok is True
    assert r.data["method"] == "welch-t-approximate"
    assert r.data["p_value"] is None
    assert any("scipy" in w for w in r.warnings)  # 如实提示可启用精确检验


def test_compare_marks_exact_with_scipy(monkeypatch):
    import dmf_agent.analysis.compare as cmp_mod

    fake = {
        "t": 50.0, "p": 1e-9, "df": 8.0,
        "ci_low": 47.69, "ci_high": 52.31, "significant": True,
    }
    monkeypatch.setattr(cmp_mod, "welch_t_test", lambda a, b: fake)
    from dmf_agent.analysis import run_analysis

    r = run_analysis(
        _compare_qr(), "analysis_compare",
        {"group_column": "渠道", "group_a": "线上", "group_b": "线下"},
    )
    assert r.ok is True
    assert r.data["method"] == "welch-t-exact"
    assert r.data["p_value"] == 1e-9
    assert r.data["t_stat"] == 50.0
    assert not any("scipy" in w for w in r.warnings)  # 精确模式无需提示
    assert any("p=" in line for line in r.insight_lines)  # 结论含 p 值


# ---------------- Skill 可选步骤 ----------------


def test_skill_step_optional_parsed():
    from dmf_agent.skills.package import parse_skill_package

    md = """---
name: t
description: 测试
version: 1
triggers: [t]
tools: [execute_query]
steps:
  - tool: execute_query
    arguments: {}
  - tool: retrieve_knowledge
    optional: true
    arguments: {query: "x"}
---
正文
"""
    pkg = parse_skill_package(md)
    assert pkg.steps[0].optional is False
    assert pkg.steps[1].optional is True


async def test_skill_optional_failure_skips_and_continues():
    """optional 步骤失败 -> 跳过继续，整包 ok，后续步骤仍执行。"""
    from dmf_agent.skills.executor import SkillExecutor
    from dmf_agent.skills.package import parse_skill_package

    from fakes import make_deps

    md = """---
name: t
description: 测试
version: 1
triggers: [t]
tools: [execute_query, retrieve_knowledge, run_analysis]
inputs:
  - name: metric
    required: true
steps:
  - tool: retrieve_knowledge
    optional: true
    arguments: {query: "口径"}
  - tool: run_analysis
    arguments: {model: "analysis_stats", query_result: {columns: [指标, 值], rows: [[A, 1], [B, 2], [C, 3]]}}
---
正文
"""
    pkg = parse_skill_package(md)
    deps = make_deps()  # retriever=None -> 召回失败（可选）
    executor = SkillExecutor(
        get_chat_model=deps.get_chat_model,
        metric_engine=deps.metric_engine,
        retriever=None,
    )
    result = await executor.run(pkg, inputs={"metric": "GMV"})
    assert result["ok"] is True, result.get("message")
    steps = result.get("steps") or []
    assert steps[0]["tool"] == "retrieve_knowledge" and steps[0]["status"] == "error"
    assert steps[1]["tool"] == "run_analysis" and steps[1]["status"] == "ok"  # 后续步骤继续


async def test_skill_non_optional_failure_still_aborts():
    """非 optional 步骤失败 -> 整包失败（原语义不变，向后兼容）。"""
    from dmf_agent.skills.executor import SkillExecutor
    from dmf_agent.skills.package import parse_skill_package

    from fakes import make_deps

    md = """---
name: t
description: 测试
version: 1
triggers: [t]
tools: [retrieve_knowledge, run_analysis]
steps:
  - tool: retrieve_knowledge
    arguments: {query: "口径"}
  - tool: run_analysis
    arguments: {model: "analysis_stats", query_result: {columns: [a], rows: [[1]]}}
---
正文
"""
    pkg = parse_skill_package(md)
    deps = make_deps()
    executor = SkillExecutor(
        get_chat_model=deps.get_chat_model,
        metric_engine=deps.metric_engine,
        retriever=None,
    )
    result = await executor.run(pkg, inputs={})
    assert result["ok"] is False
    assert "第 1 步" in (result.get("message") or "")
