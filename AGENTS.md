# AGENTS.md — 本仓库 Agent 编码规范

任何 Cursor / Agent 新窗口处理本仓库时，必须遵守本文。用户未另行声明前，默认按此执行。

## 语言

- 与用户沟通、代码注释、文档说明：一律使用**简体中文**
- 标识符（函数名、变量名、模块名）保持英文，与现有代码一致

## 写代码时必须加「讲解型注释」

本仓库同时承担**可运行客户端**和**学习/逆向复现说明**两种目的。新增或修改业务代码时，不能只写“能跑的实现”，必须让后来者看懂：

1. **为什么这么做**（动机、对齐前端/抓包的原因）
2. **涉及什么知识点**（协议、加密、HTTP、Cookie、CLI 约定等）
3. **用到的库各自干什么**（第三方库 + 标准库都要写清）

### 必须注释的位置

| 位置 | 要求 |
|------|------|
| 模块顶部 docstring | 说明本文件职责、关键设计决策、相关知识点速览 |
| `import` 区 | 每个**第三方库**和**标准库（原生库）**都要简短说明用途；不要只留光秃秃的 `import os` |
| 关键算法 / 协议步骤 | 如 AES 填充、RSA 拼接、`access-referer`、表单字段，逐步解释 |
| 非显而易见的分支 / 返回值 | 如退出码 0/1、stderr vs stdout、SystemExit、Session 存 Cookie |

### 注释写法要求

- 用简体中文，完整句子，避免无信息量的注释（例如「导入 os」「赋值」）
- 讲清「用法」：常用 API 一句话 + 在本项目中的具体用法
- 讲清「取舍」：为什么选 A 而不是 B（例如为何用 Session 而不是单次 `requests.post`）
- 对齐外部行为时，注明来源（前端脚本、抓包字段、回退密钥等）

### 示例（标准库）

```python
# os：读环境变量。常用 API：
#   os.getenv("KEY")           → 没有则返回 None
#   os.getenv("KEY", "默认")   → 没有则返回默认值
import os

# sys：和当前 Python 进程打交道。
#   sys.stderr  → 错误输出（与 stdout 分流）
#   SystemExit  → 把 main() 返回码变成进程退出码
import sys
```

### 示例（第三方库）

```python
# requests：同步 HTTP 客户端；Session 自动保存/携带登录 Cookie。
import requests

# python-dotenv：把 .env 加载进 os.environ，凭据不进代码仓库。
from dotenv import load_dotenv
```

## 第三方库与标准库说明清单

写依赖或改 `requirements.txt` / README 时，同步维护「库 → 用途」说明。当前项目约定：

### 第三方

| 库 | 作用 |
|----|------|
| `requests` | HTTP；`Session` 管 Cookie |
| `cryptography` | AES 密码、RSA `access-referer` |
| `python-dotenv` | 加载 `.env` |
| `pytest` | 单元测试 |
| `responses` | mock HTTP，单测不打外网 |

### 标准库

| 库 | 作用 |
|----|------|
| `os` | `getenv` 读配置 |
| `sys` | stderr / 退出码 |
| `base64` | 密文与公钥文本编解码 |
| `random` / `string` | nonce |
| `time` | 毫秒时间戳（对齐 `Date.now()`） |
| `urllib.parse` | `urljoin` 拼 URL |
| `typing` | 类型标注 |

新增库时：在**导入处注释** + **README 或本文件表格**至少更新一处。

## 安全与凭据

- 禁止把真实账号、密码、`deviceId`、完整 token 提交进仓库
- 凭据只放 `.env`（已被 gitignore）；仓库只保留 `.env.example`
- 日志/CLI 输出中的 token 必须脱敏（前后缀），禁止整段 JWT 打印

## 浏览器反调试（Paused in debugger）

在浏览器打开 `waai.ecbis.cn` 并开 DevTools 时，站点可能每约 2 秒执行动态 `debugger`。

- **优先**：URL 加 `?debug=off`（也可用 `false` / `0`），刷新后再开 F12。详见 `README.md`「如何避免浏览器自动进入 debugger」。
- 辅助：Ctrl+F8 停用断点，F8 继续；仍循环则 Sources 右键 Never pause here。
- Python 客户端调 API **不受**该反调试影响；仅浏览器抓包/看脚本时需要处理。
- Agent 若用浏览器自动化打开该站，默认带上 `debug=off`，避免会话卡在 debugger。

## 项目结构约定

```text
bianjie/               # 边界BI 业务包（crypto/client/demand/verify/cli…）
feishu/                # 公共飞书多维表（鉴权 + CRUD，多项目可复用）
browser/               # 公共浏览器能力（Cookie/CDP→session 等，可扩展）
tests/
docs/风控说明.md
.bianjie_session.json  # 登录 Cookie，gitignore
.bianjie_devices.json  # deviceId 设备库，gitignore
```

- 本仓库可承载多个业务：边界 BI 用 `bianjie/`；飞书放 `feishu/`；浏览器通用能力放 `browser/`，其它项目直接 import
- 登录接口字段、加密参数必须与前端/抓包对齐，不要擅自“优化”算法模式（例如把 ECB 改成 GCM）
- deviceId 按 `(machine, browser)` 落库；解析顺序：`BIANJIE_DEVICE_ID` > 设备库 > **自动采集并落库**（`ensure_device_id`，登录前执行）
- 改协议相关逻辑时，优先补/改单测，再改实现
- Session / 设备库含敏感标识：只写本地、不进仓库、日志里脱敏
- 风控与规避：见 `docs/风控说明.md`；优先 Session 复用、稳定 deviceId、biplugs 默认间隔 1s；`100013`/`9901` 不靠客户端硬刚
- 词根全量循环 / 写飞书表：未完成前不要在业务里假定已接通

## 沟通

- 回复用户用简体中文，直接、简洁
- 完成功能后说明怎么跑（安装、`.env`、`python -m bianjie`），不要只丢代码不给用法
