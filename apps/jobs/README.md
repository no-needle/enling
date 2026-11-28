# 任务 JSON（唯一入参）

每个文件 = 一次可一键运行的任务。复制 example → `*.local.json` 后改参数（local 已 gitignore）。

```bash
copy apps\jobs\doudian_publish.example.json apps\jobs\doudian_publish.local.json

# 本地默认 once（填 payload.task_params）。设备常驻请用 python -m scheduler；
# 调度信封形状见 dispatch.example.json（job + device_id + payload）。
# 编辑 payload.task_params（完整当前商品）；cdp_url 可省略
python -m apps apps/jobs/doudian_publish.local.json
```

字段：

- `job`：注册名
- `payload`：运行参数
  - 抖店上架：`task_params`（完整当前商品）、`do_submit` 等；**不必写 cdp_url**
- `env_packages`：要加载的业务 `.env`（可选）
