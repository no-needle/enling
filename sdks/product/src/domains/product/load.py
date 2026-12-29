# -*- coding: utf-8 -*-
"""从飞书多维表加载「当前商品」结构（对照影刀 process70）。

步骤
----
1. 读规格表明细 → 嵌套 ``规格映射``
2. 按 record_id 读上架商品表
3. 读属性模版表（链接里解析 app_token/table_id）
4. 拼 process70 同款「目标结构」字典

凭据：``FEISHU_APP_ID`` / ``FEISHU_APP_SECRET``；
表：``PRODUCT_FEISHU_APP_TOKEN`` / ``PRODUCT_FEISHU_PRODUCT_TABLE`` /
``PRODUCT_FEISHU_SPEC_TABLE``。
"""

from __future__ import annotations

# os：读飞书 / 表配置。
import os

# re：规格参数字段名、属性模版链接。
import re

# typing：记录与映射。
from typing import Any

from domains.product.settings import product_settings
from taskhub_feishu import BitableClient, FeishuApiError

from .spec_process import process_products

PARAM_NAME_RE = re.compile(r"^规格参数(\d+)-名称$")
ATTR_BASE_RE = re.compile(r"base/([^/?]+)")
ATTR_TABLE_RE = re.compile(r"table=([^&]+)")


class FeishuLoadError(Exception):
    """飞书加载上架数据失败。"""


def _env(name: str, default: str = "") -> str:
    return (os.getenv(name, default) or "").strip()


def get_text(value: Any) -> Any:
    """飞书字段：列表 dict 取 text / record_ids；否则原样。"""
    if isinstance(value, list) and value:
        first = value[0]
        if isinstance(first, dict):
            if "text" in first:
                return first["text"]
            if "record_ids" in first:
                return first["record_ids"]
        return first
    return value


def get_ids(value: Any) -> Any:
    if isinstance(value, list) and value and isinstance(value[0], dict):
        return value[0].get("record_ids", [])
    return value


def to_number(value: Any) -> Any:
    if value is None:
        return value
    s = str(value)
    try:
        if "." in s:
            return float(s)
        return int(s)
    except ValueError:
        return value


def strip_star_keys(obj: Any) -> Any:
    """属性表字段名可能带前缀 *，递归去掉。"""
    if isinstance(obj, dict):
        return {
            (k.lstrip("*") if isinstance(k, str) else k): strip_star_keys(v)
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [strip_star_keys(x) for x in obj]
    return obj


def convert_spec_records(raw_data: list[dict[str, Any]]) -> dict[str, Any]:
    """规格明细 records → 按模版名嵌套的规格树。

    每个叶子带 ``_row_order``：记录在飞书返回列表里的原始顺序。
    飞书表按视图/手工排序后，``规格模板_list`` 会经过嵌套分组再拍平，
    二维规格（如 颜色 × 尺码）会变成「按第一维分组」的顺序；带这个序号
    后，上架阶段可以按原始行序重排 SKU（2026-12-15 修顺序乱）。
    """
    result: dict[str, Any] = {}
    for row_order, record in enumerate(raw_data):
        f = record.get("fields") or {}
        record_id = record.get("record_id") or record.get("id") or ""
        template = f.get("规格模版名称")
        if isinstance(template, list):
            template = get_text(template)
        if not template:
            continue
        template = str(template)

        param_indexes = sorted(
            int(m.group(1))
            for key in f.keys()
            if (m := PARAM_NAME_RE.match(str(key)))
        )
        param_names: list[Any] = []
        param_values: list[Any] = []
        for idx in param_indexes:
            param_names.append(f.get(f"规格参数{idx}-名称", ""))
            param_values.append(f.get(f"规格参数{idx}-选择", ""))

        leaf = {
            "规格模版名称": template,
            "销售渠道": get_ids(f.get("销售渠道")),
            "销售产品": get_ids(f.get("销售产品")),
            "是否上架": f.get("是否上架"),
            "聚水潭_编码": get_text(f.get("聚水潭_编码")),
            "聚水潭_商品简称": get_text(f.get("聚水潭_商品简称")),
            "现货库存": to_number(f.get("现货库存")),
            "价格": to_number(f.get("价格")),
            "创建日期": f.get("创建日期"),
            "记录id": record_id,
            # 飞书原始行序（从 0 开始）。供 SPEC 拍平/上架阶段恢复顺序用，
            # 不会发给平台（pdd 只读自己的规格字段）。
            "_row_order": row_order,
        }
        for i, idx in enumerate(param_indexes, start=1):
            leaf[f"规格参数{i}-名称"] = f.get(f"规格参数{idx}-名称", "")
            leaf[f"规格参数{i}-选择"] = f.get(f"规格参数{idx}-选择", "")

        node = result.setdefault(template, {"参数名": param_names})
        if not param_values:
            continue
        for val in param_values[:-1]:
            key = val if not isinstance(val, list) else get_text(val)
            node = node.setdefault(str(key), {})
        last = param_values[-1]
        last_key = last if not isinstance(last, list) else get_text(last)
        node[str(last_key)] = leaf
    return result


def parse_attr_table_link(link: str) -> tuple[str, str]:
    """从属性模版表 URL 解析 app_token 与 table_id。"""
    text = link or ""
    m_base = ATTR_BASE_RE.search(text)
    m_table = ATTR_TABLE_RE.search(text)
    if not m_base or not m_table:
        raise FeishuLoadError(f"无法解析属性模版表链接: {text!r}")
    return m_base.group(1), m_table.group(1)


def _first_text(fields: dict[str, Any], key: str, default: str = "") -> str:
    raw = fields.get(key)
    if isinstance(raw, list):
        return str(get_text(raw) or default)
    return str(raw or default)


def build_task_params_from_queue_task(
    task: dict[str, Any],
    *,
    loader: "DoudianFeishuLoader | None" = None,
    spec_code_map: dict[str, list[Any]] | None = None,
    enable_code: bool = False,
) -> dict[str, Any]:
    """对照影刀 process70：取任务后**按 record_id 查飞书**构建「当前商品」。

    module3 ``取任务`` 只返回::

        task_id / link_no / record_id / channel / shop / status / …

    主路径（与影刀一致）
    --------------------
    1. 取 ``record_id``
    2. ``load_product_for_publish(record_id)``：读上架商品表 → 属性模版 →
       规格明细 → 得到带 ``上架属性`` / ``规格模板_list`` 的完整参数
    3. 附上队列元数据 ``_queue``（便于 ack/日志；不写飞书）

    队列里的 ``shop`` / ``link_no`` 仅作缺省回填，**不以队列字段替代飞书正文**。
    """
    if not isinstance(task, dict) or not task:
        raise FeishuLoadError("取任务结果必须是非空对象")

    record_id = str(
        task.get("record_id") or task.get("记录id") or task.get("id") or ""
    ).strip()
    if not record_id:
        raise FeishuLoadError(
            "取任务结果缺少 record_id，无法按影刀流程查飞书构建上架参数。"
            f" keys={sorted(task.keys())}"
        )

    feishu = loader or DoudianFeishuLoader()
    # process70：get_record_by_id(record_id) → 目标结构 + 规格/属性
    params = feishu.load_product_for_publish(
        record_id,
        spec_code_map=spec_code_map,
        enable_code=enable_code,
    )
    params["记录id"] = str(params.get("记录id") or record_id).strip() or record_id

    # 飞书缺省时用队列字段回填（不覆盖飞书已有值）
    link_no = str(task.get("link_no") or "").strip()
    if link_no and not params.get("链接编号"):
        params["链接编号"] = link_no
    shop_name = str(task.get("shop") or "").strip()
    if shop_name and not str(params.get("销售店铺") or "").strip():
        params["销售店铺"] = shop_name
    if shop_name:
        params.setdefault("shop", shop_name)

    params["_queue"] = {
        "task_id": task.get("task_id"),
        "link_no": link_no or params.get("链接编号"),
        "record_id": record_id,
        "channel": task.get("channel"),
        "shop": shop_name or params.get("销售店铺"),
        "status": task.get("status"),
        "consumer": task.get("consumer"),
    }
    return params


def shape_task_params_from_record(record: dict[str, Any]) -> dict[str, Any]:
    """把飞书 ``get_record`` 原始记录整理成队列 ``task_params``（对照 process47 目标结构）。

    **不**拉属性表 / 规格表：上架时由 ``ensure_product_attrs`` / ``ensure_product_specs`` 补齐。
    入参可以是 ``{"fields": {...}, "record_id": "..."}`` 或已是 fields 字典。
    """
    if not isinstance(record, dict) or not record:
        raise FeishuLoadError("record 必须是非空对象")
    fields = record.get("fields") if isinstance(record.get("fields"), dict) else record
    if not isinstance(fields, dict) or not fields:
        raise FeishuLoadError("record.fields 为空")

    rid = (
        record.get("id")
        or record.get("record_id")
        or _first_text(fields, "记录id")
        or ""
    )
    attr_name = fields.get("属性模版名称")
    if isinstance(attr_name, list):
        attr_name = get_text(attr_name)
    attr_name = str(attr_name or "").strip()

    target: dict[str, Any] = {
        "素材附件": fields.get("素材附件", []),
        "选择素材": fields.get("选择素材", []),
        "链接编号": fields.get("链接编号"),
        "销售渠道": _first_text(fields, "销售渠道"),
        "销售产品": _first_text(fields, "销售产品"),
        "渠道类目-可选": "".join(
            str(item.get("text") or "")
            for item in (fields.get("渠道类目-可选") or [])
            if isinstance(item, dict)
        )
        if isinstance(fields.get("渠道类目-可选"), list)
        else str(fields.get("渠道类目-可选") or ""),
        "渠道类目": _first_text(fields, "渠道类目"),
        "销售店铺": _first_text(fields, "销售店铺"),
        "运费模版": _first_text(fields, "运费模版"),
        "属性模版表": fields.get("属性模版表"),
        "属性模版名称": attr_name,
        "规格模版名称": _first_text(fields, "规格模版")
        or _first_text(fields, "规格模版名称"),
        "规格模版": fields.get("规格模版"),
        "完整类目": _first_text(fields, "完整类目"),
        "品牌": fields.get("品牌"),
        "链接长标题": fields.get("链接长标题"),
        "产品短标题": fields.get("产品短标题"),
        "其他图片": fields.get("其他图片"),
        "上架状态": fields.get("上架状态"),
        "商品ID": str(fields.get("商品ID") or "").strip(),
        "记录id": str(rid).strip(),
    }
    if isinstance(target.get("属性模版表"), list):
        for it in target["属性模版表"]:
            if isinstance(it, dict) and isinstance(it.get("link"), str):
                link = it["link"]
                if ": //" in link and "://" not in link:
                    it["link"] = link.replace(": //", "://", 1)
    return target


def build_bitable_client(
    *,
    app_id: str | None = None,
    app_secret: str | None = None,
) -> BitableClient:
    aid = (app_id or _env("FEISHU_APP_ID")).strip()
    sec = (app_secret or _env("FEISHU_APP_SECRET")).strip()
    if not aid or not sec:
        raise FeishuLoadError("缺少 FEISHU_APP_ID / FEISHU_APP_SECRET")
    return BitableClient(app_id=aid, app_secret=sec)


class DoudianFeishuLoader:
    """抖店上架用飞书加载器。"""

    def __init__(
        self,
        *,
        app_token: str | None = None,
        product_table: str | None = None,
        spec_table: str | None = None,
        client: BitableClient | None = None,
    ) -> None:
        self.client = client or build_bitable_client()
        settings = {} if app_token and product_table and spec_table else product_settings()
        self.app_token = (app_token or settings["APP_TOKEN"]).strip()
        self.product_table = (product_table or settings["PRODUCT_TABLE"]).strip()
        self.spec_table = (spec_table or settings["SPEC_TABLE"]).strip()
        if not self.app_token or not self.product_table:
            raise FeishuLoadError(
                "缺少 PRODUCT_FEISHU_APP_TOKEN / PRODUCT_FEISHU_PRODUCT_TABLE"
            )

    def load_spec_map(self) -> dict[str, Any]:
        if not self.spec_table:
            return {}
        try:
            records = self.client.list_records(self.app_token, self.spec_table)
        except FeishuApiError as exc:
            raise FeishuLoadError(f"读规格表失败: {exc}") from exc
        return convert_spec_records(records)

    def load_spec_map_for_template(self, template_name: str) -> dict[str, Any]:
        """按「规格模版名称」查关联规格表（对照 process47，用时再查）。

        上架商品表「规格模版」是单向关联；明细在 ``PRODUCT_FEISHU_SPEC_TABLE``。
        优先飞书 filter；筛不到再全表回退（临时兼容字段类型差异）。
        """
        name = str(template_name or "").strip()
        if not name:
            return {}
        if not self.spec_table:
            raise FeishuLoadError("缺少 PRODUCT_FEISHU_SPEC_TABLE，无法查规格明细")

        safe = name.replace("\\", "\\\\").replace('"', '\\"')
        filt = f'CurrentValue.[规格模版名称] = "{safe}"'
        try:
            records = self.client.list_records(
                self.app_token, self.spec_table, filter=filt
            )
        except FeishuApiError:
            records = []
        if not records:
            # filter 失败或字段非纯文本时：全表后只留该模版
            try:
                records = self.client.list_records(
                    self.app_token, self.spec_table
                )
            except FeishuApiError as exc:
                raise FeishuLoadError(f"读规格表失败: {exc}") from exc
            filtered: list[dict[str, Any]] = []
            for rec in records:
                f = rec.get("fields") or {}
                raw = f.get("规格模版名称")
                text = str(get_text(raw) if isinstance(raw, list) else raw or "")
                if text == name:
                    filtered.append(rec)
            records = filtered
        return convert_spec_records(records)

    def resolve_spec_template_name(self, product: dict[str, Any]) -> str:
        """从 task_params 取规格模版名（文本或单向关联字段）。"""
        name = product.get("规格模版名称")
        if isinstance(name, list):
            name = get_text(name)
        name = str(name or "").strip()
        if name:
            return name
        linked = product.get("规格模版")
        if linked is not None:
            text = get_text(linked)
            return str(text or "").strip()
        return ""

    def ensure_product_specs(
        self,
        product: dict[str, Any],
        *,
        spec_code_map: dict[str, list[Any]] | None = None,
        enable_code: bool = False,
    ) -> dict[str, Any]:
        """无 ``规格模板_list`` 时按模版名查规格表并挂上（不预写进队列）。"""
        existing = product.get("规格模板_list")
        if isinstance(existing, dict) and existing:
            return product

        name = self.resolve_spec_template_name(product)
        if not name:
            raise FeishuLoadError(
                "缺少规格模版名称，且无现成规格模板_list；"
                "请在 task_params 带「规格模版名称」或「规格模版」关联"
            )
        product["规格模版名称"] = name
        smap = self.load_spec_map_for_template(name)
        if name not in smap:
            raise FeishuLoadError(f"规格表中找不到模版: {name!r}")
        cmap = spec_code_map if spec_code_map is not None else {}
        return process_products(
            [product], smap, cmap, enable_code=enable_code
        )[0]

    def ensure_product_attrs(self, product: dict[str, Any]) -> dict[str, Any]:
        """按属性模版表链接现查，并**合并**进已有 ``上架属性``（对照 process47）。

        为什么要合并而不是“有就跳过”
        --------------------------
        影刀 process47 是“属性模版 record + 上架商品 record 一起用”：
        模版里补的是该类目的固定属性（如 手口专用/棉柔亲肤/无护翼/滋润），
        商品表里补的是这条链接的个性值。早期实现写成
        ``if 上架属性: return``，导致只要商品表填了属性就完全不读模版，
        模版里那几项固定属性被整块丢掉——提交出去就是个“属性不全”的包。

        冲突时以调用方/商品表为准（``dict.update`` 右侧覆盖），
        因为个性值比模版默认值更可信。
        """
        attrs = product.get("上架属性")
        if attrs is not None and not isinstance(attrs, dict):
            # 交给 pipeline 报错（上架属性必须是对象），这里不擅自改写。
            return product
        base = dict(attrs or {})
        if not product.get("属性模版表"):
            if base:
                return product
            raise FeishuLoadError("缺少上架属性，且无「属性模版表」链接可查")
        attr_map = self.load_attr_template(product)
        attr_name = str(product.get("属性模版名称") or "").strip()
        if isinstance(product.get("属性模版名称"), list):
            attr_name = str(get_text(product.get("属性模版名称")) or "")
        if not attr_name or attr_name not in attr_map:
            # 已有上架属性时模版名对不上不致命：保留商品表的值继续跑。
            if base:
                return product
            raise FeishuLoadError(f"找不到属性模版: {attr_name!r}")
        product["属性模版名称"] = attr_name
        merged = dict(attr_map[attr_name])
        merged.update(base)
        product["上架属性"] = merged
        # 模版里补进来的字段名另存一份，便于排查“哪些属性来自模版”。
        product["属性模版字段"] = sorted(
            key for key in attr_map[attr_name] if key not in base
        )
        return product

    def ensure_product_for_publish(
        self,
        product: dict[str, Any],
        *,
        spec_code_map: dict[str, list[Any]] | None = None,
        enable_code: bool = False,
    ) -> dict[str, Any]:
        """补齐上架所需字段：属性 → 规格；素材路径留给下载解压阶段。"""
        out = dict(product)
        out = self.ensure_product_attrs(out)
        out = self.ensure_product_specs(
            out, spec_code_map=spec_code_map, enable_code=enable_code
        )
        return out

    def get_product_record(self, record_id: str) -> dict[str, Any]:
        try:
            data = self.client.get_record(
                self.app_token, self.product_table, record_id
            )
        except FeishuApiError as exc:
            raise FeishuLoadError(f"读上架商品失败: {exc}") from exc
        record = data.get("record") if isinstance(data, dict) else None
        if not isinstance(record, dict):
            # 部分 SDK 直接返回 record
            if isinstance(data, dict) and data.get("fields"):
                record = data
            else:
                raise FeishuLoadError(f"记录为空: {record_id}")
        record.setdefault("id", record.get("record_id") or record_id)
        return record

    def load_attr_template(
        self, fields: dict[str, Any]
    ) -> dict[str, dict[str, Any]]:
        """返回 属性模版名称 → 属性字段 dict。"""
        link_field = fields.get("属性模版表") or []
        link = ""
        if isinstance(link_field, list) and link_field:
            item = link_field[0]
            if isinstance(item, dict):
                link = str(item.get("link") or item.get("text") or "")
            else:
                link = str(item)
        elif isinstance(link_field, str):
            link = link_field
        if not link:
            return {}
        app_token, table_id = parse_attr_table_link(link)
        try:
            records = self.client.list_records(app_token, table_id)
        except FeishuApiError as exc:
            raise FeishuLoadError(f"读属性模版表失败: {exc}") from exc

        out: dict[str, dict[str, Any]] = {}
        for y in records:
            i = strip_star_keys(y.get("fields") or {})
            name_raw = i.get("属性模版名称")
            if not name_raw:
                continue
            if isinstance(name_raw, list):
                name = str(get_text(name_raw) or "")
            else:
                name = str(name_raw)
            if name:
                out[name] = i
        return out

    def build_current_product(
        self,
        record: dict[str, Any],
        *,
        spec_map: dict[str, Any] | None = None,
        spec_code_map: dict[str, list[Any]] | None = None,
        enable_code: bool = False,
    ) -> dict[str, Any]:
        """对齐 process70 目标结构，并挂上规格模板_list。"""
        fields = record.get("fields") or {}
        attr_map = self.load_attr_template(fields)
        attr_name = str(fields.get("属性模版名称") or "")
        if not attr_name or attr_name not in attr_map:
            # 有时名称在 list text
            if isinstance(fields.get("属性模版名称"), list):
                attr_name = str(get_text(fields.get("属性模版名称")) or "")
        if attr_name not in attr_map:
            raise FeishuLoadError(f"找不到属性模版: {attr_name!r}")

        target: dict[str, Any] = {
            "素材附件": fields.get("素材附件", []),
            "选择素材": fields.get("选择素材", []),
            "链接编号": fields.get("链接编号"),
            "销售渠道": _first_text(fields, "销售渠道"),
            "销售产品": _first_text(fields, "销售产品"),
            "渠道类目-可选": "".join(
                str(item.get("text") or "")
                for item in (fields.get("渠道类目-可选") or [])
                if isinstance(item, dict)
            )
            if isinstance(fields.get("渠道类目-可选"), list)
            else str(fields.get("渠道类目-可选") or ""),
            "渠道类目": _first_text(fields, "渠道类目"),
            "销售店铺": _first_text(fields, "销售店铺"),
            "运费模版": _first_text(fields, "运费模版"),
            "属性模版表": fields.get("属性模版表"),
            "属性模版名称": attr_name,
            "规格模版名称": _first_text(fields, "规格模版")
            or _first_text(fields, "规格模版名称"),
            "完整类目": _first_text(fields, "完整类目"),
            "品牌": fields.get("品牌"),
            "链接长标题": fields.get("链接长标题"),
            "产品短标题": fields.get("产品短标题"),
            "其他图片": fields.get("其他图片"),
            "上架状态": fields.get("上架状态"),
            "商品ID": str(fields.get("商品ID") or "").strip(),
            "上架属性": attr_map[attr_name],
            "记录id": record.get("id") or record.get("record_id"),
        }

        smap = spec_map if spec_map is not None else self.load_spec_map()
        cmap = spec_code_map if spec_code_map is not None else {}
        products = process_products(
            [target], smap, cmap, enable_code=enable_code
        )
        return products[0]

    def load_product_for_publish(
        self,
        record_id: str,
        *,
        spec_code_map: dict[str, list[Any]] | None = None,
        enable_code: bool = False,
    ) -> dict[str, Any]:
        record = self.get_product_record(record_id)
        return self.build_current_product(
            record,
            spec_code_map=spec_code_map,
            enable_code=enable_code,
        )

    def update_publish_status(
        self,
        record_id: str,
        *,
        status: str,
        product_id: str | None = None,
        product_link: str | None = None,
        remark: str = "",
        publish_time_ms: int | None = None,
    ) -> None:
        """回写上架状态（对齐 process69 / process71）。"""
        import time

        fields: dict[str, Any] = {"上架状态": status, "备注": remark or ""}
        if publish_time_ms is None and status == "已上架":
            publish_time_ms = int(time.time() * 1000)
        if publish_time_ms is not None:
            fields["上架时间"] = int(publish_time_ms)
        if product_id:
            fields["商品ID"] = str(product_id)
        if product_link:
            fields["商品链接"] = {"text": "商品链接", "link": product_link}
        try:
            self.client.update_record(
                self.app_token, self.product_table, record_id, fields
            )
        except FeishuApiError as exc:
            raise FeishuLoadError(f"回写飞书失败: {exc}") from exc
