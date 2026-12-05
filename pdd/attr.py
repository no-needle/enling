"""类目属性模板：拉模板 + 把飞书「上架属性」组装成 ``goods_properties``。

## 数据来源

``GET /draco-ms/mms/template/mall?catId=&goodsCommitId=&goodsId=``

返回的是**这个类目当前商品的完整属性模板**（实测 2026-12-05，cat_id=23205）：

```json
{
  "result": {
    "id": 42661,                     // 属性模板总 ID → propertys_tid
    "cat_ids": [23205],
    "modules": [{
      "id": 55533,                   // → goods_properties[].template_module_id
      "propertys": [{
        "id": 342227,                // → goods_properties[].template_pid
        "name_alias": "品牌",         // 中文属性名，用来跟飞书对齐
        "pid": 5,                    // → goods_properties[].pid
        "ref_pid": 310,              // → goods_properties[].ref_pid
        "required": true,
        "control_type": 1,           // 1=单选；其它多为文本/多选
        "values": {                  // 注意是 Spring Page 结构，选项在 content 里
          "content": [{"vid": 14557, "value": "哇爱"}, ...],
          "total": 1
        },
        "goods_properties": [{       // 已填过的值（编辑场景才有）
          "vid": 14557, "v_value": "哇爱", "ref_pid": 310
        }]
      }]
    }]
  }
}
```

## 关键点

1. **``template_pid`` 是类目相关的**，不同类目同一个「品牌」属性 id 完全不同
   （口水巾类目是 ``342227``，婴童尿裤类目是 ``121407``）。
   所以绝对不能硬编码，必须每次从模板接口取。

2. **``values.content`` 才是选项数组**，``values`` 本身是 Spring 的 Page 包装。
   直接遍历 ``values`` 会拿到 ``total`` / ``pageable`` 这些噪音。

3. **``values.content`` 可能被分页**（``total: 4`` 但 ``content`` 只给了 4 个）。
   实测 cat_id=23205 的三个属性 ``total`` 都等于 ``content`` 长度，暂时一次给全。
   如果遇到 ``total > len(content)``，需要带分页参数再拉。

4. **自由文本属性**（``control_type`` 不是 1，或选项里匹配不到）：
   ``vid`` 留 0，值写进 ``value``，``content`` 也照写。单选属性必须给出合法 ``vid``。
"""

from __future__ import annotations

from typing import Any, Iterator

from pdd.client import PddClient

TEMPLATE_MALL_PATH = "/draco-ms/mms/template/mall"


def fetch_template(
    client: PddClient,
    *,
    cat_id: int,
    goods_commit_id: int | str,
    goods_id: int | str,
) -> dict[str, Any]:
    """拉某个商品上下文的类目属性模板。

    三个参数都必填——实测少给任何一个服务端都返回 ``success=false``。
    ``goods_commit_id`` / ``goods_id`` 是「编辑态」的上下文；
    新建商品时用 ``create_new`` 拿到的值。
    """
    data = client.api_get(
        TEMPLATE_MALL_PATH,
        params={
            "catId": int(cat_id),
            "goodsCommitId": goods_commit_id,
            "goodsId": goods_id,
        },
    )
    result = data.get("result") if isinstance(data, dict) else None
    return result if isinstance(result, dict) else {}


def template_tid(template: dict[str, Any]) -> int:
    """属性模板总 ID，对应 ``goodsCommit/action/edit`` 的 ``propertys_tid``。"""
    try:
        return int(template.get("id") or 0)
    except (TypeError, ValueError):
        return 0


def iter_properties(template: dict[str, Any]) -> Iterator[tuple[int, dict[str, Any]]]:
    """遍历 ``(template_module_id, property)``。"""
    for module in template.get("modules") or []:
        if not isinstance(module, dict):
            continue
        module_id = module.get("id") or 0
        for prop in module.get("propertys") or []:
            if isinstance(prop, dict):
                yield int(module_id), prop


def value_options(prop: dict[str, Any]) -> list[dict[str, Any]]:
    """取属性的候选值数组。

    ``values`` 是 Spring Page 包装（``{content, total, pageable, ...}``），
    真正的选项在 ``content`` 里。也兼容直接给数组的老结构。
    """
    values = prop.get("values")
    if isinstance(values, dict):
        content = values.get("content")
        if isinstance(content, list):
            return [c for c in content if isinstance(c, dict)]
        return []
    if isinstance(values, list):
        return [c for c in values if isinstance(c, dict)]
    return []


def _as_text(value: Any) -> str:
    """飞书值可能是标量、列表、关联记录对象；统一成字符串。"""
    if value is None:
        return ""
    if isinstance(value, list):
        if not value:
            return ""
        first = value[0]
        if isinstance(first, dict):
            return str(first.get("text") or first.get("name") or "").strip()
        return str(first).strip()
    if isinstance(value, dict):
        return str(value.get("text") or value.get("name") or "").strip()
    return str(value).strip()


def match_option(prop: dict[str, Any], text: str) -> tuple[int, str]:
    """按值文本匹配选项，返回 ``(vid, 规范值文本)``。

    匹配不到返回 ``(0, text)``——表示这是自由文本，调用方据此把值写进 ``value``。
    """
    for opt in value_options(prop):
        name = str(opt.get("value") or "").strip()
        if name and name == text:
            try:
                return int(opt.get("vid") or 0), name
            except (TypeError, ValueError):
                return 0, name
    return 0, text


def build_properties(
    template: dict[str, Any],
    attrs: dict[str, Any],
) -> list[dict[str, Any]]:
    """把飞书「上架属性」``{中文属性名: 值}`` 转成 ``goods_properties`` 数组。

    只填模板里存在的属性；模板没有的中文名直接跳过（拼多多的属性集是类目定的，
    飞书表里可能带着天猫才有的属性）。
    """
    if not isinstance(attrs, dict) or not attrs:
        return []

    index: dict[str, tuple[int, dict[str, Any]]] = {}
    for module_id, prop in iter_properties(template):
        name = str(prop.get("name_alias") or "").strip()
        if name:
            index[name] = (module_id, prop)

    out: list[dict[str, Any]] = []
    for raw_name, raw_value in attrs.items():
        name = str(raw_name or "").strip()
        hit = index.get(name)
        if hit is None:
            continue
        module_id, prop = hit

        text = _as_text(raw_value)
        if not text:
            continue

        vid, content = match_option(prop, text)
        out.append(
            {
                "template_pid": int(prop.get("id") or 0),
                "template_module_id": int(module_id or 0),
                "ref_pid": int(prop.get("ref_pid") or 0),
                "pid": int(prop.get("pid") or 0),
                "vid": vid,
                # 选到选项时 value 留空、值放 content；自由文本两个都写
                "value": "" if vid else content,
                "value_unit": "",
                "content": content,
            }
        )
    return out


def required_missing(
    template: dict[str, Any],
    filled: list[dict[str, Any]],
) -> list[str]:
    """哪些必填属性还没填——组装后用来提前报错，别等平台 400。"""
    got = {int(item.get("template_pid") or 0) for item in filled}
    missing: list[str] = []
    for _module_id, prop in iter_properties(template):
        if not prop.get("required"):
            continue
        pid = int(prop.get("id") or 0)
        if pid and pid not in got:
            missing.append(str(prop.get("name_alias") or pid))
    return missing
