"""MySQL 仓储实现（SQLAlchemy 2.0 async）。"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from dmf_agent.db import models
from dmf_agent.db.repositories._common import _new_id
from dmf_agent.schemas.auth import RoleData, TenantData, UserData
from dmf_agent.schemas.permission import (
    DataScopeData,
    DimensionPolicyData,
    MetricGrantData,
)




def _to_tenant_data(m: models.TenantModel) -> TenantData:
    return TenantData(
        id=m.id, code=m.code, name=m.name, status=m.status, created_at=m.created_at
    )


def _to_user_data(m: models.UserModel) -> UserData:
    return UserData(
        id=m.id, username=m.username, display_name=m.display_name or "",
        tenant_id=m.tenant_id, role=m.role, status=m.status,
        created_at=m.created_at, updated_at=m.updated_at, last_login_at=m.last_login_at,
    )


class SqlTenantRepository:
    """租户仓储（MySQL）。"""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    async def add(self, tenant: TenantData) -> TenantData:
        obj = models.TenantModel(
            id=tenant.id or _new_id(),
            code=tenant.code,
            name=tenant.name,
            status=tenant.status or "active",
        )
        async with self._sf() as session:
            session.add(obj)
            await session.commit()
            await session.refresh(obj)
            return _to_tenant_data(obj)

    async def get(self, tenant_id: str) -> Optional[TenantData]:
        async with self._sf() as session:
            obj = await session.get(models.TenantModel, tenant_id)
            return _to_tenant_data(obj) if obj else None

    async def get_by_code(self, code: str) -> Optional[TenantData]:
        async with self._sf() as session:
            stmt = select(models.TenantModel).where(models.TenantModel.code == code)
            obj = (await session.execute(stmt)).scalars().first()
            return _to_tenant_data(obj) if obj else None

    async def list_all(self) -> List[TenantData]:
        async with self._sf() as session:
            stmt = select(models.TenantModel).order_by(models.TenantModel.created_at.asc())
            rows = (await session.execute(stmt)).scalars().all()
            return [_to_tenant_data(r) for r in rows]

    async def update(
        self, tenant_id: str, name: Optional[str] = None, status: Optional[str] = None
    ) -> Optional[TenantData]:
        values: Dict[str, Any] = {}
        if name is not None:
            values["name"] = name
        if status is not None:
            values["status"] = status
        if values:
            async with self._sf() as session:
                await session.execute(
                    update(models.TenantModel)
                    .where(models.TenantModel.id == tenant_id)
                    .values(**values)
                )
                await session.commit()
        return await self.get(tenant_id)

    async def delete(self, tenant_id: str) -> bool:
        async with self._sf() as session:
            obj = await session.get(models.TenantModel, tenant_id)
            if obj is None:
                return False
            await session.delete(obj)
            await session.commit()
            return True


class SqlUserRepository:
    """用户仓储（MySQL；口令以哈希存储）。"""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    async def add(self, user: UserData, password_hash: str) -> UserData:
        obj = models.UserModel(
            id=user.id or _new_id(),
            username=user.username,
            password_hash=password_hash,
            display_name=user.display_name or "",
            tenant_id=user.tenant_id,
            role=user.role or "viewer",
            status=user.status or "active",
        )
        async with self._sf() as session:
            session.add(obj)
            await session.commit()
            await session.refresh(obj)
            user.id = obj.id
            return _to_user_data(obj)

    async def get(self, user_id: str) -> Optional[UserData]:
        async with self._sf() as session:
            obj = await session.get(models.UserModel, user_id)
            return _to_user_data(obj) if obj else None

    async def get_by_username(self, username: str) -> Optional[UserData]:
        async with self._sf() as session:
            stmt = select(models.UserModel).where(models.UserModel.username == username)
            obj = (await session.execute(stmt)).scalars().first()
            return _to_user_data(obj) if obj else None

    async def get_password_hash(self, user_id: str) -> Optional[str]:
        async with self._sf() as session:
            obj = await session.get(models.UserModel, user_id)
            return obj.password_hash if obj else None

    async def list_all(self, tenant_id: Optional[str] = None) -> List[UserData]:
        async with self._sf() as session:
            stmt = select(models.UserModel).order_by(models.UserModel.created_at.asc())
            if tenant_id:
                stmt = stmt.where(models.UserModel.tenant_id == tenant_id)
            rows = (await session.execute(stmt)).scalars().all()
            return [_to_user_data(r) for r in rows]

    async def update(
        self,
        user_id: str,
        display_name: Optional[str] = None,
        tenant_id: Optional[str] = None,
        role: Optional[str] = None,
        status: Optional[str] = None,
    ) -> Optional[UserData]:
        values: Dict[str, Any] = {}
        if display_name is not None:
            values["display_name"] = display_name
        if tenant_id is not None:
            values["tenant_id"] = tenant_id
        if role is not None:
            values["role"] = role
        if status is not None:
            values["status"] = status
        if values:
            async with self._sf() as session:
                await session.execute(
                    update(models.UserModel)
                    .where(models.UserModel.id == user_id)
                    .values(**values)
                )
                await session.commit()
        return await self.get(user_id)

    async def set_password(self, user_id: str, password_hash: str) -> bool:
        async with self._sf() as session:
            obj = await session.get(models.UserModel, user_id)
            if obj is None:
                return False
            obj.password_hash = password_hash
            await session.commit()
            return True

    async def touch_login(self, user_id: str) -> None:
        async with self._sf() as session:
            await session.execute(
                update(models.UserModel)
                .where(models.UserModel.id == user_id)
                .values(last_login_at=func.now())
            )
            await session.commit()

    async def delete(self, user_id: str) -> bool:
        async with self._sf() as session:
            obj = await session.get(models.UserModel, user_id)
            if obj is None:
                return False
            await session.delete(obj)
            await session.commit()
            return True

    async def count(self) -> int:
        async with self._sf() as session:
            stmt = select(func.count()).select_from(models.UserModel)
            return int((await session.execute(stmt)).scalar() or 0)


class SqlRoleRepository:
    """角色仓储（MySQL）；name 为主键（内置三角色 + 自定义角色）。"""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    @staticmethod
    def _to_data(r: models.RoleModel) -> RoleData:
        return RoleData(
            name=r.name,
            label=r.label or "",
            description=r.description or "",
            permissions=list(r.permissions or []),
            status=r.status or "active",
            is_builtin=bool(r.is_builtin),
            created_at=r.created_at,
        )

    async def add(self, role: RoleData) -> RoleData:
        async with self._sf() as session:
            obj = models.RoleModel(
                name=role.name,
                label=role.label,
                description=role.description,
                permissions=list(role.permissions),
                status=role.status or "active",
                is_builtin=role.is_builtin,
            )
            session.add(obj)
            await session.commit()
            await session.refresh(obj)
            return self._to_data(obj)

    async def get(self, name: str) -> Optional[RoleData]:
        async with self._sf() as session:
            obj = await session.get(models.RoleModel, name)
            return self._to_data(obj) if obj else None

    async def list_all(self) -> List[RoleData]:
        async with self._sf() as session:
            rows = (await session.execute(
                select(models.RoleModel).order_by(models.RoleModel.created_at.asc())
            )).scalars().all()
            return [self._to_data(r) for r in rows]

    async def update(
        self,
        name: str,
        *,
        label: Optional[str] = None,
        description: Optional[str] = None,
        permissions: Optional[List[str]] = None,
        status: Optional[str] = None,
    ) -> Optional[RoleData]:
        values: Dict[str, Any] = {}
        if label is not None:
            values["label"] = label
        if description is not None:
            values["description"] = description
        if permissions is not None:
            values["permissions"] = list(permissions)
        if status is not None:
            values["status"] = status
        if values:
            async with self._sf() as session:
                await session.execute(
                    update(models.RoleModel).where(models.RoleModel.name == name).values(**values)
                )
                await session.commit()
        return await self.get(name)

    async def delete(self, name: str) -> bool:
        async with self._sf() as session:
            obj = await session.get(models.RoleModel, name)
            if obj is None:
                return False
            await session.delete(obj)
            await session.commit()
            return True

    async def count(self) -> int:
        async with self._sf() as session:
            return int((await session.execute(select(func.count()).select_from(models.RoleModel))).scalar() or 0)


class SqlMetricGrantRepository:
    """指标授权 MySQL 实现（FR13 enforce 指标白名单）。"""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    async def add(self, grant: MetricGrantData) -> MetricGrantData:
        async with self._sf() as session:
            obj = models.MetricGrantModel(
                tenant_id=grant.tenant_id,
                user_id=grant.user_id,
                role=grant.role,
                metric_key=grant.metric_key,
                granted_by=grant.granted_by,
            )
            session.add(obj)
            await session.commit()
            await session.refresh(obj)
            return MetricGrantData.from_orm_row(obj)

    async def list_for(self, *, tenant_id: str, user_id: str, role: str) -> List[MetricGrantData]:
        async with self._sf() as session:
            stmt = (
                select(models.MetricGrantModel)
                .where(
                    or_(
                        models.MetricGrantModel.tenant_id == tenant_id,
                        models.MetricGrantModel.tenant_id == "",
                    ),
                    or_(
                        and_(models.MetricGrantModel.user_id == user_id, user_id != ""),
                        and_(models.MetricGrantModel.role == role, role != ""),
                        and_(models.MetricGrantModel.user_id == "", models.MetricGrantModel.role == ""),
                    ),
                )
                .order_by(models.MetricGrantModel.id)
            )
            rows = (await session.execute(stmt)).scalars().all()
            return [MetricGrantData.from_orm_row(r) for r in rows]

    async def list_all(self, *, tenant_id: str = "", limit: int = 500) -> List[MetricGrantData]:
        async with self._sf() as session:
            stmt = select(models.MetricGrantModel)
            if tenant_id:
                stmt = stmt.where(models.MetricGrantModel.tenant_id == tenant_id)
            stmt = stmt.order_by(models.MetricGrantModel.id).limit(max(limit, 1))
            rows = (await session.execute(stmt)).scalars().all()
            return [MetricGrantData.from_orm_row(r) for r in rows]

    async def delete(self, *, tenant_id: str, user_id: str, role: str, metric_key: str) -> bool:
        async with self._sf() as session:
            result = await session.execute(
                delete(models.MetricGrantModel).where(
                    models.MetricGrantModel.tenant_id == tenant_id,
                    models.MetricGrantModel.user_id == user_id,
                    models.MetricGrantModel.role == role,
                    models.MetricGrantModel.metric_key == metric_key,
                )
            )
            await session.commit()
            return bool(result.rowcount)

    async def count(self) -> int:
        async with self._sf() as session:
            return int(
                (await session.execute(select(func.count()).select_from(models.MetricGrantModel))).scalar() or 0
            )


class SqlDataScopeRepository:
    """行权限 MySQL 实现（FR13 enforce 行级过滤下推）。"""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    async def add(self, scope: DataScopeData) -> DataScopeData:
        async with self._sf() as session:
            obj = models.DataScopeModel(
                tenant_id=scope.tenant_id,
                user_id=scope.user_id,
                role=scope.role,
                dimension=scope.dimension,
                allowed_values=list(scope.allowed_values or []),
                granted_by=scope.granted_by,
            )
            session.add(obj)
            await session.commit()
            await session.refresh(obj)
            return DataScopeData.from_orm_row(obj)

    async def list_for(self, *, tenant_id: str, user_id: str, role: str) -> List[DataScopeData]:
        async with self._sf() as session:
            stmt = (
                select(models.DataScopeModel)
                .where(
                    or_(
                        models.DataScopeModel.tenant_id == tenant_id,
                        models.DataScopeModel.tenant_id == "",
                    ),
                    or_(
                        and_(models.DataScopeModel.user_id == user_id, user_id != ""),
                        and_(models.DataScopeModel.role == role, role != ""),
                        and_(models.DataScopeModel.user_id == "", models.DataScopeModel.role == ""),
                    ),
                )
                .order_by(models.DataScopeModel.id)
            )
            rows = (await session.execute(stmt)).scalars().all()
            return [DataScopeData.from_orm_row(r) for r in rows]

    async def list_all(self, *, tenant_id: str = "", limit: int = 500) -> List[DataScopeData]:
        async with self._sf() as session:
            stmt = select(models.DataScopeModel)
            if tenant_id:
                stmt = stmt.where(models.DataScopeModel.tenant_id == tenant_id)
            stmt = stmt.order_by(models.DataScopeModel.id).limit(max(limit, 1))
            rows = (await session.execute(stmt)).scalars().all()
            return [DataScopeData.from_orm_row(r) for r in rows]

    async def delete(self, *, tenant_id: str, user_id: str, role: str, dimension: str) -> bool:
        async with self._sf() as session:
            result = await session.execute(
                delete(models.DataScopeModel).where(
                    models.DataScopeModel.tenant_id == tenant_id,
                    models.DataScopeModel.user_id == user_id,
                    models.DataScopeModel.role == role,
                    models.DataScopeModel.dimension == dimension,
                )
            )
            await session.commit()
            return bool(result.rowcount)

    async def count(self) -> int:
        async with self._sf() as session:
            return int(
                (await session.execute(select(func.count()).select_from(models.DataScopeModel))).scalar() or 0
            )


class SqlDimensionPolicyRepository:
    """列/维度 deny 策略 MySQL 实现（FR13 enforce 列级硬剔除）。"""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    async def add(self, policy: DimensionPolicyData) -> DimensionPolicyData:
        async with self._sf() as session:
            obj = models.DimensionPolicyModel(
                tenant_id=policy.tenant_id,
                user_id=policy.user_id,
                role=policy.role,
                dimension=policy.dimension,
                denied=policy.denied,
                granted_by=policy.granted_by,
            )
            session.add(obj)
            await session.commit()
            await session.refresh(obj)
            return DimensionPolicyData.from_orm_row(obj)

    async def list_for(self, *, tenant_id: str, user_id: str, role: str) -> List[DimensionPolicyData]:
        async with self._sf() as session:
            stmt = (
                select(models.DimensionPolicyModel)
                .where(
                    or_(
                        models.DimensionPolicyModel.tenant_id == tenant_id,
                        models.DimensionPolicyModel.tenant_id == "",
                    ),
                    or_(
                        and_(models.DimensionPolicyModel.user_id == user_id, user_id != ""),
                        and_(models.DimensionPolicyModel.role == role, role != ""),
                        and_(models.DimensionPolicyModel.user_id == "", models.DimensionPolicyModel.role == ""),
                    ),
                )
                .order_by(models.DimensionPolicyModel.id)
            )
            rows = (await session.execute(stmt)).scalars().all()
            return [DimensionPolicyData.from_orm_row(r) for r in rows]

    async def list_all(self, *, tenant_id: str = "", limit: int = 500) -> List[DimensionPolicyData]:
        async with self._sf() as session:
            stmt = select(models.DimensionPolicyModel)
            if tenant_id:
                stmt = stmt.where(models.DimensionPolicyModel.tenant_id == tenant_id)
            stmt = stmt.order_by(models.DimensionPolicyModel.id).limit(max(limit, 1))
            rows = (await session.execute(stmt)).scalars().all()
            return [DimensionPolicyData.from_orm_row(r) for r in rows]

    async def delete(self, *, tenant_id: str, user_id: str, role: str, dimension: str) -> bool:
        async with self._sf() as session:
            result = await session.execute(
                delete(models.DimensionPolicyModel).where(
                    models.DimensionPolicyModel.tenant_id == tenant_id,
                    models.DimensionPolicyModel.user_id == user_id,
                    models.DimensionPolicyModel.role == role,
                    models.DimensionPolicyModel.dimension == dimension,
                )
            )
            await session.commit()
            return bool(result.rowcount)

    async def count(self) -> int:
        async with self._sf() as session:
            return int(
                (await session.execute(select(func.count()).select_from(models.DimensionPolicyModel))).scalar() or 0
            )


class SqlAuditLogRepository:
    """合规审计日志 MySQL 实现（PRD FR13）。"""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    async def add(self, event: Dict[str, Any]) -> int:
        async with self._sf() as session:
            row = models.AuditLogModel(
                event_type=event.get("event_type") or "unknown",
                level=event.get("level") or "info",
                session_id=event.get("session_id") or "",
                user_id=event.get("user_id") or "",
                tenant_id=event.get("tenant_id") or "",
                round_id=event.get("round_id") or "",
                summary=event.get("summary") or "",
                detail_json=event.get("detail_json") or event.get("details") or {},
                client_info=event.get("client_info") or "",
            )
            session.add(row)
            await session.commit()
            return int(row.id)

    async def query(
        self,
        *,
        event_type: Optional[str] = None,
        level: Optional[str] = None,
        session_id: Optional[str] = None,
        user_id: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> Tuple[List[Dict[str, Any]], int]:
        async with self._sf() as session:
            stmt = select(models.AuditLogModel)
            if event_type:
                stmt = stmt.where(models.AuditLogModel.event_type == event_type)
            if level:
                stmt = stmt.where(models.AuditLogModel.level == level)
            if session_id:
                stmt = stmt.where(models.AuditLogModel.session_id == session_id)
            if user_id:
                stmt = stmt.where(models.AuditLogModel.user_id == user_id)
            total = (
                await session.execute(select(func.count()).select_from(stmt.subquery()))
            ).scalar() or 0
            rows = (
                await session.execute(
                    stmt.order_by(models.AuditLogModel.id.desc()).limit(limit).offset(offset)
                )
            ).scalars().all()
            items = [
                {
                    "id": r.id,
                    "created_at": r.created_at.isoformat() if r.created_at else None,
                    "event_type": r.event_type,
                    "level": r.level,
                    "session_id": r.session_id,
                    "user_id": r.user_id,
                    "tenant_id": r.tenant_id,
                    "round_id": r.round_id,
                    "summary": r.summary,
                    "detail_json": r.detail_json,
                }
                for r in rows
            ]
            return items, int(total)

    async def stats(self) -> Dict[str, Any]:
        async with self._sf() as session:
            by_type = dict(
                (
                    await session.execute(
                        select(models.AuditLogModel.event_type, func.count())
                        .group_by(models.AuditLogModel.event_type)
                    )
                ).all()
            )
            by_level = dict(
                (
                    await session.execute(
                        select(models.AuditLogModel.level, func.count())
                        .group_by(models.AuditLogModel.level)
                    )
                ).all()
            )
            return {"by_type": by_type, "by_level": by_level}
