"""MySQL 仓储实现（SQLAlchemy 2.0 async）。"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional, Set, Tuple

from sqlalchemy import delete, func, or_, select
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from dmf_agent.db import models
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




def _to_metric_data(m: models.MetricDefinitionModel) -> MetricData:
    return MetricData(
        code=m.code, name=m.name, description=m.description,
        unit=m.unit, category=m.category, dimensions=m.dimensions or [],
    )


class SqlMetricRepository:
    """指标元数据 MySQL 仓储。

    TODO(v2-migration): 当前为精确/包含匹配，指标量大后需迁移老系统的
    召回策略（plugin/utils/AC_recall.py AC 自动机 +
    bm25_recall.py BM25 + embedding 召回）。
    """

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    async def find_by_name_or_code(self, name_or_code: str) -> Optional[MetricData]:
        text = name_or_code.strip()
        async with self._sf() as session:
            stmt = select(models.MetricDefinitionModel).where(
                or_(
                    models.MetricDefinitionModel.code == text,
                    models.MetricDefinitionModel.name == text,
                    models.MetricDefinitionModel.name.like(f"%{text}%"),
                )
            )
            row = (await session.execute(stmt)).scalars().first()
            return _to_metric_data(row) if row else None

    async def search(self, keyword: Optional[str] = None, limit: int = 20) -> List[MetricData]:
        async with self._sf() as session:
            stmt = select(models.MetricDefinitionModel)
            if keyword:
                stmt = stmt.where(
                    or_(
                        models.MetricDefinitionModel.name.like(f"%{keyword}%"),
                        models.MetricDefinitionModel.code.like(f"%{keyword}%"),
                        models.MetricDefinitionModel.description.like(f"%{keyword}%"),
                    )
                )
            stmt = stmt.limit(limit)
            rows = (await session.execute(stmt)).scalars().all()
            return [_to_metric_data(r) for r in rows]

    async def list_all(self) -> List[MetricData]:
        return await self.search(limit=10000)

    async def upsert_many(self, metrics: List[MetricData]) -> int:
        """批量 upsert（按 code 主键），供指标元数据导入使用。"""
        if not metrics:
            return 0
        rows = [
            {
                "code": m.code,
                "name": m.name,
                "description": m.description,
                "unit": m.unit,
                "category": m.category,
                "dimensions": m.dimensions,
            }
            for m in metrics
        ]
        stmt = mysql_insert(models.MetricDefinitionModel).values(rows)
        stmt = stmt.on_duplicate_key_update(
            name=stmt.inserted.name,
            description=stmt.inserted.description,
            unit=stmt.inserted.unit,
            category=stmt.inserted.category,
            dimensions=stmt.inserted.dimensions,
        )
        async with self._sf() as session:
            await session.execute(stmt)
            await session.commit()
        return len(rows)


class SqlSemanticRegistryRepository:
    """语义注册中心 MySQL 实现（P1：只读 + 幂等种子导入）。"""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    # ---------- 租户作用域谓词 ----------
    #
    # 注册中心几张表的租户归属并不一致：semantic_models / semantic_metrics 自带 tenant_id，
    # 而 semantic_dimensions / semantic_measures 只挂 model_id —— 维度与度量的租户归属
    # **继承宿主模型**。所以谓词分两组，别在每个方法里各写各的。
    #
    # 两套语义刻意分开（读得到 ≠ 改得动）：
    #   - 可见性（读）：None = 不过滤（系统/全量视角）｜"" = 仅全局｜"t" = 全局 + 本租户；
    #   - 归属（写 / 按 key 精确定位）：None = 历史行为（任意行）｜否则**精确等于**该租户。
    #     "精确等于"是安全的关键 —— 全局条目 tenant_id=""，租户传自己的 id 时匹配不到，
    #     于是"租户改到了全局定义"在仓储层就变成定位失败（上层 404），
    #     而不是指望每个调用点都记得校验。

    @staticmethod
    def _visible_tenant_clause(column, tenant_id: Optional[str]):
        """读取可见性谓词：租户看得到全局（只读）与自己名下。"""
        if tenant_id is None:
            return None
        tid = (tenant_id or "").strip()
        if not tid:
            return column == ""
        return column.in_(("", tid))

    @staticmethod
    def _owner_tenant_clause(column, tenant_id: Optional[str]):
        """写入 / 精确定位谓词：必须**恰好**属于该租户（全局条目对租户不可写）。"""
        if tenant_id is None:
            return None
        return column == (tenant_id or "").strip()

    @staticmethod
    def _visible_model_ids_subquery(tenant_id: str):
        sub = select(models.SemanticModelModel.id)
        clause = SqlSemanticRegistryRepository._visible_tenant_clause(
            models.SemanticModelModel.tenant_id, tenant_id
        )
        return sub.where(clause) if clause is not None else sub

    @staticmethod
    def _owner_model_ids_subquery(tenant_id: str):
        return select(models.SemanticModelModel.id).where(
            models.SemanticModelModel.tenant_id == (tenant_id or "").strip()
        )

    @staticmethod
    def _visible_dimension_clause(tenant_id: Optional[str]):
        """维度可见性：经宿主模型收敛（半连接子查询）。"""
        if tenant_id is None:
            return None
        return models.SemanticDimensionModel.model_id.in_(
            SqlSemanticRegistryRepository._visible_model_ids_subquery(tenant_id)
        )

    @staticmethod
    def _visible_measure_clause(tenant_id: Optional[str]):
        if tenant_id is None:
            return None
        return models.SemanticMeasureModel.model_id.in_(
            SqlSemanticRegistryRepository._visible_model_ids_subquery(tenant_id)
        )

    async def _metric_row(
        self, session, metric_key: str, tenant_id: Optional[str]
    ):
        """按 (metric_key, 租户归属) 精确定位一行指标；定位不到返回 None。"""
        stmt = select(models.SemanticMetricModel).where(
            models.SemanticMetricModel.metric_key == metric_key
        )
        clause = self._owner_tenant_clause(
            models.SemanticMetricModel.tenant_id, tenant_id
        )
        if clause is not None:
            stmt = stmt.where(clause)
        return (await session.execute(stmt)).scalar_one_or_none()

    async def _model_row(
        self, session, model_key: str, tenant_id: Optional[str]
    ):
        """按 (model_key, 租户归属) 精确定位一行模型；定位不到返回 None。"""
        stmt = select(models.SemanticModelModel).where(
            models.SemanticModelModel.model_key == model_key
        )
        clause = self._owner_tenant_clause(
            models.SemanticModelModel.tenant_id, tenant_id
        )
        if clause is not None:
            stmt = stmt.where(clause)
        return (await session.execute(stmt)).scalar_one_or_none()

    async def _dimension_row(
        self, session, dimension_key: str, tenant_id: Optional[str]
    ):
        """按 (dimension_key, 宿主模型租户归属) 精确定位一行维度。

        维度 key 只保证"模型内唯一"（uk_sem_dimension 是 (model_id, dimension_key)），
        所以带租户时必须同时收窄到该租户名下的模型；否则同一个 key 可能命中多个模型行，
        ``scalar_one_or_none`` 会直接抛 MultipleResultsFound。
        """
        stmt = select(models.SemanticDimensionModel).where(
            models.SemanticDimensionModel.dimension_key == dimension_key
        )
        if tenant_id is not None:
            stmt = stmt.where(
                models.SemanticDimensionModel.model_id.in_(
                    self._owner_model_ids_subquery(tenant_id)
                )
            )
        return (await session.execute(stmt)).scalar_one_or_none()

    # ---------- 内部工具 ----------

    @staticmethod
    def _model_brief(r: models.SemanticModelModel, dims: int, measures: int) -> Dict[str, Any]:
        return {
            "model_key": r.model_key,
            "name": r.name,
            "description": r.description or "",
            "table": r.table,
            "agg_time_dimension": r.agg_time_dimension or "",
            "dimension_count": dims,
            "measure_count": measures,
            "status": r.status,
            "version": r.version,
            "source": r.source,
            "owner": r.owner or "",
            "created_at": r.created_at.isoformat() if r.created_at else None,
            "updated_at": r.updated_at.isoformat() if r.updated_at else None,
        }

    @classmethod
    def _model_detail(cls, r: models.SemanticModelModel, dims, measures) -> Dict[str, Any]:
        payload = cls._model_brief(r, len(dims), len(measures))
        payload.pop("dimension_count", None)
        payload.pop("measure_count", None)
        payload["entities"] = list(r.entities or [])
        payload["dimensions"] = [
            {
                "dimension_key": d.dimension_key,
                "name": d.name,
                "dim_type": d.dim_type,
                "expr": d.expr,
                "time_granularity": d.time_granularity,
                "description": d.description or "",
                "status": d.status,
            }
            for d in dims
        ]
        payload["measures"] = [
            {
                "measure_key": x.measure_key,
                "name": x.name,
                "agg": x.agg,
                "expr": x.expr,
                "agg_time_dimension": x.agg_time_dimension or "",
                "unit": x.unit or "",
                "description": x.description or "",
                "status": x.status,
            }
            for x in measures
        ]
        return payload

    @staticmethod
    def _metric_brief(r: models.SemanticMetricModel) -> Dict[str, Any]:
        return {
            "id": r.id,
            "metric_key": r.metric_key,
            "name": r.name,
            "metric_type": r.metric_type,
            "type_params": dict(r.type_params or {}),
            "aliases": list(r.aliases or []),
            "unit": r.unit or "",
            "description": r.description or "",
            "scale": float(r.scale or 1.0),
            "round": int(r.round or 4),
            "granularities": list(r.granularities or []),
            "pop_types": list(r.pop_types or []),
            "status": r.status,
            "version": r.version,
            "source": r.source,
            "owner": r.owner or "",
            "approved_by": r.approved_by or "",
            "created_at": r.created_at.isoformat() if r.created_at else None,
            "updated_at": r.updated_at.isoformat() if r.updated_at else None,
        }

    # ---------- 列表 / 详情 ----------

    async def list_models(
        self,
        *,
        status: Optional[str] = None,
        keyword: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
        tenant_id: Optional[str] = None,
    ) -> Tuple[List[Dict[str, Any]], int]:
        async with self._sf() as session:
            stmt = select(models.SemanticModelModel)
            clause = self._visible_tenant_clause(
                models.SemanticModelModel.tenant_id, tenant_id
            )
            if clause is not None:
                stmt = stmt.where(clause)
            if status:
                stmt = stmt.where(models.SemanticModelModel.status == status)
            if keyword:
                kw = f"%{keyword}%"
                stmt = stmt.where(
                    or_(
                        models.SemanticModelModel.model_key.like(kw),
                        models.SemanticModelModel.name.like(kw),
                        models.SemanticModelModel.description.like(kw),
                    )
                )
            total = (
                await session.execute(
                    select(func.count()).select_from(stmt.subquery())
                )
            ).scalar() or 0
            rows = (
                await session.execute(stmt.order_by(models.SemanticModelModel.id).limit(limit).offset(offset))
            ).scalars().all()
            ids = [r.id for r in rows]
            dim_counts = await session.execute(
                select(
                    models.SemanticDimensionModel.model_id, func.count()
                ).where(models.SemanticDimensionModel.model_id.in_(ids or [0])).group_by(
                    models.SemanticDimensionModel.model_id
                )
            )
            measure_counts = await session.execute(
                select(
                    models.SemanticMeasureModel.model_id, func.count()
                ).where(models.SemanticMeasureModel.model_id.in_(ids or [0])).group_by(
                    models.SemanticMeasureModel.model_id
                )
            )
            dc = dict(dim_counts.all())
            mc = dict(measure_counts.all())
            items = [self._model_brief(r, dc.get(r.id, 0), mc.get(r.id, 0)) for r in rows]
            return items, int(total)

    async def get_model(
        self, model_key: str, *, tenant_id: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        async with self._sf() as session:
            # 详情用**可见性**而非归属：租户要能打开全局模型看它的维度/度量（只读），
            # 但同一 key 若本租户自己也有，优先给本租户那份（先精确、再回落全局）。
            row = (
                await self._model_row(session, model_key, tenant_id)
                if tenant_id is not None
                else await self._model_row(session, model_key, None)
            )
            if row is None and tenant_id:
                row = await self._model_row(session, model_key, "")
            if row is None:
                return None
            dims = (
                await session.execute(
                    select(models.SemanticDimensionModel)
                    .where(models.SemanticDimensionModel.model_id == row.id)
                    .order_by(models.SemanticDimensionModel.id)
                )
            ).scalars().all()
            measures = (
                await session.execute(
                    select(models.SemanticMeasureModel)
                    .where(models.SemanticMeasureModel.model_id == row.id)
                    .order_by(models.SemanticMeasureModel.id)
                )
            ).scalars().all()
            return self._model_detail(row, dims, measures)

    async def list_dimensions(
        self,
        *,
        model_key: Optional[str] = None,
        keyword: Optional[str] = None,
        limit: int = 100,
        offset: int = 0,
        tenant_id: Optional[str] = None,
    ) -> Tuple[List[Dict[str, Any]], int]:
        async with self._sf() as session:
            model_id = None
            if model_key:
                # 指定模型时同样遵守"先本租户、再回落全局"，与 get_model 一致
                m = await self._model_row(session, model_key, tenant_id)
                if m is None and tenant_id:
                    m = await self._model_row(session, model_key, "")
                if m is None:
                    return [], 0
                model_id = m.id
            stmt = select(models.SemanticDimensionModel)
            clause = self._visible_dimension_clause(tenant_id)
            if clause is not None:
                stmt = stmt.where(clause)
            if model_id is not None:
                stmt = stmt.where(models.SemanticDimensionModel.model_id == model_id)
            if keyword:
                kw = f"%{keyword}%"
                stmt = stmt.where(
                    or_(
                        models.SemanticDimensionModel.name.like(kw),
                        models.SemanticDimensionModel.dimension_key.like(kw),
                    )
                )
            total = (
                await session.execute(select(func.count()).select_from(stmt.subquery()))
            ).scalar() or 0
            rows = (
                await session.execute(
                    stmt.order_by(models.SemanticDimensionModel.model_id, models.SemanticDimensionModel.id).limit(limit).offset(offset)
                )
            ).scalars().all()
            model_ids = {r.model_id for r in rows}
            key_by_id = dict(
                (
                    await session.execute(
                        select(models.SemanticModelModel.id, models.SemanticModelModel.model_key).where(
                            models.SemanticModelModel.id.in_(model_ids or [0])
                        )
                    )
                ).all()
            )
            items = [
                {
                    "dimension_key": r.dimension_key,
                    "name": r.name,
                    "dim_type": r.dim_type,
                    "expr": r.expr,
                    "time_granularity": r.time_granularity,
                    "description": r.description or "",
                    "status": r.status,
                    "model_key": key_by_id.get(r.model_id, ""),
                }
                for r in rows
            ]
            return items, int(total)

    async def list_measures(
        self,
        *,
        model_key: Optional[str] = None,
        keyword: Optional[str] = None,
        limit: int = 100,
        offset: int = 0,
        tenant_id: Optional[str] = None,
    ) -> Tuple[List[Dict[str, Any]], int]:
        async with self._sf() as session:
            model_id = None
            if model_key:
                m = await self._model_row(session, model_key, tenant_id)
                if m is None and tenant_id:
                    m = await self._model_row(session, model_key, "")
                if m is None:
                    return [], 0
                model_id = m.id
            stmt = select(models.SemanticMeasureModel)
            clause = self._visible_measure_clause(tenant_id)
            if clause is not None:
                stmt = stmt.where(clause)
            if model_id is not None:
                stmt = stmt.where(models.SemanticMeasureModel.model_id == model_id)
            if keyword:
                kw = f"%{keyword}%"
                stmt = stmt.where(
                    or_(
                        models.SemanticMeasureModel.name.like(kw),
                        models.SemanticMeasureModel.measure_key.like(kw),
                    )
                )
            total = (
                await session.execute(select(func.count()).select_from(stmt.subquery()))
            ).scalar() or 0
            rows = (
                await session.execute(
                    stmt.order_by(models.SemanticMeasureModel.model_id, models.SemanticMeasureModel.id).limit(limit).offset(offset)
                )
            ).scalars().all()
            model_ids = {r.model_id for r in rows}
            key_by_id = dict(
                (
                    await session.execute(
                        select(models.SemanticModelModel.id, models.SemanticModelModel.model_key).where(
                            models.SemanticModelModel.id.in_(model_ids or [0])
                        )
                    )
                ).all()
            )
            items = [
                {
                    "measure_key": r.measure_key,
                    "name": r.name,
                    "agg": r.agg,
                    "expr": r.expr,
                    "agg_time_dimension": r.agg_time_dimension or "",
                    "unit": r.unit or "",
                    "description": r.description or "",
                    "status": r.status,
                    "model_key": key_by_id.get(r.model_id, ""),
                }
                for r in rows
            ]
            return items, int(total)

    async def list_metrics(
        self,
        *,
        status: Optional[str] = None,
        metric_type: Optional[str] = None,
        keyword: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
        tenant_id: Optional[str] = None,
    ) -> Tuple[List[Dict[str, Any]], int]:
        async with self._sf() as session:
            stmt = select(models.SemanticMetricModel)
            clause = self._visible_tenant_clause(
                models.SemanticMetricModel.tenant_id, tenant_id
            )
            if clause is not None:
                stmt = stmt.where(clause)
            if status:
                stmt = stmt.where(models.SemanticMetricModel.status == status)
            if metric_type:
                stmt = stmt.where(models.SemanticMetricModel.metric_type == metric_type)
            if keyword:
                kw = f"%{keyword}%"
                stmt = stmt.where(
                    or_(
                        models.SemanticMetricModel.name.like(kw),
                        models.SemanticMetricModel.metric_key.like(kw),
                        models.SemanticMetricModel.aliases.like(kw),
                    )
                )
            total = (
                await session.execute(select(func.count()).select_from(stmt.subquery()))
            ).scalar() or 0
            rows = (
                await session.execute(
                    stmt.order_by(models.SemanticMetricModel.id).limit(limit).offset(offset)
                )
            ).scalars().all()
            return [self._metric_brief(r) for r in rows], int(total)

    async def get_metric(
        self, metric_key: str, *, tenant_id: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        async with self._sf() as session:
            # 与 get_model 同口径：详情按"可见性"取，先本租户、再回落全局（只读全局）
            row = await self._metric_row(session, metric_key, tenant_id)
            if row is None and tenant_id:
                row = await self._metric_row(session, metric_key, "")
            if row is None:
                return None
            payload = self._metric_brief(row)
            # 宿主模型 + 可用维度（P1 信息性展示；血缘图 P2 补充）
            hosts: List[Dict[str, Any]] = []
            if row.metric_type == "simple":
                m = (
                    await session.execute(
                        select(models.SemanticModelModel)
                        .join(
                            models.SemanticMeasureModel,
                            models.SemanticMeasureModel.model_id == models.SemanticModelModel.id,
                        )
                        .where(models.SemanticMeasureModel.measure_key == (row.type_params or {}).get("measure"))
                    )
                ).scalars().first()
                if m is not None:
                    hosts.append({"model_key": m.model_key, "name": m.name})
            payload["host_models"] = hosts
            return payload

    # ---------- 统计 / facets ----------

    async def stats(self, *, tenant_id: Optional[str] = None) -> Dict[str, Any]:
        """统计卡；``tenant_id`` 非 None 时按可见性收敛（全局 + 本租户）。"""
        m_clause = self._visible_tenant_clause(
            models.SemanticModelModel.tenant_id, tenant_id
        )
        k_clause = self._visible_tenant_clause(
            models.SemanticMetricModel.tenant_id, tenant_id
        )
        d_clause = self._visible_dimension_clause(tenant_id)
        s_clause = self._visible_measure_clause(tenant_id)
        async with self._sf() as session:

            def _scoped(stmt, clause):
                return stmt.where(clause) if clause is not None else stmt

            def _group(column, clause):
                return _scoped(select(column, func.count()), clause).group_by(column)

            async def _count(model, clause) -> int:
                return int(
                    (
                        await session.execute(_scoped(select(func.count()).select_from(model), clause))
                    ).scalar()
                    or 0
                )

            metrics_by_status = dict(
                (await session.execute(_group(models.SemanticMetricModel.status, k_clause))).all()
            )
            metrics_by_type = dict(
                (await session.execute(_group(models.SemanticMetricModel.metric_type, k_clause))).all()
            )
            models_by_status = dict(
                (await session.execute(_group(models.SemanticModelModel.status, m_clause))).all()
            )
            return {
                "models": await _count(models.SemanticModelModel, m_clause),
                "metrics": await _count(models.SemanticMetricModel, k_clause),
                "dimensions": await _count(models.SemanticDimensionModel, d_clause),
                "measures": await _count(models.SemanticMeasureModel, s_clause),
                "metrics_by_status": metrics_by_status,
                "metrics_by_type": metrics_by_type,
                "models_by_status": models_by_status,
            }

    async def facets(self, *, tenant_id: Optional[str] = None) -> Dict[str, Any]:
        k_clause = self._visible_tenant_clause(
            models.SemanticMetricModel.tenant_id, tenant_id
        )
        m_clause = self._visible_tenant_clause(
            models.SemanticModelModel.tenant_id, tenant_id
        )
        async with self._sf() as session:

            def _scoped(stmt, clause):
                return stmt.where(clause) if clause is not None else stmt

            types = [
                r[0]
                for r in (
                    await session.execute(
                        _scoped(select(models.SemanticMetricModel.metric_type).distinct(), k_clause)
                    )
                ).all()
            ]
            statuses = [
                r[0]
                for r in (
                    await session.execute(
                        _scoped(select(models.SemanticMetricModel.status).distinct(), k_clause)
                    )
                ).all()
            ]
            model_keys = [
                r[0]
                for r in (
                    await session.execute(
                        _scoped(
                            select(models.SemanticModelModel.model_key).order_by(
                                models.SemanticModelModel.id
                            ),
                            m_clause,
                        )
                    )
                ).all()
            ]
            units = [
                r[0]
                for r in (
                    await session.execute(
                        _scoped(
                            select(models.SemanticMetricModel.unit).distinct().where(
                                models.SemanticMetricModel.unit != ""
                            ),
                            k_clause,
                        )
                    )
                ).all()
            ]
            return {
                "metric_types": types,
                "statuses": statuses,
                "model_keys": model_keys,
                "units": units,
            }

    # ---------- 种子导入（幂等） ----------

    async def import_seed(
        self, seed: Dict[str, Any], *, operator: str = "system"
    ) -> Dict[str, Any]:
        models_imported = models_skipped = metrics_imported = metrics_skipped = 0
        async with self._sf() as session:
            for raw in seed.get("models") or []:
                key = raw.get("model_key") or ""
                if not key:
                    continue
                exists = (
                    await session.execute(
                        select(func.count()).select_from(models.SemanticModelModel).where(
                            models.SemanticModelModel.model_key == key
                        )
                    )
                ).scalar() or 0
                if exists:
                    models_skipped += 1
                    continue
                m = models.SemanticModelModel(
                    scope=raw.get("scope") or "industry",
                    model_key=key,
                    name=raw.get("name") or key,
                    description=raw.get("description") or "",
                    table=raw.get("table") or key,
                    agg_time_dimension=raw.get("agg_time_dimension") or "",
                    entities=raw.get("entities") or [],
                    status=raw.get("status") or "published",
                    source=raw.get("source") or "builtin",
                    created_by=operator,
                )
                session.add(m)
                await session.flush()
                for d in raw.get("dimensions") or []:
                    session.add(
                        models.SemanticDimensionModel(
                            model_id=m.id,
                            dimension_key=d.get("dimension_key") or d.get("name") or "",
                            name=d.get("name") or "",
                            dim_type=d.get("dim_type") or "categorical",
                            expr=d.get("expr") or "",
                            time_granularity=d.get("time_granularity") or "day",
                            description=d.get("description") or "",
                        )
                    )
                for x in raw.get("measures") or []:
                    session.add(
                        models.SemanticMeasureModel(
                            model_id=m.id,
                            measure_key=x.get("measure_key") or x.get("name") or "",
                            name=x.get("name") or "",
                            agg=x.get("agg") or "sum",
                            expr=x.get("expr") or "",
                            agg_time_dimension=x.get("agg_time_dimension") or "",
                            unit=x.get("unit") or "",
                            description=x.get("description") or "",
                        )
                    )
                models_imported += 1

            for raw in seed.get("metrics") or []:
                key = raw.get("metric_key") or ""
                if not key:
                    continue
                exists = (
                    await session.execute(
                        select(func.count()).select_from(models.SemanticMetricModel).where(
                            models.SemanticMetricModel.metric_key == key
                        )
                    )
                ).scalar() or 0
                if exists:
                    metrics_skipped += 1
                    continue
                row = models.SemanticMetricModel(
                    scope=raw.get("scope") or "industry",
                    metric_key=key,
                    name=raw.get("name") or key,
                    metric_type=raw.get("metric_type") or "simple",
                    type_params=raw.get("type_params") or {},
                    aliases=raw.get("aliases") or [],
                    unit=raw.get("unit") or "",
                    description=raw.get("description") or "",
                    scale=float(raw.get("scale") or 1.0),
                    round=int(raw.get("round") or 4),
                    granularities=raw.get("granularities") or [],
                    pop_types=raw.get("pop_types") or [],
                    status=raw.get("status") or "published",
                    source=raw.get("source") or "builtin",
                    created_by=operator,
                )
                session.add(row)
                await session.flush()
                # 版本快照直接取种子 payload（flush 后 ORM 属性如 created_at 可能
                # 触发隐式刷新 IO -> MissingGreenlet，故不经 _metric_brief(row)）
                session.add(
                    models.SemanticMetricVersionModel(
                        metric_id=row.id,
                        version=1,
                        change_type="import",
                        after_json={**raw, "id": row.id, "created_by": operator},
                        operator=operator,
                    )
                )
                metrics_imported += 1
            # 单事务提交：模型 + 指标要么全量成功，要么整体回滚
            # （拆两段 commit 曾导致"模型进了、指标没进"的半截状态）。
            await session.commit()
        return {
            "models_imported": models_imported,
            "models_skipped": models_skipped,
            "metrics_imported": metrics_imported,
            "metrics_skipped": metrics_skipped,
        }

    async def count_models(self) -> int:
        async with self._sf() as session:
            return int(
                (
                    await session.execute(
                        select(func.count()).select_from(models.SemanticModelModel)
                    )
                ).scalar()
                or 0
            )


    # ---------- 写路径：指标（P2 版本与口径审批）----------

    def _metric_brief_from(
        self, defn, *, id, metric_key, status, version, source, operator, created_at=None
    ) -> Dict[str, Any]:
        return {
            "id": id,
            "metric_key": metric_key,
            "name": defn.get("name") or metric_key,
            "metric_type": defn.get("metric_type") or "simple",
            "type_params": dict(defn.get("type_params") or {}),
            "aliases": list(defn.get("aliases") or []),
            "unit": defn.get("unit") or "",
            "description": defn.get("description") or "",
            "scale": float(defn.get("scale") or 1.0),
            "round": int(defn.get("round") or 4),
            "granularities": list(defn.get("granularities") or []),
            "pop_types": list(defn.get("pop_types") or []),
            "status": status,
            "version": version,
            "source": source,
            "owner": defn.get("owner") or "",
            "created_at": created_at,
            "updated_at": created_at,
        }

    async def _gather_metric_defs(
        self,
        session,
        *,
        include_key: Optional[str] = None,
        include_defn: Optional[Dict[str, Any]] = None,
        tenant_id: Optional[str] = None,
    ) -> Dict[str, Dict[str, Any]]:
        """发布校验用的引用域：全局 ∪ 本租户（可见性），且租户同名条目覆盖全局。"""
        stmt = select(models.SemanticMetricModel)
        clause = self._visible_tenant_clause(
            models.SemanticMetricModel.tenant_id, tenant_id
        )
        if clause is not None:
            stmt = stmt.where(clause)
        stmt = stmt.order_by(
            models.SemanticMetricModel.tenant_id, models.SemanticMetricModel.id
        )
        rows = (await session.execute(stmt)).scalars().all()
        out: Dict[str, Dict[str, Any]] = {}
        for r in rows:
            b = self._metric_brief(r)
            out[r.metric_key] = {
                "metric_type": b["metric_type"],
                "type_params": b["type_params"],
                "status": b["status"],
            }
        if include_key is not None and include_defn is not None:
            out[include_key] = {
                "metric_type": include_defn["metric_type"],
                "type_params": include_defn["type_params"],
                "status": include_defn.get("status", DRAFT),
            }
        return out

    async def _gather_measure_keys(
        self, session, *, tenant_id: Optional[str] = None
    ) -> Set[str]:
        stmt = select(models.SemanticMeasureModel.measure_key)
        clause = self._visible_measure_clause(tenant_id)
        if clause is not None:
            stmt = stmt.where(clause)
        rows = (await session.execute(stmt)).scalars().all()
        return set(rows)

    async def create_metric_draft(
        self,
        defn: Dict[str, Any],
        *,
        operator: str = "system",
        tenant_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """起草指标。``tenant_id`` 非 None 时**强制覆盖**载荷里的归属 —— 租户归属不该由
        请求体自己说了算（否则"我在 body 里写 tenant_id='' 就能改全局"）。"""
        async with self._sf() as session:
            scope = defn.get("scope") or "industry"
            tenant_id = (
                (tenant_id or "").strip()
                if tenant_id is not None
                else (defn.get("tenant_id") or "")
            )
            key = defn.get("metric_key") or derive_metric_key(defn)
            base, n = key, 2
            while True:
                exists = (
                    await session.execute(
                        select(func.count())
                        .select_from(models.SemanticMetricModel)
                        .where(
                            models.SemanticMetricModel.scope == scope,
                            models.SemanticMetricModel.tenant_id == tenant_id,
                            models.SemanticMetricModel.metric_key == key,
                        )
                    )
                ).scalar() or 0
                if not exists:
                    break
                key = f"{base}_{n}"
                n += 1
            row = models.SemanticMetricModel(
                scope=scope,
                tenant_id=tenant_id,
                metric_key=key,
                name=defn.get("name") or key,
                metric_type=defn.get("metric_type") or "simple",
                type_params=defn.get("type_params") or {},
                aliases=defn.get("aliases") or [],
                unit=defn.get("unit") or "",
                description=defn.get("description") or "",
                scale=float(defn.get("scale") or 1.0),
                round=int(defn.get("round") or 4),
                granularities=defn.get("granularities") or [],
                pop_types=defn.get("pop_types") or [],
                owner=defn.get("owner") or "",
                status=DRAFT,
                version=1,
                source="user",
                created_by=operator,
                updated_by=operator,
            )
            session.add(row)
            await session.flush()
            core = metric_core_defn(
                self._metric_brief_from(
                    defn, id=row.id, metric_key=key, status=DRAFT,
                    version=1, source="user", operator=operator,
                )
            )
            session.add(
                models.SemanticMetricVersionModel(
                    metric_id=row.id, version=1, change_type="create",
                    after_json=core, operator=operator,
                )
            )
            await session.commit()
            return self._metric_brief_from(
                defn, id=row.id, metric_key=key, status=DRAFT,
                version=1, source="user", operator=operator,
                created_at=datetime.now().isoformat(),
            )

    async def update_metric(
        self,
        metric_key: str,
        defn: Dict[str, Any],
        *,
        operator: str = "system",
        tenant_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        async with self._sf() as session:
            row = await self._metric_row(session, metric_key, tenant_id)
            if row is None:
                return None
            if row.status not in (DRAFT, REVIEW):
                raise ValueError(
                    f"只能编辑草稿/待审指标（当前 {row.status}）；"
                    f"已发布/已废弃请先废弃或基于新版本重起草"
                )
            before = metric_core_defn(self._metric_brief(row))
            row.name = defn.get("name") or row.name
            row.metric_type = defn.get("metric_type") or row.metric_type
            row.type_params = defn.get("type_params") or row.type_params
            row.aliases = defn.get("aliases") or row.aliases
            row.unit = defn.get("unit") or ""
            row.description = defn.get("description") or ""
            row.scale = float(defn.get("scale") or row.scale or 1.0)
            row.round = int(defn.get("round") or row.round or 4)
            row.granularities = defn.get("granularities") or row.granularities
            row.pop_types = defn.get("pop_types") or row.pop_types
            row.owner = defn.get("owner") or row.owner
            row.updated_by = operator
            after = metric_core_defn(self._metric_brief(row))
            session.add(
                models.SemanticMetricVersionModel(
                    metric_id=row.id, version=row.version, change_type="update",
                    before_json=before, after_json=after, operator=operator,
                )
            )
            await session.commit()
            await session.refresh(row)
            return self._metric_brief(row)

    async def submit_metric_review(
        self,
        metric_key: str,
        *,
        operator: str = "system",
        tenant_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        async with self._sf() as session:
            row = await self._metric_row(session, metric_key, tenant_id)
            if row is None:
                return None
            if not can_transition(row.status, REVIEW):
                raise ValueError(f"非法状态转移：{row.status} -> {REVIEW}")
            row.status = REVIEW
            row.updated_by = operator
            session.add(
                models.SemanticMetricVersionModel(
                    metric_id=row.id, version=row.version, change_type="submit",
                    after_json=metric_core_defn(self._metric_brief(row)),
                    operator=operator,
                )
            )
            await session.commit()
            await session.refresh(row)
            return self._metric_brief(row)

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
        async with self._sf() as session:
            row = await self._metric_row(session, metric_key, tenant_id)
            if row is None:
                return {"ok": False, "error": "not_found"}
            if not can_transition(row.status, PUBLISHED):
                return {"ok": False, "error": "illegal_transition", "current": row.status}
            defn = metric_core_defn(self._metric_brief(row))
            all_defs = await self._gather_metric_defs(
                session, include_key=row.metric_key, include_defn=defn, tenant_id=tenant_id
            )
            measure_keys = await self._gather_measure_keys(session, tenant_id=tenant_id)
            # PRD 5.9 闭环：把"待发布指标"并入 base 层构造副本层，使 ④ SQL dry-run / ⑥ 试跑
            # 能真正编译并试跑该指标（运行时层此刻尚未包含它）；构造失败则回落 base 层（降级 warning）。
            merged_layer = build_layer_with_metric(layer, self._metric_brief(row))
            result = await validate_metric_definition(
                defn,
                metric_key=row.metric_key,
                all_metric_defs=all_defs,
                measure_keys=measure_keys,
                layer=merged_layer or layer,
                engine=engine,
                deep=deep,
            )
            if not result.passed:
                return {"ok": False, "validation": result.to_dict()}
            before = defn
            row.status = PUBLISHED
            row.version = row.version + 1
            row.updated_by = operator
            row.approved_by = approved_by
            # 落库 yaml_defn（PRD 5.9：发布指标生成 manifest 兼容口径 dict，供 KB 重建与可观测）
            row.yaml_defn = metric_to_yaml_defn(self._metric_brief(row))
            after = metric_core_defn(self._metric_brief(row))
            session.add(
                models.SemanticMetricVersionModel(
                    metric_id=row.id, version=row.version, change_type="publish",
                    before_json=before, after_json=after,
                    operator=operator, approved_by=approved_by,
                )
            )
            await session.commit()
            await session.refresh(row)
            return {"ok": True, "metric": self._metric_brief(row), "version": row.version}

    async def deprecate_metric(
        self,
        metric_key: str,
        *,
        operator: str = "system",
        tenant_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        async with self._sf() as session:
            row = await self._metric_row(session, metric_key, tenant_id)
            if row is None:
                return None
            if not can_transition(row.status, DEPRECATED):
                raise ValueError(f"非法状态转移：{row.status} -> {DEPRECATED}")
            row.status = DEPRECATED
            row.version = row.version + 1
            row.updated_by = operator
            session.add(
                models.SemanticMetricVersionModel(
                    metric_id=row.id, version=row.version, change_type="deprecate",
                    after_json=metric_core_defn(self._metric_brief(row)),
                    operator=operator,
                )
            )
            await session.commit()
            await session.refresh(row)
            return self._metric_brief(row)

    async def rollback_metric(
        self,
        metric_key: str,
        version: int,
        *,
        operator: str = "system",
        approved_by: str = "",
        tenant_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        async with self._sf() as session:
            row = await self._metric_row(session, metric_key, tenant_id)
            if row is None:
                return None
            # 同一 revision 可能有多条审计（create v1 / submit v1 —— submit 不涨版本号）；
            # 回滚目标是「该版本最终的口径」，取该 version 下最新一条快照。
            vid = (
                await session.execute(
                    select(models.SemanticMetricVersionModel)
                    .where(
                        models.SemanticMetricVersionModel.metric_id == row.id,
                        models.SemanticMetricVersionModel.version == version,
                    )
                    .order_by(models.SemanticMetricVersionModel.id.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if vid is None:
                return None
            before = metric_core_defn(self._metric_brief(row))
            restored = vid.after_json or {}
            row.name = restored.get("name") or row.name
            row.metric_type = restored.get("metric_type") or row.metric_type
            row.type_params = restored.get("type_params") or row.type_params
            row.aliases = restored.get("aliases") or row.aliases
            row.unit = restored.get("unit") or ""
            row.description = restored.get("description") or ""
            row.scale = float(restored.get("scale") or row.scale or 1.0)
            row.round = int(restored.get("round") or row.round or 4)
            row.granularities = restored.get("granularities") or row.granularities
            row.pop_types = restored.get("pop_types") or row.pop_types
            row.owner = restored.get("owner") or row.owner
            row.status = PUBLISHED
            row.version = row.version + 1
            row.updated_by = operator
            row.approved_by = approved_by
            after = metric_core_defn(self._metric_brief(row))
            session.add(
                models.SemanticMetricVersionModel(
                    metric_id=row.id, version=row.version, change_type="rollback",
                    before_json=before, after_json=after,
                    operator=operator, approved_by=approved_by,
                )
            )
            await session.commit()
            await session.refresh(row)
            return self._metric_brief(row)

    async def list_metric_versions(
        self, metric_key: str, *, tenant_id: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        async with self._sf() as session:
            row = await self._metric_row(session, metric_key, tenant_id)
            if row is None and tenant_id:
                row = await self._metric_row(session, metric_key, "")  # 回落全局（只读）
            if row is None:
                return []
            mid = row.id
            rows = (
                await session.execute(
                    select(models.SemanticMetricVersionModel)
                    .where(models.SemanticMetricVersionModel.metric_id == mid)
                    .order_by(models.SemanticMetricVersionModel.version)
                )
            ).scalars().all()
            return [
                {
                    "version": v.version,
                    "change_type": v.change_type,
                    "operator": v.operator,
                    "approved_by": v.approved_by or "",
                    "created_at": v.created_at.isoformat() if v.created_at else None,
                    "after_json": v.after_json,
                }
                for v in rows
            ]

    async def get_metric_version(
        self, metric_key: str, version: int, *, tenant_id: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        async with self._sf() as session:
            row = await self._metric_row(session, metric_key, tenant_id)
            if row is None and tenant_id:
                row = await self._metric_row(session, metric_key, "")  # 回落全局（只读）
            if row is None:
                return None
            mid = row.id
            v = (
                await session.execute(
                    select(models.SemanticMetricVersionModel)
                    .where(
                        models.SemanticMetricVersionModel.metric_id == mid,
                        models.SemanticMetricVersionModel.version == version,
                    )
                    .order_by(models.SemanticMetricVersionModel.id.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if v is None:
                return None
            return {
                "version": v.version,
                "change_type": v.change_type,
                "operator": v.operator,
                "approved_by": v.approved_by or "",
                "created_at": v.created_at.isoformat() if v.created_at else None,
                "after_json": v.after_json,
            }

    async def list_all_metric_defs(
        self, *, tenant_id: Optional[str] = None
    ) -> Dict[str, Dict[str, Any]]:
        """引用校验的**取值域**：全局 ∪ 本租户（可见性，不是归属）。

        刻意用可见性而非归属：租户新指标引用一个**全局** measure 是合法的，若按归属收窄，
        校验会把它判成"引用不存在"。排序上全局在前、租户在后，让同名条目由租户覆盖 ——
        这正是 overlay 的语义（租户条目优先）。
        """
        async with self._sf() as session:
            stmt = select(models.SemanticMetricModel)
            clause = self._visible_tenant_clause(
                models.SemanticMetricModel.tenant_id, tenant_id
            )
            if clause is not None:
                stmt = stmt.where(clause)
            stmt = stmt.order_by(models.SemanticMetricModel.tenant_id, models.SemanticMetricModel.id)
            rows = (await session.execute(stmt)).scalars().all()
            return {
                r.metric_key: {
                    "metric_type": r.metric_type,
                    "type_params": dict(r.type_params or {}),
                    "status": r.status,
                    "tenant_id": getattr(r, "tenant_id", "") or "",
                }
                for r in rows
            }

    async def list_all_measure_keys(
        self, *, tenant_id: Optional[str] = None
    ) -> Set[str]:
        """同上：度量的引用取值域 = 全局 ∪ 本租户（经宿主模型收敛）。"""
        async with self._sf() as session:
            stmt = select(models.SemanticMeasureModel.measure_key)
            clause = self._visible_measure_clause(tenant_id)
            if clause is not None:
                stmt = stmt.where(clause)
            rows = (await session.execute(stmt)).scalars().all()
            return set(rows)

    async def get_metric_def(
        self, metric_key: str, *, tenant_id: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        async with self._sf() as session:
            row = await self._metric_row(session, metric_key, tenant_id)
            if row is None and tenant_id:
                row = await self._metric_row(session, metric_key, "")  # 回落全局（只读）
            if row is None:
                return None
            return metric_core_defn(self._metric_brief(row))

    # ---------- 写路径：维度（P2，与指标对称）----------

    async def _dimension_brief(self, session, row) -> Dict[str, Any]:
        model_key = await self._dimension_model_key(session, getattr(row, "model_id", None))
        return {
            "id": row.id,
            "dimension_key": row.dimension_key,
            "name": row.name,
            "dim_type": row.dim_type,
            "expr": row.expr,
            "time_granularity": row.time_granularity,
            "description": row.description or "",
            "status": row.status,
            "version": row.version,
            "model_key": model_key,
            "model_id": row.model_id,
            "approved_by": row.approved_by or "",
            "created_at": row.created_at.isoformat() if row.created_at else None,
            "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        }

    async def _dimension_model_key(self, session, model_id: Optional[int]) -> str:
        if not model_id:
            return ""
        return (
            await session.execute(
                select(models.SemanticModelModel.model_key).where(
                    models.SemanticModelModel.id == model_id
                )
            )
        ).scalar_one_or_none() or ""

    async def _dimension_core(self, session, row) -> Dict[str, Any]:
        """只取口径核心字段（不含 created_at/updated_at）。

        写方法在改完 status/version 后用它落版本快照：核心字段无 server_default/onupdate，
        flush 后仍保留在内存，读取不触发隐式 IO；而时间戳列会被 onupdate 过期，
        此时连同 model_key 子查询（会触发 autoflush）一起读会抛 MissingGreenlet。
        """
        return dimension_core_defn(
            {
                "dimension_key": row.dimension_key,
                "name": row.name,
                "dim_type": row.dim_type,
                "expr": row.expr,
                "time_granularity": row.time_granularity,
                "description": row.description or "",
                "model_key": await self._dimension_model_key(
                    session, getattr(row, "model_id", None)
                ),
            }
        )

    def _dimension_brief_from(self, defn, *, id, model_id, dimension_key, model_key, status, version, created_at=None):
        return {
            "id": id,
            "dimension_key": dimension_key,
            "name": defn.get("name") or dimension_key,
            "dim_type": defn.get("dim_type") or "categorical",
            "expr": defn.get("expr") or "",
            "time_granularity": defn.get("time_granularity") or "day",
            "description": defn.get("description") or "",
            "status": status,
            "version": version,
            "model_key": model_key,
            "model_id": model_id,
            "created_at": created_at,
            "updated_at": created_at,
        }

    async def create_dimension_draft(
        self,
        defn: Dict[str, Any],
        *,
        operator: str = "system",
        tenant_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """起草维度。维度的租户归属**继承宿主模型**，所以这里没有 tenant_id 入参可选：
        宿主模型只能落在调用方可见的（全局 + 本租户）模型上；``tenant_id`` 非 None 时
        进一步要求宿主模型**恰好**属于该租户 —— 否则租户就能往全局模型上挂自己的维度。"""
        async with self._sf() as session:
            model_key = defn.get("model_key") or ""
            stmt = select(models.SemanticModelModel).where(
                models.SemanticModelModel.model_key == model_key
            )
            clause = (
                self._owner_tenant_clause(
                    models.SemanticModelModel.tenant_id, tenant_id
                )
                if tenant_id is not None
                else None
            )
            if clause is not None:
                stmt = stmt.where(clause)
            model = (await session.execute(stmt)).scalar_one_or_none()
            if model is None:
                raise ValueError(
                    f"维度所属语义模型不存在或不属于当前租户：{model_key}"
                )
            key = defn.get("dimension_key") or derive_dimension_key(defn)
            base, n = key, 2
            while True:
                exists = (
                    await session.execute(
                        select(func.count())
                        .select_from(models.SemanticDimensionModel)
                        .where(
                            models.SemanticDimensionModel.model_id == model.id,
                            models.SemanticDimensionModel.dimension_key == key,
                        )
                    )
                ).scalar() or 0
                if not exists:
                    break
                key = f"{base}_{n}"
                n += 1
            row = models.SemanticDimensionModel(
                model_id=model.id,
                dimension_key=key,
                name=defn.get("name") or key,
                dim_type=defn.get("dim_type") or "categorical",
                expr=defn.get("expr") or "",
                time_granularity=defn.get("time_granularity") or "day",
                description=defn.get("description") or "",
                status=DRAFT,
                version=1,
            )
            session.add(row)
            await session.flush()
            core = dimension_core_defn(
                self._dimension_brief_from(
                    defn, id=row.id, model_id=model.id, dimension_key=key,
                    model_key=model_key, status=DRAFT, version=1,
                )
            )
            session.add(
                models.SemanticDimensionVersionModel(
                    dimension_id=row.id, version=1, change_type="create",
                    after_json=core, operator=operator,
                )
            )
            await session.commit()
            return self._dimension_brief_from(
                defn, id=row.id, model_id=model.id, dimension_key=key,
                model_key=model_key, status=DRAFT, version=1,
                created_at=datetime.now().isoformat(),
            )

    async def update_dimension(
        self,
        dimension_key: str,
        defn: Dict[str, Any],
        *,
        operator: str = "system",
        tenant_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        async with self._sf() as session:
            row = await self._dimension_row(session, dimension_key, tenant_id)
            if row is None:
                return None
            if row.status not in (DRAFT, REVIEW):
                raise ValueError(
                    f"只能编辑草稿/待审维度（当前 {row.status}）；"
                    f"已发布/已废弃请先废弃或基于新版本重起草"
                )
            before = await self._dimension_core(session, row)
            row.name = defn.get("name") or row.name
            row.dim_type = defn.get("dim_type") or row.dim_type
            row.expr = defn.get("expr") or row.expr
            row.time_granularity = defn.get("time_granularity") or row.time_granularity
            row.description = defn.get("description") or ""
            after = await self._dimension_core(session, row)
            session.add(
                models.SemanticDimensionVersionModel(
                    dimension_id=row.id, version=row.version, change_type="update",
                    before_json=before, after_json=after, operator=operator,
                )
            )
            await session.commit()
            await session.refresh(row)
            return await self._dimension_brief(session, row)

    async def submit_dimension_review(
        self,
        dimension_key: str,
        *,
        operator: str = "system",
        tenant_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        async with self._sf() as session:
            row = await self._dimension_row(session, dimension_key, tenant_id)
            if row is None:
                return None
            if not can_transition(row.status, REVIEW):
                raise ValueError(f"非法状态转移：{row.status} -> {REVIEW}")
            row.status = REVIEW
            session.add(
                models.SemanticDimensionVersionModel(
                    dimension_id=row.id, version=row.version, change_type="submit",
                    after_json=await self._dimension_core(session, row),
                    operator=operator,
                )
            )
            await session.commit()
            await session.refresh(row)
            return await self._dimension_brief(session, row)

    async def publish_dimension(
        self,
        dimension_key: str,
        *,
        operator: str = "system",
        approved_by: str = "",
        tenant_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        async with self._sf() as session:
            row = await self._dimension_row(session, dimension_key, tenant_id)
            if row is None:
                return {"ok": False, "error": "not_found"}
            if not can_transition(row.status, PUBLISHED):
                return {"ok": False, "error": "illegal_transition", "current": row.status}
            defn = await self._dimension_core(session, row)
            result = validate_dimension_definition(defn)
            if not result.passed:
                return {"ok": False, "validation": result.to_dict()}
            row.status = PUBLISHED
            row.version = row.version + 1
            row.approved_by = approved_by
            after = await self._dimension_core(session, row)
            session.add(
                models.SemanticDimensionVersionModel(
                    dimension_id=row.id, version=row.version, change_type="publish",
                    after_json=after, operator=operator, approved_by=approved_by,
                )
            )
            await session.commit()
            await session.refresh(row)
            return {"ok": True, "dimension": await self._dimension_brief(session, row), "version": row.version}

    async def deprecate_dimension(
        self,
        dimension_key: str,
        *,
        operator: str = "system",
        tenant_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        async with self._sf() as session:
            row = await self._dimension_row(session, dimension_key, tenant_id)
            if row is None:
                return None
            if not can_transition(row.status, DEPRECATED):
                raise ValueError(f"非法状态转移：{row.status} -> {DEPRECATED}")
            row.status = DEPRECATED
            row.version = row.version + 1
            session.add(
                models.SemanticDimensionVersionModel(
                    dimension_id=row.id, version=row.version, change_type="deprecate",
                    after_json=await self._dimension_core(session, row),
                    operator=operator,
                )
            )
            await session.commit()
            await session.refresh(row)
            return await self._dimension_brief(session, row)

    async def rollback_dimension(
        self,
        dimension_key: str,
        version: int,
        *,
        operator: str = "system",
        approved_by: str = "",
        tenant_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        async with self._sf() as session:
            row = await self._dimension_row(session, dimension_key, tenant_id)
            if row is None:
                return None
            # 同 metric：同一 revision 可能有多条审计（create v1 / submit v1），
            # 取该 version 下最新一条快照作为回滚目标。
            vid = (
                await session.execute(
                    select(models.SemanticDimensionVersionModel)
                    .where(
                        models.SemanticDimensionVersionModel.dimension_id == row.id,
                        models.SemanticDimensionVersionModel.version == version,
                    )
                    .order_by(models.SemanticDimensionVersionModel.id.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if vid is None:
                return None
            before = await self._dimension_core(session, row)
            restored = vid.after_json or {}
            row.name = restored.get("name") or row.name
            row.dim_type = restored.get("dim_type") or row.dim_type
            row.expr = restored.get("expr") or row.expr
            row.time_granularity = restored.get("time_granularity") or row.time_granularity
            row.description = restored.get("description") or ""
            row.status = PUBLISHED
            row.version = row.version + 1
            row.approved_by = approved_by
            after = await self._dimension_core(session, row)
            session.add(
                models.SemanticDimensionVersionModel(
                    dimension_id=row.id, version=row.version, change_type="rollback",
                    before_json=before, after_json=after,
                    operator=operator, approved_by=approved_by,
                )
            )
            await session.commit()
            await session.refresh(row)
            return await self._dimension_brief(session, row)

    async def list_dimension_versions(
        self, dimension_key: str, *, tenant_id: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        async with self._sf() as session:
            row = await self._dimension_row(session, dimension_key, tenant_id)
            if row is None and tenant_id:
                row = await self._dimension_row(session, dimension_key, "")  # 回落全局
            if row is None:
                return []
            did = row.id
            rows = (
                await session.execute(
                    select(models.SemanticDimensionVersionModel)
                    .where(models.SemanticDimensionVersionModel.dimension_id == did)
                    .order_by(models.SemanticDimensionVersionModel.version)
                )
            ).scalars().all()
            return [
                {
                    "version": v.version,
                    "change_type": v.change_type,
                    "operator": v.operator,
                    "approved_by": v.approved_by or "",
                    "created_at": v.created_at.isoformat() if v.created_at else None,
                    "after_json": v.after_json,
                }
                for v in rows
            ]

    async def get_dimension_def(
        self, dimension_key: str, *, tenant_id: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        async with self._sf() as session:
            row = await self._dimension_row(session, dimension_key, tenant_id)
            if row is None and tenant_id:
                row = await self._dimension_row(session, dimension_key, "")  # 回落全局
            if row is None:
                return None
            return await self._dimension_core(session, row)


class SqlSemanticPublishedRepository:
    """语义层发布快照 MySQL 实现（混合方案）。

    - get_latest_published：先取该租户 published 的最新版本；无则回落全局(tenant_id='')。
    - 排序 `tenant_id DESC, version DESC, id DESC`：非空 tenant_id 排在 "" 之前，
      故同一次查询即可实现「租户专属优先、其次版本最新」。
    - mode 区分 full（整份快照）/ overlay（差异条目）；链式叠加在语义层完成。
    """

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    async def add(self, rec: SemanticPublishedData) -> SemanticPublishedData:
        async with self._sf() as session:
            obj = models.SemanticPublishedModel(
                tenant_id=rec.tenant_id,
                version=rec.version,
                state=rec.state,
                mode=rec.mode or "full",
                payload=dict(rec.payload or {}),
                created_by=rec.created_by,
                published_at=func.now() if rec.state == "published" else None,
                approved_by=rec.approved_by or "",
                rejected_by=rec.rejected_by or "",
                reject_reason=rec.reject_reason or "",
            )
            session.add(obj)
            await session.commit()
            await session.refresh(obj)
            return SemanticPublishedData.from_orm_row(obj)

    async def get(self, snapshot_id: int) -> Optional[SemanticPublishedData]:
        async with self._sf() as session:
            row = await session.get(models.SemanticPublishedModel, snapshot_id)
            return SemanticPublishedData.from_orm_row(row) if row is not None else None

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
        async with self._sf() as session:
            row = await session.get(models.SemanticPublishedModel, snapshot_id)
            if row is None:
                return None
            row.state = state
            if state == "published":
                if row.published_at is None:
                    row.published_at = func.now()
                if approved_by:
                    row.approved_by = approved_by
                elif operator:
                    row.approved_by = operator
            elif state == "deprecated":
                # 废弃沿用审批人信息；不清除
                pass
            elif state == "draft" and (rejected_by or reject_reason):
                # 驳回到草稿：记录驳回人 / 原因（便于审计与重新提交）
                if rejected_by:
                    row.rejected_by = rejected_by
                if reject_reason:
                    row.reject_reason = reject_reason
            await session.commit()
            # 铁律：commit 后必须 refresh 再出参，否则读 server 端列会 MissingGreenlet
            await session.refresh(row)
            return SemanticPublishedData.from_orm_row(row)

    async def get_latest_published(self, *, tenant_id: str) -> Optional[SemanticPublishedData]:
        async with self._sf() as session:
            stmt = select(models.SemanticPublishedModel).where(
                models.SemanticPublishedModel.state == "published"
            )
            if tenant_id:
                stmt = stmt.where(
                    or_(
                        models.SemanticPublishedModel.tenant_id == tenant_id,
                        models.SemanticPublishedModel.tenant_id == "",
                    )
                )
            else:
                stmt = stmt.where(models.SemanticPublishedModel.tenant_id == "")
            stmt = stmt.order_by(
                models.SemanticPublishedModel.tenant_id.desc(),
                models.SemanticPublishedModel.version.desc(),
                models.SemanticPublishedModel.id.desc(),
            ).limit(1)
            row = (await session.execute(stmt)).scalars().first()
            return SemanticPublishedData.from_orm_row(row) if row is not None else None

    async def list_for(
        self, *, tenant_id: Optional[str] = None, limit: int = 100, visible_scope: bool = False
    ) -> List[SemanticPublishedData]:
        async with self._sf() as session:
            stmt = (
                select(models.SemanticPublishedModel)
                .order_by(models.SemanticPublishedModel.version.desc(), models.SemanticPublishedModel.id.desc())
                .limit(max(limit, 1))
            )
            if visible_scope:
                # 读作用域：None=全量 / 空串=仅全局 / 具体 id=全局+该租户
                clause = SqlSemanticRegistryRepository._visible_tenant_clause(
                    models.SemanticPublishedModel.tenant_id, tenant_id
                )
                if clause is not None:
                    stmt = stmt.where(clause)
            else:
                stmt = stmt.where(models.SemanticPublishedModel.tenant_id == (tenant_id or ""))
            rows = (await session.execute(stmt)).scalars().all()
            return [SemanticPublishedData.from_orm_row(r) for r in rows]

    async def count_for(self, *, tenant_id: str) -> int:
        async with self._sf() as session:
            return int(
                (
                    await session.execute(
                        select(func.count())
                        .select_from(models.SemanticPublishedModel)
                        .where(models.SemanticPublishedModel.tenant_id == (tenant_id or ""))
                    )
                ).scalar()
                or 0
            )

    async def delete(self, *, tenant_id: str, version: int) -> bool:
        async with self._sf() as session:
            result = await session.execute(
                delete(models.SemanticPublishedModel).where(
                    models.SemanticPublishedModel.tenant_id == (tenant_id or ""),
                    models.SemanticPublishedModel.version == version,
                )
            )
            await session.commit()
            return bool(result.rowcount)

    async def count(self) -> int:
        async with self._sf() as session:
            return int(
                (
                    await session.execute(
                        select(func.count()).select_from(models.SemanticPublishedModel)
                    )
                ).scalar()
                or 0
            )
