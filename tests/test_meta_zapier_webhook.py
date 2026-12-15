import re

import pytest

from booking_sms_helpers import booking_destination
import app as application


ENDPOINT = "/api/integrations/meta/zapier-leads"
SECRET = "test-webhook-secret"


def setup_client(tmp_path, monkeypatch):
    monkeypatch.setattr(application, "DATA_FILE", str(tmp_path / "data.json"))
    monkeypatch.setenv("ZAPIER_META_WEBHOOK_SECRET", SECRET)
    monkeypatch.setattr(application, "creer_piste_salesforce", lambda payload: None)
    monkeypatch.setattr(application, "send_email_html", lambda *args: True)
    monkeypatch.setattr(application, "send_sms", lambda *args: True)
    application.app.config.update(TESTING=True)
    return application.app.test_client()


def post(client, payload, secret=SECRET):
    headers = {"X-Zapier-Secret": secret} if secret is not None else {}
    return client.post(ENDPOINT, json=payload, headers=headers)


def lead(**values):
    payload = {
        "leadgen_id": "meta-1", "created_time": "2026-08-10T12:00:00+0000",
        "Full Name": "Lina Martin", "Email": "LINA@Example.FR",
        "Phone Number": "+33 6 12 34 56 78", "Form Name": "Formation APS",
        "Campaign Name": "Rentrée", "Ad Name": "Vidéo 1",
    }
    payload.update(values)
    return payload


@pytest.mark.parametrize(("identity", "expected"), [
    ({"Prénom": "Éloïse Marie", "Nom complet": "Eloïse Marie de la Tour"},
     ("Éloïse Marie", "de la Tour")),
    ({"Nom de famille": "de la Tour", "nom_complet": "Éloïse Marie DE LA TOUR"},
     ("Éloïse Marie", "de la Tour")),
    ({"first_name": "Camille", "last_name": "Morel", "full_name": "Autre Personne"},
     ("Camille", "Morel")),
    ({"prénom": "Camille", "nom_complet": "Camilla Morel"}, ("Camille", "")),
    ({"prénom": "Li Na", "nom_complet": "Lin A Leroy"}, ("Li Na", "")),
    ({"prénom": "-", "nom_complet": "? Leroy"}, ("-", "")),
    ({"prénom": "Camille", "nom_complet": "Camille ?"}, ("Camille", "")),
    ({"nom_complet": "Morel"}, ("Morel", "")),
])
def test_meta_completes_only_names_supported_by_the_full_name(identity, expected):
    fields, _ = application._parse_meta_lead_payload(identity)
    assert (fields.get("first_name", ""), fields.get("last_name", "")) == expected


def test_french_family_name_reaches_the_crm_and_salesforce(tmp_path, monkeypatch):
    client = setup_client(tmp_path, monkeypatch)
    sent = []
    monkeypatch.setattr(application, "creer_piste_salesforce", sent.append)
    payload = {
        "leadgen_id": "identity-example", "form_id": "2316311965770128",
        "email": "camille@example.test",
        "field_data": [
            {"name": "prénom", "values": ["Camille"]},
            {"name": "raw_nom_de_famille", "values": ["Morel"]},
        ],
    }
    assert post(client, payload).status_code == 201
    data = application.load_data()
    contact = data["crm_contacts"][0]
    assert (contact["prenom"], contact["nom"]) == ("Camille", "MOREL")
    assert (sent[0]["prenom"], sent[0]["nom"]) == ("Camille", "Morel")
    submission = data["crm_meta_lead_submissions"][0]
    assert submission["raw_payload"] == payload
    assert submission["custom_answers"] == {}


@pytest.mark.parametrize("raw_first", [True, False])
@pytest.mark.parametrize("nested", [True, False])
def test_readable_meta_family_name_takes_priority_across_answers(raw_first, nested):
    raw = ("raw_nom_de_famille", "Ancien")
    readable = ("last_name", "Corrigé")
    first, second = (raw, readable) if raw_first else (readable, raw)
    if nested:
        payload = {"data": {first[0]: first[1]}, second[0]: second[1]}
    else:
        payload = {"field_data": [
            {"name": key, "values": [value]} for key, value in (first, second)
        ]}
    fields, answers = application._parse_meta_lead_payload(payload)
    assert fields["last_name"] == "Corrigé"
    assert answers == {}


def test_raw_phone_stays_in_meta_answer_history():
    phone = "+33 6 00 00 00 00"
    payload = {"field_data": [{"name": "raw_phone_number", "values": [phone]}]}
    fields, answers = application._parse_meta_lead_payload(payload)
    assert fields["phone_number"] == phone
    assert answers == {"raw_phone_number": [phone]}
    assert {"question": "raw_phone_number", "answer": phone} in application._meta_answer_rows(fields, answers)


def test_meta_backfill_recovers_only_a_missing_name_from_the_saved_form():
    contact = {"id": "example", "origine": "META", "prenom": "Camille", "nom": ""}
    data = {
        "crm_contacts": [contact],
        "crm_meta_lead_submissions": [{
            "contact_id": "example", "received_at": "2026-11-15T10:00:00+01:00",
            "raw_payload": {"prénom": "Camille", "nom_de_famille": "Morel"},
        }],
    }
    application._crm_backfill_meta_submissions(data)
    assert contact["nom"] == "MOREL"
    assert application._crm_backfill_meta_submissions(data) is False
    contact["nom"] = "NOM CORRIGÉ"
    application._crm_backfill_meta_submissions(data)
    assert contact["nom"] == "NOM CORRIGÉ"


def test_secret_is_required_and_compared(tmp_path, monkeypatch):
    client = setup_client(tmp_path, monkeypatch)
    assert post(client, lead(), secret=None).status_code == 403
    wrong = post(client, lead(), secret="incorrect")
    assert wrong.status_code == 403
    assert wrong.get_json() == {"success": False, "error": "unauthorized"}
    assert post(client, lead()).status_code == 201


def test_new_lead_creates_contact_submission_notification_and_custom_answers(tmp_path, monkeypatch):
    client = setup_client(tmp_path, monkeypatch)
    payload = lead(field_data=[
        {"name": "formation", "values": ["APS"]},
        {"name": "Avez-vous une carte professionnelle ?", "values": ["Oui"]},
    ])
    response = post(client, payload)
    assert response.status_code == 201 and response.get_json()["result"] == "created"
    data = application.load_data()
    contact = data["crm_contacts"][0]
    assert contact["statut"] == "Nouveaux" and contact["origine"] == "META"
    assert contact["source_detail"] == "Facebook / Instagram Lead Ads"
    assert contact["formation"] == "A3P"
    assert contact["lieu"] == "Côte d’Azur"
    assert contact["meta_answers"] == [
        {"question": "Avez-vous une carte professionnelle ?", "answer": "Oui",
         "received_at": contact["received_at"]},
        {"question": "Formation souhaitée", "answer": "APS",
         "received_at": contact["received_at"]},
    ]
    assert len(data["crm_notifications"]) == 1
    submission = data["crm_meta_lead_submissions"][0]
    assert submission["raw_payload"] == payload
    assert submission["custom_answers"]["Avez-vous une carte professionnelle ?"] == ["Oui"]
    assert submission["mapped_fields"]["formation"] == "A3P"
    assert submission["mapped_fields"]["lieu"] == "Côte d’Azur"
    assert submission["mapped_fields"]["carte_pro"] == "OUI"
    assert any(
        "Formation APS" in activity.get("detail", "")
        for activity in contact["activities"]
    )


def test_new_meta_lead_creates_exactly_one_salesforce_prospect(tmp_path, monkeypatch):
    client = setup_client(tmp_path, monkeypatch)
    salesforce_payloads = []
    monkeypatch.setattr(application, "creer_piste_salesforce", salesforce_payloads.append)
    payload = lead(**{
        "leadgen_id": "meta-salesforce-1",
        "Quelle formation souhaitez-vous ?": "Agent de Prévention et de Sécurité (APS)",
        "Dans quel centre souhaitez-vous suivre la formation ?": "Puget-sur-Argens (Côte d'Azur)",
        "Quelles dates de formation souhaitez-vous ?": "7 septembre au 9 octobre 2026",
        "Avez-vous consulté votre compte CPF ?": "Oui",
        "Quel montant avez-vous sur votre CPF ?": "1 250 €",
        "Souhaitez-vous un financement France Travail ?": "Oui",
        "Avez-vous une carte professionnelle CNAPS ?": "Non",
    })

    first = post(client, payload)
    duplicate = post(client, payload)

    assert first.status_code == 201 and first.get_json()["result"] == "created"
    assert duplicate.status_code == 200 and duplicate.get_json()["result"] == "already_processed"
    assert len(salesforce_payloads) == 1
    salesforce = salesforce_payloads[0]
    assert salesforce["source_formulaire"] == "meta-zapier-leads"
    assert salesforce["meta_lead_id"] == "meta-salesforce-1"
    assert salesforce["origine"] == "META"
    assert salesforce["formation"] == "A3P"
    assert salesforce["centre"] == "cote_azur"
    assert salesforce["cpf_consulte"] == "OUI"
    assert salesforce["cpf_montant"] == "1250.00"
    assert salesforce["france_travail"] == "OUI"
    assert salesforce["cnaps_ok"] == "NON"
    assert "Identifiant Meta : meta-salesforce-1" in salesforce["infos_complementaires"]
    assert "Réponses au formulaire" in salesforce["infos_complementaires"]


def test_meta_salesforce_payload_maps_all_supported_crm_training_labels():
    cases = (
        ({"formation": "APS"}, "APS"),
        ({"formation": "A3P"}, "A3P"),
        ({"formation": "SSIAP 1"}, "SSIAP"),
        ({"formation": "Chauffeur VTC"}, "VTC"),
        ({"formation": "DESP", "desp_type": "INITIAL"}, "DESP_INIT"),
        ({"formation": "DESP", "desp_type": "VAE"}, "DESP_VAE"),
    )
    for crm_values, expected in cases:
        salesforce = application._meta_salesforce_payload(
            "meta-mapping", {}, crm_values, [],
        )
        assert salesforce["formation"] == expected
        assert salesforce["nom"] == "Sans nom"


def test_new_a3p_meta_lead_receives_public_form_email_and_sms_without_quote(tmp_path, monkeypatch):
    client = setup_client(tmp_path, monkeypatch)
    emails, sms = [], []
    monkeypatch.setattr(
        application, "send_email_html",
        lambda *args: emails.append(args) or True,
    )
    monkeypatch.setattr(
        application, "send_sms",
        lambda *args: sms.append(args) or True,
    )
    payload = lead(**{
        "leadgen_id": "meta-a3p",
        "Quelle formation souhaitez-vous ?": "A3P – Bodyguard",
        "Dans quel centre souhaitez-vous suivre la formation ?": "Paris",
        "Quelles dates de formation souhaitez-vous ?": "Septembre 2026",
    })

    response = post(client, payload)

    assert response.status_code == 201
    data = application.load_data()
    contact = data["crm_contacts"][0]
    submission = data["crm_meta_lead_submissions"][0]
    assert submission["automatic_delivery"] == {"email": True, "sms": True}
    assert data.get("demandes", []) == []
    assert not contact.get("source_devis_id")
    assert not contact.get("devis_url")
    assert emails[0][0] == "LINA@Example.FR"
    expected = application._a3p_information_email_content(
        "Lina", contact["dates_formation"], "cote_azur", "",
        include_phone_booking=False, prominent_phone_booking=True,
    )
    assert emails[0][1:] == expected
    assert "Télécharger mon devis détaillé" not in emails[0][3]
    assert "/plan/" not in emails[0][3]
    (number, message), = sms
    assert number == "+33 6 12 34 56 78"
    assert message.startswith("Bonjour Lina, c’est Cassandre d’Intégrale Academy.")
    assert "Agent de protection physique des personnes (A3P)" in message
    assert booking_destination(client, message).split("?")[0] == "https://calendly.com/integraleacademy/apr"
    titles = [activity["title"] for activity in contact["activities"]]
    assert "Devis détaillé créé" not in titles
    assert "E-mail automatique envoyé" in titles
    assert "SMS automatique envoyé" in titles


def test_unmapped_meta_lead_still_receives_a3p_email_and_sms(tmp_path, monkeypatch):
    client = setup_client(tmp_path, monkeypatch)
    emails, sms = [], []
    monkeypatch.setattr(
        application, "send_email_html",
        lambda *args: emails.append(args) or True,
    )
    monkeypatch.setattr(
        application, "send_sms",
        lambda *args: sms.append(args) or True,
    )
    payload = lead(**{
        "leadgen_id": "meta-a3p-unmapped",
        "Form Name": "Formulaire instantané",
        "Campaign Name": "Campagne recrutement",
        "Ad Name": "Vidéo recrutement",
    })

    response = post(client, payload)

    assert response.status_code == 201
    data = application.load_data()
    contact = data["crm_contacts"][0]
    submission = data["crm_meta_lead_submissions"][0]
    assert contact["formation"] == "A3P"
    assert contact["lieu"] == "Côte d’Azur"
    assert submission["automatic_delivery"] == {"email": True, "sms": True}
    assert emails and "A3P" in emails[0][1]
    (number, message), = sms
    assert number == "+33 6 12 34 56 78"
    assert message.startswith("Bonjour Lina, c’est Cassandre d’Intégrale Academy.")
    assert "Agent de protection physique des personnes (A3P)" in message
    assert booking_destination(client, message).split("?")[0] == "https://calendly.com/integraleacademy/apr"
    assert {activity["title"] for activity in contact["activities"]} >= {
        "E-mail automatique envoyé", "SMS automatique envoyé",
    }


@pytest.mark.parametrize("score,booking_allowed", [
    (0, False), (29, False), (30, True), (58, True), (100, True),
    (None, False), ("indisponible", False),
])
def test_every_meta_lead_gets_sms_booking_and_email_booking_starts_at_30(
        tmp_path, monkeypatch, score, booking_allowed):
    client = setup_client(tmp_path, monkeypatch)
    emails, sms = [], []
    monkeypatch.setattr(application, "send_email_html", lambda *args: emails.append(args) or True)
    monkeypatch.setattr(application, "send_sms", lambda *args: sms.append(args) or True)
    monkeypatch.setattr(application, "calculate_candidate_integration_score", lambda *args: {
        "score": score, "financial_score": 100 if not booking_allowed else 0,
    })

    response = post(client, lead())

    assert response.status_code == 201
    assert len(emails) == len(sms) == 1
    assert application.load_data()["crm_meta_lead_submissions"][0]["automatic_delivery"] == {
        "email": True, "sms": True,
    }
    for content in (emails[0][2], emails[0][3]):
        assert ("calendly.com/integraleacademy/apr" in content) is booking_allowed
        assert ("rendez-vous" in content.lower() or "rdv téléphonique" in content.lower()) is booking_allowed
        assert "score" not in content.lower()
    assert booking_destination(client, sms[0][1]).split("?")[0] == "https://calendly.com/integraleacademy/apr"
    assert "score" not in sms[0][1].lower()
    assert "Dossier de présentation" in emails[0][2]
    assert "4 250 € TTC" in emails[0][2]
    assert "formation" in sms[0][1]
    assert 'class="cover-art"' in emails[0][3]
    assert emails[0][3].count('class="fact" align="center"') == 3
    assert emails[0][3].count(application.TRAINING_GOOGLE_REVIEWS_URL) == 1
    assert application.TRAINING_GOOGLE_REVIEWS_URL in emails[0][2]
    assert "{phone_booking_html}" not in emails[0][3]
    assert "{prominent_phone_booking_html}" not in emails[0][3]
    for content in (emails[0][2], emails[0][3]):
        assert "chatgpt.com/g/" not in content and "IA Intégrale Academy" not in content
        assert ("Réserver un rendez-vous téléphonique" in content) is booking_allowed
        if booking_allowed:
            assert content.count("https://calendly.com/integraleacademy/apr") == 1
            assert content.index("Réserver un rendez-vous téléphonique") < content.index("Cette formation permet")
            visible_text = " ".join(re.sub(r"<[^>]+>", " ", content).split())
            assert (
                "Nous vous invitons à réserver un rendez-vous téléphonique avec un membre de notre équipe. "
                "Il vous présentera en détail notre formation et répondra à toutes vos questions."
            ) in visible_text
            assert "Pour préparer votre entrée en formation" not in content
    if booking_allowed:
        assert "France Travail" in emails[0][3]
        for topic in ("La formation", "Les dates", "Les tarifs", "Le financement"):
            assert topic in emails[0][3]
        assert "📞 Prochaine étape" not in emails[0][3]

    replay = post(client, lead())
    assert replay.status_code == 200
    assert replay.get_json()["result"] == "already_processed"
    assert len(emails) == len(sms) == 1


@pytest.mark.parametrize("answers,expected_score,booking_allowed", [
    ({"cpf": "OUI", "cpf_palier": "3000 à 4000 euros", "financement_ft": "OUI"}, 58, True),
    ({"cpf": "NON", "financement_ft": "OUI", "financement_perso_possible": "OUI"}, 40, True),
    ({"cpf": "NON", "financement_ft": "OUI", "financement_perso_possible": "NON"}, 2, False),
])
def test_booking_uses_the_actual_score_after_meta_answers_are_applied(
        tmp_path, monkeypatch, answers, expected_score, booking_allowed):
    client = setup_client(tmp_path, monkeypatch)
    emails, sms = [], []
    monkeypatch.setattr(application, "send_email_html", lambda *args: emails.append(args) or True)
    monkeypatch.setattr(application, "send_sms", lambda *args: sms.append(args) or True)

    response = post(client, lead(**answers))

    assert response.status_code == 201
    contact = application.load_data()["crm_contacts"][0]
    assert application.calculate_candidate_integration_score(contact)["score"] == expected_score
    assert ("calendly.com" in emails[0][3]) is booking_allowed
    assert booking_destination(client, sms[0][1]).split("?")[0] == "https://calendly.com/integraleacademy/apr"


def test_score_failure_does_not_prevent_meta_email_and_sms(tmp_path, monkeypatch):
    client = setup_client(tmp_path, monkeypatch)
    emails, sms = [], []
    monkeypatch.setattr(application, "send_email_html", lambda *args: emails.append(args) or True)
    monkeypatch.setattr(application, "send_sms", lambda *args: sms.append(args) or True)

    def unavailable(*args):
        raise RuntimeError("Scoring temporarily unavailable")

    monkeypatch.setattr(application, "calculate_candidate_integration_score", unavailable)
    assert post(client, lead()).status_code == 201
    assert len(emails) == len(sms) == 1
    assert "calendly.com" not in emails[0][3]
    assert booking_destination(client, sms[0][1]).split("?")[0] == "https://calendly.com/integraleacademy/apr"


def test_booking_recomputes_score_with_cached_cnaps_instead_of_stored_score(monkeypatch):
    calls = []
    contact = {"id": "meta-test", "formation": "A3P", "integration_score": {"score": 99}}
    snapshot = {"raw_status": "TRANSMIS"}
    monkeypatch.setattr(application, "calculate_candidate_integration_score", lambda c, s: (
        calls.append((c, s)) or {"score": 29}
    ))
    assert application._meta_phone_booking_allowed(contact, {
        "crm_cnaps_scoring_snapshots": {"meta-test": snapshot},
    }) is False
    assert calls == [(contact, snapshot)]


def test_public_a3p_information_keeps_booking_by_default(tmp_path, monkeypatch):
    setup_client(tmp_path, monkeypatch)
    default = application._a3p_information_email_content("Lina", "", "cote_azur", "")
    explicit = application._a3p_information_email_content(
        "Lina", "", "cote_azur", "", include_phone_booking=True,
    )
    assert default == explicit
    assert "calendly.com/integraleacademy/apr" in default[1]
    assert "calendly.com/integraleacademy/apr" in default[2]
    assert default[2].index("Dossier de présentation") < default[2].index("calendly.com/integraleacademy/apr")
    assert "Réserver un rendez-vous téléphonique" in default[2]
    assert "VOTRE RENDEZ-VOUS TÉLÉPHONIQUE" not in default[2]
    assert "calendly.com/integraleacademy/apr" in application.build_training_information_sms_text("A3P")


def test_failed_meta_a3p_deliveries_remain_visible_in_activity_journal(tmp_path, monkeypatch):
    client = setup_client(tmp_path, monkeypatch)
    monkeypatch.setattr(application, "send_email_html", lambda *args: False)
    monkeypatch.setattr(application, "send_sms", lambda *args: False)
    payload = lead(**{
        "leadgen_id": "meta-a3p-failed-delivery",
        "Quelle formation souhaitez-vous ?": "A3P – Bodyguard",
    })

    response = post(client, payload)

    assert response.status_code == 201
    data = application.load_data()
    contact = data["crm_contacts"][0]
    submission = data["crm_meta_lead_submissions"][0]
    assert submission["automatic_delivery"] == {"email": False, "sms": False}
    failures = [
        activity for activity in contact["activities"]
        if activity["title"].startswith("Échec")
    ]
    assert len(failures) == 2
    assert {activity["kind"] for activity in failures} == {"erreur"}
    javascript = open(
        application.app.root_path + "/static/crm.js", encoding="utf-8",
    ).read()
    assert "'calendly','erreur'" in javascript


def test_new_a3p_request_on_an_existing_contact_gets_one_sms_without_repeating_the_email(tmp_path, monkeypatch):
    client = setup_client(tmp_path, monkeypatch)
    data = application.load_data()
    data["crm_contacts"] = [{
        "id": "existing", "prenom": "Lina", "nom": "MARTIN",
        "mail": "lina@example.fr", "telephone": "+33612345678",
        "formation": "A3P", "activities": [],
    }]
    application.save_data(data)
    emails, messages = [], []
    monkeypatch.setattr(application, "send_email_html", lambda *args: emails.append(args) or True)
    monkeypatch.setattr(application, "send_sms", lambda *args: messages.append(args) or True)
    payload = lead()
    assert post(client, payload).get_json()["result"] == "attached"
    assert post(client, payload).get_json()["result"] == "already_processed"
    (phone, body), = messages
    assert not emails and phone == payload["Phone Number"]
    assert body.startswith("Bonjour Lina, c’est Cassandre d’Intégrale Academy.")
    assert booking_destination(client, body).split("?")[0] == "https://calendly.com/integraleacademy/apr"
    assert application.load_data()["crm_meta_lead_submissions"][0]["automatic_delivery"] == {"email": False, "sms": True}


def test_meta_questions_fill_training_session_funding_and_regulatory_fields(tmp_path, monkeypatch):
    client = setup_client(tmp_path, monkeypatch)
    payload = lead(**{
        "Quelle formation souhaitez-vous ?": "Agent de Prévention et de Sécurité (APS)",
        "Dans quel centre souhaitez-vous suivre la formation ?": "Puget-sur-Argens (Côte d'Azur)",
        "Quelles dates de formation souhaitez-vous ?": "7 septembre au 9 octobre 2026",
        "Avez-vous consulté votre compte CPF ?": "Oui",
        "Quel montant avez-vous sur votre CPF ?": "1 250 €",
        "Avez-vous créé votre identité numérique La Poste ?": "Pas encore",
        "Souhaitez-vous un financement France Travail ?": "Oui",
        "Êtes-vous inscrit à France Travail ?": "Oui, je suis déjà inscrit",
        "Avez-vous une carte professionnelle CNAPS ?": "Non",
    })

    response = post(client, payload)

    assert response.status_code == 201
    contact = application.load_data()["crm_contacts"][0]
    assert contact["formation"] == "A3P"
    assert contact["lieu"] == "Côte d’Azur"
    assert contact["dates_formation"] == "7 septembre au 9 octobre 2026"
    assert contact["cpf"] == "OUI"
    assert contact["cpf_montant"] == "1250.00"
    assert contact["identite_creation"] == "NON"
    assert contact["financement_ft"] == "OUI"
    assert contact["inscrit_ft"] == "OUI"
    assert contact["carte_pro"] == "NON"
    assert len(contact["meta_answers"]) >= 9


def test_meta_cpf_tier_is_kept_separate_from_the_exact_amount(tmp_path, monkeypatch):
    client = setup_client(tmp_path, monkeypatch)
    payload = lead(**{
        "leadgen_id": "meta-cpf-tier",
        "Avez-vous consulté votre compte CPF (Mon Compte Formation) ?": "Oui",
        "Quel montant exact est disponible sur votre CPF (Mon Compte Formation) ?":
            "1000-2000 euros",
    })

    response = post(client, payload)

    assert response.status_code == 201
    data = application.load_data()
    contact = data["crm_contacts"][0]
    submission = data["crm_meta_lead_submissions"][0]
    assert contact["cpf"] == "OUI"
    assert contact["cpf_palier"] == "1000-2000 euros"
    assert not contact.get("cpf_montant")
    assert submission["mapped_fields"]["cpf_palier"] == "1000-2000 euros"

    fields, custom_answers = application._parse_meta_lead_payload({
        "cpf_palier": "Plus de 4000 euros",
    })
    mapped, _ = application._meta_crm_payload(fields, custom_answers)
    assert mapped["cpf_palier"] == "Plus de 4000 euros"
    assert not mapped.get("cpf_montant")


def test_new_a3p_q5_to_q9_feed_the_universal_score(tmp_path, monkeypatch):
    client = setup_client(tmp_path, monkeypatch)
    salesforce_payloads = []
    monkeypatch.setattr(
        application, "creer_piste_salesforce", salesforce_payloads.append,
    )
    payload = lead(**{
        "leadgen_id": "meta-a3p-v5",
        "Souhaitez-vous suivre une formation officielle pour devenir Agent de Protection Physique des Personnes ?": "Oui",
        "Pouvez-vous suivre des cours, passer l’examen et rédiger en français sans difficulté ?": "Oui",
        "Pouvez-vous suivre 9 semaines de formation en présentiel à Puget-sur-Argens ?": "Oui",
        "Avant de poursuivre, confirmez-vous avoir pris connaissance du tarif de la formation, fixé à 4 200 € TTC ?": "Oui",
        "Avez-vous consulté votre compte CPF (Mon Compte Formation) ?": "Oui",
        "Quel montant exact est disponible sur votre CPF (Mon Compte Formation) ?": "1000-2000 euros",
        "Souhaitez-vous demander un financement à France Travail ?": "Oui",
        "Pourriez-vous payer personnellement la formation ? (en cas de refus de financement France Travail par exemple)": "Oui",
        "Avez-vous une carte professionnelle CNAPS en cours de validité ?": "Oui",
    })

    response = post(client, payload)

    assert response.status_code == 201
    contact = application.load_data()["crm_contacts"][0]
    assert contact["cpf"] == "OUI"
    assert contact["cpf_palier"] == "1000-2000 euros"
    assert contact["financement_ft"] == "OUI"
    assert contact["financement_perso_possible"] == "OUI"
    assert contact["carte_pro"] == "OUI"
    assert len(contact["meta_answers"]) >= 9
    score = application._crm_contact_response(contact)["integration_score"]
    assert score["version"] == 10
    assert score["cpf_amount_estimated"] is True
    assert score["cpf_amount_min_eur"] == 1000
    assert score["cpf_amount_max_eur"] == 2000
    assert score["regulatory_score"] == 100
    assert salesforce_payloads[0]["ft_refus_ok"] == "OUI"


def test_new_a3p_q1_to_q4_remain_visible_without_mapping_to_scoring_facts():
    questions = {
        "Souhaitez-vous suivre une formation officielle pour devenir Agent de Protection Physique des Personnes ?": "Oui",
        "Pouvez-vous suivre des cours, passer l’examen et rédiger en français sans difficulté ?": "Oui",
        "Pouvez-vous suivre 9 semaines de formation en présentiel à Puget-sur-Argens ?": "Oui",
        "Avant de poursuivre, confirmez-vous avoir pris connaissance du tarif de la formation, fixé à 4 200 € TTC ?": "Oui",
    }

    fields, custom_answers = application._parse_meta_lead_payload(questions)
    mapped, answer_rows = application._meta_crm_payload(fields, custom_answers)
    baseline, _ = application._meta_crm_payload({}, {})

    assert mapped == baseline
    assert len(answer_rows) == 4
    assert {row["question"] for row in answer_rows} == set(questions)


def test_nested_zapier_answers_and_form_name_fallback_are_supported(tmp_path, monkeypatch):
    client = setup_client(tmp_path, monkeypatch)
    payload = {
        "data": {
            "leadgen_id": "meta-nested",
            "Full Name": "Lina Martin",
            "Email": "lina@example.fr",
            "Form Name": "Demande formation SSIAP 1 - Côte d'Azur",
            "questions_and_answers": {
                "cpf_consulte": {"answer": "Oui"},
                "identite_numerique": {"value": "Non"},
                "mode de financement": {"values": ["CPF", "France Travail"]},
            },
        },
    }

    response = post(client, payload)

    assert response.status_code == 201
    contact = application.load_data()["crm_contacts"][0]
    assert contact["formation"] == "A3P"
    assert contact["lieu"] == "Côte d’Azur"
    assert contact["cpf"] == "OUI"
    assert contact["identite_creation"] == "NON"
    assert contact["financement_ft"] == "OUI"


def test_existing_meta_submissions_are_backfilled_without_overwriting_manual_values(tmp_path, monkeypatch):
    setup_client(tmp_path, monkeypatch)
    payload = lead(**{
        "Quelle formation souhaitez-vous ?": "APS",
        "Lieu de formation": "Puget-sur-Argens",
        "Avez-vous consulté votre compte CPF ?": "Oui",
    })
    data = application.load_data()
    data["crm_contacts"] = [{
        "id": "legacy-meta", "prenom": "Franck", "nom": "DENIOT",
        "mail": "franck@example.fr", "telephone": "0600000000",
        "formation": "APS", "lieu": "Paris", "cpf": "", "activities": [],
        "statut": "Nouveaux", "origine": "", "source": "META",
    }]
    data["crm_meta_lead_submissions"] = [{
        "meta_lead_id": "meta-legacy", "contact_id": "legacy-meta",
        "received_at": "2026-08-14T15:49:00+02:00", "raw_payload": payload,
        "custom_answers": {},
    }]

    changed, _ = application._crm_prepare_contacts(data)

    contact = data["crm_contacts"][0]
    assert changed is True
    assert contact["formation"] == "APS"
    assert contact["lieu"] == "Côte d’Azur"
    assert contact["origine"] == "META"
    assert contact["cpf"] == "OUI"
    assert any(row["question"] == "Avez-vous consulté votre compte CPF ?"
               for row in contact["meta_answers"])
    assert application._crm_prepare_contacts(data)[0] is False


def test_editing_meta_contact_preserves_origin_location_and_selected_training(tmp_path, monkeypatch):
    client = setup_client(tmp_path, monkeypatch)
    response = post(client, lead(leadgen_id="meta-edit-protection"))
    contact_id = response.get_json()["contact_id"]
    with client.session_transaction() as session:
        session["user_email"] = "clement@integraleacademy.com"

    updated = client.patch(
        f"/api/crm/contacts/{contact_id}",
        json={
            "commentaires": "Informations vérifiées par téléphone.",
            "origine": "",
            "formation": "Chauffeur VTC",
            "lieu": "Paris",
        },
    )

    assert updated.status_code == 200
    contact = updated.get_json()
    assert contact["commentaires"] == "Informations vérifiées par téléphone."
    assert contact["origine"] == "META"
    assert contact["formation"] == "Chauffeur VTC"
    assert contact["lieu"] == "Côte d’Azur"

    reloaded = client.get(f"/api/crm/contacts/{contact_id}")
    assert reloaded.status_code == 200
    assert reloaded.get_json()["formation"] == "Chauffeur VTC"

    unchanged = client.patch(
        f"/api/crm/contacts/{contact_id}",
        json={"commentaires": "Deuxième sauvegarde."},
    )
    assert unchanged.status_code == 200
    assert unchanged.get_json()["formation"] == "Chauffeur VTC"


def test_meta_backfill_keeps_the_latest_source_context_and_is_idempotent():
    data = {
        "crm_contacts": [{"id": "contact-1", "formation": "", "activities": []}],
        "crm_meta_lead_submissions": [
            {
                "contact_id": "contact-1", "received_at": "2026-08-14T15:00:00+02:00",
                "raw_payload": {"leadgen_id": "new", "Form Name": "APS - formulaire récent"},
            },
            {
                "contact_id": "contact-1", "received_at": "2026-08-01T10:00:00+02:00",
                "raw_payload": {"leadgen_id": "old", "Form Name": "A3P - ancien formulaire"},
            },
        ],
    }

    assert application._crm_backfill_meta_submissions(data) is True
    assert data["crm_contacts"][0]["formation"] == "A3P"
    assert data["crm_contacts"][0]["meta_source"]["form_name"] == "APS - formulaire récent"
    assert application._crm_backfill_meta_submissions(data) is False


def test_crm_ui_displays_every_original_meta_answer():
    javascript = open(application.app.root_path + "/static/crm.js", encoding="utf-8").read()
    stylesheet = open(application.app.root_path + "/static/crm.css", encoding="utf-8").read()

    assert "function metaAnswersSection(c)" in javascript
    assert "Réponses du formulaire META" in javascript
    assert '<details class="form-section section-meta">' in javascript
    assert '<details class="form-section section-meta" open>' not in javascript
    assert "rows.map(row=>" in javascript
    assert "originSelect.add(new Option('META','META'))" in javascript
    assert ".meta-answer-list" in stylesheet


@pytest.mark.parametrize(("existing_last", "full_name"), [
    ("DUPONT", "lina"), ("", "Lina Martin"), ("", "lina"),
])
def test_meta_first_name_alone_does_not_block_a_distinct_lead(
    tmp_path, monkeypatch, existing_last, full_name,
):
    client = setup_client(tmp_path, monkeypatch)
    original = {
        "id": "other", "prenom": "Lina", "nom": existing_last,
        "mail": "other@example.test", "telephone": "0700000001", "formation": "DESP",
        "statut": "Converti", "activities": [],
    }
    data = application.load_data()
    data["crm_contacts"] = [original]
    application.save_data(data)
    payload = lead(**{
        "Full Name": full_name, "form_id": "2316311965770128", "Form Name": "DESP_VIDEO_INITIALE_VAE",
        "Quel parcours souhaitez-vous étudier ?": "Formation initiale",
        "Où souhaiteriez-vous suivre votre formation ?": "À Paris.",
    })
    first = post(client, payload)
    assert first.status_code == 201
    new_id = first.json["contact_id"]
    assert new_id != original["id"]
    assert post(client, payload).json == {
        "success": True, "result": "already_processed", "contact_id": new_id,
    }
    saved = application.load_data()
    new, previous = saved["crm_contacts"]
    assert previous == original
    assert (new["id"], new["formation"], new["lieu"]) == (new_id, "DESP", "Paris")
    assert (new["mail"], new["telephone"]) == (payload["Email"], payload["Phone Number"])
    assert len(saved["crm_inbound_requests"]) == len(saved["crm_meta_lead_submissions"]) == 1


def test_meta_full_name_still_requires_review_when_coordinates_differ(tmp_path, monkeypatch):
    client = setup_client(tmp_path, monkeypatch)
    data = application.load_data()
    original = {
        "id": "other", "prenom": "Lína", "nom": "MARTIN", "formation": "APS",
        "mail": "other@example.test", "telephone": "0700000001", "activities": [],
    }
    data["crm_contacts"] = [original]
    application.save_data(data)
    response = post(client, lead())
    assert response.status_code == 400
    assert response.json["error"] == "Rapprochement CRM ambigu."
    assert application.load_data()["crm_contacts"] == [original]


def test_meta_first_name_only_attaches_to_matching_calendly_contact(tmp_path, monkeypatch):
    client = setup_client(tmp_path, monkeypatch)
    data = application.load_data()
    data["crm_contacts"] = [{
        "id": "appointment", "prenom": "Lina", "nom": "MARTIN", "formation": "DESP",
        "mail": "lina@example.fr", "telephone": "0612345678", "origine": "Calendly",
        "statut": "RDV programmé", "activities": [],
    }]
    application.save_data(data)
    response = post(client, lead(**{
        "Full Name": "lina", "form_id": "2316311965770128", "Form Name": "DESP_VIDEO_INITIALE_VAE",
    }))
    assert response.status_code == 200
    assert response.json == {"success": True, "result": "attached", "contact_id": "appointment"}
    contact, = application.load_data()["crm_contacts"]
    assert (contact["nom"], contact["statut"]) == ("MARTIN", "RDV programmé")


def test_email_match_is_case_insensitive_and_only_fills_empty_fields(tmp_path, monkeypatch):
    client = setup_client(tmp_path, monkeypatch)
    salesforce_payloads = []
    monkeypatch.setattr(application, "creer_piste_salesforce", salesforce_payloads.append)
    data = application.load_data()
    data["crm_contacts"] = [{
        "id": "existing", "prenom": "Lina", "nom": "MARTIN",
        "mail": "lina@example.fr", "telephone": "", "formation": "APS",
        "statut": "Converti", "origine": "Téléphone", "activities": [],
    }]
    application.save_data(data)
    response = post(client, lead())
    assert response.status_code == 200
    assert response.get_json() == {"success": True, "result": "attached", "contact_id": "existing"}
    contact = application.load_data()["crm_contacts"][0]
    assert contact["telephone"] == "+33 6 12 34 56 78"
    assert contact["statut"] == "Converti" and contact["origine"] == "Téléphone"
    assert salesforce_payloads == []


def test_phone_match_accepts_french_formats_without_name(tmp_path, monkeypatch):
    for index, incoming in enumerate(("06 12 34 56 78", "+33612345678")):
        client = setup_client(tmp_path / str(index), monkeypatch)
        data = application.load_data()
        data["crm_contacts"] = [{
            "id": "phone-contact", "prenom": "", "nom": "", "mail": "",
            "telephone": "+33 6 12 34 56 78", "activities": [],
        }]
        application.save_data(data)
        payload = {"lead_id": f"phone-{index}", "telephone": incoming}
        response = post(client, payload)
        assert response.status_code == 200
        assert response.get_json()["contact_id"] == "phone-contact"
        assert len(application.load_data()["crm_contacts"]) == 1


def test_identical_calls_are_idempotent(tmp_path, monkeypatch):
    client = setup_client(tmp_path, monkeypatch)
    first = post(client, lead())
    second = post(client, lead())
    assert first.status_code == 201 and second.status_code == 200
    assert second.get_json()["result"] == "already_processed"
    data = application.load_data()
    assert len(data["crm_contacts"]) == len(data["crm_meta_lead_submissions"]) == 1


def test_invalid_payload_returns_explicit_400(tmp_path, monkeypatch):
    client = setup_client(tmp_path, monkeypatch)
    missing_id = post(client, {"email": "test@example.fr"})
    assert missing_id.status_code == 400 and "Identifiant Meta manquant" in missing_id.get_json()["error"]
    missing_contact = post(client, {"leadgen_id": "meta-empty"})
    assert missing_contact.status_code == 400 and "téléphone" in missing_contact.get_json()["error"]
