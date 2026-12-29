"""把类目属性定义写成 Excel 模板和批量汇总表。

输出分三层：
1. 单类目工作簿：“填写模板”（一行一个属性）+“选项明细”（深层枚举展开）+
   “类目信息”（叶子 ID、完整路径、抓取时间和接口来源）；
2. 批量汇总：“类目汇总”+“属性汇总”+“失败记录”，便于筛选、复核和失败重试；
3. 原始 ``getSchema`` JSON 由业务层另存，Excel 的“完整定义”列也保留每个属性原对象。

标准库与第三方用途：
- ``json``：摘要中的限制信息或嵌套对象转成文本；
- ``os``：原子替换工作簿临时文件；
- ``typing``：类型标注；
- ``openpyxl``：创建并保存可筛选、冻结表头、设置列宽和颜色的 XLSX 文件。
"""

from __future__ import annotations

# json：嵌套平台字段转成 Excel 文本。
import json

# os：把同目录临时文件原子替换成目标工作簿。
import os

# typing：类型标注。
from typing import Any, Iterable

# openpyxl：不依赖 Excel 程序即可生成、格式化和重新读取 XLSX。
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from .schema import OPTION_COLUMNS, PROPERTY_COLUMNS, parse_property_definitions


# Excel 单元格上限为 32767 个字符；平台长枚举或原始 JSON 超长时截断显示并保留原始文件。
EXCEL_CELL_LIMIT = 32_000


def _excel_text(value: Any) -> Any:
    """保留数字/布尔类型，清理非法控制字符并限制文本在 Excel 单元格上限内。"""
    # 注意：ID 在业务解析阶段已转成字符串，避免长整数被 Excel 按数值精度截断。
    if value is None:
        return ""
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, (int, float)):
        return value
    text = str(value)
    # Excel 不接受部分 C0 控制字符；保留换行、制表符和回车，方便原始 JSON 阅读。
    cleaned = "".join(ch for ch in text if ch in "\t\n\r" or ord(ch) >= 32)
    if len(cleaned) > EXCEL_CELL_LIMIT:
        return cleaned[: EXCEL_CELL_LIMIT - 20] + "…（内容已截断，见原始JSON）"
    return cleaned


def _dependency_text(row: dict[str, Any]) -> str:
    """取内部辅助字段，不写入用户可见列。"""
    return str(row.get("_limits") or "")


def _write_table(
    worksheet: Any,
    headers: list[str],
    rows: Iterable[dict[str, Any]],
    *,
    widths: dict[str, float] | None = None,
    required_column: str | None = None,
) -> None:
    """写一张带冻结表头、自动筛选和统一边框的明细表。"""
    header_fill = PatternFill("solid", fgColor="1F4E78")
    header_font = Font(color="FFFFFF", bold=True)
    required_fill = PatternFill("solid", fgColor="FFF2CC")
    thin = Side(style="thin", color="D9E2F3")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    wrap = Alignment(vertical="top", wrap_text=True)
    center = Alignment(horizontal="center", vertical="center", wrap_text=True)

    worksheet.append([_excel_text(header) for header in headers])
    for cell in worksheet[1]:
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = center
        cell.border = border
    worksheet.row_dimensions[1].height = 28

    for row in rows:
        worksheet.append([_excel_text(row.get(header, "")) for header in headers])
        row_index = worksheet.max_row
        is_required = required_column and str(row.get(required_column, "")) == "是"
        for cell in worksheet[row_index]:
            cell.alignment = wrap
            cell.border = border
            if is_required:
                cell.fill = required_fill

    worksheet.freeze_panes = "A2"
    worksheet.auto_filter.ref = worksheet.dimensions
    worksheet.sheet_view.showGridLines = False

    default_widths = {
        "完整定义（JSON）": 60,
        "原始选项（JSON）": 55,
        "可选值（名称）": 48,
        "属性说明": 32,
        "平台提示": 28,
        "平台状态": 14,
        "规则（平台原字段）": 36,
        "属性分组": 18,
        "选项来源": 30,
        "平台预填值": 28,
        "属性名称": 22,
        "父级选项路径": 32,
        "输入类目": 32,
        "标准路径": 36,
        "错误": 45,
        "属性模板文件": 46,
        "原始Schema文件": 42,
    }
    merged_widths = {**default_widths, **(widths or {})}
    for index, header in enumerate(headers, start=1):
        letter = get_column_letter(index)
        worksheet.column_dimensions[letter].width = merged_widths.get(header, 17)
    # 长文本列设置适度行高；具体高度仍可让 Excel 自动调整。
    for row_index in range(2, min(worksheet.max_row, 400) + 1):
        worksheet.row_dimensions[row_index].height = 45


def _category_info_rows(
    category: dict[str, Any],
    *,
    fetched_at: str,
    request_context: dict[str, Any],
    property_count: int,
    required_count: int,
    option_count: int,
    raw_schema_path: str,
) -> list[tuple[str, Any]]:
    """整理类目信息页键值；不包含 Cookie 或任何请求签名。"""
    path_nodes = category.get("path") if isinstance(category.get("path"), list) else []
    rows: list[tuple[str, Any]] = [
        ("输入类目", category.get("input_text") or ""),
        ("标准路径", category.get("full_path") or ""),
        ("叶子类目ID", str(category.get("category_leaf_id") or category.get("category_id") or "")),
        ("解析来源", category.get("source") or ""),
        ("抓取时间", fetched_at),
        ("属性总数", property_count),
        ("必填属性数", required_count),
        ("选项明细数", option_count),
        ("原始Schema文件", raw_schema_path),
        ("接口", "POST /product/tproduct/getSchema"),
        ("签名方式", "复用 doudian 发布页同步 XHR，由页面 SDK 当次现签"),
        ("请求标题", request_context.get("title") or ""),
        ("请求图片", json.dumps(request_context.get("pic_urls") or [], ensure_ascii=False)),
        ("生成说明", "依据 getSchema 返回的 category_properties 生成，不提交商品；平台属性会随店铺、资质和接口版本变化，上架前请重新拉取核对。"),
    ]
    for node in path_nodes:
        if not isinstance(node, dict):
            continue
        level = node.get("level") or ""
        rows.append((f"第{level}级类目ID", str(node.get("id") or "")))
        rows.append((f"第{level}级类目名", node.get("name") or ""))
    return rows


def build_category_workbook(
    category: dict[str, Any],
    schema_body: dict[str, Any],
    *,
    fetched_at: str,
    request_context: dict[str, Any] | None = None,
    raw_schema_path: str = "",
) -> Workbook:
    """构造单类目属性模板工作簿（尚未保存）。"""
    property_rows, option_rows = parse_property_definitions(schema_body)
    required_count = sum(1 for row in property_rows if row.get("是否必填") == "是")

    workbook = Workbook()
    template = workbook.active
    template.title = "填写模板"
    # 用户可见的模板列不包含内部辅助字段；完整平台定义放在最后一列。
    visible_columns = [col for col in PROPERTY_COLUMNS if col != "填写值"]
    visible_columns.insert(visible_columns.index("完整定义（JSON）"), "填写值")
    _write_table(
        template,
        visible_columns,
        property_rows,
        widths={"填写值": 26, "平台类型": 16, "控件类型": 16},
        required_column="是否必填",
    )
    # 在模板表之后追加限制信息列：避免限制 JSON 挤占“完整定义”列，同时保留平台原字段。
    limit_header_index = len(visible_columns) + 1
    limit_cell = template.cell(row=1, column=limit_header_index, value="限制信息（平台原字段）")
    limit_cell.fill = PatternFill("solid", fgColor="1F4E78")
    limit_cell.font = Font(color="FFFFFF", bold=True)
    limit_cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    limit_cell.border = Border(bottom=Side(style="thin", color="D9E2F3"))
    for row_index, row in enumerate(property_rows, start=2):
        cell = template.cell(
            row=row_index,
            column=limit_header_index,
            value=_excel_text(_dependency_text(row)),
        )
        cell.alignment = Alignment(vertical="top", wrap_text=True)
    template.column_dimensions[get_column_letter(limit_header_index)].width = 28
    template.auto_filter.ref = template.dimensions

    options = workbook.create_sheet("选项明细")
    _write_table(options, OPTION_COLUMNS, option_rows)

    info = workbook.create_sheet("类目信息")
    info.append(["项目", "内容"])
    for cell in info[1]:
        cell.fill = PatternFill("solid", fgColor="1F4E78")
        cell.font = Font(color="FFFFFF", bold=True)
        cell.alignment = Alignment(horizontal="center")
    for key, value in _category_info_rows(
        category,
        fetched_at=fetched_at,
        request_context=request_context or {},
        property_count=len(property_rows),
        required_count=required_count,
        option_count=len(option_rows),
        raw_schema_path=raw_schema_path,
    ):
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
    info.freeze_panes = "A2"
    info.sheet_view.showGridLines = False
    workbook.properties.creator = "waai_automation/doudian/leimu"
    workbook.properties.title = f"抖音类目属性模板 {category.get('full_path') or ''}"
    return workbook


def build_summary_workbook(
    category_rows: list[dict[str, Any]],
    property_rows: list[dict[str, Any]],
    *,
    generated_at: str,
) -> Workbook:
    """构造批量汇总：成功/失败/缓存结果与跨类目属性大表。"""
    workbook = Workbook()
    summary = workbook.active
    summary.title = "类目汇总"
    category_columns = [
        "序号",
        "输入类目",
        "标准路径",
        "叶子类目ID",
        "状态",
        "属性数",
        "必填属性数",
        "属性模板文件",
        "原始Schema文件",
        "抓取时间",
        "错误",
    ]
    _write_table(summary, category_columns, category_rows)

    properties = workbook.create_sheet("属性汇总")
    property_columns = [
        "标准路径",
        "叶子类目ID",
        "属性ID",
        "属性名称",
        "属性分组",
        "是否必填",
        "平台类型",
        "控件类型",
        "是否多选",
        "可自定义",
        "最大数量",
        "最大长度",
        "平台预填值",
        "可选值（名称）",
        "属性说明",
        "平台提示",
        "平台状态",
        "规则（平台原字段）",
        "限制信息（平台原字段）",
        "属性模板文件",
    ]
    _write_table(properties, property_columns, property_rows, required_column="是否必填")

    failures = workbook.create_sheet("失败记录")
    failed_rows = [row for row in category_rows if row.get("状态") != "成功" and row.get("状态") != "复用缓存"]
    failure_columns = ["序号", "输入类目", "标准路径", "叶子类目ID", "状态", "错误"]
    _write_table(failures, failure_columns, failed_rows)

    notes = workbook.create_sheet("使用说明")
    for row in (
        ["项目", "内容"],
        ["生成时间", generated_at],
        ["覆盖范围", "本次运行请求的类目；成功、失败与复用缓存均列在“类目汇总”。"],
        ["填写模板", "每个成功类目各有一个 XLSX，包含属性模板、选项明细和类目信息。"],
        ["属性口径", "属性来自抖店 getSchema 实时响应；不同店铺、资质、标题或主图可能返回不同预填值或选项。"],
        ["模板用途", "用于阅读和准备属性值；本工具只读取属性定义，不执行商品提交。"],
    ):
        notes.append([_excel_text(item) for item in row])
    notes.column_dimensions["A"].width = 20
    notes.column_dimensions["B"].width = 100
    for cell in notes[1]:
        cell.fill = PatternFill("solid", fgColor="1F4E78")
        cell.font = Font(color="FFFFFF", bold=True)
    for row in notes.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)
    notes.sheet_view.showGridLines = False
    workbook.properties.creator = "waai_automation/doudian/leimu"
    workbook.properties.title = "抖音类目属性模板汇总"
    return workbook


def save_workbook_atomic(workbook: Workbook, target: Any) -> None:
    """先写同目录临时文件，成功后再替换目标，避免中断留下损坏的 XLSX。"""
    from pathlib import Path

    path = Path(target)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    try:
        workbook.save(temporary)
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            try:
                temporary.unlink()
            except OSError:
                pass
