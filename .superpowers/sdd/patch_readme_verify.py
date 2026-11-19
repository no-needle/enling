from pathlib import Path

p = Path(r"d:\spider\p1\README.md")
text = p.read_text(encoding="utf-8")
if "verify dy-root" not in text:
    marker = "## 词根需求归类 / 词根分析（demand）"
    insert = """## 单条验证（抖音词根，不写飞书）

手动配置一个类目 + 一种需求类型，接口拉词根并本地筛选后打关键词（对齐影刀主数据链路，不做全量循环）。

```bash
python -m bianjie login
python -m bianjie verify dy-root --cate-id <叶子> --first-cate-id <一级> --date 20241101 --dates-type week --demand-type 定制需求 --max-roots 5 --out verify_out.json
```

也可用环境变量 `BIANJIE_VERIFY_*`（见 `.env.example`）。若筛不到词根，输出里的 `sample_field_names` 可用来补 `--demand-id`。

## 飞书多维表公共库

```bash
# .env 配置 FEISHU_APP_ID / FEISHU_APP_SECRET 后自检
python -m feishu list-records --app-token <app_token> --table-id <table_id> --max-pages 1
```

代码：`from feishu import BitableClient`。词根任务写表尚未接入。

"""
    if marker not in text:
        raise SystemExit("marker missing")
    text = text.replace(marker, insert + marker, 1)

# module table
old = "| `bianjie/cli.py` | login / get / post / device / demand |"
# may already say bianjie from rename
if "| `feishu/` |" not in text:
    # find module section
    needle = "| `bianjie/__main__.py` |"
    idx = text.find(needle)
    if idx < 0:
        # try after rename variants
        for n in [
            "| `bianjie/cli.py` | login / get / post / device / demand |\n| `bianjie/__main__.py` | 让 `python -m bianjie` 能启动 |",
            "| `waai/__main__.py` |",
        ]:
            pass
    # append feishu row after cli row if present
    row = "| `bianjie/cli.py` | login / get / post / device / demand |"
    if row in text and "| `feishu/` |" not in text:
        text = text.replace(
            row,
            row
            + "\n| `bianjie/verify.py` | DY 单类目词根+关键词验证编排 |\n| `feishu/` | 飞书多维表公共库（鉴权 + CRUD） |",
            1,
        )

p.write_text(text, encoding="utf-8")
print("ok")
