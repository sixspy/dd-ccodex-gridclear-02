"""偏差考核：正式入账须先有阻塞锁（甲路径：缺锁整笔拒写，正式行零增）。"""
from __future__ import annotations

import secrets

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from auth import AuthHeader, require_dispatcher
from db import (
    congestion_is_locked,
    connect,
    now_iso,
    release_mutex,
    try_acquire_mutex,
    write_audit,
)

router = APIRouter(tags=["imbalance"])

# 占位键：正式考核写口互斥（并发段约定，不进取舍册正文）
MUTEX_KEY = "阻塞考核互斥"


class AssessFormalIn(BaseModel):
    period_id: int
    assessed_mwh: float
    penalty_yuan: float


class AssessDraftIn(BaseModel):
    period_id: int
    assessed_mwh: float
    penalty_yuan: float


@router.get("/api/imbalance/list")
def list_assessments(authorization: AuthHeader):
    """罚金册与锁栏同屏对读：每条考核带阻塞锁栏，未锁入账标账实不符。"""
    from auth import require_user

    require_user(authorization)
    with connect() as conn:
        rows = conn.execute(
            """SELECT ia.*, dp.period_code, md.trade_date,
                      COALESCE((SELECT cl.locked FROM congestion_locks cl
                                WHERE cl.period_id=ia.period_id), 0) AS congestion_locked
               FROM imbalance_assessments ia
               JOIN delivery_periods dp ON dp.id=ia.period_id
               JOIN market_days md ON md.id=dp.market_day_id
               ORDER BY ia.id DESC"""
        ).fetchall()
    items = []
    for r in rows:
        item = dict(r)
        item["lock_violation"] = (
            item["assessment_kind"] == "formal" and not item["congestion_locked"]
        )
        items.append(item)
    return {"items": items}


@router.post("/api/imbalance/draft")
def assess_draft(body: AssessDraftIn, authorization: AuthHeader):
    user = require_dispatcher(authorization)
    with connect() as conn:
        cur = conn.execute(
            """INSERT INTO imbalance_assessments(period_id,assessed_mwh,penalty_yuan,
               assessment_kind,created_at,created_by)
               VALUES (?,?,?,?,?,?)""",
            (
                body.period_id,
                body.assessed_mwh,
                body.penalty_yuan,
                "draft",
                now_iso(),
                user,
            ),
        )
        write_audit(conn, user, "考核草案", f"period:{body.period_id}", {})
        conn.commit()
    return {"id": cur.lastrowid, "assessment_kind": "draft"}


@router.post("/api/imbalance/assess_formal")
def assess_formal(body: AssessFormalIn, authorization: AuthHeader):
    user = require_dispatcher(authorization)
    holder = f"{user}:{secrets.token_hex(4)}"
    with connect() as conn:
        # 先占「阻塞考核互斥」：败方只记阻塞锁争用痕，正式考核位禁写
        if not try_acquire_mutex(conn, MUTEX_KEY, holder):
            busy = conn.execute(
                "SELECT holder FROM row_locks WHERE lock_key=?", (MUTEX_KEY,)
            ).fetchone()
            write_audit(
                conn,
                user,
                "争用失败",
                MUTEX_KEY,
                {"holder": busy["holder"] if busy else None, "where": "assess_formal"},
            )
            conn.commit()
            raise HTTPException(409, "阻塞考核互斥被占用，正式考核位禁写")
        conn.commit()
        try:
            # 甲路径：缺阻塞锁整笔拒写，正式行零增，拒写留痕
            if not congestion_is_locked(conn, body.period_id):
                write_audit(
                    conn,
                    user,
                    "正式考核拒写",
                    f"period:{body.period_id}",
                    {"reason": "缺阻塞锁"},
                )
                conn.commit()
                raise HTTPException(409, "阻塞段未锁定，禁止正式偏差考核入账")
            cur = conn.execute(
                """INSERT INTO imbalance_assessments(period_id,assessed_mwh,penalty_yuan,
                   assessment_kind,created_at,created_by)
                   VALUES (?,?,?,?,?,?)""",
                (
                    body.period_id,
                    body.assessed_mwh,
                    body.penalty_yuan,
                    "formal",
                    now_iso(),
                    user,
                ),
            )
            write_audit(conn, user, "正式偏差考核", f"period:{body.period_id}", {})
            conn.commit()
        finally:
            release_mutex(conn, MUTEX_KEY, holder)
            conn.commit()
    return {"id": cur.lastrowid, "assessment_kind": "formal"}
