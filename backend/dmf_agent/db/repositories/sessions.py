"""MySQL 仓储实现（SQLAlchemy 2.0 async）。"""

from __future__ import annotations

from typing import List, Optional

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from dmf_agent.db import models
from dmf_agent.db.repositories._common import _new_id
from dmf_agent.schemas.session import (
    ConversationStateData,
    MessageData,
    SessionData,
)




def _to_session_data(m: models.SessionModel) -> SessionData:
    return SessionData(
        id=m.id, user_id=m.user_id, tenant_id=m.tenant_id or "", title=m.title,
        status=m.status, created_at=m.created_at, updated_at=m.updated_at,
    )


def _to_message_data(m: models.MessageModel) -> MessageData:
    return MessageData(
        id=m.id, session_id=m.session_id, role=m.role,
        content=m.content, node_trace=m.node_trace or {}, created_at=m.created_at,
    )


class SqlSessionRepository:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    async def create(
        self, user_id: str, title: Optional[str] = None, tenant_id: str = ""
    ) -> SessionData:
        obj = models.SessionModel(
            id=_new_id(), user_id=user_id, title=title or "新会话", tenant_id=tenant_id
        )
        async with self._sf() as session:
            session.add(obj)
            await session.commit()
            await session.refresh(obj)
            return _to_session_data(obj)

    async def get(self, session_id: str) -> Optional[SessionData]:
        async with self._sf() as session:
            obj = await session.get(models.SessionModel, session_id)
            return _to_session_data(obj) if obj else None

    async def list_by_user(self, user_id: str) -> List[SessionData]:
        async with self._sf() as session:
            stmt = (
                select(models.SessionModel)
                .where(models.SessionModel.user_id == user_id)
                .order_by(models.SessionModel.created_at.desc())
            )
            rows = (await session.execute(stmt)).scalars().all()
            return [_to_session_data(r) for r in rows]

    async def list_by_tenant(self, tenant_id: str) -> List[SessionData]:
        async with self._sf() as session:
            stmt = (
                select(models.SessionModel)
                .where(models.SessionModel.tenant_id == tenant_id)
                .order_by(models.SessionModel.created_at.desc())
            )
            rows = (await session.execute(stmt)).scalars().all()
            return [_to_session_data(r) for r in rows]

    async def list_all(self, limit: int = 500) -> List[SessionData]:
        """全部会话（管理面用：记忆管理页补 id→title 映射，避免逐条查）。"""
        async with self._sf() as session:
            stmt = (
                select(models.SessionModel)
                .order_by(models.SessionModel.updated_at.desc())
                .limit(max(limit, 1))
            )
            rows = (await session.execute(stmt)).scalars().all()
            return [_to_session_data(r) for r in rows]

    async def rename(self, session_id: str, title: str) -> Optional[SessionData]:
        async with self._sf() as session:
            stmt = (
                update(models.SessionModel)
                .where(models.SessionModel.id == session_id)
                .values(title=title)
            )
            await session.execute(stmt)
            await session.commit()
        return await self.get(session_id)

    async def delete(self, session_id: str) -> bool:
        async with self._sf() as session:
            obj = await session.get(models.SessionModel, session_id)
            if obj is None:
                return False
            await session.delete(obj)
            await session.commit()
            return True


class SqlMessageRepository:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    async def add(self, message: MessageData) -> MessageData:
        obj = models.MessageModel(
            id=message.id or _new_id(),
            session_id=message.session_id,
            role=message.role,
            content=message.content,
            node_trace=message.node_trace or {},
        )
        async with self._sf() as session:
            session.add(obj)
            await session.commit()
            await session.refresh(obj)
            return _to_message_data(obj)

    async def list_by_session(self, session_id: str) -> List[MessageData]:
        async with self._sf() as session:
            stmt = (
                select(models.MessageModel)
                .where(models.MessageModel.session_id == session_id)
                .order_by(models.MessageModel.created_at.asc(), models.MessageModel.id.asc())
            )
            rows = (await session.execute(stmt)).scalars().all()
            return [_to_message_data(r) for r in rows]

    async def delete_by_session(self, session_id: str) -> int:
        async with self._sf() as session:
            stmt = select(models.MessageModel).where(
                models.MessageModel.session_id == session_id
            )
            rows = (await session.execute(stmt)).scalars().all()
            count = len(rows)
            for r in rows:
                await session.delete(r)
            await session.commit()
            return count

    async def delete_after(
        self, session_id: str, message_id: str, *, inclusive: bool = True
    ) -> int:
        """删除该会话中 `message_id` 及其之后的全部消息（编辑重发的「替换该轮」）。

        先按 list_by_session 的同口径（created_at, id）取有序 id，定位截断点后再按 id 批量删；
        会话消息量级很小（≤ 数百），避免 MySQL 行值比较的方言坑。
        """
        async with self._sf() as session:
            ids = list(
                (
                    await session.execute(
                        select(models.MessageModel.id)
                        .where(models.MessageModel.session_id == session_id)
                        .order_by(
                            models.MessageModel.created_at.asc(),
                            models.MessageModel.id.asc(),
                        )
                    )
                )
                .scalars()
                .all()
            )
            if message_id not in ids:
                return 0  # 锚点不存在（或不属于本会话）→ 不删，避免误伤
            cut = ids.index(message_id) if inclusive else ids.index(message_id) + 1
            victims = ids[cut:]
            if not victims:
                return 0
            rows = (
                (
                    await session.execute(
                        select(models.MessageModel).where(
                            models.MessageModel.id.in_(victims)
                        )
                    )
                )
                .scalars()
                .all()
            )
            for r in rows:
                await session.delete(r)
            await session.commit()
            return len(rows)

    async def get(self, message_id: str) -> Optional[MessageData]:
        async with self._sf() as session:
            obj = await session.get(models.MessageModel, message_id)
            return _to_message_data(obj) if obj else None


class SqlConversationStateRepository:
    """结构化对话状态 MySQL 仓储（P0-6 多轮对话状态管理）。"""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    @staticmethod
    def _to_data(obj: models.ConversationStateModel) -> ConversationStateData:
        return ConversationStateData(
            session_id=obj.session_id,
            tenant_id=obj.tenant_id,
            user_id=obj.user_id,
            intent=obj.intent,
            active_metrics=list(obj.active_metrics or []),
            active_dimensions=list(obj.active_dimensions or []),
            active_filters=dict(obj.active_filters or {}),
            time_range=dict(obj.time_range or {}),
            topic=obj.topic or "",
            last_query=obj.last_query or "",
            last_query_rewritten=obj.last_query_rewritten or "",
            pending_clarification=dict(obj.pending_clarification or {}),
            turn_count=obj.turn_count or 0,
            clarification_count=obj.clarification_count or 0,
            status=obj.status or "active",
            updated_at=obj.updated_at,
        )

    async def get(self, session_id: str) -> Optional[ConversationStateData]:
        async with self._sf() as session:
            obj = await session.get(models.ConversationStateModel, session_id)
            if obj is None:
                return None
            return self._to_data(obj)

    async def upsert(self, state: ConversationStateData) -> ConversationStateData:
        async with self._sf() as session:
            obj = await session.get(models.ConversationStateModel, state.session_id)
            if obj is None:
                obj = models.ConversationStateModel(session_id=state.session_id)
                session.add(obj)
            obj.tenant_id = state.tenant_id
            obj.user_id = state.user_id
            obj.intent = state.intent
            obj.active_metrics = list(state.active_metrics or [])
            obj.active_dimensions = list(state.active_dimensions or [])
            obj.active_filters = dict(state.active_filters or {})
            obj.time_range = dict(state.time_range or {})
            obj.topic = state.topic or ""
            obj.last_query = state.last_query or ""
            obj.last_query_rewritten = state.last_query_rewritten or ""
            obj.pending_clarification = dict(state.pending_clarification or {})
            obj.turn_count = state.turn_count or 0
            obj.clarification_count = state.clarification_count or 0
            obj.status = state.status or "active"
            await session.commit()
            await session.refresh(obj)
            return self._to_data(obj)

    async def delete(self, session_id: str) -> bool:
        async with self._sf() as session:
            obj = await session.get(models.ConversationStateModel, session_id)
            if obj is None:
                return False
            await session.delete(obj)
            await session.commit()
            return True

    async def list_recent(
        self, limit: int = 100, tenant_id: Optional[str] = None
    ) -> List[ConversationStateData]:
        stmt = select(models.ConversationStateModel)
        if tenant_id is not None:
            stmt = stmt.where(models.ConversationStateModel.tenant_id == tenant_id)
        stmt = stmt.order_by(models.ConversationStateModel.updated_at.desc()).limit(limit)
        async with self._sf() as session:
            rows = (await session.execute(stmt)).scalars().all()
            return [self._to_data(r) for r in rows]
