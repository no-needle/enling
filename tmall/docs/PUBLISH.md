# 天猫纯接口上架（仓库草稿验收）

对齐影刀 JYD-SJ101 主链业务步骤，**不点 UI 表单**：飞书参数 → 类目 API →
`publish.htm` schema → 传图 → 组 `formValues` → `submit.htm?submitType=draft`。

本轮默认 **放入仓库**（`shelfTime.type=2`）+ **草稿提交**；正式上架另开阶段。

## 任务

```bash
# 推荐：飞书 record_id（联调样本 reczz28hfCwYuSDp）
python -m apps apps/jobs/tmall_publish.example.json

# 或直接塞 prepare 原样字段
python -m apps run tmall_publish --payload "{\"record_id\":\"reczz28hfCwYuSDp\"}"
```

调度器：`payload.job=tmall_publish`（同形消息）。

### 入参

| 字段 | 说明 |
|------|------|
| `task_params` / `task_param` | 飞书 prepare 字段；优先于 record_id |
| `record_id` | 缺 task_params 时拉 `feishu_prepare_product`（platform=tmall） |
| `cat_id` | 可选，跳过类目递归（直传叶子） |
| `ensure_login` / `export_session` | 默认 true；浏览器只为 Cookie / 页内 XHR |
| `preview_draft` | 默认 true，先打 previewDraftSubmit |
| `skeleton_only` | true 时强制走一期「只开类目页」骨架 |
| `result_path` | 默认 `logs/tmall_publish_result.json` |

无 `task_params` / `record_id` 时回退一期骨架：登录 → Session → 开类目页。

### 成功态

返回 `status=仓库草稿`，`draft.ok=true`，并尽量带回 `itemId`。  
结果落盘见 `result_path`。

## 模块

| 模块 | 职责 |
|------|------|
| `tmall/publish/feishu_map.py` | 飞书字段 → 标题/类目/属性/规格/素材 |
| `tmall/publish/category.py` | `categorySelectChildren` 递归叶子 catId |
| `tmall/publish/schema.py` | `publish.htm` → `window.Json` |
| `tmall/publish/upload.py` | stream-upload 优先，uploadImage 回退 |
| `tmall/publish/form_build.py` | 组装 formValues（打星必填 + 仓库） |
| `tmall/publish/draft.py` | preview + draft；Session 失败再页内 XHR |

## 环境

- 根 `.env`：`FEISHU_*`（拉单/下素材）
- `tmall/.env`：`TMALL_FEISHU_APP_TOKEN` / `TMALL_FEISHU_PRODUCT_TABLE` 等
- Session：`tmall/.tmall_session.json`（gitignore）
- 自动化 Chrome：仓库根 `.chrome_automation_profile` + 统一 CDP

## 与探活 / 登录文档

- 登录：`LOGIN.md`
- 接口探活与草稿响应：`PUBLISH_PROBE.md`
