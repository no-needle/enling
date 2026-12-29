"""审查回归。仅使用离线模板、模拟执行器和无业务参数的拒绝路径。"""

import json  # 修改临时工程清单，模拟不完整交付。
import shutil  # 只复制核心依赖声明，不复制运行配置。
from pathlib import Path  # 在临时目录创建隔离的应用结构。
import pytest  # 参数化覆盖错误类型和故障回滚。

from enling_adk.scaffold import _create
from enling_adk.builder import _build


@pytest.mark.parametrize("payload", [{}, {"mode": "bad"}, {"do_submit": "false"}, {"write_db": 1}])
def test_publish_rejects_ambiguous_inputs(payload):
    from applications.doudian_publish.src import publish
    with pytest.raises(publish.AutoPublishError):
        publish._run_publish(payload)


@pytest.mark.parametrize("payload", [{}, {"accounts": [{}]}, {"update_feishu": "false"}, {"mode": "loop", "dry_run": True}])
def test_pdd_no_implicit_queue(payload):
    from applications.pdd_publish import main
    with pytest.raises(main.PublishError):
        main.run(payload)


def test_tmall_submit_conflict():
    from applications.tmall_publish.src import workflow
    with pytest.raises(workflow.AutoPublishError, match="warehouse_draft"):
        workflow._run_publish({"do_submit": False, "submit_mode": "formal"})


def test_tmall_invalid_boolean():
    from applications.tmall_publish.src import inputs
    with pytest.raises(inputs.AutoPublishError):
        inputs._flag({"update_feishu": "false"}, "update_feishu")


@pytest.fixture
def workspace(tmp_path):
    (tmp_path / "sdks/core").mkdir(parents=True)
    (tmp_path / "applications").mkdir()
    shutil.copy(Path(__file__).resolve().parents[1] / "sdks/core/sdk.json", tmp_path / "sdks/core")
    return tmp_path


@pytest.mark.parametrize("fault", ["entry", "missing", "foreign", "form", "extra"])
def test_invalid_project_never_published(workspace, fault):
    base = _create(workspace, "review_probe")
    manifest = base / "app.json"
    if fault == "entry":
        config = json.loads(manifest.read_text("utf8"))
        config["entrypoint"] = "applications.review_probe.main:missing"
        manifest.write_text(json.dumps(config), "utf8")
    elif fault == "missing":
        (base / "main.py").write_text("run = 42", "utf8")
    elif fault == "foreign":
        (base / "main.py").write_text("from applications.other.main import run", "utf8")
    elif fault == "form":
        (base / "form.json").write_text('{"fields": [null]}', "utf8")
    else:
        (base / "src/extra.py").touch()
    with pytest.raises(ValueError):
        _build(manifest, workspace)
    assert not list(workspace.glob("*.zip"))


def test_failed_create_restores_indexes(workspace):
    """模拟提交目录时出现同名工程，回滚已写索引并保护外部创建的文件。"""
    from enling_adk.scaffold import _commit_project

    report = workspace / "report.md"
    report.write_bytes(b"original")
    new = workspace / "new.json"

    def collide(draft, target):
        target.mkdir()
        (target / "keep").touch()
        _commit_project(draft, target, {report: "replacement", new: "{}"})

    with pytest.raises(FileExistsError):
        _create(workspace, "review_collision", publish=collide)
    assert report.read_bytes() == b"original"
    assert not new.exists()
    assert (workspace / "applications/review_collision/keep").exists()
