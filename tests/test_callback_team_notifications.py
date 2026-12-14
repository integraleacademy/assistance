import copy
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

import app as crm
import crm_callback_notifications as mail


AURELIE = 'aurelie@integraleacademy.com'
CASSANDRE = 'cassandre@integraleacademy.com'
CLEMENT = 'clement@integraleacademy.com'


@pytest.fixture
def desk(tmp_path, monkeypatch):
    monkeypatch.setattr(crm, 'DATA_FILE', str(tmp_path / 'crm.json'))
    crm.app.config.update(TESTING=True, SESSION_COOKIE_SECURE=False)
    crm.save_data(copy.deepcopy(crm.DEFAULT_DATA))
    monkeypatch.setattr(crm, '_crm_send_email_html', lambda *_: True)  # caller acknowledgement
    monkeypatch.setattr(crm, 'creer_piste_salesforce', lambda *_: None)
    monkeypatch.setattr(crm, '_send_secretariat_information_messages', lambda *_: {})
    monkeypatch.setattr(crm, '_secretariat_refresh_calendly_appointments', lambda *_: None)
    monkeypatch.setattr(crm, '_ensure_secretariat_quote', lambda *_: None)
    sent = []
    monkeypatch.setattr(crm, 'send_email_html', lambda *args: sent.append(args) or True)
    client = crm.app.test_client()
    with client.session_transaction() as session:
        session['user_email'] = CLEMENT
    return client, sent


def dispatch():
    with crm.app.app_context():
        mail.dispatch_pending(crm)


@pytest.mark.parametrize(('owner', 'expected'), [
    ('Aurélie BAYARD-CHAUSSEZ', [AURELIE]), ('Aurélie BAYARD', [AURELIE]),
    ('Aurélie CHAUSSEZ', [AURELIE]), ('aurelie', [AURELIE]), ('Cassandre Ménard', [CASSANDRE]),
    ('CLÉMENT VAILLANT', [CLEMENT]), (CLEMENT, [CLEMENT]), ('', [AURELIE, CASSANDRE, CLEMENT]),
    ('personne@example.com', []),
])
def test_routes_only_to_the_assigned_teammate_or_the_named_team(owner, expected):
    assert mail.recipients({'callback_recipient': owner}) == expected


@pytest.mark.parametrize('kind,requested,expected', [('autre', '', True), ('formation', 'oui', True), ('formation', 'non', False)])
def test_new_requests_are_queued_at_intake_and_send_once(desk, kind, requested, expected):
    client, sent = desk
    payload = {'type': kind, 'formation': 'APS' if kind == 'formation' else '', 'prospect_callback': requested,
               'nom': 'Camille Exemple', 'telephone': '06 01 02 03 04', 'notes': 'Dossier <à vérifier>\nAprès 16 h.',
               'callback_recipient': 'Aurélie CHAUSSEZ', 'call_key': 'a' * 32}
    response = client.post('/api/secretariat/demandes', json=payload)
    assert response.status_code == 201 and client.post('/api/secretariat/demandes', json=payload).status_code == 200
    assert not sent
    dispatch()
    dispatch()
    if not expected:
        assert not sent
        return
    request_id = response.json['demande']['id']
    assert len(sent) == 1
    address, subject, plain, html = sent[0]
    assert address == AURELIE and 'Camille Exemple' in subject
    assert 'Aurélie BAYARD-CHAUSSEZ' in plain and 'Aurélie BAYARD-CHAUSSEZ' in html
    assert 'Dossier <à vérifier>' in plain and 'Dossier &lt;à vérifier&gt;<br>Après 16 h.' in html
    assert 'tel:+33601020304' in html and f'{mail.CRM_URL}#rappel-{request_id}' in html
    assert '@media' in html and '<à vérifier>' not in html
    entry = crm.load_data()['secretariat_demandes'][-1]
    assert mail.summary(entry) == {'status': 'sent', 'sent': 1, 'total': 1}
    assert entry['callback_status'] == 'pending'


def test_selected_historical_request_and_failure_receipts(desk, monkeypatch):
    client, sent = desk
    data = crm.load_data()
    data['secretariat_demandes'] = [{'id': key, 'type': 'autre', 'callback_status': status}
                                   for key, status in [('first', 'pending'), ('second', 'pending'), ('old', 'processed')]]
    crm.save_data(data)
    stale = crm.load_data()
    assert client.get('/api/crm/callback-requests').status_code == 200
    dispatch()
    assert not sent
    csrf = {'X-CSRF-Token': client.get('/api/secretariat/session').json['csrf']}
    route = '/api/crm/callback-requests/{}/team-notification'
    assert client.post(route.format('first')).status_code == 403
    assert client.post(route.format('old'), headers=csrf).status_code == 409
    assert client.post(route.format('absent'), headers=csrf).status_code == 404
    assert client.post(route.format('first'), headers=csrf).status_code == 200

    def deliver(address, *_):
        sent.append(address)
        if address == CLEMENT:
            raise TimeoutError('ambiguous receipt')
        return address != CASSANDRE

    monkeypatch.setattr(crm, 'send_email_html', deliver)
    dispatch()
    crm.save_data(stale)  # an unrelated writer must preserve per-recipient acknowledgements
    dispatch()
    assert sent == [AURELIE, CASSANDRE, CLEMENT]
    entries = crm.load_data()['secretariat_demandes']
    log = entries[0][mail.FIELD]['deliveries']
    assert log[AURELIE]['status'] == 'sent' and log[CLEMENT]['status'] == 'unknown'
    assert log[CASSANDRE]['status'] == 'pending' and log[CASSANDRE]['retry_at'] > 0
    assert all(mail.FIELD not in entry for entry in entries[1:])
    monkeypatch.setattr(mail.time, 'time', lambda: log[CASSANDRE]['retry_at'] + 1)
    monkeypatch.setattr(crm, 'send_email_html', lambda address, *_: sent.append(address) or True)
    dispatch()
    assert client.post(route.format('first'), headers=csrf).json['team_notification']['sent'] == 2
    dispatch()
    assert sent == [AURELIE, CASSANDRE, CLEMENT, CASSANDRE]


def test_parallel_dispatchers_share_one_sending_claim(desk, monkeypatch):
    _, sent = desk
    data = crm.load_data()
    entry = {'id': 'parallel', 'type': 'autre', 'callback_recipient': 'Clément'}
    data['secretariat_demandes'] = [entry]
    mail.enqueue(entry)
    crm.save_data(data)
    started, release = threading.Event(), threading.Event()

    def deliver(address, *_):
        sent.append(address)
        started.set()
        assert release.wait(5)
        return True

    monkeypatch.setattr(crm, 'send_email_html', deliver)
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(dispatch)
        assert started.wait(5)
        pool.submit(dispatch).result(timeout=5)
        release.set()
        first.result(timeout=5)
    assert sent == [CLEMENT]


def test_retry_button_requeues_only_definitive_failures(desk):
    client, sent = desk
    data = crm.load_data()
    entry = {'id': 'mixed', 'type': 'autre', 'callback_status': 'pending'}
    mail.enqueue(entry)
    deliveries = entry[mail.FIELD]['deliveries']
    for address, status in ((AURELIE, 'sent'), (CASSANDRE, 'failed'), (CLEMENT, 'unknown')):
        deliveries[address] = {'status': status, 'attempts': 3}
    data['secretariat_demandes'] = [entry]
    crm.save_data(data)
    assert mail.summary(entry)['retryable']
    csrf = {'X-CSRF-Token': client.get('/api/secretariat/session').json['csrf']}
    response = client.post('/api/crm/callback-requests/mixed/team-notification', headers=csrf)
    assert response.status_code == 200
    dispatch()
    assert [args[0] for args in sent] == [CASSANDRE]
    summary = mail.summary(crm.load_data()['secretariat_demandes'][0])
    assert summary == {'status': 'unknown', 'sent': 2, 'total': 3}
