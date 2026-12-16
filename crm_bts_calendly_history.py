"""Complément Calendly en lecture seule quand l'import global n'est pas terminé."""
from collections import OrderedDict
import hmac
from queue import Queue
from threading import Lock, Thread
import time


def digest(secret, kind, value):
    if not value:
        return ''
    return hmac.digest(secret, f'{kind}\0{value}'.encode(), 'sha256').hex()


def _pages(legacy, path, **params):
    for _ in range(10):
        # One background reader for the whole worker. Leave room for bookings.
        time.sleep(0.3)
        page = legacy._calendly_request('GET', path, params={**params, 'count': 100}, timeout=6)
        if not isinstance(page.get('collection'), list):
            raise ValueError('Réponse incomplète')
        yield from page['collection']
        token = (page.get('pagination') or {}).get('next_page_token')
        if not token:
            return
        params['page_token'] = token
    raise ValueError('Historique trop long')


def _read(legacy, secret, scope, account, address):
    # Return only appointment fields and pseudonymous identity proofs.
    items = {}
    events = _pages(legacy, '/scheduled_events', invitee_email=address,
                    sort='start_time:desc', **{scope: account})
    for event in events:
        uri = event.get('uri')
        uid = legacy._calendly_resource_uuid(uri, 'scheduled_events')
        if not uid or not event.get('start_time'):
            raise ValueError('Créneau invalide')
        guests = _pages(legacy, f'/scheduled_events/{uid}/invitees', email=address)
        found = False
        for guest in guests:
            if legacy._crm_normalize_email(guest.get('email')) != address:
                continue
            found = True
            host = (event.get('event_memberships') or [{}])[0]
            callback = legacy._crm_calendly_payload_phone(dict(guest, scheduled_event=event))
            canceled = any(str(x.get('status')).lower() in ('canceled', 'cancelled') for x in (event, guest))
            items[guest.get('uri') or uri] = {
                'event_uri': uri, 'invitee_uri': guest.get('uri'),
                'name_hash': digest(secret, 'name', legacy._crm_normalize_name(guest.get('name'))),
                'phone_hash': digest(secret, 'phone', legacy._crm_normalize_phone(callback)),
                'name': event.get('name'), 'host_name': host.get('user_name'),
                'start_time': event['start_time'], 'end_time': event.get('end_time'),
                'calendly_created_at': guest.get('created_at'),
                'status': 'canceled' if canceled else 'active',
                'rescheduled': bool(guest.get('rescheduled') or guest.get('new_invitee')),
                'cancellation': {'created_at': (guest.get('cancellation') or {}).get('created_at')},
            }
        if not found:
            raise ValueError('Invitation non vérifiable')
    return list(items.values())


class CalendlyHistory:
    """One bounded queue per process. No file writes or CRM/Calendly mutations."""
    def __init__(self, legacy):
        self.legacy = legacy
        self.cache = OrderedDict()
        self.pending = set()
        self.jobs = Queue()
        self.lock = Lock()
        self.started = False
        self.cooldown = 0

    def request(self, secret, state, email_hash, address=None):
        scope = 'user' if state.get('scope') == 'user' else 'organization'
        account = state.get(scope)
        if not account or not email_hash or not self.legacy._calendly_token():
            return 'partial', []
        key = (scope, account, email_hash)
        with self.lock:
            now = time.monotonic()
            if key in self.cache:
                until, events = self.cache[key]
                if until > now:
                    self.cache.move_to_end(key)
                    return ('ready', events) if events is not None else ('partial', [])
                del self.cache[key]
            if key in self.pending:
                return 'checking', []
            if self.cooldown > now or len(self.pending) >= 300:
                return 'partial', []
            if not address:
                return 'missing', []
            if (not isinstance(address, str) or len(address) > 254 or '@' not in address
                    or digest(secret, 'email', address) != email_hash):
                return 'partial', []
            if not self.started:
                Thread(target=self._worker, name='bts-calendar-read', daemon=True).start()
                self.started = True
            self.pending.add(key)
            self.jobs.put_nowait((key, address, secret))
            return 'checking', []

    def _worker(self):
        while True:
            key, address, secret = self.jobs.get()
            events = None
            try:
                if time.monotonic() >= self.cooldown:
                    events = _read(self.legacy, secret, key[0], key[1], address)
            except Exception as exc:
                # The provider exception can contain personal details. Never log it.
                status = getattr(exc, 'status_code', None)
                if status in (401, 403, 429):
                    self.cooldown = time.monotonic() + 120
                self.legacy.app.logger.warning('Historique Calendly BTS indisponible (%s)', status or type(exc).__name__)
            finally:
                del address, secret
                with self.lock:
                    self.pending.discard(key)
                    # Webhooks update the primary agenda immediately. This cache
                    # only fills historical gaps and is discarded on restart.
                    self.cache[key] = (time.monotonic() + (21600 if events is not None else 120), events)
                    while len(self.cache) > 800:
                        self.cache.popitem(last=False)
                self.jobs.task_done()
