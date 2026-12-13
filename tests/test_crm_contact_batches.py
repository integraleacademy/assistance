"""Directory interactions in the shipped CRM, using synthetic data only."""
from urllib.parse import urlsplit

import pytest

import app as crm


@pytest.mark.parametrize("width,automatic", [(1366, True), (390, False)])
def test_contact_batches_search_selection_and_fallback(tmp_path, monkeypatch, width, automatic):
    pw = pytest.importorskip("playwright.sync_api")
    monkeypatch.setattr(crm, "DATA_FILE", str(tmp_path / "contacts.json"))
    client = crm.app.test_client()
    with client.session_transaction() as session:
        session["user_email"] = next(email for email, user in crm.USERS.items() if user["role"] == "admin")
    contacts = [dict(id=f"test-{n}", nom=f"CONTACT{n:03}", prenom="Test", statut="Nouveaux",
                     formation="APS" if n % 2 == 0 else "VTC", activities=[], relances=[],
                     mail=f"test{n}@example.test", created_at="2026-10-12T10:00:00Z", _summary=True)
                for n in range(123)]
    reads, writes, errors = [], [], []

    def serve(route):
        url = urlsplit(route.request.url)
        if url.netloc != "crm.test":
            return route.abort()
        if url.path == "/api/crm/bootstrap":
            reads.append(1)
            return route.fulfill(json={"contacts": contacts})
        if url.path == "/api/crm/contacts/bulk":
            writes.append(route.request.post_data_json["ids"])
            return route.fulfill(json={"count": len(writes[-1]), "updated": []})
        if url.path.startswith("/api/"):
            return route.fulfill(json={"unchanged": True})
        response = client.get(url.path)
        return route.fulfill(body=response.data, content_type=response.content_type, status=response.status_code)

    with pw.sync_playwright() as driver:
        try:
            browser = driver.chromium.launch()
        except pw.Error as exc:
            pytest.skip(str(exc))
        try:
            page = browser.new_page(viewport={"width": width, "height": 850})
            if not automatic:
                page.add_init_script("delete window.IntersectionObserver;")
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.route("**/*", serve)
            page.goto("https://crm.test/crm/contacts")
            rows = page.locator("tr[data-contact-row]")
            search = page.locator("#workspaceSearch")
            more = page.locator(".directory-more button")
            master = page.locator("#workspaceSelectAll")
            pw.expect(rows).to_have_count(50)
            pw.expect(page.locator(".workspace-result-head b")).to_have_text("123 résultats")
            assert rows.last.get_attribute("data-contact-row") == "test-49"
            master.check()
            pw.expect(page.locator("#workspaceSelectedCount")).to_have_text("50")
            pw.expect(page.locator(".directory-choice button")).to_have_text("Sélectionner les 123 résultats")
            if automatic:
                more.scroll_into_view_if_needed()
            else:
                more.click()
            pw.expect(rows).to_have_count(100)
            assert master.evaluate("el=>el.indeterminate")
            assert page.locator("[data-select-contact]:checked").count() == 50
            if automatic:
                more.scroll_into_view_if_needed()
            else:
                more.click()
            pw.expect(rows).to_have_count(123)
            pw.expect(more).to_be_hidden()
            assert rows.evaluate_all("a=>a.map(el=>el.dataset.contactRow)") == [c["id"] for c in contacts]
            search.fill("CONTACT122")
            pw.expect(rows).to_have_count(1)
            pw.expect(page.locator("#workspaceBulk")).to_be_hidden()
            assert rows.first.get_attribute("data-contact-row") == "test-122"
            search.fill("not-a-contact")
            pw.expect(rows).to_have_count(0)
            pw.expect(page.locator(".directory-more")).to_be_hidden()
            search.fill("APS")
            pw.expect(rows).to_have_count(50)
            pw.expect(page.locator(".workspace-result-head b")).to_have_text("62 résultats")
            master.check()
            page.locator(".directory-choice button").click()
            pw.expect(page.locator("#workspaceSelectedCount")).to_have_text("62")
            page.locator("#workspaceBulkAction").select_option("archive")
            page.locator("#workspaceApplyBulk").click()
            pw.expect(page.locator("#workspaceBulk")).to_be_hidden()
            assert writes == [[c["id"] for c in contacts if c["formation"] == "APS"]]
            assert reads == [1]
            assert not errors
        finally:
            browser.close()
