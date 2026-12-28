"""Skill loading and matching."""

from __future__ import annotations

import json
from pathlib import Path

SKILLS_DIR = Path(__file__).parent / "definitions"

INTENT_TO_SKILL = {
    "return_exchange": "return_handling",
    "refund": "refund_status",
    "logistics": "order_tracking",
    "order_inquiry": "order_tracking",
    "cancel_order": "order_cancellation",
    "recommendation": "product_recommend",
    "product_consult": "product_recommend",
}


def load_skills() -> list[dict]:
    skills: list[dict] = []
    if not SKILLS_DIR.exists():
        return skills
    for path in sorted(SKILLS_DIR.glob("*.json")):
        skills.append(json.loads(path.read_text(encoding="utf-8")))
    return skills


def skill_by_name(name: str) -> dict | None:
    for skill in load_skills():
        if skill.get("name") == name:
            return skill
    return None


_ORDER_CUES = ("物流", "快递", "运单", "轨迹", "订单", "ORD", "发货", "几天到")
_CATALOG_CUES = (
    "多少钱",
    "价格",
    "售价",
    "库存",
    "有货",
    "商品",
    "SKU-",
    "耳机",
    "T恤",
    "马克杯",
    "推荐",
    "规格",
)
_POLICY_CUES = ("退货", "退款", "保修", "政策", "规则", "价保", "运费", "取消")
_MULTI_CUES = ("顺便", "另外", "以及", "同时", "再问", "还有")


def is_multi_intent(query: str) -> bool:
    """True when one utterance spans multiple business domains.

    A single skill restricts the tool catalog; for multi-domain requests that
    restriction would make one of the user's sub-goals unreachable.
    """
    groups = [
        any(cue in query for cue in _ORDER_CUES),
        any(cue in query for cue in _CATALOG_CUES),
        any(cue in query for cue in _POLICY_CUES),
    ]
    if sum(groups) >= 2 and any(cue in query for cue in _MULTI_CUES):
        return True
    return groups[0] and groups[1] and ("，" in query or "," in query or "和" in query)


_REFUND_WRITE_CUES = ("申请退款", "发起退款", "我要退款", "退款申请", "帮我退款")


def match_skill(query: str, intent_label: str = "") -> dict | None:
    """Load at most one skill: trigger phrase first, then intent map."""
    if is_multi_intent(query):
        return None
    if any(cue in query for cue in _REFUND_WRITE_CUES):
        # Read-only refund_status skill must not hide create_refund_request.
        return None
    for skill in load_skills():
        if any(trigger in query for trigger in skill.get("triggers", [])):
            return skill
    mapped = INTENT_TO_SKILL.get(intent_label)
    if mapped:
        return skill_by_name(mapped)
    return None
