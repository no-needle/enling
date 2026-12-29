# -*- coding: utf-8 -*-
"""图片上传并发默认值回归：线程池 10，平台信号量仍卡 3。"""

from applications.pdd_publish.src import pipeline


def test_upload_concurrency_defaults(monkeypatch):
    monkeypatch.delenv("PDD_UPLOAD_CONCURRENCY", raising=False)
    monkeypatch.delenv("PDD_UPLOAD_PLATFORM_LIMIT", raising=False)

    opts = pipeline.PublishOptions()

    # 线程池/排队窗口调到 10；真正同时打平台的瞬时并发仍由信号量卡在实测上限 3。
    assert opts.upload_concurrency == 10
    assert opts.upload_platform_limit == 3
