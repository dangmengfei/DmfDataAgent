"""仓储层协议（接口）。

上层（Agent 节点 / 服务层）只依赖这些 Protocol，
具体实现有 SQL（MySQL）与内存两种，由 db.factory 按配置装配，
保证 MySQL 不可用时框架仍可运行（降级模式）。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Protocol

from dmf_agent.schemas.auth import RoleData, TenantData, UserData
from dmf_agent.schemas.permission import (
    DataScopeData,
    DimensionPolicyData,
    MetricGrantData,
)




class TenantRepository(Protocol):
    """租户仓储（多租户隔离最上层）。"""

    async def add(self, tenant: TenantData) -> TenantData: ...

    async def get(self, tenant_id: str) -> Optional[TenantData]: ...

    async def get_by_code(self, code: str) -> Optional[TenantData]: ...

    async def list_all(self) -> List[TenantData]: ...

    async def update(
        self, tenant_id: str, name: Optional[str] = None, status: Optional[str] = None
    ) -> Optional[TenantData]: ...

    async def delete(self, tenant_id: str) -> bool: ...


class UserRepository(Protocol):
    """用户仓储（登录主体；哈希口令，不存明文）。"""

    async def add(self, user: UserData, password_hash: str) -> UserData: ...

    async def get(self, user_id: str) -> Optional[UserData]: ...

    async def get_by_username(self, username: str) -> Optional[UserData]: ...

    async def get_password_hash(self, user_id: str) -> Optional[str]: ...

    async def list_all(self, tenant_id: Optional[str] = None) -> List[UserData]: ...

    async def update(
        self,
        user_id: str,
        display_name: Optional[str] = None,
        tenant_id: Optional[str] = None,
        role: Optional[str] = None,
        status: Optional[str] = None,
    ) -> Optional[UserData]: ...

    async def set_password(self, user_id: str, password_hash: str) -> bool: ...

    async def touch_login(self, user_id: str) -> None: ...

    async def delete(self, user_id: str) -> bool: ...

    async def count(self) -> int: ...


class RoleRepository(Protocol):
    """角色仓储（RBAC 角色与权限点；内置三角色由种子导入）。"""

    async def add(self, role: RoleData) -> RoleData: ...

    async def get(self, name: str) -> Optional[RoleData]: ...

    async def list_all(self) -> List[RoleData]: ...

    async def update(
        self,
        name: str,
        *,
        label: Optional[str] = None,
        description: Optional[str] = None,
        permissions: Optional[List[str]] = None,
        status: Optional[str] = None,
    ) -> Optional[RoleData]: ...

    async def delete(self, name: str) -> bool: ...

    async def count(self) -> int: ...


class MetricGrantRepository(Protocol):
    """指标授权仓储（PRD FR13 P5/P6 enforce 指标白名单）。

    匹配规则（list_for）：主体命中的授权 = user_id 级（grant.user_id==user_id）
    或 role 级（grant.role==role）或全租户默认（user_id='' 且 role=''）的并集。
    """

    async def add(self, grant: MetricGrantData) -> MetricGrantData: ...

    async def list_for(
        self, *, tenant_id: str, user_id: str, role: str
    ) -> List[MetricGrantData]:
        """返回适用于该主体的全部指标授权。"""
        ...

    async def list_all(
        self, *, tenant_id: str = "", limit: int = 500
    ) -> List[MetricGrantData]: ...

    async def delete(
        self, *, tenant_id: str, user_id: str, role: str, metric_key: str
    ) -> bool:
        """撤销一条授权（按主体 + metric_key 精确匹配；user_id/role 都为空则删全租户默认）。"""
        ...

    async def count(self) -> int: ...


class DataScopeRepository(Protocol):
    """行权限仓储（PRD FR13 P6 enforce 行级过滤下推）。"""

    async def add(self, scope: DataScopeData) -> DataScopeData: ...

    async def list_for(
        self, *, tenant_id: str, user_id: str, role: str
    ) -> List[DataScopeData]: ...

    async def list_all(
        self, *, tenant_id: str = "", limit: int = 500
    ) -> List[DataScopeData]: ...

    async def delete(
        self, *, tenant_id: str, user_id: str, role: str, dimension: str
    ) -> bool: ...

    async def count(self) -> int: ...


class DimensionPolicyRepository(Protocol):
    """列/维度 deny 策略仓储（PRD FR13 P6 enforce 列级硬剔除）。"""

    async def add(self, policy: DimensionPolicyData) -> DimensionPolicyData: ...

    async def list_for(
        self, *, tenant_id: str, user_id: str, role: str
    ) -> List[DimensionPolicyData]: ...

    async def list_all(
        self, *, tenant_id: str = "", limit: int = 500
    ) -> List[DimensionPolicyData]: ...

    async def delete(
        self, *, tenant_id: str, user_id: str, role: str, dimension: str
    ) -> bool: ...

    async def count(self) -> int: ...


class AuditLogRepository(Protocol):
    """合规审计日志仓储（PRD FR13：全链路审计）。"""

    async def add(self, event: Dict[str, Any]) -> int:
        """写入一条审计事件，返回事件 id。"""
        ...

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
        """审计日志列表 + 总数。"""
        ...

    async def stats(self) -> Dict[str, Any]:
        """按 event_type / level 统计。"""
        ...
