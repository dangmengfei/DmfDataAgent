"""仓储层协议（接口），按业务域拆分。

上层（Agent 节点 / 服务层）只依赖这些 Protocol，
具体实现有 SQL（MySQL）与内存两种，由 db.factory 按配置装配，
保证 MySQL 不可用时框架仍可运行（降级模式）。
"""

from dmf_agent.db.base.auth import (
    TenantRepository,
    UserRepository,
    RoleRepository,
    MetricGrantRepository,
    DataScopeRepository,
    DimensionPolicyRepository,
    AuditLogRepository,
)
from dmf_agent.db.base.feedback import (
    FewShotRepository,
    BadCaseRepository,
)
from dmf_agent.db.base.knowledge import (
    DocumentRepository,
    KnowledgeBaseRepository,
    ChunkRepository,
)
from dmf_agent.db.base.memory import (
    MemorySummaryRepository,
    DomainMemoryRepository,
    UserPreferenceRepository,
)
from dmf_agent.db.base.observability import (
    TraceRepository,
    SpanRepository,
    ErrorSampleRepository,
)
from dmf_agent.db.base.semantic import (
    MetricRepository,
    SemanticRegistryRepository,
    SemanticPublishedRepository,
)
from dmf_agent.db.base.sessions import (
    SessionRepository,
    MessageRepository,
    ConversationStateRepository,
)
from dmf_agent.db.base.slang import (
    SlangRepository,
)

__all__ = [
    "AuditLogRepository",
    "BadCaseRepository",
    "ChunkRepository",
    "ConversationStateRepository",
    "DataScopeRepository",
    "DimensionPolicyRepository",
    "DocumentRepository",
    "DomainMemoryRepository",
    "ErrorSampleRepository",
    "FewShotRepository",
    "KnowledgeBaseRepository",
    "MemorySummaryRepository",
    "MessageRepository",
    "MetricGrantRepository",
    "MetricRepository",
    "RoleRepository",
    "SemanticPublishedRepository",
    "SemanticRegistryRepository",
    "SessionRepository",
    "SlangRepository",
    "SpanRepository",
    "TenantRepository",
    "TraceRepository",
    "UserPreferenceRepository",
    "UserRepository",
]
