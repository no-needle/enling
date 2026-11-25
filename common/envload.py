# -*- coding: utf-8 -*-
"""分层加载 ``.env``：根目录公共配置 + 业务包配置。

约定
----
- 仓库根 ``.env``：只写 ``common.*`` 相关（``FEISHU_*`` / ``MYSQL_*`` / ``TASKHUB_*`` 等）
- ``bianjie/.env``、``doudian/.env`` …：各业务自己的键
- 加载顺序：先根，再业务包；业务包 ``override=True``，同名键以业务为准
- 已存在的操作系统环境变量：根加载时不覆盖（``override=False``）

用法
----
::

    from common.envload import load_envs
    load_envs()                 # 仅公共
    load_envs("doudian")        # 公共 + doudian/.env
    load_envs("bianjie")

标准库 / 第三方
--------------
"""

from __future__ import annotations

# Path：定位仓库根与各包 .env。
from pathlib import Path

# typing：返回已加载路径列表。
from typing import Iterable

# python-dotenv：把 .env 写入 os.environ。
from dotenv import load_dotenv

# 本文件在 common/envload.py → 仓库根为 parents[1]
_REPO_ROOT = Path(__file__).resolve().parents[1]


def repo_root() -> Path:
    """返回仓库根目录（含 ``AGENTS.md`` / 顶层业务包的那一层）。"""
    return _REPO_ROOT


def load_envs(
    *package_dirs: str | Path,
    override_package: bool = True,
) -> list[Path]:
    """加载根 ``.env``，再按顺序加载各业务包目录下的 ``.env``。

    :param package_dirs: 相对仓库根的包路径，如 ``"doudian"``、``"bianjie"``
    :param override_package: 业务包键是否覆盖根 ``.env`` 已写入的同名键
    :return: 实际存在并已尝试加载的文件路径列表
    """
    loaded: list[Path] = []
    root_env = _REPO_ROOT / ".env"
    if root_env.is_file():
        # 不覆盖进程里已有环境变量（CI / 系统注入优先）
        load_dotenv(root_env, override=False)
        loaded.append(root_env)

    for raw in package_dirs:
        rel = Path(str(raw))
        pkg_env = (_REPO_ROOT / rel / ".env").resolve()
        if not pkg_env.is_file():
            continue
        load_dotenv(pkg_env, override=bool(override_package))
        loaded.append(pkg_env)
    return loaded


def load_envs_for_job(job_packages: Iterable[str] | None = None) -> list[Path]:
    """调度器 / ``apps`` 用：公共 + 若干业务包。"""
    pkgs = list(job_packages or ())
    return load_envs(*pkgs)
