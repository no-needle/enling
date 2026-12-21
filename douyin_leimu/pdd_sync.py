"""飞书渠道类目 → 拼多多类目属性抓取 → 建模板表 → 回填源链接。

复用现有拼多多实时接口：
- ``pdd.category_online.resolve_online``（cat1List / categories）
- ``pdd.attr.fetch_template``（template/mall）
- ``pdd.anti_content.ensure_anti_content`` 通过独立登录 Chrome 采集 anti-content

目标模板空间取自现有 20 条拼多多链接：``ItTIbpU0OacnpBs7w0acUtzbnlc``，
其基础关联表 ID 与抖音空间不同，因此本模块提供自己的字段计划，但建表/公式/
回填复用 ``douyin_leimu.feishu_sync`` 的幂等实现。

标准库与第三方用途：
- ``re``：清洗名称、比较源表旧路径与平台类目；
- ``json``：保存原始模板、报告与快照；
- ``time``：拼多多接口失败后的 anti 刷新节流；
- ``pathlib``：输出路径；
- ``typing``：标注；
- ``openpyxl``：生成拼多多本地 Excel 属性模板。
"""

from __future__ import annotations

# json：保存报告和原始模板响应。
import json

# os：设置 anti-content 采集 CDP 环境变量、解析默认账号。
import os

# re：清洗名称、归一旧类目名。
import re

# time：接口重试间隔。
import time

# Path：输出位置。
from pathlib import Path

# typing：类型标注。
from typing import Any, Callable

# openpyxl：生成可阅读的本地属性模板工作簿。
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

from common.envload import load_envs
from common.feishu import FeishuApiError
from common.runlog import get_logger

from pdd.anti_content import AntiContentMissing
from pdd.attribute_fields import PDD_ATTRIBUTE_METADATA_FIELDS
from pdd.attr import AttrError, fetch_template, iter_properties, template_tid, value_options
from pdd.category_online import CategoryResolveError, list_children, list_level1, resolve_online
from pdd.client import PddApiError, PddClient, PddRateLimited, PddSessionExpiredError
from pdd.goods_admin import list_commits, list_goods
from pdd.session.store import AccountStore

from .excel import _excel_text, _write_table, save_workbook_atomic
from .feishu_sync import (
    SOURCE_BASE_TOKEN,
    SOURCE_TABLE_ID,
    SOURCE_VIEW_ID,
    FeishuAdmin,
    SourceCategory,
    _atomic_write_json,
    _now_text,
    backfill_source_records,
    build_formula_expression,
    ensure_template_table,
    extract_missing_targets,
    formula_placeholder_field,
    plain_text,
    url_field_is_empty,
)
from .service import safe_filename


# 拼多多目标模板空间（从源表现有拼多多链接反查核对，20/20 指向同一空间）。
PDD_TARGET_BASE_TOKEN = "ItTIbpU0OacnpBs7w0acUtzbnlc"
PDD_TARGET_HOST = "https://waibabymother.feishu.cn"
PDD_PRODUCT_TABLE_ID = "tbldHlBahHbCAwCM"  # 销售产品
PDD_CHANNEL_TABLE_ID = "tbljETsDaMWB4izM"  # 销售渠道
PDD_CATEGORY_TABLE_ID = "tbluVkEIV3vTqkmm"  # 渠道类目
PDD_CHANNEL = "拼多多"

RESERVED_FIELDS = PDD_ATTRIBUTE_METADATA_FIELDS


class PddSyncError(Exception):
    """拼多多类目/属性抓取或模板映射失败。"""


def _norm_name(value: Any) -> str:
    """类目名称归一：去空白、全角空格、``_拼多多`` 后缀。"""
    text = str(value or "").replace("\u3000", " ").strip()
    text = re.sub(r"[_\-\s]*拼多多\s*$", "", text)
    return text.strip()


def _is_leaf(node: dict[str, Any]) -> bool:
    return node.get("leaf") in {1, True, "1"}


def _leaf_result_from_chain(chain: list[dict[str, Any]], *, source: str) -> dict[str, Any]:
    """把类目节点链组装成与 resolve_online 同形的结果。"""
    ids = [int(node["cat_id"]) for node in chain]
    names = [str(node["name"]) for node in chain]
    return {
        "cat_id": ids[-1],
        "cat_ids": [*ids, 0],
        "cats": [*names, None],
        "path": ">".join(names),
        "source": source,
    }


def _append_descendant(result: dict[str, Any], child: dict[str, Any]) -> dict[str, Any]:
    """把相邻同名的唯一叶子追加到路径（例如 其它婴童用品 父/子同名）。"""
    base_ids = [int(value) for value in (result.get("cat_ids") or [])[:-1]]
    base_cats = [str(value) for value in (result.get("cats") or [])[:-1]]
    child_id = int(child["cat_id"])
    child_name = str(child["name"])
    ids = [*base_ids, child_id]
    names = [*base_cats, child_name]
    return {
        "cat_id": child_id,
        "cat_ids": [*ids, 0],
        "cats": [*names, None],
        "path": ">".join(names),
        "source": str(result.get("source") or "resolve_online") + "+same_leaf",
    }


def _unique_leaf_fallback(client: PddClient, levels: list[str]) -> dict[str, Any]:
    """旧父类目名称失效时，在相同一级类目下按叶子名唯一匹配。

    宁可报错也不在多个同名叶子间猜测。用于源表历史数据（如旧的“宝宝洗浴护肤品”）。
    """
    if not levels:
        raise PddSyncError("类目路径为空")
    wanted_root = _norm_name(levels[0])
    root = next(
        (node for node in list_level1(client) if _norm_name(node.get("name")) == wanted_root),
        None,
    )
    if root is None:
        raise PddSyncError(f"拼多多一级类目不存在：{levels[0]}")
    target = _norm_name(levels[-1])
    matches: list[list[dict[str, Any]]] = []
    visited: set[int] = set()
    stack: list[list[dict[str, Any]]] = [[root]]
    while stack:
        chain = stack.pop()
        node = chain[-1]
        cid = int(node.get("cat_id") or 0)
        if not cid or cid in visited:
            continue
        visited.add(cid)
        if _is_leaf(node):
            if _norm_name(node.get("name")) == target:
                matches.append(chain)
            continue
        try:
            children = list_children(client, cid)
        except Exception as exc:  # noqa: BLE001 — 保留旧路径失败原因
            raise PddSyncError(f"遍历 {cid} 子类目失败：{type(exc).__name__}: {exc}") from exc
        for child in reversed(children):
            stack.append([*chain, child])
        if len(visited) > 5000:
            raise PddSyncError("类目树回退检索超过保护上限")
    if not matches:
        raise PddSyncError(f"旧路径无可匹配叶子名：{' > '.join(levels)}")
    if len(matches) > 1:
        paths = [" > ".join(str(node.get("name")) for node in chain) for chain in matches[:10]]
        raise PddSyncError(f"旧路径叶子名匹配到多个类目，停止自动选择：{paths}")
    return _leaf_result_from_chain(matches[0], source="unique_leaf_fallback")


def resolve_pdd_category(client: PddClient, levels: list[str] | tuple[str, ...]) -> dict[str, Any]:
    """解析中文路径；完整路径失败时按一级类目内唯一旧叶子名回退。"""
    parts = [str(level).strip() for level in levels if str(level).strip()]
    if not parts:
        raise PddSyncError("类目路径为空")
    try:
        result = resolve_online(client, full_path=">".join(parts))
    except CategoryResolveError as primary:
        try:
            return _unique_leaf_fallback(client, parts)
        except PddSyncError as fallback:
            raise PddSyncError(f"主路径解析失败：{primary}；旧路径回退：{fallback}") from fallback
    result["source"] = "resolve_online"
    return result


def _api_with_anti_refresh(
    client: PddClient,
    cdp_url: str,
    func: Callable[[], Any],
) -> Any:
    """在 anti-content 被消耗/过期时刷新一次，再重试当前只读请求。"""
    try:
        return func()
    except PddRateLimited as exc:
        client.ensure_anti(cdp_url, force=True)
        time.sleep(0.5)
        return func()
    except PddApiError as exc:
        code = str(getattr(exc, "code", "") or "")
        message = str(exc)
        if code == "48143" or "非法请求" in message:
            client.ensure_anti(cdp_url, force=True)
            time.sleep(0.5)
            return func()
        raise


def fetch_pdd_category_template(
    client: PddClient,
    *,
    category: dict[str, Any],
    context: dict[str, Any],
    cdp_url: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """拉取并校验指定类目模板；若路径停在同名父节点，自动下钻唯一同名叶子。

    返回 ``(template, final_category)``，其中 final_category 可能比入参多下钻一级。
    """
    current = dict(category)
    for _ in range(3):
        cat_id = int(current.get("cat_id") or 0)
        template = _api_with_anti_refresh(
            client,
            cdp_url,
            lambda cat_id=cat_id: fetch_template(
                client,
                cat_id=cat_id,
                goods_commit_id=context["goods_commit_id"],
                goods_id=context["goods_id"],
            ),
        )
        if template and template.get("modules"):
            return validate_pdd_template(template, cat_id), current
        children = list_children(client, cat_id)
        current_name = _norm_name((current.get("cats") or [None, None])[-2])
        same_leaf = [
            child
            for child in children
            if _is_leaf(child) and _norm_name(child.get("name")) == current_name
        ]
        if len(same_leaf) == 1:
            current = _append_descendant(current, same_leaf[0])
            continue
        sample = [str(child.get("name")) for child in children[:20]]
        raise PddSyncError(
            f"类目 {cat_id} 模板为空或仍是非叶子节点；子类目：{sample}"
        )
    raise PddSyncError(f"类目 {category.get('cat_id')} 同名下钻超过上限")


def validate_pdd_template(template: dict[str, Any], expected_cat_id: int | str) -> dict[str, Any]:
    """校验属性模板 id、类目归属和非空模块结构。"""
    if not isinstance(template, dict) or not template.get("id"):
        raise PddSyncError("拼多多属性模板缺少 id")
    cat_ids = [str(value) for value in (template.get("cat_ids") or [])]
    if not cat_ids:
        raise PddSyncError("属性模板缺少 cat_ids，不能核验类目归属")
    if str(expected_cat_id) not in cat_ids:
        raise PddSyncError(
            f"属性模板返回类目 {cat_ids} 与目标类目 {expected_cat_id} 不一致"
        )
    modules = template.get("modules")
    if not isinstance(modules, list) or not modules:
        raise PddSyncError("拼多多属性模板 modules 为空")
    if not any(True for _ in iter_properties(template)):
        raise PddSyncError("拼多多属性模板没有属性项")
    return template


def _yes_no(value: Any) -> str:
    return "是" if value is True or str(value).lower() in {"1", "true"} else "否"


def _options_names(prop: dict[str, Any]) -> list[str]:
    """取 PDD values.content 的选项文本并去重（飞书选项名唯一）。"""
    names: list[str] = []
    for option in value_options(prop):
        name = str(
            option.get("value")
            or option.get("label")
            or option.get("name")
            or ""
        ).strip()
        if name and name not in names:
            names.append(name)
    return names


def pdd_property_rows(template: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """返回 ``(属性行, 原始属性定义列表)``，保留 PDD 模板 pid/control_type 信息。"""
    rows: list[dict[str, Any]] = []
    raw_props: list[dict[str, Any]] = []
    for module_id, prop in iter_properties(template):
        label = str(prop.get("name_alias") or prop.get("name") or "").strip()
        if not label:
            continue
        control_type_raw = prop.get("control_type")
        value_type_raw = prop.get("value_type")
        try:
            control_type = int(control_type_raw or 0)
        except (TypeError, ValueError):
            control_type = 0
        try:
            value_type = int(value_type_raw or 0)
        except (TypeError, ValueError):
            value_type = 0
        try:
            precision = int(prop.get("value_precision") or 0)
        except (TypeError, ValueError):
            precision = 0
        options = _options_names(prop)
        raw_props.append(
            {
                "module_id": module_id,
                "property": prop,
                "label": label,
                "control_type": control_type,
                "value_type": value_type,
                "options": options,
            }
        )
        rows.append(
            {
                "序号": len(rows) + 1,
                "属性ID": str(prop.get("id") or ""),
                "模块ID": str(module_id),
                "属性名称": label,
                "是否必填": _yes_no(prop.get("required")),
                "控制类型": str(control_type),
                "值类型": str(value_type),
                "单位": str(prop.get("value_unit") or ""),
                "最大选择数": str(prop.get("choose_max_num") or ""),
                "值精度": str(precision),
                "可选值（名称）": "；".join(options),
                "完整定义（JSON）": json.dumps(prop, ensure_ascii=False, separators=(",", ":")),
                "_control_type": control_type,
                "_value_type": value_type,
                "_precision": precision,
                "_options": options,
            }
        )
    return rows, raw_props


def build_pdd_attribute_fields(template: dict[str, Any]) -> list[dict[str, Any]]:
    """按现有拼多多模板表口径映射拼多多属性到飞书字段。

    - control_type=1 → 单选；2 → 多选；选项取 values.content；
    - control_type=0 且 value_type=1 → 数字（如容量）；
    - 成分表 control_type=18、日期 control_type=5 及其他 → 多行文本；
    - 必填字段名前加 ``*``。
    """
    rows, _ = pdd_property_rows(template)
    fields: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        label = str(row["属性名称"]).strip()
        field_name = ("*" if row["是否必填"] == "是" else "") + label
        if field_name in RESERVED_FIELDS:
            raise ValueError(f"类目属性字段与系统字段冲突：{field_name}")
        if field_name in seen:
            raise ValueError(f"类目属性字段重名：{field_name}")
        seen.add(field_name)
        control_type = row["_control_type"]
        options = row["_options"]
        if control_type in {1, 2} and options:
            typ = 3 if control_type == 1 else 4
            fields.append(
                {
                    "field_name": field_name,
                    "type": typ,
                    "ui_type": "SingleSelect" if typ == 3 else "MultiSelect",
                    "property": {"options": [{"name": name} for name in options]},
                }
            )
        elif control_type == 0 and row["_value_type"] == 1:
            # 拼多多可能把无限精度编码成 value_precision=255；不能按该值生成飞书
            # formatter（字段属性会被判非法）。沿用现有拼多多模板表的数字显示格式 "0"。
            formatter = "0"
            fields.append(
                {
                    "field_name": field_name,
                    "type": 2,
                    "ui_type": "Number",
                    "property": {"formatter": formatter},
                }
            )
        else:
            fields.append({"field_name": field_name, "type": 1, "ui_type": "Text"})
    return fields


def pdd_base_link_fields() -> list[dict[str, Any]]:
    """拼多多模板空间自己的三个关联表 + 自动编号。"""
    return [
        {
            "field_name": "产品简称__",
            "type": 18,
            "ui_type": "SingleLink",
            "property": {"multiple": False, "table_id": PDD_PRODUCT_TABLE_ID},
        },
        {
            "field_name": "销售渠道",
            "type": 18,
            "ui_type": "SingleLink",
            "property": {"multiple": False, "table_id": PDD_CHANNEL_TABLE_ID},
        },
        {
            "field_name": "渠道类目",
            "type": 18,
            "ui_type": "SingleLink",
            "property": {"multiple": False, "table_id": PDD_CATEGORY_TABLE_ID},
        },
        {
            "field_name": "自动编号",
            "type": 1005,
            "ui_type": "AutoNumber",
            "property": {
                "auto_serial": {
                    "type": "custom",
                    "options": [
                        {"type": "created_time", "value": "yyyyMMdd"},
                        {"type": "system_number", "value": "2"},
                    ],
                }
            },
        },
    ]


def build_pdd_table_plan(table_name: str, template: dict[str, Any]) -> dict[str, Any]:
    """构造拼多多新建表计划（同形于 ensure_template_table 输入）。"""
    attributes = build_pdd_attribute_fields(template)
    base = pdd_base_link_fields()
    names = [field["field_name"] for field in base + attributes]
    if len(names) != len(set(names)):
        raise ValueError("拼多多最终字段名存在重复")
    return {
        "name": table_name,
        "initial_fields": [formula_placeholder_field(), *base, *attributes],
        "base_fields": base,
        "attribute_fields": attributes,
        "formula_field_name": "属性模版名称",
    }


def _pdd_clean_table_segment(value: str) -> str:
    """拼多多现有表名习惯：去空白、删斜杠，不做下划线替换。"""
    text = re.sub(r"[\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]", "", str(value or ""))
    text = re.sub(r"\s+", "", text)
    text = text.replace("/", "").replace("／", "").replace("\\", "")
    text = re.sub(r"[?*:\[\]]", "", text)
    return text.strip("_ .")


def build_pdd_table_name(
    category_name: str,
    levels: list[str] | tuple[str, ...],
    resolved: dict[str, Any],
) -> str:
    """生成 ``<渠道类目去斜杠>_拼多多``；异常源类目名时使用平台叶子名。"""
    source_name = _pdd_clean_table_segment(category_name)
    last_level = _pdd_clean_table_segment(levels[-1] if levels else "")
    path_groups = str(resolved.get("path") or "").split(">")
    leaf_name = _pdd_clean_table_segment(path_groups[-1] if path_groups else "")
    base = source_name if source_name and source_name == last_level else (leaf_name or last_level or source_name)
    if not base:
        raise PddSyncError("拼多多类目名称为空，无法生成数据表名称")
    max_base = max(1, 100 - len("_拼多多"))
    return f"{base[:max_base].rstrip('_')}_拼多多"


def _pdd_fetch_context(
    client: PddClient,
    *,
    goods_id: int | None = None,
    goods_commit_id: int | str | None = None,
) -> dict[str, Any]:
    """取得只读模板请求上下文；优先在售商品详情，其次现有草稿，不新建空壳。"""
    if goods_id and goods_commit_id:
        return {"goods_id": int(goods_id), "goods_commit_id": str(goods_commit_id), "source": "explicit"}

    # 草稿箱里已有记录可直接用，不需要 anti。
    try:
        commits = list_commits(client, length=5)
    except Exception:
        commits = []
    for commit in commits:
        if commit.goods_id and commit.goods_commit_id:
            return {
                "goods_id": int(commit.goods_id),
                "goods_commit_id": str(commit.goods_commit_id),
                "source": "existing_commit",
            }

    try:
        page = list_goods(client, page=1, size=4, is_onsale=1, sold_out=None)
    except Exception as exc:  # noqa: BLE001
        raise PddSyncError(f"读取店铺商品上下文失败：{type(exc).__name__}: {exc}") from exc
    for item in page.items:
        if not item.goods_id:
            continue
        try:
            detail = client.api_post(
                "/glide/v2/mms/query/commit/on_shop/detail",
                json_body={"goods_id": int(item.goods_id)},
            )
        except PddApiError:
            continue
        commit_id = (detail.get("result") or {}).get("goods_commit_id") if isinstance(detail, dict) else None
        if commit_id:
            return {
                "goods_id": int(item.goods_id),
                "goods_commit_id": str(commit_id),
                "source": "on_sale_goods",
                "category_id": int(item.cat_id or 0),
            }
    raise PddSyncError("未找到可用于 template/mall 的在售商品或草稿上下文")


def _pdd_load_client(
    *,
    account: str | None,
    session_path: str | Path | None,
    cdp_url: str,
) -> PddClient:
    """加载指定账号会话；不通过新建商品来换取上下文。"""
    alias = (account or "").strip()
    if not alias and not session_path:
        alias = (
            (os.getenv("PDD_ACCOUNT") or "").strip()
            or AccountStore().default_alias()
        )
    client = PddClient(account=alias or None, session_path=session_path if not alias else None)
    client.load_session(session_path if session_path and not alias else None)
    client.ensure_anti(cdp_url)
    return client


def build_pdd_workbook(
    resolved: dict[str, Any],
    template: dict[str, Any],
    *,
    fetched_at: str,
    context: dict[str, Any],
    raw_path: str,
) -> Workbook:
    """生成拼多多本地 Excel 模板，字段口径与飞书目标表一致。"""
    rows, _ = pdd_property_rows(template)
    visible_columns = [
        "序号", "属性ID", "模块ID", "属性名称", "是否必填", "控制类型", "值类型",
        "单位", "最大选择数", "值精度", "可选值（名称）", "完整定义（JSON）",
    ]
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "属性模板"
    _write_table(sheet, visible_columns, rows, required_column="是否必填")
    sheet.column_dimensions["A"].width = 10
    sheet.column_dimensions["D"].width = 24
    sheet.column_dimensions["K"].width = 55
    sheet.column_dimensions["L"].width = 65

    info = workbook.create_sheet("类目信息")
    info_rows = [
        ("类目路径", str(resolved.get("path") or "")),
        ("拼多多类目ID", str(resolved.get("cat_id") or "")),
        ("属性模板ID", str(template_tid(template) or "")),
        ("采集时间", fetched_at),
        ("属性数量", str(len(rows))),
        ("模板上下文商品ID", str(context.get("goods_id") or "")),
        ("模板上下文提交单ID", str(context.get("goods_commit_id") or "")),
        ("原始模板JSON", raw_path),
        ("说明", "依据拼多多 template/mall 实时返回生成；仅作属性模板，不提交商品。"),
    ]
    info.append(["项目", "内容"])
    for cell in info[1]:
        cell.fill = PatternFill("solid", fgColor="1F4E78")
        cell.font = Font(color="FFFFFF", bold=True)
        cell.alignment = Alignment(horizontal="center")
    for key, value in info_rows:
        info.append([_excel_text(key), _excel_text(value)])
    info.column_dimensions["A"].width = 24
    info.column_dimensions["B"].width = 90
    for row in info.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)
            cell.border = Border(
                left=Side(style="thin", color="D9E2F3"),
                right=Side(style="thin", color="D9E2F3"),
                top=Side(style="thin", color="D9E2F3"),
                bottom=Side(style="thin", color="D9E2F3"),
            )
    info.sheet_view.showGridLines = False
    workbook.properties.creator = "waai_automation/douyin_leimu"
    workbook.properties.title = f"拼多多类目属性模板 {resolved.get('path') or ''}"
    return workbook


def _pdd_template_dir(output: Path) -> tuple[Path, Path]:
    raw_dir = output / "data" / "pdd_schemas"
    excel_dir = output / "pdd_templates"
    raw_dir.mkdir(parents=True, exist_ok=True)
    excel_dir.mkdir(parents=True, exist_ok=True)
    return raw_dir, excel_dir


def _load_cached_pdd_template(raw_dir: Path, cat_id: int | str) -> dict[str, Any] | None:
    path = raw_dir / f"{cat_id}.json"
    if not path.is_file():
        return None
    try:
        template = json.loads(path.read_text(encoding="utf-8"))
        return validate_pdd_template(template, cat_id)
    except Exception:
        return None


def run_pdd_sync(
    *,
    output_dir: str | Path,
    account: str | None = None,
    session_path: str | Path | None = None,
    cdp_url: str = "http://127.0.0.1:9223",
    refresh: bool = False,
    limit: int | None = None,
    goods_id: int | None = None,
    goods_commit_id: int | str | None = None,
    crawl_only: bool = False,
) -> dict[str, Any]:
    """拼多多端到端同步入口，流程与抖音一致但使用拼多多目标模板空间。

    ``crawl_only=True`` 只抓取并生成本地 JSON/Excel，不改目标飞书表，也不回填链接；
    用于拼多多模板空间编辑权限尚未开通时的验证和预取。
    """
    load_envs("pdd", "douyin_leimu")
    # PddClient 内部刷新 anti 时读 PDD_CHROME_CDP，必须与显式传入端口一致。
    if cdp_url:
        os.environ["PDD_CHROME_CDP"] = str(cdp_url)
    output = Path(output_dir).resolve()
    output.mkdir(parents=True, exist_ok=True)
    raw_dir, excel_dir = _pdd_template_dir(output)
    logger = get_logger("douyin_leimu.pdd")

    admin = FeishuAdmin()
    source_records = admin.list_records(SOURCE_BASE_TOKEN, SOURCE_TABLE_ID)
    targets = extract_missing_targets(source_records, channel=PDD_CHANNEL)
    total_missing = len(targets)
    if limit is not None:
        if limit <= 0:
            raise ValueError("--pdd-limit 需为正整数")
        targets = targets[:limit]

    _atomic_write_json(
        output / "data" / "pdd_source_snapshot.json",
        {
            "generated_at": _now_text(),
            "channel": PDD_CHANNEL,
            "source_base": SOURCE_BASE_TOKEN,
            "source_table": SOURCE_TABLE_ID,
            "source_view": SOURCE_VIEW_ID,
            "target_base": PDD_TARGET_BASE_TOKEN,
            "targets": [
                {
                    "record_id": t.record_id,
                    "渠道类目编号": t.code,
                    "渠道类目": t.channel_category,
                    "levels": list(t.levels),
                }
                for t in targets
            ],
        },
    )
    report: dict[str, Any] = {
        "generated_at": _now_text(),
        "channel": PDD_CHANNEL,
        "source_base": SOURCE_BASE_TOKEN,
        "source_table": SOURCE_TABLE_ID,
        "source_view": SOURCE_VIEW_ID,
        "target_base": PDD_TARGET_BASE_TOKEN,
        "total_missing": total_missing,
        "selected": len(targets),
        "categories": [],
        "summary": {
            "success": 0, "failed": 0, "fetched": 0,
            "tables_created": 0, "tables_reused": 0, "links_updated": 0,
        },
    }
    report_path = output / "reports" / "pdd_feishu_sync_report.json"
    if not targets:
        report["generated_at"] = _now_text()
        _atomic_write_json(report_path, report)
        return report

    groups: dict[tuple[str, ...], list[SourceCategory]] = {}
    for target in targets:
        groups.setdefault(target.levels, []).append(target)

    try:
        client = _pdd_load_client(account=account, session_path=session_path, cdp_url=cdp_url)
    except (PddSessionExpiredError, PddApiError, AntiContentMissing) as exc:
        raise PddSyncError(f"拼多多会话或 anti-content 初始化失败：{type(exc).__name__}: {exc}") from exc

    # 缓存全部命中时仍需要上下文吗？不需要，延迟到第一个未命中模板时再取。
    context: dict[str, Any] | None = (
        {"goods_id": int(goods_id), "goods_commit_id": str(goods_commit_id), "source": "explicit"}
        if goods_id and goods_commit_id
        else None
    )

    prepared: list[dict[str, Any]] = []
    for index, (levels, records) in enumerate(groups.items(), start=1):
        row: dict[str, Any] = {
            "序号": index,
            "渠道类目编号": [r.code for r in records],
            "源记录ID": [r.record_id for r in records],
            "输入类目": list(levels),
            "状态": "失败",
            "错误": "",
            "表名": "",
            "表ID": "",
            "表链接": "",
            "表操作": "",
            "补建字段": [],
            "回填记录": [],
        }
        try:
            resolved = resolve_pdd_category(client, list(levels))
            cat_id = int(resolved["cat_id"])
            raw_path = raw_dir / f"{cat_id}.json"
            template = None if refresh else _load_cached_pdd_template(raw_dir, cat_id)
            cached = template is not None
            if template is None:
                if context is None:
                    context = _pdd_fetch_context(
                        client,
                        goods_id=goods_id,
                        goods_commit_id=goods_commit_id,
                    )
                template, resolved = fetch_pdd_category_template(
                    client,
                    category=resolved,
                    context=context,
                    cdp_url=cdp_url,
                )
                # fetch 可能自动下钻同名叶，以返回的最终类目路径/ID 落盘。
                cat_id = int(resolved.get("cat_id") or cat_id)
                raw_path = raw_dir / f"{cat_id}.json"
                _atomic_write_json(raw_path, template)
                fetched_at = _now_text()
            else:
                fetched_at = _now_text()
            if not raw_path.is_file():
                _atomic_write_json(raw_path, template)
            excel_path = excel_dir / f"{safe_filename(str(resolved.get('path') or cat_id), limit=80)}__{cat_id}.xlsx"
            if not (cached and excel_path.is_file()):
                if context is None:
                    context = _pdd_fetch_context(
                        client,
                        goods_id=goods_id,
                        goods_commit_id=goods_commit_id,
                    )
                workbook = build_pdd_workbook(
                    resolved,
                    template,
                    fetched_at=fetched_at,
                    context=context or {},
                    raw_path=str(raw_path),
                )
                save_workbook_atomic(workbook, excel_path)
            pilot = records[0]
            table_name = build_pdd_table_name(pilot.channel_category, pilot.levels, resolved)
            plan = build_pdd_table_plan(table_name, template)
            row.update(
                {
                    "状态": "待建表",
                    "叶子类目ID": str(resolved.get("cat_id") or ""),
                    "标准路径": str(resolved.get("path") or ""),
                    "属性模板ID": str(template_tid(template) or ""),
                    "属性模板文件": str(excel_path),
                    "原始模板文件": str(raw_path),
                    "表名": table_name,
                    "_plan": plan,
                    "_resolved": resolved,
                    "_template": template,
                    "_records": records,
                    "_cache_hit": cached,
                }
            )
            prepared.append(row)
            logger.info("步骤:拼多多属性已就绪 category=%s cat=%s", resolved.get("path"), cat_id)
        except Exception as exc:  # noqa: BLE001
            row["错误"] = f"{type(exc).__name__}: {exc}"
            report["categories"].append(row)
            report["summary"]["failed"] += 1
            logger.error("步骤:拼多多属性失败 category=%s error=%s", " > ".join(levels), row["错误"])

    if crawl_only:
        for row in prepared:
            row["状态"] = "已抓取"
            report["categories"].append(row)
        report["summary"]["fetched"] = len(prepared)
        report["categories"] = [
            {key: value for key, value in row.items() if not str(key).startswith("_")}
            for row in report["categories"]
        ]
        report["generated_at"] = _now_text()
        _atomic_write_json(report_path, report)
        return report

    existing_list = admin.list_tables(PDD_TARGET_BASE_TOKEN)
    existing_by_name = {
        str(table.get("name") or ""): table
        for table in existing_list
        if table.get("name") and table.get("table_id")
    }
    for row in prepared:
        try:
            table_result = ensure_template_table(
                admin,
                plan=row["_plan"],
                existing_tables=existing_by_name,
                target_base_token=PDD_TARGET_BASE_TOKEN,
                target_host=PDD_TARGET_HOST,
            )
            row.update(
                {
                    "表ID": table_result["table_id"],
                    "表链接": table_result["table_url"],
                    "表操作": table_result["action"],
                    "补建字段": table_result["fields_added"],
                    "字段数": table_result["field_count"],
                }
            )
            backfill = backfill_source_records(
                admin,
                records=row["_records"],
                table_id=table_result["table_id"],
                table_name=row["表名"],
                table_url=table_result["table_url"],
                channel=PDD_CHANNEL,
            )
            row["回填记录"] = backfill
            row["状态"] = "成功"
            report["summary"]["success"] += 1
            report["summary"]["tables_created" if table_result["action"] == "created" else "tables_reused"] += 1
            report["summary"]["links_updated"] += sum(1 for x in backfill if x.get("action") == "updated")
            logger.info(
                "步骤:拼多多同步成功 category=%s table=%s(%s) action=%s",
                row.get("标准路径"),
                row.get("表名"),
                row.get("表ID"),
                table_result["action"],
            )
        except Exception as exc:  # noqa: BLE001
            row["错误"] = f"{type(exc).__name__}: {exc}"
            row["状态"] = "失败"
            report["summary"]["failed"] += 1
            logger.error("步骤:拼多多飞书写入失败 category=%s error=%s", row.get("标准路径"), row["错误"])
        report["categories"].append(row)

    final_categories = []
    for row in report["categories"]:
        final_categories.append({k: v for k, v in row.items() if not str(k).startswith("_")})
    report["categories"] = final_categories
    report["generated_at"] = _now_text()
    _atomic_write_json(report_path, report)
    return report
