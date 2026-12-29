"""天猫电脑主图预检。按上架顺序选出最多五张，再检查比例，全程不修改素材。"""
# 标准库的轻量对象适配插件入口所需的 params，不把外层任务上下文传给子步骤。
from types import SimpleNamespace

# 这两个模块来自构建时锁定的插件源码，与工作流一起签名，执行期间不读取设备上的其他版本。
from review_order import run as order_images
from review_check import run as check_images


def run(ctx):
    ordered = order_images(ctx)
    if not ordered["ok"]:
        # 选图失败时停止，避免空列表引发第二个错误，掩盖真正原因。
        return {**ordered, "failed_step": "排序筛选"}
    images = [{"type": "电脑主图", "file": path} for path in ordered["selected"]]
    result = check_images(SimpleNamespace(params={"images": images}))
    # 保留排序后的名单，方便运营按比例检查返回的序号定位原图。
    return {**ordered, **result, "failed_step": None if result["ok"] else "比例检查"}
