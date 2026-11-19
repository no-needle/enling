# WAAI Client

Python 客户端：模拟 `waai.ecbis.cn` 登录，并复用 Cookie 请求业务接口。

## 安装

```bash
python -m pip install -r requirements.txt
cp .env.example .env
```

在 `.env` 填入：

- `WAAI_USERNAME` 账号
- `WAAI_PASSWORD` 明文密码
- `WAAI_DEVICE_ID` 浏览器 `localStorage.__ignore_device_id` 或抓包值

## 登录自检

```bash
python -m waai
```

## 代码调用

```python
from waai import WaaiClient

client = WaaiClient()
client.login(username, password, device_id)
resp = client.get("/auth/info")
print(resp.json())
```