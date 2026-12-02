#!/usr/bin/env python3
"""自动化 ② 低槽封口保全（独立可复跑）。

工单红线：
- 6→3 被拒绝时，低槽（槽 0/1/2，新范围 3 之内）原来的已封口必须原样；
  高槽（3/4）的封口在本单拒绝态度下也继续封着。
- 即使走“改小成功”的分支（仅当新槽数以上没有任何在册段），
  也绝不允许把低槽号上的已封口覆盖掉、把索引作废。
本脚本用整行指纹（segments + index_lines 全列）逐段比对，而不是只看状态字。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import harness as H  # noqa: E402

NAME = "02_低槽封口保全"


def seg_fingerprints(snap: dict, camera_id: int) -> dict[int, tuple]:
    """每个片段 id 的整行指纹（含 slot_no/seq/state/frames/index_state/时间戳）。"""
    return {s["id"]: tuple(sorted(s.items()))
            for s in H.camera_snapshot(snap, camera_id)["segments"]}


def idx_fingerprints(snap: dict, camera_id: int) -> dict[int, tuple]:
    seg_ids = {s["id"] for s in H.camera_snapshot(snap, camera_id)["segments"]}
    return {i["id"]: tuple(sorted(i.items()))
            for i in snap["index_lines"] if i["segment_id"] in seg_ids}


def main() -> bool:
    c = H.Checks(NAME)

    # ================================================================
    # 场景 L1：Block C 摆场（槽0-4 封口），6→3 被拒绝 —— 低槽封口逐行保全
    # ================================================================
    c.section("L1 拒绝路：6→3，低槽 0/1/2 与高槽 3/4 的封口整行不动")
    with H.Server() as srv:
        db = srv.db_path
        H.build_block_c_sealed_0_4(srv)
        before = H.db_snapshot(db)
        seg_fp_before = seg_fingerprints(before, H.FRONT)
        idx_fp_before = idx_fingerprints(before, H.FRONT)
        low_ids = [s["id"] for s in before["segments"]
                   if s["camera_id"] == H.FRONT and s["slot_no"] < 3]
        high_ids = [s["id"] for s in before["segments"]
                    if s["camera_id"] == H.FRONT and s["slot_no"] >= 3]
        c.eq(len(low_ids), 3, "摆场：低槽（<3）有 3 段封口（槽0/1/2）")
        c.eq(len(high_ids), 2, "摆场：高槽（>=3）有 2 段封口（槽3/4）")

        st, body = H.post_slot_count(srv, H.FRONT, 3)
        c.eq(st, 409, "6→3 拒绝（409）")

        after = H.db_snapshot(db)
        seg_fp_after = seg_fingerprints(after, H.FRONT)
        idx_fp_after = idx_fingerprints(after, H.FRONT)
        c.eq(seg_fp_after, seg_fp_before, "前挡全部 5 个片段整行指纹不变")
        c.eq(idx_fp_after, idx_fp_before, "前挡全部 5 条索引整行指纹不变")
        for sid in low_ids:
            row = next(s for s in after["segments"] if s["id"] == sid)
            c.eq((row["slot_no"], row["state"], row["index_state"], row["frames"]),
                 (row["slot_no"], "已封口", "已提交", 4),
                 f"低槽片段 id={sid}：仍在原槽号、已封口、索引已提交、4 帧")
        for sid in high_ids:
            row = next(s for s in after["segments"] if s["id"] == sid)
            c.eq((row["state"], row["index_state"]), ("已封口", "已提交"),
                 f"高槽片段 id={sid}：拒绝后继续已封口/已提交，没有被覆盖或作废")
        c.eq(H.card_of(srv, H.FRONT)["slot_count"], 6, "卡面槽数仍 6")

        # 重试一次拒绝：保全结论依旧
        st2, _ = H.post_slot_count(srv, H.FRONT, 3)
        c.eq(st2, 409, "重复发起 6→3 仍拒绝")
        c.eq(H.db_snapshot(db), before, "重复拒绝后整库仍与摆场后完全一致")

        # 后挡在同一场景里也不受影响
        c.eq(H.card_of(srv, H.REAR)["slot_count"], 4, "后挡槽数仍 4")

    # ================================================================
    # 场景 L2：种子摆场（仅槽0/1 封口，槽2-5 空），6→2 无高槽段 → 成功改小
    # 重点：成功改小也绝不能覆盖低槽封口
    # ================================================================
    c.section("L2 成功路（无高槽段）：6→2，槽0/1 低槽封口逐行保全")
    with H.Server() as srv:
        db = srv.db_path
        before = H.db_snapshot(db)  # 全新库 + 种子：前挡恰好 id=1,2 两段
        front_segs = [s for s in before["segments"] if s["camera_id"] == H.FRONT]
        c.eq(sorted((s["slot_no"], s["state"]) for s in front_segs),
             [(0, "已封口"), (1, "已封口")], "摆场：种子前挡槽0/1 已封口，其余空")
        seg_fp_before = seg_fingerprints(before, H.FRONT)
        idx_fp_before = idx_fingerprints(before, H.FRONT)
        ids_before = {s["id"] for s in front_segs}

        st, body = H.post_slot_count(srv, H.FRONT, 2)
        c.eq(st, 200, f"6→2（新范围以上无段）应成功（实际 {st} {body if st != 200 else ''}）")
        if st == 200:
            c.eq(body.get("action"), "shrunk", "action=shrunk")
            c.eq(body.get("slot_count"), 2, "响应槽数=2")

        after = H.db_snapshot(db)
        c.eq(H.card_of(srv, H.FRONT)["slot_count"], 2, "卡面槽数=2")
        c.eq(seg_fingerprints(after, H.FRONT), seg_fp_before,
             "槽0/1 两个低槽封口的整行指纹（含 slot_no/状态/帧/时间戳）一行未变")
        c.eq(idx_fingerprints(after, H.FRONT), idx_fp_before,
             "槽0/1 的两条已提交索引整行未变，没有出现作废行")
        c.eq({s["id"] for s in after["segments"] if s["camera_id"] == H.FRONT},
             ids_before, "没有新增/删除片段")
        face = H.get_face(srv, H.FRONT)
        c.eq([s["slot_no"] for s in face["slots"]], [0, 1], "圆盘只剩槽 0/1")
        c.eq([(s["state"], s["index_state"], s["segment_id"]) for s in face["slots"]],
             [("已封口", "已提交", 1), ("已封口", "已提交", 2)],
             "圆盘上两个低槽封口指向原片段、索引已提交")
        book = [r for r in H.get_book(srv) if int(r["camera_id"]) == H.FRONT]
        c.eq(sorted((int(r["slot_no"]), r["state"], r["index_state"]) for r in book),
             [(0, "已封口", "已提交"), (1, "已封口", "已提交")],
             "片段册低槽封口状态与圆盘一致")
        c.eq(H.card_of(srv, H.REAR)["slot_count"], 4, "后挡槽数仍 4")

    # ================================================================
    # 场景 L3：Block C 摆场（槽0-4 封口、槽5 空），6→5（阈值 5 以上只有空槽）→ 成功
    # 五个封口全部落在新范围内，必须全部保全
    # ================================================================
    c.section("L3 成功路（仅空高槽）：6→5，槽0-4 五个封口全部保全")
    with H.Server() as srv:
        db = srv.db_path
        H.build_block_c_sealed_0_4(srv)
        before = H.db_snapshot(db)
        fp_before = seg_fingerprints(before, H.FRONT)
        st, body = H.post_slot_count(srv, H.FRONT, 5)
        c.eq(st, 200, f"6→5（槽5为空）应成功（实际 {st}）")
        if st == 200:
            c.eq(body.get("action"), "shrunk", "action=shrunk")
        after = H.db_snapshot(db)
        c.eq(seg_fingerprints(after, H.FRONT), fp_before, "5 个封口整行指纹全部不变")
        face = H.get_face(srv, H.FRONT)
        c.eq(len(face["slots"]), 5, "圆盘 5 槽")
        c.eq([s["state"] for s in face["slots"]], ["已封口"] * 5, "槽0-4 全部仍已封口")
        c.eq([s["index_state"] for s in face["slots"]], ["已提交"] * 5, "索引全部仍已提交")
        c.eq(H.card_of(srv, H.FRONT)["sealed"], 5, "卡面已封口计数=5")

    ok = c.report()
    print("\n[GREEN] 低槽封口保全：拒绝路与成功路的低槽封口/索引均整行保全。" if ok
          else "\n[RED] 低槽封口保全存在失败项（见上）。")
    return ok


if __name__ == "__main__":
    sys.exit(H.run_script(main))
