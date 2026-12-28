"""Planner that turns intent, skills and complexity into tool plans."""

from __future__ import annotations

import re

from app.agents.nodes.context import context_hint, conversation_context, expanded_query
from app.agents.state import AgentState
from app.core.enums import OrderStatus
from app.core.exceptions import AppError, LLMOutputError, LLMProviderError
from app.core.ids import new_id
from app.core.request_scope import get_db_session
from app.prompts.planner import PLANNER_SYSTEM, PLANNER_USER
from app.providers.base import LLMProvider
from app.providers.json_parser import parse_model
from app.repositories.handoff_repository import ActionProposalRepository
from app.repositories.order_repository import OrderRepository
from app.schemas.agent import AgentPlan, PlanStep
from app.schemas.chat import ActionProposal
from app.services.product_query import primary_product_query
from app.skills.loader import match_skill
from app.tools.permissions import WRITE_RISKS
from app.tools.registry import ToolRegistry

_ORDER_RE = re.compile(r"ORD\d+", re.IGNORECASE)
_ALWAYS_AVAILABLE = ("search_knowledge", "escalate_to_human")


class Planner:
    def __init__(self, llm: LLMProvider, registry: ToolRegistry) -> None:
        self._llm = llm
        self._registry = registry

    def _tool_catalog(self, allowed: set[str] | None = None) -> str:
        lines = []
        for tool in self._registry.all():
            if allowed is not None and tool.name not in allowed:
                continue
            lines.append(f"- {tool.name}: {tool.description} [{tool.risk.value}]")
        return "\n".join(lines) or "- (no tools)"

    async def create_plan_with_source(
        self,
        query: str,
        intent_label: str,
        summary: str,
        context: dict | None = None,
    ) -> tuple[AgentPlan, str, str]:
        """Return (plan, source, fallback_reason) for trace observability."""
        ctx = context or {}
        skill = match_skill(query, intent_label)
        allowed = _allowed_tools(skill, self._registry)
        try:
            response = await self._llm.generate(
                [
                    {
                        "role": "system",
                        "content": PLANNER_SYSTEM.format(
                            tools=self._tool_catalog(allowed),
                            skill_context=_format_skill(skill),
                        ),
                    },
                    {
                        "role": "user",
                        "content": PLANNER_USER.format(
                            query=query,
                            intent=intent_label,
                            summary=summary or "无",
                            context_hint=context_hint(ctx),
                            history=ctx.get("history") or "（无历史对话）",
                        ),
                    },
                ],
                temperature=0.0,
                max_tokens=512,
                response_format={"type": "json_object"},
            )
            plan = parse_model(response.content, AgentPlan)
            plan = _sanitize_plan(plan, self._registry, allowed)
            if plan.steps:
                if skill:
                    plan.rationale = f"skill:{skill['name']};{plan.rationale}"
                return plan, "llm", ""
        except (LLMOutputError, LLMProviderError) as exc:
            if skill:
                return (
                    skill_to_plan(skill, query, self._registry, ctx),
                    "skill_fallback",
                    type(exc).__name__,
                )
            fallback = _knowledge_fallback(query, self._registry, ctx)
            return fallback, _fallback_source(fallback.rationale), type(exc).__name__
        if skill:
            return (
                skill_to_plan(skill, query, self._registry, ctx),
                "skill_fallback",
                "empty_llm_plan",
            )
        fallback = _knowledge_fallback(query, self._registry, ctx)
        return fallback, _fallback_source(fallback.rationale), "empty_llm_plan"

    async def create_plan(
        self,
        query: str,
        intent_label: str,
        summary: str,
        context: dict | None = None,
    ) -> AgentPlan:
        plan, _, _ = await self.create_plan_with_source(query, intent_label, summary, context)
        return plan


def _allowed_tools(skill: dict | None, registry: ToolRegistry) -> set[str] | None:
    if skill is None:
        return None
    names = set(registry.names())
    allowed = {name for name in skill.get("tools", []) if name in names}
    allowed.update(name for name in _ALWAYS_AVAILABLE if name in names)
    return allowed or None


def _format_skill(skill: dict | None) -> str:
    if skill is None:
        return "无（通用工具集）"
    steps = "、".join(skill.get("steps") or [])
    tools = ", ".join(skill.get("tools") or [])
    return f"{skill['name']}：{skill.get('description', '')}。步骤：{steps}。工具：{tools}"


def _valid_arguments(tool, arguments: dict) -> bool:
    """Reject malformed or placeholder arguments before execution."""
    model = getattr(tool, "input_model", None)
    if model is None:
        return True
    try:
        parsed = model.model_validate(arguments)
    except Exception:  # noqa: BLE001 - Pydantic validation errors vary by model
        return False
    for value in parsed.model_dump().values():
        if isinstance(value, str) and "<" in value and ">" in value:
            return False
    return True


def _is_valid_step(step: PlanStep, registry: ToolRegistry, allowed: set[str]) -> bool:
    if not step.tool_name or step.tool_name not in allowed:
        return False
    return _valid_arguments(registry.get(step.tool_name), step.arguments)


def _sanitize_plan(
    plan: AgentPlan,
    registry: ToolRegistry,
    allowed: set[str] | None,
) -> AgentPlan:
    names = set(registry.names())
    if allowed is not None:
        names = names & allowed
    steps = [step for step in plan.steps if _is_valid_step(step, registry, names)]
    for step in steps:
        args = dict(step.arguments or {})
        if isinstance(args.get("order_id"), str):
            args["order_id"] = args["order_id"].strip().upper()
        if isinstance(args.get("sku"), str):
            args["sku"] = args["sku"].strip().upper()
        step.arguments = args
    return AgentPlan(steps=steps[:6], rationale=plan.rationale)


def skill_to_plan(
    skill: dict,
    query: str,
    registry: ToolRegistry,
    context: dict | None = None,
) -> AgentPlan:
    steps: list[PlanStep] = []
    for index, tool_name in enumerate(skill.get("tools", []), start=1):
        if tool_name not in registry.names():
            continue
        # Static fallback must never propose an irreversible write action.
        if registry.get(tool_name).risk in WRITE_RISKS:
            continue
        steps.append(
            PlanStep(
                step_id=index,
                goal=skill["name"],
                tool_name=tool_name,
                arguments=_tool_arguments(tool_name, query, context),
                needs_retrieval=tool_name == "search_knowledge",
            )
        )
    if steps:
        return AgentPlan(steps=steps, rationale=f"skill:{skill['name']}")
    return _knowledge_fallback(query, registry)


def _tool_arguments(
    tool_name: str,
    query: str,
    context: dict | None = None,
) -> dict:
    if tool_name in {"search_knowledge"}:
        return {"query": query[:200]}
    if tool_name in {"search_products", "recommend_products"}:
        return {"query": (primary_product_query(query) or query)[:80]}
    if tool_name in {"get_order", "get_order_items", "track_shipment", "cancel_order"}:
        match = _ORDER_RE.search(query)
        if match:
            return {"order_id": match.group(0).upper()}
        orders = (context or {}).get("recent_order_ids") or []
        if orders:
            return {"order_id": orders[0]}
    return {}


_CATALOG_CUES = ("商品", "产品", "链接", "推荐", "买", "有货", "库存", "价格", "多少钱")


def _fallback_source(rationale: str) -> str:
    if rationale in {"catalog_hot_fallback", "catalog_search_fallback"}:
        return rationale
    return "knowledge_fallback"


def _knowledge_fallback(
    query: str,
    registry: ToolRegistry,
    context: dict | None = None,
) -> AgentPlan:
    keyword = primary_product_query(query)
    # Explicit catalog entity with no matching skill must query the catalog,
    # not policy chunks about shipping or returns.
    if keyword and not _ORDER_RE.search(query) and "search_products" in registry.names():
        return AgentPlan(
            steps=[
                PlanStep(
                    step_id=1,
                    goal="按商品关键词检索目录",
                    tool_name="search_products",
                    arguments={"query": keyword},
                )
            ],
            rationale="catalog_search_fallback",
        )
    # A catalog-shaped request with no concrete product entity should surface
    # the hot-selling list, not policy chunks about fraud or returns.
    if (
        any(cue in query for cue in _CATALOG_CUES)
        and not keyword
        and "recommend_products" in registry.names()
    ):
        return AgentPlan(
            steps=[
                PlanStep(
                    step_id=1,
                    goal="无具体商品实体，展示热销商品",
                    tool_name="recommend_products",
                    arguments={},
                )
            ],
            rationale="catalog_hot_fallback",
        )
    if "search_knowledge" in registry.names():
        return AgentPlan(
            steps=[
                PlanStep(
                    step_id=1,
                    goal="policy lookup",
                    tool_name="search_knowledge",
                    arguments={"query": query},
                    needs_retrieval=True,
                )
            ],
            rationale="fallback_knowledge",
        )
    return AgentPlan(steps=[], rationale="empty")


async def planner_node(state: AgentState, planner: Planner) -> dict:
    intent = state.get("intent")
    query = state["user_query"]
    ctx = conversation_context(state.get("messages") or [], query)
    effective_query = expanded_query(query, ctx)
    plan, planning_source, fallback_reason = await planner.create_plan_with_source(
        effective_query,
        intent.label.value if intent else "faq_policy",
        state.get("summary") or "",
        context=ctx,
    )
    if planning_source != "llm":
        plan.rationale = f"{plan.rationale};source:{planning_source}"
    # Cancellation is a deterministic HITL contract: even when the LLM planner
    # falls back, an explicit cancel intent must still produce a pending action.
    if state.get("declined_action"):
        plan.steps = [s for s in plan.steps if s.tool_name not in WRITE_RISKS]
        plan.rationale = f"{plan.rationale};user_declined_confirmation"
        planning_source = "confirm_declined"
    negation_clarification = bool(
        re.search(
            r"(不是(要|想).{0,4}(申请|提交|取消|退|再)|不想.{0,4}(申请|提交|取消|退)|别再|"
            r"不要(再)?(申请|提交|取消|退)|我只是想|只是想(查|问|看|了解|确认))",
            query,
        )
    )
    if (
        not state.get("declined_action")
        and not negation_clarification
        and intent is not None
        and intent.label.value == "cancel_order"
        and "cancel_order" in planner._registry.names()
        and not any(s.tool_name == "cancel_order" for s in plan.steps)
    ):
        arguments = _tool_arguments("cancel_order", effective_query, ctx)
        if not arguments:
            resolved = await _resolve_order_by_product(query, state["user_id"])
            if resolved:
                arguments = {"order_id": resolved}
        if arguments:
            plan.steps.append(
                PlanStep(
                    step_id=len(plan.steps) + 1,
                    goal="生成待用户确认的取消订单动作",
                    tool_name="cancel_order",
                    arguments=arguments,
                )
            )
            plan.rationale = f"{plan.rationale};cancel_intent_contract"
            planning_source = "cancel_intent_contract"
    if (
        intent is not None
        and intent.label.value == "human_handoff"
        and "escalate_to_human" in planner._registry.names()
        and not any(step.tool_name == "escalate_to_human" for step in plan.steps)
    ):
        plan.steps.append(
            PlanStep(
                step_id=len(plan.steps) + 1,
                goal="生成转人工工单",
                tool_name="escalate_to_human",
                arguments={"reason": query[:200], "trigger": "user_request"},
            )
        )
        plan.rationale = f"{plan.rationale};handoff_intent_contract"
        planning_source = "handoff_intent_contract"
    if (
        not ctx["history"]
        and not state.get("confirm_action_id")
        and "确认" in query
        and ("刚才" in query or "刚刚" in query)
    ):
        # A confirmation request with no prior turn and no pending action has
        # nothing to confirm; never invent a write proposal from it.
        plan.steps = [s for s in plan.steps if s.tool_name not in WRITE_RISKS]
    if negation_clarification:
        plan.steps = [s for s in plan.steps if s.tool_name not in WRITE_RISKS]
        plan.rationale = f"{plan.rationale};negation_read_only"
    if "get_refund_status" in planner._registry.names() and re.search(
        r"退款(进度|到哪|单|记录|状态|到账|到哪一步)|退到哪|退款到哪|到账了吗", query
    ):
        order_match = _ORDER_RE.search(query) or (
            _ORDER_RE.search(ctx.get("last_user_query") or "") if ctx.get("coreferential") else None
        )
        if order_match:
            existing = next((s for s in plan.steps if s.tool_name == "get_refund_status"), None)
            if existing is not None:
                existing.arguments = {"order_id": order_match.group(0).upper()}
            else:
                plan.steps.append(
                    PlanStep(
                        step_id=len(plan.steps) + 1,
                        goal="查询退款单进度",
                        tool_name="get_refund_status",
                        arguments={"order_id": order_match.group(0).upper()},
                    )
                )
            plan.rationale = f"{plan.rationale};refund_status_contract"
            planning_source = "refund_status_contract"
    # Validate every write step (not just the first one that becomes pending),
    # so an illegal follow-up write never remains in the visible plan trace.
    if not state.get("confirm_action_id"):
        for step in plan.steps:
            if (
                not step.tool_name
                or step.tool_name not in planner._registry.names()
                or planner._registry.get(step.tool_name).risk not in WRITE_RISKS
            ):
                continue
            tool = planner._registry.get(step.tool_name)
            order = await _load_write_order(step.arguments.get("order_id"), state["user_id"])
            if step.arguments.get("order_id") and order is None:
                step.tool_name = "get_order"
                step.goal = "核对订单是否存在及归属"
            elif (
                tool.name == "cancel_order"
                and order is not None
                and order.status
                not in {
                    OrderStatus.CREATED,
                    OrderStatus.PAID,
                }
            ):
                step.tool_name = "get_order"
                step.goal = "核对订单状态，判断是否可取消"
            elif (
                tool.name in {"create_return_request", "create_refund_request"}
                and order is not None
                and any(item.customized for item in order.items)
            ):
                step.tool_name = "get_order"
                step.goal = "核对定制商品限制，判断是否可申请无理由退货"
    pending = None
    for step in plan.steps:
        if (
            not step.tool_name
            or step.tool_name not in planner._registry.names()
            or planner._registry.get(step.tool_name).risk not in WRITE_RISKS
            or state.get("confirm_action_id")
        ):
            continue
        tool = planner._registry.get(step.tool_name)
        order = await _load_write_order(step.arguments.get("order_id"), state["user_id"])
        summary = _write_summary(tool.name, order)
        pending = ActionProposal(
            action_id=new_id("act_"),
            tool_name=tool.name,
            arguments=step.arguments,
            risk=tool.risk,
            summary=summary,
            user_id=state["user_id"],
            session_id=state["session_id"],
        )
        try:
            await ActionProposalRepository(get_db_session()).create(pending)
        except RuntimeError:
            pass  # direct node invocation in unit tests without a DB session
        break
    return {
        "plan": plan,
        "pending_action": pending,
        "planning_source": planning_source,
        "fallback_reason": fallback_reason,
    }


async def _load_write_order(order_id: str | None, user_id: str):
    if not order_id:
        return None
    try:
        return await OrderRepository(get_db_session()).get_visible_order(order_id, user_id)
    except (RuntimeError, AppError):
        return None


async def _resolve_order_by_product(query: str, user_id: str) -> str | None:
    """Resolve a single unambiguous visible order from a product name in the query."""
    try:
        orders = await OrderRepository(get_db_session()).list_orders_for_user(user_id, limit=20)
    except (RuntimeError, AppError):
        return None
    matches = [
        order.order_id
        for order in orders
        if any(item.name and item.name in query for item in order.items)
    ]
    return matches[0] if len(matches) == 1 else None


def _write_summary(tool_name: str, order) -> str:
    base = f"即将执行 {tool_name}，需要你确认后才会真正提交。"
    if order is None:
        return base
    items = "、".join(f"{item.name}×{item.quantity}" for item in order.items[:3])
    return (
        f"订单 {order.order_id}（{order.status.value}，¥{order.total_cents / 100:.2f}"
        + (f"，{items}" if items else "")
        + f"）即将执行 {tool_name}，需要你确认后才会真正提交。"
    )
