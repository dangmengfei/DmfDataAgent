"""内存实现（降级 / 测试用）。

MySQL 未启用或连接失败时，由 db.factory 装配这些实现。
指标元数据内存版内置少量示例指标，供无外部依赖时联调走通全链路。
"""

from __future__ import annotations

from datetime import datetime
from uuid import uuid4





def _now() -> datetime:
    return datetime.now()


def _new_id() -> str:
    return uuid4().hex

