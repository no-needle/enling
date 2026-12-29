"""用临时素材验证主图预检的打包、隔离执行与失败定位，不连接业务平台。"""
# pathlib 定位仓库示例及当前测试环境中的 Pillow 安装目录。
from pathlib import Path

# pytest 验证锁定版本被拒绝的异常分支，Pillow 生成尺寸已知的临时图片。
import pytest
from PIL import Image

# 复用正式的构建、安装与子进程入口，避免测试复制选图规则。
import enling_plugins as pkg


def test_review_bundle(tmp_path, monkeypatch):
    monkeypatch.setenv("ENLING_PLUGIN_HOME", str(tmp_path / "worker"))
    monkeypatch.delenv("ENLING_MEDIA_ROOT", raising=False)
    # 离线测试只替换依赖准备，仍通过独立解释器加载真实安装包。
    monkeypatch.setattr(pkg.runtime, "prepare", lambda *_: str(Path(Image.__file__).parents[1]))
    pack = pkg.build(Path(__file__).resolve().parents[1] / "applications/tmall_main_review", tmp_path)
    meta = pkg.install(str(pack), pkg.digest(pack.read_bytes()))
    name = meta["id"]
    assert [step["version"] for step in meta["steps"]] == ["1.0.0", "1.1.1"]
    assert pkg.execute(name, {})["failed_step"] == "排序筛选"
    assert not pkg.execute(name, {"paths": "1.png"})["ok"]
    with pytest.raises(ValueError, match="版本"):
        pkg.execute(name, {"_plugin_version": "2.0.0"})
    monkeypatch.setenv("ENLING_MEDIA_ROOT", str(tmp_path))
    for i in range(1, 6):
        Image.new("RGB", (20, 20)).save(tmp_path / f"{i}.png")
    # 第六张不存在也不应读取，因为只检查排序后入选的前五张。
    params = {"paths": "10.png,2.png,3.png,1.png,5.png,4.png"}
    result = pkg.execute(name, params)
    assert result["ok"] and result["excluded"] == ["10.png"]
    Image.new("RGB", (20, 15)).save(tmp_path / "2.png")
    failed = pkg.execute(name, params)
    assert not failed["ok"] and failed["failed_step"] == "比例检查"
    assert "第 2 张" in failed["errors"][0]
