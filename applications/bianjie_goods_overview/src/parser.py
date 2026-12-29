# -*- coding: utf-8 -*-
"""官方商品总览 XLSX 解析与业务键生成。

设计要点
--------
1. 只读官方导出的第一张工作表，使用 read_only + data_only 控制内存并读缓存值。
2. 前两行是合并表头：openpyxl 会把合并单元格的值填充到每个子单元格，
   因此按列取“父指标/子指标”，两行相同则只保留一个名称。
3. 每个明细对象保存全部 488 个字段；列字母前缀避免两个“商品id”互相覆盖。
4. 业务键用 [渠道, 店铺名称, 商品ID]；商品ID即使同一件商品跨店也按店铺隔离。
5. 导出前已知接口 total，解析后必须与 XLSX 实际数据行数一致，否则整批不落库。
"""

# io：允许测试或调用方直接传入下载得到的 bytes，无需先写本地临时文件。
from io import BytesIO
# math：拒绝 NaN/Infinity，保证写库 JSON 与 JSON Schema 的 number 有效。
import math
# pathlib：支持官方导出保存到磁盘后的离线复算。
from pathlib import Path

# openpyxl：读取 .xlsx；read_only 流式取行，data_only 读取公式缓存结果。
from openpyxl import load_workbook

# 字段清单是解析和 Schema 的单一契约来源。
# 解析器和列定义作为一个包交付，既支持独立应用，也支持插件内的私有依赖目录。
from .goods_overview_columns import COLUMNS

EXPECTED_HEADERS = tuple(header for _letter, header, _types in COLUMNS)
EXPECTED_FIELD_KEYS = tuple(f"{letter}_{header}" for letter, header, _types in COLUMNS)


def _effective_headers(first, second) -> list[str]:
    """按网页导出的双层表头还原每一列的业务名称。"""

    headers: list[str] = []
    for index in range(len(EXPECTED_HEADERS)):
        top = _cell_text(first, index)
        child = _cell_text(second, index)
        headers.append(f"{top}/{child}" if top and child and top != child else child or top)
    return headers


def _cell_text(row, index: int) -> str:
    return str(row[index]).strip() if index < len(row) and row[index] is not None else ""


def _normalize_cell(value, column_name: str):
    """保留平台原始值，并拒绝不能安全写入采集库 JSON 的对象。"""

    if value is None or isinstance(value, str):
        return value
    if isinstance(value, bool):
        raise ValueError(f"字段 {column_name} 出现非预期布尔值")
    if isinstance(value, (int, float)):
        if not math.isfinite(float(value)):
            raise ValueError(f"字段 {column_name} 出现非有限数值")
        return value
    raise ValueError(f"字段 {column_name} 出现非预期类型: {type(value).__name__}")


def _text(value) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError(f"商品基础信息应为字符串，实际为 {type(value).__name__}")
    return value.strip()


def parse_goods_overview(source, *, expected_count: int | None = None) -> list[tuple[list[str], dict]]:
    """解析官方导出，返回 ``[(业务键, data), ...]``。

    source 可为本地路径或已下载的 bytes。任何表头漂移、列数异常、重复业务键、
    条数不一致都会抛 ValueError，由任务在写库前失败，不能生成 complete 批次。
    """

    if isinstance(source, (bytes, bytearray)):
        workbook_source = BytesIO(bytes(source))
    else:
        workbook_source = Path(source)
    # read_only：不把 6287×488 单元格全部构造为对象；data_only：取缓存值而非公式文本。
    workbook = load_workbook(workbook_source, read_only=True, data_only=True)
    try:
        if not workbook.sheetnames:
            raise ValueError("官方导出工作簿没有工作表")
        rows = workbook[workbook.sheetnames[0]].iter_rows(values_only=True)
        try:
            first = tuple(next(rows))
            second = tuple(next(rows))
        except StopIteration as exc:
            raise ValueError("官方导出缺少双层表头") from exc
        width = max(len(first), len(second), len(COLUMNS))
        headers = _effective_headers(first + (None,) * (width - len(first)), second + (None,) * (width - len(second)))
        # 若表头右侧多出列，先截取前 488 列比较；多余的非空列在下面明确报错。
        if tuple(headers[: len(EXPECTED_HEADERS)]) != EXPECTED_HEADERS or any(headers[len(EXPECTED_HEADERS):]):
            for index, (actual, expected) in enumerate(zip(headers, EXPECTED_HEADERS), start=1):
                if actual != expected:
                    raise ValueError(f"导出表头与 Schema v1 不一致（第{index}列: {actual!r} != {expected!r}）")
            raise ValueError("导出表头列数超出 Schema v1，应核对后登记新版本")

        records: list[tuple[list[str], dict]] = []
        seen: set[tuple[str, str, str]] = set()
        column_count = len(COLUMNS)
        for excel_row, raw in enumerate(rows, start=3):
            if not any(value is not None for value in raw):
                continue
            if len(raw) > column_count and any(value is not None for value in raw[column_count:]):
                raise ValueError(f"第{excel_row}行数据列数超出 Schema v1")
            padded = tuple(raw) + (None,) * (column_count - len(raw))
            raw_id = padded[0]
            if not isinstance(raw_id, str) or not raw_id.strip():
                raise ValueError(f"第{excel_row}行商品ID为空或不是字符串，禁止写入不完整业务键")
            product_id = raw_id.strip()
            product_name = _text(padded[1])
            channel = _text(padded[4])
            shop = _text(padded[5])
            fields = {}
            for index, (letter, header, _types) in enumerate(COLUMNS):
                fields[f"{letter}_{header}"] = _normalize_cell(padded[index], f"{letter}_{header}")
            key = [channel, shop, product_id]
            identity = (channel, shop, product_id)
            if identity in seen:
                raise ValueError(f"第{excel_row}行出现重复业务键: {key!r}")
            seen.add(identity)
            data = {
                "product_id": product_id,
                "product_name": product_name,
                "channel": channel,
                "shop": shop,
                "fields": fields,
            }
            records.append((key, data))
    finally:
        workbook.close()

    if expected_count is not None and len(records) != int(expected_count):
        raise ValueError(f"官方导出数据行数 {len(records)} 与接口 total {expected_count} 不一致")
    return records
