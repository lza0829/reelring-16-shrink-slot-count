#!/usr/bin/env python3
"""自动化 ③ 改中失败回退 —— 中文名入口。

实际逻辑在同目录 `03_shrink_rollback.py`（也可直接运行该文件）。
"""
import runpy
import sys
from pathlib import Path

here = Path(__file__).resolve().parent
sys.path.insert(0, str(here))
runpy.run_path(str(here / "03_shrink_rollback.py"), run_name="__main__")
