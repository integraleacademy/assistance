from copy import deepcopy
from html import unescape
import re

import pytest

from crm_app import legacy_app as application
import secretariat_followup_patch as followup_patch


@pytest.fixture(autouse=True)
def isolated_defaults(monkeypatch):
    # Some forms mutate nested collections. Keep them private to each case.
    monkeypatch.setattr(application, "DEFAULT_DATA", deepcopy(application.DEFAULT_DATA))


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setattr(application, "DATA_FILE", str(tmp_path / "data.json"))
    data = deepcopy(application.DEFAULT_DATA)
    monkeypatch.setattr(application, "load_data", lambda: data)
    monkeypatch.setattr(application, "_load_data_snapshot", lambda: application.load_data())
    monkeypatch.setattr(application, "creer_piste_salesforce", lambda *_: None)
    monkeypatch.setattr(application, "send_email_html", lambda *args, **kwargs: True)
    monkeypatch.setattr(application, "send_sms", lambda *_: True)
    application.app.config.update(TESTING=True)
    return application.app.test_client()


@pytest.mark.parametrize("method", ["get", "post"])
def test_legacy_callback_form_redirects_to_secretariat(client, monkeypatch, method):
    monkeypatch.setattr(
        application,
        "load_data",
        lambda: pytest.fail("Le formulaire historique ne doit plus être traité"),
    )
    response = getattr(client, method)(
        "/formulaire-a-rappeler",
        data={
            "nom": "Martin",
            "prenom": "Camille",
            "mail": "camille@example.com",
            "telephone": "0600000000",
            "objet_appel": "Formation APS",
            "creneau_rappel": "Matin",
        },
    )

    assert response.status_code == 302
    assert response.headers["Location"] == "/secretariat"


def test_secretariat_page_starts_with_the_three_call_reasons(client, monkeypatch):
    monkeypatch.setattr(application, "load_data", lambda: dict(application.DEFAULT_DATA))
    response = client.get("/secretariat")
    assert response.status_code == 200
    body = response.data.decode()
    assert body.index("Quelle est la raison") < body.index("Informations sur l'appelant")
    assert 'data-step="1"><h2>Quelle est la raison' in body
    assert 'data-step="2" hidden><h2>Informations sur l' in body
    for request_type in ("formation", "suivi", "autre"):
        assert f'data-request="{request_type}"' in body
    assert "La recherche dans le CRM se lance dès la saisie" in body


def test_secretariat_has_one_action_bar_for_each_step(client, monkeypatch):
    monkeypatch.setattr(application, "load_data", lambda: dict(application.DEFAULT_DATA))
    response = client.get("/secretariat")

    assert response.status_code == 200
    body = response.data.decode()
    action_targets = {
        2: "callerSubmit",
        3: "nextFormation",
        4: "nextQualification",
        5: "nextDates",
        6: "reviewRequest",
        7: "finish",
    }
    for step_number, target in action_targets.items():
        step = body.split(f'data-step="{step_number}"', 1)[1].split(
            f'data-step="{step_number + 1}"', 1
        )[0]
        assert step.count('class="actions"') == 1
        assert step.count(f'id="{target}"') == 1
        assert step.count("data-back") == 1

    ids = re.findall(r'\sid="([^"]+)"', body)
    assert len(ids) == len(set(ids))
    assert 'id="nextFormation" disabled' in body
    assert 'aria-label="Étapes de l’appel"' in body
    assert 'data-action-proxy' not in body


def test_secretariat_flow_includes_bts_required_quote_and_calendly(client, monkeypatch):
    monkeypatch.setattr(application, "load_data", lambda: dict(application.DEFAULT_DATA))
    response = client.get("/secretariat")
    assert response.status_code == 200
    assert b"BTS Management Op\xc3\xa9rationnel de la S\xc3\xa9curit\xc3\xa9" in response.data
    assert b'name="devis" value="OUI" required' in response.data
    assert b'name="devis" value="OUI" checked' not in response.data
    assert b'id="calendlyInline"' in response.data
    assert "Non, passer cette étape".encode() in response.data


def test_secretariat_displays_formations_as_modern_buttons(client, monkeypatch):
    monkeypatch.setattr(application, "load_data", lambda: dict(application.DEFAULT_DATA))
    response = client.get("/secretariat")

    assert response.status_code == 200
    assert b'class="formation-choices"' in response.data
    assert b'class="formation-choice"' in response.data
    assert b'data-formation-code="APS"' in response.data
    assert b'<select id="formation"' not in response.data


def test_secretariat_groups_trainings_and_displays_specific_icons(client, monkeypatch):
    monkeypatch.setattr(application, "load_data", lambda: dict(application.DEFAULT_DATA))
    response = client.get("/secretariat")

    assert response.status_code == 200
    security_heading = response.data.index("Métiers de la sécurité".encode())
    bts_heading = response.data.index(b'id="btsFormationsTitle"')
    assert security_heading < response.data.index(b'data-formation-code="APS"') < bts_heading
    assert bts_heading < response.data.index(b'data-formation-code="BTS_MOS"')
    assert b'data-formation-code="SSIAP"' in response.data
    assert b'href="#desk-flame"' in response.data
    assert b'data-formation-group="transport"' in response.data
    assert b"document.querySelectorAll('[data-formation-group]')" in response.data


def test_secretariat_includes_a_training_search(client, monkeypatch):
    monkeypatch.setattr(application, "load_data", lambda: dict(application.DEFAULT_DATA))
    response = client.get("/secretariat")

    assert response.status_code == 200
    assert b'id="formationSearch"' in response.data
    assert b'placeholder="Rechercher par nom ou sigle' in response.data
    assert b'id="clearFormationSearch"' in response.data
    assert b'id="formationEmpty" role="status"' in response.data
    assert b"function filterFormations()" in response.data


def test_secretariat_checks_crm_automatically_but_waits_for_continue(client, monkeypatch):
    monkeypatch.setattr(application, "load_data", lambda: dict(application.DEFAULT_DATA))
    response = client.get("/secretariat")

    assert response.status_code == 200
    assert 'id="callerSubmit">Continuer'.encode() in response.data
    assert b"function scheduleCallerLookup()" in response.data
    assert b"callerLookupTimer=setTimeout(()=>lookupCaller(),600)" in response.data
    assert b"/api/secretariat/crm-contact" in response.data
    assert b"requestType=existingCrmContactId?'autre':'formation'" not in response.data
    assert b"callerLookupComplete = true" in response.data
    assert "Appelant retrouvé dans le CRM.".encode() in response.data
    assert "Aucune fiche unique trouvée".encode() in response.data
    assert b"function continueAfterCallerLookup()" in response.data
    assert b"callerForm.reportValidity()" in response.data
    lookup_code = response.data.decode().split(
        "async function lookupCaller()", 1
    )[1].split("function continueAfterCallerLookup()", 1)[0]
    assert "showStep(" not in lookup_code


def test_secretariat_need_step_controls_each_request_branch(client, monkeypatch):
    monkeypatch.setattr(application, "load_data", lambda: dict(application.DEFAULT_DATA))
    response = client.get("/secretariat")

    assert response.status_code == 200
    body = response.data
    assert b"startRequest(button.dataset.request)" in body
    assert b"if(requestType==='formation')" in body
    assert b"showStep(3);formationSearch.focus()" in body
    assert b"showStep(7);precision.focus()" in body
    assert b'data-go-step="7"' in body
    assert b"if(requestType!=='formation'){save();return}" in body
    assert b"addAppointment.onclick" in body


def test_secretariat_displays_training_details_after_new_caller_qualification(client, monkeypatch):
    monkeypatch.setattr(application, "load_data", lambda: dict(application.DEFAULT_DATA))
    response = client.get("/secretariat")

    assert response.status_code == 200
    assert b'id="trainingFacts"' in response.data
    assert b'id="trainingTopics"' in response.data
    assert b'id="trainingAdmission"' in response.data
    assert b'id="trainingAward"' in response.data
    assert b'id="trainingSource"' in response.data
    assert b"protection rapproch" in response.data
    body = response.data.decode()
    assert body.index('data-step="1"') < body.index('data-step="2"')
    assert body.index('data-step="2"') < body.index('data-step="3"')
    assert body.index('data-step="3"') < body.index('data-step="4"')
    assert body.index('data-step="4"') < body.index('data-step="5"')


def test_secretariat_offers_a_session_or_dates_to_be_defined(client, monkeypatch):
    monkeypatch.setattr(application, "load_data", lambda: dict(application.DEFAULT_DATA))
    response = client.get("/secretariat")

    assert response.status_code == 200
    assert b'id="sessionTitle">Session souhait' in response.data
    assert b'name="formation_date_souhaitee"' in response.data
    assert b'id="sessionError" role="alert" hidden' in response.data
    assert "Dates à définir".encode() in response.data


def test_secretariat_only_exposes_sessions_whose_start_date_has_not_passed(client, monkeypatch):
    monkeypatch.setattr(application, "load_data", lambda: dict(application.DEFAULT_DATA))
    monkeypatch.setattr(
        application,
        "get_upcoming_formation_sessions",
        lambda store, get_sessions=application.get_upcoming_formation_sessions: get_sessions(
            store, today=application.datetime.date(2026, 5, 1)
        ),
    )

    response = client.get("/secretariat")

    assert response.status_code == 200
    assert b"Du 29 avril au 9 juin 2026" not in response.data
    assert b"Du 26 mai au 29 juin 2026" in response.data


def test_secretariat_form_collects_funding_and_regulatory_information(client, monkeypatch):
    monkeypatch.setattr(application, "load_data", lambda: dict(application.DEFAULT_DATA))
    response = client.get("/secretariat")

    assert response.status_code == 200
    for field in (
        b"cpf_consulte", b"cpf_montant", b"france_travail", b"ft_refus_ok",
        b"financement_perso", b"identite_numerique", b"cnaps_ok", b"garde_vue",
        b"titre_sejour",
    ):
        assert b'name="' + field + b'"' in response.data
    assert "les points qui restent à confirmer".encode() in response.data
    assert b'name="cpf_consulte" value="OUI" required' in response.data
    assert b'name="france_travail" value="OUI" required' in response.data
    assert b'name="financement_perso" value="OUI" required' in response.data
    assert b'name="identite_numerique" value="OUI" required' in response.data
    assert b'name="devis" value="OUI" required' in response.data
    assert b"Avez-vous d\xc3\xa9j\xc3\xa0 consult\xc3\xa9 votre compte CPF" in response.data
    assert b'<select id="cpf_consulte"' not in response.data
    assert response.data.index(b'name="cpf_consulte"') < response.data.index(b'id="cpfMontantField"')
    assert b"function updateQualificationQuestions()" in response.data
    assert b"['APS','A3P'].includes(formation.value)" in response.data
    for field in (b"gardeVueField", b"titreSejourField"):
        assert b"setConditionalField(" + field + b", isCnapsFormation && !cnapsYes)" in response.data
    assert b"input.required=show" in response.data
    assert b'data-step="7"' in response.data
    assert response.data.index(b"Proposer un rendez-vous") < response.data.index(
        b"Objet et pr\xc3\xa9cisions sur la demande"
    )


def test_secretariat_embeds_calendly_without_leaving_the_page(client, monkeypatch):
    monkeypatch.setattr(application, "load_data", lambda: dict(application.DEFAULT_DATA))
    response = client.get("/secretariat")

    assert response.status_code == 200
    assert b'id="calendlyInline"' in response.data
    assert b"https://assets.calendly.com/assets/external/widget.js" in response.data
    assert b"Calendly.initInlineWidget" in response.data
    assert b"calendly.event_scheduled" in response.data
    assert b"sans quitter cette page" in response.data
    assert b'id="calendlyLink"' not in response.data


def test_secretariat_requires_an_explicit_appointment_choice(client, monkeypatch):
    monkeypatch.setattr(application, "load_data", lambda: dict(application.DEFAULT_DATA))
    response = client.get("/secretariat")

    assert response.status_code == 200
    assert b'name="wants_rdv" value="oui" checked' not in response.data
    assert b'name="wants_rdv" value="non" checked' not in response.data
    assert b'id="reviewRequest" disabled' in response.data
    assert b"reviewRequest.disabled=false" in response.data
    assert b'id="skipRdv"' not in response.data
    assert "Finaliser l’appel".encode() in response.data


def test_secretariat_gives_the_calendly_widget_more_space(client, monkeypatch):
    monkeypatch.setattr(application, "load_data", lambda: dict(application.DEFAULT_DATA))
    response = client.get("/secretariat")

    assert response.status_code == 200
    assert b'/static/secretariat.css' in response.data
    stylesheet = client.get('/static/secretariat.css').get_data(as_text=True)
    assert re.search(r"\.workspace\.booking-active\s*\{[^}]*grid-template-columns:", stylesheet)
    assert ".masthead-inner, .workspace, .directory-inner { width: var(--shell-width);" in stylesheet
    assert re.search(r"\.calendly-widget-host\s*\{[^}]*height:\s*720px", stylesheet)

def test_secretariat_api_records_a_request(client, monkeypatch):
    data = dict(application.DEFAULT_DATA)
    data["secretariat_demandes"] = []
    data["crm_contacts"] = []
    monkeypatch.setattr(application, "load_data", lambda: data)
    monkeypatch.setattr(application, "save_data", lambda payload: None)
    crm_calls = []
    monkeypatch.setattr(application, "creer_piste_salesforce", crm_calls.append)

    response = client.post("/api/secretariat/demandes", json={
        "type": "formation",
        "formation": "APS",
        "formation_date_souhaitee": "Côte d’Azur — 8 juillet au 12 août 2026",
        "formation_centre": "cote_azur",
        "formation_session_label": "8 juillet au 12 août 2026",
        "nom": "Camille Martin",
        "telephone": "0600000000",
        "rdv": "06/08/2026 10:30",
        "statut": "Traité",
        "devis": "OUI",
        "calendly_url": "https://calendly.com/integraleacademy/aps",
        "cpf_consulte": "OUI", "cpf_montant": "1250",
        "france_travail": "OUI", "ft_refus_ok": "NON",
        "financement_perso": "OUI", "identite_numerique": "OUI",
        "cnaps_ok": "NON", "garde_vue": "NON", "titre_sejour": "OUI",
    })

    assert response.status_code == 201
    assert data["secretariat_demandes"][0]["formation"] == "APS"
    assert data["secretariat_demandes"][0]["formation_date_souhaitee"] == "Côte d’Azur — 8 juillet au 12 août 2026"
    assert data["secretariat_demandes"][0]["nom"] == "Camille Martin"
    assert data["secretariat_demandes"][0]["devis"] == "OUI"
    assert crm_calls[0]["prenom"] == "Camille"
    assert crm_calls[0]["nom"] == "Martin"
    assert crm_calls[0]["formation"] == "APS"
    assert crm_calls[0]["source_formulaire"] == "assistant-secretariat"
    assert crm_calls[0]["centre"] == "cote_azur"
    assert crm_calls[0]["dates"] == "8 juillet au 12 août 2026"
    contact = data["crm_contacts"][0]
    assert response.get_json()["crm_contact_id"] == contact["id"]
    assert contact["prenom"] == "Camille"
    assert contact["nom"] == "MARTIN"
    assert contact["telephone"] == "0600000000"
    assert contact["formation"] == "APS"
    assert contact["lieu"] == "Côte d’Azur"
    assert contact["dates_formation"] == "8 juillet au 12 août 2026"
    assert contact["statut"] == "Nouveaux"
    assert contact["origine"] == "Secrétariat"
    assert contact["cpf"] == "OUI"
    assert contact["cpf_montant"] == "1250.00"
    assert contact["financement_ft"] == "OUI"
    assert contact["refus_ft_perso"] == "NON"
    assert contact["reste_a_charge_perso"] == "OUI"
    assert contact["identite_creation"] == "OUI"
    assert contact["carte_pro"] == "NON"
    assert contact["garde_vue"] == "NON"
    assert contact["titre_sejour"] == "OUI"
    assert crm_calls[0]["origine"] == "Secrétariat"
    assert crm_calls[0]["cpf_montant"] == "1250"
    assert contact["source_secretariat_id"] == data["secretariat_demandes"][0]["id"]
    assert sum(row["title"] == "Piste créée depuis le secrétariat" for row in contact["activities"]) == 1


def test_secretariat_crm_recovers_centre_and_date_from_legacy_session_value():
    entry = {
        "id": "secretariat-legacy", "formation": "A3P",
        "formation_date_souhaitee": (
            "Intégrale Academy Côte d’Azur — Du 9 novembre 2026 au 19 janvier 2027"
        ),
    }
    data = {"crm_contacts": []}

    contact = application._crm_create_contact_from_secretariat(
        data, entry, {"prenom": "Camille", "nom": "Martin"}
    )

    assert contact["lieu"] == "Côte d’Azur"
    assert contact["dates_formation"] == "Du 9 novembre 2026 au 19 janvier 2027"


def test_secretariat_visible_session_corrects_conflicting_centre_for_both_crms(client, monkeypatch):
    data = dict(application.DEFAULT_DATA)
    data["secretariat_demandes"] = []
    data["crm_contacts"] = []
    monkeypatch.setattr(application, "load_data", lambda: data)
    monkeypatch.setattr(application, "save_data", lambda payload: None)
    salesforce_calls = []
    monkeypatch.setattr(application, "creer_piste_salesforce", salesforce_calls.append)

    response = client.post("/api/secretariat/demandes", json={
        "type": "formation", "formation": "A3P", "nom": "Camille Martin",
        "telephone": "0600000000", "statut": "Traité",
        "formation_date_souhaitee": (
            "Intégrale Academy Côte d’Azur — Du 9 novembre 2026 au 19 janvier 2027"
        ),
        # Simulate a stale or incorrect browser data attribute: the choice shown
        # and confirmed by the secretary must remain authoritative.
        "formation_centre": "auvergne",
    })

    assert response.status_code == 201
    assert data["crm_contacts"][0]["lieu"] == "Côte d’Azur"
    assert data["crm_contacts"][0]["dates_formation"] == "Du 9 novembre 2026 au 19 janvier 2027"
    assert salesforce_calls[0]["centre"] == "cote_azur"
    assert salesforce_calls[0]["dates"] == "Du 9 novembre 2026 au 19 janvier 2027"


def test_secretariat_api_does_not_duplicate_crm_contact_when_completing_request(client, monkeypatch):
    data = dict(application.DEFAULT_DATA)
    data["secretariat_demandes"] = [{
        "id": "secretariat-1", "type": "formation", "formation": "APS",
        "nom": "Camille Martin", "telephone": "0600000000", "email": "",
        "notes": "", "devis": "OUI", "rdv": "", "calendly_url": "",
        "statut": "RDV à prendre", "created_at": "2026-08-06T10:00:00+02:00",
        "date": "06/08/2026 10:00",
    }]
    data["crm_contacts"] = [{"id": "crm-1", "prenom": "Camille", "nom": "Martin", "telephone": "0600000000", "formation": "APS", "source_secretariat_id": "secretariat-1"}]
    monkeypatch.setattr(application, "load_data", lambda: data)
    monkeypatch.setattr(application, "save_data", lambda payload: None)
    crm_calls = []
    monkeypatch.setattr(application, "creer_piste_salesforce", crm_calls.append)

    response = client.post("/api/secretariat/demandes", json={
        "type": "formation", "formation": "APS", "nom": "Camille Martin",
        "telephone": "0600000000", "statut": "Traité", "rdv": "Calendly proposé",
    })

    assert response.status_code == 201
    assert response.get_json()["crm_contact_id"] is None
    assert len(data["crm_contacts"]) == 1
    assert crm_calls == []


def test_secretariat_sends_matching_training_email_and_commercial_sms(client, monkeypatch):
    data = dict(application.DEFAULT_DATA)
    data["secretariat_demandes"] = []
    data["crm_contacts"] = []
    data["crm_email_templates"] = [
        {"id": "mail-aps", "nom": "Informations APS", "sujet": "Votre APS", "contenu": "<p>Contenu APS pour {{ prenom }}</p>"},
        {"id": "mail-vtc", "nom": "Informations VTC", "sujet": "Votre VTC", "contenu": "Autre"},
    ]
    data["crm_sms_templates"] = [
        {"id": "sms-aps", "nom": "informations aps", "sujet": "", "contenu": "SMS APS"},
    ]
    monkeypatch.setattr(application, "load_data", lambda: data)
    monkeypatch.setattr(application, "save_data", lambda payload: None)
    monkeypatch.setattr(application, "creer_piste_salesforce", lambda payload: None)
    monkeypatch.setattr(
        application,
        "_crm_ai",
        lambda *args, **kwargs: pytest.fail("Le mail d'information ne doit pas appeler l'IA"),
    )
    emails, sms = [], []
    monkeypatch.setattr(application, "send_email_html", lambda *args, **kwargs: emails.append(args) or True)
    monkeypatch.setattr(application, "send_sms", lambda *args: sms.append(args) or True)

    response = client.post("/api/secretariat/demandes", json={
        "type": "formation", "formation": "APS", "prenom": "Camille",
        "nom": "Camille Martin", "email": "camille@example.com", "telephone": "0600000000",
    })

    assert response.status_code == 201
    assert response.get_json()["messages"] == {"email": "sent", "sms": "sent"}
    assert emails[0][0] == "camille@example.com"
    assert emails[0][1] == "Votre APS"
    assert emails[0][2] == "Contenu APS pour Camille"
    assert "Contenu APS pour Camille" in emails[0][3]
    assert "Informations sur votre formation" in emails[0][3]
    assert "Le résumé de notre échange" not in emails[0][3]
    assert "Je fais suite à notre échange téléphonique" in sms[0][1]
    assert "https://integraleacademy.com/documents/doubles-pages/brochure-aps-2027.pdf" in sms[0][1]
    assert "Cassandre MENARD" in sms[0][1]
    entry = data["secretariat_demandes"][0]
    assert entry["information_email_template_id"] == "mail-aps"
    assert data["crm_email_templates"][0]["usage_count"] == 1
    assert entry["information_email_sent_at"]
    assert entry["information_sms_sent_at"]
    assert [activity["kind"] for activity in data["crm_contacts"][0]["activities"][:2]] == ["sms", "email"]


def test_secretariat_uses_automatic_training_email_when_custom_template_is_missing(client, monkeypatch):
    data = dict(application.DEFAULT_DATA)
    data["secretariat_demandes"] = []
    data["crm_contacts"] = []
    data["crm_email_templates"] = []
    monkeypatch.setattr(application, "load_data", lambda: data)
    monkeypatch.setattr(application, "save_data", lambda payload: None)
    monkeypatch.setattr(application, "creer_piste_salesforce", lambda payload: None)
    monkeypatch.setattr(
        application,
        "_crm_ai",
        lambda *args, **kwargs: pytest.fail("Aucun résumé IA ne doit être généré"),
    )
    emails = []
    monkeypatch.setattr(application, "send_email_html", lambda *args: emails.append(args) or True)
    monkeypatch.setattr(application, "send_sms", lambda *args: True)

    response = client.post("/api/secretariat/demandes", json={
        "type": "formation", "formation": "APS", "prenom": "Camille",
        "nom": "Camille Martin", "email": "camille@example.com", "telephone": "0600000000",
        "formation_centre": "paris", "formation_session_label": "Du 5 octobre au 6 novembre 2026",
    })

    assert response.status_code == 201
    assert response.get_json()["messages"]["email"] == "sent"
    assert emails[0][0] == "camille@example.com"
    assert emails[0][1] == "Formation APS à Paris — prochaine session"
    assert "Intégrale Academy Paris" in emails[0][3]
    for part in emails[0][2:4]:
        assert "https://integraleacademy.com/documents/doubles-pages/brochure-aps-2027.pdf" in part
    assert "Le résumé de notre échange" not in emails[0][3]
    entry = data["secretariat_demandes"][0]
    assert entry["email_summary_status"] == "sent"
    assert entry["information_email_template_id"] == "automatic-aps"


def test_secretariat_summary_template_is_safe_complete_and_has_no_unwanted_appointment(monkeypatch):
    monkeypatch.setattr(application, "load_data", lambda: {})
    monkeypatch.setattr(application, "get_upcoming_formation_sessions", lambda *_: {
        "cote_azur": {"APS": [{"label": "Session à venir", "badge": ""}]},
    })
    monkeypatch.setattr(application, "_crm_ai", lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("offline")))
    entry, contact = application._secretariat_preview_data(False)
    with application.app.test_request_context():
        subject, plain, rendered = application._build_secretariat_followup_email(entry, contact)

    assert subject == "Votre projet APS – le résumé de notre échange"
    assert unescape(re.sub(r"<[^>]+>", "", rendered)).count("Bonjour Clément") == 1
    assert 'class="academy-wordmark"' in rendered
    assert "chatgpt.com/g/" not in rendered + plain
    assert "Faites le premier pas vers votre futur métier" in rendered
    assert "Vous souhaitez des renseignements concernant la formation" in rendered
    assert "Vous souhaitez intégrer" not in rendered
    assert "Vous souhaitez vous inscrire" not in rendered
    assert "Votre prochain rendez-vous téléphonique" not in rendered
    assert "Réserver un rendez-vous téléphonique" in rendered
    assert "Formation Formation" not in rendered
    assert "Nos prochaines dates" in rendered
    assert "Certification et objectif" in rendered
    assert rendered.count("5 semaines") == 1
    assert "exercer le métier d’agent de surveillance humaine" in rendered
    assert "Si une autorisation préalable d’entrée en formation est nécessaire" in rendered
    assert "Un projet de formation ? Notre équipe vous accompagne dans toutes vos démarches" in rendered
    assert "notre centre prépare et dépose votre demande d’autorisation préalable" in rendered
    assert "Il a été généré à partir de la formation" not in rendered
    assert "Ce lien est personnel et vous permet" not in rendered
    assert "financement en attente" not in rendered.lower()
    assert "Carte professionnelle CNAPS : Non valide" not in rendered
    assert "Télécharger le dossier de présentation" in rendered
    assert "SIREN 840 899 884" in rendered
    assert "None" not in rendered and "undefined" not in rendered
    assert len(application._secretariat_email_fallback(entry)["summary_paragraphs"]) >= 2


def test_secretariat_first_name_restores_clement_without_removing_accents():
    assert application._secretariat_display_first_name("Clement") == "Clément"
    assert application._secretariat_display_first_name("ÉLODIE") == "Élodie"


def test_secretariat_rejects_a_repeated_thank_you_from_ai():
    entry, _ = application._secretariat_preview_data(False)
    fallback = application._secretariat_email_fallback(entry)
    raw = {
        "summary_paragraphs": [
            "Merci pour le temps consacré à votre projet.",
            "Vous souhaitez confirmer votre session.",
        ],
        "financing_message": "", "cnaps_message": "", "next_steps": [],
    }
    assert application._validate_secretariat_ai_content(raw, fallback, entry) is fallback


def test_secretariat_rejects_ai_wording_that_assumes_registration():
    entry, _ = application._secretariat_preview_data(False)
    fallback = application._secretariat_email_fallback(entry)
    raw = {
        "summary_paragraphs": [
            "Vous souhaitez vous inscrire à la formation APS.",
            "Notre équipe vous présente les prochaines étapes.",
        ],
        "financing_message": "", "cnaps_message": "", "next_steps": [],
    }
    assert application._validate_secretariat_ai_content(raw, fallback, entry) is fallback


def test_secretariat_quote_creation_is_idempotent():
    entry, contact = application._secretariat_preview_data(False)
    entry.update({"prenom": "Clement", "nom_famille": "Martin",
                  "formation_centre": "cote_azur",
                  "formation_session_label": "Du 7 septembre au 9 octobre 2026",
                  "formation_date_examen": "12 octobre 2026"})
    data = {"demandes": []}
    with application.app.test_request_context(base_url="https://example.test"):
        first = application._ensure_secretariat_quote(data, entry, contact)
        second = application._ensure_secretariat_quote(data, entry, contact)
    assert first is second
    assert len(data["demandes"]) == 1
    assert first["prenom"] == "Clément"
    assert first["statut_devis"] == "A envoyer"
    assert "/plan/" in entry["devis_url"]


def test_secretariat_quote_keeps_crm_compatible_centre_label():
    contact = {}

    followup_patch._sync_quote_contact_training(
        contact,
        "quote-1",
        "cote_azur",
        "Intégrale Academy Côte d’Azur",
        "Puget-sur-Argens",
        "Du 9 novembre 2026 au 19 janvier 2027",
    )

    assert contact == {
        "source_devis_id": "quote-1",
        "dates_formation": "Du 9 novembre 2026 au 19 janvier 2027",
        "lieu": "Côte d’Azur",
    }


def test_secretariat_quote_is_not_created_when_not_requested():
    entry, contact = application._secretariat_preview_data(False)
    entry["devis"] = "NON"
    data = {"demandes": []}
    assert application._ensure_secretariat_quote(data, entry, contact) is None
    assert data["demandes"] == []


def test_secretariat_scheduled_appointment_and_other_training(monkeypatch):
    monkeypatch.setattr(application, "_crm_ai", lambda *args, **kwargs: "invalid-json")
    entry, contact = application._secretariat_preview_data(True)
    entry["formation"] = "VTC"
    entry["rdv_mode"] = "Appel téléphonique"
    with application.app.test_request_context():
        subject, _, rendered = application._build_secretariat_followup_email(entry, contact)
    sms = application._build_secretariat_followup_sms("VTC")

    assert "VTC" in subject and application.SECRETARIAT_FORMATIONS["VTC"]["label"] in rendered
    assert "Votre prochain rendez-vous téléphonique" in rendered
    assert "Accéder au rendez-vous" not in rendered
    assert "15 septembre 2026" in rendered and "10:30" in rendered and "Appel téléphonique" in rendered
    assert "Prochain rendez-vous" in rendered
    assert ">15</div>" in rendered and ">SEPTEMBRE</div>" in rendered
    assert "Rendez-vous téléphonique" in rendered
    assert "Vous n'avez pas encore planifié" not in rendered
    assert application.SECRETARIAT_FORMATIONS["VTC"]["label"] in sms


def test_secretariat_a3p_wording_and_project_values_are_normalized(monkeypatch):
    monkeypatch.setattr(application, "_crm_ai", lambda *args, **kwargs: "invalid-json")
    entry, contact = application._secretariat_preview_data(False)
    entry.update({
        "formation": "A3P",
        "formation_date_souhaitee": (
            "Intégrale Academy Côte d’Azur — Du 9 novembre 2026 au 19 janvier 2027"
        ),
        "france_travail": "NON",
        "ft_refus_ok": "NON",
        "financement_perso": "OUI",
        "cpf_montant": "1200",
    })

    with application.app.test_request_context():
        _, _, rendered = application._build_secretariat_followup_email(entry, contact)

    assert "au sein de notre centre de formation Intégrale Academy Côte d’Azur à Puget-sur-Argens" in rendered
    assert "Votre objectif est de suivre" not in rendered
    assert "refus de CPF" not in rendered
    assert ">Financement personnel possible</td>" in rendered
    assert "d’étaler le paiement en plusieurs fois jusqu’à la fin de la formation" in rendered
    assert "le centre prépare et dépose votre demande" in rendered
    assert application.SECURITY_AUTHORITY in unescape(rendered)


def test_secretariat_uses_crm_calendly_appointment_before_sending(client, monkeypatch):
    data = dict(application.DEFAULT_DATA)
    data["secretariat_demandes"] = []
    data["crm_contacts"] = []
    data["crm_calendly_appointments"] = [{
        "id": "appointment-1",
        "contact_id": "another-contact",
        "invitee_email": "camille@example.com",
        "invitee_phone": "+33600000000",
        "status": "active",
        "start_time": "2099-01-12T08:30:00Z",
        "location": {"kind": "outbound_call", "location": "+33600000000"},
    }]
    monkeypatch.setattr(application, "load_data", lambda: data)
    monkeypatch.setattr(application, "save_data", lambda payload: None)
    monkeypatch.setattr(application, "creer_piste_salesforce", lambda payload: None)
    monkeypatch.setattr(application, "_crm_ai", lambda *args, **kwargs: "invalid-json")
    deliveries = []
    def capture_delivery(*args, **kwargs):
        entry = data["secretariat_demandes"][0]
        deliveries.append((entry.get("rdv_date"), entry.get("rdv_time"), entry.get("rdv_mode"), args[1]))
        return True
    monkeypatch.setattr(application, "send_email_html", capture_delivery)
    monkeypatch.setattr(application, "send_sms", lambda *args: True)

    response = client.post("/api/secretariat/demandes", json={
        "type": "formation", "formation": "APS", "prenom": "Camille",
        "nom": "Camille Martin", "email": "camille@example.com", "telephone": "0600000000",
    })

    assert response.status_code == 201
    assert deliveries == [("12/01/2099", "09:30", "Appel téléphonique", "Formation APS à Puget-sur-Argens — prochaine session")]


def test_secretariat_summary_finds_and_displays_cached_phone_appointment(client, monkeypatch):
    data = dict(application.DEFAULT_DATA)
    data["crm_calendly_appointments"] = [{
        "id": "appointment-preview",
        "contact_id": "another-contact",
        "invitee_email": "camille@example.com",
        "status": "active",
        "start_time": "2099-08-12T08:30:00Z",
        "name": "Appel découverte",
        "location": {"kind": "outbound_call", "location": "+33600000000"},
    }]
    monkeypatch.setattr(application, "load_data", lambda: data)

    response = client.post("/api/secretariat/calendly/appointment", json={
        "email": "camille@example.com", "telephone": "0600000000",
    })

    assert response.status_code == 200
    appointment = response.get_json()["appointment"]
    assert appointment == {
        "date": "12/08/2099", "time": "09:30", "mode": "Appel téléphonique",
        "label": "12/08/2099 à 09:30", "name": "Appel découverte",
    }
    assert data["crm_calendly_appointments"][0]["contact_id"] == "another-contact"


def test_secretariat_summary_reuses_existing_contact_link_for_cached_appointment(client, monkeypatch):
    data = dict(application.DEFAULT_DATA)
    data["crm_contacts"] = [{
        "id": "existing-contact",
        "mail": "caller@example.com",
        "telephone": "+33 6 12 34 56 78",
        "formulaire": {},
    }]
    data["crm_calendly_appointments"] = [{
        "id": "appointment-linked-to-contact",
        "contact_id": "existing-contact",
        # The appointment identity can be absent or differ after a targeted
        # CRM refresh.  Its explicit contact link remains authoritative.
        "invitee_email": "",
        "invitee_phone": "",
        "status": "active",
        "start_time": "2099-08-12T07:00:00Z",
        "name": "RDV téléphonique formation garde du corps (APR)",
        "location": None,
    }]
    monkeypatch.setattr(application, "load_data", lambda: data)

    response = client.post("/api/secretariat/calendly/appointment", json={
        "email": "caller@example.com", "telephone": "06 12 34 56 78",
    })

    assert response.status_code == 200
    assert response.get_json()["appointment"] == {
        "date": "12/08/2099", "time": "08:00", "mode": "Appel téléphonique",
        "label": "12/08/2099 à 08:00",
        "name": "RDV téléphonique formation garde du corps (APR)",
    }
    # The preview runs on a deep copy and must not modify CRM data.
    assert data["crm_contacts"][0]["formulaire"] == {}


def test_desp_call_summary_names_the_paris_teaching_venue_in_html_and_text(client, monkeypatch):
    monkeypatch.setattr(application, "_crm_ai", lambda *args, **kwargs: "{}")
    monkeypatch.setattr(application, "get_upcoming_formation_sessions", lambda *_: {
        "paris": {"DESP_INIT": [{"label": "Session de mars"}]},
        "cote_azur": {"DESP_INIT": [{"label": "Session de mai"}]},
    })
    with application.app.test_request_context():
        _, plain, body = application._build_secretariat_followup_email(
            {"formation": "DESP_INIT", "formation_date_souhaitee": "Paris — Session de mars"},
            {"prenom": "Camille"},
        )
    for text in (plain, body):
        assert "Intégrale Academy, 34 rue Poissonnière, 75002 Paris" in text and "Rivoli" not in text
        assert "54 chemin du Carreou, 83480 Puget-sur-Argens" in text
        assert "Session de mars" in text and "Session de mai" in text


def test_secretariat_finds_booking_by_phone_when_calendly_email_differs(client, monkeypatch):
    data = dict(application.DEFAULT_DATA)
    data["crm_calendly_appointments"] = []
    data["crm_calendly"] = {
        "user": "https://api.calendly.com/users/USER1",
        "organization": "https://api.calendly.com/organizations/ORG1",
        "scope": "organization",
    }
    monkeypatch.setenv("CALENDLY_ACCESS_TOKEN", "test-token")
    monkeypatch.setattr(application, "load_data", lambda: data)

    event = {
        "uri": "https://api.calendly.com/scheduled_events/EVENT1",
        "name": "RDV téléphonique formation garde du corps (APR)",
        "status": "active",
        "start_time": "2099-08-12T07:00:00Z",
        "end_time": "2099-08-12T07:15:00Z",
        "location": None,
    }
    invitee = {
        "uri": "https://api.calendly.com/scheduled_events/EVENT1/invitees/INVITEE1",
        "event": event["uri"],
        "name": "Clément Vaillant",
        "email": "shared-company@example.com",
        "status": "active",
        "questions_and_answers": [{
            "question": "Numéro de téléphone", "answer": "+33 6 65 24 52 71",
        }],
    }

    def calendly_collection(path, params=None, max_pages=100):
        if path == "/scheduled_events":
            return [] if params.get("invitee_email") else [event]
        return [invitee]

    monkeypatch.setattr(application, "_calendly_paginated_collection", calendly_collection)

    response = client.post("/api/secretariat/calendly/appointment", json={
        "email": "caller@example.com", "telephone": "06 65 24 52 71",
    })

    assert response.status_code == 200
    assert response.get_json()["appointment"] == {
        "date": "12/08/2099", "time": "08:00", "mode": "Appel téléphonique",
        "label": "12/08/2099 à 08:00",
        "name": "RDV téléphonique formation garde du corps (APR)",
    }


def test_secretariat_precision_step_has_no_ai_summary_and_is_required(client, monkeypatch):
    monkeypatch.setattr(application, "get_upcoming_formation_sessions", lambda *_: {})
    response = client.get("/secretariat")
    assert response.status_code == 200
    assert "Objet et précisions sur la demande".encode() in response.data
    assert "Apporter des précisions sur l’objet de l’appel".encode() in response.data
    assert b'id="precision" maxlength="4000"' in response.data
    assert b'id="precision" maxlength="4000" placeholder=' in response.data
    assert b'required></textarea>' in response.data
    assert "Résumé proposé par l’IA".encode() not in response.data
    assert b"/api/secretariat/ai/request-summary" not in response.data
    assert b"payload.notes = details" in response.data
    assert b"/api/secretariat/calendly/appointment" in response.data
    assert b"addAppointment.onclick" in response.data


def test_secretariat_refreshes_calendly_before_building_summary_email(client, monkeypatch):
    data = dict(application.DEFAULT_DATA)
    data["secretariat_demandes"] = []
    data["crm_contacts"] = []
    data["crm_calendly_appointments"] = []
    data["crm_calendly"] = {
        "user": "https://api.calendly.com/users/USER1",
        "organization": "https://api.calendly.com/organizations/ORG1",
        "scope": "organization",
    }
    monkeypatch.setenv("CALENDLY_ACCESS_TOKEN", "test-token")
    monkeypatch.setattr(application, "load_data", lambda: data)
    monkeypatch.setattr(application, "save_data", lambda payload: None)
    monkeypatch.setattr(application, "creer_piste_salesforce", lambda payload: None)
    monkeypatch.setattr(application, "_crm_ai", lambda *args, **kwargs: "invalid-json")
    monkeypatch.setattr(application, "_crm_calendly_fetch_contact_appointments", lambda stored, contact: ([{
        "uri": "https://api.calendly.com/scheduled_events/EVENT1/invitees/INVITEE1",
        "event": "https://api.calendly.com/scheduled_events/EVENT1",
        "name": "Camille Martin",
        "email": "camille@example.com",
        "status": "active",
        "scheduled_event": {
            "uri": "https://api.calendly.com/scheduled_events/EVENT1",
            "name": "Appel découverte",
            "status": "active",
            "start_time": "2099-01-12T08:30:00Z",
            "end_time": "2099-01-12T09:00:00Z",
            "location": {"type": "outbound_call", "location": "+33600000000"},
        },
    }], {"method": "email", "processed_events": 1}))
    deliveries = []
    def capture_delivery(*args, **kwargs):
        entry = data["secretariat_demandes"][0]
        deliveries.append((entry.get("rdv_date"), entry.get("rdv_time"), entry.get("rdv_mode"), args[1]))
        return True
    monkeypatch.setattr(application, "send_email_html", capture_delivery)
    monkeypatch.setattr(application, "send_sms", lambda *args: True)

    response = client.post("/api/secretariat/demandes", json={
        "type": "formation", "formation": "APS", "prenom": "Camille",
        "nom": "Camille Martin", "email": "camille@example.com", "telephone": "0600000000",
    })

    assert response.status_code == 201
    contact = data["crm_contacts"][0]
    assert data["crm_calendly_appointments"][0]["contact_id"] == contact["id"]
    assert contact["statut"] == "RDV programmé"
    assert deliveries == [("12/01/2099", "09:30", "Appel téléphonique", "Formation APS à Puget-sur-Argens — prochaine session")]


def test_secretariat_ignores_past_and_non_phone_calendly_appointments(monkeypatch):
    data = {"crm_calendly_appointments": [
        {"contact_id": "crm-1", "status": "active", "start_time": "2020-01-01T10:00:00Z",
         "location": {"kind": "outbound_call"}},
        {"contact_id": "crm-1", "status": "active", "start_time": "2099-01-01T10:00:00Z",
         "location": {"kind": "zoom", "join_url": "https://example.test/video"}},
    ]}
    entry, contact = application._secretariat_preview_data(False)
    contact["id"] = "crm-1"
    application._secretariat_hydrate_appointment_from_crm(data, entry, contact)
    assert application._secretariat_rdv(entry) is None


def test_secretariat_france_travail_wish_is_not_described_as_pending():
    entry, _ = application._secretariat_preview_data(False)
    fallback = application._secretariat_email_fallback(entry)
    summary = " ".join(fallback["summary_paragraphs"])
    assert "possibilités de prise en charge par France Travail" in summary
    assert "en attente" not in summary


def test_secretariat_does_not_resend_templates_when_request_is_completed_twice(client, monkeypatch):
    data = dict(application.DEFAULT_DATA)
    data["secretariat_demandes"] = [{
        "id": "secretariat-1", "type": "formation", "formation": "APS",
        "nom": "Camille Martin", "telephone": "0600000000", "email": "camille@example.com",
        "statut": "RDV à prendre", "created_at": "2026-08-06T10:00:00+02:00", "date": "06/08/2026 10:00",
        "information_email_template_id": "mail-aps", "information_sms_template_id": "sms-aps",
    }]
    data["crm_contacts"] = [{"id": "crm-1", "prenom": "Camille", "nom": "Martin", "telephone": "0600000000", "formation": "APS", "source_secretariat_id": "secretariat-1", "activities": []}]
    data["crm_email_templates"] = [{"id": "mail-aps", "nom": "Informations APS", "sujet": "APS", "contenu": "Mail"}]
    data["crm_sms_templates"] = [{"id": "sms-aps", "nom": "Informations APS", "contenu": "SMS"}]
    monkeypatch.setattr(application, "load_data", lambda: data)
    monkeypatch.setattr(application, "save_data", lambda payload: None)
    monkeypatch.setattr(application, "creer_piste_salesforce", lambda payload: None)
    monkeypatch.setattr(application, "send_email_html", lambda *args: pytest.fail("email resent"))
    monkeypatch.setattr(application, "send_sms", lambda *args: pytest.fail("SMS resent"))

    response = client.post("/api/secretariat/demandes", json={
        "type": "formation", "formation": "APS", "nom": "Camille Martin",
        "email": "camille@example.com", "telephone": "0600000000", "statut": "Traité",
    })

    assert response.status_code == 201
    assert response.get_json()["messages"] == {"email": "already_sent", "sms": "already_sent"}


@pytest.mark.parametrize(("formation", "template_name"), [
    ("APS", "Informations APS"),
    ("A3P", "Informations A3P"),
    ("DESP_INIT", "Informations DESP"),
    ("DESP_VAE", "Informations DESP"),
    ("SSIAP", "Informations SSIAP"),
    ("VTC", "Informations VTC"),
    ("BTS_MOS", "Informations BTS MOS"),
])
def test_secretariat_matches_information_template_for_each_training(formation, template_name):
    expected = {"id": formation, "nom": template_name, "contenu": "Informations"}
    data = {"crm_email_templates": [expected]}

    assert application._secretariat_information_template(data, "email", formation) == expected


@pytest.mark.parametrize(("formation", "template_id"), [
    ("APS", "automatic-aps"),
    ("A3P", "automatic-a3p"),
    ("DESP_INIT", "automatic-desp-initial"),
    ("DESP_VAE", "automatic-desp-vae"),
    ("SSIAP", "automatic-ssiap1"),
    ("VTC", "automatic-vtc"),
    ("BTS_MOS", "automatic-secretariat-bts-mos"),
    ("BTS_MCO", "automatic-secretariat-bts-mco"),
    ("BTS_CI", "automatic-secretariat-bts-ci"),
    ("BTS_NDRC", "automatic-secretariat-bts-ndrc"),
    ("BTS_PI", "automatic-secretariat-bts-pi"),
    ("BTS_CG", "automatic-secretariat-bts-cg"),
])
def test_secretariat_has_automatic_fallback_email_for_every_training(formation, template_id):
    data = dict(application.DEFAULT_DATA)
    data["formation_sessions"] = {}
    entry = {
        "formation": formation,
        "prenom": "Camille",
        "formation_centre": "paris",
        "formation_session_label": "Session test",
    }

    template = application._secretariat_automatic_information_template(
        data, entry, {"prenom": "Camille"},
    )

    assert template["id"] == template_id
    assert template["sujet"]
    assert template["contenu"]
    assert "Le résumé de notre échange" not in template["contenu"]


def test_secretariat_api_rejects_unknown_request_type(client):
    response = client.post("/api/secretariat/demandes", json={"type": "inconnu"})

    assert response.status_code == 400


def test_secretariat_ai_uses_selected_training_context(client, monkeypatch):
    calls = []

    def fake_ai(system, user, max_tokens):
        calls.append((system, user, max_tokens))
        return "La formation dure 175 heures. Faites confirmer les prérequis par l'équipe."

    monkeypatch.setattr(application, "_crm_ai", fake_ai)
    monkeypatch.setattr(application, "_secretariat_website_context",
                        lambda formation, question: "Hébergement possible sur place.")
    response = client.post("/api/secretariat/assistant", json={
        "formation": "APS",
        "message": "Combien de temps dure la formation ?",
    })

    assert response.status_code == 200
    assert response.get_json()["ok"] is True
    assert "175 h" in calls[0][1]
    assert "N'invente jamais" in calls[0][0]


def test_secretariat_ai_rejects_unknown_training(client):
    response = client.post("/api/secretariat/assistant", json={
        "formation": "INCONNUE",
        "message": "Quel est le tarif ?",
    })

    assert response.status_code == 400


def test_secretariat_embeds_training_ai_directly_in_the_page(client, monkeypatch):
    monkeypatch.setattr(application, "load_data", lambda: dict(application.DEFAULT_DATA))
    response = client.get("/secretariat")

    assert response.status_code == 200
    assert "Poser une question sur cette formation à l’IA".encode() in response.data
    assert b'id="trainingAiForm"' in response.data
    assert b'id="trainingAiQuestion"' in response.data
    assert b'id="askTrainingAi"' in response.data
    assert b"/api/secretariat/formations/${encodeURIComponent(formation.value)}/ai/question" in response.data
    assert b"integraleacademy.com" in response.data


def test_secretariat_presents_the_open_training_sheet_before_dates_and_optional_ai(client, monkeypatch):
    monkeypatch.setattr(application, "load_data", lambda: dict(application.DEFAULT_DATA))
    response = client.get("/secretariat")

    assert response.status_code == 200
    body = response.data.decode()
    sheet = body.split('data-step="5" hidden>', 1)[1].split('data-step="6"', 1)[0]
    assert sheet.index('id="trainingTitle"') < sheet.index('id="trainingFacts"') < sheet.index('id="sessionTitle"')
    assert sheet.index('id="trainingAdmission"') < sheet.index('id="sessionTitle"') < sheet.index('<details')
    assert '<details class="embedded-ai" id="trainingAiPanel">' in sheet
    assert "https://www.integraleacademy.com/" in body


def test_secretariat_question_route_uses_a3p_data_and_conversation(client, monkeypatch):
    calls = []
    monkeypatch.setattr(application, "load_data", lambda: dict(application.DEFAULT_DATA))
    monkeypatch.setattr(application, "_crm_ai",
                        lambda system, user, max_tokens: calls.append((system, user)) or "Réponse fiable")
    monkeypatch.setattr(application, "_secretariat_website_context",
                        lambda formation, question: "Hébergement possible sur place.")

    response = client.post("/api/secretariat/formations/A3P/ai/question", json={
        "question": "Faut-il une autorisation du CNAPS pour entrer en formation ?",
        "conversation": [{"question": "Quel tarif ?", "answer": "4 200 € TTC"}],
    })

    assert response.status_code == 200
    assert response.get_json()["reply"] == "Réponse fiable"
    assert "4 200 € TTC" in calls[0][1]
    assert "328 h" in calls[0][1]
    assert "Présentiel" in calls[0][1]
    assert "CNAPS" in calls[0][1]
    assert "Hébergement possible sur place" in calls[0][1]
    assert "site officiel integraleacademy.com" in calls[0][0]
    assert "Cette information n’est pas disponible" in calls[0][0]


def test_secretariat_reads_relevant_information_from_official_website(monkeypatch):
    pages = {
        "https://www.integraleacademy.com/": "<html><body>Accueil Intégrale Academy</body></html>",
        "https://www.integraleacademy.com/formation-a3p": (
            "<html><body><h1>Formation A3P</h1><p>Un hébergement est disponible sur place.</p>"
            "<script>texte non visible</script></body></html>"
        ),
    }
    def visible_text(document):
        parser = application._SecretariatWebsiteTextParser()
        parser.feed(document)
        return " ".join(parser.parts)

    monkeypatch.setattr(application, "_secretariat_sitemap_urls",
                        lambda: ["https://www.integraleacademy.com/formation-a3p"])
    monkeypatch.setattr(application, "_secretariat_fetch_official_text",
                        lambda url: visible_text(pages[url]))

    context = application._secretariat_website_context("A3P", "Peut-on dormir sur place ?")

    assert "SOURCE : https://www.integraleacademy.com/formation-a3p" in context
    assert "Un hébergement est disponible sur place" in context
    assert "texte non visible" not in context


def test_secretariat_key_information_route_uses_server_context(client, monkeypatch):
    calls = []
    monkeypatch.setattr(application, "load_data", lambda: dict(application.DEFAULT_DATA))
    monkeypatch.setattr(application, "_crm_ai",
                        lambda system, user, max_tokens: calls.append(user) or "Synthèse A3P")
    monkeypatch.setattr(application, "_secretariat_website_context", lambda formation, question: "")

    response = client.post("/api/secretariat/formations/A3P/ai/key-information", json={
        "price": "1 €", "duration": "1 h",
    })

    assert response.status_code == 200
    assert response.get_json()["summary"] == "Synthèse A3P"
    assert "4 200 € TTC" in calls[0]
    assert '"price": "1 €"' not in calls[0]


def test_secretariat_request_summary_reformulates_details_with_training_context(client, monkeypatch):
    calls = []
    monkeypatch.setattr(application, "load_data", lambda: dict(application.DEFAULT_DATA))
    monkeypatch.setattr(
        application, "_crm_ai",
        lambda system, user, max_tokens: calls.append((system, user, max_tokens)) or "Résumé CRM final",
    )

    response = client.post("/api/secretariat/ai/request-summary", json={
        "type": "formation", "formation": "A3P", "nom": "Camille Martin",
        "cpf_consulte": "OUI", "rdv": "Calendly proposé",
        "summary": "Premier résumé", "precision": "veut commencer vite",
        "unexpected": "ne doit pas être transmis",
    })

    assert response.status_code == 200
    assert response.get_json()["summary"] == "Résumé CRM final"
    assert "Camille Martin" in calls[0][1]
    assert "Premier résumé" in calls[0][1]
    assert "veut commencer vite" in calls[0][1]
    assert "4 200 € TTC" in calls[0][1]
    assert "ne doit pas être transmis" not in calls[0][1]
    assert "N'invente aucune information" in calls[0][0]
    assert calls[0][2] == 700


def test_secretariat_request_summary_accepts_other_request_without_training(client, monkeypatch):
    monkeypatch.setattr(application, "_crm_ai", lambda system, user, max_tokens: "Demande administrative")

    response = client.post("/api/secretariat/ai/request-summary", json={
        "type": "autre", "rdv": "Non souhaité", "precision": "duplicata de facture",
    })

    assert response.status_code == 200
    assert response.get_json()["summary"] == "Demande administrative"


def test_secretariat_question_route_validates_input(client):
    too_long = client.post("/api/secretariat/formations/A3P/ai/question",
                           json={"question": "x" * 501})
    unknown = client.post("/api/secretariat/formations/UNKNOWN/ai/question",
                          json={"question": "Tarif ?"})

    assert too_long.status_code == 400
    assert unknown.status_code == 404


def test_secretariat_finds_existing_crm_contact_by_email_or_phone(client, monkeypatch):
    data = dict(application.DEFAULT_DATA)
    data["crm_contacts"] = [{
        "id": "crm-existing", "mail": "camille@example.com", "telephone": "06 01 02 03 04"
    }]
    monkeypatch.setattr(application, "load_data", lambda: data)

    by_email = client.post("/api/secretariat/crm-contact", json={"email": " CAMILLE@example.com "})
    by_phone = client.post("/api/secretariat/crm-contact", json={"telephone": "0601020304"})

    assert by_email.get_json() == {"contact_id": "crm-existing"}
    assert by_phone.get_json() == {"contact_id": "crm-existing"}


def test_new_caller_flow_creates_one_crm_lead(client, monkeypatch):
    data = dict(application.DEFAULT_DATA)
    data["secretariat_demandes"] = []
    data["crm_contacts"] = []
    monkeypatch.setattr(application, "load_data", lambda: data)
    monkeypatch.setattr(application, "save_data", lambda payload: None)
    monkeypatch.setattr(
        application, "_send_secretariat_information_messages", lambda *_: {},
    )
    salesforce_calls = []
    monkeypatch.setattr(application, "creer_piste_salesforce", salesforce_calls.append)

    response = client.post("/api/secretariat/demandes", json={
        "type": "formation", "formation": "VTC",
        "prenom": "Nadia", "nom_famille": "Durand", "nom": "Nadia Durand",
        "email": "nadia@example.com", "telephone": "0611223344",
        "cpf_consulte": "NON", "france_travail": "NON",
        "financement_perso": "NON", "identite_numerique": "NON",
        "devis": "NON", "formation_date_souhaitee": "Paris — Septembre 2026",
        "rdv": "Non souhaité", "notes": "Souhaite connaître les modalités VTC.",
    })

    assert response.status_code == 201
    assert len(data["crm_contacts"]) == 1
    assert response.get_json()["crm_contact_id"] == data["crm_contacts"][0]["id"]
    assert data["secretariat_demandes"][0]["type"] == "formation"
    assert data["secretariat_demandes"][0]["notes"] == (
        "Souhaite connaître les modalités VTC."
    )
    publication = data["crm_contacts"][0]["publications"][0]
    assert publication["texte"] == "Souhaite connaître les modalités VTC."
    assert publication["author"] == "Secrétariat"
    assert publication["source_secretariat_id"] == data["secretariat_demandes"][0]["id"]
    assert data["secretariat_demandes"][0]["crm_publication_id"] == publication["id"]
    assert len(salesforce_calls) == 1


def test_other_request_is_stored_without_creating_a_lead(client, monkeypatch):
    data = dict(application.DEFAULT_DATA)
    data["secretariat_demandes"] = []
    data["crm_contacts"] = []
    data["crm_inbound_requests"] = []
    monkeypatch.setattr(application, "load_data", lambda: data)
    monkeypatch.setattr(application, "save_data", lambda payload: None)
    salesforce_calls = []
    monkeypatch.setattr(application, "creer_piste_salesforce", salesforce_calls.append)

    response = client.post("/api/secretariat/demandes", json={
        "type": "autre", "prenom": "Nadia", "nom_famille": "Durand",
        "nom": "Nadia Durand", "email": "nadia@example.com",
        "telephone": "0611223344", "notes": "Souhaite un duplicata de facture.",
        "rdv": "Non souhaité",
    })

    assert response.status_code == 201
    assert response.get_json()["crm_contact_id"] is None
    assert len(data["secretariat_demandes"]) == 1
    assert data["secretariat_demandes"][0]["crm_contact_id"] == ""
    assert data["secretariat_demandes"][0]["callback_status"] == "pending"
    assert data["secretariat_demandes"][0]["callback_status_updated_at"]
    assert data["secretariat_demandes"][0]["statut"] == "À traiter"
    assert data["crm_contacts"] == []
    assert data["crm_inbound_requests"] == []
    assert salesforce_calls == []


def test_other_request_links_existing_lead_and_adds_activity(client, monkeypatch):
    contact = {
        "id": "crm-existing", "prenom": "Camille", "nom": "MARTIN",
        "mail": "camille@example.com", "telephone": "0601020304",
        "statut": "En cours", "activities": [],
    }
    data = dict(application.DEFAULT_DATA)
    data["secretariat_demandes"] = []
    data["crm_contacts"] = [contact]
    data["crm_inbound_requests"] = []
    monkeypatch.setattr(application, "load_data", lambda: data)
    monkeypatch.setattr(application, "save_data", lambda payload: None)
    salesforce_calls = []
    monkeypatch.setattr(application, "creer_piste_salesforce", salesforce_calls.append)

    response = client.post("/api/secretariat/demandes", json={
        "type": "autre", "prenom": "Camille", "nom_famille": "Martin",
        "nom": "Camille Martin", "email": "camille@example.com",
        "telephone": "0601020304", "crm_contact_id": "crm-existing",
        "notes": "Souhaite être rappelée au sujet de son dossier.",
        "rdv": "25/08/2026 à 14:30",
    })

    assert response.status_code == 201
    assert response.get_json()["crm_contact_id"] == "crm-existing"
    assert len(data["crm_contacts"]) == 1
    assert contact["statut"] == "En cours"
    assert data["secretariat_demandes"][0]["crm_contact_id"] == "crm-existing"
    assert data["crm_inbound_requests"] == []
    assert salesforce_calls == []
    activity = next(item for item in contact["activities"] if item["kind"] == "demande_rappel")
    assert any(item["kind"] == "email" and "Accusé de réception" in item["title"] for item in contact["activities"])
    assert activity["title"] == "Demande de rappel reçue"
    assert activity["callback_request_id"] == data["secretariat_demandes"][0]["id"]
    assert activity["callback_status"] == "pending"
    assert activity["callback_event"] == "received"
    assert "Demande :" in activity["detail"]
    assert "Souhaite être rappelée" in activity["detail"]
    assert "25/08/2026 à 14:30" in activity["detail"]
    assert activity["author"] == "Secrétariat"
    publication = contact["publications"][0]
    assert publication["texte"] == "Souhaite être rappelée au sujet de son dossier."
    assert publication["author"] == "Secrétariat"
    assert publication["source_secretariat_id"] == data["secretariat_demandes"][0]["id"]
    assert data["secretariat_demandes"][0]["crm_publication_id"] == publication["id"]


def test_secretariat_publication_is_idempotent_for_the_same_call():
    contact = {"id": "crm-existing", "publications": []}
    entry = {
        "id": "secretariat-1",
        "created_at": "2026-08-26T18:30:00+02:00",
        "notes": "Première précision.",
    }

    first = application._crm_ensure_secretariat_publication(contact, entry)
    entry["notes"] = "Précision corrigée."
    second = application._crm_ensure_secretariat_publication(contact, entry)

    assert second["id"] == first["id"]
    assert len(contact["publications"]) == 1
    assert contact["publications"][0]["texte"] == "Précision corrigée."
    assert contact["publications"][0]["author"] == "Secrétariat"


def test_secretariat_updates_existing_crm_contact_without_creating_lead(client, monkeypatch):
    contact = {
        "id": "crm-existing", "prenom": "Camille", "nom": "MARTIN",
        "mail": "camille@example.com", "telephone": "", "activities": [], "formulaire": {},
    }
    data = dict(application.DEFAULT_DATA)
    data["secretariat_demandes"] = []
    data["crm_contacts"] = [contact]
    monkeypatch.setattr(application, "load_data", lambda: data)
    monkeypatch.setattr(application, "save_data", lambda payload: None)
    salesforce_calls = []
    monkeypatch.setattr(application, "creer_piste_salesforce", salesforce_calls.append)

    response = client.post("/api/secretariat/demandes", json={
        "type": "formation", "formation": "APS", "prenom": "Camille",
        "nom_famille": "Martin", "nom": "Camille Martin",
        "email": "camille@example.com", "telephone": "0601020304",
        "crm_contact_id": "crm-existing", "rdv": "Calendly proposé",
    })

    assert response.status_code == 201
    assert len(data["crm_contacts"]) == 1
    assert salesforce_calls == []
    assert contact["telephone"] == "0601020304"
    entry = data["secretariat_demandes"][0]
    assert entry["crm_contact_id"] == contact["id"]
    assert entry["rdv"] == "Calendly proposé"
    assert any(activity["kind"] == "inbound_request" for activity in contact["activities"])
