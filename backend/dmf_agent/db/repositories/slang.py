"""MySQL 仓储实现（SQLAlchemy 2.0 async）。"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from dmf_agent.db import models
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




class SqlSlangRepository:
    """黑话词典 MySQL 实现（三级：行业级 / 公司级 / 用户级）。

    权威写入源：所有写操作先落 MySQL，提交后再由调用方（SlangResolver）同步 Redis。
    每次变更都写一份 `slang_entry_versions` 审计快照。
    """

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    # ---------- 内部工具 ----------
    @staticmethod
    def _to_data(r: models.SlangEntryModel) -> SlangEntryData:
        return SlangEntryData(
            id=r.id,
            scope=r.scope,
            tenant_id=r.tenant_id or "",
            user_id=r.user_id or "",
            term=r.term,
            standard=r.standard or "",
            entry_type=r.entry_type,
            dim_value=r.dim_value or "",
            rewrite_mode=r.rewrite_mode,
            priority=r.priority,
            source=r.source,
            status=r.status,
            version=r.version,
            confidence=float(r.confidence or 0),
            hit_count=r.hit_count or 0,
            remark=r.remark or "",
            created_by=r.created_by or "",
            updated_by=r.updated_by or "",
            created_at=r.created_at,
            updated_at=r.updated_at,
        )

    @classmethod
    def _to_version(cls, r: models.SlangEntryVersionModel) -> SlangVersionData:
        return SlangVersionData(
            id=r.id,
            entry_id=r.entry_id,
            version=r.version,
            change_type=r.change_type,
            before_json=r.before_json,
            after_json=r.after_json,
            operator=r.operator or "",
            created_at=r.created_at,
        )

    async def _audit(
        self,
        session: AsyncSession,
        *,
        entry_id: int,
        version: int,
        change_type: str,
        before: Optional[SlangEntryData],
        after: Optional[SlangEntryData],
        operator: str = "",
    ) -> None:
        session.add(
            models.SlangEntryVersionModel(
                entry_id=entry_id,
                version=version,
                change_type=change_type,
                before_json=before.model_dump(mode="json") if before else None,
                after_json=after.model_dump(mode="json") if after else None,
                operator=operator or "",
            )
        )

    # ---------- 解析链路（只读，一次取齐三层） ----------
    async def list_layers(
        self, tenant_id: str = "", user_id: str = ""
    ) -> Dict[str, List[SlangEntryData]]:
        clauses = [models.SlangEntryModel.scope == SCOPE_INDUSTRY]
        if tenant_id:
            clauses.append(models.SlangEntryModel.scope == SCOPE_TENANT)
        if tenant_id and user_id:
            clauses.append(models.SlangEntryModel.scope == SCOPE_USER)
        stmt = select(models.SlangEntryModel).where(
            models.SlangEntryModel.status == STATUS_PUBLISHED, or_(*clauses)
        )
        async with self._sf() as session:
            rows = (await session.execute(stmt)).scalars().all()
        result: Dict[str, List[SlangEntryData]] = {
            SCOPE_INDUSTRY: [],
            SCOPE_TENANT: [],
            SCOPE_USER: [],
        }
        for r in rows:
            data = self._to_data(r)
            # 归属校验：公司级/用户级必须严格匹配当前身份，避免读到他人词条
            if data.scope == SCOPE_TENANT and data.tenant_id != tenant_id:
                continue
            if data.scope == SCOPE_USER and (
                data.tenant_id != tenant_id or data.user_id != user_id
            ):
                continue
            result.setdefault(data.scope, []).append(data)
        return result

    # ---------- 管理面 ----------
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
        clauses = []
        if scope:
            clauses.append(models.SlangEntryModel.scope == scope)
        if tenant_id is not None:
            clauses.append(models.SlangEntryModel.tenant_id == tenant_id)
        if user_id is not None:
            clauses.append(models.SlangEntryModel.user_id == user_id)
        if entry_type:
            clauses.append(models.SlangEntryModel.entry_type == entry_type)
        if status:
            clauses.append(models.SlangEntryModel.status == status)
        if source:
            clauses.append(models.SlangEntryModel.source == source)
        if keyword:
            like = f"%{keyword}%"
            clauses.append(
                or_(
                    models.SlangEntryModel.term.like(like),
                    models.SlangEntryModel.standard.like(like),
                    models.SlangEntryModel.remark.like(like),
                )
            )
        base = select(models.SlangEntryModel)
        counter = select(func.count()).select_from(models.SlangEntryModel)
        for c in clauses:
            base = base.where(c)
            counter = counter.where(c)
        base = (
            base.order_by(
                models.SlangEntryModel.scope.asc(),
                models.SlangEntryModel.priority.desc(),
                models.SlangEntryModel.id.desc(),
            )
            .limit(max(1, limit))
            .offset(max(0, offset))
        )
        async with self._sf() as session:
            total = int((await session.execute(counter)).scalar() or 0)
            rows = (await session.execute(base)).scalars().all()
        return [self._to_data(r) for r in rows], total

    async def get(self, entry_id: int) -> Optional[SlangEntryData]:
        async with self._sf() as session:
            r = await session.get(models.SlangEntryModel, entry_id)
            return self._to_data(r) if r else None

    async def find(self, entry: SlangEntryData) -> Optional[SlangEntryData]:
        stmt = select(models.SlangEntryModel).where(
            models.SlangEntryModel.scope == entry.scope,
            models.SlangEntryModel.tenant_id == entry.tenant_id,
            models.SlangEntryModel.user_id == entry.user_id,
            models.SlangEntryModel.entry_type == entry.entry_type,
            models.SlangEntryModel.term == entry.term,
        )
        async with self._sf() as session:
            r = (await session.execute(stmt)).scalars().first()
            return self._to_data(r) if r else None

    async def add(self, entry: SlangEntryData) -> SlangEntryData:
        model = models.SlangEntryModel(
            scope=entry.scope,
            tenant_id=entry.tenant_id,
            user_id=entry.user_id,
            term=entry.term,
            standard=entry.standard,
            entry_type=entry.entry_type,
            dim_value=entry.dim_value,
            rewrite_mode=entry.rewrite_mode,
            priority=entry.priority,
            source=entry.source,
            status=entry.status,
            version=1,
            confidence=entry.confidence,
            hit_count=0,
            remark=entry.remark,
            created_by=entry.created_by,
            updated_by=entry.updated_by or entry.created_by,
        )
        async with self._sf() as session:
            session.add(model)
            # 必须先 commit + refresh 再取快照：`created_at/updated_at` 是 server_default，
            # flush 后这两个列仍是"未加载"，直接读会触发隐式 IO ->
            # async 下抛 MissingGreenlet（本项目其它仓储统一用 commit -> refresh 规避）。
            await session.commit()
            await session.refresh(model)
            saved = self._to_data(model)
            await self._audit(
                session,
                entry_id=model.id,
                version=1,
                change_type="create",
                before=None,
                after=saved,
                operator=entry.created_by,
            )
            await session.commit()
            return saved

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
        async with self._sf() as session:
            r = await session.get(models.SlangEntryModel, entry_id)
            if r is None:
                return None
            before = self._to_data(r)
            if term is not None:
                r.term = term
            if standard is not None:
                r.standard = standard
            if entry_type is not None:
                r.entry_type = entry_type
            if dim_value is not None:
                r.dim_value = dim_value
            if rewrite_mode is not None:
                r.rewrite_mode = rewrite_mode
            if priority is not None:
                r.priority = priority
            if remark is not None:
                r.remark = remark
            change_type = "update"
            if status is not None and status != r.status:
                r.status = status
                change_type = "publish" if status == STATUS_PUBLISHED else (
                    "disable" if status == STATUS_DISABLED else "update"
                )
            r.version = (r.version or 1) + 1
            r.updated_by = operator or r.updated_by
            # 同 add()：commit + refresh 后再取快照，避免读 server_default/onupdate 列
            # （updated_at）触发隐式 IO。
            await session.commit()
            await session.refresh(r)
            after = self._to_data(r)
            await self._audit(
                session,
                entry_id=entry_id,
                version=after.version,
                change_type=change_type,
                before=before,
                after=after,
                operator=operator,
            )
            await session.commit()
            return after

    async def delete(self, entry_id: int, operator: str = "") -> bool:
        async with self._sf() as session:
            r = await session.get(models.SlangEntryModel, entry_id)
            if r is None:
                return False
            before = self._to_data(r)
            await session.delete(r)
            await self._audit(
                session,
                entry_id=entry_id,
                version=before.version,
                change_type="delete",
                before=before,
                after=None,
                operator=operator,
            )
            await session.commit()
            return True

    async def count_by_scope(self) -> Dict[str, int]:
        stmt = select(
            models.SlangEntryModel.scope, func.count()
        ).group_by(models.SlangEntryModel.scope)
        async with self._sf() as session:
            rows = (await session.execute(stmt)).all()
        counts = {s: 0 for s in ALL_SCOPES}
        for scope, n in rows:
            counts[str(scope)] = int(n)
        return counts

    async def count(self, status: Optional[str] = None) -> int:
        stmt = select(func.count()).select_from(models.SlangEntryModel)
        if status:
            stmt = stmt.where(models.SlangEntryModel.status == status)
        async with self._sf() as session:
            return int((await session.execute(stmt)).scalar() or 0)

    async def add_version(self, version: SlangVersionData) -> SlangVersionData:
        model = models.SlangEntryVersionModel(
            entry_id=version.entry_id,
            version=version.version,
            change_type=version.change_type,
            before_json=version.before_json,
            after_json=version.after_json,
            operator=version.operator,
        )
        async with self._sf() as session:
            session.add(model)
            await session.commit()
            return self._to_version(model)

    async def list_versions(self, entry_id: int) -> List[SlangVersionData]:
        stmt = (
            select(models.SlangEntryVersionModel)
            .where(models.SlangEntryVersionModel.entry_id == entry_id)
            .order_by(models.SlangEntryVersionModel.version.desc())
        )
        async with self._sf() as session:
            rows = (await session.execute(stmt)).scalars().all()
        return [self._to_version(r) for r in rows]

    async def bump_hit(self, entry_ids: List[int]) -> int:
        ids = [i for i in entry_ids if i]
        if not ids:
            return 0
        stmt = (
            update(models.SlangEntryModel)
            .where(models.SlangEntryModel.id.in_(ids))
            .values(hit_count=models.SlangEntryModel.hit_count + 1)
        )
        async with self._sf() as session:
            await session.execute(stmt)
            await session.commit()
        return len(ids)

    async def replace_scope_entries(
        self, scope: str, tenant_id: str, user_id: str, entries: List[SlangEntryData]
    ) -> int:
        """整体替换某层的**内置种子**（不动手工/导入词条）。"""
        async with self._sf() as session:
            await session.execute(
                delete(models.SlangEntryModel).where(
                    models.SlangEntryModel.scope == scope,
                    models.SlangEntryModel.tenant_id == tenant_id,
                    models.SlangEntryModel.user_id == user_id,
                    models.SlangEntryModel.source == SOURCE_BUILTIN,
                )
            )
            for e in entries:
                session.add(
                    models.SlangEntryModel(
                        scope=scope,
                        tenant_id=tenant_id,
                        user_id=user_id,
                        term=e.term,
                        standard=e.standard,
                        entry_type=e.entry_type,
                        dim_value=e.dim_value,
                        rewrite_mode=e.rewrite_mode,
                        priority=e.priority,
                        source=SOURCE_BUILTIN,
                        status=STATUS_PUBLISHED,
                        version=1,
                        confidence=e.confidence,
                        remark=e.remark,
                        created_by="builtin",
                        updated_by="builtin",
                    )
                )
            await session.commit()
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
        model = models.SlangRewriteEventModel(
            tenant_id=tenant_id,
            user_id=user_id,
            session_id=session_id,
            message_id=message_id,
            query_hash=query_hash,
            query_text=query_text[:512],
            hit_count=hit_count,
            is_rewritten=1 if is_rewritten else 0,
        )
        async with self._sf() as session:
            session.add(model)
            await session.commit()
            await session.refresh(model)
        return model.id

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
        async with self._sf() as session:
            # 定位：优先按 message_id（与状态回显同口径），回退到 query_hash
            row = None
            if message_id:
                stmt = (
                    select(models.SlangRewriteEventModel)
                    .where(models.SlangRewriteEventModel.message_id == message_id)
                    .order_by(models.SlangRewriteEventModel.id.desc())
                    .limit(1)
                )
                row = (await session.execute(stmt)).scalars().first()
            if row is None and query_hash:
                stmt = (
                    select(models.SlangRewriteEventModel)
                    .where(models.SlangRewriteEventModel.query_hash == query_hash)
                    .order_by(models.SlangRewriteEventModel.id.desc())
                    .limit(1)
                )
                row = (await session.execute(stmt)).scalars().first()
            if cancel:
                # 撤销反馈：把事件 feedback 置 NULL（幂等：无对应事件视为已取消）
                if row is not None:
                    row.feedback = None
                    if note:
                        row.note = note[:255] or row.note
                    await session.commit()
                    await session.refresh(row)
                    return row.id
                return 0
            value = 1 if is_correct else -1
            if row is not None:
                row.feedback = value
                row.note = note[:255]
                if session_id:
                    row.session_id = session_id
                if message_id:
                    row.message_id = message_id
                await session.commit()
                await session.refresh(row)
                return row.id
            # 无对应事件（如改写节点未落库）：新建一条仅含反馈的记录
            model = models.SlangRewriteEventModel(
                tenant_id="",
                user_id="",
                session_id=session_id,
                message_id=message_id,
                query_hash=query_hash,
                query_text="",
                hit_count=0,
                is_rewritten=0,
                feedback=value,
                note=note[:255],
            )
            session.add(model)
            await session.commit()
            await session.refresh(model)
            return model.id

    async def get_rewrite_feedback_by_messages(
        self, message_ids: List[str]
    ) -> Dict[str, int]:
        """按 message_id 批量取改写反馈值（1=正确/-1=误改写），供历史消息回显。"""
        if not message_ids:
            return {}
        async with self._sf() as session:
            stmt = select(models.SlangRewriteEventModel).where(
                models.SlangRewriteEventModel.message_id.in_(message_ids)
            )
            rows = (await session.execute(stmt)).scalars().all()
        result: Dict[str, int] = {}
        for r in rows:
            if r.message_id and r.feedback is not None:
                result[r.message_id] = r.feedback
        return result

    async def query_rewrite_events(
        self, since: Optional[datetime] = None, limit: int = 10000
    ) -> List[Dict[str, Any]]:
        stmt = select(models.SlangRewriteEventModel)
        if since is not None:
            stmt = stmt.where(models.SlangRewriteEventModel.created_at >= since)
        stmt = stmt.order_by(models.SlangRewriteEventModel.id.desc()).limit(limit)
        async with self._sf() as session:
            rows = (await session.execute(stmt)).scalars().all()
        return [
            {
                "id": r.id,
                "created_at": r.created_at.isoformat() if r.created_at else None,
                "tenant_id": r.tenant_id,
                "user_id": r.user_id,
                "session_id": r.session_id,
                "message_id": r.message_id,
                "query_hash": r.query_hash,
                "query_text": r.query_text,
                "hit_count": r.hit_count,
                "is_rewritten": bool(r.is_rewritten),
                "feedback": r.feedback,
                "note": r.note,
            }
            for r in rows
        ]

    async def count_rewrite_events(self, since: Optional[datetime] = None) -> int:
        stmt = select(func.count()).select_from(models.SlangRewriteEventModel)
        if since is not None:
            stmt = stmt.where(models.SlangRewriteEventModel.created_at >= since)
        async with self._sf() as session:
            return (await session.execute(stmt)).scalar() or 0
