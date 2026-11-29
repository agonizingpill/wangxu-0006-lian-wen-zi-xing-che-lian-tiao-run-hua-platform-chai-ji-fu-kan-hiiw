import os
import random

os.environ.setdefault("DATABASE_URL", "postgresql://wangxu@127.0.0.1:17925/wangxu_test")
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/1")
os.environ.setdefault("PROJECT_ID", "wangxu-test")
os.environ.setdefault("JWT_SECRET", "test-jwt-secret-key-with-enough-length-0123456789")
os.environ.setdefault("SEED_DEMO", "false")

import pytest
from fastapi.testclient import TestClient

from core.bootstrap import migrate
from core.db import transaction
from core.passwords import encode_password
from main import app

TRUNCATE_ORDER = [
    "recall_order_runs", "recall_orders", "revoked_reference_batches",
    "recalled_reference_traces", "sealed_run_packets", "bench_teardowns",
    "torque_findings", "torque_runs", "reference_traces", "bench_fixtures",
    "service_benches", "jobs", "audit_events", "users",
]


@pytest.fixture(scope="session", autouse=True)
def _schema():
    migrate()
    yield


@pytest.fixture()
def client():
    with transaction() as conn:
        for table in TRUNCATE_ORDER:
            conn.execute(f"TRUNCATE TABLE {table} RESTART IDENTITY CASCADE")
        for role, password in (
            ("admin", "admin-pass"), ("operator", "operator-pass"), ("viewer", "viewer-pass"),
        ):
            conn.execute(
                "INSERT INTO users(username,password,role) VALUES (%s,%s,%s)",
                (role, encode_password(password), role),
            )
    with TestClient(app) as test_client:
        yield test_client


def token(client, username, password):
    response = client.post(
        "/auth/login", json={"username": username, "password": password},
    )
    assert response.status_code == 200, response.text
    return response.json()["access_token"]


@pytest.fixture()
def auth(client):
    return {
        "admin": token(client, "admin", "admin-pass"),
        "operator": token(client, "operator", "operator-pass"),
        "viewer": token(client, "viewer", "viewer-pass"),
    }


def auth_header(token_value):
    return {"Authorization": f"Bearer {token_value}"}


@pytest.fixture()
def headers(auth):
    return {role: auth_header(value) for role, value in auth.items()}


def register_bench_and_fixture(client, hd, bench_code="BENCH-T4", fixture_serial="CLAMP-850"):
    response = client.post(
        "/benches", headers=hd["admin"],
        json={"code": bench_code, "bay": f"bay-{bench_code}"},
    )
    assert response.status_code == 201, response.text
    response = client.post(
        f"/benches/{bench_code}/revisions", headers=hd["admin"],
        json={
            "fixture_serial": fixture_serial, "target_rpm": 65,
            "tension_low_n": 70.0, "tension_high_n": 115.0,
        },
    )
    assert response.status_code == 201, response.text


def make_trace(trace_code, batch_code, index):
    rng = random.Random(index * 7919 + len(batch_code))
    steady = round(0.32 + rng.uniform(-0.03, 0.03), 4)
    return {
        "trace_code": trace_code,
        "rpm": 65 + rng.randrange(-2, 3),
        "tension_n": round(95 + rng.uniform(-7, 7), 3),
        "start_nm": round(steady + 0.13 + rng.uniform(-0.02, 0.02), 4),
        "steady_nm": steady,
        "ripple_nm": round(0.044 + rng.uniform(-0.005, 0.005), 4),
    }


def seed_reference_profile(client, hd, bench_code="BENCH-T4", batches=("CLEAN-1", "CLEAN-2"), per_batch=24):
    for batch_index, batch_code in enumerate(batches):
        traces = [
            make_trace(f"TRACE-{batch_code}-{i:02}", batch_code, batch_index * 100 + i)
            for i in range(per_batch)
        ]
        response = client.post(
            f"/benches/{bench_code}/revisions/1/references",
            headers=hd["operator"], json={"batch_code": batch_code, "traces": traces},
        )
        assert response.status_code == 201, response.text
    response = client.post(f"/benches/{bench_code}/revisions/1/freeze", headers=hd["admin"])
    assert response.status_code == 200, response.text


def run_payload(code, lubricant_batch="OIL-521", *, steady=0.32, ripple=0.044, tension=95.0):
    return {
        "code": code, "bench_code": "BENCH-T4", "revision": 1,
        "lubricant_batch": lubricant_batch, "rpm": 65, "tension_n": tension,
        "start_nm": round(steady + 0.13, 4), "steady_nm": steady, "ripple_nm": ripple,
    }


def queue_run(client, hd, payload):
    response = client.post("/runs", headers=hd["operator"], json=payload)
    assert response.status_code == 202, response.text
    return response.json()


def process_next_job():
    from core.queue_worker import perform_one
    return perform_one()


def teardown_then_seal(client, hd, run_code, tag, bag_serial):
    teardown = client.post(
        f"/runs/{run_code}/teardown", headers=hd["operator"],
        json={
            "tag": tag, "witness_mark": "left side score line",
            "bearing_play_um": 130.0, "race_dry": False,
            "observation": "visible side score and loose bearing",
        },
    )
    assert teardown.status_code == 201, teardown.text
    seal = client.post(
        f"/runs/{run_code}/seal", headers=hd["admin"], json={"bag_serial": bag_serial},
    )
    assert seal.status_code == 201, seal.text
    return seal.json()
