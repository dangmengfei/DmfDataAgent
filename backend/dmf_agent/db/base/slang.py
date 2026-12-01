"""仓储层协议（接口）。

上层（Agent 节点 / 服务层）只依赖这些 Protocol，
具体实现有 SQL（MySQL）与内存两种，由 db.factory 按配置装配，
保证 MySQL 不可用时框架仍可运行（降级模式）。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional, Protocol

from dmf_agent.schemas.slang import SlangEntryData, SlangVersionData




class SlangRepository(Protocol):
    """黑话词典仓储（三级：行业级 / 公司级 / 用户级）。

    解析链路只调 `list_layers`（一次取齐三层已发布词条，供 Redis 缓存）；
    管理面调 query / get / upsert / update / delete / count_by_scope / facets。
    """

    async def list_layers(
        self, tenant_id: str = "", user_id: str = ""
    ) -> Dict[str, List[SlangEntryData]]:
        """取三层**已发布**词条（返回 {"industry": [...], "tenant": [...], "user": [...]}）。

        缺失的层级返回空列表，键始终齐全，便于上层按固定顺序覆盖。
        """
        ...

    async def query(
        self,
        *,
        scope: Optional[str] = None,
        tenant_id: Optional[str] = None,
        user_id: Optional[str] = None,
        entry_type: Optional[str] = None,
        status: Optional[str] = None,
        source: Optional[str] = None,
        keyword: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[List[SlangEntryData], int]:
        """条件过滤 + 分页；返回 (词条, 命中总数)。管理面列表用。"""
        ...

    async def get(self, entry_id: int) -> Optional[SlangEntryData]: ...

    async def find(self, entry: SlangEntryData) -> Optional[SlangEntryData]:
        """按 (scope, tenant_id, user_id, entry_type, term) 唯一定位（导入去重用）。"""
        ...

    async def add(self, entry: SlangEntryData) -> SlangEntryData: ...

    async def update(
        self,
        entry_id: int,
        *,
        term: Optional[str] = None,
        standard: Optional[str] = None,
        entry_type: Optional[str] = None,
        dim_value: Optional[str] = None,
        rewrite_mode: Optional[str] = None,
        priority: Optional[int] = None,
        status: Optional[str] = None,
        remark: Optional[str] = None,
        operator: str = "",
    ) -> Optional[SlangEntryData]:
        """部分更新（None 表示不改）；每次更新 version+1 并写版本审计。"""
        ...

    async def delete(self, entry_id: int, operator: str = "") -> bool: ...

    async def count_by_scope(self) -> Dict[str, int]:
        """按层级计数（管理页统计卡）。"""
        ...

    async def count(self, status: Optional[str] = None) -> int: ...

    async def add_version(self, version: SlangVersionData) -> SlangVersionData: ...

    async def list_versions(self, entry_id: int) -> List[SlangVersionData]: ...

    async def bump_hit(self, entry_ids: List[int]) -> int:
        """命中计数累加（改写节点异步回写，用于管理页观察词条热度）。"""
        ...

    async def replace_scope_entries(
        self, scope: str, tenant_id: str, user_id: str, entries: List[SlangEntryData]
    ) -> int:
        """用给定集合整体替换某层（「重置为内置种子」用）。返回写入条数。"""
        ...

    async def log_rewrite_event(
        self,
        *,
        tenant_id: str,
        user_id: str,
        query_hash: str,
        query_text: str,
        hit_count: int,
        is_rewritten: bool,
        session_id: str = "",
        message_id: str = "",
    ) -> int:
        """改写节点埋点：每次改写 best-effort 落一条，返回事件 id。"""
        ...

    async def set_rewrite_feedback(
        self,
        *,
        query_hash: str,
        is_correct: bool,
        note: str = "",
        session_id: str = "",
        message_id: str = "",
        cancel: bool = False,
    ) -> int:
        """回写误改写反馈：按 message_id（优先）→ query_hash 命中事件置 feedback；
        无则新建。`cancel=True` 撤销上一次反馈（feedback 置 NULL），忽略 is_correct。返回事件 id。"""
        ...

    async def get_rewrite_feedback_by_messages(
        self, message_ids: List[str]
    ) -> Dict[str, int]:
        """按 message_id 批量取改写反馈值（1=正确/-1=误改写），供历史消息回显；仅含已反馈。"""
        ...

    async def query_rewrite_events(
        self, since: Optional[datetime] = None, limit: int = 10000
    ) -> List[Dict[str, Any]]:
        """取改写事件（命中率/误改写率聚合用）。"""
        ...

    async def count_rewrite_events(self, since: Optional[datetime] = None) -> int: ...
