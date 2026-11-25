"""本轮观测 tracer（ContextVar）：让图节点内的分析模型生成 span，但不把运行时对象放进 State。

为什么不放进 ``AgentState``
---------------------------
LangGraph 的 ``stream_mode=debug`` 会把完整 state 快照随事件下发；state 里若含 tracer 这类
运行时对象，任何对事件做序列化、落日志或快照的改动都会出错。tracer 只是本轮的观测副作用，
不属于业务状态，因此改用 ContextVar 传递。

- 由 ``ChatService.astream_chat`` 在图执行前 ``bind_round_tracer``，``finally`` 中复位；
- ContextVar 能跨 LangGraph 节点传递（已用实际图验证），节点用 ``get_round_tracer()`` 读取；
- 观测关闭或未绑定时返回 None，节点退化为纯计算（不生成 span，结果不受影响）。

本模块零项目依赖，避免循环导入。
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar, Token
from typing import Any, Iterator, Optional

_ROUND_TRACER: ContextVar[Optional[Any]] = ContextVar("dmf_round_tracer", default=None)


def get_round_tracer() -> Optional[Any]:
    """返回当前轮的 tracer；未绑定或观测关闭时为 None。"""
    return _ROUND_TRACER.get()


def bind_round_tracer(tracer: Optional[Any]) -> Token:
    """绑定 tracer，返回 token 供 ``reset_round_tracer`` 复位。"""
    return _ROUND_TRACER.set(tracer)


def reset_round_tracer(token: Token) -> None:
    _ROUND_TRACER.reset(token)


@contextmanager
def round_tracer_scope(tracer: Optional[Any]) -> Iterator[Optional[Any]]:
    """上下文管理器形式：进入时绑定，退出（含异常）时必定复位。"""
    token = _ROUND_TRACER.set(tracer)
    try:
        yield tracer
    finally:
        _ROUND_TRACER.reset(token)
