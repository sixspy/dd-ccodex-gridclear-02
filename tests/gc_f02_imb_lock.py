"""gridclear-02 主链路：缺阻塞锁禁正式偏差考核入账。

失败测甲：盯缺阻塞锁仍写入 formal 考核行。
口径（甲路径）：阻塞段未锁定却写正式考核 → 整笔拒写并同事务回滚，
偏差考核正式行零增；拒写须留痕，账实联检可断。
"""
from db import connect


def _formal_rows(period_id):
    with connect() as conn:
        return conn.execute(
            """SELECT * FROM imbalance_assessments
               WHERE period_id=? AND assessment_kind='formal'""",
            (period_id,),
        ).fetchall()


def test_unlocked_formal_write_rejected_zero_increase(
    client, dispatcher_headers, p0930_incident
):
    """缺阻塞锁写正式考核 → 409，正式行零增（可断言）。"""
    pid = p0930_incident["period_id"]
    before = len(_formal_rows(pid))
    assert before == 1, "夹具事故行应在册"
    resp = client.post(
        "/api/imbalance/assess_formal",
        headers=dispatcher_headers,
        json={"period_id": pid, "assessed_mwh": 9.9, "penalty_yuan": 666.0},
    )
    assert resp.status_code == 409
    assert "阻塞" in resp.json()["detail"]
    assert len(_formal_rows(pid)) == before, "正式考核区须零增"


def test_rejection_leaves_trace(client, dispatcher_headers, p0930_incident):
    """缺锁拒写须留痕：账实联检有据，禁只改页色。"""
    pid = p0930_incident["period_id"]
    client.post(
        "/api/imbalance/assess_formal",
        headers=dispatcher_headers,
        json={"period_id": pid, "assessed_mwh": 1.0, "penalty_yuan": 10.0},
    )
    logs = client.get(
        "/api/audit/logs", headers=dispatcher_headers, params={"limit": 200}
    ).json()["items"]
    traces = [
        a for a in logs if "拒写" in a["action"] and a["target"] == f"period:{pid}"
    ]
    assert traces, "缺阻塞锁拒写未留痕，账实联检无据"


def test_imbalance_list_joint_lock_column(client, dispatcher_headers, p0930_incident):
    """罚金册与锁栏同屏对读：考核行须带阻塞锁栏，未锁入账标账实不符。"""
    pid = p0930_incident["period_id"]
    rows = client.get("/api/imbalance/list", headers=dispatcher_headers).json()["items"]
    formal = [
        r for r in rows if r["period_id"] == pid and r["assessment_kind"] == "formal"
    ]
    assert formal, "夹具事故行应在册"
    row = formal[0]
    assert row["congestion_locked"] == 0
    assert row["lock_violation"] is True, "未锁却落正式罚金，须标账实不符而非假绿"


def test_locked_period_formal_allowed(client, dispatcher_headers, p0930_incident):
    """甲路径不堵正路：锁定后正式考核可入账且正式行按量增。"""
    pid = p0930_incident["period_id"]
    assert (
        client.post(
            f"/api/congestion/{pid}/lock",
            headers=dispatcher_headers,
            json={"remark": "联测"},
        ).status_code
        == 200
    )
    before = len(_formal_rows(pid))
    resp = client.post(
        "/api/imbalance/assess_formal",
        headers=dispatcher_headers,
        json={"period_id": pid, "assessed_mwh": 2.0, "penalty_yuan": 88.0},
    )
    assert resp.status_code == 200
    assert len(_formal_rows(pid)) == before + 1
