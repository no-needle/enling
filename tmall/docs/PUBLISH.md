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

# 本地上下游联调：飞书准备 → 正式上架 + 回写
python apps/jobs/_probe_tmall_prepare_then_publish.py

# 正式上架 + 回写飞书（缺 task_param 时内部仍走 prepare）
python -m apps run tmall_publish --payload "{\"record_id\":\"reczz28hfCwYuSDp\",\"submit_mode\":\"formal\",\"use_probe_defaults\":false,\"ensure_login\":false,\"cat_id\":\"121414004\"}"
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
| `cat_id` | 可选，跳过类目递归（直传叶子） |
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

### 能力切片

单 SKU；多规格叶子只取首个并记警告。完整 `customSaleProp` 另开。

## 模块

| 模块 | 职责 |
|------|------|
| `tmall/publish/feishu_map.py` | 飞书字段 → 标题/类目/属性/规格/素材（认抖店形规格 dict） |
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
