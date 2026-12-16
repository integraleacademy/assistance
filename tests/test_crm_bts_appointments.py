"""Lecture seule, sans charger le stockage de production du CRM."""
from copy import deepcopy
import hmac
import json
import time
from types import SimpleNamespace

from flask import Flask
import pytest

from crm_bts_appointments import register_bts_appointments, SIGNING_CONTEXT


KEY = b'x' * 40
URL = '/api/integrations/bts-appointments'


def token(kind, value):
    return hmac.digest(KEY, f'{kind}\0{value}'.encode(), 'sha256').hex()


def person(email='candidate@example.test', phone='33612345678'):
    return {'email': token('email', email), 'phone': token('phone', phone),
            'names': [token('name', 'camilledupont'), token('name', 'dupontcamille')]}


def appointment(**updates):
    return dict({'invitee_name': 'dupontcamille', 'invitee_email': 'candidate@example.test',
                 'invitee_phone': '33612345678', 'callback_checked': True,
                 'start_time': '2027-01-05T07:30:00Z', 'name': 'Entretien', 'host_name': 'Équipe',
                 'cancel_url': 'private', 'host_email': 'private', 'contact_id': 'private',
                 'cancellation': {'reason': 'private'}}, **updates)


@pytest.fixture()
def crm(monkeypatch):
    monkeypatch.setenv('BTS_CALENDLY_READ_KEY', KEY.decode())
    snapshot = {'crm_calendly': {'webhook_uri': 'private', 'sync_complete': True},
                'crm_calendly_appointments': [appointment()]}
    app = Flask(__name__)
    legacy = SimpleNamespace(app=app, _load_data_snapshot=lambda: snapshot,
                             _crm_normalize_email=str.lower, _crm_normalize_name=str.lower,
                             _crm_normalize_phone=str,
                             _crm_calendly_display_owner=lambda item, owner: not item.get('identity_conflict'))
    register_bts_appointments(legacy)
    return app.test_client(), snapshot


def send(client, people, seconds_ago=0, key=KEY):
    raw = json.dumps({'ts': int(time.time()) - seconds_ago, 'people': people}).encode()
    return client.post(URL, data=raw, content_type='application/json', headers={
        'X-BTS-Signature': hmac.digest(key, SIGNING_CONTEXT + raw, 'sha256').hex()})


def test_refuse_unsigned_expired_and_malformed(crm, monkeypatch):
    client, _ = crm
    assert client.post(URL, json={'people': [person()]}).status_code == 401
    assert send(client, [person()], key=b'other').status_code == 401
    assert send(client, [person()], seconds_ago=150).status_code == 400
    assert send(client, [dict(person(), names=['guess'])]).status_code == 400
    assert send(client, [person()] * 201).status_code == 400
    monkeypatch.delenv('BTS_CALENDLY_READ_KEY')
    assert send(client, [person()]).status_code == 503


def test_read_only_and_minimal(crm):
    client, data = crm
    data['crm_calendly_appointments'] += [
        appointment(status='canceled', new_invitee='private', cancellation={'reason': 'private'}),
        appointment(name='private', invitee_name='another', invitee_phone='', invitee_email='another@example.test')]
    original = deepcopy(data)
    response = send(client, [person(), person('another-name@example.test', '33111111111')])
    assert response.status_code == 200 and 'no-store' in response.headers['Cache-Control']
    assert 'private' not in response.text and '@' not in response.text
    first, unrelated = response.json['results']
    assert len(first['events']) == 2 and not first['verify']
    assert first['events'][1]['canceled'] and first['events'][1]['rescheduled']
    assert not unrelated['events'] and not unrelated['verify']
    assert data == original


@pytest.mark.parametrize('changes,matched,review', [
    ({'invitee_email': 'other@example.test'}, True, False),
    ({'invitee_phone': '', 'callback_checked': False}, True, False),
    ({'identity_conflict': True}, False, True),
    ({'invitee_name': 'different'}, False, True),
    ({'invitee_name': '', 'callback_checked': False}, False, True),
    ({'invitee_name': ''}, True, False),
    ({'invitee_email': 'other@example.test', 'callback_checked': False}, False, False),
    ({'invitee_email': 'other@example.test', 'invitee_phone': ''}, False, False),
])
def test_identity(crm, changes, matched, review):
    client, data = crm
    data['crm_calendly_appointments'] = [appointment(**changes)]
    record = send(client, [person()]).json['results'][0]
    assert bool(record['events']) is matched
    assert record['verify'] is review


def test_coverage(crm):
    client, data = crm
    assert send(client, [person()]).json['coverage'] == 'ready'
    data['crm_calendly']['sync_complete'] = False
    assert send(client, [person()]).json['coverage'] == 'partial'
    data['crm_calendly'].clear()
    assert send(client, [person()]).json['coverage'] == 'offline'
