"""内存实现（降级 / 测试用）。

MySQL 未启用或连接失败时，由 db.factory 装配这些实现。
指标元数据内存版内置少量示例指标，供无外部依赖时联调走通全链路。
"""

from __future__ import annotations

import asyncio
import copy
from datetime import datetime
from typing import Any, Dict, List, Optional, Set

from dmf_agent.db.memory._common import _now
from dmf_agent.semantic.governance import (
    DEPRECATED,
    DRAFT,
    PUBLISHED,
    REVIEW,
    can_transition,
    derive_dimension_key,
    derive_metric_key,
    dimension_core_defn,
    metric_core_defn,
    validate_dimension_definition,
    validate_metric_definition,
)
from dmf_agent.semantic.yaml_defn import build_layer_with_metric, metric_to_yaml_defn
from dmf_agent.schemas.metrics import MetricData
from dmf_agent.schemas.semantic_publish import SemanticPublishedData




SAMPLE_METRICS: List[MetricData] = [
    MetricData(code="gmv", name="GMV", description="成交总额", unit="元", category="交易",
               dimensions=["渠道", "地区", "品类"]),
    MetricData(code="dau", name="日活跃用户数", description="DAU", unit="人", category="用户",
               dimensions=["渠道", "平台"]),
    MetricData(code="new_users", name="新增用户数", description="每日新注册用户", unit="人", category="用户",
               dimensions=["渠道", "地区"]),
    MetricData(code="pay_rate", name="付费转化率", description="付费用户/活跃用户", unit="%", category="交易",
               dimensions=["渠道"]),
    MetricData(code="arpu", name="客单价", description="GMV/订单数", unit="元", category="交易",
               dimensions=["品类"]),
]


class InMemoryMetricRepository:
    """内置示例指标；提供与 SQL 版一致的检索接口。"""

    def __init__(self, metrics: Optional[List[MetricData]] = None) -> None:
        self._lock = asyncio.Lock()
        self._metrics: List[MetricData] = metrics if metrics is not None else list(SAMPLE_METRICS)

    def _match(self, metric: MetricData, name_or_code: str) -> bool:
        text = name_or_code.strip()
        return (
            metric.code.lower() == text.lower()
            or metric.name == text
            or text in metric.name
        )

    async def find_by_name_or_code(self, name_or_code: str) -> Optional[MetricData]:
        for m in self._metrics:
            if self._match(m, name_or_code):
                return m
        return None

    async def search(self, keyword: Optional[str] = None, limit: int = 20) -> List[MetricData]:
        if not keyword:
            return self._metrics[:limit]
        return [m for m in self._metrics if self._match(m, keyword)][:limit]

    async def list_all(self) -> List[MetricData]:
        return list(self._metrics)

    async def upsert_many(self, metrics: List[MetricData]) -> int:
        """按 code 主键批量 upsert（存在则替换，不存在则追加）。"""
        async with self._lock:
            index = {m.code: i for i, m in enumerate(self._metrics)}
            for m in metrics:
                if m.code in index:
                    self._metrics[index[m.code]] = m
                else:
                    index[m.code] = len(self._metrics)
                    self._metrics.append(m)
            return len(metrics)


class InMemorySemanticRegistryRepository:
    """语义注册中心内存实现（与 MySQL 版同接口，测试 / 降级用）。"""

    def __init__(self) -> None:
        self._models: List[Dict[str, Any]] = []  # 含 dimensions/measures 嵌套
        self._metrics: List[Dict[str, Any]] = []
        self._versions: List[Dict[str, Any]] = []
        self._dimension_versions: List[Dict[str, Any]] = []
        self._next_id = 1
        self._next_dim_id = 1

    @staticmethod
    def _kw_hit(text: str, keyword: str) -> bool:
        return keyword.lower() in (text or "").lower()

    # ---------- 租户作用域（与 MySQL 版**同语义**，别各写各的）----------
    #
    # 两套语义刻意分开（读得到 ≠ 改得动）：
    #   - 可见性（读）：None = 不过滤｜"" = 仅全局｜"t" = 全局 + 本租户；
    #   - 归属（写 / 按 key 精确定位）：None = 历史行为（任意行）｜否则**精确等于**。
    # 维度/度量没有自己的 tenant_id，租户归属**继承宿主模型**。

    @staticmethod
    def _visible(tid: Optional[str], row_tid: str) -> bool:
        if tid is None:
            return True
        t = (tid or "").strip()
        rt = row_tid or ""
        return rt == "" or rt == t

    @staticmethod
    def _owned(tid: Optional[str], row_tid: str) -> bool:
        if tid is None:
            return True
        return (row_tid or "") == (tid or "").strip()

    def _visible_models(self, tenant_id: Optional[str]) -> List[Dict[str, Any]]:
        return [m for m in self._models if self._visible(tenant_id, m.get("tenant_id") or "")]

    def _owned_models(self, tenant_id: Optional[str]) -> List[Dict[str, Any]]:
        return [m for m in self._models if self._owned(tenant_id, m.get("tenant_id") or "")]

    def _find_metric_scoped(
        self, metric_key: str, tenant_id: Optional[str]
    ) -> Optional[Dict[str, Any]]:
        """按 (metric_key, 归属) 精确定位；同 key 多租户时归属优先全局之后按插入序。"""
        hits = [m for m in self._metrics if m.get("metric_key") == metric_key]
        if not hits:
            return None
        if tenant_id is None:
            return hits[0]
        t = (tenant_id or "").strip()
        for m in hits:
            if (m.get("tenant_id") or "") == t:
                return m
        return None

    def _find_dimension_scoped(
        self, dimension_key: str, tenant_id: Optional[str]
    ) -> Optional[Dict[str, Any]]:
        """按 (dimension_key, 宿主模型归属) 精确定位；维度租户继承宿主模型。"""
        allowed_keys = None
        if tenant_id is not None:
            allowed_keys = {
                (m.get("model_key") or "")
                for m in self._owned_models(tenant_id)
            }
        for m in self._models:
            if allowed_keys is not None and (m.get("model_key") or "") not in allowed_keys:
                continue
            for d in m.get("dimensions") or []:
                if d.get("dimension_key") == dimension_key:
                    return d
        return None

    # ---------- 列表 / 详情 ----------

    async def list_models(
        self,
        *,
        status: Optional[str] = None,
        keyword: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
        tenant_id: Optional[str] = None,
    ) -> tuple[List[Dict[str, Any]], int]:
        rows = [
            m
            for m in self._models
            if (not status or m.get("status") == status)
            and self._visible(tenant_id, m.get("tenant_id") or "")
            and (
                not keyword
                or self._kw_hit(m.get("model_key", ""), keyword)
                or self._kw_hit(m.get("name", ""), keyword)
                or self._kw_hit(m.get("description", ""), keyword)
            )
        ]
        total = len(rows)
        items = []
        for m in rows[offset : offset + limit]:
            item = dict(m)
            item["dimension_count"] = len(m.get("dimensions") or [])
            item["measure_count"] = len(m.get("measures") or [])
            item.pop("dimensions", None)
            item.pop("measures", None)
            items.append(item)
        return items, total

    async def get_model(
        self, model_key: str, *, tenant_id: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        # 与 MySQL 版同口径：详情按"可见性"取，先本租户、再回落全局（全局对租户只读）
        m = self._find_model_scoped(model_key, tenant_id)
        if m is None:
            m = self._find_model_scoped(model_key, "")
        return copy.deepcopy(m) if m else None

    def _find_model_scoped(
        self, model_key: str, tenant_id: Optional[str]
    ) -> Optional[Dict[str, Any]]:
        hits = [x for x in self._models if x.get("model_key") == model_key]
        if not hits:
            return None
        if tenant_id is None:
            return hits[0]
        t = (tenant_id or "").strip()
        for x in hits:
            if (x.get("tenant_id") or "") == t:
                return x
        return None

    async def list_dimensions(
        self,
        *,
        model_key: Optional[str] = None,
        keyword: Optional[str] = None,
        limit: int = 100,
        offset: int = 0,
        tenant_id: Optional[str] = None,
    ) -> tuple[List[Dict[str, Any]], int]:
        rows: List[Dict[str, Any]] = []
        for m in self._visible_models(tenant_id):
            if model_key and m.get("model_key") != model_key:
                continue
            for d in m.get("dimensions") or []:
                if keyword and not (
                    self._kw_hit(d.get("name", ""), keyword)
                    or self._kw_hit(d.get("dimension_key", ""), keyword)
                ):
                    continue
                rows.append({**d, "model_key": m.get("model_key", "")})
        total = len(rows)
        return rows[offset : offset + limit], total

    async def list_measures(
        self,
        *,
        model_key: Optional[str] = None,
        keyword: Optional[str] = None,
        limit: int = 100,
        offset: int = 0,
        tenant_id: Optional[str] = None,
    ) -> tuple[List[Dict[str, Any]], int]:
        rows: List[Dict[str, Any]] = []
        for m in self._visible_models(tenant_id):
            if model_key and m.get("model_key") != model_key:
                continue
            for x in m.get("measures") or []:
                if keyword and not (
                    self._kw_hit(x.get("name", ""), keyword)
                    or self._kw_hit(x.get("measure_key", ""), keyword)
                ):
                    continue
                rows.append({**x, "model_key": m.get("model_key", "")})
        total = len(rows)
        return rows[offset : offset + limit], total

    async def list_metrics(
        self,
        *,
        status: Optional[str] = None,
        metric_type: Optional[str] = None,
        keyword: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
        tenant_id: Optional[str] = None,
    ) -> tuple[List[Dict[str, Any]], int]:
        rows = [
            m
            for m in self._metrics
            if (not status or m.get("status") == status)
            and (not metric_type or m.get("metric_type") == metric_type)
            and self._visible(tenant_id, m.get("tenant_id") or "")
            and (
                not keyword
                or self._kw_hit(m.get("name", ""), keyword)
                or self._kw_hit(m.get("metric_key", ""), keyword)
                or any(self._kw_hit(a, keyword) for a in m.get("aliases") or [])
            )
        ]
        total = len(rows)
        return [dict(m) for m in rows[offset : offset + limit]], total

    async def get_metric(
        self, metric_key: str, *, tenant_id: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        row = self._find_metric_scoped(metric_key, tenant_id)
        if row is None:
            row = self._find_metric_scoped(metric_key, "")  # 回落全局（只读）
        if row is None:
            return None
        payload = dict(row)
        # 宿主模型（simple：按 measure 反查）
        hosts: List[Dict[str, Any]] = []
        if row.get("metric_type") == "simple":
            measure = (row.get("type_params") or {}).get("measure")
            for m in self._models:
                if any(x.get("measure_key") == measure for x in m.get("measures") or []):
                    hosts.append({"model_key": m.get("model_key"), "name": m.get("name")})
        payload["host_models"] = hosts
        return payload

    # ---------- 统计 / facets ----------

    async def stats(self, *, tenant_id: Optional[str] = None) -> Dict[str, Any]:
        vmodels = self._visible_models(tenant_id)
        vmetrics = [
            m for m in self._metrics if self._visible(tenant_id, m.get("tenant_id") or "")
        ]
        dims = sum(len(m.get("dimensions") or []) for m in vmodels)
        measures = sum(len(m.get("measures") or []) for m in vmodels)

        def _by(items: List[Dict[str, Any]], key: str) -> Dict[str, int]:
            out: Dict[str, int] = {}
            for it in items:
                k = it.get(key) or ""
                out[k] = out.get(k, 0) + 1
            return out

        return {
            "models": len(vmodels),
            "metrics": len(vmetrics),
            "dimensions": dims,
            "measures": measures,
            "metrics_by_status": _by(vmetrics, "status"),
            "metrics_by_type": _by(vmetrics, "metric_type"),
            "models_by_status": _by(vmodels, "status"),
        }

    async def facets(self, *, tenant_id: Optional[str] = None) -> Dict[str, Any]:
        vmodels = self._visible_models(tenant_id)
        vmetrics = [
            m for m in self._metrics if self._visible(tenant_id, m.get("tenant_id") or "")
        ]
        return {
            "metric_types": sorted({m.get("metric_type", "") for m in vmetrics}),
            "statuses": sorted({m.get("status", "") for m in vmetrics}),
            "model_keys": [m.get("model_key", "") for m in vmodels],
            "units": sorted({m.get("unit", "") for m in vmetrics if m.get("unit")}),
        }

    # ---------- 种子导入（幂等） ----------

    async def import_seed(
        self, seed: Dict[str, Any], *, operator: str = "system"
    ) -> Dict[str, Any]:
        models_imported = models_skipped = metrics_imported = metrics_skipped = 0
        now = datetime.now().isoformat()
        for raw in seed.get("models") or []:
            key = raw.get("model_key") or ""
            if not key:
                continue
            if any(m.get("model_key") == key for m in self._models):
                models_skipped += 1
                continue
            item = dict(raw)
            item.setdefault("status", "published")
            item.setdefault("source", "builtin")
            item.setdefault("version", 1)
            item["created_at"] = now
            item["updated_at"] = None
            # 维度记录补齐 id/version（维度写路径需要稳定身份）
            for d in item.get("dimensions") or []:
                d.setdefault("id", self._next_dim_id)
                self._next_dim_id += 1
                d.setdefault("version", 1)
                d.setdefault("status", "published")
                d.setdefault("model_key", key)
                d.setdefault("approved_by", "")
            self._models.append(item)
            models_imported += 1
        for raw in seed.get("metrics") or []:
            key = raw.get("metric_key") or ""
            if not key:
                continue
            if any(m.get("metric_key") == key for m in self._metrics):
                metrics_skipped += 1
                continue
            item = dict(raw)
            item.setdefault("status", "published")
            item.setdefault("source", "builtin")
            item.setdefault("version", 1)
            item["id"] = self._next_id
            self._next_id += 1
            item["created_at"] = now
            item["updated_at"] = None
            self._metrics.append(item)
            self._versions.append(
                {
                    "metric_id": item["id"],
                    "version": 1,
                    "change_type": "import",
                    "after_json": dict(item),
                    "operator": operator,
                }
            )
            metrics_imported += 1
        return {
            "models_imported": models_imported,
            "models_skipped": models_skipped,
            "metrics_imported": metrics_imported,
            "metrics_skipped": metrics_skipped,
        }

    async def count_models(self) -> int:
        return len(self._models)

    # ---------- 写路径：指标（P2）----------

    def _find_metric(self, metric_key: str) -> Optional[Dict[str, Any]]:
        return next((m for m in self._metrics if m.get("metric_key") == metric_key), None)

    async def create_metric_draft(
        self,
        defn: Dict[str, Any],
        *,
        operator: str = "system",
        tenant_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """``tenant_id`` 非 None 时**强制覆盖**载荷里的归属（同 MySQL 版）。"""
        resolved_tid = (
            (tenant_id or "").strip()
            if tenant_id is not None
            else (defn.get("tenant_id") or "")
        )
        key = defn.get("metric_key") or derive_metric_key(defn)
        base, n = key, 2
        # 唯一性是 (scope, tenant_id, key)：同 key 在**别租户**下可以存在（租户覆盖全局）
        while self._find_metric_scoped(key, resolved_tid) is not None:
            key = f"{base}_{n}"
            n += 1
        item = {
            "id": self._next_id,
            "tenant_id": resolved_tid,
            "scope": defn.get("scope") or "industry",
            "metric_key": key,
            "name": defn.get("name") or key,
            "metric_type": defn.get("metric_type") or "simple",
            "type_params": dict(defn.get("type_params") or {}),
            "aliases": list(defn.get("aliases") or []),
            "unit": defn.get("unit") or "",
            "description": defn.get("description") or "",
            "scale": float(defn.get("scale") or 1.0),
            "round": int(defn.get("round") or 4),
            "granularities": list(defn.get("granularities") or []),
            "pop_types": list(defn.get("pop_types") or []),
            "status": DRAFT,
            "version": 1,
            "source": "user",
            "owner": defn.get("owner") or "",
            "approved_by": "",
            "created_at": datetime.now().isoformat(),
            "updated_at": None,
        }
        self._next_id += 1
        self._metrics.append(item)
        self._versions.append(
            {
                "metric_id": item["id"],
                "version": 1,
                "change_type": "create",
                "before_json": None,
                "after_json": metric_core_defn(item),
                "operator": operator,
                "approved_by": "",
                "created_at": item["created_at"],
            }
        )
        return dict(item)

    async def update_metric(
        self,
        metric_key: str,
        defn: Dict[str, Any],
        *,
        operator: str = "system",
        tenant_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        item = self._find_metric_scoped(metric_key, tenant_id)
        if item is None:
            return None
        if item["status"] not in (DRAFT, REVIEW):
            raise ValueError(
                f"只能编辑草稿/待审指标（当前 {item['status']}）；"
                f"已发布/已废弃请先废弃或基于新版本重起草"
            )
        before = metric_core_defn(item)
        item["name"] = defn.get("name") or item["name"]
        item["metric_type"] = defn.get("metric_type") or item["metric_type"]
        item["type_params"] = defn.get("type_params") or item["type_params"]
        item["aliases"] = defn.get("aliases") or item["aliases"]
        item["unit"] = defn.get("unit") or ""
        item["description"] = defn.get("description") or ""
        item["scale"] = float(defn.get("scale") or item.get("scale") or 1.0)
        item["round"] = int(defn.get("round") or item.get("round") or 4)
        item["granularities"] = defn.get("granularities") or item["granularities"]
        item["pop_types"] = defn.get("pop_types") or item["pop_types"]
        item["owner"] = defn.get("owner") or item["owner"]
        item["updated_at"] = datetime.now().isoformat()
        self._versions.append(
            {
                "metric_id": item["id"],
                "version": item["version"],
                "change_type": "update",
                "before_json": before,
                "after_json": metric_core_defn(item),
                "operator": operator,
                "approved_by": "",
                "created_at": item["updated_at"],
            }
        )
        return dict(item)

    async def submit_metric_review(
        self,
        metric_key: str,
        *,
        operator: str = "system",
        tenant_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        item = self._find_metric_scoped(metric_key, tenant_id)
        if item is None:
            return None
        if not can_transition(item["status"], REVIEW):
            raise ValueError(f"非法状态转移：{item['status']} -> {REVIEW}")
        item["status"] = REVIEW
        self._versions.append(
            {
                "metric_id": item["id"],
                "version": item["version"],
                "change_type": "submit",
                "before_json": None,
                "after_json": metric_core_defn(item),
                "operator": operator,
                "approved_by": "",
                "created_at": datetime.now().isoformat(),
            }
        )
        return dict(item)

    async def publish_metric(
        self,
        metric_key: str,
        *,
        operator: str = "system",
        approved_by: str = "",
        layer: Any = None,
        engine: Any = None,
        deep: bool = False,
        tenant_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        item = self._find_metric_scoped(metric_key, tenant_id)
        if item is None:
            return {"ok": False, "error": "not_found"}
        if not can_transition(item["status"], PUBLISHED):
            return {"ok": False, "error": "illegal_transition", "current": item["status"]}
        defn = metric_core_defn(item)
        all_defs = {
            m["metric_key"]: {
                "metric_type": m["metric_type"],
                "type_params": m["type_params"],
                "status": m["status"],
            }
            for m in self._metrics
        }
        all_defs[metric_key] = {
            "metric_type": defn["metric_type"],
            "type_params": defn["type_params"],
            "status": defn.get("status", DRAFT),
        }
        measure_keys = {
            x.get("measure_key")
            for m in self._models
            for x in (m.get("measures") or [])
            if x.get("measure_key")
        }
        # PRD 5.9 闭环：把"待发布指标"并入 base 层构造副本层，使 ④ SQL dry-run / ⑥ 试跑
        # 能真正编译并试跑该指标（运行时层此刻尚未包含它）；构造失败则回落 base 层（降级 warning）。
        merged_layer = build_layer_with_metric(layer, item)
        result = await validate_metric_definition(
            defn,
            metric_key=metric_key,
            all_metric_defs=all_defs,
            measure_keys=measure_keys,
            layer=merged_layer or layer,
            engine=engine,
            deep=deep,
        )
        if not result.passed:
            return {"ok": False, "validation": result.to_dict()}
        before = defn
        item["status"] = PUBLISHED
        item["version"] = item["version"] + 1
        item["updated_at"] = datetime.now().isoformat()
        item["approved_by"] = approved_by
        # 落库 yaml_defn（PRD 5.9：发布指标生成 manifest 兼容口径 dict，供 KB 重建与可观测）
        item["yaml_defn"] = metric_to_yaml_defn(item)
        self._versions.append(
            {
                "metric_id": item["id"],
                "version": item["version"],
                "change_type": "publish",
                "before_json": before,
                "after_json": metric_core_defn(item),
                "operator": operator,
                "approved_by": approved_by,
                "created_at": item["updated_at"],
            }
        )
        return {"ok": True, "metric": dict(item), "version": item["version"]}

    async def deprecate_metric(
        self,
        metric_key: str,
        *,
        operator: str = "system",
        tenant_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        item = self._find_metric_scoped(metric_key, tenant_id)
        if item is None:
            return None
        if not can_transition(item["status"], DEPRECATED):
            raise ValueError(f"非法状态转移：{item['status']} -> {DEPRECATED}")
        item["status"] = DEPRECATED
        item["version"] = item["version"] + 1
        item["updated_at"] = datetime.now().isoformat()
        self._versions.append(
            {
                "metric_id": item["id"],
                "version": item["version"],
                "change_type": "deprecate",
                "before_json": None,
                "after_json": metric_core_defn(item),
                "operator": operator,
                "approved_by": "",
                "created_at": item["updated_at"],
            }
        )
        return dict(item)

    async def rollback_metric(
        self,
        metric_key: str,
        version: int,
        *,
        operator: str = "system",
        approved_by: str = "",
        tenant_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        item = self._find_metric_scoped(metric_key, tenant_id)
        if item is None:
            return None
        # 同一 revision 可能有多条审计（create/update/submit 均落在 v1），取最新一条。
        vid = None
        for v in self._versions:
            if v["metric_id"] == item["id"] and v["version"] == version:
                vid = v
        if vid is None:
            return None
        before = metric_core_defn(item)
        restored = vid.get("after_json") or {}
        item["name"] = restored.get("name") or item["name"]
        item["metric_type"] = restored.get("metric_type") or item["metric_type"]
        item["type_params"] = restored.get("type_params") or item["type_params"]
        item["aliases"] = restored.get("aliases") or item["aliases"]
        item["unit"] = restored.get("unit") or ""
        item["description"] = restored.get("description") or ""
        item["scale"] = float(restored.get("scale") or item.get("scale") or 1.0)
        item["round"] = int(restored.get("round") or item.get("round") or 4)
        item["granularities"] = restored.get("granularities") or item["granularities"]
        item["pop_types"] = restored.get("pop_types") or item["pop_types"]
        item["owner"] = restored.get("owner") or item["owner"]
        item["status"] = PUBLISHED
        item["version"] = item["version"] + 1
        item["updated_at"] = datetime.now().isoformat()
        item["approved_by"] = approved_by
        self._versions.append(
            {
                "metric_id": item["id"],
                "version": item["version"],
                "change_type": "rollback",
                "before_json": before,
                "after_json": metric_core_defn(item),
                "operator": operator,
                "approved_by": approved_by,
                "created_at": item["updated_at"],
            }
        )
        return dict(item)

    async def list_metric_versions(
        self, metric_key: str, *, tenant_id: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        item = self._find_metric_scoped(metric_key, tenant_id)
        if item is None and tenant_id:
            item = self._find_metric_scoped(metric_key, "")  # 回落全局（只读）
        if item is None:
            return []
        return [
            {
                "version": v["version"],
                "change_type": v["change_type"],
                "operator": v["operator"],
                "approved_by": v.get("approved_by", ""),
                "created_at": v.get("created_at"),
                "after_json": v.get("after_json"),
            }
            for v in self._versions
            if v["metric_id"] == item["id"]
        ]

    async def get_metric_version(
        self, metric_key: str, version: int, *, tenant_id: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        item = self._find_metric_scoped(metric_key, tenant_id)
        if item is None and tenant_id:
            item = self._find_metric_scoped(metric_key, "")  # 回落全局（只读）
        if item is None:
            return None
        v = None
        for x in self._versions:
            if x["metric_id"] == item["id"] and x["version"] == version:
                v = x
        if v is None:
            return None
        return {
            "version": v["version"],
            "change_type": v["change_type"],
            "operator": v["operator"],
            "approved_by": v.get("approved_by", ""),
            "created_at": v.get("created_at"),
            "after_json": v.get("after_json"),
        }

    async def list_all_metric_defs(
        self, *, tenant_id: Optional[str] = None
    ) -> Dict[str, Dict[str, Any]]:
        """引用校验取值域 = 全局 ∪ 本租户；全局在前、租户在后（租户覆盖全局）。"""
        ordered = sorted(
            (
                m
                for m in self._metrics
                if self._visible(tenant_id, m.get("tenant_id") or "")
            ),
            key=lambda m: (m.get("tenant_id") or "", m.get("id") or 0),
        )
        return {
            m["metric_key"]: {
                "metric_type": m["metric_type"],
                "type_params": m["type_params"],
                "status": m["status"],
                "tenant_id": m.get("tenant_id") or "",
            }
            for m in ordered
        }

    async def list_all_measure_keys(
        self, *, tenant_id: Optional[str] = None
    ) -> Set[str]:
        return {
            x.get("measure_key")
            for m in self._visible_models(tenant_id)
            for x in (m.get("measures") or [])
            if x.get("measure_key")
        }

    async def get_metric_def(
        self, metric_key: str, *, tenant_id: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        item = self._find_metric_scoped(metric_key, tenant_id)
        if item is None and tenant_id:
            item = self._find_metric_scoped(metric_key, "")  # 回落全局（只读）
        return metric_core_defn(item) if item is not None else None

    # ---------- 写路径：维度（P2，与指标对称）----------

    def _find_dimension(self, dimension_key: str, tenant_id: Optional[str] = None):
        """返回 (宿主模型, 维度)；``tenant_id`` 非 None 时宿主模型须**恰属**该租户，
        未命中再回落全局（全局维度对租户只读）。"""
        found = self._find_dimension_strict(dimension_key, tenant_id)
        if found[1] is None and tenant_id:
            found = self._find_dimension_strict(dimension_key, "")
        return found

    def _find_dimension_strict(self, dimension_key: str, tenant_id: Optional[str] = None):
        for m in self._owned_models(tenant_id) if tenant_id is not None else self._models:
            for d in m.get("dimensions") or []:
                if d.get("dimension_key") == dimension_key:
                    return m, d
        return None, None

    async def create_dimension_draft(
        self,
        defn: Dict[str, Any],
        *,
        operator: str = "system",
        tenant_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        model_key = defn.get("model_key") or ""
        model = next(
            (
                m
                for m in (
                    self._owned_models(tenant_id)
                    if tenant_id is not None
                    else self._models
                )
                if m.get("model_key") == model_key
            ),
            None,
        )
        if model is None:
            raise ValueError(f"维度所属语义模型不存在或不属于当前租户：{model_key}")
        key = defn.get("dimension_key") or derive_dimension_key(defn)
        base, n = key, 2
        existing = {d.get("dimension_key") for d in model.get("dimensions") or []}
        while key in existing:
            key = f"{base}_{n}"
            n += 1
        now = datetime.now().isoformat()
        dim = {
            "id": self._next_dim_id,
            "dimension_key": key,
            "name": defn.get("name") or key,
            "dim_type": defn.get("dim_type") or "categorical",
            "expr": defn.get("expr") or "",
            "time_granularity": defn.get("time_granularity") or "day",
            "description": defn.get("description") or "",
            "status": DRAFT,
            "version": 1,
            "model_key": model_key,
            "model_id": id(model),
            "created_at": now,
            "updated_at": None,
            "approved_by": "",
        }
        self._next_dim_id += 1
        model.setdefault("dimensions", []).append(dim)
        self._dimension_versions.append(
            {
                "dimension_id": dim["id"],
                "version": 1,
                "change_type": "create",
                "before_json": None,
                "after_json": dimension_core_defn(dim),
                "operator": operator,
                "approved_by": "",
                "created_at": now,
            }
        )
        return dict(dim)

    async def update_dimension(
        self,
        dimension_key: str,
        defn: Dict[str, Any],
        *,
        operator: str = "system",
        tenant_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        _model, dim = self._find_dimension(dimension_key, tenant_id)
        if dim is None:
            return None
        if dim["status"] not in (DRAFT, REVIEW):
            raise ValueError(
                f"只能编辑草稿/待审维度（当前 {dim['status']}）；"
                f"已发布/已废弃请先废弃或基于新版本重起草"
            )
        before = dimension_core_defn(dim)
        dim["name"] = defn.get("name") or dim["name"]
        dim["dim_type"] = defn.get("dim_type") or dim["dim_type"]
        dim["expr"] = defn.get("expr") or dim["expr"]
        dim["time_granularity"] = defn.get("time_granularity") or dim["time_granularity"]
        dim["description"] = defn.get("description") or ""
        dim["updated_at"] = datetime.now().isoformat()
        self._dimension_versions.append(
            {
                "dimension_id": dim["id"],
                "version": dim["version"],
                "change_type": "update",
                "before_json": before,
                "after_json": dimension_core_defn(dim),
                "operator": operator,
                "approved_by": "",
                "created_at": dim["updated_at"],
            }
        )
        return dict(dim)

    async def submit_dimension_review(
        self,
        dimension_key: str,
        *,
        operator: str = "system",
        tenant_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        _model, dim = self._find_dimension(dimension_key, tenant_id)
        if dim is None:
            return None
        if not can_transition(dim["status"], REVIEW):
            raise ValueError(f"非法状态转移：{dim['status']} -> {REVIEW}")
        dim["status"] = REVIEW
        self._dimension_versions.append(
            {
                "dimension_id": dim["id"],
                "version": dim["version"],
                "change_type": "submit",
                "before_json": None,
                "after_json": dimension_core_defn(dim),
                "operator": operator,
                "approved_by": "",
                "created_at": datetime.now().isoformat(),
            }
        )
        return dict(dim)

    async def publish_dimension(
        self,
        dimension_key: str,
        *,
        operator: str = "system",
        approved_by: str = "",
        tenant_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        _model, dim = self._find_dimension(dimension_key, tenant_id)
        if dim is None:
            return {"ok": False, "error": "not_found"}
        if not can_transition(dim["status"], PUBLISHED):
            return {"ok": False, "error": "illegal_transition", "current": dim["status"]}
        defn = dimension_core_defn(dim)
        result = validate_dimension_definition(defn)
        if not result.passed:
            return {"ok": False, "validation": result.to_dict()}
        dim["status"] = PUBLISHED
        dim["version"] = dim["version"] + 1
        dim["updated_at"] = datetime.now().isoformat()
        dim["approved_by"] = approved_by
        self._dimension_versions.append(
            {
                "dimension_id": dim["id"],
                "version": dim["version"],
                "change_type": "publish",
                "before_json": None,
                "after_json": dimension_core_defn(dim),
                "operator": operator,
                "approved_by": approved_by,
                "created_at": dim["updated_at"],
            }
        )
        return {"ok": True, "dimension": dict(dim), "version": dim["version"]}

    async def deprecate_dimension(
        self,
        dimension_key: str,
        *,
        operator: str = "system",
        tenant_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        _model, dim = self._find_dimension(dimension_key, tenant_id)
        if dim is None:
            return None
        if not can_transition(dim["status"], DEPRECATED):
            raise ValueError(f"非法状态转移：{dim['status']} -> {DEPRECATED}")
        dim["status"] = DEPRECATED
        dim["version"] = dim["version"] + 1
        dim["updated_at"] = datetime.now().isoformat()
        self._dimension_versions.append(
            {
                "dimension_id": dim["id"],
                "version": dim["version"],
                "change_type": "deprecate",
                "before_json": None,
                "after_json": dimension_core_defn(dim),
                "operator": operator,
                "approved_by": "",
                "created_at": dim["updated_at"],
            }
        )
        return dict(dim)

    async def rollback_dimension(
        self,
        dimension_key: str,
        version: int,
        *,
        operator: str = "system",
        approved_by: str = "",
        tenant_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        _model, dim = self._find_dimension(dimension_key, tenant_id)
        if dim is None:
            return None
        vid = None
        for v in self._dimension_versions:
            if v["dimension_id"] == dim["id"] and v["version"] == version:
                vid = v
        if vid is None:
            return None
        before = dimension_core_defn(dim)
        restored = vid.get("after_json") or {}
        dim["name"] = restored.get("name") or dim["name"]
        dim["dim_type"] = restored.get("dim_type") or dim["dim_type"]
        dim["expr"] = restored.get("expr") or dim["expr"]
        dim["time_granularity"] = restored.get("time_granularity") or dim["time_granularity"]
        dim["description"] = restored.get("description") or ""
        dim["status"] = PUBLISHED
        dim["version"] = dim["version"] + 1
        dim["updated_at"] = datetime.now().isoformat()
        dim["approved_by"] = approved_by
        self._dimension_versions.append(
            {
                "dimension_id": dim["id"],
                "version": dim["version"],
                "change_type": "rollback",
                "before_json": before,
                "after_json": dimension_core_defn(dim),
                "operator": operator,
                "approved_by": approved_by,
                "created_at": dim["updated_at"],
            }
        )
        return dict(dim)

    async def list_dimension_versions(
        self, dimension_key: str, *, tenant_id: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        _model, dim = self._find_dimension(dimension_key, tenant_id)
        if dim is None:
            return []
        return [
            {
                "version": v["version"],
                "change_type": v["change_type"],
                "operator": v["operator"],
                "approved_by": v.get("approved_by", ""),
                "created_at": v.get("created_at"),
                "after_json": v.get("after_json"),
            }
            for v in self._dimension_versions
            if v["dimension_id"] == dim["id"]
        ]

    async def get_dimension_def(
        self, dimension_key: str, *, tenant_id: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        _model, dim = self._find_dimension(dimension_key, tenant_id)
        return dimension_core_defn(dim) if dim is not None else None


class InMemorySemanticPublishedRepository:
    """语义层发布快照内存实现（混合方案：YAML 基座 → DB 发布 → 运行时装配）。

    - version 按租户内自增；
    - get_latest_published：优先该租户 published 且 version 最大者，无则回落全局；
    - mode 区分 full（整份快照）/ overlay（差异条目）。
    """

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._items: List[SemanticPublishedData] = []
        self._seq = 0

    async def add(self, rec: SemanticPublishedData) -> SemanticPublishedData:
        async with self._lock:
            self._seq += 1
            obj = SemanticPublishedData(
                id=self._seq,
                tenant_id=rec.tenant_id,
                version=rec.version,
                state=rec.state,
                mode=rec.mode or "full",
                payload=dict(rec.payload or {}),
                created_by=rec.created_by,
                created_at=_now(),
                published_at=_now() if rec.state == "published" else None,
                approved_by=rec.approved_by or "",
                rejected_by=rec.rejected_by or "",
                reject_reason=rec.reject_reason or "",
            )
            self._items.append(obj)
            return obj

    async def get(self, snapshot_id: int) -> Optional[SemanticPublishedData]:
        for r in self._items:
            if r.id == snapshot_id:
                return r
        return None

    async def set_state(
        self,
        *,
        snapshot_id: int,
        state: str,
        operator: str = "",
        approved_by: str = "",
        rejected_by: str = "",
        reject_reason: str = "",
    ) -> Optional[SemanticPublishedData]:
        async with self._lock:
            for r in self._items:
                if r.id == snapshot_id:
                    r.state = state
                    if state == "published":
                        if r.published_at is None:
                            r.published_at = _now()
                        if approved_by:
                            r.approved_by = approved_by
                        elif operator:
                            r.approved_by = operator
                    elif state == "draft" and (rejected_by or reject_reason):
                        if rejected_by:
                            r.rejected_by = rejected_by
                        if reject_reason:
                            r.reject_reason = reject_reason
                    return r
            return None

    async def get_latest_published(self, *, tenant_id: str) -> Optional[SemanticPublishedData]:
        cands = [
            r
            for r in self._items
            if r.state == "published" and (r.tenant_id == "" or r.tenant_id == tenant_id)
        ]
        if not cands:
            return None
        # 租户专属优先（非空 tenant_id），其次 version 大者，再次 id 大者
        cands.sort(key=lambda r: (1 if r.tenant_id else 0, r.version, r.id or 0), reverse=True)
        return cands[0]

    async def list_for(
        self, *, tenant_id: Optional[str] = None, limit: int = 100, visible_scope: bool = False
    ) -> List[SemanticPublishedData]:
        if visible_scope:
            if tenant_id is None:
                rows = list(self._items)
            else:
                tid = (tenant_id or "").strip()
                allowed = ("", tid) if tid else ("",)
                rows = [r for r in self._items if (r.tenant_id or "") in allowed]
        else:
            rows = [r for r in self._items if (r.tenant_id or "") == (tenant_id or "")]
        rows.sort(key=lambda r: (r.version, r.id or 0), reverse=True)
        return rows[:limit]

    async def count_for(self, *, tenant_id: str) -> int:
        return sum(1 for r in self._items if (r.tenant_id or "") == (tenant_id or ""))

    async def delete(self, *, tenant_id: str, version: int) -> bool:
        for idx, r in enumerate(self._items):
            if (r.tenant_id or "") == (tenant_id or "") and r.version == version:
                self._items.pop(idx)
                return True
        return False

    async def count(self) -> int:
        return len(self._items)
