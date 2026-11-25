"""MySQL 仓储实现（SQLAlchemy 2.0 async）。"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from dmf_agent.db import models
from dmf_agent.schemas.trace import (
    SpanData,
    TraceData,
    aggregate_spans,
    aggregate_traces,
)




class SqlTraceRepository:
    """对话观测 trace 的 MySQL 实现。"""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    def _to_data(self, r: models.TraceRecordModel) -> TraceData:
        return TraceData(
            id=r.id,
            session_id=r.session_id,
            round_id=r.round_id,
            intent=r.intent,
            mock_mode=r.mock_mode,
            skills=r.skills or [],
            elapsed_ms=r.elapsed_ms,
            has_error=r.has_error,
            prompt_tokens=r.prompt_tokens,
            completion_tokens=r.completion_tokens,
            total_tokens=r.total_tokens,
            # FR11 成本与归属（迁移 0021）
            user_id=r.user_id or "",
            tenant_id=r.tenant_id or "",
            model=r.model or "",
            cost=float(r.cost or 0.0),
            trace=r.trace or {},
            created_at=r.created_at,
        )

    async def add(self, record: TraceData) -> TraceData:
        async with self._sf() as session:
            obj = models.TraceRecordModel(
                session_id=record.session_id,
                round_id=record.round_id,
                intent=record.intent,
                mock_mode=record.mock_mode,
                skills=record.skills,
                elapsed_ms=record.elapsed_ms,
                has_error=record.has_error,
                prompt_tokens=record.prompt_tokens,
                completion_tokens=record.completion_tokens,
                total_tokens=record.total_tokens,
                user_id=record.user_id or "",
                tenant_id=record.tenant_id or "",
                model=record.model or "",
                cost=float(record.cost or 0.0),
                trace=record.trace,
            )
            session.add(obj)
            await session.commit()
            await session.refresh(obj)
            return self._to_data(obj)

    async def list_recent(self, limit: int = 50) -> List[TraceData]:
        async with self._sf() as session:
            stmt = (
                select(models.TraceRecordModel)
                .order_by(models.TraceRecordModel.created_at.desc())
                .limit(limit)
            )
            rows = (await session.execute(stmt)).scalars().all()
            return [self._to_data(r) for r in rows]

    async def get(self, session_id: str, round_id: str) -> Optional[TraceData]:
        async with self._sf() as session:
            stmt = select(models.TraceRecordModel).where(
                models.TraceRecordModel.session_id == session_id,
                models.TraceRecordModel.round_id == round_id,
            )
            row = (await session.execute(stmt)).scalars().first()
            return self._to_data(row) if row else None

    async def aggregate(self, limit: int = 500) -> dict:
        records = await self.list_recent(limit)
        return aggregate_traces(records)

    # ---- 过滤 / 分页（观测专页） ----
    def _conditions(
        self,
        *,
        session_id: Optional[str] = None,
        intent: Optional[str] = None,
        has_error: Optional[bool] = None,
        keyword: Optional[str] = None,
    ) -> list:
        conds = []
        if session_id:
            conds.append(models.TraceRecordModel.session_id == session_id)
        if intent:
            conds.append(models.TraceRecordModel.intent == intent)
        if has_error is not None:
            conds.append(models.TraceRecordModel.has_error == bool(has_error))
        if keyword:
            # intent / skills 为结构化列；正文与改写问句在 trace JSON 内，做宽松 LIKE 匹配
            like = f"%{keyword}%"
            conds.append(
                or_(
                    models.TraceRecordModel.intent.like(like),
                    models.TraceRecordModel.trace.like(like),
                )
            )
        return conds

    async def query(
        self,
        *,
        session_id: Optional[str] = None,
        intent: Optional[str] = None,
        has_error: Optional[bool] = None,
        keyword: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> Tuple[List[TraceData], int]:
        conds = self._conditions(
            session_id=session_id, intent=intent, has_error=has_error, keyword=keyword
        )
        async with self._sf() as session:
            count_stmt = select(func.count()).select_from(models.TraceRecordModel)
            if conds:
                count_stmt = count_stmt.where(*conds)
            total = int((await session.execute(count_stmt)).scalar() or 0)

            stmt = select(models.TraceRecordModel)
            if conds:
                stmt = stmt.where(*conds)
            stmt = (
                stmt.order_by(models.TraceRecordModel.created_at.desc())
                .offset(max(offset, 0))
                .limit(max(limit, 1))
            )
            rows = (await session.execute(stmt)).scalars().all()
            return [self._to_data(r) for r in rows], total

    async def aggregate_filtered(
        self,
        *,
        session_id: Optional[str] = None,
        intent: Optional[str] = None,
        has_error: Optional[bool] = None,
        keyword: Optional[str] = None,
        limit: int = 1000,
    ) -> Dict[str, Any]:
        records, _ = await self.query(
            session_id=session_id,
            intent=intent,
            has_error=has_error,
            keyword=keyword,
            limit=limit,
            offset=0,
        )
        return aggregate_traces(records)

    # ---- FR11 成本归集 ----
    @staticmethod
    def _group_column(group_by: str):
        """分组键 -> SQL 表达式（未知分组回落到 model，避免拼接任意列名）。"""
        table = models.TraceRecordModel
        mapping = {
            "model": table.model,
            "user": table.user_id,
            "tenant": table.tenant_id,
            "intent": table.intent,
        }
        if group_by in mapping:
            return mapping[group_by]
        if group_by == "day":
            return func.date(table.created_at)
        return table.model

    async def cost_breakdown(
        self,
        *,
        group_by: str = "model",
        since: Optional[datetime] = None,
        until: Optional[datetime] = None,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        table = models.TraceRecordModel
        group_col = self._group_column(group_by)
        stmt = select(
            group_col.label("key"),
            func.count(table.id).label("rounds"),
            func.coalesce(func.sum(table.prompt_tokens), 0).label("prompt_tokens"),
            func.coalesce(func.sum(table.completion_tokens), 0).label("completion_tokens"),
            func.coalesce(func.sum(table.total_tokens), 0).label("total_tokens"),
            func.coalesce(func.sum(table.cost), 0).label("cost"),
        )
        if since is not None:
            stmt = stmt.where(table.created_at >= since)
        if until is not None:
            stmt = stmt.where(table.created_at < until)
        stmt = stmt.group_by(group_col).order_by(func.coalesce(func.sum(table.cost), 0).desc()).limit(
            max(limit, 1)
        )
        async with self._sf() as session:
            rows = (await session.execute(stmt)).all()
        return [
            {
                "key": r.key if isinstance(r.key, str) else str(r.key or ""),
                "rounds": int(r.rounds or 0),
                "prompt_tokens": int(r.prompt_tokens or 0),
                "completion_tokens": int(r.completion_tokens or 0),
                "total_tokens": int(r.total_tokens or 0),
                "cost": round(float(r.cost or 0.0), 6),
            }
            for r in rows
        ]


class SqlSpanRepository:
    """OpenTelemetry span 的 MySQL 实现。"""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    @staticmethod
    def _to_data(r: models.TraceSpanModel) -> SpanData:
        return SpanData(
            id=r.id,
            trace_id=r.trace_id,
            span_id=r.span_id,
            parent_span_id=r.parent_span_id,
            session_id=r.session_id,
            round_id=r.round_id,
            name=r.name,
            kind=r.kind,
            start_time=r.start_time,
            end_time=r.end_time,
            duration_ms=r.duration_ms,
            status_code=r.status_code,
            status_message=r.status_message,
            attributes=r.span_attributes or {},
            events=r.events or [],
            service_name=r.service_name,
            created_at=r.created_at,
        )

    async def add_many(self, spans: List[SpanData]) -> int:
        if not spans:
            return 0
        async with self._sf() as session:
            session.add_all(
                [
                    models.TraceSpanModel(
                        trace_id=s.trace_id,
                        span_id=s.span_id,
                        parent_span_id=s.parent_span_id,
                        session_id=s.session_id,
                        round_id=s.round_id,
                        name=s.name,
                        kind=s.kind,
                        start_time=s.start_time,
                        end_time=s.end_time,
                        duration_ms=s.duration_ms,
                        status_code=s.status_code,
                        status_message=s.status_message,
                        span_attributes=s.attributes,
                        events=s.events,
                        service_name=s.service_name,
                    )
                    for s in spans
                ]
            )
            await session.commit()
        return len(spans)

    async def list_by_round(
        self, session_id: str, round_id: str
    ) -> List[SpanData]:
        async with self._sf() as session:
            stmt = (
                select(models.TraceSpanModel)
                .where(
                    models.TraceSpanModel.session_id == session_id,
                    models.TraceSpanModel.round_id == round_id,
                )
                .order_by(models.TraceSpanModel.start_time, models.TraceSpanModel.id)
            )
            rows = (await session.execute(stmt)).scalars().all()
            return [self._to_data(r) for r in rows]

    async def list_by_session(
        self, session_id: str, limit: int = 500
    ) -> List[SpanData]:
        async with self._sf() as session:
            stmt = (
                select(models.TraceSpanModel)
                .where(models.TraceSpanModel.session_id == session_id)
                .order_by(
                    models.TraceSpanModel.start_time.desc(),
                    models.TraceSpanModel.id.desc(),
                )
                .limit(max(limit, 1))
            )
            rows = (await session.execute(stmt)).scalars().all()
            return [self._to_data(r) for r in rows][::-1]

    async def list_recent(self, limit: int = 200) -> List[SpanData]:
        async with self._sf() as session:
            stmt = (
                select(models.TraceSpanModel)
                .order_by(
                    models.TraceSpanModel.id.desc(),
                )
                .limit(max(limit, 1))
            )
            rows = (await session.execute(stmt)).scalars().all()
            return [self._to_data(r) for r in rows]

    async def aggregate(self, limit: int = 2000) -> Dict[str, Any]:
        spans = await self.list_recent(limit)
        return aggregate_spans(spans)


class SqlErrorSampleRepository:
    """错误样本池 MySQL 实现（PRD FR6）。"""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    async def add(self, sample: Dict[str, Any]) -> int:
        async with self._sf() as session:
            row = models.ErrorSampleModel(
                session_id=sample.get("session_id") or "",
                user_id=sample.get("user_id") or "",
                tenant_id=sample.get("tenant_id") or "",
                round_id=sample.get("round_id") or "",
                error_code=sample.get("error_code") or "",
                category=int(sample.get("category") or 0),
                category_label=sample.get("category_label") or "",
                node=sample.get("node") or "",
                message=sample.get("message") or "",
                detail=sample.get("detail") or "",
                retryable=bool(sample.get("retryable", False)),
                recovered=bool(sample.get("recovered", False)),
                fix_hint=sample.get("fix_hint") or "",
                attempts=int(sample.get("attempts") or 1),
                trace_snippet=sample.get("trace_snippet") or "",
            )
            session.add(row)
            await session.commit()
            return int(row.id)

    async def query(
        self,
        *,
        category: Optional[int] = None,
        node: Optional[str] = None,
        recovered: Optional[bool] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> Tuple[List[Dict[str, Any]], int]:
        async with self._sf() as session:
            stmt = select(models.ErrorSampleModel)
            if category is not None:
                stmt = stmt.where(models.ErrorSampleModel.category == category)
            if node:
                stmt = stmt.where(models.ErrorSampleModel.node == node)
            if recovered is not None:
                stmt = stmt.where(models.ErrorSampleModel.recovered == recovered)
            total = (
                await session.execute(select(func.count()).select_from(stmt.subquery()))
            ).scalar() or 0
            rows = (
                await session.execute(
                    stmt.order_by(models.ErrorSampleModel.id.desc()).limit(limit).offset(offset)
                )
            ).scalars().all()
            items = [
                {
                    "id": r.id,
                    "created_at": r.created_at.isoformat() if r.created_at else None,
                    "session_id": r.session_id,
                    "user_id": r.user_id,
                    "tenant_id": r.tenant_id,
                    "round_id": r.round_id,
                    "error_code": r.error_code,
                    "category": r.category,
                    "category_label": r.category_label,
                    "node": r.node,
                    "message": r.message,
                    "detail": r.detail,
                    "retryable": r.retryable,
                    "recovered": r.recovered,
                    "fix_hint": r.fix_hint,
                    "attempts": r.attempts,
                }
                for r in rows
            ]
            return items, int(total)

    async def stats(self) -> Dict[str, Any]:
        async with self._sf() as session:
            rows = (
                await session.execute(
                    select(
                        models.ErrorSampleModel.category,
                        models.ErrorSampleModel.category_label,
                        func.count(),
                    ).group_by(
                        models.ErrorSampleModel.category,
                        models.ErrorSampleModel.category_label,
                    )
                )
            ).all()
            by_category_label: Dict[str, int] = {}
            for (_cat, label, cnt) in rows:
                by_category_label[label or "未知"] = by_category_label.get(label or "未知", 0) + cnt
            total = sum(by_category_label.values())
            recovered_rows = (
                await session.execute(
                    select(func.count()).where(models.ErrorSampleModel.recovered.is_(True))
                )
            ).scalar() or 0
            return {
                "total": total,
                "recovered": int(recovered_rows),
                "recovery_rate": round(recovered_rows / total, 4) if total else 0.0,
                "by_category": by_category_label,
            }
