# -*- coding: utf-8 -*-
"""商品提交请求体的默认骨架（157 字段）。

来源
----
2026-11-26 两份真实抓包的并集，以「可发布」那份为准：

* 空草稿版：``is_auto_save: false`` / ``check_status: 9`` / 单 SKU
* 可发布版：``is_auto_save: true`` / ``check_status: 0`` / 4 个 SKU

两版字段数都是 157，差异只有一处删增：``prefillWhitePic``（旧）→
``decorationPreview``（新）。

类型约定（踩过坑，与可发布样本一致）
----------------------------------
============================  ========================================
字段                            类型与单位
============================  ========================================
``weight``（商品级）            **float**，单位 **kg**（``0.5`` = 500g）
``skus[].weight``              **int**，单位 **克**（``500``）
``spec``（单 SKU）             **str**，留空 ``""``
``spec``（多 SKU）             **list[dict]**，每项
                              ``{parent_id, parent_name, spec_id,
                              spec_name, is_custom}``
``gallery[]``                  **dict**，含 ``url`` / ``type``(int≥1) /
                              ``file_id``(可为 null)
``price`` / ``multi_price``    **int**，单位 **分**
``price_in_yuan`` / 同类       **str**，单位 **元**
``title_keywords``             **list[dict]**，每项含 keyword/source/…
============================  ========================================

为什么要有这份骨架
------------------
该接口是「整包回传」语义：前端把商品表单的**全部字段**原样提交，服务端不认
「只传改动的字段」。所以调用方只写业务关心的十几项，其余从这份骨架补默认值。

怎么用
------
``build_body(overrides)`` 深拷贝骨架再叠加 overrides。**不要直接改
``BASE_BODY``**——它是模块级常量，改了会污染同进程后续所有提交。
"""

from __future__ import annotations

# copy：deepcopy 骨架，防止调用方改了嵌套 dict 污染常量。
import copy

# typing：返回值类型。
from typing import Any

__all__ = ["BASE_BODY", "build_body"]

# 商品提交请求体骨架：157 字段，结构与「可发布」抓包一致。
BASE_BODY: dict[str, Any] = {'goods_id': 0,
 'goods_commit_id': '',
 'goods_commit_check': [],
 'reject_reason': [],
 'reject_status': '',
 'check_status': 9,
 'goods_name': '',
 'carousel_video': [],
 'detail_video': [],
 'goods_desc': '',
 'warm_tips': '',
 'cat_id': 19301,
 'cats': ['婴童尿裤', '布尿裤/尿垫', '布尿裤', None],
 'image_url': '',
 'oversea_goods': {},
 'spu': {},
 'isbn_properties_related': {'isInit': True},
 'propertys_standard': [],
 'is_draft': False,
 'goods_name_prefix': '',
 'name_prefix': '',
 'size_spec_id': None,
 'is_gold_price_matched': None,
 'hasBatchEnter': False,
 'instruction_vo': {'template_id': None,
                    'template_status': -1,
                    'template_name': None,
                    'rejected_reason': None},
 'ai_carousel_gallery': [],
 'explanation_video': [],
 'tag_price_gallery': [],
 'pack_label_image': [],
 'medical_device_image': [],
 'ingredient_gallery': [],
 'nutrition_gallery': [],
 'ai_goods_video': [],
 'third_type': 0,
 'cat_ids': [19298, 19299, 19301, 0],
 'bad_fruit_claim': 0,
 'booking_notes': {},
 'instruction_template_id': None,
 'propertys_tid': 23023,
 'propertys_edit_search_spu': False,
 'service_time': 1795672218823,
 'electric_status': 0,
 'isGoodsLock': False,
 'is_billion_subsidy': False,
 'title_keywords': [],
 'title_recommend': None,
 'imageEnhanceGray': False,
 'hide_apply': False,
 'showGoodsInstruction': False,
 'decorationCanEdit': True,
 'extendedMainPropertys': [],
 'must_have_spu': False,
 'can_not_change_cat': False,
 'can_not_change_spu': False,
 'is_transfer_spu': False,
 'hasFillDefaultBrand': True,
 'prescriptionWhiteGraph': None,
 'tiny_name': '',
 'decorationPreview': '',
 'size_parent_spec_id': None,
 'is_shop': 0,
 'goods_type': 1,
 'invoice_status': 0,
 'privacy_delivery': 0,
 'invoice_mode': None,
 'zhi_huan_bu_xiu': 0,
 'quan_guo_lian_bao': 0,
 'second_hand': 0,
 'is_two_num_group': False,
 'is_pre_sale': 0,
 'pre_sale_time': '',
 'country_id': '0',
 'origin_country_id': 0,
 'warehouse': '',
 'customs': '',
 'is_customs': 0,
 'shipment_limit_second': 172800,
 'in_stock_shipment_limit_second': 0,
 'delivery_type': None,
 'cost_template_id': 0,
 'weight': 0.0,
 'is_all_weight_same': True,
 'groups': {'single_price': 0,
            'group_price': 0,
            'carnival_price': None,
            'customer_num': 2,
            'buy_limit': 999999,
            'order_limit': 999999,
            'regular_limit': None,
            'regular_limit_duration': None,
            'min_num_of_order': None,
            'community_group_buying': 0},
 'is_folt': 1,
 'is_refundable': 1,
 'thawed_refund': 0,
 'damage_claim': 0,
 'lack_of_weight_claim': 0,
 'goods_certificate': 0,
 'goods_pattern': 8,
 'customizable': 0,
 'local_service_id_list': None,
 'shop_group_id': 0,
 'schedule_sale': {'sale_type': 0},
 'card_verification_list': [],
 'is_spring_festival_open_tag': False,
 'transport_type_list': [],
 'is_refundable_fifteen_day': 0,
 'is_warranty_one_year': 0,
 'medical_device_confirm': 0,
 'extend_warranty_dto': {'extend_warranty': 0},
 'is_refundable_thirty_day': 0,
 'home_delivery_template_name': '',
 'promise_delivery_template_name': '',
 'invoice_mode_sub_type': None,
 'is_certificate_provide': 0,
 'isAddLocalCityGoods': False,
 'is_customized': 0,
 'isCoupon': False,
 'allow_purchase_info_supply': False,
 'effect_logistics_weight_limit': 10000,
 'same_city_template_id': 0,
 'is_default_template_id': 0,
 'cost_template_error': None,
 'allergy_refund': 0,
 'is_wp_service': 0,
 'quality_package': 0,
 'appraisal_before_delivery': 0,
 'is_size_change_casually': 0,
 'red_butt_no_worry': 0,
 'quality_certificate_id_list': [],
 'origin_is_pre_sale': 0,
 'goods_srv_templates': [],
 'is_only_for_remote_area': False,
 'default_template_gray': True,
 'shipment_limit_second_origin_value': 0,
 'elec_goods_attributes': None,
 'delivery_one_day': 0,
 'is_sku_shipment': 0,
 'mai_jia_zi_ti': None,
 'shang_men_an_zhuang': None,
 'song_huo_an_zhuang': None,
 'song_huo_ru_hu': None,
 'qualification_id_list': [],
 'skus': [{'id': 0,
           'limit_quantity': 0,
           'out_sku_sn': '',
           'is_onsale': 1,
           'multi_price_in_yuan': '0',
           'price_in_yuan': '0',
           'multi_price': 0,
           'price': 0,
           'quantity_delta': 0,
           'thumb_url': '',
           'weight': 0,
           'spec': '',
           'oversea_sku': {},
           'sku_srv_templates': '',
           'is_sku_group_pre_sale': 0,
           'shipment_limit_second_list': [],
           'sku69_code': ''}],
 'market_price_in_yuan': '0',
 'market_price': 0,
 'out_goods_sn': '',
 'dead_line_seconds': 86399,
 'two_pieces_discount': 95,
 'is_size_spec_sync_detail': 1,
 'gold_price_template_id': 0,
 'processing_charges': 0,
 'processing_charges_in_yuan': '0',
 'processing_charges_type': 0,
 'gallery': [],
 'is_sku_pre_sale': 0,
 'is_sku_group_pre_sale': 0,
 'is_group_pre_sale': 0,
 'goods_properties': [{'template_pid': 121407,
                       'template_module_id': 27239,
                       'ref_pid': 310,
                       'pid': 5,
                       'vid': 14557,
                       'value': '',
                       'value_unit': '',
                       'content': '哇爱'},
                      {'template_pid': 121408,
                       'template_module_id': 27239,
                       'ref_pid': 753,
                       'pid': 55,
                       'value': '',
                       'value_unit': '',
                       'content': ''},
                      {'template_pid': 205135,
                       'template_module_id': 27239,
                       'ref_pid': 2083,
                       'pid': 16,
                       'vid': 13489,
                       'value': '',
                       'value_unit': '',
                       'content': '冰丝(粘胶纤维)'},
                      {'template_pid': 654783,
                       'template_module_id': 27239,
                       'ref_pid': 1885,
                       'pid': 176,
                       'value': '',
                       'value_unit': '',
                       'content': ''},
                      {'template_pid': 654789,
                       'template_module_id': 27239,
                       'ref_pid': 2438,
                       'pid': 40,
                       'value': '',
                       'value_unit': '',
                       'content': ''}],
 'goods_property_group': None,
 'jing_fang_info': None,
 'is_goods_copy': None,
 'is_auto_save': False,
 'validate_message': '',
 'validate_message_v2': '',
 'crawlerInfo': ''}

def build_body(overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    """深拷贝骨架并叠加 ``overrides``，返回可直接提交的请求体。

    只做一层到顶的 key 替换（不是递归合并）：嵌套结构（``skus`` /
    ``groups`` / ``goods_properties``）要么整块替换，要么不动，避免出现
    「骨架里的空 sku 和调用方的 sku 混在一起」这种半成品。
    """
    body = copy.deepcopy(BASE_BODY)
    if overrides:
        for key, value in overrides.items():
            body[key] = copy.deepcopy(value)
    return body
