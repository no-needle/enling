# taskhub_jfbym — 云码图像验证

官网：https://www.jfbym.com/  
文档：https://www.jfbym.com/demo.html  

对照影刀扩展 `activity_jfbym` 的 `ym_captcha_recognition`（`POST /api/YmServer/customApi`）。

## 配置（仓库根 `.env`）

```env
JFBYM_TOKEN=用户中心密钥
# JFBYM_API_BASE=http://api.jfbym.com
# JFBYM_TIMEOUT_SEC=20
```

## 用法

```python
from taskhub_jfbym import JfbymClient, types

client = JfbymClient()

# 通用数英
code = client.recognize(r"D:\cap.png", type_id=types.COMMON_ALPHA_5_8)

# 滑块缺口类（官方双图，推荐）：小图 + 还原后的背景图，type=22222
px = client.recognize_slider_pair_distance(
    slide_image=piece_png,       # 拼图块
    background_image=bg_png,     # 背景需还原（不要叠拼图块）
)

# 双缺口截图距离（type=20225，不要传 extra；易咬干扰口时优先双图 22222）
px2 = client.recognize_slider_distance(bg_bytes)
# 单缺口（如腾讯 20110）：extra=True → 请求体 extra=true
px3 = client.recognize_slider_distance(
    bg_bytes, type_id=types.SLIDER_SINGLE_SCREENSHOT, extra=True
)

# 点选
coords = client.recognize_click(shot, extra="请依次点击：云、码")
```

## 常见 type

| 常量 | ID | 用途 |
|------|-----|------|
| `COMMON_ALPHA` / `COMMON_ALPHA_5_8` | 10110 / 10111 | 数英 |
| `SLIDER_SINGLE_SCREENSHOT` | 20110 | 单图滑块截图 |
| `SLIDER_DOUBLE` | 20111 | 双图滑块（旧） |
| `SLIDER_GAP_PAIR` | 22222 | 滑块缺口类（slide+背景还原） |
| `DOUYIN_SLIDER_DISTANCE` | 20225 | 影刀抖店滑块距离 |
| `CLICK_SELECT` / `HUMAN_CLICK` | 30100 / 30009 | 点选 / 人工 |

以用户中心已购产品为准；定制 type 直接传字符串即可。

## 边界

- **本包只做识别 API**，不拖滑块、不点坐标；业务用 Playwright 等消费返回值
- token 脱敏进日志；勿提交真实 `JFBYM_TOKEN`
