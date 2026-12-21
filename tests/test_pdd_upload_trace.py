import logging
import threading

import pytest

from pdd.client import PddApiError
from pdd.galerie import PddGalerie
from pdd.publish import pipeline
from pdd.publish.upload_trace import UploadAttempt, UploadBatch, UploadStopped


@pytest.fixture
def images(tmp_path):
    paths = [tmp_path / f'{i}.jpg' for i in range(1, 20)]
    for path in paths:
        path.write_bytes(b'fixture')
    return list(map(str, paths))


class Client:
    def __init__(self, failed=None, message='非法请求'):
        self.failed = failed
        self.calls = []
        self.message = message

    def api_post(self, url, **kwargs):
        name = url.rsplit('/', 1)[-1]
        self.calls.append(name)
        if name == self.failed:
            raise PddApiError('接口返回 success=false: ' + self.message, code=48143,
                              status_code=200, body={'error_msg': self.message, 'token': 'secret'})
        if name == 'get_signature':
            return {'result': {'signature': 'secret'}}
        if name == 'get_endpoint':
            return {'endpoint': 'upload.example'}
        return {'url': 'https://pfs.pinduoduo.com/' + kwargs['files']['image'][0]}


@pytest.mark.parametrize('stage', ['get_signature', 'get_endpoint', 'store_image'])
def test_abort_and_stage_log(images, stage, caplog):
    client = Client(stage)
    opts = pipeline.PublishOptions(upload_concurrency=10, upload_platform_limit=3)
    with caplog.at_level(logging.INFO, logger='app.pdd.publish.pipeline'):
        with pytest.raises(pipeline.PublishError, match='提前中止.*连续 3 次') as info:
            pipeline.resolve_image_urls(images, galerie=PddGalerie(client), options=opts)
    assert client.calls.count(stage) == 3
    assert f'{stage} 失败 status=200 code=48143 message=非法请求' in str(info.value)
    assert '步骤:图片上传 第1/19张 1.jpg' in caplog.text
    assert f'{stage}  失败  status=200 code=48143 耗时=' in caplog.text
    assert 'message=非法请求' in caplog.text
    assert 'secret' not in caplog.text
    if stage == 'store_image':
        for name in ('get_signature', 'get_endpoint'):
            assert f'{name}  成功  耗时=' in caplog.text


def test_serial_retry_and_redaction(images, caplog, monkeypatch):
    client = Client('get_signature', 'Cookie: secret')
    batch = UploadBatch()
    monkeypatch.setattr(batch.stop, 'wait', lambda _: False)
    monkeypatch.setattr(pipeline, 'UploadBatch', lambda: batch)
    with pytest.raises(pipeline.PublishError, match='提前中止') as info:
        pipeline.resolve_image_urls(images, galerie=PddGalerie(client),
                                    options=pipeline.PublishOptions(upload_concurrency=1))
    assert len(client.calls) == 3
    assert 'secret' not in caplog.text + str(info.value)


def test_reset_and_skip_remaining_stages():
    batch = UploadBatch()
    for name, code in [('get_signature', 1), ('get_signature', 1), ('get_endpoint', 1),
                       ('get_endpoint', 1), ('get_endpoint', 2), ('get_endpoint', 2)]:
        with pytest.raises(PddApiError), UploadAttempt(batch, 'test').stage(name):
            raise PddApiError('失败', code=code, status_code=200)
    with UploadAttempt(batch, 'test').stage('store_image'):
        pass
    for _ in range(3):
        assert not batch.stop.is_set()
        with pytest.raises(PddApiError), UploadAttempt(batch, 'test').stage('get_endpoint'):
            raise PddApiError('失败', code=2, status_code=200)
    with pytest.raises(UploadStopped), UploadAttempt(batch, 'test').stage('store_image'):
        pytest.fail('中止后不能发起新请求')


def test_inflight_does_not_continue(images):
    ready = threading.Event()
    client = Client('get_signature')
    original = client.api_post
    batch = UploadBatch()
    first = []

    def post(url, **kwargs):
        if not first:
            first.append(url)
            ready.set()
            assert batch.stop.wait(5)
            return {'result': {'signature': 'secret'}}
        return original(url, **kwargs)

    client.api_post = post
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(pipeline, 'UploadBatch', lambda: batch)
        with pytest.raises(pipeline.PublishError, match='提前中止'):
            pipeline.resolve_image_urls(images, galerie=PddGalerie(client),
                                        options=pipeline.PublishOptions(upload_concurrency=10, upload_platform_limit=3))
    assert ready.is_set() and client.calls == ['get_signature'] * 3


def test_success_order_and_default_callback(images):
    galerie = PddGalerie(Client())
    urls = pipeline.resolve_image_urls(images[:3], galerie=galerie,
                                       options=pipeline.PublishOptions(upload_concurrency=3))
    assert urls == [f'https://pfs.pinduoduo.com/{i}.jpg' for i in range(1, 4)]
    assert galerie.upload_image(images[0]) == urls[0]
