from pathlib import Path
import json
import pytest
import subprocess
import enling_plugins as pkg


def test_bad_upgrade_keeps_previous(tmp_path,monkeypatch):
    monkeypatch.setenv("ENLING_PLUGIN_HOME",str(tmp_path/"worker"))
    for version in ("1.0.0","2.0.0"):
        (tmp_path/"manifest.json").write_text(json.dumps(dict(id="plugin_demo",api=1,version=version,entry="main:run")))
        (tmp_path/"main.py").write_text("def run(ctx): return dict(ok=True)" if version=="1.0.0" else "import missing_package_for_test")
        pack=pkg.build(tmp_path,tmp_path/"out")
        if version=="1.0.0":
            pkg.install(str(pack),pkg.digest(pack.read_bytes()))
        else:
            with pytest.raises(subprocess.CalledProcessError):
                pkg.install(str(pack),pkg.digest(pack.read_bytes()))
    assert pkg.execute("plugin_demo",{})["ok"]
    assert pkg.installed()["plugin_demo"]=="1.0.0"
