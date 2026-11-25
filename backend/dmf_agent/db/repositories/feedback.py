"""MySQL 仓储实现（SQLAlchemy 2.0 async）。"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from dmf_agent.db import models
from dmf_agent.schemas.feedback import BadCaseData, FewShotData




class SqlFewShotRepository:
    """few-shot 样本库（点赞沉淀 + 管理面手工录入）的 MySQL 实现。"""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    def _to_data(self, r: models.FewShotExampleModel) -> FewShotData:
        return FewShotData(
            id=r.id,
            session_id=r.session_id or "",
            message_id=r.message_id or "",
            intent=r.intent,
            category=r.category or "intention",
            question=r.question,
            answer=r.answer,
            score=r.score,
            source=r.source or "like",
            status=r.status or "active",
            weight=float(r.weight if r.weight is not None else 1.0),
            tags=r.tags or "",
            created_at=r.created_at,
        )

    async def add(self, example: FewShotData) -> FewShotData:
        async with self._sf() as session:
            # 同一消息重复点赞：累加 score（幂等避免重复入库）；手工样本 message_id 为空，不走此分支
            if example.message_id:
                existing = (
                    await session.execute(
                        select(models.FewShotExampleModel).where(
                            models.FewShotExampleModel.message_id == example.message_id
                        )
                    )
                ).scalars().first()
                if existing is not None:
                    existing.score = (existing.score or 0) + 1
                    await session.commit()
                    await session.refresh(existing)
                    return self._to_data(existing)
            obj = models.FewShotExampleModel(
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
            )
            session.add(obj)
            await session.commit()
            await session.refresh(obj)
            return self._to_data(obj)

    async def list_all(self, status: Optional[str] = None) -> List[FewShotData]:
        async with self._sf() as session:
            stmt = select(models.FewShotExampleModel)
            if status:
                stmt = stmt.where(models.FewShotExampleModel.status == status)
            stmt = stmt.order_by(models.FewShotExampleModel.created_at.desc())
            rows = (await session.execute(stmt)).scalars().all()
            return [self._to_data(r) for r in rows]

    def _conditions(
        self,
        *,
        category: Optional[str] = None,
        intent: Optional[str] = None,
        source: Optional[str] = None,
        status: Optional[str] = None,
        keyword: Optional[str] = None,
    ) -> List[Any]:
        conds: List[Any] = []
        if category:
            conds.append(models.FewShotExampleModel.category == category)
        if intent:
            conds.append(models.FewShotExampleModel.intent == intent)
        if source:
            conds.append(models.FewShotExampleModel.source == source)
        if status:
            conds.append(models.FewShotExampleModel.status == status)
        kw = (keyword or "").strip()
        if kw:
            like = f"%{kw}%"
            # 问题 / 答案 / 标签三处匹配：管理页搜索框的直觉就是"哪都找一下"
            conds.append(
                or_(
                    models.FewShotExampleModel.question.like(like),
                    models.FewShotExampleModel.answer.like(like),
                    models.FewShotExampleModel.tags.like(like),
                )
            )
        return conds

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
        conds = self._conditions(
            category=category, intent=intent, source=source,
            status=status, keyword=keyword,
        )
        async with self._sf() as session:
            total = int(
                (
                    await session.execute(
                        select(func.count())
                        .select_from(models.FewShotExampleModel)
                        .where(*conds)
                    )
                ).scalar()
                or 0
            )
            stmt = (
                select(models.FewShotExampleModel)
                .where(*conds)
                .order_by(models.FewShotExampleModel.created_at.desc())
                .limit(max(limit, 1))
                .offset(max(offset, 0))
            )
            rows = (await session.execute(stmt)).scalars().all()
            return [self._to_data(r) for r in rows], total

    async def get_by_message(self, message_id: str) -> Optional[FewShotData]:
        if not message_id:
            return None
        async with self._sf() as session:
            row = (
                await session.execute(
                    select(models.FewShotExampleModel).where(
                        models.FewShotExampleModel.message_id == message_id
                    )
                )
            ).scalars().first()
            return self._to_data(row) if row else None

    async def delete_by_message(self, message_id: str) -> bool:
        """按消息撤销点赞样本（用户再点一次点赞=取消）；返回是否有删除。"""
        if not message_id:
            return False
        async with self._sf() as session:
            result = await session.execute(
                delete(models.FewShotExampleModel).where(
                    models.FewShotExampleModel.message_id == message_id
                )
            )
            await session.commit()
            return bool(result.rowcount)

    async def get_by_id(self, item_id: int) -> Optional[FewShotData]:
        async with self._sf() as session:
            obj = await session.get(models.FewShotExampleModel, item_id)
            return self._to_data(obj) if obj else None

    async def find_by_question(
        self, question: str, category: Optional[str] = None
    ) -> Optional[FewShotData]:
        async with self._sf() as session:
            stmt = select(models.FewShotExampleModel).where(
                models.FewShotExampleModel.question == question
            )
            if category:
                stmt = stmt.where(models.FewShotExampleModel.category == category)
            row = (await session.execute(stmt)).scalars().first()
            return self._to_data(row) if row else None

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
        fields: Dict[str, Any] = {}
        for name, value in (
            ("question", question), ("answer", answer), ("intent", intent),
            ("category", category), ("tags", tags), ("weight", weight),
            ("status", status),
        ):
            if value is not None:
                fields[name] = value
        if not fields:
            return await self.get_by_id(item_id)
        async with self._sf() as session:
            obj = await session.get(models.FewShotExampleModel, item_id)
            if obj is None:
                return None
            for name, value in fields.items():
                setattr(obj, name, value)
            await session.commit()
            await session.refresh(obj)
            return self._to_data(obj)

    async def delete(self, item_id: int) -> bool:
        async with self._sf() as session:
            obj = await session.get(models.FewShotExampleModel, item_id)
            if obj is None:
                return False
            await session.delete(obj)
            await session.commit()
            return True

    async def count(self, status: Optional[str] = None, source: Optional[str] = None) -> int:
        conds = self._conditions(status=status, source=source)
        async with self._sf() as session:
            return int(
                (
                    await session.execute(
                        select(func.count())
                        .select_from(models.FewShotExampleModel)
                        .where(*conds)
                    )
                ).scalar()
                or 0
            )


class SqlBadCaseRepository:
    """点踩样本库（bad case）的 MySQL 实现。"""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    def _to_data(self, r: models.BadCaseModel) -> BadCaseData:
        return BadCaseData(
            id=r.id,
            session_id=r.session_id,
            message_id=r.message_id,
            intent=r.intent,
            question=r.question,
            answer=r.answer,
            reason=r.reason,
            created_at=r.created_at,
        )

    async def add(self, case: BadCaseData) -> BadCaseData:
        async with self._sf() as session:
            obj = models.BadCaseModel(
                session_id=case.session_id,
                message_id=case.message_id,
                intent=case.intent,
                question=case.question,
                answer=case.answer,
                reason=case.reason,
            )
            session.add(obj)
            await session.commit()
            await session.refresh(obj)
            return self._to_data(obj)

    async def list_recent(self, limit: int = 50) -> List[BadCaseData]:
        async with self._sf() as session:
            stmt = (
                select(models.BadCaseModel)
                .order_by(models.BadCaseModel.created_at.desc())
                .limit(max(limit, 1))
            )
            rows = (await session.execute(stmt)).scalars().all()
            return [self._to_data(r) for r in rows]

    async def get_by_message(self, message_id: str) -> Optional[BadCaseData]:
        async with self._sf() as session:
            row = (
                await session.execute(
                    select(models.BadCaseModel).where(
                        models.BadCaseModel.message_id == message_id
                    )
                )
            ).scalars().first()
            return self._to_data(row) if row else None

    async def delete_by_message(self, message_id: str) -> bool:
        """按消息撤销 bad-case（用户再点一次点踩=取消）。"""
        if not message_id:
            return False
        async with self._sf() as session:
            result = await session.execute(
                delete(models.BadCaseModel).where(
                    models.BadCaseModel.message_id == message_id
                )
            )
            await session.commit()
            return bool(result.rowcount)

    async def count(self) -> int:
        """点踩总数（FR11 采纳率分母）。"""
        async with self._sf() as session:
            stmt = select(func.count()).select_from(models.BadCaseModel)
            return int((await session.execute(stmt)).scalar() or 0)
