"""Follow the quote button as an email recipient, with no CRM authentication."""
import json
import re
from urllib.parse import urlsplit
from unittest.mock import Mock

import pytest

import app as crm


@pytest.fixture
def mailbox(tmp_path, monkeypatch):
    monkeypatch.setattr(crm, "DATA_FILE", str(tmp_path / "data.json"))
    monkeypatch.setitem(crm.app.config, "TESTING", True)
    monkeypatch.setitem(crm.app.config, "SESSION_COOKIE_SECURE", False)
    send = Mock(return_value=True)
    monkeypatch.setattr(crm, "send_email_html", send)
    client = crm.app.test_client()
    with client.session_transaction() as session:
        session["user_email"] = "clement@integraleacademy.com"
    models = client.get("/api/crm/templates").get_json()["automatic_email"]
    return client, send, {model["id"]: model for model in models}


def message(model):
    body = model["contenu"]
    for amount, variable in model["fee_variables"].items():
        body = body.replace(amount, variable)
    return dict(type="email", sujet=model["sujet"], contenu=body, template_id=model["id"])


def quote_link(html):
    link, = re.findall(r'<a href="([^"]+)"[^>]*>\s*Télécharger mon devis détaillé\s*</a>', html)
    assert "lien_devis" not in link
    return link


def public_page(link):
    url = urlsplit(link)
    response = crm.app.test_client().get(url.path)
    assert response.status_code == 200
    return response.get_data(as_text=True)


def test_manual_resend_reuses_the_form_quote_and_its_schedule(mailbox, monkeypatch):
    client, send, models = mailbox
    monkeypatch.setattr(crm, "creer_piste_salesforce", Mock())
    monkeypatch.setattr(crm, "envoyer_sms_demande_infos_formation", Mock(return_value=True))
    response = client.post("/demande-informations-formations", data={
        "accord_transmission": "sans_mesure", "prenom": "Lina", "nom": "Martin",
        "mail": "lina@example.org", "formation": "A3P", "centre": "cote_azur",
        "dates": "Du 19 janvier au 16 mars 2027", "cpf_montant": "1200",
    })
    assert response.status_code == 302
    original = quote_link(next(c.args[3] for c in send.call_args_list if c.args[0] == "lina@example.org"))
    data = crm.load_data()
    contact, = data["crm_contacts"]
    quote = next(q for q in data["demandes"] if q["id"] == contact["source_devis_id"])
    quote["echeancier_manuel"] = [{"date": "2027-01-05", "montant": "3050.00"}]
    crm.save_data(data)
    endpoint = f'/api/crm/contacts/{contact["id"]}/message'
    payload = message(models["automatic-a3p"])
    preview = client.post(endpoint + "-preview", json=payload).get_json()["html"]
    assert client.post(endpoint, data=payload, content_type="multipart/form-data").status_code == 200
    link = quote_link(send.call_args.args[3])
    assert link == quote_link(preview)
    assert urlsplit(link).path == urlsplit(original).path
    assert urlsplit(link).scheme == "https"
    assert crm.load_data()["demandes"] == data["demandes"]
    page = public_page(link)
    assert "LINA MARTIN" in page and "3050.00" in page and "Enregistrer en PDF" in page


@pytest.mark.parametrize("model_id,course,centre", [
    ("automatic-desp-vae", "DESP_VAE", "cote_azur"),
    ("automatic-a3p", "A3P", "cote_azur"),
    ("automatic-aps", "APS", "cote_azur"),
    ("automatic-ssiap1", "SSIAP", "cote_azur"),
    ("automatic-ssiap3", "SSIAP3", "cote_azur"),
    ("automatic-vtc", "VTC", "cote_azur"),
    ("automatic-desp-initial", "DESP_INIT", "cote_azur"),
    ("automatic-desp-initial-paris", "DESP_INIT", "paris"),
])
def test_model_example_and_new_recipient_quote(mailbox, model_id, course, centre):
    client, send, models = mailbox
    model = models[model_id]
    contact = client.post("/api/crm/contacts", json={
        "prenom": "Lina", "nom": "Martin", "mail": "lina@example.org",
        "formation": course, "lieu": centre,
    }).get_json()
    assert client.patch(f'/api/crm/contacts/{contact["id"]}', json={
        "dates_formation": "Du 1 mars au 20 avril 2027", "cpf_montant": "825",
    }).status_code == 200
    endpoint = f'/api/crm/contacts/{contact["id"]}/message'
    payload = message(model)
    before = crm.load_data()
    preview = client.post(endpoint + "-preview", json=payload).get_json()["html"]
    assert quote_link(preview) == model["quote_preview_url"]
    sample = public_page(model["quote_preview_url"])
    assert "None" not in sample and "EXEMPLE" in sample
    assert "Exemple de devis" in sample and "lina@example.org" not in sample
    assert crm.PLAN_FORMATIONS[course] in sample
    assert crm.load_data() == before and not send.called
    assert client.post(endpoint, json=payload).status_code == 200
    slug = {"DESP_INIT": "desp", "DESP_VAE": "desp", "SSIAP": "ssiap-1", "SSIAP3": "ssiap-3"}.get(course, course.lower())
    brochure = f"https://integraleacademy.com/documents/doubles-pages/brochure-{slug}-2027.pdf"
    for html in (model["contenu"], preview, send.call_args.args[3]):
        assert f'href="{brochure}"' in html
        assert "/dossiersfc" not in html and "programme-ssiap-3.pdf" not in html
    assert len(send.call_args.args) == 4 and not send.call_args.kwargs.get("attachments_paths")
    link = quote_link(send.call_args.args[3])
    assert urlsplit(link).scheme == "https" and urlsplit(link).path.startswith("/plan/")
    assert "lien_devis" not in send.call_args.args[2]
    page = public_page(link)
    assert "LINA MARTIN" in page and "lina@example.org" in page and "Exemple de devis" not in page
    assert crm.PLAN_FORMATIONS[course] in page and crm.FORMATION_CENTRES[centre] in page
    assert "Du 1 mars au 20 avril 2027" in page and "825 €" in page
    assert client.post(endpoint, json=payload).status_code == 200
    assert link == quote_link(send.call_args.args[3])
    quote, = crm.load_data()["demandes"]
    assert quote["quoted_fee_euros"] == crm.get_formation_tarif(course)


@pytest.mark.parametrize("course,slug", [
    ("A3P", "a3p"), ("APS", "aps"), ("SSIAP", "ssiap-1"), ("SSIAP3", "ssiap-3"),
    ("DESP_INIT", "desp"), ("DESP_VAE", "desp"), ("VTC", "vtc"),
])
def test_abandoned_form_links_and_confirmation_action(mailbox, course, slug):
    client, send, _ = mailbox
    url = f"https://integraleacademy.com/documents/doubles-pages/brochure-{slug}-2027.pdf"
    _, plain, body = crm._abandoned_training_email_content("Camille", course)
    assert url in plain and f'href="{url}"' in body
    receipt = client.get("/confirmation-demande-informations", query_string={"formation": course})
    # The VAE confirmation button opens the application, not the brochure.
    action = crm.DESP_VAE_START_URL if course == "DESP_VAE" else url
    assert f'href="{action}"' in receipt.get_data(as_text=True)
    assert not send.called


def test_group_sends_isolate_recipients_and_failed_sends_do_not_create_quotes(mailbox):
    client, send, models = mailbox
    data = crm.load_data()
    data["crm_contacts"] = [
        dict(id=name, prenom=name, nom="Test", mail=f"{name}@example.org", formation="A3P",
             activities=[], source_devis_id="stale") for name in ("Lea", "Sam")
    ]
    data["demandes"] = [dict(id="stale", nom="Test", prenom="Alice", mail="alice@example.org",
                             motif="Demande de devis détaillé", token_plan="someone-else",
                             details=json.dumps({"formation": "A3P"}))]
    crm.save_data(data)
    payload = message(models["automatic-a3p"])
    payload["contenu"] = payload["contenu"].replace("{{ lien_devis }}", "{{lien_devis}}")
    send.return_value = False
    assert client.post("/api/crm/contacts/Lea/message", json=payload).status_code == 502
    assert crm.load_data()["demandes"] == data["demandes"]
    send.return_value = True
    links = set()
    for name in ("Lea", "Sam"):
        assert client.post(f"/api/crm/contacts/{name}/message", json=payload).status_code == 200
        link = quote_link(send.call_args.args[3])
        assert "someone-else" not in link
        assert f"{name}@example.org" in public_page(link)
        links.add(link)
    assert len(links) == 2


def test_old_unresolved_link_offers_a_new_request_without_login(mailbox):
    response = crm.app.test_client().get("/crm/{{ lien_devis }}", follow_redirects=True)
    assert response.status_code == 200 and response.request.path == "/demande-informations-formations"
    assert "recevoir votre devis" in response.get_data(as_text=True)


def test_quote_link_survives_another_send_during_delivery(mailbox):
    client, send, models = mailbox
    records = [
        client.post("/api/crm/contacts", json={
            "prenom": first, "mail": f"{first}@example.org", "formation": "A3P",
        }).get_json() for first in ("Lina", "Paul")
    ]
    payload = message(models["automatic-a3p"])
    links = {}

    def deliver(recipient, subject, plain, html):
        links[recipient] = quote_link(html)
        if recipient == records[0]["mail"]:
            assert client.post(f'/api/crm/contacts/{records[1]["id"]}/message', json=payload).status_code == 200
        return True

    send.side_effect = deliver
    assert client.post(f'/api/crm/contacts/{records[0]["id"]}/message', json=payload).status_code == 200
    assert len(links) == 2
    for email, link in links.items():
        assert email in public_page(link)


def test_different_desp_centre_keeps_previous_quote_private_and_unchanged(mailbox):
    client, send, models = mailbox
    contact = client.post("/api/crm/contacts", json={
        "nom": "Martin", "prenom": "Lina", "mail": "lina@example.org", "formation": "DESP",
        "lieu": "Paris",
    }).get_json()
    assert client.patch(f'/api/crm/contacts/{contact["id"]}', json={
        "desp_type": "INITIAL", "dates_formation": "Du 9 novembre 2026 au 19 janvier 2027",
    }).status_code == 200
    endpoint = f'/api/crm/contacts/{contact["id"]}/message'
    for model_id in ("automatic-desp-initial-paris", "automatic-desp-initial"):
        assert client.post(endpoint, json=message(models[model_id])).status_code == 200
    paris, puget = [quote_link(c.args[3]) for c in send.call_args_list]
    assert paris != puget
    assert "Poissonnière" in public_page(paris) and "4300 €" in public_page(paris)
    assert "PUGET" in public_page(puget) and "4350 €" in public_page(puget)
    assert "4 350 € TTC" in send.call_args.args[3]
    assert crm.app.test_client().get("/plan/inconnu").status_code == 404


@pytest.mark.parametrize("variant,price", [("sans SST", 980), ("avec SST", 1230)])
def test_new_ssiap_quote_uses_the_same_session_option_as_the_email(mailbox, variant, price):
    client, send, models = mailbox
    contact = client.post("/api/crm/contacts", json={
        "nom": "Petit", "prenom": "Lucie", "mail": "lucie@example.org",
        "formation": "SSIAP 1", "lieu": "Côte d’Azur",
    }).get_json()
    endpoint = f'/api/crm/contacts/{contact["id"]}'
    assert client.patch(endpoint, json={
        "dates_formation": f"Du 15 au 26 février 2027 ({variant})"
    }).status_code == 200
    assert client.post(endpoint + "/message", json=message(models["automatic-ssiap1"])).status_code == 200
    body = send.call_args.args[3]
    assert crm._eur_display(price) in body
    page = public_page(quote_link(body))
    assert f"{price} €" in page
    assert ("avec formation SST incluse" in page) == (variant == "avec SST")
