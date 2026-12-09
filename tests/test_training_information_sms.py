import json
import re
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from hashlib import sha256
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest

from booking_sms_helpers import booking_destination, sms_link
from crm_app import legacy_app as app
import training_information_sms as sms
from secretariat_catalogue import SSIAP3_BOOKING_URL


@pytest.fixture
def intake(tmp_path, monkeypatch):
    monkeypatch.setattr(app, "DATA_FILE", str(tmp_path / "data.json"))
    monkeypatch.setitem(app.app.config, "CRM_USE_PUBLIC_CALENDAR", False)
    monkeypatch.setattr(app, "creer_piste_salesforce", Mock())
    monkeypatch.setattr(app, "send_email_html", Mock(return_value=True))
    send = Mock(return_value=True)
    monkeypatch.setattr(app, "send_sms", send)
    return app.app.test_client(), send


@pytest.mark.parametrize("channels", [
    ("desk", "abandoned", "submitted"),
    ("abandoned", "desk", "submitted"),
    ("submitted", "desk", "abandoned"),
])
@pytest.mark.parametrize("desk_course", ["SSIAP3", "chef de service de sécurité incendie"])
def test_only_first_information_channel_sends(intake, channels, desk_course):
    client, send = intake
    fields = {"prenom": "Camille", "nom": "Exemple", "mail": "form@example.invalid",
              "telephone": "+33 6 00 00 00 00", "formation": "SSIAP3",
              "centre": "cote_azur", "souhaite_devis": "OUI"}
    for i, channel in enumerate(channels):
        expected = "sent" if i == 0 else "already_sent"
        if channel == "desk":
            result = client.post("/api/secretariat/demandes", json={
                "type": "formation", "prenom": "Camille", "nom": "Camille Exemple",
                "nom_famille": "Exemple", "email": "desk@example.invalid" if i == 0 else fields["mail"],
                "telephone": "06 00 00 00 00", "formation": desk_course,
                "formation_centre": "cote_azur", "call_key": "1" * 32,
            })
            assert result.status_code == 201
            entry, = app.load_data()["secretariat_demandes"]
            assert entry["sms_summary_status"] == expected
            assert entry["email_summary_status"] == "sent"
            assert result.get_json()["messages"]["sms"] == expected
        elif channel == "abandoned":
            result = client.post("/api/demande-informations-formations/autosave", json={
                "form_id": "test-abandoned", "status": "abandoned", "fields": fields,
            })
            assert result.status_code == 204
            draft, = app.load_data()["formulaires_abandonnes"]
            assert draft["abandoned_sms_status"] == expected
            assert draft["abandoned_sms_sent_at"] and draft["abandoned_mail_sent_at"]
            assert ("abandoned_sms_body" in draft) == (i == 0)
        else:
            result = client.post("/demande-informations-formations", data={**fields, "accord_transmission": "sans_mesure"})
            assert result.status_code == 302
            data = app.load_data()
            entry = next(row for row in data["demandes"] if row.get("source") == "demande_infos_formations")
            assert entry["sms_status"] == expected and entry["mail_html"]
            assert ("sms_body" in entry) == (i == 0)
            events = [event for contact in data["crm_contacts"] for event in contact["activities"]]
            assert any(event["title"] == "SMS automatique envoyé" for event in events) == (i == 0)
        assert send.call_count == 1
    body = send.call_args.args[1]
    if channels[0] == "desk":
        assert body == app.build_training_information_sms_text("SSIAP3")
        assert body.endswith("Clément VAILLANT - Directeur Intégrale Academy")
    else:
        assert body.startswith("Bonjour Camille, c'est Cassandre d'Intégrale Academy.")
        assert "Chef de service de sécurité incendie (SSIAP 3)" in body
        assert booking_destination(client, body).startswith(SSIAP3_BOOKING_URL + "&")


def deliver(path, phone, course, send, history=dict):
    return sms.deliver(path, phone, course, send, history, app._normaliser_telephone_sms)


def test_window_is_measured_from_last_actual_send_and_is_specific_to_phone_and_course(tmp_path, monkeypatch):
    when = [1_800_000_000.0]
    monkeypatch.setattr(sms, "time", SimpleNamespace(time=lambda: when[0]))
    send = Mock(return_value=True)
    path = tmp_path / "data.json"
    first = deliver(path, "0600000000", "SSIAP3", send)
    assert first.status == "sent"
    when[0] += sms.WINDOW_SECONDS - 1
    duplicate = deliver(path, "0033600000000", "SSIAP 3", send)
    assert duplicate.status == "already_sent" and duplicate.timestamp == first.timestamp
    assert deliver(path, "0600000000", "SSIAP", send).status == "sent"
    assert deliver(path, "0600000000", "SSIAP 1", send).status == "already_sent"
    assert deliver(path, "0600000001", "SSIAP3", send).status == "sent"
    when[0] += 1
    assert deliver(path, "0600000000", "SSIAP3", send).status == "sent"
    assert send.call_count == 4


def test_two_simultaneous_requests_only_contact_provider_once(tmp_path):
    send = Mock(return_value=True)
    barrier = Barrier(2)
    def submit(number):
        barrier.wait(timeout=5)
        return deliver(tmp_path / "data.json", number, "SSIAP3", send).status
    with ThreadPoolExecutor(max_workers=2) as pool:
        states = list(pool.map(submit, ["0600000000", "+33 6 00 00 00 00"]))
    assert sorted(states) == ["already_sent", "sent"]
    send.assert_called_once_with()


@pytest.mark.parametrize(("provider_reply", "first", "second", "calls"), [
    (False, "failed", "sent", 2),
    (None, "unconfirmed", "unconfirmed", 1),
    (TimeoutError(), "unconfirmed", "unconfirmed", 1),
])
def test_retry_depends_on_whether_provider_definitely_rejected(tmp_path, provider_reply, first, second, calls):
    send = Mock(side_effect=[provider_reply, True])
    assert deliver(tmp_path / "data.json", "0600000000", "SSIAP3", send).status == first
    assert deliver(tmp_path / "data.json", "0600000000", "SSIAP3", send).status == second
    assert send.call_count == calls


def test_existing_receipts_protect_each_channel_after_deployment(tmp_path):
    now = datetime.now(sms.PARIS)
    local = now.strftime("%d/%m/%Y %H:%M")
    fields = {"telephone": "0600000000", "formation": "SSIAP3"}
    history = {"secretariat_demandes": [{**fields, "formation": "APS", "sms_summary_sent_at": now.isoformat()}],
               "formulaires_abandonnes": [{"fields": {**fields, "formation": "SSIAP"}, "abandoned_sms_sent_at": local}],
               "demandes": [{"details": json.dumps(fields), "sms_sent_at": local}]}
    send = Mock(return_value=True)
    for course in ("SSIAP3", "APS", "SSIAP1"):
        assert deliver(tmp_path / "data.json", "+33600000000", course, send, lambda: history).status == "already_sent"
    send.assert_not_called()


def test_abandoned_form_with_uncertain_delivery_is_not_retried_on_next_visit(intake, monkeypatch):
    client, send = intake
    send.return_value = None
    fields = {"prenom": "Camille", "nom": "Exemple", "mail": "form@example.invalid",
              "telephone": "0600000000", "formation": "SSIAP3"}
    payload = {"form_id": "test-abandoned", "status": "abandoned", "fields": fields}
    assert client.post("/api/demande-informations-formations/autosave", json=payload).status_code == 204
    draft, = app.load_data()["formulaires_abandonnes"]
    assert draft["abandoned_sms_status"] == "unconfirmed" and not draft.get("abandoned_sms_sent_at")
    assert not app._formulaire_abandonne_doit_declencher_relance(draft)
    monkeypatch.setattr(app, "_deliver_training_information_sms", Mock(side_effect=AssertionError("Retried")))
    assert client.post("/api/demande-informations-formations/autosave", json=payload).status_code == 204
    app._deliver_training_information_sms.assert_not_called()
    send.assert_called_once()


@pytest.mark.parametrize(("explicit_cleanup", "legacy_course"), [(True, "SSIAP3"), (False, "SSIAP3"), (True, "")])
def test_first_submission_after_upgrade_keeps_receipt_of_removed_draft(intake, explicit_cleanup, legacy_course):
    client, send = intake
    fields = {"prenom": "Camille", "nom": "Exemple", "mail": "form@example.invalid",
              "telephone": "0600000000", "formation": "SSIAP3", "centre": "cote_azur", "souhaite_devis": "OUI"}
    data = app.load_data()
    data["formulaires_abandonnes"] = [{"form_id": "old-draft", "fields": {**fields, "formation": legacy_course},
                                      "abandoned_sms_sent_at": datetime.now(sms.PARIS).strftime("%d/%m/%Y %H:%M")}]
    app.save_data(data)
    if explicit_cleanup:
        assert client.post("/api/demande-informations-formations/autosave", json={
            "form_id": "old-draft", "status": "submitted", "fields": fields}).status_code == 204
    assert client.post("/demande-informations-formations", data={**fields, "accord_transmission": "sans_mesure"}).status_code == 302
    data = app.load_data()
    assert not data["formulaires_abandonnes"]
    assert any(row.get("sms_status") == "already_sent" for row in data["demandes"])
    send.assert_not_called()


def test_abandonment_before_course_selection_waits_for_the_course(intake):
    client, send = intake
    fields = {"prenom": "Camille", "nom": "Exemple", "mail": "form@example.invalid", "telephone": "0600000000"}
    assert client.post("/api/demande-informations-formations/autosave", json={
        "form_id": "initial", "fields": fields, "status": "abandoned"}).status_code == 204
    draft, = app.load_data()["formulaires_abandonnes"]
    assert draft["abandoned_sms_status"] == "waiting_for_course"
    send.assert_not_called()
    assert client.post("/demande-informations-formations", data={
        **fields, "formation": "SSIAP3", "centre": "cote_azur", "souhaite_devis": "OUI",
        "draft_form_id": "initial", "accord_transmission": "sans_mesure",
    }).status_code == 302
    send.assert_called_once()
    assert "SSIAP 3" in send.call_args.args[1]


@pytest.mark.parametrize(("state", "expected"), [("sent", "already_sent"), ("unconfirmed", "unconfirmed")])
def test_v1_receipt_for_full_ssiap3_label_survives_draft_cleanup(tmp_path, state, expected):
    path = tmp_path / "data.json"
    phone = "33600000000"
    label = "Chef de service de sécurité incendie"
    now = datetime.now(sms.PARIS)
    old_key = sha256(f"{phone}:{label.upper()}".encode()).hexdigest()
    with sqlite3.connect(str(path) + ".formation-sms.sqlite3") as db:
        db.execute("CREATE TABLE receipt (key TEXT PRIMARY KEY, state TEXT NOT NULL, stamp REAL NOT NULL)")
        db.execute("PRAGMA user_version = 1")
        db.execute("INSERT INTO receipt VALUES (?, ?, ?)", (old_key, state, now.timestamp()))
    draft = {"fields": {"telephone": phone, "formation": label}, "abandoned_sms_status": state}
    if state == "sent":
        draft["abandoned_sms_sent_at"] = now.strftime("%d/%m/%Y %H:%M")
    sms.preserve_history_before_cleanup(path, {"formulaires_abandonnes": [draft]}, app._normaliser_telephone_sms)
    send = Mock()
    receipt = deliver(path, "0600000000", "SSIAP3", send)
    assert receipt.status == expected and receipt.timestamp == now.timestamp()
    send.assert_not_called()


@pytest.mark.parametrize("course,label,agenda,campaign", [
    ("APS", "Agent de prévention et de sécurité (APS)", "aps", ""),
    ("A3P", "Agent de protection physique des personnes (A3P)", "apr", ""),
    ("DESP_INIT", "Dirigeant d'entreprise de sécurité privée (DESP - initial)", "dirigeant", ""),
    ("DESP_VAE", "Dirigeant d'entreprise de sécurité privée (DESP - VAE)", "dirigeant", ""),
    ("VTC", "Chauffeur de transport avec chauffeur (VTC)", "chauffeurvtc", ""),
    ("SSIAP", "Agent de sécurité incendie (SSIAP 1)", "ssiap1", ""),
    ("SSIAP2", "Chef d'équipe de sécurité incendie (SSIAP 2)", "ssiap1", "ssiap2"),
    ("SSIAP3", "Chef de service de sécurité incendie (SSIAP 3)", "ssiap1", "ssiap3"),
])
def test_each_public_form_sends_the_approved_sms_and_prefills_its_agenda(intake, course, label, agenda, campaign):
    client, send = intake
    app._crm_register_training_booking_sms_once()
    fields = {"prenom": "JULIE", "nom": "Dumont", "formation": course, "centre": "cote_azur",
              "telephone": "06 00 00 00 00", "mail": "julie+test@example.invalid", "souhaite_devis": "OUI"}
    assert client.post("/demande-informations-formations", data={**fields, "accord_transmission": "sans_mesure"}).status_code == 302
    (phone, body), = [call.args for call in send.call_args_list]
    assert phone == fields["telephone"]
    link = sms_link(body)
    assert body == (
        f"Bonjour Julie, c'est Cassandre d'Intégrale Academy. J'ai bien eu votre demande concernant la formation {label}. "
        f"On prend 15 minutes pour en parler de vive voix ? Choisissez un créneau de 15 min juste ici : {link}\n\n"
        "Je vous appelle à l'heure choisie. Bonne journée !"
    )
    assert not app._sms_requires_unicode(body)
    septets = len(body) + sum(char in app._GSM_7_EXTENSION_CHARACTERS for char in body)
    assert 2 * 153 < septets <= 3 * 153
    assert re.fullmatch(r"/r/" + app.SMS_BOOKING_PREFIX[course] + r"[A-Za-z0-9_-]{16}", urlsplit(link).path)
    data = app.load_data()
    entry = next(row for row in data["demandes"] if row.get("source") == "demande_infos_formations")
    assert entry["sms_body"] == body and entry["sms_status"] == "sent"
    assert body in [event["detail"] for contact in data["crm_contacts"] for event in contact["activities"] if event["kind"] == "sms"]
    target = urlsplit(booking_destination(client, body))
    assert (target.scheme, target.netloc, target.path) == ("https", "calendly.com", "/integraleacademy/" + agenda)
    expected = {"first_name": ["Julie"], "last_name": ["Dumont"], "email": [fields["mail"]], "a2": ["+33600000000"]}
    if campaign:
        expected["utm_campaign"] = [campaign]
    assert parse_qs(target.query) == expected
    assert client.get(urlsplit(link).path + ".").location == target.geturl()
    assert send.call_count == 1


def test_unavailable_expired_or_mismatched_prefill_opens_only_the_chosen_agenda(intake, monkeypatch):
    client, send = intake
    clock = [1_800_000_000]
    monkeypatch.setattr(sms, "time", SimpleNamespace(time=lambda: clock[0]))
    token = sms.store_booking_prefill(app.DATA_FILE, "APS", "first_name=Julie")
    # Simulate the full-length token and storage schema used in already-sent SMS.
    legacy = "D" * 22
    with sqlite3.connect(app.DATA_FILE + ".formation-sms.sqlite3") as db:
        db.execute("INSERT INTO booking_prefill VALUES (?, ?, ?, ?)",
                   (sha256(legacy.encode()).hexdigest(), "APS", "first_name=Avant", clock[0] + 30 * 86400))
    base = "https://calendly.com/integraleacademy/"
    assert client.get("/rdv/aps/" + legacy).location == base + "aps?first_name=Avant"
    assert client.get("/r/a" + token).location == base + "aps?first_name=Julie"
    assert client.get("/r/p" + token).location == base + "apr"
    assert client.get("/rdv/a3p/" + token).location == base + "apr"
    assert client.get("/rdv/aps/invalid").location == base + "aps"
    assert client.get("/rdv/nonexistent/" + token).status_code == 404
    clock[0] += 30 * 86400
    assert client.get("/r/a" + token).location == base + "aps"
    monkeypatch.setattr(sms, "store_booking_prefill", Mock(side_effect=sqlite3.OperationalError))
    _, body = app._training_booking_sms_message({"formation": "SSIAP2", "telephone": "0600000000"}, {}, for_delivery=True)
    assert body.startswith("Bonjour, c'est Cassandre")
    assert booking_destination(client, body) == base + "ssiap1?utm_campaign=ssiap2"
    send.assert_not_called()


def test_shared_model_migration_preserves_history_and_respects_later_edits(intake):
    client, send = intake
    data = app.load_data()
    data["crm_sms_templates"] = [{"id": "existing-rdv", "nom": "SMS RDV", "type": "sms",
                                 "contenu": "Version précédente", "usage_count": 12}]
    app.save_data(data)
    app._crm_register_training_booking_sms_once()
    data = app.load_data()
    model, = data["crm_sms_templates"]
    assert model["id"] == data["crm_training_booking_sms_template_id"] == "existing-rdv"
    assert model["contenu"] == app.TRAINING_BOOKING_SMS and model["usage_count"] == 12
    assert [v["contenu"] for v in model["versions"]] == ["Version précédente"]
    with client.session_transaction() as session:
        session["user_email"] = next(iter(app.USERS))
    assert client.patch("/api/crm/templates/existing-rdv", json={
        "nom": "Invitation Cassandre", "contenu": "Bonjour {{ prenom }}, voici mon agenda {{ lien_rdv_calendly }}",
    }).status_code == 200
    app._crm_register_training_booking_sms_once()
    model, = app.load_data()["crm_sms_templates"]
    assert model["nom"] == "Invitation Cassandre" and len(model["versions"]) == 2
    send.assert_not_called()
    fields = {"formation": "APS", "prenom": "Julie", "telephone": "0600000000"}
    assert app.envoyer_sms_demande_infos_formation({}, fields)
    assert send.call_args.args[1].startswith("Bonjour Julie, voici mon agenda https://")


def test_saved_booking_invitation_preserves_name_and_uses_sms_course_punctuation(intake):
    _, send = intake
    data = app.load_data()
    model = {"id": "rdv", "nom": "SMS RDV", "type": "sms",
             "contenu": "Bonjour {{ prenom }}, {{ formation }} : {{ lien_rdv_calendly }}"}
    data["crm_sms_templates"] = [model]
    data["crm_training_booking_sms_template_id"] = model["id"]
    app.save_data(data)

    app._crm_register_training_booking_sms_once()
    saved = app._load_data_snapshot()
    assert app._training_booking_sms_template(saved) == model
    recipient = {"prenom": "François", "formation": "DESP_VAE"}
    _, body = app._training_booking_sms_message(recipient, saved)
    assert "Bonjour François, Dirigeant d'entreprise de sécurité privée (DESP - VAE)" in body
    assert app._sms_requires_unicode(body)
    assert "d’entreprise" in app._crm_resolve_message_variables("{{ formation }}", recipient, data_store=saved)
    send.assert_not_called()
