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


def signed_course(page, age=0):
    value = f'{int(time.time()) - age}.{"c" * 32}'
    signature = hmac.new(b'local-fixture-key', f'course-form-v1:{page}:{value}'.encode(), hashlib.sha256).hexdigest()
    return f'{page}.{value}.{signature}'


def test_course_input_receipt_recovery_and_separation(flow):
    client, _, headers, store = flow
    start, summary = '/api/audience-formations/commence', '/api/integrations/audience-vtc'
    form = '/demande-informations-formations'
    page = '/formations-securite/aps'
    ticket = signed_course(page)
    assert b'/api/audience-formations/commence' in client.get(form + '?formation=APS').data
    assert b'/api/audience-formations/commence' not in client.get(form + '?secretariat=1').data
    for _ in range(2):
        assert client.post(start, json={'ticket': ticket}).status_code == 204
    assert [r[2:] for r in client.get(summary, headers=headers).json['courses']['hours']] == [[1, 0]]
    fields = dict(formation='APS', souhaite_devis='OUI', course_audience_ticket=ticket, mail='test@example.invalid')
    assert client.post(form, data=fields, headers={'Accept': 'application/json'}).status_code == 422
    assert [r[2:] for r in client.get(summary, headers=headers).json['courses']['hours']] == [[1, 0]]
    fields['accord_transmission'] = 'sans_mesure'
    with patch.object(counters, 'record', side_effect=application.sqlite3.OperationalError('local test')):
        assert client.post(form, data=fields).status_code == 302
        assert client.post(form, data=fields).status_code == 302
    for _ in range(2):
        result = client.get(summary, headers=headers)
        assert result.json['hours'] == []
        assert [(r[0], *r[2:]) for r in result.json['courses']['hours']] == [(page, 1, 1)]
        assert b'example.invalid' not in result.data and b'cccccccc' not in result.data
    assert all('course_audience_ticket' not in r.get('details', '') for r in store['demandes'])
    # A general request started on another course page, with no first-input signal.
    fields['course_audience_ticket'] = signed_course('/bts/mos')
    assert client.post(form, data=fields).status_code == 302
    assert [(r[0], *r[2:]) for r in client.get(summary, headers=headers).json['courses']['hours']] == [
        ('/bts/mos', 1, 1), (page, 1, 1)]


def test_course_ticket_bound_to_source_and_privacy(flow):
    client, vtc, headers, _ = flow
    start, summary = '/api/audience-formations/commence', '/api/integrations/audience-vtc'
    ticket = signed_course('/dirigeant')
    for bad in [vtc, ticket.replace('/dirigeant', '/vaedirigeant'), signed_course('/vtc'), signed_course('/bts'),
                signed_course('/dirigeant', 8 * 86400), signed_course('/formations-securite/ssiap'), None]:
        client.post(start, json={'ticket': bad})
    for h in [{'Dnt': '1'}, {'Sec-GPC': '1'}, {'User-Agent': 'facebookexternalhit/1.1'}]:
        client.post(start, json={'ticket': ticket}, headers=h)
    fields = dict(formation='APS', souhaite_devis='OUI', accord_transmission='sans_mesure', course_audience_ticket=ticket)
    assert client.post('/demande-informations-formations?secretariat=1', data=fields).status_code == 302
    assert client.get(summary, headers=headers).json['courses']['hours'] == []
