"""Record actual artifacts; never convert absent checks into a PASS."""
from __future__ import annotations
import hashlib
import importlib.metadata
import json
import os
import platform
import subprocess
import sys
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
OUT = Path(os.environ.get("AGENTTRUST_EVIDENCE_DIR", ROOT / "test-results"))
OUT.mkdir(parents=True, exist_ok=True)

def command(args):
    try:
        return subprocess.check_output(args, cwd=ROOT, text=True, stderr=subprocess.STDOUT, timeout=10).strip()
    except (OSError, subprocess.SubprocessError):
        return "UNAVAILABLE"

def normalized_hash(path):
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()

def package_version(name):
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return "NOT_INSTALLED"

suites = {}
for name in ("backend", "e2e", "unit", "deploy"):
    path = OUT / f"{name}-junit.xml"
    if not path.exists():
        suites[name] = {"status": "NOT_RUN"}
        continue
    tree = ET.parse(path).getroot()
    cases = tree.findall(".//testcase")
    failures = sum(c.find("failure") is not None or c.find("error") is not None for c in cases)
    skipped = sum(c.find("skipped") is not None for c in cases)
    suites[name] = {"status": "PASS" if cases and failures == 0 and skipped == 0 else "INCOMPLETE",
                    "tests": len(cases), "failed": failures, "skipped": skipped,
                    "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
db_version = "NOT_QUERIED"
if os.environ.get("AGENTTRUST_TEST_PG"):
    try:
        import psycopg
        with psycopg.connect(os.environ["AGENTTRUST_TEST_PG"] + "/postgres", connect_timeout=5) as conn:
            db_version = conn.execute("SHOW server_version").fetchone()[0]
    except Exception:  # Evidence must still be produced when CI dependency setup failed.
        db_version = "UNAVAILABLE"
tracked = []
for name in ("compatibility.lock.json", ".gitattributes", ".dockerignore"):
    tracked.append(ROOT / name)
for folder in ("apps", "services", "packages", "scripts", "tests", "deploy", ".github"):
    for path in (ROOT / folder).rglob("*"):
        if (path.is_file() and path.suffix != ".tsbuildinfo"
                and not (path.name == ".env" or path.name.startswith(".env.") and path.name != ".env.example")
                and not any(p in ("node_modules", "dist", "__pycache__", ".pytest_cache") for p in path.parts)):
            tracked.append(path)
source_digest = hashlib.sha256("".join(
    p.relative_to(ROOT).as_posix() + " " + normalized_hash(p) + "\n" for p in sorted(tracked)
).encode()).hexdigest()
result = {
    "run_id": os.environ.get("AGENTTRUST_RUN_ID") or "AT-" + os.environ.get("GITHUB_RUN_ID", datetime.now(ZoneInfo("Asia/Tokyo")).strftime("%Y%m%d-%H%M%S")),
    "recorded_at_jst": datetime.now(ZoneInfo("Asia/Tokyo")).isoformat(),
    "ci_run_id": os.environ.get("GITHUB_RUN_ID"),
    "commit": command(["git", "rev-parse", "HEAD"]) if (ROOT / ".git").exists() else "NO_GIT_CHECKOUT",
    "platform": platform.platform(), "python": sys.version.split()[0], "node": command(["node", "--version"]),
    "postgresql": db_version, "playwright": package_version("playwright"),
    "source_sha256": source_digest, "race_rounds": int(os.environ.get("AGENTTRUST_RACE_ROUNDS", "100")),
    "llm": "SCRIPTED_ONLY", "public_https": "NOT_RUN", "suites": suites,
    "artifacts": {p.relative_to(OUT).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                  for p in sorted(OUT.rglob("*")) if p.is_file() and p.name != "evidence.json"},
}
(OUT / "evidence.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
print(json.dumps({k: result[k] for k in ("recorded_at_jst", "postgresql", "source_sha256", "suites")}, indent=2))
