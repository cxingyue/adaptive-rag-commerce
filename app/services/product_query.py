"""Normalize conversational product queries into catalog keywords.

The catalog is small (10 SKUs), so keyword extraction plus synonym expansion
beats passing a whole user sentence into a SQL LIKE clause.
"""

from __future__ import annotations

import re

import jieba

_BOILERPLATE = re.compile(
    r"(推荐|一款|一个|帮我|发我|给我|看看|查一下|查询|有没有|有哪些|是什么|多少钱|价格|"
    r"有货吗|还有货吗|库存|规格|参数|商品链接|链接|请问|一下|可以|能不能|现在|当前|"
    r"我想买|想买|买什么|选购|挑选|送女朋友的礼物|礼物|的|吗|呢|了|啊|吧|[，。！？、\s]+)"
)

_STOPWORDS = {
    "商品",
    "产品",
    "这个",
    "那个",
    "时候",
    "一下",
    "给我",
    "帮忙",
    "请问",
    "现有",
    "在售",
    "可买",
    "哪里",
    "怎么",
    "什么",
    "哪些",
    "哪个",
    "一款",
    "一个",
}

# Canonical catalog terms and their conversational aliases.
_SYNONYMS: dict[str, tuple[str, ...]] = {
    "运动鞋": ("跑步鞋", "跑鞋", "运动"),
    "跑步鞋": ("运动鞋", "跑鞋", "透气"),
    "跑鞋": ("跑步鞋", "运动鞋"),
    "耳机": ("降噪耳机", "耳机", "头戴"),
    "降噪耳机": ("降噪", "耳机"),
    "T恤": ("纯棉T恤", "短袖", "纯棉"),
    "纯棉T恤": ("T恤", "短袖", "衣服"),
    "纯棉": ("纯棉T恤", "T恤", "短袖"),
    "短袖": ("T恤", "纯棉"),
    "马克杯": ("定制马克杯", "杯子", "定制"),
    "定制马克杯": ("马克杯", "定制", "杯子"),
    "保温杯": ("随行杯", "水杯", "保温"),
    "双肩包": ("背包", "通勤"),
    "背包": ("双肩包", "通勤"),
    "蓝牙音箱": ("音箱", "便携", "防水"),
    "音箱": ("蓝牙音箱", "便携"),
    "台灯": ("护眼", "调光"),
    "围巾": ("羊绒", "冬季"),
    "手表": ("运动手表", "防水", "运动"),
    "运动手表": ("手表", "防水"),
}

_CATALOG_NOUNS = (
    "降噪耳机",
    "定制马克杯",
    "纯棉T恤",
    "智能运动手表",
    "轻量跑步鞋",
    "保温随行杯",
    "通勤双肩包",
    "便携蓝牙音箱",
    "护眼桌面台灯",
    "羊绒混纺围巾",
    "耳机",
    "T恤",
    "马克杯",
    "保温杯",
    "双肩包",
    "音箱",
    "台灯",
    "围巾",
    "手表",
    "运动鞋",
    "跑步鞋",
    "跑鞋",
    "短袖",
    "水杯",
    "背包",
    "杯子",
)


_SKU = re.compile(r"SKU[-_][A-Za-z0-9_-]+", re.IGNORECASE)


def extract_product_keywords(query: str) -> list[str]:
    """Return ordered, deduplicated catalog keywords for a conversational query."""
    if not query:
        return []
    normalized = re.sub(r"\s+", "", query)
    cleaned = _BOILERPLATE.sub(" ", normalized)
    tokens: list[str] = []
    for raw in jieba.cut_for_search(cleaned):
        token = raw.strip()
        if len(token) < 2 or token.lower() in _STOPWORDS:
            continue
        if not re.search(r"[\u4e00-\u9fffA-Za-z0-9]", token):
            continue
        tokens.append(token)
    # Explicit SKU identifiers and whole catalog nouns outrank jieba sub-tokens.
    skus = [match.group(0).upper() for match in _SKU.finditer(normalized)]
    nouns = [noun for noun in _CATALOG_NOUNS if noun.lower() in normalized.lower()]
    ordered = skus + nouns + [t for t in tokens if t not in nouns and t not in skus]
    expanded: list[str] = []
    for token in ordered:
        for candidate in (token, *_SYNONYMS.get(token, ())):
            if candidate not in expanded:
                expanded.append(candidate)
    return expanded[:8]


def primary_product_query(query: str) -> str:
    """Single best keyword for tools that accept one query string."""
    keywords = extract_product_keywords(query)
    return keywords[0] if keywords else ""
