# Review Package
BASE: f0259f963fa49e9ac73ecae0c7d4030395a9a3de
HEAD: HEAD

## Commits
b31ead4 feat: add waai login CLI and README

## Diff Stat
 README.md   | 33 +++++++++++++++++++++++++++++++++
 bianjie/cli.py | 53 +++++++++++++++++++++++++++++++++++++++++++++++++++++
 2 files changed, 86 insertions(+)

## Full Diff
```diff
diff --git a/README.md b/README.md
new file mode 100644
index 0000000..c6e7482
--- /dev/null
+++ b/README.md
@@ -0,0 +1,33 @@
+# 边界BI（bianjie）Client
+
+Python 客户端：模拟 `waai.ecbis.cn` 登录，并复用 Cookie 请求业务接口。
+
+## 安装
+
+```bash
+python -m pip install -r requirements.txt
+cp .env.example .env
+```
+
+在 `.env` 填入：
+
+- `BIANJIE_USERNAME` 账号
+- `BIANJIE_PASSWORD` 明文密码
+- `BIANJIE_DEVICE_ID` 浏览器 `localStorage.__ignore_device_id` 或抓包值
+
+## 登录自检
+
+```bash
+python -m bianjie
+```
+
+## 代码调用
+
+```python
+from bianjie import BianjieClient
+
+client = BianjieClient()
+client.login(username, password, device_id)
+resp = client.get("/auth/info")
+print(resp.json())
+```
\ No newline at end of file
diff --git a/bianjie/cli.py b/bianjie/cli.py
new file mode 100644
index 0000000..42a81c5
--- /dev/null
+++ b/bianjie/cli.py
@@ -0,0 +1,53 @@
+from __future__ import annotations
+
+import os
+import sys
+
+from dotenv import load_dotenv
+
+from .client import LoginError, BianjieClient
+
+
+def _require_env(name: str) -> str:
+    value = os.getenv(name, "").strip()
+    if not value:
+        raise SystemExit(f"missing required env: {name}")
+    return value
+
+
+def _mask_token(token: str | None) -> str:
+    if not token:
+        return "(none)"
+    if len(token) <= 12:
+        return "***"
+    return f"{token[:6]}...{token[-6:]}"
+
+
+def main() -> int:
+    load_dotenv()
+    username = _require_env("BIANJIE_USERNAME")
+    password = _require_env("BIANJIE_PASSWORD")
+    device_id = _require_env("BIANJIE_DEVICE_ID")
+    domain = os.getenv("BIANJIE_DOMAIN", "waai.ecbis.cn").strip() or "waai.ecbis.cn"
+    api_base = os.getenv("BIANJIE_API_BASE", "https://biprodapi.ecbis.cn/prod").strip()
+
+    client = BianjieClient(domain=domain, api_base=api_base)
+    try:
+        body = client.login(username, password, device_id)
+    except LoginError as exc:
+        print(f"login failed code={exc.code} content={exc.content} trace={exc.trace}", file=sys.stderr)
+        return 1
+    except Exception as exc:  # noqa: BLE001
+        print(f"login error: {exc}", file=sys.stderr)
+        return 1
+
+    print(
+        "login ok "
+        f"code={body.get('code')} domain={body.get('domain')} "
+        f"trace={body.get('trace')} token={_mask_token(client.token)}"
+    )
+    return 0
+
+
+if __name__ == "__main__":
+    raise SystemExit(main())
\ No newline at end of file

```
