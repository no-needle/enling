# -*- coding: utf-8 -*-
"""git 推送：自动生成版本描述 → 提交 → 推送。**冲突一律以本地为准**。

为什么单独做成脚本
------------------
推送失败的三个常见原因，脚本各挡一层：

1. **本地落后远端** → ``push`` 报 ``non-fast-forward``。
   脚本先 ``fetch``，落后就自动拉取（冲突取本地）再推。
2. **描述靠人写，越写越敷衍** → 大家最后都写 ``update``。
   脚本能扫出改动清单（文件级 + 行数 + 未推送提交），让 Agent 据此**每次重新总结**。
3. **把不该进仓库的东西带上** → ``.bak``、``*.db``、``.tmp/`` 之类的临时产物。
   脚本按 ``DEFAULT_EXCLUDES`` 过滤，需要时用 ``--include`` 显式加。

两段式用法（推荐）
------------------
::

    # 第一段：只看改了什么，不改工作区
    python scripts/git_push.py --summary

    # 第二段：带描述提交并推送
    python scripts/git_push.py --message "feat(pdd): auto_run 编排入口 + 素材分流"

``--summary`` 输出 JSON，字段说明：

===================  ====================================================
``changed``          已跟踪文件改动（path / status / insertions / deletions）
``untracked``        未跟踪文件（将被 ``git add``）
``excluded``         被排除规则挡掉的文件（列出来，避免「怎么没推上去」）
``unpushed_commits`` 已提交但还没推送的 commit（oneline 形式）
``suggestion``       由改动路径拼出的描述草稿（Agent 只需润色成中文语义）
===================  ====================================================

退出码：0 成功；1 有真错误（推送被拒、无改动可提交等）。
"""

# __future__：让类型标注在旧解释器上也按新语法求值。
from __future__ import annotations

# argparse：命令行参数。
import argparse

# fnmatch：按通配符判断文件是否命中排除规则（``*.bak`` / ``.tmp/*``）。
import fnmatch

# json：结构化输出，方便 Agent 直接读取字段。
import json

# subprocess：调用 git 命令行本体。
import subprocess

# sys：退出码。
import sys

# time：备份分支名的时间戳。
import time

# pathlib：路径处理。
from pathlib import Path

# typing：类型标注。
from typing import Any

# 不该进仓库的文件模式。
# 这些都是本仓库真实出现过的噪音：
#   ``*.bak-*``      —— taskhub 数据库备份（hub.db.bak-20261205）
#   ``*.db``         —— SQLite 运行期数据，每跑一次都变
#   ``.tmp/``        —— pdd 的抓包/报告/素材缓存，体积大且含 Cookie
#   ``logs/``        —— 运行日志
#   ``.chrome_profiles/`` —— 自动化浏览器的用户目录（含登录态）
#   ``*_session.json``    —— 各平台 Cookie 落盘文件
DEFAULT_EXCLUDES: tuple[str, ...] = (
    "*.bak",
    "*.bak-*",
    "*.db",
    "*.db-shm",
    "*.db-wal",
    "*.log",
    ".tmp/*",
    "*/.tmp/*",
    "logs/*",
    "*/logs/*",
    ".chrome_profiles/*",
    ".chrome_automation_profile/*",
    "*_session.json",
    ".env",
    "*/.env",
)


def run_git(args: list[str], *, cwd: Path, check: bool = True) -> tuple[int, str, str]:
    """跑一条 git 命令，返回 ``(returncode, stdout, stderr)``。

    和 ``git_pull`` 里的同名函数保持一致：``check=True`` 时非零退出码抛异常，
    把 git 原始报错带出去。
    """
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if check and proc.returncode != 0:
        raise RuntimeError(
            "git %s 失败（%d）：%s"
            % (" ".join(args), proc.returncode, (proc.stderr or proc.stdout).strip()[:500])
        )
    return proc.returncode, proc.stdout or "", proc.stderr or ""


def repo_root(start: Path) -> Path:
    """仓库根目录。"""
    _, out, _ = run_git(["rev-parse", "--show-toplevel"], cwd=start)
    return Path(out.strip())


def current_branch(root: Path) -> str:
    """当前分支名；分离头指针返回空串。"""
    _, out, _ = run_git(["branch", "--show-current"], cwd=root)
    return out.strip()


def excluded(path: str, patterns: tuple[str, ...]) -> bool:
    """``path`` 是否命中任一排除模式。

    同时用完整路径和文件名匹配：``.tmp/a.json`` 命中 ``.tmp/*``，
    ``taskhub_server/data/hub.db`` 命中 ``*.db``。
    """
    name = path.rsplit("/", 1)[-1]
    for pat in patterns:
        if fnmatch.fnmatch(path, pat) or fnmatch.fnmatch(name, pat):
            return True
        # 目录级模式（``logs/*``）也要能匹配到根下的 ``logs/x.log``
        if pat.endswith("/*") and path.startswith(pat[:-1]):
            return True
    return False


def collect_changes(root: Path, patterns: tuple[str, ...]) -> dict[str, Any]:
    """收集工作区改动 + 未推送提交，按排除规则分流。

    返回字段见模块 docstring 的表格。
    """
    # ``status --porcelain -uall``：``-uall`` 会把未跟踪目录展开成单个文件，
    # 否则 ``.tmp/`` 只显示成一行，没法做排除判断。
    _, status_out, _ = run_git(["status", "--porcelain", "-uall"], cwd=root)
    changed: list[dict[str, Any]] = []
    untracked: list[str] = []
    skipped: list[str] = []

    for line in status_out.splitlines():
        if not line.strip():
            continue
        code = line[:2].strip()
        path = line[3:].strip()
        # 重命名格式是 ``R  old -> new``，取新路径
        if " -> " in path:
            path = path.split(" -> ", 1)[1].strip()
        if excluded(path, patterns):
            skipped.append(path)
            continue
        if code == "??":
            untracked.append(path)
        else:
            changed.append({"path": path, "status": code})

    # 已跟踪文件的行数统计（未跟踪文件没有 diff，统计不到）
    insertions = deletions = 0
    if changed:
        _, numstat, _ = run_git(["diff", "--numstat", "HEAD"], cwd=root, check=False)
        by_path: dict[str, tuple[int, int]] = {}
        for line in numstat.splitlines():
            parts = line.split("\t")
            if len(parts) != 3:
                continue
            ins, dels, path = parts
            try:
                by_path[path] = (int(ins), int(dels))
            except ValueError:
                continue  # 二进制文件是 ``-\t-\tpath``
        for item in changed:
            ins, dels = by_path.get(item["path"], (0, 0))
            item["insertions"], item["deletions"] = ins, dels
            insertions += ins
            deletions += dels

    # 已提交未推送的 commit
    _, unpushed, _ = run_git(["log", "--oneline", "origin/HEAD..HEAD"], cwd=root, check=False)
    commits = [l for l in unpushed.splitlines() if l.strip()]

    return {
        "changed": changed,
        "untracked": untracked,
        "excluded": skipped,
        "unpushed_commits": commits,
        "totals": {
            "changed": len(changed),
            "untracked": len(untracked),
            "insertions": insertions,
            "deletions": deletions,
            "commits": len(commits),
        },
    }


def suggest_subject(changes: dict[str, Any]) -> str:
    """根据改动路径拼一句描述草稿。

    不做「智能总结」——真正的语义描述应由 Agent 读代码后写。这里只给出
    一个结构化起点，避免从零开始：按改动最集中的顶层目录定 scope，
    再按文件数给出动作词。
    """
    paths = [c["path"] for c in changes["changed"]] + changes["untracked"]
    if not paths:
        return ""
    # 统计顶层目录
    buckets: dict[str, int] = {}
    for p in paths:
        top = p.split("/", 1)[0] if "/" in p else "(root)"
        buckets[top] = buckets.get(top, 0) + 1
    top_dir, top_n = max(buckets.items(), key=lambda kv: kv[1])

    # 动作词：全是新文件 = feat，有删改 = 看比例
    added = len(changes["untracked"])
    total = len(paths)
    if added == total:
        verb = "新增"
    elif added == 0:
        verb = "修改"
    else:
        verb = "新增与修改"

    return "%s(%s): %s %d 个文件" % ("feat" if added else "chore", top_dir, verb, total)


def push(
    *,
    message: str | None = None,
    summary_only: bool = False,
    include: tuple[str, ...] = (),
    remote: str = "origin",
    dry_run: bool = False,
) -> dict[str, Any]:
    """执行一次「摘要 → 提交 → 推送」，返回结构化结果。

    ``message`` 为空且不是 ``summary_only`` 时，直接报错——不猜描述，
    因为杰哥要求「每次都要生成对应描述」，调用方必须先读摘要再给文案。
    """
    result: dict[str, Any] = {"ok": False, "stage": "init", "steps": []}

    def step(name: str, **detail) -> None:
        result["steps"].append({"step": name, **detail})

    root = repo_root(Path.cwd())
    result["repo"] = str(root)

    branch = current_branch(root)
    if not branch:
        result["error"] = "处于分离头指针（detached HEAD），先切回分支再推送"
        return result
    result["branch"] = branch

    patterns = tuple(p for p in DEFAULT_EXCLUDES if p not in include)
    changes = collect_changes(root, patterns)
    result["changes"] = changes
    result["suggestion"] = suggest_subject(changes)
    step("scan", **changes["totals"])

    if summary_only:
        result.update({"ok": True, "stage": "summary"})
        return result

    if not changes["changed"] and not changes["untracked"] and not changes["unpushed_commits"]:
        result.update({"ok": True, "stage": "done", "note": "工作区干净且没有未推送的提交"})
        return result

    # ── 1. 推之前先对齐远端，避免 non-fast-forward ─────────────────
    result["stage"] = "sync"
    run_git(["fetch", remote, "--prune"], cwd=root, check=False)
    _, counts, _ = run_git(
        ["rev-list", "--left-right", "--count", "HEAD...%s/%s" % (remote, branch)],
        cwd=root,
        check=False,
    )
    parts = counts.split()
    behind = int(parts[1]) if len(parts) == 2 else 0
    step("sync", behind=behind)
    if behind > 0:
        if dry_run:
            result.update(
                {"ok": False, "stage": "sync", "error": "落后远端 %d 个提交；先运行 git_pull.py" % behind}
            )
            return result
        pull_res = pull_inline(root, remote=remote)
        result["pull"] = pull_res
        if not pull_res.get("ok"):
            result.update(
                {"ok": False, "stage": "pull", "error": "自动拉取失败：%s" % pull_res.get("error")}
            )
            return result
        step("auto-pull", behind=behind)

    # ── 2. 提交 ────────────────────────────────────────────────────
    has_work = bool(changes["changed"] or changes["untracked"])
    if has_work:
        if not message:
            result.update(
                {
                    "ok": False,
                    "stage": "commit",
                    "error": "缺少 --message：先跑 --summary 读改动，再写一条描述",
                }
            )
            return result
        result["stage"] = "commit"
        # 逐个 add，避免 ``git add -A`` 把排除项也带进去
        for path in [c["path"] for c in changes["changed"]] + changes["untracked"]:
            run_git(["add", "--", path], cwd=root, check=False)
        code, out, err = run_git(["commit", "-m", message], cwd=root, check=False)
        step("commit", returncode=code, output=(out or err).strip()[:200])
        if code != 0:
            result.update(
                {"ok": False, "stage": "commit", "error": (err or out).strip()[:400]}
            )
            return result
        result["commit_message"] = message
    else:
        step("commit", skipped=True, reason="没有待提交改动，只推已有的 commit")

    # ── 3. 推送 ────────────────────────────────────────────────────
    result["stage"] = "push"
    if dry_run:
        result.update({"ok": True, "stage": "dry-run", "note": "dry-run：未真正 push"})
        return result
    code, out, err = run_git(["push", remote, branch], cwd=root, check=False)
    step("push", returncode=code, output=(out or err).strip()[:200])
    if code != 0:
        result.update(
            {"ok": False, "stage": "push", "error": (err or out).strip()[:400]}
        )
        return result

    result["stage"] = "done"
    result["ok"] = True
    result["note"] = "已推送到 %s/%s" % (remote, branch)
    _, short, _ = run_git(["log", "--oneline", "-3"], cwd=root, check=False)
    result["recent"] = [l for l in short.splitlines() if l.strip()]
    return result


def pull_inline(root: Path, *, remote: str = "origin") -> dict[str, Any]:
    """在推送流程内部触发的拉取：备份 → stash → merge(-X ours) → stash pop。

    和 ``scripts/git_pull.py`` 同一套顺序；这里内联一份是为了让 ``push`` 单文件
    也能独立跑（不 require 同目录模块被 import 进来）。
    """
    out: dict[str, Any] = {"ok": False, "steps": []}

    def step(name: str, **detail) -> None:
        out["steps"].append({"step": name, **detail})

    branch = current_branch(root)
    backup = "backup-before-push-" + time.strftime("%Y%m%d-%H%M%S")
    run_git(["branch", backup], cwd=root, check=False)
    out["backup_branch"] = backup
    step("backup", branch=backup)

    dirty = bool(run_git(["status", "--porcelain"], cwd=root, check=False)[1].strip())
    if dirty:
        run_git(["stash", "push", "-u", "-m", "auto-push-" + time.strftime("%H%M%S")], cwd=root)
    step("stash", dirty=dirty)

    code, o, e = run_git(
        ["merge", "%s/%s" % (remote, branch), "-X", "ours", "--no-edit"], cwd=root, check=False
    )
    step("merge", returncode=code, output=(o or e).strip()[:200])
    if code != 0:
        run_git(["merge", "--abort"], cwd=root, check=False)
        if dirty:
            run_git(["stash", "pop"], cwd=root, check=False)
        out["error"] = (e or o).strip()[:300]
        return out

    if dirty:
        code2, o2, e2 = run_git(["stash", "pop"], cwd=root, check=False)
        if code2 != 0:
            for line in (o2 or e2).splitlines():
                if line.strip().startswith("both modified:"):
                    path = line.split(":", 1)[1].strip()
                    run_git(["checkout", "--theirs", "--", path], cwd=root, check=False)
                    run_git(["add", path], cwd=root, check=False)
        step("stash-pop", returncode=code2)

    out["ok"] = True
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python scripts/git_push.py",
        description="收集改动摘要 → 提交 → 推送（冲突以本地为准）",
    )
    parser.add_argument("--summary", action="store_true", help="只输出改动摘要，不提交不推送")
    parser.add_argument("-m", "--message", help="提交描述（必填，除 --summary）")
    parser.add_argument(
        "--include", action="append", default=[], help="解除某条排除规则，可重复"
    )
    parser.add_argument("--remote", default="origin", help="远端名，默认 origin")
    parser.add_argument("--dry-run", action="store_true", help="走完流程但不真正 push")
    parser.add_argument("--json", action="store_true", help="只输出 JSON")
    args = parser.parse_args(argv)

    try:
        result = push(
            message=args.message,
            summary_only=args.summary,
            include=tuple(args.include),
            remote=args.remote,
            dry_run=args.dry_run,
        )
    except Exception as exc:  # noqa: BLE001 — 顶层必须转成结构化失败
        result = {"ok": False, "stage": "exception", "error": "%s: %s" % (type(exc).__name__, exc)}

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print("=" * 66)
        print("ok      :", result.get("ok"))
        print("分支    :", result.get("branch"))
        if result.get("note"):
            print("说明    :", result["note"])
        if result.get("error"):
            print("错误    :", result["error"])
        if result.get("suggestion"):
            print("建议描述:", result["suggestion"])
        ch = result.get("changes") or {}
        if ch:
            t = ch.get("totals") or {}
            print(
                "改动    : 改 %s / 新 %s / +%s -%s / 未推提交 %s"
                % (
                    t.get("changed"),
                    t.get("untracked"),
                    t.get("insertions"),
                    t.get("deletions"),
                    t.get("commits"),
                )
            )
            for item in (ch.get("changed") or [])[:12]:
                print(
                    "  %-2s %-52s +%s -%s"
                    % (
                        item.get("status"),
                        item["path"][:52],
                        item.get("insertions", 0),
                        item.get("deletions", 0),
                    )
                )
            for path in (ch.get("untracked") or [])[:12]:
                print("  ?? %s" % path[:60])
            if ch.get("excluded"):
                print("已排除  : %d 项（%s）" % (
                    len(ch["excluded"]),
                    ", ".join(ch["excluded"][:4]),
                ))
        print("阶段    :")
        for s in result.get("steps") or []:
            detail = {k: v for k, v in s.items() if k != "step"}
            print("  %-14s %s" % (s["step"], json.dumps(detail, ensure_ascii=False)[:110]))
        print("=" * 66)
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
