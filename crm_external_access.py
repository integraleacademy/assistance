"""Accounts and server-side scope for the external reception desk."""

import fcntl
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import tempfile
import threading

from flask import abort, jsonify, make_response, redirect, render_template, request, session
from werkzeug.security import check_password_hash, generate_password_hash


ROLE = "external_secretariat"
HOME = "/crm/pistes"
VERSION = "20261207-secretariat"
_ACCOUNT_LOCK = threading.RLock()
EDIT_FIELDS = {
    "prenom", "nom", "telephone", "mail", "formation", "lieu", "dates_formation",
    "cpf", "cpf_montant", "cpf_palier", "identite_creation", "identite_ok",
    "financement_ft", "inscrit_ft", "financement_perso_possible", "reste_a_charge_perso",
    "carte_pro", "titre_sejour", "titre_sejour_cnaps", "antecedents", "garde_vue",
    "compte_cnaps", "integration_dracar", "desp_type", "commentaires",
    "qualification_flag", "prochaine_action_manuelle", "statut",
    "relance_date", "relance_motif", "disqualification_reason",
    "disqualification_detail",
}
READ_FIELDS = EDIT_FIELDS | {"id", "created_at", "updated_at", "commercial", "prix_vente",
                            "statut_demande_financement_ft", "montant_accorde_ft"}
YES_NO_FIELDS = {
    "cpf", "identite_creation", "identite_ok", "financement_ft", "inscrit_ft",
    "financement_perso_possible", "reste_a_charge_perso", "carte_pro", "titre_sejour", "antecedents",
    "garde_vue", "compte_cnaps", "integration_dracar",
}


def account_path(data_file, *, desk_only=False):
    filename = "crm_desk_users.json" if desk_only else "crm_external_users.json"
    return Path(data_file).parent / filename


def _read_account_file(path):
    try:
        records = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(records, dict):
        raise ValueError("Invalid external account store")
    return records


def read_accounts(data_file):
    accounts = _read_account_file(account_path(data_file))
    # Older releases grant META access to every account in the original file.
    desk_accounts = _read_account_file(account_path(data_file, desk_only=True))
    accounts.update({email: {**record, "desk_only": True} for email, record in desk_accounts.items()})
    return accounts


def home_for(user):
    return "/secretariat" if user.get("desk_only") else HOME


def find_user(email, data_file):
    record = read_accounts(data_file).get(email)
    if not record or not record.get("enabled"):
        return None
    return {**record, "email": email, "role": ROLE,
            "first_name": record["name"].split(maxsplit=1)[0]}


def password_matches(user, password):
    return bool(user and user.get("password_hash") and
                check_password_hash(user["password_hash"], password))


def csrf_token():
    if not session.get("external_access_csrf"):
        session["external_access_csrf"] = secrets.token_urlsafe(32)
    return session["external_access_csrf"]


def _require_csrf():
    expected = session.get("external_access_csrf", "")
    provided = request.headers.get("X-CSRF-Token", "")
    if not expected or not hmac.compare_digest(expected, provided):
        abort(403)


def _save_account(data_file, email, update):
    """Atomic writes and a shared file lock also work across Gunicorn workers."""
    path = account_path(data_file)
    path.parent.mkdir(parents=True, exist_ok=True)
    with _ACCOUNT_LOCK, open(str(path) + ".lock", "a", encoding="utf-8") as lock:
        os.chmod(lock.name, 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX)
        previous = read_accounts(data_file).get(email)
        record = update(previous)
        if record is previous:
            return record
        path = account_path(data_file, desk_only=record.get("desk_only") is True)
        records = _read_account_file(path)
        records[email] = record
        fd, temporary = tempfile.mkstemp(prefix=".crm-external-", dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(records, stream, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
        return record


def public_account(email, record):
    return {"email": email, "name": record["name"],
            "enabled": bool(record.get("enabled")), "desk_access": record.get("desk_access") is True,
            "desk_only": record.get("desk_only") is True, "role": ROLE}


def _valid_login_email(email):
    return len(email) <= 254 and re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email)


def provision_initial_desk_account(legacy):
    """Create the configured desk login once. Admin resets and revocations take precedence."""
    setting = os.environ.get("CRM_INITIAL_DESK_ACCOUNT")
    if not setting:
        return
    try:
        config = json.loads(setting)
        email = config["email"].strip().lower()
        name = config["name"].strip()
        password_hash = config["password_hash"]
        if (not _valid_login_email(email) or email in legacy.USERS or not 1 <= len(name) <= 120
                or not re.fullmatch(r"scrypt:32768:8:1\$[A-Za-z0-9]{16}\$[a-f0-9]{128}", password_hash)):
            raise ValueError
    except (ValueError, KeyError, TypeError, AttributeError):
        legacy.app.logger.error("Configuration du compte initial de secrétariat invalide.")
        return

    def create(previous):
        if previous is not None:
            return previous
        return {"name": name, "password_hash": password_hash, "enabled": True,
                "desk_access": True, "desk_only": True, "session_version": secrets.token_urlsafe(24),
                "updated_by": "configuration", "updated_at": legacy._crm_now()}

    _save_account(legacy.DATA_FILE, email, create)


def is_new_meta(contact):
    """Match the existing Pistes > Nouveaux META bucket, including its aliases."""
    if contact.get("archived_at") or contact.get("statut") in {"Converti", "Disqualifié"}:
        return False
    if "Nouveaux" not in (contact.get("statut"), contact.get("statut_secondaire")):
        return False
    origin = str(contact.get("origine") or contact.get("source") or "").strip()
    return bool(re.search(r"(^|\s)(meta|facebook|instagram)(\s|$)", origin, re.I)
                if origin else contact.get("meta_source"))


def contact_payload(contact, *, detail=True):
    result = {key: contact.get(key, "") for key in READ_FIELDS}
    result["origine"] = "META"
    if detail:
        source = contact.get("meta_source")
        if isinstance(source, dict) and isinstance(source.get("field_answers"), dict):
            result["meta_source"] = {
                "formation": source.get("formation", ""),
                "field_answers": {key: value for key, value in source["field_answers"].items()
                                  if key in {"lieu", "desp_type", "financement_ft", "financement_perso_possible"}},
            }
        result["meta_answers"] = [
            {key: item.get(key, "") for key in ("question", "answer")}
            for item in contact.get("meta_answers", []) if isinstance(item, dict)
        ]
        result["activities"] = [
            {key: item.get(key, "") for key in ("date", "kind", "title", "detail", "author")}
            for item in contact.get("activities", [])
            if isinstance(item, dict) and item.get("kind") in {
                "appel", "suivi", "statut", "qualification", "relance",
            }
        ][:30]
    return result


def native_contact_payload(legacy, data, contact):
    """Use the real sheet's calculated values, keeping an explicit projection."""
    native = legacy._crm_contact_response(contact, data)
    result = contact_payload(native)
    result["integration_score"] = native["integration_score"]
    appointment_fields = {"id", "contact_id", "name", "start_time", "end_time", "status",
                          "response_status", "response_status_updated_at", "host_name"}
    result["appointments"] = [
        {key: item.get(key, "") for key in appointment_fields}
        for item in data.get("crm_calendly_appointments", [])
        if isinstance(item, dict) and str(item.get("contact_id")) == str(contact["id"])
    ]
    return result


def treatment_statuses(legacy, data):
    # Appointment stages are set by a confirmed Calendly booking, not manually.
    permitted = {"Nouveaux", "En cours", "A relancer", "Blocage", "Disqualifié",
                 "RDV programmé sans rendez-vous"}
    return [value for value in legacy._crm_statuses(data) if value in permitted]


def install(legacy):
    app = legacy.app
    provision_initial_desk_account(legacy)

    @app.before_request
    def restrict_external_account():
        email = session.get("user_email")
        # Internal accounts keep their existing routes. Unknown/stale identities
        # must never fall through to the legacy session-only decorators.
        if not email or email in legacy.USERS:
            return None
        user = legacy.current_user()
        if not user:
            next_path = HOME if session.get("user_role") == ROLE else request.path
            session.clear()
            if request.path.startswith("/api/"):
                return jsonify({"error": "Votre accès a expiré. Reconnectez-vous."}), 401
            return redirect(legacy.url_for("login", next=next_path))
        if request.endpoint in {"login", "logout"}:
            return None
        # The call desk has its own identity checks and scoped agenda actions.
        if user.get("desk_access") is True and request.endpoint in {
            "secretariat", "secretariat_autres_demandes", "secretariat_transmettre_message",
            "secretariat_desk_session", "secretariat_agenda", "secretariat_calendly_prefill_schema", "secretariat_booking_slots",
        } and request.method in {"GET", "HEAD"}:
            return None
        if user.get("desk_access") is True and request.method == "POST" and request.endpoint in {
            "api_secretariat_crm_contact", "secretariat_coordonnees", "secretariat_book_slot", "secretariat_booking_answers",
            "secretariat_suivi_cnaps", "api_secretariat_demandes",
            "secretariat_waiting_call", "secretariat_message_supplement", "secretariat_missing_information",
            "secretariat_retry_channel", "api_secretariat_ai_question", "api_secretariat_calendly_appointment",
        }:
            _require_csrf()
            if request.endpoint == "api_secretariat_demandes" and not legacy._secretariat_call_key(request.get_json(silent=True) or {}):
                return jsonify(error="Identifiant d’appel requis."), 400
            return None
        if request.endpoint == "static" and request.method in {"GET", "HEAD"}:
            asset = (request.view_args or {}).get("filename")
            if asset in {"logo.png", "favicon_32x32.png", "variante_couleur.png", "secretariat-team.svg",
                         "secretariat.css", "secretariat_message.css", "secretariat_message.js"}:
                return None
            crm_assets = {"iaconnectcrm.png", "crm_external.css", "crm_external.js", "favicon-crm.svg",
                          "crm.css", "crm_workspace.css", "crm_dashboard_origins.css", "crm_title.js",
                          "crm_sidebar_state.js", "crm_appointment_state.js", "crm_workspace.js", "crm.js",
                          "crm_external_contact.js", "crm_external_contact.css"}
            if not user.get("desk_only") and asset in crm_assets:
                return None
        if user.get("desk_only"):
            message = "Ce compte est limité au secrétariat."
            if request.path.startswith("/api/"):
                return jsonify(error=message), 403
            return message, 403
        if request.endpoint in {"crm", "crm_uppercase"} and request.method in {"GET", "HEAD"}:
            section = (request.view_args or {}).get("section")
            if request.path != HOME or section != "pistes":
                return redirect(HOME)
            if request.args.get("fiche"):
                data = legacy._crm_prepared_read_model()
                return render_template(
                    "crm.html", user=user, section="pistes", page_title="Nouveaux META",
                    statuses=treatment_statuses(legacy, data), crm_team=[],
                    asset_version=f"{VERSION}-{legacy.CRM_ASSET_VERSION}", external_meta=True, external_csrf=csrf_token(),
                    external_edit_fields=sorted(EDIT_FIELDS),
                )
            return render_template("crm_external.html", user=user, version=VERSION,
                                   csrf=csrf_token())
        if request.endpoint in {"external_meta_list", "external_meta_contact",
                                "external_meta_calendly"}:
            return None
        if request.path.startswith("/api/"):
            return jsonify({"error": "Accès limité à Pistes > Nouveaux META."}), 403
        return "Accès limité à Pistes > Nouveaux META.", 403

    @app.after_request
    def private_external_responses(response):
        if (session.get("user_role") == ROLE or
                request.path.startswith("/api/crm/external-") or
                request.path == "/crm/acces-secretariat"):
            response.headers["Cache-Control"] = "private, no-store"
            response.headers["X-Content-Type-Options"] = "nosniff"
            response.headers["X-Frame-Options"] = "DENY"
            response.vary.add("Cookie")
        return response

    def require_role(role):
        user = legacy.current_user()
        if not user:
            abort(401)
        if user.get("role") != role:
            abort(403)
        return user

    def scoped_contact(contact_id):
        data = legacy._crm_prepared_read_model()
        contact = legacy._crm_contact(data, contact_id)
        if not contact or not is_new_meta(contact):
            abort(make_response(jsonify({
                "error": "Cette piste n’est plus disponible dans Nouveaux META."
            }), 404))
        return data, contact

    @app.route("/api/crm/external-meta/<contact_id>/calendly/<operation>", methods=["GET", "POST"])
    def external_meta_calendly(contact_id, operation):
        require_role(ROLE)
        if (operation not in {"event-types", "availability", "appointments"}
                or request.method != ("POST" if operation == "appointments" else "GET")):
            abort(404)
        if request.method == "POST":
            _require_csrf()
        data, contact = scoped_contact(contact_id)
        payload = request.get_json(silent=True) if request.method == "POST" else None
        if request.method == "POST" and (
            not isinstance(payload, dict)
            or set(payload) - {"event_type", "start_time", "timezone", "location", "answers"}
            or any(not isinstance(payload.get(key, ""), str) or len(payload.get(key, "")) > 1000
                   for key in ("event_type", "start_time", "timezone"))
            or (payload.get("location") is not None and not isinstance(payload["location"], dict))
            or not isinstance(payload.get("answers", {}), dict)
        ):
            return jsonify({"error": "Paramètres de réservation invalides."}), 400
        try:
            # The URL contact determines the formation and eligible event types.
            # Never trust a formation or an invitee identity supplied by the client.
            available_types = legacy._calendly_event_types_for_context(data)
            _, contact = scoped_contact(contact_id)
            event_types = [item for item in available_types
                           if item.get("active") and legacy._calendly_event_type_matches_formation(
                               item, contact.get("formation"))]
            if operation == "event-types":
                scoped_contact(contact_id)
                fields = {"uri", "name", "duration", "active", "kind", "booking_method",
                          "is_paid", "scheduling_url"}
                question_fields = {"name", "position", "type", "enabled", "required", "answer_choices"}
                return jsonify([
                    {**{key: item.get(key) for key in fields},
                     "locations": [{key: location.get(key, "") for key in ("kind", "location")}
                                   for location in item.get("locations", []) if isinstance(location, dict)],
                     "profile": {"name": (item.get("profile") or {}).get("name", "")},
                     "custom_questions": [
                         {key: question.get(key) for key in question_fields}
                         for question in item.get("custom_questions", []) if isinstance(question, dict)
                     ]}
                    for item in event_types
                ])
            event_uri = (payload if payload is not None else request.args).get("event_type", "")
            if not any(item.get("uri") == event_uri for item in event_types):
                return jsonify({"error": "Ce type de rendez-vous n’est pas disponible pour cette piste."}), 403
            if operation == "availability":
                scoped_contact(contact_id)
                response = make_response(legacy.crm_calendly_availability())
                if response.status_code >= 400:
                    return response
                return jsonify([{"start_time": slot.get("start_time")}
                                for slot in response.get_json() if isinstance(slot, dict)])

            # An OS lock serializes two tabs/workers booking the same prospect.
            # Other contacts and ordinary CRM edits remain available.
            digest = hashlib.sha256(contact_id.encode("utf-8")).hexdigest()
            lock_path = Path(legacy.DATA_FILE).parent / f"crm_external_booking_{digest}.lock"
            with open(lock_path, "a", encoding="utf-8") as lock:
                os.chmod(lock_path, 0o600)
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    return jsonify({"error": "Une réservation est déjà en cours pour cette piste."}), 409
                scoped_contact(contact_id)
                response = make_response(legacy.crm_contact_calendly_appointments(
                    contact_id, _scope_guard=lambda: scoped_contact(contact_id)[1]))
            if response.status_code >= 400:
                return response
            result = response.get_json()
            saved = result.get("contact") or {}
            in_scope = is_new_meta(saved)
            safe = native_contact_payload(legacy, legacy.load_data(), saved) if in_scope else None
            appointment = result.get("appointment") or {}
            fields = {"id", "contact_id", "name", "start_time", "end_time", "status", "host_name"}
            return jsonify({"in_scope": in_scope, "contact": safe,
                            "appointment": {key: appointment.get(key, "") for key in fields}}), 201
        except (legacy.CalendlyAPIError, RuntimeError):
            return jsonify({"error": "Calendly est momentanément indisponible. Réessayez dans quelques instants."}), 503

    @app.get("/crm/acces-secretariat")
    @legacy.login_required
    def external_accounts_page():
        user = require_role("admin")
        return render_template("crm_external_accounts.html", user=user,
                               csrf=csrf_token(), version=VERSION)

    @app.route("/api/crm/external-accounts", methods=["GET", "POST", "PATCH"])
    def external_accounts_api():
        user = require_role("admin")
        if request.method == "GET":
            return jsonify([public_account(email, record) for email, record in
                            sorted(read_accounts(legacy.DATA_FILE).items())])
        _require_csrf()
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or set(payload) - {"email", "name", "password", "enabled", "desk_access", "desk_only"}:
            return jsonify({"error": "Paramètres de compte invalides."}), 400
        email = str(payload.get("email") or "").strip().lower()
        if not _valid_login_email(email):
            return jsonify({"error": "Renseignez une adresse e-mail valide."}), 400
        if email in legacy.USERS:
            return jsonify({"error": "Cette adresse appartient déjà à un compte interne."}), 409
        password = payload.get("password", "")
        if not isinstance(password, str) or (password and not 12 <= len(password) <= 256):
            return jsonify({"error": "Le mot de passe doit contenir entre 12 et 256 caractères."}), 400
        if "desk_access" in payload and not isinstance(payload["desk_access"], bool):
            return jsonify(error="Autorisation de prise d’appel invalide."), 400
        if "desk_only" in payload and (request.method != "POST" or not isinstance(payload["desk_only"], bool)):
            return jsonify(error="Le profil se choisit à la création du compte."), 400
        if "enabled" in payload and not isinstance(payload["enabled"], bool):
            return jsonify({"error": "Le statut du compte est invalide."}), 400
        name = str(payload.get("name") or "").strip()
        if "name" in payload and not 1 <= len(name) <= 120:
            return jsonify({"error": "Renseignez un nom (120 caractères maximum)."}), 400

        def update(previous):
            creating = request.method == "POST"
            if creating and previous:
                abort(409, description="Un accès existe déjà pour cette adresse.")
            if not creating and not previous:
                abort(404)
            if creating and (not name or not password):
                abort(400, description="Le nom et un mot de passe d’au moins 12 caractères sont requis.")
            record = dict(previous or {})
            if record.get("desk_only") and payload.get("desk_access") is False:
                abort(make_response(jsonify(error="Désactivez ce compte pour retirer l’accès au secrétariat."), 400))
            if name:
                record["name"] = name
            record["desk_access"] = payload.get("desk_access", record.get("desk_access", False))
            if creating and payload.get("desk_only"):
                record.update(desk_only=True, desk_access=True)
            record["enabled"] = payload.get("enabled", record.get("enabled", True))
            if password:
                record["password_hash"] = generate_password_hash(password)
            # Every admin edit invalidates existing sessions, including re-enabling.
            record["session_version"] = secrets.token_urlsafe(24)
            record["updated_at"] = legacy._crm_now()
            record["updated_by"] = user["email"]
            return record

        record = _save_account(legacy.DATA_FILE, email, update)
        return jsonify(public_account(email, record)), 201 if request.method == "POST" else 200

    @app.get("/api/crm/external-meta")
    def external_meta_list():
        require_role(ROLE)
        data = legacy._crm_prepared_read_model()
        contacts = [contact_payload(contact, detail=False)
                    for contact in data.get("crm_contacts", []) if is_new_meta(contact)]
        contacts.sort(key=lambda contact: str(contact.get("created_at") or ""), reverse=True)
        return jsonify({"contacts": contacts, "statuses": treatment_statuses(legacy, data),
                        "formation_sessions": legacy._crm_contact_sessions(data)})

    @app.route("/api/crm/external-meta/<contact_id>", methods=["GET", "PATCH"])
    def external_meta_contact(contact_id):
        require_role(ROLE)
        if request.method == "GET":
            data = legacy._crm_prepared_read_model()
            contact = legacy._crm_contact(data, contact_id)
            if not contact or not is_new_meta(contact):
                return jsonify({"error": "Cette piste n’est plus disponible dans Nouveaux META."}), 404
            return jsonify(native_contact_payload(legacy, data, contact))
        _require_csrf()
        payload = request.get_json(silent=True)
        if (not isinstance(payload, dict) or not payload
                or set(payload) - EDIT_FIELDS - {"call_note"}
                or any(not isinstance(value, str) or len(value) > 5000 for value in payload.values())):
            return jsonify({"error": "Champs non autorisés ou invalides."}), 400
        for key in YES_NO_FIELDS.intersection(payload):
            if payload[key] not in {"", "OUI", "NON"}:
                return jsonify({"error": "Les réponses doivent être OUI ou NON."}), 400
        with legacy._CRM_RECONCILIATION_LOCK:
            data = legacy.load_data()
            contact = legacy._crm_contact(data, contact_id)
            if contact:
                # Use the same legacy repairs as the read model, restricted to
                # this record. In particular, older META leads may have an
                # empty status or answers awaiting the standard backfill.
                legacy._crm_prepare_contacts({**data, "crm_contacts": [contact]})
            # Recheck inside the write lock: a colleague may have processed it
            # since the external operator opened the sheet.
            if not contact or not is_new_meta(contact):
                return jsonify({"error": "Cette piste n’est plus disponible dans Nouveaux META."}), 404
            status = payload.get("statut", contact.get("statut"))
            if "statut" in payload and status not in treatment_statuses(legacy, data):
                return jsonify({"error": "Étape non autorisée."}), 400
            if status == "Disqualifié" and not payload.get("disqualification_reason", "").strip():
                return jsonify({"error": "Le motif de disqualification est obligatoire."}), 400
            if status == "A relancer" and not payload.get("relance_date", contact.get("relance_date")):
                return jsonify({"error": "Choisissez une date de relance."}), 400
            note = payload.pop("call_note", "").strip()
            if note:
                legacy._crm_activity(contact, "appel", "Appel consigné", note)
            response = make_response(legacy._crm_patch_contact_locked(data, contact, contact_id))
            if response.status_code >= 400:
                return response
            in_scope = is_new_meta(contact)
            return jsonify({"in_scope": in_scope,
                            "contact": native_contact_payload(legacy, data, contact) if in_scope else None})
