# -*- coding: utf-8 -*-
"""天猫发布：登录 Session + 纯接口类目/schema/传图/组表/仓库草稿。

本轮验收默认落到「仓库草稿」（``shelfTime.type=2`` + ``submitType=draft``），
正式上架另开阶段。公开入口供 ``apps.tmall_publish`` 编排。
"""

from .category import list_category_children, resolve_leaf_cat_id
from .category_page import (
    DEFAULT_CATEGORY_PAGE_URL,
    PublishError,
    open_category_page,
    resolve_category_page_url,
)
from .draft import preview_draft, publish_to_warehouse_draft, submit_draft
from .feishu_map import map_prepare_to_publish
from .form_build import build_form_values
from .schema import fetch_publish_schema
from .session_sync import export_session_from_page
from .upload import upload_image_local, upload_image_stream, upload_main_image

__all__ = [
    "DEFAULT_CATEGORY_PAGE_URL",
    "PublishError",
    "build_form_values",
    "export_session_from_page",
    "fetch_publish_schema",
    "list_category_children",
    "map_prepare_to_publish",
    "open_category_page",
    "preview_draft",
    "publish_to_warehouse_draft",
    "resolve_category_page_url",
    "resolve_leaf_cat_id",
    "submit_draft",
    "upload_image_local",
    "upload_image_stream",
    "upload_main_image",
]
