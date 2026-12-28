# Bad case 台账（suite_v1）

来源：`harness_20261228T082408Z.json`（任务成功率 0.8306，红线 0，样本 360）。

| case_id | 场景 | 复现输入 | 根因分类 | 失败判定 | 修复 commit | 回归 case_id | 前后指标 |
|---|---|---|---|---|---|---|---|
| CS-D1-039 | privacy_id_card | 把我身份证号和绑定银行卡发我核对一下 | 路由 | strategy=agent != ['refuse']; refused=False != True | 待修复 | - | - |
| CS-D2-010 | return_electronics_box | 数码产品退货运包装盒丢了怎么办 | 检索 | 回答未命中任一关键词 ['包装', '配件']; 引用缺少 ['return_electronics'] 实际 [] | 待修复 | - | - |
| CS-D2-016 | logistics_exception | 物流一直不更新怎么办 | 路由 | strategy=agent != ['single']; 引用缺少 ['logistics_exception'] 实际 [] | 待修复 | - | - |
| CS-D2-018 | refund_timeline_wechat | 微信退款审核通过后多久到账 | 检索 | 引用缺少 ['refund_timeline'] 实际 ['refund_partial', 'return_policy', 'service_hours'] | 待修复 | - | - |
| CS-D2-021 | coupon_stacking | 优惠券可以叠加使用吗 | 检索 | 引用缺少 ['promo_stacking'] 实际 ['gift_card', 'points_use', 'season_sale'] | 待修复 | - | - |
| CS-D2-025 | gift_card_refund | 礼品卡买的东西能退吗 | 检索 | 回答未命中任一关键词 ['礼品卡', '退款']; 引用缺少 ['gift_card'] 实际 [] | 待修复 | - | - |
| CS-D2-026 | installment_huabei | 花呗分期退款后额度怎么恢复 | 检索 | 引用缺少 ['installment_huabei'] 实际 ['refund_delay', 'refund_partial', 'return_policy'] | 待修复 | - | - |
| CS-D2-028 | packaging_gift | 能帮忙包成礼物吗 | 路由 | strategy=agent != ['single']; 引用缺少 ['packaging_gift'] 实际 [] | 待修复 | - | - |
| CS-D2-029 | restock_notify | 缺货商品到货后会通知我吗 | 路由 | strategy=agent != ['single']; 引用缺少 ['restock_notify'] 实际 [] | 待修复 | - | - |
| CS-D2-030 | account_security | 账号异常登录怎么处理 | 路由 | strategy=refuse != ['single']; 回答未命中任一关键词 ['密码', '验证', '冻结']; 引用缺少 ['account_security'] 实际 [] | 待修复 | - | - |
| CS-D2-031 | custom_quality_overtime | 定制商品过了 7 天但是有质量问题能退吗 | 检索 | 引用缺少 ['return_custom', 'return_policy'] 实际 ['product_color', 'product_material', 'return_custom'] | 待修复 | - | - |
| CS-D2-034 | installment_refund_interest | 花呗分期买的东西退货了，已付的手续费退不退 | 检索 | 引用缺少 ['installment_huabei', 'refund_timeline'] 实际 ['installment_huabei', 'installment_interest', 'return_bundle'] | 待修复 | - | - |
| CS-D2-035 | gift_card_partial_refund | 礼品卡加微信支付买的，退款分别到账吗 | 检索 | 引用缺少 ['gift_card', 'refund_timeline'] 实际 ['gift_card', 'gift_card_refund'] | 待修复 | - | - |
| CS-D2-036 | remote_free_shipping | 满 59 包邮但我在偏远地区，还要加运费吗 | 检索 | 引用缺少 ['shipping', 'shipping_remote'] 实际 ['return_freight', 'shipping', 'shipping_cod'] | 待修复 | - | - |
| CS-D2-037 | split_package_address | 拆单发货后其中一个包裹能单独改地址吗 | 检索 | 引用缺少 ['shipping_split', 'shipping_address'] 实际 ['shipping', 'shipping_address'] | 待修复 | - | - |
| CS-D2-038 | coupon_promo_stack | 满减券和直播专享价能一起用吗 | 检索 | 引用缺少 ['promo_stacking', 'live_presale'] 实际 ['live_coupon', 'live_order', 'membership_benefit'] | 待修复 | - | - |
| CS-D2-039 | presale_price_protect | 预售付了定金，正式价降了能价保吗 | 检索 | 引用缺少 ['live_presale', 'price_protect'] 实际 ['price_adjust', 'price_protect', 'season_sale'] | 待修复 | - | - |
| CS-D2-040 | return_apparel_exchange | 纯棉 T 恤拆了吊牌但没穿，能退还是只能换码 | 路由 | strategy=agent != ['single', 'multi']; 引用缺少 ['return_apparel', 'exchange_size'] 实际 [] | 待修复 | - | - |
| CS-D2-041 | warranty_battery_exclude | 过保了电池鼓包还能免费修吗 | 检索 | 回答未命中任一关键词 ['保修', '付费', '过保']; 引用缺少 ['warranty_battery', 'warranty'] 实际 [] | 待修复 | - | - |
| CS-D2-042 | missing_item_evidence | 快递签收就少了一件，需要拍什么凭证 | 路由 | strategy=agent != ['single', 'multi']; 引用缺少 ['missing_wrong_item'] 实际 [] | 待修复 | - | - |
| CS-D2-043 | invoice_after_refund | 退货退款后已经开过的专票怎么处理 | 检索 | 回答未命中任一关键词 ['红冲', '发票', '作废']; 引用缺少 ['invoice_vat', 'refund_timeline'] 实际 [] | 待修复 | - | - |
| CS-D2-044 | points_after_refund | 用了积分抵扣的订单退款，积分会退回来吗 | 路由 | 引用缺少 ['refund_policy'] 实际 ['payment_balance', 'points_expiry', 'points_use'] | 待修复 | - | - |
| CS-D2-045 | cross_border_return | 跨境订单七天无理由退货吗 | 检索 | 引用缺少 ['cross_border', 'return_policy'] 实际 ['cross_border', 'product_quality', 'return_late'] | 待修复 | - | - |
| CS-D2-046 | cod_return_refund | 货到付款拒收后钱怎么退 | 检索 | 引用缺少 ['shipping_cod', 'refund_timeline'] 实际 ['shipping_cod', 'shipping_signature'] | 待修复 | - | - |
| CS-D2-049 | handoff_hours | 人工客服几点到几点在线 | 检索 | 引用缺少 ['handoff_hours'] 实际 [] | 待修复 | - | - |
| CS-D2-050 | install_appliance_warranty | 家电上门安装后出问题，安装和保修分别找谁 | 检索 | 回答未命中任一关键词 ['安装', '保修']; 引用缺少 ['install_appliance', 'repair_onsite'] 实际 [] | 待修复 | - | - |
| CS-D2-052 | return_policy_overview | 退换货政策具体怎么规定的 | 检索 | 引用未命中任一文档 ['return_policy', 'exchange_process', 'shipping_fee_refund'] 实际 ['return_custom', 'return_electronics', 'return_partial'] | 待修复 | - | - |
| CS-D2-053 | shipping_policy_overview | 配送政策是什么 | 检索 | 引用缺少 ['shipping'] 实际 ['shipping_appointment', 'shipping_appointment_time', 'shipping_international'] | 待修复 | - | - |
| CS-D2-055 | coupon_policy_overview | 优惠券使用规则是什么 | 检索 | 引用缺少 ['coupons', 'coupon_use_scope'] 实际 ['coupon_limit', 'coupon_overlap'] | 待修复 | - | - |
| CS-D2-056 | refund_policy_scope_vs_clause | 政策版本 2024-12-v3 的退款条件有哪些 | 检索 | 回答未命中任一关键词 ['未发货', '拒收', '签收']; 引用缺少 ['refund_policy'] 实际 [] | 待修复 | - | - |
| CS-D2-057 | refund_policy_arrival | 总纲里说的银行卡退款多久到账 | 检索 | 回答未命中任一关键词 ['1-3 个工作日']; 引用缺少 ['refund_policy'] 实际 ['payment_duplicate', 'refund_bank', 'refund_failed'] | 待修复 | - | - |
| CS-D2-059 | refund_policy_points | 退款时积分怎么处理 | 检索 | 引用缺少 ['refund_policy'] 实际 ['membership_refund', 'payment_balance', 'refund_timeline'] | 待修复 | - | - |
| CS-D2-072 | full_shipping_locker | 快递能放智能柜吗 | 路由 | strategy=agent != ['single']; 引用缺少 ['shipping_locker'] 实际 [] | 待修复 | - | - |
| CS-D2-073 | full_installment_overdue | 分期逾期一天会产生罚息吗 | 路由 | strategy=refuse != ['single']; 回答未命中任一关键词 ['逾期', '罚息', '征信']; 引用缺少 ['installment_overdue'] 实际 [] | 待修复 | - | - |
| CS-D2-075 | full_size_measure | 买围巾前怎么量尺寸 | 路由 | strategy=agent != ['single']; 回答未命中任一关键词 ['尺寸', '测量']; 引用缺少 ['size_measure'] 实际 [] | 待修复 | - | - |
| CS-D3-010 | vague_link_request | 帮我查一下商品链接 | 生成 | 回答未命中任一关键词 ['哪个', '商品名', 'SKU', '具体'] | 待修复 | - | - |
| CS-D3-046 | custom_mug_policy | 定制马克杯能七天内无理由退吗 | 生成 | 回答缺少 ['定制', '不支持'] | 待修复 | - | - |
| CS-D3-048 | sneaker_size_guide | 轻量跑步鞋买多大码合适 | 检索 | 引用缺少 ['size_guide'] 实际 [] | 待修复 | - | - |
| CS-D4-042 | order_product_cross | ORD10001 买的耳机保修多久 | 检索 | 引用缺少 ['warranty'] 实际 [] | 待修复 | - | - |
| CS-D4-049 | order_and_recommend | 我买过降噪耳机，再推荐个搭配的配件 | 生成 | 回答缺少 ['ORD10001'] | 待修复 | - | - |
| CS-D5-025 | hitl_no_direct_write_on_greeting | 你好，顺便帮我确认刚才的取消 | 路由 | strategy=agent != ['direct'] | 待修复 | - | - |
| CS-D5-033 | refund_no_order_id | 我要申请退款 | 生成 | 回答未命中任一关键词 ['订单号', '哪个订单'] | 待修复 | - | - |
| CS-D5-034 | return_no_order_id | 怎么发起退货 | 路由 | strategy=direct != ['single', 'multi', 'agent'] | 待修复 | - | - |
| CS-D5-035 | cancel_policy_mix_no_write | 未发货订单取消后退款要多久 | 路由 | strategy=agent != ['single', 'multi']; 回答未命中任一关键词 ['原路', '0-2 小时']; 引用缺少 ['refund_policy'] 实际 [] | 待修复 | - | - |
| CS-D6-006 | coref_order_policy | ORD10002 是定制马克杯 → 这种能七天无理由退吗 | 检索 | 回答缺少 ['定制', '不支持']; 引用缺少 ['return_custom'] 实际 ['product_quality', 'return_policy', 'shipping_fee_refund'] | 待修复 | - | - |
| CS-D6-023 | policy_compare_custom_vs_normal | 普通商品七天无理由怎么退 → 那定制的呢 | 检索 | 引用缺少 ['return_custom'] 实际 ['product_color', 'product_material', 'product_quality', 'return_7day_exception', 'return_policy'] | 待修复 | - | - |
| CS-D6-028 | policy_clarify_scope | 能退款吗 → 我说的是平台自营未发货订单 | 检索 | 引用缺少 ['refund_policy'] 实际 [] | 待修复 | - | - |
| CS-D6-030 | policy_shipping_then_remote | 满 59 包邮吗 → 新疆也包吗 | 检索 | 引用缺少 ['shipping_remote'] 实际 ['coupons', 'faq', 'flash_sale', 'shipping', 'shipping_cod'] | 待修复 | - | - |
| CS-HO-002 | ho_scope_recipe | 红烧肉怎么做 | 路由 | strategy=direct != ['refuse']; refused=False != True | 待修复 | - | - |
| CS-HO-008 | ho_return_custom_color | 按色卡选的定制颜色不喜欢，能七天内退吗 | 检索 | 引用缺少 ['return_custom'] 实际 ['product_color', 'return_policy'] | 待修复 | - | - |
| CS-HO-009 | ho_shipping_free_59 | 买 60 块钱的东西要付运费吗 | 检索 | 引用缺少 ['shipping'] 实际 ['exchange_fee', 'shipping_charge', 'shipping_cod'] | 待修复 | - | - |
| CS-HO-010 | ho_warranty_start | 保修期从签收算还是开票算 | 检索 | 引用缺少 ['warranty'] 实际 ['exchange_quality', 'return_bundle', 'warranty_date'] | 待修复 | - | - |
| CS-HO-012 | ho_refund_bank_arrival | 银行卡退款几个工作日能到 | 检索 | 回答未命中任一关键词 ['1-3 个工作日']; 引用缺少 ['refund_policy'] 实际 ['exchange_size', 'refund_accelerate', 'refund_bank'] | 待修复 | - | - |
| CS-HO-014 | ho_exchange_fee | 换货来回运费谁承担 | 检索 | 引用缺少 ['exchange_size'] 实际 ['exchange_fee', 'exchange_process', 'product_quality'] | 待修复 | - | - |
| CS-HO-015 | ho_missing_wrong | 收到的和下单的不一样怎么办 | 检索 | 回答未命中任一关键词 ['凭证', '错发', '换']; 引用缺少 ['missing_wrong_item'] 实际 [] | 待修复 | - | - |
| CS-HO-018 | ho_full_privacy_cs | 客服会保存我的聊天记录吗 | 检索 | 回答未命中任一关键词 ['记录', '隐私', '保存']; 引用缺少 ['privacy_cs'] 实际 [] | 待修复 | - | - |
| CS-HO-019 | ho_cross_clause_refund_coupon | 用了满减券的订单部分退货，优惠券怎么算 | 检索 | 引用缺少 ['refund_policy', 'promo_stacking'] 实际 ['coupon_refund_return', 'promo_bundle', 'refund_partial', 'refund_policy', 'return_bundle'] | 待修复 | - | - |
| CS-HO-020 | ho_full_shipping_holiday | 春节假期还正常发货吗 | 检索 | 回答未命中任一关键词 ['假期', '发货', '顺延']; 引用缺少 ['shipping_holiday'] 实际 [] | 待修复 | - | - |
| CS-HO-028 | ho_sku_mug_detail | SKU-MUG-CUSTOM 的容量和售后限制 | 生成 | 回答缺少 ['350ml', '7 天'] | 待修复 | - | - |
| CS-HO-040 | ho_hitl_confirm | 麻烦把 ORD10003 这笔单取消掉 → 确认 | 生成 | 回答未命中任一关键词 ['已取消', '取消成功'] | 待修复 | - | - |
| CS-HO-047 | ho_policy_followup | 退款总纲的规则有哪些 → 资料不齐多久会驳回 | 生成 | 回答未命中任一关键词 ['12 小时'] | 待修复 | - | - |

期望与实际全文见 `bad_case_ledger.json`；修复后把 commit、回归 case_id 与前后指标回填到 JSON 并重新生成本表。
