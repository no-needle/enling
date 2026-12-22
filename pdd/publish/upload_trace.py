"""每批图片共享错误计数，每次尝试单独记录各阶段，不记录请求参数或响应体。"""
# contextmanager/nullcontext：没有本地切换能力的轻量测试客户端走空上下文；
# 真实 PddClient 则用 _local_anti_context 在取签期间切到 pdd-anti-content。
from contextlib import contextmanager, nullcontext
import re
import threading
import time

from common.runlog import get_logger
from ..client import PddApiError

logger = get_logger('pdd.publish.pipeline')
FAILURE_LIMIT = 3


class UploadStopped(Exception):
    """已中止批次中尚未发出的请求，不计为实际失败。"""


def _message(exc: Exception) -> str:
    if not isinstance(exc, PddApiError):
        return type(exc).__name__
    body = exc.body if isinstance(exc.body, dict) else {}
    text = str(body.get('error_msg') or body.get('errorMsg') or body.get('msg')
               or body.get('message') or str(exc).removeprefix('接口返回 success=false: '))
    if re.search(r'(?i)cookie|token|sign|authorization|anti.content|https?://|bearer|[a-z0-9_-]{24,}', text):
        return '错误详情已脱敏'
    return ' '.join(text.split())[:150] or type(exc).__name__


class UploadBatch:
    def __init__(self):
        self.stop = threading.Event()
        self.reason = ''
        # 采集和取签共用客户端，请求发完才能换下一份请求头。与错误计数分锁，避免死锁。
        self._signature_lock = threading.Lock()
        self._lock = threading.Lock()
        self._last = None
        self._count = 0

    def record(self, key=None, detail=''):
        # 按尝试完成顺序。成功的中间步骤不影响计数，整图成功或无业务码才清零。
        with self._lock:
            if self.stop.is_set():
                return
            self._count = (self._count + 1 if key == self._last else 1) if key else 0
            self._last = key
            if self._count >= FAILURE_LIMIT:
                self.reason = f'图片上传提前中止：同一接口连续 {self._count} 次返回相同业务错误；{detail}'
                self.stop.set()
                logger.error('步骤:%s', self.reason)


class UploadAttempt:
    def __init__(self, batch: UploadBatch, label: str):
        self.batch = batch
        self.label = label
        self.detail = ''
        self.lines = []

    @contextmanager
    def _upload_stage(self, name, client):
        """在 galerie 的签名阶段前逐次刷新；文件域请求不占用取签锁。

        真实 PddClient 提供 ``_local_anti_context``：整段取签（包括客户端内部
        因限流产生的重试）都临时使用 ``pdd-anti-content`` 生成器（进程内
        Node worker，或配置了 ``PDD_ANTI_SERVICE_URL`` 时的 HTTP 服务）；
        退出后恢复原来源，避免影响后续商品查询/提交请求。
        """
        if name != 'get_signature':
            with self.stage(name):
                yield
            return
        with self.batch._signature_lock:
            local_context = getattr(client, "_local_anti_context", None)
            context = local_context() if callable(local_context) else nullcontext()
            with context:
                # 等锁时批次可能已中止，stage 进入时会重新检查停止标记。
                with self.stage('anti-content'):
                    client.ensure_anti(force=True)
                with self.stage(name):
                    yield

    @contextmanager
    def stage(self, name):
        if self.batch.stop.is_set():
            raise UploadStopped
        start = time.monotonic()
        try:
            yield
        except Exception as exc:
            elapsed = time.monotonic() - start
            status = getattr(exc, 'status_code', None)
            code = getattr(exc, 'code', None)
            if isinstance(exc, PddApiError) and code is None and isinstance(exc.body, dict):
                code = exc.body.get('error_code') or exc.body.get('errorCode') or exc.body.get('code')
            code = str(code) if re.fullmatch(r'[\w-]{1,20}', str(code or '')) else '-'
            msg = _message(exc)
            fields = f'status={status or "-"} code={code}'
            self.detail = f'{self.label} {name} 失败 {fields} message={msg}'
            business = isinstance(exc, PddApiError) and code != '-' and code != str(status)
            self.batch.record((name, code) if business else None, self.detail)
            self.lines.append(f'{name}  失败  {fields} 耗时={elapsed:.2f}s\n  message={msg}')
            raise
        else:
            if name == 'store_image':
                self.batch.record()
            self.lines.append(f'{name}  成功  耗时={time.monotonic() - start:.2f}s')

    def flush(self):
        if self.lines:
            log = logger.warning if self.detail else logger.info
            log('步骤:图片上传 %s\n  %s', self.label, '\n  '.join(self.lines))
