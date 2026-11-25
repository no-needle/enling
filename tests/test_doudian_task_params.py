"""task_params 路径与本地素材解析（不连外网）。"""

from __future__ import annotations

from pathlib import Path

import pytest

from doudian.publish.feishu.assets import resolve_existing_asset_root
from doudian.publish.auto import AutoPublishError, publish_from_task_params


def test_resolve_existing_asset_root(tmp_path: Path):
    root = tmp_path / "goods"
    pc = root / "电脑端主图-其他素材"
    pc.mkdir(parents=True)
    pic = pc / "01.jpg"
    pic.write_bytes(b"x")
    product = {"主图首图_电脑_路径": str(pic)}
    assert resolve_existing_asset_root(product) == root


def test_publish_rejects_empty_task_params():
    with pytest.raises(AutoPublishError, match="task_params"):
        publish_from_task_params({})
