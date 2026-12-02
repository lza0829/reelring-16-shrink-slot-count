#!/usr/bin/env python3
"""自动化 ④ 后挡槽数旁证 —— 中文名入口。

实际逻辑在同目录 `04_rear_card_corroboration.py`（也可直接运行该文件）。
"""
import runpy
import sys
from pathlib import Path

here = Path(__file__).resolve().parent
sys.path.insert(0, str(here))
runpy.run_path(str(here / "04_rear_card_corroboration.py"), run_name="__main__")
