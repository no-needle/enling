# 无影刀抖店上架设计

日期：2026-11-24  
状态：已实现（一期）  
对照：影刀 process70 / process69 / module4 / module3；公共库 module1

## 目标

在本仓独立跑通：开首页 → 队列循环取任务 → `record_id` 查飞书拼参 → 复用页登录/切店 → 下素材 → 采签 `publish_product` → 飞书回写 + ack → 循环结束后写 MySQL（process33）。

## 主循环（`run_auto_publish_loop`）

```text
打开日常 Chrome → 抖店首页
读 MySQL 上架规格信息表（可选编号去重）
        ↓
   循环取任务
   ├─ record_id → 飞书完整参数（含下素材后的本地路径）
   ├─ 已开页面：是否登录页 → ensure_login / 切店
   ├─ 接口上架
   └─ 本单收尾：飞书回写 → MySQL 写本单（商品链接表+规格表）→ ack
        ↓
队列空：默认保持登录继续轮询（exit_when_empty=false）
达 max_tasks / 显式 exit_when_empty / Ctrl+C → 关闭浏览器
```


## 模块

| 包/模块 | 职责 |
|---------|------|
| `common.db` | MySQL CRUD（环境变量凭据） |
| `common.taskhub` | 任务队列 HTTP 客户端 |
| `common.feishu.media` | file_token 下载 |
| `doudian/publish/feishu/load.py` | 飞书 → 当前商品 |
| `doudian/publish/feishu/assets.py` | 下素材 + zip 解压 + 首图附件补下 |
| `doudian/publish/feishu/spec_process.py` | 规格树 / 随机编号 |
| `doudian/publish/feishu/spec_db.py` | 规格表读写 + process33 写库 |
| `doudian/publish/risk.py` | CDP 采签 + execute_js |
| `doudian/publish/auto.py` | 主循环（浏览器跨任务复用） |
| CLI `publish-auto` | 入口 |

## 签名

- 传图：监听创建页请求 URL 中的 `msToken`/`a_bogus`（默认 `check_version`）
- getSchema/addWithSchema：`page.evaluate` 同步 XHR（`browser_sign`）

## 配置

见仓库根 `.env.example`：`MYSQL_*`、`TASKHUB_*`、`FEISHU_*`、`DOUDIAN_FEISHU_*`、`DOUDIAN_CHROME_CDP` 等。

## 非目标

- 不复刻影刀 UI 点击上架
- 不把影刀明文密钥写入仓库
- 一期不解 rar（要求 zip）
