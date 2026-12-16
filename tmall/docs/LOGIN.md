# 天猫千牛登录（密码 + 短信）

安装仓库依赖后，按需配置根 `.env` 的 `MYSQL_*` / `SMS_*`（仅短信回退需要）以及 `JFBYM_TOKEN`（登录滑块）。运行期附着统一自动化 Chrome 与 CDP。

生产登录在独立 Windows Worker 执行，浏览器和店铺会话保存在本机。TaskHub 与生产数据服务的安装及设备接入见 [TaskHub Docker 部署手册](../../docs/TaskHub环境安装与部署.md#server)。

## 两种方式

1. **账号密码（上架默认）**：店铺账号填 `account_name` + `password`；密码框账号用 `account_name`。  
2. **短信**：无密码时回退；接码只查 MySQL（`common.sms.wait_sms_code`），不走蜂鸟。

本地点测：

```bash
# 密码
python -m tmall login --account <账号名> --password <密码>
# 短信
python -m tmall login --phone <手机号>
```

已有千牛工作台会话时直接返回（先稳判工作台并回刷确认，表单出现才重登；可用 `TMALL_LOGIN_REUSE_SEC` 调探测秒数，默认 8）。滑块走天猫云码（阿里 20226）。

TaskHub 应用 `tmall_publish`：从 `shop_info.accounts` 选账号；有 `password` 走密码，否则用 `phone`/`login_id`/`account_name` 做短信。

飞书准备：`platform=tmall` 或 `platform=天猫`；商品表见 `TMALL_FEISHU_*`。
