"""Keep call answers across a Calendly booking, separately from final deliveries."""
from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import re
import sqlite3
import time
from uuid import uuid4

from flask import jsonify, request
from secretariat_calls import PARIS

CAMPAIGNS = {"DESP_INIT": "desp_initial", "DESP_VAE": "desp_vae", "SSIAP2": "ssiap2", "SSIAP3": "ssiap3"}
COURSE_MARKERS = tuple(CAMPAIGNS.values())
LIFETIME = 24 * 3600


def same_call(app, old, new):
    return (old["type"] == new["type"] == "formation" and old["formation"] == new["formation"]
            and app._crm_normalize_email(old["email"]) == app._crm_normalize_email(new["email"])
            and app._crm_normalize_phone(old["telephone"]) == app._crm_normalize_phone(new["telephone"])
            and all(app._crm_normalize_name(old[k]) == app._crm_normalize_name(new[k])
                    for k in ("prenom", "nom_famille")))


def snapshot(app, payload):
    """Use only the normal desk fields. Never put answers or the call key in tracking URLs."""
    if not isinstance(payload, dict) or payload.get("type") != "formation":
        raise ValueError("Demande de formation invalide.")
    key = app._secretariat_call_key(payload)
    code = str(payload.get("formation") or "")
    if not key or code not in app.SECRETARIAT_FORMATIONS or not isinstance(payload.get("formation"), str):
        raise ValueError("Vérifiez la formation et l’appel.")
    if any(len(str(value)) > 4000 for value in payload.values()):
        raise ValueError("Vérifiez la longueur des réponses.")
    entry = app._secretariat_form_entry(payload)
    if (not entry["prenom"] or not entry["nom_famille"] or "@" not in entry["email"]
            or not app._calendly_phone_number(entry["telephone"])):
        raise ValueError("Vérifiez les coordonnées avant la réservation.")
    entry.update(call_key_hash=key, crm_contact_id="", rdv="Rendez-vous réservé via Calendly",
                 statut="Appel à finaliser", callback_recipient="", rdv_date="", rdv_time="",
                 rdv_mode="", rdv_status="", rdv_url="", calendly_url=app.SECRETARIAT_FORMATIONS[code]["calendly"])
    return entry


def _path(app):
    return Path(str(app.DATA_FILE) + ".desk-intakes.sqlite3")


def stage(app, entry):
    # A signed webhook can arrive first, even if the tab closes before the iframe replies.
    # No CRM record, callback or delivery is created just by displaying the calendar.
    ref = "desk-" + uuid4().hex
    with closing(sqlite3.connect(_path(app))) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS intakes (ref TEXT PRIMARY KEY, expires REAL, answers TEXT)")
        db.execute("DELETE FROM intakes WHERE expires <= ?", (time.time(),))
        db.execute("INSERT INTO intakes VALUES (?, ?, ?)", (ref, time.time() + LIFETIME, json.dumps(entry)))
    return ref


def _matches_invitation(app, entry, appointment, contact):
    """A Calendly guest can edit prefilled details before confirming."""
    guest = {"prenom": entry["prenom"], "nom": entry["nom_famille"]}
    if (appointment.get("identity_conflict")
            or appointment.get("status", "active") != "active"
            or app._crm_normalize_email(entry["email"]) != app._crm_normalize_email(appointment.get("invitee_email"))
            or app._crm_calendly_name_match(guest, appointment.get("invitee_name")) is False
            or (appointment.get("invitee_phone") and app._calendly_phone_number(entry["telephone"])
                != app._calendly_phone_number(appointment["invitee_phone"]))):
        return False
    campaign = CAMPAIGNS.get(entry["formation"])
    if campaign and appointment.get("booking_course") not in (campaign, "", None):
        return False
    if not contact or not app._crm_secretariat_answers_match_contact(contact, entry):
        return False
    if campaign in ("desp_initial", "desp_vae"):
        course, pathway = app._crm_calendly_formation(app._crm_calendly_cached_payload(appointment))
        if course not in ("", "DESP") or (pathway and "desp_" + pathway.lower() != campaign):
            return False
    return True


def from_invitation(app, data, tracking, appointment, contact, *, new_contact=False):
    ref = str(tracking.get("utm_content") or "")
    if not re.fullmatch(r"desk-[0-9a-f]{32}", ref) or not _path(app).exists():
        return
    try:
        with closing(sqlite3.connect(_path(app))) as db:
            row = db.execute("SELECT answers FROM intakes WHERE ref=? AND expires>?", (ref, time.time())).fetchone()
    except sqlite3.Error:
        app.app.logger.exception("Lecture du brouillon indisponible pendant la synchronisation Calendly")
        return
    if not row:
        return
    entry = json.loads(row[0])
    campaign = CAMPAIGNS.get(entry["formation"])
    if campaign and tracking.get("utm_campaign") not in (campaign, "", None):
        return
    # A single Calendly name field splits a compound first name at the first
    # space. Trust the desk's boundaries only for this brand-new invitation
    # and only when both coordinates and the entire name agree.
    guest = {"prenom": entry["prenom"], "nom": entry["nom_famille"]}
    if (new_contact and app._crm_calendly_verified_pair(appointment, contact)
            and app._crm_calendly_name_match(guest, appointment.get("invitee_name")) is True
            and app._crm_calendly_name_match(contact, appointment.get("invitee_name")) is True
            and not app._crm_secretariat_answers_match_contact(contact, entry)):
        names = {"prenom": app._crm_format_first_name(guest["prenom"]),
                 "nom": app._crm_format_last_name(guest["nom"])}
        if not _matches_invitation(app, entry, appointment, {**contact, **names}):
            return
        contact.update(names)
    elif not _matches_invitation(app, entry, appointment, contact):
        return
    _record(app, data, entry, fresh_contact=contact if new_contact else None)


def _record(app, data, entry, *, fresh_contact=None):
    """Called under the CRM lock. A retry or late webhook cannot reopen a finished call."""
    rows = data.setdefault("secretariat_demandes", [])
    previous = next((r for r in reversed(rows) if r.get("call_key_hash") == entry["call_key_hash"]), None)
    if previous:
        return previous, False
    now = datetime.now(PARIS)
    entry.update(created_at=now.isoformat(), date=now.strftime("%d/%m/%Y %H:%M"))
    rows.append(entry)
    candidate = app._secretariat_existing_crm_contact(data, entry)
    before = dict(candidate or {})
    contact = None
    if not candidate or app._crm_secretariat_answers_match_contact(candidate, entry):
        # A webhook may beat the browser by a few seconds. Only the contact just
        # created for this exact invitation can be attributed to this desk call.
        if fresh_contact is not None and candidate is fresh_contact:
            candidate.update(source="assistant-secretariat", source_secretariat_id=entry["id"],
                             formulaire=dict(entry), commentaires=entry["notes"])
            app._crm_record_origin(candidate, "Secrétariat", source="assistant-secretariat",
                                   external_id=entry["id"], make_primary=True)
        contact = app._crm_create_contact_from_secretariat(
            data, entry, {"prenom": entry["prenom"], "nom": entry["nom_famille"]})
    # Only a contact created by this desk request needs a new Salesforce lead
    # on finalization. A Calendly-created contact already existed at this point.
    created = bool(contact and contact is not fresh_contact and contact.get("source_secretariat_id") == entry["id"])
    written = {}
    if contact:
        app._secretariat_apply_whatsapp_preference(contact, entry)
        if created or candidate is contact:
            written = {k: v for k, v in app._crm_secretariat_answer_values(entry).items()
                       if app._crm_is_empty(before.get(k)) and not app._crm_is_empty(v) and contact.get(k) == v}
        course = app.SECRETARIAT_FORMATIONS[entry["formation"]].get("short") or entry["formation"]
        session = entry["formation_date_souhaitee"] or entry["rentree_souhaitee"]
        app._crm_activity(contact, "inbound_request", "Réponses sauvegardées à la réservation",
                          " · ".join(filter(None, [course, session])))
        contact["updated_at"] = app._crm_now()
    entry["desk_autosave"] = {"created": created, "contact_id": entry["crm_contact_id"], "written": written}
    return entry, True


def save(app, entry, *, invitee_uri=""):
    with app._CRM_RECONCILIATION_LOCK:
        data = app.load_data()
        if invitee_uri:
            appointment = next((a for a in data.get("crm_calendly_appointments", [])
                                if a.get("invitee_uri") == invitee_uri), None)
            if appointment:
                contact = app._crm_contact(data, appointment.get("contact_id"))
                if not _matches_invitation(app, entry, appointment, contact):
                    return False
        saved, changed = _record(app, data, entry)
        if changed:
            app.save_data(data)
        return bool(saved.get("crm_contact_id") and same_call(app, saved, entry))


def finalize(app, data, entry, autosave):
    """Apply edits only to answers this call filled and nobody has since changed."""
    entry.pop("desk_autosave", None)
    contact = app._crm_contact(data, autosave["contact_id"]) if autosave["contact_id"] else None
    entry["crm_contact_id"] = autosave["contact_id"]
    inbound = next((r for r in data.get("crm_inbound_requests", [])
                    if r.get("source") == "assistant-secretariat" and r.get("external_id") == entry["id"]), None)
    if inbound:
        inbound["raw_payload"].update(entry, nom=entry["nom_famille"], mail=entry["email"])
        inbound["commentaire"] = entry["notes"]
    if not contact or not app._crm_secretariat_answers_match_contact(contact, entry):
        return
    values = app._crm_secretariat_answer_values(entry)
    if inbound:
        inbound["raw_payload"].update(formation=values["formation"], lieu=values["lieu"])
    if contact.get("formation") != values["formation"] or (
            values["desp_type"] and contact.get("desp_type") != values["desp_type"]):
        return
    for field, initial in autosave["written"].items():
        if contact.get(field) == initial:
            contact[field] = values[field]
    if autosave["created"] or contact.get("source_secretariat_id") == entry["id"]:
        contact["formulaire"] = dict(entry)
        if not contact.get("commentaires"):
            contact["commentaires"] = entry["notes"]


def register(app):
    if "secretariat_booking_answers" in app.app.view_functions:
        return

    @app.app.post("/api/secretariat/calendly/reponses", endpoint="secretariat_booking_answers")
    def answers():
        if not app._secretariat_role():
            return app._secretariat_private(jsonify(error="Reconnectez-vous au secrétariat."), 401)
        app.crm_external_access._require_csrf()
        body = request.get_json(silent=True)
        try:
            entry = snapshot(app, body)
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        if body.get("phase") == "prepare":
            return app._secretariat_private(jsonify(ok=True, reference=stage(app, entry)))
        if body.get("phase") != "confirmed":
            return jsonify(error="Étape de réservation inconnue."), 400
        linked = save(app, entry, invitee_uri=str(body.get("invitee_uri") or "").strip())
        return app._secretariat_private(jsonify(ok=True, linked=linked))
