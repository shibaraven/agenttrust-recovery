"""Exercise the Windows entry points and durable recovery on the local demo stack."""
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "test-results/windows-demo"
SITE = "http://127.0.0.1:8700"
OUT.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, str(ROOT / "tests/e2e"))
from test_browser_runtime import confirm_dialog, _save_proposal_via_ui


def script(name, *args):
    result = subprocess.run(["pwsh", "-NoProfile", "-File", str(ROOT / "scripts" / name), *args],
                            cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")
    with (OUT / "lifecycle.log").open("a", encoding="utf-8") as output:
        output.write(result.stdout + result.stderr)
    if result.returncode:
        raise RuntimeError(f"{name} failed; inspect {OUT / 'lifecycle.log'}")
    return result.stdout


result = {"status": "INCOMPLETE", "started_at": datetime.now(timezone.utc).isoformat()}
(OUT / "result.json").write_text(json.dumps(result), encoding="utf-8")
try:
    script("Start-AgentTrust.ps1")
    status = json.loads(script("Get-AgentTrustStatus.ps1", "-Json"))
    assert status["healthy"] and len(status["checks"]) == 3
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.environ.get("AGENTTRUST_BROWSER_PATH",
                                    r"C:\Program Files\Google\Chrome\Application\chrome.exe"))
        context = browser.new_context()
        page = context.new_page()
        page.goto(SITE)
        expect(page.locator("#assistant-status")).to_contain_text("Buttons on this page work", timeout=20000)
        operation_id = _save_proposal_via_ui(page)
        page.get_by_role("button", name="Approve & submit").click()
        confirm_dialog(page, "Approve and submit")
        expect(page.locator(".receipt")).to_contain_text("Order DEMO-", timeout=15000)
        before = page.request.get(SITE + "/v1/operations/" + operation_id).json()
        assert before["state"] == "COMMITTED"
        script("Stop-AgentTrust.ps1")
        stopped = json.loads(script("Get-AgentTrustStatus.ps1", "-Json"))
        assert not stopped["healthy"] and all(not c["healthy"] for c in stopped["checks"])
        script("Start-AgentTrust.ps1")
        page.reload()
        page.get_by_text("Decided", exact=False).first.click()
        expect(page.locator(".op", has_text="FILTER-01")).to_be_visible(timeout=15000)
        page.locator(".op", has_text="FILTER-01").click()
        expect(page.locator(".receipt")).to_contain_text("Order DEMO-", timeout=15000)
        after = page.request.get(SITE + "/v1/operations/" + operation_id).json()
        assert after["state"] == "COMMITTED" and before["receipt"] == after["receipt"]
        result.update(status="PASS", browser=browser.version, readiness=status,
                      operation_id=operation_id, receipt=after["receipt"],
                      same_receipt_after_restart=True, both_ports_closed_after_stop=True,
                      llm="NOT_USED", public_https="NOT_RUN")
        browser.close()
finally:
    try:
        script("Stop-AgentTrust.ps1")
    except Exception:
        result["status"] = "INCOMPLETE"
        raise
    finally:
        result["finished_at"] = datetime.now(timezone.utc).isoformat()
        (OUT / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
print(json.dumps(result, indent=2))
