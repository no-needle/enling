# 天猫纯接口上架（仓库草稿 / 正式上架）

对齐影刀 JYD-SJ101 主链业务步骤，**不点 UI 表单**：飞书参数（含关联规格表）→
类目 API → `publish.htm` schema → 传图 → 组 `formValues` → `submit.htm`。

| `submit_mode` | 行为 |
|---------------|------|
| `warehouse_draft`（默认） | `shelfTime.type=2` + `submitType=draft` |
| `formal` | `shelfTime.type=0` + `POST /tmall/submit.htm`（立即上架） |

飞书 prepare（`platform=tmall`）会展开关联 **属性模版表 / 规格模版**（复用抖店
`DoudianFeishuLoader`），得到真实 `上架属性` + `规格模板_list`（价格/现货库存）。

## 任务

```bash
# 仓库草稿（联调）
python -m apps apps/jobs/tmall_publish.example.json

# 正式上架 + 回写飞书（缺 task_param 时内部仍走 prepare）
python -m apps run tmall_publish --payload "{\"record_id\":\"reczz28hfCwYuSDp\",\"submit_mode\":\"formal\",\"use_probe_defaults\":false,\"ensure_login\":false,\"cat_id\":\"121414004\"}"

# 飞书准备 → 天猫上架（调度信封示例）
# apps/jobs/tmall_prepare_then_publish.example.json
```

### 调度上下游（TaskHub）

1. 管理页启用 `tmall_publish`（网关启动会补登记）与 `feishu_prepare_product`
2. 「任务」新建：应用选 **天猫上架**，上游选 **飞书上架数据准备**
3. 下游建议：`submit_mode=formal`、`update_feishu=true`、`use_probe_defaults=false`
4. Worker：`python -m scheduler`

协议：上游 `result.task_param` → 下游 `payload.task_param`。  
信封示例：`apps/jobs/tmall_prepare_then_publish.example.json`。

调度器也可直接投递：`payload.job=tmall_publish`。

### 入参

| 字段 | 说明 |
|------|------|
| `task_params` / `task_param` | 飞书 prepare 字段；优先于 record_id |
| `record_id` | 缺 task_params 时拉 `feishu_prepare_product`（platform=tmall） |
| `submit_mode` | `warehouse_draft` \| `formal` |
| `update_feishu` | 有 record_id 默认 true；回写上架状态/商品ID/链接/备注/时间 |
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

`上架状态` / `商品ID` / `商品链接`（`https://detail.tmall.com/item.htm?id=…`）/
`备注` / `上架时间`（正式成功才写时间）。回写失败只 warning，不改上架结论。

### MySQL 写库（影刀 process33）

凭据：根 `.env` 的 `MYSQL_*`（`common.db`）。表与影刀天猫一致：

- `抖音上架商品链接表`（按「链接编号」upsert）
- `上架规格信息表`（append）

实现复用 `doudian.publish.feishu.spec_db`，入口见 `tmall/publish/spec_db.py`。
可选覆盖：`TMALL_PRODUCT_LINK_TABLE_NAME` / `TMALL_SPEC_TABLE_NAME`。
写库失败只 warning，不改上架结论。

### 能力切片

支持多规格：飞书 `规格模板_list` 多叶子 → 提交包 `customSaleProp`（`custom_-1` /
商品规格）+ `sku[]`（价/库存/商家编码；首行 `mainSku`，其余 `multipleMainSku`）。
`saleProp` 置 `{}`。叶子负 `value` 由文案稳定哈希生成，与 `sku.props` 同源。

## 模块

| 模块 | 职责 |
|------|------|
| `tmall/publish/feishu_map.py` | 飞书字段 → 标题/类目/属性/规格/素材（认抖店形规格 dict） |
| `tmall/publish/spec_db.py` | 正式上架写库（复用 common.db + 抖店 spec_db） |
| `tmall/publish/category.py` | `categorySelectChildren` 递归叶子 catId |
| `tmall/publish/ai_submit.py` | `POST /tmall/ai/submit.htm` → publish.htm link |
| `tmall/publish/schema.py` | `publish.htm` → `window.Json` |
| `tmall/publish/upload.py` | stream-upload 优先 |
| `tmall/publish/form_build.py` | formValues；仓库 type=2 / 正式 type=0 |
| `tmall/publish/draft.py` | draft / formal submit |
| `tmall/publish/feishu_writeback.py` | 回写飞书状态 |

## 环境

- 根 `.env`：`FEISHU_*`
- `tmall/.env`：`TMALL_FEISHU_APP_TOKEN` / `TMALL_FEISHU_PRODUCT_TABLE` / 可选 `TMALL_FEISHU_SPEC_TABLE`
- 规格表缺省回落 `DOUDIAN_FEISHU_SPEC_TABLE`（同库）
- Session：`tmall/.tmall_session.json`

## 与探活 / 登录文档

- 登录：`LOGIN.md`
- 接口探活：`PUBLISH_PROBE.md`

## 素材与表单预检

- 飞书素材压缩包沿用影刀的电脑端、手机端、详情切片及白底图目录约定。任务可用 `main_image_paths`、`mobile_image_paths`、`detail_image_paths` 和 `white_image_paths` 指定本地素材。
- 电脑主图按文件名排序取前五张，上传前校验 1:1。手机主图校验 3:4，需按实际类目配置 `mobile_image_field`，且发布 schema 中对应字段须含 `images` 列表。
- 非默认品牌可显式提供平台确认的数字 `brand_id` 用于 AI 选类。提交预检会列出发布 schema 明确标为必填且未填的属性。

仓库草稿和正式上架均会比对当前会话返回的 `shopName` 与任务中的 `shop_info.name`（或 `shop`）。默认从已登录发布表单响应读取名称。若该页面版本不返回店铺名称，可在天猫环境变量中设置已确认的 `TMALL_SHOP_INFO_PATH` 发布站相对路径，使用同一 Session 查询。手机图按类目配置，默认允许无手机图，设置 `require_mobile_images: true` 可在缺图时拦截。正式提交返回成功但缺少商品 ID 时，飞书会尝试写入「已提交待核验」。若状态列无法写入，任务会尝试记录到备注，请先核对商品再决定是否重跑。
