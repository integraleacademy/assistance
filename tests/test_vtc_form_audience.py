import hashlib
import hmac
import json
import time
from unittest.mock import patch

import pytest
import app as application
import vtc_form_audience as counters


@pytest.fixture
def flow(tmp_path, monkeypatch):
    monkeypatch.setenv('VTC_FUNNEL_KEY', 'local-fixture-key')
    monkeypatch.setattr(application, 'DATA_DIR', str(tmp_path))
    store = {}
    monkeypatch.setattr(application, 'load_data', lambda: store)
    monkeypatch.setattr(application, '_load_data_snapshot', lambda: store)
    monkeypatch.setattr(application, 'save_data', lambda *_: None)
    monkeypatch.setattr(application, 'creer_piste_salesforce', lambda *_: None)
    monkeypatch.setattr(application, 'send_email_html', lambda *_: True)
    monkeypatch.setattr(application, 'envoyer_sms_demande_infos_formation', lambda *_: True)
    monkeypatch.setattr(application, 'get_upcoming_formation_sessions', lambda *args, **kwargs: {})
    key = 'local-fixture-key'
    value = f'{int(time.time())}.{"b" * 32}'
    ticket = value + '.' + hmac.new(key.encode(), ('vtc-form-v1:' + value).encode(), hashlib.sha256).hexdigest()
    return application.app.test_client(), ticket, {'Authorization':'Bearer ' + counters.read_token(key)}, store


def test_first_input_and_server_receipt_are_distinct_and_idempotent(flow):
    client, ticket, headers, store = flow
    start, summary = '/api/audience-vtc/commence', '/api/integrations/audience-vtc'
    form = '/demande-informations-formations'
    assert client.get(summary).status_code == 403
    assert client.get(form + '?formation=VTC').status_code == 200
    assert client.get('/confirmation-demande-informations?formation=VTC').status_code == 200
    assert client.get(summary, headers=headers).json['hours'] == []
    for _ in range(2): assert client.post(start, json={'ticket':ticket}).status_code == 204
    assert [r[1:] for r in client.get(summary, headers=headers).json['hours']] == [[1,0]]
    fields = {'formation':'VTC','souhaite_devis':'OUI','mail':'example@example.invalid','vtc_audience_ticket':ticket}
    assert client.post(form, data=fields, headers={'Accept':'application/json'}).status_code == 422
    assert [r[1:] for r in client.get(summary, headers=headers).json['hours']] == [[1,0]]
    fields['accord_transmission'] = 'sans_mesure'
    # The dashboard can recover a success from the durable CRM record after a local counter failure.
    with patch.object(counters, 'record', side_effect=application.sqlite3.OperationalError('local test')):
        assert client.post(form, data=fields, headers={'Accept':'application/json'}).status_code == 200
    assert client.post(form, data=fields, headers={'Accept':'application/json'}).status_code == 200
    for _ in range(2):
        report = client.get(summary, headers=headers)
        assert [r[1:] for r in report.json['hours']] == [[1,1]]
        assert ticket.encode() not in report.data and b'example@' not in report.data
    requests = [r for r in store['demandes'] if r.get('source') == 'demande_infos_formations']
    assert all('vtc_audience_ticket' not in json.loads(r['details']) for r in requests)


def test_exclusions_and_other_forms_do_not_create_stages(flow):
    client, ticket, headers, _ = flow
    start, summary = '/api/audience-vtc/commence','/api/integrations/audience-vtc'
    for h in [{'Dnt':'1'}, {'Sec-GPC':'1'}, {'User-Agent':'facebookexternalhit/1.1'}]:
        client.post(start, json={'ticket':ticket}, headers=h)
    client.post(start, json={'ticket':ticket[:-1]})
    fields = dict(formation='APS', souhaite_devis='OUI', accord_transmission='sans_mesure', vtc_audience_ticket=ticket)
    assert client.post('/demande-informations-formations', data=fields).status_code == 302
    fields['formation']='VTC'
    assert client.post('/demande-informations-formations?secretariat=1', data=fields).status_code == 302
    assert client.get(summary, headers=headers).json['hours'] == []
    assert client.post('/demande-informations-formations', data=fields).status_code == 302
    assert [r[1:] for r in client.get(summary, headers=headers).json['hours']] == [[1,1]]
