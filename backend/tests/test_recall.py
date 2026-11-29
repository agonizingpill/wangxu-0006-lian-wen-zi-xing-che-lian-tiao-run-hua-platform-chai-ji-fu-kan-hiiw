"""End-to-end rules for the contaminated standard-sample recall."""
from tests.conftest import (
    process_next_job, queue_run, register_bench_and_fixture, run_payload,
    seed_reference_profile, teardown_then_seal,
)


def score_routine_run(client, hd, code):
    queue_run(client, hd, run_payload(code))
    assert process_next_job() is True
    detail = client.get(f"/runs/{code}", headers=hd["operator"])
    assert detail.status_code == 200
    body = detail.json()
    assert body["measurement"]["phase"] == "routine"
    assert body["novelty"]["revoked_at"] is None
    return body


def test_recall_freezes_traces_runs_and_sealed_bags_in_one_order(client, headers):
    hd = headers
    register_bench_and_fixture(client, hd)
    seed_reference_profile(client, hd)
    score_routine_run(client, hd, "RUN-A")
    score_routine_run(client, hd, "RUN-B")

    # RUN-A is flagged and reaches a sealed packet before the recall.
    odd = run_payload("RUN-C", steady=1.2, ripple=0.42)
    queue_run(client, hd, odd)
    assert process_next_job() is True
    detail = client.get("/runs/RUN-C", headers=hd["operator"]).json()
    assert detail["measurement"]["phase"] == "tear_down"
    teardown_then_seal(client, hd, "RUN-C", "TAG-C", "BAG-C")

    response = client.post(
        "/reference-batches/CLEAN-1/recall",
        headers=hd["admin"], json={"reason": "standard sample contaminated with oil"},
    )
    assert response.status_code == 201, response.text
    order = response.json()
    assert order["status"] == "counting"
    assert order["affected_run_count"] == 3
    assert order["affected_bag_count"] == 1
    assert {row["run_code"] for row in order["runs"]} == {"RUN-A", "RUN-B", "RUN-C"}
    sealed = [row for row in order["runs"] if row["run_code"] == "RUN-C"][0]
    assert sealed["bag_serial"] == "BAG-C" and sealed["sealed_snapshot"] is True

    # References: CLEAN-1 traces are suspended, CLEAN-2 stays usable.
    references = client.get(
        "/benches/BENCH-T4/revisions/1/references", headers=hd["viewer"],
    ).json()
    assert references["active_count"] == 24
    assert references["revoked_count"] == 24
    assert references["revoked_batches"] == ["CLEAN-1"]
    assert references["batches"] == ["CLEAN-2"]

    # Issued scores and the sealed bag label are suspended but the records remain.
    for code in ("RUN-A", "RUN-B", "RUN-C"):
        run = client.get(f"/runs/{code}", headers=hd["viewer"]).json()
        assert run["novelty"]["revoked_at"] is not None
        assert run["scoring_suspended"] is True
        assert run["measurement"]["steady_nm"] > 0  # readings retained
    case = client.get("/runs/RUN-C/case", headers=hd["viewer"]).json()
    assert case["packet"]["bag_serial"] == "BAG-C"
    assert case["packet"]["revoked_at"] is not None
    assert case["bag_suspended"] is True
    assert case["teardown"] is not None  # original dossier still inspectable
    assert case["score_suspended"] is True


def test_queued_run_is_halted_without_a_score(client, headers):
    hd = headers
    register_bench_and_fixture(client, hd)
    seed_reference_profile(client, hd)
    queued = queue_run(client, hd, run_payload("RUN-Q"))
    job_id = queued["job"]["id"]

    response = client.post(
        "/reference-batches/CLEAN-1/recall",
        headers=hd["admin"], json={"reason": "oil found in the standard sample"},
    )
    assert response.status_code == 201
    assert response.json()["affected_run_count"] == 1

    job = client.get(f"/jobs/{job_id}", headers=hd["viewer"]).json()
    assert job["status"] == "failed"
    assert "recall" in job["error"]

    # No finding was produced and the reading is retained.
    detail = client.get("/runs/RUN-Q", headers=hd["viewer"]).json()
    assert detail["measurement"]["phase"] == "queued"
    assert detail["novelty"] is None

    # A worker replaying the job cannot score it after the recall.
    assert process_next_job() is False
    detail = client.get("/runs/RUN-Q", headers=hd["viewer"]).json()
    assert detail["measurement"]["phase"] == "queued"
    assert detail["novelty"] is None


def test_revoked_batch_cannot_enter_new_profiles(client, headers):
    hd = headers
    register_bench_and_fixture(client, hd)
    seed_reference_profile(client, hd)
    client.post(
        "/reference-batches/CLEAN-1/recall",
        headers=hd["admin"], json={"reason": "oil contamination confirmed"},
    )

    # A new fixture revision cannot reuse the revoked batch.
    revision = client.post(
        "/benches/BENCH-T4/revisions", headers=hd["admin"],
        json={
            "fixture_serial": "CLAMP-851", "target_rpm": 65,
            "tension_low_n": 70.0, "tension_high_n": 115.0,
        },
    ).json()
    assert revision["revision"] == 2
    refused = client.post(
        "/benches/BENCH-T4/revisions/2/references",
        headers=hd["operator"],
        json={"batch_code": "CLEAN-1", "traces": [{
            "trace_code": "TRACE-NEW-1", "rpm": 65, "tension_n": 95.0,
            "start_nm": 0.45, "steady_nm": 0.32, "ripple_nm": 0.044,
        }]},
    )
    assert refused.status_code == 409
    assert "revoked" in refused.json()["detail"]

    # The contaminated profile also rejects new runs until it is recalibrated.
    blocked = client.post("/runs", headers=hd["operator"], json=run_payload("RUN-NEW"))
    assert blocked.status_code == 409


def test_implicated_run_cannot_be_sealed_after_recall(client, headers):
    hd = headers
    register_bench_and_fixture(client, hd)
    seed_reference_profile(client, hd)
    queue_run(client, hd, run_payload("RUN-FLAG", steady=1.2, ripple=0.42))
    assert process_next_job() is True
    client.post(
        "/reference-batches/CLEAN-1/recall",
        headers=hd["admin"], json={"reason": "oil contamination confirmed"},
    )

    # Teardown evidence may still be recorded, but no new bag can be sealed.
    teardown = client.post(
        "/runs/RUN-FLAG/teardown", headers=hd["operator"],
        json={
            "tag": "TAG-FLAG", "witness_mark": "side line",
            "bearing_play_um": 90.0, "race_dry": False,
            "observation": "bearing play above tolerance",
        },
    )
    assert teardown.status_code == 201
    seal = client.post(
        "/runs/RUN-FLAG/seal", headers=hd["admin"], json={"bag_serial": "BAG-NEW"},
    )
    assert seal.status_code == 409
    assert "cannot be sealed" in seal.json()["detail"]


def test_recall_replay_keeps_one_order_and_then_delivery_requires_tally(client, headers):
    hd = headers
    register_bench_and_fixture(client, hd)
    seed_reference_profile(client, hd)
    score_routine_run(client, hd, "RUN-1")
    score_routine_run(client, hd, "RUN-2")

    payload = {"reason": "standard sample contaminated with oil"}
    first = client.post(
        "/reference-batches/CLEAN-1/recall", headers=hd["admin"], json=payload,
    ).json()
    # Replaying the identical recall resumes the same order; no new order is created.
    replay = client.post(
        "/reference-batches/CLEAN-1/recall", headers=hd["admin"], json=dict(payload),
    ).json()
    assert replay["id"] == first["id"]
    orders = client.get("/recalls", headers=hd["viewer"]).json()["orders"]
    assert len(orders) == 1
    assert orders[0]["id"] == first["id"]

    # A changed reason cannot create a second order for the same batch.
    changed = client.post(
        "/reference-batches/CLEAN-1/recall",
        headers=hd["admin"], json={"reason": "a different explanation later"},
    )
    assert changed.status_code == 409

    # Delivery is allowed once the run/bag tally is complete and point-in-time consistent.
    detail = client.get(f"/recalls/{first['id']}", headers=hd["viewer"]).json()
    assert detail["affected_run_count"] == len(detail["runs"]) == 2
    delivered = client.post(
        f"/recalls/{first['id']}/deliver", headers=hd["admin"],
    )
    assert delivered.status_code == 200
    assert delivered.json()["status"] == "delivered"
    assert delivered.json()["delivered_by"] == "admin"

    again = client.post(f"/recalls/{first['id']}/deliver", headers=hd["admin"])
    assert again.status_code == 409


def test_only_admin_can_recall_and_unknown_batch_returns_404_on_delivery(client, headers):
    hd = headers
    register_bench_and_fixture(client, hd)
    seed_reference_profile(client, hd)

    forbidden = client.post(
        "/reference-batches/CLEAN-1/recall",
        headers=hd["operator"], json={"reason": "oil found"},
    )
    assert forbidden.status_code == 403
    viewer_forbidden = client.post(
        "/reference-batches/CLEAN-1/recall",
        headers=hd["viewer"], json={"reason": "oil found"},
    )
    assert viewer_forbidden.status_code == 403

    missing = client.post("/recalls/999/deliver", headers=hd["admin"])
    assert missing.status_code == 404


def test_recalling_unknown_batch_returns_404(client, headers):
    hd = headers
    register_bench_and_fixture(client, hd)
    seed_reference_profile(client, hd)
    response = client.post(
        "/reference-batches/NEVER-SEEN/recall",
        headers=hd["admin"], json={"reason": "no such standard sample exists"},
    )
    assert response.status_code == 404
    assert "recall" in response.json()["detail"]


def test_clean_bench_keeps_scoring_after_other_bench_recall(client, headers):
    hd = headers
    register_bench_and_fixture(client, hd, "BENCH-T4", "CLAMP-850")
    register_bench_and_fixture(client, hd, "BENCH-T7", "CLAMP-872")
    seed_reference_profile(client, hd, "BENCH-T4", batches=("CLEAN-1", "CLEAN-2"))
    seed_reference_profile(client, hd, "BENCH-T7", batches=("SOUTH-1", "SOUTH-2"))

    client.post(
        "/reference-batches/CLEAN-1/recall",
        headers=hd["admin"], json={"reason": "oil contamination on north bay batch"},
    )

    # BENCH-T4 profile is suspended; BENCH-T7 has its own untouched clean profile.
    t4 = client.post("/runs", headers=hd["operator"], json=run_payload("RUN-T4"))
    assert t4.status_code == 409
    t7_payload = run_payload("RUN-T7")
    t7_payload["bench_code"] = "BENCH-T7"
    t7 = client.post("/runs", headers=hd["operator"], json=t7_payload)
    assert t7.status_code == 202
    assert process_next_job() is True
    detail = client.get("/runs/RUN-T7", headers=hd["viewer"]).json()
    assert detail["measurement"]["phase"] == "routine"
    assert detail["novelty"]["revoked_at"] is None

    # The T7 profile still exposes all 48 active traces and no revoked batches.
    references = client.get(
        "/benches/BENCH-T7/revisions/1/references", headers=hd["viewer"],
    ).json()
    assert references["active_count"] == 48
    assert references["revoked_count"] == 0


def test_recall_orders_list_is_viewable(client, headers):
    hd = headers
    register_bench_and_fixture(client, hd)
    seed_reference_profile(client, hd)
    score_routine_run(client, hd, "RUN-LIST")
    created = client.post(
        "/reference-batches/CLEAN-2/recall",
        headers=hd["admin"], json={"reason": "second clean batch found oily"},
    ).json()
    listing = client.get("/recalls", headers=hd["viewer"]).json()
    assert listing["orders"][0]["batch_code"] == "CLEAN-2"
    assert listing["orders"][0]["id"] == created["id"]
