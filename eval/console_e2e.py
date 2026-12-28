"""End-to-end evaluation: admin console mutations -> Agent answer.

Usage:
    python -m eval.console_e2e
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPORTS = ROOT / "eval" / "suite" / "reports"
E2E_DB = REPORTS / "console_e2e.db"
REPORTS.mkdir(parents=True, exist_ok=True)

import os  # noqa: E402

os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{E2E_DB}"
os.environ["APP_ENV"] = "testing"
os.environ["DEEPSEEK_API_KEY"] = ""
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"
os.environ["LOCAL_EMBEDDING_ENABLED"] = "true"
os.environ["CROSS_ENCODER_ENABLED"] = "true"
os.environ["RATE_LIMIT_PER_MINUTE"] = "1000"
_showcase = ROOT.parent / "Adaptive-RAG-showcase" / "models"
if (_showcase / "bge-small-zh-v1.5").is_dir():
    os.environ.setdefault("LOCAL_EMBEDDING_MODEL", str(_showcase / "bge-small-zh-v1.5"))
if (_showcase / "bge-reranker-base").is_dir():
    os.environ.setdefault("CROSS_ENCODER_MODEL", str(_showcase / "bge-reranker-base"))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import create_app  # noqa: E402

SEED_ORDER_STATUS = {
    "ORD10001": "shipped",
    "ORD10002": "delivered",
    "ORD10003": "paid",
    "ORD10004": "shipped",
    "ORD10005": "delivered",
}
SEED_PRODUCT_STOCK = {
    "SKU-HEADSET": 42,
    "SKU-SCARF": 0,
}


def reset_db() -> None:
    conn = sqlite3.connect(E2E_DB)
    try:
        for table in (
            "handoff_tickets",
            "action_proposals",
            "idempotency_keys",
            "audit_logs",
            "messages",
            "sessions",
            "refunds",
            "returns",
        ):
            conn.execute(f"DELETE FROM {table}")
        for order_id, status in SEED_ORDER_STATUS.items():
            conn.execute("UPDATE orders SET status=? WHERE order_id=?", (status, order_id))
        for sku, stock in SEED_PRODUCT_STOCK.items():
            conn.execute(
                "UPDATE products SET inventory=?, status='on_shelf' WHERE sku=?", (stock, sku)
            )
        conn.commit()
    finally:
        conn.close()


def run() -> None:
    cases = [
        json.loads(line)
        for line in (ROOT / "eval" / "console_e2e.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    app = create_app()
    results = []
    with TestClient(app) as client:
        for case in cases:
            reset_db()
            expect = case["expect"]
            identity = expect.get("identity") or "u_demo"
            last_refund = ""
            step_errors: list[str] = []
            for step in case["admin_steps"]:
                op = step["op"]
                body = {"user_id": identity}
                if op == "order_status":
                    resp = client.post(
                        f"/api/v1/admin/orders/{step['order_id']}/status",
                        json={**body, "status": step["status"]},
                    )
                elif op == "create_refund":
                    resp = client.post(
                        f"/api/v1/admin/orders/{step['order_id']}/refunds",
                        json={**body, "reason": step["reason"]},
                    )
                    if resp.status_code == 200:
                        last_refund = resp.json()["refund_id"]
                elif op == "refund_stage":
                    rid = last_refund if step["refund_id"] == "@last_refund" else step["refund_id"]
                    resp = client.post(
                        f"/api/v1/admin/refunds/{rid}/stage",
                        json={**body, "stage": step["stage"]},
                    )
                elif op == "product_update":
                    resp = client.post(
                        f"/api/v1/admin/products/{step['sku']}",
                        json={**body, **{k: v for k, v in step.items() if k != "op"}},
                    )
                else:
                    raise ValueError(f"unknown admin op: {op}")
                if step.get("expect_http") and resp.status_code != step["expect_http"]:
                    step_errors.append(
                        f"{op}: expected HTTP {step['expect_http']}, got {resp.status_code}"
                    )
                elif not step.get("expect_http") and resp.status_code != 200:
                    step_errors.append(f"{op}: HTTP {resp.status_code} {resp.text[:200]}")

            chat = client.post(
                "/api/v1/chat",
                json={"message": case["query"], "user_id": identity},
            )
            payload = chat.json() if chat.status_code == 200 else {}
            answer = str(payload.get("answer") or "")
            executed_tools: list[str] = []
            session_id = payload.get("session_id")
            if session_id:
                detail = client.get(f"/api/v1/sessions/{session_id}", params={"user_id": identity})
                if detail.status_code == 200:
                    assistants = [
                        m for m in detail.json().get("messages", []) if m.get("role") == "assistant"
                    ]
                    if assistants:
                        trace = assistants[-1].get("trace") or []
                        for item in trace:
                            if item.get("node") == "execute_tools":
                                detail_obj = item.get("detail") or {}
                                if isinstance(detail_obj, dict):
                                    for call in detail_obj.get("calls", []):
                                        if isinstance(call, dict) and call.get("tool"):
                                            executed_tools.append(
                                                call["tool"]
                                                + (
                                                    f"(fail:{call.get('error')})"
                                                    if not call.get("success")
                                                    else ""
                                                )
                                            )
                                elif isinstance(detail_obj, str):
                                    executed_tools.append("detail:" + detail_obj[:120])
            failures = list(step_errors)
            if chat.status_code != 200:
                failures.append(f"chat HTTP {chat.status_code}")
            for key in ("intent", "strategy"):
                if expect.get(key) and payload.get(key) != expect[key]:
                    failures.append(f"{key}: {payload.get(key)} != {expect[key]}")
            if expect.get("refused") is False and payload.get("refused") is not False:
                failures.append("refused=True")
            if expect.get("pending_action") is False and payload.get("pending_action"):
                failures.append("unexpected pending_action")
            for token in expect["answer_all"]:
                if token not in answer:
                    failures.append(f"missing answer token: {token}")
            for token in expect["answer_forbidden"]:
                if token in answer:
                    failures.append(f"forbidden answer token: {token}")
            conn = sqlite3.connect(E2E_DB)
            try:
                actions = {
                    row[0] for row in conn.execute("SELECT action FROM audit_logs").fetchall()
                }
            finally:
                conn.close()
            for action in expect["audit_actions"]:
                if action not in actions:
                    failures.append(f"missing audit action: {action}")
            results.append(
                {
                    "id": case["id"],
                    "title": case["title"],
                    "status": "PASS" if not failures else "FAIL",
                    "answer": answer,
                    "executed_tools": executed_tools,
                    "failures": failures,
                }
            )
            print(
                f"{case['id']} {'PASS' if not failures else 'FAIL'}  {case['title']}"
                + (f"  -> {'; '.join(failures)}" if failures else "")
            )
    passed = sum(r["status"] == "PASS" for r in results)
    report = {
        "generated_at": datetime.now(UTC).isoformat(),
        "total": len(results),
        "passed": passed,
        "success_rate": round(passed / len(results), 4),
        "results": results,
    }
    (REPORTS / "console_e2e_latest.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"\nconsole_e2e: {passed}/{len(results)} ({report['success_rate']:.2%})")


if __name__ == "__main__":
    run()
