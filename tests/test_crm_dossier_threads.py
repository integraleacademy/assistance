import uuid

import pytest

import app as crm


SENDER = "clement@integraleacademy.com"
RECIPIENT = "cassandre@integraleacademy.com"
OTHER = "aurelie@integraleacademy.com"
INBOX = "/api/crm/fil-dossiers"
SEND = "/api/crm/contacts/one/fil-dossiers"
POLL = "/api/crm/notifications?kind=waiting_call&with_dossiers=1"


def client_for(email):
    client = crm.app.test_client()
    with client.session_transaction() as session:
        session["user_email"] = email
    return client


@pytest.fixture
def people(tmp_path, monkeypatch):
    monkeypatch.setattr(crm, "DATA_FILE", str(tmp_path / "crm.json"))
    data = crm.load_data()
    data["crm_contacts"] = [{"id": key, "prenom": "Camille", "nom": key.upper(),
                             "formation": "APS", "statut": "Nouveaux", "activities": []}
                            for key in ("one", "two")]
    crm.save_data(data)
    return [client_for(email) for email in (SENDER, RECIPIENT, OTHER)]


def question():
    return {"id": str(uuid.uuid4()), "recipient_email": RECIPIENT, "text": "Comment prévoit-elle de payer ?"}


def test_only_the_recipient_reply_clears_its_notification(people):
    sender, recipient, other = people
    first, second = question(), question()
    stale = crm.load_data()
    sender.post(SEND, json=first)
    sender.post(SEND, json=first)  # repeat after a network timeout
    sender.post(SEND.replace("one", "two"), json=second)
    crm.save_data(stale)
    assert sender.get(POLL).json["dossiers"]["pending"] == 0
    assert recipient.get(POLL).json["dossiers"]["pending"] == 2
    assert recipient.get("/crm/fil-dossiers").status_code == 200
    assert len(recipient.get(INBOX).json["threads"]) == 2
    assert len(recipient.get(INBOX + "?contact_id=one").json["threads"]) == 1
    assert other.get(INBOX).json["threads"] == []
    reply_url = f'{SEND}/{first["id"]}/reponse'
    answer = {"text": "Elle réglera en trois fois."}
    assert sender.post(reply_url, json=answer).status_code == 404
    assert other.post(reply_url, json=answer).status_code == 404
    assert recipient.get(POLL).json["dossiers"]["pending"] == 2
    before_reply = crm.load_data()
    assert recipient.post(reply_url, json=answer).json["pending"] == 1
    assert recipient.post(reply_url, json=answer).json["pending"] == 1
    assert recipient.post(reply_url, json={"text": "Autre réponse"}).status_code == 409
    crm.save_data(before_reply)
    assert sender.get(INBOX + "?contact_id=one").json["threads"][0]["reply"]["text"] == answer["text"]
    assert recipient.get(POLL).json["dossiers"]["pending"] == 1
    assert recipient.get("/api/crm/notifications?kind=waiting_call").json == []
    assert first["text"] not in other.get("/api/crm/contacts/one").get_data(as_text=True)


def test_merge_keeps_exchange_and_deletion_clears_badge(people):
    sender, recipient, _ = people
    sender.post(SEND, json=question())
    response = sender.post("/api/crm/contacts/merge", json={"target_id": "two", "source_id": "one"})
    assert response.status_code == 200
    assert recipient.get(INBOX).json["threads"][0]["contact_id"] == "two"
    assert recipient.get(POLL).json["dossiers"]["pending"] == 1
    assert sender.delete("/api/crm/contacts/two").status_code == 204
    assert recipient.get(INBOX).json["threads"] == []
    assert recipient.get(POLL).json["dossiers"]["pending"] == 0


def test_recipient_and_message_required_and_internal(people):
    sender, recipient, _ = people
    assert crm.app.test_client().get(INBOX).status_code in (302, 401)
    for invalid in [{"recipient_email": SENDER}, {"recipient_email": "unknown"}, {"recipient_email": None},
                    {"text": "   "}, {"text": "a" * 4001}, {"id": "invalid"}]:
        assert sender.post(SEND, json={**question(), **invalid}).status_code == 400
    assert sender.post(SEND.replace("one", "missing"), json=question()).status_code == 404
    assert recipient.get(INBOX).json["threads"] == []


@pytest.mark.parametrize("width", [390, 1024])
def test_contact_opens_message_composer_on_demand(people, width):
    from urllib.parse import urlsplit
    pw = pytest.importorskip("playwright.sync_api")
    expect = pw.expect

    sender, _, _ = people
    previous = question()
    sender.post(SEND, json=previous)

    def serve(route):
        req = route.request
        url = urlsplit(req.url)
        if url.hostname != "crm.test":
            return route.abort()
        if (url.path.startswith("/static/") or url.path in {
                "/crm/contacts", "/api/crm/bootstrap", "/api/crm/contacts/one", INBOX, SEND}):
            response = sender.open(url.path, query_string=url.query, method=req.method,
                                   data=req.post_data, content_type=req.headers.get("content-type"))
            return route.fulfill(status=response.status_code, content_type=response.content_type,
                                 body=response.get_data())
        return route.fulfill(json={})

    with pw.sync_playwright() as driver:
        try:
            browser = driver.chromium.launch()
        except pw.Error as exc:
            pytest.skip(f"Chromium indisponible : {exc}")
        page = browser.new_page(viewport={"width": width, "height": 810})
        page.route("**/*", serve)
        page.goto("https://crm.test/crm/contacts?fiche=one")
        expect(page.locator("#dossierTabCount")).to_have_text("1")
        page.locator("#contactRelanceTab + #contactDossierTab").click()
        message = page.get_by_role("button", name="Message", exact=True)
        dialog = page.get_by_role("dialog", name="Écrire à un collègue")
        expect(dialog).to_be_hidden()
        expect(page.get_by_text(previous["text"], exact=True)).to_be_visible()

        message.click()
        expect(dialog).to_be_visible()
        assert dialog.evaluate("node => node.matches(':modal')")
        box = dialog.bounding_box()
        assert abs(box["x"] + box["width"] / 2 - width / 2) < 3
        assert abs(box["y"] + box["height"] / 2 - 405) < 3
        expect(dialog.get_by_text("Dossier de Camille ONE")).to_be_visible()
        recipient = dialog.get_by_label("Destinataire")
        expect(recipient).to_be_focused()
        recipient.select_option(RECIPIENT)
        draft = dialog.get_by_label("Question ou commentaire")
        draft.fill("Avez-vous reçu le justificatif ?")
        page.keyboard.press("Escape")
        expect(dialog).to_be_hidden()
        expect(message).to_be_focused()
        message.click()
        expect(draft).to_have_value("Avez-vous reçu le justificatif ?")
        dialog.get_by_role("button", name="Fermer").click()
        expect(dialog).to_be_hidden()
        message.click()

        page.route("**" + SEND, lambda route: route.fulfill(status=503, json={"error": "Envoi indisponible"}), times=1)
        send = dialog.get_by_role("button", name="Envoyer")
        send.click()
        expect(dialog.get_by_role("alert")).to_have_text("Envoi indisponible")
        expect(draft).to_have_value("Avez-vous reçu le justificatif ?")
        send.click()
        expect(dialog).to_be_hidden()
        expect(page.get_by_text("Avez-vous reçu le justificatif ?", exact=True)).to_be_visible()
        expect(page.locator("#dossierTabCount")).to_have_text("2")
        expect(page.locator("#dossierCount")).to_be_hidden()
        browser.close()
