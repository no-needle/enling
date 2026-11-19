# Review Package
BASE: ffbcef696d1023456890155e9350e708b72414d0
HEAD: 996ef11bd1fc8590c0ad95f66c33f664239835c4

## Commits
996ef11 chore: scaffold waai client package

## Diff Stat
 .env.example     |  5 +++++
 .gitignore       | 10 ++++++++++
 requirements.txt |  5 +++++
 bianjie/__init__.py |  5 +++++
 bianjie/__main__.py |  4 ++++
 5 files changed, 29 insertions(+)

## Full Diff
```diff
diff --git a/.env.example b/.env.example
new file mode 100644
index 0000000..10de1f4
--- /dev/null
+++ b/.env.example
@@ -0,0 +1,5 @@
+BIANJIE_USERNAME=
+BIANJIE_PASSWORD=
+BIANJIE_DEVICE_ID=
+BIANJIE_DOMAIN=waai.ecbis.cn
+BIANJIE_API_BASE=https://biprodapi.ecbis.cn/prod
\ No newline at end of file
diff --git a/.gitignore b/.gitignore
new file mode 100644
index 0000000..f65cf85
--- /dev/null
+++ b/.gitignore
@@ -0,0 +1,10 @@
+.env
+.venv/
+venv/
+__pycache__/
+*.py[cod]
+.pytest_cache/
+.mypy_cache/
+*.egg-info/
+dist/
+build/
\ No newline at end of file
diff --git a/requirements.txt b/requirements.txt
new file mode 100644
index 0000000..4a657a2
--- /dev/null
+++ b/requirements.txt
@@ -0,0 +1,5 @@
+requests>=2.31.0
+cryptography>=42.0.0
+python-dotenv>=1.0.0
+pytest>=8.0.0
+responses>=0.25.0
\ No newline at end of file
diff --git a/bianjie/__init__.py b/bianjie/__init__.py
new file mode 100644
index 0000000..f6e53bc
--- /dev/null
+++ b/bianjie/__init__.py
@@ -0,0 +1,5 @@
+"""WAAI API client package."""
+
+from .client import LoginError, BianjieClient
+
+__all__ = ["LoginError", "BianjieClient"]
\ No newline at end of file
diff --git a/bianjie/__main__.py b/bianjie/__main__.py
new file mode 100644
index 0000000..0ef3024
--- /dev/null
+++ b/bianjie/__main__.py
@@ -0,0 +1,4 @@
+from .cli import main
+
+if __name__ == "__main__":
+    raise SystemExit(main())
\ No newline at end of file
```
