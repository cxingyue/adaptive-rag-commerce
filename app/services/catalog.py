"""Static presentation metadata for demo SKUs.

Prices, inventory and descriptions live in the product table; this module only
adds display fields (illustration, specs, badges) so the catalog stays small
and does not require a schema migration on existing local databases.
"""

from __future__ import annotations

from typing import Any

CATALOG_META: dict[str, dict[str, Any]] = {
    "SKU-HEADSET": {
        "specs": {"颜色": "雾松绿", "佩戴": "头戴式", "续航": "40 小时", "降噪": "主动降噪"},
        "badge": "热销",
    },
    "SKU-MUG-CUSTOM": {
        "specs": {
            "容量": "350ml",
            "材质": "陶瓷",
            "定制": "支持印字",
            "售后": "定制件不适用 7 天无理由",
        },
        "badge": "可定制",
    },
    "SKU-TEE": {
        "specs": {"面料": "100% 纯棉", "尺码": "S / M / L / XL", "颜色": "米白"},
        "badge": "基础款",
    },
    "SKU-WATCH": {
        "specs": {"屏幕": "1.43 英寸 AMOLED", "续航": "14 天", "防水": "5ATM", "定位": "双频 GPS"},
        "badge": "新品",
    },
    "SKU-SNEAKER": {
        "specs": {"鞋面": "透气网布", "中底": "轻量 EVA", "尺码": "36–45", "适用场景": "日常跑训"},
        "badge": "轻量",
    },
    "SKU-BOTTLE": {
        "specs": {"容量": "500ml", "保温": "12 小时", "材质": "316 不锈钢", "颜色": "松石绿"},
        "badge": "口碑款",
    },
    "SKU-BACKPACK": {
        "specs": {"容量": "18L", "电脑位": "16 英寸", "面料": "防泼水尼龙", "重量": "720g"},
        "badge": "通勤",
    },
    "SKU-SPEAKER": {
        "specs": {"蓝牙": "5.3", "续航": "18 小时", "防水": "IPX7", "重量": "340g"},
        "badge": "便携",
    },
    "SKU-LAMP": {
        "specs": {"色温": "3000–6500K", "显色": "Ra ≥ 95", "调光": "无级触控", "功率": "12W"},
        "badge": "护眼",
    },
    "SKU-SCARF": {
        "specs": {"成分": "80% 羊毛 / 20% 羊绒", "尺寸": "180 × 32cm", "颜色": "燕麦色"},
        "badge": "冬季",
    },
}


def product_display(sku: str) -> dict[str, Any]:
    meta = CATALOG_META.get(sku, {})
    return {
        "image_url": f"/products/{sku}.svg",
        "product_url": f"/products/{sku}",
        "specs": dict(meta.get("specs", {})),
        "badge": meta.get("badge", ""),
    }
