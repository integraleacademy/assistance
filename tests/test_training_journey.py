import re
from types import SimpleNamespace
from pathlib import Path

import pytest
from flask import Flask, jsonify, request
import app as crm
import crm_training_journey as journey


@pytest.fixture
def local(tmp_path):
    api = Flask('test-journey', template_folder=str(Path(__file__).parents[1] / 'templates'))
    api.config.update(TESTING=True, SECRET_KEY='test-only')
    legacy = SimpleNamespace(app=api, DATA_DIR=str(tmp_path), current_user=lambda: {'role':'admin'},
                             login_required=lambda view: view)
    journey.register(legacy)

    @api.route('/form', methods=['GET', 'POST'])
    def demande_informations_formations():
        if request.method == 'GET':
            return jsonify(ticket=journey.issue_ticket())
        if request.args.get('error'):
            return jsonify(error="session"), 409
        return jsonify(confirmation_url='/merci?ref=123' if request.form.get('accord_transmission') == 'avec_mesure' else '/merci')

    return legacy, api.test_client()


def test_public_form_preserves_all_branches_and_desk_has_its_own_page(monkeypatch):
    monkeypatch.setattr(crm, 'load_data', lambda: {})
    monkeypatch.setattr(crm, 'get_upcoming_formation_sessions', lambda *_: {})
    client = crm.app.test_client()
    markup = client.get('/demande-informations-formations?formation=APS&ia_ads=off').text
    fields = set(re.findall(r'<(?:input|select) [^>]*?name="(\w+)"', markup))
    assert set(journey.FIELDS) <= fields
    assert len(journey.FIELDS) == 20
    assert 'id="journeyReview"' in markup and 'Enregistrer la modification' in markup
    assert 'id="changeClickChoice"' not in markup
    assert 'id="rdvTelephonique"' not in markup
    desk = client.get('/demande-informations-formations?secretariat=1').text
    assert 'id="rdvTelephonique"' in desk and 'id="journeyReview"' not in desk
    assert 'publicJourney = (() =>' not in desk


def test_progress_does_not_accept_answers_forged_finish_or_reopen(local, tmp_path):
    legacy, client = local
    start = client.get('/form?gclid=accepted-id')
    token = start.json['ticket']
    assert token and 'no-store' in start.headers['Cache-Control']
    event = {'ticket': token, 'course': 'APS', 'seq': 1, 'state': 'view', 'field': ''}
    send = lambda **kwargs: client.post('/api/parcours-formation', json={**event, **kwargs})
    assert send().status_code == 204
    assert send(seq=2, field='mail', value='test@example.invalid').status_code == 400
    assert send(seq=2, field='invalid').status_code == 400
    assert send(seq=2, field='accord_transmission', state='finish').status_code == 400
    assert send(seq=2, field='mail', course=[]).status_code == 400
    assert send(seq=2, field='mail', ticket='invalid').status_code == 204
    assert journey.summary(tmp_path, 7)[0]['started'] == 0
    assert send(seq=2, field='mail').status_code == 204
    assert send(seq=4, field='cpf_consulte', state='leave').status_code == 204
    assert send(seq=3, field='formation').status_code == 204
    totals, rows = journey.summary(tmp_path, 7, 'APS', True)
    assert totals['exits'] == 1 and totals['opened'] == 1
    assert rows[list(journey.FIELDS).index('cpf_consulte')]['exits'] == 1
    assert send(seq=5, field='cpf_consulte').status_code == 204
    assert journey.summary(tmp_path, 7)[0]['exits'] == 0
    headers = {'X-Training-Journey':token}
    data = {'formation':'APS', 'accord_transmission':'avec_mesure'}
    assert client.post('/form?error=1', data=data, headers=headers).status_code == 409
    assert journey.summary(tmp_path, 7)[0]['finished'] == 0
    for _ in range(2):
        assert client.post('/form', data=data, headers=headers).status_code == 200
    send(seq=6, field='dates', state='leave')
    result = journey.summary(tmp_path,7,'APS',True)[0]
    assert result['finished'] == 1 and result['exits'] == 0
    page = client.get('/admin/statistiques-formulaire?source=google&formation=APS')
    assert page.status_code == 200 and 'no-store' in page.headers['Cache-Control']
    assert 'Suivi du formulaire' in page.text and token not in page.text and 'accepted-id' not in page.text
    assert all(b'accepted-id' not in file.read_bytes() for file in tmp_path.glob('*.sqlite3'))
    legacy.current_user = lambda: {'role': 'conseiller'}
    assert client.get('/admin/statistiques-formulaire').status_code == 403


def test_opt_out_cannot_produce_a_paid_completion(local, tmp_path):
    _, client = local
    for headers in [{'DNT':'1'}, {'Sec-GPC':'1'}, {'User-Agent':'ExampleBot'}]:
        assert not client.get('/form?gclid=click', headers=headers).json['ticket']
    assert not client.get('/form?secretariat=1').json['ticket']
    token=client.get('/form?gclid=click').json['ticket']
    client.post('/form', data={'formation':'APS','accord_transmission':'sans_mesure'},
                headers={'X-Training-Journey':token})
    assert journey.summary(tmp_path,7,paid_only=True)[0]['finished'] == 0
    assert journey.summary(tmp_path,7)[0]['finished'] == 1


def test_timeouts_resume_and_course_changes_do_not_mix_question_counts(tmp_path):
    ticket = ('test', False)
    journey.record(tmp_path, ticket, 'APS', 1, '', 'view', now=1)
    assert journey.summary(tmp_path,7,now=1810)[0]['untouched'] == 1
    journey.record(tmp_path, ticket, 'APS', 2, 'nom', 'view', now=1820)
    journey.record(tmp_path, ticket, 'APS', 3, 'cnaps_ok', 'view', now=1830)
    assert journey.summary(tmp_path,7,now=3630)[0]['exits'] == 1
    journey.record(tmp_path, ticket, 'VTC', 4, 'formation', 'view', now=3650)
    counts, rows = journey.summary(tmp_path,7,'VTC',now=3660)
    assert counts['active'] == 1 and counts['exits'] == 0
    assert [row['label'] for row in rows if row['views']] == ['Nom','Formation']
    assert journey.summary(tmp_path,30,now=journey.RETENTION+1)[0]['opened'] == 0


def test_measurement_failure_does_not_interrupt_contact(local, monkeypatch):
    _, client = local
    token=client.get('/form').json['ticket']
    def unavailable(*args):
        raise journey.sqlite3.OperationalError('unavailable')
    monkeypatch.setattr(journey, 'record', unavailable)
    response = client.post('/form', data={'formation':'APS'},headers={'X-Training-Journey':token})
    assert response.status_code == 200 and response.json['confirmation_url'] == '/merci'
