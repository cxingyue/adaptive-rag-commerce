"""Document retrieval node."""

from __future__ import annotations

import time

from app.agents.nodes.context import conversation_context, expanded_query
from app.agents.state import AgentState
from app.config.settings import Settings
from app.core.enums import RetrievalStrategy
from app.retrieval.hybrid import HybridRetriever
from app.retrieval.query_rewrite import QueryRewriter
from app.retrieval.reranker import DocumentReranker
from app.retrieval.self_rag import SelfRAGLoop
from app.schemas.common import LatencyBreakdown


async def retrieval_node(
    state: AgentState,
    *,
    retriever: HybridRetriever,
    reranker: DocumentReranker,
    rewriter: QueryRewriter,
    self_rag: SelfRAGLoop,
    settings: Settings,
) -> dict:
    started = time.perf_counter()
    query = state["user_query"]
    ctx = conversation_context(state.get("messages") or [], query)
    search_query = expanded_query(query, ctx)
    strategy = state.get("strategy")
    top_k = (
        settings.retrieval_top_k_complex
        if strategy == RetrievalStrategy.MULTI
        else settings.retrieval_top_k_simple
    )
    debug: dict = {
        "strategy": strategy.value if strategy else None,
        "top_k": top_k,
        "search_query": search_query,
    }
    if strategy == RetrievalStrategy.MULTI:
        chunks = await self_rag.retrieve(search_query, top_k=top_k, debug=debug)
        rewritten = [hop["query"] for hop in debug.get("hops", [])] or [search_query]
    else:
        rewritten = await rewriter.rewrite(search_query)
        candidates = await retriever.retrieve(rewritten[0], top_k=top_k)
        debug["candidates"] = len(candidates)
        chunks = await reranker.rerank(rewritten[0], candidates, top_n=settings.rerank_top_n)
        debug["kept"] = len(chunks)
    latency = state.get("latency") or LatencyBreakdown()
    latency.retrieval_ms = (time.perf_counter() - started) * 1000
    return {
        "retrieved_chunks": chunks,
        "rewritten_queries": rewritten,
        "retrieval_debug": debug,
        "latency": latency,
    }
