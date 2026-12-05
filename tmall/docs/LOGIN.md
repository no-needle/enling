# 天猫千牛短信登录

安装仓库依赖后，在根目录 .env 配置 MySQL 接码所需的 MYSQL_* 和可选 SMS_*。按需参考 tmall/.env.example 配置天猫业务参数。运行时附着统一自动化 Chrome 和 CDP。

本地登录点测使用 `python -m tmall login --phone <手机号>`。已有千牛工作台会话时直接返回。缺少验证码或页面要求人工验证时，命令会给出错误提示。

TaskHub 应用名为 `tmall_publish`。任务从 `shop_info.accounts` 和 `account_name` 选择当前设备可用的手机号。执行结果以进入千牛工作台为准。

飞书准备任务使用 `platform=tmall` 或 `platform=天猫`，按 `source.record_id` 读取商品表并返回字段对象。商品表由 `TMALL_FEISHU_APP_TOKEN` 和 `TMALL_FEISHU_PRODUCT_TABLE` 指定。
