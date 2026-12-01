"""gridclear-02 争用失败测：占位键「阻塞考核互斥」。

两路抢「阻塞考核互斥」，缺持锁仍双成须红；
败方只记阻塞锁争用痕，正式考核位禁写。
"""
import threading

from fastapi.testclient import TestClient

from app import app

MUTEX_KEY = "阻塞考核互斥"


def _p0930(client, headers):
    periods = client.get("/api/market/periods", headers=headers).json()["items"]
    return next(p["id"] for p in periods if p["period_code"] == "P-0930")


def test_concurrent_acquire_single_holder(client, dispatcher_headers):
    """20 路并发抢同一占位键：只许一成，败者 409 且留争用痕。"""
    results = []

    def hit():
        c = TestClient(app)
        results.append(
            c.post(
                "/api/locks/acquire",
                headers=dispatcher_headers,
                json={"lock_key": MUTEX_KEY, "ttl_seconds": 300},
            ).status_code
        )

    ts = [threading.Thread(target=hit) for _ in range(20)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert results.count(200) == 1, f"缺持锁仍双成: {results}"
    assert results.count(409) == 19
    locks = client.get("/api/locks", headers=dispatcher_headers).json()["items"]
    assert len([l for l in locks if l["lock_key"] == MUTEX_KEY]) == 1
    logs = client.get(
        "/api/audit/logs", headers=dispatcher_headers, params={"limit": 300}
    ).json()["items"]
    contention = [a for a in logs if "争用" in a["action"] and a["target"] == MUTEX_KEY]
    assert len(contention) == 19, "败方只记阻塞锁争用痕"


def test_assess_blocked_while_mutex_held(client, dispatcher_headers):
    """互斥被持时正式考核位禁写：409 争用＋正式行零增。"""
    pid = _p0930(client, dispatcher_headers)
    assert (
        client.post(
            f"/api/congestion/{pid}/lock",
            headers=dispatcher_headers,
            json={"remark": "先锁"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/locks/acquire",
            headers=dispatcher_headers,
            json={"lock_key": MUTEX_KEY, "ttl_seconds": 300},
        ).status_code
        == 200
    )
    resp = client.post(
        "/api/imbalance/assess_formal",
        headers=dispatcher_headers,
        json={"period_id": pid, "assessed_mwh": 1.0, "penalty_yuan": 50.0},
    )
    assert resp.status_code == 409
    rows = client.get("/api/imbalance/list", headers=dispatcher_headers).json()["items"]
    assert [
        r for r in rows if r["period_id"] == pid and r["assessment_kind"] == "formal"
    ] == []
    logs = client.get(
        "/api/audit/logs", headers=dispatcher_headers, params={"limit": 300}
    ).json()["items"]
    assert any("争用" in a["action"] and a["target"] == MUTEX_KEY for a in logs)


def test_concurrent_assess_unlocked_all_rejected(client, dispatcher_headers):
    """缺阻塞锁并发考核：全数 409，正式行零增，拒写/争用痕与请求数对齐。"""
    pid = _p0930(client, dispatcher_headers)
    results = []

    def hit():
        c = TestClient(app)
        results.append(
            c.post(
                "/api/imbalance/assess_formal",
                headers=dispatcher_headers,
                json={"period_id": pid, "assessed_mwh": 1.0, "penalty_yuan": 10.0},
            ).status_code
        )

    ts = [threading.Thread(target=hit) for _ in range(20)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert results.count(200) == 0
    assert results.count(409) == 20
    rows = client.get("/api/imbalance/list", headers=dispatcher_headers).json()["items"]
    assert [
        r for r in rows if r["period_id"] == pid and r["assessment_kind"] == "formal"
    ] == []
    logs = client.get(
        "/api/audit/logs", headers=dispatcher_headers, params={"limit": 300}
    ).json()["items"]
    traces = [a for a in logs if ("拒写" in a["action"] or "争用" in a["action"])]
    assert len(traces) >= 20, "每次被拒须留一痕"
