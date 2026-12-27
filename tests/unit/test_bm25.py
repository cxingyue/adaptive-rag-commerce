from app.core.enums import DocumentCategory
from app.retrieval.bm25 import BM25Retriever
from app.retrieval.chunking import chunk_markdown, stable_chunk_id


def test_chunk_ids_are_stable() -> None:
    text = "## A\n\nhello world\n\n## B\n\nsecond section about returns"
    once = chunk_markdown(
        text,
        document_id="return_policy",
        title="t",
        category=DocumentCategory.RETURN_POLICY,
        source="x",
    )
    twice = chunk_markdown(
        text,
        document_id="return_policy",
        title="t",
        category=DocumentCategory.RETURN_POLICY,
        source="x",
    )
    assert [c.chunk_id for c in once] == [c.chunk_id for c in twice]
    assert once[0].chunk_id == stable_chunk_id("return_policy", 0)


def test_bm25_ranks_lexical_match() -> None:
    chunks = chunk_markdown(
        "## 退货\n\n定制商品不适用7天无理由。质量问题仍可退货。\n\n## 包邮\n\n满59包邮。",
        document_id="doc",
        title="policy",
        category=DocumentCategory.RETURN_POLICY,
        source="x",
    )
    retriever = BM25Retriever(chunks)
    hits = retriever.search("定制商品 7天无理由", top_k=2)
    assert hits
    assert "定制" in hits[0].content or "无理由" in hits[0].content


def test_section_heading_boosts_overview_policy() -> None:
    """Title/section metadata must be indexed so short boilerplate does not bury总纲."""
    overview = chunk_markdown(
        "# 退款政策总纲\n\n政策版本：2024-12-v3\n适用范围：自营订单。\n退款政策核心：未发货直接取消并全额原路退款。",
        document_id="refund_policy",
        title="refund_policy",
        category=DocumentCategory.RETURN_POLICY,
        source="x",
    )
    siblings = []
    for index, scope in enumerate(
        (
            "所有审核通过的退款单，含退货退款、仅退款、部分退款。",
            "分期订单退款处理。",
            "退款处理中的订单。",
            "礼品卡支付订单的退款。",
            "已审核通过的退款申请。",
        )
    ):
        siblings.extend(
            chunk_markdown(
                "# 退款到账时效\n\n" f"政策版本：2024-12-v3\n适用范围：{scope}",
                document_id=f"refund_sibling_{index}",
                title=f"refund_sibling_{index}",
                category=DocumentCategory.RETURN_POLICY,
                source="x",
            )
        )
    retriever = BM25Retriever(overview + siblings)
    hits = retriever.search("退款政策是什么", top_k=2)
    assert hits[0].document_id == "refund_policy"
