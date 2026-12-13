import csv
import io
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Flask

import app as crm
import crm_google_ads as legacy_ads
import crm_google_data_manager as dm

NOW = datetime(2026, 12, 12, 11, 45, 50, tzinfo=timezone.utc)
PAGE = "/admin/google-ads"


@pytest.fixture(autouse=True)
def configured(monkeypatch):
    monkeypatch.setenv("GOOGLE_ADS_DM_KEY", secrets.token_hex(32))


def sale(key="gclid", now=NOW, **overrides):
    choice = {key: "Case_12+X=-"}
    return {
        "id": "test-internal-id", "nom": "Private Applicant", "mail": "private@example.invalid",
        "telephone": "0600000000", "statut": "Converti", "prix_vente": "1 720,50 €",
        "converted_at": now.isoformat(), "status_changed_at": now.isoformat(),
        "training_request_ads_click": choice,
        "training_ads_permission": {**choice, "version_accord_mesure": crm.TRAINING_ADS_NOTICE_VERSION,
            "accord_mesure_google_ads": "oui", "accord_transmission": "oui",
            "mesure_clic_acceptee_le": (now - timedelta(days=1)).isoformat()},
        **overrides,
    }


@pytest.mark.parametrize("key", ["gclid", "gbraid", "wbraid"])
def test_one_sale_remains_stable_across_imports_and_edits(key):
    c = sale(key)
    assert dm.record_sale(c, now=NOW)
    data = {"crm_contacts": [c, dict(c), None, sale()]}
    rows = list(dm.feed_rows(data, now=NOW))
    assert len(rows) == 1
    row = dict(zip(dm.COLUMNS, rows[0], strict=True))
    assert row[key.upper()] == "Case_12+X=-"
    assert sum(bool(row[field]) for field in ("GCLID", "GBRAID", "WBRAID")) == 1
    assert row["Conversion Date and Time"] == "2026-12-12T12:45:50+01:00"
    assert row["Conversion Value"] == "1720.50" and row["Conversion Currency"] == "EUR"
    assert row["Ad User Data"] == "GRANTED" and row["Ad Personalization"] == "DENIED"
    assert row["Record Type"] == "VENTE"
    assert all(c[k] not in str(rows) for k in ("nom", "mail", "telephone", "id"))
    c["prix_vente"] = "2120"
    assert not dm.record_sale(c, now=NOW)
    assert list(dm.feed_rows(data, now=NOW + timedelta(days=2))) == rows
    assert not list(dm.feed_rows(data, now=NOW + timedelta(days=91)))


@pytest.mark.parametrize("fields", [
    {"statut": "Nouveaux"}, {"converted_at": ""}, {"status_changed_at": "bad date"},
    {"converted_at": "2026-12-12T11:46:50+00:00"}, {"converted_at": "2025-01-03T08:03:00+01:00"},
    {"prix_vente": "0"}, {"prix_vente": ""}, {"prix_vente": None}, {"prix_vente": False},
    {"prix_vente": "-80"}, {"prix_vente": "99-300"}, {"prix_vente": "prix 1700"},
    {"prix_vente": float("inf")}, {"id": ""},
    {"training_request_ads_click": {}, "gclid": "legacy"}, {"training_ads_permission": {}},
    {"training_request_ads_click": {"gclid": "other"}}, {"google_ads_ad_user_data_consent": "DENIED"},
    {dm.STATE: {"status": "blocked", "blocked_reason": "configuration"}},
    {dm.STATE: {"status": "pending"}}, {dm.STATE: {"status": "sent"}},
])
def test_excludes_invalid_or_historical_records(fields):
    c = sale(**fields)
    assert not dm.record_sale(c, now=NOW)
    assert not list(dm.feed_rows({"crm_contacts": [c]}, now=NOW))


@pytest.mark.parametrize("changes", [
    {"accord_mesure_google_ads": "non"}, {"accord_transmission": "non"},
    {"version_accord_mesure": "2026-12-07.3"}, {"mesure_clic_acceptee_le": ""},
    {"mesure_clic_acceptee_le": (NOW - timedelta(days=91)).isoformat()},
    {"mesure_clic_acceptee_le": (NOW + timedelta(seconds=1)).isoformat()},
    {"source_secretariat": "1"},
])
def test_consent_rechecked_before_every_fetch(changes):
    c = sale()
    assert dm.record_sale(c, now=NOW)
    c["training_ads_permission"].update(changes)
    assert not list(dm.feed_rows({"crm_contacts": [c]}, now=NOW))


@pytest.mark.parametrize("click", ["=bad", "hello@example.invalid", "new", "IA_AUDIT_SANS_ENVOI", "x\r\ny"])
def test_click_cannot_be_substituted_after_sale(click):
    c = sale()
    dm.record_sale(c, now=NOW)
    c["training_request_ads_click"]["gclid"] = click
    c["training_ads_permission"]["gclid"] = click
    assert not list(dm.feed_rows({"crm_contacts": [c]}, now=NOW))


@pytest.fixture
def app():
    server = Flask(__name__, template_folder=str(Path(__file__).parents[1] / "templates"))
    server.secret_key = secrets.token_bytes(32)
    server.testing = True
    server.add_url_rule("/login", endpoint="login", view_func=lambda: "login")
    legacy = SimpleNamespace(
        app=server, current_user=lambda: {"role": "admin"}, login_required=crm.login_required,
        _load_data_snapshot=Mock(return_value={"crm_contacts": []}),
        _crm_activity=crm._crm_activity, save_data=Mock(), load_data=Mock(),
    )
    dm.register(legacy)
    legacy_ads.register_google_ads_offline_conversions(legacy)
    return legacy


def test_private_csv_needs_separate_credential_and_tls(app, monkeypatch):
    client = app.app.test_client()
    url = dm.ORIGIN + dm.PATH
    auth = (dm.USERNAME, dm._password())
    assert client.get(dm.PATH, auth=auth).status_code == 404
    assert client.get(url).status_code == 401
    assert client.get(url, auth=(dm.USERNAME, "bad")).status_code == 401
    assert client.get(url, auth=("wrong", auth[1])).status_code == 401
    app._load_data_snapshot.assert_not_called()
    empty = client.get(url, auth=auth)
    assert empty.status_code == 200 and empty.mimetype == "text/csv"
    reader = csv.DictReader(io.StringIO(empty.text))
    assert reader.fieldnames == list(dm.COLUMNS)
    marker, = reader
    assert {k: v for k, v in marker.items() if v != ""} == {
        "Record Type": "STRUCTURE", "Ad User Data": "DENIED", "Ad Personalization": "DENIED"
    }
    assert legacy_ads.offline_measurement_summary({"crm_contacts": []})["available"] == 0
    assert "no-store" in empty.headers["Cache-Control"]
    assert client.post(url, auth=auth).status_code == 405
    monkeypatch.delenv("GOOGLE_ADS_DM_KEY")
    assert client.get(url, auth=auth).status_code == 404


def test_admin_only_copy_action(app):
    client = app.app.test_client()
    url = dm.ORIGIN + PAGE
    assert client.get(url).status_code == 302
    with client.session_transaction(base_url=dm.ORIGIN) as session:
        session["user_email"] = "admin@example.invalid"
    page = client.get(url)
    assert page.status_code == 200 and dm.ACTION in page.text and dm._password() not in page.text
    assert all(field in page.text for field in ("Record Type", "VENTE", "STRUCTURE"))
    assert "no-store" in page.headers["Cache-Control"] and "DENY" == page.headers["X-Frame-Options"]
    assert client.post(url + "/copier").status_code == 403
    headers = {"Origin": "https://example.invalid", "X-CRM-Action": "copy"}
    assert client.post(url + "/copier", headers=headers).status_code == 403
    headers["Origin"] = dm.ORIGIN
    result = client.post(url + "/copier", headers=headers)
    assert result.json["password"] == dm._password()
    assert "no-store" in result.headers["Cache-Control"]
    app.current_user = lambda: {"role": "user"}
    assert client.get(url).status_code == 403
    assert client.post(url + "/copier", headers=headers).status_code == 403


def test_actual_form_to_convert_button_and_authenticated_import(app, monkeypatch):
    store = {"crm_contacts": [{dm.STATE: {"status": "blocked", "blocked_reason": "configuration"}}]}
    app._load_data_snapshot.return_value = store
    for name in ("load_data", "_load_data_snapshot"):
        monkeypatch.setattr(crm, name, lambda: store)
    monkeypatch.setattr(crm, "save_data", app.save_data)
    monkeypatch.setattr(crm, "_crm_activity", app._crm_activity)
    for name in ("creer_piste_salesforce", "send_email_html", "envoyer_sms_demande_infos_formation"):
        monkeypatch.setattr(crm, name, Mock(return_value=None))
    monkeypatch.setattr(crm, "get_upcoming_formation_sessions", lambda *a, **k: {})
    monkeypatch.setattr(legacy_ads.GoogleAdsUploader, "upload", Mock(side_effect=AssertionError))
    store["crm_contacts"][0]["id"] = "historical"
    crm_client = crm.app.test_client()
    form = {"formation": "VTC", "mail": "example@example.invalid", "gclid": "Synthetic_Test",
            "accord_transmission": "avec_mesure", "version_accord_mesure": crm.TRAINING_ADS_NOTICE_VERSION}
    res = crm_client.post("/demande-informations-formations", data=form, headers={"Accept":"application/json"})
    assert res.status_code == 200 and len(store["crm_contacts"]) == 2
    contact = next(c for c in store["crm_contacts"] if c.get("id") != "historical")
    contact["prix_vente"] = 1700
    assert not list(dm.feed_rows(store))
    monkeypatch.setitem(crm.USERS, "admin@example.invalid", {"role": "admin", "name": "Admin Test"})
    with crm_client.session_transaction() as session:
        session["user_email"] = "admin@example.invalid"
    url = "/api/crm/contacts/" + contact["id"] + "/convertir"
    assert crm_client.post(url).status_code == 200
    assert crm_client.post(url).status_code == 200
    result = app.app.test_client().get(dm.ORIGIN + dm.PATH, auth=(dm.USERNAME, dm._password()))
    rows = list(csv.DictReader(io.StringIO(result.text)))
    assert len(rows) == 1 and rows[0]["Conversion Value"] == "1700.00"
    assert rows[0]["Record Type"] == "VENTE"
    assert rows[0]["GCLID"] == "Synthetic_Test" and "example.invalid" not in result.text
    assert legacy_ads.offline_measurement_summary(store)["available"] == 1
    assert legacy_ads.offline_measurement_summary(store)["counts"]["blocked"] == 1
    legacy_ads.GoogleAdsUploader.upload.assert_not_called()
    app.load_data.assert_not_called()
    contact["statut"] = "Disqualifié"
    assert not list(dm.feed_rows(store))
    result = app.app.test_client().get(dm.ORIGIN + dm.PATH, auth=(dm.USERNAME, dm._password()))
    assert [r["Record Type"] for r in csv.DictReader(io.StringIO(result.text))] == ["STRUCTURE"]
    assert "Synthetic_Test" not in result.text
