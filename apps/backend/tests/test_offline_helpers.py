"""离线执行脚本必须真的在仓库里，且路径可解析。

这些 local_*.py 由后端起子进程调用（语义复核 / 口型 / 配音 / 动作扫描），
不在 Python 包里，所以既不会被 import 检查到，也不会在打包时自动带上。
少一个文件的症状是「功能按钮点下去说缺少离线执行脚本」——离编译错误很远，
离用户很远，所以这里用测试把它们钉住。
"""
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]  # apps/backend/tests -> 仓库根
SCRIPTS = REPO / "scripts"

# app/ 里用 helper_path().with_name(...) 求出来的名字：改了文件名这里也要改。
HELPERS = [
    "local_vision_infer.py",
    "local_lip_sync.py",
    "local_video_lip_repair.py",
    "local_audio_transcribe.py",
    "local_motion_scan.py",
]


@pytest.mark.parametrize("name", HELPERS)
def test_helper_exists_and_compiles(name):
    path = SCRIPTS / name
    assert path.is_file(), f"缺少离线执行脚本：scripts/{name}（打包后功能会报「缺少离线执行脚本」）"
    source = path.read_text(encoding="utf-8")
    compile(source, str(path), "exec")


@pytest.mark.parametrize("name", HELPERS)
def test_helper_does_not_reference_absolute_machine_paths(name):
    """脚本要能在别人的机器上跑：不允许写死开发者本机路径。

    local_text_server.py 例外——它是本地文本模型服务，模型与包目录确实要靠参数或环境变量
    指定，且不在本测试范围内。
    """
    source = (SCRIPTS / name).read_text(encoding="utf-8")
    for marker in ("D:\\python_80era", "D:/python_80era", "D:\\ComfyUI", "D:/ComfyUI"):
        assert marker not in source, f"{name} 里写死了本机路径 {marker}，换台机器会崩"


def test_helper_paths_match_backend_expectation():
    """后端按 scripts/local_*.py 找脚本；确认每个 app 模块引用到的名字都在 HELPERS 里。"""
    app_dir = REPO / "apps" / "backend" / "app"
    referenced = set()
    for path in app_dir.glob("*.py"):
        for line in path.read_text(encoding="utf-8").splitlines():
            for chunk in line.split("'"):
                if chunk.startswith("local_") and chunk.endswith(".py"):
                    referenced.add(chunk)
    assert referenced, "没有在 app/ 里找到任何 local_*.py 引用，测试本身可能失效了"
    assert referenced <= set(HELPERS), f"以下脚本被后端引用但不在仓库里：{sorted(referenced - set(HELPERS))}"
