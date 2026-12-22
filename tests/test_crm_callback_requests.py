from pathlib import Path

import app as application


ROOT = Path(__file__).parents[1]


def authenticated_client(tmp_path, monkeypatch):
    monkeypatch.setattr(application, "DATA_FILE", str(tmp_path / "data.json"))
    application.app.config.update(TESTING=True, SESSION_COOKIE_SECURE=False)
    test_client = application.app.test_client()
    with test_client.session_transaction() as session:
        session["user_email"] = "clement@integraleacademy.com"
    return test_client


def test_callback_workspace_only_lists_other_requests(tmp_path, monkeypatch):
    client = authenticated_client(tmp_path, monkeypatch)
    contact = client.post("/api/crm/contacts", json={
        "prenom": "Camille", "nom": "Martin",
        "mail": "camille@example.com", "telephone": "0601020304",
    }).get_json()
    data = application.load_data()
    data["secretariat_demandes"] = [
        {
            "id": "callback-linked", "type": "autre", "nom": "Camille Martin",
            "email": "camille@example.com", "telephone": "0601020304",
            "notes": "Question sur son dossier", "rdv": "Demain matin",
            "crm_contact_id": contact["id"], "created_at": "2026-08-24T14:00:00+02:00",
        },
        {
            "id": "callback-unlinked", "type": "autre", "nom": "Nadia Durand",
            "email": "nadia@example.com", "telephone": "0611223344",
            "notes": "Duplicata de facture", "rdv": "Non souhaité",
            "created_at": "2026-08-24T15:00:00+02:00",
        },
        {
            "id": "training-request", "type": "formation", "nom": "Lina Test",
            "email": "lina@example.com", "created_at": "2026-08-24T16:00:00+02:00",
        },
    ]
    application.save_data(data)

    page = client.get("/crm/demandes-rappel")
    bootstrap = client.get("/api/crm/bootstrap?section=demandes-rappel")

    assert page.status_code == 200
    assert b'data-nav="demandes-rappel"' in page.data
    assert "Demande de rappel - Intégrale CRM".encode() in page.data
    assert bootstrap.status_code == 200
    bootstrap_payload = bootstrap.get_json()
    rows = bootstrap_payload["callback_requests"]
    assert bootstrap_payload["callback_pending_count"] == 2
    assert [row["id"] for row in rows] == ["callback-unlinked", "callback-linked"]
    assert rows[0]["crm_contact_id"] == ""
    assert rows[1]["crm_contact_id"] == contact["id"]
    assert rows[1]["crm_contact_name"] == "Camille MARTIN"
    assert rows[0]["status"] == "pending"
    assert rows[1]["status"] == "pending"

    detail = client.get(f"/api/crm/contacts/{contact['id']}").get_json()
    callback_activity = next(
        activity for activity in detail["activities"]
        if activity.get("callback_request_id") == "callback-linked"
    )
    assert callback_activity["kind"] == "demande_rappel"
    assert callback_activity["title"] == "Demande de rappel reçue"
    assert callback_activity["callback_status"] == "pending"
    assert "Demande : Question sur son dossier" in callback_activity["detail"]
    assert "Rendez-vous : Demain matin" in callback_activity["detail"]


def test_callback_pending_count_is_available_on_every_crm_page(
        tmp_path, monkeypatch):
    client = authenticated_client(tmp_path, monkeypatch)
    data = application.load_data()
    data["secretariat_demandes"] = [
        {"id": "pending", "type": "autre", "callback_status": "pending"},
        {"id": "processed", "type": "autre", "callback_status": "processed"},
        {"id": "training", "type": "formation"},
    ]
    application.save_data(data)

    response = client.get("/api/crm/bootstrap?section=accueil")

    assert response.status_code == 200
    payload = response.get_json()
    assert payload["callback_requests"] == []
    assert payload["callback_pending_count"] == 1


def test_callback_workspace_replaces_calendly_placeholder_with_cached_date(
        tmp_path, monkeypatch):
    client = authenticated_client(tmp_path, monkeypatch)
    contact = client.post("/api/crm/contacts", json={
        "prenom": "Mohamed", "nom": "Ajej Bhiri",
        "mail": "sassou3000@outlook.fr", "telephone": "0646490258",
    }).get_json()
    data = application.load_data()
    data["secretariat_demandes"] = [{
        "id": "callback-calendly", "type": "autre",
        "nom": "Mohamed Ajej Bhiri", "email": "sassou3000@outlook.fr",
        "telephone": "0646490258", "notes": "Question sur son dossier APS.",
        "rdv": "Non souhaité", "crm_contact_id": contact["id"],
        "created_at": "2026-08-25T09:13:00+02:00",
    }]
    data["crm_calendly_appointments"] = [{
        "id": "appointment-mohamed", "contact_id": contact["id"],
        "status": "active", "start_time": "2099-08-31T08:00:00Z",
        "name": "RDV téléphonique formation agent de sécurité privée",
        "location": {"kind": "custom"},
    }]
    application.save_data(data)

    response = client.get("/api/crm/bootstrap?section=demandes-rappel")

    assert response.status_code == 200
    row = response.get_json()["callback_requests"][0]
    assert row["rdv"] == "31/08/2099 à 09:00"
    assert row["rdv_status"] == "scheduled"
    assert row["rdv_mode"] == "Appel téléphonique"
    assert row["rdv_name"] == (
        "RDV téléphonique formation agent de sécurité privée"
    )
    stored = application.load_data()
    request = stored["secretariat_demandes"][0]
    assert request["rdv"] == "31/08/2099 à 09:00"
    assert request["rdv_status"] == "scheduled"
    assert request["rdv_date"] == "31/08/2099"
    assert request["rdv_time"] == "09:00"
    receipt = next(
        activity for activity in stored["crm_contacts"][0]["activities"]
        if activity.get("callback_request_id") == "callback-calendly"
    )
    assert "Rendez-vous : 31/08/2099 à 09:00" in receipt["detail"]


def test_callback_workspace_live_refresh_shows_appointment_taken_later(
        tmp_path, monkeypatch):
    client = authenticated_client(tmp_path, monkeypatch)
    contact = client.post("/api/crm/contacts", json={
        "prenom": "Nadia", "nom": "Durand",
        "mail": "nadia@example.com", "telephone": "0611223344",
    }).get_json()
    data = application.load_data()
    data["secretariat_demandes"] = [{
        "id": "callback-later-booking", "type": "autre",
        "nom": "Nadia Durand", "email": "nadia@example.com",
        "telephone": "0611223344", "notes": "Souhaite être rappelée.",
        "rdv": "Calendly proposé", "crm_contact_id": contact["id"],
        "created_at": "2026-09-17T08:00:00+02:00",
    }]
    application.save_data(data)

    before_booking = client.get(
        "/api/crm/contacts/updates?section=demandes-rappel"
    ).get_json()["callback_requests"][0]
    assert before_booking["rdv"] == "Calendly proposé"
    assert before_booking["rdv_status"] == ""

    data = application.load_data()
    data["crm_calendly_appointments"] = [{
        "id": "appointment-later", "contact_id": contact["id"],
        "status": "active", "start_time": "2099-09-20T12:30:00Z",
        "name": "Rendez-vous téléphonique APS",
        "host_name": "Cassandre MENARD",
        "location": {"kind": "phone_call"},
    }]
    application.save_data(data)

    after_booking = client.get(
        "/api/crm/contacts/updates?section=demandes-rappel"
    ).get_json()["callback_requests"][0]
    assert after_booking["rdv"] == "20/09/2099 à 13:30"
    assert after_booking["rdv_status"] == "scheduled"
    assert after_booking["rdv_host_name"] == "Cassandre MENARD"

    data = application.load_data()
    data["crm_calendly_appointments"][0]["start_time"] = (
        "2099-09-21T13:00:00Z"
    )
    application.save_data(data)

    after_reschedule = client.get(
        "/api/crm/contacts/updates?section=demandes-rappel"
    ).get_json()["callback_requests"][0]
    assert after_reschedule["rdv"] == "21/09/2099 à 14:00"
    assert application.load_data()["secretariat_demandes"][0]["rdv"] == (
        "21/09/2099 à 14:00"
    )


def test_callback_request_internal_comment_is_shared_and_concurrency_safe(
        tmp_path, monkeypatch):
    client = authenticated_client(tmp_path, monkeypatch)
    data = application.load_data()
    data["secretariat_demandes"] = [{
        "id": "callback-comment", "type": "autre",
        "nom": "Lina Martin", "telephone": "0600000000",
        "callback_status": "pending",
        "callback_status_updated_at": "2026-09-17T08:00:00+02:00",
        "created_at": "2026-09-17T08:00:00+02:00",
    }]
    application.save_data(data)
    stale_snapshot = application.load_data()

    response = client.patch(
        "/api/crm/callback-requests/callback-comment",
        json={"comment": "Ne pas rappeler avant 14 h : dossier vu avec Cassandre."},
    )

    assert response.status_code == 200
    row = response.get_json()["request"]
    assert row["status"] == "pending"
    assert row["comment"] == (
        "Ne pas rappeler avant 14 h : dossier vu avec Cassandre."
    )
    assert row["comment_updated_at"]
    assert row["comment_updated_by"]
    stored = application.load_data()["secretariat_demandes"][0]
    assert stored["callback_comment"] == row["comment"]

    stale_snapshot["secretariat_demandes"][0]["notes"] = (
        "Modification concurrente à conserver"
    )
    application.save_data(stale_snapshot)
    stored = application.load_data()["secretariat_demandes"][0]
    assert stored["notes"] == "Modification concurrente à conserver"
    assert stored["callback_comment"] == row["comment"]

    cleared = client.patch(
        "/api/crm/callback-requests/callback-comment",
        json={"comment": ""},
    )
    assert cleared.status_code == 200
    assert cleared.get_json()["request"]["comment"] == ""
    assert application.load_data()["secretariat_demandes"][0][
        "callback_comment"
    ] == ""

    empty = client.patch(
        "/api/crm/callback-requests/callback-comment", json={},
    )
    too_long = client.patch(
        "/api/crm/callback-requests/callback-comment",
        json={"comment": "x" * 2001},
    )
    assert empty.status_code == 400
    assert too_long.status_code == 400


def test_assign_then_transfer_an_open_callback_without_losing_work(tmp_path, monkeypatch):
    client = authenticated_client(tmp_path, monkeypatch)
    contact = client.post("/api/crm/contacts", json={
        "prenom": "Camille", "nom": "Exemple", "telephone": "0600000000",
    }).json
    data = application.load_data()
    data["secretariat_demandes"] = [{
        "id": "transfer", "type": "autre", "nom": "Camille Exemple", "crm_contact_id": contact["id"],
        "callback_comment": "Après 14 h", "created_at": "2026-09-10T09:00:00+02:00",
    }]
    application.save_data(data)
    path = "/api/crm/callback-requests/transfer"
    headers = {"X-CSRF-Token": client.get("/api/secretariat/session").json["csrf"]}
    original = client.get("/api/crm/callback-requests").json["callback_requests"][0]
    payload = {"recipient": "Cassandre MENARD", "revision": original["revision"]}
    assert client.patch(path, json=payload).status_code == 403
    assert client.patch(path, json={**payload, "recipient": "Inconnu"}, headers=headers).status_code == 400
    assert client.patch(path, json={"recipient": payload["recipient"]}, headers=headers).status_code == 409
    assigned = client.patch(path, json=payload, headers=headers).json["request"]
    assert assigned["status"] == "pending" and assigned["recipient"] == "Cassandre MENARD"
    assert not assigned["claimed_by"] and assigned["revision"] != original["revision"]
    claimed = client.patch(path, json={**payload, "revision": assigned["revision"], "claim": True},
                           headers=headers).json["request"]
    assert claimed["status"] == "in_progress" and claimed["claimed_by"] == "Cassandre MENARD"
    attempted = client.patch(path, json={
        "status": "in_progress", "outcome": "no_answer", "revision": claimed["revision"],
    }).json["request"]
    stale = application.load_data()
    transfer = {"recipient": "Aurélie CHAUSSEZ", "revision": attempted["revision"]}
    result = client.patch(path, json=transfer, headers=headers).json
    row = result["request"]
    assert row["recipient"] == row["claimed_by"] == application.AURELIE_NAME
    assert row["claimed_at"] == row["revision"] != attempted["revision"]
    assert row["status"] == "in_progress" and row["outcome"] == "no_answer"
    assert row["comment"] == "Après 14 h" and result["callback_pending_count"] == 1
    assert row["events"][:-1] == attempted["events"]
    assert row["events"][-1]["by"] == "Clément VAILLANT"
    assert application.AURELIE_NAME in row["events"][-1]["label"]
    assert client.patch(path, json=transfer, headers=headers).status_code == 409
    stale["secretariat_demandes"][0]["notes"] = "Précision ajoutée en parallèle"
    application.save_data(stale)
    saved = application.load_data()
    entry = saved["secretariat_demandes"][0]
    assert entry["callback_recipient"] == entry["callback_claimed_by"] == application.AURELIE_NAME
    assert entry["notes"] == "Précision ajoutée en parallèle"
    activity = saved["crm_contacts"][0]["activities"][0]
    assert activity["callback_event"] == "assigned" and activity["author"] == "Clément VAILLANT"
    assert "Cassandre MENARD" in activity["detail"] and application.AURELIE_NAME in activity["detail"]
    closed = client.patch(path, json={"status": "processed", "revision": row["revision"]}).json["request"]
    assert client.patch(path, headers=headers, json={**payload, "revision": closed["revision"]}).status_code == 409


def test_assign_prospect_callback_even_if_intake_clock_is_ahead(tmp_path, monkeypatch):
    client = authenticated_client(tmp_path, monkeypatch)
    headers = {"X-CSRF-Token": client.get("/api/secretariat/session").json["csrf"]}
    revision = "2026-10-12T10:00:00+02:00"
    monkeypatch.setattr(application, "_crm_callback_status_timestamp", lambda: "2026-10-12T09:59:00+02:00")
    data = application.load_data()
    data["secretariat_demandes"] = [{
        "id": "prospect", "type": "formation", "callback_requested": True, "created_at": revision,
        "callback_status_updated_at": revision, "formation": "APS", "statut": "Devis transmis",
    }]
    application.save_data(data)
    response = client.patch("/api/crm/callback-requests/prospect", headers=headers, json={
        "recipient": "Elsa DUQUESNE", "revision": revision, "claim": True,
    })
    row = response.json["request"]
    assert row["claimed_by"] == row["recipient"] == "Elsa DUQUESNE" and row["revision"] != revision
    saved = application.load_data()["secretariat_demandes"][0]
    assert saved["callback_recipient"] == row["recipient"] and saved["statut"] == "Devis transmis"
    assert saved["callback_status"] == "in_progress" and saved["callback_requested"]


def test_transfer_updates_waiting_alert_and_keeps_email_manual(tmp_path, monkeypatch):
    client = authenticated_client(tmp_path, monkeypatch)
    headers = {"X-CSRF-Token": client.get("/api/secretariat/session").json["csrf"]}
    mail = application.crm_callback_notifications
    data = application.load_data()
    entry = {"id": "waiting", "type": "autre", "nom": "Exemple", "callback_recipient": "Clément VAILLANT",
             "waiting_recipient_email": "clement@integraleacademy.com", "waiting_read": True,
             "created_at": "2026-09-10T09:00:00+02:00", "callback_status_updated_at": "2026-09-10T09:00:00+02:00"}
    mail.enqueue(entry)
    data["secretariat_demandes"] = [entry]
    application.save_data(data)
    path = "/api/crm/callback-requests/waiting"
    response = client.patch(path, headers=headers, json={
        "recipient": "Cassandre MENARD", "revision": entry["callback_status_updated_at"],
    })
    assert response.json["request"]["team_notification"]["status"] == "available"
    saved = application.load_data()["secretariat_demandes"][0]
    assert saved["waiting_recipient_email"] == "cassandre@integraleacademy.com" and not saved["waiting_read"]
    sent = []
    monkeypatch.setattr(application, "send_email_html", lambda address, *_: sent.append(address) or True)
    with application.app.app_context():
        mail.dispatch_pending(application)
        assert sent == []
        assert client.post(path + "/team-notification", headers=headers).status_code == 200
        mail.dispatch_pending(application)
        mail.dispatch_pending(application)
    assert sent == ["cassandre@integraleacademy.com"]


def test_callback_request_can_be_processed_and_reopened(tmp_path, monkeypatch):
    client = authenticated_client(tmp_path, monkeypatch)
    contact = client.post("/api/crm/contacts", json={
        "prenom": "Camille", "nom": "Martin",
        "mail": "camille@example.com", "telephone": "0601020304",
    }).get_json()
    data = application.load_data()
    data["secretariat_demandes"] = [{
        "id": "callback-status", "type": "autre", "nom": "Camille Martin",
        "email": "camille@example.com", "telephone": "0601020304",
        "notes": "Souhaite connaître l'état de son dossier.",
        "rdv": "Non souhaité", "crm_contact_id": contact["id"],
        "created_at": "2026-08-24T16:48:00+02:00", "statut": "Traité",
    }]
    application.save_data(data)
    client.get("/api/crm/bootstrap?section=demandes-rappel")
    stale_pending_snapshot = application.load_data()

    processed_response = client.patch(
        "/api/crm/callback-requests/callback-status",
        json={"status": "processed"},
    )

    assert processed_response.status_code == 200
    processed_payload = processed_response.get_json()
    processed = processed_payload["request"]
    assert processed["status"] == "processed"
    assert processed["processed_at"]
    assert processed["processed_by"]
    assert processed_payload["callback_pending_count"] == 0
    assert processed_payload["contact"]["id"] == contact["id"]
    assert any(
        activity.get("title") == "Demande de rappel traitée"
        for activity in processed_payload["contact"]["activities"]
    )
    stored = application.load_data()
    assert len(stored["crm_contacts"]) == 1
    assert stored["secretariat_demandes"][0]["statut"] == "Traité"
    assert any(
        activity.get("title") == "Demande de rappel traitée"
        and activity.get("callback_request_id") == "callback-status"
        for activity in stored["crm_contacts"][0]["activities"]
    )

    # Une autre sauvegarde partie avant le clic ne doit pas rétablir l'ancien
    # statut ni supprimer la trace du traitement dans le journal.
    stale_pending_snapshot["crm_contacts"][0]["commentaires"] = (
        "Modification concurrente à conserver"
    )
    application.save_data(stale_pending_snapshot)
    stored = application.load_data()
    assert stored["secretariat_demandes"][0]["callback_status"] == "processed"
    assert stored["crm_contacts"][0]["commentaires"] == (
        "Modification concurrente à conserver"
    )
    assert any(
        activity.get("title") == "Demande de rappel traitée"
        for activity in stored["crm_contacts"][0]["activities"]
    )
    refreshed_contact = client.get(
        f"/api/crm/contacts/{contact['id']}"
    ).get_json()
    receipt = next(
        activity for activity in refreshed_contact["activities"]
        if activity.get("callback_event") == "received"
        and activity.get("callback_request_id") == "callback-status"
    )
    assert receipt["callback_status"] == "processed"
    stale_processed_snapshot = application.load_data()

    reopened_response = client.patch(
        "/api/crm/callback-requests/callback-status",
        json={"status": "pending"},
    )

    assert reopened_response.status_code == 200
    reopened_payload = reopened_response.get_json()
    reopened = reopened_payload["request"]
    assert reopened["status"] == "pending"
    assert reopened["processed_at"] == ""
    assert reopened_payload["callback_pending_count"] == 1
    assert reopened_payload["contact"]["id"] == contact["id"]
    assert any(
        activity.get("title") == "Demande de rappel rouverte"
        for activity in reopened_payload["contact"]["activities"]
    )
    stored = application.load_data()
    assert len(stored["crm_contacts"]) == 1
    assert stored["secretariat_demandes"][0]["statut"] == "À traiter"
    assert any(
        activity.get("title") == "Demande de rappel rouverte"
        and activity.get("callback_request_id") == "callback-status"
        for activity in stored["crm_contacts"][0]["activities"]
    )

    # La même protection s'applique dans l'autre sens après « Rouvrir ».
    application.save_data(stale_processed_snapshot)
    stored = application.load_data()
    assert stored["secretariat_demandes"][0]["callback_status"] == "pending"
    assert any(
        activity.get("title") == "Demande de rappel rouverte"
        for activity in stored["crm_contacts"][0]["activities"]
    )
    receipt = next(
        activity for activity in stored["crm_contacts"][0]["activities"]
        if activity.get("callback_event") == "received"
        and activity.get("callback_request_id") == "callback-status"
    )
    assert receipt["title"] == "Demande de rappel reçue"
    assert receipt["callback_status"] == "pending"


def test_callback_request_can_create_and_link_one_prospect(tmp_path, monkeypatch):
    client = authenticated_client(tmp_path, monkeypatch)
    data = application.load_data()
    data["secretariat_demandes"] = [{
        "id": "callback-convert", "type": "autre",
        "prenom": "cassandre", "nom": "menard",
        "email": "cassandre@example.com", "telephone": "0611223344",
        "notes": "Souhaite des informations sur une formation.",
        "rdv": "Non souhaité", "callback_status": "pending",
        "created_at": "2026-09-04T09:15:00+02:00",
    }]
    application.save_data(data)

    created = client.post(
        "/api/crm/callback-requests/callback-convert/convert",
        json={},
    )

    assert created.status_code == 201
    payload = created.get_json()
    assert payload["created"] is True
    assert payload["request"]["crm_contact_id"] == payload["contact"]["id"]
    assert payload["request"]["status"] == "pending"
    assert payload["contact"]["prenom"] == "Cassandre"
    assert payload["contact"]["nom"] == "MENARD"
    assert payload["contact"]["mail"] == "cassandre@example.com"
    assert payload["contact"]["telephone"] == "0611223344"

    stored = application.load_data()
    assert len(stored["crm_contacts"]) == 1
    request = stored["secretariat_demandes"][0]
    assert request["crm_contact_id"] == payload["contact"]["id"]
    assert request["callback_status"] == "pending"
    contact = stored["crm_contacts"][0]
    receipt = next(
        activity for activity in contact["activities"]
        if activity.get("callback_request_id") == "callback-convert"
        and activity.get("callback_event") == "received"
    )
    assert receipt["detail"] == (
        "Demande : Souhaite des informations sur une formation.\n"
        "Rendez-vous : Non souhaité"
    )
    assert any(
        publication.get("source_secretariat_id") == "callback-convert"
        and publication.get("texte") == (
            "Souhaite des informations sur une formation."
        )
        for publication in contact["publications"]
    )

    repeated = client.post(
        "/api/crm/callback-requests/callback-convert/convert",
        json={},
    )

    assert repeated.status_code == 200
    assert repeated.get_json()["created"] is False
    stored = application.load_data()
    assert len(stored["crm_contacts"]) == 1
    assert sum(
        activity.get("callback_request_id") == "callback-convert"
        and activity.get("callback_event") == "received"
        for activity in stored["crm_contacts"][0]["activities"]
    ) == 1


def test_callback_conversion_reuses_linked_contact_and_reports_missing_request(
        tmp_path, monkeypatch):
    client = authenticated_client(tmp_path, monkeypatch)
    contact = client.post("/api/crm/contacts", json={
        "prenom": "Nadia", "nom": "Durand",
        "mail": "nadia@example.com", "telephone": "0601020304",
    }).get_json()
    data = application.load_data()
    data["secretariat_demandes"] = [{
        "id": "callback-linked-convert", "type": "autre",
        "nom": "Nadia Durand", "email": "nadia@example.com",
        "telephone": "0601020304", "notes": "Demande existante",
        "crm_contact_id": contact["id"], "callback_status": "processed",
    }]
    application.save_data(data)

    linked = client.post(
        "/api/crm/callback-requests/callback-linked-convert/convert",
        json={},
    )
    missing = client.post(
        "/api/crm/callback-requests/unknown/convert",
        json={},
    )

    assert linked.status_code == 200
    assert linked.get_json()["created"] is False
    assert linked.get_json()["contact"]["id"] == contact["id"]
    assert linked.get_json()["request"]["status"] == "processed"
    assert missing.status_code == 404
    assert missing.get_json()["error"] == "Demande de rappel introuvable."
    assert len(application.load_data()["crm_contacts"]) == 1


def test_callback_workspace_repairs_legacy_call_activity_without_duplicate(
        tmp_path, monkeypatch):
    client = authenticated_client(tmp_path, monkeypatch)
    contact = client.post("/api/crm/contacts", json={
        "prenom": "Clément", "nom": "Vaillant",
        "mail": "clement@example.com", "telephone": "066525271",
    }).get_json()
    data = application.load_data()
    stored_contact = next(
        item for item in data["crm_contacts"] if item["id"] == contact["id"]
    )
    stored_contact["activities"] = [{
        "id": "legacy-call", "kind": "appel",
        "title": "Demande de rappel reçue",
        "detail": "Détail de la demande existante\nRendez-vous : Non souhaité",
        "date": "2026-08-24T16:48:00+02:00", "author": "Secrétariat",
    }]
    data["secretariat_demandes"] = [{
        "id": "legacy-callback", "type": "autre", "nom": "Clément Vaillant",
        "email": "clement@example.com", "telephone": "066525271",
        "notes": "Détail de la demande existante", "rdv": "Non souhaité",
        "crm_contact_id": contact["id"],
        "created_at": "2026-08-24T16:48:00+02:00", "statut": "Traité",
    }]
    application.save_data(data)

    response = client.get("/api/crm/bootstrap?section=demandes-rappel")

    assert response.status_code == 200
    row = response.get_json()["callback_requests"][0]
    assert row["status"] == "pending"
    stored = application.load_data()
    activities = stored["crm_contacts"][0]["activities"]
    assert len(activities) == 1
    assert activities[0]["id"] == "legacy-call"
    assert activities[0]["kind"] == "demande_rappel"
    assert activities[0]["callback_request_id"] == "legacy-callback"
    assert activities[0]["callback_event"] == "received"
    assert activities[0]["detail"] == (
        "Demande : Détail de la demande existante\n"
        "Rendez-vous : Non souhaité"
    )


def test_callback_workspace_ui_explains_lead_linking():
    javascript = (ROOT / "static" / "crm.js").read_text(encoding="utf-8")
    stylesheet = (ROOT / "static" / "crm.css").read_text(encoding="utf-8")
    template = (ROOT / "templates" / "crm.html").read_text(encoding="utf-8")

    assert "function callbackRequestsPage()" in javascript
    assert "function callbackRequestAppointment(row)" in javascript
    assert "function callbackRequestCommentRow(row)" in javascript
    assert "if(C.section==='demandes-rappel')return callbackRequestsPage();" in javascript
    assert "callbackRequests=snapshot.callback_requests||[]" in javascript
    assert "Créez une fiche en conservant cette demande." in javascript
    assert "Convertir en fiche" in javascript
    assert "callback-request-convert" in javascript
    assert "/convert" in javascript
    assert 'href="/crm/contacts?fiche=' in javascript
    assert "Marquer comme traitée" in javascript
    assert 'data-callback-filter="pending"' in javascript
    assert "/api/crm/callback-requests/" in javascript
    assert "callback-request-comment-save" in javascript
    assert "JSON.stringify({comment})" in javascript
    assert "'demande_rappel'" in javascript
    assert "data-callback-action" in javascript
    assert "async function saveCallbackRequestStatus" in javascript
    assert "activityFeedRoot.onclick=async event=>" in javascript
    assert "function updateCallbackRequestNavCount()" in javascript
    assert "snapshot.callback_pending_count" in javascript
    assert 'id="callbackRequestNavCount"' in template
    assert ".callback-request-table" in stylesheet
    assert '<col class="callback-request-col-action">' in javascript
    assert ".callback-request-table{min-width:1180px;table-layout:fixed}" in stylesheet
    assert ".callback-request-col-action{width:8.5%}" in stylesheet
    assert ".callback-request-action{width:100%;min-width:0" in stylesheet
    assert ".callback-request-status.pending" in stylesheet
    assert ".callback-request-appointment.is-scheduled" in stylesheet
    assert ".callback-request-comment-row.has-comment" in stylesheet
    assert ".callback-request-comment-editor{display:flex;align-items:stretch;gap:8px;min-width:0}" in stylesheet
    assert ".feed-item.callback-activity" in stylesheet
    assert ".feed-callback-action" in stylesheet
    assert ".callback-nav-count" in stylesheet


def test_callback_workspace_is_refreshed_by_the_collaborative_snapshot(
        tmp_path, monkeypatch):
    client = authenticated_client(tmp_path, monkeypatch)
    data = application.load_data()
    data["secretariat_demandes"] = [{
        "id": "callback-live-refresh",
        "type": "autre",
        "nom": "Lina Martin",
        "telephone": "0600000000",
        "callback_status": "pending",
        "created_at": "2026-09-01T00:00:00+02:00",
    }]
    application.save_data(data)

    compact = client.get("/api/crm/contacts/updates").get_json()
    callback = client.get(
        "/api/crm/contacts/updates?section=demandes-rappel"
    ).get_json()

    assert compact["callback_pending_count"] == 1
    assert "callback_requests" not in compact
    assert callback["callback_pending_count"] == 1
    assert callback["callback_requests"][0]["id"] == "callback-live-refresh"

    javascript = (ROOT / "static" / "crm.js").read_text(encoding="utf-8")
    refresh = javascript[
        javascript.index("async function refreshCrmSnapshot()"):
        javascript.index("document.addEventListener('visibilitychange'")
    ]
    assert "refreshParams.set('section',C.section)" in refresh
    assert "Array.isArray(snapshot.callback_requests)" in refresh
    assert "drawCallbackRequests();" in refresh
    assert "callbackRequestsPage();" not in refresh
