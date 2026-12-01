"""内存实现（降级 / 测试用）。

MySQL 未启用或连接失败时，由 db.factory 装配这些实现。
指标元数据内存版内置少量示例指标，供无外部依赖时联调走通全链路。
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any, Dict, List, Optional

from dmf_agent.db.memory._common import _now
from dmf_agent.schemas.trace import (
    SpanData,
    TraceData,
    aggregate_spans,
    aggregate_traces,
)




class InMemoryTraceRepository:
    """对话观测 trace 内存实现（降级 / 测试用）。"""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._records: List[TraceData] = []

    async def add(self, record: TraceData) -> TraceData:
        async with self._lock:
            record.id = len(self._records) + 1
            record.created_at = _now()
            self._records.append(record)
            return record

    async def list_recent(self, limit: int = 50) -> List[TraceData]:
        return sorted(
            self._records, key=lambda r: r.created_at or _now(), reverse=True
        )[:limit]

    async def get(self, session_id: str, round_id: str) -> Optional[TraceData]:
        for r in self._records:
            if r.session_id == session_id and r.round_id == round_id:
                return r
        return None

    async def aggregate(self, limit: int = 500) -> Dict[str, Any]:
        records = sorted(
            self._records, key=lambda r: r.created_at or _now(), reverse=True
        )[:limit]
        return aggregate_traces(records)

    # ---- 过滤 / 分页（观测专页） ----
    def _filter(
        self,
        *,
        session_id: Optional[str] = None,
        intent: Optional[str] = None,
        has_error: Optional[bool] = None,
        keyword: Optional[str] = None,
    ) -> List[TraceData]:
        out = []
        kw = (keyword or "").strip().lower()
        for r in self._records:
            if session_id and r.session_id != session_id:
                continue
            if intent and r.intent != intent:
                continue
            if has_error is not None and bool(r.has_error) != has_error:
                continue
            if kw:
                haystack = " ".join(
                    [
                        str(r.intent or ""),
                        str((r.trace or {}).get("final_answer") or ""),
                        " ".join(r.skills or []),
                        str((r.trace or {}).get("rewritten_query") or ""),
                    ]
                ).lower()
                if kw not in haystack:
                    continue
            out.append(r)
        return sorted(out, key=lambda r: r.created_at or _now(), reverse=True)

    async def query(
        self,
        *,
        session_id: Optional[str] = None,
        intent: Optional[str] = None,
        has_error: Optional[bool] = None,
        keyword: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[List[TraceData], int]:
        hits = self._filter(
            session_id=session_id, intent=intent, has_error=has_error, keyword=keyword
        )
        return hits[offset : offset + limit], len(hits)

    async def aggregate_filtered(
        self,
        *,
        session_id: Optional[str] = None,
        intent: Optional[str] = None,
        has_error: Optional[bool] = None,
        keyword: Optional[str] = None,
        limit: int = 1000,
    ) -> Dict[str, Any]:
        hits = self._filter(
            session_id=session_id, intent=intent, has_error=has_error, keyword=keyword
        )[:limit]
        return aggregate_traces(hits)

    # ---- FR11 成本归集（与 SQL 实现同口径：未知分组回落 model） ----
    async def cost_breakdown(
        self,
        *,
        group_by: str = "model",
        since: Optional[Any] = None,
        until: Optional[Any] = None,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        def key_of(r: TraceData) -> str:
            if group_by == "user":
                return r.user_id or ""
            if group_by == "tenant":
                return r.tenant_id or ""
            if group_by == "intent":
                return r.intent or ""
            if group_by == "day":
                return (r.created_at or _now()).strftime("%Y-%m-%d")
            return r.model or ""

        buckets: Dict[str, Dict[str, Any]] = {}
        for r in self._records:
            if since is not None and (r.created_at or _now()) < since:
                continue
            if until is not None and (r.created_at or _now()) >= until:
                continue
            b = buckets.setdefault(
                key_of(r),
                {
                    "key": key_of(r),
                    "rounds": 0,
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "total_tokens": 0,
                    "cost": 0.0,
                },
            )
            b["rounds"] += 1
            b["prompt_tokens"] += int(r.prompt_tokens or 0)
            b["completion_tokens"] += int(r.completion_tokens or 0)
            b["total_tokens"] += int(r.total_tokens or 0)
            b["cost"] += float(r.cost or 0.0)
        rows = sorted(buckets.values(), key=lambda x: x["cost"], reverse=True)
        for b in rows:
            b["cost"] = round(b["cost"], 6)
        return rows[: max(limit, 1)]


class InMemorySpanRepository:
    """OpenTelemetry span 内存实现（降级 / 测试用）。"""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._spans: List[SpanData] = []

    async def add_many(self, spans: List[SpanData]) -> int:
        if not spans:
            return 0
        async with self._lock:
            for s in spans:
                s.id = len(self._spans) + 1
                s.created_at = _now()
                self._spans.append(s)
            return len(spans)

    async def list_by_round(self, session_id: str, round_id: str) -> List[SpanData]:
        rows = [
            s
            for s in self._spans
            if s.session_id == session_id and s.round_id == round_id
        ]
        return sorted(rows, key=lambda s: (s.start_time or _now(), s.id or 0))

    async def list_by_session(
        self, session_id: str, limit: int = 500
    ) -> List[SpanData]:
        rows = [s for s in self._spans if s.session_id == session_id]
        rows.sort(key=lambda s: (s.start_time or _now(), s.id or 0))
        return rows[-limit:]

    async def list_recent(self, limit: int = 200) -> List[SpanData]:
        return sorted(self._spans, key=lambda s: s.id or 0, reverse=True)[:limit]

    async def aggregate(self, limit: int = 2000) -> Dict[str, Any]:
        return aggregate_spans(self._spans[-limit:])


class InMemoryErrorSampleRepository:
    """错误样本池内存实现（PRD FR6）。"""

    def __init__(self) -> None:
        self._samples: List[Dict[str, Any]] = []
        self._next_id = 1

    async def add(self, sample: Dict[str, Any]) -> int:
        row = dict(sample)
        row["id"] = self._next_id
        self._next_id += 1
        row.setdefault("session_id", "")
        row.setdefault("user_id", "")
        row.setdefault("tenant_id", "")
        row.setdefault("round_id", "")
        row.setdefault("error_code", "")
        row.setdefault("category", 0)
        row.setdefault("category_label", "")
        row.setdefault("node", "")
        row.setdefault("message", "")
        row.setdefault("detail", "")
        row.setdefault("retryable", False)
        row.setdefault("recovered", False)
        row.setdefault("fix_hint", "")
        row.setdefault("attempts", 1)
        row.setdefault("trace_snippet", "")
        row["created_at"] = datetime.now().isoformat()
        self._samples.append(row)
        return int(row["id"])

    async def query(
        self,
        *,
        category: Optional[int] = None,
        node: Optional[str] = None,
        recovered: Optional[bool] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[List[Dict[str, Any]], int]:
        rows = [
            r
            for r in self._samples
            if (category is None or r.get("category") == category)
            and (not node or r.get("node") == node)
            and (recovered is None or bool(r.get("recovered")) == recovered)
        ]
        total = len(rows)
        return rows[offset : offset + limit], total

    async def stats(self) -> Dict[str, Any]:
        by_category_label: Dict[str, int] = {}
        recovered = 0
        for r in self._samples:
            label = r.get("category_label") or "未知"
            by_category_label[label] = by_category_label.get(label, 0) + 1
            if r.get("recovered"):
                recovered += 1
        total = len(self._samples)
        return {
            "total": total,
            "recovered": recovered,
            "recovery_rate": round(recovered / total, 4) if total else 0.0,
            "by_category": by_category_label,
        }
