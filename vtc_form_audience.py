"""Anonymous hourly counts for the official VTC page's information form."""
from contextlib import closing
from datetime import datetime, timedelta
import hashlib
import hmac
import os
import re
import sqlite3
import time
from zoneinfo import ZoneInfo

PARIS = ZoneInfo('Europe/Paris')
TICKET = re.compile(r'(\d{10})\.([a-f0-9]{32})\.([a-f0-9]{64})')
AUTOMATED = re.compile(r'bot\b|crawler|spider|preview|lighthouse|headless|facebookexternalhit|meta-external', re.I)


def ticket_id(ticket, headers):
    key = os.getenv('VTC_FUNNEL_KEY')
    if not key or headers.get('DNT') == '1' or headers.get('Sec-GPC') == '1' or AUTOMATED.search(headers.get('User-Agent', '')):
        return None
    match = TICKET.fullmatch(ticket) if isinstance(ticket, str) else None
    if not match or not -60 <= time.time() - int(match[1]) <= 7 * 86400:
        return None
    signature = hmac.new(key.encode(), f'vtc-form-v1:{match[1]}.{match[2]}'.encode(), hashlib.sha256).hexdigest()
    return match[2] if hmac.compare_digest(signature, match[3]) else None


def read_token(key):
    return hmac.new(key.encode(), b'vtc-hourly-summary-v1', hashlib.sha256).hexdigest()


def connect(directory):
    db = sqlite3.connect(os.path.join(directory, 'vtc-form-audience.sqlite3'), timeout=4)
    db.execute('CREATE TABLE IF NOT EXISTS forms (id TEXT PRIMARY KEY, started TEXT NOT NULL, received TEXT) WITHOUT ROWID')
    db.execute('CREATE TABLE IF NOT EXISTS coverage (singleton INTEGER PRIMARY KEY CHECK(singleton=1), since TEXT NOT NULL)')
    db.execute('INSERT OR IGNORE INTO coverage VALUES (1,?)', (datetime.now(PARIS).isoformat(timespec='seconds'),))
    db.commit()
    return db


def record(directory, form_id, received_at=None):
    hour = received_at or datetime.now(PARIS).strftime('%Y-%m-%dT%H')
    with closing(connect(directory)) as db, db:
        db.execute(UPSERT, (form_id, hour, received_at))


# A received form also proves that entry started, even if the first-input message was lost.
# Retried posts keep the earliest timestamp for each stage.
UPSERT = '''INSERT INTO forms VALUES (?,?,?) ON CONFLICT(id) DO UPDATE SET
    started=min(forms.started,excluded.started),
    received=CASE WHEN forms.received IS NULL THEN excluded.received WHEN excluded.received IS NULL THEN forms.received
                  ELSE min(forms.received,excluded.received) END'''


def summary(directory, requests):
    cutoff = (datetime.now(PARIS).date() - timedelta(days=394)).isoformat()
    with closing(connect(directory)) as db, db:
        # Recover an accepted event from the saved CRM request after an interrupted write.
        for row in requests:
            mark = row.get('vtc_form_audience')
            if mark and mark['hour'] >= cutoff:
                db.execute(UPSERT, (mark['id'], mark['hour'], mark['hour']))
        db.execute('DELETE FROM forms WHERE coalesce(received,started) < ?', (cutoff,))
        hours = db.execute('''SELECT hour,sum(starts),sum(receipts) FROM (
            SELECT started AS hour, count(*) AS starts, 0 AS receipts FROM forms WHERE started >= ? GROUP BY started
            UNION ALL SELECT received,0,count(*) FROM forms WHERE received >= ? GROUP BY received
            ) GROUP BY hour ORDER BY hour''', (cutoff, cutoff)).fetchall()
        return {'since': db.execute('SELECT since FROM coverage').fetchone()[0], 'hours': hours}
