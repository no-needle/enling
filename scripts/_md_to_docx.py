# -*- coding: utf-8 -*-
"""把审查报告 Markdown 转成 docx（只覆盖本项目报告用到的几种语法）。

支持的语法：``#`` / ``##`` / ``###`` 标题、``|`` 表格（含 ``|---|`` 分隔行）、
``-`` / ``1.`` 列表、``>`` 引用、````` ``` ````` 代码块、``**粗体**`` 行内、``---`` 分隔线。

为什么自己写而不是装 markdown 库：本机只需要转这一份报告，装一个只用来跑一次的
依赖不划算；这里的解析范围可控，出问题一眼看得出来。
"""

import pathlib
import re
import sys

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Pt, RGBColor, Cm


def _strip_inline(text: str) -> list[tuple[str, bool]]:
    """把 ``**粗体**`` 和 `` `代码` `` 拆成 [(片段, 是否加粗/等宽)]。"""
    parts: list[tuple[str, bool]] = []
    pattern = re.compile(r"(\*\*[^*]+\*\*|`[^`]+`)")
    pos = 0
    for m in pattern.finditer(text):
        if m.start() > pos:
            parts.append((text[pos : m.start()], False))
        token = m.group(0)
        if token.startswith("**"):
            parts.append((token[2:-2], True))
        else:
            parts.append((token[1:-1], True))
        pos = m.end()
    if pos < len(text):
        parts.append((text[pos:], False))
    return [(t, b) for t, b in parts if t]


def convert(md_path: pathlib.Path, docx_path: pathlib.Path) -> None:
    doc = Document()

    # 全局字体：中文用宋体，西文 Calibri
    style = doc.styles["Normal"]
    style.font.name = "Calibri"
    style.font.size = Pt(10.5)

    lines = md_path.read_text(encoding="utf-8").splitlines()
    i = 0
    while i < len(lines):
        raw = lines[i]
        line = raw.rstrip()

        # 代码块
        if line.startswith("```"):
            i += 1
            block: list[str] = []
            while i < len(lines) and not lines[i].startswith("```"):
                block.append(lines[i])
                i += 1
            i += 1
            p = doc.add_paragraph()
            p.paragraph_format.left_indent = Cm(0.6)
            p.paragraph_format.space_before = Pt(4)
            p.paragraph_format.space_after = Pt(4)
            run = p.add_run("\n".join(block))
            run.font.name = "Consolas"
            run.font.size = Pt(9)
            run.font.color.rgb = RGBColor(0x33, 0x33, 0x33)
            continue

        # 分隔线
        if re.fullmatch(r"-{3,}", line.strip()):
            doc.add_paragraph()
            i += 1
            continue

        # 标题
        m = re.match(r"^(#{1,4})\s+(.*)$", line)
        if m:
            level = len(m.group(1))
            text = m.group(2)
            if level == 1:
                h = doc.add_heading("", level=0)
                h.alignment = WD_ALIGN_PARAGRAPH.CENTER
            else:
                h = doc.add_heading("", level=min(level - 1, 4))
            for seg, bold in _strip_inline(text):
                run = h.add_run(seg)
                run.bold = True
            i += 1
            continue

        # 表格：当前行以 | 开头，下一行是 |---|
        if line.startswith("|") and i + 1 < len(lines) and re.match(r"^\|[\s:|-]+\|$", lines[i + 1].strip()):
            header = [c.strip() for c in line.strip().strip("|").split("|")]
            i += 2
            rows: list[list[str]] = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                rows.append(cells)
                i += 1
            table = doc.add_table(rows=1, cols=len(header))
            table.style = "Light Grid Accent 1"
            for idx, text in enumerate(header):
                cell = table.rows[0].cells[idx]
                cell.text = ""
                run = cell.paragraphs[0].add_run(text)
                run.bold = True
                run.font.size = Pt(9.5)
            for row in rows:
                cells = table.add_row().cells
                for idx in range(len(header)):
                    val = row[idx] if idx < len(row) else ""
                    cells[idx].text = ""
                    for seg, bold in _strip_inline(val):
                        run = cells[idx].paragraphs[0].add_run(seg)
                        run.bold = bold
                        run.font.size = Pt(9.5)
            doc.add_paragraph()
            continue

        # 引用
        if line.startswith(">"):
            p = doc.add_paragraph()
            p.paragraph_format.left_indent = Cm(0.6)
            for seg, bold in _strip_inline(line.lstrip("> ").strip()):
                run = p.add_run(seg)
                run.italic = True
                run.font.color.rgb = RGBColor(0x55, 0x55, 0x55)
            i += 1
            continue

        # 有序 / 无序列表
        m = re.match(r"^(\s*)([-*]|\d+\.)\s+(.*)$", line)
        if m:
            indent = len(m.group(1)) // 2
            ordered = m.group(2).endswith(".")
            style_name = "List Number" if ordered else "List Bullet"
            p = doc.add_paragraph(style=style_name)
            p.paragraph_format.left_indent = Cm(0.75 + indent * 0.6)
            for seg, bold in _strip_inline(m.group(3)):
                run = p.add_run(seg)
                run.bold = bold
            i += 1
            continue

        # 空行
        if not line.strip():
            doc.add_paragraph()
            i += 1
            continue

        # 普通段落
        p = doc.add_paragraph()
        for seg, bold in _strip_inline(line):
            run = p.add_run(seg)
            run.bold = bold
        i += 1

    docx_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(docx_path))


def main() -> int:
    if len(sys.argv) < 3:
        print("用法: python scripts/_md_to_docx.py <输入.md> <输出.docx>")
        return 2
    convert(pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2]))
    print("已生成: %s" % sys.argv[2])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
