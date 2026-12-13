"""Read Cassandre's bookable start times without altering the booking calendar."""
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, time, timedelta
from threading import Lock
from time import monotonic
from zoneinfo import ZoneInfo

from secretariat_calls import folded

PARIS = ZoneInfo('Europe/Paris')
DAY = timedelta(days=1)
WEEKDAYS = ('monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday')
HOST_EMAIL = 'cassandre@integraleacademy.com'


def next_five_weekdays(first):
    week = (first + i * DAY for i in range(7))
    return [day for day in week if day.weekday() < 5]


def instant(value):
    result = datetime.fromisoformat(value)
    if result.tzinfo is None:
        raise ValueError('A Calendly timestamp must include its timezone.')
    return result.astimezone(UTC)


def stamp(value):
    return value.astimezone(UTC).isoformat(timespec='seconds').replace('+00:00', 'Z')


def _is_cassandre(member):
    return (str(member.get('email') or '').strip().casefold() == HOST_EMAIL
            or folded(member.get('name')) in {'cassandre', 'cassandre menard'})


def _calendar_event(event, collection):
    uri = event['uri']
    memberships = collection('/event_type_memberships', {'event_type': uri, 'count': 100})
    hosts = [row['member'] for row in memberships]
    matching = [host for host in hosts if _is_cassandre(host)]
    if not matching:
        return None
    if len(matching) != 1:
        raise RuntimeError('Plusieurs comptes Calendly correspondent à Cassandre.')
    if len(hosts) == 1 or event.get('pooling_type') == 'collective':
        # Calendly can only offer these times when Cassandre herself is available.
        return {'uri': uri}

    host_uri = matching[0]['uri']
    rows = collection('/event_type_availability_schedules', {'event_type': uri})
    schedules = [row['availability_rule'] for row in rows]
    personal = [rule for rule in schedules if rule.get('user') == host_uri]
    # Event-wide custom hours have no user. Do not borrow a colleague's schedule.
    applicable = personal or [rule for rule in schedules if not rule.get('user')]
    if len(applicable) != 1 or not isinstance(applicable[0].get('rules'), list):
        raise RuntimeError('Calendly ne permet pas de vérifier les horaires de Cassandre sur un agenda partagé.')
    duration = int(event['duration'])
    if duration <= 0:
        raise ValueError('Calendly meeting duration must be positive.')
    return {'uri': uri, 'host': host_uri, 'schedule': applicable[0],
            'duration': timedelta(minutes=duration),
            'before': timedelta(minutes=event.get('before_buffer') or 0),
            'after': timedelta(minutes=event.get('after_buffer') or 0)}


def _working_intervals(schedule, start, end):
    zone = ZoneInfo(schedule['timezone'])
    day = start.astimezone(zone).date() - DAY
    last = end.astimezone(zone).date()
    intervals = []
    while day <= last:
        overrides = [rule for rule in schedule['rules'] if rule['type'] == 'date' and rule['date'] == day.isoformat()]
        rules = overrides or [rule for rule in schedule['rules']
                              if rule['type'] == 'wday' and rule['wday'] == WEEKDAYS[day.weekday()]]
        for rule in rules:
            for interval in rule['intervals']:
                opening = datetime.combine(day, time.fromisoformat(interval['from']), zone)
                closing_time = interval['to']
                if closing_time == '24:00':
                    closing = datetime.combine(day + DAY, time.min, zone)
                else:
                    closing = datetime.combine(day, time.fromisoformat(closing_time), zone)
                    if closing < opening:
                        closing += DAY
                intervals.append((opening.astimezone(UTC), closing.astimezone(UTC)))
        day += DAY
    merged = []
    for opening, closing in sorted(intervals):
        if merged and opening <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(closing, merged[-1][1]))
        else:
            merged.append((opening, closing))
    return merged


def _busy_intervals(host, start, end, collection):
    intervals = []
    while start < end:
        boundary = min(end, start + 7 * DAY)
        rows = collection('/user_busy_times', {'user': host, 'start_time': stamp(start), 'end_time': stamp(boundary)})
        for row in rows:
            intervals.append((instant(row.get('buffered_start_time') or row['start_time']),
                              instant(row.get('buffered_end_time') or row['end_time'])))
        start = boundary
    return intervals


def _available_starts(events, start, end, now, collection):
    shared = [event for event in events if 'host' in event]

    def busy_times(host):
        own = [event for event in shared if event['host'] == host]
        earliest = max(now + timedelta(minutes=1), start - max(event['before'] for event in own))
        latest = end + max(event['duration'] + event['after'] for event in own)
        return _busy_intervals(host, earliest, latest, collection)

    def times(event):
        rows = collection('/event_type_available_times', {
            'event_type': event['uri'], 'start_time': stamp(start), 'end_time': stamp(end),
        })
        openings = {instant(row['start_time']) for row in rows
                    if row['status'] == 'available' and row.get('invitees_remaining', 1) > 0}
        return {opening for opening in openings if start <= opening < end}

    # The two kinds of GET are independent. Keep the same four-request limit
    # and publish nothing until every provider response has been validated.
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = {host: pool.submit(busy_times, host) for host in {event['host'] for event in shared}}
        available = list(pool.map(times, events))
        busy = {host: job.result() for host, job in jobs.items()}

    def eligible_times(event, openings):
        if 'host' not in event:
            return openings
        hours = _working_intervals(event['schedule'], start, end + event['duration'])
        eligible = set()
        for opening in openings:
            closing = opening + event['duration']
            inside_hours = any(a <= opening and closing <= b for a, b in hours)
            conflict = any(a < closing + event['after'] and opening - event['before'] < b
                           for a, b in busy[event['host']])
            if inside_hours and not conflict:
                eligible.add(opening)
        return eligible

    return set().union(*(eligible_times(event, slots) for event, slots in zip(events, available)))


class CassandreCalendar:
    """Share short-lived reads between CRM users. Failed reads never become counts."""

    def __init__(self):
        self.lock = Lock()
        self.events = ()
        self.catalog_key = None
        self.catalog_until = 0
        self.windows = {}

    def last_known(self, first, length, now, account):
        # Readers can display the previous successful result while the provider
        # is busy. Writers replace the entire tuple and never mutate its starts.
        cached = self.windows.get((account, first, length))
        if (not cached or now - cached[2] >= timedelta(minutes=3)
                or cached[2].astimezone(PARIS).date() != now.astimezone(PARIS).date()):
            return None
        return self._summary(cached, first, length, now)

    @staticmethod
    def _summary(cached, first, length, now):
        days = {(first + i * DAY).isoformat(): 0 for i in range(length)}
        for opening in cached[1]:
            if opening > now:
                days[opening.astimezone(PARIS).date().isoformat()] += 1
        return {"days": days, "checked_at": stamp(cached[2])}

    def counts(self, first, length, now, account, list_types, collection, refresh=False):
        days = {(first + i * DAY).isoformat(): 0 for i in range(length)}
        end = datetime.combine(first + length * DAY, time.min, PARIS).astimezone(UTC)
        start = max(now + timedelta(minutes=1), datetime.combine(first, time.min, PARIS).astimezone(UTC))
        if start >= end:
            return days
        key = (account, first, length)
        previous = self.windows.get(key)

        def fresh(entry):
            return (entry is not None and monotonic() < entry[0]
                    and entry[2].astimezone(PARIS).date() == now.astimezone(PARIS).date())

        # Do not make a recent overview wait behind a slow read of another
        # date. Entries are immutable and always scoped to one account.
        if not refresh and fresh(previous):
            return self._summary(previous, first, length, now)['days']
        with self.lock:
            cached = self.windows.get(key)
            # Concurrent refresh clicks for this same window share one result.
            if fresh(cached) and (not refresh or cached is not previous):
                return self._summary(cached, first, length, now)['days']
            checked = monotonic()
            if account != self.catalog_key or monotonic() >= self.catalog_until:
                types = [event for event in list_types() if event.get('active') and event.get('booking_method') != 'poll']
                with ThreadPoolExecutor(max_workers=4) as pool:
                    configs = list(pool.map(lambda event: _calendar_event(event, collection), types))
                events = tuple(config for config in configs if config)
                if not events:
                    raise RuntimeError('Aucun agenda actif pour Cassandre n’a été identifié dans Calendly.')
                self.events = events
                self.catalog_key, self.catalog_until = account, monotonic() + 300
            starts = _available_starts(self.events, start, end, now, collection)
            if len(self.windows) >= 32 and key not in self.windows:
                self.windows.pop(next(iter(self.windows)))
            cached = (checked + 45, frozenset(starts), now)
            self.windows[key] = cached
            return self._summary(cached, first, length, now)['days']
