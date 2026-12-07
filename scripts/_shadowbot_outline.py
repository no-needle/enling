# -*- coding: utf-8 -*-
"""把影刀（ShadowBot）流程文件解析成「步骤骨架」，便于和 pdd 纯接口流程做比对。

影刀的流程文件是 Python 代码，但内容全是 ``xbot_visual.*`` 调用，参数里带着
UI 上看得到的动作名（``_block=("process59", 12, "上传文件")``）。直接读代码很难
看出业务顺序，所以这里按出现顺序抽出：

- ``_block`` 里的动作中文名（= 影刀编辑器里给这个块起的名字）
- 关键 API（``upload_file`` / ``input`` / ``click`` / ``db`` 之类）
- 出现在参数里的业务字段名（中文键、Excel 列名、URL）

用法::

    python scripts/_shadowbot_outline.py <robot_dir>            # 全部
    python scripts/_shadowbot_outline.py <robot_dir> process59  # 单个
"""

import re
import sys
import pathlib

# _block=("processNN", 12, "动作名")  —— 影刀给每个可视化块写的元数据
BLOCK_RE = re.compile(r'_block=\("([^"]+)",\s*(\d+),\s*"([^"]+)"\)')

# xbot_visual.<大类>.<动作>(...)  —— 只取大类.动作，不取参数
API_RE = re.compile(r'xbot_visual\.([a-z_]+)\.([a-z_0-9]+)\(')

# 中文字符串字面量：影刀里业务字段名、Excel 列名都是中文，抽出来就能看出在填什么
CN_RE = re.compile(r'"([\u4e00-\u9fa5][^"]{0,40})"')

# 这些 API 说明了「这一步到底在干什么」，优先展示
KEY_APIS = {
    "web.browser.open", "web.browser.navigate", "web.browser.close",
    "web.element.click", "web.element.input", "web.element.hover",
    "web.element.get_text", "web.element.get_attr", "web.element.get_list",
    "web.element.wait", "web.element.upload", "web.element.scroll",
    "web.element.select", "web.element.set_checkbox",
    "web.ifwebpage", "web.get_web_pages",
    "file.upload", "dir.create", "dir.empty", "dir.delete",
    "excel.create", "excel.open", "excel.read", "excel.write", "excel.close",
    "database.connect", "database.query", "database.execute",
    "programing.log", "programing.sleep", "programing.variable",
    "workflow.test", "workflow.range_iterator", "workflow.list_iterator",
    "process.run", "process.invoke_module",
}


def outline(path: pathlib.Path, max_steps: int = 400) -> list[str]:
    """返回该流程文件的「骨架」文本行。"""
    src = path.read_text(encoding="utf-8", errors="replace")
    lines = src.splitlines()

    out: list[str] = []
    seen_cn: set[str] = set()
    for lineno, line in enumerate(lines, start=1):
        block = BLOCK_RE.search(line)
        api = API_RE.search(line)
        if not block and not api:
            continue

        parts: list[str] = []
        if api:
            key = "%s.%s" % (api.group(1), api.group(2))
            if key in KEY_APIS or api.group(1) in ("web", "excel", "database", "file", "dir"):
                parts.append(key)
        if block:
            parts.append("「%s」" % block.group(3))

        # 抽同一行里的中文业务字段（跳过 _block 里那个动作名）
        cns = []
        for m in CN_RE.finditer(line):
            text = m.group(1)
            if block and text == block.group(3):
                continue
            if text in seen_cn:
                continue
            if len(text) < 2:
                continue
            # 过滤纯日志文案（太长、带标点的多半是 log 文本）
            if any(ch in text for ch in "，。：；！？、（）" ) and len(text) > 12:
                continue
            cns.append(text)
            seen_cn.add(text)
        if cns:
            parts.append("字段[%s]" % " | ".join(cns[:6]))

        if parts:
            out.append("L%-4d %s" % (lineno, "  ".join(parts)))
        if len(out) >= max_steps:
            out.append("...（步骤过多，已截断）")
            break
    return out


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    root = pathlib.Path(sys.argv[1])
    if not root.is_dir():
        print("目录不存在: %s" % root)
        return 2

    only = sys.argv[2] if len(sys.argv) > 2 else None
    files = sorted(root.glob("process*.py"), key=lambda p: int(re.sub(r"\D", "", p.stem) or 0))
    if only:
        files = [p for p in files if p.stem == only]

    for path in files:
        body = outline(path)
        if not body:
            continue
        print("=" * 78)
        print("%s  (%d 行)" % (path.name, len(path.read_text(encoding="utf-8", errors="replace").splitlines())))
        print("=" * 78)
        for line in body:
            print(" " + line)
        print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
