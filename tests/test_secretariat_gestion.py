"""Parcours de gestion d’un appel, du catalogue à la réservation effective chez Calendly."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

import pytest
from crm_app import legacy_app as app


NUMBER = "+33 (0)6 39 98 00 42"
MAIL = "chloe@example.test"
EVENT = "https://api.calendly.com/event_types/test-event"


@pytest.fixture
def desk(monkeypatch, tmp_path):
    data = deepcopy(app.DEFAULT_DATA)
    data.update(crm_contacts=[{"id": "one", "nom": "Du-Pré", "prenom": "Chloé", "mail": MAIL,
                               "telephone": NUMBER, "formation": "APS", "statut": "Nouveaux", "notes": "confidentiel"},
                              {"id": "two", "nom": "Dupré", "prenom": "Yves", "mail": "yves@example.test",
                               "telephone": "06 39 98 01 58"}], secretariat_demandes=[], demandes=[])
    monkeypatch.setattr(app, "DATA_FILE", str(tmp_path / "data.json"))
    monkeypatch.setattr(app, "_load_data_snapshot", lambda: data)
    monkeypatch.setattr(app, "load_data", lambda: data)
    monkeypatch.setattr(app, "save_data", lambda *_: None)
    monkeypatch.setattr(app, "_secretariat_refresh_calendly_appointments", lambda *_: None)
    monkeypatch.setattr(app, "_send_secretariat_information_messages", lambda *_: {})
    monkeypatch.setattr(app, "_ensure_secretariat_quote", lambda *_: None)
    monkeypatch.setattr(app, "creer_piste_salesforce", lambda *_: None)
    app.app.config.update(TESTING=True, SESSION_COOKIE_SECURE=False)
    return app.app.test_client(), data


def signin(client):
    with client.session_transaction() as session:
        session["user_email"] = "clement@integraleacademy.com"
        session["external_access_csrf"] = "test-desk-token"
    return {"X-CSRF-Token": "test-desk-token"}


def test_four_coordinate_search_and_scoped_projection(desk):
    client, data = desk
    url = "/api/secretariat/coordonnees"
    assert client.post(url, json={"telephone": NUMBER}).status_code == 401
    headers = signin(client)
    assert client.post(url, json={"nom": "dup"}).status_code == 403
    for query in [{"nom": "Du Pre", "prenom": "Chl"}, {"prenom": "chloe"}, {"email": "CHLOE@"},
                  {"telephone": "0639980042"}, {"telephone": "0033 6 39 98 00 42"}, {"telephone": "+33 (0)6 39 98 00 42"}]:
        response = client.post(url, json=query, headers=headers)
        person, = response.json["candidates"]
        assert person == {"id": "one", "prenom": "Chloé", "nom": "Du-Pré", "telephone": NUMBER, "email": MAIL}
        assert response.headers["Cache-Control"] == "private, no-store"
    assert len(client.post(url, json={"nom": "dup"}, headers=headers).json["candidates"]) == 2
    assert client.post(url, json={"nom": "d"}, headers=headers).json["candidates"] == []
    assert client.post(url, json={"email": MAIL, "telephone": "0639980158"}, headers=headers).json["candidates"] == []
    assert len(data["crm_contacts"]) == 2


def test_external_desk_login_and_exact_coordinate_completion(desk):
    admin, _ = desk
    headers = signin(admin)
    account = {"name": "Accueil test", "email": "accueil@example.test", "password": "Test-password-7820", "desk_access": True}
    assert admin.post("/api/crm/external-accounts", json=account, headers=headers).status_code == 201
    operator = app.app.test_client()
    login = operator.post("/login?next=/secretariat/gestion", data={"email": account["email"], "password": account["password"]})
    assert login.location == "/secretariat/gestion"
    for path in (login.location, "/secretariat/message", "/static/secretariat_message.css", "/static/secretariat_message.js"):
        assert operator.get(path).status_code == 200
    assert b'id="chooseSmsBooking"' in operator.get(login.location).data
    assert b'id="chooseSmsBooking"' not in app.app.test_client().get(login.location).data
    with operator.session_transaction() as session:
        scoped = {"X-CSRF-Token": session["external_access_csrf"]}
    url = "/api/secretariat/coordonnees"
    for partial in ({"nom": "Dup"}, {"prenom": "chl"}, {"telephone": "0639"}, {"email": "chlo"}):
        result = operator.post(url, json=partial, headers=scoped)
        assert result.json["candidates"] and all(set(c) == {"display_name", "hint"} for c in result.json["candidates"])
        assert MAIL not in result.get_data(as_text=True)
    for known in ({"telephone": "0639980042"}, {"email": MAIL}):
        person, = operator.post(url, json=known, headers=scoped).json["candidates"]
        assert (person["nom"], person["prenom"], person["email"], person["telephone"]) == ("Du-Pré", "Chloé", MAIL, NUMBER)
    assert operator.get("/api/crm/calendly/appointments").status_code == 403
    assert operator.post(url, json={"telephone": NUMBER}).status_code == 403


def test_missing_information_email_after_completed_call(desk, monkeypatch):
    client, data = desk
    key = "a" * 32
    payload = {"call_key": key, "type": "formation", "formation": "APS", "nom": "Camille Test",
               "telephone": "0600000042", "email": "caller@example.test", "notes": "Notes privées du candidat"}
    deliveries = []
    results = iter([False, True])

    def send_mail(*args):
        deliveries.append(args)
        return next(results)

    monkeypatch.setattr(app, "send_email_html", send_mail)
    completed = client.post("/api/secretariat/demandes", json=payload)
    assert completed.status_code == 201 and not deliveries
    url = "/api/secretariat/demandes/" + completed.json["demande"]["id"] + "/information-manquante"
    message = {"message": "Où stationner pendant le <stage> ?", "call_key": key}
    assert client.post(url, json=message).status_code == 401
    headers = signin(client)
    assert client.post(url, json=message).status_code == 403
    assert client.post(url, json={**message, "call_key": "b" * 32}, headers=headers).status_code == 404
    for invalid in ("   ", "a" * 2001):
        assert client.post(url, json={**message, "message": invalid}, headers=headers).status_code == 400
    assert not deliveries
    assert client.post(url, json=message, headers=headers).status_code == 503
    assert data["secretariat_demandes"][0]["missing_information"]["status"] == "failed"
    message["message"] += " Le week-end ?"
    for _ in range(2):
        assert client.post(url, json=message, headers=headers).json == {"status": "sent"}
    assert client.post(url, json={**message, "message": "Autre texte"}, headers=headers).status_code == 409
    assert len(deliveries) == 2
    recipient, subject, plain, html = deliveries[-1]
    assert recipient == "clement@integraleacademy.com" and "Information manquante" in subject
    assert message["message"] in plain and "&lt;stage&gt;" in html and "<stage>" not in html
    assert "APS" in plain and "Clément" in plain
    assert payload["email"] not in plain and payload["notes"] not in html


def test_external_desk_can_report_without_repeating_an_uncertain_delivery(desk, monkeypatch):
    admin, data = desk
    headers = signin(admin)
    account = {"name": "Accueil test", "email": "accueil@example.test", "password": "Test-password-7820", "desk_access": True}
    assert admin.post("/api/crm/external-accounts", json=account, headers=headers).status_code == 201
    operator = app.app.test_client()
    operator.post("/login?next=/secretariat/gestion", data={"email": account["email"], "password": account["password"]})
    assert b'id="deskFeedback"' in operator.get("/secretariat/gestion").data
    public = app.app.test_client()
    assert b'id="deskFeedback"' in public.get("/secretariat/gestion").data
    assert public.get("/api/secretariat/session").status_code == 401
    assert operator.get("/api/secretariat/session").headers["Cache-Control"] == "private, no-store"
    with operator.session_transaction() as scope:
        assert operator.get("/api/secretariat/session").json == {"csrf": scope["external_access_csrf"]}
    with operator.session_transaction() as session:
        headers = {"X-CSRF-Token": session["external_access_csrf"]}
    msg = {"call_key": "b" * 32, "message": "Comment obtenir le plan d’accès ?"}
    data["secretariat_demandes"] = [{"id": "request", "call_key_hash": app._secretariat_call_key(msg),
                                    "date": "02/12/2026 10:30", "desk_completed": True, "type": "autre"}]
    url = "/api/secretariat/demandes/request/information-manquante"
    calls = []

    def lost_receipt(*args):
        calls.append(args)
        raise app.hebergement_reminders.DeliveryUncertain()

    monkeypatch.setattr(app, "send_email_html", lost_receipt)
    for _ in range(2):
        assert operator.post(url, json=msg, headers=headers).json == {"status": "unknown"}
    assert len(calls) == 1
    report = data["secretariat_demandes"][0]["missing_information"]
    assert report["message"] == msg["message"]
    for state in ("unknown", "sending", "sent"):
        report["status"] = state
        conflict = operator.post(url, json={**msg, "message": "Une autre question."}, headers=headers)
        assert conflict.status_code == 409 and "nouveau texte n’a pas été envoyé" in conflict.json["error"]
        assert report["message"] == msg["message"] and len(calls) == 1


@pytest.mark.parametrize("kind", ["formation", "autre"])
def test_stale_saves_preserve_feedback_delivery_on_disk(tmp_path, monkeypatch, kind):
    monkeypatch.setattr(app, "DATA_FILE", str(tmp_path / "feedback.json"))
    client = app.app.test_client()
    headers = signin(client)
    message = {"message": "Où stationner ?", "call_key": "c" * 32}
    url = "/api/secretariat/demandes/completed/information-manquante"
    before_call = app.load_data()
    entry = {"id": "completed", "type": kind, "date": "02/12/2026 10:30", "desk_completed": True,
             "call_key_hash": app._secretariat_call_key(message)}
    app.save_data({**before_call, "secretariat_demandes": [entry]})
    before_report = app.load_data()
    in_flight = []

    def send_mail(*_args):
        in_flight.append(app.load_data())
        assert in_flight[-1]["secretariat_demandes"][0]["missing_information"]["status"] == "sending"
        app.save_data(deepcopy(before_report))
        assert app.load_data()["secretariat_demandes"][0]["missing_information"]["status"] == "sending"
        return True

    monkeypatch.setattr(app, "send_email_html", send_mail)
    assert client.post(url, json=message, headers=headers).json == {"status": "sent"}
    for outdated in (before_call, before_report, *in_flight):
        app.save_data(outdated)
        row, = app.load_data()["secretariat_demandes"]
        assert row["desk_completed"] and row["missing_information"]["status"] == "sent"
        assert client.post(url, json=message, headers=headers).json == {"status": "sent"}
    assert len(in_flight) == 1


@pytest.fixture
def calendar(monkeypatch):
    start = (datetime.now(timezone.utc) + timedelta(days=2)).replace(minute=15, second=0, microsecond=0)
    event = {"active": True, "scheduling_url": app.SECRETARIAT_FORMATIONS["A3P"]["calendly"],
             "uri": EVENT, "name": "RDV téléphonique A3P", "pooling_type": "round_robin",
             "locations": [{"kind": "custom", "location": "Appel téléphonique"}],
             "custom_questions": [{"enabled": True, "position": 1, "type": "phone_number", "name": "Numéro de téléphone", "required": True}]}
    bookings = []
    def provider(method, path, **kwargs):
        if path == "/event_types/test-event":
            return {"resource": event}
        if path == "/event_type_available_times":
            assert kwargs["params"]["event_type"] == EVENT
            return {"collection": [{"status": "available", "start_time": start.isoformat()}]}
        assert (method, path) == ("POST", "/invitees")
        bookings.append(kwargs["json_body"])
        return {"resource": {"event": "https://api.calendly.com/scheduled_events/evt",
                             "uri": "https://api.calendly.com/scheduled_events/evt/invitees/person"}}
    monkeypatch.setattr(app, "_calendly_event_types_for_context", lambda _: [event])
    monkeypatch.setattr(app, "_calendly_request", provider)
    return bookings, start, event


def booking_payload(start):
    return {"call_key": "ab"*16, "formation": "A3P", "event_type": EVENT, "start_time": start.isoformat(),
            "prenom": "Chloé", "nom": "Du-Pré", "telephone": NUMBER, "email": MAIL}


@pytest.mark.parametrize("sms", ["0639980042", ""])
def test_booking_uses_explicit_sms_choice_and_pins_exact_appointment(desk, calendar, sms):
    client, data = desk
    calls, start, _ = calendar
    headers = signin(client)
    assert client.get("/api/secretariat/calendly/creneaux?formation=A3P").json["slots"] == [start.isoformat()]
    body = {**booking_payload(start), "sms": sms}
    url = "/api/secretariat/calendly/reserver"
    assert client.post(url, json=body).status_code == 403
    assert client.post(url, json={**body, "formation": "APS"}, headers=headers).status_code == 409
    first = client.post(url, json=body, headers=headers)
    assert first.status_code == 201
    assert client.post(url, json=body, headers=headers).json == first.json
    assert len(calls) == 1
    outgoing, = calls
    assert outgoing["invitee"].get("text_reminder_number") == ("+33639980042" if sms else None)
    assert outgoing["questions_and_answers"] == [{"question": "Numéro de téléphone", "position": 1, "answer": "+33639980042"}]
    assert "location" not in outgoing
    assert client.post(url, json={**body, "start_time": (start + timedelta(hours=2)).isoformat()}, headers=headers).status_code == 409
    other_time = start - timedelta(days=1)
    data["crm_calendly_appointments"] = [{"contact_id": "one", "name": "Ancien RDV téléphonique", "status": "active",
                                         "start_time": other_time.isoformat(), "invitee_uri": "another"}]
    receipt = first.json["appointment"]
    intake = {**body, "type": "formation", "notes": "Renseignements", "nom_famille": "Du-Pré", "nom": "Chloé Du-Pré",
              "desk_calendly_booked": True, "formation_date_status": "a_definir", "rdv": "faux horaire"}
    assert client.post("/api/secretariat/demandes", json={**intake, "email": "different@example.test"}, headers=headers).status_code == 409
    response = client.post("/api/secretariat/demandes", json=intake, headers=headers)
    assert response.status_code == 201
    recorded, = data["secretariat_demandes"]
    assert (recorded["rdv_date"], recorded["rdv_time"], recorded["rdv_invitee_uri"]) == (receipt["date"], receipt["time"], receipt["invitee_uri"])


def test_location_compatibility_and_uncertain_booking_are_not_replayed(desk, calendar, monkeypatch):
    client, _ = desk
    _, start, event = calendar
    headers = signin(client)
    body = booking_payload(start)
    posts = []
    def provider(method, path, **kw):
        if method == "GET":
            return {"resource": event}
        posts.append(kw["json_body"])
        if len(posts) == 1:
            raise app.CalendlyAPIError(400, {"title": "Invalid Argument", "details": [{"parameter": "location", "code": "required"}]})
        raise app.CalendlyTransportError(booking_uncertain=True)
    monkeypatch.setattr(app, "_calendly_request", provider)
    url = "/api/secretariat/calendly/reserver"
    assert client.post(url, json=body, headers=headers).status_code == 504
    assert "location" not in posts[0] and posts[1]["location"] == event["locations"][0]
    assert client.post(url, json=body, headers=headers).status_code == 409
    assert len(posts) == 2


@pytest.mark.parametrize("booking_mode", ["calendly", "sms", "return_to_calendly"])
def test_formation_first_browser_flow(desk, calendar, booking_mode, monkeypatch):
    browser_api = pytest.importorskip("playwright.sync_api")
    client, data = desk
    calls, _, event = calendar
    feedback_deliveries = []
    monkeypatch.setattr(app, "send_email_html", lambda *args: feedback_deliveries.append(args) or True)
    if booking_mode == "sms":
        def fake_delivery(_data, entry, _contact, only=None):
            entry["email_summary_status"] = "sent" if only == "email" else "failed"
            return {"email": entry["email_summary_status"]}
        monkeypatch.setattr(app, "_send_secretariat_information_messages", fake_delivery)
    headers = signin(client)
    if booking_mode == "calendly":
        account = {"name": "Accueil Calendly", "email": "accueil@example.test", "password": "Test-password-7820", "desk_access": True}
        assert client.post("/api/crm/external-accounts", json=account, headers=headers).status_code == 201
        client = app.app.test_client()
        assert client.post("/login?next=/secretariat/gestion", data={"email": account["email"], "password": account["password"]}).location == "/secretariat/gestion"
    errors = []
    with browser_api.sync_playwright() as runner:
        try:
            browser = runner.chromium.launch()
        except browser_api.Error as exc:
            pytest.skip(str(exc))
        try:
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            page.on("pageerror", lambda error: errors.append(str(error)))
            requested_paths = []
            def route(req):
                url = urlsplit(req.request.url)
                if url.netloc == "assets.calendly.com" and url.path.endswith("/widget.js"):
                    return req.fulfill(content_type="application/javascript", body="""
                        window.Calendly = {initInlineWidget({url, parentElement}) {
                          const iframe = document.createElement('iframe');
                          iframe.src = url;
                          parentElement.append(iframe);
                        }};
                    """)
                if url.netloc == "calendly.com":
                    return req.fulfill(content_type="text/html", body="""
                        <button onclick="parent.postMessage({event: 'calendly.event_scheduled'}, 'https://desk.test')">Confirmer</button>
                    """)
                if url.netloc != "desk.test":
                    return req.abort()
                requested_paths.append(url.path)
                if url.path.endswith("/prefill-schema"):
                    return req.fulfill(json=app._secretariat_booking_schema(event["scheduling_url"], [event]))
                if booking_mode == "sms" and url.path == "/api/secretariat/demandes" and requested_paths.count(url.path) == 1:
                    with client.session_transaction() as expired:
                        expired.clear()
                response = client.open(url.path + ("?" + url.query if url.query else ""), method=req.request.method,
                                       data=req.request.post_data, headers={k:v for k,v in req.request.headers.items() if k in {"content-type", "x-csrf-token"}})
                if booking_mode == "return_to_calendly" and url.path == "/api/secretariat/demandes" and requested_paths.count(url.path) == 1:
                    assert response.status_code == 201
                    return req.abort()
                if booking_mode == "sms" and url.path.endswith("/information-manquante"):
                    assert response.status_code == 200 and response.json["status"] == "sent"
                    attempts = requested_paths.count(url.path)
                    if attempts <= 2:
                        return req.fulfill(json={} if attempts == 1 else {"status": "unexpected"})
                req.fulfill(status=response.status_code, content_type=response.content_type, body=response.data)
            page.route("**/*", route)
            page.goto("https://desk.test/secretariat/gestion")
            if page.locator("#deskChristmas[open]").is_visible():
                page.locator(".noel-ok").click()
            assert page.locator('[data-step="3"]').is_visible()
            would_warn = "() => !window.dispatchEvent(new Event('beforeunload', {cancelable: true}))"
            assert not page.evaluate(would_warn)
            assert page.locator("#trainingAiPanel").count() == 0
            feedback_title = "NOTES INTERNES / Informations manquantes OPTILIB – Améliorations de la prise en charge"
            assert page.get_by_role("button", name=feedback_title, exact=True).is_visible()
            if booking_mode == "sms":
                page.click("#openDeskFeedback")
                page.locator("#feedbackDialog #deskFeedbackText").fill("Où stationner pendant le stage ?")
                page.click("#closeDeskFeedback")
                assert not feedback_deliveries
            width_with_agenda = page.locator(".card").bounding_box()["width"]
            assert page.locator("#agendaToggleLabel").inner_text() == "Fermer l’agenda"
            local_close = page.get_by_role("button", name="Fermer le panneau de l’agenda téléphonique", exact=True)
            assert local_close.locator(".agenda-close-icon").bounding_box()["width"] >= 44
            assert local_close.locator(".agenda-close-icon").bounding_box()["height"] >= 44
            local_close.click()
            assert page.locator("#agendaToggle").evaluate("button => document.activeElement === button")
            assert page.locator(".card").bounding_box()["width"] > width_with_agenda + 150
            for term in ["A3P", "garde du corps", "APR", "bodyguard"]:
                page.fill("#formationSearch", term)
                assert page.locator("[data-formation-code]:visible").first.get_attribute("data-formation-code") == "A3P"
            page.press("#formationSearch", "Enter")
            assert page.locator('[data-step="5"]').is_visible()
            assert "garde du corps" in page.locator("#trainingPurpose").inner_text()
            assert app.SECURITY_AUTHORITY in page.locator("#trainingChecks").inner_text()
            page.click("#nextDates")
            assert page.locator('[data-step="5"]').is_visible()
            assert page.locator("#sessionError").is_visible()
            choice = page.locator('#sessionOptions input:visible:not(:disabled)').first
            choice.check()
            assert page.evaluate(would_warn)
            page.click("#nextDates")
            assert page.locator("#callerFields input").evaluate_all("(fields) => fields.map(f => f.id)") == ["nom","prenom","email","telephone"]
            page.fill("#nom", "Dup")
            page.locator("#callerCandidates button").first.wait_for()
            assert page.locator("#callerCandidates button").count() == 2
            page.fill("#nom", "")
            page.fill("#telephone", "0639980042")
            page.locator("#callerCandidates button", has_text="Chloé").click()
            assert page.input_value("#prenom") == "Chloé" and page.input_value("#email") == MAIL
            page.locator("#verifiedDossier").wait_for(state="visible")
            assert page.locator("#deskRawStatus").inner_text() == "Nouveaux"
            assert page.locator("#deskFundingStatus").is_visible()
            assert page.locator("#deskWhatsapp").is_visible()
            page.check("#deskWhatsapp")
            assert page.locator("#deskAppointmentsPanel summary").is_visible()
            assert page.locator("#deskCallHistoryPanel summary").is_visible()
            assert page.locator("#deskAppointmentHistory").is_hidden()
            assert page.locator("#deskCallHistory").is_hidden()
            assert page.locator("#deskInternalNotes").is_hidden()
            assert page.locator("#dossierWording").count() == 0
            page.click("#deskAppointmentsPanel summary")
            assert page.locator("#deskAppointmentHistory").is_visible()
            page.click("#deskAppointmentsPanel summary")
            assert page.locator("#deskAppointmentHistory").is_hidden()
            page.click("#deskInternalNotesPanel summary")
            if booking_mode == "calendly":
                assert "confidentiel" not in page.locator("#deskInternalNotes").inner_text()
            else:
                assert "confidentiel" in page.locator("#deskInternalNotes").inner_text()
            page.click('[data-forward="callerSubmit"]')
            assert page.locator("#qualificationForm").evaluate("f => getComputedStyle(f.firstElementChild).gridTemplateColumns.split(' ').length") == 1
            assert page.locator("#franceTravailField").is_hidden()
            page.check('[name="inscrit_ft"][value="OUI"]')
            assert page.locator("#franceTravailField").is_visible()
            page.check('[name="financement_perso"][value="OUI"]')
            page.check('[name="france_travail"][value="OUI"]')
            assert page.locator("#financementPersoField").is_hidden()
            assert page.locator('[name="financement_perso"][value="OUI"]').is_disabled()
            assert not page.locator('[name="financement_perso"][value="OUI"]').is_checked()
            page.check('[name="cnaps_ok"][value="NON"]')
            assert page.locator("#identite_numerique-warning").is_hidden()
            page.check('[name="identite_numerique"][value="NON"]')
            assert page.locator("#identite_numerique-warning").is_visible()
            if booking_mode == "sms":
                page.set_viewport_size({"width": 390, "height": 844})
            helpers = page.locator("#qualificationForm .question-help-toggle:visible")
            assert helpers.count() == 4
            for key in ("cpf_consulte", "inscrit_ft", "cnaps_ok", "devis", "ft_refus_ok"):
                assert page.locator(f"#{key}-question").is_visible()
                assert page.locator(f"#{key}-help").count() == 0
                assert page.locator(f'[aria-controls="{key}-help"]').count() == 0
            warning = page.locator("#identite_numerique-warning")
            assert warning.is_visible()
            assert "48 heures" in warning.inner_text()
            assert "finance intégralement" in warning.inner_text()
            for button in helpers.all():
                assert button.is_visible() and "Que dire ?" in button.inner_text()
                assert button.bounding_box()["height"] >= 44
                button.click()
                answer = page.locator("#" + button.get_attribute("aria-controls"))
                assert answer.is_visible() and "Masquer l’aide" in button.inner_text()
                assert page.locator(".question-help-answer:visible").count() == 1
            last = helpers.last
            last.press("Escape")
            assert last.get_attribute("aria-expanded") == "false" and last.evaluate("b => document.activeElement === b")
            identity_help = page.get_by_role("button", name="Que dire ? — l’Identité Numérique La Poste")
            identity_help.press("Enter")
            assert page.locator("#identite_numerique-help").is_visible()
            assert "sur votre téléphone ou directement dans un bureau de poste" in page.locator("#identite_numerique-help").inner_text()
            page.get_by_role("button", name="Masquer l’aide — l’Identité Numérique La Poste").click()
            assert page.locator("#identite_numerique-help").is_hidden()
            assert warning.is_visible()
            if booking_mode == "sms":
                page.set_viewport_size({"width": 1280, "height": 900})
            questions = page.locator('#qualificationForm [id$="-question"]').all_text_contents()
            assert questions.index("Êtes-vous inscrit à France Travail ?") < questions.index("Souhaitez-vous demander un financement à France Travail ?")
            page.check('[name="identite_numerique"][value="OUI"]')
            assert warning.is_hidden()
            page.check('[name="inscrit_ft"][value="NON"]')
            assert page.locator("#franceTravailField").is_hidden()
            assert page.locator("#financementPersoField").is_visible()
            for key in ["cpf_consulte", "financement_perso", "identite_numerique", "cnaps_ok", "devis"]:
                page.check(f'[name="{key}"][value="OUI" i]' if key == "cnaps_ok" else f'[name="{key}"][value="NON"]')
            page.click("#nextQualification")
            assert page.locator(".desk-agenda").is_hidden()
            page.set_viewport_size({"width": 320, "height": 780})
            brand, notes, agenda = [page.locator(selector).bounding_box() for selector in
                                    (".masthead .brand", "#openCallNotes", "#agendaToggle")]
            assert brand["y"] < agenda["y"] and brand["x"] + brand["width"] < notes["x"]
            assert page.locator(".masthead #openDeskFeedback").count() == 0
            assert page.locator('.card > #openDeskFeedback').is_visible()
            page.set_viewport_size({"width": 390, "height": 780})
            assert page.locator("#agendaPanel").is_hidden()
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            page.get_by_role("button", name="Ouvrir l’agenda", exact=True).click()
            assert page.locator("#agendaPanel").is_visible()
            assert local_close.evaluate("button => document.activeElement === button")
            assert page.locator("#agendaToggleLabel").inner_text() == "Fermer l’agenda"
            page.get_by_role("button", name="Fermer l’agenda", exact=True).click()
            if booking_mode == "sms":
                page.click('[data-go-step="2"]')
                page.fill("#email", "")
                page.click('[data-go-step="6"]')
                assert page.locator('[data-step="2"]').is_visible()
                assert page.locator("#email").evaluate("field => field.validity.valueMissing")
                page.fill("#email", MAIL)
                page.click('[data-go-step="6"]')
                assert page.locator('[data-step="6"]').is_visible()
            page.set_viewport_size({"width": 1024, "height": 800})
            assert page.locator(".desk-agenda").is_hidden()
            page.get_by_role("button", name="Ouvrir l’agenda", exact=True).click()
            assert page.locator(".desk-agenda").bounding_box()["width"] >= 250
            page.set_viewport_size({"width": 1280, "height": 900})
            assert page.locator("#calendlyInline iframe").count() == 0
            if booking_mode == "calendly":
                page.get_by_label("Oui, prendre un RDV", exact=True).check()
                page.locator("#calendlyInline iframe").wait_for(state="visible")
                page.click("#toggleBookingExpanded")
                assert page.locator("#bookingLayout").evaluate("el => getComputedStyle(el).position") == "fixed"
                page.click("#toggleBookingExpanded")
                assert not page.locator("#bookingLayout").evaluate("el => el.classList.contains('is-expanded')")
                assert page.locator("#calendlyInline iframe").is_visible()
                assert page.locator("#deskReminderChoice").is_hidden()
                assert page.locator("#reviewRequest").is_disabled()
            else:
                page.get_by_role("button", name="RDV avec rappel SMS", exact=True).click()
                page.locator("#deskSlot optgroup option").wait_for(state="attached")
                assert page.locator("#calendlyInline iframe").count() == 0
                assert page.input_value("#deskSmsNumber") == "+33639980042"
                assert page.locator('#deskEventQuestions input[type=tel]').input_value() == "+33639980042"
                if booking_mode == "return_to_calendly":
                    page.fill("#deskSmsNumber", "+33601020304")
                    page.click("#hostedBooking")
                    assert page.locator("#hostedSmsHint").is_visible()
                    assert page.input_value("#deskSmsNumber") == "+33601020304"
            if booking_mode == "sms":
                page.select_option("#deskSlot", index=1)
                page.click("#bookDeskSlot")
                assert calls == [] and page.locator("#deskSmsConsent").evaluate("field => field.validity.valueMissing")
                page.check("#deskSmsConsent")
                page.click("#bookDeskSlot")
                page.get_by_text("Rendez-vous réservé le ", exact=False).wait_for()
                assert len(calls) == 1 and calls[0]["invitee"]["text_reminder_number"] == "+33639980042"
            else:
                frame = page.locator("#calendlyInline iframe")
                frame.wait_for()
                assert page.locator("#directBooking").is_hidden() and page.locator("#chooseSmsBooking").is_hidden()
                url = urlsplit(frame.get_attribute("src"))
                fields = parse_qs(url.query)
                assert url.netloc == "calendly.com" and url.path == "/integraleacademy/apr"
                assert fields["utm_content"][0].startswith("desk-") and not data["secretariat_demandes"]
                assert (fields["first_name"], fields["email"], fields["a2"]) == (["Chloé"], [MAIL], ["+33639980042"])
                confirm = page.frame_locator("#calendlyInline iframe").get_by_role("button", name="Confirmer", include_hidden=True)
                if booking_mode == "calendly":
                    assert "/api/secretariat/calendly/creneaux" not in requested_paths
                    # Calendly can confirm after the operator has already collapsed its iframe.
                    page.check('[name="wants_rdv"][value="non"]')
                    confirm.evaluate("button => button.click()")
                else:
                    confirm.click()
                page.get_by_text("Rendez-vous réservé. Vous pouvez continuer.", exact=True).wait_for()
                assert page.locator('[name="wants_rdv"][value="oui"]').is_checked()
                assert calls == []
            assert page.locator('[name="wants_rdv"][value="oui"]').is_disabled()
            page.locator("#bookingAnswersStatus").get_by_text("Réponses sauvegardées", exact=False).wait_for(timeout=4000)
            early, = data["secretariat_demandes"]
            assert early["formation"] == "A3P" and early["cpf_consulte"] == "NON"
            assert not early.get("desk_completed") and page.evaluate(would_warn)
            page.click("#openCallNotes")
            assert page.locator("#prepareCallback").is_hidden()
            page.click("#resumeCall")
            page.click("#reviewRequest")
            assert page.locator('[data-step="7"]').is_visible()
            assert page.locator("#reviewFeedbackSlot #deskFeedbackHeading").is_visible()
            assert page.locator("#deskFeedbackHeading").inner_text() == feedback_title
            assert page.locator('#openDeskFeedback').is_hidden()
            assert page.locator('.step:has(#reviewOverview) .field:has(#precision) ~ #reviewFeedbackSlot ~ .actions #finish').count() == 1
            if booking_mode == "sms":
                assert page.input_value("#deskFeedbackText") == "Où stationner pendant le stage ?"
            overview = page.locator("#reviewOverview")
            assert MAIL in overview.inner_text() and "Carte professionnelle" in overview.inner_text()
            page.fill("#precision", "Souhaite connaître les modalités d’inscription.")
            page.click('[data-go-step="2"]')
            assert page.input_value("#email") == MAIL and not page.locator("#email").is_editable()
            page.click('[data-go-step="3"]')
            assert page.locator('[data-formation-code="APS"]').is_disabled()
            page.click('[data-go-step="4"]')
            page.check('[name="inscrit_ft"][value="OUI"]')
            page.check('[name="france_travail"][value="NON"]')
            page.click('[data-go-step="7"]')
            assert overview.locator("dt", has_text="Inscription à France Travail").locator("..").locator("dd").inner_text() == "Oui"
            assert page.input_value("#precision") == "Souhaite connaître les modalités d’inscription."
            page.click("#finish")
            if booking_mode == "sms":
                page.locator("#callReconnectLink").wait_for()
                assert page.locator('[data-step="7"]').is_visible() and requested_paths.count("/api/secretariat/demandes") == 1
                assert page.input_value("#precision") == "Souhaite connaître les modalités d’inscription."
                assert page.input_value("#deskFeedbackText") == "Où stationner pendant le stage ?"
                # A separate tab re-authenticates. The active call still has the old page and must refresh its token.
                with client.session_transaction() as restored:
                    restored["user_email"] = "clement@integraleacademy.com"
                    restored["external_access_csrf"] = "renewed-desk-token"
                page.click("#finish")
            if booking_mode == "return_to_calendly":
                page.locator("#error").wait_for()
                page.fill("#precision", "Texte modifié après la perte de la réponse.")
                page.click("#finish")
            page.locator('[data-step="8"]').wait_for()
            if booking_mode == "return_to_calendly":
                assert "premier envoi" in page.locator("#doneSummary").inner_text()
            assert page.locator("#savedFeedbackSlot #deskFeedbackHeading").is_visible()
            assert page.locator('#callReceipt ~ #savedFeedbackSlot ~ #startNewDeskCall').count() == 1
            assert page.locator('#openDeskFeedback').is_hidden()
            if booking_mode == "sms":
                for attempt in range(2):
                    page.locator("#deskFeedbackStatus").get_by_text("Votre texte est conservé.", exact=False).wait_for()
                    assert page.input_value("#deskFeedbackText") == "Où stationner pendant le stage ?"
                    page.click("#sendDeskFeedback")
                    page.wait_for_function("(count) => performance.getEntriesByType('resource').filter(e => e.name.endsWith('/information-manquante')).length >= count", arg=attempt + 2)
                page.locator("#savedFeedbackSlot").get_by_text("Signalement envoyé à Clément.").wait_for()
                assert len(feedback_deliveries) == 1 and feedback_deliveries[0][0] == "clement@integraleacademy.com"
                assert page.input_value("#deskFeedbackText") == "Où stationner pendant le stage ?"
            else:
                assert not feedback_deliveries
            assert not page.evaluate(would_warn)
            assert len(data["secretariat_demandes"]) == 1 and early["desk_completed"]
            saved = page.locator("#savedOverview").inner_text()
            assert MAIL in saved and "Souhaite connaître les modalités d’inscription." in saved
            assert "Carte professionnelle" in saved and "Session ou rentrée souhaitée" in saved
            assert "WhatsApp" in saved
            if booking_mode == "sms":
                retry = page.locator("#callReceipt .retry-form")
                retry.locator("input").fill("corrected@example.test")
                retry.get_by_role("button", name="Renvoyer l’e-mail").click()
                page.locator("#savedOverview").get_by_text("corrected@example.test", exact=True).wait_for()
            assert requested_paths.count("/api/secretariat/demandes") == {"sms": 3, "return_to_calendly": 2, "calendly": 1}[booking_mode]
            assert len(calls) == (1 if booking_mode == "sms" else 0)
            assert errors == []
        finally:
            browser.close()


@pytest.mark.parametrize(("known", "registered", "wants_funding"), [
    (False, "OUI", "NON"), (True, "NON", "OUI"), (True, "", "OUI"),
])
def test_desk_registration_reaches_the_crm_independently_of_funding(desk, known, registered, wants_funding):
    client, data = desk
    headers = signin(client)
    email = MAIL if known else "lea@example.test"
    payload = {"type": "formation", "formation": "APS", "formation_date_status": "a_definir",
               "nom": "Chloé Du-Pré" if known else "Léa Durand", "nom_famille": "Du-Pré" if known else "Durand",
               "prenom": "Chloé" if known else "Léa", "email": email,
               "telephone": NUMBER if known else "0601020304", "notes": "Demande de renseignements",
               "france_travail": wants_funding}
    if known and registered == "NON":
        existing = next(c for c in data["crm_contacts"] if c["mail"] == MAIL)
        existing["inscrit_ft"] = "OUI"
    if registered:
        payload["inscrit_ft"] = registered
    response = client.post("/api/secretariat/demandes", headers=headers, json=payload)
    assert response.status_code == 201
    entry, = data["secretariat_demandes"]
    contact = next(c for c in data["crm_contacts"] if c["id"] == entry["crm_contact_id"])
    assert (entry["inscrit_ft"], contact.get("inscrit_ft") or "") == (registered, registered)
    assert contact["financement_ft"] == wants_funding
    assert not contact.get("statut_demande_financement_ft")
    if registered:
        assert f"Inscription à France Travail déclarée lors de l’appel : {registered.lower()}" in contact["publications"][0]["texte"]


def test_aps_prerequisites_and_residence_example_for_the_paris_date(desk):
    from datetime import date
    from html import unescape
    import re
    from secretariat_catalogue import BTS_CHECKS, DESK_ADMISSION, authority_wording, residence_permit_cutoff

    client, _ = desk
    page = unescape(client.get("/secretariat/gestion").get_data(as_text=True))
    guide = " ".join(detail for _, detail in DESK_ADMISSION["APS"])
    for point in ("autorisation préalable", "test de compréhension", "B1", "bulletin n° 2",
                  "cinq ans", "recto verso", "attestation signée de l’hébergeant"):
        assert point in guide
    catalogue = app._secretariat_catalogue({})
    assert all(course["admission_checks"] for course in catalogue)
    ssiap2 = next(course for course in catalogue if course["code"] == "SSIAP2")
    assert "1 607 heures" in ssiap2["prerequisites"] and "24 derniers mois" in ssiap2["prerequisites"]
    assert "<h3>Prérequis</h3>" in page
    assert all("?" not in detail for checks in [*DESK_ADMISSION.values(), BTS_CHECKS] for _, detail in checks)
    assert "Êtes-vous inscrit à France Travail ?" in page
    help_texts = re.findall(r'<p class="question-help-answer" id="[^"]+" hidden>(.*?)</p>', page)
    assert len(help_texts) == 5
    assert all(text.strip() for text in help_texts)
    assert any("dans un bureau de poste" in text and "sur votre téléphone" in text and "48 heures" in text for text in help_texts)
    for key in ("cpf_consulte", "inscrit_ft", "cnaps_ok", "devis", "ft_refus_ok"):
        assert f'id="{key}-question"' in page
        assert f'id="{key}-help"' not in page
        assert f'aria-controls="{key}-help"' not in page
    assert "Avez-vous une carte professionnelle CNAPS (Ministère de l’Intérieur) en cours de validité ?" in page
    assert 'id="identite_numerique-warning"' in page
    assert "Important – Identité Numérique La Poste" in page
    assert "délai supplémentaire de 48 heures" in page
    assert "finance intégralement sa formation à titre personnel" in page
    assert any("nous pourrons faire ensemble la demande de financement auprès de France Travail" in text for text in help_texts)
    assert any("ne couvre pas la totalité du montant de la formation" in text and "demande de financement est refusée" in text for text in help_texts)
    assert any("lors de votre RDV téléphonique" in text and "Une garde à vue" in text for text in help_texts)
    cutoff = residence_permit_cutoff(datetime.now(app.secretariat_calls.PARIS).date())
    assert any(f"depuis au moins le {cutoff:%d/%m/%Y}" in text for text in help_texts)
    assert residence_permit_cutoff(date(2026, 11, 25)) == date(2021, 11, 25)
    assert residence_permit_cutoff(date(2028, 2, 29)) == date(2023, 2, 28)
    for name in ("CNAPS", "CNAPS (ministère de l’Intérieur)", "ministère de l’Intérieur (CNAPS)", app.SECURITY_AUTHORITY):
        assert authority_wording(f"Auprès du {name}.") == f"Auprès du {app.SECURITY_AUTHORITY}."


def test_desk_calendar_accepts_local_aps_periods_and_preserves_older_records(desk):
    client, data = desk
    signin(client)
    label = "Du 5 février au 11 mars 2099"
    data["formation_sessions"] = {"cote_azur": {"APS": [{"label": label, "date_examen": "2099-03-12"}]}}
    form = {"action": "update", "centre": "cote_azur", "formation": "APS", "idx": "0", "label": label,
            "remoteStartDate": "2099-02-05", "remoteEndDate": "2099-02-16",
            "inPersonStartDate": "2099-02-17", "inPersonEndDate": "2099-03-11"}
    assert client.post("/admin/formation-sessions", data=form).status_code == 302
    course = next(item for item in app._secretariat_catalogue(data) if item["code"] == "APS")
    session, = course["centres"][0]["sessions"]
    assert session["periods"] == "Distanciel du 05/02/2099 au 16/02/2099 · Présentiel du 17/02/2099 au 11/03/2099"
    assert session["date_examen"] == "2099-03-12"
    assert client.post("/admin/formation-sessions", data={**form, "inPersonEndDate": "2099-01-31"}).status_code == 400
    assert data["formation_sessions"]["cote_azur"]["APS"][0]["inPersonEndDate"] == "2099-03-11"


@pytest.mark.parametrize("desk_only", [False, True])
def test_verified_desk_history_preserves_private_notes_and_call_outcomes(desk, desk_only):
    client, data = desk
    contact = data["crm_contacts"][0]
    contact["dates_formation"] = "A3P janvier 2027"
    now = datetime.now(timezone.utc)
    data["crm_calendly_appointments"] = [
        {"contact_id": "one", "name": "RDV téléphonique", "start_time": (now + timedelta(days=1)).isoformat()},
        {"contact_id": "one", "name": "RDV téléphonique", "start_time": (now - timedelta(days=1)).isoformat(), "response_status": "no_answer"},
        {"contact_id": "one", "name": "RDV téléphonique", "start_time": (now - timedelta(days=2)).isoformat(), "response_status": "answered"},
        {"contact_id": "two", "name": "RDV téléphonique", "start_time": now.isoformat()},
    ]
    data["secretariat_demandes"] = [
        {"crm_contact_id": "one", "created_at": now.isoformat(), "notes": "Précision partagée", "desk_shared_note": True},
        {"crm_contact_id": "one", "created_at": now.isoformat(), "notes": "Précision privée"},
        {"crm_contact_id": "two", "created_at": now.isoformat(), "notes": "Autre dossier", "desk_shared_note": True},
    ]
    headers = signin(client)
    payload = {"confirmed_contact_id": "one", "telephone": NUMBER, "prenom": "Chloé", "nom": "Du-Pré", "email": MAIL, "verify_identity": True}
    summary = client.post("/api/secretariat/crm-contact", json=payload).json["summary"]
    assert summary["session"] == "A3P janvier 2027"
    assert [row["status_label"] for row in summary["appointment_history"]] == ["Prévu", "N’a pas répondu", "A répondu"]
    assert {row["text"] for row in summary["call_history"]} == {"Précision partagée", "Précision privée"}
    assert summary["internal_notes"][0]["text"] == "confidentiel"
    account = {"name": "Accueil historique", "email": "historique@example.test", "password": "Test-password-7820",
               "desk_access": True, "desk_only": desk_only}
    assert client.post("/api/crm/external-accounts", json=account, headers=headers).status_code == 201
    operator = app.app.test_client()
    operator.post("/login?next=/secretariat/gestion", data={"email": account["email"], "password": account["password"]})
    token = operator.get("/api/secretariat/session").json["csrf"]
    external = operator.post("/api/secretariat/crm-contact", json=payload, headers={"X-CSRF-Token": token}).json["summary"]
    assert len(external["appointment_history"]) == 3
    assert [row["text"] for row in external["call_history"]] == ["Précision partagée"]
    assert external["internal_notes"] == []


def test_rebooking_prompt_after_missed_phone_call():
    from secretariat_calls import desk_rebook_after_missed_call
    contact = {"statut": "A relancer", "relances": [{"status": "scheduled", "source": "calendly_no_answer"}]}
    missed = [{"state": "no_answer"}]
    assert desk_rebook_after_missed_call(contact, missed)
    assert not desk_rebook_after_missed_call(contact, [{"state": "upcoming"}, *missed])
    assert not desk_rebook_after_missed_call(contact, missed, {"when": "Demain"})
    assert not desk_rebook_after_missed_call(contact, [{"state": "answered"}, *missed])
    assert not desk_rebook_after_missed_call({**contact, "statut": "Converti"}, missed)
    assert not desk_rebook_after_missed_call({**contact, "relances": [{"status": "scheduled", "motif": "Suite refus FT"}]}, missed)


@pytest.mark.parametrize("decision,label,tone", [
    ("en_cours_instruction", "Demande en cours d’instruction", "pending"),
    ("acceptee", "Demande acceptée", "success"),
    ("refusee", "Demande refusée", "refused"),
    ("annulee", "Demande annulée", "neutral"),
    ("", "Financement souhaité", "neutral"),
])
def test_desk_funding_status_and_manual_precedence(desk, monkeypatch, decision, label, tone):
    client, data = desk
    contact = data["crm_contacts"][0]
    contact.update(financement_ft="OUI", statut_demande_financement_ft=decision,
                   statut_demande_financement_ft_source="manual")
    signin(client)
    monkeypatch.setattr(app, "_wedof_funding_statuses_by_contact", lambda *_: {"one": "refusee"})
    identity = {"confirmed_contact_id": "one", "telephone": NUMBER, "prenom": "Chloé",
                "nom": "Du-Pré", "email": MAIL, "verify_identity": True}
    summary = client.post("/api/secretariat/crm-contact", json=identity).json["summary"]
    assert summary["france_travail_funding"]["label"] == label
    assert summary["france_travail_funding"]["tone"] == tone
    contact.pop("statut_demande_financement_ft_source")
    summary = client.post("/api/secretariat/crm-contact", json=identity).json["summary"]
    assert summary["france_travail_funding"]["label"] == "Demande refusée"


def test_whatsapp_preference_from_secretariat_with_or_without_rdv(desk):
    client, data = desk
    headers = signin(client)
    payload = {"type": "formation", "formation": "APS", "nom": "Léa Durand",
               "prenom": "Léa", "nom_famille": "Durand", "email": "lea@example.test",
               "telephone": "0601020304", "notes": "Renseignements", "rdv": "Non souhaité",
               "appel_whatsapp": True}
    response = client.post("/api/secretariat/demandes", headers=headers, json=payload)
    assert response.status_code == 201
    contact = next(row for row in data["crm_contacts"] if row["mail"] == payload["email"])
    assert contact["statut"] == "Nouveaux"
    assert contact["appel_whatsapp"] is True
    payload.pop("appel_whatsapp")
    assert client.post("/api/secretariat/demandes", headers=headers, json=payload).status_code == 201
    assert contact["appel_whatsapp"] is True
    payload["appel_whatsapp"] = False
    assert client.post("/api/secretariat/demandes", headers=headers, json=payload).status_code == 201
    assert contact["appel_whatsapp"] is False


ANSWERS = "/api/secretariat/calendly/reponses"


def desk_answers(course="DESP_INIT"):
    return {"call_key": "fe" * 16, "type": "formation", "formation": course, "phase": "confirmed",
            "prenom": "Lina", "nom_famille": "Martin", "nom": "Lina Martin", "email": "lina@example.test",
            "telephone": "0612345678", "cpf_consulte": "OUI", "cpf_montant": "1200",
            "inscrit_ft": "OUI", "france_travail": "OUI", "ft_refus_ok": "NON", "devis": "OUI",
            "identite_numerique": "NON", "appel_whatsapp": True, "notes": "Projet de formation",
            "formation_date_status": "a_definir" if course == "DESP_VAE" else "",
            "rentree_souhaitee": "Mai 2027" if course == "DESP_VAE" else "",
            "formation_date_souhaitee": "" if course == "DESP_VAE" else "Paris — Janvier 2027"}


def booked_invitation(reference, campaign="desp_vae"):
    return {"uri": "https://api.calendly.com/scheduled_events/desk/invitees/one",
            "event": "https://api.calendly.com/scheduled_events/desk",
            "tracking": {"utm_content": reference, "utm_campaign": campaign},
            "name": "Lina Martin", "first_name": "Lina", "last_name": "Martin", "email": "lina@example.test",
            "questions_and_answers": [{"question": "Numéro de téléphone", "answer": "+33612345678"}],
            "scheduled_event": {"name": "RDV téléphonique formation dirigeant d'entreprise",
                                "start_time": "2099-01-05T14:00:00Z", "end_time": "2099-01-05T14:15:00Z"}}


@pytest.mark.parametrize("course,campaign", [("DESP_VAE", "desp_vae"), ("DESP_INIT", "desp_initial")])
@pytest.mark.parametrize("first", ["webhook", "browser"])
def test_booking_answers_survive_immediate_close_in_either_order(desk, monkeypatch, course, campaign, first):
    client, data = desk
    headers = signin(client)
    answers = desk_answers(course)
    calls = []
    for name in ("_send_secretariat_information_messages", "_ensure_secretariat_quote", "creer_piste_salesforce"):
        monkeypatch.setattr(app, name, lambda *args, name=name: calls.append(name) or {})
    response = client.post(ANSWERS, json={**answers, "phase": "prepare"}, headers=headers)
    assert response.status_code == 200 and answers["call_key"] not in response.text
    assert not data["secretariat_demandes"] and len(data["crm_contacts"]) == 2
    invitation = booked_invitation(response.json["reference"], campaign)
    if first == "browser":
        assert client.post(ANSWERS, json=answers, headers=headers).json["linked"]
    appointment, contact = app._crm_upsert_calendly_appointment(data, invitation, webhook_event="invitee.created")
    assert contact["formation"] == "DESP" and contact["desp_type"] == ("VAE" if course == "DESP_VAE" else "INITIAL")
    assert contact["lieu"] == ("" if course == "DESP_VAE" else "Paris")
    assert contact["dates_formation"] == ("Mai 2027" if course == "DESP_VAE" else "Janvier 2027")
    assert contact["cpf"] == "OUI" and str(contact["cpf_montant"]) == "1200.00"
    assert contact["financement_ft"] == "OUI" and contact["appel_whatsapp"] is True
    assert appointment["booking_course"] == campaign and appointment["contact_id"] == contact["id"]
    row, = data["secretariat_demandes"]
    assert row["statut"] == "Appel à finaliser" and not row.get("desk_completed")
    assert row["notes"] == answers["notes"] and row["devis"] == "OUI"
    assert client.post(ANSWERS, json=answers, headers=headers).json["linked"] and not calls
    assert len(data["crm_contacts"]) == 3
    assert client.post("/api/secretariat/demandes", json={**answers, "email": "other@example.test"},
                       headers=headers).status_code == 409
    final = {**answers, "notes": "Appel terminé", "cpf_consulte": "NON", "cpf_montant": "",
             "formation_date_souhaitee": "Côte d’Azur — Février 2027", "rentree_souhaitee": "Juin 2027"}
    contact["identite_creation"] = "OUI"  # correction made by a colleague before final submission
    for status in (201, 200):
        assert client.post("/api/secretariat/demandes", json=final, headers=headers).status_code == status
    app._crm_upsert_calendly_appointment(data, invitation, webhook_event="invitee.created")
    assert client.post(ANSWERS, json=answers, headers=headers).status_code == 200
    assert contact["cpf"] == "NON" and not contact["cpf_montant"] and contact["identite_creation"] == "OUI"
    assert contact["lieu"] == ("" if course == "DESP_VAE" else "Côte d’Azur")
    assert contact["dates_formation"] == ("Juin 2027" if course == "DESP_VAE" else "Février 2027")
    assert row["desk_completed"] and "desk_autosave" not in row and row["notes"] == "Appel terminé"
    assert len(data["secretariat_demandes"]) == len(data["crm_inbound_requests"]) == 1
    assert calls.count("_send_secretariat_information_messages") == calls.count("_ensure_secretariat_quote") == 1
    assert calls.count("creer_piste_salesforce") == (1 if first == "browser" else 0)


def test_draft_is_private_and_never_credits_another_invitee(desk):
    client, data = desk
    answers = {**desk_answers("DESP_VAE"), "phase": "prepare"}
    assert client.post(ANSWERS, json=answers).status_code == 401
    headers = signin(client)
    assert client.post(ANSWERS, json=answers).status_code == 403
    response = client.post(ANSWERS, json=answers, headers=headers)
    invitee = booked_invitation(response.json["reference"])
    invitee["email"] = "other@example.test"
    _, contact = app._crm_upsert_calendly_appointment(data, invitee, webhook_event="invitee.created")
    assert not data["secretariat_demandes"] and not contact["cpf"] and not contact["dates_formation"]


@pytest.mark.parametrize("course,marker", [("DESP_VAE", "desp_vae"), ("DESP_INIT", "desp_initial")])
def test_sms_desk_booking_saves_on_server_and_keeps_answers_private(desk, calendar, course, marker):
    client, data = desk
    calls, start, event = calendar
    event.update(name="RDV dirigeant", scheduling_url=app.SECRETARIAT_FORMATIONS[course]["calendly"])
    headers = signin(client)
    answers = desk_answers(course)
    body = {**booking_payload(start), "formation": course, "nom": "Martin", "prenom": "Lina",
            "email": answers["email"], "telephone": answers["telephone"], "sms": answers["telephone"],
            "call_key": answers["call_key"], "desk_answers": answers}
    url = "/api/secretariat/calendly/reserver"
    assert client.post(url, json={**body, "nom": "Autre"}, headers=headers).status_code == 409
    assert not calls and not data["secretariat_demandes"]
    assert client.post(url, json=body, headers=headers).json["answers_linked"]
    assert client.post(url, json=body, headers=headers).status_code == 200
    booking, = calls
    assert booking["tracking"]["utm_campaign"] == marker and booking["tracking"]["utm_content"].startswith("desk-")
    assert all(v not in str(booking) for v in ("cpf_consulte", "1200", "Projet de formation", answers["call_key"]))
    row, = data["secretariat_demandes"]
    assert row["formation"] == course and row["crm_contact_id"] == data["crm_contacts"][0]["id"]
    assert data["crm_contacts"][0]["cpf"] == "OUI"


def test_shared_agenda_does_not_invent_a_path_and_rescheduling_keeps_vae(desk):
    _, data = desk
    invitee = booked_invitation("", "")
    assert app._crm_calendly_formation(invitee) == ("DESP", "")
    invitee["tracking"] = {"utm_campaign": "desp_vae"}
    _, contact = app._crm_upsert_calendly_appointment(data, invitee)
    assert contact["desp_type"] == "VAE" and contact["prix_vente"] == 3850
    moved = {**invitee, "old_invitee": invitee["uri"], "event": invitee["event"] + "2",
             "uri": invitee["uri"] + "2", "tracking": {}, "rescheduled": True}
    appointment, same = app._crm_upsert_calendly_appointment(data, moved)
    assert same is contact and appointment["booking_course"] == "desp_vae"


def test_booking_persists_without_browser_confirmation_and_never_uses_expired_answers(tmp_path, monkeypatch):
    monkeypatch.setattr(app, "DATA_FILE", str(tmp_path / "fake.json"))
    monkeypatch.setattr(app, "_calendly_signature_is_valid", lambda *_: True)
    client = app.app.test_client()
    headers = signin(client)
    answers = {**desk_answers(), "phase": "prepare"}
    ref = client.post(ANSWERS, json=answers, headers=headers).json["reference"]
    with monkeypatch.context() as context:
        context.setattr(app.booking_answers, "LIFETIME", -1)
        expired = client.post(ANSWERS, json=answers, headers=headers).json["reference"]
    def receive(token):
        return client.post("/api/crm/calendly/webhook", json={
            "event": "invitee.created", "payload": booked_invitation(token, "desp_initial")})
    assert receive(expired).status_code == 200
    assert not app.load_data()["secretariat_demandes"]
    assert receive(ref).status_code == 200
    saved = app.load_data()
    entry, = saved["secretariat_demandes"]
    person = app._crm_contact(saved, entry["crm_contact_id"])
    assert person["lieu"] == "Paris" and person["dates_formation"] == "Janvier 2027"
    assert person["cpf"] == "OUI" and person["financement_ft"] == "OUI"
    assert not entry.get("desk_completed") and not entry.get("devis_id")
