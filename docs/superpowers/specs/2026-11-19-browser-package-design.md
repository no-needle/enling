# browser 公共包设计

日期：2026-11-19  
状态：已实现（2026-11-19）  
范围：Cookie 头 / CDP → 通用 session；`bianjie` 适配；CLI `python -m browser`

## 目标

与 `feishu/` 对称，提供可复用的浏览器登录态工具，供边界 BI 及其它项目使用。

## 包结构

```text
browser/
  cookies.py / cdp.py / session.py / __main__.py / README.md
bianjie/session_import.py  # 薄适配 → .bianjie_session.json
```

详见对话中已批准的 §1–§3。
