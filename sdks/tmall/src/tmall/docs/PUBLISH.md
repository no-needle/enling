# 天猫纯接口上架（仓库草稿 / 正式上架）

对齐影刀 JYD-SJ101 主链业务步骤，**不点 UI 表单**：飞书参数（含关联规格表）→
类目 API → `publish.htm` schema → 传图 → 组 `formValues` → `submit.htm`。

生产任务由独立 Windows Worker 上的 `python -m scheduler` 执行。Worker 经 恩零 生产 HTTPS 入口领单，在本地维护 Chrome 和店铺 Session，并通过业务 MySQL 完成短信回退接码及正式上架结果写入。任务事件由 恩零 Server 转发。 [生产入口](https://taskhub.waai.space/) · [恩零 Docker 部署手册](../../../docs/恩零环境安装与部署.md#server)

| `submit_mode` | 行为 |
|---------------|------|
| `formal`（默认） | `shelfTime.type=0` + `POST /tmall/submit.htm`（立即上架） |
| `warehouse_draft` | `shelfTime.type=2` + `POST /tmall/submit.htm?submitType=draft`（保存仓库草稿） |

飞书 prepare（`platform=tmall`）会展开关联 **属性模版表 / 规格模版**（复用抖店
`DoudianFeishuLoader`），得到真实 `上架属性` + `规格模板_list`（价格/现货库存）。

## 任务

在 Worker 仓库根目录复制 [上架任务样例](../../../applications/tmall_publish/jobs/tmall_publish.example.json)，填入测试商品 `record_id` 和对应店铺资料。样例设置的是 `formal`。草稿联调时，先把本地任务的 `payload.submit_mode` 改为 `warehouse_draft`。保存草稿仍会实际上传素材并向平台写入草稿。

```powershell
Copy-Item applications/tmall_publish/jobs/tmall_publish.example.json applications/tmall_publish/jobs/tmall_publish.local.json
# 编辑本地 JSON 后运行
python -m taskhub_sdk applications/tmall_publish/jobs/tmall_publish.local.json
```

正式发布使用 `submit_mode=formal`。只传 `record_id` 时，应用内部仍会准备飞书商品字段。

### 调度上下游（恩零）

1. 管理页启用 `tmall_publish`（网关启动会补登记）与 `feishu_prepare_product`
2. 「任务」新建：应用选 **天猫上架**，上游选 **飞书上架数据准备**
3. 下游建议：`submit_mode=formal`、`update_feishu=true`、`use_probe_defaults=false`
4. 在独立 Windows Worker 运行 `python -m scheduler`

协议：上游 `result.task_param` → 下游 `payload.task_param`。  
信封示例见 [飞书准备后正式发布](../../../applications/feishu_prepare_product/jobs/tmall_prepare_then_publish.example.json)。

调度器也可直接投递 `job=tmall_publish` 并提供业务 `payload`。

### 入参

| 字段 | 说明 |
|------|------|
| `task_params` / `task_param` | 飞书 prepare 字段；优先于 record_id |
| `record_id` | 缺 task_params 时拉 `feishu_prepare_product`（platform=tmall） |
| `submit_mode` | `formal`（默认）或 `warehouse_draft` |
| `update_feishu` | 有 `record_id` 默认开启。正式成功回写状态、商品 ID、链接及时间，草稿成功只更新备注。 |
| `write_db` | 默认 true；**正式**上架成功后写 MySQL（对齐影刀 process33 / 抖店） |
| 滑块/x5sec | 提交或登录出现人机时**阻塞**；控制台输入 `continue` 解阻后可重试（`TMALL_CAPTCHA_WAIT`） |
| 节奏等待 | 目标单次正式约 3 分钟：张间 3–6s；传图后 40–60s 再提交；正式成功后再等 40–60s 回报（`TMALL_*` / `payload.anti_risk`；草稿默认可跳过长等待） |
| `cat_id` / 飞书 `天猫类目ID` 等 | 可选，跳过类目递归（直传叶子）；缺则按「完整类目」路径解析 |
| `prepared_upstream_task_id` | 上游飞书准备写入；有则强制用 `task_param` |
| `use_probe_defaults` | 默认 false；仅本色刀纸缺规格时的联调假数据 |
| `ensure_login` / `export_session` | 默认 true；有 Session 可关 |
| `preview_draft` | 默认 true，先打 previewDraftSubmit |
| `result_path` | 默认 `logs/tmall_publish_result.json` |

无 `task_params` / `record_id` 时回退一期骨架：登录 → Session → 开类目页。

### 成功态

- 草稿：`status=仓库草稿`，`auctionStatus≈-5`
- 正式：`status=已上架`，`auctionStatus≈0`，飞书「上架状态=已上架」+「商品ID」

### 飞书回写字段

正式成功回写 `上架状态`、`商品ID`、`商品链接`（`https://detail.tmall.com/item.htm?id=…`）、`备注` 和 `上架时间`。仓库草稿成功时只在 `备注` 记录草稿 ID。回写失败记录告警。

### MySQL 写库（影刀 process33）

凭据：根 `.env` 的 `MYSQL_*`（`common.db`）。表与影刀天猫一致：

- `抖音上架商品链接表`（按「链接编号」upsert）
- `上架规格信息表`（append）

实现复用 `doudian.publish.feishu.spec_db`，入口见 `applications/tmall_publish/src/spec_db.py`。
可选覆盖：`TMALL_PRODUCT_LINK_TABLE_NAME` / `TMALL_SPEC_TABLE_NAME`。
写库失败只 warning，不改上架结论。

### 能力切片

支持多规格：飞书 `规格模板_list` 多叶子 → 提交包 `customSaleProp`（`custom_-1` /
商品规格）+ `sku[]`（价/库存/商家编码；首行 `mainSku`，其余 `multipleMainSku`）。
`saleProp` 置 `{}`。叶子负 `value` 由文案稳定哈希生成，与 `sku.props` 同源。

## 模块

| 模块 | 职责 |
|------|------|
| `applications/tmall_publish/src/feishu_map.py` | 飞书字段 → 标题/类目/属性/规格/素材（认抖店形规格 dict） |
| `applications/tmall_publish/src/spec_db.py` | 正式上架写库（复用 common.db + 抖店 spec_db） |
| `platforms/tmall/publish/category.py` | `categorySelectChildren` 递归叶子 catId |
| `platforms/tmall/publish/ai_submit.py` | `POST /tmall/ai/submit.htm` → publish.htm link |
| `platforms/tmall/publish/schema.py` | `publish.htm` → `window.Json` |
| `platforms/tmall/publish/upload.py` | stream-upload 优先 |
| `platforms/tmall/publish/form_build.py` | formValues；仓库 type=2 / 正式 type=0 |
| `platforms/tmall/publish/draft.py` | draft / formal submit |
| `applications/tmall_publish/src/feishu_writeback.py` | 回写飞书状态 |

## 环境

- Worker 根 `.env` 配置 `FEISHU_*`，调度时配置 `DEVICE_ID` 和 `TASKHUB_*`。接码或正式结果写库时配置生产 `MYSQL_*`。
- `config/tmall/.env`：`TMALL_FEISHU_APP_TOKEN` / `TMALL_FEISHU_PRODUCT_TABLE` / 可选 `TMALL_FEISHU_SPEC_TABLE`
- 规格表缺省回落 `PRODUCT_FEISHU_SPEC_TABLE`，旧设备兼容 `DOUDIAN_FEISHU_SPEC_TABLE`（同库）
- Session：`runtime/tmall/.tmall_session.json`

## 与探活 / 登录文档

- 登录：`LOGIN.md`
- 接口探活：`PUBLISH_PROBE.md`

## 素材与表单预检

- 飞书素材压缩包沿用影刀的电脑端、手机端、详情切片及白底图目录约定。任务可用 `main_image_paths`、`mobile_image_paths`、`detail_image_paths` 和 `white_image_paths` 指定本地素材。
- 使用飞书素材压缩包时，详情以本次采用的电脑主图首张开头，后面接详情切片。使用独立图片路径或附件时，保留该详情来源的顺序。
- 电脑主图、手机 3:4 主图（`threeToFourImages`）均按文件名排序后取前五张（对齐影刀 process55；类目上限常见为 5，超限会触发 `CHK_IMAGE_MAX_ITEMS`）。电脑图上传前校验 1:1，手机图校验 3:4；写入字段从发布 schema **自动探测**：扫 `formValues` ∪ `__fields__` ∪ `components`（该类目字段常只在字段清单里、初值 `formValues` 无键）。写入支持顶层 list 或含 `images` 的对象；也可显式 `mobile_image_field`。无手机图位时默认跳过；`require_mobile_images: true` 可在缺图时拦截。
- 非默认品牌可显式提供平台确认的数字 `brand_id` 用于 AI 选类。提交预检会列出发布 schema 明确标为必填且未填的属性。

仓库草稿和正式上架均会比对当前会话返回的 `shopName` 与任务中的 `shop_info.name`（或 `shop`）。发布表单未返回店名时，使用同一自动化浏览器上下文中千牛工作台返回的店名。若使用仅加载 Session 文件的模式，或工作台也无法提供店名，可在天猫环境变量中设置已确认的 `TMALL_SHOP_INFO_PATH` 发布站相对路径，使用同一 Session 查询。正式提交返回 success 但解析不到商品 ID 时按失败处理：飞书写「数据异常」，备注带上 `successUrl` 等响应摘要，任务 `ok=false`。

单层自定义 SKU 支持规格图。素材 ZIP 内的 `规格图` 按文件名（去掉扩展名）匹配规格名称，也可设置 `sku_image_paths`（规格名到本地图片路径的映射）或在飞书规格行传一张图片附件。图片须为 1:1。上传后，任务会填写规格选项和 SKU 行的图片字段，并要求平台表单预检通过后再提交。

天猫上架任务优先加载该店铺最近一次通过店铺核验的本地 Session。发布站类目探活通过后直接沿用此会话，无需启动浏览器。首次运行或 Session 失效时，任务附着统一 CDP 的自动化 Chrome，优先复用千牛浏览器会话，需要时再走凭证登录。新导出的 Cookie 通过店铺核验后才覆盖该店铺的缓存。跨店铺使用各自的 Session 文件。
