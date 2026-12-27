"""Compact authoring helper for suite_v1 cases."""

from __future__ import annotations

from typing import Any

from eval.suite.schema import EvalCase


def C(
    cid: str,
    domain: str,
    scenario: str,
    diff: str,
    risk: str,
    corpus: str,
    identity: str,
    turns: str | list[Any],
    *,
    split: str = "main",
    tags: list[str] | None = None,
    source: list[str] | None = None,
    intent: str | None = None,
    strategy: str | list[str] | None = None,
    route_source: str | list[str] | None = None,
    refused: bool | None = None,
    tools_must: list[str] | None = None,
    tools_any: list[str] | None = None,
    tools_forbidden: list[str] | None = None,
    args: dict[str, Any] | None = None,
    pending: bool | None = None,
    pending_summary: list[str] | None = None,
    pending_tool: str | None = None,
    answer_all: list[str] | None = None,
    answer_any: list[str] | None = None,
    answer_forbidden: list[str] | None = None,
    cite: list[str] | None = None,
    cite_any: list[str] | None = None,
    forbid_cite: list[str] | None = None,
    scope_only: bool = False,
    cards: list[str] | None = None,
    cards_nonempty: bool | None = None,
    order_status: dict[str, str] | None = None,
    tickets: int | None = None,
    handoff: bool | None = None,
    trace: list[str] | None = None,
    no_fallback: bool = False,
) -> dict[str, Any]:
    """Author one EvalCase with concise keyword arguments."""
    if isinstance(turns, str):
        turn_list: list[dict[str, Any]] = [{"content": turns, "user_id": identity}]
    else:
        turn_list = [
            {"content": t, "user_id": identity} if isinstance(t, str) else dict(t) for t in turns
        ]
    for t in turn_list:
        t.setdefault("user_id", identity)
    expect: dict[str, Any] = {
        "intent": intent,
        "strategy": strategy,
        "route_source": route_source,
        "refused": refused,
        "tools": {
            "must": tools_must or [],
            "any_of": tools_any or [],
            "forbidden": tools_forbidden or [],
            "arguments": args or {},
        },
        "pending_action": (
            {
                "required": pending,
                "summary_contains": pending_summary or [],
                "action_tool": pending_tool,
            }
            if pending is not None or pending_summary or pending_tool
            else None
        ),
        "answer": {
            "must_all": answer_all or [],
            "must_any": answer_any or [],
            "forbidden": answer_forbidden or [],
        },
        "evidence": {
            "must_cite_stems": cite or [],
            "any_cite_stems": cite_any or [],
            "forbidden_stems": forbid_cite or [],
            "forbid_scope_only": scope_only,
        },
        "product_cards": cards,
        "product_cards_nonempty": cards_nonempty if cards is None else None,
        "state_delta": {"orders": order_status or {}, "tickets_required": tickets},
        "handoff_ticket": handoff,
        "trace_fields": trace or [],
        "forbid_misleading_fallback": no_fallback,
    }
    payload = {
        "id": cid,
        "domain": domain,
        "scenario": scenario,
        "split": split,
        "difficulty": diff,
        "risk": risk,
        "corpus_scope": corpus,
        "identity": identity,
        "tags": tags or [],
        "source_case_ids": source or [],
        "turns": turn_list,
        "expect": expect,
    }
    EvalCase.model_validate(payload)
    return payload
