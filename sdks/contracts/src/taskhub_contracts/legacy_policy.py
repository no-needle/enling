"""旧安装包没有能力声明。集中保留兼容值，新应用只需修改自己的 app.json。"""

_OLD_TRIAL = {
    "doudian_publish": {"do_submit": False},
    "pdd_publish": {"do_submit": False, "dry_run": True},
    "tmall_publish": {"submit_mode": "warehouse_draft"},
}
_OLD_READY = {
    "feishu_link_split": {
        "required": ["MYSQL_COLLECTION_DATABASE", "MYSQL_HOST", "MYSQL_USER",
                     "FEISHU_APP_ID", "FEISHU_APP_SECRET", "TASKHUB_TOKEN"],
        "packages": ["config/feishu"],
        "alternatives": [
            {"required": ["FEISHU_LINK_APP_TOKEN"]},
            {"package": "product", "required": ["PRODUCT_FEISHU_APP_TOKEN", "PRODUCT_FEISHU_PRODUCT_TABLE"],
             "detect": ["PRODUCT_FEISHU_SPEC_TABLE", "PRODUCT_FEISHU_PRODUCT_HISTORY_TABLE", "PRODUCT_FEISHU_MATERIAL_APP_TOKEN"]},
            {"package": "doudian", "required": ["DOUDIAN_FEISHU_APP_TOKEN"]},
        ],
    },
}


def _missing_split_settings(env):
    """执行时复核应用已经加载的环境。只报告缺失字段名。"""
    spec = _OLD_READY["feishu_link_split"]
    missing = [key for key in spec["required"] if not (env.get(key) or "").strip()]
    if not any((env.get(group["required"][0]) or "").strip() for group in spec["alternatives"]):
        missing.append("FEISHU_LINK_APP_TOKEN 或 PRODUCT_FEISHU_APP_TOKEN")
    return missing


_SPLIT_ID = "feishu_link_split"
