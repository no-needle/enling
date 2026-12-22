"""Python 客户端：通过常驻 Node worker 调用原始 fbeZ Anti-Content 生成器。

示例：
    from pdd_anti_content import AntiContentGenerator

    gen = AntiContentGenerator()
    try:
        anti_content, server_time = gen.generate()
        # 请求头：{"Anti-Content": anti_content}
    finally:
        gen.close()
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Optional, Tuple


class AntiContentGenerator:
    def __init__(self, node_command: str = "node") -> None:
        cli = Path(__file__).with_name("cli.js")
        self._proc = subprocess.Popen(
            [node_command, str(cli), "--batch"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
            cwd=str(cli.parent.parent),
        )

    def generate(self, server_time: Optional[int] = None) -> Tuple[str, int]:
        if self._proc.poll() is not None:
            raise RuntimeError("Anti-Content worker has exited")
        assert self._proc.stdin is not None and self._proc.stdout is not None
        request = {} if server_time is None else {"server_time": int(server_time)}
        self._proc.stdin.write(json.dumps(request) + "\n")
        self._proc.stdin.flush()
        line = self._proc.stdout.readline()
        if not line:
            stderr = ""
            if self._proc.stderr is not None:
                stderr = self._proc.stderr.read()
            raise RuntimeError(f"Anti-Content worker returned no data: {stderr[:500]}")
        result = json.loads(line)
        if not result.get("ok"):
            raise RuntimeError(result.get("error") or "Anti-Content generation failed")
        return str(result["anti_content"]), int(result["server_time"])

    def close(self) -> None:
        if self._proc.poll() is None:
            if self._proc.stdin is not None:
                self._proc.stdin.close()
            try:
                self._proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._proc.kill()

    def __enter__(self) -> "AntiContentGenerator":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()
