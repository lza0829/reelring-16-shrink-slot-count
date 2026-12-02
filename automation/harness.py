"""环录匣（reelring-16 改槽数）四条自动化的公共 harness。

设计原则（与任务工厂家族脚本一致）：
- 脚本自身只依赖 Python 标准库；被测服务是真实 uvicorn 子进程，
  每个场景一块独立临时库（REELRING_DB 指向临时文件），互不污染。
- 所有“期望”都由独立 oracle 从 SQLite 原始行重算，不调用被测视图，
  做到真正的“对拍”。
- 故障注入/进程掐断/同库重启都在这里提供原语，供 03 号脚本复跑。

四条脚本：
  01_shrink_crosscheck.py   改小结果对拍（含 6→3 反转裁决、五面同刷核对、重启持久）
  02_low_seals_preserved.py 低槽封口保全（拒绝路 + 无高槽段成功路）
  03_shrink_rollback.py     改中失败回退（故障连接 + REELRING_FAULT 进程掐断重启）
  04_rear_card_corroboration.py 后挡槽数旁证
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
EVIDENCE_DIR = Path(__file__).resolve().parent / "evidence"

# 让 03 号脚本可以在进程内直接 import app.services / app.db（需要装了后端依赖的解释器）。
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

FRONT = 1  # 前挡 / 前卡，种子槽数 6
REAR = 2   # 后挡 / 后卡，种子槽数 4

# 本单唯一裁决态度：高槽号上还有“在册段”时，改小一律【拒绝】，槽数不动。
# 工单原话：6→3 这张卡“改完之后槽数是 6 还是 3，必须和所听的结果相反”——
# 所听的指令值是 3，卡面结果必须相反 => 守住 6（拒绝改小）。
STANCE = "reject-if-high-segments"
BLOCKING_STATES = ("写入中", "已封口", "空洞")


# ---------------------------------------------------------------- 解释器/端口

def pick_python() -> str:
    """运行 uvicorn 子进程的解释器：优先显式环境变量，其次项目 venv，再其次 /tmp 准备好的 venv。"""
    env_py = os.environ.get("REELRING_PYTHON")
    if env_py and Path(env_py).exists():
        return env_py
    for cand in (ROOT / ".venv" / "bin" / "python", Path("/tmp/reelvenv/bin/python")):
        if cand.exists():
            return str(cand)
    return sys.executable


def free_port() -> int:
    sock = __import__("socket").socket()
    try:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])
    finally:
        sock.close()


# ---------------------------------------------------------------- HTTP 客户端

def _maybe_json(text: str) -> Any:
    try:
        return json.loads(text)
    except Exception:
        return text


def http_raw(base: str, path: str, method: str = "GET", payload: Any = None,
             timeout: float = 15.0) -> tuple[int, Any]:
    """返回 (HTTP 状态码, 解析后的 JSON 或文本)。网络层失败返回 (0, {"_transport_error": ...})。"""
    url = base + urllib.parse.quote(path, safe="/?=&%")
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            text = resp.read().decode("utf-8", "replace")
            return int(resp.status), _maybe_json(text)
    except urllib.error.HTTPError as exc:
        text = exc.read().decode("utf-8", "replace")
        return int(exc.code), _maybe_json(text)
    except Exception as exc:  # 连接被掐断/重置等，交给断言层判定
        return 0, {"_transport_error": f"{type(exc).__name__}: {exc}"}


# ---------------------------------------------------------------- 真实服务

class Server:
    """一块临时库 + 一个真实 uvicorn 进程的生命周期。"""

    def __init__(self, db_path: str | Path | None = None, port: int | None = None,
                 fault: str | None = None, python: str | None = None,
                 log_path: str | Path | None = None):
        self.tmpdir = Path(tempfile.mkdtemp(prefix="reelring-auto-"))
        self.db_path = Path(db_path) if db_path else self.tmpdir / "reelring.db"
        self.port = int(port) if port else free_port()
        self.fault = fault
        self.python = python or pick_python()
        self.log_path = Path(log_path) if log_path else self.tmpdir / "uvicorn.log"
        self.proc: subprocess.Popen | None = None
        self._logf = None

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self, timeout: float = 45.0) -> "Server":
        env = dict(os.environ)
        env["REELRING_DB"] = str(self.db_path)
        if self.fault:
            env["REELRING_FAULT"] = self.fault
        env["PYTHONUNBUFFERED"] = "1"
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self._logf = open(self.log_path, "wb")
        self.proc = subprocess.Popen(
            [self.python, "-m", "uvicorn", "app.main:app",
             "--app-dir", str(BACKEND), "--host", "127.0.0.1",
             "--port", str(self.port), "--log-level", "warning"],
            cwd=str(BACKEND), env=env, stdout=self._logf, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
        )
        deadline = time.time() + timeout
        last_err = None
        while time.time() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(
                    f"uvicorn 提前退出 code={self.proc.returncode}；日志 {self.log_path}\n{self.read_log()}")
            try:
                status, _ = http_raw(self.base, "/api/健康", timeout=2.0)
                if status == 200:
                    return self
            except Exception as exc:  # 启动中端口还没好
                last_err = exc
            time.sleep(0.25)
        raise TimeoutError(f"等待服务就绪超时：{last_err}\n{self.read_log()}")

    def read_log(self, limit: int = 6000) -> str:
        try:
            return self.log_path.read_text(errors="replace")[-limit:]
        except Exception:
            return ""

    def stop(self, timeout: float = 12.0) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                try:
                    self.proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
        if self._logf is not None:
            try:
                self._logf.close()
            except Exception:
                pass
            self._logf = None

    def wait_exit(self, timeout: float = 15.0) -> int | None:
        if self.proc is None:
            return None
        try:
            self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            return None
        return self.proc.returncode

    def __enter__(self) -> "Server":
        return self.start()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.stop()


# ---------------------------------------------------------------- API 薄封装

def api(srv: Server, path: str, method: str = "GET", payload: Any = None,
        timeout: float = 15.0) -> tuple[int, Any]:
    return http_raw(srv.base, path, method, payload, timeout=timeout)


def get_cards(srv: Server) -> list[dict]:
    st, body = api(srv, "/api/卡面")
    assert st == 200 and isinstance(body, list), f"GET /卡面 失败 status={st} body={body}"
    return body


def card_of(srv: Server, camera_id: int) -> dict:
    for row in get_cards(srv):
        if int(row["camera_id"]) == camera_id:
            return row
    raise AssertionError(f"卡面没有 camera_id={camera_id}")


def get_face(srv: Server, camera_id: int = FRONT) -> dict:
    st, body = api(srv, f"/api/环面?camera_id={camera_id}")
    assert st == 200 and isinstance(body, dict), f"GET /环面 失败 status={st} body={body}"
    return body


def get_book(srv: Server) -> list[dict]:
    st, body = api(srv, "/api/片段")
    assert st == 200 and isinstance(body, list), f"GET /片段 失败 status={st} body={body}"
    return body


def get_index(srv: Server) -> list[dict]:
    st, body = api(srv, "/api/索引")
    assert st == 200 and isinstance(body, list), f"GET /索引 失败 status={st} body={body}"
    return body


def post_slot_count(srv: Server, camera_id: int, slot_count: int,
                    timeout: float = 15.0) -> tuple[int, Any]:
    return api(srv, "/api/卡面/槽数", "POST",
               {"camera_id": camera_id, "slot_count": slot_count}, timeout=timeout)


def start_recording(srv: Server, camera_id: int = FRONT) -> tuple[int, Any]:
    return api(srv, f"/api/机位/{camera_id}/开录", "POST")


def stop_recording(srv: Server, camera_id: int = FRONT) -> tuple[int, Any]:
    return api(srv, f"/api/机位/{camera_id}/停录", "POST")


def push_frames(srv: Server, times: int, camera_id: int = FRONT) -> list[tuple[int, Any]]:
    out = []
    for _ in range(times):
        out.append(api(srv, "/api/采集/送帧", "POST", {"camera_id": camera_id}))
    return out


# ---------------------------------------------------------------- 原始库快照 + 独立 oracle

def raw_connect(db_path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def db_snapshot(db_path: str | Path) -> dict[str, list[dict]]:
    """从 SQLite 原始行取全量可持久化状态（独立于任何 API 视图）。"""
    conn = raw_connect(db_path)
    try:
        return {
            "cameras": [dict(r) for r in conn.execute(
                "SELECT id,name,mount,rec_state FROM cameras ORDER BY id")],
            "cards": [dict(r) for r in conn.execute(
                "SELECT id,camera_id,label,slot_count FROM media_cards ORDER BY id")],
            "segments": [dict(r) for r in conn.execute(
                """SELECT id,camera_id,slot_no,seq,state,frames,index_state,
                          opened_at,sealed_at FROM segments ORDER BY id""")],
            "index_lines": [dict(r) for r in conn.execute(
                "SELECT id,segment_id,state,at FROM index_lines ORDER BY id")],
            "power_cuts": [dict(r) for r in conn.execute(
                "SELECT id,camera_id,segment_id,result,at FROM power_cuts ORDER BY id")],
            "rules": [dict(r) for r in conn.execute(
                "SELECT id,frames_per_seg,full_policy FROM ring_rules ORDER BY id")],
        }
    finally:
        conn.close()


def camera_snapshot(snap: dict[str, list[dict]], camera_id: int) -> dict[str, Any]:
    """只取某一台机位相关的行，用于后挡旁证。"""
    return {
        "camera": [c for c in snap["cameras"] if c["id"] == camera_id],
        "card": [c for c in snap["cards"] if c["camera_id"] == camera_id],
        "segments": [s for s in snap["segments"] if s["camera_id"] == camera_id],
        "index_lines": [i for i in snap["index_lines"]
                        if any(s["id"] == i["segment_id"]
                               for s in snap["segments"] if s["camera_id"] == camera_id)],
        "power_cuts": [p for p in snap["power_cuts"] if p["camera_id"] == camera_id],
    }


def oracle_shrink(db_path: str | Path, camera_id: int, new_count: int) -> dict[str, Any]:
    """独立裁决器：只看原始行，按本单唯一态度计算这次改槽“应当”得到什么。

    返回：
      action = unchanged | expanded | rejected | shrunk
      expected_count / accepted / blockers[(slot_no,state),...] / reason
    """
    snap = db_snapshot(db_path)
    card = next((c for c in snap["cards"] if c["camera_id"] == camera_id), None)
    if card is None:
        return {"action": "no-card", "accepted": False, "expected_count": None,
                "blockers": [], "reason": "机位没有卡"}
    old = int(card["slot_count"])
    if new_count == old:
        return {"action": "unchanged", "accepted": True, "expected_count": old,
                "old": old, "new": new_count, "blockers": [],
                "reason": "槽数与现值相同，无变化"}
    if new_count > old:
        return {"action": "expanded", "accepted": True, "expected_count": new_count,
                "old": old, "new": new_count, "blockers": [],
                "reason": "改大只改卡面槽数，已有段槽号不动"}
    blockers = sorted(
        {(int(s["slot_no"]), s["state"]) for s in snap["segments"]
         if s["camera_id"] == camera_id
         and int(s["slot_no"]) >= new_count
         and s["state"] in BLOCKING_STATES}
    )
    if blockers:
        return {"action": "rejected", "accepted": False, "expected_count": old,
                "old": old, "new": new_count, "blockers": blockers,
                "reason": f"高槽号 {blockers} 上还有段；本卡唯一态度是拒绝改小，槽数守住 {old}"}
    return {"action": "shrunk", "accepted": True, "expected_count": new_count,
            "old": old, "new": new_count, "blockers": [],
            "reason": "新槽数以上没有在册段，改小成立且不触碰任何段"}


# ---------------------------------------------------------------- 摆场（全部走真实 HTTP 采集链路）

def build_block_c_sealed_0_4(srv: Server) -> dict[int, dict]:
    """工单 Block C 摆场：前卡写着 6；槽 0-4 都有已封口；槽 5 空着。

    种子自带槽 0/1 两段已封口（每段 4 帧、索引已提交）。
    真实开录后送 12 帧（环规每段 4 帧）→ 依次封出槽 2/3/4 三段。
    """
    st, body = start_recording(srv, FRONT)
    assert st == 200, f"开录失败 status={st} body={body}"
    pushes = push_frames(srv, 12, FRONT)
    bad = [(i, s, b) for i, (s, b) in enumerate(pushes, 1) if s != 200]
    assert not bad, f"送帧失败：{bad[:3]}"
    st, body = stop_recording(srv, FRONT)
    assert st == 200, f"停录失败 status={st} body={body}"
    face = get_face(srv, FRONT)
    by_slot = {int(x["slot_no"]): x for x in face["slots"]}
    assert len(face["slots"]) == 6, f"摆场应有 6 个槽，实际 {len(face['slots'])}"
    for n in range(5):
        assert by_slot[n]["state"] == "已封口", f"槽 {n} 摆场应为已封口，实际 {by_slot[n]['state']}"
    assert by_slot[5]["state"] == "空", f"槽 5 摆场应为空，实际 {by_slot[5]['state']}"
    return by_slot


def build_writing_at_slot4(srv: Server) -> dict[int, dict]:
    """变体摆场：槽 0-3 已封口；槽 4 上是一段【写入中】（已送 3 帧、未封口、索引未提交）；槽 5 空。"""
    st, body = start_recording(srv, FRONT)
    assert st == 200, f"开录失败 status={st} body={body}"
    pushes = push_frames(srv, 8, FRONT)  # 封出槽 2、槽 3
    assert all(s == 200 for s, _ in pushes), "前 8 帧送帧失败"
    pushes = push_frames(srv, 3, FRONT)   # 开槽 4 的新段，写到第 3 帧
    assert all(s == 200 for s, _ in pushes), "后 3 帧送帧失败"
    face = get_face(srv, FRONT)
    by_slot = {int(x["slot_no"]): x for x in face["slots"]}
    assert by_slot[4]["state"] == "写入中", f"槽 4 应为写入中，实际 {by_slot[4]['state']}"
    assert int(by_slot[4]["frames"]) == 3, f"槽 4 应 3 帧，实际 {by_slot[4]['frames']}"
    assert by_slot[4]["index_state"] == "未提交"
    for n in range(4):
        assert by_slot[n]["state"] == "已封口", f"槽 {n} 应为已封口，实际 {by_slot[n]['state']}"
    return by_slot


def fingerprint_segments(snap: dict, camera_id: int) -> list[tuple]:
    return [tuple(sorted(s.items())) for s in camera_snapshot(snap, camera_id)["segments"]]


# ---------------------------------------------------------------- 断言报告

class Checks:
    def __init__(self, name: str):
        self.name = name
        self.passed = 0
        self.failed = 0
        self.lines: list[str] = []

    def section(self, title: str) -> None:
        self.lines.append("")
        self.lines.append(f"── {title} ──")

    def check(self, cond: bool, msg: str) -> bool:
        if cond:
            self.passed += 1
            self.lines.append(f"  PASS  {msg}")
        else:
            self.failed += 1
            self.lines.append(f"  FAIL  {msg}")
        return bool(cond)

    def eq(self, actual: Any, expected: Any, msg: str) -> bool:
        return self.check(
            actual == expected,
            f"{msg}｜期望={expected!r} 实际={actual!r}",
        )

    def contains(self, haystack: str, needle: str, msg: str) -> bool:
        return self.check(needle in haystack, f"{msg}｜应包含 {needle!r}，实际 {haystack[:200]!r}")

    def report(self) -> bool:
        print("\n".join(self.lines))
        print(f"\n===== [{self.name}] 通过 {self.passed} 条，失败 {self.failed} 条 =====")
        return self.failed == 0


def run_script(main_fn) -> int:
    """脚本入口：捕获断言/异常，统一退出码。"""
    try:
        ok = main_fn()
    except Exception as exc:
        import traceback
        traceback.print_exc()
        print(f"\n[脚本异常] {type(exc).__name__}: {exc}")
        return 2
    return 0 if ok else 1
