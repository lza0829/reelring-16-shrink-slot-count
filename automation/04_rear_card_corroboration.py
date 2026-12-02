#!/usr/bin/env python3
"""自动化 ④ 后挡槽数旁证（独立可复跑）。

工单红线：“改前挡不动后挡的槽数”“后挡槽数在改前挡前后相同”。
做法：同一块库、同一个服务进程里把前挡的完整改槽序列走完
（摆场 0-4 封口 → 6→3 被拒 → 6→8 扩容 → 8→8 同值 → 槽4写入中变体 → 重启），
每一拍都从四个独立位置旁读后挡：
  1) 原始 SQLite media_cards / cameras / segments / index_lines；
  2) GET /api/卡面 后卡行；
  3) GET /api/环面?camera_id=2 的槽位数与状态；
  4) GET /api/机位 后挡行的 slot_count。
全部必须与基线逐字一致；最后同库重启再旁读一次。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import harness as H  # noqa: E402

NAME = "04_后挡槽数旁证"


def rear_readings(srv: H.Server) -> dict:
    """后挡四个面的当前读数。"""
    snap = H.db_snapshot(srv.db_path)
    raw_rear = H.camera_snapshot(snap, H.REAR)
    card_row = H.card_of(srv, H.REAR)
    face_rear = H.get_face(srv, H.REAR)
    cam_rows = H.api(srv, "/api/机位")[1]
    cam_row = next(r for r in cam_rows if int(r["id"]) == H.REAR)
    return {
        "raw_card": raw_rear["card"],
        "raw_camera": raw_rear["camera"],
        "raw_segments": raw_rear["segments"],
        "raw_index": raw_rear["index_lines"],
        "raw_power_cuts": raw_rear["power_cuts"],
        "card_api": {k: card_row[k] for k in
                     ("camera_id", "label", "slot_count", "camera_name", "rec_state",
                      "sealed", "writing", "holes")},
        "face_slot_count": len(face_rear["slots"]),
        "face_states": [s["state"] for s in face_rear["slots"]],
        "camera_api_slot_count": int(cam_row["slot_count"]),
        "camera_api_rec": cam_row["rec_state"],
    }


def assert_rear_unchanged(c: H.Checks, tag: str, base: dict, now: dict) -> None:
    c.eq(now["raw_card"], base["raw_card"], f"[{tag}] 原始 media_cards 后卡行不变（slot_count=4）")
    c.eq(now["raw_camera"], base["raw_camera"], f"[{tag}] 原始 cameras 后挡行不变")
    c.eq(now["raw_segments"], base["raw_segments"], f"[{tag}] 后挡 segments 行不变")
    c.eq(now["raw_index"], base["raw_index"], f"[{tag}] 后挡 index_lines 行不变")
    c.eq(now["raw_power_cuts"], base["raw_power_cuts"], f"[{tag}] 后挡 power_cuts 行不变")
    c.eq(now["card_api"]["slot_count"], 4, f"[{tag}] /卡面 后卡 slot_count=4")
    c.eq(now["card_api"]["label"], "后卡", f"[{tag}] /卡面 后卡标签不变")
    c.eq(now["card_api"]["camera_name"], "后挡", f"[{tag}] /卡面 机位名不变")
    c.eq(now["card_api"]["sealed"], 0, f"[{tag}] /卡面 后挡已封口计数=0")
    c.eq(now["face_slot_count"], 4, f"[{tag}] /环面?camera_id=2 仍画 4 槽")
    c.eq(now["face_states"], ["空", "空", "空", "空"], f"[{tag}] 后挡四槽全空")
    c.eq(now["camera_api_slot_count"], 4, f"[{tag}] /机位 后挡 slot_count=4")
    c.eq(now["camera_api_rec"], "停录", f"[{tag}] /机位 后挡录制态仍停录")


def main() -> bool:
    c = H.Checks(NAME)

    with H.Server() as srv:
        c.section("基线：种子后挡 4 槽、无段；前挡摆场前先旁读一次")
        base = rear_readings(srv)
        c.eq(base["card_api"]["slot_count"], 4, "基线：后挡槽数=4")
        c.eq(base["face_states"], ["空"] * 4, "基线：后挡 4 空槽")

        H.build_block_c_sealed_0_4(srv)
        assert_rear_unchanged(c, "前挡摆场(开录+12送帧+停录)后", base, rear_readings(srv))

        c.section("前挡 6→3 被拒绝后，后挡旁读")
        st, body = H.post_slot_count(srv, H.FRONT, 3)
        c.eq(st, 409, "前挡 6→3 拒绝 409")
        c.eq(H.card_of(srv, H.FRONT)["slot_count"], 6, "前挡仍 6（反转裁决）")
        assert_rear_unchanged(c, "前挡 6→3 拒绝后", base, rear_readings(srv))

        c.section("前挡 6→8 扩容后，后挡旁读")
        st, body = H.post_slot_count(srv, H.FRONT, 8)
        c.eq(st, 200, f"前挡 6→8 成功（实际 {st}）")
        c.eq(H.card_of(srv, H.FRONT)["slot_count"], 8, "前挡已变 8")
        assert_rear_unchanged(c, "前挡 6→8 后", base, rear_readings(srv))

        c.section("前挡 8→8 同值 no-op 后，后挡旁读")
        st, _ = H.post_slot_count(srv, H.FRONT, 8)
        c.eq(st, 200, "前挡 8→8 返回 200")
        assert_rear_unchanged(c, "前挡 8→8 后", base, rear_readings(srv))

        c.section("前挡槽4写入中变体（独立摆场到同库不行——改用新库会话另验）")
        # 同库当前前挡槽0-4已封口；写入中变体在下面的独立服务里再做一次旁证
        # （后挡在新库仍是种子 4 槽，结论同样成立）。

        c.section("干净重启同库后，后挡旁读（持久 + 隔离）")
        db = srv.db_path
        srv.stop()
        srv2 = H.Server(db_path=db, port=H.free_port())
        try:
            srv2.start()
            base2 = rear_readings(srv2)
            assert_rear_unchanged(c, "重启后", base, base2)
            c.eq(H.card_of(srv2, H.FRONT)["slot_count"], 8, "对照：前挡 8 已持久化")
        finally:
            srv2.stop()

    # 写入中变体会话：前挡槽4写入中 + 6→3 拒绝，后挡全程不动
    c.section("写入中变体会话：前挡槽4写入中、6→3 拒绝，后挡仍 4 槽")
    with H.Server() as w:
        wbase = rear_readings(w)
        H.build_writing_at_slot4(w)
        assert_rear_unchanged(c, "前挡写入中摆场后", wbase, rear_readings(w))
        st, _ = H.post_slot_count(w, H.FRONT, 3)
        c.eq(st, 409, "前挡写入中 6→3 拒绝 409")
        assert_rear_unchanged(c, "前挡写入中拒绝后", wbase, rear_readings(w))

    ok = c.report()
    print("\n[GREEN] 后挡槽数旁证：前挡全部改槽动作（含重启/写入中变体）前后，后挡四个面完全一致。"
          if ok else "\n[RED] 后挡槽数旁证存在失败项（见上）。")
    return ok


if __name__ == "__main__":
    sys.exit(H.run_script(main))
