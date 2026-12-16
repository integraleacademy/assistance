"""Lecture signée du calendrier pour les admissions, sans accès aux fiches CRM."""
from collections import defaultdict
import hmac
import os
import re
import time

from flask import jsonify, request

from crm_bts_calendly_history import CalendlyHistory, digest


SIGNING_CONTEXT = b'integrale-bts-appointments-v1\0'
DIGEST = re.compile('[0-9a-f]{64}')


def _valid(person):
    if not isinstance(person, dict) or set(person) != {'email', 'phone', 'names'}:
        return False
    names = person['names']
    if not isinstance(names, list) or len(names) not in (0, 2):
        return False
    return (all(isinstance(x, str) and (not x or DIGEST.fullmatch(x)) for x in (person['email'], person['phone']))
            and all(isinstance(x, str) and DIGEST.fullmatch(x) for x in names))


def _event(item):
    canceled = str(item.get('status') or '').strip().lower() in ('canceled', 'cancelled')
    cancellation = item.get('cancellation') or {}
    return {
        'start': item.get('start_time'), 'end': item.get('end_time'),
        'title': str(item.get('name') or '')[:160],
        'host': str(item.get('host_name') or '')[:90],
        'booked': item.get('calendly_created_at'),
        'response': item.get('response_status') if item.get('response_status') in ('answered', 'no_answer') else '',
        'canceled': canceled,
        'canceled_at': cancellation.get('created_at') if canceled and isinstance(cancellation, dict) else None,
        'rescheduled': canceled and bool(item.get('rescheduled') or item.get('new_invitee')),
    }


def _verified(person, name, phone, email):
    # Une coordonnée et le nom complet, ou les deux coordonnées si le nom manque.
    if name and person['names']:
        return name in person['names']
    return bool(email and phone and person['email'] == email and person['phone'] == phone)


def lookup(legacy, snapshot, people, secret, history, addresses=None):
    seen = [set() for _ in people]
    index = defaultdict(set)
    results = []
    for pos, person in enumerate(people):
        for key in ('email', 'phone'):
            if person[key]:
                index[person[key]].add(pos)
        results.append({'events': [], 'verify': not (person['email'] or person['phone'])})

    # Read the same immutable snapshot as the CRM agenda. No repairs or relinking.
    contacts = {item['id']: item for item in snapshot.get('crm_contacts', ()) if item.get('id')}
    for item in snapshot.get('crm_calendly_appointments', ()):
        if not history.matches_host(item):
            continue
        email = digest(secret, 'email', legacy._crm_normalize_email(item.get('invitee_email')))
        # A reminder number is not necessarily the invitee's callback number.
        phone = (digest(secret, 'phone', legacy._crm_normalize_phone(item.get('invitee_phone')))
                 if item.get('callback_checked') else '')
        candidates = index.get(email, set()) | index.get(phone, set())
        if not candidates:
            continue
        owner = contacts.get(item.get('contact_id'), {})
        allowed = legacy._crm_calendly_display_owner(item, owner)
        name = digest(secret, 'name', legacy._crm_normalize_name(item.get('invitee_name')))
        for pos in candidates:
            person, result = people[pos], results[pos]
            # A direct lookup must never bypass a conflicting CRM identity.
            seen[pos].add(item.get('event_uri') or item.get('start_time'))
            if not allowed or not _verified(person, name, phone, email) or not item.get('start_time'):
                result['verify'] = True
                continue
            result['events'].append(_event(item))

    state = snapshot.get('crm_calendly') or {}
    coverage = 'ready' if state.get('sync_complete') or state.get('last_full_sync_at') else 'partial'
    if (not state.get('webhook_uri') or getattr(legacy, '_DATA_RECOVERED', False)
            or (state.get('scope') == 'user' and state.get('user') != history.host_uri)):
        coverage = 'offline'
    missing = []
    if coverage == 'partial':
        complete = True
        for pos, person in enumerate(people):
            email = person['email']
            status, records = history.request(secret, state, email, (addresses or {}).get(email))
            if status == 'missing':
                missing.append(pos)
            if status != 'ready':
                results[pos]['checking'] = status == 'checking'
                results[pos]['incomplete'] = status == 'partial'
                complete = False
                continue
            for item in records:
                if not history.matches_host(item):
                    continue
                if item['event_uri'] in seen[pos] or item['start_time'] in seen[pos]:
                    continue
                if _verified(person, item['name_hash'], item['phone_hash'], email):
                    results[pos]['events'].append(_event(item))
                else:
                    results[pos]['verify'] = True
        if complete:
            coverage = 'ready'
    return {'ok': True, 'host_scope': 'aurelie', 'coverage': coverage, 'results': results, 'missing': missing}


def register_bts_appointments(legacy):
    history = CalendlyHistory(legacy)

    @legacy.app.post('/api/integrations/bts-appointments')
    def bts_appointment_lookup():
        secret = os.environ.get('BTS_CALENDLY_READ_KEY', '').strip().encode()
        if (len(secret) < 32 or not history.host_uri.startswith('https://api.calendly.com/users/')
                or '@' not in history.host_email):
            return jsonify(ok=False), 503
        if not request.is_json or not request.content_length or request.content_length > 150000:
            return jsonify(ok=False), 400
        raw = request.get_data()
        expected = hmac.digest(secret, SIGNING_CONTEXT + raw, 'sha256').hex()
        supplied = request.headers.get('X-BTS-Signature', '')
        if not DIGEST.fullmatch(supplied) or not hmac.compare_digest(supplied, expected):
            return jsonify(ok=False), 401
        payload = request.get_json(silent=True)
        people = payload.get('people') if isinstance(payload, dict) else None
        if (not isinstance(people, list) or not 1 <= len(people) <= 200
                or type(payload.get('ts')) is not int or abs(int(time.time()) - payload['ts']) > 90
                or not all(_valid(person) for person in people)):
            return jsonify(ok=False), 400
        addresses = payload.get('addresses', {})
        if not isinstance(addresses, dict) or len(addresses) > len(people):
            return jsonify(ok=False), 400
        result = lookup(legacy, legacy._load_data_snapshot(), people, secret, history, addresses)
        return jsonify(result), 200, {'Cache-Control': 'private, no-store'}
