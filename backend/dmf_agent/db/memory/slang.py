"""内存实现（降级 / 测试用）。

MySQL 未启用或连接失败时，由 db.factory 装配这些实现。
指标元数据内存版内置少量示例指标，供无外部依赖时联调走通全链路。
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any, Dict, List, Optional

from dmf_agent.db.memory._common import _now
from dmf_agent.schemas.slang import (
    ALL_SCOPES,
    SCOPE_INDUSTRY,
    SCOPE_TENANT,
    SCOPE_USER,
    SOURCE_BUILTIN,
    STATUS_DISABLED,
    STATUS_PUBLISHED,
    SlangEntryData,
    SlangVersionData,
)




class InMemorySlangRepository:
    """黑话词典内存实现（与 MySQL 版同接口，测试 / 降级用）。"""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._entries: List[SlangEntryData] = []
        self._versions: List[SlangVersionData] = []
        self._rewrite_events: List[Dict[str, Any]] = []
        self._next_id = 1
        self._next_ver_id = 1

    @staticmethod
    def _same_layer(e: SlangEntryData, scope: str, tenant_id: str, user_id: str) -> bool:
        return (
            e.scope == scope and e.tenant_id == tenant_id and e.user_id == user_id
        )

    def _audit(
        self,
        *,
        entry_id: int,
        version: int,
        change_type: str,
        before: Optional[SlangEntryData],
        after: Optional[SlangEntryData],
        operator: str = "",
    ) -> None:
        self._versions.append(
            SlangVersionData(
                id=self._next_ver_id,
                entry_id=entry_id,
                version=version,
                change_type=change_type,
                before_json=before.model_dump(mode="json") if before else None,
                after_json=after.model_dump(mode="json") if after else None,
                operator=operator,
                created_at=_now(),
            )
        )
        self._next_ver_id += 1

    async def list_layers(
        self, tenant_id: str = "", user_id: str = ""
    ) -> Dict[str, List[SlangEntryData]]:
        result: Dict[str, List[SlangEntryData]] = {
            SCOPE_INDUSTRY: [],
            SCOPE_TENANT: [],
            SCOPE_USER: [],
        }
        for e in self._entries:
            if e.status != STATUS_PUBLISHED:
                continue
            if e.scope == SCOPE_INDUSTRY:
                result[SCOPE_INDUSTRY].append(e)
            elif e.scope == SCOPE_TENANT and e.tenant_id == tenant_id:
                result[SCOPE_TENANT].append(e)
            elif (
                e.scope == SCOPE_USER
                and e.tenant_id == tenant_id
                and e.user_id == user_id
            ):
                result[SCOPE_USER].append(e)
        return result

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
        rows = [
            e
            for e in self._entries
            if (scope is None or e.scope == scope)
            and (tenant_id is None or e.tenant_id == tenant_id)
            and (user_id is None or e.user_id == user_id)
            and (entry_type is None or e.entry_type == entry_type)
            and (status is None or e.status == status)
            and (source is None or e.source == source)
            and (
                not keyword
                or keyword in e.term
                or keyword in (e.standard or "")
                or keyword in (e.remark or "")
            )
        ]
        rows.sort(key=lambda e: (e.scope, -e.priority, -(e.id or 0)))
        total = len(rows)
        start = max(0, offset)
        return rows[start : start + max(1, limit)], total

    async def get(self, entry_id: int) -> Optional[SlangEntryData]:
        for e in self._entries:
            if e.id == entry_id:
                return e
        return None

    async def find(self, entry: SlangEntryData) -> Optional[SlangEntryData]:
        for e in self._entries:
            if (
                e.scope == entry.scope
                and e.tenant_id == entry.tenant_id
                and e.user_id == entry.user_id
                and e.entry_type == entry.entry_type
                and e.term == entry.term
            ):
                return e
        return None

    async def add(self, entry: SlangEntryData) -> SlangEntryData:
        async with self._lock:
            entry.id = self._next_id
            self._next_id += 1
            entry.version = 1
            entry.created_at = entry.updated_at = _now()
            self._entries.append(entry)
            self._audit(
                entry_id=entry.id,
                version=1,
                change_type="create",
                before=None,
                after=entry,
                operator=entry.created_by,
            )
            return entry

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
        async with self._lock:
            e = await self.get(entry_id)
            if e is None:
                return None
            before = e.model_copy(deep=True)
            if term is not None:
                e.term = term
            if standard is not None:
                e.standard = standard
            if entry_type is not None:
                e.entry_type = entry_type
            if dim_value is not None:
                e.dim_value = dim_value
            if rewrite_mode is not None:
                e.rewrite_mode = rewrite_mode
            if priority is not None:
                e.priority = priority
            if remark is not None:
                e.remark = remark
            change_type = "update"
            if status is not None and status != e.status:
                e.status = status
                change_type = "publish" if status == STATUS_PUBLISHED else (
                    "disable" if status == STATUS_DISABLED else "update"
                )
            e.version += 1
            e.updated_by = operator or e.updated_by
            e.updated_at = _now()
            self._audit(
                entry_id=entry_id,
                version=e.version,
                change_type=change_type,
                before=before,
                after=e,
                operator=operator,
            )
            return e

    async def delete(self, entry_id: int, operator: str = "") -> bool:
        async with self._lock:
            for i, e in enumerate(self._entries):
                if e.id == entry_id:
                    self._entries.pop(i)
                    self._audit(
                        entry_id=entry_id,
                        version=e.version,
                        change_type="delete",
                        before=e,
                        after=None,
                        operator=operator,
                    )
                    return True
            return False

    async def count_by_scope(self) -> Dict[str, int]:
        counts = {s: 0 for s in ALL_SCOPES}
        for e in self._entries:
            counts[e.scope] = counts.get(e.scope, 0) + 1
        return counts

    async def count(self, status: Optional[str] = None) -> int:
        return len([e for e in self._entries if status is None or e.status == status])

    async def add_version(self, version: SlangVersionData) -> SlangVersionData:
        version.id = self._next_ver_id
        self._next_ver_id += 1
        version.created_at = _now()
        self._versions.append(version)
        return version

    async def list_versions(self, entry_id: int) -> List[SlangVersionData]:
        rows = [v for v in self._versions if v.entry_id == entry_id]
        rows.sort(key=lambda v: -v.version)
        return rows

    async def bump_hit(self, entry_ids: List[int]) -> int:
        ids = {i for i in entry_ids if i}
        n = 0
        for e in self._entries:
            if e.id in ids:
                e.hit_count += 1
                n += 1
        return n

    async def replace_scope_entries(
        self, scope: str, tenant_id: str, user_id: str, entries: List[SlangEntryData]
    ) -> int:
        async with self._lock:
            self._entries = [
                e
                for e in self._entries
                if not (
                    self._same_layer(e, scope, tenant_id, user_id)
                    and e.source == SOURCE_BUILTIN
                )
            ]
            for e in entries:
                e.id = self._next_id
                self._next_id += 1
                e.scope = scope
                e.tenant_id = tenant_id
                e.user_id = user_id
                e.source = SOURCE_BUILTIN
                e.status = STATUS_PUBLISHED
                e.version = 1
                e.created_at = e.updated_at = _now()
                self._entries.append(e)
            return len(entries)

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
        eid = len(self._rewrite_events) + 1
        self._rewrite_events.append(
            {
                "id": eid,
                "created_at": _now(),
                "tenant_id": tenant_id,
                "user_id": user_id,
                "session_id": session_id,
                "message_id": message_id,
                "query_hash": query_hash,
                "query_text": query_text[:512],
                "hit_count": hit_count,
                "is_rewritten": is_rewritten,
                "feedback": None,
                "note": "",
            }
        )
        return eid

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
        value = 1 if is_correct else -1
        row = None
        if message_id:
            for ev in reversed(self._rewrite_events):
                if ev["message_id"] == message_id:
                    row = ev
                    break
        if row is None and query_hash:
            for ev in reversed(self._rewrite_events):
                if ev["query_hash"] == query_hash:
                    row = ev
                    break
        if cancel:
            if row is not None:
                row["feedback"] = None
                if note:
                    row["note"] = note[:255]
                return row["id"]
            return 0
        if row is not None:
            row["feedback"] = value
            row["note"] = note[:255]
            if session_id:
                row["session_id"] = session_id
            if message_id:
                row["message_id"] = message_id
            return row["id"]
        eid = len(self._rewrite_events) + 1
        self._rewrite_events.append(
            {
                "id": eid,
                "created_at": _now(),
                "tenant_id": "",
                "user_id": "",
                "session_id": session_id,
                "message_id": message_id,
                "query_hash": query_hash,
                "query_text": "",
                "hit_count": 0,
                "is_rewritten": False,
                "feedback": value,
                "note": note[:255],
            }
        )
        return eid

    async def get_rewrite_feedback_by_messages(
        self, message_ids: List[str]
    ) -> Dict[str, int]:
        result: Dict[str, int] = {}
        for ev in self._rewrite_events:
            if ev["message_id"] in message_ids and ev["feedback"] is not None:
                result[ev["message_id"]] = ev["feedback"]
        return result

    async def query_rewrite_events(
        self, since: Optional[datetime] = None, limit: int = 10000
    ) -> List[Dict[str, Any]]:
        rows = list(self._rewrite_events)
        if since is not None:
            rows = [r for r in rows if r["created_at"] >= since]
        rows.sort(key=lambda r: r["id"], reverse=True)
        return rows[:limit]

    async def count_rewrite_events(self, since: Optional[datetime] = None) -> int:
        if since is None:
            return len(self._rewrite_events)
        return sum(1 for r in self._rewrite_events if r["created_at"] >= since)
