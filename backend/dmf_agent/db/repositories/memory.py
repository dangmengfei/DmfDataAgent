"""MySQL 仓储实现（SQLAlchemy 2.0 async）。"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from dmf_agent.db import models
from dmf_agent.db.redis_client import memory_key
from dmf_agent.schemas.memory import DomainMemoryData, MemorySummaryData, UserPreferenceData




def _to_preference_data(m: models.UserPreferenceModel) -> UserPreferenceData:
    return UserPreferenceData(
        id=m.id,
        user_id=m.user_id,
        tenant_id=m.tenant_id or "",
        key=m.pref_key,
        value=m.value or "",
        source=m.source or "user",
        confidence=float(m.confidence if m.confidence is not None else 1.0),
        status=m.status or "active",
        created_at=m.created_at,
        updated_at=m.updated_at,
    )


class SqlMemorySummaryRepository:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        redis_client: Any = None,
        ttl: int = 0,
    ) -> None:
        self._sf = session_factory
        # Redis 热层客户端；None 表示未启用，所有读写仅走 MySQL（优雅降级）
        self._redis = redis_client
        self._ttl = ttl

    async def get(self, session_id: str) -> Optional[MemorySummaryData]:
        # 1) 优先读 Redis 热层（命中即返回，并续期 TTL）
        if self._redis is not None:
            cached = await self._redis.get_json(memory_key(session_id))
            if cached:
                if self._ttl and self._ttl > 0:
                    await self._redis.set_json(memory_key(session_id), cached, self._ttl)
                return MemorySummaryData(**cached)
        # 2) 回源 MySQL
        async with self._sf() as session:
            obj = await session.get(models.MemorySummaryModel, session_id)
            if obj is None:
                return None
            data = MemorySummaryData(
                session_id=obj.session_id,
                summary=obj.summary,
                upto_message_id=obj.upto_message_id,
                updated_at=obj.updated_at,
                expires_at=obj.expires_at,
                last_accessed_at=obj.last_accessed_at,
            )
        # 3) 回填 Redis 热层
        if self._redis is not None:
            payload = data.model_dump()
            payload.pop("updated_at", None)
            payload.pop("expires_at", None)
            payload.pop("last_accessed_at", None)
            await self._redis.set_json(memory_key(session_id), payload, self._ttl)
        return data

    async def upsert(self, summary: MemorySummaryData) -> MemorySummaryData:
        async with self._sf() as session:
            obj = await session.get(models.MemorySummaryModel, summary.session_id)
            if obj is None:
                obj = models.MemorySummaryModel(
                    session_id=summary.session_id,
                    summary=summary.summary,
                    upto_message_id=summary.upto_message_id,
                )
                session.add(obj)
            else:
                obj.summary = summary.summary
                obj.upto_message_id = summary.upto_message_id
            await session.commit()
            await session.refresh(obj)
            result = MemorySummaryData(
                session_id=obj.session_id,
                summary=obj.summary,
                upto_message_id=obj.upto_message_id,
                updated_at=obj.updated_at,
                expires_at=obj.expires_at,
                last_accessed_at=obj.last_accessed_at,
            )
        # 双写 Redis 热层（不可用时静默降级）
        if self._redis is not None:
            payload = result.model_dump()
            payload.pop("updated_at", None)
            payload.pop("expires_at", None)
            payload.pop("last_accessed_at", None)
            await self._redis.set_json(memory_key(summary.session_id), payload, self._ttl)
        return result

    async def delete(self, session_id: str) -> None:
        async with self._sf() as session:
            obj = await session.get(models.MemorySummaryModel, session_id)
            if obj is not None:
                await session.delete(obj)
                await session.commit()
        if self._redis is not None:
            await self._redis.delete(memory_key(session_id))

    async def list_recent(
        self, limit: int = 100, keyword: str = ""
    ) -> List[MemorySummaryData]:
        """摘要列表（管理面）；只走 MySQL 主存（Redis 只缓存热点单条，不做全量扫描）。"""
        async with self._sf() as session:
            stmt = select(models.MemorySummaryModel)
            kw = (keyword or "").strip()
            if kw:
                stmt = stmt.where(models.MemorySummaryModel.summary.like(f"%{kw}%"))
            stmt = stmt.order_by(models.MemorySummaryModel.updated_at.desc()).limit(
                max(limit, 1)
            )
            rows = (await session.execute(stmt)).scalars().all()
            return [
                MemorySummaryData(
                    session_id=r.session_id,
                    summary=r.summary,
                    upto_message_id=r.upto_message_id or "",
                    updated_at=r.updated_at,
                    expires_at=r.expires_at,
                    last_accessed_at=r.last_accessed_at,
                )
                for r in rows
            ]

    async def count(self) -> int:
        async with self._sf() as session:
            return int(
                (await session.execute(select(func.count()).select_from(
                    models.MemorySummaryModel
                ))).scalar() or 0
            )


class SqlDomainMemoryRepository:
    """领域知识记忆（L3）的 MySQL 实现；few_shot_examples 视为其已验证样本视图。"""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    def _to_data(self, r: models.DomainMemoryModel) -> DomainMemoryData:
        return DomainMemoryData(
            id=r.id,
            domain=r.domain,
            type=r.type,
            question=r.question,
            answer=r.answer,
            intent=r.intent,
            tags=r.tags,
            weight=float(r.weight),
            status=r.status,
            created_by=r.created_by,
            created_at=r.created_at,
        )

    async def add(self, item: DomainMemoryData) -> DomainMemoryData:
        async with self._sf() as session:
            obj = models.DomainMemoryModel(
                domain=item.domain,
                type=item.type,
                question=item.question,
                answer=item.answer,
                intent=item.intent,
                tags=item.tags,
                weight=item.weight,
                status=item.status,
                created_by=item.created_by,
            )
            session.add(obj)
            await session.commit()
            await session.refresh(obj)
            return self._to_data(obj)

    async def list_all(self) -> List[DomainMemoryData]:
        async with self._sf() as session:
            stmt = select(models.DomainMemoryModel).order_by(
                models.DomainMemoryModel.created_at.desc()
            )
            rows = (await session.execute(stmt)).scalars().all()
            return [self._to_data(r) for r in rows]

    def _conditions(
        self,
        *,
        domain: Optional[str] = None,
        type: Optional[str] = None,
        status: Optional[str] = None,
        keyword: Optional[str] = None,
    ) -> List[Any]:
        conds: List[Any] = []
        if domain:
            conds.append(models.DomainMemoryModel.domain == domain)
        if type:
            conds.append(models.DomainMemoryModel.type == type)
        if status:
            conds.append(models.DomainMemoryModel.status == status)
        kw = (keyword or "").strip()
        if kw:
            like = f"%{kw}%"
            conds.append(
                or_(
                    models.DomainMemoryModel.question.like(like),
                    models.DomainMemoryModel.answer.like(like),
                    models.DomainMemoryModel.tags.like(like),
                )
            )
        return conds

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
        conds = self._conditions(
            domain=domain, type=type, status=status, keyword=keyword
        )
        async with self._sf() as session:
            total = int(
                (
                    await session.execute(
                        select(func.count())
                        .select_from(models.DomainMemoryModel)
                        .where(*conds)
                    )
                ).scalar()
                or 0
            )
            stmt = (
                select(models.DomainMemoryModel)
                .where(*conds)
                .order_by(models.DomainMemoryModel.created_at.desc())
                .limit(max(limit, 1))
                .offset(max(offset, 0))
            )
            rows = (await session.execute(stmt)).scalars().all()
            return [self._to_data(r) for r in rows], total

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
        fields: Dict[str, Any] = {}
        for name, value in (
            ("domain", domain), ("type", type), ("question", question),
            ("answer", answer), ("intent", intent), ("tags", tags),
            ("weight", weight), ("status", status),
        ):
            if value is not None:
                fields[name] = value
        async with self._sf() as session:
            obj = await session.get(models.DomainMemoryModel, item_id)
            if obj is None:
                return None
            for name, value in fields.items():
                setattr(obj, name, value)
            await session.commit()
            await session.refresh(obj)
            return self._to_data(obj)

    async def count_by_type(self) -> Dict[str, int]:
        async with self._sf() as session:
            stmt = (
                select(
                    models.DomainMemoryModel.type,
                    func.count(),
                )
                .group_by(models.DomainMemoryModel.type)
            )
            rows = (await session.execute(stmt)).all()
            return {str(t or ""): int(c or 0) for t, c in rows}

    async def list_approved(
        self, domain: Optional[str] = None, type: Optional[str] = None
    ) -> List[DomainMemoryData]:
        async with self._sf() as session:
            stmt = select(models.DomainMemoryModel).where(
                models.DomainMemoryModel.status == "approved"
            )
            if domain:
                stmt = stmt.where(models.DomainMemoryModel.domain == domain)
            if type:
                stmt = stmt.where(models.DomainMemoryModel.type == type)
            stmt = stmt.order_by(models.DomainMemoryModel.weight.desc())
            rows = (await session.execute(stmt)).scalars().all()
            return [self._to_data(r) for r in rows]

    async def get_by_id(self, item_id: int) -> Optional[DomainMemoryData]:
        async with self._sf() as session:
            obj = await session.get(models.DomainMemoryModel, item_id)
            return self._to_data(obj) if obj else None

    async def delete(self, item_id: int) -> None:
        async with self._sf() as session:
            obj = await session.get(models.DomainMemoryModel, item_id)
            if obj is not None:
                await session.delete(obj)
                await session.commit()


class SqlUserPreferenceRepository:
    """用户偏好（L2）SQL 实现：按 (user_id, pref_key) upsert。"""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    async def upsert(self, pref: UserPreferenceData) -> UserPreferenceData:
        async with self._sf() as session:
            stmt = select(models.UserPreferenceModel).where(
                models.UserPreferenceModel.user_id == pref.user_id,
                models.UserPreferenceModel.pref_key == pref.key,
            )
            obj = (await session.execute(stmt)).scalars().first()
            if obj is None:
                obj = models.UserPreferenceModel(
                    user_id=pref.user_id, pref_key=pref.key
                )
                session.add(obj)
            obj.tenant_id = pref.tenant_id
            obj.value = pref.value
            obj.source = pref.source
            obj.confidence = pref.confidence
            obj.status = pref.status
            await session.commit()
            await session.refresh(obj)
            return _to_preference_data(obj)

    async def list_by_user(
        self, user_id: str, status: Optional[str] = None
    ) -> List[UserPreferenceData]:
        async with self._sf() as session:
            stmt = (
                select(models.UserPreferenceModel)
                .where(models.UserPreferenceModel.user_id == user_id)
                .order_by(models.UserPreferenceModel.updated_at.desc())
            )
            if status:
                stmt = stmt.where(models.UserPreferenceModel.status == status)
            rows = (await session.execute(stmt)).scalars().all()
            return [_to_preference_data(r) for r in rows]

    async def list_all(
        self,
        *,
        tenant_id: Optional[str] = None,
        source: Optional[str] = None,
        status: Optional[str] = None,
        user_id: Optional[str] = None,
        limit: int = 200,
    ) -> List[UserPreferenceData]:
        """全平台偏好（管理面 L2 视角）；调用方须有 memory 权限点（否则越权读他人偏好）。"""
        async with self._sf() as session:
            stmt = select(models.UserPreferenceModel)
            if tenant_id:
                stmt = stmt.where(models.UserPreferenceModel.tenant_id == tenant_id)
            if source:
                stmt = stmt.where(models.UserPreferenceModel.source == source)
            if status:
                stmt = stmt.where(models.UserPreferenceModel.status == status)
            if user_id:
                stmt = stmt.where(models.UserPreferenceModel.user_id == user_id)
            stmt = stmt.order_by(models.UserPreferenceModel.updated_at.desc()).limit(
                max(limit, 1)
            )
            rows = (await session.execute(stmt)).scalars().all()
            return [_to_preference_data(r) for r in rows]

    async def get(self, user_id: str, key: str) -> Optional[UserPreferenceData]:
        async with self._sf() as session:
            stmt = select(models.UserPreferenceModel).where(
                models.UserPreferenceModel.user_id == user_id,
                models.UserPreferenceModel.pref_key == key,
            )
            obj = (await session.execute(stmt)).scalars().first()
            return _to_preference_data(obj) if obj else None

    async def delete(self, user_id: str, key: str) -> bool:
        async with self._sf() as session:
            stmt = select(models.UserPreferenceModel).where(
                models.UserPreferenceModel.user_id == user_id,
                models.UserPreferenceModel.pref_key == key,
            )
            obj = (await session.execute(stmt)).scalars().first()
            if obj is None:
                return False
            await session.delete(obj)
            await session.commit()
            return True

    async def delete_by_id(self, pref_id: int) -> bool:
        """按主键删除（管理面跨用户删除；本人接口仍走 delete(user_id, key)）。"""
        async with self._sf() as session:
            obj = await session.get(models.UserPreferenceModel, pref_id)
            if obj is None:
                return False
            await session.delete(obj)
            await session.commit()
            return True

    async def clear_user(self, user_id: str) -> int:
        async with self._sf() as session:
            stmt = delete(models.UserPreferenceModel).where(
                models.UserPreferenceModel.user_id == user_id
            )
            result = await session.execute(stmt)
            await session.commit()
            return int(result.rowcount or 0)

    async def count(self) -> int:
        async with self._sf() as session:
            return int(
                (
                    await session.execute(
                        select(func.count()).select_from(models.UserPreferenceModel)
                    )
                ).scalar()
                or 0
            )
