"""测试统一数据目录。

必须在**任何** test 模块被导入之前把 80ERA_DATA_DIR 指向临时目录：
个别测试模块（如 test_agent_platform）只 `from app.main import app`，不自己设环境变量，
没有这一层时 `app.data_paths` 会退回到 `%LOCALAPPDATA%\\80era`——那正是源码模式下
工作台真正在用的数据目录。结果就是跑一次测试往真实库里写字，第二次再跑还会因为
历史回填撞 UNIQUE 约束在 import 阶段就炸掉。

各测试模块里的 `if not os.environ.get("80ERA_DATA_DIR")` 保留：单独跑某一个文件时
它们给出的前缀更有辨识度（80era-images-test- 之类），这里只是兜底。
"""
import os
import tempfile

if not os.environ.get("80ERA_DATA_DIR"):
    os.environ["80ERA_DATA_DIR"] = tempfile.mkdtemp(prefix="80era-pytest-")
