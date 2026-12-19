"""抖音类目属性模板应用。

职责：把“类目中文路径”解析为抖店叶子类目 ID，调用现有抖店 ``getSchema``
浏览器现签接口获取实时属性定义，再生成可阅读的 Excel 属性模板与原始 JSON。
公共的浏览器登录、请求签名和商品接口仍直接复用 ``doudian`` 包。
"""

from .category import CategoryError, crawl_all_categories, resolve_category, split_category_path
from .schema import SchemaError, parse_property_definitions, validate_schema_body

__all__ = [
    "CategoryError",
    "SchemaError",
    "crawl_all_categories",
    "parse_property_definitions",
    "resolve_category",
    "split_category_path",
    "validate_schema_body",
]
