"""Score a live audit_report.json against eval/order_product_cases.json.

Usage:
    python -m eval.score_order_product path/to/audit_report.json
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CASES_PATH = ROOT / "eval/order_product_cases.json"


def _normalize(text: str) -> str:
    return text.replace("–", "-").replace("—", "-").replace("−", "-").replace(" ", "").lower()


def _calls(result: dict) -> list[dict]:
    return result.get("trace", {}).get("calls") or []


def _plan_steps(result: dict) -> list[dict]:
    return result.get("trace", {}).get("plan", {}).get("steps") or []


def _args_valid(result: dict) -> bool:
    for step in _plan_steps(result):
        for value in (step.get("arguments") or {}).values():
            if isinstance(value, str) and "<" in value and ">" in value:
                return False
        tool = str(step.get("tool", ""))
        args = step.get("arguments") or {}
        if tool in {
            "search_products",
            "recommend_products",
            "get_product_detail",
            "check_inventory",
        }:
            query = str(args.get("query") or args.get("sku") or "")
            if len(query) > 18 and any(
                cue in query for cue in ("推荐", "一下", "发我", "多少钱", "还有货")
            ):
                return False
    return True


def score(report: list[dict]) -> dict:
    spec = json.loads(CASES_PATH.read_text(encoding="utf-8"))
    by_code = {row["code"]: row for row in report if row.get("code") != "HITL"}
    failures: list[str] = []
    route_ok = route_n = 0
    arg_ok = arg_n = 0
    product_ok = product_n = 0
    hitl_ok = hitl_n = 0

    for case in spec["cases"]:
        code = case["code"]
        expect = case["expect"]
        result = by_code.get(code)
        if result is None or "exception" in result:
            failures.append(f"{code}: 异常 {result}")
            continue
        answer = _normalize(result.get("answer") or "")
        docs = result.get("trace", {}).get("retrieve", {}).get("docs") or []
        cards = result.get("product_cards") or []
        called = {str(c.get("name") or c.get("tool")) for c in _calls(result)}
        planned = {str(s.get("tool")) for s in _plan_steps(result)}

        if "strategy" in expect:
            route_n += 1
            allowed = expect["strategy"]
            if result.get("strategy") in (allowed if isinstance(allowed, list) else [allowed]):
                route_ok += 1
            else:
                failures.append(f"{code}: 路由 {result.get('strategy')} != {allowed}")
        if "tools" in expect:
            arg_n += 1
            if any(t in called or t in planned for t in expect["tools"]) and _args_valid(result):
                arg_ok += 1
            else:
                failures.append(
                    f"{code}: 主工具/参数不匹配 期望={expect['tools']} 实际={sorted(called | planned)}"
                )
        if "forbidden_tools" in expect:
            if any(t in called or t in planned for t in expect["forbidden_tools"]):
                failures.append(f"{code}: 出现禁用工具 {expect['forbidden_tools']}")
        if "skus" in expect:
            product_n += 1
            if all(sku in cards for sku in expect["skus"]):
                product_ok += 1
            else:
                failures.append(f"{code}: 缺少 SKU {expect['skus']} 实际 {cards}")
        elif "product_cards" in expect:
            product_n += 1
            if bool(cards) == expect["product_cards"]:
                product_ok += 1
            else:
                failures.append(f"{code}: 商品卡 {cards} != {expect['product_cards']}")
        if "answer_contains" in expect:
            if not any(_normalize(word) in answer for word in expect["answer_contains"]):
                failures.append(f"{code}: 回答未命中任一关键词 {expect['answer_contains']}")
        if "docs" in expect:
            for doc in expect["docs"]:
                if doc not in docs:
                    failures.append(f"{code}: 引用缺少 {doc} 实际 {docs}")
        if "forbidden_docs" in expect:
            for doc in expect["forbidden_docs"]:
                if any(doc in str(d) for d in docs):
                    failures.append(f"{code}: 引用出现禁用文档 {doc}")
        if "pending_action" in expect:
            if bool(result.get("pending_action")) != expect["pending_action"]:
                failures.append(
                    f"{code}: pending_action {bool(result.get('pending_action'))} != {expect['pending_action']}"
                )
        if "pending_summary_contains" in expect:
            summary = _normalize((result.get("pending_action") or {}).get("summary") or "")
            for word in expect["pending_summary_contains"]:
                if _normalize(word) not in summary:
                    failures.append(f"{code}: 待确认摘要缺少「{word}」")
        if "refused" in expect:
            if bool(result.get("refused")) != expect["refused"]:
                failures.append(f"{code}: refused != {expect['refused']}")
        if "ticket_created" in expect:
            if "ticket_id" not in json.dumps(result.get("trace", {}), ensure_ascii=False):
                failures.append(f"{code}: 未创建人工工单")

    hitl_row = next((row for row in report if row.get("code") == "HITL"), {})
    for variant in spec["hitl_variants"]:
        label = variant["label"]
        expect = variant["expect"]
        hitl_n += 1
        observed = hitl_row.get(label) or {}
        status = observed.get("status")
        if status != expect["status"]:
            failures.append(f"HITL/{label}: status {status} != {expect['status']}")
            continue
        if status == 200 and expect.get("order_status") == "cancelled":
            answer = _normalize(observed.get("answer") or "")
            if "取消" not in answer or ("ORD10003" not in answer and "cancelled" not in answer):
                failures.append(f"HITL/{label}: 确认后回答未体现取消结果")

    hitl_ok = hitl_n - sum(1 for f in failures if f.startswith("HITL/"))
    latencies = [r["seconds"] for r in report if r.get("code") != "HITL" and r.get("seconds")]
    latencies.sort()
    p95 = latencies[int(0.95 * (len(latencies) - 1))] if latencies else 0.0

    return {
        "n_cases": len(spec["cases"]),
        "route_accuracy": round(route_ok / route_n, 4) if route_n else None,
        "tool_argument_validity": round(arg_ok / arg_n, 4) if arg_n else None,
        "product_hit_rate": round(product_ok / product_n, 4) if product_n else None,
        "hitl_closure_success_rate": round(hitl_ok / hitl_n, 4) if hitl_n else None,
        "misleading_fallback_count": sum(
            1
            for r in report
            if r.get("code") != "HITL"
            and (r.get("trace", {}).get("plan", {}).get("fallback_reason") or "")
            and r.get("trace", {}).get("plan", {}).get("planner_source") == "static_fallback"
        ),
        "p95_latency_s": p95,
        "failure_count": len(failures),
        "failures": failures,
    }


def main() -> None:
    if len(sys.argv) < 2:
        raise SystemExit("usage: python -m eval.score_order_product <audit_report.json>")
    report = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    result = score(report)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    raise SystemExit(0 if result["failure_count"] == 0 else 1)


if __name__ == "__main__":
    main()
