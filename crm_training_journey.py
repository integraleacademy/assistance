"""Private, aggregate counts for the public training form, independent of CRM drafts."""
from contextlib import closing
import logging
import os
import re
import secrets
import sqlite3
import time

from flask import abort, current_app, make_response, render_template, request
from itsdangerous import BadData, URLSafeTimedSerializer
from urllib.parse import parse_qs, urlsplit

from vtc_form_audience import AUTOMATED

COURSES = {"APS": "APS", "A3P": "A3P", "DESP_INIT": "DESP initial", "DESP_VAE": "DESP en VAE",
           "VTC": "VTC", "SSIAP": "SSIAP 1", "SSIAP2": "SSIAP 2", "SSIAP3": "SSIAP 3"}
FIELDS = {
    "nom": "Nom", "prenom": "Prénom", "mail": "Adresse e-mail", "mail_confirm": "Confirmation de l’e-mail",
    "telephone": "Téléphone", "formation": "Formation", "centre": "Centre", "dates": "Session ou examen",
    "cpf_consulte": "Consultation du CPF", "cpf_montant": "Montant du CPF",
    "france_travail": "Demande à France Travail", "ft_refus_ok": "Financement en cas de refus",
    "financement_perso": "Financement personnel ou CPF", "identite_numerique": "Identité Numérique",
    "cnaps_ok": "Carte professionnelle CNAPS", "garde_vue": "Garde à vue ou empreintes",
    "titre_sejour": "Titre de séjour", "ssiap_secourisme_valide": "Certificat de secourisme",
    "souhaite_devis": "Demande de devis", "accord_transmission": "Récapitulatif et transmission",
}
SPECIFIC = {"centre", "dates", "cnaps_ok", "garde_vue", "titre_sejour", "ssiap_secourisme_valide"}
DAY = 86400
RETENTION = 30 * DAY
IDLE = 30 * 60
ENDPOINT = "demande_informations_formations"


def _signer():
    return URLSafeTimedSerializer(current_app.secret_key, salt="training-form-progress-v1")


def _excluded():
    return (request.args.get("secretariat") == "1" or request.headers.get("Sec-GPC") == "1"
            or request.headers.get("DNT") == "1" or AUTOMATED.search(request.user_agent.string))


def issue_ticket():
    if _excluded() or request.endpoint != ENDPOINT:
        return ""
    # Only the consented handoff includes a click in the request. Never retain its value here.
    paid = request.args.get("ia_ads") != "off" and any(
        re.fullmatch(r"[a-zA-Z0-9._~+=/-]{1,512}", request.args.get(k, "")) for k in ("gclid", "gbraid", "wbraid"))
    return _signer().dumps([secrets.token_hex(16), paid])


def _ticket(value):
    if not isinstance(value, str) or not value or len(value) > 256 or _excluded():
        return None
    try:
        return _signer().loads(value, max_age=DAY)
    except BadData:
        return None


def _connect(directory):
    db = sqlite3.connect(os.path.join(directory, "training-journeys.sqlite3"), timeout=0.25)
    db.execute("""CREATE TABLE IF NOT EXISTS journeys (
        ref TEXT PRIMARY KEY, opened INTEGER NOT NULL, updated INTEGER NOT NULL, seq INTEGER NOT NULL,
        course TEXT NOT NULL, paid INTEGER NOT NULL, field TEXT NOT NULL, state TEXT NOT NULL,
        seen TEXT NOT NULL, started INTEGER NOT NULL) WITHOUT ROWID""")
    db.execute("CREATE INDEX IF NOT EXISTS journey_opened ON journeys(opened)")
    return db


def record(directory, ticket, course, seq, field, state, now=None):
    ref, paid = ticket
    now = int(time.time()) if now is None else now
    with closing(_connect(directory)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("DELETE FROM journeys WHERE opened <= ?", (now - RETENTION,))
        previous = db.execute("SELECT course, seq, state, seen FROM journeys WHERE ref = ?", (ref,)).fetchone()
        seen = set(previous[3].split(",")) if previous else set()
        if previous and (previous[2] == "finish" or seq <= previous[1]):
            # Mobile beacons may arrive out of sequence. A delayed view cannot reopen a finished form.
            if seq < previous[1] and state == "view" and (previous[0] == course or field not in SPECIFIC):
                seen.add(field)
                db.execute("UPDATE journeys SET seen = ? WHERE ref = ?", (",".join(sorted(seen)), ref))
            return
        if previous and previous[0] != course:
            seen -= SPECIFIC
        if field:
            seen.add(field)
        db.execute("""INSERT INTO journeys VALUES (?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(ref) DO UPDATE SET updated=excluded.updated, seq=excluded.seq, course=excluded.course,
            field=excluded.field, state=excluded.state, seen=excluded.seen,
            started=max(journeys.started,excluded.started), paid=excluded.paid""",
                   (ref, now, now, seq, course, int(paid), field, state, ",".join(sorted(seen)), int(bool(field))))


def summary(directory, days, course="", paid_only=False, now=None):
    now = int(time.time()) if now is None else now
    totals = dict(opened=0, started=0, active=0, exits=0, finished=0, untouched=0)
    rows = {k: {"label": v, "views": 0, "active": 0, "exits": 0} for k, v in FIELDS.items()}
    with closing(_connect(directory)) as db, db:
        db.execute("DELETE FROM journeys WHERE opened <= ?", (now - RETENTION,))
        for changed, state, field, seen, started in db.execute(
            """SELECT updated,state,field,seen,started FROM journeys WHERE opened > ?
               AND (? = '' OR course = ?) AND (? = 0 OR paid = 1)""", (now - days * DAY, course, course, int(paid_only))):
            totals["opened"] += 1
            totals["started"] += started
            done = state == "finish"
            left = state == "leave" or now - changed >= IDLE
            status = "finished" if done else "active" if not left else "exits" if started else "untouched"
            totals[status] += 1
            for key in seen.split(","):
                if key in rows:
                    rows[key]["views"] += 1
            if not done and field in rows:
                rows[field][status] += 1
    return totals, list(rows.values())


def register(legacy):
    app = legacy.app
    app.jinja_env.globals["training_journey_ticket"] = issue_ticket

    @app.post("/api/parcours-formation")
    def training_journey_event():
        if request.content_length is None or request.content_length > 512 or request.headers.get("Sec-Fetch-Site") == "cross-site":
            abort(400)
        event = request.get_json(silent=True)
        if not isinstance(event, dict) or set(event) != {"ticket", "seq", "course", "field", "state"}:
            abort(400)
        seq, course, field, state = (event[k] for k in ("seq", "course", "field", "state"))
        if (type(seq) is not int or not 1 <= seq <= 10000 or not isinstance(course, str)
                or (course and course not in COURSES) or not isinstance(field, str) or (field and field not in FIELDS)
                or state not in ("view", "leave")):
            abort(400)
        ticket = _ticket(event["ticket"])
        if ticket:
            try:
                record(legacy.DATA_DIR, ticket, course, seq, field, state)
            except sqlite3.Error:
                return "", 503
        return "", 204

    @app.after_request
    def training_journey_result(response):
        if request.endpoint != ENDPOINT:
            return response
        response.headers["Cache-Control"] = "private, no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.method != "POST" or response.status_code != 200:
            return response
        # Only the application's confirmed save can finish a journey. No public 'finish' event.
        try:
            ticket = _ticket(request.headers.get("X-Training-Journey"))
            if not ticket or not response.is_json:
                return response
            confirmation = (response.get_json(silent=True) or {}).get("confirmation_url")
            course = request.form.get("formation")
            if confirmation and course in COURSES:
                # The signed conversion receipt proves the final permission, including a first
                # choice made in the form. A refusal removes the visit from the paid segment.
                paid = "ref" in parse_qs(urlsplit(confirmation).query)
                record(legacy.DATA_DIR, (ticket[0], paid), course, 10001, "accord_transmission", "finish")
        except Exception:
            # A counter must never turn an accepted lead into an error or cause a second submission.
            logging.getLogger(__name__).warning("Compteur du formulaire indisponible après confirmation")
        return response

    @app.get("/admin/statistiques-formulaire")
    @legacy.login_required
    def training_journey_dashboard():
        if (legacy.current_user() or {}).get("role") != "admin":
            abort(403)
        course = request.args.get("formation", "")
        days = request.args.get("jours", 7, type=int)
        paid_only = request.args.get("source") == "google"
        if (course and course not in COURSES) or days not in (1, 7, 30):
            abort(400)
        totals, rows = summary(legacy.DATA_DIR, days, course, paid_only)
        response = make_response(render_template("crm_training_journey.html", totals=totals, rows=rows,
            courses=COURSES, course=course, days=days, paid_only=paid_only))
        response.headers["Cache-Control"] = "private, no-store"
        response.headers["X-Robots-Tag"] = "noindex"
        return response
