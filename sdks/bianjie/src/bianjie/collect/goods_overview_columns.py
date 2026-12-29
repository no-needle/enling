"""旧导入路径仅转交给独立模块，调用方和测试共用同一份对象与运行状态。"""
import sys  # 替换本模块引用，防止旧路径与新路径各自初始化一次。
from importlib import import_module  # 只在使用旧入口时加载目标。

_target = import_module("applications.bianjie_goods_overview.src.goods_overview_columns")
sys.modules[__name__] = _target
