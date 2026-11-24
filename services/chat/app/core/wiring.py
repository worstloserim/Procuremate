"""Which implementation plugs into each interface."""
from app.cache.answer_cache import AnswerCache, NoopCache, RedisAnswerCache
from app.clients.identity import IdentityClient
from app.clients.knowledge import KnowledgeClient
from app.clients.p2p import P2PClient
from app.clients.support import SupportClient
from app.llm.embeddings import MemoryEmbedder
from app.llm.provider import LLMClient
from app.pipeline.graph import ChatPipeline
from app.pipeline.guards import InputGuard
from app.settings import get_settings

settings = get_settings()

cache: AnswerCache = (
    RedisAnswerCache(
        settings.redis_url,
        max_entries=settings.cache_max_entries_per_scope,
        idle_days=settings.cache_idle_days,
    )
    if settings.cache_enabled
    else NoopCache()
)
guard = InputGuard(settings.guard_rules_path)
llm = LLMClient(guard)  # the same guard rules run inside the model-call middleware chain
embedder = MemoryEmbedder()
pipeline = ChatPipeline(
    settings=settings, llm=llm, knowledge=KnowledgeClient(), cache=cache, guard=guard,
    identity=IdentityClient(), p2p=P2PClient(),
)  # the graph is built once, at start-up (design)
support = SupportClient()  # Human Support (handoffs)
