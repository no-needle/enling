"""店铺目录和商品资料共用的飞书字段解析，保留链接优先级与分段文本顺序。"""

from typing import Any  # 记录字段可以是对象、数组或原生标量。


def flatten_field(value: Any) -> Any:
    """把飞书单个字段值拍平成 Python 原生值。

    只在**直接用 fields** 时才需要：走 `load_task_params` 的正常路径时，
    拍平已经由抖店的 loader 完成（`get_text` / `process_products`）。

    规则：文本分段数组 → 拼接；超链接/附件数组 → 取 link/url；标量原样。
    """
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, list):
        if not value:
            return None
        if all(isinstance(item, str) for item in value):
            return "".join(value)
        if all(isinstance(item, dict) for item in value):
            for key in ("link", "url", "text", "name"):
                parts = [str(item.get(key)) for item in value if item.get(key)]
                if parts:
                    return parts[0] if key != "text" else "".join(parts)
            return [dict(item) for item in value]
        return value
    if isinstance(value, dict):
        for key in ("text", "link", "url", "value"):
            if value.get(key) not in (None, ""):
                return value[key]
        return value
    return value
