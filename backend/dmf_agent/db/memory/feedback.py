"""内存实现（降级 / 测试用）。

MySQL 未启用或连接失败时，由 db.factory 装配这些实现。
指标元数据内存版内置少量示例指标，供无外部依赖时联调走通全链路。
"""

from __future__ import annotations

import asyncio
from typing import Dict, List, Optional

from dmf_agent.db.memory._common import _now
from dmf_agent.schemas.feedback import BadCaseData, FewShotData




class InMemoryFewShotRepository:
    """few-shot 样本库内存实现（降级 / 测试用）。"""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._items: Dict[int, FewShotData] = {}  # id -> 样本
        self._by_message: Dict[str, int] = {}  # message_id -> id（点赞幂等用）
        self._seq = 0

    async def add(self, example: FewShotData) -> FewShotData:
        async with self._lock:
            if example.message_id and example.message_id in self._by_message:
                cur = self._items[self._by_message[example.message_id]]
                cur.score = (cur.score or 0) + 1
                return cur
            self._seq += 1
            obj = FewShotData(
                id=self._seq,
                session_id=example.session_id or "",
                message_id=example.message_id or "",
                intent=example.intent,
                category=example.category or "intention",
                question=example.question,
                answer=example.answer,
                score=example.score or 1,
                source=example.source or "like",
                status=example.status or "active",
                weight=example.weight if example.weight is not None else 1.0,
                tags=example.tags or "",
                created_at=_now(),
            )
            self._items[obj.id] = obj
            if obj.message_id:
                self._by_message[obj.message_id] = obj.id
            return obj

    async def list_all(self, status: Optional[str] = None) -> List[FewShotData]:
        items = list(self._items.values())
        if status:
            items = [i for i in items if i.status == status]
        items.sort(key=lambda i: i.created_at or _now(), reverse=True)
        return items

    def _filter(
        self,
        *,
        category: Optional[str] = None,
        intent: Optional[str] = None,
        source: Optional[str] = None,
        status: Optional[str] = None,
        keyword: Optional[str] = None,
    ) -> List[FewShotData]:
        kw = (keyword or "").strip().lower()
        out: List[FewShotData] = []
        for i in self._items.values():
            if category and i.category != category:
                continue
            if intent and i.intent != intent:
                continue
            if source and i.source != source:
                continue
            if status and i.status != status:
                continue
            if kw:
                haystack = f"{i.question} {i.answer} {i.tags}".lower()
                if kw not in haystack:
                    continue
            out.append(i)
        out.sort(key=lambda i: i.created_at or _now(), reverse=True)
        return out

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
        hits = self._filter(
            category=category, intent=intent, source=source,
            status=status, keyword=keyword,
        )
        return hits[max(offset, 0) : max(offset, 0) + max(limit, 1)], len(hits)

    async def get_by_message(self, message_id: str) -> Optional[FewShotData]:
        if not message_id:
            return None
        item_id = self._by_message.get(message_id)
        return self._items.get(item_id) if item_id else None

    async def delete_by_message(self, message_id: str) -> bool:
        """按消息撤销点赞样本（用户再点一次点赞=取消）。"""
        item_id = self._by_message.pop(message_id, None) if message_id else None
        if item_id is None:
            return False
        self._items.pop(item_id, None)
        return True

    async def get_by_id(self, item_id: int) -> Optional[FewShotData]:
        return self._items.get(item_id)

    async def find_by_question(
        self, question: str, category: Optional[str] = None
    ) -> Optional[FewShotData]:
        for i in self._items.values():
            if i.question == question and (not category or i.category == category):
                return i
        return None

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
        obj = self._items.get(item_id)
        if obj is None:
            return None
        async with self._lock:
            for name, value in (
                ("question", question), ("answer", answer), ("intent", intent),
                ("category", category), ("tags", tags), ("weight", weight),
                ("status", status),
            ):
                if value is not None:
                    setattr(obj, name, value)
            return obj

    async def delete(self, item_id: int) -> bool:
        async with self._lock:
            obj = self._items.pop(item_id, None)
            if obj is None:
                return False
            if obj.message_id:
                self._by_message.pop(obj.message_id, None)
            return True

    async def count(self, status: Optional[str] = None, source: Optional[str] = None) -> int:
        return len(self._filter(status=status, source=source))


class InMemoryBadCaseRepository:
    """点踩样本库（bad case）内存实现（降级 / 测试用）。"""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._items: List[BadCaseData] = []
        self._seq = 0

    async def add(self, case: BadCaseData) -> BadCaseData:
        async with self._lock:
            self._seq += 1
            obj = BadCaseData(
                id=self._seq,
                session_id=case.session_id,
                message_id=case.message_id,
                intent=case.intent,
                question=case.question,
                answer=case.answer,
                reason=case.reason,
                created_at=_now(),
            )
            self._items.append(obj)
            return obj

    async def list_recent(self, limit: int = 50) -> List[BadCaseData]:
        return self._items[-limit:][::-1]

    async def get_by_message(self, message_id: str) -> Optional[BadCaseData]:
        for c in self._items:
            if c.message_id == message_id:
                return c
        return None

    async def delete_by_message(self, message_id: str) -> bool:
        """按消息撤销 bad-case（用户再点一次点踩=取消）。"""
        for idx, c in enumerate(self._items):
            if c.message_id == message_id:
                self._items.pop(idx)
                return True
        return False

    async def count(self) -> int:
        """点踩总数（FR11 采纳率分母）。"""
        return len(self._items)
