"""Lecture signée du calendrier pour les admissions, sans accès aux fiches CRM."""
from collections import defaultdict
import hmac
import os
import re
import time

from flask import jsonify, request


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


def lookup(legacy, snapshot, people, secret):
    def digest(kind, value):
        if not value:
            return ''
        return hmac.digest(secret, f'{kind}\0{value}'.encode(), 'sha256').hex()

    index = defaultdict(set)
    results = []
    for pos, person in enumerate(people):
        for key in ('email', 'phone'):
            if person[key]:
                index[person[key]].add(pos)
        results.append({'events': [], 'verify': not (person['email'] or person['phone'])})

    # Read the same immutable snapshot as the CRM agenda. Never repair, relink
    # or trigger a remote Calendly request while the directory refreshes.
    contacts = {item['id']: item for item in snapshot.get('crm_contacts', ()) if item.get('id')}
    for item in snapshot.get('crm_calendly_appointments', ()):
        email = digest('email', legacy._crm_normalize_email(item.get('invitee_email')))
        # A reminder number is not necessarily the invitee's callback number.
        phone = (digest('phone', legacy._crm_normalize_phone(item.get('invitee_phone')))
                 if item.get('callback_checked') else '')
        candidates = index.get(email, set()) | index.get(phone, set())
        if not candidates:
            continue
        owner = contacts.get(item.get('contact_id'), {})
        allowed = legacy._crm_calendly_display_owner(item, owner)
        name = digest('name', legacy._crm_normalize_name(item.get('invitee_name')))
        for pos in candidates:
            person, result = people[pos], results[pos]
            pair = email and phone and person['email'] == email and person['phone'] == phone
            # At least one coordinate + full name in either order. If a name
            # is missing, require BOTH verified coordinates. Never guess.
            verified = name in person['names'] if name and person['names'] else pair
            if not allowed or not verified or not item.get('start_time'):
                result['verify'] = True
                continue
            result['events'].append(_event(item))

    state = snapshot.get('crm_calendly') or {}
    coverage = 'ready' if state.get('sync_complete') or state.get('last_full_sync_at') else 'partial'
    if not state.get('webhook_uri') or getattr(legacy, '_DATA_RECOVERED', False):
        coverage = 'offline'
    return {'ok': True, 'coverage': coverage, 'results': results}


def register_bts_appointments(legacy):
    @legacy.app.post('/api/integrations/bts-appointments')
    def bts_appointment_lookup():
        secret = os.environ.get('BTS_CALENDLY_READ_KEY', '').strip().encode()
        if len(secret) < 32:
            return jsonify(ok=False), 503
        if not request.is_json or not request.content_length or request.content_length > 70000:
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
        result = lookup(legacy, legacy._load_data_snapshot(), people, secret)
        return jsonify(result), 200, {'Cache-Control': 'private, no-store'}
