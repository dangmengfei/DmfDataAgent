"""内存实现（降级 / 测试用），按业务域拆分。

MySQL 未启用或连接失败时，由 db.factory 装配这些实现。
指标元数据内存版内置少量示例指标（SAMPLE_METRICS，位于 semantic 域），供无外部依赖时联调走通全链路。
共用的 _now/_new_id 在 _common。
"""

from dmf_agent.db.memory.auth import (
    InMemoryTenantRepository,
    InMemoryUserRepository,
    InMemoryRoleRepository,
    InMemoryMetricGrantRepository,
    InMemoryDataScopeRepository,
    InMemoryDimensionPolicyRepository,
    InMemoryAuditLogRepository,
)
from dmf_agent.db.memory.feedback import (
    InMemoryFewShotRepository,
    InMemoryBadCaseRepository,
)
from dmf_agent.db.memory.knowledge import (
    InMemoryDocumentRepository,
    InMemoryKnowledgeBaseRepository,
    InMemoryChunkRepository,
)
from dmf_agent.db.memory.memory import (
    InMemoryMemorySummaryRepository,
    InMemoryDomainMemoryRepository,
    InMemoryUserPreferenceRepository,
)
from dmf_agent.db.memory.observability import (
    InMemoryTraceRepository,
    InMemorySpanRepository,
    InMemoryErrorSampleRepository,
)
from dmf_agent.db.memory.semantic import (
    InMemoryMetricRepository,
    InMemorySemanticRegistryRepository,
    InMemorySemanticPublishedRepository,
)
from dmf_agent.db.memory.semantic import SAMPLE_METRICS
from dmf_agent.db.memory.sessions import (
    InMemorySessionRepository,
    InMemoryMessageRepository,
    InMemoryConversationStateRepository,
)
from dmf_agent.db.memory.slang import (
    InMemorySlangRepository,
)

__all__ = [
    "InMemoryAuditLogRepository",
    "InMemoryBadCaseRepository",
    "InMemoryChunkRepository",
    "InMemoryConversationStateRepository",
    "InMemoryDataScopeRepository",
    "InMemoryDimensionPolicyRepository",
    "InMemoryDocumentRepository",
    "InMemoryDomainMemoryRepository",
    "InMemoryErrorSampleRepository",
    "InMemoryFewShotRepository",
    "InMemoryKnowledgeBaseRepository",
    "InMemoryMemorySummaryRepository",
    "InMemoryMessageRepository",
    "InMemoryMetricGrantRepository",
    "InMemoryMetricRepository",
    "InMemoryRoleRepository",
    "InMemorySemanticPublishedRepository",
    "InMemorySemanticRegistryRepository",
    "InMemorySessionRepository",
    "InMemorySlangRepository",
    "InMemorySpanRepository",
    "InMemoryTenantRepository",
    "InMemoryTraceRepository",
    "InMemoryUserPreferenceRepository",
    "InMemoryUserRepository",
    "SAMPLE_METRICS",
]
