#!/usr/bin/env python3
"""自动化 ① 改小结果对拍（独立可复跑）。

工单对应条款：
- 卡面 6，槽 0-4 已封口、槽 5 空；把槽数改成 3。
- “改完之后槽数是 6 还是 3，必须和所听的结果相反” → 本单唯一结果：拒绝，守住 6。
- 联调顺序：卡面改数 → 环面数槽 → 片段册高槽状态 → 索引作废指向 → 后挡卡面旁读，同一次刷新核对。
- 再改 8（已有段槽号不变）→ 再改相同的 8（段状态一行不动）→ 干净重启后卡面数字还在。
- 槽 4 为写入中时再改 3：不得偷偷封口、索引不得变已提交。
- 红-first：卡面还没有改槽入口时，本脚本必须失败（POST /api/卡面/槽数 不存在）。

对拍方式：期望全部由 harness.oracle_shrink 从 SQLite 原始行独立重算；
实际取卡面/环面/片段册/索引/后挡五个 HTTP 面 + 原始库快照双向核对。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import harness as H  # noqa: E402

NAME = "01_改小结果对拍"


def _detail(body) -> str:
    if isinstance(body, dict):
        return str(body.get("detail", body))
    return str(body)


def main() -> bool:
    c = H.Checks(NAME)

    # ================================================================
    # 主会话：同一块库、同一个服务进程走完工单的主走查序列
    # ================================================================
    with H.Server() as srv:
        db = srv.db_path
        c.section("摆场：真实开录 + 12 送帧，造出 槽0-4 已封口 / 槽5 空")
        H.build_block_c_sealed_0_4(srv)
        snap0 = H.db_snapshot(db)
        c.eq(card0 := H.card_of(srv, H.FRONT)["slot_count"], 6, "摆场后前卡槽数=6")
        c.eq(H.card_of(srv, H.REAR)["slot_count"], 4, "摆场后后卡槽数=4（种子）")

        # ---- 红-first 探测：卡面改槽入口是否存在 ----
        c.section("第 1 拍：卡面发起 6 → 3（工单反转裁决）")
        st, body = H.post_slot_count(srv, H.FRONT, 3)
        if st in (404, 405) or (st == 0 and isinstance(body, dict) and "HTTP Error" in str(body)):
            c.check(False, f"卡面还没有改槽入口：POST /api/卡面/槽数 → HTTP {st} body={body}")
            print("\n[RED] 卡面改槽入口缺失，改小结果对拍按 TDD 要求先失败。")
            return c.report()

        # ---- 裁决层：必须是拒绝（409），不是成功覆盖 ----
        c.eq(st, 409, "高槽（3/4）上有已封口：唯一结果=拒绝改小，返回 409")
        detail = _detail(body)
        c.contains(detail, "拒绝", "409 文案必须明说拒绝")
        c.contains(detail, "槽数", "409 文案必须交代槽数")

        orc = H.oracle_shrink(db, H.FRONT, 3)
        c.eq(orc["action"], "rejected", "独立 oracle 裁决=rejected")
        c.eq(orc["expected_count"], 6, "独立 oracle 期望槽数=6（与所听指令 3 相反）")
        c.eq(orc["blockers"], [(3, "已封口"), (4, "已封口")],
             "独立 oracle 算出的高槽阻挡=槽3/槽4 已封口")

        # ---- 联调第 1 面：卡面 ----
        card = H.card_of(srv, H.FRONT)
        c.eq(card["slot_count"], 6, "【卡面】数字守住 6，没有被改成皮 3")
        c.eq(card["sealed"], 5, "【卡面】已封口计数仍为 5")
        c.eq(card["writing"], 0, "【卡面】写入中计数仍为 0")
        c.eq(card["holes"], 0, "【卡面】空洞计数仍为 0")

        # ---- 联调第 2 面：环面数槽 ----
        face = H.get_face(srv, H.FRONT)
        slots = face["slots"]
        c.eq([s["slot_no"] for s in slots], list(range(6)),
             "【环面】圆盘只画槽 0..5，数量=卡面槽数 6（不画范围外槽）")
        state_by_slot = {int(s["slot_no"]): s["state"] for s in slots}
        expect_states = {0: "已封口", 1: "已封口", 2: "已封口",
                         3: "已封口", 4: "已封口", 5: "空"}
        c.eq(state_by_slot, expect_states, "【环面】槽0-4 仍已封口、槽5 空；高槽 3/4 还在圆盘上")
        c.eq({int(s["slot_no"]): s["segment_id"] for s in slots if s["state"] != "空"},
             {n: snap0["segments"][n]["id"] for n in range(5)},
             "【环面】各槽 segment_id 与原始 segments 行一一对应")

        # ---- 联调第 3 面：片段册高槽状态，必须与圆盘一致 ----
        book = [r for r in H.get_book(srv) if int(r["camera_id"]) == H.FRONT]
        book_by_slot = {int(r["slot_no"]): r for r in book}
        c.eq(len(book), 5, "【片段册】前挡仍是 5 个片段，没有增删")
        for n in (3, 4):
            br = book_by_slot[n]
            fr = next(s for s in slots if int(s["slot_no"]) == n)
            c.eq(br["state"], "已封口", f"【片段册】高槽 {n} 状态=已封口（与圆盘一致）")
            c.eq(br["index_state"], "已提交", f"【片段册】高槽 {n} 索引态=已提交")
            c.eq(int(br["id"]), int(fr["segment_id"]),
                 f"【片段册】槽 {n} 行 id 与圆盘槽指向同一段")

        # ---- 联调第 4 面：索引作废指向（拒绝路不应产生任何作废） ----
        idx_rows = [r for r in H.get_index(srv)]
        front_seg_ids = {s["id"] for s in snap0["segments"] if s["camera_id"] == H.FRONT}
        front_idx = [r for r in idx_rows if int(r["segment_id"]) in front_seg_ids]
        c.eq(len(front_idx), 5, "【索引】前挡 5 条索引行都在")
        c.eq(sorted(r["state"] for r in front_idx), ["已提交"] * 5,
             "【索引】5 条索引全部仍为已提交，高槽索引没有被作废")
        c.check(not any(r["state"] == "作废" for r in front_idx),
                "【索引】拒绝改小没有产生任何『作废』指向")

        # ---- 原始库对拍：整库每一行都必须回到/保持摆场后快照 ----
        snap_after_reject = H.db_snapshot(db)
        c.eq(snap_after_reject, snap0,
             "【原始库对拍】6→3 被拒后 cameras/cards/segments/index_lines/power_cuts/rules 逐行不变")
        rear0 = H.camera_snapshot(snap0, H.REAR)
        rear1 = H.camera_snapshot(snap_after_reject, H.REAR)
        c.eq(rear1, rear0, "【后挡旁读】拒绝前挡后，后挡全部原始行不变")

        # ---- 第 2 拍：6 → 8（改大；已有段槽号不变） ----
        c.section("第 2 拍：6 → 8（改大不影响已有段）")
        st, body = H.post_slot_count(srv, H.FRONT, 8)
        c.eq(st, 200, f"6→8 返回 200（实际 {st} {body if st != 200 else ''}）")
        if st == 200:
            c.eq(body.get("action"), "expanded", "响应 action=expanded")
            c.eq(body.get("slot_count"), 8, "响应新槽数=8")
            c.eq(body.get("previous_slot_count"), 6, "响应旧槽数=6")
        snap_expand = H.db_snapshot(db)
        c.eq(snap_expand["segments"], snap0["segments"], "改大后 segments 行（含 slot_no/状态/帧/时间戳）一行不动")
        c.eq(snap_expand["index_lines"], snap0["index_lines"], "改大后 index_lines 一行不动")
        c.eq(snap_expand["cameras"], snap0["cameras"], "改大后 cameras 一行不动")
        c.eq(snap_expand["power_cuts"], snap0["power_cuts"], "改大后 power_cuts 一行不动")
        expected_cards = [dict(r) for r in snap0["cards"]]
        for r in expected_cards:
            if r["camera_id"] == H.FRONT:
                r["slot_count"] = 8
        c.eq(snap_expand["cards"], expected_cards, "cards 只有前卡 slot_count 6→8，后卡不动")
        face8 = H.get_face(srv, H.FRONT)
        c.eq([s["slot_no"] for s in face8["slots"]], list(range(8)), "【环面】改大后画 0..7 共 8 槽")
        st8 = {int(s["slot_no"]): s["state"] for s in face8["slots"]}
        c.eq([st8[n] for n in range(5)], ["已封口"] * 5, "【环面】原槽 0-4 封口原样")
        c.eq([st8[n] for n in (5, 6, 7)], ["空", "空", "空"], "【环面】新增槽 5-7 为空")

        # ---- 第 3 拍：8 → 8（相同值 no-op，段状态一行不动） ----
        c.section("第 3 拍：8 → 8（同值无变化）")
        snap_same_before = H.db_snapshot(db)
        book_before = H.get_book(srv)
        idx_before = H.get_index(srv)
        st, body = H.post_slot_count(srv, H.FRONT, 8)
        c.eq(st, 200, f"8→8 返回 200（实际 {st}）")
        if st == 200:
            c.eq(body.get("action"), "unchanged", "响应 action=unchanged")
            c.eq(body.get("changed"), False, "响应 changed=false")
        snap_same_after = H.db_snapshot(db)
        c.eq(snap_same_after, snap_same_before, "同值提交后整库逐行不变（段状态一行不动）")
        c.eq(H.get_book(srv), book_before, "片段册 JSON 与调用前完全一致")
        c.eq(H.get_index(srv), idx_before, "索引 JSON 与调用前完全一致")
        c.eq(H.card_of(srv, H.FRONT)["slot_count"], 8, "卡面仍显示 8")

        # ---- 第 4 拍：干净停服务再拉起，卡面数字持久 ----
        c.section("第 4 拍：停干净再拉起（同库重启，卡面数字还在）")
        srv.stop()
        srv2 = H.Server(db_path=db, port=H.free_port())
        try:
            srv2.start()
            c.eq(H.card_of(srv2, H.FRONT)["slot_count"], 8,
                 "【重启持久】进程重新起来后前卡槽数仍是 8")
            face_r = H.get_face(srv2, H.FRONT)
            c.eq(len(face_r["slots"]), 8, "【重启持久】圆盘仍是 8 槽")
            sr = {int(s["slot_no"]): s for s in face_r["slots"]}
            c.eq([sr[n]["state"] for n in range(5)], ["已封口"] * 5,
                 "【重启持久】槽 0-4 封口随库恢复")
            c.eq(H.db_snapshot(db), snap_same_after, "【重启持久】重启后原始库与停前一致")
            c.eq(H.card_of(srv2, H.REAR)["slot_count"], 4, "【重启持久】后挡槽数仍是 4")
        finally:
            srv2.stop()

    # ================================================================
    # 变体场景：槽 4 是写入中，再改 3 —— 两条路都不许偷偷封口/提交索引
    # ================================================================
    c.section("变体：槽 4 写入中 + 6→3（不得封口、不得提交索引）")
    with H.Server() as w:
        H.build_writing_at_slot4(w)
        wdb = w.db_path
        wsnap = H.db_snapshot(wdb)
        wface_before = H.get_face(w, H.FRONT)
        w4_before = next(s for s in wface_before["slots"] if int(s["slot_no"]) == 4)
        c.eq((w4_before["state"], w4_before["frames"], w4_before["index_state"]),
             ("写入中", 3, "未提交"), "摆场确认：槽 4 写入中/3 帧/索引未提交")

        st, body = H.post_slot_count(w, H.FRONT, 3)
        c.eq(st, 409, f"写入中落在高槽时同样拒绝（实际 {st}）")
        c.contains(_detail(body), "拒绝", "拒绝文案")
        worc = H.oracle_shrink(wdb, H.FRONT, 3)
        c.eq(worc["action"], "rejected", "oracle 裁决拒绝")
        c.eq(worc["blockers"], [(3, "已封口"), (4, "写入中")], "阻挡含槽3封口与槽4写入中")

        c.eq(H.db_snapshot(wdb), wsnap, "拒绝后整库逐行不变（写入中段没有被任何写操作碰到）")
        wface_after = H.get_face(w, H.FRONT)
        w4_after = next(s for s in wface_after["slots"] if int(s["slot_no"]) == 4)
        c.eq((w4_after["state"], w4_after["frames"], w4_after["index_state"],
              w4_after["segment_id"]),
             ("写入中", 3, "未提交", w4_before["segment_id"]),
             "【环面】槽 4 仍是写入中/3 帧/未提交，同一段")
        wbook4 = next(r for r in H.get_book(w)
                       if int(r["camera_id"]) == H.FRONT and int(r["slot_no"]) == 4)
        c.eq((wbook4["state"], wbook4["index_state"]), ("写入中", "未提交"),
             "【片段册】槽 4 没有被收成已封口")
        widx4 = next(r for r in H.get_index(w) if int(r["slot_no"]) == 4
                     and r.get("camera_name") == "前挡")
        c.eq((widx4["state"], widx4["seg_state"]), ("未提交", "写入中"),
             "【索引】槽 4 的索引仍未提交，没有变已提交/作废")
        c.eq(H.card_of(w, H.FRONT)["writing"], 1, "卡面在写计数仍为 1")

        # 再试一次（重试改小）：结论必须一致且依旧零改动
        st2, body2 = H.post_slot_count(w, H.FRONT, 3)
        c.eq(st2, 409, "重试 6→3 仍被拒绝")
        c.eq(H.db_snapshot(wdb), wsnap, "重试后库仍逐行不变")

    # ================================================================
    # 入参边界
    # ================================================================
    c.section("边界：非法槽数 / 不存在机位")
    with H.Server() as e:
        H.build_block_c_sealed_0_4(e)
        st, _ = H.post_slot_count(e, H.FRONT, 0)
        c.check(st in (400, 422), f"槽数 0 应被拒（400/422），实际 {st}")
        st, _ = H.post_slot_count(e, H.FRONT, 99999)
        c.check(st in (400, 422), f"槽数 99999 应被拒（400/422），实际 {st}")
        st, _ = H.post_slot_count(e, 999, 5)
        c.eq(st, 404, "不存在的 camera_id 返回 404")
        # 合法的无冲突改小（槽 5 空，收到 5：高阈值 5 以上无段）应成功且不碰段
        st, body = H.post_slot_count(e, H.FRONT, 5)
        c.eq(st, 200, f"6→5（槽5为空、无高槽段）应成功（实际 {st} {body if st != 200 else ''}）")
        if st == 200:
            c.eq(body.get("action"), "shrunk", "action=shrunk")
            c.eq(H.card_of(e, H.FRONT)["slot_count"], 5, "卡面槽数=5")
            f5 = H.get_face(e, H.FRONT)
            c.eq([s["slot_no"] for s in f5["slots"]], list(range(5)), "圆盘只剩槽 0..4")
            c.eq([s["state"] for s in f5["slots"]], ["已封口"] * 5, "槽 0-4 封口全部保全")

    ok = c.report()
    if ok:
        print("\n[GREEN] 改小结果对拍：唯一结果（6→3 拒绝守 6）+ 五面对拍 + 扩容/同值/重启/写入中变体全部一致。")
    else:
        print("\n[RED] 改小结果对拍存在失败项（见上）。")
    return ok


if __name__ == "__main__":
    sys.exit(H.run_script(main))
