"""将项目标识 waai → bianjie（保留站点域名 waai.ecbis.cn）。"""

from __future__ import annotations

import shutil
from pathlib import Path

ROOT = Path(r"d:\spider\p1")
DOMAIN_PLACEHOLDER = "waai.ecbis.cn"


def protect_domain(text: str) -> str:
    return text.replace("waai.ecbis.cn", DOMAIN_PLACEHOLDER)


def restore_domain(text: str) -> str:
    return text.replace(DOMAIN_PLACEHOLDER, "waai.ecbis.cn")


def transform(text: str) -> str:
    text = protect_domain(text)
    replacements = [
        ("BIANJIE_", "BIANJIE_"),
        ("_BIANJIE_", "_BIANJIE_"),
        ("BianjieClient", "BianjieClient"),
        ("from bianjie", "from bianjie"),
        ("import bianjie", "import bianjie"),
        ("python -m bianjie", "python -m bianjie"),
        (".bianjie_", ".bianjie_"),
        ("bianjie/", "bianjie/"),
        ("`bianjie`", "`bianjie`"),
        ("chrome-bianjie-debug", "chrome-bianjie-debug"),
        ("# WAAI Client\n", "# 边界BI（bianjie）Client\n"),
        ("# 边界BI 风控说明", "# 边界BI 风控说明"),
        ("边界BI 登录客户端", "边界BI 登录客户端"),
        ("边界BI HTTP 客户端", "边界BI HTTP 客户端"),
        ("边界BI API 客户端包", "边界BI API 客户端包"),
        ("边界BI 客户端", "边界BI 客户端"),
        ("可复用的边界BI", "可复用的边界BI"),
        ("现有边界BI ", "现有边界BI "),
        ("混入 BianjieClient", "混入 BianjieClient"),
        ("经 `BianjieClient`", "经 `BianjieClient`"),
        ("`BianjieClient`", "`BianjieClient`"),
    ]
    for old, new in replacements:
        text = text.replace(old, new)
    # residual bare package mentions in titles
    text = text.replace("包名 bianjie", "包名 bianjie")
    text = restore_domain(text)
    return text


def should_touch(path: Path) -> bool:
    if any(p in {".git", ".venv", "venv", "__pycache__", ".pytest_cache"} for p in path.parts):
        return False
    if path.suffix.lower() in {".py", ".md", ".example", ".txt", ".gitignore"}:
        return True
    if path.name in {".gitignore", ".env", ".env.example"}:
        return True
    return False


def main() -> None:
    src = ROOT / "waai"
    dst = ROOT / "bianjie"
    if src.is_dir() and not dst.exists():
        shutil.move(str(src), str(dst))
        print("moved bianjie/ -> bianjie/")
    elif dst.is_dir():
        print("bianjie/ already exists")
    else:
        raise SystemExit("bianjie/ missing and bianjie/ missing")

    # remove pycache under bianjie
    for pyc in dst.rglob("__pycache__"):
        shutil.rmtree(pyc, ignore_errors=True)

    for path in ROOT.rglob("*"):
        if not path.is_file() or not should_touch(path):
            continue
        # skip this rename script itself partially - still ok to transform
        try:
            raw = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        new = transform(raw)
        if new != raw:
            path.write_text(new, encoding="utf-8")
            print("updated", path.relative_to(ROOT))

    # rename local data files
    renames = [
        (".bianjie_session.json", ".bianjie_session.json"),
        (".bianjie_devices.json", ".bianjie_devices.json"),
    ]
    for old, new in renames:
        op, np = ROOT / old, ROOT / new
        if op.exists() and not np.exists():
            op.rename(np)
            print("renamed", old, "->", new)
        elif op.exists() and np.exists():
            print("keep both", old, new)

    chrome_old = ROOT / ".bianjie_chrome_profile"
    chrome_new = ROOT / ".bianjie_chrome_profile"
    if chrome_old.exists() and not chrome_new.exists():
        chrome_old.rename(chrome_new)
        print("renamed .bianjie_chrome_profile")

    print("done")


if __name__ == "__main__":
    main()
