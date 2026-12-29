"""Chat request/response and action-proposal schemas."""

from typing import Any, Literal

from pydantic import BaseModel, Field

from app.core.enums import IntentLabel, QueryComplexity, RetrievalStrategy, ToolRisk
from app.schemas.common import LatencyBreakdown, TokenUsage
from app.schemas.order import Product
from app.schemas.retrieval import Citation


class ChatMessage(BaseModel):
    role: Literal["user", "assistant", "system", "tool"]
    content: str
    name: str | None = None
    citations: list[Any] = Field(default_factory=list)
    trace: list[dict[str, Any]] = Field(default_factory=list)
    meta: dict[str, Any] = Field(default_factory=dict)


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    session_id: str | None = Field(default=None, max_length=64)
    user_id: str = Field(default="anonymous", min_length=1, max_length=64)
    stream: bool = False
    confirm_action_id: str | None = None
    idempotency_key: str | None = Field(default=None, max_length=128)


class ActionProposal(BaseModel):
    action_id: str
    tool_name: str
    arguments: dict[str, Any]
    risk: ToolRisk
    summary: str
    user_id: str = ""
    session_id: str = ""


class ProductCard(Product):
    """A product surfaced by a tool call, rendered as a clickable card in the UI."""


class HandoffOffer(BaseModel):
    """In-conversation transfer-to-human entry attached when the bot cannot finish."""

    label: str = "转人工客服"
    reason: str = ""
    category: str = "other"
    trigger: str = "user_request"
    related_order_id: str = ""


class ChatResponse(BaseModel):
    answer: str
    session_id: str
    trace_id: str
    intent: IntentLabel | None = None
    complexity: QueryComplexity | None = None
    strategy: RetrievalStrategy | None = None
    citations: list[Citation] = Field(default_factory=list)
    product_cards: list[ProductCard] = Field(default_factory=list)
    pending_action: ActionProposal | None = None
    handoff_offer: HandoffOffer | None = None
    refused: bool = False
    error_code: str | None = None
    token_usage: TokenUsage = Field(default_factory=TokenUsage)
    latency: LatencyBreakdown = Field(default_factory=LatencyBreakdown)
