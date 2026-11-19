# Task 4 Report: CLI、README、端到端自检

## Summary

实现 `bianjie/cli.py` 与根目录 `README.md`，完成 `python -m bianjie` 登录自检入口及文档；运行单元测试与 CLI 冒烟验证。

## Step 1: `bianjie/cli.py`

- 自 `.env`（`dotenv.load_dotenv()`）读取 `BIANJIE_USERNAME`、`BIANJIE_PASSWORD`、`BIANJIE_DEVICE_ID`（必填）
- 可选：`BIANJIE_DOMAIN`（默认 `waai.ecbis.cn`）、`BIANJIE_API_BASE`（默认 `https://biprodapi.ecbis.cn/prod`）
- 调用 `BianjieClient.login`；`LoginError` 与其它异常写入 stderr，退出码 `1`
- 成功时打印 `login ok`，token 经 `_mask_token` 脱敏
- 缺失必填环境变量时 `SystemExit`，消息 `missing required env: <NAME>`

与 brief 代码块一致。

## Step 2: `README.md`

- 安装：`pip install -r requirements.txt`、`cp .env.example .env`
- 环境变量说明、登录自检命令、代码调用示例

与 brief 一致。

## Step 3: 单元测试

```text
python -m pytest -v
```

| Result | Count |
|--------|-------|
| PASSED | 5 |
| FAILED | 0 |

用例：`tests/test_client.py`（3）、`tests/test_crypto.py`（2）。

## Step 4: 本地登录自检

工作区无 `.env`（未配置真实凭据，符合安全要求）。

```text
python -m bianjie
missing required env: BIANJIE_USERNAME
退出码: 1
```

行为符合 brief「未配置 `.env` 时打印 missing required env 并非零退出」。未执行真实网络登录。

## Step 5: Commit

| Field | Value |
|-------|-------|
| Hash | `b31ead4` |
| Subject | `feat: add waai login CLI and README` |
| Files | `bianjie/cli.py`, `README.md` |
| Author | `waai-dev <dev@local>` |

## Spec Coverage (Task 4)

| 项 | 状态 |
|----|------|
| `.env` 配置 + CLI | ✅ |
| README | ✅ |
| 不打印完整 token | ✅（`_mask_token`） |
| `python -m bianjie` 经 `__main__.py` 转调 `cli.main` | ✅ |

## Self-Review

- 无 TBD/TODO 占位
- 接口与 Task 2/3 一致：`BianjieClient`、`LoginError`、`login`
- `.env` 未纳入版本库；`.gitignore` 已在 Task 1 配置

## Concerns

1. **无 `.env` 时仅能验证缺失变量路径**；真实 `login ok code=0` 需用户本地配置后自行复测。
2. **`python -m bianjie` 导入链**：`bianjie` 包加载时 `__init__.py` 会导入 `client`；当前 `client` 已存在，无 Task 1 时期的 `ModuleNotFoundError`。

## Files Touched

| File | Action |
|------|--------|
| `bianjie/cli.py` | Created |
| `README.md` | Created |