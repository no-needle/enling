"""天猫发布前批量检查素材。只允许访问管理员指定的素材根目录。"""
import os
from pathlib import Path
from PIL import Image

RULES = {"电脑主图": (1, 1), "手机主图": (3, 4), "规格图": (1, 1)}


def run(ctx):
    folder = os.getenv("ENLING_MEDIA_ROOT")
    items = ctx.params.get("images")
    if not folder or not isinstance(items, list) or not 1 <= len(items) <= 100:
        return {"ok": False, "error": "请配置素材目录并提供 1 至 100 张图片"}
    root = Path(folder).resolve(strict=True)
    errors = []
    for index, item in enumerate(items, 1):
        try:
            w, h = RULES[item["type"]]
            relative = Path(item["file"])
            if relative.anchor or ":" in str(relative):
                raise ValueError
            path = (root / relative).resolve(strict=True)
            if not path.is_relative_to(root) or not path.is_file():
                raise ValueError
            with Image.open(path, formats=["JPEG", "PNG", "WEBP"]) as image:
                width, height = image.size
                if width * height > 40000000:
                    raise ValueError
                image.load()
            # 与上架脚本相同，整数交叉相乘避免浮点舍入误差。
            if width * h != height * w:
                errors.append(f"第 {index} 张为 {width}×{height}，需要 {w}:{h}")
        except (OSError, KeyError, TypeError, ValueError, Image.DecompressionBombError):
            errors.append(f"第 {index} 张的类型、路径或图片内容无效")
    return {"ok": not errors, "count": len(items), "errors": errors}
