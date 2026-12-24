"""采集应用的声明式配置。网关和 Worker 共用，禁止在此加载平台客户端或登录凭据。"""

# 新平台登记渠道、浏览器需求、账号互斥范围及允许的下游。下游只接收批次和店铺编号。
COLLECTORS = {
    "kwaixiaodian_video_collect": {
        "name": "快手合作视频采集", "env": "kwaixiaodian", "limit": 3,
        "channels": ("快手", "快手小店"), "browser": True,
        "children": {"sync_video": "feishu_kwai_video_sync", "check_delivery": "feishu_kwai_delivery_check"},
    },
}
CONSUMERS = {
    "feishu_kwai_video_sync": {"name": "快手合作视频同步飞书", "env": "apps/feishu_kwai", "limit": 2},
    "feishu_kwai_delivery_check": {"name": "快手发样交付核验", "env": "apps/feishu_kwai", "limit": 1},
}
COLLECTION_JOBS = {**COLLECTORS, **CONSUMERS}
# 一个下游可供多个平台复用。渠道取所有允许来源的并集，避免依赖字典顺序。
JOB_CHANNELS = {
    name: frozenset(channel for source, rule in COLLECTORS.items()
                    if source == name or name in rule["children"].values()
                    for channel in rule["channels"])
    for name in COLLECTION_JOBS
}
BROWSER_COLLECTORS = tuple(job for job, rule in COLLECTORS.items() if rule["browser"])
