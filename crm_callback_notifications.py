"""Internal mail for callback requests, with a durable receipt per teammate."""

import copy
import logging
import threading
import time
from urllib.parse import quote

from flask import render_template

from crm_team_contacts import AURELIE_NAME, team_member_name
from crm_callback_email import valid_email
from secretariat_calls import date_label, folded, is_callback_request


TEAM = {
    AURELIE_NAME: 'aurelie@integraleacademy.com',
    'Cassandre MENARD': 'cassandre@integraleacademy.com',
    'Clément VAILLANT': 'clement@integraleacademy.com',
}
CRM_URL = 'https://assistance-alw9.onrender.com/crm/demandes-rappel'
FIELD = 'callback_team_email'


def recipients(entry):
    value = team_member_name(entry.get('callback_recipient'))
    name = folded(value)
    if not value or name in {'equipe', 'toute l equipe', 'non attribue', 'non precise'}:
        return list(TEAM.values())
    return [address for member, address in TEAM.items()
            if value.casefold() == address or name in {folded(member), folded(member.split()[0])}]


def _current_deliveries(entry):
    """Keep prior receipts for audit, but only act on the current assignment."""
    deliveries = (entry.get(FIELD) or {}).get('deliveries', {})
    return {address: deliveries[address] for address in recipients(entry) if address in deliveries}


def enqueue(entry):
    """Called as part of intake, or explicitly for one existing open request."""
    state = entry.get(FIELD) or {'revision': 0, 'deliveries': {}}
    addresses = [address for address in recipients(entry) if address not in state['deliveries']]
    if not addresses:
        return False
    state['deliveries'].update({address: {'status': 'pending'} for address in addresses})
    state['revision'] += 1
    entry[FIELD] = state
    return True


def retry_failed(entry):
    state = entry.get(FIELD) or {}
    failed = [item for item in _current_deliveries(entry).values() if item['status'] == 'failed']
    for item in failed:
        item.update(status='pending', attempts=0, retry_at=0)
    if failed:
        state['revision'] += 1
    return bool(failed)


def preserve(outgoing, current):
    saved = current.get(FIELD)
    if saved and saved['revision'] > (outgoing.get(FIELD) or {}).get('revision', 0):
        outgoing[FIELD] = copy.deepcopy(saved)


def summary(entry):
    deliveries = _current_deliveries(entry)
    statuses = [item['status'] for item in deliveries.values()]
    if not statuses:
        status = 'available' if recipients(entry) else 'unassigned_address'
    elif all(value == 'sent' for value in statuses):
        status = 'sent'
    elif 'unknown' in statuses:
        status = 'unknown'
    elif 'failed' in statuses:
        status = 'failed'
    elif any(item['status'] == 'sending' and time.time() - item['started_at'] > 300 for item in deliveries.values()):
        status = 'unknown'
    else:
        status = 'pending'
    result = {'status': status, 'sent': statuses.count('sent'), 'total': len(statuses)}
    if 'failed' in statuses:
        result['retryable'] = True
    return result


def message(legacy, entry):
    name = entry.get('nom') or ' '.join(filter(None, (entry.get('prenom'), entry.get('nom_famille'))))
    name = ' '.join(str(name or '').split())[:160] or 'Appelant non renseigné'
    assigned = team_member_name(entry.get('callback_recipient'))
    phone = str(entry.get('telephone') or '').strip()
    number = legacy._normaliser_telephone_sms(phone)
    email = str(entry.get('email') or '').strip()
    course = legacy._secretariat_formation_name(entry['formation']) if entry.get('formation') else ''
    due = date_label(entry.get('callback_due_at'))
    received = date_label(entry.get('created_at') or entry.get('date'))
    notes = str(entry.get('notes') or '').strip()
    is_shared = len(recipients(entry)) > 1
    invitation = ('Ce rappel est à prendre en charge par l’équipe.' if is_shared else
                  f'Ce rappel est attribué à {assigned}.')
    url = f"{CRM_URL}#rappel-{quote(str(entry['id']), safe='')}"
    subject = f'Demande de rappel · {name}'
    details = [('Téléphone', phone), ('E-mail', email), ('Formation', course), ('Reçue le', received),
               ('À rappeler avant le', due)]
    text = '\n\n'.join(filter(None, [subject, invitation, '\n'.join(f'{label} : {value}' for label, value in details if value),
                                      notes, f'Ouvrir la demande dans le CRM : {url}']))
    html = render_template('emails/callback_team_notification.html', subject=subject, name=name, invitation=invitation,
                           phone=phone, tel_href=f'tel:+{number}' if number else '', email=email,
                           email_href='mailto:' + quote(email, safe='@.') if valid_email(email) else '',
                           course=course, due=due, received=received, notes=notes, url=url)
    return subject, text, html


def _ready(delivery, now):
    return delivery.get('status') == 'pending' and delivery.get('retry_at', 0) <= now


def find_request(data, request_id):
    return next((row for row in data.get('secretariat_demandes', [])
                 if is_callback_request(row) and row.get('id') == request_id), None)


def _deliver(legacy, request_id, address):
    # Gunicorn runs one CRM writer. Reload for each transition and release the
    # transaction (and the full snapshot) before contacting the mail provider.
    with legacy._CRM_RECONCILIATION_LOCK, legacy._DATA_WRITE_LOCK:
        data = legacy.load_data()
        entry = find_request(data, request_id)
        state = (entry or {}).get(FIELD, {})
        delivery = state.get('deliveries', {}).get(address, {})
        if not _ready(delivery, time.time()) or address not in recipients(entry):
            return
        content = message(legacy, entry)
        delivery.update(status='sending', started_at=time.time(), attempts=delivery.get('attempts', 0) + 1)
        state['revision'] += 1
        legacy.save_data(data)
    del data, entry, state, delivery
    token = legacy._CALLBACK_EMAIL_DELIVERY.set(True)
    try:
        status = 'sent' if legacy.send_email_html(address, *content) else 'failed'
    except Exception:
        status = 'unknown'  # SMTP may already have accepted the message.
    finally:
        legacy._CALLBACK_EMAIL_DELIVERY.reset(token)
    with legacy._CRM_RECONCILIATION_LOCK, legacy._DATA_WRITE_LOCK:
        data = legacy.load_data()
        state = find_request(data, request_id)[FIELD]
        delivery = state['deliveries'][address]
        delivery['status'] = status
        if status == 'sent':
            delivery['sent_at'] = legacy._crm_callback_status_timestamp()
        elif status == 'failed' and delivery['attempts'] < 3:
            delay = 60 if delivery['attempts'] == 1 else 300
            delivery.update(status='pending', retry_at=time.time() + delay)
        state['revision'] += 1
        legacy.save_data(data)
    logger = logging.getLogger('gunicorn.error')
    logger.log(logging.INFO if status == 'sent' else logging.WARNING,
               'Callback team mail %s for %s: %s', request_id, address, status)


def dispatch_pending(legacy):
    now = time.time()
    jobs = [(entry['id'], address) for entry in legacy._load_data_snapshot().get('secretariat_demandes', [])
            if is_callback_request(entry) for address, delivery in (entry.get(FIELD) or {}).get('deliveries', {}).items()
            if _ready(delivery, now) and address in recipients(entry)]
    for request_id, address in jobs:
        _deliver(legacy, request_id, address)


def start_worker(legacy):
    def run():
        with legacy.app.app_context():
            while True:
                try:
                    dispatch_pending(legacy)
                except Exception:
                    legacy.app.logger.exception('Callback team mail dispatch interrupted')
                time.sleep(10)

    threading.Thread(target=run, name='callback-team-mail', daemon=True).start()
