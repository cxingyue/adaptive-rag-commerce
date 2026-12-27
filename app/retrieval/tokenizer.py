"""Shared tokenisation helper."""

from __future__ import annotations

import re

try:
    import jieba
except ImportError:  # pragma: no cover
    jieba = None

_HAN = re.compile(r"[\u4e00-\u9fff]+")
_WORD = re.compile(r"[A-Za-z0-9]+")

# High-frequency Chinese function words add noise to BM25: a generic "是什么"
# or "吗" matches almost every FAQ chunk and crowds out policy terms.
_STOPWORDS = {
    "的",
    "了",
    "是",
    "在",
    "有",
    "和",
    "与",
    "及",
    "就",
    "都",
    "也",
    "要",
    "会",
    "把",
    "被",
    "给",
    "对",
    "从",
    "到",
    "吗",
    "呢",
    "吧",
    "啊",
    "哦",
    "嗯",
    "我",
    "你",
    "他",
    "她",
    "它",
    "这",
    "那",
    "个",
    "什么",
    "怎么",
    "如何",
    "哪些",
    "哪",
    "为什么",
    "可",
    "可以",
    "能",
    "请问",
    "一下",
    "一些",
    "这个",
    "那个",
    "但是",
    "不过",
    "如果",
    "过",
    "并",
    "且",
    "或",
    "还",
    "已经",
    "之后",
    "之前",
}


def tokenize(text: str) -> list[str]:
    """Chinese-aware tokenizer.

    jieba is preferred. If unavailable, fall back to CJK bigrams + latin words
    so BM25 still has a working inverted index.
    """
    text = text.strip().lower()
    if not text:
        return []
    if jieba is not None:
        return [
            token
            for token in jieba.lcut(text)
            if token.strip() and not token.isspace() and token not in _STOPWORDS
        ]
    tokens: list[str] = []
    for block in _HAN.findall(text):
        if len(block) == 1:
            tokens.append(block)
        else:
            tokens.extend(block[i : i + 2] for i in range(len(block) - 1))
    tokens.extend(_WORD.findall(text))
    return tokens
