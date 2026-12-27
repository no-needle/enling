"""独立分发实例，只挂载企业凭据保护的目录与下载接口。"""
from fastapi import FastAPI
from .distribution import market

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
app.include_router(market)
