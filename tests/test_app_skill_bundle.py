"""离线检查技能与应用表单的对应关系，防止无效草稿随技能发布。"""

import json  # 解析技能说明里的示例和归档声明。
from pathlib import Path  # 从测试文件定位应用，便于在不同目录运行。
import zipfile  # 读取实际构建结果，检查文件白名单。

import pytest  # 验证错误输入会阻止构建，并提供隔离的临时目录。

from scripts.build_app_skill import _build
from scripts.prepare_dsh import _prepare  # 验证实际生成的本地技能目录。


def test_workspace_refresh(tmp_path):
    apps = Path(__file__).resolve().parents[1] / "applications"
    first = _prepare(apps, tmp_path)
    jobs = {item["app_id"] for item in json.loads((first / "catalog.json").read_text("utf8"))}
    assert {"feishu_query_records", "feishu_prepare_product"} <= jobs
    # 模拟仅保留查询应用的独立工程，旧工作区的商品技能不能混入新目录。
    local = tmp_path / "apps"
    for name in ("app.json", "form.json", "ai/agent.json", "ai/SKILL.md"):
        dest = local / "feishu_query_records" / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes((apps / "feishu_query_records" / name).read_bytes())
    second = _prepare(local, tmp_path)
    assert [p.parent.name for p in second.rglob("SKILL.md")] == ["feishu-query-records"]


def test_product_skill(tmp_path):
    root = Path(__file__).resolve().parents[1] / "applications/feishu_prepare_product"
    with zipfile.ZipFile(_build(root, tmp_path)) as bundle:
        assert set(bundle.namelist()) == {"agent.json", "SKILL.md"}
        meta = json.loads(bundle.read("agent.json"))
        sample = json.loads(bundle.read("SKILL.md").decode().split("```json")[1].split("```")[0])
        assert sample["job"] == meta["app_id"]
        assert set(sample["payload"]) == set(meta["required_fields"]) == {"record_id"}
        assert meta["app_version"] == json.loads((root / "app.json").read_text("utf8"))["version"]

    # 模拟表单升级后删除字段，在副本中验证构建失败，保留原应用不变。
    for name in ("app.json", "ai/agent.json", "ai/SKILL.md"):
        target = tmp_path / name
        target.parent.mkdir(exist_ok=True)
        target.write_bytes((root / name).read_bytes())
    (tmp_path / "form.json").write_text('{"fields":[]}', encoding="utf8")
    with pytest.raises(ValueError, match="未知表单字段"):
        _build(tmp_path, tmp_path)
