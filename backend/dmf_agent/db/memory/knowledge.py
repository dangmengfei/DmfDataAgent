"""内存实现（降级 / 测试用）。

MySQL 未启用或连接失败时，由 db.factory 装配这些实现。
指标元数据内存版内置少量示例指标，供无外部依赖时联调走通全链路。
"""

from __future__ import annotations

import asyncio
from typing import Dict, List, Optional

from dmf_agent.db.memory._common import _now, _new_id
from dmf_agent.schemas.knowledge import (
    ChunkData,
    DocumentData,
    KnowledgeBaseData,
)




class InMemoryDocumentRepository:
    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._docs: Dict[str, DocumentData] = {}

    async def add(self, doc: DocumentData) -> DocumentData:
        async with self._lock:
            if not doc.id:
                doc.id = _new_id()
            doc.created_at = doc.created_at or _now()
            self._docs[doc.id] = doc
            return doc

    async def get(self, doc_id: str) -> Optional[DocumentData]:
        return self._docs.get(doc_id)

    async def list(
        self,
        keyword: Optional[str] = None,
        knowledge_base_id: Optional[str] = None,
        tenant_id: Optional[str] = None,
        authority_level: Optional[str] = None,
        source_uri: Optional[str] = None,
        owner_id: Optional[str] = None,
    ) -> List[DocumentData]:
        items = list(self._docs.values())
        if keyword:
            items = [d for d in items if keyword in d.title]
        if knowledge_base_id:
            items = [d for d in items if d.knowledge_base_id == knowledge_base_id]
        if authority_level:
            items = [
                d for d in items if (d.authority_level or "user") == authority_level
            ]
        if source_uri:
            items = [d for d in items if d.source_uri == source_uri]
        # 租户过滤：None 表示不过滤（鉴权关闭）；"" 只匹配无租户文档
        if tenant_id is not None:
            items = [d for d in items if d.tenant_id == tenant_id]
        # owner_id 过滤：检索隔离用——只取归属当前用户的个人/私有文档
        if owner_id is not None:
            items = [d for d in items if d.owner_id == owner_id]
        items.sort(key=lambda d: d.created_at, reverse=True)
        return items

    async def count_documents(self, knowledge_base_id: str) -> int:
        return sum(
            1 for d in self._docs.values() if d.knowledge_base_id == knowledge_base_id
        )

    async def count_by_authority(self) -> Dict[str, int]:
        counts: Dict[str, int] = {}
        for d in self._docs.values():
            level = d.authority_level or "user"
            counts[level] = counts.get(level, 0) + 1
        return counts

    async def update_status(
        self, doc_id: str, status: str, chunk_count: Optional[int] = None
    ) -> Optional[DocumentData]:
        doc = self._docs.get(doc_id)
        if doc is None:
            return None
        doc.status = status
        if chunk_count is not None:
            doc.chunk_count = chunk_count
        doc.updated_at = _now()
        return doc

    async def delete(self, doc_id: str) -> bool:
        return self._docs.pop(doc_id, None) is not None


class InMemoryKnowledgeBaseRepository:
    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._bases: Dict[str, KnowledgeBaseData] = {}

    async def add(self, base: KnowledgeBaseData) -> KnowledgeBaseData:
        async with self._lock:
            if not base.id:
                base.id = _new_id()
            base.created_at = base.created_at or _now()
            base.updated_at = base.updated_at or _now()
            self._bases[base.id] = base
            return base

    async def get(self, base_id: str) -> Optional[KnowledgeBaseData]:
        return self._bases.get(base_id)

    async def list(
        self,
        type: Optional[str] = None,
        keyword: Optional[str] = None,
        owner_id: Optional[str] = None,
        tenant_id: Optional[str] = None,
    ) -> List[KnowledgeBaseData]:
        items = list(self._bases.values())
        if type:
            items = [b for b in items if b.type == type]
        if keyword:
            items = [b for b in items if keyword in b.name]
        if owner_id:
            items = [b for b in items if b.owner_id == owner_id]
        # 租户过滤：None 表示不过滤（鉴权关闭）；"" 只匹配无租户记录
        if tenant_id is not None:
            items = [b for b in items if b.tenant_id == tenant_id]
        items.sort(key=lambda b: b.created_at, reverse=True)
        return items

    async def delete(self, base_id: str) -> bool:
        return self._bases.pop(base_id, None) is not None


class InMemoryChunkRepository:
    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._chunks: List[ChunkData] = []

    async def add_many(self, chunks: List[ChunkData]) -> List[ChunkData]:
        async with self._lock:
            for c in chunks:
                if not c.id:
                    c.id = _new_id()
            self._chunks.extend(chunks)
            return chunks

    async def list_by_document(self, doc_id: str) -> List[ChunkData]:
        items = [c for c in self._chunks if c.document_id == doc_id]
        items.sort(key=lambda c: c.chunk_index)
        return items

    async def list_all(self) -> List[ChunkData]:
        return list(self._chunks)

    async def delete_by_document(self, doc_id: str) -> int:
        async with self._lock:
            remain = [c for c in self._chunks if c.document_id != doc_id]
            removed = len(self._chunks) - len(remain)
            self._chunks = remain
            return removed
