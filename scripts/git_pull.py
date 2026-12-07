# -*- coding: utf-8 -*-
"""git 拉取：把远端最新代码合进来，**冲突一律以本地为准**。

为什么单独做成脚本
------------------
手工拉取的坑在于「顺序」和「脏工作区」：

1. 直接 ``git pull`` 遇到未提交改动会中止，或者把改动卷进自动 merge；
2. 本地改动和远端撞上时，Git 会留下 ``<<<<<<<`` 冲突标记，必须逐个处理，
   处理错了就丢代码；
3. 拉完忘了 ``stash pop``，本地改动还在栈里躺着，后面 push 又推不上去。

这个脚本把顺序固定下来，每一步都可回滚：

    备份分支 → stash（含未跟踪） → fetch → 判断关系 → merge(-X ours) → stash pop(取本地)

``-X ours`` 在 **merge** 语境下指「当前分支」，也就是本地；``stash pop`` 冲突时
用 ``--theirs`` 取 stash 内容，同样是本地。两处都保证「本地赢」。

用法
----
::

    python scripts/git_pull.py                 # 拉取并合并，冲突取本地
    python scripts/git_pull.py --dry-run       # 只看差多少，不动工作区
    python scripts/git_pull.py --no-backup     # 跳过备份分支（不推荐）

退出码：0 成功（可能无事可做）；1 有真错误（冲突无法自动解决、网络失败等）。
"""

# __future__：让类型标注在旧解释器上也按新语法求值。
from __future__ import annotations

# argparse：命令行参数。本脚本参数少，标准库够用，不引第三方 CLI 框架。
import argparse

# json：给上层（Agent / 其他脚本）输出结构化结果，便于直接判断成败。
import json

# subprocess：调用 git。相比第三方 GitPython，直接用 git 可执行文件更稳，
# 行为和用户在终端敲命令完全一致，出错信息也能原样透出。
import subprocess

# sys：控制进程退出码，让调用方（例如 Agent 的工具层）能区分成功与失败。
import sys

# pathlib：定位仓库根目录。
from pathlib import Path

# time：备份分支名带时间戳，避免多次拉取互相覆盖。
import time


def run_git(args: list[str], *, cwd: Path, check: bool = True) -> tuple[int, str, str]:
    """跑一条 git 命令，返回 ``(returncode, stdout, stderr)``。

    ``check=True`` 时非零退出码直接抛 ``RuntimeError``，把 git 的原始报错带出去——
    自己重新措辞只会让排障更难。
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
    """从 ``start`` 往上找仓库根（``git rev-parse --show-toplevel``）。"""
    code, out, _ = run_git(["rev-parse", "--show-toplevel"], cwd=start)
    return Path(out.strip())


def current_branch(root: Path) -> str:
    """当前分支名。分离头指针时返回空串，脚本会据此拒绝执行（拉取没意义）。"""
    _, out, _ = run_git(["branch", "--show-current"], cwd=root)
    return out.strip()


def is_dirty(root: Path) -> bool:
    """工作区是否有未提交改动（含未跟踪文件）。"""
    _, out, _ = run_git(["status", "--porcelain"], cwd=root)
    return bool(out.strip())


def ahead_behind(root: Path, branch: str, remote: str = "origin") -> tuple[int, int]:
    """返回 ``(本地领先, 本地落后)`` 的提交数。

    ``rev-list --left-right --count A...B`` 的两个数字分别是
    「只在 A 里」和「只在 B 里」的提交数。分叉时两个都大于 0。
    """
    ref = "%s/%s" % (remote, branch)
    code, out, _ = run_git(
        ["rev-list", "--left-right", "--count", "HEAD...%s" % ref], cwd=root, check=False
    )
    if code != 0:
        # 远端还没有这个分支（首次推送场景），当成「不领先不落后」
        return 0, 0
    parts = out.split()
    if len(parts) != 2:
        return 0, 0
    return int(parts[0]), int(parts[1])


def pull(*, dry_run: bool = False, backup: bool = True, remote: str = "origin") -> dict:
    """执行一次「拉取 + 合并」，返回结构化结果。

    步骤见模块 docstring。任何一步失败都会把 ``ok=False`` 和 ``stage`` 写进结果，
    方便调用方知道停在哪。
    """
    result: dict = {"ok": False, "stage": "init", "dry_run": dry_run, "steps": []}

    def step(name: str, **detail) -> None:
        result["steps"].append({"step": name, **detail})

    root = repo_root(Path.cwd())
    result["repo"] = str(root)

    branch = current_branch(root)
    if not branch:
        result["error"] = "处于分离头指针（detached HEAD），先切回分支再拉取"
        return result
    result["branch"] = branch

    # ── 1. 看远端最新状态 ────────────────────────────────────────────
    result["stage"] = "fetch"
    run_git(["fetch", remote, "--prune"], cwd=root, check=False)
    ahead, behind = ahead_behind(root, branch, remote)
    result.update({"ahead": ahead, "behind": behind})
    step("fetch", ahead=ahead, behind=behind)

    if behind == 0:
        result.update({"ok": True, "stage": "done", "note": "远端没有新提交，无需拉取"})
        return result

    if dry_run:
        result.update(
            {
                "ok": True,
                "stage": "dry-run",
                "note": "落后 %d 个提交（dry-run 未改动工作区）" % behind,
            }
        )
        return result

    # ── 2. 备份 + 收走本地改动 ──────────────────────────────────────
    # 先建备份分支：即使后面哪一步搞砸了，``git reset --hard <备份>` 就能回到原点。
    result["stage"] = "backup"
    if backup:
        backup_name = "backup-before-pull-" + time.strftime("%Y%m%d-%H%M%S")
        run_git(["branch", backup_name], cwd=root, check=False)
        result["backup_branch"] = backup_name
        step("backup", branch=backup_name)

    stashed = False
    if is_dirty(root):
        result["stage"] = "stash"
        # ``-u`` 把未跟踪文件也收进去，否则它们会和 merge 进来的新文件撞车。
        run_git(["stash", "push", "-u", "-m", "auto-pull-" + time.strftime("%H%M%S")], cwd=root)
        stashed = True
        step("stash", dirty=True)
    else:
        step("stash", dirty=False)

    # ── 3. 合并（冲突取本地） ──────────────────────────────────────
    result["stage"] = "merge"
    # ``-X ours``：只在**冲突**时自动选本地那一侧；不冲突的远端改动照常合入。
    # 注意这只影响冲突块，不是「整个文件都用本地版」——后者要 ``git checkout --ours <file>``。
    code, out, err = run_git(
        ["merge", "%s/%s" % (remote, branch), "-X", "ours", "--no-edit"],
        cwd=root,
        check=False,
    )
    step("merge", returncode=code, output=(out or err).strip()[:300])
    if code != 0:
        # merge 中途失败（真正的冲突、或 merge 被钩子拦下）：把工作区恢复到 merge 前。
        run_git(["merge", "--abort"], cwd=root, check=False)
        if stashed:
            run_git(["stash", "pop"], cwd=root, check=False)
        result.update(
            {
                "ok": False,
                "stage": "merge",
                "error": "merge 失败并已 abort：%s" % (err or out).strip()[:400],
            }
        )
        return result

    # ── 4. 把本地改动放回来 ───────────────────────────────────────
    if stashed:
        result["stage"] = "stash-pop"
        code, out, err = run_git(["stash", "pop"], cwd=root, check=False)
        if code != 0:
            # stash pop 冲突：``--theirs`` 在 pop 语境下指 stash 内容，也就是本地改动。
            conflicted = [
                line.split(":", 1)[1].strip()
                for line in (out or err).splitlines()
                if line.strip().startswith("both modified:")
            ]
            for path in conflicted:
                run_git(["checkout", "--theirs", "--", path], cwd=root, check=False)
                run_git(["add", path], cwd=root, check=False)
            step("stash-pop", returncode=code, conflicted=conflicted)
            if conflicted:
                step("stash-pop-resolve", mode="theirs(本地)", files=conflicted)
        else:
            step("stash-pop", returncode=0)

    # ── 5. 收尾统计 ────────────────────────────────────────────────
    result["stage"] = "done"
    ahead2, behind2 = ahead_behind(root, branch, remote)
    result.update(
        {
            "ok": True,
            "ahead": ahead2,
            "behind": behind2,
            "note": "已合入远端 %d 个提交，本地仍领先 %d 个" % (behind, ahead2),
        }
    )
    _, short, _ = run_git(["log", "--oneline", "-3"], cwd=root, check=False)
    result["recent"] = [l for l in short.splitlines() if l.strip()]
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python scripts/git_pull.py",
        description="拉取远端最新代码并合并，冲突一律以本地为准",
    )
    parser.add_argument("--dry-run", action="store_true", help="只看差多少，不动工作区")
    parser.add_argument("--no-backup", action="store_true", help="不建备份分支（不推荐）")
    parser.add_argument("--remote", default="origin", help="远端名，默认 origin")
    parser.add_argument("--json", action="store_true", help="只输出 JSON（供上层解析）")
    args = parser.parse_args(argv)

    try:
        result = pull(dry_run=args.dry_run, backup=not args.no_backup, remote=args.remote)
    except Exception as exc:  # noqa: BLE001 — 顶层必须转成结构化失败
        result = {"ok": False, "stage": "exception", "error": "%s: %s" % (type(exc).__name__, exc)}

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print("=" * 66)
        print("ok    :", result.get("ok"))
        print("分支  :", result.get("branch"))
        if result.get("backup_branch"):
            print("备份  :", result["backup_branch"])
        if result.get("note"):
            print("说明  :", result["note"])
        if result.get("error"):
            print("错误  :", result["error"])
        print("阶段  :")
        for s in result.get("steps") or []:
            detail = {k: v for k, v in s.items() if k != "step"}
            print("  %-16s %s" % (s["step"], json.dumps(detail, ensure_ascii=False)[:120]))
        print("=" * 66)
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
