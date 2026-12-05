# -*- coding: utf-8 -*-
"""天猫发布：登录 Session + 纯接口类目/schema/传图/组表/草稿或正式上架。

默认仓库草稿（``shelfTime.type=2`` + ``submitType=draft``）；
``submit_mode=formal`` 走正式 ``submit.htm``。公开入口供 ``apps.tmall_publish``。
"""

from .ai_submit import ai_category_submit
from .category import list_category_children, resolve_leaf_cat_id
from .category_page import (
    DEFAULT_CATEGORY_PAGE_URL,
    PublishError,
    open_category_page,
    resolve_category_page_url,
)
from .draft import (
    preview_draft,
    publish_formal,
    publish_to_warehouse_draft,
    submit_draft,
    submit_formal,
)
from .feishu_map import map_prepare_to_publish
from .form_build import build_form_values, merge_submit_json_body
from .schema import fetch_publish_schema
from .session_sync import export_session_from_page
from .spec_db import (
    load_spec_code_map,
    write_one_published_to_db,
)
from .upload import (
    upload_image_local,
    upload_image_stream,
    upload_main_image,
    upload_white_bg_image,
)

__all__ = [
    "DEFAULT_CATEGORY_PAGE_URL",
    "PublishError",
    "ai_category_submit",
    "build_form_values",
    "export_session_from_page",
    "fetch_publish_schema",
    "list_category_children",
    "load_spec_code_map",
    "map_prepare_to_publish",
    "merge_submit_json_body",
    "open_category_page",
    "preview_draft",
    "publish_formal",
    "publish_to_warehouse_draft",
    "resolve_category_page_url",
    "resolve_leaf_cat_id",
    "submit_draft",
    "submit_formal",
    "upload_image_local",
    "upload_image_stream",
    "upload_main_image",
    "upload_white_bg_image",
    "write_one_published_to_db",
]
