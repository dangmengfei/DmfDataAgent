"""仓储层协议（接口）。

上层（Agent 节点 / 服务层）只依赖这些 Protocol，
具体实现有 SQL（MySQL）与内存两种，由 db.factory 按配置装配，
保证 MySQL 不可用时框架仍可运行（降级模式）。
"""

from __future__ import annotations

from typing import List, Optional, Protocol

from dmf_agent.schemas.feedback import BadCaseData, FewShotData




class FewShotRepository(Protocol):
    """few-shot 样本库（意图识别阶段 BM25 召回；管理面 CRUD）。

    两种来源共用本表（source=like 点赞沉淀 / manual 管理面录入），
    召回与列表口径一致 —— 「页面上看到的样本 = 真正会被召回候选的样本」。
    """

    async def add(self, example: FewShotData) -> FewShotData: ...

    async def list_all(self, status: Optional[str] = None) -> List[FewShotData]:
        """全部样本（按创建时间倒序）；`status` 非 None 时按其过滤（召回传 'active'）。"""
        ...

    async def query(
        self,
        *,
        category: Optional[str] = None,
        intent: Optional[str] = None,
        source: Optional[str] = None,
        status: Optional[str] = None,
        keyword: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[List[FewShotData], int]:
        """条件过滤 + 分页；返回 (样本, 命中总数)。管理面列表用。"""
        ...

    async def get_by_message(self, message_id: str) -> Optional[FewShotData]: ...

    async def delete_by_message(self, message_id: str) -> bool: ...

    async def get_by_id(self, item_id: int) -> Optional[FewShotData]: ...

    async def find_by_question(
        self, question: str, category: Optional[str] = None
    ) -> Optional[FewShotData]:
        """按问题原文精确匹配（导入去重用）。"""
        ...

    async def update(
        self,
        item_id: int,
        *,
        question: Optional[str] = None,
        answer: Optional[str] = None,
        intent: Optional[str] = None,
        category: Optional[str] = None,
        tags: Optional[str] = None,
        weight: Optional[float] = None,
        status: Optional[str] = None,
    ) -> Optional[FewShotData]:
        """部分更新（None 表示不改）；样本不存在返回 None。"""
        ...

    async def delete(self, item_id: int) -> bool: ...

    async def count(self, status: Optional[str] = None, source: Optional[str] = None) -> int:
        """样本条数（管理页统计卡：总量 / 启用数 / 点赞数 / 手工数）。"""
        ...


class BadCaseRepository(Protocol):
    """点踩样本库（bad case；当前仅落库，供后续分析 / 回流）。"""

    async def add(self, case: BadCaseData) -> BadCaseData: ...

    async def list_recent(self, limit: int = 50) -> List[BadCaseData]: ...

    async def get_by_message(self, message_id: str) -> Optional[BadCaseData]: ...

    async def delete_by_message(self, message_id: str) -> bool: ...

    async def count(self) -> int:
        """点踩总数（FR11 采纳率分母：与点赞数共同构成反馈总量）。"""
        ...
