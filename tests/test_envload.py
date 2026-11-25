"""分层 .env 加载单测（临时目录，不读真实凭据）。"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from common import envload


def test_load_envs_root_then_package(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    root = tmp_path
    (root / ".env").write_text("COMMON_ONLY=from_root\nSHARED=root\n", encoding="utf-8")
    pkg = root / "doudian"
    pkg.mkdir()
    (pkg / ".env").write_text("SHARED=pkg\nDOUDIAN_ONLY=1\n", encoding="utf-8")

    monkeypatch.setattr(envload, "_REPO_ROOT", root)
    for key in ("COMMON_ONLY", "SHARED", "DOUDIAN_ONLY"):
        monkeypatch.delenv(key, raising=False)

    loaded = envload.load_envs("doudian")
    assert len(loaded) == 2
    assert os.environ.get("COMMON_ONLY") == "from_root"
    assert os.environ.get("DOUDIAN_ONLY") == "1"
    # 业务包 override=True → 覆盖根里的同名键
    assert os.environ.get("SHARED") == "pkg"


def test_load_envs_skips_missing_package(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setattr(envload, "_REPO_ROOT", tmp_path)
    (tmp_path / ".env").write_text("X=1\n", encoding="utf-8")
    monkeypatch.delenv("X", raising=False)
    loaded = envload.load_envs("no_such_pkg")
    assert len(loaded) == 1
    assert os.environ.get("X") == "1"
