"""仓储层协议（接口）。

上层（Agent 节点 / 服务层）只依赖这些 Protocol，
具体实现有 SQL（MySQL）与内存两种，由 db.factory 按配置装配，
保证 MySQL 不可用时框架仍可运行（降级模式）。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional, Protocol

from dmf_agent.schemas.trace import SpanData, TraceData




class TraceRepository(Protocol):
    """对话观测 trace 仓储（每轮一条；前端观测面板数据源）。"""

    async def add(self, record: TraceData) -> TraceData: ...

    async def list_recent(self, limit: int = 50) -> List[TraceData]: ...

    async def get(self, session_id: str, round_id: str) -> Optional[TraceData]: ...

    async def aggregate(self, limit: int = 500) -> Dict[str, Any]: ...

    async def query(
        self,
        *,
        session_id: Optional[str] = None,
        intent: Optional[str] = None,
        has_error: Optional[bool] = None,
        keyword: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[List[TraceData], int]:
        """条件过滤 + 分页；返回 (记录, 命中总数)。观测专页明细列表用。"""
        ...

    async def aggregate_filtered(
        self,
        *,
        session_id: Optional[str] = None,
        intent: Optional[str] = None,
        has_error: Optional[bool] = None,
        keyword: Optional[str] = None,
        limit: int = 1000,
    ) -> Dict[str, Any]:
        """带同样过滤条件的汇总（与 query 口径一致）。"""
        ...

    async def cost_breakdown(
        self,
        *,
        group_by: str = "model",
        since: Optional[datetime] = None,
        until: Optional[datetime] = None,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        """FR11 成本归集：按 model / user / tenant / day / intent 分组汇总。

        每组返回 `{key, rounds, prompt_tokens, completion_tokens, total_tokens, cost}`，
        按 cost 降序；`limit` 只截断分组数（不截断参与聚合的行数）。
        """
        ...


class SpanRepository(Protocol):
    """OpenTelemetry span 仓储（`trace_spans` 表；观测专页明细 / 导出数据源）。"""

    async def add_many(self, spans: List[SpanData]) -> int: ...

    async def list_by_round(self, session_id: str, round_id: str) -> List[SpanData]: ...

    async def list_by_session(
        self, session_id: str, limit: int = 500
    ) -> List[SpanData]: ...

    async def list_recent(self, limit: int = 200) -> List[SpanData]: ...

    async def aggregate(self, limit: int = 2000) -> Dict[str, Any]: ...


class ErrorSampleRepository(Protocol):
    """错误样本池仓储（PRD FR6：报错分类 + 限次自愈样本落库）。"""

    async def add(self, sample: Dict[str, Any]) -> int:
        """写入一条错误样本，返回样本 id。"""
        ...

    async def query(
        self,
        *,
        category: Optional[int] = None,
        node: Optional[str] = None,
        recovered: Optional[bool] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[List[Dict[str, Any]], int]:
        """错误样本列表 + 总数（可按分类 / 节点 / 是否自愈过滤）。"""
        ...

    async def stats(self) -> Dict[str, Any]:
        """按 category / node / recovered 统计（自愈成功率等）。"""
        ...
