"""Sessions du calendrier public utiles aux e-mails CRM et à la prise d’appel."""
import calendar
import datetime
import logging
import re
import threading
import time
from dataclasses import dataclass

import requests

from crm_location_normalization import canonical_crm_location


PUBLIC_CALENDAR = "https://integraleacademyofficiel-1.onrender.com/api/sessions"
REFRESH_SECONDS = 60
_MONTHS = "janvier février mars avril mai juin juillet août septembre octobre novembre décembre".split()
_CENTRES = {"Côte d’Azur": "cote_azur", "Auvergne": "auvergne", "Paris": "paris"}
_SLUGS = {"aps": "APS", "a3p-apr": "A3P", "desp-dssp": "DESP_INIT", "ssiap-1": "SSIAP", "ssiap-2": "SSIAP2", "ssiap-3": "SSIAP3"}
_lock = threading.Lock()
_next_refresh = 0
_refresh_ok = False
_calendar = {}


def display_session(row):
    """Format the availability shown to visitors and the call desk, including saved CRM badges."""
    if row.get("full") or str(row.get("badge") or "").strip().casefold() == "complet":
        return {**row, "full": True, "badge": "Complet, sur liste d'attente"}
    return row


def desk_session(row):
    row = display_session(row)
    badge = str(row.get("badge") or "").strip()
    if not badge:
        return row
    # Older CRM entries only store the availability as a free-text badge.
    places = re.search(r"\b(\d+)\s+places?\b", badge, re.I)
    if row.get("full") or re.match(r"complet(?:e|\b)", badge, re.I):
        tone = "full"
    elif places:
        count = int(places[1])
        capacity = row.get("capacity")
        if type(capacity) is not int or capacity <= 0:
            capacity = 12
        if count == 0:
            tone = "full"
        elif count <= 3:
            tone = "critical"
        elif count >= 0.75 * capacity:
            tone = "available"
        elif count >= 0.5 * capacity:
            tone = "moderate"
        else:
            tone = "low"
    else:
        tone = "unknown"
    return {**row, "badge_tone": tone}


def _french_date(day):
    number = "1er" if day.day == 1 else str(day.day)
    return f"{number} {_MONTHS[day.month - 1]} {day.year}"


def _iso_day(value):
    if not isinstance(value, str):
        return None
    try:
        return datetime.date.fromisoformat(value[:10])
    except ValueError:
        return None


def _sst_variant(text):
    match = re.search(r"\b(avec|sans) SST\b", text or "", re.I)
    return match[1].lower() + " SST" if match else ""


DELIVERY_MODES = {"remote": "Distanciel", "inPerson": "Présentiel"}
DELIVERY_DATE_FIELDS = tuple(prefix + suffix for prefix in DELIVERY_MODES for suffix in ("StartDate", "EndDate"))


def _delivery_periods(row):
    periods = {}
    for prefix, label in DELIVERY_MODES.items():
        start = _iso_day(row.get(prefix + "StartDate"))
        end = _iso_day(row.get(prefix + "EndDate"))
        if start and end and start <= end:
            periods[prefix] = f"{label} du {start:%d/%m/%Y} au {end:%d/%m/%Y}"
            if prefix == "inPerson":
                pause = _iso_day(row.get("inPersonFirstEndDate"))
                resume = _iso_day(row.get("inPersonResumeDate"))
                if pause and resume and start <= pause < resume <= end:
                    periods[prefix] = (f"{label} du {start:%d/%m/%Y} au {pause:%d/%m/%Y}, "
                                       f"puis du {resume:%d/%m/%Y} au {end:%d/%m/%Y}")
    return periods


def _desk_periods(row, code, published=None):
    periods = {**(published or {}), **_delivery_periods(row)}
    if code == "APS":
        for prefix, label in DELIVERY_MODES.items():
            periods.setdefault(prefix, f"{label} : dates à confirmer par le centre")
    return " · ".join(periods[prefix] for prefix in DELIVERY_MODES if prefix in periods)


@dataclass(frozen=True)
class PublishedSession:
    start: datetime.date
    end: datetime.date
    exam: datetime.date | None
    variant: str
    periods: dict[str, str]
    badge: str
    public_id: str = ""
    capacity: int | None = None

    @property
    def label(self):
        return f"Du {_french_date(self.start)} au {_french_date(self.end)}"

    @property
    def email_label(self):
        exam = f" — examen le {_french_date(self.exam)}" if self.exam else ""
        variant = f" ({self.variant})" if self.variant else ""
        return self.label + exam + variant


def _public_calendar(rows):
    result = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        training = row.get("training")
        if not isinstance(training, dict) or training.get("isActive") is False or row.get("status") == "HIDDEN":
            continue
        code = "VTC_EXAM" if row.get("scheduleKind") == "vtc-exam" and training.get("slug") == "vtc" else _SLUGS.get(training.get("slug"))
        centre = _CENTRES.get(canonical_crm_location(row.get("location")))
        start, end = _iso_day(row.get("startDate")), _iso_day(row.get("endDate"))
        if not (code and centre and start and end and start <= end):
            continue
        seats = row.get("seatsLeft")
        badge = ""
        if row.get("status") == "FULL" or (row.get("showSeatsLeft") and type(seats) is int and seats == 0):
            badge = "Complet"
        elif row.get("showSeatsLeft") and type(seats) is int and seats > 0:
            badge = f"{seats} place disponible" if seats == 1 else f"{seats} places disponibles"
        session = PublishedSession(start, end, _iso_day(row.get("examDate")), _sst_variant(row.get("title")),
                                   _delivery_periods(row), badge, str(row.get("id") or ""), row.get("seatsTotal"))
        result.setdefault((centre, code), []).append(session)
    return result


def _published_sessions(*, require_current=False):
    global _calendar, _next_refresh, _refresh_ok
    with _lock:
        now = time.monotonic()
        if now >= _next_refresh:
            try:
                response = requests.get(PUBLIC_CALENDAR, timeout=(2, 3))
                response.raise_for_status()
                payload = response.json()
                rows = payload["sessions"]
                if not isinstance(rows, list):
                    raise ValueError("Invalid public session list")
                _calendar = _public_calendar(rows + payload.get("vtcExams", []))
                _refresh_ok = True
                _next_refresh = now + REFRESH_SECONDS
            except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError) as exc:
                logging.getLogger(__name__).warning("Planning public temporairement indisponible (%s)", type(exc).__name__)
                _refresh_ok = False
                _next_refresh = now + 60
        return _calendar if _refresh_ok or not require_current else {}


def website_ssiap_selection(session_id, formula, today, formation="SSIAP"):
    """A website handoff is a request for a published session, never a seat reservation."""
    if not isinstance(session_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", session_id):
        return None
    if formation not in {"SSIAP", "SSIAP3"}:
        return None
    for item in _published_sessions().get(("cote_azur", formation), []):
        if item.public_id != session_id or item.start < today or item.badge == "Complet":
            continue
        if formation == "SSIAP3":
            return {"id": session_id, "formation": formation, "label": item.email_label,
                    "date_examen": item.exam.isoformat() if item.exam else ""}
        variants = {"avec SST": "ssiap-1-sst", "sans SST": "ssiap-1"}
        selected = variants.get(item.variant, formula)
        if selected not in {"ssiap-1", "ssiap-1-sst"}:
            return None
        label = "SSIAP 1 + SST" if selected == "ssiap-1-sst" else "SSIAP 1 sans SST"
        return {"id": session_id, "formation": formation, "formula": selected, "formula_label": label,
                "label": f"{item.label} · {label}", "date_examen": item.exam.isoformat() if item.exam else ""}
    return None


def website_course_selection(session_id, formation, sessions, now, date_range):
    """Match the website id to one current, bookable choice in the application form."""
    if formation not in {"APS", "A3P", "DESP_INIT", "VTC", "SSIAP2"} or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", session_id or ""):
        return None
    calendar_key = "VTC_EXAM" if formation == "VTC" else formation
    matches = [(centre, row) for (centre, code), rows in _published_sessions(require_current=True).items() if code == calendar_key
               for row in rows if row.public_id == session_id and row.start >= now.date() and row.badge != "Complet"]
    if len(matches) != 1:
        return None
    centre, public = matches[0]
    choice = {"formation": formation, "centre": centre, "id": session_id}
    if formation == "VTC":
        if public.start == now.date() and now.hour >= 12:
            return None
        label = f"Examen théorique · semaine du {_french_date(public.end)}"
        if public.exam:
            label += f" · pratique semaine du {_french_date(public.exam)}"
        return {**choice, "label": label, "date_examen": public.end.isoformat()}
    offered = [row for row in sessions.get(centre, {}).get(formation, []) if not display_session(row).get("full")
               and date_range(row["label"]) == (public.start, public.end)
               and (not public.exam or not row.get("date_examen") or row["date_examen"] == public.exam.isoformat())]
    return {**offered[0], **choice} if len(offered) == 1 else None


def email_session_labels(centre, formation, local_labels, today, date_range):
    """Prefer published labels (including exam/SST), keeping CRM-only sessions."""
    sessions = [item for item in _published_sessions().get((centre, formation), []) if item.start >= today]
    public_ranges = {(item.start, item.end) for item in sessions}
    combined = [(item.start, item.email_label) for item in sessions]
    for label in local_labels:
        start, end = date_range(label)
        if (start, end) not in public_ranges:
            combined.append((start or datetime.date.max, label))
    return list(dict.fromkeys(label for _, label in sorted(combined)))


def desk_calendar(local, *, today, date_range, use_public):
    """Keep CRM dates. Enrich exact matches, and add public sessions where the CRM has no equivalent."""
    public = _published_sessions() if use_public else {}
    result = {}
    keys = {(centre, code) for centre, courses in local.items() for code in courses} | {key for key in public if key[1] != "VTC_EXAM"}
    for centre, code in keys:
        rows = []
        local_ranges = []
        for original in local.get(centre, {}).get(code, []):
            label = str(original.get("label") or "").strip()
            start, end = date_range(label)
            if not label:
                continue
            row = dict(original)
            row["start_date"] = start.isoformat() if start else ""
            if details := _desk_periods(row, code):
                row["periods"] = details
            if (code in {"DESP_VAE", "VTC"} and start and end and not row.get("date_examen")
                    and start.day == 1 and start.replace(day=calendar.monthrange(start.year, start.month)[1]) == end):
                row["month_preference"] = f"{_MONTHS[start.month - 1].capitalize()} {start.year}"
            rows.append(row)
            if start and end:
                local_ranges.append((start, end, row))
        for session in public.get((centre, code), []):
            if session.start < today:
                continue
            compatible = [(start, end, row) for start, end, row in local_ranges
                          if not session.variant or _sst_variant(row["label"]) in ("", session.variant)]
            match = next((row for start, end, row in compatible if (start, end) == (session.start, session.end)), None)
            if match is None:
                # A slightly rescheduled cohort appears only at the dates retained by the secretariat.
                if code != "SSIAP" and any(abs((start - session.start).days) <= 7 and start <= session.end
                                           and session.start <= end for start, end, _ in compatible):
                    continue
                label = session.label + (f" ({session.variant})" if session.variant else "")
                if any(row["label"] == label for row in rows):
                    continue
                match = {"label": label, "start_date": session.start.isoformat()}
                rows.append(match)
            if not match.get("date_examen") and session.exam:
                match["date_examen"] = session.exam.isoformat()
            if not match.get("badge") and session.badge:
                match["badge"] = session.badge
            if not match.get("capacity") and session.capacity:
                match["capacity"] = session.capacity
            if session.variant and not _sst_variant(match["label"]):
                match["label"] += f" ({session.variant})"
            if details := _desk_periods(match, code, session.periods):
                match["periods"] = details
        result.setdefault(centre, {})[code] = sorted(rows, key=lambda row: row["start_date"] or "9999")
    return result
