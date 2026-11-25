"""可选科学计算库探测（2026-11 P3，数据分析能力提升）。

`scipy` / `numpy` 是 **optional extra**（`pip install -e '.[stats]'`）：装了则用精确
统计（t 分布分位数、精确检验），没装则自动回落纯 Python 近似实现。

**降级纪律**：
- 未安装不是错误——分析模型照常工作，只是精度不同（近似 t 临界值偏保守）；
- 模型输出必须**如实标注**用了哪种实现（data.method / warnings），不让用户误以为
  「精确」；
- 探测结果缓存（模块级），避免每次分析重复 import 探测。
"""

from __future__ import annotations

import importlib.util
from typing import Any, Dict, Optional

# 探测结果缓存（模块级）：_probe() 结果不变，重复 import 无意义
_SCIPY: Optional[Any] = None
_SCIPY_PROBED = False
_NUMPY: Optional[Any] = None
_NUMPY_PROBED = False


def _probe(name: str) -> Optional[Any]:
    """探测模块是否可用（不真正 import，importlib.util.find_spec 足够）。"""
    try:
        spec = importlib.util.find_spec(name)
    except (ImportError, ValueError):  # pragma: no cover - 极少见的探测异常
        return None
    if spec is None:
        return None
    try:
        module = importlib.import_module(name)
    except Exception:  # noqa: BLE001 - 安装了但 import 失败（版本冲突等）视作不可用
        return None
    return module


def get_scipy() -> Optional[Any]:
    """返回 scipy 模块（可用）或 None（未安装/不可用）。"""
    global _SCIPY, _SCIPY_PROBED
    if not _SCIPY_PROBED:
        _SCIPY = _probe("scipy")
        _SCIPY_PROBED = True
    return _SCIPY


def get_numpy() -> Optional[Any]:
    """返回 numpy 模块（可用）或 None。"""
    global _NUMPY, _NUMPY_PROBED
    if not _NUMPY_PROBED:
        _NUMPY = _probe("numpy")
        _NUMPY_PROBED = True
    return _NUMPY


def stats_backend() -> Dict[str, Any]:
    """当前统计后端信息（供模型输出如实标注 + 管理面展示）。"""
    scipy = get_scipy()
    numpy = get_numpy()
    return {
        "scipy": scipy is not None,
        "numpy": numpy is not None,
        "scipy_version": getattr(scipy, "__version__", "") if scipy else "",
        "numpy_version": getattr(numpy, "__version__", "") if numpy else "",
        "mode": "precise" if scipy is not None else "approximate",
    }


def welch_t_test(
    a: list, b: list, alpha: float = 0.05
) -> Optional[Dict[str, Any]]:
    """Welch t 检验（scipy 精确；未装 scipy 返回 None 由调用方走近似）。

    返回 {t, p, df, ci_low, ci_high, significant}；样本不足返回 None。
    """
    scipy = get_scipy()
    if scipy is None:
        return None
    import numpy as np  # scipy 存在时 numpy 必为其依赖

    x = np.asarray(a, dtype=float)
    y = np.asarray(b, dtype=float)
    if x.size < 2 or y.size < 2:
        return None
    res = scipy.stats.ttest_ind(x, y, equal_var=False)
    # Welch-Satterthwaite 自由度
    v1, v2 = x.var(ddof=1) / x.size, y.var(ddof=1) / y.size
    denom = v1 / (x.size - 1) + v2 / (y.size - 1)
    df = (denom ** 2) / ((v1 / (x.size - 1)) ** 2 / (x.size - 1) + (v2 / (y.size - 1)) ** 2 / (y.size - 1)) if denom else 0.0
    diff = float(x.mean() - y.mean())
    se = float(np.sqrt(v1 + v2))
    t_crit = float(scipy.stats.t.ppf(1 - alpha / 2, df)) if df else 1.96
    half = t_crit * se
    return {
        "t": float(res.statistic),
        "p": float(res.pvalue),
        "df": float(df),
        "ci_low": diff - half,
        "ci_high": diff + half,
        "significant": bool(res.pvalue < alpha),
    }


def t_critical(df: float, alpha: float = 0.05) -> Optional[float]:
    """t 分布临界值（scipy 精确；未装返回 None）。"""
    scipy = get_scipy()
    if scipy is None:
        return None
    try:
        return float(scipy.stats.t.ppf(1 - alpha / 2, df))
    except Exception:  # noqa: BLE001 - df 无效等
        return None
