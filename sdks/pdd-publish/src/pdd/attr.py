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

# json：飞书「材质成分」这类表格型属性的值常是一段 JSON 字符串
# （如 ``'{"棉":"95","其它":"5"}'``），要用标准库 json 把它解析成 dict。
import json

# Decimal：表格型属性里的「含量」要按 0~100、小数位、总和 100% 校验；
# 用 Decimal 而不是 float，避免 95 + 5 被浮点误差算成 99.999999。
from decimal import Decimal, InvalidOperation

from typing import Any, Iterator

from pdd.client import PddClient

TEMPLATE_MALL_PATH = "/draco-ms/mms/template/mall"


class AttrError(ValueError):
    """属性组装失败（数据形态不支持 / 填错）。

    单独一个类型是为了让 pipeline 能把它翻成 ``PublishError``，而不是被
    一堆 ``except Exception`` 顺手吞掉。
    """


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


def _as_texts(value: Any) -> list[str]:
    """飞书值 → 字符串列表。

    列表在多选属性 / 多个关联记录时出现；**这里保留全部值**，由调用方决定
    能不能提交（以前直接取 ``value[0]``，多选属性会被静默截断成一个值）。
    """
    if value is None:
        return []
    items = value if isinstance(value, list) else [value]
    out: list[str] = []
    for item in items:
        if isinstance(item, dict):
            text = str(item.get("text") or item.get("name") or "").strip()
        else:
            text = str(item or "").strip()
        if text:
            out.append(text)
    return out


def _as_text(value: Any) -> str:
    """（兼容保留）单值语义：多值时只取第一个。

    新代码请用 :func:`_as_texts`——静默取首值正是多选属性丢值的根因。
    """
    texts = _as_texts(value)
    return texts[0] if texts else ""


def _as_int(value: Any, default: int = 0) -> int:
    """把模板里的数值字段安全转成 int，转不动就返回 ``default``。"""
    try:
        return int(value or default)
    except (TypeError, ValueError):
        return default


def _as_composition(raw: Any) -> dict[str, str] | None:
    """把表格型属性（``control_type == 18``）的值解析成 ``{材质名: 含量}``。

    支持两种形态：

    - dict：``{"棉": "95", "其它": "5"}``
    - JSON 字符串：``'{"棉": "95", "其它": "5"}'``

    只要解析成「名称 → 数值字符串」的映射就返回；不是映射返回 ``None``，
    让调用方决定报错还是回退到普通单选/多选逻辑。
    """
    if isinstance(raw, dict):
        obj = raw
    elif isinstance(raw, str):
        text = raw.strip()
        if not text.startswith("{"):
            return None
        try:
            obj = json.loads(text)
        except (json.JSONDecodeError, ValueError):
            return None
    else:
        return None

    if not isinstance(obj, dict) or not obj:
        return None

    out: dict[str, str] = {}
    for key, value in obj.items():
        name = str(key or "").strip()
        if not name:
            continue
        out[name] = str(value or "").strip()
    return out or None


def _table_limits(prop: dict[str, Any]) -> tuple[Decimal, Decimal, int]:
    """表格型属性数值列的限制：``(最小值, 最大值, 小数位)``。

    默认 0~100、0 位小数（与「含量」语义一致）；具体值来自模板的
    ``table_rule_info_vo``。
    """
    info = prop.get("table_rule_info_vo")
    info = info if isinstance(info, dict) else {}
    try:
        min_v = Decimal(str(info.get("table_value_min_value") or "0"))
    except (InvalidOperation, ValueError):
        min_v = Decimal("0")
    try:
        max_v = Decimal(str(info.get("table_value_max_value") or "100"))
    except (InvalidOperation, ValueError):
        max_v = Decimal("100")
    precision = _as_int(info.get("table_value_precision"), 0)
    return min_v, max_v, precision


def _table_unit(prop: dict[str, Any]) -> str:
    """表格型属性数值列的单位，优先 ``table_rule_info_vo.table_value_unit``。"""
    info = prop.get("table_rule_info_vo")
    if isinstance(info, dict):
        unit = str(info.get("table_value_unit") or "").strip()
        if unit:
            return unit
    return str(prop.get("value_unit") or "").strip()


def _norm_table_value(raw: str, precision: int) -> str:
    """把含量字符串规范成平台要的文本（保留至多 ``precision`` 位小数）。

    ``"95"`` → ``"95"``；``"95.0"`` → ``"95"``；``"95.50"`` → ``"95.5"``。
    小数位超出限制的由调用方先校验，这里只做格式化。
    """
    value = Decimal(raw)
    quantum = Decimal(1).scaleb(-precision) if precision > 0 else Decimal(1)
    value = value.quantize(quantum)
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def _normalize_option_text(text: str) -> str:
    """把选项文案归一化后再比对，容忍排版差异。

    飞书表里的值和平台选项**经常只差排版**，严格 ``==`` 会误判成「不存在」：

        飞书写「0-3个月（不含）」   平台选项「0-3个月(不含)」     全角/半角括号
        飞书写「0 - 3 个月」        平台选项「0-3个月」           多余空格
        飞书写「3个月—6个月」        平台选项「3个月-6个月」       破折号写法
        飞书写「6个月（含）以上」     平台选项「6个月（含）以上 」   首尾空格

    归一化规则：去所有空白、全角括号转半角、各类连字符/破折号统一成 ``-``、
    全角冒号转半角。只做**排版层面**的收敛，不改动文字本身——
    「（含）」和「（不含）」是不同的值，归一化不会把它们混为一谈。
    """
    s = str(text or "")
    if not s:
        return ""
    # 全角标点 → 半角（括号、冒号、逗号）
    table = {
        "（": "(", "）": ")", "：": ":", "，": ",",
        "－": "-", "‐": "-", "‑": "-", "‒": "-",
        "–": "-", "—": "-", "―": "-", "−": "-", "~": "-", "～": "-",
    }
    for src, dst in table.items():
        s = s.replace(src, dst)
    # 去掉所有空白（含全角空格）
    s = "".join(ch for ch in s if not ch.isspace())
    return s.lower()


def match_option(prop: dict[str, Any], text: str) -> tuple[int, str]:
    """按值文本匹配选项，返回 ``(vid, 平台上的规范值文本)``。

    先严格相等，再归一化比对（见 :func:`_normalize_option_text`）。
    命中时返回**平台侧的原始文案**，避免把飞书的写法带进 ``content``
    ——平台认自己的文案，带别的写法容易在审核阶段出问题。

    匹配不到返回 ``(0, text)``。调用方（:func:`build_properties`）会再判断
    这个属性到底有没有选项：有选项却匹配不上，说明飞书表的值写错了，
    必须报错而不是发 ``vid=0`` 让平台回「属性值不存在」。
    """
    options = value_options(prop)
    if not options:
        return 0, text

    # ① 严格相等
    for opt in options:
        name = str(opt.get("value") or "").strip()
        if name and name == text:
            try:
                return int(opt.get("vid") or 0), name
            except (TypeError, ValueError):
                return 0, name

    # ② 归一化相等
    target = _normalize_option_text(text)
    if target:
        for opt in options:
            name = str(opt.get("value") or "").strip()
            if name and _normalize_option_text(name) == target:
                try:
                    return int(opt.get("vid") or 0), name
                except (TypeError, ValueError):
                    return 0, name

    # ③ 都没命中：把可用选项带回去，供上层拼报错信息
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

        # ── 表格型属性（control_type == 18）：选项 + 含量 ────────────────
        #
        # 实测（2026-12-15，catId=15004 的「材质成分」）：这类属性的模板里带
        # ``table_rule_info_vo``（数值列 0~100、1 位小数、单位 %）和
        # ``choose_max_num``（最多选几项）。飞书存的值是成分映射，例如：
        #
        #     {"棉": "95", "其它": "5"}
        #
        # 而前端保存时**每个材质生成一条 goods_properties**，含量写进每条
        # 的 ``table_info_dto``（不是写到 ``value``）：
        #
        #     {"template_pid":671445, ..., "vid":10571, "value":"",
        #      "value_unit":"", "content":"棉",
        #      "table_info_dto":{"table_value_list":[{"value":"95","unit":"%"}]}}
        #
        # 前端校验：选项数 ≤ choose_max_num、每个含量都填、总和 100%。
        # 这里照做，把这类属性单独拆出来，不跟普通单选/多选混在一起。
        control_type = _as_int(prop.get("control_type"))
        if control_type == 18:
            composition = _as_composition(raw_value)
            if composition is None:
                raise AttrError(
                    "属性「%s」是表格型属性，请给「材质名: 含量」的映射"
                    "（JSON 或对象），当前值解析失败：%r"
                    % (name, raw_value)
                )

            unit = _table_unit(prop)
            min_v, max_v, precision = _table_limits(prop)
            max_num = _as_int(prop.get("choose_max_num"))
            if max_num and len(composition) > max_num:
                raise AttrError(
                    "属性「%s」最多可选 %d 项，当前给了 %d 项"
                    % (name, max_num, len(composition))
                )

            available = [
                str(opt.get("value") or "").strip()
                for opt in value_options(prop)
                if str(opt.get("value") or "").strip()
            ]

            total = Decimal("0")
            rows: list[tuple[int, str, str]] = []
            for item_name, item_raw in composition.items():
                try:
                    amount = Decimal(item_raw)
                except (InvalidOperation, ValueError):
                    raise AttrError(
                        "属性「%s」的 %r 含量不是数字" % (name, item_name)
                    ) from None
                if amount < min_v or amount > max_v:
                    raise AttrError(
                        "属性「%s」的 %r 含量需在 %s~%s 之间"
                        % (name, item_name, min_v, max_v)
                    )
                # 小数位超出 table_value_precision 就直接拦，避免平台拒单。
                if amount.as_tuple().exponent < 0 and -amount.as_tuple().exponent > precision:
                    raise AttrError(
                        "属性「%s」的 %r 含量最多 %d 位小数"
                        % (name, item_name, precision)
                    )
                vid, content = match_option(prop, item_name)
                if not vid:
                    raise AttrError(
                        "属性「%s」的值 %r 不在平台选项里（匹配不到 vid）。\n"
                        "可选值（共 %d 个）：%s\n"
                        "请把飞书表里这个属性的值改成上面任意一个。"
                        % (
                            name,
                            item_name,
                            len(available),
                            "、".join(available[:30]) + ("…" if len(available) > 30 else ""),
                        )
                    )
                total += amount
                rows.append((vid, content, _norm_table_value(item_raw, precision)))

            if total != Decimal("100"):
                raise AttrError(
                    "属性「%s」含量总和需为 100%%，当前合计 %s%%"
                    % (name, format(total, "f").rstrip("0").rstrip("."))
                )

            for vid, content, amount_text in rows:
                out.append(
                    {
                        "template_pid": int(prop.get("id") or 0),
                        "template_module_id": int(module_id or 0),
                        "ref_pid": int(prop.get("ref_pid") or 0),
                        "pid": int(prop.get("pid") or 0),
                        "vid": vid,
                        # 选项类属性：value 留空，选中文本放 content；
                        # 表格型数值放在 table_info_dto 里，不写 value。
                        "value": "",
                        "value_unit": str(prop.get("value_unit") or "").strip(),
                        "content": content,
                        "table_info_dto": {
                            "table_value_list": [{"value": amount_text, "unit": unit}]
                        },
                    }
                )
            continue

        texts = _as_texts(raw_value)
        if not texts:
            continue
        # **多选属性：同一个 template_pid 拆成多个条目，每条一个 vid**
        # （2026-12-14 抓包确认，形状已定）。
        #
        # 真实报文里「适用月龄」勾了 3 个值，goods_properties 里就是 3 条：
        #
        #   {"template_pid":684290,"template_module_id":93118,"ref_pid":889,
        #    "pid":264,"vid":949507,"value":"","value_unit":"",
        #    "content":"3个月（含）—6个月（不含）"},
        #   {"template_pid":684290,...,"vid":949508,"content":"6个月（含）—12个月（不含）"},
        #   {"template_pid":684290,...,"vid":949336,"content":"1岁（含）—2岁（不含）"}
        #
        # 关键点：
        # - template_pid / template_module_id / ref_pid / pid **四条完全相同**
        # - vid 每条不同，各自对应一个选项
        # - value 仍然是空串（选项类），选中的文本放 content
        #
        # 早先这里直接抛 AttrError（「只支持单值」），因为当时没有真实报文，
        # 不知道是「一条多值」还是「多条单值」。现在按抓包改成后者。
        #
        # 拼多多侧没有「一条里塞多个 vid」的写法，所以不要合并。
        #
        # **有选项却匹配不上 → 直接报错**（2026-12-14 加）。早先匹配不到会退回
        # ``vid=0`` + 自由文本，平台按选项类校验直接拒：
        #
        #     600xxx 属性[适用年龄段]校验错误：属性值0-3个月（不含）不存在
        #
        # 报错发生在 save/submit，运营只看到一句「不存在」，不知道模板里到底
        # 有哪些值。这里提前拦下来，并把**可用选项全列出来**，一眼能改飞书表。
        #
        # 只有「模板本身没有选项」的属性（自由文本类，如品牌名、型号）
        # 才允许走 vid=0 路径。
        has_options = bool(value_options(prop))
        for text in texts:
            vid, content = match_option(prop, text)
            if has_options and not vid:
                available = [
                    str(opt.get("value") or "").strip()
                    for opt in value_options(prop)
                    if str(opt.get("value") or "").strip()
                ]
                raise AttrError(
                    "属性「%s」的值 %r 不在平台选项里（匹配不到 vid）。\n"
                    "可选值（共 %d 个）：%s\n"
                    "请把飞书表里这个属性的值改成上面任意一个。"
                    % (
                        name,
                        text,
                        len(available),
                        "、".join(available[:30]) + ("…" if len(available) > 30 else ""),
                    )
                )
            out.append(
                {
                    "template_pid": int(prop.get("id") or 0),
                    "template_module_id": int(module_id or 0),
                    "ref_pid": int(prop.get("ref_pid") or 0),
                    "pid": int(prop.get("pid") or 0),
                    "vid": vid,
                    # 选到选项时 value 留空、值放 content；自由文本两个都写
                    "value": "" if vid else content,
                    # **单位必须从模板取**（2026-12-08 修）。
                    #
                    # 早先这里写死空串，于是「长度」「容量」「净含量」这类**带单位的
                    # 数值属性**被填成 value=600 / value_unit=""，submit 直接拒：
                    #
                    #     600123 属性[长度]校验错误： 属性长度缺少单位
                    #
                    # 模板里每个属性自带 ``value_unit``（类目 15390 的「长度」是 "mm"），
                    # 照抄即可。纯选项类属性该字段本身是空串，读出来也是空串，
                    # 对它们没有任何副作用。
                    "value_unit": str(prop.get("value_unit") or "").strip(),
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
