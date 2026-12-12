from urllib.parse import urlsplit
import json
import re

import pytest

import app as application


FORM = "/demande-informations-formations"
HEADERS = {"Accept": "application/json"}


@pytest.fixture
def client(monkeypatch):
    store = {}
    monkeypatch.setattr(application, "load_data", lambda: store)
    monkeypatch.setattr(application, "save_data", lambda *_: None)
    monkeypatch.setattr(application, "creer_piste_salesforce", lambda *_: None)
    monkeypatch.setattr(application, "send_email_html", lambda *_: True)
    monkeypatch.setattr(application, "envoyer_sms_demande_infos_formation", lambda *_: True)
    monkeypatch.setattr(application, "get_upcoming_formation_sessions", lambda *args, **kwargs: {})
    return application.app.test_client()


def fields(**extra):
    return {"formation": "DESP_INIT", "souhaite_devis": "OUI", "mail": "test@example.invalid",
            "accord_transmission": "avec_mesure", "version_accord_mesure": application.TRAINING_ADS_NOTICE_VERSION,
            **extra}


@pytest.mark.parametrize("key", ["gclid", "wbraid", "gbraid"])
def test_only_confirmed_request_receives_one_ad_receipt(client, key):
    value = "Case_12+X=-"
    form = client.get(FORM + "?" + key + "=Case").text
    assert "googletagmanager.com" not in form and "training_ads_receipt" not in form
    res = client.post(FORM, data=fields(**{key: value}), headers=HEADERS)
    url = res.json["confirmation_url"]
    assert "ref=" in url and key not in url and "Case" not in url
    cookie = res.headers.get("Set-Cookie", "")
    assert "HttpOnly" in cookie and "Secure" in cookie and "Max-Age=120" in cookie
    assert "training_ads_receipt" not in application.app.test_client().get(url).text
    assert "training_ads_receipt" not in client.get(url.replace("DESP_INIT", "APS")).text
    page = client.get(url)
    assert "training_ads_receipt" in page.text and "no-store" in page.headers["Cache-Control"]
    assert "test@example.invalid" not in page.text
    receipt = json.loads(re.search('id="ia-receipt" type="application/json">(.*?)</script>', page.text)[1])
    assert receipt == {"id": receipt["id"], "key": key, "value": value, "formation": "DESP_INIT"}
    assert receipt["id"] in urlsplit(url).query
    assert "training_ads_receipt" not in client.get(url).text


@pytest.mark.parametrize(("path", "data", "headers"), [
    ("?ia_ads=off", fields(gclid="A"), {}),
    ("", fields(gclid="A", accord_transmission="sans_mesure"), {}),
    ("", fields(gclid="A", version_accord_mesure="unknown"), {}),
    ("", fields(), {}),
    ("", fields(gclid="A"), {"Sec-GPC": "1"}),
    ("", fields(gclid="A"), {"DNT": "1"}),
    ("", fields(gclid="test@example.invalid"), {}),
])
def test_no_ad_receipt_without_valid_click_and_consent(client, path, data, headers):
    response = client.post(FORM + path, data=data, headers={**HEADERS, **headers})
    assert response.status_code == 200 and "ref=" not in response.json["confirmation_url"]
    assert "ia_ads_receipt" not in response.headers.get("Set-Cookie", "")
    assert "training_ads_receipt" not in client.get(response.json["confirmation_url"]).text


def test_off_form_does_not_offer_an_unavailable_option_or_measure_failure(client):
    page = client.get(FORM + "?ia_ads=off").text
    assert 'id="changeClickChoice"' not in page and 'value="sans_mesure"' in page
    assert "j’autorise Intégrale Academy à vérifier avec Google" not in page
    result = client.post(FORM, data=fields(gclid="A", accord_transmission=""), headers=HEADERS)
    assert result.status_code == 422 and "ia_ads_receipt" not in result.headers.get("Set-Cookie", "")
