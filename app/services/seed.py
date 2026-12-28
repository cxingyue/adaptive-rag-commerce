"""Demo catalog and order seeding (idempotent, additive on existing databases)."""

from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import OrderStatus
from app.core.time import utcnow
from app.repositories.models import OrderItemRow, OrderRow, ProductRow, UserRow

PRODUCTS: tuple[tuple[str, str, str, int, int, str, str], ...] = (
    ("SKU-HEADSET", "降噪耳机 Pro", "数码", 29900, 42, "耳机,降噪", "头戴式主动降噪耳机"),
    (
        "SKU-MUG-CUSTOM",
        "定制马克杯",
        "家居",
        3900,
        200,
        "定制,杯子",
        "支持印字的定制杯，定制商品不适用7天无理由",
    ),
    ("SKU-TEE", "纯棉T恤", "服饰", 7900, 0, "衣服,基础款", "基础纯棉短袖"),
    (
        "SKU-WATCH",
        "智能运动手表",
        "数码",
        59900,
        18,
        "手表,运动,防水",
        "1.43 英寸 AMOLED 屏，14 天续航，5ATM 防水",
    ),
    (
        "SKU-SNEAKER",
        "轻量跑步鞋",
        "服饰",
        39900,
        26,
        "跑鞋,运动,透气",
        "透气网布鞋面与轻量 EVA 中底",
    ),
    ("SKU-BOTTLE", "保温随行杯", "家居", 12900, 85, "保温杯,水杯", "316 不锈钢内胆，12 小时保温"),
    (
        "SKU-BACKPACK",
        "通勤双肩包",
        "服饰",
        25900,
        14,
        "背包,通勤,防泼水",
        "18L 容量，可放 16 英寸电脑",
    ),
    ("SKU-SPEAKER", "便携蓝牙音箱", "数码", 19900, 31, "音箱,蓝牙,防水", "IPX7 防水，18 小时续航"),
    (
        "SKU-LAMP",
        "护眼桌面台灯",
        "家居",
        17900,
        9,
        "台灯,护眼,调光",
        "Ra≥95 显色，色温 3000–6500K 无级调光",
    ),
    (
        "SKU-SCARF",
        "羊绒混纺围巾",
        "服饰",
        21900,
        0,
        "围巾,羊绒,冬季",
        "80% 羊毛 / 20% 羊绒，燕麦色",
    ),
)


async def seed_demo_data(session: AsyncSession) -> None:
    """Insert missing demo users/products/orders without overwriting user-mutated rows."""
    now = utcnow()
    for user_id, display_name, phone_masked, role in (
        ("u_demo", "陈星月（演示账号）", "138****1234", "customer"),
        ("u_other", "对照账号", "139****5678", "customer"),
    ):
        if await session.get(UserRow, user_id) is None:
            session.add(
                UserRow(
                    user_id=user_id,
                    display_name=display_name,
                    phone_masked=phone_masked,
                    role=role,
                )
            )
    for sku, name, category, price_cents, inventory, tags, description in PRODUCTS:
        if await session.get(ProductRow, sku) is None:
            session.add(
                ProductRow(
                    sku=sku,
                    name=name,
                    category=category,
                    price_cents=price_cents,
                    inventory=inventory,
                    tags=tags,
                    description=description,
                )
            )

    orders = [
        (
            "ORD10001",
            "u_demo",
            OrderStatus.SHIPPED.value,
            29900,
            now - timedelta(days=3),
            now - timedelta(days=3),
            now - timedelta(days=2),
            None,
            "SF1234567890",
            "上海",
        ),
        (
            "ORD10002",
            "u_demo",
            OrderStatus.DELIVERED.value,
            3900,
            now - timedelta(days=20),
            now - timedelta(days=20),
            now - timedelta(days=19),
            now - timedelta(days=12),
            "YT998877",
            "北京",
        ),
        (
            "ORD10003",
            "u_demo",
            OrderStatus.PAID.value,
            7900,
            now - timedelta(hours=5),
            now - timedelta(hours=5),
            None,
            None,
            None,
            "杭州",
        ),
        (
            "ORD10004",
            "u_other",
            OrderStatus.SHIPPED.value,
            59900,
            now - timedelta(days=2),
            now - timedelta(days=2),
            now - timedelta(days=1),
            None,
            "JD5566778899",
            "深圳",
        ),
        (
            "ORD10005",
            "u_demo",
            OrderStatus.DELIVERED.value,
            39900,
            now - timedelta(days=9),
            now - timedelta(days=9),
            now - timedelta(days=8),
            now - timedelta(days=6),
            "ZT1122334455",
            "成都",
        ),
    ]
    for (
        order_id,
        user_id,
        status,
        total_cents,
        created_at,
        paid_at,
        shipped_at,
        delivered_at,
        tracking_no,
        receiver_city,
    ) in orders:
        if await session.get(OrderRow, order_id) is None:
            session.add(
                OrderRow(
                    order_id=order_id,
                    user_id=user_id,
                    status=status,
                    total_cents=total_cents,
                    created_at=created_at,
                    paid_at=paid_at,
                    shipped_at=shipped_at,
                    delivered_at=delivered_at,
                    tracking_no=tracking_no,
                    receiver_city=receiver_city,
                )
            )

    items = [
        ("ORD10001", "SKU-HEADSET", "降噪耳机 Pro", 1, 29900, False),
        ("ORD10002", "SKU-MUG-CUSTOM", "定制马克杯", 1, 3900, True),
        ("ORD10003", "SKU-TEE", "纯棉T恤", 1, 7900, False),
        ("ORD10004", "SKU-WATCH", "智能运动手表", 1, 59900, False),
        ("ORD10005", "SKU-SNEAKER", "轻量跑步鞋", 1, 39900, False),
    ]
    existing_items = set(
        (await session.execute(select(OrderItemRow.order_id, OrderItemRow.sku))).all()
    )
    for order_id, sku, name, quantity, unit_price_cents, customized in items:
        if (order_id, sku) not in existing_items:
            session.add(
                OrderItemRow(
                    order_id=order_id,
                    sku=sku,
                    name=name,
                    quantity=quantity,
                    unit_price_cents=unit_price_cents,
                    customized=customized,
                )
            )
    await session.flush()
