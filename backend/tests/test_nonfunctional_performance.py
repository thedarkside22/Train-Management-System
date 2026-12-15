"""Phase 3 - Automated non-functional tests (performance).

These run in GitHub Actions with the functional tests. Each test sends a fixed
number of requests through the API and checks the average and the 95th
percentile response time against a limit. The limits are generous because CI
machines vary; the point is to catch a large slowdown, not to benchmark.
Measured numbers are printed so they appear in the CI log and the test report.
"""

import statistics
import time
from datetime import date, timedelta

N_REQUESTS = 200
AVG_LIMIT_MS = 100
P95_LIMIT_MS = 250


def _measure(call, n=N_REQUESTS):
    times, failures = [], 0
    for _ in range(n):
        start = time.perf_counter()
        r = call()
        times.append((time.perf_counter() - start) * 1000)
        if r.status_code >= 500:
            failures += 1
    times.sort()
    return {
        "n": n,
        "avg": statistics.mean(times),
        "p95": times[int(0.95 * len(times)) - 1],
        "max": times[-1],
        "failures": failures,
    }


def _report(name, m):
    print(f"\n[PERF] {name}: n={m['n']} avg={m['avg']:.1f}ms "
          f"p95={m['p95']:.1f}ms max={m['max']:.1f}ms failures={m['failures']}")


def test_nf_01_health_endpoint_response_time(client):
    m = _measure(lambda: client.get("/health"))
    _report("GET /health", m)
    assert m["failures"] == 0
    assert m["avg"] < AVG_LIMIT_MS and m["p95"] < P95_LIMIT_MS


def test_nf_02_trip_search_response_time(client, admin_headers):
    r = client.post("/api/trains/", headers=admin_headers, json={
        "name": "Perf", "train_type": "Metro", "total_seats": 100, "status": "active"})
    tid = r.json()["id"]
    for i in range(20):
        client.post("/api/schedules/", headers=admin_headers, json={
            "train_id": tid, "origin": "Riyadh", "destination": "Jeddah",
            "departure_date": (date.today() + timedelta(days=i + 1)).isoformat(),
            "departure_time": "08:00:00", "arrival_time": "12:00:00", "ticket_price": 100.0})
    m = _measure(lambda: client.get("/api/schedules/", headers=admin_headers))
    _report("GET /api/schedules/ (20 trips)", m)
    assert m["failures"] == 0
    assert m["avg"] < AVG_LIMIT_MS and m["p95"] < P95_LIMIT_MS


def test_nf_03_login_response_time(client, staff_token):
    # Password hashing is slow on purpose, so login gets a higher limit.
    m = _measure(lambda: client.post("/api/auth/login",
                                     data={"username": "staff1", "password": "Password1"}), n=30)
    _report("POST /api/auth/login (30 requests)", m)
    assert m["failures"] == 0
    assert m["p95"] < 1500
