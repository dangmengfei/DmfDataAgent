"""数据分析模板 skill 样例包测试（2026-11 P3）。

验证 examples/skills/metric_analysis_toolkit/SKILL.md：
- 能被 Skill 包解析器解析（frontmatter 合法、工具在白名单内、参数 schema 合法）；
- 能在沙箱内执行：execute_query → run_analysis ×3 → retrieve_knowledge，
  各步骤参数模板（${metric} / ${steps.0.result}）正确解析；
- 产出答复含确定性计算结论（不编造）。
"""

import sys
from pathlib import Path


sys.path.insert(0, str(Path(__file__).parent))

# 样例包路径：仓库根 examples/skills/metric_analysis_toolkit
_SKILL_DIR = Path(__file__).resolve().parents[2] / "examples" / "skills" / "metric_analysis_toolkit"
_SKILL_MD = _SKILL_DIR / "SKILL.md"


def _run(executor, pkg):
    """同步跑一次 skill（沙箱执行是 async；此处仅用于同步测试场景）。"""
    import asyncio

    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(
            executor.run(pkg, inputs={"metric": "GMV", "dimension": "渠道"})
        )
    finally:
        loop.close()


def test_sample_skill_file_exists():
    assert _SKILL_MD.exists(), f"样例 skill 包缺失：{_SKILL_MD}"


def test_sample_skill_parses():
    from dmf_agent.skills.package import parse_skill_package

    pkg = parse_skill_package(_SKILL_MD.read_text(encoding="utf-8"))
    assert pkg.name == "metric_analysis_toolkit"
    assert "run_analysis" in pkg.tools
    assert "execute_query" in pkg.tools
    # 三个分析步骤 + 取数 + 召回
    assert len(pkg.steps) == 5
    assert {i.name for i in pkg.inputs} == {"metric", "dimension", "horizon"}
    # 知识召回为可选步骤（RAG 未配置时跳过，不中止整包）
    recall = [s for s in pkg.steps if s.tool == "retrieve_knowledge"]
    assert recall and recall[0].optional is True


def test_sample_skill_optional_step_skipped_on_failure():
    """可选步骤失败 -> 跳过并继续（整包仍 ok）。"""
    from dmf_agent.skills.executor import SkillExecutor
    from dmf_agent.skills.package import parse_skill_package

    from fakes import make_deps

    pkg = parse_skill_package(_SKILL_MD.read_text(encoding="utf-8"))
    deps = make_deps()
    # retriever=None -> 召回步骤失败（可选，应跳过）
    executor = SkillExecutor(
        get_chat_model=deps.get_chat_model,
        metric_engine=deps.metric_engine,
        retriever=None,
    )
    result = _run(executor, pkg)
    assert result["ok"] is True, result.get("message")
    steps = result.get("steps") or []
    recall_step = [s for s in steps if s["tool"] == "retrieve_knowledge"]
    assert recall_step and recall_step[0]["status"] == "error"  # 记为失败但未中止


def test_sample_skill_tools_are_whitelisted():
    """样例包声明的工具必须在 Harness 白名单内（否则上传会被拒）。"""
    from dmf_agent.harness import build_default_tool_registry
    from dmf_agent.skills.package import parse_skill_package

    registry = build_default_tool_registry()
    pkg = parse_skill_package(_SKILL_MD.read_text(encoding="utf-8"))
    for tool in pkg.tools:
        assert registry.is_allowed(tool), f"样例 skill 声明了未注册的工具：{tool}"


async def test_sample_skill_executes():
    """沙箱执行：取数 → 三个分析模型 → 知识召回，产出确定性结论。"""
    from dmf_agent.skills.executor import SkillExecutor
    from dmf_agent.skills.package import parse_skill_package

    from fakes import make_deps

    pkg = parse_skill_package(_SKILL_MD.read_text(encoding="utf-8"))
    deps = make_deps()
    executor = SkillExecutor(
        get_chat_model=deps.get_chat_model,
        metric_engine=deps.metric_engine,
        retriever=None,
    )
    result = await executor.run(
        pkg,
        inputs={"metric": "GMV", "dimension": "渠道"},
    )
    assert result["ok"] is True, result.get("message")
    steps = result.get("steps") or []
    assert len(steps) == 5
    # 三个分析步骤成功；召回步骤（可选，retriever 未装配）失败但未中止
    analyses = [s for s in steps if s["tool"] == "run_analysis"]
    assert len(analyses) == 3
    assert all(s["status"] == "ok" for s in analyses), [
        s for s in analyses if s["status"] != "ok"
    ]
    # 答复含结论（无 LLM 时为模板拼接，仍应含模型确定性文本）
    answer = result.get("answer") or ""
    assert answer
    assert "趋势" in " ".join(s.get("summary") or "" for s in analyses)
