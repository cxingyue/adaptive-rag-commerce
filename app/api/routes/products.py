"""Product catalog API and shareable product detail page."""

from __future__ import annotations

from html import escape

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import HTMLResponse
from sqlalchemy import select

from app.api.dependencies import get_container
from app.repositories.models import ProductRow
from app.repositories.order_repository import OrderRepository
from app.schemas.order import Product
from app.services.container import AppContainer

router = APIRouter(tags=["products"])
page_router = APIRouter(tags=["products"])


async def _load_products(container: AppContainer) -> list[Product]:
    async with container.session_factory() as db:
        rows = (await db.execute(select(ProductRow).order_by(ProductRow.sku))).scalars().all()
        products = [await OrderRepository(db).get_product(row.sku) for row in rows if row]
        return [product for product in products if product is not None]


@router.get("/products", response_model=list[Product])
async def list_products(
    container: AppContainer = Depends(get_container),
) -> list[Product]:
    return await _load_products(container)


@router.get("/products/{sku}", response_model=Product)
async def get_product(
    sku: str,
    container: AppContainer = Depends(get_container),
) -> Product:
    async with container.session_factory() as db:
        product = await OrderRepository(db).get_product(sku)
        if product is None:
            raise HTTPException(status_code=404, detail="product not found")
        return product


@page_router.get("/products/{sku}", response_class=HTMLResponse, include_in_schema=False)
async def product_page(
    sku: str,
    container: AppContainer = Depends(get_container),
) -> HTMLResponse:
    """Lightweight shareable product page linked from chat product cards."""
    async with container.session_factory() as db:
        product = await OrderRepository(db).get_product(sku)
        if product is None:
            raise HTTPException(status_code=404, detail="product not found")
    specs = "".join(
        f"<div class='row'><span>{escape(k)}</span><b>{escape(v)}</b></div>"
        for k, v in product.specs.items()
    )
    tags = "".join(f"<span class='tag'>{escape(t)}</span>" for t in product.tags)
    price = f"¥{product.price_cents / 100:.2f}"
    stock = "有货" if product.inventory > 0 else "暂时无货"
    html = f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{escape(product.name)} · 商品详情</title>
<link rel="icon" type="image/png" href="/favicon.png">
<style>
*{{box-sizing:border-box}}body{{margin:0;background:#faf9f7;color:#2b332f;font-family:"Microsoft YaHei","PingFang SC",sans-serif}}
.wrap{{max-width:760px;margin:48px auto;padding:0 20px}}
.head{{display:flex;align-items:center;gap:10px;margin-bottom:24px}}
.head img{{width:38px;height:38px;border-radius:10px}}
.head a{{margin-left:auto;color:#2f6b5e;text-decoration:none;font-size:13px}}
.card{{background:#fff;border:1px solid #eae8e2;border-radius:16px;padding:28px;display:flex;gap:28px;box-shadow:0 4px 14px rgba(43,51,47,.04)}}
.card img{{width:200px;height:200px;flex:none;border-radius:14px}}
.info{{flex:1;min-width:0}}
.badge{{display:inline-block;background:#edf4f1;color:#2f6b5e;font-size:11px;padding:3px 9px;border-radius:6px}}
h1{{font-size:22px;margin:10px 0 6px}}
.price{{font-size:26px;color:#2f6b5e;font-weight:600;margin:14px 0}}
.stock{{font-size:12px;color:#718078;margin-left:10px}}
.desc{{font-size:13px;line-height:1.8;color:#718078}}
.tags{{margin:12px 0}}.tag{{display:inline-block;background:#f5f4f1;color:#718078;font-size:11px;padding:3px 8px;border-radius:6px;margin-right:6px}}
.row{{display:flex;justify-content:space-between;border-top:1px solid #eae8e2;padding:9px 0;font-size:12.5px}}
.row span{{color:#718078}}.row b{{font-weight:500}}
@media(max-width:640px){{.card{{flex-direction:column}}.card img{{width:100%;height:auto}}}}
</style></head><body><div class="wrap">
<div class="head"><img src="/favicon.png" alt=""><b>Adaptive-RAG 商品详情</b><a href="/">返回客服对话</a></div>
<div class="card"><img src="{escape(product.image_url or '')}" alt="">
<div class="info"><span class="badge">{escape(product.badge or product.category)}</span>
<h1>{escape(product.name)}</h1><div class="desc">{escape(product.description)}</div>
<div class="price">{price}<span class="stock">{stock} · SKU {escape(product.sku)}</span></div>
<div class="tags">{tags}</div>{specs}</div></div></div></body></html>"""
    return HTMLResponse(html, headers={"Cache-Control": "no-store, max-age=0"})
