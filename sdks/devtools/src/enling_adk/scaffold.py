"""生成最小业务工程。依赖来自本地核心 SDK 清单，避免复制其他应用的配置和凭据。"""

import argparse  # 解析任务名及浏览器资源选项。
import json  # 写入应用清单、任务样例和开发依赖列表。
import keyword  # 排除无法用于 Python 导入语句的关键字。
from pathlib import Path  # 定位仓库及工程文件。

from .wheel import _ROOT

import re  # 在各开发系统统一排除 Windows 设备保留名。
from tempfile import TemporaryDirectory  # 生成完整工程后再移入应用目录。

from taskhub_sdk.runtime import _valid
from taskhub_sdk.legacy import _signed




def _create(root, job, *, browser=False, publish=None, standalone=False):
    """只创建新目录。禁止覆盖历史工程、系统入口或用路径分隔符跳出应用目录。"""
    version = "1.0.0"
    if _signed(job):
        raise ValueError("plugin_ 前缀仅供恩零签名插件使用")
    if (not _valid(job, version) or keyword.iskeyword(job)
            or re.fullmatch(r"con|prn|aux|nul|com[1-9]|lpt[1-9]", job) or job == "all_applications"):
        raise ValueError("任务名须为小写英文开头的有效模块名，最多 80 个字符")
    target = root / job if standalone else root / "applications" / job
    if target.exists() or (root / "deploy" / "bundles" / f"{job}.json").exists():
        raise FileExistsError(f"已存在同名应用或套件 {job}")
    from .dependencies import _locks, _version
    direct = {"taskhub-browser": _version("taskhub-browser")} if browser else {}
    lock, pins = _locks(direct)
    tools = _version("taskhub-devtools")
    module = f"applications.{job}"
    check = f"tests/test_{job}_entry.py"
    config = {
        "app_id": job, "version": version, "protocol_version": 1, "environment_scope": "application",
        "entrypoint": f"{module}.main:run", "env_packages": [],
        "capabilities": {"browser": browser}, "dependencies": pins,
        "checks": [f"{module}.main"],
        "project_sources": ["__init__.py", "main.py", "src/__init__.py", "src/workflow.py"],
        "development_files": [check, "jobs/example.json", "form.json"],
        "sdk": direct, "sdk_lock": lock, "adk_version": tools,
    }
    files = {
        "app.json": json.dumps(config, indent=2),
        "form.json": json.dumps({"fields": []}),
        "jobs/example.json": json.dumps({"job": job, "payload": {"value": 1}}, indent=2),
        "__init__.py": '"""独立应用。导入时不执行任务。"""',
        "src/__init__.py": '"""本应用私有业务逻辑。"""',
        "main.py": '''"""统一入口。调度、日志和版本选择由运行环境处理。"""

from .src.workflow import process


def run(payload: dict) -> dict:
    """返回可编码为 JSON 的结果，避免跨进程传递连接等对象。"""
    # 业务层返回完整回执，保留失败状态，避免上游失败时调度器仍放行下游。
    return process(payload)''',
        "src/workflow.py": '''"""在这里实现业务。样例只处理指定字段，避免回传整份任务中的凭据。"""


def process(payload: dict) -> dict:
    """以离线计算演示输入输出，便于独立测试。"""
    # bool 是 int 的子类，计数参数不接受开关或隐式字符串转换。
    if type(payload.get("value")) is not int:
        return {"ok": False, "error": "value 必须是整数"}
    return {"ok": True, "data": {"value": payload["value"] + 1}}''',
        check: f'''"""离线测试入口协议和业务结果，避免依赖设备或网关。"""

from {module}.main import run


def test_example():
    assert run({{"value": 1}}) == {{"ok": True, "data": {{"value": 2}}}}


def test_invalid_input():
    # 空参数和错误类型必须在任何外部操作前失败。
    for payload in ({{}}, {{"value": True}}, {{"value": "1"}}):
        result = run(payload)
        assert result["ok"] is False and result["error"]''',
        "requirements.lock": "\n".join(pins),
        "requirements.txt": f"--find-links ./vendor\n-r requirements.lock\ntaskhub-devtools=={tools}\n-e .",
        "pyproject.toml": f'''[build-system]
requires = ["setuptools>=77"]
build-backend = "setuptools.build_meta"

[project]
name = "taskhub-app-{job.replace('_', '-')}"
version = "{version}"
requires-python = ">=3.11"
dependencies = {json.dumps([f"{k}=={v}" for k, v in config["sdk_lock"].items()])}

[tool.setuptools]
packages = ["{module}", "{module}.src"]
package-dir = {{"{module}" = "."}}

[tool.pytest.ini_options]
testpaths = ["tests"]''',
        ".env.example": "# 本机配置写入 .env，禁止提交真实凭据。",
        ".gitignore": ".env\n.venv/\n__pycache__/\n*.egg-info/\nlogs/\nvendor/\ndist/\n.pytest_cache/",
        "README.md": f"""# {job}

## 交付记录

- 适用范围与版本：当前为离线加一示例。交付前填写客户场景、参考版本、定制差异和不支持的情况。
- 输入与输出：输入 value 为整数，成功返回 data.value，缺少参数或类型错误时返回失败。
- 运行条件：示例无需凭据、浏览器和网络。实际交付时登记设备权限和必填配置名。
- 写入与恢复：示例无外部写入。涉及写入时说明防重依据、结果未知时的回查方式和回退步骤。
- 上下游：默认独立执行。需要跨设备时说明上游成功条件、字段映射、执行设备和恢复点。
- 验收记录：填写脱敏样例、正常与异常结果、执行版本和交付日期。

## 开发与验证

业务代码位于 src/workflow.py。修改示例时同步更新 jobs/example.json 和 tests/。
管理端文本和布尔字段由 form.json 声明，在主仓库运行 python -m scripts.audit_app_dependencies --write 更新网关目录。
新增源码和测试文件需要分别登记到 app.json 的 project_sources 和 development_files。

独立开发包解压后，在当前工程的虚拟环境执行 python -m pip install -r requirements.txt。
使用 python -m enling_adk debug jobs/example.json 调试源码。
安装 pytest 后执行 python -m pytest tests。""",
    }
    # 同一文件系统内移动已生成的目录，避免 Worker 扫描到未写完的入口。
    with TemporaryDirectory(dir=root) as temp:
        draft = Path(temp) / job
        for name, content in files.items():
            path = draft / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content + "\n", encoding="utf8")
        if standalone:
            from .dependencies import _sync
            _sync(draft / "app.json")
        if publish is None:
            draft.rename(target)
        else:
            publish(draft, target)
    return target


def _publish_project(draft, target):
    """主仓库先完整审计，再替换索引。临时目录与仓库同盘，失败时逆序恢复。"""
    from scripts.audit_app_dependencies import _REPORT, _report

    changes = {}
    changes[_REPORT] = _report(sync_all=True, candidate=draft, changes=changes)
    _commit_project(draft, target, changes)


def _commit_project(draft, target, changes):
    """只回滚本次已替换的文件，始终保留原有应用目录。"""
    staged = []
    written = []
    for index, (path, content) in enumerate(changes.items()):
        file = draft.parent / f"index-{index}"
        file.write_text(content, encoding="utf8")
        backup = draft.parent / f"previous-{index}"
        if path.exists():
            backup.write_bytes(path.read_bytes())
        staged.append((file, path, backup))
    try:
        for file, path, backup in staged:
            file.replace(path)
            written.append((path, backup))
        if target.exists():
            raise FileExistsError(target)
        draft.rename(target)
    except BaseException:
        for path, backup in reversed(written):
            if backup.exists():
                backup.replace(path)
            else:
                path.unlink(missing_ok=True)
        raise
