"""内存实现（降级 / 测试用）。

MySQL 未启用或连接失败时，由 db.factory 装配这些实现。
指标元数据内存版内置少量示例指标，供无外部依赖时联调走通全链路。
"""

from __future__ import annotations

import asyncio
from typing import Dict, List, Optional

from dmf_agent.db.memory._common import _now, _new_id
from dmf_agent.schemas.session import (
    ConversationStateData,
    MessageData,
    SessionData,
)




class InMemorySessionRepository:
    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._sessions: Dict[str, SessionData] = {}

    async def create(
        self, user_id: str, title: Optional[str] = None, tenant_id: str = ""
    ) -> SessionData:
        async with self._lock:
            session = SessionData(
                id=_new_id(), user_id=user_id, tenant_id=tenant_id, title=title or "新会话",
                created_at=_now(), updated_at=_now(),
            )
            self._sessions[session.id] = session
            return session

    async def get(self, session_id: str) -> Optional[SessionData]:
        return self._sessions.get(session_id)

    async def list_by_user(self, user_id: str) -> List[SessionData]:
        items = [s for s in self._sessions.values() if s.user_id == user_id]
        items.sort(key=lambda s: s.created_at, reverse=True)
        return items

    async def list_by_tenant(self, tenant_id: str) -> List[SessionData]:
        items = [s for s in self._sessions.values() if s.tenant_id == tenant_id]
        items.sort(key=lambda s: s.created_at, reverse=True)
        return items

    async def list_all(self, limit: int = 500) -> List[SessionData]:
        """全部会话（管理面用：记忆管理页补 id→title 映射）。"""
        items = sorted(
            self._sessions.values(),
            key=lambda s: s.updated_at or s.created_at or _now(),
            reverse=True,
        )
        return items[: max(limit, 1)]

    async def rename(self, session_id: str, title: str) -> Optional[SessionData]:
        session = self._sessions.get(session_id)
        if session is None:
            return None
        session.title = title
        session.updated_at = _now()
        return session

    async def delete(self, session_id: str) -> bool:
        return self._sessions.pop(session_id, None) is not None


class InMemoryMessageRepository:
    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._messages: List[MessageData] = []

    async def add(self, message: MessageData) -> MessageData:
        async with self._lock:
            if not message.id:
                message.id = _new_id()
            if message.created_at is None:
                message.created_at = _now()
            self._messages.append(message)
            return message

    async def list_by_session(self, session_id: str) -> List[MessageData]:
        items = [m for m in self._messages if m.session_id == session_id]
        items.sort(key=lambda m: (m.created_at or _now(),))
        return items

    async def delete_by_session(self, session_id: str) -> int:
        async with self._lock:
            remain = [m for m in self._messages if m.session_id != session_id]
            removed = len(self._messages) - len(remain)
            self._messages = remain
            return removed

    async def delete_after(
        self, session_id: str, message_id: str, *, inclusive: bool = True
    ) -> int:
        """删除该会话中 `message_id` 及其之后的全部消息（编辑重发的「替换该轮」）。"""
        async with self._lock:
            items = [m for m in self._messages if m.session_id == session_id]
            # 排序口径必须与 list_by_session 完全一致 —— 否则"界面上看到的顺序"与
            # "被裁掉的区间"可能错位（见本类 list_by_session 的实现）。
            items.sort(key=lambda m: (m.created_at or _now(),))
            ids = [m.id for m in items]
            if message_id not in ids:
                return 0
            cut = ids.index(message_id) if inclusive else ids.index(message_id) + 1
            victims = set(ids[cut:])
            if not victims:
                return 0
            before = len(self._messages)
            self._messages = [m for m in self._messages if m.id not in victims]
            return before - len(self._messages)

    async def get(self, message_id: str) -> Optional[MessageData]:
        for m in self._messages:
            if m.id == message_id:
                return m
        return None


class InMemoryConversationStateRepository:
    """结构化对话状态内存仓储（P0-6 多轮对话状态管理）。"""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._states: Dict[str, ConversationStateData] = {}

    async def get(self, session_id: str) -> Optional[ConversationStateData]:
        return self._states.get(session_id)

    async def upsert(self, state: ConversationStateData) -> ConversationStateData:
        async with self._lock:
            state.updated_at = _now()
            self._states[state.session_id] = state
            return state

    async def delete(self, session_id: str) -> bool:
        async with self._lock:
            return self._states.pop(session_id, None) is not None

    async def list_recent(
        self, limit: int = 100, tenant_id: Optional[str] = None
    ) -> List[ConversationStateData]:
        items = [
            s for s in self._states.values()
            if tenant_id is None or s.tenant_id == tenant_id
        ]
        items.sort(key=lambda s: s.updated_at or _now(), reverse=True)
        return items[: max(limit, 1)]
