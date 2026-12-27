"""首次安装与重复运行均使用临时配置，避免触碰开发机凭据。"""
from scripts import configure_worker as wizard
from dotenv import dotenv_values


def test_install_again(tmp_path,monkeypatch):
    monkeypatch.setattr(wizard,"__file__",str(tmp_path/"scripts"/"configure_worker.py"))
    (tmp_path/"deploy").mkdir()
    (tmp_path/"deploy"/"publisher.pem").write_text("test")
    config=tmp_path/".env"
    config.write_text("DEVICE_ID=PC01\nENLING_PLUGIN_SYNC=0\n")
    monkeypatch.setattr("builtins.input",lambda prompt:"https://example.org")
    monkeypatch.setattr(wizard,"getpass",lambda prompt:"a"*32)
    monkeypatch.setattr(wizard.subprocess,"run",lambda *args,**kwargs:None)
    wizard.main()
    before=config.read_bytes()
    wizard.main()
    assert config.read_bytes()==before
    values=dotenv_values(config)
    assert values["DEVICE_ID"]=="PC01"
    assert values["ENLING_PLUGIN_SYNC"]=="0"
    assert values["TASKHUB_BASE_URL"]=="https://example.org"
