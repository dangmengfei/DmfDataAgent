"""内存实现（降级 / 测试用）。

MySQL 未启用或连接失败时，由 db.factory 装配这些实现。
指标元数据内存版内置少量示例指标，供无外部依赖时联调走通全链路。
"""

from __future__ import annotations

import asyncio
from typing import Dict, List, Optional, Tuple

from dmf_agent.db.memory._common import _now
from dmf_agent.schemas.memory import DomainMemoryData, MemorySummaryData, UserPreferenceData




class InMemoryMemorySummaryRepository:
    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._summaries: Dict[str, MemorySummaryData] = {}

    async def get(self, session_id: str) -> Optional[MemorySummaryData]:
        return self._summaries.get(session_id)

    async def upsert(self, summary: MemorySummaryData) -> MemorySummaryData:
        async with self._lock:
            summary.updated_at = _now()
            self._summaries[summary.session_id] = summary
            return summary

    async def delete(self, session_id: str) -> None:
        async with self._lock:
            self._summaries.pop(session_id, None)

    async def list_recent(
        self, limit: int = 100, keyword: str = ""
    ) -> List[MemorySummaryData]:
        kw = (keyword or "").strip().lower()
        items = [
            s for s in self._summaries.values()
            if not kw or kw in (s.summary or "").lower()
        ]
        items.sort(key=lambda s: s.updated_at or _now(), reverse=True)
        return items[: max(limit, 1)]

    async def count(self) -> int:
        return len(self._summaries)


class InMemoryDomainMemoryRepository:
    """领域知识记忆（L3）内存实现（降级 / 测试用）。"""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._items: List[DomainMemoryData] = []
        self._seq = 0

    async def add(self, item: DomainMemoryData) -> DomainMemoryData:
        async with self._lock:
            self._seq += 1
            obj = DomainMemoryData(
                id=self._seq,
                domain=item.domain,
                type=item.type,
                question=item.question,
                answer=item.answer,
                intent=item.intent,
                tags=item.tags,
                weight=item.weight,
                status=item.status,
                created_by=item.created_by,
                created_at=_now(),
            )
            self._items.append(obj)
            return obj

    async def list_all(self) -> List[DomainMemoryData]:
        return list(self._items)

    async def list_approved(
        self, domain: Optional[str] = None, type: Optional[str] = None
    ) -> List[DomainMemoryData]:
        out = [d for d in self._items if d.status == "approved"]
        if domain:
            out = [d for d in out if d.domain == domain]
        if type:
            out = [d for d in out if d.type == type]
        return sorted(out, key=lambda d: d.weight, reverse=True)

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
        kw = (keyword or "").strip().lower()
        hits: List[DomainMemoryData] = []
        for d in self._items:
            if domain and d.domain != domain:
                continue
            if type and d.type != type:
                continue
            if status and d.status != status:
                continue
            if kw:
                haystack = f"{d.question} {d.answer} {d.tags}".lower()
                if kw not in haystack:
                    continue
            hits.append(d)
        hits.sort(key=lambda d: d.created_at or _now(), reverse=True)
        return hits[max(offset, 0) : max(offset, 0) + max(limit, 1)], len(hits)

    async def get_by_id(self, item_id: int) -> Optional[DomainMemoryData]:
        for d in self._items:
            if d.id == item_id:
                return d
        return None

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
        obj = await self.get_by_id(item_id)
        if obj is None:
            return None
        for name, value in (
            ("domain", domain), ("type", type), ("question", question),
            ("answer", answer), ("intent", intent), ("tags", tags),
            ("weight", weight), ("status", status),
        ):
            if value is not None:
                setattr(obj, name, value)
        return obj

    async def delete(self, item_id: int) -> None:
        async with self._lock:
            self._items = [d for d in self._items if d.id != item_id]

    async def count_by_type(self) -> Dict[str, int]:
        out: Dict[str, int] = {}
        for d in self._items:
            out[d.type or ""] = out.get(d.type or "", 0) + 1
        return out


class InMemoryUserPreferenceRepository:
    """用户偏好（L2）内存实现：键为 (user_id, pref_key)，upsert 覆盖。"""

    def __init__(self) -> None:
        self._items: Dict[Tuple[str, str], UserPreferenceData] = {}

    async def upsert(self, pref: UserPreferenceData) -> UserPreferenceData:
        key = (pref.user_id, pref.key)
        existing = self._items.get(key)
        now = _now()
        if existing is None:
            if not pref.id:
                pref.id = len(self._items) + 1
            pref.created_at = pref.created_at or now
            pref.updated_at = now
            self._items[key] = pref
            return pref
        existing.tenant_id = pref.tenant_id
        existing.value = pref.value
        existing.source = pref.source
        existing.confidence = pref.confidence
        existing.status = pref.status
        existing.updated_at = now
        return existing

    async def list_by_user(
        self, user_id: str, status: Optional[str] = None
    ) -> List[UserPreferenceData]:
        items = [p for (uid, _), p in self._items.items() if uid == user_id]
        if status:
            items = [p for p in items if p.status == status]
        items.sort(key=lambda p: p.updated_at or _now(), reverse=True)
        return items

    async def list_all(
        self,
        *,
        tenant_id: Optional[str] = None,
        source: Optional[str] = None,
        status: Optional[str] = None,
        user_id: Optional[str] = None,
        limit: int = 200,
    ) -> List[UserPreferenceData]:
        """全平台偏好（管理面 L2 视角）。"""
        items = list(self._items.values())
        if tenant_id:
            items = [p for p in items if p.tenant_id == tenant_id]
        if source:
            items = [p for p in items if p.source == source]
        if status:
            items = [p for p in items if p.status == status]
        if user_id:
            items = [p for p in items if p.user_id == user_id]
        items.sort(key=lambda p: p.updated_at or _now(), reverse=True)
        return items[: max(limit, 1)]

    async def get(self, user_id: str, key: str) -> Optional[UserPreferenceData]:
        return self._items.get((user_id, key))

    async def delete(self, user_id: str, key: str) -> bool:
        return self._items.pop((user_id, key), None) is not None

    async def delete_by_id(self, pref_id: int) -> bool:
        for k, p in list(self._items.items()):
            if p.id == pref_id:
                self._items.pop(k, None)
                return True
        return False

    async def clear_user(self, user_id: str) -> int:
        keys = [k for k in self._items if k[0] == user_id]
        for k in keys:
            self._items.pop(k, None)
        return len(keys)

    async def count(self) -> int:
        return len(self._items)
