"""gridclear-02 并发双请求压测：阻塞锁 × 偏差考核，占位键「阻塞考核互斥」。

P6 压迫目标 >110 并发请求：
  A 段 40 路并发抢占位键「阻塞考核互斥」——只许一成；
  B 段 60 对双请求（阻塞锁定 × 正式考核）共 120 路并发对撞——
    锁只许一成；正式考核行数须与 200 数对齐；终态账实一致。

用法：
  python scripts/race_gc_f02_cong_imb.py --base-url http://127.0.0.1:8000
退出码：0 全部不变量成立；1 有违例。
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import sys

import httpx

MUTEX_KEY = "阻塞考核互斥"
PAIRS = 60  # B 段双请求对数：60×2=120 路
ACQUIRE_N = 40  # A 段抢锁路数


def login(base: str) -> str:
    r = httpx.post(
        f"{base}/api/login", json={"username": "dispatcher", "password": "grid123"}
    )
    r.raise_for_status()
    return r.json()["token"]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8000")
    args = ap.parse_args()
    base = args.base_url.rstrip("/")
    tok = login(base)
    h = {"Authorization": f"Bearer {tok}"}

    periods = httpx.get(f"{base}/api/market/periods", headers=h).json()["items"]
    pid = next(p["id"] for p in periods if p["period_code"] == "P-0930")
    failures: list[str] = []

    def post(path: str, payload: dict) -> int:
        return httpx.post(f"{base}{path}", headers=h, json=payload).status_code

    # ── A 段：40 路并发抢「阻塞考核互斥」 ──
    with cf.ThreadPoolExecutor(max_workers=ACQUIRE_N) as ex:
        a_codes = list(
            ex.map(
                lambda _: post(
                    "/api/locks/acquire", {"lock_key": MUTEX_KEY, "ttl_seconds": 300}
                ),
                range(ACQUIRE_N),
            )
        )
    a_win = a_codes.count(200)
    print(f"[A] 占位键争用 {ACQUIRE_N} 路: 200×{a_win} 409×{a_codes.count(409)}")
    if a_win != 1:
        failures.append(f"A段缺持锁仍双成: 200×{a_win}")
    rel = httpx.post(
        f"{base}/api/locks/release", headers=h, json={"lock_key": MUTEX_KEY}
    )
    if rel.status_code != 200:
        failures.append(f"A段占位键释放失败: {rel.status_code}")

    # ── B 段：60 对双请求（锁定 × 考核）120 路并发对撞 ──
    def pair(i: int) -> tuple[int, int]:
        lock_code = post(f"/api/congestion/{pid}/lock", {"remark": f"压测{i}"})
        assess_code = post(
            "/api/imbalance/assess_formal",
            {"period_id": pid, "assessed_mwh": 1.0, "penalty_yuan": 10.0},
        )
        return lock_code, assess_code

    with cf.ThreadPoolExecutor(max_workers=PAIRS * 2) as ex:
        pairs = list(ex.map(pair, range(PAIRS)))
    lock_codes = [p[0] for p in pairs]
    assess_codes = [p[1] for p in pairs]
    total = ACQUIRE_N + PAIRS * 2
    print(
        f"[B] 双请求对撞 {PAIRS} 对: 锁定 200×{lock_codes.count(200)} "
        f"409×{lock_codes.count(409)} | 考核 200×{assess_codes.count(200)} "
        f"409×{assess_codes.count(409)}"
    )
    print(f"[P6] 压迫总量 {total} 路（目标 >110）")
    if total <= 110:
        failures.append(f"P6压迫不足: {total}")
    if lock_codes.count(200) != 1:
        failures.append(f"B段并发锁定双成: 200×{lock_codes.count(200)}")
    if any(c not in (200, 409) for c in lock_codes + assess_codes):
        failures.append("B段出现非 200/409 状态")

    # ── 终态账实联检 ──
    status = httpx.get(f"{base}/api/congestion/status", headers=h).json()["items"]
    row = next(r for r in status if r["period_id"] == pid)
    imb = httpx.get(f"{base}/api/imbalance/list", headers=h).json()["items"]
    formal = [
        r for r in imb if r["period_id"] == pid and r["assessment_kind"] == "formal"
    ]
    locks = httpx.get(f"{base}/api/locks", headers=h).json()["items"]
    audits = httpx.get(
        f"{base}/api/audit/logs", headers=h, params={"limit": 300}
    ).json()["items"]
    lock_audits = [
        a for a in audits if a["action"] == "阻塞锁定" and a["target"] == f"period:{pid}"
    ]

    print(
        f"[联检] P-0930 locked={row['locked']} 正式考核={row['formal_assessments']} "
        f"罚金={row['formal_penalty_yuan']} violation={row['violation']}"
    )
    if row["locked"] != 1:
        failures.append("终态 P-0930 未锁定")
    if row["violation"]:
        failures.append("终态账实不符: 未锁却有正式罚金")
    if row["formal_assessments"] != assess_codes.count(200):
        failures.append(
            f"正式行数与200数不符: 账{row['formal_assessments']} vs 报{assess_codes.count(200)}"
        )
    if len(formal) != assess_codes.count(200):
        failures.append("罚金册正式行与考核200数不符")
    if any(r["lock_violation"] for r in formal):
        failures.append("罚金册存在未锁入账行")
    if len(lock_audits) != 1:
        failures.append(f"阻塞锁定审计痕须唯一: {len(lock_audits)}")
    if any(l["lock_key"] == MUTEX_KEY for l in locks):
        failures.append("占位键「阻塞考核互斥」残留未释")

    if failures:
        print("[FAIL] " + "; ".join(failures))
        return 1
    print("[PASS] 双请求压测不变量全部成立")
    return 0


if __name__ == "__main__":
    sys.exit(main())
