"""The classic and formation-first desks use the same booking transaction."""

from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest

import app as crm


PATH = "/api/secretariat/calendly/reponses"
HEADERS = {"X-CSRF-Token": "token", "Referer": "https://localhost/secretariat"}
CALL = {
    "type": "formation", "call_key": "a" * 32, "formation": "DESP_INIT",
    "prenom": "Camille", "nom_famille": "Martin", "nom": "Camille Martin",
    "telephone": "0601020304", "email": "camille@example.test",
    "formation_centre": "paris", "formation_session_label": "Session de juin",
    "cpf_consulte": "OUI", "cpf_montant": "350", "france_travail": "NON",
    "financement_perso": "OUI", "identite_numerique": "NON", "devis": "OUI",
}
URI = "https://api.calendly.com/scheduled_events/TEST/invitees/TEST"


@pytest.fixture
def desk(monkeypatch, tmp_path):
    data = {"crm_contacts": [], "crm_inbound_requests": [], "secretariat_demandes": []}
    monkeypatch.setattr(crm, "DATA_FILE", str(tmp_path / "data.json"))
    monkeypatch.setattr(crm, "load_data", lambda: data)
    monkeypatch.setattr(crm, "save_data", lambda saved: None)
    monkeypatch.setattr(crm, "_secretariat_refresh_calendly_appointments", lambda *_: None)
    monkeypatch.setattr(crm, "_ensure_secretariat_quote", Mock())
    monkeypatch.setattr(crm, "_send_secretariat_information_messages", Mock(return_value={}))
    monkeypatch.setattr(crm, "creer_piste_salesforce", Mock())
    monkeypatch.setitem(crm.app.config, "TESTING", True)
    monkeypatch.setattr(crm.crm_external_access, "find_user", lambda email, path: {
        "email": email, "name": "Accueil", "role": crm.crm_external_access.ROLE,
        "desk_access": email == "desk@example.test", "desk_only": True, "session_version": 1,
    })
    client = crm.app.test_client()
    with client.session_transaction() as session:
        session.update(user_email="desk@example.test", external_session_version=1, external_access_csrf="token")
    return client, data


def prepare(client):
    response = client.post(PATH, json=dict(CALL, phase="prepare"), headers=HEADERS)
    assert response.status_code == 200
    return response.json["reference"]


def receive(data, reference, **changes):
    payload = {
        "uri": URI, "name": CALL["nom"], "email": CALL["email"],
        "tracking": {"utm_campaign": "desp_initial", "utm_content": reference},
        "questions_and_answers": [{"question": "Téléphone", "answer": "+33601020304"}],
        "scheduled_event": {
            "name": "RDV téléphonique Formation Dirigeant d’entreprise",
            "uri": URI.split("/invitees")[0],
            "start_time": (datetime.now(timezone.utc) + timedelta(days=4)).isoformat(),
        },
        **changes,
    }
    with crm.app.test_request_context("/api/crm/calendly/webhook", method="POST"):
        return crm._crm_upsert_calendly_appointment(data, payload, webhook_event="invitee.created")


def confirm(client):
    response = client.post(PATH, json=dict(CALL, phase="confirmed", invitee_uri=URI), headers=HEADERS)
    assert response.status_code == 200
    return response.json["linked"]


@pytest.mark.parametrize("browser_first", [False, True])
@pytest.mark.parametrize("internal", [False, True])
def test_one_complete_desk_contact_in_either_order(desk, browser_first, internal):
    client, data = desk
    if internal:
        with client.session_transaction() as session:
            session["user_email"] = next(iter(crm.USERS))
    ref = prepare(client)
    assert ref.startswith("desk-") and not data["crm_contacts"] and not data["secretariat_demandes"]
    if browser_first:
        assert confirm(client)
    appointment, contact = receive(data, ref)
    # A webhook alone is enough even if the operator immediately closes the tab.
    assert contact["origine"] == "Secrétariat" and contact["source"] == "assistant-secretariat"
    assert appointment["contact_id"] == contact["id"]
    assert contact["statut"] == "RDV programmé"
    assert (contact["formation"], contact["desp_type"], contact["lieu"]) == ("DESP", "INITIAL", "Paris")
    assert contact["dates_formation"] == "Session de juin"
    assert contact["cpf_montant"] == "350.00" and contact["financement_ft"] == "NON"
    assert confirm(client)
    receive(data, ref)
    assert len(data["crm_contacts"]) == len(data["secretariat_demandes"]) == len(data["crm_inbound_requests"]) == 1
    assert sum(a["title"] == "Réponses sauvegardées à la réservation" for a in contact["activities"]) == 1
    assert not crm._send_secretariat_information_messages.called
    assert not crm._ensure_secretariat_quote.called
    assert not crm.creer_piste_salesforce.called
    final = dict(CALL, notes="Échange confirmé", cpf_montant="400", desk_session_required=True)
    for _ in range(2):
        result = client.post("/api/secretariat/demandes", json=final, headers=HEADERS)
        assert result.status_code in (200, 201)
    assert contact["cpf_montant"] == "400.00"
    assert len(data["crm_contacts"]) == len(data["secretariat_demandes"]) == 1
    assert data["secretariat_demandes"][0]["desk_completed"]
    crm._send_secretariat_information_messages.assert_called_once()
    assert crm.creer_piste_salesforce.call_count == int(browser_first)
    assert contact["formulaire"]["notes"] == "Échange confirmé"


@pytest.mark.parametrize("existing", [False, True])
def test_full_name_field_only_corrects_new_contact_with_compound_first_name(desk, monkeypatch, existing):
    client, data = desk
    monkeypatch.setitem(CALL, "prenom", "Jean Michel")
    monkeypatch.setitem(CALL, "nom", "Jean Michel Martin")
    if existing:
        data["crm_contacts"].append({
            "id": "existing", "prenom": "Jean", "nom": "MICHEL MARTIN", "mail": CALL["email"],
            "telephone": CALL["telephone"], "formation": "DESP", "origine": "Site internet",
            "statut": "Nouveaux", "activities": [],
        })
    _, contact = receive(data, prepare(client))
    assert len(data["crm_contacts"]) == 1
    if existing:
        assert contact["prenom"] == "Jean" and contact["nom"] == "MICHEL MARTIN"
        assert contact["origine"] == "Site internet" and not contact.get("cpf")
        assert not confirm(client)
    else:
        assert contact["prenom"] == "Jean Michel" and contact["nom"] == "MARTIN"
        assert contact["origine"] == "Secrétariat" and contact["cpf_montant"] == "350.00"
        assert confirm(client)
    assert not crm.creer_piste_salesforce.called


@pytest.mark.parametrize("changes", [
    {"name": "Autre Personne"},
    {"email": "other@example.test"},
    {"questions_and_answers": [{"question": "Téléphone", "answer": "+33698765432"}]},
])
def test_guest_changes_cannot_receive_desk_answers(desk, changes):
    client, data = desk
    _, contact = receive(data, prepare(client), **changes)
    assert not confirm(client)
    assert contact["origine"] == "Calendly" and not contact["cpf"]
    assert not data["secretariat_demandes"] and len(data["crm_contacts"]) == 1


def test_campaign_without_an_authenticated_draft_is_not_a_desk_origin(desk):
    _, data = desk
    _, contact = receive(data, "desk-" + "0" * 32)
    assert contact["origine"] == "Calendly"
    assert not data["secretariat_demandes"] and not contact["cpf"]


def test_other_desp_pathway_does_not_get_the_initial_training_answers(desk):
    client, data = desk
    ref = prepare(client)
    _, contact = receive(data, ref, tracking={"utm_campaign": "desp_vae", "utm_content": ref})
    assert not confirm(client)
    assert contact["desp_type"] == "VAE" and contact["origine"] == "Calendly"
    assert not data["secretariat_demandes"] and not contact["cpf"]


def test_entry_does_not_replace_an_existing_origin_or_financing(desk):
    client, data = desk
    data["crm_contacts"].append({
        "id": "existing", "prenom": "Camille", "nom": "MARTIN", "mail": CALL["email"],
        "telephone": CALL["telephone"], "formation": "DESP", "origine": "Site internet",
        "cpf": "OUI", "cpf_montant": "850.00", "statut": "Nouveaux", "activities": [],
    })
    _, contact = receive(data, prepare(client))
    assert confirm(client)
    assert contact["origine"] == "Site internet" and contact["cpf_montant"] == "850.00"
    assert contact["dates_formation"] == "Session de juin"
    assert len(data["crm_contacts"]) == 1


def test_booking_save_requires_desk_access_and_csrf(desk):
    client, data = desk
    payload = dict(CALL, phase="confirmed")
    assert client.post(PATH, json=payload).status_code == 403
    with client.session_transaction() as session:
        session["user_email"] = "other@example.test"
    assert client.post(PATH, json=payload, headers=HEADERS).status_code == 403
    with client.session_transaction() as session:
        session.clear()
    assert client.post(PATH, json=payload, headers=HEADERS).status_code == 401
    assert not data["crm_contacts"] and not data["secretariat_demandes"]


def test_classic_operator_booking_survives_closed_tab_without_finalization(desk, monkeypatch):
    """Use the real desk JS, mocked Calendly and an isolated external operator."""
    from urllib.parse import parse_qs, urlsplit
    browser_api = pytest.importorskip("playwright.sync_api")
    client, data = desk
    monkeypatch.setattr(crm, "_load_data_snapshot", lambda: data)
    monkeypatch.setattr(crm, "get_upcoming_formation_sessions", lambda *a, **k: {})
    monkeypatch.setattr(crm, "_calendly_token", lambda: "")
    requests, errors = [], []

    def serve(route):
        req = route.request
        url = urlsplit(req.url)
        if url.netloc == "assets.calendly.com" and url.path.endswith("/widget.js"):
            return route.fulfill(content_type="application/javascript", body="""
                window.Calendly = {initInlineWidget({url, parentElement}) {
                    const frame = document.createElement('iframe');
                    frame.src = url;
                    parentElement.append(frame);
                }};
            """)
        if url.netloc == "calendly.com":
            return route.fulfill(content_type="text/html", body="<p>Agenda</p>")
        if url.netloc != "desk.test":
            return route.abort()
        requests.append(url.path)
        if url.path == PATH and requests.count(PATH) == 1:
            return route.fulfill(status=503, json={"error": "Service indisponible"})
        result = client.open(url.path, query_string=url.query, method=req.method,
                             data=req.post_data, headers={k: v for k, v in req.headers.items()
                                                         if k in {"content-type", "x-csrf-token"}})
        return route.fulfill(status=result.status_code, content_type=result.content_type, body=result.data)

    with browser_api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch()
        except browser_api.Error as exc:
            pytest.skip(str(exc))
        try:
            page = browser.new_page()
            page.set_default_timeout(6000)
            page.route("**/*", serve)
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto("https://desk.test/secretariat")
            page.click('[data-request="formation"]')
            for name in ("prenom", "telephone", "email", "nom"):
                page.fill("#" + name, CALL["nom_famille" if name == "nom" else name])
            page.click("#callerSubmit")
            page.click('[data-formation-code="DESP_INIT"]')
            page.click("#nextFormation")
            page.locator('[name="formation_date_souhaitee"]:enabled').first.check()
            page.click("#nextDates")
            for key in ("cpf_consulte", "france_travail", "financement_perso", "identite_numerique", "devis"):
                page.check(f'[name="{key}"][value="{CALL[key]}"]')
            page.fill("#cpf_montant", CALL["cpf_montant"])
            page.click("#nextQualification")
            page.check('[name="wants_rdv"][value="oui"]')
            page.wait_for_selector("#retryBooking")
            assert not page.locator("#calendlyInline iframe").count()
            page.click("#retryBooking")
            src = page.locator("#calendlyInline iframe").get_attribute("src")
            fields = parse_qs(urlsplit(src).query)
            assert fields["utm_campaign"] == ["desp_initial"]
            reference, = fields["utm_content"]
            assert reference.startswith("desk-") and "cpf_montant" not in fields
            assert not data["crm_contacts"] and not data["secretariat_demandes"]
            page.close()
        finally:
            browser.close()
    assert not errors and requests.count(PATH) == 2 and "/api/secretariat/demandes" not in requests
    _, contact = receive(data, reference)
    row, = data["secretariat_demandes"]
    assert row["statut"] == "Appel à finaliser" and not row.get("desk_completed")
    assert contact["origine"] == "Secrétariat" and contact["desp_type"] == "INITIAL"
    assert contact["cpf_montant"] == "350.00" and row["devis"] == "OUI"
    assert not crm._send_secretariat_information_messages.called and not crm._ensure_secretariat_quote.called
