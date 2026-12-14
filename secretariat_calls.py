"""Small projections used by the call desk and the CRM callback queue."""

import datetime
import re
import unicodedata

import pytz
from crm_team_contacts import team_member_name
from secretariat_catalogue import SECURITY_AUTHORITY, authority_wording
from candidate_scoring import normalize_cnaps_tracking_status
from crm_cnaps_tracking import _cnaps_activity_code


PARIS = pytz.timezone("Europe/Paris")
FINANCING_FIELDS = {
    "cpf_consulte": "consultation du compte CPF",
    "cpf_montant": "solde CPF",
    "inscrit_ft": "inscription à France Travail",
    "france_travail": "financement France Travail",
    "ft_refus_ok": "financement personnel si France Travail refuse",
    "financement_perso": "financement personnel du reste à charge",
    "identite_numerique": "Identité Numérique La Poste",
}

CNAPS_LABELS = {
    "registered": "Enregistré", "transmitted": f"Transmis au {SECURITY_AUTHORITY}", "in_review": "En instruction",
    "accepted": "Accepté", "refused": "Refusé", "no_result": "Aucun dossier retrouvé",
}

CNAPS_REQUEST_WORDING = {
    "registered": f"Le centre a enregistré votre demande. Son envoi au {SECURITY_AUTHORITY} reste à confirmer.",
    "transmitted": f"Votre demande a été envoyée au {SECURITY_AUTHORITY}. Nous attendons sa décision.",
    "in_review": f"Le {SECURITY_AUTHORITY} étudie votre demande. Nous attendons sa décision.",
    "accepted": f"Le suivi indique que le {SECURITY_AUTHORITY} a accepté votre demande.",
    "refused": f"Le suivi indique un refus du {SECURITY_AUTHORITY}. Je peux demander à un conseiller de faire le point avec vous.",
    "no_result": "Je ne retrouve pas de demande à votre nom dans notre suivi. Je peux demander à l’école de vérifier.",
}

CNAPS_DOCUMENTS = {
    "ap sh": "Autorisation d’entrer en formation de surveillance et de gardiennage",
    "cp sh": "Carte professionnelle pour travailler dans la surveillance et le gardiennage",
    "ap a3p": "Autorisation d’entrer en formation de protection rapprochée",
    "cp a3p": "Carte professionnelle pour travailler dans la protection rapprochée",
}

DESK_COURSES = {
    "APS": ("Agent de prévention et de sécurité (APS)", "Surveiller des sites, contrôler les accès et prévenir les incidents."),
    "A3P": ("Agent de protection physique des personnes (A3P)", "Assurer la protection rapprochée d’une personne, comme garde du corps."),
    "SSIAP": ("Agent de sécurité incendie (SSIAP 1)", "Prévenir les incendies, donner l’alerte et aider à évacuer un bâtiment."),
    "SSIAP3": ("Chef de service de sécurité incendie (SSIAP 3)", "Diriger le service incendie, conseiller l’établissement et gérer son budget."),
    "DESP_INIT": ("Dirigeant d’entreprise de sécurité privée (DESP)", "Se former à la création et à la gestion d’une entreprise de sécurité."),
    "DESP_VAE": ("Dirigeant d’entreprise de sécurité privée par validation des acquis de l’expérience (DESP par VAE)", "Faire reconnaître son expérience de direction pour obtenir le titre."),
    "VTC": ("Voiture de transport avec chauffeur (VTC)", "Se préparer à l’examen pour transporter des clients sur réservation."),
}

# CRM stages describe the school's follow-up. Only a booked time establishes an appointment.
DESK_STAGES = {
    "nouveaux": ("Nouvelle demande", "Nous avons bien reçu votre demande de formation. Que souhaitez-vous savoir ?"),
    "blocage": ("Un point bloque le dossier", "Votre dossier est en attente d’une vérification. Je peux demander à votre conseiller de faire le point avec vous."),
    "en cours": ("Demande en cours de suivi", "Votre conseiller suit votre demande. Que souhaitez-vous savoir sur la suite ?"),
    "a relancer": ("Reprise de contact prévue", "Votre conseiller doit reprendre contact avec vous. Souhaitez-vous lui laisser une précision ?"),
    "rdv programme": ("Rendez-vous à vérifier", "Je ne vois pas de créneau confirmé pour votre appel. Voulez-vous que nous vérifiions la date ensemble ?"),
    "rdv programme sans rendez vous": ("Créneau à confirmer", "Je ne vois pas encore de date confirmée. Souhaitez-vous que nous regardions les créneaux ensemble ?"),
    "converti": ("Suivi de l’inscription", "Le service des inscriptions suit maintenant votre dossier. Que souhaitez-vous vérifier concernant votre inscription ?"),
    "disqualifie": ("Demande clôturée", "Votre demande a été clôturée. Si vous souhaitez reprendre votre projet, je peux en informer votre conseiller."),
}

DESK_SECONDARY_STAGES = {
    "prochain rdv inscription": "Prochain échange consacré à l’inscription",
    "financement ft en cours": "France Travail étudie la demande de financement",
    "financement ft refuse": "France Travail a refusé la demande de financement",
    "def mob": "Accompagnement à la reconversion par Défense Mobilité",
    "poei": "Formation avant une embauche, avec France Travail (préparation opérationnelle à l’emploi individuelle)",
    "c2p en cours": "Demande en cours au titre du compte professionnel de prévention",
    "transition pro": "Projet de reconversion avec Transitions Pro",
    "marche ft": "Formation relevant d’un marché de France Travail",
    "session ft": "Session de formation organisée dans le cadre de France Travail",
}


def folded(value):
    text = unicodedata.normalize("NFKD", str(value or "").casefold())
    return " ".join(re.findall(r"[^\W_]+", "".join(c for c in text if not unicodedata.combining(c))))


def is_callback_request(entry):
    return isinstance(entry, dict) and (
        entry.get("type") == "autre"
        or (entry.get("type") == "formation" and entry.get("callback_requested") is True)
    )


_CALLBACK_IN_NOTE = re.compile(
    r"^(?:a (?:rappeler|recontacter)|rappel (?:souhaite|demande)"
    r"|merci de (?:(?:me|le|la|nous) )?(?:rappeler|recontacter)|(?:le|la) (?:rappeler|recontacter))\b"
    r"|\b(?:demande|souhaite|voudrait|veut) (?:si possible )?(?:"
    r"(?:a |d )?etre (?:rappele|recontacte|joint)(?:e)?"
    r"|(?:qu on|que l on) (?:le|la) (?:rappelle|recontacte|joigne)"
    r"|un rappel(?! (?:de|du|des|par (?:mail|sms))\b)"
    r"|de (?:le |la )?(?:joindre|rappeler|recontacter)(?= rapidement\b| au plus vite\b|$))\b"
)

_CALLBACK_DECLINED = re.compile(
    r"\b(?:ne (?:pas|plus)|inutile de|pas besoin de) (?:(?:me|le|la|nous) )?(?:rappeler|recontacter|joindre)\b"
    r"|\b(?:aucun|pas de|plus de|(?:pas|plus|jamais) (?:demande|souhaite|voulu) (?:de|un)) rappel\b"
    r"|\b(?:pas|plus) (?:a |d )?etre (?:rappele|recontacte|joint)e?\b"
    r"|\b(?:rappel|demande(?: de rappel)?) (?:(?:est|a ete) )?(?:annulee?|retiree?)\b"
)


def prospect_wants_callback(choice, notes):
    if choice in ("oui", "non"):
        return choice == "oui"
    requested = False
    for clause in re.split(r"[.,;!?\n]", notes):
        words = folded(clause)
        if _CALLBACK_DECLINED.search(words):
            requested = False
        elif _CALLBACK_IN_NOTE.search(words):
            requested = True
    return requested


def name_key(value):
    return folded(value).replace(" ", "").replace("œ", "oe").replace("æ", "ae")


def desk_course_code(code, catalogue):
    if code in catalogue:
        return code
    key = folded(code)
    if key == "apr":
        return "A3P"
    return next((k for k, config in catalogue.items()
                 if key in {folded(k), folded(config["short"]), folded(config["label"])}), code)


def desk_course(code, catalogue, original):
    config = catalogue.get(code)
    if not config:
        name = original if original and not str(original).isupper() else "Formation à préciser avec l’école"
        return name, ""
    if code in DESK_COURSES:
        return DESK_COURSES[code]
    if code.startswith("BTS_"):
        subject = config["label"].removeprefix("BTS ").split(" (")[0]
        return f"Brevet de technicien supérieur – {subject} ({config['short']})", config["purpose"]
    return config["label"], config["purpose"]


def desk_appointment(start, meeting, host, now, full_date):
    relative = {0: "aujourd’hui", 1: "demain"}.get((start.date() - now.date()).days)
    when = f"{relative or full_date} à {start.hour} h" + (f" {start.minute:02d}" if start.minute else "")
    name = host["name"] if host else str(meeting.get("host_name") or "").strip()
    spoken_name = host["first_name"] if host else name
    with_host = f" avec {spoken_name}" if spoken_name else ""
    return {
        "start_time": start.isoformat(), "in_slot": start <= now, "when": when[0].upper() + when[1:],
        "full_date": full_date if relative else "", "host_name": name,
        "avatar": folded(host["first_name"]) if host else "",
        "wording": f"Vous avez déjà un rendez-vous téléphonique{with_host} {when}.",
    }


def desk_stage(contact, appointment):
    status = folded(contact.get("statut"))
    if contact.get("archived_at"):
        label, wording = "Dossier archivé", "Je retrouve votre ancien dossier. Souhaitez-vous reprendre votre projet de formation ?"
    else:
        label, wording = DESK_STAGES.get(status, ("Situation à préciser", "Je vais demander à votre conseiller de vérifier où en est votre demande."))
    if appointment:
        if not contact.get("archived_at") and status in {"rdv programme", "rdv programme sans rendez vous"}:
            label = "Rendez-vous prévu"
        wording = appointment.get("wording") or f"Vous avez déjà un rendez-vous téléphonique le {date_label(appointment['start_time'])}."
    return label, wording


def is_phone_appointment(appointment):
    location = appointment.get("location") or {}
    kind = folded(location.get("kind") or location.get("type")) if isinstance(location, dict) else folded(location)
    phone = r"\b(?:phone|call|appel|rappel|telephone\w*|telephoni\w*|tel)\b"
    if re.search(phone, kind):
        return True
    if kind in {"zoom", "google conference", "google meet", "microsoft teams conference", "physical", "in person"}:
        return False
    if isinstance(location, dict) and re.search(phone, folded(location.get("location") or location.get("additional_info"))):
        return True
    return bool(re.search(phone, folded(appointment.get("name"))))


def day_appointments(appointments, day, now, *, resolve_host=None, waiting_action=None):
    """Keep only the reception fields of the same active slots used by /crm/calendrier."""
    rows = []
    current = now.timestamp()
    for meeting in appointments:
        slot = meeting.get("calendar_slot")
        if not slot or slot["day"] != day:
            continue
        response = str(meeting.get("response_status") or "").lower()
        result = {"answered": "repondu", "no_answer": "sans_reponse"}.get(
            response, "a_venir" if slot["start"] > current else "sans_resultat")
        host = resolve_host(meeting) if resolve_host else None
        row = {
            "time": slot["time"], "person": slot["person"],
            "host": host["name"] if host else meeting.get("host_name") or "",
            "subject": meeting.get("name") or "Rendez-vous Calendly",
            "state": result,
        }
        if host and folded(host["first_name"]) in {"aurelie", "cassandre", "clement"}:
            row["host_avatar"] = folded(host["first_name"])
        action = waiting_action(meeting) if waiting_action else None
        if action:
            row["waiting"] = action
        rows.append((slot["start"], row))
    return [row for _, row in sorted(rows, key=lambda pair: pair[0])]


def _expiry_day(value):
    try:
        stamp = datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return (stamp.astimezone(PARIS) if stamp.tzinfo else stamp).date()
    except ValueError:
        try:
            return datetime.datetime.strptime(str(value), "%d/%m/%Y").date()
        except ValueError:
            return None


def _desk_document(item, today):
    title = next((item[key] for key in ("code", "type", "label", "title", "titre", "name") if item.get(key)), None)
    if not title:
        return None
    state = item.get("state") or item.get("status") or item.get("etat") or ""
    # Some older entries include the state in the title itself, e.g. "AP SH ACTIF".
    embedded = re.fullmatch(r"(ap sh|ap a3p|cp sh|cp a3p) (actif|active|inactif|inactive|expire|expiree)", folded(title))
    code = embedded[1] if embedded else folded(_cnaps_activity_code(title))
    state = state or (embedded[2] if embedded else "")
    state_key = folded(state)
    expiry = next((item[k] for k in ("expires_at", "date_fin_validite", "date_expiration", "valid_until", "expiration_date") if item.get(k)), "")
    end = _expiry_day(expiry) if expiry else None
    until = end.strftime("%d/%m/%Y") if end else ""
    name = CNAPS_DOCUMENTS.get(code)
    if not name:
        wording = "L’école doit préciser le type de document et ce qu’il permet."
    elif state_key in {"actif", "active", "valide", "valid"} and end and end < today:
        wording = f"La date de validité indiquée est dépassée depuis le {until}."
    elif state_key in {"actif", "active", "valide", "valid"} and (end or not expiry):
        wording = "Document indiqué comme valide lors du dernier contrôle."
        wording += f" Fin de validité le {until}." if until else " Date de fin à confirmer."
    elif state_key in {"expire", "expiree", "expired", "perime", "perimee"}:
        wording = f"Document expiré le {until}." if end and end <= today else "Document indiqué comme expiré."
    elif state_key in {"inactif", "inactive", "suspendu", "suspendue", "retire", "retiree", "annule", "annulee", "revoque", "revoquee"}:
        wording = "Ce document n’est plus indiqué comme actif. Un conseiller peut vérifier la suite avec vous."
    else:
        wording = "La validité de ce document reste à vérifier avec l’école."
    reference = " · ".join(str(v) for v in (title, state, "Échéance " + (until or str(expiry)) if expiry else "") if v)
    return {"name": name or "Document à identifier", "wording": wording, "reference": reference}


def _desk_documents(remote, card, today):
    cnaps = remote.get("cnaps") or {}
    sources = [s for s in (remote.get("card_pro"), cnaps)
               if isinstance(s, dict) and ("titles" in s or s.get("cnaps_unavailable") or s.get("nub_missing") or s.get("error"))]
    if not sources and card:
        sources = [card]
    documents = {}
    problems = []
    consulted = False
    checked = ""
    for source in sources:
        if source.get("nub_missing"):
            problems.append(f"Le numéro de dossier auprès du {SECURITY_AUTHORITY} manque. L’école doit le vérifier pour consulter les documents.")
            continue
        if source.get("cnaps_unavailable") or source.get("error") or source.get("check_status") in {"error", "failed", "unavailable"}:
            problems.append("La vérification des documents est indisponible. Réessayez ou transmettez la question à un conseiller.")
            continue
        if not isinstance(source.get("titles"), list):
            continue
        checked = date_label(source.get("checked_at") or source.get("last_checked_at")) or checked
        consulted = True
        for item in source["titles"]:
            doc = _desk_document(item, today) if isinstance(item, dict) else None
            if doc:
                documents[doc["reference"]] = doc
    note = " ".join(dict.fromkeys(problems))
    if not documents and not note:
        note = "Aucun document retrouvé lors de cette consultation." if consulted else "Aucune vérification de document n’est renseignée."
    return list(documents.values()), note, checked


def cnaps_overview(contact, course, snapshot=None, remote=None):
    if not isinstance(snapshot, dict):
        snapshot = {"raw_status": snapshot} if snapshot else {}
    card = contact.get("cnaps_card_validity") or {}
    card = card if isinstance(card, dict) else {}
    relevant = (course in {"APS", "A3P", "PARCOURS_SECURITE_ALTERNANCE"} or bool(snapshot or card)
                or contact.get("carte_pro") == "OUI" or contact.get("compte_cnaps") == "OUI")
    if not relevant:
        return None
    remote = remote or {}
    cnaps = remote.get("cnaps") or {}
    status = normalize_cnaps_tracking_status(snapshot)
    label = CNAPS_LABELS.get(status) or authority_wording(str(snapshot.get("raw_status") or "").strip())
    last_check = (cnaps.get("last_checked_at") or cnaps.get("checked_at") or cnaps.get("date_derniere_verification")
                  or snapshot.get("last_checked_at") or snapshot.get("synced_at"))
    wording = CNAPS_REQUEST_WORDING.get(status, "L’avancement de votre demande reste à confirmer avec l’école.")
    match_count = str(remote.get("match_count") or "")
    if match_count.isdecimal() and int(match_count) > 1:
        label = "Plusieurs dossiers possibles"
        wording = "Plusieurs dossiers portent ce nom. Un conseiller doit vérifier lequel vous concerne."
        documents, document_note, card_checked = [], "", ""
    else:
        documents, document_note, card_checked = _desk_documents(remote, card, datetime.datetime.now(PARIS).date())
    return {
        "status": label or "Suivi non renseigné", "checked": date_label(last_check),
        "account": {"OUI": "Créé", "NON": "Non créé"}.get(str(contact.get("compte_cnaps") or "").upper(), ""),
        "card": {"OUI": "Oui", "NON": "Non"}.get(str(contact.get("carte_pro") or "").upper(), ""),
        "request_wording": wording, "documents": documents, "document_note": document_note,
        "titles": [doc["reference"] for doc in documents], "card_checked": card_checked,
        "can_check": course in {"APS", "A3P", "PARCOURS_SECURITE_ALTERNANCE"},
    }


def collect_pending_financing(entry, payload):
    pending = []
    if entry.get("cpf_consulte") == "A_CONFIRMER":
        entry["cpf_montant"] = ""
    if entry.get("france_travail") == "A_CONFIRMER":
        entry["ft_refus_ok"] = ""
    for key, label in FINANCING_FIELDS.items():
        if key == "cpf_montant":
            unknown = entry["cpf_consulte"] == "OUI" and payload.get("cpf_montant_statut") == "a_confirmer"
        else:
            unknown = entry.get(key) == "A_CONFIRMER"
        if unknown:
            entry[key] = ""
            pending.append(label)
    entry["financement_a_confirmer"] = pending


def funding_note(entry):
    pending = entry.get("financement_a_confirmer") or []
    return "À confirmer avec le conseiller : " + ", ".join(pending) if pending else ""


def callback_deadline(value):
    """A datetime-local entry on the desk denotes French civil time."""
    if not value:
        return ""
    try:
        parsed = datetime.datetime.strptime(value, "%Y-%m-%dT%H:%M")
        return PARIS.localize(parsed, is_dst=None).isoformat(timespec="minutes")
    except (TypeError, ValueError, pytz.InvalidTimeError):
        raise ValueError("Choisissez une date et une heure de rappel valides (heure de Paris).") from None


def date_label(value):
    if not value:
        return ""
    try:
        if len(str(value)) == 10:
            return datetime.date.fromisoformat(value).strftime("%d/%m/%Y")
        when = datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if when.tzinfo is None:
            when = PARIS.localize(when)
        return when.astimezone(PARIS).strftime("%d/%m/%Y à %H:%M")
    except (TypeError, ValueError, OverflowError):
        return str(value)


def desk_france_travail_funding(contact, effective_status=None):
    """Distinguish a funding preference from an actual decision on a request."""
    from crm_funding_safety import excludes_france_travail
    if excludes_france_travail(contact):
        return {"label": "Non souhaité" if contact.get("financement_ft") == "NON" else "Non concerné",
                "tone": "neutral", "detail": ""}
    status = effective_status if effective_status is not None else contact.get("statut_demande_financement_ft")
    states = {
        "en_cours_instruction": ("Demande en cours d’instruction", "pending"),
        "acceptee": ("Demande acceptée", "success"),
        "refusee": ("Demande refusée", "refused"),
        "annulee": ("Demande annulée", "neutral"),
    }
    label, tone = states.get(str(status or "").strip(), ("", "neutral"))
    detail = ""
    if not label:
        if contact.get("financement_ft") == "OUI":
            label, detail = "Financement souhaité", "Statut de la demande non renseigné."
        else:
            label = "Non renseigné"
    amount = str(contact.get("montant_accorde_ft") or "").strip()
    if tone == "success" and amount:
        detail = "Montant accordé : " + amount + (" €" if "€" not in amount else "")
    return {"label": label, "tone": tone, "detail": detail}


def desk_summary(contact, callbacks, appointment, *, staff=True):
    entries = [c for c in callbacks if isinstance(c, dict) and contact.get("id")
               and c.get("crm_contact_id") == contact["id"]]
    exchanges = [a for a in contact.get("activities") or [] if isinstance(a, dict)
                 and a.get("kind") in {"appel", "email", "sms", "demande_rappel", "aircall", "email_recu"}
                 and a.get("date") and a.get("title")]
    exchanges.extend({"date": c["created_at"], "title": "Appel au secrétariat" + (" · " + c["notes"][:180] if staff else "")}
                     for c in entries if c.get("notes") and c.get("created_at"))
    def exchange_time(item):
        try:
            return datetime.datetime.fromisoformat(str(item["date"]).replace("Z", "+00:00")).timestamp()
        except (TypeError, ValueError, OSError, OverflowError):
            return 0

    last = max(exchanges, key=exchange_time, default={})
    pending = [c for c in entries if is_callback_request(c) and
               str(c.get("callback_status") or "").casefold() not in {"processed", "traite", "traité"}]
    first = min(pending, key=lambda c: (not c.get("callback_due_at"), c.get("callback_due_at") or c.get("created_at") or ""), default={})
    callback = ""
    if first:
        callback = " · ".join(filter(None, [date_label(first.get("callback_due_at")) or "Échéance à préciser",
                              team_member_name(first.get("callback_recipient")) or "Équipe", first.get("notes", "")[:160] if staff else ""]))
    reminders = [r.get("scheduled_date") for r in contact.get("relances") or []
                 if isinstance(r, dict) and r.get("status") == "scheduled" and r.get("scheduled_date")]
    if not reminders and contact.get("relance_date") and contact.get("statut") == "A relancer":
        reminders.append(contact["relance_date"])
    financing = []
    if contact.get("cpf") == "OUI":
        financing.append("Compte personnel de formation (CPF) consulté")
    registration = {"OUI": "Inscrit à France Travail", "NON": "Non inscrit à France Travail"}.get(contact.get("inscrit_ft"))
    if registration:
        financing.append(registration)
    if contact.get("financement_ft") == "OUI":
        financing.append("Demande de financement France Travail souhaitée")
    if contact.get("reste_a_charge_perso") == "OUI":
        financing.append("Financement personnel envisagé")
    stage_label, phone_wording = desk_stage(contact, appointment)
    secondary = str(contact.get("statut_secondaire") or "").strip()
    return {
        "formation": contact.get("formation") or "",
        "conseiller": contact.get("commercial") or contact.get("salesforce_owner") or "",
        "statut": contact.get("statut") or "", "statut_secondaire": contact.get("statut_secondaire") or "",
        "stage_label": stage_label, "phone_wording": phone_wording,
        "secondary_label": DESK_SECONDARY_STAGES.get(folded(secondary), "Étape à préciser avec le conseiller" if secondary else ""),
        "archive": bool(contact.get("archived_at")),
        "statut_depuis": date_label(contact.get("status_changed_at") or (contact.get("converted_at") if contact.get("statut") == "Converti" else "")),
        "motif_disqualification": contact.get("disqualification_reason") if contact.get("statut") == "Disqualifié" else "",
        "reactivation": date_label(contact.get("reactivation_date")) if contact.get("statut") == "Disqualifié" else "",
        "centre": contact.get("lieu") or "", "session": contact.get("dates_formation") or "",
        "financement": " · ".join(financing),
        "appel_whatsapp": contact.get("appel_whatsapp") is True,
        "france_travail_funding": desk_france_travail_funding(contact),
        "prochaine_action": contact.get("prochaine_action_manuelle") if staff else "",
        "dernier_echange": " · ".join(filter(None, [date_label(last.get("date")), last.get("title")])),
        "next_appointment": appointment,
        "rdv": " · ".join(filter(None, [date_label(appointment.get("start_time")), appointment.get("host_name")])) if appointment else "",
        "rappel": callback,
        "relance": date_label(min(reminders)) if reminders else "",
    }


def desk_rebook_after_missed_call(contact, appointments, next_appointment=None):
    """Only prompt for a replacement booking if the current follow-up concerns a missed call."""
    if folded(contact.get("statut")) != "a relancer" or contact.get("archived_at"):
        return False
    if next_appointment or any(row.get("state") == "upcoming" for row in appointments):
        return False
    latest = next((row for row in appointments if row.get("state") != "cancelled"), None)
    if not latest or latest.get("state") != "no_answer":
        return False
    scheduled = [row for row in contact.get("relances") or [] if isinstance(row, dict)
                 and row.get("status", "scheduled") == "scheduled"]
    if scheduled:
        return any(row.get("source") == "calendly_no_answer"
                   or folded(row.get("motif")) == "suite absence au rendez vous" for row in scheduled)
    # Older records may predate structured reminders; the most recent missed
    # appointment and current follow-up status are the available evidence.
    return True


def desk_note_history(contact, callbacks, *, staff=False):
    """History for an already verified contact; retain the external desk's sharing boundary."""
    entries = [row for row in callbacks if isinstance(row, dict)
               and contact.get("id") and row.get("crm_contact_id") == contact["id"]
               and (staff or row.get("desk_shared_note") is True)
               and isinstance(row.get("notes"), str) and row["notes"].strip()]
    entries.sort(key=lambda row: str(row.get("created_at") or row.get("date") or ""), reverse=True)
    calls = [{"when": date_label(row.get("created_at") or row.get("date")),
              "author": "Secrétariat", "text": row["notes"][:8000]} for row in entries]
    notes = []
    if staff:
        raw = contact.get("notes")
        if isinstance(raw, str) and raw.strip():
            notes.append({"when": "", "author": "Note CRM", "text": raw[:8000]})
        publications = [row for row in contact.get("publications") or [] if isinstance(row, dict)
                        and not row.get("source_secretariat_id")
                        and isinstance(row.get("texte"), str) and row["texte"].strip()]
        publications.sort(key=lambda row: str(row.get("date") or ""), reverse=True)
        notes.extend({"when": date_label(row.get("date")), "author": str(row.get("author") or "Équipe"),
                      "text": row["texte"][:8000]} for row in publications)
    return {"call_history": calls, "internal_notes": notes, "notes_scope": "internal" if staff else "shared"}


def delivery_state(entry, channel):
    if entry.get(f"{channel}_summary_status") == "already_sent":
        return "already_sent"
    if (entry.get(f"{channel}_summary_sent_at") or entry.get(f"information_{channel}_sent_at")
            or entry.get(f"information_{channel}_template_id")):
        return "sent"
    return entry.get(f"{channel}_summary_status") or "not_attempted"
