#!/usr/bin/env python3
"""自动化 ③ 改中失败回退（独立可复跑）。

工单条款：“改小做到一半数字已变、高槽段还没改完就失败，槽数和段状态必须回到改前”；
走查落点：6→3 摆场（槽0-4 已封口），掐断在“卡面数字已写成 3、高槽段尚未处理”那一拍，
重启后数字回到 6，槽 4 仍是改前的已封口。

两层验证：
A. 进程内 _FailConn 代理（家族 07 号范式）：在“槽数 UPDATE 已执行”和
   “高槽查询已执行”两拍各制造一次中断，断言整笔事务回滚、全表快照逐行回到改前，
   回滚后库仍干净（拒绝照常 409、扩容照常提交）。
B. 真进程掐断：uvicorn 带 REELRING_FAULT=after_count-kill 启动，
   服务在槽数 UPDATE 之后 os._exit(1)；随后用干净进程同库重启，核对回滚与持久状态。
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import harness as H  # noqa: E402

NAME = "03_改中失败回退"


class CutInterrupted(Exception):
    """模拟改槽进行到一半连接断开/进程被掐。"""


class _FailConn:
    """连接代理：语句照常交给真实连接（在同一事务内已执行、未提交），
    命中指定 SQL 片段时在该句执行后立即抛断。"""

    def __init__(self, real, fail_on: str):
        self._real = real
        self._fail_on = fail_on

    def execute(self, sql, params=()):
        cur = self._real.execute(sql, params)
        if self._fail_on in sql:
            raise CutInterrupted(f"在语句中途断开：{sql[:60]}")
        return cur

    def executemany(self, sql, seq):
        return self._real.executemany(sql, seq)

    def executescript(self, sql):
        return self._real.executescript(sql)

    def cursor(self):
        return self._real.cursor()

    def commit(self):
        return self._real.commit()

    def rollback(self):
        return self._real.rollback()

    def close(self):
        return self._real.close()

    def __getattr__(self, name):
        return getattr(self._real, name)


def _fresh_inproc_db() -> Path:
    tmp = Path(tempfile.mkdtemp(prefix="reelring-rollback-inproc-")) / "reelring.db"
    os.environ["REELRING_DB"] = str(tmp)  # 必须在 import app.config 之前
    from app.db import connect, init_schema
    from app.seed import seed_if_empty
    init_schema(connect())
    seed_if_empty()
    return tmp


def _build_block_c_inproc() -> None:
    """走真实服务函数摆场（与 HTTP 链路同一套代码）：槽0-4 封口、槽5 空。"""
    from app.db import db
    from app.services.ring import start_rec, stop_rec, push_frame
    with db() as conn:
        start_rec(conn, H.FRONT)
    for _ in range(12):
        with db() as conn:
            push_frame(conn, H.FRONT)
    with db() as conn:
        stop_rec(conn, H.FRONT)


def _interrupted_change(db_path: Path, fail_on: str) -> CutInterrupted:
    from app.db import connect
    from app.services.card_slots import change_slot_count
    real = connect()
    proxy = _FailConn(real, fail_on)
    try:
        change_slot_count(proxy, H.FRONT, 3)
        raise AssertionError("故障注入应当让改槽中途抛出 CutInterrupted")
    except CutInterrupted as exc:
        # 与路由事务边界一致：出错即回滚并关连接
        real.rollback()
        real.close()
        return exc


def part_a_fail_conn(c: H.Checks) -> bool:
    c.section("A. 进程内故障连接：两拍中断都必须整笔回滚")
    try:
        import fastapi  # noqa: F401
    except ImportError:
        c.check(False, "运行本脚本的解释器缺少 fastapi（请用装了 backend/requirements 的 Python）")
        return False

    db = _fresh_inproc_db()
    _build_block_c_inproc()
    before = H.db_snapshot(db)
    c.eq(H.oracle_shrink(db, H.FRONT, 3)["action"], "rejected", "摆场后 oracle 裁决 6→3=拒绝")
    slot4_before = next(s for s in before["segments"]
                        if s["camera_id"] == H.FRONT and s["slot_no"] == 4)
    c.eq((slot4_before["state"], slot4_before["index_state"]), ("已封口", "已提交"),
         "摆场：槽 4 改前是已封口/已提交")

    # 拍 1：槽数 UPDATE 已执行（数字在事务内已变 3），语句后立即断
    exc1 = _interrupted_change(db, fail_on="UPDATE media_cards")
    c.check(isinstance(exc1, CutInterrupted), "拍1 注入中断成功（槽数 UPDATE 后断开）")
    after1 = H.db_snapshot(db)
    c.eq(after1, before, "拍1 回滚后整库回到改前：槽数仍是 6，段/索引一行不动")
    card1 = next(r for r in after1["cards"] if r["camera_id"] == H.FRONT)
    c.eq(card1["slot_count"], 6, "拍1 后卡面槽数=6（没有停在半改的 3）")
    s4_1 = next(s for s in after1["segments"] if s["id"] == slot4_before["id"])
    c.eq((s4_1["state"], s4_1["index_state"], s4_1["frames"], s4_1["sealed_at"]),
         (slot4_before["state"], slot4_before["index_state"],
          slot4_before["frames"], slot4_before["sealed_at"]),
         "拍1 后槽 4 整行（含状态/索引/帧/封口时间）回到改前")

    # 拍 2：槽数 UPDATE 已执行，高槽查询已发出、高槽段还没处理时断
    exc2 = _interrupted_change(db, fail_on="FROM segments")
    c.check(isinstance(exc2, CutInterrupted), "拍2 注入中断成功（高槽处理窗口断开）")
    after2 = H.db_snapshot(db)
    c.eq(after2, before, "拍2 回滚后整库同样逐行回到改前")
    c.eq(next(r for r in after2["cards"] if r["camera_id"] == H.FRONT)["slot_count"], 6,
         "拍2 后卡面槽数=6")

    # 回滚后库是干净的：走真实事务，拒绝照常 409 且事务回滚
    from fastapi import HTTPException
    from app.db import db as db_ctx
    from app.services.card_slots import change_slot_count
    try:
        with db_ctx() as conn:
            change_slot_count(conn, H.FRONT, 3)
        c.check(False, "干净重试 6→3 应当抛出 409")
    except HTTPException as exc:
        c.eq(exc.status_code, 409, "回滚后干净重试：6→3 仍是 409 拒绝")
    c.eq(H.db_snapshot(db), before, "拒绝事务回滚后库仍与改前一致")

    # 再验证同库上合法扩容能正常提交（回滚没有弄脏库）
    with db_ctx() as conn:
        result = change_slot_count(conn, H.FRONT, 8)
    c.eq(result["action"], "expanded", "回滚后 6→8 扩容正常提交")
    committed = H.db_snapshot(db)
    c.eq(next(r for r in committed["cards"] if r["camera_id"] == H.FRONT)["slot_count"], 8,
         "扩容已提交：卡面槽数=8")
    c.eq(committed["segments"], before["segments"], "扩容不改任何段行")
    return True


def part_b_process_kill(c: H.Checks) -> bool:
    c.section("B. 真进程掐断：REELRING_FAULT=after_count-kill，掐后同库重启")
    kill_dir = Path(tempfile.mkdtemp(prefix="reelring-kill-"))
    kill_db = kill_dir / "reelring.db"

    srv = H.Server(db_path=kill_db, fault="after_count-kill")
    srv.start()
    try:
        H.build_block_c_sealed_0_4(srv)
        before = H.db_snapshot(kill_db)
        slot4_before = next(s for s in before["segments"]
                            if s["camera_id"] == H.FRONT and s["slot_no"] == 4)

        # 这一拍会在槽数 UPDATE 之后 os._exit(1)：HTTP 层必然看到连接中断
        st, body = H.post_slot_count(srv, H.FRONT, 3, timeout=10)
        code = srv.wait_exit(timeout=15)
        c.eq(code, 1, f"故障进程被 os._exit(1) 掐断（退出码={code}；http={st}）")
        c.check(st == 0, f"掐断当拍客户端收到传输层中断（status=0，实际 st={st} body={str(body)[:120]}）")
    finally:
        srv.stop()

    # 用干净进程、同一块库重新拉起
    srv2 = H.Server(db_path=kill_db, port=H.free_port())
    srv2.start()
    try:
        restarted = H.db_snapshot(kill_db)
        c.eq(restarted, before, "重启后整库回到掐断前：半改的槽数 3 已随进程死亡回滚")
        card = H.card_of(srv2, H.FRONT)
        c.eq(card["slot_count"], 6, "【重启】卡面数字回到 6")
        face = H.get_face(srv2, H.FRONT)
        c.eq([s["slot_no"] for s in face["slots"]], list(range(6)), "【重启】圆盘恢复 6 槽")
        states = {int(s["slot_no"]): s["state"] for s in face["slots"]}
        c.eq([states[n] for n in range(5)], ["已封口"] * 5, "【重启】槽0-4 封口全部恢复")
        s4 = next(s for s in restarted["segments"] if s["id"] == slot4_before["id"])
        c.eq((s4["slot_no"], s4["state"], s4["frames"], s4["index_state"], s4["sealed_at"]),
             (4, "已封口", 4, "已提交", slot4_before["sealed_at"]),
             "【重启】槽 4 仍是改前的状态（槽4/已封口/4帧/已提交/原封口时间）")
        c.eq(H.card_of(srv2, H.REAR)["slot_count"], 4, "【重启】后挡槽数仍 4")

        # 重启后干净重试：拒绝路径完整走完，返回 409 且库不变
        st, body = H.post_slot_count(srv2, H.FRONT, 3)
        c.eq(st, 409, "重启后干净重试 6→3：完整走拒绝并返回 409")
        c.eq(H.db_snapshot(kill_db), before, "重试拒绝后库仍等于掐断前快照")
    finally:
        srv2.stop()
    return True


def main() -> bool:
    c = H.Checks(NAME)
    ok_a = part_a_fail_conn(c)
    ok_b = part_b_process_kill(c)
    ok = c.report() and ok_a and ok_b
    print("\n[GREEN] 改中失败回退：故障连接两拍 + 进程掐断重启，槽数与段状态全部回到改前。"
          if ok else "\n[RED] 改中失败回退存在失败项（见上）。")
    return ok


if __name__ == "__main__":
    sys.exit(H.run_script(main))
