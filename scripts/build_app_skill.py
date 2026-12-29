"""按应用清单生成独立技能包。只收录声明文件，避免将配置、凭据或程序带给助手。"""

import argparse  # 解析应用目录和输出目录，方便本地与发布流程共用命令。
import json  # 读取应用、表单和技能声明，校验参数后生成版本信息。
from pathlib import Path  # 用应用目录定位文件，避免依赖启动时的工作目录。
import re  # 限制版本和应用标识的字符，避免输出路径越界。
import zipfile  # 使用标准 ZIP 保存技能文本，无需安装额外依赖。


def _build(root, output):
    """从同一个工程读取表单和版本，避免技能与应用分别维护版本号。"""
    root = root.resolve()
    files = {}
    for name in ("app.json", "form.json", "ai/agent.json", "ai/SKILL.md"):
        path = root / name
        if path.resolve() != path or not path.is_file():
            raise ValueError(f"文件缺失或指向外部位置：{name}")
        files[name] = path.read_text(encoding="utf-8")
    app = json.loads(files["app.json"])
    meta = json.loads(files["ai/agent.json"])
    fields = {field["key"] for field in json.loads(files["form.json"])["fields"]}
    if meta["schema_version"] != 1 or meta["app_id"] != app["app_id"]:
        raise ValueError("技能协议或应用标识不匹配")
    declared = set(meta["required_fields"]) | set(meta.get("optional_fields", []))
    if not declared <= fields or not files["ai/SKILL.md"].strip():
        raise ValueError("技能引用了未知表单字段或缺少技能说明")
    parts = (app["app_id"], app["version"], meta["skill_version"])
    if not all(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", part) for part in parts):
        raise ValueError("应用标识或版本格式无效")
    meta["app_version"] = app["version"]
    output.mkdir(parents=True, exist_ok=True)
    archive = output / f"{parts[0]}-{parts[1]}-skill-{parts[2]}.zip"
    # 固定成员名和时间戳，保证相同输入重复构建得到相同内容。
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr(zipfile.ZipInfo("agent.json"), json.dumps(meta, ensure_ascii=False, indent=2))
        bundle.writestr(zipfile.ZipInfo("SKILL.md"), files["ai/SKILL.md"])
    return archive


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(_build(args.app, args.output))
