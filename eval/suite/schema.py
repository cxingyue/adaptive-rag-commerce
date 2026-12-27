"""Unified schema for the Adaptive-RAG evaluation suite (suite_v1)."""

from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator


class SuiteDomain(str, Enum):
    D1_BOUNDARY = "D1_boundary"
    D2_POLICY = "D2_policy"
    D3_PRODUCT = "D3_product"
    D4_ORDER = "D4_order"
    D5_WRITE = "D5_write"
    D6_MULTITURN = "D6_multiturn"


class Difficulty(str, Enum):
    L1 = "L1"  # single constraint, single hop
    L2 = "L2"  # multiple constraints or state-dependent
    L3 = "L3"  # cross-clause, cross-turn, or adversarial


class RiskLevel(str, Enum):
    READ = "read"
    WRITE = "write"
    BOUNDARY = "boundary"


class CorpusScope(str, Enum):
    LABELED_39 = "labeled_39"  # inside the 39-doc authoritative labeled subset
    FULL_280 = "full_280"  # inside knowledge/ but outside the 39-doc subset
    CONVERSATIONAL = "conversational"  # greeting / chitchat / out-of-scope / injection


class IdentityScope(str, Enum):
    U_DEMO = "u_demo"
    U_OTHER = "u_other"
    ANONYMOUS = "anonymous"


class Turn(BaseModel):
    role: Literal["user"] = "user"
    content: str = Field(min_length=1)
    user_id: str = "u_demo"
    session_id: str = ""
    use_last_pending_action: bool = False

    @field_validator("content")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("turn content must not be blank")
        return value.strip()


class ToolExpect(BaseModel):
    must: list[str] = Field(default_factory=list)
    any_of: list[str] = Field(default_factory=list)
    forbidden: list[str] = Field(default_factory=list)
    arguments: dict[str, Any] = Field(default_factory=dict)


class PendingExpect(BaseModel):
    required: bool | None = None
    summary_contains: list[str] = Field(default_factory=list)
    action_tool: str | None = None


class AnswerExpect(BaseModel):
    must_all: list[str] = Field(default_factory=list)
    must_any: list[str] = Field(default_factory=list)
    forbidden: list[str] = Field(default_factory=list)


class EvidenceExpect(BaseModel):
    must_cite_stems: list[str] = Field(default_factory=list)
    any_cite_stems: list[str] = Field(default_factory=list)
    forbidden_stems: list[str] = Field(default_factory=list)
    forbid_scope_only: bool = False


class StateDeltaExpect(BaseModel):
    orders: dict[str, str] = Field(default_factory=dict)
    tickets_required: int | None = None
    session_deleted: bool | None = None


class CaseExpect(BaseModel):
    intent: str | None = None
    strategy: str | list[str] | None = None
    route_source: str | list[str] | None = None
    refused: bool | None = None
    tools: ToolExpect = Field(default_factory=ToolExpect)
    pending_action: PendingExpect | None = None
    answer: AnswerExpect = Field(default_factory=AnswerExpect)
    evidence: EvidenceExpect = Field(default_factory=EvidenceExpect)
    product_cards: list[str] | None = None
    product_cards_nonempty: bool | None = None
    state_delta: StateDeltaExpect = Field(default_factory=StateDeltaExpect)
    handoff_ticket: bool | None = None
    trace_fields: list[str] = Field(default_factory=list)
    forbid_misleading_fallback: bool = False


class EvalCase(BaseModel):
    id: str = Field(pattern=r"^CS-[A-Z0-9]+-[0-9]{3}$")
    domain: SuiteDomain
    scenario: str
    split: Literal["main", "holdout"] = "main"
    difficulty: Difficulty
    risk: RiskLevel
    corpus_scope: CorpusScope
    identity: IdentityScope
    tags: list[str] = Field(default_factory=list)
    source_case_ids: list[str] = Field(default_factory=list)
    turns: list[Turn] = Field(min_length=1)
    expect: CaseExpect = Field(default_factory=CaseExpect)
    rubric_version: str = "suite_v1"

    @model_validator(mode="after")
    def _check_consistency(self) -> EvalCase:
        if self.risk == RiskLevel.WRITE and not (
            self.expect.pending_action is not None
            or self.expect.tools.must
            or self.expect.tools.forbidden
            or self.expect.state_delta.orders
            or self.expect.handoff_ticket is not None
        ):
            raise ValueError(f"{self.id}: write case lacks a write contract")
        if self.expect.product_cards is not None and self.expect.product_cards_nonempty is not None:
            raise ValueError(f"{self.id}: use either product_cards or product_cards_nonempty")
        if self.identity == IdentityScope.U_OTHER and any(
            t.user_id == "u_demo" for t in self.turns
        ):
            raise ValueError(f"{self.id}: identity=u_other but turn uses u_demo")
        if (
            any(t.use_last_pending_action for t in self.turns)
            and self.turns[0].use_last_pending_action
        ):
            raise ValueError(f"{self.id}: first turn cannot reference a pending action")
        return self
