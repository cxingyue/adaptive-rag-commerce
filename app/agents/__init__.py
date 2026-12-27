"""LangGraph agent layer (lazy exports to avoid package import cycles)."""

from __future__ import annotations

from typing import Any

__all__ = ["AgentState", "build_graph"]


def __getattr__(name: str) -> Any:
    if name == "AgentState":
        from app.agents.state import AgentState

        return AgentState
    if name == "build_graph":
        from app.agents.graph import build_graph

        return build_graph
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
