"""gridclear-02 共用夹具。

夹具「时段P-0930阻塞未锁却落正式考核」：直写库复现事故态——
P-0930 阻塞锁未锁（locked=0），正式偏差考核罚金却已在册。
"""
import pytest
from fastapi.testclient import TestClient

from app import app
from db import connect, init_db, now_iso


@pytest.fixture
def fresh_db(tmp_path, monkeypatch):
    monkeypatch.setattr("db.DB_PATH", tmp_path / "gc02.db")
    init_db()
    yield


@pytest.fixture
def client(fresh_db):
    return TestClient(app)


@pytest.fixture
def dispatcher_headers(client):
    tok = client.post(
        "/api/login", json={"username": "dispatcher", "password": "grid123"}
    ).json()["token"]
    return {"Authorization": "Bearer " + tok}


def period_id_by_code(client, headers, code):
    periods = client.get("/api/market/periods", headers=headers).json()["items"]
    return next(p["id"] for p in periods if p["period_code"] == code)


@pytest.fixture
def p0930_incident(client, dispatcher_headers):
    """夹具「时段P-0930阻塞未锁却落正式考核」。

    直写库复现事故：绕过服务端在 imbalance_assessments 落一行 formal，
    而 congestion_locks 中 P-0930 维持 locked=0（未锁）。
    """
    pid = period_id_by_code(client, dispatcher_headers, "P-0930")
    with connect() as conn:
        conn.execute(
            """INSERT INTO imbalance_assessments(period_id,assessed_mwh,penalty_yuan,
               assessment_kind,created_at,created_by)
               VALUES (?,?,?,?,?,?)""",
            (pid, 4.5, 1200.0, "formal", now_iso(), "legacy_ops"),
        )
        conn.commit()
    return {"period_id": pid, "assessed_mwh": 4.5, "penalty_yuan": 1200.0}
