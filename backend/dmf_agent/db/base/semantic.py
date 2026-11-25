"""仓储层协议（接口）。

上层（Agent 节点 / 服务层）只依赖这些 Protocol，
具体实现有 SQL（MySQL）与内存两种，由 db.factory 按配置装配，
保证 MySQL 不可用时框架仍可运行（降级模式）。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Protocol, Set

from dmf_agent.schemas.metrics import MetricData
from dmf_agent.schemas.semantic_publish import SemanticPublishedData




class MetricRepository(Protocol):
    """指标元数据仓储（迁移自老系统 metadata/hm_meta 指标定义）。"""

    async def find_by_name_or_code(self, name_or_code: str) -> Optional[MetricData]: ...

    async def search(self, keyword: Optional[str] = None, limit: int = 20) -> List[MetricData]: ...

    async def list_all(self) -> List[MetricData]: ...

    async def upsert_many(self, metrics: List[MetricData]) -> int: ...


class SemanticRegistryRepository(Protocol):
    """语义注册中心仓储（只读 + 种子导入 + 版本与口径审批）。

    租户口径（**读得到 ≠ 改得动**，两套语义刻意分开）
    ------------------------------------------------
    - **可见性**（列表 / 详情 / 统计 / facets）：``tenant_id=None`` 不过滤（系统全量视角）；
      ``""`` 仅全局条目；``"t"`` = 全局 ∪ 本租户（全局对租户**只读**）。
    - **归属**（写 / 按 key 精确定位）：``tenant_id=None`` 为历史行为（任意行）；
      否则要求**恰好**属于该租户 —— 于是"租户改到了全局定义"在仓储层就是定位失败
      （上层 404），而不是指望每个调用点都记得校验。
    - ``semantic_models`` / ``semantic_metrics`` 自带 ``tenant_id``；
      ``semantic_dimensions`` / ``semantic_measures`` 无该列，租户归属**继承宿主模型**。

    一个例外：``list_all_metric_defs`` / ``list_all_measure_keys`` 是**引用校验的取值域**，
    必须走可见性（全局 ∪ 本租户）而非归属 —— 否则租户指标引用全局 measure 会被判成
    "引用不存在"。
    """

    async def list_models(
        self,
        *,
        status: Optional[str] = None,
        keyword: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
        tenant_id: Optional[str] = None,
    ) -> tuple[List[Dict[str, Any]], int]:
        """语义模型列表（含维度 / 度量计数）；tenant_id 按可见性收敛。"""
        ...

    async def get_model(
        self, model_key: str, *, tenant_id: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        """语义模型详情（含 entities / dimensions / measures 全量）。"""
        ...

    async def list_dimensions(
        self,
        *,
        model_key: Optional[str] = None,
        keyword: Optional[str] = None,
        limit: int = 100,
        offset: int = 0,
        tenant_id: Optional[str] = None,
    ) -> tuple[List[Dict[str, Any]], int]:
        """维度列表（可按模型过滤）；租户归属经宿主模型收敛。"""
        ...

    async def list_measures(
        self,
        *,
        model_key: Optional[str] = None,
        keyword: Optional[str] = None,
        limit: int = 100,
        offset: int = 0,
        tenant_id: Optional[str] = None,
    ) -> tuple[List[Dict[str, Any]], int]:
        """度量列表（可按模型过滤）；租户归属经宿主模型收敛。"""
        ...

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
        """指标列表（keyword 命中 name / metric_key / aliases）；按可见性收敛。"""
        ...

    async def get_metric(
        self, metric_key: str, *, tenant_id: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        """指标详情（含宿主模型与可用维度）；tenant_id 按可见性收敛。"""
        ...

    async def stats(self, *, tenant_id: Optional[str] = None) -> Dict[str, Any]:
        """统计卡（模型 / 指标 / 维度 / 度量数 + 状态 / 类型分布）；按可见性收敛。"""
        ...

    async def facets(self, *, tenant_id: Optional[str] = None) -> Dict[str, Any]:
        """过滤选项（类型 / 状态 / 模型 key / 单位）；按可见性收敛。"""
        ...

    async def import_seed(self, seed: Dict[str, Any], *, operator: str = "system") -> Dict[str, Any]:
        """幂等导入种子：按 (scope=industry, key) 去重，已存在跳过。

        返回 {"models_imported": n, "metrics_imported": n,
              "models_skipped": n, "metrics_skipped": n}。
        """
        ...

    async def count_models(self) -> int:
        """模型总数（启动时判断是否需要灌种子）。"""
        ...

    # ---------- 写路径（P2：版本与口径审批）----------

    async def create_metric_draft(
        self,
        defn: Dict[str, Any],
        *,
        operator: str = "system",
        tenant_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """新建指标草稿（status=draft, version=1），返回创建后的 brief。

        重复 metric_key 自动追加后缀（唯一性是 (scope, tenant_id, key)，
        所以同 key 在别租户下可以存在 —— 这正是"租户覆盖全局"的机制）；
        口径校验在 publish 阶段执行。``tenant_id`` 非 None 时**强制覆盖**载荷里的归属。
        """
        ...

    async def update_metric(
        self,
        metric_key: str,
        defn: Dict[str, Any],
        *,
        operator: str = "system",
        tenant_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """编辑指标（仅 draft/review 可编辑；published/deprecated 需先废弃）。

        返回更新后的 brief；不存在返回 None；非法状态抛 ValueError。
        ``tenant_id`` 非 None 时按**归属**定位（改不到全局条目）。
        """
        ...

    async def submit_metric_review(
        self,
        metric_key: str,
        *,
        operator: str = "system",
        tenant_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """草稿提交审核（draft -> review）；按归属定位。"""
        ...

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
        """审批发布（draft/review -> published）；按归属定位。

        返回 {"ok", "metric"?, "validation"?, "error"?}：
        - ok=False, error="not_found"       指标不存在
        - ok=False, error="illegal_transition" 当前状态不可发布
        - ok=False, validation=<结果>       六道校验未通过
        - ok=True,  metric=<brief>          发布成功（version 自增）
        """
        ...

    async def deprecate_metric(
        self,
        metric_key: str,
        *,
        operator: str = "system",
        tenant_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """废弃（published/review -> deprecated，version 自增）；按归属定位。"""
        ...

    async def rollback_metric(
        self,
        metric_key: str,
        version: int,
        *,
        operator: str = "system",
        approved_by: str = "",
        tenant_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """回滚到指定版本（产生新版本，status=published）；按归属定位。"""
        ...

    async def list_metric_versions(
        self, metric_key: str, *, tenant_id: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """版本快照列表（按 version 升序）；按归属定位。"""
        ...

    async def get_metric_version(
        self, metric_key: str, version: int, *, tenant_id: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        """单条版本快照；按归属定位。"""
        ...

    async def list_all_metric_defs(
        self, *, tenant_id: Optional[str] = None
    ) -> Dict[str, Dict[str, Any]]:
        """**引用校验的取值域**：全局 ∪ 本租户（可见性，不是归属）；全局在前、租户在后
        （同名条目由租户覆盖）。key -> {metric_type, type_params, status, tenant_id}。"""
        ...

    async def list_all_measure_keys(
        self, *, tenant_id: Optional[str] = None
    ) -> Set[str]:
        """引用校验取值域 = 全局 ∪ 本租户的度量 key 集合（经宿主模型收敛）。"""
        ...

    async def get_metric_def(
        self, metric_key: str, *, tenant_id: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        """单指标核心定义（口径），供校验；按归属定位。"""
        ...

    # 维度（与指标对称）

    async def create_dimension_draft(
        self,
        defn: Dict[str, Any],
        *,
        operator: str = "system",
        tenant_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """新建维度草稿（status=draft, version=1）。

        维度租户归属继承宿主模型；``tenant_id`` 非 None 时要求宿主模型**恰属**该租户，
        否则租户就能往全局模型上挂自己的维度。
        """
        ...

    async def update_dimension(
        self,
        dimension_key: str,
        defn: Dict[str, Any],
        *,
        operator: str = "system",
        tenant_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """编辑维度（仅 draft/review 可编辑）；按宿主模型归属定位。"""
        ...

    async def submit_dimension_review(
        self,
        dimension_key: str,
        *,
        operator: str = "system",
        tenant_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """维度提交审核；按宿主模型归属定位。"""
        ...

    async def publish_dimension(
        self,
        dimension_key: str,
        *,
        operator: str = "system",
        approved_by: str = "",
        tenant_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """维度审批发布（schema 校验通过后 draft/review -> published）；按归属定位。"""
        ...

    async def deprecate_dimension(
        self,
        dimension_key: str,
        *,
        operator: str = "system",
        tenant_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """维度废弃；按宿主模型归属定位。"""
        ...

    async def rollback_dimension(
        self,
        dimension_key: str,
        version: int,
        *,
        operator: str = "system",
        approved_by: str = "",
        tenant_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """维度回滚到指定版本；按宿主模型归属定位。"""
        ...

    async def list_dimension_versions(
        self, dimension_key: str, *, tenant_id: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """维度版本快照列表；按宿主模型归属定位。"""
        ...

    async def get_dimension_def(
        self, dimension_key: str, *, tenant_id: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        """单维度核心定义；按宿主模型归属定位。"""
        ...


class SemanticPublishedRepository(Protocol):
    """语义层发布快照仓储（混合方案：YAML 基座 → DB 发布 → 运行时装配）。

    回落语义：`get_latest_published(tenant_id=X)` 先取该租户最新 published，
    没有再回落全局（`tenant_id=""`），都没有返回 None。

    `mode` 区分 full（整份快照）/ overlay（只含差异条目）；
    链式解析（把 overlay 叠加到最近的 full 之上）在语义层完成，不在仓储里做。
    """

    async def add(self, rec: SemanticPublishedData) -> SemanticPublishedData: ...

    async def get(self, snapshot_id: int) -> Optional[SemanticPublishedData]:
        """按主键取单条快照（审批流用）。"""
        ...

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
        """推进/回退快照状态机；不存在返回 None。

        state 置为 ``published`` 时由实现补写 ``published_at`` 并记录 ``approved_by``
        （缺省回落到 ``operator``）；置为 ``draft`` 且带 ``rejected_by``/``reject_reason``
        时记录驳回留痕（T198d 审批审计）。
        """
        ...

    async def get_latest_published(
        self, *, tenant_id: str
    ) -> Optional[SemanticPublishedData]:
        """该租户最新 published 快照；无则回落全局；仍无返回 None。"""
        ...

    async def list_for(
        self, *, tenant_id: Optional[str] = None, limit: int = 100, visible_scope: bool = False
    ) -> List[SemanticPublishedData]:
        """列出快照版本（管理面/审计用）。

        ``tenant_id=None`` + ``visible_scope=False`` 等价于旧 ``tenant_id=""``（仅全局）；
        ``visible_scope=True`` 时按读作用域过滤（None=全量 / 空串=仅全局 / 具体 id=全局+该租户）。
        """
        ...

    async def count_for(self, *, tenant_id: str) -> int:
        """该租户已有快照数（用于分配下一个 version）。"""
        ...

    async def delete(self, *, tenant_id: str, version: int) -> bool: ...

    async def count(self) -> int: ...
