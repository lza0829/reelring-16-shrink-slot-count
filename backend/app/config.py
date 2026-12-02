from __future__ import annotations

import os
from pathlib import Path

PROJECT_NAME = "环录匣"

_DEFAULT_DB = Path(__file__).resolve().parents[2] / "data" / "reelring.db"


def current_db_path() -> Path:
    """每次连接都动态解析 REELRING_DB，便于自动化在进程内切换临时库。"""
    return Path(os.environ.get("REELRING_DB", str(_DEFAULT_DB)))


# 兼容旧引用：导入时的默认路径（db.connect 已改为每次调用 current_db_path()）
DB_PATH = current_db_path()
DB_PATH.parent.mkdir(parents=True, exist_ok=True)
