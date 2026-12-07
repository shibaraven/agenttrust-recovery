"""Browser regressions for the SPEC gaps found in the review."""
import re

import pytest
from playwright.sync_api import expect

from test_browser_runtime import (
    SITE, browser_page, stack, chat, confirm_dialog, _save_proposal_via_ui, tenant_of,
)


def test_verifier_delegation_only_exposes_reads_and_rejects_a_forged_write(browser_page):
    page, llm = browser_page["page"], browser_page["llm"]
    llm.load([
        {"tool": "receipt_verifier", "args": {"request": "List unresolved operations."}},
        {"tool": "website_operation_void", "args": {}},
        {"tool": "website_operation_list", "args": {}},
        {"text": "VERIFIER-READ-ONLY"},
        {"text": "Verified: VERIFIER-READ-ONLY"},
    ])
    chat(page, "Recover my operations.")
    expect(page.locator("#ns-msgs")).to_contain_text("Verified: VERIFIER-READ-ONLY", timeout=30000)
    verifier_requests = [r for r in llm.requests if "You verify operation outcomes" in r["system"]]
    assert verifier_requests
    assert all(set(r["tools"]) == {"website_operation_list", "website_operation_status"} for r in verifier_requests)
    assert not browser_page["api_writes"]
    expect(page.locator("dialog.assistant-review")).to_have_count(0)


def test_A03_close_page_before_commit_then_recover_and_void(browser_page, stack):
    page = browser_page["page"]
    op = _save_proposal_via_ui(page)
    page.close()
    page = browser_page["ctx"].new_page()
    page.goto(SITE)
    page.locator(".op", has_text=op[:8]).click()
    expect(page.locator(".detail-head")).to_contain_text("Pending")
    page.get_by_role("button", name="Terminate", exact=True).click()
    confirm_dialog(page, "Terminate the operation")
    expect(page.locator(".receipt")).to_contain_text("No order")
    assert stack["db"].execute("SELECT count(*) FROM mock_orders WHERE operation_id = %s", (op,)).fetchone()[0] == 0


def test_expired_session_resumes_same_identity_and_cleared_cookies_require_restore(browser_page, stack):
    page = browser_page["page"]
    op = _save_proposal_via_ui(page)
    tenant = tenant_of(page)
    recovery = page.get_by_label("Recovery code to save", exact=True).input_value()
    stack["db"].execute("UPDATE sessions SET expires_at = clock_timestamp() - interval '1 second' WHERE tenant_id = %s",
                         (tenant,))
    page.reload()
    expect(page.locator(".op", has_text=op[:8])).to_be_visible(timeout=15000)
    assert tenant_of(page) == tenant
    browser_page["ctx"].clear_cookies()
    page.reload()
    expect(page.get_by_text("Your session expired. Restore your original sandbox")).to_be_visible(timeout=15000)
    page.get_by_label("Recovery code", exact=True).fill(recovery)
    page.get_by_role("button", name="Restore sandbox").click()
    expect(page.locator(".op", has_text=op[:8])).to_be_visible(timeout=15000)
    assert tenant_of(page) == tenant
    # A credential never enters the provider request or operation trace.
    assert all(recovery not in str(r) for r in browser_page["llm"].requests)


@pytest.mark.parametrize("phase", ["propose", "void"])
def test_A23_unknown_propose_and_void_are_not_resent(browser_page, stack, phase):
    page = browser_page["page"]
    op = _save_proposal_via_ui(page) if phase == "void" else None
    if op:
        page.locator(".op", has_text=op[:8]).click()
        expect(page.locator(".detail-head")).to_contain_text(op)
    captured = []
    pattern = "**/v1/operations" if phase == "propose" else "**/v1/operations/*/void"

    def lose_response(route):
        if route.request.method != "POST":
            route.continue_()
            return
        response = route.fetch()
        captured.append(response.json()["operation_id"])
        route.abort("failed")

    page.route(pattern, lose_response)
    page.get_by_role("button", name="Save proposal" if phase == "propose" else "Terminate", exact=True).click()
    confirm_dialog(page, "Save the proposal" if phase == "propose" else "Terminate the operation")
    expect(page.locator(".banner-unknown")).to_contain_text("may have completed", timeout=20000)
    # A completed void is already in the collapsed Decided group after the read refresh.
    # The visible UNKNOWN banner above establishes that the write response was lost.
    expect(page.locator(".op").first).to_be_attached(timeout=20000)
    page.wait_for_function("!document.querySelector('dialog.assistant-review')")
    page.reload()
    expect(page.locator("#assistant-status")).to_have_text(re.compile("Assistant connected"), timeout=20000)
    if phase == "void":
        page.get_by_text("Decided", exact=False).first.click()
    page.locator(".op").first.click()
    expect(page.locator(".detail-head")).to_contain_text("Pending" if phase == "propose" else "Terminated", timeout=15000)
    assert len(captured) == 1
    assert stack["db"].execute("SELECT count(*) FROM mock_orders WHERE operation_id = %s", (captured[0],)).fetchone()[0] == 0


def test_new_proposal_disabled_until_original_operation_is_resolved(browser_page):
    page = browser_page["page"]
    _save_proposal_via_ui(page)
    expect(page.get_by_role("button", name="Save proposal", exact=True)).to_be_disabled()
    page.get_by_role("button", name="Terminate", exact=True).click()
    confirm_dialog(page, "Terminate the operation")
    expect(page.locator(".receipt")).to_contain_text("No order")
    expect(page.get_by_role("button", name="Save proposal", exact=True)).to_be_enabled()


def test_A22_browser_recovers_old_pending_after_more_than_100_newer_operations(browser_page):
    page = browser_page["page"]
    # Seed through the real API; no mocks or client-side list manipulation.
    oldest = page.evaluate("""async () => {
        const s = await fetch('/v1/session').then(r => r.json());
        async function post(path, body) {
            const r = await fetch('/v1' + path, {method: 'POST',
                headers: {'content-type':'application/json', 'x-csrf-token':s.csrf_token,
                          'x-runtime-request-id':crypto.randomUUID()},
                body:JSON.stringify(body)});
            if (!r.ok) throw new Error(await r.text());
            return r.json();
        }
        let oldest;
        for (let i = 0; i < 105; i++) {
            const id = crypto.randomUUID();
            const p = await post('/operations', {operation_id:id, proposal_revision:1,
                action:'create_demo_order', arguments:{item_id:'FILTER-01',quantity:1}});
            if (!i) oldest = id;
            else await post('/operations/' + id + '/void',
                {proposal_revision:1,action_digest:p.action_digest,reason:'USER_CANCEL'});
        }
        return oldest;
    }""")
    page.reload()
    page.locator(".op", has_text=oldest[:8]).click()
    expect(page.locator(".detail-head")).to_contain_text("Pending")
    expect(page.get_by_role("button", name="Save proposal", exact=True)).to_be_disabled()
