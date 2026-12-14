"""Public form writes against the real JSON store, with all deliveries stubbed."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import Mock

import pytest

import app as crm


FORM = "/demande-informations-formations"
DRAFT = "/api" + FORM + "/autosave"
HEADERS = {"Accept": "application/json"}
FIELDS = {
    "draft_form_id": "draft-paris", "formation": "DESP_INIT", "centre": "paris",
    "nom": "Test", "prenom": "Camille", "mail": "test@example.invalid", "telephone": "0600000000",
    "souhaite_devis": "OUI", "accord_transmission": "sans_mesure",
}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(crm, "DATA_FILE", str(tmp_path / "data.json"))
    monkeypatch.setattr(crm, "DATA_DIR", str(tmp_path))
    monkeypatch.setitem(crm.app.config, "CRM_USE_PUBLIC_CALENDAR", False)
    monkeypatch.setattr(crm, "get_upcoming_formation_sessions", lambda *a, **k: {})
    for name in ("creer_piste_salesforce", "send_email_html", "envoyer_sms_demande_infos_formation",
                 "envoyer_mail_attribution_mohamed", "_declencher_relance_formulaire_abandonne"):
        monkeypatch.setattr(crm, name, Mock(return_value=True))
    return crm.app.test_client()


def submit(fields):
    return crm.app.test_client().post(FORM, data=fields, headers=HEADERS)


def test_draft_changes_during_submission(client, monkeypatch):
    draft = {"form_id": FIELDS["draft_form_id"], "fields": {"nom": "Test"}}
    assert client.post(DRAFT, json=draft).status_code == 204
    ready, resume = Event(), Event()
    quote = crm._new_training_quote

    def pause_before_commit(*args, **kwargs):
        ready.set()
        assert resume.wait(10)
        return quote(*args, **kwargs)

    monkeypatch.setattr(crm, "_new_training_quote", pause_before_commit)
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(submit, FIELDS)
        try:
            assert ready.wait(10)
            draft["fields"]["prenom"] = "Camille"
            assert client.post(DRAFT, json=draft).status_code == 204
            assert client.post(DRAFT, json={"form_id": "other", "fields": {"nom": "Autre"}}).status_code == 204
        finally:
            resume.set()
        result = pending.result(timeout=10)
    assert result.status_code == 200 and "DESP_INIT" in result.json["confirmation_url"]
    data = crm.load_data()
    assert [row["form_id"] for row in data["formulaires_abandonnes"]] == ["other"]
    assert len(data["crm_contacts"]) == 1
    assert len(data["demandes"]) == 2  # one request and its quote
    crm.creer_piste_salesforce.assert_called_once()


def test_retry_during_delivery_and_late_beacons(client):
    ready, resume = Event(), Event()
    fields = dict(FIELDS, souhaite_devis="NON", accord_transmission="avec_mesure",
                  version_accord_mesure=crm.TRAINING_ADS_NOTICE_VERSION, gclid="ExampleClick")

    def delay_delivery(*args):
        if ready.is_set():
            return True
        ready.set()
        assert resume.wait(10)
        return True

    crm.send_email_html.side_effect = delay_delivery
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(submit, fields)
        try:
            assert ready.wait(10)
            second = pool.submit(submit, fields).result(timeout=5)
            assert second.status_code == 200
            assert "ref=" not in second.json["confirmation_url"]
            for status in ("draft", "abandoned"):
                assert client.post(DRAFT, json={"form_id": fields["draft_form_id"],
                                               "status": status, "fields": fields}).status_code == 204
        finally:
            resume.set()
        result = first.result(timeout=10)
    assert result.status_code == 200 and "ref=" in result.json["confirmation_url"]
    data = crm.load_data()
    assert not data.get("formulaires_abandonnes")
    assert len(data["demandes"]) == 3  # request, callback, quote
    assert len(data["crm_inbound_requests"]) == 1
    for delivery in (crm.creer_piste_salesforce, crm.send_email_html, crm.envoyer_sms_demande_infos_formation,
                     crm.envoyer_mail_attribution_mohamed):
        delivery.assert_called_once()
    crm._declencher_relance_formulaire_abandonne.assert_not_called()


def test_real_failure_does_not_notify_or_consume_the_submission(client, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(crm, "save_data", Mock(side_effect=crm.UnreadableStore()))
        assert submit(dict(FIELDS, souhaite_devis="NON")).status_code == 503
    crm.creer_piste_salesforce.assert_not_called()
    crm.envoyer_mail_attribution_mohamed.assert_not_called()
    crm.send_email_html.assert_not_called()
    assert submit(FIELDS).status_code == 200
    assert submit(dict(FIELDS, prenom="Autre")).status_code == 409
    assert submit(dict(FIELDS, draft_form_id="another-form")).status_code == 200
    assert crm.creer_piste_salesforce.call_count == 2
