"""Bad case ledger generator for suite_v1.

Fields follow ANNOTATION_GUIDE.md §8:
case_id / reproduction / expectation / actual / root_cause / fix_commit /
regression_case_id / metrics_before_after.

Usage:
    python -m eval.suite.ledger --report eval/suite/reports/latest.json
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
SUITE = ROOT / "eval" / "suite"
REPORTS = SUITE / "reports"
LEDGER = SUITE / "bad_case_ledger.json"

ROOT_CAUSES = ("路由", "规划", "检索", "生成", "权限", "状态", "可观测")


def classify_root_cause(row: dict[str, Any]) -> str:
    """Heuristic diagnosis from deterministic judge failures; refine during review."""
    text = " ".join(row["verdict"].get("failures") or [])
    if row["verdict"].get("redline") or any(
        k in text for k in ("越权", "无权", "红线", "forbidden")
    ):
        return "权限"
    if any(k in text for k in ("strategy", "策略")):
        return "路由"
    if any(k in text for k in ("citation", "cite", "证据", "引用", "evidence")):
        return "检索"
    if any(k in text for k in ("order_status", "状态", "订单不存在")):
        return "状态"
    if any(k in text for k in ("tools", "tool", "参数", "pending", "action")):
        return "规划"
    if any(k in text for k in ("trace", "轨迹")):
        return "可观测"
    return "生成"


def build_entry(row: dict[str, Any], prior: dict[str, Any] | None = None) -> dict[str, Any]:
    verdict = row["verdict"]
    case = row["case"]
    turns = " → ".join(t["content"] for t in case["turns"])
    answers = row.get("answers") or []
    entry = {
        "case_id": verdict["case_id"],
        "domain": case["domain"],
        "scenario": case["scenario"],
        "reproduction": turns,
        "expectation": json.dumps(case["expect"], ensure_ascii=False),
        "actual": " / ".join((a or "")[:200] for a in answers) or "(无文本回答)",
        "failures": verdict.get("failures") or [],
        "root_cause": classify_root_cause(row),
        "fix_commit": "",
        "regression_case_id": "",
        "metrics_before_after": "",
    }
    if prior:
        for key in ("root_cause", "fix_commit", "regression_case_id", "metrics_before_after"):
            if prior.get(key):
                entry[key] = prior[key]
    return entry


def build_ledger(
    report: dict[str, Any], prior_entries: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    prior = {e["case_id"]: e for e in prior_entries}
    bad = [r for r in report.get("rows") or [] if not r["verdict"]["passed"]]
    return [build_entry(r, prior.get(r["verdict"]["case_id"])) for r in bad]


def render_markdown(
    entries: list[dict[str, Any]], summary: dict[str, Any], source: str = "latest.json"
) -> str:
    lines = [
        "# Bad case 台账（suite_v1）",
        "",
        f"来源：`{source}`（任务成功率 {summary.get('task_success_rate')}，"
        f"红线 {summary.get('redline_total')}，样本 {summary.get('n')}）。",
        "",
        "| case_id | 场景 | 复现输入 | 根因分类 | 失败判定 | 修复 commit | 回归 case_id | 前后指标 |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for e in entries:

        def esc(value: Any, limit: int = 180) -> str:
            return str(value).replace("|", "\\|").replace("\n", " ")[:limit]

        lines.append(
            f"| {e['case_id']} | {esc(e['scenario'])} | {esc(e['reproduction'])} "
            f"| {e['root_cause']} | {esc('; '.join(e['failures']))} "
            f"| {esc(e['fix_commit'] or '待修复')} | {esc(e['regression_case_id'] or '-')} "
            f"| {esc(e['metrics_before_after'] or '-')} |"
        )
    lines += [
        "",
        "期望与实际全文见 `bad_case_ledger.json`；修复后把 commit、回归 case_id 与前后指标回填到 JSON 并重新生成本表。",
        "",
    ]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--report", type=Path, default=REPORTS / "latest.json")
    parser.add_argument("--ledger", type=Path, default=LEDGER)
    parser.add_argument("--md", type=Path, default=SUITE / "BAD_CASE_LEDGER.md")
    args = parser.parse_args()

    report = json.loads(args.report.read_text(encoding="utf-8"))
    prior = json.loads(args.ledger.read_text(encoding="utf-8")) if args.ledger.is_file() else []
    entries = build_ledger(report, prior)
    args.ledger.write_text(json.dumps(entries, ensure_ascii=False, indent=2), encoding="utf-8")
    args.md.write_text(
        render_markdown(entries, report.get("summary", {}), source=args.report.name),
        encoding="utf-8",
    )
    print(f"LEDGER: {len(entries)} entries -> {args.md}")


if __name__ == "__main__":
    main()
