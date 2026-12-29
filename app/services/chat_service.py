"""Chat orchestration: graph execution, streaming and persistence."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from collections.abc import AsyncIterator
from typing import cast

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.graph import build_graph
from app.agents.state import AgentState
from app.config.settings import Settings
from app.core.enums import RetrievalStrategy
from app.core.exceptions import GuardrailError, InvalidRequestError, RateLimitError
from app.core.ids import new_id
from app.core.request_scope import request_session
from app.core.streaming import reset_token_sink, set_token_sink
from app.domain.handoff_policy import derive_category, is_user_cancel_request
from app.infra.rate_limit import RateLimiter
from app.observability.metrics import REQUEST_LATENCY, REQUESTS, ROUTING, STAGE_LATENCY, TOKEN_USAGE
from app.providers.base import LLMProvider
from app.repositories.handoff_repository import ActionProposalRepository, HandoffTicketRepository
from app.repositories.idempotency import IdempotencyRepository
from app.repositories.models import HandoffTicketRow
from app.repositories.session_repository import SessionRepository
from app.retrieval.hybrid import HybridRetriever
from app.retrieval.reranker import DocumentReranker
from app.schemas.agent import AgentPlan, PlanStep
from app.schemas.chat import ActionProposal, ChatRequest, ChatResponse, HandoffOffer, ProductCard
from app.schemas.common import LatencyBreakdown, TokenUsage
from app.services.handoff_service import HandoffService
from app.tools.factory import build_tool_registry
from app.tools.registry import ToolRegistry

_DECLINE_CONFIRM = re.compile(
    r"(不取消|别取消|先不取消|不要取消|不用取消|放弃取消|算了[，,]?不|不申请了|不退货了|不退款了)"
)

logger = logging.getLogger(__name__)

_PRODUCT_TOOLS = {"search_products", "get_product_detail", "recommend_products"}


def _extract_product_cards(tool_results: list) -> list[ProductCard]:
    """Collect structured product cards from product-tool outputs, deduplicated by SKU."""
    cards: dict[str, ProductCard] = {}
    for result in tool_results:
        if result.name not in _PRODUCT_TOOLS or not result.success:
            continue
        output = result.output or {}
        candidates = output.get("products") if "products" in output else [output]
        for item in candidates or []:
            if not isinstance(item, dict) or not item.get("sku"):
                continue
            try:
                card = ProductCard.model_validate(item)
            except Exception:
                continue
            cards.setdefault(card.sku, card)
    return list(cards.values())[:5]


def _node_detail(node: str, state: dict, settings: Settings | None = None) -> dict:
    """Extract a human-readable decision trace for one graph node.

    Kept deliberately small and JSON-safe: the SSE consumer renders these
    fields directly, so values are strings / numbers / short lists only.
    """
    detail: dict = {}
    if node == "apply_guardrail":
        detail["passed"] = not bool(state.get("refused"))
        if state.get("refused"):
            detail["error"] = state.get("error") or ""
    elif node == "classify_intent":
        intent = state.get("intent")
        if intent is not None:
            detail["intent"] = intent.label.value
            detail["confidence"] = round(float(intent.confidence), 2)
            detail["rationale"] = intent.rationale
            detail["prompt_version"] = intent.prompt_version
    elif node == "route_complexity":
        complexity = state.get("complexity")
        strategy = state.get("strategy")
        if complexity is not None:
            detail["complexity"] = complexity.complexity.value
            detail["confidence"] = round(float(complexity.confidence), 2)
            detail["rationale"] = complexity.rationale
        if state.get("router_source"):
            detail["router_source"] = state["router_source"]
        detail["fallback_reason"] = state.get("fallback_reason") or ""
        if strategy is not None:
            detail["strategy"] = strategy.value
            if settings is not None:
                detail["top_k"] = (
                    settings.retrieval_top_k_complex
                    if strategy == RetrievalStrategy.MULTI
                    else settings.retrieval_top_k_simple
                )
                detail["rerank_top_n"] = settings.rerank_top_n
                if strategy == RetrievalStrategy.MULTI:
                    detail["max_hops"] = settings.max_retrieval_hops
    elif node == "retrieve_docs":
        chunks = state.get("retrieved_chunks") or []
        detail["count"] = len(chunks)
        detail["docs"] = [
            {
                "title": c.title,
                "section": c.section,
                "score": round(float(c.score), 3),
                "source": c.source,
                "chunk_id": c.chunk_id,
            }
            for c in chunks[:8]
        ]
        detail["rewritten"] = state.get("rewritten_queries") or []
        strategy = state.get("strategy")
        if strategy is not None:
            detail["strategy"] = strategy.value
        debug = state.get("retrieval_debug") or {}
        for key in (
            "top_k",
            "candidates",
            "kept",
            "hop_count",
            "search_query",
            "evidence_gate",
            "missing_condition",
        ):
            if key in debug:
                detail[key] = debug[key]
        if state.get("refusal_reason") == "evidence_gap":
            detail["refusal_reason"] = "evidence_gap"
        if debug.get("hops"):
            detail["hops"] = [
                {
                    "query": h.get("query", ""),
                    "candidates": h.get("candidates", 0),
                    "kept": h.get("kept", 0),
                    "sufficient": bool(h.get("sufficient")),
                    "missing": h.get("missing", ""),
                }
                for h in debug["hops"]
            ]
    elif node == "plan_tasks":
        if state.get("planning_source"):
            detail["planner_source"] = state["planning_source"]
        detail["fallback_reason"] = state.get("fallback_reason") or ""
        plan = state.get("plan")
        if plan is not None:
            detail["rationale"] = plan.rationale
            detail["steps"] = [
                {
                    "tool": s.tool_name,
                    "goal": s.goal,
                    "arguments": s.arguments,
                }
                for s in plan.steps
            ]
        pending = state.get("pending_action")
        if pending is not None:
            detail["pending"] = {"summary": pending.summary, "tool": pending.tool_name}
    elif node == "execute_tools":
        results = state.get("tool_results") or []
        detail["calls"] = [
            {
                "tool": r.name,
                "success": r.success,
                "risk": r.risk.value,
                "error": r.error,
                "output_keys": sorted((r.output or {}).keys())[:8],
                "truncated": bool(r.truncated),
                "fallback_from": (r.output or {}).get("fallback_from"),
                "fallback_error": (r.output or {}).get("fallback_error"),
                "ticket_id": (r.output or {}).get("ticket_id"),
                "trigger": (r.output or {}).get("trigger"),
                "skus": [
                    p.get("sku")
                    for p in ((r.output or {}).get("products") or [])
                    if isinstance(p, dict) and p.get("sku")
                ],
            }
            for r in results
        ]
    elif node in {"generate_answer", "refuse_answer"}:
        detail["chars"] = len(state.get("final_answer") or "")
        usage = state.get("token_usage")
        if usage is not None:
            detail["tokens"] = usage.total_tokens
        detail["citations"] = len(state.get("citations") or [])
    elif node == "check_faithfulness":
        extra = state.get("extra") or {}
        faith = extra.get("faithfulness")
        if isinstance(faith, dict):
            detail["supported"] = faith.get("supported")
            detail["hallucinated_spans"] = faith.get("hallucinated_spans") or []
            detail["rationale"] = faith.get("rationale") or ""
        detail["self_corrected"] = bool(extra.get("self_corrected"))
    elif node == "compact_memory":
        detail["summary"] = state.get("summary") or ""
        detail["messages"] = len(state.get("messages") or [])
    return detail


class ChatService:
    def __init__(
        self,
        *,
        settings: Settings,
        llm: LLMProvider,
        retriever: HybridRetriever,
        reranker: DocumentReranker,
        session_factory: async_sessionmaker[AsyncSession],
        rate_limiter: RateLimiter,
        registry: ToolRegistry | None = None,
    ) -> None:
        self._settings = settings
        self._llm = llm
        self._retriever = retriever
        self._reranker = reranker
        self._session_factory = session_factory
        self._rate_limiter = rate_limiter
        self.registry = registry or build_tool_registry(retriever)
        self._graph = build_graph(
            llm=llm,
            settings=settings,
            retriever=retriever,
            reranker=reranker,
            registry=self.registry,
        )

    async def _handoff_response(
        self,
        db: AsyncSession,
        request: ChatRequest,
        *,
        session_id: str,
        trace_id: str,
    ) -> tuple[ChatResponse | None, list[dict], bool]:
        """Short-circuit the Agent graph while a human agent owns this session.

        The third value is True when the session is owned by a human seat: the
        user message is saved for the seat, and no bot reply is generated.
        """
        stmt = (
            select(HandoffTicketRow)
            .where(
                HandoffTicketRow.session_id == session_id,
                HandoffTicketRow.user_id == request.user_id,
                HandoffTicketRow.status.in_(["queued", "claimed", "reopened", "resolved"]),
            )
            .order_by(HandoffTicketRow.created_at.desc())
            .limit(1)
        )
        row = (await db.execute(stmt)).scalars().first()
        if row is None:
            return None, [], False
        service = HandoffService(db)
        ticket = await HandoffTicketRepository(db).get(row.ticket_id)
        assert ticket is not None
        if ticket.status in {"queued", "reopened"} and is_user_cancel_request(request.message):
            await service.user_cancel(ticket.ticket_id, request.user_id)
            await db.commit()
            return None, [], False
        if ticket.status == "claimed":
            await SessionRepository(db).append_message(session_id, "user", request.message)
            await db.commit()
            return None, [], True
        if ticket.status == "resolved" and any(
            word in request.message
            for word in ("还有问题", "没解决", "未解决", "不满意", "继续人工", "转回人工")
        ):
            await service.user_reopen(ticket.ticket_id, request.user_id)
            await db.commit()
            answer = "已为您重新转接人工客服，请稍候坐席接入。"
        elif ticket.status == "resolved" and any(
            word in request.message for word in ("确认", "已解决", "好的", "可以了", "没问题了")
        ):
            await service.user_confirm_resolve(ticket.ticket_id, request.user_id)
            await db.commit()
            answer = "本次人工服务已结束，已恢复智能客服。"
        elif ticket.status == "resolved":
            answer = (
                f"人工客服已给出处理结论：{ticket.resolution or '请确认服务结果'}。"
                "如问题已解决，请回复「确认已解决」；如仍需协助，可回复「还有问题」。"
            )
        else:
            position = await service.queue_position(ticket)
            answer = (
                f"您已排队等待人工客服（当前第 {position} 位），"
                "坐席接入后会直接在本会话为您服务。"
            )
        response = ChatResponse(
            answer=answer,
            session_id=session_id,
            trace_id=trace_id,
            refused=False,
            latency=LatencyBreakdown(),
        )
        trace = [
            {
                "node": "handoff_takeover",
                "detail": {
                    "ticket_id": ticket.ticket_id,
                    "ticket_status": ticket.status,
                    "assignee": ticket.assignee,
                },
            }
        ]
        return response, trace, False

    async def chat(self, request: ChatRequest, *, trace_id: str) -> ChatResponse:
        await self._enforce_rate_limit(request.user_id)
        started = time.perf_counter()
        session_id = request.session_id or new_id("sess_")
        async with request_session(self._session_factory) as db:
            state = await self._initial_state(db, request, session_id, trace_id)
            handoff_response, handoff_trace, silent = await self._handoff_response(
                db, request, session_id=session_id, trace_id=trace_id
            )
            if silent:
                return ChatResponse(
                    answer="",
                    session_id=session_id,
                    trace_id=trace_id,
                    refused=False,
                    latency=LatencyBreakdown(),
                )
            if handoff_response is not None:
                self._observe(handoff_response, started)
                await self._persist(db, request, handoff_response, trace=handoff_trace)
                await db.commit()
                return handoff_response
            result, trace_events = await self._collect_trace(state)
            response = self._to_response(result, session_id=session_id, trace_id=trace_id)
            self._observe(response, started)
            await self._persist(
                db,
                request,
                response,
                summary=result.get("summary") or "",
                trace=trace_events,
            )
            await db.commit()
        return response

    async def stream(self, request: ChatRequest, *, trace_id: str) -> AsyncIterator[dict]:
        """SSE: node events plus token events from DeepSeek stream during generate_answer."""
        await self._enforce_rate_limit(request.user_id)
        yield {"event": "started", "trace_id": trace_id}
        started = time.perf_counter()
        session_id = request.session_id or new_id("sess_")
        async with request_session(self._session_factory) as db:
            state = await self._initial_state(db, request, session_id, trace_id)
            handoff_response, handoff_trace, silent = await self._handoff_response(
                db, request, session_id=session_id, trace_id=trace_id
            )
            if silent:
                yield {"event": "done", "trace_id": trace_id}
                return
            if handoff_response is not None:
                self._observe(handoff_response, started)
                await self._persist(db, request, handoff_response, trace=handoff_trace)
                await db.commit()
                yield {
                    "event": "node",
                    "node": "handoff_takeover",
                    "detail": handoff_trace[0]["detail"],
                }
                yield {"event": "answer", "data": handoff_response.model_dump(mode="json")}
                yield {"event": "done", "trace_id": trace_id}
                return
            queue: asyncio.Queue[dict | None] = asyncio.Queue()
            holder: dict = {"merged": dict(state), "guardrail": None, "error": None}
            trace_events: list[dict] = []

            async def emit(token: str) -> None:
                await queue.put({"event": "token", "text": token})

            sink_token = set_token_sink(emit)

            async def _run_graph() -> None:
                try:
                    async for update in self._graph.astream(state, stream_mode="updates"):
                        for node, payload in update.items():
                            if isinstance(payload, dict):
                                holder["merged"].update(payload)
                            detail = _node_detail(node, holder["merged"], self._settings)
                            trace_events.append({"node": node, "detail": detail})
                            event: dict = {
                                "event": "node",
                                "node": node,
                                "detail": detail,
                            }
                            await queue.put(event)
                except GuardrailError as exc:
                    holder["guardrail"] = exc
                except Exception as exc:  # graph failures surface after the queue drains
                    holder["error"] = exc
                finally:
                    await queue.put(None)

            task = asyncio.create_task(_run_graph())
            try:
                while True:
                    item = await queue.get()
                    if item is None:
                        break
                    yield item
                await task
            finally:
                reset_token_sink(sink_token)
                if not task.done():
                    task.cancel()

            if holder["guardrail"] is not None:
                exc = holder["guardrail"]
                await db.commit()
                yield {
                    "event": "answer",
                    "data": ChatResponse(
                        answer=exc.message,
                        session_id=session_id,
                        trace_id=trace_id,
                        refused=True,
                        error_code=exc.error_code.value,
                    ).model_dump(mode="json"),
                }
                yield {"event": "done", "trace_id": trace_id}
                return
            if holder["error"] is not None:
                raise holder["error"]
            merged: AgentState = holder["merged"]
            response = self._to_response(merged, session_id=session_id, trace_id=trace_id)
            self._observe(response, started)
            await self._persist(
                db,
                request,
                response,
                summary=merged.get("summary") or "",
                trace=trace_events,
            )
            await db.commit()
        yield {"event": "answer", "data": response.model_dump(mode="json")}
        yield {"event": "done", "trace_id": trace_id}

    async def _enforce_rate_limit(self, user_id: str) -> None:
        allowed = await self._rate_limiter.allow(f"user:{user_id}")
        if not allowed:
            raise RateLimitError()

    async def _initial_state(
        self,
        db: AsyncSession,
        request: ChatRequest,
        session_id: str,
        trace_id: str,
    ) -> AgentState:
        sessions = SessionRepository(db)
        session_row = await sessions.get_or_create(session_id, request.user_id)
        if session_row.user_id != request.user_id:
            raise InvalidRequestError("会话不存在或无权访问")
        history = await sessions.recent_messages(session_id)
        state: AgentState = {
            "trace_id": trace_id,
            "session_id": session_id,
            "user_id": request.user_id,
            "user_query": request.message,
            "messages": history,
            "summary": "",
            "retrieved_chunks": [],
            "tool_results": [],
            "citations": [],
            "refused": False,
            "step_count": 0,
            "token_usage": TokenUsage(),
            "latency": LatencyBreakdown(),
            "confirm_action_id": request.confirm_action_id,
            "idempotency_key": request.idempotency_key,
        }
        if not request.confirm_action_id and _DECLINE_CONFIRM.search(request.message):
            # A decline blocks the current turn only. The bound proposal stays
            # valid for an explicit later confirmation with the same user/session.
            state["declined_action"] = True
        if request.confirm_action_id:
            row = await ActionProposalRepository(db).get(request.confirm_action_id)
            if (
                row is None
                or row.user_id != request.user_id
                or row.session_id != session_id
                or row.status not in {"pending", "used"}
            ):
                raise InvalidRequestError("确认动作与当前用户或会话不匹配，或已失效")
            arguments = json.loads(row.arguments_json)
            if row.status == "used":
                fingerprint = hashlib.sha256(
                    json.dumps(
                        {"tool": row.tool_name, "arguments": arguments},
                        sort_keys=True,
                        ensure_ascii=False,
                    ).encode()
                ).hexdigest()
                cached = await IdempotencyRepository(db).get_if_matches(row.action_id, fingerprint)
                if cached is None:
                    raise InvalidRequestError("确认动作已被使用，且无对应的幂等执行记录")
            proposal = ActionProposal(
                action_id=row.action_id,
                tool_name=row.tool_name,
                arguments=arguments,
                risk=row.risk,  # type: ignore[arg-type]
                summary=f"确认执行 {row.tool_name}",
                user_id=row.user_id,
                session_id=row.session_id,
            )
            state["pending_action"] = proposal
            state["plan"] = AgentPlan(
                steps=[
                    PlanStep(
                        step_id=1,
                        goal=f"执行已确认的 {row.tool_name}",
                        tool_name=row.tool_name,
                        arguments=arguments,
                    )
                ],
                rationale="confirmed_action" if row.status == "pending" else "idempotent_replay",
            )
            state["strategy"] = RetrievalStrategy.AGENT
        return state

    async def _collect_trace(self, state: AgentState) -> tuple[AgentState, list[dict]]:
        """Run the graph and capture per-node decision details for persistence.

        LangGraph widens the state to dict[str, Any]; the graph contract is AgentState.
        Both the SSE and non-stream paths use this so every answer has a trace.
        """
        merged: dict = dict(state)
        trace_events: list[dict] = []
        try:
            async for update in self._graph.astream(state, stream_mode="updates"):
                for node, payload in update.items():
                    if isinstance(payload, dict):
                        merged.update(payload)
                    trace_events.append(
                        {"node": node, "detail": _node_detail(node, merged, self._settings)}
                    )
        except GuardrailError as exc:
            return {
                **state,
                "final_answer": exc.message,
                "refused": True,
                "error": exc.error_code.value,
            }, trace_events
        return cast(AgentState, merged), trace_events

    async def _persist(
        self,
        db: AsyncSession,
        request: ChatRequest,
        response: ChatResponse,
        *,
        summary: str = "",
        trace: list[dict] | None = None,
    ) -> None:
        sessions = SessionRepository(db)
        await sessions.append_message(response.session_id, "user", request.message)
        meta = {
            "intent": response.intent.value if response.intent else None,
            "strategy": response.strategy.value if response.strategy else None,
            "complexity": response.complexity.value if response.complexity else None,
            "latency": response.latency.model_dump(mode="json"),
            "trace_id": response.trace_id,
            "refused": response.refused,
            "error_code": response.error_code,
            "pending_action": (
                response.pending_action.model_dump(mode="json")
                if response.pending_action is not None
                else None
            ),
            "product_cards": [c.model_dump(mode="json") for c in response.product_cards],
        }
        await sessions.append_message(
            response.session_id,
            "assistant",
            response.answer,
            citations=[c.model_dump(mode="json") for c in response.citations],
            trace=trace or [],
            meta=meta,
        )
        if summary:
            await sessions.save_summary(response.session_id, summary)

    def _to_response(
        self,
        result: AgentState,
        *,
        session_id: str,
        trace_id: str,
    ) -> ChatResponse:
        answer = result.get("final_answer") or "暂时无法回答，请稍后重试。"
        strategy = result.get("strategy")
        intent = result.get("intent")
        if intent and intent.label.value == "human_handoff":
            answer = "好的，我可以为您转接人工客服，点击下方按钮即可接入，坐席会在当前对话中继续为您服务。"
        return ChatResponse(
            answer=answer,
            session_id=session_id,
            trace_id=trace_id,
            intent=intent.label if intent else None,
            complexity=result.get("query_complexity"),
            strategy=strategy,
            citations=result.get("citations") or [],
            product_cards=_extract_product_cards(result.get("tool_results") or []),
            pending_action=result.get("pending_action"),
            handoff_offer=self._handoff_offer(result),
            refused=bool(result.get("refused")),
            error_code=result.get("error"),
            token_usage=result.get("token_usage") or TokenUsage(),
            latency=result.get("latency") or LatencyBreakdown(),
        )

    def _handoff_offer(self, result: AgentState) -> HandoffOffer | None:
        """Attach an in-conversation transfer button only for genuine handoff triggers."""
        if result.get("refusal_reason") == "guardrail":
            return None
        intent = result.get("intent")
        intent_label = intent.label.value if intent else ""
        refusal_reason = result.get("refusal_reason") or ""
        strategy = result.get("strategy")
        if intent_label == "human_handoff":
            trigger = "user_request"
        elif intent_label == "complaint":
            trigger = "complaint"
        elif refusal_reason == "evidence_gap":
            trigger = "no_evidence"
        elif (
            result.get("refused")
            or strategy == RetrievalStrategy.REFUSE
            or intent_label == "out_of_scope"
            or result.get("error")
        ):
            trigger = "policy_gap"
        else:
            return None
        reason = (result.get("user_query") or "需要人工协助")[:200]
        order = re.search(r"ORD\d+", reason, re.IGNORECASE)
        return HandoffOffer(
            reason=reason,
            category=derive_category(reason, trigger),
            trigger=trigger,
            related_order_id=order.group(0).upper() if order else "",
        )

    def _observe(self, response: ChatResponse, started: float) -> None:
        total_ms = (time.perf_counter() - started) * 1000
        response.latency.total_ms = total_ms
        REQUESTS.labels(
            strategy=(response.strategy.value if response.strategy else "unknown"),
            intent=(response.intent.value if response.intent else "unknown"),
            status="ok" if not response.refused else "refused",
        ).inc()
        if response.strategy:
            ROUTING.labels(strategy=response.strategy.value).inc()
        REQUEST_LATENCY.observe(total_ms / 1000)
        STAGE_LATENCY.labels(stage="intent").observe(response.latency.intent_ms / 1000)
        STAGE_LATENCY.labels(stage="retrieval").observe(response.latency.retrieval_ms / 1000)
        STAGE_LATENCY.labels(stage="llm").observe(response.latency.llm_ms / 1000)
        TOKEN_USAGE.labels(kind="total").inc(response.token_usage.total_tokens)
        logger.info(
            "chat_completed",
            extra={
                "trace_id": response.trace_id,
                "strategy": response.strategy.value if response.strategy else None,
                "intent": response.intent.value if response.intent else None,
                "latency_ms": round(total_ms, 1),
            },
        )
