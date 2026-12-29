"""复用原商品总览解析器，只输出条数和校验结论，不回传报表内容。"""
import os
from pathlib import Path
from overview.parser import parse_goods_overview


def run(ctx):
    folder = os.getenv("ENLING_REPORT_ROOT")
    if not folder:
        return {"ok":False, "error":"未配置报表目录"}
    try:
        root = Path(folder).resolve(strict=True)
        relative = Path(ctx.params["file"])
        if relative.anchor or ":" in str(relative) or relative.suffix.lower() != ".xlsx":
            raise ValueError
        path = (root / relative).resolve(strict=True)
        if not path.is_relative_to(root) or not path.is_file():
            raise ValueError
        expected = int(ctx.params["expected"])
        if expected < 0:
            raise ValueError
    except (KeyError, TypeError, ValueError, OSError):
        return {"ok":False, "error":"请检查相对路径和预期商品数"}
    try:
        rows = parse_goods_overview(path, expected_count=expected)
    except Exception:
        return {"ok":False, "error":"商品总览校验未通过，请核对文件格式、表头、重复商品及预期数量"}
    return {"ok":True, "count":len(rows)}
