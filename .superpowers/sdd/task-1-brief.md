### Task 1: 项目脚手架与依赖

**Files:**
- Create: `requirements.txt`
- Create: `.gitignore`
- Create: `.env.example`
- Create: `bianjie/__init__.py`
- Create: `bianjie/__main__.py`

**Interfaces:**
- Consumes: 无
- Produces: 可安装依赖；包入口 `python -m bianjie` 可解析到 `__main__`

- [ ] **Step 1: 写入依赖文件**

```text
requests>=2.31.0
cryptography>=42.0.0
python-dotenv>=1.0.0
pytest>=8.0.0
responses>=0.25.0
```

保存为 `requirements.txt`。

- [ ] **Step 2: 写入 `.gitignore`**

```text
.env
.venv/
venv/
__pycache__/
*.py[cod]
.pytest_cache/
.mypy_cache/
*.egg-info/
dist/
build/
```

- [ ] **Step 3: 写入 `.env.example`**

```env
BIANJIE_USERNAME=
BIANJIE_PASSWORD=
BIANJIE_DEVICE_ID=
BIANJIE_DOMAIN=waai.ecbis.cn
BIANJIE_API_BASE=https://biprodapi.ecbis.cn/prod
```

- [ ] **Step 4: 创建最小包入口**

`bianjie/__init__.py`:

```python
"""WAAI API client package."""

from .client import LoginError, BianjieClient

__all__ = ["LoginError", "BianjieClient"]
```

`bianjie/__main__.py`:

```python
from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
```

（此时 `cli.py` 尚未实现；Task 4 补齐前 `python -m bianjie` 会 ImportError，属预期。）

- [ ] **Step 5: 安装依赖**

Run: `python -m pip install -r requirements.txt`  
Expected: 安装成功，无报错

- [ ] **Step 6: Commit（若已有 git 且用户要求）**

```bash
git add requirements.txt .gitignore .env.example bianjie/__init__.py bianjie/__main__.py
git commit -m "chore: scaffold waai client package"
```

否则跳过。

---
