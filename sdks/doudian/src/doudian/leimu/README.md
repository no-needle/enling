# 抖店类目属性模板

把**中文类目**解析成抖店叶子类目 ID，再从实时 `getSchema` 响应提取类目属性，保存原始 JSON 并生成 Excel 属性模板。

从仓库根目录运行 `python -m doudian leimu --help`。类目模板是抖店本地子命令，不会随上架或审核任务自动执行。已有设备请把原类目目录中的配置迁到 config/doudian/leimu/.env，把输出迁到 platforms/doudian/leimu/output，或继续用 DOUYIN_LEIMU_OUTPUT_DIR 指向原有输出目录，便于复用缓存。

## 复用链路

```text
中文类目（完整路径或短路径）
  ├─ 一至二级：doudian.publish.category.search_category → 唯一命中才自动选叶子
  └─ 三至四级：doudian.publish.category.resolve_category_by_names → 逐级类目接口
          ↓
  叶子 category_id
          ↓
doudian.publish.sign.get_schema_via_browser
  POST /product/tproduct/getSchema（发布页同步 XHR 现签）
          ↓
data.model.category_properties.items（属性、必填、枚举、自定义、扩展）
          ↓
原始 JSON：output/data/schemas/<leaf_id>.json
单类目模板：output/templates/<类目路径>__<leaf_id>.xlsx
批量汇总：output/属性模板汇总.xlsx
```

本工具只读取属性定义，**不提交商品、不调用 `addWithSchema`**。`getSchema` 的签名绑定当次请求，仍复用 `doudian` 发布页现签，不另写一套签名算法。认证沿用现有 `DoudianPublishBrowser` / `ensure_login` 与统一自动化 Chrome，不在新目录新建浏览器 profile。

## 安装与配置

根目录安装依赖（本工具新增 `openpyxl` 用于生成/读取 Excel）：

```powershell
pip install -r requirements.txt
```

浏览器、登录、Session 复用抖店已有配置：

1. 仓库根 `.env` 或 `config/doudian/.env` 配置 Chrome/CDP、接码等既有项，例如 `DOUDIAN_CHROME_CDP=http://127.0.0.1:9222`。
2. 已登录过时直接复用 `runtime/doudian/.doudian_session.json` 与自动化 Chrome；首次或 Cookie 失效时复用抖店登录/选店流程。
3. 多店铺可传 `--shop "店铺名"`，或设 `DOUDIAN_PUBLISH_SHOP`；省略时用当前登录店铺。
4. 可选本工具 `.env`（参照 `.env.example`）配置默认输出目录 `DOUYIN_LEIMU_OUTPUT_DIR`。

```powershell
# 可选：本工具配置
Copy-Item config/doudian/leimu/.env.example config/doudian/leimu/.env
```

## 一键运行

所有命令在仓库根执行。

```powershell
# 1) 单个完整中文路径
python -m doudian leimu -c "服装 > 女装 > 连衣裙"

# 2) 短路径：只在唯一叶子命中时自动选定，歧义时列出候选并失败
python -m doudian leimu -c "女装 > 连衣裙"

# 3) 批量 TXT 或 JSON
python -m doudian leimu -f platforms/doudian/leimu/categories.example.txt
python -m doudian leimu -f platforms/doudian/leimu/categories.example.json

# 4) 全量可用叶子：首次遍历并导出目录，每个类目生成模板；中断后重启自动续跑
python -m doudian leimu --all

# 5) 只导出全量中文类目目录，不请求属性
python -m doudian leimu --all --catalog-only

# 6) 忽略已有属性缓存，全部重新抓取；目录缓存需要更新时同理
python -m doudian leimu -c "服装 > 女装 > 连衣裙" --refresh
python -m doudian leimu --all --refresh-catalog

# 7) 指定输出目录、店铺、请求上下文与节流
python -m doudian leimu -c "服装 > 女装 > 连衣裙" `
  --output-dir D:\data\doudian\leimu `
  --shop "示例店铺" --title "示例商品" --interval 1.2

# 8) 飞书自动同步：筛选抖音且属性模版表为空的源记录 → 抓属性 → 建表 → 回填链接
python -m doudian leimu --feishu-sync

# 先只处理 1 条做小批量验证；下一次运行自动处理剩余为空记录
python -m doudian leimu --feishu-sync --feishu-limit 1
```

### 拼多多自动同步

拼多多使用同一张源表，但只筛选 `销售渠道=拼多多` 且 `属性模版表` 为空的记录；目标模板表放在现有拼多多链接指向的独立空间：

`https://waibabymother.feishu.cn/base/ItTIbpU0OacnpBs7w0acUtzbnlc`

```powershell
# 先确认拼多多账号独立 Chrome 已启动并登录
python -m pdd session launch-chrome --account "pdd_哇爱旗舰店" --port 9223

# 处理全部拼多多缺失类目
python -m doudian leimu --pdd-sync

# 小批量验证
python -m doudian leimu --pdd-sync --pdd-limit 1

# 仅抓取并保存本地 JSON/Excel，不写飞书表、不回填链接
python -m doudian leimu --pdd-sync --pdd-crawl-only

# 指定账号/CDP；异常时可直接传已有商品上下文
python -m doudian leimu --pdd-sync --pdd-account "pdd_哇爱旗舰店" --pdd-cdp "http://127.0.0.1:9223"
python -m doudian leimu --pdd-sync --pdd-goods-id 123 --pdd-commit-id 456
```

> 拼多多模板空间的飞书应用需要「可编辑/可管理」文档权限；仅有阅读权限时，接口会返回 91403 Forbidden，源表链接保持为空。

拼多多同步规则：

1. 复用 `pdd.category_online.resolve_online` 线上解析中文路径；路径失效时只在同一一级类目下按旧叶子名唯一匹配（例如旧“洗发帽”定位到“婴童洗浴>洗发帽”）。
2. 复用 `pdd.attr.fetch_template`（`/draco-ms/mms/template/mall`）。从当前店铺已有在售商品或草稿取 `goods_id`/`goods_commit_id` 作为模板上下文，通过独立拼多多 Chrome 采集 `anti-content`；不需要为该步骤新建商品。
3. 目标空间沿用现有拼多多模板表的关联基础表：
   - 产品简称__ → `tbldHlBahHbCAwCM`
   - 销售渠道 → `tbljETsDaMWB4izM`
   - 渠道类目 → `tbluVkEIV3vTqkmm`
4. 表名遵循拼多多现有规则：删除类目名中的斜杠、空格后加 `_拼多多`（例如 `乳牙刷/训练牙刷/护齿牙刷` → `乳牙刷训练牙刷护齿牙刷_拼多多`）。
5. 属性映射：`control_type=1` 单选、`2` 多选、`0` 且 `value_type=1` 数字、成分表 `18` 及日期 `5` 等其他类型为文本；必填字段名加 `*`；选项取 `values.content[].value` 并去重。
6. 同样使用公式 `属性模版名称 = 产品简称__ & "_" & 销售渠道 & "_" & 渠道类目 & "_" & 自动编号`，源表回填 `{"link": URL, "text": 表名}`，建表失败或源链接冲突时不覆盖。
7. 本地 CSV/Excel 与原始模板保存到 `output/pdd_templates/`、`output/data/pdd_schemas/`；运行报告在 `output/reports/pdd_feishu_sync_report.json`。
8. 某条源类目已不是平台叶子且旧路径无唯一匹配时，该记录保留为空并在报告中给出失败原因，避免把错误类目的属性模板挂到源记录上。

### 飞书自动同步

固定读写以下两张表：

- 源表：`https://waibabymother.feishu.cn/base/KSnEbQ4cZaovTUsTIdocLYqhnJc?table=tbl5YuGCyGjrC7DS`
  （所有记录均读取后按 `销售渠道=抖音` 且 `属性模版表` 为空筛选，不依赖手工视图）。
- 目标空间：`https://waibabymother.feishu.cn/base/MPM2bmAuZaeQpys4JtMc5cA4ncg`

同步规则：

1. 解析源表类目中文路径并调用抖店 `getSchema`，仍保存本地 Excel/JSON 模板。
2. 在目标空间新建或复用表名：常规为 `<渠道类目>_抖音`，斜杠改为下划线；源表“渠道类目”与叶子层级明显不一致时使用解析后的叶子名（例如记录 00272 使用“护垫_抖音”）。
3. 参考现有 36 张抖音属性模板表建立字段：
   - `属性模版名称`：公式字段，组合 `产品简称__ & "_" & 销售渠道 & "_" & 渠道类目 & "_" & 自动编号`，前三项为空时返回空字符串；
   - `产品简称__`、`销售渠道`、`渠道类目`：单向关联到目标空间对应基础表；
   - `自动编号`：创建日期 `yyyyMMdd` + 两位自增数字；
   - 类目属性：必填名带 `*`；平台 `select` → 单选、`multi_select` → 多选、文本与 `measure`/`multi_value_measure` → 多行文本；选项去重后写入单选/多选字段。
4. 新建表默认视图名“表格”，初始不写产品记录（现有抖音模板表存在多张 0 行表，链接指向表本身）；类目属性和关联字段完整落盘后再回填源表。
5. 回填前回读源记录，只写仍为抖音且链接为空的记录；已有同一目标表链接视为完成，已有其它非空链接则报错保留，不覆盖。
6. 建表/字段/公式失败不会回填链接；重跑按表名复用并补齐缺失字段，重复源记录归并到同一张表。报告保存在 `output/reports/feishu_sync_report.json`，原始待处理定位快照保存在 `output/data/feishu_source_snapshot.json`。

飞书凭据复用根 `.env` 的 `FEISHU_APP_ID` / `FEISHU_APP_SECRET`；应用身份需对两块多维表有读取、编辑和管理权限。

### 输入格式

- `-c/--category` 可重复；分隔符优先 `>` / `＞` / `→`，没有这些符号时兼容 `/`。类目名本身含 `/` 时改用 `levels` 数组，或仍用 `>` 分隔层级。
- `-f/--file` 可重复：
  - UTF-8 TXT：一行一个类目，忽略空行和 `#` 开头注释；
  - JSON：数组或 `{"categories": [...]}`，元素可为路径字符串、levels 数组，或 `{"category": "..."}` / `{"levels": [...]}`。

### 请求上下文

抖店 `getSchema` 可能需要商品标题和主图上下文，且会影响预填值/枚举结果。本工具默认使用 `--title "属性模板采集"` 和空图；某些类目若需要主图，可传已有公网可访问的外部图片链接作为请求上下文：

```powershell
python -m doudian leimu -f categories.txt --title "实际商品标题" --image-url "https://example.test/main.jpg"
```

应用不会上传该 URL 对应的本地文件。模板反映的是**当前登录店铺、当前类目和传入请求上下文**下平台返回的定义；上架前以实际商品发布页重新核对为准。

## 输出结构

```text
platforms/doudian/leimu/output/
  属性模板汇总.xlsx
  templates/
    <类目路径>__<叶子ID>.xlsx
  data/
    category_catalog.json
    schemas/
      <叶子ID>.json
  reports/
    last_run_report.json
```

### 单类目工作簿

- **填写模板**：一行一个属性。列含序号、属性 ID、名称、属性分组、必填、平台类型、控件类型、是否多选、可自定义、最大数量、最大长度、平台预填值、可选值名称、属性说明、平台提示、平台状态、规则原字段、空白“填写值”、完整定义 JSON、限制信息原字段。必填行黄色底色。
- **选项明细**：普通枚举逐项展开；嵌套选项通过“父级选项路径”保留层级；`multi_value_measure` 等度量属性的 `additions.measure_templates[].value_modules[].value_options` 枚举同样展开，并用“选项来源”保留模板/模块 ID。真实响应里的 `rules`（如 `max_input_num`）和 `placeholder`、`required_tips`、`available/disabled/hidden` 也会整理到模板列中，完整原字段仍保留在完整定义 JSON。
- **类目信息**：输入/标准路径、各级 ID、叶子 ID、抓取时间、属性/必填/选项计数、请求标题和图片上下文、原始 Schema 文件路径。接口返回的 token 等上下文字段只存在于忽略提交的原始 Schema 文件，不写入信息页或日志。

### 批量汇总工作簿

- **类目汇总**：本次输入的成功、缓存复用、失败状态及属性数量、文件路径和错误；
- **属性汇总**：跨类目属性大表，可按属性名/必填筛选；
- **失败记录**：只列失败类目和错误，便于修正后重试。

### 缓存与续跑

- 成功类目按叶子 ID 保存 `data/schemas/<leaf_id>.json`，同时生成稳定命名单类目模板。
- 再次运行默认复用已有成功缓存（状态“复用缓存”），只读加载已有 Schema/工作簿，不重写单类目文件；失败类目会重试。
- 缓存命中的工作簿与 Schema 都需存在且时间一致；若上次 Schema 已更新而工作簿保存失败，会按下一次抓取/重建处理。
- `--refresh` 忽略属性缓存重新取数；`--refresh-catalog` 忽略全量类目目录缓存。
- 退出码：`0` 表示本次全部成功/缓存复用；`1` 表示存在失败；`2` 表示 CLI 参数/输入清单错误；`130` 表示用户中断。

## 测试

```powershell
python -m pytest platforms/doudian/leimu/tests -q
```

测试用内存响应和临时目录，不启动浏览器、不访问外网。

## 依赖说明

| 库 | 用途 |
|----|------|
| `openpyxl` | 在 `platforms/doudian/leimu/excel.py`、`pdd_sync.py` 创建、格式化并重新读取属性模板工作簿 |
| `requests` / `python-dotenv` / `playwright` | 通过现有 `doudian` 客户端、环境加载、浏览器登录和发布页现签复用 |

## 已知边界

- 一至二级名称搜索结果必须唯一；同名类目请写全路径。三至四级严格按路径逐级匹配。
- “全部类目”遍历沿用发布页可用类目接口；返回范围取决于当前登录店铺/账号可见类目和平台接口状态。单分支失败会记入 `category_catalog.json` 的 `errors`，其它分支继续。
- `getSchema` 是实时接口：店铺变化、类目改版、主图、标题或平台灰度都可能改变属性，缓存是便于续跑的本地快照。
- 工作簿中完整定义/原始选项 JSON 超过 Excel 单元格上限时会截断显示；完整响应以原始 Schema 文件为准。
