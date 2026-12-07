import json
import os
import statistics
import time
from pathlib import Path


def test_status_latency_and_tenant_isolated_metrics(actor_factory):
    a = actor_factory()
    op, digest, approval, rid = a.proposed_and_approved()
    a.commit(op, digest, approval, rid)
    for _ in range(10):
        assert a.status(op).status_code == 200
    samples = []
    for _ in range(200):
        start = time.perf_counter()
        assert a.status(op).status_code == 200
        samples.append((time.perf_counter() - start) * 1000)
    p95 = sorted(samples)[189]
    result = {"requests": len(samples), "p95_ms": p95, "median_ms": statistics.median(samples),
              "target_ms": 500, "includes": "HTTP, authentication, primary database; excludes LLM"}
    output = Path(os.environ.get("AGENTTRUST_EVIDENCE_DIR", "test-results"))
    output.mkdir(parents=True, exist_ok=True)
    (output / "status-latency.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    assert p95 < 500, result
    metrics = a.get("/v1/metrics").json()
    assert metrics["counts"]["status"] >= 210
    assert metrics["terminal_convergence"]["completed"] == 1
    stranger = actor_factory()
    isolated = stranger.get("/v1/metrics").json()
    assert isolated["counts"] == {}
    assert isolated["terminal_convergence"]["completed"] == 0
