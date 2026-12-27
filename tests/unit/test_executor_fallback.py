import pytest
from pydantic import BaseModel, Field

from app.agents.nodes.executor import execute_with_fallback
from app.core.enums import ToolRisk
from app.core.exceptions import InvalidRequestError, ToolExecutionError
from app.schemas.agent import PlanStep, ToolResult
from app.tools.base import Tool, ToolContext
from app.tools.registry import ToolRegistry


class _Query(BaseModel):
    query: str = Field(default="")


class _FailingWarranty(Tool):
    name = "get_warranty"
    description = "fail"
    risk = ToolRisk.READ
    input_model = _Query

    async def execute(self, parsed: BaseModel, context: ToolContext) -> ToolResult:
        raise ToolExecutionError("warranty lookup failed")


class _FailingOrder(Tool):
    name = "get_order"
    description = "business error"
    risk = ToolRisk.READ
    input_model = _Query

    async def execute(self, parsed: BaseModel, context: ToolContext) -> ToolResult:
        raise InvalidRequestError("order not found: ORD999999")


class _Knowledge(Tool):
    name = "search_knowledge"
    description = "kb"
    risk = ToolRisk.READ
    input_model = _Query

    async def execute(self, parsed: BaseModel, context: ToolContext) -> ToolResult:
        return ToolResult(name=self.name, success=True, output={"chunks": [{"content": "政策"}]})


@pytest.mark.asyncio
async def test_read_tool_falls_back_to_knowledge() -> None:
    registry = ToolRegistry()
    registry.register(_FailingWarranty())
    registry.register(_Knowledge())
    result = await execute_with_fallback(
        registry.get("get_warranty"),
        PlanStep(step_id=1, goal="warranty", tool_name="get_warranty", arguments={"query": "x"}),
        ToolContext(user_id="u", session_id="s", trace_id="t"),
        registry,
        "保修政策是什么",
    )
    assert result.success is True
    assert result.name == "search_knowledge"
    assert result.output["fallback_from"] == "get_warranty"


@pytest.mark.asyncio
async def test_order_business_error_never_degrades_to_policy() -> None:
    registry = ToolRegistry()
    registry.register(_FailingOrder())
    registry.register(_Knowledge())
    with pytest.raises(InvalidRequestError, match="order not found"):
        await execute_with_fallback(
            registry.get("get_order"),
            PlanStep(
                step_id=1, goal="order", tool_name="get_order", arguments={"query": "ORD999999"}
            ),
            ToolContext(user_id="u", session_id="s", trace_id="t"),
            registry,
            "查一下ORD999999",
        )
