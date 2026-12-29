"""从部署声明生成只读表单。仅公开字段说明和路由提示，权限及可执行目标仍由网关检查。"""

import json  # 只读取部署时提供的本地 JSON，禁止执行配置中的代码。
from pathlib import Path  # 按协议包位置查找声明，不依赖启动目录。

from . import PREPARE_PRODUCT_JOB
from .collection_jobs import COLLECTORS, CONSUMERS, JOB_CHANNELS, PAGE_JOBS
from .publishing import PUBLISH_FLOWS, QUERY_JOB


from .form_schema import _validate_forms

# 审计工具也会导入校验器，因此仅在服务端构建目录时读取生成物。
def _load_forms():
    return _validate_forms(json.loads((Path(__file__).parent / "workflows/forms.json").read_text("utf8")))


def _form_catalog(downgrade_channels, live_downgrade):
    """复用工作流的实际渠道和准备节点。未登记的独立应用仍可直接编辑 JSON。"""
    jobs = {job: dict(spec) for job, spec in _load_forms().items()}
    for job, flow in PUBLISH_FLOWS.items():
        jobs.setdefault(job, {}).update(publish=True, channels=[flow["channel"]], prepare=PREPARE_PRODUCT_JOB)
    for job, channels in JOB_CHANNELS.items():
        jobs.setdefault(job, {}).update(channels=sorted(channels), managed_children=job in COLLECTORS,
                                         no_account=job in CONSUMERS, page=job in PAGE_JOBS)
    jobs.setdefault(QUERY_JOB, {})["split_key"] = "record_id"
    return {"jobs": jobs, "prepare": PREPARE_PRODUCT_JOB, "downgrade_channels": downgrade_channels,
            "live_downgrade": sorted(live_downgrade)}
