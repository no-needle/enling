# -*- coding: utf-8 -*-
"""统计 pdd 包的开发进度：模块清单、代码量、测试、真机产物。"""
import ast
import json
import pathlib
import re

ROOT = pathlib.Path(".")

print("=" * 70)
print("一、pdd 包模块清单")
print("=" * 70)


def count_lines(p: pathlib.Path) -> tuple[int, int]:
    """返回 (总行数, 代码行数=非空非注释)。"""
    try:
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    except Exception:
        return 0, 0
    code = 0
    for l in lines:
        s = l.strip()
        if s and not s.startswith("#"):
            code += 1
    return len(lines), code


rows = []
for p in sorted(pathlib.Path("pdd").rglob("*.py")):
    if "tests" in p.parts or "__pycache__" in p.parts:
        continue
    total, code = count_lines(p)
    rows.append((str(p).replace("\\", "/"), total, code))

# 按目录分组
groups: dict[str, list] = {}
for path, total, code in rows:
    parts = path.split("/")
    group = "/".join(parts[:-1]) if len(parts) > 2 else parts[0]
    groups.setdefault(group, []).append((parts[-1], total, code))

total_all = total_code = 0
for g in sorted(groups):
    files = groups[g]
    sub_total = sum(f[1] for f in files)
    sub_code = sum(f[2] for f in files)
    total_all += sub_total
    total_code += sub_code
    print("  %-28s %2d 个文件  %5d 行  (代码 %5d)" % (g, len(files), sub_total, sub_code))
    if g in ("pdd", "pdd/publish"):
        for name, t, c in sorted(files):
            print("      %-34s %5d 行" % (name, t))
print("  " + "-" * 64)
print("  %-28s %2d 个文件  %5d 行  (代码 %5d)" % ("合计", len(rows), total_all, total_code))

print()
print("=" * 70)
print("二、单元测试")
print("=" * 70)
test_files = sorted(pathlib.Path("tests").glob("test_pdd*.py")) + sorted(
    pathlib.Path("tests").glob("*pdd*.py")
)
test_files = sorted(set(test_files))
if not test_files:
    test_files = sorted(pathlib.Path("pdd").rglob("test_*.py"))
for p in test_files:
    src = p.read_text(encoding="utf-8", errors="replace")
    n_tests = len(re.findall(r"^\s*def test_", src, re.M))
    total, code = count_lines(p)
    print("  %-40s %2d 个用例  %4d 行" % (p.name, n_tests, total))

print()
print("=" * 70)
print("三、拼多多上架链路（auto_run → 各步骤）")
print("=" * 70)
ar = pathlib.Path("pdd/publish/auto_run.py")
if ar.is_file():
    src = ar.read_text(encoding="utf-8")
    steps = re.findall(r'step\("([a-z_]+)"', src)
    print("  auto_run.py 里的 step 标记：")
    for i, s in enumerate(steps, 1):
        print("    %2d. %s" % (i, s))
    print("  文件行数:", len(src.splitlines()))

print()
print("=" * 70)
print("四、pipeline 阶段")
print("=" * 70)
pl = pathlib.Path("pdd/publish/pipeline.py")
if pl.is_file():
    src = pl.read_text(encoding="utf-8")
    steps = re.findall(r'_step\(\s*report,\s*"([a-z_]+)"', src)
    seen = []
    for s in steps:
        if s not in seen:
            seen.append(s)
    print("  已实现阶段：", " → ".join(seen))
    print("  文件行数:", len(src.splitlines()))

print()
print("=" * 70)
print("五、真机产物（报告）")
print("=" * 70)
reports = sorted(pathlib.Path("pdd/.tmp").glob("*.json"))
ok_reports = []
for p in reports:
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        continue
    if isinstance(d, dict) and d.get("goods_id"):
        ok_reports.append(
            (
                p.name,
                d.get("goods_id"),
                d.get("submitted"),
                d.get("ok"),
                d.get("finished_at") or d.get("started_at") or "-",
            )
        )
for name, gid, sub, ok, ts in ok_reports[-10:]:
    print("  %-34s goods_id=%-15s submitted=%-5s ok=%-5s %s" % (name[:34], gid, sub, ok, ts[:19]))
print("  报告总数:", len(reports), " 含 goods_id 的:", len(ok_reports))
