import os
from pathlib import Path
import subprocess
from urllib.parse import urlsplit

import pytest

from crm_app import legacy_app as crm


def test_sms_preview_control_for_raw_activity_responses():
    source = (Path(crm.app.static_folder) / "crm.js").read_text(encoding="utf-8")
    control = source[source.index("function activityPreviewControl("):source.index("async function openActivityPreview(")]
    subprocess.run(["node", "-e", control + """
        const assert = require('node:assert/strict');
        const raw = {preview: 'Texte envoyé', detail: 'Résumé'};
        assert.ok(activityPreviewControl(raw, true).includes('data-preview="' + encodeURIComponent(raw.preview) + '"'));
        const legacy = {detail: 'Ancien SMS'};
        assert.ok(activityPreviewControl(legacy, true).includes('data-preview="Ancien%20SMS"'));
        assert.equal(activityPreviewControl({detail: 'Objet du mail'}, false), '');
    """], check=True)


@pytest.mark.parametrize("width", [390, 1280])
def test_contact_journal_previews_the_recorded_sms(tmp_path, monkeypatch, width):
    pw = pytest.importorskip("playwright.sync_api")
    monkeypatch.setattr(crm, "DATA_FILE", str(tmp_path / "contacts.json"))
    client = crm.app.test_client()
    with client.session_transaction() as session:
        session["user_email"] = next(iter(crm.USERS))

    original = 'Bonjour,\nVos rendez-vouss <atelier> & "accueil" à 9 h 👋'
    contact = {"id": "fiche-test", "nom": "Exemple", "statut": "Nouveaux", "activities": [
        {"id": "automatique", "kind": "sms", "title": "SMS automatique envoyé", "detail": original},
        {"id": "manuel", "kind": "sms", "title": "SMS envoyé", "detail": "Résumé", "preview": "Texte archivé"},
        {"id": "vide", "kind": "sms", "title": "Ancien SMS", "detail": " "},
        {"id": "mail", "kind": "email", "title": "E-mail envoyé", "detail": "Objet du mail",
         "preview": "<p>Message <strong>archivé</strong></p>"},
    ]}
    crm.save_data({**crm.DEFAULT_DATA, "crm_contacts": [contact]})
    contact_api = "/api/crm/contacts/fiche-test"
    preview_requests = []
    message_requests = []

    def serve(route):
        url = urlsplit(route.request.url)
        if url.netloc != "crm.test":
            return route.abort()
        if url.path.endswith("/preview"):
            preview_requests.append((route.request.method, url.path))
        if url.path in {f"{contact_api}/message", f"{contact_api}/quick-reminder", "/api/crm/test-sms"}:
            message_requests.append(url.path)
        if route.request.method != "GET":
            return route.fulfill(json={})
        if not (url.path.startswith("/static/") or url.path in {
            "/crm/contacts", "/api/crm/bootstrap", contact_api,
            f"{contact_api}/activities/manuel/preview", f"{contact_api}/activities/mail/preview",
        }):
            return route.fulfill(json={})
        response = client.get(url.path, query_string=url.query)
        return route.fulfill(status=response.status_code, content_type=response.content_type, body=response.data)

    with pw.sync_playwright() as driver:
        try:
            browser = driver.chromium.launch(executable_path=os.getenv("CHROMIUM_EXECUTABLE") or None)
        except pw.Error as exc:
            pytest.skip(f"Chromium indisponible : {exc}")
        page = browser.new_page(viewport={"width": width, "height": 850})
        page.route("**/*", serve)
        page.goto("http://crm.test/crm/contacts?fiche=fiche-test&retour=pistes")
        page.get_by_role("tab", name="Journal d’activités").click()
        page.locator('[data-activity-filter="sms"]').click()
        pw.expect(page.locator("#activityFeed article")).to_have_count(3)

        for activity, expected in (("automatique", original), ("manuel", "Texte archivé")):
            row = page.locator(f'[data-activity-id="{activity}"]')
            row.get_by_role("button", name="Voir le SMS").click()
            bubble = page.frame_locator(".message-preview-frame").locator(".sms-preview-bubble")
            pw.expect(bubble).to_be_visible()
            assert bubble.text_content() == expected
            page.get_by_role("button", name="Fermer", exact=True).click()

        empty = page.locator('[data-activity-id="vide"]')
        pw.expect(empty).to_contain_text("Texte du SMS non enregistré")
        pw.expect(empty.get_by_role("button")).to_have_count(0)
        assert preview_requests == [("GET", f"{contact_api}/activities/manuel/preview")]
        page.locator('[data-activity-filter="email"]').click()
        page.get_by_role("button", name="Prévisualiser", exact=True).click()
        mail = page.frame_locator(".message-preview-frame").locator("strong")
        pw.expect(mail).to_have_text("archivé")
        assert message_requests == []
        browser.close()
