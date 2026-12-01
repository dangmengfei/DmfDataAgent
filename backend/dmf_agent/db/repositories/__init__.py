"""MySQL 仓储实现（SQLAlchemy 2.0 async），按业务域拆分。

对外仍以 ``from dmf_agent.db.repositories import SqlXxxRepository`` 导入；
各域模块：sessions / knowledge / slang / semantic / observability / feedback / memory / auth。
共用辅助函数在 ``_common``。
"""

from dmf_agent.db.repositories.auth import (
    SqlAuditLogRepository,
    SqlDataScopeRepository,
    SqlDimensionPolicyRepository,
    SqlMetricGrantRepository,
    SqlRoleRepository,
    SqlTenantRepository,
    SqlUserRepository,
)
from dmf_agent.db.repositories.feedback import SqlBadCaseRepository, SqlFewShotRepository
from dmf_agent.db.repositories.knowledge import (
    SqlChunkRepository,
    SqlDocumentRepository,
    SqlKnowledgeBaseRepository,
)
from dmf_agent.db.repositories.memory import (
    SqlDomainMemoryRepository,
    SqlMemorySummaryRepository,
    SqlUserPreferenceRepository,
)
from dmf_agent.db.repositories.observability import (
    SqlErrorSampleRepository,
    SqlSpanRepository,
    SqlTraceRepository,
)
from dmf_agent.db.repositories.semantic import (
    SqlMetricRepository,
    SqlSemanticPublishedRepository,
    SqlSemanticRegistryRepository,
)
from dmf_agent.db.repositories.sessions import (
    SqlConversationStateRepository,
    SqlMessageRepository,
    SqlSessionRepository,
)
from dmf_agent.db.repositories.slang import SqlSlangRepository

__all__ = [
    "SqlAuditLogRepository",
    "SqlBadCaseRepository",
    "SqlChunkRepository",
    "SqlConversationStateRepository",
    "SqlDataScopeRepository",
    "SqlDimensionPolicyRepository",
    "SqlDocumentRepository",
    "SqlDomainMemoryRepository",
    "SqlErrorSampleRepository",
    "SqlFewShotRepository",
    "SqlKnowledgeBaseRepository",
    "SqlMemorySummaryRepository",
    "SqlMessageRepository",
    "SqlMetricGrantRepository",
    "SqlMetricRepository",
    "SqlRoleRepository",
    "SqlSemanticPublishedRepository",
    "SqlSemanticRegistryRepository",
    "SqlSessionRepository",
    "SqlSlangRepository",
    "SqlSpanRepository",
    "SqlTenantRepository",
    "SqlTraceRepository",
    "SqlUserPreferenceRepository",
    "SqlUserRepository",
]
