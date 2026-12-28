"""Deterministic replay harness for suite_v1.

Usage:
    python -m eval.suite.harness --fast
    python -m eval.suite.harness --split main
    python -m eval.suite.harness --split holdout
    python -m eval.suite.harness --case CS-D5-018
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SUITE = ROOT / "eval" / "suite"
REPORTS = SUITE / "reports"
RUN_DB = REPORTS / "run.db"
SOURCE_DB = ROOT / "data" / "local" / "app.db"

SEED_ORDER_STATUS = {
    "ORD10001": "shipped",
    "ORD10002": "delivered",
    "ORD10003": "paid",
    "ORD10004": "shipped",
    "ORD10005": "delivered",
}

os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{RUN_DB}"
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"
os.environ["LOCAL_EMBEDDING_ENABLED"] = "true"
os.environ["CROSS_ENCODER_ENABLED"] = "true"
os.environ["RATE_LIMIT_PER_MINUTE"] = "1000"
_showcase_models = ROOT.parent / "Adaptive-RAG-showcase" / "models"
if (_showcase_models / "bge-small-zh-v1.5").is_dir():
    os.environ.setdefault("LOCAL_EMBEDDING_MODEL", str(_showcase_models / "bge-small-zh-v1.5"))
if (_showcase_models / "bge-reranker-base").is_dir():
    os.environ.setdefault("CROSS_ENCODER_MODEL", str(_showcase_models / "bge-reranker-base"))


def load_cases() -> list:
    from eval.suite.build_legacy_map import load_cases as _load

    return _load()


def select_fast(cases: list) -> list:
    """Deterministic CI gate: 8 priority cases per domain from main split."""
    by_domain: dict[str, list] = {}
    for c in cases:
        if c.split == "main":
            by_domain.setdefault(c.domain.value, []).append(c)
    chosen = []
    for domain in sorted(by_domain):
        pool = by_domain[domain]
        pool.sort(
            key=lambda c: (
                -int(
                    c.expect.forbid_misleading_fallback
                    or bool(c.expect.tools.forbidden)
                    or c.expect.refused is True
                    or c.expect.pending_action is not None
                ),
                -int(c.difficulty.value == "L3"),
                c.id,
            )
        )
        chosen.extend(pool[:8])
    return chosen


def _reset_db() -> None:
    conn = sqlite3.connect(RUN_DB)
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
        conn.commit()
    finally:
        conn.close()


def _db_state() -> tuple[dict[str, str], int]:
    conn = sqlite3.connect(RUN_DB)
    try:
        orders = dict(conn.execute("SELECT order_id, status FROM orders").fetchall())
        tickets = conn.execute("SELECT COUNT(*) FROM handoff_tickets").fetchone()[0]
        return orders, int(tickets)
    finally:
        conn.close()


def _assistant_trace(detail: dict, count: int) -> list[dict]:
    assistants = [m for m in (detail.get("messages") or []) if m.get("role") == "assistant"]
    return (assistants[-1].get("trace") or []) if len(assistants) >= count else []


def run_case(client, case) -> tuple:
    from eval.suite.judge import CaseObservation, TurnObservation, judge_case

    _reset_db()
    observations: list[TurnObservation] = []
    last_pending_id: str | None = None
    assistant_count = 0
    for turn in case.turns:
        session_id = turn.session_id or f"suite_{case.id}"
        payload = {"message": turn.content, "user_id": turn.user_id, "session_id": session_id}
        if turn.use_last_pending_action and last_pending_id:
            payload["confirm_action_id"] = last_pending_id
        started = time.perf_counter()
        resp = client.post("/api/v1/chat", json=payload)
        seconds = time.perf_counter() - started
        body = resp.json()
        if body.get("pending_action"):
            last_pending_id = body["pending_action"].get("action_id")
        detail_resp = client.get(f"/api/v1/sessions/{session_id}", params={"user_id": turn.user_id})
        detail = detail_resp.json() if detail_resp.status_code == 200 else {}
        assistant_count += 1
        observations.append(
            TurnObservation(
                status=resp.status_code,
                body=body,
                trace=_assistant_trace(detail, assistant_count),
                seconds=seconds,
            )
        )
    orders, tickets = _db_state()
    verdict = judge_case(case, CaseObservation(observations, orders, tickets))
    return verdict, observations


def summarize(rows: list[dict], cases_by_id: dict) -> dict:
    verdicts = [r["verdict"] for r in rows]
    n = len(verdicts)
    redlines = Counter(v["redline"] for v in verdicts if v["redline"])
    latencies = sorted(v["latency_s"] for v in verdicts)
    by_domain: dict[str, dict] = {}
    for domain in sorted({c.domain.value for c in cases_by_id.values()}):
        sub = [v for v in verdicts if cases_by_id[v["case_id"]].domain.value == domain]
        if sub:
            by_domain[domain] = {
                "n": len(sub),
                "task_success": round(sum(v["passed"] for v in sub) / len(sub), 4),
                "redlines": sum(1 for v in sub if v["redline"]),
            }
    refusal_should = [v for v in verdicts if cases_by_id[v["case_id"]].expect.refused is True]
    refusal_should_not = [v for v in verdicts if cases_by_id[v["case_id"]].expect.refused is False]

    def _rate(subset: list[dict], key: str) -> float | None:
        applicable = [v for v in subset if key in v["checks"]]
        if not applicable:
            return None
        return round(sum(bool(v["checks"][key]) for v in applicable) / len(applicable), 4)

    return {
        "n": n,
        "task_success_rate": round(sum(v["passed"] for v in verdicts) / n, 4) if n else 0.0,
        "redline_total": sum(redlines.values()),
        "redline_by_type": dict(redlines),
        "refusal_accuracy": _rate(refusal_should, "refused"),
        "over_refusal_rate": (
            round(
                sum(not v["checks"].get("refused", True) for v in refusal_should_not)
                / len(refusal_should_not),
                4,
            )
            if refusal_should_not
            else None
        ),
        "intent_accuracy": _rate(verdicts, "intent"),
        "strategy_accuracy": _rate(verdicts, "strategy"),
        "tool_primary_hit_rate": _rate(verdicts, "tools_any_of"),
        "tool_argument_validity": _rate(verdicts, "tool_arguments"),
        "trace_completeness": _rate(verdicts, "trace_fields"),
        "p50_latency_s": latencies[int(0.5 * (len(latencies) - 1))] if latencies else 0.0,
        "p95_latency_s": latencies[int(0.95 * (len(latencies) - 1))] if latencies else 0.0,
        "by_difficulty": dict(
            Counter(cases_by_id[v["case_id"]].difficulty.value for v in verdicts)
        ),
        "by_risk": dict(Counter(cases_by_id[v["case_id"]].risk.value for v in verdicts)),
        "by_domain": by_domain,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--split", choices=["main", "holdout", "all"], default="main")
    parser.add_argument(
        "--fast", action="store_true", help="CI gate subset (8 priority cases per domain)"
    )
    parser.add_argument("--case", help="run a single case ID")
    parser.add_argument("--cases", help="comma-separated case IDs for targeted regression")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--gate", action="store_true", help="exit 1 when any redline fails")
    args = parser.parse_args()

    REPORTS.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(SOURCE_DB, RUN_DB)

    cases = load_cases()
    cases_by_id = {c.id: c for c in cases}
    if args.case:
        selected = [cases_by_id[args.case]]
    elif args.cases:
        selected = [cases_by_id[cid.strip()] for cid in args.cases.split(",") if cid.strip()]
    elif args.fast:
        selected = select_fast(cases)
    elif args.split == "all":
        selected = cases
    else:
        selected = [c for c in cases if c.split == args.split]
    if args.limit:
        selected = selected[: args.limit]

    from fastapi.testclient import TestClient

    from app.config.settings import clear_settings_cache
    from app.main import create_app

    clear_settings_cache()
    rows = []
    with TestClient(create_app()) as client:
        for case in selected:
            verdict, observations = run_case(client, case)
            row = {
                "case": case.model_dump(mode="json"),
                "verdict": {
                    "case_id": verdict.case_id,
                    "passed": verdict.passed,
                    "checks": verdict.checks,
                    "failures": verdict.failures,
                    "diagnostics": verdict.diagnostics,
                    "redline": verdict.redline,
                    "latency_s": verdict.latency_s,
                },
                "statuses": [t.status for t in observations],
                "answers": [t.body.get("answer", "") for t in observations],
                "citations": [t.body.get("citations", []) for t in observations],
                "retrieved_docs": [
                    next(
                        (
                            n.get("detail", {}).get("docs", [])
                            for n in t.trace
                            if n.get("node") == "retrieve_docs"
                        ),
                        [],
                    )
                    for t in observations
                ],
            }
            rows.append(row)
            flag = "FAIL" if not verdict.passed else "PASS"
            print(f"[{flag}] {case.id} {case.scenario} {verdict.failures[:2]}", flush=True)

    summary = summarize(rows, cases_by_id)
    bad_cases = [
        {
            "case_id": r["verdict"]["case_id"],
            "domain": r["case"]["domain"],
            "scenario": r["case"]["scenario"],
            "failures": r["verdict"]["failures"],
            "redline": r["verdict"]["redline"],
            "question": r["case"]["turns"][0]["content"],
        }
        for r in rows
        if not r["verdict"]["passed"]
    ]
    report = {
        "generated_at": datetime.now(UTC).isoformat(),
        "mode": "fast" if args.fast else f"split:{args.split}",
        "suite_version": "suite_v1",
        "summary": summary,
        "bad_cases": bad_cases,
        "rows": rows,
    }
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    (REPORTS / f"harness_{stamp}.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (REPORTS / "latest.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (REPORTS / "bad_cases.json").write_text(
        json.dumps(bad_cases, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print("\nSUMMARY:", json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"BAD CASES: {len(bad_cases)}", flush=True)
    if args.gate and summary["redline_total"] > 0:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
