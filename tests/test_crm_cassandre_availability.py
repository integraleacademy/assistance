from datetime import UTC, date, datetime, timedelta
from unittest.mock import Mock

import pytest

import app as application
import crm_calendar_availability as calendar


TODAY = date(2026, 11, 14)
NOW = datetime(2026, 11, 14, 12, tzinfo=UTC)
CASSANDRE = {'uri': 'users/c', 'name': 'Cassandre Ménard', 'email': calendar.HOST_EMAIL}
OTHER = {'uri': 'users/a', 'name': 'Aurélie Chaussez', 'email': 'other@example.test'}


def event(uri, **fields):
    return dict(uri=uri, active=True, duration=15, **fields)


def slot(start, **values):
    return dict({'status': 'available', 'invitees_remaining': 1, 'start_time': start}, **values)


@pytest.mark.parametrize(('first', 'expected'), [
    ('2026-11-13', ['2026-11-13', '2026-11-16', '2026-11-17', '2026-11-18', '2026-11-19']),
    ('2026-11-14', ['2026-11-16', '2026-11-17', '2026-11-18', '2026-11-19', '2026-11-20']),
    ('2026-11-15', ['2026-11-16', '2026-11-17', '2026-11-18', '2026-11-19', '2026-11-20']),
    ('2026-12-30', ['2026-12-30', '2026-12-31', '2027-01-01', '2027-01-04', '2027-01-05']),
    ('2026-10-23', ['2026-10-23', '2026-10-26', '2026-10-27', '2026-10-28', '2026-10-29']),
])
def test_next_five_weekdays(first, expected):
    assert [day.isoformat() for day in calendar.next_five_weekdays(date.fromisoformat(first))] == expected


def test_team_hours_busy_buffers_overrides_and_other_hosts_are_filtered():
    events = [event('shared', pooling_type='round_robin', after_buffer=5), event('personal'), event('other'),
              event('collective', pooling_type='collective'), event('poll', booking_method='poll')]
    hosts = {'shared': [OTHER, CASSANDRE], 'personal': [CASSANDRE], 'collective': [OTHER, CASSANDRE], 'other': [OTHER]}
    monday = [{'from': '09:00', 'to': '13:00'}]
    rules = [{'type': 'wday', 'wday': 'monday', 'intervals': monday},
             {'type': 'wday', 'wday': 'tuesday', 'intervals': monday},
             {'type': 'date', 'date': '2026-11-17', 'intervals': []}]
    starts = [slot('2026-11-16T07:00:00Z'), slot('2026-11-16T08:00:00Z'), slot('2026-11-16T08:15:00Z'),
              slot('2026-11-16T08:45:00Z'), slot('2026-11-16T09:00:00Z'), slot('2026-11-16T09:15:00Z'),
              slot('2026-11-16T09:30:00Z'), slot('2026-11-16T10:00:00Z', status='unavailable'),
              slot('2026-11-16T10:30:00Z', invitees_remaining=0), slot('2026-11-16T11:55:00Z'),
              slot('2026-11-17T09:30:00Z')]

    def read(path, params):
        uri = params.get('event_type')
        if path == '/event_type_memberships':
            return [{'member': member} for member in hosts[uri]]
        if path == '/event_type_availability_schedules':
            assert uri == 'shared'
            return [{'availability_rule': {'user': OTHER['uri'], 'timezone': 'UTC', 'rules': []}},
                    {'availability_rule': {'user': CASSANDRE['uri'], 'timezone': 'Europe/Paris', 'rules': rules}}]
        if path == '/user_busy_times':
            assert params['user'] == CASSANDRE['uri']
            return [{'start_time': '2026-11-16T08:30:00Z', 'end_time': '2026-11-16T08:45:00Z',
                     'buffered_start_time': '2026-11-16T08:25:00Z', 'buffered_end_time': '2026-11-16T08:50:00Z'},
                    {'type': 'external', 'start_time': '2026-11-16T09:16:00Z', 'end_time': '2026-11-16T09:25:00Z'}]
        assert path == '/event_type_available_times'
        if uri == 'shared':
            return starts
        if uri == 'personal':
            # Same instant in two formats, an elapsed slot, and the exclusive end of the five-day window.
            return [slot('2026-11-16T09:00:00+01:00'), slot('2026-11-14T10:00:00Z'), slot('2026-11-18T23:00:00Z')]
        assert uri == 'collective'
        return [slot('2026-11-16T23:15:00Z')]

    crm = calendar.CassandreCalendar()
    counts = crm.counts(TODAY, 5, NOW, 'org', lambda: events, read)
    assert list(counts.values()) == [0, 0, 2, 1, 0]
    assert crm.counts(TODAY, 5, NOW, 'org', Mock(side_effect=AssertionError), Mock(side_effect=AssertionError)) == counts


def test_paris_clock_change_midnight_and_cache_refresh():
    first = date(2026, 10, 24)
    now = datetime(2026, 10, 23, 22, 0, tzinfo=UTC)
    starts = ['2026-10-23T22:15:00Z', '2026-10-25T00:30:00Z', '2026-10-25T01:30:00Z',
              '2026-10-28T22:45:00Z', '2026-10-28T23:00:00Z']

    def read(path, params):
        if path == '/event_type_memberships':
            return [{'member': CASSANDRE}]
        assert params['end_time'] == '2026-10-28T23:00:00Z'
        return [slot(t) for t in starts]

    crm = calendar.CassandreCalendar()
    read = Mock(side_effect=read)
    args = ('org', lambda: [event('solo')], read)
    assert list(crm.counts(first, 5, now, *args).values()) == [1, 2, 0, 0, 1]
    assert crm.counts(first, 5, now + timedelta(minutes=16), *args)[first.isoformat()] == 0
    assert read.call_count == 2
    starts.clear()
    assert sum(crm.counts(first, 5, now, *args, refresh=True).values()) == 0
    assert read.call_count == 3


def test_provider_error_never_returns_a_partial_total_and_can_retry():
    crm = calendar.CassandreCalendar()
    fail = True

    def read(path, params):
        if path == '/event_type_memberships':
            return [{'member': CASSANDRE}]
        if params['event_type'] == 'second' and fail:
            raise RuntimeError('Unavailable')
        return [slot('2026-11-15T12:00:00Z')]

    events = lambda: [event('first'), event('second')]
    with pytest.raises(RuntimeError, match='Unavailable'):
        crm.counts(TODAY, 5, NOW, 'org', events, read)
    fail = False
    assert sum(crm.counts(TODAY, 5, NOW, 'org', events, read).values()) == 1


def test_cannot_attribute_another_hosts_agenda_or_hours():
    def read(path, params):
        if path == '/event_type_memberships':
            return [{'member': CASSANDRE}, {'member': OTHER}] if params['event_type'] == 'shared' else [{'member': OTHER}]
        assert path == '/event_type_availability_schedules'
        return [{'availability_rule': {'user': OTHER['uri'], 'timezone': 'Europe/Paris', 'rules': []}}]

    for uri in ['other', 'shared']:
        with pytest.raises(RuntimeError, match='Cassandre'):
            calendar.CassandreCalendar().counts(TODAY, 5, NOW, 'org', lambda: [event(uri)], read)


def test_endpoint_defaults_validation_past_dates_and_read_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(application, 'DATA_FILE', str(tmp_path / 'calendar.json'))
    monkeypatch.setattr(application, '_CASSANDRE_CALENDAR', calendar.CassandreCalendar())
    monkeypatch.setenv('CALENDLY_ACCESS_TOKEN', 'test')
    monkeypatch.setattr(application, '_calendly_event_types_for_context', lambda data: [event('aps', scheduling_url=application.FORMATION_BOOKING_URLS['APS'])])
    monkeypatch.setattr(application, '_calendly_request', lambda method, path, **kw: {
        'collection': [{'member': CASSANDRE}] if path == '/event_type_memberships' else []})
    client = application.app.test_client()
    path = '/api/crm/calendly/cassandre-availability'
    assert client.get(path).status_code in (302, 401)
    with client.session_transaction() as session:
        session['user_email'] = calendar.HOST_EMAIL
    response = client.get(path)
    assert response.status_code == 200
    assert 'no-store' in response.headers['Cache-Control']
    assert list(response.json['days'].values()) == [0] * 5
    for invalid in ['wrong', '2026-02-30', '20261118', '9999-12-31']:
        assert client.get(path, query_string={'date': invalid}).status_code == 400
    monkeypatch.setattr(application, '_calendly_request', lambda *args, **kwargs: {})
    assert client.get(path + '?date=2000-03-01').json == {'days': {'2000-03-01': 0}}
    weekend = client.get(path + '?date=2099-03-01')
    assert weekend.json == {'days': {'2099-03-01': 0}} and 'no-store' in weekend.headers['Cache-Control']
    error = client.get(path + '?date=2099-03-02')
    assert error.status_code == 503 and 'days' not in error.json


def test_calendar_counts_exact_candidate_slots_in_overview_and_day_view(monkeypatch):
    class FridayMorning(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 11, 13, 7, tzinfo=UTC).astimezone(tz)

    monkeypatch.setattr(application.datetime, 'datetime', FridayMorning)
    dates = [date(2026, 11, n) for n in (13, 16, 17, 18, 19)]
    monday, wednesday, outside = dates[1], dates[3], date(2026, 11, 20)

    def starts(day, count, hour=9):
        start = datetime.combine(day, datetime.min.time(), calendar.PARIS).replace(hour=hour)
        return [slot(calendar.stamp(start + timedelta(minutes=15 * i))) for i in range(count)]

    catalog = [
        event('aps', scheduling_url='https://calendly.com/integraleacademy/aps/'),
        event('desp', scheduling_url='https://calendly.com/integraleacademy/dirigeant'),
        event('personal', scheduling_url='https://calendly.com/cassandre-integraleacademy/15min'),
        event('other_account', scheduling_url='https://calendly.com/integralesecuriteformations/apr'),
        event('apprenticeship', scheduling_url='https://calendly.com/integraleacademy/parcourssecurite'),
    ]
    public_slots = starts(TODAY, 9) + starts(TODAY + calendar.DAY, 5) + starts(wednesday, 3) + starts(outside, 15)
    private_slots = starts(monday, 12)
    available = {
        'aps': public_slots, 'desp': public_slots[1:],
        'personal': private_slots, 'other_account': private_slots, 'apprenticeship': private_slots,
    }
    queried_types = set()

    def provider(method, path, *, params):
        event_uri = params['event_type']
        queried_types.add(event_uri)
        if path == '/event_type_memberships':
            return {'collection': [{'member': CASSANDRE}]}
        assert path == '/event_type_available_times'
        return {'collection': available[event_uri]}

    bookings = [dict(host_email=calendar.HOST_EMAIL, status='active', start_time=row['start_time'])
                for row in starts(monday, 10) + starts(wednesday, 12, hour=13)]
    monkeypatch.setattr(application, '_load_data_snapshot', lambda: {'crm_calendly_appointments': bookings})
    monkeypatch.setattr(application, '_CASSANDRE_CALENDAR', calendar.CassandreCalendar())
    monkeypatch.setattr(application, '_calendly_event_types_for_context', lambda data: catalog)
    monkeypatch.setattr(application, '_calendly_request', provider)
    monkeypatch.setenv('CALENDLY_ACCESS_TOKEN', 'test')
    client = application.app.test_client()
    with client.session_transaction() as session:
        session['user_email'] = calendar.HOST_EMAIL
    path = '/api/crm/calendly/cassandre-availability'
    expected = dict(zip(map(str, dates), [0, 0, 0, 3, 0]))
    assert client.get(path).get_json()['days'] == expected
    for day, count in [(TODAY, 0), (TODAY + calendar.DAY, 0), (monday, 0), (wednesday, 3), (outside, 15)]:
        assert client.get(path, query_string={'date': str(day)}).get_json()['days'] == {str(day): count}
    assert queried_types == {'aps', 'desp'}

    # A newly released slot must appear exactly once, on both views, on refresh.
    for event_uri in ('aps', 'desp'):
        available[event_uri] = available[event_uri] + starts(monday, 1)
    assert client.get(path, query_string={'refresh': '1'}).get_json()['days'][str(monday)] == 1
    assert client.get(path, query_string={'date': str(monday), 'refresh': '1'}).get_json()['days'] == {str(monday): 1}


def test_calendar_tiles_selected_day_refresh_and_failure_in_browser(tmp_path, monkeypatch):
    from urllib.parse import parse_qs, urlsplit
    playwright = pytest.importorskip('playwright.sync_api')
    monkeypatch.setattr(application, 'DATA_FILE', str(tmp_path / 'calendar.json'))
    client = application.app.test_client()
    with client.session_transaction() as session:
        session['user_email'] = calendar.HOST_EMAIL
    calls = []
    failed = False
    counts = {f'2026-11-{n}': count for n, count in zip(range(16, 21), [0, 0, 3, 13, 15])}

    def serve(route):
        url = urlsplit(route.request.url)
        if url.netloc != 'calendar.test' or route.request.method != 'GET':
            return route.abort()
        if url.path.endswith('/cassandre-availability'):
            params = parse_qs(url.query)
            calls.append(params)
            if failed:
                return route.fulfill(status=503, json={'error': 'Calendly est indisponible.'})
            day = params.get('date', [''])[0]
            return route.fulfill(json={'days': {day: 4} if day else counts})
        if url.path.startswith('/api/'):
            return route.fulfill(json={})
        response = client.get(url.path, query_string=url.query)
        return route.fulfill(status=response.status_code, body=response.data, content_type=response.content_type)

    with playwright.sync_playwright() as engine:
        try:
            browser = engine.chromium.launch()
        except playwright.Error as exc:
            pytest.skip(f'Chromium indisponible : {exc}')
        try:
            page = browser.new_page(locale='fr-FR', timezone_id='America/Los_Angeles', viewport={'width': 390, 'height': 800})
            page.clock.set_fixed_time('2026-11-13T23:15:00Z')  # Already Saturday in Paris.
            page.route('**/*', serve)
            page.goto('https://calendar.test/crm/calendrier')
            badge = page.locator('#calendarDayFree')
            tiles = page.locator('.cassandre-day')
            total = page.locator('.cassandre-total strong')
            playwright.expect(tiles).to_have_count(5)
            assert tiles.evaluate_all('tiles => tiles.map(t => t.dataset.date)') == list(counts)
            playwright.expect(page.locator('.cassandre-range')).to_contain_text('16')
            playwright.expect(page.locator('.cassandre-range')).to_contain_text('20 novembre')
            playwright.expect(total).to_have_text('31')
            playwright.expect(page.locator('.cassandre-total')).to_contain_text('31 au total sur les 5 prochains jours')
            playwright.expect(badge).to_have_text('0 place restante avec Cassandre')
            tiles.nth(2).click()
            playwright.expect(badge).to_have_text('3 places restantes avec Cassandre')
            playwright.expect(tiles.nth(2)).to_have_attribute('aria-pressed', 'true')
            assert len(calls) == 1
            page.locator('#calendarDate').fill('2026-11-22')
            playwright.expect(badge).to_have_text('0 place restante avec Cassandre')
            assert len(calls) == 1
            page.locator('#calendarDate').fill('2026-11-25')
            playwright.expect(badge).to_have_text('4 places restantes avec Cassandre')
            playwright.expect(total).to_have_text('31')
            assert calls[-1] == {'date': ['2026-11-25']}
            failed = True
            tiles.first.click()
            page.locator('#calendarRefresh').click()
            playwright.expect(page.locator('.cassandre-notice')).to_contain_text('Calendly est indisponible')
            playwright.expect(total).to_have_text('31')
            playwright.expect(badge).to_have_text('0 place restante avec Cassandre')
            playwright.expect(page.locator('.cassandre-updated')).to_contain_text('Mis à jour à')
            failed = False
            counts['2026-11-18'] = 4
            page.locator('.cassandre-notice button').click()
            playwright.expect(total).to_have_text('32')
            playwright.expect(page.locator('.cassandre-notice')).to_be_hidden()
            assert page.locator('.cassandre-panel').evaluate('el => el.scrollWidth <= el.clientWidth')

            counts.clear()
            counts.update(dict.fromkeys(['2026-12-30', '2026-12-31', '2027-01-01', '2027-01-04', '2027-01-05'], 1))
            page.clock.set_fixed_time('2026-12-29T23:30:00Z')
            page.reload()
            playwright.expect(total).to_have_text('5')
            assert tiles.evaluate_all('tiles => tiles.map(t => t.dataset.date)') == list(counts)
            page.locator('#calendarDate').fill('2027-01-02')
            playwright.expect(badge).to_have_text('0 place restante avec Cassandre')
            playwright.expect(total).to_have_text('5')
        finally:
            browser.close()


def test_recent_aggregate_does_not_wait_for_another_date_and_expires():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    crm = calendar.CassandreCalendar()
    held, release = Event(), Event()

    def read(path, params):
        if path == '/event_type_memberships':
            return [{'member': CASSANDRE}]
        if '2026-11-25' in params['end_time']:
            held.set()
            assert release.wait(5)
            return []
        return [slot('2026-11-16T08:00:00Z')]

    args = (NOW, 'account', lambda: [event('solo')], read)
    expected = crm.counts(TODAY, 7, *args)
    assert expected['2026-11-16'] == 1
    assert crm.last_known(TODAY, 7, NOW, 'other') is None
    with ThreadPoolExecutor(max_workers=2) as pool:
        future = pool.submit(crm.counts, date(2026, 11, 25), 1, *args)
        try:
            assert held.wait(3)
            assert pool.submit(crm.counts, TODAY, 7, *args).result(timeout=1) == expected
        finally:
            release.set()
        assert future.result() == {'2026-11-25': 0}
    assert crm.last_known(TODAY, 7, NOW + timedelta(seconds=179), 'account')['days'] == expected
    assert crm.last_known(TODAY, 7, NOW + timedelta(minutes=3), 'account') is None


def test_parallel_provider_reads_still_remove_unavailable_slots():
    from threading import Barrier

    together = Barrier(2)
    shared = {'uri': 'event', 'host': 'host', 'duration': timedelta(minutes=15),
              'before': timedelta(), 'after': timedelta(), 'schedule': {
                  'timezone': 'Europe/Paris',
                  'rules': [{'type': 'wday', 'wday': 'monday',
                             'intervals': [{'from': '08:00', 'to': '15:00'}]}]}}
    start = datetime(2026, 11, 16, 8, tzinfo=UTC)

    def read(path, params):
        together.wait(timeout=3)
        if path == '/user_busy_times':
            return [{'start_time': '2026-11-16T08:00:00Z', 'end_time': '2026-11-16T08:30:00Z'}]
        assert path == '/event_type_available_times'
        return [slot('2026-11-16T08:15:00Z'), slot('2026-11-16T08:45:00Z')]

    assert calendar._available_starts([shared], start, start + calendar.DAY, NOW, read) == {
        start + timedelta(minutes=45)}


def test_background_refresh_keeps_valid_counts_and_stops_when_leaving(tmp_path, monkeypatch):
    from urllib.parse import urlsplit
    pw = pytest.importorskip('playwright.sync_api')
    monkeypatch.setattr(application, 'DATA_FILE', str(tmp_path / 'calendar.json'))
    client = application.app.test_client()
    with client.session_transaction() as session:
        session['user_email'] = calendar.HOST_EMAIL
    pending, calls, errors = [], [], []
    days = {f'2026-11-{day}': 1 for day in range(16, 21)}

    def serve(route):
        url = urlsplit(route.request.url)
        if url.netloc != 'calendar.test' or route.request.method != 'GET':
            return route.abort()
        if url.path.endswith('/cassandre-availability'):
            calls.append(url.query)
            if len(calls) == 1:
                return route.fulfill(json={'days': days})
            pending.append(route)
            return
        if url.path.startswith('/api/'):
            return route.fulfill(json={'contacts': [], 'appointments': [], 'unchanged': True})
        result = client.get(url.path)
        return route.fulfill(body=result.data, content_type=result.content_type, status=result.status_code)

    with pw.sync_playwright() as driver:
        try:
            browser = driver.chromium.launch()
        except pw.Error as exc:
            pytest.skip(str(exc))
        try:
            page = browser.new_page(timezone_id='Europe/Paris')
            page.on('pageerror', lambda exc: errors.append(str(exc)))
            page.clock.install(time='2026-11-16T08:15:00Z')
            page.route('**/*', serve)
            page.goto('https://calendar.test/crm/calendrier')
            total = page.locator('.cassandre-total strong')
            pw.expect(total).to_have_text('5')
            with page.expect_request('**/cassandre-availability*'):
                page.clock.fast_forward(47_000)
            pw.expect(page.locator('.cassandre-updated')).to_contain_text('Actualisation en cours')
            pw.expect(total).to_have_text('5')
            assert len(pending) == 1
            pending.pop().fulfill(json={'days': dict(days, **{'2026-11-16': 4})})
            pw.expect(total).to_have_text('8')
            with page.expect_request('**/cassandre-availability*'):
                page.clock.fast_forward(47_000)
            pw.expect(page.locator('.cassandre-panel')).to_have_attribute('aria-busy', 'true')
            pending.pop().fulfill(status=503, json={'error': 'Indisponible'})
            pw.expect(total).to_have_text('8')
            pw.expect(page.locator('.cassandre-updated')).to_contain_text('À revérifier')
            with page.expect_request('**/cassandre-availability*'):
                page.clock.fast_forward(181_000)
            pw.expect(total).to_have_text('—')
            pending.pop().fulfill(json={'days': days})
            pw.expect(total).to_have_text('5')
            assert len(calls) == 4
            page.get_by_role('link', name='Contacts', exact=True).click()
            pw.expect(page.locator('#workspaceList')).to_be_visible()
            page.clock.fast_forward(65_000)
            assert len(calls) == 4
            assert not errors
        finally:
            browser.close()
