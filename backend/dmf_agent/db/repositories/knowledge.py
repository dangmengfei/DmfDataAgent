"""MySQL 仓储实现（SQLAlchemy 2.0 async）。"""

from __future__ import annotations

from typing import Dict, List, Optional

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from dmf_agent.db import models
from dmf_agent.db.repositories._common import _new_id
from dmf_agent.schemas.knowledge import ChunkData, DocumentData, KnowledgeBaseData




def _to_document_data(m: models.KnowledgeDocumentModel) -> DocumentData:
    return DocumentData(
        id=m.id, title=m.title, source_type=m.source_type, source_uri=m.source_uri,
        status=m.status, chunk_count=m.chunk_count, knowledge_base_id=m.knowledge_base_id,
        authority_level=m.authority_level or "user",
        tenant_id=m.tenant_id or "",
        owner_id=m.owner_id or "",
        created_at=m.created_at, updated_at=m.updated_at,
    )


def _to_base_data(m: models.KnowledgeBaseModel) -> KnowledgeBaseData:
    return KnowledgeBaseData(
        id=m.id, name=m.name, description=m.description, type=m.type,
        owner_id=m.owner_id, tenant_id=m.tenant_id or "", visibility=m.visibility,
        created_at=m.created_at, updated_at=m.updated_at,
    )


class SqlDocumentRepository:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    async def add(self, doc: DocumentData) -> DocumentData:
        obj = models.KnowledgeDocumentModel(
            id=doc.id or _new_id(),
            title=doc.title,
            source_type=doc.source_type,
            source_uri=doc.source_uri,
            knowledge_base_id=doc.knowledge_base_id,
            authority_level=doc.authority_level or "user",
            tenant_id=doc.tenant_id,
            owner_id=doc.owner_id or "",
        )
        async with self._sf() as session:
            session.add(obj)
            await session.commit()
            await session.refresh(obj)
            return _to_document_data(obj)

    async def get(self, doc_id: str) -> Optional[DocumentData]:
        async with self._sf() as session:
            obj = await session.get(models.KnowledgeDocumentModel, doc_id)
            return _to_document_data(obj) if obj else None

    async def list(
        self,
        keyword: Optional[str] = None,
        knowledge_base_id: Optional[str] = None,
        tenant_id: Optional[str] = None,
        authority_level: Optional[str] = None,
        source_uri: Optional[str] = None,
        owner_id: Optional[str] = None,
    ) -> List[DocumentData]:
        async with self._sf() as session:
            stmt = select(models.KnowledgeDocumentModel).order_by(
                models.KnowledgeDocumentModel.created_at.desc()
            )
            if keyword:
                stmt = stmt.where(models.KnowledgeDocumentModel.title.like(f"%{keyword}%"))
            if knowledge_base_id:
                stmt = stmt.where(
                    models.KnowledgeDocumentModel.knowledge_base_id == knowledge_base_id
                )
            if authority_level:
                stmt = stmt.where(
                    models.KnowledgeDocumentModel.authority_level == authority_level
                )
            # source_uri 作为权威源灌入的幂等键（seed://<kind>/<version>）
            if source_uri:
                stmt = stmt.where(models.KnowledgeDocumentModel.source_uri == source_uri)
            # 租户过滤：鉴权开启时传当前租户，跨租户文档不可见（None = 不过滤）
            if tenant_id is not None:
                stmt = stmt.where(models.KnowledgeDocumentModel.tenant_id == tenant_id)
            # owner_id 过滤：检索隔离用——只取归属当前用户的个人/私有文档
            if owner_id is not None:
                stmt = stmt.where(models.KnowledgeDocumentModel.owner_id == owner_id)
            rows = (await session.execute(stmt)).scalars().all()
            return [_to_document_data(r) for r in rows]

    async def count_by_authority(self) -> Dict[str, int]:
        """按来源分级统计文档数（供知识库看板与验收）。"""
        async with self._sf() as session:
            stmt = select(
                models.KnowledgeDocumentModel.authority_level, func.count()
            ).group_by(models.KnowledgeDocumentModel.authority_level)
            rows = (await session.execute(stmt)).all()
            return {str(level or "user"): int(cnt) for level, cnt in rows}

    async def count_documents(self, knowledge_base_id: str) -> int:
        async with self._sf() as session:
            stmt = select(models.KnowledgeDocumentModel).where(
                models.KnowledgeDocumentModel.knowledge_base_id == knowledge_base_id
            )
            rows = (await session.execute(stmt)).scalars().all()
            return len(rows)

    async def update_status(
        self, doc_id: str, status: str, chunk_count: Optional[int] = None
    ) -> Optional[DocumentData]:
        values: dict = {"status": status}
        if chunk_count is not None:
            values["chunk_count"] = chunk_count
        async with self._sf() as session:
            stmt = (
                update(models.KnowledgeDocumentModel)
                .where(models.KnowledgeDocumentModel.id == doc_id)
                .values(**values)
            )
            await session.execute(stmt)
            await session.commit()
        return await self.get(doc_id)

    async def delete(self, doc_id: str) -> bool:
        async with self._sf() as session:
            obj = await session.get(models.KnowledgeDocumentModel, doc_id)
            if obj is None:
                return False
            await session.delete(obj)
            await session.commit()
            return True


class SqlKnowledgeBaseRepository:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    async def add(self, base: KnowledgeBaseData) -> KnowledgeBaseData:
        obj = models.KnowledgeBaseModel(
            id=base.id or _new_id(),
            name=base.name,
            description=base.description,
            type=base.type,
            owner_id=base.owner_id,
            tenant_id=base.tenant_id,
            visibility=base.visibility,
        )
        async with self._sf() as session:
            session.add(obj)
            await session.commit()
            await session.refresh(obj)
            base.id = obj.id
            return _to_base_data(obj)

    async def get(self, base_id: str) -> Optional[KnowledgeBaseData]:
        async with self._sf() as session:
            obj = await session.get(models.KnowledgeBaseModel, base_id)
            return _to_base_data(obj) if obj else None

    async def list(
        self,
        type: Optional[str] = None,
        keyword: Optional[str] = None,
        owner_id: Optional[str] = None,
        tenant_id: Optional[str] = None,
    ) -> List[KnowledgeBaseData]:
        async with self._sf() as session:
            stmt = select(models.KnowledgeBaseModel).order_by(
                models.KnowledgeBaseModel.created_at.desc()
            )
            if type:
                stmt = stmt.where(models.KnowledgeBaseModel.type == type)
            if keyword:
                stmt = stmt.where(models.KnowledgeBaseModel.name.like(f"%{keyword}%"))
            if owner_id:
                stmt = stmt.where(models.KnowledgeBaseModel.owner_id == owner_id)
            if tenant_id:
                stmt = stmt.where(models.KnowledgeBaseModel.tenant_id == tenant_id)
            rows = (await session.execute(stmt)).scalars().all()
            return [_to_base_data(r) for r in rows]

    async def delete(self, base_id: str) -> bool:
        async with self._sf() as session:
            obj = await session.get(models.KnowledgeBaseModel, base_id)
            if obj is None:
                return False
            await session.delete(obj)
            await session.commit()
            return True


class SqlChunkRepository:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    async def add_many(self, chunks: List[ChunkData]) -> List[ChunkData]:
        async with self._sf() as session:
            for c in chunks:
                session.add(
                    models.KnowledgeChunkModel(
                        id=c.id or _new_id(),
                        document_id=c.document_id,
                        chunk_index=c.chunk_index,
                        content=c.content,
                        vector_ref=c.vector_ref,
                    )
                )
            await session.commit()
        return chunks

    async def list_by_document(self, doc_id: str) -> List[ChunkData]:
        async with self._sf() as session:
            stmt = (
                select(models.KnowledgeChunkModel)
                .where(models.KnowledgeChunkModel.document_id == doc_id)
                .order_by(models.KnowledgeChunkModel.chunk_index.asc())
            )
            rows = (await session.execute(stmt)).scalars().all()
            return [
                ChunkData(
                    id=r.id, document_id=r.document_id, chunk_index=r.chunk_index,
                    content=r.content, vector_ref=r.vector_ref,
                )
                for r in rows
            ]

    async def list_all(self) -> List[ChunkData]:
        async with self._sf() as session:
            stmt = select(models.KnowledgeChunkModel)
            rows = (await session.execute(stmt)).scalars().all()
            return [
                ChunkData(
                    id=r.id, document_id=r.document_id, chunk_index=r.chunk_index,
                    content=r.content, vector_ref=r.vector_ref,
                )
                for r in rows
            ]

    async def delete_by_document(self, doc_id: str) -> int:
        async with self._sf() as session:
            stmt = select(models.KnowledgeChunkModel).where(
                models.KnowledgeChunkModel.document_id == doc_id
            )
            rows = (await session.execute(stmt)).scalars().all()
            count = len(rows)
            for r in rows:
                await session.delete(r)
            await session.commit()
            return count
