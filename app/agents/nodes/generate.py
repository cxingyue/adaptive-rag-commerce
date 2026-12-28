"""Answer generation and refusal nodes."""

from __future__ import annotations

import json
import time

from pydantic import BaseModel, Field

from app.agents.nodes.evidence_check import EVIDENCE_GAP_ANSWER, gate_evidence_text
from app.agents.state import AgentState
from app.core.enums import RetrievalStrategy
from app.core.exceptions import LLMOutputError, LLMProviderError
from app.core.streaming import get_token_sink
from app.prompts.answer import ANSWER_SYSTEM, ANSWER_USER
from app.providers.base import LLMProvider, LLMResponse
from app.providers.json_parser import parse_model
from app.schemas.common import LatencyBreakdown, TokenUsage
from app.schemas.retrieval import Citation


class AnswerPayload(BaseModel):
    answer: str
    citation_chunk_ids: list[str] = Field(default_factory=list)
    refused: bool = False


async def generate_node(state: AgentState, llm: LLMProvider) -> dict:
    started = time.perf_counter()
    chunks = state.get("retrieved_chunks") or []
    tools = state.get("tool_results") or []
    pending = state.get("pending_action")
    if state.get("declined_action"):
        latency = state.get("latency") or LatencyBreakdown()
        latency.llm_ms = (time.perf_counter() - started) * 1000
        return {
            "final_answer": "已按你的意愿放弃该操作，订单保持原状态，未取消，也不会执行写入。",
            "citations": [],
            "refused": False,
            "latency": latency,
        }
    # A pending confirmation turns before user approval must surface the proposal;
    # once confirmed (execute_tools has run), answer from the real tool results.
    if pending and not state.get("confirm_action_id"):
        answer = pending.summary
        note = _pending_precheck_note(tools, state["user_query"], pending.tool_name)
        if note:
            answer = f"{answer}\n{note}"
        latency = state.get("latency") or LatencyBreakdown()
        latency.llm_ms = (time.perf_counter() - started) * 1000
        return {
            "final_answer": answer,
            "citations": [],
            "refused": False,
            "latency": latency,
        }
    evidence = (
        "\n\n".join(f"[{c.chunk_id}] {c.title}\n{c.content}" for c in chunks[:6]) or "(无检索结果)"
    )
    tool_text = json.dumps([t.model_dump() for t in tools], ensure_ascii=False) if tools else "(无)"
    intent = state.get("intent")
    strategy = state.get("strategy") or RetrievalStrategy.DIRECT

    # AGENT paths can also rely solely on search_knowledge chunks; apply the
    # same sufficiency gate when no policy document was already checked.
    if (
        strategy == RetrievalStrategy.AGENT
        and not chunks
        and tool_text != "(无)"
        and not _has_system_lookup_failure(tool_text)
    ):
        knowledge_evidence = _knowledge_evidence(tools)
        if knowledge_evidence:
            gate = await gate_evidence_text(state["user_query"], knowledge_evidence, llm)
            latency = state.get("latency") or LatencyBreakdown()
            latency.llm_ms = (time.perf_counter() - started) * 1000
            if not gate.supported:
                return {
                    "final_answer": EVIDENCE_GAP_ANSWER,
                    "citations": [],
                    "refused": True,
                    "refusal_reason": "evidence_gap",
                    "latency": latency,
                }

    # Multi-turn memory: the local gateway only accepts a single user message
    # (real multi-role turns are rejected with "Operation not supported"), so we
    # serialize recent turns into the user prompt instead of replaying messages.
    history_text = _history_text(state.get("messages") or [])

    messages = [
        {"role": "system", "content": ANSWER_SYSTEM},
        {
            "role": "user",
            "content": ANSWER_USER.format(
                history=history_text,
                query=state["user_query"],
                intent=intent.label.value if intent else "unknown",
                strategy=strategy.value,
                evidence=evidence,
                tool_results=tool_text,
            ),
        },
    ]
    try:
        response = await _generate_or_stream(llm, messages)
        payload = parse_model(response.content, AnswerPayload)
        usage = response.usage
        # Some gateways truncate the streamed answer field mid-sentence but
        # still close the JSON, so parsing succeeds with a half-written answer.
        # Retry once non-streaming when the answer ends abruptly.
        if _looks_truncated(payload.answer):
            response = await llm.generate(
                messages,
                temperature=0.2,
                max_tokens=700,
                response_format={"type": "json_object"},
            )
            payload = parse_model(response.content, AnswerPayload)
            usage = response.usage
            # Retry still truncated: fall back to the extractive answer, which
            # is always a complete sentence from the evidence.
            if _looks_truncated(payload.answer):
                payload = AnswerPayload(
                    answer=_extractive_fallback(state["user_query"], evidence, tool_text),
                    citation_chunk_ids=[c.chunk_id for c in chunks[:3]],
                )
    except (LLMProviderError, LLMOutputError):
        payload = AnswerPayload(
            answer=_extractive_fallback(state["user_query"], evidence, tool_text),
            citation_chunk_ids=[c.chunk_id for c in chunks[:3]],
        )
        usage = TokenUsage()
    citations = [
        Citation(
            document_id=chunk.document_id,
            title=chunk.title,
            chunk_id=chunk.chunk_id,
            section=chunk.section,
        )
        for chunk in chunks
        if chunk.chunk_id in set(payload.citation_chunk_ids)
    ]
    latency = state.get("latency") or LatencyBreakdown()
    latency.llm_ms = (time.perf_counter() - started) * 1000
    custom_note = _customized_return_note(tools, state["user_query"], payload.answer)
    if custom_note:
        payload.answer = f"{payload.answer}\n{custom_note}"
    prev_usage = state.get("token_usage") or TokenUsage()
    merged = TokenUsage(
        prompt_tokens=prev_usage.prompt_tokens + usage.prompt_tokens,
        completion_tokens=prev_usage.completion_tokens + usage.completion_tokens,
        total_tokens=prev_usage.total_tokens + usage.total_tokens,
    )
    return {
        "final_answer": payload.answer,
        "citations": citations,
        "refused": payload.refused,
        "latency": latency,
        "token_usage": merged,
    }


async def refuse_node(state: AgentState) -> dict:
    if state.get("refusal_reason") == "evidence_gap":
        return {
            "final_answer": "当前资料未提供关于该情况的规定，无法确认，建议补充订单号或转人工核实。",
            "refused": True,
            "citations": [],
        }
    return {
        "final_answer": "这个问题超出电商客服范围，我无法协助。如需购物、订单、物流或售后帮助，请换个问题。",
        "refused": True,
        "citations": [],
    }


def _looks_truncated(answer: str) -> bool:
    """True when the model stopped mid-sentence instead of finishing the answer.

    Deliberately conservative: only flags a trailing CJK character/word with no
    final punctuation, which is the signature of a cut-off answer. Numbers and
    latin letters are allowed endings (e.g. "满59元" / "SKU-123").
    """
    text = (answer or "").rstrip()
    if not text:
        return True
    if text[-1] in "。！？!?.;；:：)）】」』\"'~…":
        return False
    if not ("\u4e00" <= text[-1] <= "\u9fff"):
        return False  # digits / latin / other endings are legitimate
    # A single trailing CJK char is often a legitimate unit ("满59元").
    # Two or more trailing CJK chars with no punctuation = mid-sentence cut-off.
    tail = 0
    for ch in reversed(text):
        if "\u4e00" <= ch <= "\u9fff":
            tail += 1
        else:
            break
    return tail >= 2


def _history_text(history: list) -> str:
    """Serialize persisted turns into a text block for the single-user-message prompt.

    The local LLM gateway rejects true multi-role turns ("Operation not supported"),
    so history is embedded as text instead of replayed as separate messages.
    Keep the most recent turns and cap each reply to bound the prompt size.
    """
    max_turns = 8
    max_chars = 600
    recent = list(history)[-(max_turns * 2) :]
    lines: list[str] = []
    for msg in recent:
        role = getattr(msg, "role", None)
        content = getattr(msg, "content", "") or ""
        if role not in ("user", "assistant") or not content:
            continue
        if role == "assistant" and len(content) > max_chars:
            content = content[:max_chars] + "…"
        label = "用户" if role == "user" else "客服"
        lines.append(f"{label}：{content}")
    return "\n".join(lines) if lines else "（无历史对话）"


async def _generate_or_stream(llm: LLMProvider, messages: list[dict[str, str]]):
    sink = get_token_sink()
    stream_fn = getattr(llm, "stream", None)
    if sink is None or stream_fn is None:
        return await llm.generate(
            messages,
            temperature=0.2,
            max_tokens=700,
            response_format={"type": "json_object"},
        )
    pieces: list[str] = []
    async for token in stream_fn(
        messages,
        temperature=0.2,
        max_tokens=700,
        response_format={"type": "json_object"},
    ):
        if token:
            pieces.append(token)
            await sink(token)
    return LLMResponse(content="".join(pieces), usage=TokenUsage(), model="")


def _knowledge_evidence(tools: list) -> str:
    """Collect policy chunks returned by search_knowledge in an AGENT plan."""
    blocks: list[str] = []
    for result in tools:
        if result.name != "search_knowledge" or not result.success:
            continue
        output = result.output or {}
        for item in output.get("chunks") or []:
            if isinstance(item, dict):
                blocks.append(
                    f"[{item.get('chunk_id', '')}] {item.get('title', '')} / {item.get('section', '')}\n"
                    f"{item.get('content', '')}"
                )
    return "\n\n".join(blocks[:6])


def _customized_return_note(tools: list, query: str, answer: str) -> str:
    """State the customized-goods return boundary when order items are customized."""
    if not any(k in query for k in ("退货", "退款", "无理由")):
        return ""
    if any(k in query for k in ("质量问题", "破损", "错发", "少件")):
        return ""
    if "不支持" in answer and "定制" in answer:
        return ""
    for result in tools:
        output = result.output or {}
        items = output.get("items") or []
        if any(isinstance(it, dict) and it.get("customized") for it in items):
            return "按平台政策，定制商品不支持七天无理由退货/退款；如存在质量问题可走质量问题售后通道。"
    return ""


def _has_system_lookup_failure(tool_text: str) -> bool:
    """True when a real system lookup returned not-found / no-permission."""
    lowered = tool_text.lower()
    return any(
        cue in lowered for cue in ("order not found", "not found", "无权", "不存在", "未找到")
    )


def _pending_precheck_note(tools: list, query: str, action_tool: str = "") -> str:
    """Surface read-only precheck results that block part of a write request."""
    if action_tool != "cancel_order":
        return ""
    notes: list[str] = []
    for result in tools:
        if result.name != "get_order" or not result.success:
            continue
        output = result.output or {}
        order_id = str(output.get("order_id") or "")
        status = str(output.get("status") or "")
        if order_id and status not in {"created", "paid"} and order_id in query:
            note = f"订单 {order_id} 当前状态为 {status}，无法取消。"
            if note not in notes:
                notes.append(note)
    return " ".join(notes)


def _tool_fact_summary(tool_text: str) -> str:
    """Render compact facts from tool JSON without inventing any fields."""
    try:
        rows = json.loads(tool_text)
    except (ValueError, TypeError):
        return ""
    if not isinstance(rows, list):
        return ""
    scalar_keys = (
        "order_id",
        "status",
        "total_cents",
        "tracking_no",
        "sku",
        "name",
        "price_cents",
        "stock",
        "customized",
        "ticket_id",
        "refund_id",
        "return_id",
        "reason",
        "error",
    )
    facts: list[str] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        output = row.get("output")
        if not isinstance(output, dict):
            continue
        for key in scalar_keys:
            if key in output and output[key] is not None:
                facts.append(f"{key}={output[key]}")
        for key in ("items", "orders", "products"):
            items = output.get(key)
            if not isinstance(items, list):
                continue
            if not items:
                facts.append(f"{key}=[]（未找到匹配记录）")
            for item in items[:3]:
                if isinstance(item, dict):
                    piece = "、".join(
                        f"{k}={v}" for k, v in item.items() if k in scalar_keys and v is not None
                    )
                    if piece:
                        facts.append(piece)
    return "；".join(facts[:18])


def _extractive_fallback(query: str, evidence: str, tool_text: str) -> str:
    if evidence and evidence != "(无检索结果)":
        snippet = evidence.split("\n", 2)[-1][:240]
        return f"根据资料：{snippet}\n如需更精确答复，请补充订单号。"
    if tool_text and tool_text != "(无)":
        summary = _tool_fact_summary(tool_text)
        if summary:
            return f"系统返回数据：{summary}。" "以上为原始查询结果，如需解释或进一步处理请转人工。"
        return "已查询到系统数据，但目前无法生成文字说明，请稍后重试或转人工。"
    return "暂时无法基于现有信息给出可靠答复，请补充订单号或转人工。"
