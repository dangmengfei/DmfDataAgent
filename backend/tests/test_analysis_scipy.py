"""scipy 精确统计路径的条件测试（2026-11-25 P1 收口，方案 P3 遗留）。

默认环境（未装 `.[stats]` extra）下自动 **skip**；安装后验证真实 scipy 路径：

    uv pip install -e '.[stats]'     # 或在已建 venv 里：uv pip install scipy
    .venv/bin/python -m pytest tests/test_analysis_scipy.py -v

覆盖：stats_backend 探测为 precise、welch_t_test 真实数值（t/p/df/CI 合理性）、
compare 模型走 `welch-t-exact` 且结论与 p 值一致。近似路径（未装 scipy）已由
`tests/test_analysis_p3.py` 的 monkeypatch 用例覆盖，两分支始终有测试。
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from dmf_agent.analysis.stats_backend import get_scipy, stats_backend  # noqa: E402

if get_scipy() is None:
    pytest.skip(
        "未安装 scipy（`uv pip install -e '.[stats]'` 后重跑本文件）",
        allow_module_level=True,
    )


def test_stats_backend_precise_mode():
    info = stats_backend()
    assert info["scipy"] is True
    assert info["mode"] == "precise"
    assert info["scipy_version"]


def test_welch_t_test_real_values():
    """完全分离的两组 -> t 值很大、p 极小、CI 不含 0、显著。"""
    from dmf_agent.analysis.stats_backend import welch_t_test

    a = [100, 102, 98, 101, 99]
    b = [50, 52, 48, 51, 49]
    res = welch_t_test(a, b)
    assert res is not None
    assert res["t"] > 30  # 均值差 50 / 标准误 ~1 -> t 很大
    assert res["p"] < 1e-6
    assert res["significant"] is True
    assert res["ci_low"] > 0 and res["ci_high"] > 0  # 区间不含 0
    # Welch 自由度在 [4, 8] 之间（两组各 5 个样本）
    assert 4.0 <= res["df"] <= 8.0


def test_welch_t_test_overlapping_groups_not_significant():
    """重叠分布 -> 不显著（p 大、CI 含 0）。"""
    from dmf_agent.analysis.stats_backend import welch_t_test

    a = [50, 52, 48, 51, 49]
    b = [50, 51, 49, 52, 48]
    res = welch_t_test(a, b)
    assert res is not None
    assert res["significant"] is False
    assert res["ci_low"] <= 0 <= res["ci_high"]


def test_t_critical_matches_known_value():
    """t(0.975, df=8) = 2.306（与标准 t 表对拍）。"""
    from dmf_agent.analysis.stats_backend import t_critical

    val = t_critical(8.0)
    assert val is not None
    assert val == pytest.approx(2.306, abs=1e-3)


def test_compare_model_uses_exact_method():
    from dmf_agent.analysis import run_analysis

    qr = {
        "columns": ["渠道", "GMV"],
        "rows": [
            ["线上", 100], ["线上", 102], ["线上", 98], ["线上", 101], ["线上", 99],
            ["线下", 50], ["线下", 52], ["线下", 48], ["线下", 51], ["线下", 49],
        ],
    }
    r = run_analysis(
        qr, "analysis_compare",
        {"group_column": "渠道", "group_a": "线上", "group_b": "线下"},
    )
    assert r.ok is True
    assert r.data["method"] == "welch-t-exact"
    assert r.data["p_value"] is not None and r.data["p_value"] < 1e-6
    assert r.data["t_stat"] > 30
    assert r.data["significant"] is True
    # 精确模式下不再提示「安装 scipy」
    assert not any("scipy" in w for w in r.warnings)
    # 结论里带 p 值
    assert any("p=" in line for line in r.insight_lines)
