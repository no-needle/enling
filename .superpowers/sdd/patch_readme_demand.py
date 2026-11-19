from pathlib import Path

p = Path(r"d:\spider\p1\README.md")
text = p.read_text(encoding="utf-8")
marker = "## 代码调用"
idx = text.find(marker)
if idx < 0:
    raise SystemExit("marker not found")
# insert demand section before 代码调用 if missing
if "## 词根需求归类" not in text:
    insert = """## 词根需求归类 / 词根分析（demand）

登录仍走 `biprodapi`；词根接口走 `biplugs`（`BIANJIE_PLUGS_BASE`）。成功时自动 AES 解密 `data`。

```bash
python -m bianjie demand root-list --platform TX --cate-id 50008163 --date 202410 --dates-type month --use-gpt 0 --first-cate-id 50008163
python -m bianjie demand keywords --platform TX --cate-id 50008163 --date 202410 --dates-type month --root 防晒
python -m bianjie demand goods-by-root --platform TX --cate-id 50008163 --month 2024-10 --dates-type month --root 防晒
python -m bianjie demand goods-by-keyword --platform TX --cate-id 50008163 --month 2024-10 --dates-type month --keyword 防晒霜
python -m bianjie demand goods-by-keyword --platform DY --cate-id 50008163 --start-date 202410 --end-date 202410 --days-type month --keyword 防晒霜
python -m bianjie demand pin --keyword 防晒
```

若账号无市场数据权限，接口会返回业务码 `100013`（CLI 非 0 退出），属服务端限制。

"""
    text = text[:idx] + insert + text[idx:]

old_mod = """| `bianjie/crypto.py` | AES 加密密码、RSA 生成 `access-referer` |
| `bianjie/client.py` | Session 登录与通用 GET/POST |
| `bianjie/cli.py` | 读 `.env` 做一次登录自检 |
| `bianjie/__main__.py` | 让 `python -m bianjie` 能启动 |"""
new_mod = """| `bianjie/crypto.py` | AES 加解密、RSA 生成 `access-referer` |
| `bianjie/client.py` | Session 登录、通用 GET/POST、`plugs_base` |
| `bianjie/demand.py` | 词根需求归类 / 词根分析 API |
| `bianjie/cli.py` | login / get / post / device / demand |
| `bianjie/__main__.py` | 让 `python -m bianjie` 能启动 |"""
if old_mod in text:
    text = text.replace(old_mod, new_mod, 1)

old_code = """print(client2.get(\"/auth/info\").json())
```"""
new_code = """print(client2.get(\"/auth/info\").json())

# 词根（打 plugs_base，data 已解密）
roots = client2.root_key_list(
    platform=\"TX\",
    cate_id=\"50008163\",
    date=\"202410\",
    dates_type=\"month\",
    use_gpt=0,
    first_cate_id=\"50008163\",
)
```"""
# file uses normal quotes
old_code = 'print(client2.get("/auth/info").json())\n```'
new_code = '''print(client2.get("/auth/info").json())

# 词根（打 plugs_base，data 已解密）
roots = client2.root_key_list(
    platform="TX",
    cate_id="50008163",
    date="202410",
    dates_type="month",
    use_gpt=0,
    first_cate_id="50008163",
)
```'''
if old_code in text and "root_key_list" not in text.split("## 代码调用", 1)[1].split("## 模块说明", 1)[0]:
    text = text.replace(old_code, new_code, 1)

p.write_text(text, encoding="utf-8")
print("patched")
