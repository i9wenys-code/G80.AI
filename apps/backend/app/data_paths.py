"""统一数据目录解析（供 main / model_center / project_admin 共用）。

背景：Windows 对未签名的 PyInstaller exe 限制写 %LOCALAPPDATA%，
实测报错 WinError 5 / 'attempt to write a readonly database'。
发行版统一把数据放在 exe 同目录的 data/，源码调试沿用 AppData/Local/80era。

优先级：环境变量 80ERA_DATA_DIR > 打包环境 exe 同目录 data > 源码环境 AppData/Local/80era。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path


def default_data_root() -> Path:
    override = os.environ.get("80ERA_DATA_DIR", "").strip()
    if override:
        return Path(override)
    if getattr(sys, "frozen", False):
        executable_dir = Path(sys.executable).resolve().parent
        # 发布布局把 Worker 放在 API 的 worker/ 子目录，二者必须共用账本与队列。
        if (executable_dir.name.lower() == "worker" and
                (executable_dir.parent / "80era-api.exe").is_file()):
            executable_dir = executable_dir.parent
        return executable_dir / "data"
    return Path.home() / "AppData" / "Local" / "80era"


DATA_ROOT = default_data_root()
DB_PATH = DATA_ROOT / "database" / "80era.db"
