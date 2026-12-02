from __future__ import annotations
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from app.db import db
from app.services.common import row_dict

router = APIRouter(tags=["卡面"])


@router.get("/卡面")
def cards():
    with db() as conn:
        rows = conn.execute(
            """SELECT m.*, c.name AS camera_name, c.rec_state,
                      (SELECT COUNT(*) FROM segments s
                       WHERE s.camera_id=m.camera_id AND s.state='已封口') AS sealed,
                      (SELECT COUNT(*) FROM segments s
                       WHERE s.camera_id=m.camera_id AND s.state='写入中') AS writing,
                      (SELECT COUNT(*) FROM segments s
                       WHERE s.camera_id=m.camera_id AND s.state='空洞') AS holes
               FROM media_cards m JOIN cameras c ON c.id=m.camera_id
               ORDER BY m.id"""
        ).fetchall()
        return [row_dict(r) for r in rows]


class RuleIn(BaseModel):
    frames_per_seg: int
    full_policy: str


class SlotCountIn(BaseModel):
    camera_id: int
    slot_count: int


@router.post("/卡面/槽数")
def set_slot_count(body: SlotCountIn):
    """卡面改槽入口：唯一裁决在 app.services.card_slots.change_slot_count。

    高槽号上还有在册段时返回 409 并整笔回滚（槽数不动、段与索引原样）；
    同值 no-op；改大或无高槽段的改小才提交。
    """
    from app.services.card_slots import change_slot_count

    with db() as conn:
        return change_slot_count(conn, body.camera_id, body.slot_count)


@router.get("/环规")
def get_rules():
    with db() as conn:
        return row_dict(conn.execute("SELECT * FROM ring_rules WHERE id=1").fetchone())


@router.post("/环规")
def save_rules(body: RuleIn):
    if body.frames_per_seg < 2 or body.frames_per_seg > 30:
        raise HTTPException(400, "每段帧数要在 2 到 30")
    if body.full_policy not in ("覆盖最旧", "停录"):
        raise HTTPException(400, "卡满策略只能是覆盖最旧或停录")
    with db() as conn:
        conn.execute(
            "UPDATE ring_rules SET frames_per_seg=?, full_policy=? WHERE id=1",
            (body.frames_per_seg, body.full_policy),
        )
        return row_dict(conn.execute("SELECT * FROM ring_rules WHERE id=1").fetchone())
