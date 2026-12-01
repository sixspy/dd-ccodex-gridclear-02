"""gridclear-02 假绿测：阻塞锁页与考核罚金联检。

失败测乙：盯阻塞锁页把未锁映成已锁假绿。
联检口径：阻塞戳 × 考核罚金 × 审计痕三联签，同屏对读，账实不符须亮红。
"""
import threading

from fastapi.testclient import TestClient

from app import app
from db import connect


def test_status_joint_check_flags_violation(client, dispatcher_headers, p0930_incident):
    """阻塞册三联签：锁栏 × 罚金 × 审计痕同屏；未锁有正式罚金 → violation。"""
    pid = p0930_incident["period_id"]
    rows = client.get("/api/congestion/status", headers=dispatcher_headers).json()[
        "items"
    ]
    row = next(r for r in rows if r["period_id"] == pid)
    assert row["locked"] == 0
    assert row["formal_assessments"] == 1
    assert row["formal_penalty_yuan"] == 1200.0
    assert row["violation"] is True, "未锁却落正式罚金，联检须亮红而非假绿"


def test_concurrent_lock_single_winner(client, dispatcher_headers):
    """并发锁定只许一成：败者 409，阻塞锁定审计与变更史各只一笔，禁双成假绿。"""
    periods = client.get("/api/market/periods", headers=dispatcher_headers).json()[
        "items"
    ]
    pid = next(p["id"] for p in periods if p["period_code"] == "P-0930")
    results = []

    def hit():
        c = TestClient(app)
        results.append(
            c.post(
                f"/api/congestion/{pid}/lock",
                headers=dispatcher_headers,
                json={"remark": "竞"},
            ).status_code
        )

    ts = [threading.Thread(target=hit) for _ in range(10)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert results.count(200) == 1, f"并发锁定双成假绿: {results}"
    assert results.count(409) == 9
    logs = client.get(
        "/api/audit/logs",
        headers=dispatcher_headers,
        params={"action": "阻塞锁定", "limit": 200},
    ).json()["items"]
    assert len([a for a in logs if a["target"] == f"period:{pid}"]) == 1
    with connect() as conn:
        hist = conn.execute(
            "SELECT * FROM change_history WHERE table_name='congestion_locks' AND row_id=?",
            (pid,),
        ).fetchall()
    assert len(hist) == 1


def test_lock_response_matches_book(client, dispatcher_headers):
    """锁行缺失时锁接口不得假绿：报已锁须账上有行、页上有锁。"""
    periods = client.get("/api/market/periods", headers=dispatcher_headers).json()[
        "items"
    ]
    pid = next(p["id"] for p in periods if p["period_code"] == "P-1400")
    with connect() as conn:
        conn.execute("DELETE FROM congestion_locks WHERE period_id=?", (pid,))
        conn.commit()
    resp = client.post(
        f"/api/congestion/{pid}/lock",
        headers=dispatcher_headers,
        json={"remark": "补登"},
    )
    assert resp.status_code == 200
    rows = client.get("/api/congestion/status", headers=dispatcher_headers).json()[
        "items"
    ]
    row = next((r for r in rows if r["period_id"] == pid), None)
    assert row is not None and row["locked"] == 1, "锁接口报已锁但阻塞册无此锁行（假绿）"
