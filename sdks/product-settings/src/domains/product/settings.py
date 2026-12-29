"""独立的商品表配置，只读取允许的字段，不加载其他平台的账号或覆盖进程环境。

新旧配置按整组选择，防止新表的 token 和旧表的记录、历史表或规格表混用。
"""

import os  # 环境注入值优先于同名文件配置。
_FIELDS = ("APP_TOKEN", "PRODUCT_TABLE", "SPEC_TABLE", "PRODUCT_HISTORY_TABLE", "MATERIAL_APP_TOKEN")


def product_settings(*, query=False):
    # 执行入口已选定应用和客户，商品 SDK 不再跨目录寻找其他账号。
    def group(directory, prefix):
        fields = {key: (os.getenv(prefix + key) or "").strip() for key in _FIELDS}

        # 旧拼多多部署可能只提供 TABLE_ID 别名，仍然只提取表标识。
        if directory == "doudian" and not fields["PRODUCT_TABLE"]:
            fields["PRODUCT_TABLE"] = (os.getenv(prefix + "TABLE_ID") or "").strip()
        return fields

    current = group("product", "PRODUCT_FEISHU_")
    if any(current.values()):
        if not current["APP_TOKEN"] or not current["PRODUCT_TABLE"]:
            raise ValueError("请一起配置 PRODUCT_FEISHU_APP_TOKEN 和 PRODUCT_FEISHU_PRODUCT_TABLE")
        return current
    if query:
        # 仅当新配置未启用时，兼容原查询设备单独指定的飞书商品表。
        return {"APP_TOKEN": os.getenv("FEISHU_QUERY_APP_TOKEN", "").strip(),
                "PRODUCT_TABLE": os.getenv("FEISHU_QUERY_TABLE_ID", "").strip()}
    legacy = group("doudian", "DOUDIAN_FEISHU_")
    return legacy
