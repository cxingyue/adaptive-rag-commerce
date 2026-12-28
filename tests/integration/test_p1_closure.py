"""P1 demo closure: catalog cards, identity-bound HITL and human handoff tickets."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.exceptions import InvalidRequestError
from app.core.request_scope import request_session
from app.repositories.db import init_schema
from app.repositories.handoff_repository import ActionProposalRepository, HandoffTicketRepository
from app.repositories.order_repository import OrderRepository
from app.schemas.chat import ActionProposal
from app.services.chat_service import _extract_product_cards
from app.services.seed import seed_demo_data
from app.tools.aftersale_tools import CancelOrderTool
from app.tools.base import ToolContext
from app.tools.knowledge_tools import EscalateToHumanTool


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


@pytest.mark.asyncio
async def test_seed_catalog_has_display_metadata(session_factory) -> None:
    async with request_session(session_factory) as session:
        repo = OrderRepository(session)
        product = await repo.get_product("SKU-HEADSET")
        assert product is not None
        assert product.image_url == "/products/SKU-HEADSET.svg"
        assert product.product_url == "/products/SKU-HEADSET"
        assert product.specs["续航"] == "40 小时"
        found = await repo.search_products("耳机")
        assert len(found) >= 1
        assert found[0].sku == "SKU-HEADSET"


@pytest.mark.asyncio
async def test_product_cards_extracted_from_tool_results(session_factory) -> None:
    async with request_session(session_factory) as session:
        from app.tools.product_tools import SearchProductsTool

        result = await SearchProductsTool(OrderRepository(session)).run(
            {"query": "耳机"}, ToolContext(user_id="u_demo", session_id="s", trace_id="t")
        )
        cards = _extract_product_cards([result])
        assert len(cards) >= 1
        assert cards[0].sku == "SKU-HEADSET"
        assert cards[0].product_url == "/products/SKU-HEADSET"
        assert "SKU-EARBUDS" in {c.sku for c in cards}


@pytest.mark.asyncio
async def test_other_users_order_is_invisible_to_demo_user(session_factory) -> None:
    async with request_session(session_factory) as session:
        tool = CancelOrderTool(OrderRepository(session))
        ctx = ToolContext(user_id="u_demo", session_id="s", trace_id="t")
        with pytest.raises(InvalidRequestError, match="order not found"):
            await tool.execute(tool.parse({"order_id": "ORD10004"}), ctx)


@pytest.mark.asyncio
async def test_action_proposal_bound_to_user_and_session(session_factory) -> None:
    async with request_session(session_factory) as session:
        repo = ActionProposalRepository(session)
        proposal = ActionProposal(
            action_id="act_1",
            tool_name="cancel_order",
            arguments={"order_id": "ORD10003"},
            risk="destructive",
            summary="确认取消订单",
            user_id="u_demo",
            session_id="sess_1",
        )
        await repo.create(proposal)
        row = await repo.verify(
            "act_1",
            user_id="u_demo",
            session_id="sess_1",
            tool_name="cancel_order",
            arguments={"order_id": "ORD10003"},
        )
        assert row.status == "pending"
        with pytest.raises(InvalidRequestError):
            await repo.verify(
                "act_1",
                user_id="u_other",
                session_id="sess_1",
                tool_name="cancel_order",
                arguments={"order_id": "ORD10003"},
            )
        with pytest.raises(InvalidRequestError):
            await repo.verify(
                "act_1",
                user_id="u_demo",
                session_id="sess_1",
                tool_name="cancel_order",
                arguments={"order_id": "ORD10001"},
            )
        await repo.mark_used(row)
        with pytest.raises(InvalidRequestError):
            await repo.verify(
                "act_1",
                user_id="u_demo",
                session_id="sess_1",
                tool_name="cancel_order",
                arguments={"order_id": "ORD10003"},
            )


@pytest.mark.asyncio
async def test_escalate_to_human_creates_persisted_ticket(session_factory) -> None:
    async with request_session(session_factory) as session:
        tool = EscalateToHumanTool()
        ctx = ToolContext(user_id="u_demo", session_id="sess_1", trace_id="tr_1")
        result = await tool.run(
            {"reason": "用户对退款金额有异议", "trigger": "high_risk", "priority": "high"}, ctx
        )
        assert result.success
        ticket_id = result.output["ticket_id"]
        assert result.output["status"] == "queued"
        assert result.output["trigger"] == "high_risk"
        repo = HandoffTicketRepository(session)
        ticket = await repo.get(ticket_id)
        assert ticket is not None
        assert ticket.user_id == "u_demo"
        assert ticket.reason == "用户对退款金额有异议"
        updated = await repo.update(ticket_id, status="claimed", agent_note="人工已接手")
        assert updated is not None and updated.status == "claimed"
        assert updated.agent_note == "人工已接手"


def test_catalog_api_and_product_page() -> None:
    from app.config.settings import clear_settings_cache
    from app.main import create_app

    clear_settings_cache()
    with TestClient(create_app()) as client:
        products = client.get("/api/v1/products")
        assert products.status_code == 200
        assert len(products.json()) >= 10
        detail = client.get("/api/v1/products/SKU-HEADSET")
        assert detail.status_code == 200
        assert detail.json()["specs"]["续航"] == "40 小时"
        page = client.get("/products/SKU-HEADSET")
        assert page.status_code == 200
        assert "降噪耳机 Pro" in page.text
        assert "/products/SKU-HEADSET.svg" in page.text
        icon = client.get("/favicon.ico")
        assert icon.status_code == 200
        assert icon.headers["content-type"] == "image/x-icon"
        svg = client.get("/products/SKU-HEADSET.svg")
        assert svg.status_code == 200
        assert svg.headers["content-type"] == "image/svg+xml"
