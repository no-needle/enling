"""将原上架流程中的主图排序和数量控制提取为可独立复核的步骤。"""
import re
from pathlib import PureWindowsPath


def image_order(path):
    # 数字片段按整数排序，同序号以文件名稳定排序，与原天猫上架脚本一致。
    name = PureWindowsPath(path).name
    parts = re.split(r"([0-9]+)", name.casefold())
    return tuple(int(part) if index % 2 else part for index, part in enumerate(parts)), name


def run(ctx):
    paths = ctx.params.get("paths")
    if isinstance(paths, str):
        paths = [s.strip() for s in re.split("[,，\\n]", paths) if s.strip()]
    if not isinstance(paths, list) or not 1 <= len(paths) <= 1000 or not all(
        isinstance(p, str) and 0 < len(p) <= 1024 and PureWindowsPath(p).name for p in paths
    ):
        return {"ok": False, "error": "请提供 1 至 1000 个主图文件名"}
    ordered = sorted(paths, key=image_order)
    # 仅返回候选和超额列表，不移动或删除原始文件。
    return {"ok": True, "selected": ordered[:5], "excluded": ordered[5:]}
