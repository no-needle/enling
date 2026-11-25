"""任务 JSON 单文件入参解析。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from apps.jobfile import JobFileError, load_job_file


def test_load_nested_payload(tmp_path: Path):
    p = tmp_path / "j.json"
    p.write_text(
        json.dumps(
            {
                "job": "doudian_publish",
                "env_packages": ["doudian"],
                "payload": {"record_id": "r1", "do_submit": False},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    spec = load_job_file(p)
    assert spec["job"] == "doudian_publish"
    assert spec["payload"]["record_id"] == "r1"
    assert spec["env_packages"] == ["doudian"]


def test_load_flat_payload(tmp_path: Path):
    p = tmp_path / "f.json"
    p.write_text(
        json.dumps({"job": "doudian_publish", "record_id": "r2", "mode": "once"}),
        encoding="utf-8",
    )
    spec = load_job_file(p)
    assert spec["payload"] == {"record_id": "r2", "mode": "once"}


def test_missing_job(tmp_path: Path):
    p = tmp_path / "bad.json"
    p.write_text("{}", encoding="utf-8")
    with pytest.raises(JobFileError, match="job"):
        load_job_file(p)


def test_cli_accepts_job_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from apps import __main__ as apps_main

    p = tmp_path / "t.json"
    p.write_text(
        json.dumps(
            {
                "job": "doudian_publish",
                "payload": {"mode": "once"},
            }
        ),
        encoding="utf-8",
    )

    def _fake_run(job, payload):
        assert job == "doudian_publish"
        return {"ok": True, "echo": payload}

    monkeypatch.setattr(apps_main, "run_job", _fake_run)
    monkeypatch.setattr(apps_main, "load_envs", lambda *a, **k: [])
    code = apps_main.main([str(p)])
    assert code == 0
