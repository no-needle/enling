"""采集应用的声明式配置。网关和 Worker 共用，禁止在此加载平台客户端或登录凭据。"""

import json  # 读取任务分片和汇总规则。
from pathlib import Path  # 协议目录随两端一起部署。

_rules = json.loads((Path(__file__).parent / "workflows/collection.json").read_text("utf8"))
COLLECTORS, CONSUMERS = _rules["collectors"], _rules["consumers"]
PLAN_JOBS = _rules["jobs"]
for _job, _rule in PLAN_JOBS.items():
    if _rule.get("routing", "inherit") not in {"inherit", "item_shop"}:
        raise ValueError(f"未知采集路由 {_job}")
    if _target := _rule.get("fanout"):
        if (_target["job"] not in PLAN_JOBS or "fanout" in PLAN_JOBS[_target["job"]]
                or not _target["field"].isidentifier()):
            raise ValueError(f"采集计划必须指向独立执行单元 {_job}")


def _success_rules(jobs):
    """只允许受信任的单元派生无账号的终端任务。限制为单跳，防止循环或重复拆分。"""
    rules = {}
    for source, spec in jobs.items():
        if "on_success" not in spec:
            continue
        edge = spec["on_success"]
        if not isinstance(edge, dict) or set(edge) != {"job", "mapping", "data_types"}:
            raise ValueError(f"下游声明字段无效 {source}")
        target, types = edge["job"], edge["data_types"]
        if (not isinstance(target, str) or target not in jobs or target == source
                or jobs[target].get("shop_credentials") is not False
                or "fanout" in jobs[target] or "on_success" in jobs[target]
                or "fanout" in spec or spec.get("routing") != "item_shop"
                or edge["mapping"] != "snapshot" or not isinstance(types, list) or not types
                or not all(isinstance(t, str) and t.isidentifier() for t in types)
                or len(set(types)) != len(types)):
            raise ValueError(f"采集单元下游声明无效 {source}")
        rules[source] = edge
    return rules


SUCCESS_RULES = _success_rules(PLAN_JOBS)
NO_CREDENTIAL_JOBS = frozenset(job for job, spec in PLAN_JOBS.items() if spec.get("shop_credentials") is False)

_pages = [rule["page_job"] for rule in COLLECTORS.values() if rule.get("page_job")]
if len(set(_pages + list(COLLECTORS) + list(CONSUMERS) + list(PLAN_JOBS))) != (
        len(_pages) + len(COLLECTORS) + len(CONSUMERS) + len(PLAN_JOBS)):
    raise ValueError("采集、分页和后续任务名称不能重复")
for _job, _rule in COLLECTORS.items():
    if not set(_rule["children"].values()) <= CONSUMERS.keys() or _rule.get("page_job") in {*COLLECTORS, *CONSUMERS}:
        raise ValueError(f"采集工作流包含未知下游或循环 {_job}")
    _rule["channels"] = tuple(_rule["channels"])
# 只有入口声明的分页应用可以由调度器派生，回报不能自行指定可执行脚本。
PAGE_JOBS = {rule["page_job"]: {**rule, "name": rule["name"] + "（分页）", "browser": False,
                               "children": {}, "parent": job}
             for job, rule in COLLECTORS.items() if rule.get("page_job")}
COLLECTION_JOBS = {**COLLECTORS, **CONSUMERS, **PAGE_JOBS}
# 一个下游可供多个平台复用。渠道取所有允许来源的并集，避免依赖字典顺序。
JOB_CHANNELS = {
    name: frozenset(channel for source, rule in COLLECTORS.items()
                    if source == name or name == rule.get("page_job") or name in rule["children"].values()
                    for channel in rule["channels"])
    for name in COLLECTION_JOBS
}
BROWSER_COLLECTORS = tuple(job for job, rule in COLLECTORS.items() if rule["browser"])
