"""Session deletion API and per-turn trace UI regression tests."""

import asyncio
from pathlib import Path

from fastapi.testclient import TestClient

from app.config.settings import clear_settings_cache
from app.main import create_app
from app.repositories.session_repository import SessionRepository


async def _seed_session(factory, session_id: str, user_id: str) -> None:
    async with factory() as db:
        repo = SessionRepository(db)
        await repo.get_or_create(session_id, user_id)
        await repo.append_message(session_id, "user", "你好")
        await repo.append_message(
            session_id,
            "assistant",
            "你好，有什么可以帮您？",
            trace=[{"node": "apply_guardrail", "detail": {"passed": True}}],
            meta={"intent": "greeting", "strategy": "direct"},
        )
        await db.commit()


def test_delete_session_removes_local_messages(tmp_path, monkeypatch) -> None:
    db_path = tmp_path / "sessions.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_path}")
    clear_settings_cache()
    with TestClient(create_app()) as client:
        factory = client.app.state.container.session_factory
        asyncio.run(_seed_session(factory, "sess_del_test", "u_demo"))

        detail = client.get("/api/v1/sessions/sess_del_test")
        assert detail.status_code == 200
        assert len(detail.json()["messages"]) == 2
        assert detail.json()["messages"][1]["trace"]

        # Another user cannot delete this session.
        assert client.delete("/api/v1/sessions/sess_del_test?user_id=u_other").status_code == 404
        deleted = client.delete("/api/v1/sessions/sess_del_test?user_id=u_demo")
        assert deleted.status_code == 200
        assert deleted.json()["deleted"] == "sess_del_test"

        assert client.get("/api/v1/sessions/sess_del_test").status_code == 404
        sessions = client.get("/api/v1/sessions?user_id=u_demo").json()
        assert all(s["session_id"] != "sess_del_test" for s in sessions)
    clear_settings_cache()


def test_web_ui_supports_delete_and_per_turn_trace() -> None:
    html = (Path(__file__).resolve().parents[2] / "app" / "web" / "index.html").read_text(
        encoding="utf-8"
    )
    assert "CHAT_ICON" in html and "◌" not in html
    assert "sdel" in html and "method:'DELETE'" in html
    assert "attachTraceButton" in html and "trace_summary" in html
