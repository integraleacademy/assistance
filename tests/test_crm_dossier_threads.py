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


def test_seen_likes_and_followups_on_a_legacy_reply(people):
    sender, recipient, other = people
    # This is the exact storage shape used before read receipts and follow-ups.
    legacy = {**question(), "contact_id": "one", "author_email": SENDER, "date": "2026-01-01T10:00:00",
              "reply": {"date": "2026-01-01T10:01:00", "text": "Justificatif reçu."}}
    data = crm.load_data()
    data[crm.dossier_threads.KEY] = {legacy["id"]: legacy}
    crm._save_data_unlocked(data)

    url = f'{SEND}/{legacy["id"]}'
    feed = sender.get(INBOX).json
    assert feed["state"]["pending"] == 1
    assert recipient.get(POLL).json["dossiers"]["pending"] == 0
    assert sender.get(POLL).json["dossiers"]["pending"] == 1
    first, answer = feed["threads"][0]["messages"]
    assert first["seen"] and not answer["seen"]
    like = {"message_id": answer["id"], "liked": True}
    for action, payload in (("jaime", like), ("vu", {"through": 2}),
                            ("reponse", {"id": str(uuid.uuid4()), "text": "Suite", "through": 2})):
        assert other.post(f"{url}/{action}", json=payload).status_code == 404
        assert sender.post(f"{url.replace('/one/', '/two/')}/{action}", json=payload).status_code == 404
    assert recipient.post(url + "/jaime", json=like).status_code == 404
    for _ in range(2):
        result = sender.post(url + "/jaime", json=like).json
        assert result["pending"] == 1 and result["revision"] != feed["state"]["revision"]
    assert recipient.get(INBOX).json["threads"][0]["messages"][1]["liked"]
    assert sender.post(url + "/jaime", json={**like, "liked": False}).status_code == 200
    assert not recipient.get(INBOX).json["threads"][0]["messages"][1]["liked"]

    reply = {"id": str(uuid.uuid4()), "text": "Deuxième précision", "through": 2}
    assert recipient.post(url + "/reponse", json=reply).status_code == 200
    assert sender.get(POLL).json["dossiers"]["pending"] == 2
    # A click from an older tab must leave the later message unread.
    assert sender.post(url + "/vu", json={"through": 2}).json["pending"] == 1
    assert sender.post(url + "/vu", json={"through": 6}).status_code == 400
    assert sender.post(url + "/vu", json={"through": 3}).json["pending"] == 0
    assert sender.post(url + "/vu", json={"through": 2}).json["pending"] == 0
    assert all(msg["seen"] for msg in recipient.get(INBOX).json["threads"][0]["messages"])

    stale = crm.load_data()
    followup = {"id": str(uuid.uuid4()), "text": "Merci pour la précision.", "through": 3}
    for _ in range(2):
        assert sender.post(url + "/reponse", json=followup).json["pending"] == 0
    assert sender.post(url + "/reponse", json={**followup, "text": "Autre texte"}).status_code == 409
    crm.save_data(stale)
    assert recipient.get(POLL).json["dossiers"]["pending"] == 1
    items = recipient.get(INBOX).json["threads"][0]["messages"]
    assert [m["text"] for m in items] == [legacy["text"], answer["text"], reply["text"], followup["text"]]
    recipient.post(url + "/reponse", json={**reply, "id": str(uuid.uuid4()), "through": 4})
    assert sender.get(POLL).json["dossiers"]["pending"] == 1
    assert recipient.get(POLL).json["dossiers"]["pending"] == 0


def test_thread_header_reads_current_course_centre_and_session_from_its_contact(people):
    sender, recipient, _ = people
    sender.post(SEND, json=question())
    for formation, journey, label in [
        ("A3P", "", "Agent de protection physique des personnes (A3P)"),
        ("DESP", "VAE", "Dirigeant d’entreprise de sécurité privée (DESP – VAE)"),
        ("SSIAP 2", "", "Chef d’équipe de sécurité incendie (SSIAP 2)"),
        ("Parcours spécifique", "", "Parcours spécifique"),
        ("", "", ""),
    ]:
        data = crm.load_data()
        data["crm_contacts"][0].update(formation=formation, desp_type=journey,
                                       lieu="cote_azur", dates_formation="Juin 2027")
        crm.save_data(data)
        for endpoint in (INBOX, INBOX + "?contact_id=one"):
            thread = recipient.get(endpoint).json["threads"][0]
            assert (thread["formation"], thread["centre"], thread["session"]) == (label, "Côte d’Azur", "Juin 2027")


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


def route_crm(page, client):
    from urllib.parse import urlsplit

    def serve(route):
        req = route.request
        url = urlsplit(req.url)
        if url.hostname != "crm.test":
            return route.abort()
        if (url.path.startswith("/static/") or url.path.startswith(SEND + "/") or url.path in {
                "/crm/fil-dossiers", "/crm/contacts", "/api/crm/bootstrap", "/api/crm/notifications",
                "/api/crm/contacts/one", INBOX, SEND}):
            response = client.open(url.path, query_string=url.query, method=req.method,
                                   data=req.post_data, content_type=req.headers.get("content-type"))
            return route.fulfill(status=response.status_code, content_type=response.content_type,
                                 body=response.get_data())
        return route.fulfill(json={})

    page.route("**/*", serve)


@pytest.mark.parametrize("width", [390, 1024])
def test_contact_opens_message_composer_on_demand(people, width):
    pw = pytest.importorskip("playwright.sync_api")
    expect = pw.expect

    sender, _, _ = people
    previous = question()
    sender.post(SEND, json=previous)

    with pw.sync_playwright() as driver:
        try:
            browser = driver.chromium.launch()
        except pw.Error as exc:
            pytest.skip(f"Chromium indisponible : {exc}")
        page = browser.new_page(viewport={"width": width, "height": 810})
        route_crm(page, sender)
        page.goto("https://crm.test/crm/contacts?fiche=one")
        expect(page.locator("#dossierTabCount")).to_have_text("1")
        page.locator("#contactRelanceTab + #contactDossierTab").click()
        message = page.get_by_role("button", name="Message", exact=True)
        dialog = page.get_by_role("dialog", name="Écrire à un collègue")
        expect(dialog).to_be_hidden()
        expect(page.get_by_role("button", name="Tous", exact=True)).to_have_attribute("aria-pressed", "true")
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


@pytest.mark.parametrize("width", [390, 1376])
def test_sidebar_and_conversation_controls_in_browser(people, width):
    pw = pytest.importorskip("playwright.sync_api")
    sender, recipient, _ = people
    first = question()
    sender.post(SEND, json=first)
    url = f'{SEND}/{first["id"]}/reponse'
    recipient.post(url, json={"text": "Le document est arrivé."})
    data = crm.load_data()
    data["crm_contacts"][0].update(lieu="Paris", dates_formation="Juin 2027")
    crm.save_data(data)
    sent_only = {**question(), "text": "Une autre question en attente."}
    sender.post(SEND, json=sent_only)

    with pw.sync_playwright() as driver:
        try:
            browser = driver.chromium.launch()
        except pw.Error as exc:
            pytest.skip(f"Chromium indisponible : {exc}")
        page = browser.new_page(viewport={"width": width, "height": 1032}, has_touch=True)
        route_crm(page, sender)
        page.goto("https://crm.test/crm/fil-dossiers")
        expect = pw.expect
        badge = page.locator("#dossierCount")
        expect(badge).to_be_visible()
        expect(badge).to_have_text("1")
        unread = page.get_by_role("button", name="Non lus", exact=True)
        seen = page.get_by_role("button", name="Vus", exact=True)
        all_threads = page.get_by_role("button", name="Tous", exact=True)
        sent_text = page.get_by_text(sent_only["text"], exact=True)
        expect(unread).to_have_attribute("aria-pressed", "true")
        expect(unread.locator("span")).to_have_text("1")
        expect(seen.locator("span")).to_have_text("0")
        expect(all_threads.locator("span")).to_have_text("2")
        expect(sent_text).to_be_hidden()
        all_threads.click()
        expect(sent_text).to_be_visible()
        seen.click()
        expect(page.get_by_text("Aucun échange vu pour le moment.")).to_be_visible()
        unread.click()
        like = page.get_by_role("button", name="J’aime")
        like.click()
        expect(like).to_have_attribute("aria-pressed", "true")
        expect(badge).to_be_visible()

        thread = page.get_by_role("article").filter(has_text="Le document est arrivé.")
        expect(thread.get_by_role("link", name="Camille ONE")).to_be_visible()
        expect(thread.get_by_text("Agent de prévention et de sécurité (APS)", exact=True)).to_be_visible()
        expect(thread.get_by_text("Paris", exact=True)).to_be_visible()
        context = thread.get_by_text("Session souhaitée · Juin 2027")
        expect(context).to_be_visible()
        assert context.evaluate("""el => el.getBoundingClientRect().bottom
            <= el.closest('.dossier-heading').getBoundingClientRect().bottom""")
        expect(thread.locator(".dossier-monogram")).to_have_text("CO")
        portraits = thread.locator(".dossier-member img")
        assert "clement.png" in portraits.nth(0).get_attribute("src")
        assert "cassandre.png" in portraits.nth(1).get_attribute("src")
        # External image requests are blocked by the test router: initials stay visible.
        expect(portraits.nth(0)).to_be_hidden()
        expect(thread.locator(".dossier-member").nth(0)).to_contain_text("CV")
        expect(thread.locator(".dossier-member").nth(1)).to_contain_text("CM")
        assert thread.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
        thread.get_by_text("Répondre", exact=True).click()
        draft = thread.get_by_label("Votre réponse")
        draft.fill("Merci pour votre retour.")
        page.get_by_role("button", name="Marquer comme vu").click()
        expect(badge).to_be_hidden()
        expect(page.get_by_text("Aucun échange non lu.")).to_be_visible()
        expect(seen.locator("span")).to_have_text("1")
        seen.click()
        expect(sent_text).to_be_hidden()
        expect(draft).to_have_value("Merci pour votre retour.")
        expect(page.get_by_text("Vu par Clément VAILLANT", exact=True)).to_be_visible()
        page.get_by_role("button", name="Envoyer la réponse").click()
        expect(page.get_by_text("Merci pour votre retour.", exact=True)).to_be_visible()
        assert recipient.get(POLL).json["dossiers"]["pending"] == 2
        page.reload()
        expect(badge).to_be_hidden()
        expect(page.get_by_text("Aucun échange non lu.")).to_be_visible()
        seen.click()
        expect(like).to_have_attribute("aria-pressed", "true")
        recipient.post(url, json={"id": str(uuid.uuid4()), "text": "Une nouvelle précision.", "through": 3})
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        expect(seen.locator("span")).to_have_text("0")
        expect(unread.locator("span")).to_have_text("1")
        expect(badge).to_be_visible()
        unread.click()
        expect(page.get_by_text("Une nouvelle précision.", exact=True)).to_be_visible()
        # A sent-only thread becomes visible in Vus when the recipient marks it seen.
        recipient.post(f'{SEND}/{sent_only["id"]}/vu', json={"through": 1})
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        expect(seen.locator("span")).to_have_text("1")
        seen.click()
        expect(sent_text).to_be_visible()
        browser.close()
