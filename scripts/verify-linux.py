"""Same check/build/test sequence as hosted CI, runnable in an isolated Linux container."""
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = Path(os.environ.get("AGENTTRUST_EVIDENCE_DIR", ROOT / "test-results/linux-ci")).resolve()
OUT.mkdir(parents=True, exist_ok=True)
os.environ["AGENTTRUST_EVIDENCE_DIR"] = str(OUT)
for name in ("unit", "backend", "e2e", "deploy"):
    (OUT / f"{name}-junit.xml").unlink(missing_ok=True)
steps = [
    ("deploy", [sys.executable, "-m", "pytest", "tests/deploy", "-q", "--tb=short", f"--junitxml={OUT}/deploy-junit.xml"]),
    ("bundle", ["node", "scripts/build-agents.mjs", "--check"]),
    ("contracts", ["node", "scripts/generate-contracts.mjs", "--check"]),
    ("compatibility", ["node", "scripts/check-compatibility.mjs"]),
    ("unit", ["node", "--test", "--test-reporter=junit", f"--test-reporter-destination={OUT}/unit-junit.xml", "tests/unit/recovery.test.mjs"]),
    ("frontend", ["npm", "run", "build", "--prefix", "apps/agenttrust-web"]),
    ("backend", [sys.executable, "-m", "pytest", "tests/backend", "-q", "--tb=short", f"--junitxml={OUT}/backend-junit.xml"]),
    ("e2e", [sys.executable, "-m", "pytest", "tests/e2e", "-q", "--tb=short", f"--junitxml={OUT}/e2e-junit.xml"]),
]
results = []
exit_code = 0
try:
    for name, args in steps:
        start = datetime.now(timezone.utc).isoformat()
        print(f"Running {name}", flush=True)
        with (OUT / f"{name}.log").open("w", encoding="utf-8") as output:
            result = subprocess.run(args, cwd=ROOT, stdout=output, stderr=subprocess.STDOUT)
        results.append({"stage": name, "exit_code": result.returncode, "started_at": start,
                        "finished_at": datetime.now(timezone.utc).isoformat()})
        print((OUT / f"{name}.log").read_text("utf-8")[-4000:], flush=True)
        if result.returncode:
            exit_code = result.returncode
            break
finally:
    (OUT / "pipeline.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    subprocess.run([sys.executable, "scripts/record-evidence.py"], cwd=ROOT, check=False)
sys.exit(exit_code)
