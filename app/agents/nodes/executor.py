"""Tool execution node with argument fallback and retries."""

from __future__ import annotations

import hashlib
import json
import time

from app.agents.state import AgentState
from app.config.settings import Settings
from app.core.exceptions import (
    AppError,
    InvalidRequestError,
    ToolExecutionError,
    ToolPermissionError,
)
from app.core.request_scope import get_db_session
from app.observability.metrics import TOOL_CALLS
from app.repositories.handoff_repository import ActionProposalRepository
from app.repositories.idempotency import IdempotencyRepository
from app.schemas.agent import PlanStep, ToolResult
from app.schemas.common import LatencyBreakdown
from app.services.product_query import primary_product_query
from app.tools.base import Tool, ToolContext
from app.tools.permissions import WRITE_RISKS, assert_permitted
from app.tools.registry import ToolRegistry

# Only structurally equivalent read tools may degrade to another read tool.
# Business errors (order not found, invalid arguments, out-of-stock SKU) must
# never degrade into policy retrieval, which used to produce misleading answers.
READ_FALLBACKS: dict[str, list[str]] = {
    "get_order_items": ["get_order"],
    "track_shipment": ["get_order"],
    "get_product_detail": ["search_products"],
    "recommend_products": ["search_products"],
    "get_refund_status": ["get_order"],
    "get_coupon": ["search_knowledge"],
    "get_warranty": ["search_knowledge"],
    "mcp_store_hours": ["search_knowledge"],
    "mcp_warehouse_cutoff": ["search_knowledge"],
}


def _fingerprint(tool_name: str, arguments: dict) -> str:
    payload = json.dumps(
        {"tool": tool_name, "arguments": arguments}, sort_keys=True, ensure_ascii=False
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def fallback_arguments(tool_name: str, step: PlanStep, query: str) -> dict:
    if tool_name == "search_knowledge":
        return {"query": query[:200]}
    if tool_name in {"search_products", "recommend_products"}:
        raw = step.arguments.get("query") or query
        return {"query": (primary_product_query(raw) or raw)[:80]}
    return dict(step.arguments)


async def execute_with_fallback(
    tool: Tool,
    step: PlanStep,
    context: ToolContext,
    registry: ToolRegistry,
    query: str,
) -> ToolResult:
    """Execution-layer fallback: a failed read tool tries the next mapped tool."""
    try:
        result = await tool.run(step.arguments, context)
        if result.success:
            return result
        raise ToolExecutionError(result.error or f"{tool.name} returned success=false")
    except ToolPermissionError:
        raise
    except InvalidRequestError:
        # Deterministic user/data errors are answered directly, never masked.
        raise
    except AppError as exc:
        last_error = str(exc)
        for fallback_name in READ_FALLBACKS.get(tool.name, []):
            if fallback_name not in registry.names():
                continue
            fallback = registry.get(fallback_name)
            try:
                fb_result = await fallback.run(
                    fallback_arguments(fallback_name, step, query), context
                )
                if fb_result.success:
                    merged = {
                        **fb_result.output,
                        "fallback_from": tool.name,
                        "fallback_error": last_error,
                    }
                    TOOL_CALLS.labels(tool=fallback_name, status="fallback").inc()
                    return fb_result.model_copy(update={"output": merged})
            except AppError:
                continue
        raise


async def executor_node(
    state: AgentState,
    *,
    registry: ToolRegistry,
    settings: Settings,
) -> dict:
    plan = state.get("plan")
    if plan is None:
        return {"tool_results": []}
    # Before confirmation, read-only checks still run so the answer can explain
    # why one of several requested orders is not cancellable; only write steps
    # wait for the user's approval.
    pending_unconfirmed = bool(state.get("pending_action") and not state.get("confirm_action_id"))

    started = time.perf_counter()
    results: list[ToolResult] = []
    context = ToolContext(
        user_id=state["user_id"],
        session_id=state["session_id"],
        trace_id=state["trace_id"],
        confirmed_action_id=state.get("confirm_action_id"),
        idempotency_key=state.get("idempotency_key"),
    )
    db_session = get_db_session()
    idempotency = IdempotencyRepository(db_session)
    proposals = ActionProposalRepository(db_session)
    calls = 0
    query = state["user_query"]
    for step in plan.steps:
        if (
            calls >= settings.max_tool_calls
            or (state.get("step_count") or 0) >= settings.max_agent_steps
        ):
            break
        if not step.tool_name:
            continue
        tool = registry.get(step.tool_name)
        if pending_unconfirmed and tool.risk in WRITE_RISKS:
            continue
        confirmed = bool(state.get("confirm_action_id"))
        try:
            if tool.risk in WRITE_RISKS:
                assert_permitted(tool, confirmed=confirmed)
                proposal = state.get("pending_action")
                if (
                    proposal is None
                    or proposal.action_id != state.get("confirm_action_id")
                    or proposal.user_id != state["user_id"]
                    or proposal.session_id != state["session_id"]
                    or proposal.tool_name != tool.name
                    or proposal.arguments != step.arguments
                ):
                    raise ToolPermissionError("确认动作与当前用户/会话/参数不匹配，已拒绝执行")
                idem_key = context.confirmed_action_id or context.idempotency_key
                fp = _fingerprint(tool.name, step.arguments)
                existing = await idempotency.get_if_matches(idem_key, fp) if idem_key else None
                if existing is not None:
                    results.append(
                        ToolResult(name=tool.name, success=True, output=existing, risk=tool.risk)
                    )
                    TOOL_CALLS.labels(tool=tool.name, status="idempotent").inc()
                    calls += 1
                    continue
                row = await proposals.verify(
                    proposal.action_id,
                    user_id=state["user_id"],
                    session_id=state["session_id"],
                    tool_name=tool.name,
                    arguments=step.arguments,
                )
                result = await tool.run(step.arguments, context)
                if idem_key:
                    await idempotency.put(idem_key, fp, result.output)
                await proposals.mark_used(row)
                TOOL_CALLS.labels(tool=tool.name, status="ok").inc()
                results.append(result)
                calls += 1
                continue
            result = await execute_with_fallback(tool, step, context, registry, query)
            TOOL_CALLS.labels(tool=tool.name, status="ok").inc()
            results.append(result)
        except ToolPermissionError as exc:
            TOOL_CALLS.labels(tool=tool.name, status="denied").inc()
            results.append(
                ToolResult(name=tool.name, success=False, error=str(exc), risk=tool.risk)
            )
        except AppError as exc:
            if exc.error_code.value == "IDEMPOTENCY_CONFLICT":
                TOOL_CALLS.labels(tool=tool.name, status="conflict").inc()
            else:
                TOOL_CALLS.labels(tool=tool.name, status="error").inc()
            results.append(
                ToolResult(name=tool.name, success=False, error=str(exc), risk=tool.risk)
            )
        calls += 1
    latency = state.get("latency") or LatencyBreakdown()
    latency.tool_ms = (time.perf_counter() - started) * 1000
    return {
        "tool_results": results,
        "step_count": (state.get("step_count") or 0) + calls,
        "latency": latency,
    }
