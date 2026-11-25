"""仓储层协议（接口）。

上层（Agent 节点 / 服务层）只依赖这些 Protocol，
具体实现有 SQL（MySQL）与内存两种，由 db.factory 按配置装配，
保证 MySQL 不可用时框架仍可运行（降级模式）。
"""

from __future__ import annotations

from typing import Dict, List, Optional, Protocol

from dmf_agent.schemas.knowledge import (
    ChunkData,
    DocumentData,
    KnowledgeBaseData,
)




class DocumentRepository(Protocol):
    async def add(self, doc: DocumentData) -> DocumentData: ...

    async def get(self, doc_id: str) -> Optional[DocumentData]: ...

    async def list(
        self,
        keyword: Optional[str] = None,
        knowledge_base_id: Optional[str] = None,
        tenant_id: Optional[str] = None,
        authority_level: Optional[str] = None,
        source_uri: Optional[str] = None,
        owner_id: Optional[str] = None,
    ) -> List[DocumentData]:
        """文档列表；`tenant_id` 非 None 时按租户过滤（含未归类文档）。

        未归类文档（knowledge_base_id 为空）同样带租户，因此不会因"没挂知识库"
        而对其他租户可见。

        `authority_level`（来源分级）与 `source_uri`（权威源灌入的幂等键）为 FR7
        新增的过滤维度，None 表示不过滤。`owner_id` 非 None 时只返回归属该用户的文档
        （检索隔离：个人/私有库互不可见），None 表示不过滤。
        """
        ...

    async def count_documents(self, knowledge_base_id: str) -> int: ...

    async def count_by_authority(self) -> Dict[str, int]:
        """按来源分级统计文档数：{authoritative|sediment|user: count}。"""
        ...

    async def update_status(
        self, doc_id: str, status: str, chunk_count: Optional[int] = None
    ) -> Optional[DocumentData]: ...

    async def delete(self, doc_id: str) -> bool: ...


class KnowledgeBaseRepository(Protocol):
    """知识库（个人 / 企业）仓储。"""

    async def add(self, base: KnowledgeBaseData) -> KnowledgeBaseData: ...

    async def get(self, base_id: str) -> Optional[KnowledgeBaseData]: ...

    async def list(
        self,
        type: Optional[str] = None,
        keyword: Optional[str] = None,
        owner_id: Optional[str] = None,
        tenant_id: Optional[str] = None,
    ) -> List[KnowledgeBaseData]:
        """知识库列表；`tenant_id` 非 None 时按租户过滤。"""
        ...

    async def delete(self, base_id: str) -> bool: ...


class ChunkRepository(Protocol):
    async def add_many(self, chunks: List[ChunkData]) -> List[ChunkData]: ...

    async def list_by_document(self, doc_id: str) -> List[ChunkData]: ...

    async def list_all(self) -> List[ChunkData]:
        """全部分块（BM25 混合检索的语料来源）。"""
        ...

    async def delete_by_document(self, doc_id: str) -> int: ...
