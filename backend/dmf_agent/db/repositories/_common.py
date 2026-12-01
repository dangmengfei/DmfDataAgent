"""MySQL 仓储实现（SQLAlchemy 2.0 async）。"""

from __future__ import annotations

from uuid import uuid4






def _new_id() -> str:
    return uuid4().hex

