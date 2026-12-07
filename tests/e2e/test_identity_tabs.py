import hashlib
import re
import secrets
import time

from playwright.sync_api import expect

from test_browser_runtime import SITE, browser_page, stack, confirm_dialog, _save_proposal_via_ui, tenant_of


def spin(page, predicate):
    deadline = time.monotonic() + 10
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("The controlled request did not reach its barrier.")
        page.wait_for_timeout(25)


def second_tab(browser_page):
    page = browser_page["ctx"].new_page()
    page.goto(SITE)
    expect(page.locator("#assistant-status")).to_contain_text("Assistant connected", timeout=20000)
    return page


def switch_sandbox(page):
    page.once("dialog", lambda dialog: dialog.accept())
    page.get_by_role("button", name="New sandbox").click()
    return tenant_of(page)


def test_two_first_tabs_share_one_initial_sandbox(browser_page):
    p1, ctx = browser_page["page"], browser_page["ctx"]
    p1.evaluate("localStorage.clear()")
    ctx.clear_cookies()
    p1.goto("about:blank")
    p2 = ctx.new_page()
    held, creations = [], []
    ctx.route("**/v1/session", lambda route: held.append(route))
    ctx.on("request", lambda r: creations.append(r.url) if r.url.endswith("/session/demo") else None)
    p1.goto(SITE, wait_until="commit")
    spin(p1, lambda: len(held) == 1)
    p2.goto(SITE, wait_until="commit")
    p2.wait_for_function("navigator.locks.query().then(q => q.pending.some(l => l.name === 'agenttrust-session'))")
    assert len(held) == 1
    ctx.unroute("**/v1/session")
    held[0].continue_()
    for page in (p1, p2):
        expect(page.locator("#assistant-status")).to_contain_text("Assistant connected", timeout=20000)
    assert tenant_of(p1) == tenant_of(p2)
    assert len(creations) == 1


def test_two_real_tabs_confirm_proposals_but_only_one_id_is_sent(browser_page, stack):
    p1, p2 = browser_page["page"], second_tab(browser_page)
    held = []
    p1.route("**/v1/operations", lambda route: held.append(route))
    for page in (p1, p2):
        page.evaluate("""() => { window.result = null;
            AgentTrustMount.runAction('operation_propose',{item_id:'FILTER-01',quantity:2})
              .then(r => window.result = r); }""")
        expect(page.locator("dialog.assistant-review")).to_be_visible()
    confirm_dialog(p1, "Save the proposal")
    spin(p1, lambda: len(held) == 1)
    confirm_dialog(p2, "Save the proposal")
    p2.wait_for_function("navigator.locks.query().then(q => q.pending.some(l => l.name.startsWith('agenttrust-propose:')))")
    held[0].continue_()
    p1.wait_for_function("window.result !== null")
    p2.wait_for_function("window.result !== null")
    assert p1.evaluate("window.result.result.state") == "PENDING"
    assert p2.evaluate("window.result.result.code") == "UNRESOLVED_OPERATION"
    tenant = tenant_of(p1)
    assert stack["db"].execute("SELECT count(*) FROM operation_keys WHERE tenant_id=%s", (tenant,)).fetchone()[0] == 1
    assert len(browser_page["api_writes"]) == 1


def test_switch_in_another_tab_closes_the_old_confirmation(browser_page, stack):
    p1 = browser_page["page"]
    op = _save_proposal_via_ui(p1)
    p2 = second_tab(browser_page)
    p1.get_by_role("button", name="Approve & submit").click()
    expect(p1.locator("dialog.assistant-review")).to_be_visible()
    original = tenant_of(p1)
    switch_sandbox(p2)
    expect(p2.locator(".session")).not_to_contain_text(original)
    current = tenant_of(p2)
    expect(p1.locator(".session")).to_contain_text(current)
    expect(p1.locator("dialog.assistant-review")).to_have_count(0)
    assert not [url for url in browser_page["api_writes"] if url.endswith(("/approve", "/commit"))]
    assert stack["db"].execute("SELECT count(*) FROM mock_orders WHERE operation_id=%s", (op,)).fetchone()[0] == 0


def test_late_read_from_old_identity_cannot_repopulate_the_new_view(browser_page):
    p1 = browser_page["page"]
    op = _save_proposal_via_ui(p1)
    p2 = second_tab(browser_page)
    held = []
    def capture(route):
        if held:
            route.continue_()
        else:
            held.append((route, route.fetch()))
    p1.route("**/v1/operations?*", capture)
    p1.get_by_role("button", name="Query again", exact=True).click()
    spin(p1, lambda: bool(held))
    old = tenant_of(p2)
    switch_sandbox(p2)
    expect(p2.locator(".session")).not_to_contain_text(old)
    expect(p1.locator(".session")).to_contain_text(tenant_of(p2))
    for route, response in held:
        route.fulfill(response=response)
    p1.unroute("**/v1/operations?*")
    expect(p1.locator(".detail-head")).to_have_count(0)
    expect(p1.locator(".op", has_text=op[:8])).to_have_count(0)
    expect(p1.get_by_role("button", name="Save proposal", exact=True)).to_be_enabled(timeout=15000)


def test_expiry_during_approve_does_not_automatically_resend_the_write(browser_page, stack):
    page = browser_page["page"]
    op = _save_proposal_via_ui(page)
    tenant = tenant_of(page)
    held = []
    page.route("**/v1/operations/*/approve", lambda route: held.append(route))
    page.get_by_role("button", name="Approve & submit").click()
    confirm_dialog(page, "Approve and submit")
    spin(page, lambda: len(held) == 1)
    stack["db"].execute("UPDATE sessions SET expires_at=clock_timestamp()-interval '1 second' WHERE tenant_id=%s", (tenant,))
    held[0].continue_()
    page.unroute("**/v1/operations/*/approve")
    expect(page.locator(".banner-refused")).to_contain_text("expired", timeout=15000)
    assert len([url for url in browser_page["api_writes"] if url.endswith("/approve")]) == 1
    assert not [url for url in browser_page["api_writes"] if url.endswith("/commit")]
    assert stack["db"].execute("SELECT count(*) FROM approvals WHERE operation_id=%s", (op,)).fetchone()[0] == 0
    page.get_by_role("button", name="Query again", exact=True).click()
    # A new explicit confirmation may proceed after the same identity is renewed.
    page.get_by_role("button", name="Approve & submit").click()
    confirm_dialog(page, "Approve and submit")
    expect(page.locator(".receipt")).to_contain_text("Order DEMO-", timeout=15000)
    assert tenant_of(page) == tenant
    assert stack["db"].execute("SELECT count(*) FROM mock_orders WHERE operation_id=%s", (op,)).fetchone()[0] == 1


def test_late_committed_response_cannot_appear_in_a_different_sandbox(browser_page, stack):
    p1 = browser_page["page"]
    op = _save_proposal_via_ui(p1)
    original = tenant_of(p1)
    p2 = second_tab(browser_page)
    held = []
    p1.route("**/v1/operations/*/commit", lambda route: held.append((route, route.fetch())))
    p1.get_by_role("button", name="Approve & submit").click()
    confirm_dialog(p1, "Approve and submit")
    spin(p1, lambda: bool(held))
    assert stack["db"].execute("SELECT count(*) FROM mock_orders WHERE operation_id=%s", (op,)).fetchone()[0] == 1
    switch_sandbox(p2)
    expect(p2.locator(".session")).not_to_contain_text(original)
    current = tenant_of(p2)
    expect(p1.locator(".session")).to_contain_text(current)
    route, response = held[0]
    route.fulfill(response=response)
    p1.unroute("**/v1/operations/*/commit")
    expect(p1.get_by_role("button", name="Save proposal", exact=True)).to_be_enabled(timeout=15000)
    expect(p1.locator(".detail-head")).to_have_count(0)
    expect(p1.locator(".receipt")).to_have_count(0)
    assert len([url for url in browser_page["api_writes"] if url.endswith("/commit")]) == 1
    assert stack["db"].execute("SELECT count(*) FROM mock_orders WHERE tenant_id=%s", (current,)).fetchone()[0] == 0


def test_legacy_sandbox_can_enroll_and_restore_its_original_operations(browser_page, stack):
    page, ctx = browser_page["page"], browser_page["ctx"]
    token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
    tenant = "sandbox-legacy-" + secrets.token_hex(8)
    stack["db"].execute("""INSERT INTO sessions (token_hash,tenant_id,subject_id,roles,csrf_token,expires_at)
        VALUES (%s,%s,'legacy-owner',ARRAY['approver','requester'],%s,clock_timestamp()+interval '1 hour')""",
        (hashlib.sha256(token.encode()).hexdigest(), tenant, csrf))
    ctx.clear_cookies()
    ctx.add_cookies([{"name": "at_session", "value": token, "url": SITE, "httpOnly": True, "sameSite": "Strict"}])
    page.reload()
    op = _save_proposal_via_ui(page)
    page.get_by_role("button", name="Create recovery code", exact=True).click()
    expect(page.get_by_label("Recovery code to save", exact=True)).to_be_visible()
    code = page.get_by_label("Recovery code to save", exact=True).input_value()
    assert tenant_of(page) == tenant
    ctx.clear_cookies()
    page.reload()
    expect(page.get_by_text("Your session expired. Restore your original sandbox")).to_be_visible()
    page.get_by_label("Recovery code", exact=True).fill(code)
    page.get_by_role("button", name="Restore sandbox", exact=True).click()
    expect(page.locator(".op", has_text=op[:8])).to_be_visible(timeout=15000)
    assert tenant_of(page) == tenant
