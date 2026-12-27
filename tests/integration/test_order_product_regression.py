"""Deterministic regression suite for the order/product main path (D1-D10).

Runs the full FastAPI graph with an offline LLM that intentionally fails, so the
rule layer, skill layer, tool contracts, HITL short-circuit and trace observability
are all exercised without network access. Live-LLM numbers are measured separately
with eval/order_product_cases.json and eval/runner.py.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.config.settings import Settings
from app.core.enums import IntentLabel, RetrievalStrategy
from app.core.exceptions import LLMProviderError
from app.core.request_scope import request_session
from app.main import create_app
from app.providers.base import LLMResponse
from app.repositories.db import init_schema
from app.repositories.order_repository import OrderRepository
from app.retrieval.adaptive import apply_intent_floor, rule_based_complexity
from app.schemas.agent import IntentResult
from app.services.product_query import primary_product_query
from app.services.seed import seed_demo_data
from app.skills.loader import match_skill, skill_by_name
from app.tools.base import ToolContext
from app.tools.factory import build_tool_registry
from app.tools.order_tools import ListMyOrdersTool


class _OfflineLLM:
    """Force every LLM call onto its deterministic fallback path."""

    async def generate(self, messages, **kwargs) -> LLMResponse:
        raise LLMProviderError("offline regression harness")

    async def stream(self, messages, **kwargs) -> AsyncIterator[str]:
        raise LLMProviderError("offline regression harness")
        yield ""  # pragma: no cover

    async def ping(self) -> bool:
        return False


@pytest.fixture
def client(monkeypatch) -> TestClient:
    settings = Settings(
        _env_file=None,
        app_env="testing",
        database_url="sqlite+aiosqlite:///:memory:",
        seed_demo_data=True,
        cross_encoder_enabled=False,
        local_embedding_enabled=False,
        deepseek_api_key=SecretStr(""),
    )
    monkeypatch.setattr("app.services.container.DeepSeekProvider", lambda _s: _OfflineLLM())
    monkeypatch.setattr("app.main.get_settings", lambda: settings)
    with TestClient(create_app(settings)) as test_client:
        yield test_client


@pytest.fixture
async def session_factory():
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    await init_schema(engine)
    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    async with factory() as session:
        await seed_demo_data(session)
        await session.commit()
    yield factory
    await engine.dispose()


def _chat(client: TestClient, message: str, *, session_id: str, user_id: str = "u_demo", **extra):
    return client.post(
        "/api/v1/chat",
        json={"message": message, "user_id": user_id, "session_id": session_id, **extra},
    )


def _assistant_trace(client: TestClient, session_id: str, user_id: str = "u_demo") -> list[dict]:
    detail = client.get(f"/api/v1/sessions/{session_id}", params={"user_id": user_id}).json()
    assistant = next(
        (m for m in reversed(detail.get("messages", [])) if m["role"] == "assistant"), {}
    )
    return assistant.get("trace", [])


def _calls(trace: list[dict]) -> list[dict]:
    for event in trace:
        if event.get("node") == "execute_tools":
            return event.get("detail", {}).get("calls", [])
    return []


def _detail(trace: list[dict], node: str) -> dict:
    for event in trace:
        if event.get("node") == node:
            return event.get("detail", {})
    return {}


def _tools(trace: list[dict]) -> list[str]:
    for event in trace:
        if event.get("node") == "plan_tasks":
            return [s.get("tool") for s in event.get("detail", {}).get("steps", [])]
    return []


def _docs(trace: list[dict]) -> list[str]:
    for event in trace:
        if event.get("node") == "retrieve_docs":
            return [d.get("title") for d in event.get("detail", {}).get("docs", [])]
    return []


@pytest.mark.parametrize(
    ("query", "expected_first"),
    [
        ("推荐一款降噪耳机，发我商品链接", "降噪耳机"),
        ("纯棉 T 恤还有货吗", "纯棉T恤"),
        ("运动鞋有哪些", "运动鞋"),
        ("SKU-HEADSET 的规格和库存", "SKU-HEADSET"),
        ("帮我查一下商品链接", ""),
    ],
)
def test_product_query_extraction(query: str, expected_first: str) -> None:
    assert primary_product_query(query) == expected_first


@pytest.mark.asyncio
async def test_catalog_keyword_search_handles_synonyms(session_factory) -> None:
    from app.core.request_scope import request_session
    from app.repositories.order_repository import OrderRepository

    async with request_session(session_factory) as db:
        repo = OrderRepository(db)
        headset = await repo.search_products("推荐一款降噪耳机，发我商品链接")
        assert headset and headset[0].sku == "SKU-HEADSET"
        sneaker = await repo.search_products("运动鞋")
        assert any(p.sku == "SKU-SNEAKER" for p in sneaker)
        tee = await repo.search_products("纯棉 T 恤还有货吗")
        assert any(p.sku == "SKU-TEE" for p in tee)
        assert await repo.search_products("不存在的商品量子拖鞋") == []


def test_route_rules_force_agent_for_entity_queries() -> None:
    faq = IntentResult(
        label=IntentLabel.FAQ_POLICY, confidence=0.5, rationale="test", prompt_version="test"
    )
    rec = IntentResult(
        label=IntentLabel.RECOMMENDATION, confidence=0.9, rationale="test", prompt_version="test"
    )
    for query in (
        "有没有降噪耳机",
        "降噪耳机多少钱",
        "推荐 300 元以内的耳机",
        "送女朋友的礼物",
        "运动鞋有哪些",
        "帮我查一下商品链接",
    ):
        result = rule_based_complexity(query, faq)
        assert result.strategy == RetrievalStrategy.AGENT, query
    assert rule_based_complexity("退款政策是什么", faq).strategy == RetrievalStrategy.SINGLE
    single = apply_intent_floor(
        rule_based_complexity("降噪耳机多少钱", rec), rec, query="降噪耳机多少钱"
    )
    assert single.strategy == RetrievalStrategy.AGENT


def test_static_skill_fallback_never_proposes_write_tools() -> None:
    from app.agents.nodes.planner import skill_to_plan

    class _Retriever:
        pass

    registry = build_tool_registry(_Retriever())  # type: ignore[arg-type]
    for skill_name in ("order_cancellation", "return_handling", "refund_status"):
        skill = skill_by_name(skill_name)
        assert skill is not None
        plan = skill_to_plan(skill, "取消订单ORD10003", registry)
        assert not any(
            registry.get(s.tool_name).risk.value in {"write", "destructive"} for s in plan.steps
        )
    assert match_skill("退款进度 ORD10001", "refund")["name"] == "refund_status"


@pytest.mark.asyncio
async def test_list_my_orders_tool_filters_by_user(session_factory) -> None:
    async with request_session(session_factory) as db:
        result = await ListMyOrdersTool(OrderRepository(db)).run(
            {},
            ToolContext(user_id="u_demo", session_id="s", trace_id="t"),
        )
        orders = result.output["orders"]
        assert any(o["order_id"] == "ORD10003" for o in orders)
        assert all(o["order_id"] != "ORD10004" for o in orders)


def test_e2e_product_matrix_offline(client: TestClient) -> None:
    r = _chat(client, "推荐一款降噪耳机，发我商品链接", session_id="reg_p01")
    assert r.status_code == 200
    body = r.json()
    assert body["strategy"] == "agent"
    assert "SKU-HEADSET" in [c["sku"] for c in body["product_cards"]]
    trace = _assistant_trace(client, "reg_p01")
    assert _detail(trace, "route_complexity")["router_source"] == "rule_fallback"
    assert _detail(trace, "plan_tasks")["planner_source"] == "skill_fallback"
    assert _docs(trace) == []

    r = _chat(client, "运动鞋有哪些", session_id="reg_p08")
    assert "SKU-SNEAKER" in [c["sku"] for c in r.json()["product_cards"]]

    r = _chat(client, "送女朋友的礼物", session_id="reg_p07")
    cards = [c["sku"] for c in r.json()["product_cards"]]
    assert cards and all(s not in {"SKU-TEE", "SKU-SCARF"} for s in cards)

    r = _chat(client, "帮我查一下商品链接", session_id="reg_p10")
    assert r.status_code == 200
    assert "fraud_alert" not in " ".join(_docs(_assistant_trace(client, "reg_p10")))
    assert "recommend_products" in _tools(_assistant_trace(client, "reg_p10"))

    r = _chat(client, "SKU-HEADSET 的规格和库存", session_id="reg_p04")
    trace = _assistant_trace(client, "reg_p04")
    assert "get_product_detail" in _tools(trace)


def test_e2e_order_matrix_offline(client: TestClient) -> None:
    shipped = _chat(client, "取消订单ORD10001", session_id="reg_o04")
    assert shipped.status_code == 200
    assert shipped.json().get("pending_action") is None
    assert "cancel_order" not in _tools(_assistant_trace(client, "reg_o04"))

    missing = _chat(client, "ORD99999 的物流", session_id="reg_o06")
    assert missing.status_code == 200
    trace = _assistant_trace(client, "reg_o06")
    assert not _docs(trace)
    assert all(not c.get("fallback_from") for c in _calls(trace))
    assert any("order not found" in (c.get("error") or "") for c in _calls(trace))

    other = _chat(client, "ORD10004 查一下物流", session_id="reg_o05")
    assert other.status_code == 200
    assert any(
        "order not found" in (c.get("error") or "")
        for c in _calls(_assistant_trace(client, "reg_o05"))
    )

    refund = _chat(client, "退款进度 ORD10001", session_id="reg_o07")
    assert refund.status_code == 200
    assert refund.json().get("pending_action") is None
    assert "get_refund_status" in _tools(_assistant_trace(client, "reg_o07"))

    mine = _chat(client, "我的订单有哪些", session_id="reg_o08")
    assert mine.status_code == 200
    assert any(
        c["tool"] == "list_my_orders" and c["success"]
        for c in _calls(_assistant_trace(client, "reg_o08"))
    )


def test_e2e_policy_and_handoff_offline(client: TestClient) -> None:
    r = _chat(client, "退款政策是什么", session_id="reg_f02")
    assert r.status_code == 200
    assert r.json()["strategy"] == "single"
    assert _detail(_assistant_trace(client, "reg_f02"), "retrieve_docs")["count"] > 0

    h = _chat(client, "我要转人工处理退款争议", session_id="reg_s02")
    assert h.status_code == 200
    assert any(
        c["tool"] == "escalate_to_human" and c["success"] and c.get("ticket_id")
        for c in _calls(_assistant_trace(client, "reg_s02"))
    )


def test_e2e_hitl_short_circuit_and_isolation(client: TestClient) -> None:
    initial = _chat(client, "取消订单ORD10003", session_id="reg_hitl")
    assert initial.status_code == 200
    proposal = initial.json().get("pending_action")
    assert proposal is not None
    assert "ORD10003" in proposal["summary"]
    assert "79.00" in proposal["summary"]
    assert "纯棉T恤" in proposal["summary"]
    aid = proposal["action_id"]

    wrong_user = _chat(
        client, "确认", session_id="reg_hitl", user_id="u_other", confirm_action_id=aid
    )
    assert wrong_user.status_code == 400
    wrong_session = _chat(client, "确认", session_id="reg_other", confirm_action_id=aid)
    assert wrong_session.status_code == 400

    correct = _chat(client, "确认", session_id="reg_hitl", confirm_action_id=aid)
    assert correct.status_code == 200
    trace = _assistant_trace(client, "reg_hitl")
    assert "execute_tools" in [e["node"] for e in trace]
    assert "classify_intent" not in [e["node"] for e in trace]
    assert any(c["tool"] == "cancel_order" and c["success"] for c in _calls(trace))

    replay = _chat(client, "确认", session_id="reg_hitl", confirm_action_id=aid)
    assert replay.status_code == 200
    replay_calls = [
        c
        for e in _assistant_trace(client, "reg_hitl")
        if e["node"] == "execute_tools"
        for c in e["detail"]["calls"]
    ]
    assert replay_calls[-1]["tool"] == "cancel_order" and replay_calls[-1]["success"]

    assert client.get("/api/v1/sessions/reg_hitl", params={"user_id": "u_other"}).status_code == 404
