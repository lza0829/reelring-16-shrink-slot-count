"""卡面槽数变更（reelring-16）。

这是改槽数的【唯一裁决点】，全系统只贯彻一种结果：

- 相同值：no-op，所有段行一行不动。
- 改大：只更新 media_cards.slot_count，已有段的 slot_no/状态/索引一律不动。
- 改小且新槽数之上仍有在册段（写入中 / 已封口 / 空洞）：
  【拒绝】。本单工单用两次“必须和所听的结果相反”钉死了这一态度——
  卡面 6、把槽数改成 3 时，所听的指令值是 3，卡面结果必须相反 => 槽数守住 6。
  实现上先在事务内写入新数字，再清点高槽段并抛出 409；
  路由的 db() 事务边界会整笔回滚，因此“拒绝却改了槽数”不可能提交，
  高槽段继续原状态（已封口不覆盖、写入中不封口），索引不作废。
- 改小且新槽数之上没有任何在册段：才提交新槽数；本服务不触碰任何段行。

注意：这是环槽拓扑重配置的策略闸门，不是磁盘配额/容量记账。
"""
from __future__ import annotations

import os

from fastapi import HTTPException

from app.services.common import now_iso
from app.services.ring import card_for

MIN_SLOT_COUNT = 1
MAX_SLOT_COUNT = 256

# 落在新范围之外、会被圆盘弃画的“在册段”状态。
# 已覆盖是历史墓碑（圆盘本就不画），不作为阻挡。
BLOCKING_STATES = ("写入中", "已封口", "空洞")

# 本卡唯一态度标识（响应与自动化对拍都认这个值）
STANCE_REJECT_IF_HIGH_SEGMENTS = "reject-if-high-segments"


def fault_point(name: str) -> None:
    """测试接缝（生产环境不设置 REELRING_FAULT 时完全 inert）。

    REELRING_FAULT=<name>        -> 抛 RuntimeError（事务回滚路径）
    REELRING_FAULT=<name>-kill   -> os._exit(1)（模拟进程被掐断，无机会提交/回滚）
    """
    mode = os.environ.get("REELRING_FAULT")
    if not mode:
        return
    base = mode[: -len("-kill")] if mode.endswith("-kill") else mode
    if base != name:
        return
    if mode.endswith("-kill"):
        os._exit(1)
    raise RuntimeError(f"注入故障：{name}")


def change_slot_count(conn, camera_id: int, new_count: int) -> dict:
    if isinstance(new_count, bool) or not isinstance(new_count, int):
        raise HTTPException(status_code=422, detail="槽数必须是整数")
    if new_count < MIN_SLOT_COUNT or new_count > MAX_SLOT_COUNT:
        raise HTTPException(
            status_code=400,
            detail=f"槽数要在 {MIN_SLOT_COUNT} 到 {MAX_SLOT_COUNT} 之间",
        )

    card = card_for(conn, camera_id)  # 机位/卡不存在 -> 404
    old_count = int(card["slot_count"])

    # 同值：无变化，不发任何写语句。
    if new_count == old_count:
        return {
            "ok": True,
            "action": "unchanged",
            "changed": False,
            "stance": STANCE_REJECT_IF_HIGH_SEGMENTS,
            "camera_id": int(camera_id),
            "card_id": card["id"],
            "label": card["label"],
            "previous_slot_count": old_count,
            "slot_count": old_count,
            "blocked_slots": [],
            "message": f"槽数本来就是 {old_count}，段的状态一行不动。",
            "at": now_iso(),
        }

    # 阶段一：卡面数字先写入当前事务（此刻未提交，外部仍只见旧值）。
    # “数字已变、高槽段还没改完”的故障窗口就在这一句之后。
    conn.execute(
        "UPDATE media_cards SET slot_count=? WHERE camera_id=?",
        (new_count, camera_id),
    )
    fault_point("after_count")

    blocked: list[dict] = []
    if new_count < old_count:
        # 阶段二：清点新槽数范围之外的在册段。
        rows = conn.execute(
            """
            SELECT slot_no, state, COUNT(*) AS n
            FROM segments
            WHERE camera_id=?
              AND slot_no>=?
              AND state IN (?, ?, ?)
            GROUP BY slot_no, state
            ORDER BY slot_no, state
            """,
            (camera_id, new_count, *BLOCKING_STATES),
        ).fetchall()
        blocked = [
            {"slot_no": int(r["slot_no"]), "state": r["state"], "segments": int(r["n"])}
            for r in rows
        ]

        if blocked:
            desc = "、".join(f"槽{b['slot_no']}（{b['state']}）" for b in blocked)
            detail = (
                f"改小被拒绝：新槽数 {new_count} 会把高槽 {desc} 划到圆盘范围外。"
                f"本卡只贯彻一种结果——拒绝改小，槽数保持 {old_count}；"
                f"高槽上的段继续原样：已封口不覆盖、写入中不封口，索引不作废。"
            )
            # 抛出后由 app.db.db() 上下文整笔回滚，上面的槽数 UPDATE 永不提交。
            raise HTTPException(status_code=409, detail=detail)

        action = "shrunk"
        message = (
            f"槽数已从 {old_count} 改为 {new_count}；新范围外没有在册段，"
            f"已有段的槽号与状态全部不变。"
        )
    else:
        action = "expanded"
        message = (
            f"槽数已从 {old_count} 改为 {new_count}；改大不影响已有段，"
            f"槽号与状态保持不变。"
        )

    return {
        "ok": True,
        "action": action,
        "changed": True,
        "stance": STANCE_REJECT_IF_HIGH_SEGMENTS,
        "camera_id": int(camera_id),
        "card_id": card["id"],
        "label": card["label"],
        "previous_slot_count": old_count,
        "slot_count": new_count,
        "blocked_slots": blocked,
        "message": message,
        "at": now_iso(),
    }
