"""Conversation-derived context for coreference and slot inheritance.

The multi-turn gateway accepts a single user message per request, so prior
turns are read from persisted session messages and injected as explicit
context into planning and retrieval rather than replayed as chat roles.
"""

from __future__ import annotations

import re

_ORDER_RE = re.compile(r"ORD\d{4,}", re.IGNORECASE)
_SKU_RE = re.compile(r"SKU[-_][A-Za-z0-9_-]+", re.IGNORECASE)
_COREF_CUES = (
    "它",
    "这个",
    "那个",
    "刚才",
    "上面",
    "前面",
    "该订单",
    "这笔",
    "那单",
    "这单",
    "那笔",
    "后者",
    "前者",
    "其",
)


def conversation_context(
    messages: list,
    current_query: str = "",
    *,
    max_turns: int = 6,
) -> dict:
    """Extract recent dialogue, entity slots and coreference signal."""
    recent = list(messages)[-(max_turns * 2) :]
    history_lines: list[str] = []
    order_ids: list[str] = []
    skus: list[str] = []
    last_user_query = ""
    for msg in recent:
        role = getattr(msg, "role", None)
        content = getattr(msg, "content", "") or ""
        if role not in ("user", "assistant") or not content:
            continue
        history_lines.append(f"{'用户' if role == 'user' else '客服'}：{content[:300]}")
        if role == "user":
            last_user_query = content
            order_ids.extend(m.group(0).upper() for m in _ORDER_RE.finditer(content))
            skus.extend(m.group(0).upper() for m in _SKU_RE.finditer(content))
    # Most recent entity first.
    recent_orders = list(dict.fromkeys(reversed(order_ids)))
    recent_skus = list(dict.fromkeys(reversed(skus)))
    return {
        "history": "\n".join(history_lines),
        "recent_order_ids": recent_orders[:3],
        "recent_skus": recent_skus[:3],
        "last_user_query": last_user_query,
        "coreferential": any(cue in current_query for cue in _COREF_CUES),
    }


def expanded_query(query: str, ctx: dict) -> str:
    """Make an elliptical follow-up self-contained for retrieval / planning."""
    prior = (ctx.get("last_user_query") or "").strip()
    if not prior or prior in query:
        return query
    if ctx.get("coreferential") or len(query.strip()) <= 10:
        return f"{prior}；{query}"
    return query


def context_hint(ctx: dict) -> str:
    """Compact entity slot summary for planner prompts."""
    parts = []
    if ctx.get("recent_order_ids"):
        parts.append("最近提及订单号：" + "、".join(ctx["recent_order_ids"]))
    if ctx.get("recent_skus"):
        parts.append("最近提及商品 SKU：" + "、".join(ctx["recent_skus"]))
    if ctx.get("last_user_query"):
        parts.append("上一轮用户问题：" + ctx["last_user_query"][:120])
    return "\n".join(parts) or "无"
