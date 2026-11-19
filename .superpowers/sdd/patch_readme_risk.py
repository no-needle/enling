from pathlib import Path

p = Path(r"d:\spider\p1\README.md")
text = p.read_text(encoding="utf-8")
needle = "若账号无市场数据权限，接口会返回业务码 `100013`（CLI 非 0 退出），属服务端限制。\n"
insert = (
    needle
    + "\n"
    + "风控码、多端互踢、以及本客户端已做的规避（Session 复用、稳定指纹、"
    + "biplugs 默认 1s 间隔等）见 **[docs/风控说明.md](docs/风控说明.md)**。\n"
)
if "docs/风控说明.md" not in text:
    if needle not in text:
        raise SystemExit("needle missing")
    text = text.replace(needle, insert, 1)

env_line = "- （可选）`BIANJIE_PLUGS_BASE`（词根/市场数据网关，默认 biplugs）\n"
env_add = (
    env_line
    + "- （可选）`BIANJIE_MIN_PLUGS_INTERVAL_MS`（biplugs 最小间隔毫秒，默认 1000；0 关闭）\n"
)
if "BIANJIE_MIN_PLUGS_INTERVAL_MS" not in text:
    if env_line not in text:
        raise SystemExit("env line missing")
    text = text.replace(env_line, env_add, 1)

p.write_text(text, encoding="utf-8")
print("readme ok")
