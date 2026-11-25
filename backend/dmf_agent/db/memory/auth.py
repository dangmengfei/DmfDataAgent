"""内存实现（降级 / 测试用）。

MySQL 未启用或连接失败时，由 db.factory 装配这些实现。
指标元数据内存版内置少量示例指标，供无外部依赖时联调走通全链路。
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any, Dict, List, Optional

from dmf_agent.db.memory._common import _now, _new_id
from dmf_agent.schemas.auth import RoleData, TenantData, UserData
from dmf_agent.schemas.permission import (
    DataScopeData,
    DimensionPolicyData,
    MetricGrantData,
)




class _GrantScopeMixin:
    """授权匹配公共逻辑：user_id 级 / role 级 / 全租户默认 三选一命中。"""

    @staticmethod
    def _match_scope(row, tenant_id: str, user_id: str, role: str) -> bool:
        if row.tenant_id and row.tenant_id != tenant_id:
            return False
        return (
            (row.user_id and row.user_id == user_id)
            or (row.role and row.role == role)
            or (not row.user_id and not row.role)
        )


class InMemoryTenantRepository:
    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._tenants: Dict[str, TenantData] = {}

    async def add(self, tenant: TenantData) -> TenantData:
        async with self._lock:
            if not tenant.id:
                tenant.id = _new_id()
            tenant.created_at = tenant.created_at or _now()
            self._tenants[tenant.id] = tenant
            return tenant

    async def get(self, tenant_id: str) -> Optional[TenantData]:
        return self._tenants.get(tenant_id)

    async def get_by_code(self, code: str) -> Optional[TenantData]:
        for t in self._tenants.values():
            if t.code == code:
                return t
        return None

    async def list_all(self) -> List[TenantData]:
        return sorted(self._tenants.values(), key=lambda t: t.created_at)

    async def update(
        self, tenant_id: str, name: Optional[str] = None, status: Optional[str] = None
    ) -> Optional[TenantData]:
        tenant = self._tenants.get(tenant_id)
        if tenant is None:
            return None
        if name is not None:
            tenant.name = name
        if status is not None:
            tenant.status = status
        return tenant

    async def delete(self, tenant_id: str) -> bool:
        return self._tenants.pop(tenant_id, None) is not None


class InMemoryUserRepository:
    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._users: Dict[str, UserData] = {}
        self._hashes: Dict[str, str] = {}
    async def add(self, user: UserData, password_hash: str) -> UserData:
        async with self._lock:
            if not user.id:
                user.id = _new_id()
            user.created_at = user.created_at or _now()
            user.updated_at = user.updated_at or _now()
            self._users[user.id] = user
            self._hashes[user.id] = password_hash
            return user

    async def get(self, user_id: str) -> Optional[UserData]:
        return self._users.get(user_id)

    async def get_by_username(self, username: str) -> Optional[UserData]:
        for u in self._users.values():
            if u.username == username:
                return u
        return None

    async def get_password_hash(self, user_id: str) -> Optional[str]:
        return self._hashes.get(user_id)

    async def list_all(self, tenant_id: Optional[str] = None) -> List[UserData]:
        items = list(self._users.values())
        if tenant_id:
            items = [u for u in items if u.tenant_id == tenant_id]
        return sorted(items, key=lambda u: u.created_at or _now())

    async def update(
        self,
        user_id: str,
        display_name: Optional[str] = None,
        tenant_id: Optional[str] = None,
        role: Optional[str] = None,
        status: Optional[str] = None,
    ) -> Optional[UserData]:
        user = self._users.get(user_id)
        if user is None:
            return None
        if display_name is not None:
            user.display_name = display_name
        if tenant_id is not None:
            user.tenant_id = tenant_id
        if role is not None:
            user.role = role
        if status is not None:
            user.status = status
        user.updated_at = _now()
        return user

    async def set_password(self, user_id: str, password_hash: str) -> bool:
        if user_id not in self._users:
            return False
        self._hashes[user_id] = password_hash
        return True

    async def touch_login(self, user_id: str) -> None:
        user = self._users.get(user_id)
        if user is not None:
            user.last_login_at = _now()

    async def delete(self, user_id: str) -> bool:
        self._hashes.pop(user_id, None)
        return self._users.pop(user_id, None) is not None

    async def count(self) -> int:
        return len(self._users)


class InMemoryRoleRepository:
    """角色仓储内存实现（降级 / 测试用）。"""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._roles: Dict[str, RoleData] = {}

    async def add(self, role: RoleData) -> RoleData:
        async with self._lock:
            role.created_at = role.created_at or _now()
            self._roles[role.name] = role
            return role

    async def get(self, name: str) -> Optional[RoleData]:
        return self._roles.get(name)

    async def list_all(self) -> List[RoleData]:
        return sorted(self._roles.values(), key=lambda r: r.created_at or _now())

    async def update(
        self,
        name: str,
        *,
        label: Optional[str] = None,
        description: Optional[str] = None,
        permissions: Optional[List[str]] = None,
        status: Optional[str] = None,
    ) -> Optional[RoleData]:
        role = self._roles.get(name)
        if role is None:
            return None
        if label is not None:
            role.label = label
        if description is not None:
            role.description = description
        if permissions is not None:
            role.permissions = list(permissions)
        if status is not None:
            role.status = status
        return role

    async def delete(self, name: str) -> bool:
        return self._roles.pop(name, None) is not None

    async def count(self) -> int:
        return len(self._roles)


class InMemoryMetricGrantRepository(_GrantScopeMixin):
    """指标授权内存实现（FR13 enforce 指标白名单）。"""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._items: List[MetricGrantData] = []
        self._seq = 0

    async def add(self, grant: MetricGrantData) -> MetricGrantData:
        async with self._lock:
            self._seq += 1
            obj = MetricGrantData(
                id=self._seq,
                tenant_id=grant.tenant_id,
                user_id=grant.user_id,
                role=grant.role,
                metric_key=grant.metric_key,
                granted_by=grant.granted_by,
                created_at=_now(),
            )
            self._items.append(obj)
            return obj

    async def list_for(self, *, tenant_id: str, user_id: str, role: str) -> List[MetricGrantData]:
        return [g for g in self._items if self._match_scope(g, tenant_id, user_id, role)]

    async def list_all(self, *, tenant_id: str = "", limit: int = 500) -> List[MetricGrantData]:
        rows = [g for g in self._items if not tenant_id or g.tenant_id == tenant_id]
        return rows[:limit]

    async def delete(self, *, tenant_id: str, user_id: str, role: str, metric_key: str) -> bool:
        for idx, g in enumerate(self._items):
            if (
                (g.tenant_id or "") == (tenant_id or "")
                and (g.user_id or "") == (user_id or "")
                and (g.role or "") == (role or "")
                and g.metric_key == metric_key
            ):
                self._items.pop(idx)
                return True
        return False

    async def count(self) -> int:
        return len(self._items)


class InMemoryDataScopeRepository(_GrantScopeMixin):
    """行权限内存实现（FR13 enforce 行级过滤下推）。"""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._items: List[DataScopeData] = []
        self._seq = 0

    async def add(self, scope: DataScopeData) -> DataScopeData:
        async with self._lock:
            self._seq += 1
            obj = DataScopeData(
                id=self._seq,
                tenant_id=scope.tenant_id,
                user_id=scope.user_id,
                role=scope.role,
                dimension=scope.dimension,
                allowed_values=list(scope.allowed_values or []),
                granted_by=scope.granted_by,
                created_at=_now(),
            )
            self._items.append(obj)
            return obj

    async def list_for(self, *, tenant_id: str, user_id: str, role: str) -> List[DataScopeData]:
        return [s for s in self._items if self._match_scope(s, tenant_id, user_id, role)]

    async def list_all(self, *, tenant_id: str = "", limit: int = 500) -> List[DataScopeData]:
        rows = [s for s in self._items if not tenant_id or s.tenant_id == tenant_id]
        return rows[:limit]

    async def delete(self, *, tenant_id: str, user_id: str, role: str, dimension: str) -> bool:
        for idx, s in enumerate(self._items):
            if (
                (s.tenant_id or "") == (tenant_id or "")
                and (s.user_id or "") == (user_id or "")
                and (s.role or "") == (role or "")
                and s.dimension == dimension
            ):
                self._items.pop(idx)
                return True
        return False

    async def count(self) -> int:
        return len(self._items)


class InMemoryDimensionPolicyRepository(_GrantScopeMixin):
    """列/维度 deny 策略内存实现（FR13 enforce 列级硬剔除）。"""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._items: List[DimensionPolicyData] = []
        self._seq = 0

    async def add(self, policy: DimensionPolicyData) -> DimensionPolicyData:
        async with self._lock:
            self._seq += 1
            obj = DimensionPolicyData(
                id=self._seq,
                tenant_id=policy.tenant_id,
                user_id=policy.user_id,
                role=policy.role,
                dimension=policy.dimension,
                denied=policy.denied,
                granted_by=policy.granted_by,
                created_at=_now(),
            )
            self._items.append(obj)
            return obj

    async def list_for(self, *, tenant_id: str, user_id: str, role: str) -> List[DimensionPolicyData]:
        return [p for p in self._items if self._match_scope(p, tenant_id, user_id, role)]

    async def list_all(self, *, tenant_id: str = "", limit: int = 500) -> List[DimensionPolicyData]:
        rows = [p for p in self._items if not tenant_id or p.tenant_id == tenant_id]
        return rows[:limit]

    async def delete(self, *, tenant_id: str, user_id: str, role: str, dimension: str) -> bool:
        for idx, p in enumerate(self._items):
            if (
                (p.tenant_id or "") == (tenant_id or "")
                and (p.user_id or "") == (user_id or "")
                and (p.role or "") == (role or "")
                and p.dimension == dimension
            ):
                self._items.pop(idx)
                return True
        return False

    async def count(self) -> int:
        return len(self._items)


class InMemoryAuditLogRepository:
    """合规审计日志内存实现。"""

    def __init__(self) -> None:
        self._logs: List[Dict[str, Any]] = []
        self._next_id = 1

    async def add(self, event: Dict[str, Any]) -> int:
        row = dict(event)
        row["id"] = self._next_id
        self._next_id += 1
        row.setdefault("event_type", "unknown")
        row.setdefault("level", "info")
        row.setdefault("session_id", "")
        row.setdefault("user_id", "")
        row.setdefault("tenant_id", "")
        row.setdefault("round_id", "")
        row.setdefault("summary", "")
        row.setdefault("detail_json", event.get("details") or {})
        row.setdefault("client_info", "")
        row["created_at"] = datetime.now().isoformat()
        self._logs.append(row)
        return int(row["id"])

    async def query(
        self,
        *,
        event_type: Optional[str] = None,
        level: Optional[str] = None,
        session_id: Optional[str] = None,
        user_id: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[List[Dict[str, Any]], int]:
        rows = [
            r
            for r in self._logs
            if (not event_type or r.get("event_type") == event_type)
            and (not level or r.get("level") == level)
            and (not session_id or r.get("session_id") == session_id)
            and (not user_id or r.get("user_id") == user_id)
        ]
        total = len(rows)
        return rows[offset : offset + limit], total

    async def stats(self) -> Dict[str, Any]:
        by_type: Dict[str, int] = {}
        by_level: Dict[str, int] = {}
        for r in self._logs:
            t = r.get("event_type") or "unknown"
            by_type[t] = by_type.get(t, 0) + 1
            lv = r.get("level") or "info"
            by_level[lv] = by_level.get(lv, 0) + 1
        return {"by_type": by_type, "by_level": by_level}
