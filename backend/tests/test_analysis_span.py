"""分析模型独立 span 测试（2026-11-25 P1 收口）：`node.run_analysis.<model>`。

验证：
- 有 tracer 时每个分析模型生成一个独立 span（名称/属性/耗时/结束调用）；
- tracer 为 None（观测关闭）时纯计算照常，零副作用；
- tracer 抛异常时降级不阻断模型执行。
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

_QR = {
    "columns": ["统计日期", "GMV"],
    "rows": [[f"2026-08-0{i}", 100 + i * 10] for i in range(1, 8)],
}


class _FakeSpan:
    def __init__(self, name):
        self.name = name
        self.attributes = {}
        self.ended = False
        self.end_kwargs = None

    def set_attribute(self, key, value):
        self.attributes[key] = value

    def end(self, **kwargs):
        self.ended = True
        self.end_kwargs = kwargs


class _FakeTracer:
    def __init__(self):
        self.spans = []

    def start_node(self, name, attributes=None, **kwargs):
        span = _FakeSpan(name)
        span.attributes.update(attributes or {})
        self.spans.append(span)
        return span


class _BrokenTracer:
    def start_node(self, *args, **kwargs):
        raise RuntimeError("tracer boom")


def _state(text="近7天GMV走势如何", tracer=None):
    state = {
        "query_rewritten": text,
        "query_elements": {"metrics": ["GMV"], "dimensions": []},
        "dsl": {"metrics": [{"name": "GMV"}], "dimensions": []},
        "query_result": _QR,
        "skills": [],
        "intent": "metric_query",
        "user_permissions": ["semantic:query"],
    }
    return state


async def test_analysis_model_emits_span():
    from dmf_agent.agents.metric_agent.nodes.analyze_data import build_analyze_data_node

    from fakes import make_deps

    tracer = _FakeTracer()
    node = build_analyze_data_node(make_deps())
    from dmf_agent.core.round_context import round_tracer_scope

    with round_tracer_scope(tracer):
        result = await node(_state())
    results = result["analysis"].get("results") or []
    assert results and results[0]["ok"] is True

    assert len(tracer.spans) == 1
    span = tracer.spans[0]
    assert span.name == "run_analysis.analysis_trend"
    assert span.attributes["analysis.model"] == "analysis_trend"
    assert span.attributes["analysis.plan_source"] in ("keyword", "llm")
    assert span.attributes.get("analysis.elapsed_ms") is not None
    assert span.ended is True


async def test_analysis_no_tracer_is_silent():
    """观测关闭（state 无 round_tracer）-> 纯计算照常，无任何 span 副作用。"""
    from dmf_agent.agents.metric_agent.nodes.analyze_data import build_analyze_data_node

    from fakes import make_deps

    node = build_analyze_data_node(make_deps())
    result = await node(_state())  # 不带 round_tracer
    results = result["analysis"].get("results") or []
    assert results and results[0]["ok"] is True


async def test_analysis_broken_tracer_degrades():
    """tracer.start_node 抛异常 -> 模型照常执行（span 降级丢失，结果不受影响）。"""
    from dmf_agent.agents.metric_agent.nodes.analyze_data import build_analyze_data_node

    from fakes import make_deps

    from dmf_agent.core.round_context import round_tracer_scope

    node = build_analyze_data_node(make_deps())
    with round_tracer_scope(_BrokenTracer()):
        result = await node(_state())
    results = result["analysis"].get("results") or []
    assert results and results[0]["ok"] is True


async def test_analysis_span_per_model():
    """多步规划 -> 每模型一个独立 span（名称带模型后缀，不串名）。"""
    from dmf_agent.agents.metric_agent.nodes.analyze_data import build_analyze_data_node
    from dmf_agent.analysis import tools as tools_mod

    from fakes import make_deps

    async def _fake_plan(llm, text, elements):
        return [
            {"model": "analysis_trend", "params": {}},
            {"model": "analysis_anomaly", "params": {}},
        ]

    original = tools_mod.llm_plan
    tools_mod.llm_plan = _fake_plan
    try:
        tracer = _FakeTracer()
        deps = make_deps(get_chat_model=lambda: object())
        node = build_analyze_data_node(deps)
        from dmf_agent.core.round_context import round_tracer_scope

        with round_tracer_scope(tracer):
            result = await node(_state())
    finally:
        tools_mod.llm_plan = original
    results = result["analysis"].get("results") or []
    assert len(results) == 2
    names = [s.name for s in tracer.spans]
    assert names == ["run_analysis.analysis_trend", "run_analysis.analysis_anomaly"]
    assert all(s.ended for s in tracer.spans)
