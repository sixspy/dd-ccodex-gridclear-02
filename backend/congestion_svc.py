"""阻塞管理锁定：锁定后方许正式偏差考核入账。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from auth import AuthHeader, require_dispatcher
from db import connect, now_iso, write_audit, write_history

router = APIRouter(tags=["congestion"])


class LockRemarkIn(BaseModel):
    remark: str = ""


@router.get("/api/congestion/status")
def congestion_status(authorization: AuthHeader):
    """阻塞册与考核罚金联检：锁栏 × 罚金 × 审计痕三联签同屏对读。"""
    from auth import require_user

    require_user(authorization)
    with connect() as conn:
        rows = conn.execute(
            """SELECT cl.period_id, cl.locked, cl.locked_by, cl.locked_at, cl.remark,
                      dp.period_code, md.trade_date,
                      (SELECT COUNT(*) FROM imbalance_assessments ia
                        WHERE ia.period_id=cl.period_id AND ia.assessment_kind='formal')
                        AS formal_assessments,
                      (SELECT COALESCE(SUM(ia2.penalty_yuan),0) FROM imbalance_assessments ia2
                        WHERE ia2.period_id=cl.period_id AND ia2.assessment_kind='formal')
                        AS formal_penalty_yuan,
                      (SELECT COUNT(*) FROM audit_logs al
                        WHERE al.action='阻塞锁定' AND al.target='period:'||cl.period_id)
                        AS lock_audit_count
               FROM congestion_locks cl
               JOIN delivery_periods dp ON dp.id=cl.period_id
               JOIN market_days md ON md.id=dp.market_day_id
               ORDER BY md.trade_date, dp.hour_start"""
        ).fetchall()
    items = []
    for r in rows:
        item = dict(r)
        # 未锁却落正式罚金 → 账实不符，亮红而非假绿
        item["violation"] = not item["locked"] and item["formal_assessments"] > 0
        items.append(item)
    return {"items": items}


@router.post("/api/congestion/{period_id}/lock")
def lock_congestion(period_id: int, body: LockRemarkIn, authorization: AuthHeader):
    user = require_dispatcher(authorization)
    with connect() as conn:
        if not conn.execute(
            "SELECT id FROM delivery_periods WHERE id=?", (period_id,)
        ).fetchone():
            raise HTTPException(404, "交割时段不存在")
        # 单语句原子落锁：缺行补登、已锁让位，并发只许一成
        cur = conn.execute(
            """INSERT INTO congestion_locks(period_id,locked,locked_by,locked_at,remark)
               VALUES (?,1,?,?,?)
               ON CONFLICT(period_id) DO UPDATE SET
                 locked=1, locked_by=excluded.locked_by,
                 locked_at=excluded.locked_at, remark=excluded.remark
               WHERE congestion_locks.locked=0""",
            (period_id, user, now_iso(), body.remark),
        )
        if cur.rowcount != 1:
            raise HTTPException(409, "阻塞段已锁定")
        write_history(conn, "congestion_locks", period_id, "locked", 0, 1, user)
        write_audit(conn, user, "阻塞锁定", f"period:{period_id}", {"remark": body.remark})
        conn.commit()
    return {"period_id": period_id, "locked": True}
