"""仓储层协议（接口）。

上层（Agent 节点 / 服务层）只依赖这些 Protocol，
具体实现有 SQL（MySQL）与内存两种，由 db.factory 按配置装配，
保证 MySQL 不可用时框架仍可运行（降级模式）。
"""

from __future__ import annotations

from typing import List, Optional, Protocol

from dmf_agent.schemas.session import (
    ConversationStateData,
    MessageData,
    SessionData,
)




class SessionRepository(Protocol):
    async def create(
        self, user_id: str, title: Optional[str] = None, tenant_id: str = ""
    ) -> SessionData: ...

    async def get(self, session_id: str) -> Optional[SessionData]: ...

    async def list_by_user(self, user_id: str) -> List[SessionData]: ...

    async def list_by_tenant(self, tenant_id: str) -> List[SessionData]:
        """租户内会话列表（多租户隔离：跨租户不可见）。"""
        ...

    async def list_all(self, limit: int = 500) -> List[SessionData]:
        """全部会话（按更新时间倒序，上限 limit）。

        **管理面专用**（记忆管理页用 id→title 映射补会话标题，避免逐条查的 N+1）；
        业务链路一律走 list_by_user / list_by_tenant 以保证租户隔离。
        """
        ...

    async def rename(self, session_id: str, title: str) -> Optional[SessionData]: ...

    async def delete(self, session_id: str) -> bool: ...


class MessageRepository(Protocol):
    async def add(self, message: MessageData) -> MessageData: ...

    async def list_by_session(self, session_id: str) -> List[MessageData]: ...

    async def delete_by_session(self, session_id: str) -> int: ...

    async def delete_after(
        self, session_id: str, message_id: str, *, inclusive: bool = True
    ) -> int:
        """删除该会话中 ``message_id`` 及其之后（``inclusive=False`` 则不含自身）的全部消息，返回删除条数。

        供「编辑重发 → 替换该轮」使用：把被改写的那条用户消息（及其后续轮次）整段裁掉，
        再以新内容重发，避免追加式编辑把旧问答永久留在上下文里。排序口径与
        ``list_by_session`` 一致（created_at, id），保证删的是"同一段"。
        """
        ...

    async def get(self, message_id: str) -> Optional[MessageData]: ...


class ConversationStateRepository(Protocol):
    """结构化对话状态仓储（P0-6 多轮对话状态管理）。

    每会话一行（session_id 主键），保存最近一轮已解析实体与状态机状态；
    下一轮由 ChatService 读取注入 `context_entities`。
    """

    async def get(self, session_id: str) -> Optional["ConversationStateData"]: ...

    async def upsert(self, state: "ConversationStateData") -> "ConversationStateData": ...

    async def delete(self, session_id: str) -> bool: ...

    async def list_recent(
        self, limit: int = 100, tenant_id: Optional[str] = None
    ) -> List["ConversationStateData"]:
        """最近更新的状态列表（管理面浏览；tenant_id 非 None 时按租户过滤）。"""
        ...
