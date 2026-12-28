"""Demo catalog, users, orders and after-sale seeding (idempotent, additive)."""

from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import OrderStatus
from app.core.time import utcnow
from app.repositories.models import (
    OrderItemRow,
    OrderRow,
    ProductRow,
    RefundRow,
    ReturnRow,
    UserRow,
)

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
    (
        "SKU-EARBUDS",
        "无线降噪耳机 mini",
        "数码",
        15900,
        60,
        "耳机,蓝牙,入耳",
        "入耳式主动降噪，单次 8 小时续航",
    ),
    (
        "SKU-KEYBOARD",
        "机械键盘 87 键",
        "数码",
        32900,
        22,
        "键盘,机械,办公",
        "热插拔轴体，三模连接，铝合金上盖",
    ),
    ("SKU-MOUSE", "静音无线鼠标", "数码", 8900, 74, "鼠标,静音,无线", "静音微动，2.4G / 蓝牙双模"),
    (
        "SKU-POWERBANK",
        "20000mAh 移动电源",
        "数码",
        14900,
        55,
        "充电宝,移动电源,快充",
        "22.5W 快充，支持双向充电",
    ),
    (
        "SKU-CERAMIC-CUSTOM",
        "定制陶瓷餐具套装",
        "家居",
        8900,
        120,
        "定制,餐具,陶瓷",
        "支持刻字，定制件不适用 7 天无理由",
    ),
    (
        "SKU-PILLOW",
        "记忆棉护颈枕",
        "家居",
        15900,
        33,
        "枕头,护颈,记忆棉",
        "慢回弹记忆棉，可拆洗枕套",
    ),
    ("SKU-BLANKET", "珊瑚绒毯", "家居", 11900, 41, "毯子,毛毯,保暖", "加厚珊瑚绒，150 × 200cm"),
    ("SKU-HOODIE", "连帽卫衣", "服饰", 19900, 28, "卫衣,连帽,棉", "380g 重磅纯棉，宽松版型"),
    ("SKU-JACKET", "轻薄防风外套", "服饰", 34900, 0, "外套,防风,薄款", "防泼水面料，可收纳"),
    ("SKU-SOCKS", "纯棉中筒袜 3 双装", "服饰", 3900, 150, "袜子,纯棉,中筒", "精梳棉，透气不勒"),
    ("SKU-YOGA-MAT", "防滑瑜伽垫", "运动", 12900, 37, "瑜伽垫,防滑,健身", "TPE 材质，6mm 加厚"),
    ("SKU-JUMP-ROPE", "计数跳绳", "运动", 4900, 88, "跳绳,计数,健身", "蓝牙计数，钢丝芯"),
    ("SKU-COFFEE", "挂耳咖啡礼盒", "食品", 7900, 64, "咖啡,挂耳,礼盒", "10 包混合风味，中度烘焙"),
    ("SKU-TEA", "冷泡乌龙茶", "食品", 5900, 0, "茶,乌龙,冷泡", "高山乌龙，冷泡 4 小时"),
)

USERS: tuple[tuple[str, str, str, str], ...] = (
    ("u_demo", "陈星月（演示账号）", "138****1234", "customer"),
    ("u_other", "对照账号", "139****5678", "customer"),
    ("u_vip", "会员账号", "136****2468", "vip"),
    ("u_new", "新注册账号", "137****1357", "customer"),
)


async def seed_demo_data(session: AsyncSession) -> None:
    """Insert missing demo users/products/orders/after-sales without overwriting edits."""
    now = utcnow()
    for user_id, display_name, phone_masked, role in USERS:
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
        (
            "ORD10006",
            "u_vip",
            OrderStatus.REFUNDING.value,
            30800,
            now - timedelta(days=7),
            now - timedelta(days=7),
            now - timedelta(days=6),
            now - timedelta(days=4),
            "SF6688990011",
            "广州",
        ),
        (
            "ORD10007",
            "u_demo",
            OrderStatus.PAID.value,
            19900,
            now - timedelta(hours=3),
            now - timedelta(hours=3),
            None,
            None,
            None,
            "南京",
        ),
        (
            "ORD10008",
            "u_other",
            OrderStatus.CREATED.value,
            32900,
            now - timedelta(minutes=40),
            None,
            None,
            None,
            None,
            "武汉",
        ),
        (
            "ORD10009",
            "u_vip",
            OrderStatus.SHIPPED.value,
            34900,
            now - timedelta(days=2),
            now - timedelta(days=2),
            now - timedelta(days=1),
            None,
            "JD1234567890",
            "苏州",
        ),
        (
            "ORD10010",
            "u_new",
            OrderStatus.REFUNDING.value,
            8900,
            now - timedelta(days=5),
            now - timedelta(days=5),
            now - timedelta(days=4),
            now - timedelta(days=2),
            "YT5566778899",
            "重庆",
        ),
        (
            "ORD10011",
            "u_demo",
            OrderStatus.REFUNDING.value,
            15900,
            now - timedelta(days=6),
            now - timedelta(days=6),
            now - timedelta(days=5),
            now - timedelta(days=3),
            "ZT9988776655",
            "西安",
        ),
        (
            "ORD10012",
            "u_vip",
            OrderStatus.REFUNDED.value,
            12900,
            now - timedelta(days=15),
            now - timedelta(days=15),
            now - timedelta(days=14),
            now - timedelta(days=11),
            "SF1122334455",
            "上海",
        ),
        (
            "ORD10013",
            "u_new",
            OrderStatus.CANCELLED.value,
            3900,
            now - timedelta(days=1),
            None,
            None,
            None,
            None,
            "天津",
        ),
        (
            "ORD10014",
            "u_demo",
            OrderStatus.COMPLETED.value,
            7900,
            now - timedelta(days=45),
            now - timedelta(days=45),
            now - timedelta(days=44),
            now - timedelta(days=40),
            "SF9988776655",
            "上海",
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
        ("ORD10006", "SKU-EARBUDS", "无线降噪耳机 mini", 1, 15900, False),
        ("ORD10006", "SKU-POWERBANK", "20000mAh 移动电源", 1, 14900, False),
        ("ORD10007", "SKU-HOODIE", "连帽卫衣", 1, 19900, False),
        ("ORD10008", "SKU-KEYBOARD", "机械键盘 87 键", 1, 32900, False),
        ("ORD10009", "SKU-JACKET", "轻薄防风外套", 1, 34900, False),
        ("ORD10010", "SKU-CERAMIC-CUSTOM", "定制陶瓷餐具套装", 1, 8900, True),
        ("ORD10011", "SKU-PILLOW", "记忆棉护颈枕", 1, 15900, False),
        ("ORD10012", "SKU-YOGA-MAT", "防滑瑜伽垫", 1, 12900, False),
        ("ORD10013", "SKU-SOCKS", "纯棉中筒袜 3 双装", 1, 3900, False),
        ("ORD10014", "SKU-COFFEE", "挂耳咖啡礼盒", 1, 7900, False),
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

    refunds = [
        (
            "RF10001",
            "ORD10011",
            "reviewing",
            15900,
            "枕头塌陷，申请仅退款",
            "原路退回",
            "审核通过后 1-3 个工作日",
            now - timedelta(days=1),
        ),
        (
            "RF10002",
            "ORD10012",
            "paid_out",
            12900,
            "瑜伽垫防滑不达标",
            "原路退回",
            "已退回原支付账户",
            now - timedelta(days=10),
        ),
        (
            "RF10003",
            "ORD10006",
            "approved",
            15900,
            "耳机部分退款",
            "原路退回",
            "审核通过后 1-3 个工作日",
            now - timedelta(days=2),
        ),
        (
            "RF10004",
            "ORD10007",
            "rejected",
            19900,
            "无理由仅退款申请",
            "原路退回",
            "不适用",
            now - timedelta(hours=1),
        ),
        (
            "RF10005",
            "ORD10010",
            "approved",
            8900,
            "定制餐具刻字错误退货退款",
            "原路退回",
            "验收合格后 1-3 个工作日",
            now - timedelta(days=1),
        ),
    ]
    for rid, oid, status, amount, reason, channel, expected, created in refunds:
        if await session.get(RefundRow, rid) is None:
            session.add(
                RefundRow(
                    refund_id=rid,
                    order_id=oid,
                    status=status,
                    stage=status,
                    amount_cents=amount,
                    reason=reason,
                    arrival_channel=channel,
                    expected_arrival=expected,
                    created_at=created,
                    updated_at=created,
                )
            )

    returns = [
        (
            "RT10001",
            "ORD10006",
            "approved",
            "耳机配件需寄回换新",
            "",
            "RF10003",
            now - timedelta(days=2),
        ),
        (
            "RT10002",
            "ORD10010",
            "received",
            "定制餐具刻字错误，寄回重做",
            "YT5544332211",
            "RF10005",
            now - timedelta(days=1),
        ),
        (
            "RT10003",
            "ORD10012",
            "completed",
            "瑜伽垫退货寄回",
            "SF6655443322",
            "RF10002",
            now - timedelta(days=12),
        ),
    ]
    for rid, oid, status, reason, logistics, refund_id, created in returns:
        if await session.get(ReturnRow, rid) is None:
            session.add(
                ReturnRow(
                    return_id=rid,
                    order_id=oid,
                    status=status,
                    reason=reason,
                    logistics_no=logistics,
                    refund_id=refund_id,
                    created_at=created,
                    updated_at=created,
                )
            )
    await session.flush()
