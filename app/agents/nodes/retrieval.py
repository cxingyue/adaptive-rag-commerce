"""Document retrieval node."""

from __future__ import annotations

import time

from app.agents.nodes.context import conversation_context, expanded_query
from app.agents.nodes.evidence_check import gate_chunks
from app.agents.state import AgentState
from app.config.settings import Settings
from app.core.enums import RetrievalStrategy
from app.providers.base import LLMProvider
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
    llm: LLMProvider,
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
    gate_enabled = settings.evidence_gate_enabled and strategy in {
        RetrievalStrategy.SINGLE,
        RetrievalStrategy.MULTI,
    }
    # The sufficiency gate needs a wider candidate pool than the final answer
    # context: a policy question may be answered by doc #5 while only top-3
    # chunks are shown to the generator.
    search_top_k = max(top_k, settings.retrieval_top_k_complex) if gate_enabled else top_k
    debug: dict = {
        "strategy": strategy.value if strategy else None,
        "top_k": top_k,
        "search_query": search_query,
    }
    if strategy == RetrievalStrategy.MULTI:
        chunks = await self_rag.retrieve(search_query, top_k=search_top_k, debug=debug)
        rewritten = [hop["query"] for hop in debug.get("hops", [])] or [search_query]
    else:
        missing_aspect = f"对话上下文：{ctx['last_user_query']}" if search_query != query else ""
        rewritten = await rewriter.rewrite(search_query, missing_aspect=missing_aspect)
        candidates = await retriever.retrieve(rewritten[0], top_k=search_top_k)
        debug["candidates"] = len(candidates)
        rerank_n = (
            max(settings.rerank_top_n, search_top_k) if gate_enabled else settings.rerank_top_n
        )
        chunks = await reranker.rerank(rewritten[0], candidates, top_n=rerank_n)
        debug["kept"] = len(chunks)
    latency = state.get("latency") or LatencyBreakdown()
    latency.retrieval_ms = (time.perf_counter() - started) * 1000
    if gate_enabled and chunks:
        gate_query = rewritten[0] if strategy != RetrievalStrategy.MULTI else query
        gate = await gate_chunks(gate_query, chunks, llm, limit=search_top_k)
        debug["evidence_gate"] = "supported" if gate.supported else "unsupported"
        debug["missing_condition"] = gate.missing_condition
        if not gate.supported:
            return {
                "retrieved_chunks": [],
                "rewritten_queries": rewritten,
                "retrieval_debug": debug,
                "refused": True,
                "refusal_reason": "evidence_gap",
                "latency": latency,
            }
        if strategy == RetrievalStrategy.SINGLE:
            chunks = chunks[:top_k]
            debug["kept"] = len(chunks)
    return {
        "retrieved_chunks": chunks,
        "rewritten_queries": rewritten,
        "retrieval_debug": debug,
        "latency": latency,
    }
