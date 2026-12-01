"""仓储层协议（接口）。

上层（Agent 节点 / 服务层）只依赖这些 Protocol，
具体实现有 SQL（MySQL）与内存两种，由 db.factory 按配置装配，
保证 MySQL 不可用时框架仍可运行（降级模式）。
"""

from __future__ import annotations

from typing import Dict, List, Optional, Protocol

from dmf_agent.schemas.memory import DomainMemoryData, MemorySummaryData, UserPreferenceData




class MemorySummaryRepository(Protocol):
    """会话滚动摘要仓储（对话记忆压缩，L1 会话记忆）。

    L1 双写：MySQL 主存 + Redis 热层（TTL）。Redis 不可用时仅依赖 MySQL。
    """

    async def get(self, session_id: str) -> Optional[MemorySummaryData]: ...

    async def upsert(self, summary: MemorySummaryData) -> MemorySummaryData: ...

    async def delete(self, session_id: str) -> None:
        """清会话（删除 L1 摘要）；热层与 MySQL 同步清理。"""
        ...

    async def list_recent(self, limit: int = 100, keyword: str = "") -> List[MemorySummaryData]:
        """摘要列表（管理面：跨会话浏览"都有哪些会话记忆"）。

        keyword 命中摘要正文（大小写不敏感），空串表示不过滤。
        """
        ...

    async def count(self) -> int:
        """摘要总条数（管理页统计卡）。"""
        ...


class DomainMemoryRepository(Protocol):
    """领域知识记忆（L3，团队 / 域级沉淀，审核制）。

    few_shot_examples 视为本表 type='few_shot' & status='approved' 的「已验证样本」视图；
    意图识别阶段合并二者做 BM25 召回。写入以 add 为主（点赞沉淀 / 管理员录入），
    list_approved 供召回消费，query / update / delete 供管理端审核与清理。
    """

    async def add(self, item: DomainMemoryData) -> DomainMemoryData: ...

    async def list_all(self) -> List[DomainMemoryData]: ...

    async def list_approved(
        self, domain: Optional[str] = None, type: Optional[str] = None
    ) -> List[DomainMemoryData]: ...

    async def query(
        self,
        *,
        domain: Optional[str] = None,
        type: Optional[str] = None,
        status: Optional[str] = None,
        keyword: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[List[DomainMemoryData], int]:
        """条件过滤 + 分页；返回 (记忆, 命中总数)。管理面列表用。

        与 list_approved（召回专用、按权重排序）的区别：本方法不过滤状态、
        按创建时间倒序，并把 keyword 同时匹配 question / answer / tags。
        """
        ...

    async def get_by_id(self, item_id: int) -> Optional[DomainMemoryData]: ...

    async def update(
        self,
        item_id: int,
        *,
        domain: Optional[str] = None,
        type: Optional[str] = None,
        question: Optional[str] = None,
        answer: Optional[str] = None,
        intent: Optional[str] = None,
        tags: Optional[str] = None,
        weight: Optional[float] = None,
        status: Optional[str] = None,
    ) -> Optional[DomainMemoryData]:
        """部分更新（None 表示不改；审核即改 status）；不存在返回 None。"""
        ...

    async def delete(self, item_id: int) -> None: ...

    async def count_by_type(self) -> Dict[str, int]:
        """按 type 计数（管理页统计卡：rule / glossary / correction / few_shot 各多少）。"""
        ...


class UserPreferenceRepository(Protocol):
    """用户偏好仓储（L2，个人维度长期记忆）。

    主键维度 (user_id, key)：`upsert` 覆盖同键记录，避免同一偏好堆积多条。
    """

    async def upsert(self, pref: UserPreferenceData) -> UserPreferenceData: ...

    async def list_by_user(
        self, user_id: str, status: Optional[str] = None
    ) -> List[UserPreferenceData]: ...

    async def list_all(
        self,
        *,
        tenant_id: Optional[str] = None,
        source: Optional[str] = None,
        status: Optional[str] = None,
        user_id: Optional[str] = None,
        limit: int = 200,
    ) -> List[UserPreferenceData]:
        """全平台偏好（管理面 L2 视角，按更新时间倒序）。

        与 list_by_user（本人视角）的区别：本方法可跨用户查询并支持租户/来源过滤，
        路由层需以 `memory` 权限点守卫（否则会越权读到他人偏好）。
        """
        ...

    async def get(self, user_id: str, key: str) -> Optional[UserPreferenceData]: ...

    async def delete(self, user_id: str, key: str) -> bool: ...

    async def delete_by_id(self, pref_id: int) -> bool:
        """按主键删除（管理面跨用户删除；本人接口仍用 delete(user_id, key)）。"""
        ...

    async def clear_user(self, user_id: str) -> int: ...

    async def count(self) -> int:
        """偏好总条数（管理页统计卡）。"""
        ...
