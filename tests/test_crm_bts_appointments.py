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
HOST = 'https://api.calendly.com/users/admissions'
OTHER = 'https://api.calendly.com/users/other'
HOST_EMAIL = 'admissions@example.test'


@pytest.fixture(autouse=True)
def host_config(monkeypatch):
    monkeypatch.setenv('BTS_CALENDLY_AURELIE_URI', HOST)
    monkeypatch.setenv('BTS_CALENDLY_AURELIE_EMAIL', HOST_EMAIL)


def token(kind, value):
    return hmac.digest(KEY, f'{kind}\0{value}'.encode(), 'sha256').hex()


def person(email='candidate@example.test', phone='33612345678'):
    return {'email': token('email', email), 'phone': token('phone', phone),
            'names': [token('name', 'camilledupont'), token('name', 'dupontcamille')]}


def appointment(**updates):
    return dict({'invitee_name': 'dupontcamille', 'invitee_email': 'candidate@example.test',
                 'invitee_phone': '33612345678', 'callback_checked': True,
                 'start_time': '2027-01-05T07:30:00Z', 'name': 'Entretien', 'host_name': 'Aurélie',
                 'cancel_url': 'private', 'host_email': HOST_EMAIL, 'contact_id': 'private',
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


@pytest.mark.parametrize('missing', ['BTS_CALENDLY_AURELIE_URI', 'BTS_CALENDLY_AURELIE_EMAIL'])
def test_missing_host_never_falls_back_to_team(monkeypatch, missing):
    monkeypatch.setenv('BTS_CALENDLY_READ_KEY', KEY.decode())
    monkeypatch.delenv(missing)
    app = Flask(__name__)
    register_bts_appointments(SimpleNamespace(app=app))
    assert send(app.test_client(), [person()]).status_code == 503


def test_only_aurelie_in_counts_history_and_review_flags(crm):
    client, data = crm
    data['crm_calendly_appointments'] = [
        appointment(host_email='other@example.test', name='BTS avec Aurélie'),
        appointment(host_email='', host_name='Aurélie'),
        appointment(host_email='other@example.test', identity_conflict=True),
        appointment(host_uri=OTHER, host_email=HOST_EMAIL, status='canceled'),
    ]
    assert send(client, [person()]).json['results'] == [{'events': [], 'verify': False}]
    data['crm_calendly_appointments'].extend([
        appointment(host_email='  ADMISSIONS@EXAMPLE.TEST ', name='À venir'),
        appointment(host_uri=HOST, name='Report', status='canceled', rescheduled=True),
    ])
    payload = send(client, [person()]).json
    assert payload['host_scope'] == 'aurelie'
    assert [row['title'] for row in payload['results'][0]['events']] == ['À venir', 'Report']
    assert payload['results'][0]['events'][1]['rescheduled']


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
    data['crm_calendly'].update(scope='user', user=OTHER)
    assert send(client, [person()]).json['coverage'] == 'offline'
    data['crm_calendly']['scope'] = 'organization'
    data['crm_calendly']['sync_complete'] = False
    assert send(client, [person()]).json['coverage'] == 'partial'
    data['crm_calendly'].clear()
    assert send(client, [person()]).json['coverage'] == 'offline'


def test_supplement_does_not_duplicate_crm_or_override_conflict(crm, monkeypatch):
    from crm_bts_calendly_history import CalendlyHistory
    client, data = crm
    data['crm_calendly']['sync_complete'] = False
    data['crm_calendly_appointments'] = [
        appointment(event_uri='one', response_status='answered'),
        appointment(event_uri='two', identity_conflict=True),
    ]
    def read(self, secret, state, email, address):
        records = [dict(event_uri=uri, start_time='2025-03-21T11:00:00Z', host_uri=HOST,
                        phone_hash='', name_hash=token('name', 'camilledupont'), name=uri)
                   for uri in ('one', 'two', 'older')]
        records.append(dict(records[-1], host_uri=OTHER, event_uri='outside', name='outside'))
        return 'ready', records
    monkeypatch.setattr(CalendlyHistory, 'request', read)
    response = send(client, [person()])
    assert response.json['coverage'] == 'ready'
    result = response.json['results'][0]
    assert result['verify'] is True
    assert [row['title'] for row in result['events']] == ['Entretien', 'older']
    assert result['events'][0]['response'] == 'answered'


def test_background_cache_exact_email_pagination_and_read_only(monkeypatch):
    from crm_bts_calendly_history import CalendlyHistory
    monkeypatch.setattr('crm_bts_calendly_history.time.sleep', lambda _: None)
    addresses = []
    def api(method, path, *, params, timeout):
        assert method == 'GET' and timeout == 6
        if path == '/scheduled_events':
            addresses.append(params['invitee_email'])
            assert params['organization'] == 'org'
            assert params['user'] == HOST
            if not params.get('page_token'):
                return {'collection': [
                    {'uri': 'other', 'event_memberships': [{'user': OTHER, 'user_name': 'Aurélie'}]},
                    {'uri': 'unknown', 'event_memberships': []},
                ], 'pagination': {'next_page_token': 'cursor'}}
            return {'collection': [{'uri': 'event', 'start_time': '2025-03-21T11:00:00Z', 'name': 'BTS',
                                    'event_memberships': [{'user': OTHER, 'user_name': 'Autre'},
                                                          {'user': HOST, 'user_name': 'Aurélie'}]}]}
        assert path == '/scheduled_events/event/invitees'
        return {'collection': [{'email': 'unrelated@example.org', 'name': 'wrong'},
                               {'email': params['email'], 'name': 'CamilleDupont',
                                'status': 'canceled', 'rescheduled': True}]}
    legacy = SimpleNamespace(_calendly_request=api, _calendly_token=lambda: True, app=Flask(__name__),
                             _calendly_resource_uuid=lambda uri, kind: uri,
                             _crm_normalize_email=str.lower, _crm_normalize_name=str.lower,
                             _crm_calendly_payload_phone=lambda item: '', _crm_normalize_phone=str)
    reader = CalendlyHistory(legacy)
    args = (KEY, {'organization': 'org'}, person()['email'])
    assert reader.request(*args)[0] == 'missing'
    assert reader.request(*args, 'wrong@example.test')[0] == 'partial'
    assert not addresses
    assert reader.request(*args, 'candidate@example.test')[0] == 'checking'
    reader.jobs.join()
    status, records = reader.request(*args)
    assert status == 'ready' and len(records) == 1
    assert records[0]['host_uri'] == HOST and records[0]['host_name'] == 'Aurélie'
    assert records[0]['name_hash'] == person()['names'][0] and records[0]['rescheduled']
    assert '@' not in repr(reader.cache)
    assert addresses == ['candidate@example.test'] * 2


def test_partial_history_fails_closed(crm, monkeypatch):
    from crm_bts_calendly_history import CalendlyHistory
    client, data = crm
    data['crm_calendly']['sync_complete'] = False
    data['crm_calendly_appointments'] = []
    for state, flag in [('partial', 'incomplete'), ('checking', 'checking')]:
        monkeypatch.setattr(CalendlyHistory, 'request', lambda *args: (state, []))
        assert send(client, [person()]).json['results'][0][flag] is True
