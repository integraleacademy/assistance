from flask import Flask, render_template, request, send_file, send_from_directory, url_for, redirect, abort, jsonify, has_app_context
from flask import render_template_string
import json, os, datetime, uuid, pytz, smtplib, re, copy, unicodedata, tempfile, traceback, html, base64, hashlib, hmac, time, sqlite3, threading, shutil, gzip, mimetypes, io, zipfile
import html as html_module
from html.parser import HTMLParser
from urllib.parse import quote, urlencode, urlparse
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from email.mime.base import MIMEBase
from email.mime.image import MIMEImage
from email import encoders
from werkzeug.utils import secure_filename
import hebergement_reminders
import crm_external_access
import crm_dossier_threads as dossier_threads
from secretariat_catalogue import (
    BTS_ADMISSIONS, BTS_CHECKS, BTS_COURSES, BTS_INTAKES, DESK_ADMISSION, DESK_INTRODUCTIONS, PROFESSIONAL_COURSES,
    FUNDING_REQUEST_HELP, SECURITY_AUTHORITY, authority_wording, residence_permit_cutoff, residence_permit_help,
    PUBLIC_CATALOGUE, SESSION_FEES, SSIAP_BOOKING_URL, SSIAP2_BOOKING_URL, SSIAP3_BOOKING_URL, SST_FEES, is_ssiap3,
)
import crm_public_sessions
import crm_managed_sessions
import crm_call_conversion
from crm_calendar_availability import CassandreCalendar, PARIS as CALENDAR_PARIS, next_five_weekdays
import secretariat_calls
import secretariat_messages
from secretariat_booking import confirmed_receipt
import training_information_sms
import sys
import crm_callback_email
from crm_team_contacts import TEAM_CONTACTS
from crm_read_cache import LastProjection, UpdateSnapshots
from crm_storage_snapshot import storage_snapshot
from crm_memory_monitor import memory_phase
from crm_email_signatures import brand_saved_template
from contextvars import ContextVar
from crm_funding_safety import (
    excludes_france_travail, france_travail_decision,
    merge_folder as _wedof_merge_folder, modified_at as _wedof_modified_at,
    timestamp as _funding_timestamp,
)

from reportlab.platypus import Table, TableStyle
from reportlab.lib import colors
from reportlab.lib.utils import ImageReader

from functools import wraps
from contextlib import contextmanager
from flask import session, flash

import calendar
from datetime import date as _date
import requests
from openai import OpenAI
from candidate_scoring import (
    TRAINING_PRICES_CENTS,
    calculate_candidate_integration_score,
    normalize_cpf_amount,
)
from candidate_ai_analysis import (
    AI_CANDIDATE_ANALYSIS_VERSION, AI_CANDIDATE_PROMPT_VERSION,
    AI_CANDIDATE_SYSTEM_PROMPT, CANDIDATE_AI_RESPONSE_SCHEMA, CandidateAIResponseError,
    build_candidate_ai_context as _build_candidate_ai_context,
    build_candidate_ai_fallback,
    classify_calendly_appointment, compute_candidate_ai_source_hash,
    finalize_candidate_ai_analysis, validate_candidate_ai_analysis,
)
from crm_exports import (
    CRM_EXPORT_DEFINITIONS,
    build_crm_export_workbook,
    crm_export_filename,
)
import fcntl
from integrale_edof_client import EdofAPIError as WedofAPIError, gestion_origin, read as _wedof_request, token as _edof_token
from yousign_service import (
    YousignClient,
    YousignError,
    get_yousign_config,
    is_yousign_configured,
    yousign_service_access_message,
)

SALESFORCE_URL = "https://webto.salesforce.com/servlet/servlet.WebToLead?encoding=UTF-8&orgId=00DJ9000000PT9F"
SALESFORCE_OID = "00DJ9000000PT9F"
SALESFORCE_LEAD_SOURCE_VALUE = "Google"
SALESFORCE_INFOS_COMPLEMENTAIRES_FIELD = "00NSa00000GcKVx"
SALESFORCE_ORIGINE_FIELD = "00NSa00000KPDmX"
SALESFORCE_CHOIX_DIRIGEANT_DESP_FIELD = "00NSa00000KDPJd"
ABANDONED_INFOS_COMPLEMENTAIRES_MESSAGE = "FORMULAIRE ABANDONNÉ - Prospect n’a pas terminé le formulaire complet."

def valeur_refus_ft(value):
    if value == "OUI":
        return "Si FT refuse le financement = financement personnel OK"
    if value == "NON":
        return "Si FT refuse le financement = pas de possibilité de financer personnellement"
    return ""

def _has_required_abandoned_form_contact_fields(fields):
    required_fields = ("nom", "prenom", "mail", "telephone")
    return all((fields.get(field) or "").strip() for field in required_fields)


def _is_abandoned_training_form_ready_for_salesforce(fields):
    return _has_required_abandoned_form_contact_fields(fields)


ABANDONED_FORM_LABEL = "Formulaire abandonné"
ABANDONED_DEMANDE_SOURCE = "formulaire_abandonne_demande_infos"


def _abandoned_training_form_salesforce_payload(fields):
    salesforce_fields = copy.deepcopy(fields)
    salesforce_fields["statut_formulaire"] = ABANDONED_FORM_LABEL
    salesforce_fields["source_formulaire"] = "demande-informations-formations"
    return salesforce_fields


def _est_payload_formulaire_abandonne(form):
    return (
        form.get("statut_formulaire") == ABANDONED_FORM_LABEL
        or form.get("infos_complementaires") == ABANDONED_FORM_LABEL
    )


def _infos_complementaires_salesforce(form, formulaire_abandonne):
    infos_existantes = str(
        form.get(SALESFORCE_INFOS_COMPLEMENTAIRES_FIELD)
        or form.get("infos_complementaires")
        or ""
    ).strip()

    if formulaire_abandonne:
        if infos_existantes and infos_existantes != ABANDONED_FORM_LABEL:
            return f"{ABANDONED_INFOS_COMPLEMENTAIRES_MESSAGE}\n\n{infos_existantes}"
        return ABANDONED_INFOS_COMPLEMENTAIRES_MESSAGE

    return infos_existantes


def _choix_dirigeant_desp_salesforce(form):
    formation_text = " ".join([
        str(form.get("formation", "")),
        str(form.get("type_formation", "")),
        str(form.get("choix_dirigeant", "")),
        str(form.get("desp", "")),
    ]).lower()

    if "vae" in formation_text:
        return "DESP VAE"
    if (
        "initial" in formation_text
        or "dirigeant" in formation_text
        or "desp" in formation_text
    ):
        return "DESP INITIAL"
    return ""


def _payload_salesforce_simulation_vae(nom, prenom, mail, telephone, reponses, score, resultat):
    reponses_salesforce = {
        question: str(reponses.get(question) or "").strip().upper()
        for question in ("q1", "q2", "q3", "q4", "q5")
    }
    resume_reponses = " | ".join(
        f"{question.upper()} : {reponse or 'NON RENSEIGNÉ'}"
        for question, reponse in reponses_salesforce.items()
    )

    return {
        "nom": nom,
        "prenom": prenom,
        "mail": mail,
        "telephone": telephone,
        "formation": "DESP_VAE",
        "type_formation": "VAE DESP",
        "choix_dirigeant": "DESP VAE",
        "source_formulaire": "simulateur-eligibilite-vae-desp",
        "cnaps_ok": reponses_salesforce["q1"],
        "score_eligibilite_vae": f"{score}%",
        "resultat_eligibilite_vae": resultat,
        "infos_complementaires": (
            "SIMULATEUR ÉLIGIBILITÉ VAE DESP COMPLÉTÉ\n"
            f"Score : {score}%\n"
            f"Résultat : {resultat}\n"
            f"Réponses : {resume_reponses}"
        ),
        **reponses_salesforce,
    }


def _crm_create_contact_from_vae_simulation(data, nom, prenom, mail, telephone,
                                            reponses, score, resultat):
    """Crée une piste CRM traçable à partir du test public VAE DESP."""
    now = _crm_now()
    answers = {f"q{i}": str(reponses.get(f"q{i}") or "").strip().lower()
               for i in range(1, 6)}
    contact = {
        "id": str(uuid.uuid4()),
        "prenom": _crm_format_first_name(prenom),
        "nom": _crm_format_last_name(nom),
        "telephone": telephone, "mail": mail,
        "formation": "DESP", "desp_type": "VAE", "lieu": "",
        "statut": "Nouveaux", "dates_formation": "",
        "cpf": "", "cpf_montant": "", "carte_pro": "",
        "antecedents": "", "garde_vue": "", "titre_sejour": "",
        "titre_sejour_cnaps": "", "compte_cnaps": "", "cnaps_username": "",
        "cnaps_birth_year": "", "cnaps_password": "", "integration_dracar": "",
        "identite_creation": "",
        "identite_ok": "", "financement_ft": "", "statut_demande_financement_ft": "",
        "montant_accorde_ft": "", "financement_perso_possible": "",
        "refus_ft_perso": "", "reste_a_charge_perso": "", "inscrit_ft": "",
        "relance_date": "", "origine": "Simulateur VAE",
        "commentaires": f"Test d’éligibilité VAE DESP réalisé — score : {score}% — {resultat}.",
        "created_at": now, "updated_at": now, "activities": [],
        "source": "simulateur_vae_desp",
        "vae_eligibility": {
            "completed_at": now, "score": score, "resultat": resultat,
            "reponses": answers,
        },
    }
    _crm_activity(contact, "creation", "Test d’éligibilité VAE DESP complété",
                  f"Score : {score}% · Résultat : {resultat}")
    matched, _, _ = find_or_create_crm_contact(
        data, {"nom": nom, "prenom": prenom, "mail": mail,
               "telephone": telephone, "formation": "DESP"},
        "simulateur_vae_desp", proposed_contact=contact,
    )
    return matched


def creer_piste_salesforce(form):
    print("FORMULAIRE RECU:", dict(form))
    formulaire_abandonne = _est_payload_formulaire_abandonne(form)
    description = "\n".join([
        f"{key} : {value}"
        for key, value in form.items()
    ])

    centre = form.get("centre", "")
    if centre == "cote_azur":
        lieu = "Côte d'Azur"
    elif centre == "paris":
        lieu = "Paris"
    elif centre == "aurillac" or centre == "auvergne":
        lieu = "Aurillac"
    else:
        lieu = ""

    formation_map = {
        "APS": "APS",
        "A3P": "A3P",
        "DESP_INIT": "DIRIGEANT",
        "DESP_VAE": "DIRIGEANT",
        "VTC": "CHAUFFEUR VTC",
        "BTS": "BTS",
        "SSIAP": "SSIAP",
        "SSIAP2": "SSIAP 2",
        "SSIAP3": "SSIAP 3",
        "POEI": "POEI",
    }
    formation_sf = formation_map.get(form.get("formation", ""), "")

    oui_non_map = {"OUI": "Oui", "NON": "Non"}
    cpf_sf = oui_non_map.get(form.get("cpf_consulte", ""), "")
    france_travail_sf = oui_non_map.get(form.get("france_travail", ""), "")

    choix_dirigeant_desp = _choix_dirigeant_desp_salesforce(form)
    origine_salesforce = (
        form.get(SALESFORCE_ORIGINE_FIELD)
        or form.get("origine")
        or SALESFORCE_LEAD_SOURCE_VALUE
    )

    data = {
        "oid": SALESFORCE_OID,
        "retURL": "https://assistance-alw9.onrender.com/confirmation-demande-informations",
        "first_name": form.get("prenom", ""),
        "last_name": form.get("nom", "Sans nom"),
        "email": form.get("mail", ""),
        "phone": form.get("telephone", ""),
        "mobile": form.get("telephone", ""),
        "company": "Particulier",
        # Origine personnalisée Salesforce
        SALESFORCE_ORIGINE_FIELD: origine_salesforce,
        "industry": "Education",
        "00NSa00000G2PxB": formation_sf,
        "00NSa00000KDPOT": lieu,
        "00NSa00000GcJMz": cpf_sf,
        "00NSa00000GcJd7": form.get("cpf_montant", ""),
        "00NSa00000GcJlB": form.get("cnaps_ok", ""),
        "00NSa00000GcJtF": form.get("garde_vue", ""),
        "00NSa00000GcJzh": form.get("identite_numerique", ""),
        "00NSa00000GcK2v": form.get("identite_numerique", ""),
        "00NSa00000GcK9N": valeur_refus_ft(form.get("ft_refus_ok", "")),
        "00NSa00000GcKxN": form.get("dates", ""),
        "00NSa00000GcK4X": france_travail_sf,
        "00NSa00000GcQl3": form.get("financement_perso", ""),
        "00NSa00000GcKVx": _infos_complementaires_salesforce(
            form, formulaire_abandonne
        ),
        "description": description
    }
    if choix_dirigeant_desp:
        data[SALESFORCE_CHOIX_DIRIGEANT_DESP_FIELD] = choix_dirigeant_desp

    try:
        print("ENVOI SALESFORCE WEB-TO-LEAD:", SALESFORCE_URL)
        print("WEB TO LEAD ENDPOINT OK:", "/servlet/servlet.WebToLead" in SALESFORCE_URL)
        print("WEB TO LEAD DATA SENT:", data)
        print("LEAD SOURCE SENT:", data.get("lead_source"))
        print("INFOS COMPLEMENTAIRES SENT:", data.get("00NSa00000GcKVx"))
        print("CHOIX DIRIGEANT DESP SENT:", data.get("00NSa00000KDPJd"))
        print("WEB TO LEAD FIELDS SENT:", list(data.keys()))
        response = requests.post(SALESFORCE_URL, data=data, timeout=10)
        print("SALESFORCE STATUS:", response.status_code)
        print("SALESFORCE RESPONSE:", response.text)
    except Exception as e:
        print("Erreur envoi Salesforce:", e)

def _add_one_month(d: _date) -> _date:
    y = d.year + (1 if d.month == 12 else 0)
    m = 1 if d.month == 12 else d.month + 1
    last = calendar.monthrange(y, m)[1]
    return _date(y, m, min(d.day, last))

def _eur(v):
    # v peut être int/float/str (ex: "OFFERTS", "INCLUS")
    if isinstance(v, (int, float)):
        # pas de décimales
        return f"{int(v)} €"
    return str(v)

def _parse_dates_range(dates_txt: str):
    """
    Essaie d'extraire une date début/fin à partir d'un texte comme :
    '9 mars au 21 avril 2026' ou '09 mars 2026 au 21 avril 2026' etc.
    Si ça échoue, renvoie (None, None)
    """
    if not dates_txt:
        return (None, None)

    import re
    mois_fr = {
        "janvier": 1, "février": 2, "fevrier": 2, "mars": 3, "avril": 4,
        "mai": 5, "juin": 6, "juillet": 7, "août": 8, "aout": 8,
        "septembre": 9, "octobre": 10, "novembre": 11, "décembre": 12, "decembre": 12
    }

    # 1) Essai direct sur des dates numériques (ex: 22/06/2026 ... 10/08/2026)
    matches_numeric = re.findall(r"(\d{1,2})[/-](\d{1,2})[/-](20\d{2})", dates_txt)
    if len(matches_numeric) >= 2:
        try:
            d1 = _date(int(matches_numeric[0][2]), int(matches_numeric[0][1]), int(matches_numeric[0][0]))
            d2 = _date(int(matches_numeric[1][2]), int(matches_numeric[1][1]), int(matches_numeric[1][0]))
            return (d1, d2)
        except Exception:
            pass

    # on récupère l'année (première année trouvée)
    m_annee = re.search(r"(20\d{2})", dates_txt)
    annee = int(m_annee.group(1)) if m_annee else None

    # split "au"
    parts = dates_txt.split("au")
    if len(parts) < 2:
        return (None, None)

    left = parts[0].strip()
    right = parts[1].strip()

    def parse_part(p: str):
        # attend "9 mars" ou "9 mars 2026"
        cleaned = re.sub(r"^[^0-9]*", "", p.strip(), flags=re.IGNORECASE)
        tokens = cleaned.replace(",", " ").split()
        if len(tokens) < 2:
            return None
        jour = None
        mois = None
        an = None
        # jour
        try:
            jour = int(re.sub(r"\D", "", tokens[0]))
        except:
            return None
        # mois
        mois_name = tokens[1].lower()
        if mois_name not in mois_fr:
            return None
        mois = mois_fr[mois_name]
        # année (si présente)
        for t in tokens[2:]:
            if re.fullmatch(r"20\d{2}", t):
                an = int(t)
                break
        if an is None:
            an = annee
        if an is None:
            return None
        return _date(an, mois, jour)

    d1 = parse_part(left)
    d2 = parse_part(right)
    return (d1, d2)

def _eur_display(amount: int) -> str:
    return f"{amount:,.0f} € TTC".replace(",", " ")


def get_formation_tarif(formation_code: str, formation_details=None) -> int:
    details = formation_details if isinstance(formation_details, dict) else {}
    saved_fee = details.get("secretariat_fee_euros")
    if details.get("source_secretariat_id") and type(saved_fee) is int:
        allowed = SST_FEES.values() if formation_code == "SSIAP" else SESSION_FEES.get(formation_code, {}).values()
        if saved_fee in allowed:
            return saved_fee
    if formation_code == "SSIAP" and details.get("ssiap_formule") in ("ssiap-1", "ssiap-1-sst"):
        return SST_FEES["avec" if details["ssiap_formule"] == "ssiap-1-sst" else "sans"]
    return PLAN_TARIFS.get(formation_code, 0)


def build_devis_context(
    formation_code: str,
    formation_label: str,
    dates_txt: str,
    sequence: int = 1,
    formation_details=None,
):
    """
    Retourne un dict prêt à injecter dans plan_financement.html :
    devis_num, devis_date, devis_valid_until, date_debut, date_fin, devis_lignes, devis_total
    """
    today = _date.today()
    devis_num = f"{today.year}-{today.month:02d}{today.day:02d}{sequence:04d}"  # AAAA-MMDD0001
    devis_date = today.strftime("%d/%m/%Y")
    devis_valid_until = _add_one_month(today).strftime("%d/%m/%Y")

    d1, d2 = _parse_dates_range(dates_txt or "")
    date_debut = d1.strftime("%d/%m/%Y") if d1 else "—"
    date_fin = d2.strftime("%d/%m/%Y") if d2 else "—"

    # Lignes selon formation
    lignes = []
    total = get_formation_tarif(formation_code, formation_details)

    if formation_code == "A3P":
        lignes = [
            {"intitule": "Agent de Protection Physique des Personnes (A3P)", "prix_unitaire": _eur(total), "quantite": 1, "total": _eur(total)},
            {"intitule": "Frais de dossier", "prix_unitaire": "OFFERTS", "quantite": 1, "total": _eur(0)},
        ]

    elif formation_code == "APS":
        lignes = [
            {"intitule": "Agent de Prévention et de Sécurité (APS)", "prix_unitaire": _eur(total), "quantite": 1, "total": _eur(total)},
            {"intitule": "Frais de dossier", "prix_unitaire": "OFFERTS", "quantite": 1, "total": _eur(0)},
        ]

    elif formation_code == "DESP_INIT":
        lignes = [
            {"intitule": "Formation initiale DSP Dirigeant d’entreprise de sécurité privée", "prix_unitaire": _eur(total), "quantite": 1, "total": _eur(total)},
            {"intitule": "Frais de dossier", "prix_unitaire": "OFFERTS", "quantite": 1, "total": _eur(0)},
            {"intitule": "Accès formation en ligne e-learning", "prix_unitaire": "INCLUS", "quantite": 1, "total": _eur(0)},
        ]

    elif formation_code == "DESP_VAE":
        deposit = round(total * 0.30)
        lignes = [
            {"intitule": "Etude de recevabilité (Livret 1)", "prix_unitaire": "OFFERTE", "quantite": 1, "total": _eur(0)},
            {"intitule": "Suivi de dossier, frais administratifs, présentation du dossier auprès du certificateur (acompte de 30%)", "prix_unitaire": _eur(deposit), "quantite": 1, "total": _eur(deposit)},
            {"intitule": "Passage devant le jury de certification (solde)", "prix_unitaire": _eur(total - deposit), "quantite": 1, "total": _eur(total - deposit)},
        ]

    elif formation_code == "VTC":
        lignes = [
            {"intitule": "Formation Chauffeur VTC incluant :\nFormation théorique en ligne à distance\nFormation pratique sur véhicule à doubles commandes\nFrais d’examen Chambre des métiers\nPrêt du véhicule à doubles commandes le jour de l’examen pratique\nLe livre officiel Chauffeur VTC",
             "prix_unitaire": _eur(1500), "quantite": 1, "total": _eur(1500)},
            {"intitule": "Frais de dossier", "prix_unitaire": "OFFERTS", "quantite": 1, "total": _eur(0)},
        ]
        total = 1500

    elif formation_code in {"SSIAP", "SSIAP3"}:
        intitule = ("Chef de service de sécurité incendie SSIAP 3" if formation_code == "SSIAP3"
                    else "Agent de sécurité incendie SSIAP 1")
        if formation_code == "SSIAP" and isinstance(formation_details, dict) and formation_details.get("ssiap_formule") == "ssiap-1-sst":
            intitule += " avec formation SST incluse"
        lignes = [
            {"intitule": intitule, "prix_unitaire": _eur(total), "quantite": 1, "total": _eur(total)},
            {"intitule": "Frais de dossier", "prix_unitaire": "OFFERTS", "quantite": 1, "total": _eur(0)},
        ]

    else:
        # fallback si jamais
        lignes = [
            {"intitule": formation_label or formation_code or "Formation", "prix_unitaire": "—", "quantite": 1, "total": "—"},
        ]
        total = 0

    return {
        "devis_num": devis_num,
        "devis_date": devis_date,
        "devis_valid_until": devis_valid_until,
        "date_debut": date_debut,
        "date_fin": date_fin,
        "devis_lignes": lignes,
        "devis_total": _eur(total),
    }

PLAN_FORMATIONS = {
    "A3P": "A3P – Agent de Protection Physique des Personnes",
    "APS": "APS – Agent de Prévention et de Sécurité",
    "VTC": "VTC – Chauffeur de transport avec chauffeur",
    "DESP_INIT": "DESP – Dirigeant d’entreprise de sécurité (initial)",
    "DESP_VAE": "DESP – Dirigeant d’entreprise de sécurité (VAE)",
    "SSIAP": "SSIAP 1 – Agent de sécurité incendie",
    "SSIAP2": "SSIAP 2 – Chef d’équipe de sécurité incendie",
    "SSIAP3": "SSIAP 3 – Chef de service de sécurité incendie",
}

VTC_CPF_REGISTRATION_URL = (
    "https://www.moncompteformation.gouv.fr/espace-prive/html/#/formation/"
    "recherche/84089988400026_vtc2022/84089988400026_vtc2022mixte"
    "?contexteFormation=ACTIVITE_PROFESSIONNELLE"
)

PLAN_TARIFS = {
    "A3P": TRAINING_PRICES_CENTS["A3P"] // 100,
    "APS": TRAINING_PRICES_CENTS["APS"] // 100,
    "VTC": TRAINING_PRICES_CENTS["VTC"] // 100,
    "DESP_INIT": TRAINING_PRICES_CENTS["DESP_INITIAL"] // 100,
    "DESP_VAE": TRAINING_PRICES_CENTS["DESP_VAE"] // 100,
    "SSIAP": TRAINING_PRICES_CENTS["SSIAP_1"] // 100,
    "SSIAP3": TRAINING_PRICES_CENTS["SSIAP_3"] // 100,
}

FORMATION_CENTRES = {
    "cote_azur": "Intégrale Academy Côte d’Azur",
    "auvergne": "Intégrale Academy Terres d’Auvergne",
    "paris": "Intégrale Academy Paris",
}

INFORMATION_FORM_CENTRES = {
    "paris": {
        "name": "Paris", "locality": "Centre de Paris",
        "formations": ("DESP_INIT",),
    },
    "cote_azur": {
        "name": "Côte d’Azur", "locality": "Puget-sur-Argens",
        "formations": ("A3P", "APS", "SSIAP", "SSIAP2", "SSIAP3", "DESP_INIT", "VTC"),
    },
}

SECRETARIAT_GENERIC_CALENDLY_URL = "https://calendly.com/integraleacademy"
SECURITY_APPRENTICESHIP_LABEL = "Parcours sécurité en alternance"
SECURITY_APPRENTICESHIP_PAGE = "https://www.integraleconnect.com/parcoursalternance"

SECRETARIAT_FORMATIONS = {
    "PARCOURS_SECURITE_ALTERNANCE": {
        "short": SECURITY_APPRENTICESHIP_LABEL,
        "duration": "1 an",
        "training_hours": "573 h de formation",
        "format": "Alternance",
        "location": "Puget-sur-Argens (83)",
        "price": "0 € pour l’apprenti",
        "purpose": "Se former à la surveillance, à la protection rapprochée et à la sécurité incendie en contrat d’apprentissage.",
        "funding": "La brochure 2027 chiffre le parcours à 6 880 €. Les frais sont pris en charge après validation du contrat et l’apprenti est rémunéré.",
        "audience": "Candidats de moins de 26 ans, disponibles sur toute la durée du parcours.",
        "prerequisites": f"Permis B et mobilité. Les admissions vérifient le droit au travail, le dossier auprès du {SECURITY_AUTHORITY} et l’aptitude médicale.",
        "certification": "Deux titres à finalité professionnelle (APS et A3P) et le diplôme SSIAP 1, sous réserve de réussite aux épreuves.",
        "topics": ["APS · Prévention et sécurité · 175 h", "A3P · Protection rapprochée · 328 h", "SSIAP 1 · Sécurité incendie · 70 h"],
        "intake_centre": "cote_azur",
        # Brochure du parcours 2027, pages 10 et 11. Il s’agit de mois prévisionnels.
        "intakes": [
            {"start_month": "2027-01", "label": "Janvier 2027", "end_label": "décembre 2027", "company_hours": 1106},
            {"start_month": "2027-06", "label": "Juin 2027", "end_label": "juin 2028", "company_hours": 1099},
        ],
        "calendly": "https://calendly.com/integraleacademy/parcourssecurite",
        "source_url": SECURITY_APPRENTICESHIP_PAGE,
        "application_url": "https://admissions.integraleconnect.com/parcoursalternance/candidature",
    },
    "A3P": {"short": "A3P", "duration": "328 h", "price": "4 200 € TTC", "format": "Présentiel", "purpose": "Se former à la protection rapprochée des personnes et exercer comme agent de protection physique.", "funding": "CPF, France Travail, financement employeur ou personnel (selon éligibilité).", "calendly": "https://calendly.com/integraleacademy/apr"},
    "APS": {"short": "APS", "duration": "175 h · 5 semaines", "price": "1 650 € TTC", "format": "Présentiel", "purpose": "Obtenir les compétences nécessaires aux missions de surveillance, de prévention et de sécurité privée.", "funding": "CPF, France Travail, financement employeur ou personnel (selon éligibilité).", "calendly": "https://calendly.com/integraleacademy/aps"},
    "SSIAP": {"short": "SSIAP 1", "duration": "70 h · 2 semaines", "price": "980 € seul · 1 230 € avec SST", "format": "Présentiel", "purpose": "Devenir agent de sécurité incendie dans les ERP et les immeubles de grande hauteur.", "funding": "France Travail, employeur ou financement personnel (selon éligibilité).", "calendly": SSIAP_BOOKING_URL},
    "SSIAP2": {"short": "SSIAP 2", "duration": "70 h hors examen", "price": "Sur devis", "format": "Présentiel", "purpose": "Chef d’équipe de sécurité incendie.",
               "calendly": SECRETARIAT_GENERIC_CALENDLY_URL, "source_url": PUBLIC_CATALOGUE + "/formations-securite/ssiap-2"},
    "SSIAP3": {
        "short": "SSIAP 3", "duration": "216 heures hors examen", "format": "Présentiel",
        "price": _eur_display(PLAN_TARIFS["SSIAP3"]),
        "purpose": "Préparer le diplôme de chef de service de sécurité incendie et d’assistance à personnes.",
        "funding": "Selon le dossier, un financement par l’employeur, un organisme financeur ou un financement personnel peut être étudié.",
        "calendly": SSIAP3_BOOKING_URL,
    },
    "DESP_INIT": {"short": "DESP initial", "duration": "245 h", "price": "4 300 € TTC", "format": "175 h à distance + 70 h en présentiel", "purpose": "Acquérir l'aptitude professionnelle permettant de créer et diriger une entreprise de sécurité privée.", "funding": "CPF, France Travail, financement employeur ou personnel (selon éligibilité).", "calendly": "https://calendly.com/integraleacademy/dirigeant"},
    "DESP_VAE": {"short": "VAE DESP", "duration": "Accompagnement individualisé", "price": "3 800 € TTC", "format": "100 % à distance", "purpose": "Faire reconnaître son expérience afin d'obtenir la certification de dirigeant d'entreprise de sécurité privée.", "funding": "CPF, employeur ou financement personnel (selon éligibilité).", "calendly": "https://calendly.com/integraleacademy/dirigeant"},
    "VTC": {"short": "Chauffeur VTC", "duration": "Théorie en ligne + pratique", "price": "1 500 € TTC", "format": "Hybride", "purpose": "Préparer l'examen VTC et maîtriser les bases nécessaires à l'activité de chauffeur professionnel.", "funding": "CPF, France Travail ou financement personnel (selon éligibilité).", "calendly": "https://calendly.com/integraleacademy/chauffeurvtc"},
    "BTS_MOS": {"short": "BTS MOS", "label": "BTS Management Opérationnel de la Sécurité (MOS)", "duration": "2 ans", "price": "0 € pour l’apprenti", "format": "Alternance", "purpose": "Piloter des prestations de sécurité et encadrer des équipes opérationnelles.", "funding": "Prise en charge par l'OPCO de l'employeur.", "calendly": "https://calendly.com/integraleacademy/btsmos"},
    "BTS_MCO": {"short": "BTS MCO", "label": "BTS Management Commercial Opérationnel (MCO)", "duration": "2 ans", "price": "0 € pour l’apprenti", "format": "Alternance", "purpose": "Gérer une unité commerciale et développer la relation client et les ventes.", "funding": "Prise en charge par l'OPCO de l'employeur.", "calendly": "https://calendly.com/integraleacademy/btsmco"},
    "BTS_CI": {"short": "BTS CI", "label": "BTS Commerce International (CI)", "duration": "2 ans", "price": "0 € pour l’apprenti", "format": "Alternance", "purpose": "Développer et suivre les activités commerciales d'une entreprise à l'international.", "funding": "Prise en charge par l'OPCO de l'employeur.", "calendly": "https://calendly.com/integraleacademy/btsci"},
    "BTS_NDRC": {"short": "BTS NDRC", "label": "BTS Négociation et Digitalisation de la Relation Client (NDRC)", "duration": "2 ans", "price": "0 € pour l’apprenti", "format": "Alternance", "purpose": "Développer la clientèle, négocier et piloter la relation client sur tous les canaux.", "funding": "Prise en charge par l'OPCO de l'employeur.", "calendly": "https://calendly.com/integraleacademy/btsndrc"},
    "BTS_PI": {"short": "BTS PI", "label": "BTS Professions Immobilières (PI)", "duration": "2 ans", "price": "0 € pour l’apprenti", "format": "Alternance", "purpose": "Se préparer aux métiers de la transaction et de la gestion immobilières.", "funding": "Prise en charge par l'OPCO de l'employeur.", "calendly": "https://calendly.com/integraleacademy/professionsimmobilieres"},
    "BTS_CG": {"short": "BTS CG", "label": "BTS Comptabilité et gestion (CG)", "duration": "2 ans", "price": "0 € pour l’apprenti", "format": "Alternance", "purpose": "Maîtriser les opérations comptables, fiscales et sociales et contribuer au pilotage de l'organisation.", "funding": "Prise en charge par l'OPCO de l'employeur.", "calendly": SECRETARIAT_GENERIC_CALENDLY_URL},
}

FORMATION_BOOKING_URLS = {code: SECRETARIAT_FORMATIONS[code]["calendly"] for code in PLAN_FORMATIONS}
TRAINING_SMS_BOOKING_URLS = {**FORMATION_BOOKING_URLS, "SSIAP2": SSIAP2_BOOKING_URL}
DESP_VAE_START_URL = "https://gestionstagiaires-r5no.onrender.com/vae-desp"

SECRETARIAT_WEBSITE_URL = "https://www.integraleacademy.com/"
SECRETARIAT_DOSSIER_URL = "https://www.integraleacademy.com/dossiersfc"
SECRETARIAT_PLANNING_URL = "https://www.integraleacademy.com/calendrier-formations"
SECRETARIAT_AI_URL = "https://chatgpt.com/g/g-69cb47858f948191b7daabca5892786d-infos-formations-integrale-academy"

_SECRETARIAT_WEBSITE_CACHE = {"sitemap": (0, []), "pages": {}}
_SECRETARIAT_WEBSITE_CACHE_LOCK = threading.Lock()
_SECRETARIAT_WEBSITE_CACHE_SECONDS = 15 * 60
_SECRETARIAT_WEBSITE_MAX_PAGES = 8
_SECRETARIAT_WEBSITE_ALIASES = {
    "PARCOURS_SECURITE_ALTERNANCE": ("parcours", "alternance", "apprentissage"),
    "A3P": ("a3p", "apr", "protection rapprochée", "garde du corps", "garde de corps", "gardes du corps", "bodyguard", "body guard"),
    "APS": ("aps", "agent de prévention", "agent de sécurité", "vigile", "gardiennage", "surveillance humaine", "CQP APS", "TFP APS"),
    "SSIAP": ("ssiap 1", "ssiap1", "agent incendie", "pompier de site"),
    "SSIAP3": ("ssiap-3", "ssiap 3", "chef de service"),
    "DESP_INIT": ("desp", "dirigeant", "entreprise de sécurité"),
    "DESP_VAE": ("desp", "vae", "dirigeant"),
    "VTC": ("vtc", "chauffeur privé", "voiture de transport avec chauffeur"),
    "BTS_MOS": ("bts mos", "management opérationnel"),
    "BTS_MCO": ("bts mco", "management commercial"),
    "BTS_CI": ("bts ci", "commerce international"),
    "BTS_NDRC": ("bts ndrc", "négociation"),
    "BTS_PI": ("bts pi", "professions immobilières"),
    "BTS_CG": ("bts cg", "comptabilité gestion"),
}


class _SecretariatWebsiteTextParser(HTMLParser):
    """Extract readable copy from an official website page without extra dependencies."""

    _ignored_tags = {"script", "style", "noscript", "svg"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self._ignored_depth = 0
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() in self._ignored_tags:
            self._ignored_depth += 1

    def handle_endtag(self, tag):
        if tag.lower() in self._ignored_tags and self._ignored_depth:
            self._ignored_depth -= 1

    def handle_data(self, data):
        if not self._ignored_depth and data.strip():
            self.parts.append(data.strip())


def _secretariat_official_url(url):
    if url == SECURITY_APPRENTICESHIP_PAGE or any(
        url == details.get("source_url") for details in SECRETARIAT_FORMATIONS.values()
    ):
        return True
    parsed = urlparse(url)
    return parsed.scheme == "https" and (parsed.hostname or "").lower() in {
        "integraleacademy.com", "www.integraleacademy.com"
    }


def _secretariat_fetch_official_text(url):
    """Fetch one allow-listed official page and cache its visible text."""
    now = time.monotonic()
    with _SECRETARIAT_WEBSITE_CACHE_LOCK:
        cached = _SECRETARIAT_WEBSITE_CACHE["pages"].get(url)
    if cached and now - cached[0] < _SECRETARIAT_WEBSITE_CACHE_SECONDS:
        return cached[1]
    if not _secretariat_official_url(url):
        return ""
    response = requests.get(url, timeout=8, headers={"User-Agent": "IntegraleAcademy-Secretariat/1.0"})
    response.raise_for_status()
    if "text/html" not in response.headers.get("Content-Type", "text/html").lower():
        return ""
    parser = _SecretariatWebsiteTextParser()
    parser.feed(response.text[:2_000_000])
    text_content = re.sub(r"\s+", " ", " ".join(parser.parts)).strip()[:16_000]
    with _SECRETARIAT_WEBSITE_CACHE_LOCK:
        _SECRETARIAT_WEBSITE_CACHE["pages"][url] = (now, text_content)
    return text_content


def _secretariat_sitemap_urls():
    now = time.monotonic()
    with _SECRETARIAT_WEBSITE_CACHE_LOCK:
        cached_at, cached_urls = _SECRETARIAT_WEBSITE_CACHE["sitemap"]
    if cached_urls and now - cached_at < _SECRETARIAT_WEBSITE_CACHE_SECONDS:
        return cached_urls
    response = requests.get(f"{SECRETARIAT_WEBSITE_URL}sitemap.xml", timeout=8,
                            headers={"User-Agent": "IntegraleAcademy-Secretariat/1.0"})
    response.raise_for_status()
    urls = []
    sitemap_urls = re.findall(r"<loc>\s*(.*?)\s*</loc>", response.text, flags=re.I)
    # Wix may expose a sitemap index. Read its small child sitemaps before selecting pages.
    for location in sitemap_urls[:20]:
        location = html_module.unescape(location)
        if location.lower().endswith(".xml") and _secretariat_official_url(location):
            child = requests.get(location, timeout=8,
                                 headers={"User-Agent": "IntegraleAcademy-Secretariat/1.0"})
            child.raise_for_status()
            urls.extend(re.findall(r"<loc>\s*(.*?)\s*</loc>", child.text, flags=re.I))
        else:
            urls.append(location)
    urls = list(dict.fromkeys(html_module.unescape(url) for url in urls
                              if _secretariat_official_url(html_module.unescape(url))))
    with _SECRETARIAT_WEBSITE_CACHE_LOCK:
        _SECRETARIAT_WEBSITE_CACHE["sitemap"] = (now, urls)
    return urls


def _secretariat_website_context(formation_code, question):
    """Retrieve the most relevant official pages for a training question."""
    try:
        try:
            urls = _secretariat_sitemap_urls()
        except Exception:
            app.logger.warning("Sitemap Intégrale Academy indisponible", exc_info=True)
            urls = []
        terms = (*_SECRETARIAT_WEBSITE_ALIASES.get(formation_code, ()),
                 *re.findall(r"[a-zà-ÿ0-9]{4,}", question.lower()))
        def relevance(url):
            normalized = unicodedata.normalize("NFKD", url).encode("ascii", "ignore").decode().lower()
            return sum(3 if term in _SECRETARIAT_WEBSITE_ALIASES.get(formation_code, ()) else 1
                       for term in terms
                       if unicodedata.normalize("NFKD", term).encode("ascii", "ignore").decode() in normalized)
        ranked = sorted(urls, key=lambda url: (relevance(url), url == SECRETARIAT_WEBSITE_URL), reverse=True)
        source_url = SECRETARIAT_FORMATIONS.get(formation_code, {}).get("source_url", SECRETARIAT_WEBSITE_URL)
        selected = [source_url, *[url for url in ranked if relevance(url) > 0]]
        excerpts = []
        for url in list(dict.fromkeys(selected))[:_SECRETARIAT_WEBSITE_MAX_PAGES]:
            try:
                content = _secretariat_fetch_official_text(url)
            except Exception:
                app.logger.warning("Page Intégrale Academy indisponible : %s", url, exc_info=True)
                continue
            if content:
                excerpts.append(f"SOURCE : {url}\n{content}")
        return "\n\n".join(excerpts)[:40_000]
    except Exception:
        app.logger.exception("Lecture du site Intégrale Academy impossible")
        return ""

for _code, _details in SECRETARIAT_FORMATIONS.items():
    if _code in BTS_COURSES:
        _bts = BTS_COURSES[_code]
        _details.update({
            "location": "Puget-sur-Argens ou visioconférence",
            "rhythm": "2 jours à l’école et 3 jours en entreprise par semaine.",
            "prerequisites": "Bac ou titre équivalent. Admission sur dossier et validation du projet d’alternance.",
            "certification": f"{_details['short']} · Diplôme national de niveau 5 (bac +2)." + (
                f" RNCP{_bts['rncp']}." if _bts.get("rncp") else ""
            ),
            "source_url": f"{PUBLIC_CATALOGUE}/bts/{_bts['path']}",
            "application_url": BTS_ADMISSIONS, "action_label": "Portail des admissions BTS",
            "intakes": BTS_INTAKES,
            **_bts,
        })
    else:
        _details.update(PROFESSIONAL_COURSES.get(_code, {}))
    _details.update({
        "label": _details.get("label") or PLAN_FORMATIONS.get(_code, _details.get("short", _code)),
        "apprenticeship": _details["format"] == "Alternance",
        "source_url": _details.get("source_url", SECRETARIAT_WEBSITE_URL),
        "assistant_url": SECRETARIAT_AI_URL,
        "dossier_url": _details.get("application_url") or _details.get("dossier_url", SECRETARIAT_DOSSIER_URL),
        "planning_url": SECRETARIAT_PLANNING_URL,
    })

PLAN_DATES = {
    "A3P": [
        "30 juin au 2 septembre 2026 – examen le 3 septembre 2026",
        "8 juin au 4 août 2026 – examen le 5 août 2026",
        "1 septembre au 27 octobre 2026 – examen le 28 octobre 2026",
        "9 novembre 2026 au 19 janvier 2027 – examen le 20 janvier 2027"
    ],
    "APS": [
        "23 mars au 27 avril 2026 – examen le 28 avril 2026",
        "26 mai au 29 juin 2026 – examen le 30 juin 2026",
        "8 juillet au 12 août 2026 – examen le 13 août 2026",
        "7 septembre au 9 octobre 2026 – examen le 12 octobre 2026",
        "3 novembre au 8 décembre 2026 – examen le 9 décembre 2026"
    ],
    "DESP_INIT": [
        "19 janvier au 2 mars 2026 – examen le 3 mars 2026",
        "9 mars au 21 avril 2026 – examen le 22 avril 2026",
        "27 avril au 15 juin 2026 – examen le 16 juin 2026"
    ]
}

DEFAULT_FORMATION_SESSIONS = {
    "cote_azur": {
        "APS": [
            {"label": "Du 29 avril au 9 juin 2026 - examen le 10 juin 2026", "badge": ""},
            {"label": "Du 26 mai au 29 juin 2026 - examen le 30 juin 2026", "badge": ""},
            {"label": "Du 8 juillet au 12 août 2026 - examen le 13 août 2026", "badge": ""},
            {"label": "Du 7 septembre au 9 octobre 2026 - examen le 12 octobre 2026", "badge": ""},
            {"label": "Du 3 novembre au 8 décembre 2026 - examen le 9 décembre 2026", "badge": ""}
        ],
        "A3P": [
            {"label": "Du 30 juin au 2 septembre 2026 - examen le 3 septembre 2026", "badge": ""},
            {"label": "Du 8 juin au 4 août 2026 - examen le 5 août 2026", "badge": ""},
            {"label": "Du 1er septembre au 27 octobre 2026 - examen le 28 octobre 2026", "badge": ""},
            {"label": "Du 9 novembre 2026 au 19 janvier 2027 - examen le 20 janvier 2027", "badge": ""}
        ],
        "DESP_INIT": [
            {"label": "Du 27 avril au 15 juin 2026 (présentiel du 2 au 15/06) - examen le 16 juin 2026", "badge": ""},
            {"label": "Du 22 juin au 10 août 2026 (présentiel du 28/07 au 10/08) - examen le 11 août 2026", "badge": ""},
            {"label": "Du 7 septembre au 23 octobre 2026 (présentiel du 12 au 23/10) - examen le 26 octobre 2026", "badge": ""},
            {"label": "Du 2 novembre au 21 décembre 2026 (présentiel du 8 au 21/12) - examen le 22 décembre 2026", "badge": ""}
        ],
        "DESP_VAE": [],
        "SSIAP3": [
            {"label": "Du 19 avril au 2 juin 2027 - examen le 3 juin 2027", "badge": "", "date_examen": "2027-06-03"},
            {"label": "Du 18 octobre au 1er décembre 2027 - examen le 2 décembre 2027", "badge": "", "date_examen": "2027-12-02"},
        ],
        "SSIAP": [
            {
                "label": "Du 12 au 27 octobre 2026 - examen le 28 octobre 2026",
                "badge": "",
                "date_examen": "2026-10-28",
            }
        ]
    },
    "auvergne": {
        "A3P": [
            {"label": "21 octobre au 17 décembre 2026", "badge": ""}
        ],
        "DESP_INIT": [
            {"label": "5 octobre au 19 novembre 2026 (A distance du 05/10 au 06/11/2026 – Présentiel du 09/11 au 19/11/2026)", "badge": ""}
        ],
        "DESP_VAE": []
    },
    "paris": {
        "DESP_INIT": [
            {"label": "Du 7 septembre au 23 octobre 2026 (présentiel à Paris) - examen le 26 octobre 2026", "badge": ""},
            {"label": "Du 2 novembre au 21 décembre 2026 (présentiel à Paris) - examen le 22 décembre 2026", "badge": ""}
        ],
        "DESP_VAE": []
    }
}

def get_formation_sessions(data_store=None, *, include_internal=False):
    return crm_managed_sessions.options(crm_managed_sessions.read(), get_stored_formation_sessions(data_store),
                                        _session_date_range, include_internal=include_internal)


def get_stored_formation_sessions(data_store=None):
    source = data_store if isinstance(data_store, dict) else load_data()
    sessions = source.get("formation_sessions")
    if isinstance(sessions, dict):
        merged = copy.deepcopy(DEFAULT_FORMATION_SESSIONS)
        for centre_code, formation_rows in sessions.items():
            if not isinstance(formation_rows, dict):
                continue
            merged.setdefault(centre_code, {})
            for formation_code, rows in formation_rows.items():
                if isinstance(rows, list):
                    merged[centre_code][formation_code] = rows
        return merged
    return copy.deepcopy(DEFAULT_FORMATION_SESSIONS)


_FRENCH_MONTH_NUMBERS = {
    "janvier": 1, "fevrier": 2, "mars": 3, "avril": 4,
    "mai": 5, "juin": 6, "juillet": 7, "aout": 8,
    "septembre": 9, "octobre": 10, "novembre": 11, "decembre": 12,
}


def _session_date_range(label):
    """Extract the training range from the French label used by the admin."""
    normalized = (
        unicodedata.normalize("NFKD", str(label or ""))
        .encode("ascii", "ignore")
        .decode()
        .lower()
    )
    start = re.match(
        r"^\s*(?:du\s+)?(?P<day>\d{1,2})(?:er)?"
        r"(?:\s+(?P<month>[a-z]+))?(?:\s+(?P<year>\d{4}))?\s+au\s+",
        normalized,
    )
    if not start:
        return None, None

    start_day = int(start.group("day"))
    month_name = start.group("month")
    start_year = start.group("year")
    remainder = normalized[start.end():]
    end = re.match(
        r"(?P<day>\d{1,2})(?:er)?\s+(?P<month>[a-z]+)"
        r"(?:\s+(?P<year>\d{4}))?",
        remainder,
    )
    if not end:
        return None, None
    if not month_name and end:
        month_name = end.group("month")
    start_month = _FRENCH_MONTH_NUMBERS.get(month_name or "")
    end_month = _FRENCH_MONTH_NUMBERS.get(end.group("month") or "")
    end_year = end.group("year")
    if not start_year:
        start_year = end_year
        if start_year and start_month and end_month and start_month > end_month:
            start_year = str(int(start_year) - 1)
    if not end_year:
        end_year = start_year
        if end_year and start_month and end_month and end_month < start_month:
            end_year = str(int(end_year) + 1)
    if not start_month or not end_month or not start_year or not end_year:
        return None, None
    try:
        return (
            datetime.date(int(start_year), start_month, start_day),
            datetime.date(int(end_year), end_month, int(end.group("day"))),
        )
    except ValueError:
        return None, None


def _session_start_date(label):
    """Extract a session's first day from the French label used by the admin."""
    return _session_date_range(label)[0]


def get_upcoming_formation_sessions(data_store=None, today=None, *, include_internal=False):
    """Return form sessions whose start date has not passed yet."""
    today = today or datetime.datetime.now(
        pytz.timezone("Europe/Paris")
    ).date()
    sessions = get_formation_sessions(data_store, include_internal=include_internal)
    for formations in sessions.values():
        for formation_code, rows in formations.items():
            formations[formation_code] = [
                row for row in rows
                if (start := _session_start_date(row.get("label"))) is None or start >= today
            ]
    return sessions


def get_simulator_dates_options(data_store=None):
    sessions = get_formation_sessions(data_store)
    options = {}
    for centre_code in FORMATION_CENTRES:
        centre_sessions = sessions.get(centre_code, {})
        options[centre_code] = {}
        for formation_code, rows in centre_sessions.items():
            options[centre_code][formation_code] = [
                {
                    "label": (row.get("label") or "").strip(),
                    "badge": (row.get("badge") or "").strip(),
                    "date_examen": (row.get("date_examen") or "").strip(),
                }
                for row in rows
                if (row.get("label") or "").strip()
            ]
    return options


def _parse_cpf_value(value):
    if value is None:
        return 0
    if isinstance(value, (int, float)):
        return int(float(value))
    cleaned = str(value).replace(",", ".").replace(" ", "")
    try:
        return int(float(cleaned))
    except:
        return 0

def _parse_exam_date_from_dates_txt(dates_txt):
    if not dates_txt:
        return ""

    match_numeric = re.search(r"examen le (\d{1,2})[/-](\d{1,2})[/-](20\d{2})", dates_txt, re.IGNORECASE)
    if match_numeric:
        return f"{match_numeric.group(3)}-{match_numeric.group(2).zfill(2)}-{match_numeric.group(1).zfill(2)}"

    mois_map = {
        "janvier": "01",
        "février": "02",
        "fevrier": "02",
        "mars": "03",
        "avril": "04",
        "mai": "05",
        "juin": "06",
        "juillet": "07",
        "août": "08",
        "aout": "08",
        "septembre": "09",
        "octobre": "10",
        "novembre": "11",
        "décembre": "12",
        "decembre": "12"
    }

    def format_french_date(match):
        mois = mois_map.get(match.group(2).lower())
        if not mois:
            return ""
        return f"{match.group(3)}-{mois}-{match.group(1).zfill(2)}"

    match = re.search(r"examen le (\d{1,2}) ([a-zà-ÿ]+) (\d{4})", dates_txt, re.IGNORECASE)
    if match:
        return format_french_date(match)

    # Les devis personnalisés peuvent ne contenir que la période de formation
    # (par exemple « Du 9 novembre 2026 au 19 janvier 2027 »). Dans ce cas, la
    # fin de session est la meilleure date limite disponible pour l'échéancier.
    range_numeric = re.search(
        r"\bau\s+(\d{1,2})[/-](\d{1,2})[/-](20\d{2})\b",
        dates_txt,
        re.IGNORECASE,
    )
    if range_numeric:
        return (
            f"{range_numeric.group(3)}-{range_numeric.group(2).zfill(2)}-"
            f"{range_numeric.group(1).zfill(2)}"
        )

    range_text = re.search(
        r"\bau\s+(\d{1,2})\s+([a-zà-ÿ]+)\s+(20\d{2})\b",
        dates_txt,
        re.IGNORECASE,
    )
    return format_french_date(range_text) if range_text else ""

def compute_plan_financement_simulation(formation, dates_txt, cpf_value, france_travail, date_examen_str, centre_code="cote_azur"):
    formation_code = formation or "APS"
    formation_label = PLAN_FORMATIONS.get(formation_code, formation_code)
    tarif = PLAN_TARIFS.get(formation_code, 0)
    cpf = _parse_cpf_value(cpf_value)
    ft = max(tarif - cpf, 0) if france_travail == "OUI" else 0
    reste_avec_ft = max(tarif - cpf - ft, 0)
    reste_sans_ft = max(tarif - cpf, 0)

    date_examen_str = (date_examen_str or "").strip()
    if not date_examen_str:
        date_examen_str = _parse_exam_date_from_dates_txt(dates_txt or "")

    date_examen = None
    echeancier_message = ""
    if date_examen_str:
        try:
            date_examen = datetime.datetime.strptime(
                date_examen_str, "%Y-%m-%d"
            ).date()
        except ValueError:
            date_examen = None
            echeancier_message = "⚠️ Impossible de proposer un échéancier : la date d’examen est invalide."
    else:
        echeancier_message = "⚠️ Impossible de proposer un échéancier : la date d’examen est absente dans la session sélectionnée."

    echeances = build_echeances_mensuelles(
        reste=reste_sans_ft,
        date_devis=datetime.date.today(),
        date_examen=date_examen
    )

    if date_examen and not echeances and not echeancier_message:
        echeancier_message = "⚠️ Aucun échéancier possible : la formation doit être soldée avant l’examen."

    echeances_payload = [
        {
            "date": e["date"].strftime("%d/%m/%Y"),
            "montant": f"{e['montant']:.2f}"
        }
        for e in echeances
    ]

    return {
        "formation": formation_code,
        "formation_label": formation_label,
        "centre": centre_code or "cote_azur",
        "dates": dates_txt or "",
        "date_examen": date_examen_str,
        "cpf": cpf,
        "tarif": tarif,
        "ft": ft,
        "france_travail": france_travail,
        "reste_avec_ft": reste_avec_ft,
        "reste_sans_ft": reste_sans_ft,
        "echeancier_message": echeancier_message,
        "echeances": echeances_payload
    }


# ---------- USERS (chargés depuis les variables d'environnement) ----------
# Si tu as mis les variables dans Render / .env : on les lit ici.
_CRM_ACCOUNTS = (
    ("clement@integraleacademy.com", "Clément VAILLANT", "admin", "CRM_CLEMENT_PASSWORD"),
    ("cassandre@integraleacademy.com", "Cassandre MENARD", "user", "CRM_CASSANDRE_PASSWORD"),
    ("aurelie@integraleacademy.com", "Aurélie CHAUSSEZ", "user", "CRM_AURELIE_PASSWORD"),
    ("elsa@integraleacademy.com", "Elsa DUQUESNE", "user", "CRM_ELSA_PASSWORD"),
)

USERS = {
    email: {
        "email": email,
        "name": name,
        "first_name": name.split(maxsplit=1)[0],
        "role": role,
        "password_env": password_env,
    }
    for email, name, role, password_env in _CRM_ACCOUNTS
}


app = Flask(__name__, static_folder="static", static_url_path="/static")
app.config["CRM_USE_PUBLIC_CALENDAR"] = bool(os.getenv("RENDER_SERVICE_ID"))
from datetime import timedelta

_secret_key = os.environ.get("SECRET_KEY")
if not _secret_key and (os.environ.get("RENDER") or os.environ.get("FLASK_ENV") == "production"):
    raise RuntimeError("SECRET_KEY doit être configurée en production")
app.secret_key = _secret_key or os.urandom(32)

app.config.update(
    SESSION_COOKIE_NAME="integrale_assistance_session",
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=True,  # Render = https
    PERMANENT_SESSION_LIFETIME=timedelta(days=7),
)

@app.before_request
def refresh_session():
    session.permanent = True



from datetime import date

@app.context_processor
def inject_now():
    return {"now": date.today}


# Fichiers persistants (Render)
def _data_file_has_content(path):
    """Retourne True si le JSON contient des données utiles (demandes/archives/hebergements)."""
    if not path or not os.path.exists(path):
        return False
    try:
        with open(path, "r", encoding="utf-8") as f:
            payload = json.load(f)
        if isinstance(payload, list):
            return len(payload) > 0
        if isinstance(payload, dict):
            return any([
                bool(payload.get("demandes")),
                bool(payload.get("archives")),
                bool(payload.get("hebergements")),
            ])
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return False
    return False


def _migrate_legacy_data_if_needed(legacy_file, target_file):
    """
    Copie l'ancien data.json du repo vers un disque persistant uniquement si:
    - la destination n'existe pas encore,
    - et le fichier legacy contient des données.
    """
    if not legacy_file or not target_file:
        return
    if not os.path.exists(legacy_file) or os.path.exists(target_file):
        return
    if not _data_file_has_content(legacy_file):
        return
    try:
        os.makedirs(os.path.dirname(target_file), exist_ok=True)
        with open(legacy_file, "r", encoding="utf-8") as src:
            payload = src.read()
        with open(target_file, "w", encoding="utf-8") as dst:
            dst.write(payload)
    except OSError:
        pass


def _resolve_data_file():
    """
    Résout le fichier data.json en privilégiant :
    1) les chemins explicites via variables d'environnement,
    2) les emplacements persistants Render connus,
    3) le fichier historique du repo (fallback local uniquement).
    """
    base_dir = os.path.dirname(__file__)
    legacy_file = os.path.join(base_dir, "data.json")

    explicit_file = os.getenv("DATA_FILE")
    if explicit_file:
        explicit_dir = os.path.dirname(explicit_file) or "."
        try:
            os.makedirs(explicit_dir, exist_ok=True)
            if os.access(explicit_dir, os.W_OK):
                return explicit_file
        except OSError:
            pass

    dir_candidates = [
        os.getenv("DATA_DIR"),
        os.getenv("RENDER_DISK_PATH"),
        os.getenv("RENDER_DISK_MOUNT_PATH"),
        "/var/data",
        "/mnt/data",
        os.path.join(base_dir, "data"),
    ]

    writable_files = []
    for candidate in dir_candidates:
        if not candidate:
            continue
        try:
            os.makedirs(candidate, exist_ok=True)
            if os.access(candidate, os.W_OK):
                data_file = os.path.join(candidate, "data.json")
                if os.path.exists(data_file):
                    return data_file
                writable_files.append(data_file)
        except OSError:
            continue

    if writable_files:
        preferred_file = writable_files[0]
        _migrate_legacy_data_if_needed(legacy_file, preferred_file)
        return preferred_file

    if os.path.exists(legacy_file):
        return legacy_file

    return legacy_file


DATA_FILE = _resolve_data_file()
DATA_DIR = os.path.dirname(DATA_FILE)
UPLOAD_FOLDER = os.path.join(DATA_DIR, "uploads")
os.makedirs(UPLOAD_FOLDER, exist_ok=True)

CRM_DEFAULT_CALL_NOTE_PRESETS = [
    "Doit créer son Identité Numérique la Poste.",
    "Un nouveau RDV téléphonique a été fixé",
    "Une relance a été programmée",
    "Est assez motivé",
    "N’est pas très motivé",
    "A déjà la carte professionnelle",
    "N’a pas de carte professionnelle",
]
CRM_DEFAULT_RELANCE_MOTIF_PRESETS = [
    "Suivi VAE",
    "En attente RDV France Travail",
    "Doit revenir vers nous",
]
CRM_DEFAULT_MANUAL_NEXT_ACTION_PRESETS = [
    "Le candidat doit consulter le montant de son CPF",
    "Le candidat doit se rapprocher de son conseiller France Travail",
    "Le candidat doit créer son Identité Numérique la Poste",
]

DEFAULT_DATA = {
    "demandes": [],
    "archives": [],
    "compteur_traitees": 0,
    "hebergements": [],
    "formation_sessions": {},
    "plans_simulation": {},
    "secretariat_demandes": [],
    "crm_contacts": [],
    # Journal additif des nouvelles sollicitations. Il est volontairement
    # distinct des fiches afin qu'une personne puisse avoir plusieurs demandes.
    "crm_inbound_requests": [],
    # Une ligne immuable par soumission Meta (l'identifiant externe est unique).
    "crm_meta_lead_submissions": [],
    "crm_email_templates": [],
    "crm_sms_templates": [],
    "crm_calendly_appointments": [],
    "crm_calendly": {},
    "crm_settings": {
        "calendar_default_view": "week",
        "calendar_workday_start": "08:00",
        "calendar_workday_end": "19:00",
        "notification_mentions": True,
        "notification_system": True,
        "direction_costs": {},
        "call_note_presets": CRM_DEFAULT_CALL_NOTE_PRESETS.copy(),
        "relance_motif_presets": CRM_DEFAULT_RELANCE_MOTIF_PRESETS.copy(),
        "manual_next_action_presets": (
            CRM_DEFAULT_MANUAL_NEXT_ACTION_PRESETS.copy()
        ),
    },
    "crm_ai_candidate_analyses": {},
    "crm_cnaps_scoring_snapshots": {},
}

# -------------------------------------------------------------------
# Utils
# -------------------------------------------------------------------
_DATA_CACHE_LOCK = threading.RLock()
_DATA_CACHE_SIGNATURE = None
_DATA_CACHE_PAYLOAD = None
_DATA_BACKUP_TIMES = {}
_DATA_BACKUP_INTERVAL_SECONDS = 300
_DATA_WRITE_LOCK = threading.RLock()

_CALLBACK_LIFECYCLE_FIELDS = (
    "callback_status",
    "callback_status_updated_at",
    "callback_processed_at",
    "callback_processed_by",
    "callback_claimed_at",
    "callback_claimed_by",
    "callback_outcome",
    "statut",
)
_CALLBACK_COMMENT_FIELDS = (
    "callback_comment",
    "callback_comment_updated_at",
    "callback_comment_updated_by",
)


def _normalize_data_payload(payload):
    if isinstance(payload, dict):
        normalized = dict(payload)
        for key, default in DEFAULT_DATA.items():
            if key not in normalized:
                normalized[key] = (
                    default.copy() if isinstance(default, (list, dict)) else default
                )
        return normalized
    if isinstance(payload, list):
        normalized = dict(DEFAULT_DATA)
        normalized["demandes"] = payload
        normalized["archives"] = []
        normalized["compteur_traitees"] = 0
        return normalized
    return None


def _data_file_signature():
    """Cheaply identify the active JSON snapshot, including test path swaps."""
    path = os.path.abspath(DATA_FILE)
    try:
        stat = os.stat(path)
        return path, stat.st_ino, stat.st_size, stat.st_mtime_ns
    except OSError:
        return path, None, 0, 0


def _load_data_snapshot():
    """Return a process-local immutable-by-convention snapshot.

    Render runs a single Gunicorn process for Socket.IO. Keeping the decoded
    JSON in that process avoids reparsing several megabytes for every CRM poll
    and every contact sheet. Callers that mutate data must keep using
    ``load_data()``, which returns a defensive copy.
    """
    global _DATA_CACHE_PAYLOAD, _DATA_CACHE_SIGNATURE
    signature = _data_file_signature()
    with _DATA_CACHE_LOCK:
        if (_DATA_CACHE_PAYLOAD is not None
                and _DATA_CACHE_SIGNATURE == signature):
            return _DATA_CACHE_PAYLOAD

        data = None
        if os.path.exists(DATA_FILE):
            try:
                with open(DATA_FILE, "r", encoding="utf-8") as f:
                    data = _normalize_data_payload(json.load(f))
            except (json.JSONDecodeError, OSError):
                # fichier corrompu/inaccessible : on tente d'abord une restauration auto via backup
                backup_path = f"{DATA_FILE}.bak"
                if os.path.exists(backup_path):
                    try:
                        with open(backup_path, "r", encoding="utf-8") as backup:
                            data = _normalize_data_payload(json.load(backup))
                    except (json.JSONDecodeError, OSError):
                        data = None

                # sinon on garde une copie puis on repart proprement
                if data is None:
                    try:
                        os.replace(DATA_FILE, f"{DATA_FILE}.corrupted")
                    except OSError:
                        pass
        if data is None:
            data = {
                key: value.copy() if isinstance(value, (list, dict)) else value
                for key, value in DEFAULT_DATA.items()
            }
        _DATA_CACHE_PAYLOAD = data
        _DATA_CACHE_SIGNATURE = _data_file_signature()
        return _DATA_CACHE_PAYLOAD


def load_data():
    """Return an isolated mutable copy for legacy read/modify/write callers."""
    return copy.deepcopy(_load_data_snapshot())


def _callback_lifecycle_revision(entry):
    """Return the newest durable timestamp carried by a callback request."""
    for key in (
        "callback_status_updated_at", "callback_processed_at", "created_at",
    ):
        raw_value = str(entry.get(key) or "").strip()
        if not raw_value:
            continue
        try:
            return datetime.datetime.fromisoformat(raw_value).timestamp()
        except ValueError:
            continue
    return 0.0


def _callback_comment_revision(entry):
    """Return the durable revision of a callback team's internal comment."""
    raw_value = str(entry.get("callback_comment_updated_at") or "").strip()
    if not raw_value:
        return 0.0
    try:
        return datetime.datetime.fromisoformat(raw_value).timestamp()
    except ValueError:
        return 0.0


def _restore_prospect_callback_links(data, persisted, requests):
    """Keep records created by a finished intake with the recovered request."""
    request_ids = {row["id"] for row in requests}
    contact_ids = {row.get("crm_contact_id") for row in requests if row.get("crm_contact_id")}
    quote_ids = {row.get("devis_id") for row in requests if row.get("devis_id")}
    for collection, field, ids in (
        ("crm_contacts", "id", contact_ids),
        ("demandes", "id", quote_ids),
        ("crm_inbound_requests", "external_id", request_ids),
    ):
        if not ids:
            continue
        rows = data.setdefault(collection, [])
        existing = {row.get("id") for row in rows if isinstance(row, dict)}
        for row in persisted.get(collection) or []:
            if (isinstance(row, dict) and row.get("id") and row.get(field) in ids and row["id"] not in existing
                    and (collection != "crm_inbound_requests" or row.get("source") == "assistant-secretariat")):
                rows.append(copy.deepcopy(row))
                existing.add(row["id"])


def _preserve_newer_callback_lifecycle(data, persisted):
    """Protect callback status/audit data from an older concurrent snapshot."""
    if not isinstance(data, dict) or not isinstance(persisted, dict):
        return
    persisted_entries = [
        entry
        for entry in (persisted.get("secretariat_demandes") or [])
        if isinstance(entry, dict) and entry.get("id")
        and (secretariat_calls.is_callback_request(entry) or entry.get("missing_information"))
    ]
    if not persisted_entries:
        return
    outgoing_entries = data.get("secretariat_demandes")
    if outgoing_entries is None:
        outgoing_entries = []
        data["secretariat_demandes"] = outgoing_entries
    elif not isinstance(outgoing_entries, list):
        return
    outgoing_by_id = {
        str(entry.get("id") or ""): entry
        for entry in outgoing_entries
        if isinstance(entry, dict) and entry.get("id")
    }
    protected_request_ids = set()
    email_only_request_ids = set()
    recovered_prospect_calls = []
    for current in persisted_entries:
        request_id = str(current["id"])
        outgoing = outgoing_by_id.get(request_id)
        restore_intake = current.get("callback_requested") is True and (
            not outgoing or not outgoing.get("callback_requested")
            or (current.get("desk_completed") and not outgoing.get("desk_completed"))
        )
        saved_report = current.get("missing_information") or {}
        if saved_report and not (outgoing or {}).get("desk_completed"):
            restore_intake = True
        if restore_intake and current.get("type") == "formation":
            recovered_prospect_calls.append(current)
        if outgoing is None:
            outgoing_entries.append(copy.deepcopy(current))
            outgoing_by_id[request_id] = outgoing_entries[-1]
            protected_request_ids.add(request_id)
            continue
        protected = False
        if restore_intake:
            # Preserve the idempotency key, delivery receipts and quote from the completed intake.
            outgoing.update(copy.deepcopy(current))
            protected = True
        if saved_report.get("revision", 0) > (outgoing.get("missing_information") or {}).get("revision", 0):
            outgoing["missing_information"] = copy.deepcopy(saved_report)
        if not secretariat_calls.is_callback_request(current):
            continue
        email_preserved = crm_callback_email.preserve(outgoing, current)
        if current.get("waiting_read"):
            outgoing["waiting_read"] = True
        # Supplements are append-only and can arrive while a CRM status is being saved.
        old_events = current.get("callback_events") or []
        outgoing_events = outgoing.get("callback_events") or []
        outgoing_ids = {event["id"] for event in outgoing_events}
        missing = [event for event in old_events if event["id"] not in outgoing_ids]
        if missing:
            outgoing["callback_events"] = sorted([*outgoing_events, *copy.deepcopy(missing)],
                                                  key=lambda event: secretariat_messages.time_order(event["at"]))
        if (protected or _callback_lifecycle_revision(current)
                > _callback_lifecycle_revision(outgoing)):
            for field in _CALLBACK_LIFECYCLE_FIELDS:
                if field == "statut" and current.get("type") == "formation":
                    continue
                if field in current:
                    outgoing[field] = copy.deepcopy(current[field])
                else:
                    outgoing.pop(field, None)
            protected = True
        if (_callback_comment_revision(current)
                > _callback_comment_revision(outgoing)):
            for field in _CALLBACK_COMMENT_FIELDS:
                if field in current:
                    outgoing[field] = copy.deepcopy(current[field])
                else:
                    outgoing.pop(field, None)
            protected = True
        if protected:
            protected_request_ids.add(request_id)
        elif email_preserved:
            email_only_request_ids.add(request_id)

    if recovered_prospect_calls:
        _restore_prospect_callback_links(data, persisted, recovered_prospect_calls)
    if not protected_request_ids and not email_only_request_ids:
        return
    persisted_callback_activities = {}
    for contact in (persisted.get("crm_contacts") or []):
        if not isinstance(contact, dict):
            continue
        contact_id = str(contact.get("id") or "")
        for activity in (contact.get("activities") or []):
            if not isinstance(activity, dict):
                continue
            request_id = str(activity.get("callback_request_id") or "")
            if (request_id in protected_request_ids or
                    (request_id in email_only_request_ids and activity.get("kind") == "email")):
                persisted_callback_activities.setdefault(contact_id, []).append(
                    copy.deepcopy(activity)
                )

    for contact in (data.get("crm_contacts") or []):
        if not isinstance(contact, dict):
            continue
        authoritative = persisted_callback_activities.get(
            str(contact.get("id") or ""),
        )
        if not authoritative:
            continue
        authoritative_ids = {activity.get("id") for activity in authoritative}
        activities = [
            activity
            for activity in (contact.get("activities") or [])
            if not (
                isinstance(activity, dict)
                and (str(activity.get("callback_request_id") or "") in protected_request_ids
                     or activity.get("id") in authoritative_ids)
            )
        ]
        contact["activities"] = sorted(
            [*authoritative, *activities],
            key=lambda activity: str(activity.get("date") or "")
            if isinstance(activity, dict) else "",
            reverse=True,
        )


def _save_data_unlocked(data):
    global _DATA_CACHE_PAYLOAD, _DATA_CACHE_SIGNATURE
    os.makedirs(os.path.dirname(DATA_FILE), exist_ok=True)

    # Conserver une sauvegarde de sécurité sans recopier plusieurs mégaoctets à
    # chaque frappe dans une fiche CRM. Une sauvegarde toutes les cinq minutes
    # protège les données tout en divisant fortement les écritures sur le disque.
    data_path = os.path.abspath(DATA_FILE)
    now = time.monotonic()
    last_backup = _DATA_BACKUP_TIMES.get(data_path, 0)
    if (os.path.exists(DATA_FILE)
            and (not last_backup
                 or now - last_backup >= _DATA_BACKUP_INTERVAL_SECONDS)):
        backup_file = f"{DATA_FILE}.bak"
        try:
            # Une copie flux-à-flux évite de conserver une deuxième version du
            # gros fichier JSON en mémoire pendant chaque écriture CRM.
            shutil.copyfile(DATA_FILE, backup_file)
            _DATA_BACKUP_TIMES[data_path] = now
        except OSError:
            pass

    temp_file = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=os.path.dirname(DATA_FILE),
            prefix=f"{os.path.basename(DATA_FILE)}.",
            suffix=".tmp",
            delete=False,
        ) as f:
            temp_file = f.name
            # Le fichier est une base applicative, pas un document destiné à
            # être édité à la main. Le JSON compact réduit le volume, le temps
            # CPU et la durée du fsync sur le disque persistant Render.
            json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
            f.flush()
            os.fsync(f.fileno())

        os.replace(temp_file, DATA_FILE)
        with _DATA_CACHE_LOCK:
            # Reuse only unchanged read-only cached subtrees. The mutable
            # caller and older readers must remain isolated after this save.
            _DATA_CACHE_PAYLOAD = storage_snapshot(data, _DATA_CACHE_PAYLOAD)
            _DATA_CACHE_SIGNATURE = _data_file_signature()
    finally:
        if temp_file and os.path.exists(temp_file):
            try:
                os.remove(temp_file)
            except OSError:
                pass


_CRM_MERGED_CONTACT = ContextVar("crm_merged_contact", default=None)


def save_data(data):
    """Persist one snapshot without losing newer callback lifecycle changes."""
    with _DATA_WRITE_LOCK:
        persisted = _load_data_snapshot()
        _preserve_newer_callback_lifecycle(data, persisted)
        # Legacy callers can save an older contact snapshot after a colleague replies.
        # Only the dedicated thread endpoints write messages; use their latest version.
        if dossier_threads.KEY in persisted or dossier_threads.KEY in data:
            threads = dossier_threads.retain_for_contacts(
                persisted.get(dossier_threads.KEY, {}), data.get("crm_contacts", []), _CRM_MERGED_CONTACT.get(),
            )
            data = {**data, dossier_threads.KEY: threads}
        return _save_data_unlocked(data)


def supprimer_fichier(filename):
    if not filename:
        return
    chemin = os.path.join(UPLOAD_FOLDER, filename)
    if os.path.exists(chemin):
        os.remove(chemin)


def supprimer_fichiers_demande(demande):
    """Supprime définitivement les fichiers liés à une demande.

    À utiliser uniquement quand la demande est supprimée définitivement
    (ex: vidage des archives), pas lors d'un simple archivage.
    """
    if not demande:
        return

    supprimer_fichier(demande.get("justificatif"))

    for pj in demande.get("pieces_jointes", []) or []:
        supprimer_fichier(pj)

    for reponse in demande.get("reponses", []) or []:
        for pj in reponse.get("pj", []) or []:
            supprimer_fichier(pj)

# -------------------------------------------------------------------
# Email helper
# -------------------------------------------------------------------
def _brand_header_table(logo_src=None):
    logo_src = logo_src or HEBERGEMENT_MAIL_LOGO
    return f"""
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse;">
      <tr>
        <td align="center" style="padding:16px 16px 8px 16px;margin:0;">
          <img src="{logo_src}" alt="Intégrale Academy" height="56" style="display:block;height:56px;width:auto;max-width:220px;">
        </td>
      </tr>
      <tr>
        <td align="center" style="padding:0 16px 10px 16px;margin:0; font-weight:700;font-size:16px;color:#111;">
          Intégrale Academy
        </td>
      </tr>
      <tr><td style="border-bottom:1px solid #f0f0f0;"></td></tr>
    </table>
    """

def _wrap_html(title_html, body_html, *, logo_src=None):
    return f"""
    <!DOCTYPE html>
    <html>
    <body style="margin:0;padding:0;background:#f7f7f7;">
      <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse;background:#f7f7f7;">
        <tr>
          <td align="center" style="padding:24px;">
            <table role="presentation" cellpadding="0" cellspacing="0" width="100%" style="border-collapse:collapse;max-width:600px;width:100%; background:#ffffff;border:1px solid #eeeeee;border-radius:12px;overflow:hidden;">
              <tr>
                <td style="padding:0;">{_brand_header_table(logo_src)}</td>
              </tr>
              <tr>
                <td style="padding:22px;">
                  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse;">
                    <tr><td style="font-family:Arial,Helvetica,sans-serif;">{title_html}</td></tr>
                  </table>
                  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse;">
                    <tr>
                      <td style="font-family:Arial,Helvetica,sans-serif;font-size:14px;line-height:1.6;color:#222;">
                        {body_html}
                      </td>
                    </tr>
                  </table>
                </td>
              </tr>
              <tr>
                <td style="padding:12px 22px;color:#777;font-size:12px;border-top:1px solid #f0f0f0; font-family:Arial,Helvetica,sans-serif;">
                  Merci de ne pas répondre directement à ce message automatique.
                </td>
              </tr>
            </table>
          </td>
        </tr>
      </table>
    </body>
    </html>
    """

def _attach_logo(related_part):
    try:
        logo_path = os.path.join(app.root_path, "static", "logo.png")
        if os.path.exists(logo_path):
            with open(logo_path, "rb") as f:
                img = MIMEImage(f.read())
                img.add_header("Content-ID", "<logo_cid>")
                img.add_header("Content-Disposition", "inline", filename="logo.png")
                related_part.attach(img)
    except Exception as e:
        print("⚠️ Impossible d’attacher le logo :", e)

def _email_recipients(to_emails):
    if isinstance(to_emails, (list, tuple, set)):
        values = to_emails
    else:
        values = str(to_emails or "").split(",")
    return [str(value).strip() for value in values if str(value).strip()]


def _send_email_brevo(to_emails, subject, plain_text, html_body, attachments_paths=None):
    api_key = os.getenv("BREVO_API_KEY")
    sender_email = os.getenv("BREVO_SENDER_EMAIL") or os.getenv("SMTP_USER")
    recipients = _email_recipients(to_emails)
    if not api_key or not sender_email or not recipients:
        return False

    payload = {
        "sender": {
            "name": os.getenv("BREVO_SENDER_NAME", "Intégrale Academy"),
            "email": sender_email,
        },
        "to": [{"email": recipient} for recipient in recipients],
        "subject": subject,
        "textContent": plain_text,
        "htmlContent": html_body,
    }

    attachments = []
    for path in attachments_paths or []:
        if not path or not os.path.exists(path):
            continue
        with open(path, "rb") as attachment_file:
            attachments.append({
                "name": os.path.basename(path),
                "content": base64.b64encode(attachment_file.read()).decode("ascii"),
            })
    if attachments:
        payload["attachment"] = attachments
    if "cid:integrale-academy-logo" in html_body:
        logo_path = os.path.join(app.root_path, "static", "logo.png")
        if os.path.exists(logo_path):
            with open(logo_path, "rb") as logo_file:
                payload.setdefault("attachment", []).append({
                    "name": "integrale-academy-logo.png",
                    "content": base64.b64encode(logo_file.read()).decode("ascii"),
                    "contentId": "integrale-academy-logo",
                })

    try:
        response = requests.post(
            "https://api.brevo.com/v3/smtp/email",
            json=payload,
            headers={
                "accept": "application/json",
                "api-key": api_key,
                "content-type": "application/json",
            },
            timeout=10,
        )
        if 200 <= response.status_code < 300:
            print("✅ Email envoyé via le secours Brevo")
            return True
        print("❌ Erreur envoi email Brevo :", response.status_code, response.text)
    except Exception as e:
        if (_HEBERGEMENT_REMINDER_DELIVERY.get() or _CALLBACK_EMAIL_DELIVERY.get()) and not isinstance(e, requests.ConnectTimeout):
            raise hebergement_reminders.DeliveryUncertain("Réponse Brevo non reçue") from e
        print("❌ Erreur envoi email Brevo :", e)
    return False


_HEBERGEMENT_REMINDER_DELIVERY = ContextVar("hebergement_reminder_delivery", default=False)
_FT_REFUSAL_DELIVERY = ContextVar("ft_refusal_delivery", default=False)
_CALLBACK_EMAIL_DELIVERY = ContextVar("callback_email_delivery", default=False)


def send_email_html(to_emails, subject, plain_text, html_body, attachments_paths=None):
    recipients = _email_recipients(to_emails)
    if not recipients:
        print("❌ Erreur envoi email : aucun destinataire")
        return False

    msg = MIMEMultipart("mixed")
    msg["Subject"] = subject
    msg["From"] = os.getenv("SMTP_USER")
    msg["To"] = ", ".join(recipients)

    related = MIMEMultipart("related")
    msg.attach(related)
    alt = MIMEMultipart("alternative")
    related.attach(alt)
    alt.attach(MIMEText(plain_text, "plain", "utf-8"))
    # SMTP transporte le logo avec le message. Le secours HTTP garde l’URL du PNG.
    smtp_html = html_body.replace(f'src="{HEBERGEMENT_MAIL_LOGO}"', 'src="cid:integrale-academy-logo"')
    alt.attach(MIMEText(smtp_html, "html", "utf-8"))

    if "cid:integrale-academy-logo" in smtp_html:
        logo_path = os.path.join(app.root_path, "static", "logo.png")
        if os.path.exists(logo_path):
            with open(logo_path, "rb") as logo_file:
                logo = MIMEImage(logo_file.read())
            logo.add_header("Content-ID", "<integrale-academy-logo>")
            logo.add_header("Content-Disposition", "inline", filename="integrale-academy-logo.png")
            related.attach(logo)

    if attachments_paths:
        for chemin in attachments_paths:
            if not chemin or not os.path.exists(chemin):
                continue
            with open(chemin, "rb") as f:
                part = MIMEBase("application", "octet-stream")
                part.set_payload(f.read())
                encoders.encode_base64(part)
                part.add_header("Content-Disposition", f"attachment; filename={os.path.basename(chemin)}")
                msg.attach(part)

    submission_started = False
    submission_accepted = False
    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=10) as serveur:
            serveur.login(os.getenv("SMTP_USER"), os.getenv("SMTP_PASS"))
            submission_started = True
            serveur.send_message(msg)
            submission_accepted = True
        return True
    except Exception as e:
        if (_HEBERGEMENT_REMINDER_DELIVERY.get() or _CALLBACK_EMAIL_DELIVERY.get()) and submission_started:
            if submission_accepted:
                return True
            if not isinstance(e, (smtplib.SMTPRecipientsRefused, smtplib.SMTPResponseException)):
                raise hebergement_reminders.DeliveryUncertain("Réponse SMTP non reçue") from e
        if _FT_REFUSAL_DELIVERY.get() and submission_started:
            # The server may have accepted DATA before disconnecting. In that
            # case falling back to Brevo risks delivering the same refusal twice.
            app.logger.warning("FT SMTP submission ended unexpectedly; fallback blocked")
            return submission_accepted
        print("❌ Erreur envoi email SMTP :", e)
        return _send_email_brevo(
            recipients,
            subject,
            plain_text,
            html_body,
            attachments_paths=attachments_paths,
        )


CRM_EMAIL_ATTACHMENT_MAX_BYTES = 20 * 1024 * 1024
CRM_EMAIL_ATTACHMENT_EXTENSIONS = frozenset({
    ".csv", ".doc", ".docx", ".gif", ".heic", ".jpeg", ".jpg", ".pdf",
    ".png", ".ppt", ".pptx", ".txt", ".webp", ".xls", ".xlsx",
})


def _crm_email_attachment_root():
    """Return the private, persistent folder used by CRM e-mail templates."""
    root = os.path.abspath(os.path.join(
        os.path.dirname(DATA_FILE), "uploads", "crm-email-attachments",
    ))
    os.makedirs(root, exist_ok=True)
    return root


def _crm_read_email_attachment(uploaded):
    """Validate an uploaded e-mail attachment and return safe in-memory data."""
    if not uploaded or not uploaded.filename:
        return None
    filename = secure_filename(uploaded.filename)
    extension = os.path.splitext(filename)[1].lower()
    if not filename or extension not in CRM_EMAIL_ATTACHMENT_EXTENSIONS:
        raise ValueError(
            "Format de pièce jointe non accepté. Utilisez une image, un PDF, "
            "un document Word, Excel ou PowerPoint, un CSV ou un fichier texte."
        )
    if len(filename.encode("utf-8")) > 240:
        raise ValueError("Le nom de la pièce jointe est trop long.")
    content = uploaded.stream.read(CRM_EMAIL_ATTACHMENT_MAX_BYTES + 1)
    if not content:
        raise ValueError("La pièce jointe est vide.")
    if len(content) > CRM_EMAIL_ATTACHMENT_MAX_BYTES:
        raise OverflowError("La pièce jointe ne doit pas dépasser 20 Mo.")
    return {
        "filename": filename,
        "content": content,
        "content_type": mimetypes.guess_type(filename)[0] or "application/octet-stream",
    }


def _crm_read_email_attachments(uploaded_files):
    """Validate manual files and enforce the 20 MB limit across the whole e-mail."""
    attachments = []
    total_bytes = 0
    for uploaded in uploaded_files or []:
        attachment = _crm_read_email_attachment(uploaded)
        if not attachment:
            continue
        total_bytes += len(attachment["content"])
        if total_bytes > CRM_EMAIL_ATTACHMENT_MAX_BYTES:
            raise OverflowError(
                "L’ensemble des pièces jointes ne doit pas dépasser 20 Mo."
            )
        attachments.append(attachment)
    return attachments


def _crm_store_email_attachment(uploaded):
    attachment = _crm_read_email_attachment(uploaded)
    if not attachment:
        return None
    attachment_id = str(uuid.uuid4())
    attachment_dir = os.path.join(_crm_email_attachment_root(), attachment_id)
    os.makedirs(attachment_dir, exist_ok=False)
    path = os.path.join(attachment_dir, attachment["filename"])
    try:
        with open(path, "xb") as attachment_file:
            attachment_file.write(attachment["content"])
    except Exception:
        shutil.rmtree(attachment_dir, ignore_errors=True)
        raise
    return {
        "id": attachment_id,
        "nom": attachment["filename"],
        "taille": len(attachment["content"]),
        "type": attachment["content_type"],
    }


def _crm_email_attachment_path(metadata):
    """Resolve stored metadata without allowing a path to escape its private root."""
    if not isinstance(metadata, dict):
        return None
    try:
        attachment_id = str(uuid.UUID(str(metadata.get("id") or "")))
    except (ValueError, TypeError, AttributeError):
        return None
    filename = str(metadata.get("nom") or "")
    if not filename or secure_filename(filename) != filename:
        return None
    root = _crm_email_attachment_root()
    path = os.path.abspath(os.path.join(root, attachment_id, filename))
    if os.path.commonpath((root, path)) != root or not os.path.isfile(path):
        return None
    return path


def _crm_delete_email_attachment(metadata):
    if not isinstance(metadata, dict):
        return
    try:
        attachment_id = str(uuid.UUID(str(metadata.get("id") or "")))
    except (ValueError, TypeError, AttributeError):
        return
    root = _crm_email_attachment_root()
    attachment_dir = os.path.abspath(os.path.join(root, attachment_id))
    if os.path.commonpath((root, attachment_dir)) == root:
        shutil.rmtree(attachment_dir, ignore_errors=True)


def _crm_send_email_html(to_emails, subject, plain_text, html_body,
                         template=None, attachments_paths=None):
    """Send an e-mail with explicit files or the attachment saved on its template."""
    html_body = _crm_refresh_email_signature(html_body, saved=bool(template))
    paths = attachments_paths
    if paths is None and isinstance(template, dict):
        stored_path = _crm_email_attachment_path(template.get("piece_jointe"))
        paths = [stored_path] if stored_path else []
    paths = [path for path in (paths or []) if path]
    # Keep the historical four-argument call when there is no attachment. It
    # remains compatible with existing providers, tests and local overrides.
    if not paths:
        return send_email_html(to_emails, subject, plain_text, html_body)
    return send_email_html(
        to_emails, subject, plain_text, html_body, attachments_paths=paths,
    )


# -------------------------------------------------------------------
# SMS helper
# -------------------------------------------------------------------
TRAINING_BOOKING_SMS = (
    "Bonjour {{ prenom }}, c’est Cassandre d’Intégrale Academy. "
    "J’ai bien reçu votre demande concernant la formation {{ formation }}. "
    "On prend 15 minutes pour en parler de vive voix ? "
    "Choisissez un créneau de 15 min juste ici→ {{ lien_rdv_calendly }}. "
    "Je vous appelle à l’heure choisie. A bientôt !"
)


def _formation_sms_context(formation_code: str) -> dict:
    if is_ssiap3(formation_code):
        formation_code = "SSIAP3"
    config = _abandoned_training_config(formation_code)
    return {
        "formation_name": config.get("formation_name") or PLAN_FORMATIONS.get(formation_code, formation_code or "Formation"),
        "calendly": config.get("calendly") or "https://calendly.com/integraleacademy/apr",
    }


def build_training_information_sms_text(formation_code: str, *, include_phone_booking=True) -> str:
    context = _formation_sms_context(formation_code)
    booking_text = (
        "Je vous invite à réserver un RDV téléphonique avec un membre de notre équipe qui pourra vous renseigner "
        f"et vous présenter en détails notre formation : {context['calendly']}\n"
    ) if include_phone_booking else ""
    return (
        "Bonjour, \n"
        f"Je fais suite à votre demande d’informations concernant notre formation {context['formation_name']}. "
        "Je viens de vous adresser par mail toutes les informations utiles (pensez à vérifier vos courriers indésirables). \n"
        + booking_text
        + "Vous pouvez également nous contacter par téléphone du lundi au vendredi de 09h00 à 17h00 au 04 22 47 07 68. \n"
        "Je vous souhaite une bonne journée, \n"
        "Clément VAILLANT - Directeur Intégrale Academy"
    )


def _normaliser_telephone_sms(value: str) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""

    digits = re.sub(r"\D+", "", raw)
    if len(digits) < 8:
        return ""
    if digits.startswith("00"):
        digits = digits[2:]
    elif digits.startswith("0") and len(digits) == 10:
        digits = f"33{digits[1:]}"

    return digits


_GSM_7_BASIC_CHARACTERS = frozenset(
    "@\u00a3$\u00a5\u00e8\u00e9\u00f9\u00ec\u00f2\u00c7\n\u00d8\u00f8\r\u00c5\u00e5"
    "\u0394_\u03a6\u0393\u039b\u03a9\u03a0\u03a8\u03a3\u0398\u039e"
    "\u00c6\u00e6\u00df\u00c9 !\"#\u00a4%&'()*+,-./"
    "0123456789:;<=>?\u00a1ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    "\u00c4\u00d6\u00d1\u00dc\u00a7\u00bfabcdefghijklmnopqrstuvwxyz\u00e4\u00f6\u00f1\u00fc\u00e0"
)
_GSM_7_EXTENSION_CHARACTERS = frozenset("\f^{}\\[~]|\u20ac")


def _sms_requires_unicode(body: str) -> bool:
    """Return whether Brevo must encode the SMS as Unicode rather than GSM-7."""
    gsm_characters = _GSM_7_BASIC_CHARACTERS | _GSM_7_EXTENSION_CHARACTERS
    return any(character not in gsm_characters for character in str(body or ""))


def send_sms(to_phone: str, body: str) -> bool | None:
    """True means accepted, False a definite rejection, None an unconfirmed delivery."""
    recipient = _normaliser_telephone_sms(to_phone)
    if not recipient:
        print("❌ Erreur envoi SMS Brevo : numéro invalide")
        return False

    api_key = os.getenv("BREVO_API_KEY")
    sender = os.getenv("BREVO_SMS_SENDER", "FORMATION")

    if not api_key or not sender:
        print("❌ Erreur envoi SMS Brevo : configuration incomplète")
        return False

    payload = {
        "sender": sender,
        "recipient": recipient,
        "content": body,
        "type": "transactional",
        "tag": "demande-informations-formations",
        # Brevo otherwise replaces characters outside GSM-7 (notably emojis)
        # with question marks instead of switching encodings automatically.
        "unicodeEnabled": _sms_requires_unicode(body),
    }
    headers = {
        "accept": "application/json",
        "api-key": api_key,
        "content-type": "application/json",
    }

    try:
        response = requests.post(
            "https://api.brevo.com/v3/transactionalSMS/send",
            json=payload,
            headers=headers,
            timeout=10,
        )
        print("BREVO SMS STATUS:", response.status_code)
        print("BREVO SMS RESPONSE:", response.text)
        if response.status_code >= 500 or response.status_code == 408:
            return None
        return 200 <= response.status_code < 300
    except requests.exceptions.ConnectTimeout:
        return False
    except Exception as e:
        print("❌ Erreur envoi SMS Brevo :", e)
        return None


def _deliver_training_information_sms(phone, formation, send):
    return training_information_sms.deliver(
        DATA_FILE, phone, formation, send,
        _load_data_snapshot, _normaliser_telephone_sms,
    )


def _send_training_form_sms(record, fields, prefix):
    phone = fields.get("telephone", "")

    def send_booking_sms():
        recipient = {**fields, "prenom": _crm_format_first_name(fields.get("prenom"))}
        _, body = _training_booking_sms_message(recipient, _load_data_snapshot(), for_delivery=True)
        record[prefix + "sms_body"] = body
        return send_sms(phone, body)

    receipt = _deliver_training_information_sms(phone, fields.get("formation", ""), send_booking_sms)
    record[prefix + "sms_status"] = receipt.status
    stamp = receipt.date.strftime("%d/%m/%Y %H:%M")
    if receipt.status in {"sent", "already_sent"}:
        record[prefix + "sms_sent_at"] = stamp
        record.pop(prefix + "sms_error", None)
        return True
    record[prefix + "sms_error"] = stamp
    return False


def envoyer_sms_demande_infos_formation(record: dict, fields: dict) -> bool:
    return _send_training_form_sms(record, fields, "")


def envoyer_sms_formulaire_formation_abandonne(draft_entry: dict, fields: dict) -> bool:
    if not str(fields.get("formation") or "").strip():
        draft_entry["abandoned_sms_status"] = "waiting_for_course"
        return False
    return _send_training_form_sms(draft_entry, fields, "abandoned_")


CASSANDRE_SIGNATURE_TEXT = "Cassandre MENARD\nResponsable commerciale – Intégrale Academy\n04 22 47 07 68 · cassandre@integraleacademy.com"


def _cassandre_signature():
    return app.jinja_env.get_template("emails/_cassandre_signature.html").render().strip()


def _render_email_template(template_name: str, *, meta_lead=False, show_cpf_badge=True, **kwargs) -> str:
    template_path = os.path.join(app.root_path, "templates", "emails", template_name)
    with open(template_path, "r", encoding="utf-8") as f:
        html = f.read()

    if meta_lead:
        html = re.sub(r"<!-- PUBLIC_PHONE_BOOKING_START -->.*?<!-- PUBLIC_PHONE_BOOKING_END -->",
                      "", html, flags=re.S)
    if "{meta_introduction_html}" in html:
        kwargs.setdefault("meta_introduction_html", "")
        kwargs.setdefault("prominent_phone_booking_html", "")
    if "{academy_wordmark}" in html:
        kwargs["academy_wordmark"] = app.jinja_env.get_template("emails/_academy_wordmark.html").render()
    if "{identity_logos}" in html:
        kwargs["identity_logos"] = app.jinja_env.get_template("emails/_identity_logos.html").render(
            show_cpf_badge=show_cpf_badge,
        )
    if "{cassandre_signature}" in html:
        kwargs["cassandre_signature"] = _cassandre_signature()
    for key, value in kwargs.items():
        html = html.replace("{" + key + "}", str(value))

    return html


def _training_quote_button(url):
    if not url:
        return ""
    return (
        '<p style="margin:0; text-align:center;">'
        f'<a href="{html_module.escape(url, quote=True)}" style="display:inline-block; background:#F4C45A; '
        'color:#111827; text-decoration:none; padding:13px 22px; border-radius:10px; font-weight:bold;">'
        'Télécharger mon devis détaillé</a></p>'
    )


TRAINING_GOOGLE_REVIEWS_URL = "https://www.google.com/maps?cid=14373460169956988061"
TRAINING_GOOGLE_RATING = "4,8"
DESP_VAE_EXPERIENCE = (
    "Vous avez exercé des responsabilités dans la sécurité privée ? "
    "Vous avez été gérant ou gérante d’entreprise, dirigé une agence ou encadré une équipe dans un autre secteur ? "
    "Ces expériences peuvent aussi être prises en compte pour la VAE DESP."
)
DESP_VAE_LIVRET_1 = (
    "Dans le Livret 1, décrivez les missions que vous avez réellement exercées. "
    "Le certificateur examine leur lien avec les compétences du titre DESP pour se prononcer sur la recevabilité de votre demande."
)

# Physical training venues used by the course emails.
TRAINING_VENUES = {
    "cote_azur": {"city": "Puget-sur-Argens", "region": "Côte d’Azur",
                  "address": "Intégrale Academy, 54 chemin du Carreou, 83480 Puget-sur-Argens"},
    "paris": {"city": "Paris", "region": "Île-de-France",
              "address": "Intégrale Academy, 34 rue Poissonnière, 75002 Paris"},
    "auvergne": {"city": "Arpajon-sur-Cère", "region": "Terres d’Auvergne",
                 "address": "Intégrale Academy, 650 route d’Aumont, 15130 Arpajon-sur-Cère"},
}


def _training_email_subject(code, centre="cote_azur"):
    if code == "DESP_VAE":
        return "VAE DESP — commencez votre Livret 1"
    if code == "VTC":
        return "Chauffeur VTC — votre formation et les dates d’examen"
    title = {"APS": "APS", "A3P": "A3P", "SSIAP": "SSIAP 1", "SSIAP2": "SSIAP 2", "SSIAP3": "SSIAP 3", "DESP_INIT": "DESP"}[code]
    city = TRAINING_VENUES[_normalize_centre_code(centre)]["city"]
    if code == "APS":
        return f"Formation APS à {city} — prochaine session"
    return f"Formation {title} à {city} — vos prochaines sessions"


def _next_email_session(labels, selected=""):
    chosen = _match_requested_session(labels, selected)
    if chosen:
        return chosen
    # Some CRM calendars are entered by hand and are not sorted.
    return min(labels, key=lambda label: _session_start_date(label) or datetime.date.max,
               default="Dates à venir prochainement")


def _aps_email_sessions(labels, requested=""):
    """Distinguish the centre’s actual next session from the candidate’s preference."""
    upcoming = sorted(dict.fromkeys(labels), key=lambda label: _session_start_date(label) or datetime.date.max)
    return {
        "next": upcoming[0] if upcoming else _next_email_session([]),
        "others": upcoming[1:],
        "requested": _match_requested_session(upcoming, requested),
    }


def _render_training_email(template_name: str, **context) -> str:
    return app.jinja_env.get_template(f"emails/{template_name}").render(
        google_reviews_url=TRAINING_GOOGLE_REVIEWS_URL,
        google_rating=TRAINING_GOOGLE_RATING, **context,
    )


def build_vae_desp_email_html(prenom, devis_url, *, tuition=3800, abandoned=False):
    deposit = round(tuition * 0.30)
    context = dict(
        prenom=prenom, tuition=_eur_display(tuition),
        vae_experience=DESP_VAE_EXPERIENCE, vae_livret_1=DESP_VAE_LIVRET_1,
        deposit=f"{deposit:,} €".replace(",", " "), balance=f"{tuition - deposit:,} €".replace(",", " "),
    )
    if abandoned:
        return _render_email_template("vae_desp.html", **context, devis_button_html=_training_quote_button(devis_url))
    return _render_training_email("training/vae_desp.html", **context, devis_url=devis_url)


def build_vae_desp_email_plain(prenom, devis_url):
    return (
        f"Bonjour {prenom},\n\n"
        "Je fais suite à votre demande de renseignements concernant notre VAE Dirigeant d’Entreprise de Sécurité Privée (RNCP40385).\n"
        f"{DESP_VAE_EXPERIENCE} {DESP_VAE_LIVRET_1}\n\n"
        "Dossier de présentation : https://www.integraleacademy.com/dossiersfc\n"
        f"Télécharger votre devis détaillé : {devis_url}\n"
        "Démarrer votre VAE : https://gestionstagiaires-r5no.onrender.com/vae-desp\n"
        "Réserver un rendez-vous téléphonique : https://calendly.com/integraleacademy/dirigeant\n\n"
        "Je reste à votre disposition pour tout renseignement complémentaire.\n\n"
        f"{CASSANDRE_SIGNATURE_TEXT}"
    )


def _is_vae_desp_formation(formation_code: str) -> bool:
    return str(formation_code or "").strip() == "DESP_VAE"



ABANDONED_TRAINING_EMAIL_CONFIG = {
    "A3P": {
        "short": "Formation A3P Bodyguard",
        "project_title": "de formation A3P Bodyguard",
        "formation_name": "Agent de Protection Physique des Personnes (A3P – Bodyguard)",
        "about_title": "La formation A3P en quelques mots",
        "about_text": "La formation <strong>A3P – Agent de Protection Physique des Personnes</strong> permet de se former aux métiers de la protection rapprochée, dans le respect de la réglementation française.",
        "about_extra": "Elle prépare à l’obtention de la carte professionnelle délivrée par le <strong>CNAPS</strong> pour exercer légalement dans le domaine de la protection physique des personnes.",
        "learning": [
            "Protection rapprochée et accompagnement de personnes exposées",
            "Préparation, anticipation et sécurisation des déplacements",
            "Gestion des situations sensibles et des comportements à risque",
            "Cadre légal de l’activité de sécurité privée",
            "Posture professionnelle, discrétion et communication",
            "Préparation à l’examen et à la demande de carte professionnelle CNAPS",
        ],
        "highlights": [
            ("✅", "Titre reconnu par l’État", "RNCP38002 — niveau 4"),
            ("👮", "Carte professionnelle CNAPS", "Protection Physique des Personnes"),
            ("🏨", "Hébergement possible", "Solution sur place selon disponibilités"),
        ],
        "calendly": "https://calendly.com/integraleacademy/apr",
    },
    "APS": {
        "short": "Formation APS",
        "project_title": "de formation APS",
        "formation_name": "Agent de Prévention et de Sécurité (APS)",
        "about_title": "La formation APS en quelques mots",
        "about_text": "La formation <strong>APS – Agent de Prévention et de Sécurité</strong> prépare aux missions de surveillance, de prévention et de protection des biens et des personnes.",
        "about_extra": "Elle permet de se préparer à l’exercice réglementé d’agent de sécurité privée et aux démarches liées à la carte professionnelle CNAPS.",
        "learning": [
            "Surveillance générale et prévention des actes de malveillance",
            "Accueil, contrôle d’accès et filtrage",
            "Gestion des conflits et des situations sensibles",
            "Bases juridiques de la sécurité privée",
            "Prévention incendie et secours à personne",
            "Préparation à l’examen APS et à la carte professionnelle CNAPS",
        ],
        "highlights": [
            ("✅", "Formation réglementée", "Accès au métier d’agent de sécurité"),
            ("👮", "Démarches CNAPS", "Accompagnement possible"),
            ("📍", "Sessions régulières", "Selon centres et disponibilités"),
        ],
        "calendly": "https://calendly.com/integraleacademy/aps",
    },
    "SSIAP": {
        "short": "Formation SSIAP 1",
        "project_title": "de formation SSIAP 1",
        "formation_name": "SSIAP 1 – Agent de Service de Sécurité Incendie et d’Assistance à Personnes",
        "about_title": "La formation SSIAP 1 en quelques mots",
        "about_text": "La formation <strong>SSIAP 1</strong> prépare au métier d’agent de sécurité incendie dans les établissements recevant du public et les immeubles de grande hauteur.",
        "about_extra": "Elle prépare au diplôme SSIAP 1 et aux missions de prévention incendie, d’alerte, d’évacuation et d’assistance à personnes.",
        "learning": [
            "Prévention des risques d’incendie",
            "Sensibilisation des occupants aux consignes de sécurité",
            "Intervention face à un début d’incendie",
            "Alerte et accueil des secours",
            "Évacuation du public et assistance aux personnes",
            "Préparation aux épreuves du diplôme SSIAP 1",
        ],
        "highlights": [
            ("🔥", "Diplôme SSIAP 1", "Sécurité incendie en ERP et IGH"),
            ("✅", "Programme réglementé", "67 heures hors examen"),
            ("📍", "Formation en présentiel", "Puget-sur-Argens"),
        ],
        "calendly": SSIAP_BOOKING_URL,
    },
    "SSIAP3": {
        "short": "Formation SSIAP 3", "project_title": "de formation SSIAP 3",
        "formation_name": PLAN_FORMATIONS["SSIAP3"],
        "about_title": "La formation SSIAP 3 en quelques mots",
        "about_text": SECRETARIAT_FORMATIONS["SSIAP3"]["purpose"],
        "about_extra": SECRETARIAT_FORMATIONS["SSIAP3"]["prerequisites"],
        "learning": SECRETARIAT_FORMATIONS["SSIAP3"]["topics"],
        "highlights": [("🎓", "Diplôme SSIAP 3", "Chef de service de sécurité incendie"),
                       ("📍", "Puget-sur-Argens", "216 heures en présentiel hors examen")],
        "calendly": SSIAP3_BOOKING_URL,
    },
    "VTC": {
        "short": "Formation Chauffeur VTC",
        "project_title": "de formation Chauffeur VTC",
        "formation_name": "Chauffeur de transport avec chauffeur (VTC)",
        "about_title": "La formation VTC en quelques mots",
        "about_text": "La formation <strong>VTC</strong> permet de préparer votre projet de chauffeur professionnel avec une organisation flexible combinant théorie à distance et pratique.",
        "about_extra": "Elle vous accompagne sur les compétences attendues à l’examen et sur les démarches nécessaires pour lancer votre activité.",
        "learning": [
            "Réglementation du transport public particulier de personnes",
            "Sécurité routière, relation client et qualité de service",
            "Gestion, développement commercial et préparation d’activité",
            "Préparation à l’examen théorique VTC",
            "Mise en pratique de la conduite professionnelle",
            "Organisation des démarches administratives VTC",
        ],
        "highlights": [
            ("💻", "Théorie en ligne", "Accessible à distance"),
            ("🚗", "Pratique encadrée", "Préparation terrain"),
            ("📄", "Dossier complet", "Programme et démarches"),
        ],
        "calendly": "https://calendly.com/integraleacademy/chauffeurvtc",
    },
    "DESP_INIT": {
        "short": "Formation DESP initial",
        "project_title": "de formation DESP initial",
        "formation_name": "Dirigeant d’Entreprise de Sécurité Privée (DESP – initial)",
        "about_title": "La formation DESP initial en quelques mots",
        "about_text": "La formation <strong>DESP</strong> prépare les futurs dirigeants d’entreprise de sécurité privée à créer, piloter et gérer leur structure conformément à la réglementation.",
        "about_extra": "Elle prépare aux compétences nécessaires pour solliciter l’agrément dirigeant auprès du CNAPS.",
        "learning": [
            "Cadre juridique de la sécurité privée et obligations du dirigeant",
            "Création, gestion et pilotage d’une entreprise de sécurité",
            "Gestion administrative, commerciale et financière",
            "Management des équipes et organisation opérationnelle",
            "Déontologie, contrôle interne et conformité CNAPS",
            "Préparation à l’examen et à l’agrément dirigeant",
        ],
        "highlights": [
            ("✅", "Titre reconnu par l’État", "RNCP40385 — niveau 5"),
            ("🏢", "Projet dirigeant", "Créer ou gérer une société"),
            ("💻", "E-learning + présentiel", "Organisation mixte"),
        ],
        "calendly": "https://calendly.com/integraleacademy/dirigeant",
    },
    "DESP_VAE": {
        "short": "VAE DESP",
        "project_title": "de VAE DESP",
        "formation_name": "VAE Dirigeant d’Entreprise de Sécurité Privée (DESP)",
        "about_title": "La VAE DESP en quelques mots",
        "about_text": "La <strong>VAE DESP</strong> permet de valoriser votre expérience professionnelle pour viser la certification Dirigeant d’Entreprise de Sécurité Privée.",
        "about_extra": "Notre équipe peut vous accompagner dans la constitution du dossier, la formalisation de vos compétences et la préparation du passage devant le jury.",
        "learning": [
            "Analyse de votre expérience et de sa cohérence avec le référentiel",
            "Constitution et structuration du dossier VAE",
            "Mise en valeur des compétences de dirigeant sécurité privée",
            "Préparation à l’entretien avec le jury",
            "Compréhension des attendus réglementaires et CNAPS",
            "Accompagnement méthodologique jusqu’au dépôt du dossier",
        ],
        "highlights": [
            ("✅", "Certification visée", "RNCP40385 — niveau 5"),
            ("📝", "Accompagnement dossier", "Méthode et structuration"),
            ("📞", "Suivi personnalisé", "Échange avec notre équipe"),
        ],
        "calendly": "https://calendly.com/integraleacademy/dirigeant",
    },
}


def _abandoned_training_config(formation_code: str):
    default_label = PLAN_FORMATIONS.get(formation_code, formation_code or "Formation")
    return ABANDONED_TRAINING_EMAIL_CONFIG.get(formation_code) or {
        "short": default_label,
        "project_title": f"de formation {default_label}",
        "formation_name": default_label,
        "about_title": "La formation en quelques mots",
        "about_text": f"Cette formation <strong>{html.escape(default_label)}</strong> répond à un projet professionnel concret et peut faire l’objet d’un accompagnement par notre équipe.",
        "about_extra": "Nous pouvons vous expliquer les objectifs, les prérequis, les dates, le financement et les étapes d’inscription lors d’un échange téléphonique.",
        "learning": [
            "Objectifs et organisation de la formation",
            "Prérequis et conditions d’accès",
            "Dates, lieux et modalités pratiques",
            "Solutions de financement possibles",
            "Étapes d’inscription et documents utiles",
            "Réponses personnalisées à vos questions",
        ],
        "highlights": [
            ("📄", "Dossier complet", "Programme et informations pratiques"),
            ("💶", "Financement", "CPF, France Travail ou personnel"),
            ("📞", "Accompagnement", "Échange avec notre équipe"),
        ],
        "calendly": "https://calendly.com/integraleacademy/apr",
    }


def _highlights_html(items) -> str:
    blocks = []
    for idx, (emoji, title, subtitle) in enumerate(items):
        margin = " margin-top:10px;" if idx else ""
        blocks.append(
            f"""<table width=\"100%\" cellpadding=\"0\" cellspacing=\"0\" style=\"border-collapse:collapse;{margin}\">
        <tr>
          <td style=\"background:#f8fafc; border:1px solid #e5e7eb; border-radius:14px; padding:14px; text-align:center;\">
            <div style=\"font-size:24px;\">{emoji}</div>
            <div style=\"font-weight:bold; margin-top:6px;\">{html.escape(title)}</div>
            <div style=\"font-size:13px; color:#64748b;\">{html.escape(subtitle)}</div>
          </td>
        </tr>
      </table>"""
        )
    return "\n".join(blocks)


def build_abandoned_training_email_html(prenom: str, formation_code: str, devis_url: str = "") -> str:
    config = _abandoned_training_config(formation_code)
    price = _eur_display(PLAN_TARIFS.get(formation_code, 0)) if PLAN_TARIFS.get(formation_code) else "Tarif transmis sur demande"
    learning_items_html = "".join(f"<li>{html.escape(item)}</li>" for item in config["learning"])
    return _render_email_template(
        "abandoned_training.html",
        show_cpf_badge=formation_code in ABANDONED_TRAINING_EMAIL_CONFIG,
        prenom=html.escape(prenom or ""),
        formation_short=html.escape(config["short"]),
        project_title=html.escape(config["project_title"]),
        formation_name=html.escape(config["formation_name"]),
        calendly_url=config["calendly"],
        highlights_html=_highlights_html(config["highlights"]),
        about_title=html.escape(config["about_title"]),
        about_text=config["about_text"],
        about_extra=config["about_extra"],
        learning_items_html=learning_items_html,
        price=price,
    )


def build_abandoned_training_email_plain(prenom: str, formation_code: str, devis_url: str = "") -> str:
    config = _abandoned_training_config(formation_code)
    price = _eur_display(PLAN_TARIFS.get(formation_code, 0)) if PLAN_TARIFS.get(formation_code) else "Tarif transmis sur demande"
    return (
        f"Bonjour {prenom},\n\n"
        f"Vous aviez commencé une demande d’informations concernant notre formation {config['formation_name']}, mais votre demande n’a pas été finalisée.\n\n"
        "Aucun souci : je vous transmets les informations principales et vous propose un échange téléphonique si vous souhaitez avancer plus facilement.\n\n"
        f"Tarif : {price}\n"
        "Dossier de présentation : https://www.integraleacademy.com/dossiersfc\n"
        f"Réserver un rendez-vous téléphonique : {config['calendly']}\n"
        "Identité Numérique La Poste : https://lidentitenumerique.laposte.fr\n\n"
        "Vous pouvez répondre directement à ce mail.\n\n"
        f"{CASSANDRE_SIGNATURE_TEXT}\n"
    )



def _abandoned_training_email_content(prenom: str, formation_code: str, devis_url: str = ""):
    if _is_vae_desp_formation(formation_code):
        return (
            "📝 VAE – Dirigeant d’Entreprise de Sécurité Privée (RNCP40385)",
            build_vae_desp_email_plain(prenom, devis_url),
            build_vae_desp_email_html(prenom, devis_url, abandoned=True),
        )

    config = _abandoned_training_config(formation_code)
    return (
        f"Votre demande d'informations - {config['short']}",
        build_abandoned_training_email_plain(prenom, formation_code, devis_url),
        build_abandoned_training_email_html(prenom, formation_code, devis_url),
    )


def envoyer_mail_formulaire_formation_abandonne(draft_entry: dict, fields: dict) -> bool:
    formation_code = fields.get("formation", "")
    prenom = fields.get("prenom", "")
    subject, plain, html_body = _abandoned_training_email_content(prenom, formation_code)
    ok = send_email_html(fields.get("mail"), subject, plain, html_body)
    now_str = datetime.datetime.now(pytz.timezone("Europe/Paris")).strftime("%d/%m/%Y %H:%M")
    if ok:
        draft_entry["abandoned_mail_sent_at"] = now_str
        draft_entry["abandoned_mail_subject"] = subject
    else:
        draft_entry["abandoned_mail_error"] = now_str
    return ok


def _fields_formulaire_abandonne_depuis_demande(demande: dict) -> dict:
    try:
        parsed = json.loads(demande.get("details", "{}"))
        fields = parsed if isinstance(parsed, dict) else {}
    except Exception:
        fields = {}

    return {
        **fields,
        "nom": fields.get("nom") or demande.get("nom", ""),
        "prenom": fields.get("prenom") or demande.get("prenom", ""),
        "mail": fields.get("mail") or demande.get("mail", ""),
        "telephone": fields.get("telephone") or demande.get("telephone", ""),
    }


def _envoyer_mail_formulaire_abandonne_depuis_demande(demande: dict, fields: dict) -> bool:
    token_plan = demande.get("token_plan")
    if not token_plan:
        token_plan = uuid.uuid4().hex
        demande["token_plan"] = token_plan

    devis_url = url_for("plan_public", token=token_plan, _external=True)
    formation_code = fields.get("formation", "")
    prenom = fields.get("prenom", "")
    subject, plain, html_body = _abandoned_training_email_content(prenom, formation_code, devis_url)
    ok = send_email_html(fields.get("mail"), subject, plain, html_body)
    now_str = datetime.datetime.now(pytz.timezone("Europe/Paris")).strftime("%d/%m/%Y %H:%M")
    if ok:
        demande["abandoned_mail_sent_at"] = now_str
        demande["abandoned_mail_subject"] = subject
    else:
        demande["abandoned_mail_error"] = now_str
    return ok


def _crm_create_or_match_abandoned_form_contact(data, record, fields, now_str):
    """Create one internal CRM lead for an eligible abandoned public form."""
    external_id = str(record.get("form_id") or record.get("id") or "").strip()
    if not external_id or not _has_required_abandoned_form_contact_fields(fields):
        return None

    existing_request = next((
        item for item in data.get("crm_inbound_requests", [])
        if item.get("source") == ABANDONED_DEMANDE_SOURCE
        and item.get("external_id") == external_id
    ), None)
    formation_key = str(fields.get("formation") or "").strip()
    formation = {
        "DESP_INIT": "DESP", "DESP_VAE": "DESP", "SSIAP": "SSIAP 1", "SSIAP2": "SSIAP 2", "SSIAP3": "SSIAP 3",
        "VTC": "Chauffeur VTC",
    }.get(formation_key, formation_key)
    centre_key = str(fields.get("centre") or "").strip()
    lieu = {
        "paris": "Paris", "cote_azur": "Côte d’Azur",
        "auvergne": "Auvergne", "aurillac": "Auvergne",
    }.get(centre_key, centre_key)
    tracking = _crm_google_ads_tracking_fields(fields)
    identifier_type, identifier = _crm_information_request_google_ads_identifier(fields)
    now = _crm_now()
    contact = {
        "id": str(uuid.uuid4()),
        "prenom": _crm_format_first_name(fields.get("prenom")),
        "nom": _crm_format_last_name(fields.get("nom")),
        "telephone": str(fields.get("telephone") or "").strip(),
        "mail": str(fields.get("mail") or "").strip(),
        "formation": formation, "lieu": lieu, "statut": "Nouveaux",
        "dates_formation": str(fields.get("dates") or "").strip(),
        "cpf": str(fields.get("cpf_consulte") or "").strip(),
        "cpf_montant": normalize_cpf_amount(fields.get("cpf_montant")),
        "carte_pro": str(fields.get("cnaps_ok") or "").strip(),
        "titre_sejour": str(fields.get("titre_sejour") or "").strip(),
        "garde_vue": str(fields.get("garde_vue") or "").strip(),
        "antecedents": str(fields.get("garde_vue") or "").strip(),
        "desp_type": "VAE" if formation_key == "DESP_VAE" else (
            "INITIAL" if formation_key == "DESP_INIT" else ""
        ),
        "identite_creation": str(fields.get("identite_numerique") or "").strip(),
        "identite_ok": "",
        "financement_ft": str(fields.get("france_travail") or "").strip(),
        "statut_demande_financement_ft": "", "montant_accorde_ft": "",
        "financement_perso_possible": str(fields.get("ft_refus_ok") or "").strip(),
        "refus_ft_perso": str(fields.get("ft_refus_ok") or "").strip(),
        "reste_a_charge_perso": str(fields.get("financement_perso") or "").strip(),
        "inscrit_ft": "", "commentaires": "", "relance_date": "",
        "origine": ABANDONED_FORM_LABEL,
        "gclid": tracking["gclid"], "wbraid": tracking["wbraid"],
        "gbraid": tracking["gbraid"],
        "google_ads_identifier": identifier,
        "google_ads_identifier_type": identifier_type,
        "created_at": now, "updated_at": now, "activities": [],
        "source": ABANDONED_DEMANDE_SOURCE,
        "source_form_id": external_id,
        "formulaire": dict(fields),
        "source_history": [{
            "origin": ABANDONED_FORM_LABEL,
            "source": ABANDONED_DEMANDE_SOURCE,
            "external_id": external_id,
            "date": now,
        }],
    }
    detail = " · ".join(filter(None, [
        f"Formation : {formation}" if formation else "",
        f"Lieu : {lieu}" if lieu else "",
        f"Session : {contact['dates_formation']}" if contact["dates_formation"] else "",
    ])) or "Coordonnées complètes enregistrées."
    _crm_activity(
        contact, "creation", "Formulaire abandonné détecté", detail,
    )
    matched, inbound, created = find_or_create_crm_contact(
        data, fields, ABANDONED_DEMANDE_SOURCE,
        proposed_contact=contact, external_id=external_id,
    )
    if matched and not created and not existing_request:
        _crm_activity(
            matched, "inbound_request", "Formulaire abandonné détecté", detail,
        )
        _crm_record_origin(
            matched,
            ABANDONED_FORM_LABEL,
            source=ABANDONED_DEMANDE_SOURCE,
            external_id=external_id,
            date=now,
        )
    if matched:
        record["crm_abandoned_contact_id"] = matched.get("id")
        record["crm_abandoned_created_at"] = (
            record.get("crm_abandoned_created_at") or now_str
        )
    elif inbound:
        record["crm_abandoned_review_id"] = inbound.get("id")
        record["crm_abandoned_review_at"] = (
            record.get("crm_abandoned_review_at") or now_str
        )
    return matched


def _declencher_relance_formulaire_abandonne(
    data: dict, record: dict, fields: dict, now_str: str,
) -> dict:
    result = {"crm": False, "salesforce": False, "mail": False, "sms": False, "skipped": False}
    if not _has_required_abandoned_form_contact_fields(fields):
        result["skipped"] = True
        record["abandoned_automation_skipped_at"] = now_str
        record["abandoned_automation_skip_reason"] = "Coordonnées incomplètes"
        return result

    try:
        result["crm"] = bool(
            _crm_create_or_match_abandoned_form_contact(data, record, fields, now_str)
        )
        record.pop("crm_abandoned_error", None)
    except Exception as exc:
        record["crm_abandoned_error"] = f"{now_str} · {exc}"

    if not record.get("salesforce_abandoned_sent_at"):
        try:
            creer_piste_salesforce(_abandoned_training_form_salesforce_payload(fields))
            record["salesforce_abandoned_sent_at"] = now_str
            record["salesforce_abandoned_status"] = ABANDONED_FORM_LABEL
            result["salesforce"] = True
        except Exception as exc:
            record["salesforce_abandoned_error"] = f"{now_str} · {exc}"

    if not record.get("abandoned_mail_sent_at"):
        try:
            result["mail"] = envoyer_mail_formulaire_formation_abandonne(record, fields)
        except Exception as exc:
            record["abandoned_mail_error"] = f"{now_str} · {exc}"

    if not record.get("abandoned_sms_sent_at") and record.get("abandoned_sms_status") != "unconfirmed":
        try:
            result["sms"] = envoyer_sms_formulaire_formation_abandonne(record, fields)
        except Exception as exc:
            record["abandoned_sms_error"] = f"{now_str} · {exc}"

    record["auto_abandoned_sent_at"] = record.get("auto_abandoned_sent_at") or now_str
    record["abandoned_automation_status"] = "Relance automatique déclenchée"
    return result


def _parse_datetime_paris(value: str):
    try:
        return datetime.datetime.strptime(str(value or ""), "%d/%m/%Y %H:%M")
    except (TypeError, ValueError):
        return None


def _delai_relance_formulaire_abandonne_minutes() -> int:
    try:
        return max(1, int(os.getenv("ABANDONED_FORM_AUTO_RELAUNCH_DELAY_MINUTES", "15")))
    except (TypeError, ValueError):
        return 15


def _formulaire_abandonne_doit_declencher_relance(record: dict, now_dt=None) -> bool:
    if not isinstance(record, dict):
        return False

    fields = record.get("fields") or {}
    if not _has_required_abandoned_form_contact_fields(fields):
        return False

    if (
        (record.get("crm_abandoned_contact_id") or record.get("crm_abandoned_review_id"))
        and record.get("salesforce_abandoned_sent_at")
        and record.get("abandoned_mail_sent_at")
        and (record.get("abandoned_sms_sent_at") or record.get("abandoned_sms_status") == "unconfirmed"
             or (record.get("abandoned_sms_status") == "waiting_for_course" and not fields.get("formation")))
    ):
        return False

    if record.get("abandoned_at") or record.get("abandoned_status") == ABANDONED_FORM_LABEL:
        return True

    last_update = _parse_datetime_paris(record.get("updated_at") or record.get("created_at"))
    if not last_update:
        return False

    now_dt = now_dt or datetime.datetime.now(pytz.timezone("Europe/Paris")).replace(tzinfo=None)
    age = now_dt - last_update
    return age >= datetime.timedelta(minutes=_delai_relance_formulaire_abandonne_minutes())


def _declencher_relances_formulaires_abandonnes_eligibles(data: dict) -> bool:
    now_dt = datetime.datetime.now(pytz.timezone("Europe/Paris")).replace(tzinfo=None)
    now_str = now_dt.strftime("%d/%m/%Y %H:%M")
    changed = False

    for draft in data.get("formulaires_abandonnes", []):
        if not _formulaire_abandonne_doit_declencher_relance(draft, now_dt):
            continue

        draft["abandoned_at"] = draft.get("abandoned_at") or now_str
        draft["abandoned_status"] = ABANDONED_FORM_LABEL
        draft["auto_abandoned_trigger_reason"] = (
            "Formulaire abandonné détecté automatiquement après inactivité"
        )
        _declencher_relance_formulaire_abandonne(data, draft, draft.get("fields") or {}, now_str)
        changed = True

    return changed

def _format_selected_session_date(dates_txt: str) -> str:
    if not dates_txt:
        return ""
    return dates_txt.strip().replace(" - examen le ", " — examen le ")

def _upcoming_session_labels(centre_code, formation_code, data_store=None, today=None):
    sessions = get_upcoming_formation_sessions(data_store, today=today)
    centre = _normalize_centre_code(centre_code)
    rows = sessions.get(centre, {}).get(formation_code, [])
    labels = [
        _format_selected_session_date(row.get("label"))
        for row in rows
        if isinstance(row, dict) and (row.get("label") or "").strip()
    ]
    if formation_code in {"APS", "SSIAP", "SSIAP3"} and app.config["CRM_USE_PUBLIC_CALENDAR"]:
        today = today or datetime.datetime.now(pytz.timezone("Europe/Paris")).date()
        published = crm_public_sessions.email_session_labels(centre, formation_code, labels, today, _session_date_range)
        catalogue = crm_managed_sessions.read()
        if catalogue == []:
            return published
        candidates = {centre: {formation_code: [{"label": label} for label in published]}}
        merged = crm_managed_sessions.options(catalogue, candidates, _session_date_range)
        return list(dict.fromkeys(
            row["label"] + (f" — examen le {crm_managed_sessions.french(row['date_examen'])}" if row.get("date_examen") and "examen" not in row["label"].lower() else "")
            for row in merged.get(centre, {}).get(formation_code, []) if not row.get("full")
            and (_session_start_date(row["label"]) or today) >= today
        ))
    return [_format_selected_session_date(row["label"]) for row in rows if row.get("label") and not row.get("full")]


def _match_requested_session(labels, selected):
    chosen = _format_selected_session_date(selected)
    if chosen and chosen not in labels:
        period = _session_date_range(chosen)
        matches = [label for label in labels if period[0] and _session_date_range(label) == period]
        if len(matches) == 1:
            return matches[0]
        if crm_managed_sessions.read() != []:
            return ""
    return chosen


def _format_upcoming_sessions_for_email(
    centre_code: str, formation_code: str, data_store=None, today=None, *, selected="", labels=None,
) -> str:
    if labels is None:
        labels = _upcoming_session_labels(centre_code, formation_code, data_store, today)
    chosen = _match_requested_session(labels, selected)
    selected_note = ""
    if chosen and chosen not in labels:
        selected_note = f"<p>Session demandée : <strong>{html_module.escape(chosen)}</strong></p>"
    if not labels:
        return selected_note + '<p style="margin:0 0 6px 0;">📅 <strong>Dates à venir prochainement</strong></p>'
    items = "".join(
        f'<li style="margin:0 0 6px 0;"><strong>{html_module.escape(label)}{" (session demandée)" if label == chosen else ""}</strong></li>'
        for label in labels
    )
    return selected_note + f'<ul style="margin:0 0 8px 18px; padding:0;">{items}</ul>'


def _normalize_centre_code(centre_code: str) -> str:
    normalized = str(centre_code or "").strip().lower()
    aliases = {
        "cote_azur": "cote_azur",
        "cote d'azur": "cote_azur",
        "côte d'azur": "cote_azur",
        "paca": "cote_azur",
        "nice": "cote_azur",
        "auvergne": "auvergne",
        "clermont": "auvergne",
        "clermont-ferrand": "auvergne",
        "paris": "paris",
        "idf": "paris",
        "ile-de-france": "paris",
        "île-de-france": "paris",
    }
    return aliases.get(normalized, "cote_azur")


def _centre_label_and_address(centre_code: str):
    centre_code = _normalize_centre_code(centre_code)
    centres = {
        "cote_azur": (
            "Intégrale Academy Côte d’Azur",
            "54 chemin du Carreou — 83480 PUGET SUR ARGENS (Var)",
        ),
        "auvergne": (
            "Intégrale Academy Terres d’Auvergne",
            "650 route d'Aumont — 15130 Arpajon-sur-Cère",
        ),
        "paris": (
            "Intégrale Academy Paris",
            "34 rue Poissonnière — 75002 Paris",
        ),
    }
    return centres.get(
        centre_code,
        (
            "Intégrale Academy Côte d’Azur",
            "54 chemin du Carreou — 83480 PUGET SUR ARGENS (Var)",
        ),
    )


def _centre_legal_block(centre_code: str) -> str:
    centre_code = _normalize_centre_code(centre_code)
    if centre_code == "paris":
        return (
            "SASU Intégrale Sécurité Formations\n"
            "34 rue Poissonnière\n"
            "75002 Paris\n"
            "Immatriculée au Registre des commerces et des sociétés RCS 840899884\n"
            "NDA n°93830600283\n"
            "Autorisation CNAPS FOR-083-2027-02-08-20200755135\n"
            "Certification Nationale Qualité QUALIOPI n°03169 délivrée par SGS en date du 21/10/2024 - "
            "La certification qualité a été délivrée au titre de la ou des catégories d’actions suivantes : "
            "actions de formation, actions de formation en apprentissage."
        )

    return (
        "SASU Intégrale Sécurité Formations\n"
        "Siège social : 54 chemin du Carreou\n"
        "83480 PUGET SUR ARGENS\n"
        "Immatriculée au Registre du commerce et des sociétés de Fréjus RCS 840899884\n"
        "NDA n°93830600283\n"
        "Autorisation CNAPS FOR-083-2027-02-08-20200755135\n"
        "Certification Nationale Qualité QUALIOPI n°03169 délivrée par SGS en date du 21/10/2024 - "
        "La certification qualité a été délivrée au titre de la ou des catégories d’actions suivantes : "
        "actions de formation, actions de formation en apprentissage."
    )


def build_a3p_email_html(
    prenom: str, dates_txt: str, centre_code: str, devis_url: str, data_store=None,
    *, include_phone_booking=True, prominent_phone_booking=False, tuition=4200, lodging=300,
):
    centre_label, _ = _centre_label_and_address(centre_code)
    centre_display = centre_label.replace("Intégrale Academy ", "")
    labels = _upcoming_session_labels(centre_code, "A3P", data_store)
    session_html = _format_upcoming_sessions_for_email(centre_code, "A3P", selected=dates_txt, labels=labels)
    context = dict(
        prenom=prenom, centre_display=centre_display, tuition=_eur_display(tuition),
        lodging=_eur_display(lodging), session_html=session_html,
        summary_date=_next_email_session(labels, dates_txt), summary_place=TRAINING_VENUES[_normalize_centre_code(centre_code)]["city"],
    )
    return _render_training_email(
        "training/a3p.html", **context, devis_url=devis_url,
        include_phone_booking=include_phone_booking and not prominent_phone_booking,
        prominent_phone_booking_html=(
            _meta_booking_content({"formation": "A3P"}, html=True)
            if prominent_phone_booking and include_phone_booking else ""
        ),
    )


def _a3p_information_email_content(
    prenom: str, dates_txt: str, centre_code: str, devis_url: str, data_store=None,
    *, include_phone_booking=True, prominent_phone_booking=False, tuition=4200, lodging=300,
):
    """Return the A3P message shared by the public form and META leads."""
    session_date = _match_requested_session(_upcoming_session_labels(centre_code, "A3P", data_store), dates_txt)
    centre_label, centre_address = _centre_label_and_address(centre_code)
    booking_text = (
        "Réserver un rendez-vous téléphonique : https://calendly.com/integraleacademy/apr\n\n"
    ) if include_phone_booking else ""
    prominent_booking_text = (
        "\nVOTRE RENDEZ-VOUS TÉLÉPHONIQUE\n"
        "Nous vous invitons à réserver un rendez-vous téléphonique avec un membre de notre équipe. "
        "Il vous présentera en détail notre formation et répondra à toutes vos questions.\n"
        "Réserver un rendez-vous téléphonique : https://calendly.com/integraleacademy/apr\n"
        "Choisissez le créneau qui vous convient.\n\n"
    ) if include_phone_booking and prominent_phone_booking else ""
    plain = (
        f"Bonjour {prenom},\n\n"
        "Je fais suite à votre demande de renseignements concernant notre formation Agent de Protection Physique des Personnes (A3P – Bodyguard), titre reconnu par l’État (RNCP38002 – niveau 4).\n"
        + prominent_booking_text
        + "Cette formation permet d’acquérir toutes les compétences nécessaires pour intervenir en tant que garde du corps, dans le respect strict de la réglementation française. Elle prépare également à l’obtention de la carte professionnelle Agent de protection physique des personnes délivrée par le CNAPS (Ministère de l'intérieur).\n\n"
        "Durée et organisation : 328 heures de formation.\n"
        + (f"Session : {session_date}\n" if session_date else "")
        + f"Lieu : {centre_label} — {centre_address}\n\n"
        f"Tarif : {tuition} € TTC (financement possible via CPF).\n"
        "Identité Numérique La Poste requise pour le CPF.\n"
        f"Hébergement possible : {lodging} € TTC pour toute la formation.\n\n"
        "Dossier de présentation : https://www.integraleacademy.com/dossiersfc\n"
        + (booking_text if not prominent_phone_booking else "")
        + "Je reste à votre disposition pour toute information complémentaire.\n\n"
        f"{CASSANDRE_SIGNATURE_TEXT}"
    )
    if prominent_phone_booking:
        plain += f"\n\nAvis Google · {TRAINING_GOOGLE_RATING}/5 — Lire les avis sur Google : {TRAINING_GOOGLE_REVIEWS_URL}"
    return (
        _training_email_subject("A3P", centre_code),
        plain,
        build_a3p_email_html(
            prenom, dates_txt, centre_code, devis_url, data_store,
            include_phone_booking=include_phone_booking,
            prominent_phone_booking=prominent_phone_booking, tuition=tuition, lodging=lodging,
        ),
    )





def build_aps_email_html(prenom: str, dates_txt: str, centre_code: str, devis_url: str, data_store=None, *, tuition=1650):
    centre_label, centre_address = _centre_label_and_address(centre_code)
    labels = _upcoming_session_labels(centre_code, "APS", data_store)
    sessions = _aps_email_sessions(labels, dates_txt)
    return _render_training_email(
        "training/aps.html",
        prenom=prenom, tuition=_eur_display(tuition),
        aps_sessions=sessions, summary_date=sessions["next"],
        summary_place=TRAINING_VENUES[_normalize_centre_code(centre_code)]["city"],
        centre_label=centre_label,
        centre_address=centre_address,
        devis_url=devis_url,
    )





def _ssiap_first_aid_note(certificate, formula):
    if formula == "ssiap-1-sst":
        return "Votre formule inclut la formation SST avant le parcours SSIAP 1."
    if certificate == "NON":
        return "Un certificat SST valide ou un PSC1 de moins de 2 ans reste requis."
    return "Tarif applicable avec un certificat SST valide ou un PSC1 de moins de 2 ans."


def build_ssiap1_email_html(
    prenom: str,
    dates_txt: str,
    centre_code: str,
    devis_url: str,
    ssiap_secourisme_valide: str,
    data_store=None, *, tuition=None, formula=None,
):
    centre_label, centre_address = _centre_label_and_address(centre_code)
    tarif = tuition if tuition is not None else get_formation_tarif(
        "SSIAP",
        {"ssiap_secourisme_valide": ssiap_secourisme_valide},
    )
    labels = _upcoming_session_labels(centre_code, "SSIAP", data_store)
    session_html = _format_upcoming_sessions_for_email(centre_code, "SSIAP", selected=dates_txt, labels=labels)
    secourisme_info = _ssiap_first_aid_note(ssiap_secourisme_valide, formula)
    return _render_training_email(
        "training/ssiap1.html",
        prenom=prenom or "",
        session_html=session_html, summary_date=_next_email_session(labels, dates_txt),
        summary_place=TRAINING_VENUES[_normalize_centre_code(centre_code)]["city"],
        centre_label=centre_label,
        centre_address=centre_address,
        tarif_display=_eur_display(tarif),
        secourisme_info=secourisme_info,
        devis_url=devis_url,
    )



def _ssiap3_information_email(prenom, dates, centre, devis_url, data_store):
    course = SECRETARIAT_FORMATIONS["SSIAP3"]
    centre_label, address = _centre_label_and_address(centre)
    labels = _upcoming_session_labels(centre, "SSIAP3", data_store)
    dates = _match_requested_session(labels, dates)
    tariff = course["price"]
    plain = "\n".join(filter(None, (
        f"Bonjour {prenom},", f"Voici les informations sur la formation {course['label']}.",
        f"{course['duration']} en présentiel. {centre_label} — {address}.",
        f"Session demandée : {dates}" if dates else "",
        "Prochaines sessions" if labels else "", *labels,
        f"Tarif : {tariff}.", f"Prérequis : {course['prerequisites']}",
        f"Programme : {course['dossier_url']}", f"Votre devis : {devis_url}" if devis_url else "",
        f"Réserver un rendez-vous téléphonique : {course['calendly']}",
        "Contact : 04 22 47 07 68", CASSANDRE_SIGNATURE_TEXT,
    )))
    body = _render_training_email(
        "training/ssiap3.html", prenom=prenom, course=course, tarif_display=tariff, centre_label=centre_label,
        centre_address=address, devis_url=devis_url, summary_date=_next_email_session(labels, dates),
        summary_place=TRAINING_VENUES[_normalize_centre_code(centre)]["city"],
        session_html=_format_upcoming_sessions_for_email(centre, "SSIAP3", selected=dates, labels=labels),
    )
    return _training_email_subject("SSIAP3", centre), plain, body


def build_vtc_email_html(prenom: str, centre_code: str, devis_url: str):
    return _render_training_email(
        "training/vtc.html", prenom=prenom, devis_url=devis_url,
        planning_url=f"{PUBLIC_CATALOGUE}/planning", tuition=_eur_display(get_formation_tarif("VTC")),
    )





def _desp_email_centres(codes, data_store=None, selected=""):
    """Keep each requested centre, its venue and its current sessions together."""
    calendar = get_upcoming_formation_sessions(data_store)
    centres = []
    for code in codes:
        rows = calendar.get(code, {}).get("DESP_INIT", [])
        sessions = []
        for row in rows:
            label = _format_selected_session_date(row.get("label"))
            if not label:
                continue
            # Keep any unstructured date label intact. Move a recognisable
            # parenthetical detail to its own line without changing its contents.
            period, _, detail = label.partition(" (")
            exam = str(row.get("date_examen") or "").strip()
            if exam and "examen" not in label.casefold():
                try:
                    exam = datetime.date.fromisoformat(exam).strftime("%d/%m/%Y")
                except ValueError:
                    pass
            else:
                exam = ""
            if detail.endswith(")"):
                detail = detail[:-1]
                detail = detail[:1].upper() + detail[1:]
            elif detail:
                detail = "(" + detail
            sessions.append({"label": label, "period": period, "detail": detail, "exam": exam})
        labels = [session["label"] for session in sessions]
        # A date on an undecided lead does not identify the training venue.
        chosen = _match_requested_session(labels, selected) if len(codes) == 1 else ""
        centres.append({
            **TRAINING_VENUES[code], "code": code, "sessions": sessions, "selected": chosen,
            "next_date": _next_email_session(labels, chosen),
            "unlisted": chosen if chosen and chosen not in labels else "",
        })
    return centres


def build_desp_init_email_html(
    prenom: str, dates_txt: str, centre_code: str, devis_url: str, data_store=None, *, tuition=4300,
):
    centres = _desp_email_centres([_normalize_centre_code(centre_code)], data_store, dates_txt)
    return _render_training_email(
        "training/desp_init.html", prenom=prenom, tuition=_eur_display(tuition), centres=centres, devis_url=devis_url,
    )



# --------------- Auth helpers ---------------
def login_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if not session.get("user_email"):
            return redirect(url_for("login", next=request.path))
        return f(*args, **kwargs)
    wrapper._login_required = True
    return wrapper

def current_user():
    # retourne dict utilisateur (email, name, role) ou None
    ue = session.get("user_email")
    if not ue: 
        return None
    internal = USERS.get(ue.lower())
    if internal:
        return internal
    external = crm_external_access.find_user(ue.lower(), DATA_FILE)
    if (not external or session.get("external_session_version")
            != external.get("session_version")):
        return None
    return {key: value for key, value in external.items() if key != "password_hash"}


def can_manage_admin_devis_rappels():
    """Réserve la gestion des rappels à l'administrateur."""
    user = current_user()
    if not user:
        return False
    return user.get("role") == "admin"


# -------------------------------------------------------------------
# Emails (admin, accusé, confirmation)
# -------------------------------------------------------------------
def envoyer_mail_admin(demande):
    sujet = f"🆕 Nouvelle demande stagiaire — {demande['motif']}"
    plain = (
        "🆕 Nouvelle demande reçue :\n\n"
        f"👤 Nom: {demande['nom']}\n"
        f"👤 Prénom: {demande['prenom']}\n"
        f"📞 Téléphone: {demande['telephone']}\n"
        f"✉️ Email: {demande['mail']}\n"
        f"📌 Motif: {demande['motif']}\n"
        f"📝 Détails: {demande['details']}\n"
        f"📅 Date: {demande['date']}\n"
    )
    if demande.get("justificatif"):
        plain += f"📎 Justificatif: {url_for('download_file', filename=demande['justificatif'], _external=True)}\n"

    rows = f"""
      <tr><td style="padding:6px 8px;color:#555;width:150px;">👤 Nom</td>
          <td style="padding:6px 8px;"><strong>{demande['nom']}</strong></td></tr>
      <tr><td style="padding:6px 8px;color:#555;width:150px;">👤 Prénom</td>
          <td style="padding:6px 8px;"><strong>{demande['prenom']}</strong></td></tr>
      <tr><td style="padding:6px 8px;color:#555;width:150px;">📞 Téléphone</td>
          <td style="padding:6px 8px;">{demande['telephone']}</td></tr>
      <tr><td style="padding:6px 8px;color:#555;width:150px;">✉️ Email</td>
          <td style="padding:6px 8px;">{demande['mail']}</td></tr>
      <tr><td style="padding:6px 8px;color:#555;width:150px;">📌 Motif</td>
          <td style="padding:6px 8px;">{demande['motif']}</td></tr>
      <tr><td style="padding:6px 8px;color:#555;width:150px;">📝 Détails</td>
          <td style="padding:6px 8px;">{demande['details']}</td></tr>
      <tr><td style="padding:6px 8px;color:#555;width:150px;">📅 Date</td>
          <td style="padding:6px 8px;">{demande['date']}</td></tr>
    """
    if demande.get("justificatif"):
        link = url_for('download_file', filename=demande['justificatif'], _external=True)
        rows += f"""<tr><td style="padding:6px 8px;color:#555;width:150px;">📎 Justificatif</td>
                      <td style="padding:6px 8px;">
                        <a href="{link}" style="color:#0d6efd;text-decoration:none;">Télécharger</a>
                      </td></tr>"""

    html = _wrap_html(
        '<h1 style="margin:0 0 12px;font-size:20px;">🆕 Nouvelle demande stagiaire</h1>',
        f"""
        <p style="margin:0 0 12px;">Une nouvelle demande a été soumise sur le site.</p>
        <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse;font-size:14px;">
          {rows}
        </table>
        """
    )
    send_email_html("elsaduq83@gmail.com, ecole@integraleacademy.com", sujet, plain, html)



def envoyer_mail_formulaire_rappel_admin(callback_data):
    sujet = "Formulaire Demoiselles du Téléphone"
    plain = (
        "Formulaire Demoiselles du Téléphone :\n\n"
        f"Nom: {callback_data.get('nom', '')}\n"
        f"Prénom: {callback_data.get('prenom', '')}\n"
        f"Email: {callback_data.get('mail', '')}\n"
        f"Téléphone: {callback_data.get('telephone', '')}\n"
        f"Objet de l'appel: {callback_data.get('objet_appel', '')}\n"
        f"Créneau de rappel: {callback_data.get('creneau_rappel', '')}\n"
    )

    rows = f"""
      <tr><td style="padding:6px 8px;color:#555;width:170px;">Nom</td><td style="padding:6px 8px;"><strong>{callback_data.get('nom', '')}</strong></td></tr>
      <tr><td style="padding:6px 8px;color:#555;">Prénom</td><td style="padding:6px 8px;"><strong>{callback_data.get('prenom', '')}</strong></td></tr>
      <tr><td style="padding:6px 8px;color:#555;">Email</td><td style="padding:6px 8px;">{callback_data.get('mail', '')}</td></tr>
      <tr><td style="padding:6px 8px;color:#555;">Téléphone</td><td style="padding:6px 8px;">{callback_data.get('telephone', '')}</td></tr>
      <tr><td style="padding:6px 8px;color:#555;">Objet de l'appel</td><td style="padding:6px 8px;white-space:pre-wrap;">{callback_data.get('objet_appel', '')}</td></tr>
      <tr><td style="padding:6px 8px;color:#555;">Créneau de rappel</td><td style="padding:6px 8px;">{callback_data.get('creneau_rappel', '')}</td></tr>
    """
    html = _wrap_html(
        '<h1 style="margin:0 0 12px;font-size:20px;">Formulaire Demoiselles du Téléphone</h1>',
        f"""
        <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse;font-size:14px;">
          {rows}
        </table>
        """
    )
    send_email_html("cassandre@integraleacademy.com", sujet, plain, html)
def envoyer_mail_accuse(demande):
    sujet = "📩 Accusé de réception — Intégrale Academy"
    plain = (
        f"Bonjour {demande['prenom']},\n\n"
        "📩 Nous avons bien reçu votre demande.\n"
        "⏳ Elle sera traitée dans les meilleurs délais.\n"
        "✅ Vous recevrez un mail lorsque votre demande aura été traitée.\n\n"
        "🙏 Merci de votre confiance,\n"
        "L'équipe Intégrale Academy\n"
    )
    html = _wrap_html(
        '<h1 style="margin:0 0 12px;font-size:20px;">📩 Accusé de réception</h1>',
        f"""
        <p>Bonjour <strong>{demande['prenom']}</strong>,</p>
        <p>📩 Nous avons bien reçu votre demande.</p>
        <p>⏳ Elle sera traitée dans les meilleurs délais.</p>
        <p style="margin:0">✅ Vous recevrez un mail lorsque votre demande aura été traitée.</p>
        <p style="margin:16px 0 0;">🙏 Merci de votre confiance,<br>L'équipe Intégrale Academy</p>
        """
    )
    send_email_html(demande["mail"], sujet, plain, html)

def envoyer_mail_confirmation(demande):
    sujet = "✅ Votre demande a été traitée — Intégrale Academy"
    repondre_url = url_for("repondre", demande_id=demande["id"], _external=True)

    plain = (
        f"Bonjour {demande['prenom']},\n\n"
        "✅ Votre demande a été traitée.\n\n"
        f"Motif : {demande['motif']}\n"
        f"Détails : {demande['details']}\n"
        f"✍️ Notre réponse : {demande.get('commentaire') or 'Aucun commentaire ajouté.'}\n"
        f"{'Des pièces jointes sont incluses.' if demande.get('pieces_jointes') else ''}\n\n"
        f"👉 Pour répondre, cliquez ici : {repondre_url}\n\n"
        "Cordialement,\n"
        "L'équipe Intégrale Academy\n"
    )

    body_html = f"""
      <p>Bonjour <strong>{demande['prenom']}</strong>,</p>
      <p style="margin:0 0 8px;">✅ <strong>Votre demande a été traitée.</strong></p>

      <table role="presentation" cellpadding="0" cellspacing="0" width="100%" 
             style="border-collapse:collapse;background:#f9fafb;border:1px solid #eef0f2;
                    border-radius:8px;margin-top:16px;">
        <tr>
          <td style="padding:12px 14px;font-family:Arial,Helvetica,sans-serif;
                     font-size:14px;color:#222;">
            <div style="margin:4px 0;"><strong>Motif :</strong> {demande['motif']}</div>
            <div style="margin:4px 0;"><strong>Détails :</strong> {demande['details']}</div>
            <div style="margin:12px 0;padding:12px;background:#fff8e5;
                        border:1px solid #f0dca6;border-radius:6px;">
              <strong>✍️ Notre réponse :</strong><br>
              {demande.get('commentaire') or 'Aucun commentaire ajouté.'}
            </div>
          </td>
        </tr>
      </table>

      <table role="presentation" cellpadding="0" cellspacing="0" width="100%" 
             style="margin:20px 0; text-align:center;">
        <tr>
          <td align="center">
            <a href="{repondre_url}" 
               style="display:inline-block;padding:14px 28px;background:#0d6efd;color:white;
                      text-decoration:none;border-radius:8px;font-weight:bold;font-size:15px;">
              📩 Répondre à ce message
            </a>
          </td>
        </tr>
      </table>

      {"<p style='margin:8px 0;'>Des pièces jointes sont incluses avec ce message.</p>" if demande.get("pieces_jointes") else ""}
      <p style="margin:16px 0 0;">Cordialement,<br>L'équipe Intégrale Academy</p>
    """
    html = _wrap_html('<h1 style="margin:0 0 12px;font-size:20px;">✅ Demande traitée</h1>', body_html)

    pj_paths = []
    for pj in demande.get("pieces_jointes", []):
        chemin = os.path.join(UPLOAD_FOLDER, pj)
        if os.path.exists(chemin):
            pj_paths.append(chemin)

    ok = send_email_html(demande["mail"], sujet, plain, html, attachments_paths=pj_paths)
    if ok:
        demande["mail_contenu"] = f"Sujet : {sujet}\n\n{plain}"
        demande["mail_html"] = html
    return ok

def envoyer_mail_attribution_mohamed(demande):
    """Envoie un mail à znaw83@gmail.com quand la demande est attribuée à Mohamed"""
    sujet = f"📩 Nouvelle demande attribuée à Mohamed — {demande.get('motif','')}"
    lien_admin = "https://assistance-alw9.onrender.com/admin"

    plain = (
        f"Une demande vient d'être attribuée à Mohamed.\n\n"
        f"👤 {demande.get('prenom','')} {demande.get('nom','')}\n"
        f"📧 {demande.get('mail','')}\n"
        f"📅 {demande.get('date','')}\n"
        f"📌 Motif : {demande.get('motif','')}\n"
        f"📝 Détails : {demande.get('details','')}\n\n"
        f"➡️ Connectez-vous à la plateforme pour la traiter : {lien_admin}"
    )

    html = _wrap_html(
        '<h1 style="margin:0 0 12px;font-size:20px;">📩 Nouvelle demande attribuée à Mohamed</h1>',
        f"""
        <p>Une demande vient d'être <strong>attribuée à Mohamed</strong>.</p>
        <table role="presentation" cellpadding="0" cellspacing="0" width="100%" 
               style="border-collapse:collapse;font-size:14px;">
          <tr><td style="padding:6px 8px;">👤 Nom</td><td>{demande.get('nom','')}</td></tr>
          <tr><td style="padding:6px 8px;">👤 Prénom</td><td>{demande.get('prenom','')}</td></tr>
          <tr><td style="padding:6px 8px;">📧 Email</td><td>{demande.get('mail','')}</td></tr>
          <tr><td style="padding:6px 8px;">📅 Date</td><td>{demande.get('date','')}</td></tr>
          <tr><td style="padding:6px 8px;">📌 Motif</td><td>{demande.get('motif','')}</td></tr>
          <tr><td style="padding:6px 8px;">📝 Détails</td><td>{demande.get('details','')}</td></tr>
        </table>
        <p style="margin-top:16px;">
          ➡️ <a href="{lien_admin}" style="color:#0d6efd;text-decoration:none;font-weight:bold;">
          Se connecter à la plateforme pour traiter la demande</a>
        </p>
        """
    )

    send_email_html("znaw83@gmail.com", sujet, plain, html)





def _payload_salesforce_poei_cannes(demande, details):
    infos_complementaires = (
        "CANDIDATURE POEI SÉCURITÉ CANNES\n"
        "Formation : POEI Agent de sécurité privée + Agent de sécurité incendie SSIAP 1\n"
        "Dates : 23 septembre au 22 décembre 2026\n"
        "Lieu de formation : Intégrale Academy, Puget-sur-Argens\n"
        "Poste visé : Agent de sécurité / Agent de sécurité incendie à Cannes\n"
        "Contrat prévu : CDD minimum 6 mois\n"
        f"Ville de résidence : {details.get('Ville de résidence', '')}\n"
        f"Permis B : {details.get('Permis B', '')}\n"
        f"Disponible formation : {details.get('Disponible formation', '')}\n"
        f"Mobilité Cannes : {details.get('Mobilité Cannes', '')}\n"
        f"Inscrit France Travail : {details.get('Inscrit France Travail', '')}\n"
        f"Identifiant France Travail : {details.get('Identifiant France Travail', '')}\n"
        f"Message / motivation : {details.get('Message / motivation', '')}"
    )
    return {
        "nom": demande.get("nom", ""),
        "prenom": demande.get("prenom", ""),
        "mail": demande.get("mail", ""),
        "telephone": demande.get("telephone", ""),
        "formation": "POEI",
        "type_formation": "POEI Agent de sécurité privée + SSIAP 1",
        "source_formulaire": "poei-agent-securite-cannes",
        "origine": "POEI",
        "centre": "cote_azur",
        "dates": "23 septembre au 22 décembre 2026",
        "france_travail": (
            "OUI"
            if details.get("Inscrit France Travail") == "Oui"
            else details.get("Inscrit France Travail", "")
        ),
        "ville": details.get("Ville de résidence", ""),
        "permis_b": details.get("Permis B", ""),
        "mobilite_cannes": details.get("Mobilité Cannes", ""),
        "identifiant_france_travail": details.get("Identifiant France Travail", ""),
        "infos_complementaires": infos_complementaires,
    }

def _poei_cannes_admin_email(demande):
    details = demande.get("details_data", {})
    rows = "".join(
        f"<tr><td style='padding:8px 10px;color:#64748b;border-bottom:1px solid #eef2f7;'>{html_module.escape(label)}</td>"
        f"<td style='padding:8px 10px;border-bottom:1px solid #eef2f7;'><strong>{html_module.escape(str(value or '—'))}</strong></td></tr>"
        for label, value in details.items()
    )
    plain = (
        "Nouvelle candidature POEI Sécurité Cannes\n\n"
        f"Nom : {demande.get('nom', '')}\n"
        f"Prénom : {demande.get('prenom', '')}\n"
        f"Email : {demande.get('mail', '')}\n"
        f"Téléphone : {demande.get('telephone', '')}\n"
        f"Ville : {details.get('Ville de résidence', '')}\n"
        f"Message : {details.get('Message / motivation', '')}"
    )
    html_body = _wrap_html(
        "<h1 style='margin:0;color:#123c2f;'>Nouvelle candidature POEI Sécurité Cannes</h1>",
        f"""
        <p>Une nouvelle candidature a été transmise depuis la landing page POEI Agent de sécurité + SSIAP 1.</p>
        <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse;border:1px solid #eef2f7;border-radius:12px;overflow:hidden;">{rows}</table>
        """
    )
    return send_email_html("aurelie@integraleacademy.com", "Nouvelle candidature POEI Sécurité Cannes", plain, html_body)


def _poei_cannes_candidate_email(demande):
    prenom = html_module.escape(demande.get("prenom", "") or "")
    plain = (
        f"Bonjour {demande.get('prenom', '')},\n\n"
        "Nous avons bien reçu votre candidature pour la formation POEI Agent de sécurité + SSIAP 1.\n"
        "Notre équipe va l'étudier avec attention et reviendra vers vous très prochainement.\n\n"
        "À très vite,\n"
        "L'équipe Intégrale Academy"
    )
    html_body = f"""
    <div style="text-align:center;padding:8px 0 18px;">
      <span style="display:inline-block;padding:8px 14px;border-radius:999px;background:#ecfdf5;color:#047857;font-weight:800;font-size:13px;letter-spacing:.02em;">Candidature reçue</span>
    </div>
    <div style="background:linear-gradient(135deg,#0f172a,#14532d);border-radius:22px;padding:28px 24px;color:#fff;text-align:center;box-shadow:0 18px 38px rgba(15,23,42,.18);">
      <div style="font-size:42px;line-height:1;margin-bottom:12px;">✅</div>
      <h1 style="margin:0;font-size:26px;line-height:1.2;color:#fff;">Nous avons bien reçu votre candidature</h1>
      <p style="margin:14px 0 0;font-size:16px;line-height:1.6;color:#dcfce7;">Formation POEI Agent de sécurité + SSIAP 1</p>
    </div>
    <div style="padding:24px 4px 4px;">
      <p style="font-size:16px;margin:0 0 14px;">Bonjour <strong>{prenom}</strong>,</p>
      <p style="font-size:16px;margin:0 0 14px;">Merci pour votre candidature. Elle a bien été transmise à notre équipe.</p>
      <p style="font-size:16px;margin:0 0 18px;">Nous allons l'étudier avec attention et nous reviendrons vers vous <strong>très prochainement</strong> pour les prochaines étapes.</p>
      <div style="border:1px solid #d1fae5;background:#f0fdf4;border-radius:16px;padding:16px 18px;margin:20px 0;">
        <p style="margin:0;color:#14532d;font-weight:800;">Votre parcours en bref</p>
        <p style="margin:8px 0 0;color:#166534;">Formation financée du 23 septembre au 22 décembre 2026, puis opportunité d'emploi si votre candidature est retenue.</p>
      </div>
      <p style="margin:18px 0 0;">À très vite,<br><strong>L'équipe Intégrale Academy</strong></p>
    </div>
    """
    html = _wrap_html("", html_body)
    return send_email_html(
        demande.get("mail", ""),
        "✅ Nous avons bien reçu votre candidature — Intégrale Academy",
        plain,
        html,
    )


@app.route("/poei-agent-securite-cannes", methods=["GET", "POST"])
def poei_agent_securite_cannes():
    success = request.args.get("success") == "1"
    if request.method == "POST":
        required_fields = [
            "nom", "prenom", "mail", "telephone", "ville", "permis_b",
            "disponible_formation", "mobilite_cannes", "france_travail", "identifiant_france_travail", "message",
        ]
        required_checks = ["confirm_disponibilite", "confirm_cannes", "confirm_cnaps", "consentement"]
        missing = [field for field in required_fields if not (request.form.get(field) or "").strip()]
        missing += [field for field in required_checks if request.form.get(field) != "on"]
        mail = (request.form.get("mail") or "").strip()
        if mail and not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", mail):
            missing.append("mail")
        if request.form.get("france_travail", "").strip() != "Oui":
            missing.append("france_travail")
        if missing:
            return render_template("poei_agent_securite_cannes.html", success=False, error="missing_fields"), 400

        paris_tz = pytz.timezone("Europe/Paris")
        details_data = {
            "Formation": "POEI Agent de sécurité privée + Agent de sécurité incendie SSIAP 1",
            "Dates": "23 septembre au 22 décembre 2026",
            "Lieu de formation": "Intégrale Academy, Puget-sur-Argens",
            "Poste visé": "Agent de sécurité / Agent de sécurité incendie à Cannes",
            "Contrat prévu": "CDD minimum 6 mois",
            "Ville de résidence": request.form.get("ville", "").strip(),
            "Permis B": request.form.get("permis_b", "").strip(),
            "Disponible formation": request.form.get("disponible_formation", "").strip(),
            "Mobilité Cannes": request.form.get("mobilite_cannes", "").strip(),
            "Inscrit France Travail": request.form.get("france_travail", "").strip(),
            "Identifiant France Travail": request.form.get("identifiant_france_travail", "").strip(),
            "Confirmation CNAPS": "Oui",
            "Consentement recontact": "Oui",
            "Message / motivation": request.form.get("message", "").strip(),
        }
        demande = {
            "id": str(uuid.uuid4()),
            "nom": request.form.get("nom", "").strip(),
            "prenom": request.form.get("prenom", "").strip(),
            "telephone": request.form.get("telephone", "").strip(),
            "mail": mail,
            "motif": "Nouvelle candidature POEI Sécurité Cannes",
            "details": json.dumps(details_data, ensure_ascii=False),
            "details_data": details_data,
            "date": datetime.datetime.now(paris_tz).strftime("%d/%m/%Y %H:%M"),
            "statut": "Non traité",
            "attribution": "",
            "commentaire": "",
            "commentaire_admin": "",
            "mail_confirme": "",
            "mail_erreur": "",
            "mail_contenu": "",
            "mail_html": "",
            "candidat_mail_confirme": "",
            "candidat_mail_erreur": "",
            "pieces_jointes": [],
            "reponses": [],
            "is_doublon": False,
            "rappel_date": "",
            "plage": "",
            "source": "poei_agent_securite_cannes",
        }
        data = load_data()
        data.setdefault("demandes", []).append(demande)
        save_data(data)
        creer_piste_salesforce(_payload_salesforce_poei_cannes(demande, details_data))
        try:
            if _poei_cannes_admin_email(demande):
                demande["mail_confirme"] = datetime.datetime.now(paris_tz).strftime("%d/%m/%Y %H:%M")
            else:
                demande["mail_erreur"] = "Variables SMTP/Brevo manquantes ou envoi impossible : SMTP_USER/SMTP_PASS ou BREVO_API_KEY/BREVO_SENDER_EMAIL."
        except Exception as e:
            demande["mail_erreur"] = f"Erreur envoi email admin : {e}"
        try:
            if _poei_cannes_candidate_email(demande):
                demande["candidat_mail_confirme"] = datetime.datetime.now(paris_tz).strftime("%d/%m/%Y %H:%M")
            else:
                demande["candidat_mail_erreur"] = "Variables SMTP/Brevo manquantes ou envoi impossible : SMTP_USER/SMTP_PASS ou BREVO_API_KEY/BREVO_SENDER_EMAIL."
        except Exception as e:
            demande["candidat_mail_erreur"] = f"Erreur envoi email candidat : {e}"
        data = load_data()
        for entry in data.get("demandes", []):
            if entry.get("id") == demande["id"]:
                entry.update({
                    "mail_confirme": demande["mail_confirme"],
                    "mail_erreur": demande["mail_erreur"],
                    "candidat_mail_confirme": demande["candidat_mail_confirme"],
                    "candidat_mail_erreur": demande["candidat_mail_erreur"],
                })
                break
        save_data(data)
        return redirect(url_for("poei_agent_securite_cannes", success="1") + "#candidature")
    return render_template("poei_agent_securite_cannes.html", success=success)


# -------------------------------------------------------------------
# Routes
# -------------------------------------------------------------------
@app.route("/", methods=["GET", "POST"])
def index():
    data = load_data()
    if request.method == "POST":
        demandes = data["demandes"]
        paris_tz = pytz.timezone("Europe/Paris")

        justificatif_filename = ""
        if "justificatif" in request.files:
            f = request.files["justificatif"]
            if f and f.filename:
                filename = secure_filename(f.filename)
                f.save(os.path.join(UPLOAD_FOLDER, filename))
                justificatif_filename = filename

        nom_in = request.form["nom"].strip()
        prenom_in = request.form["prenom"].strip()
        mail_in = request.form["mail"].strip()
        motif_in = request.form["motif"].strip()
        details_in = request.form["details"].strip()

        is_doublon = any(
            d.get("nom","").strip().lower() == nom_in.lower() and
            d.get("prenom","").strip().lower() == prenom_in.lower() and
            d.get("mail","").strip().lower() == mail_in.lower() and
            d.get("motif","").strip().lower() == motif_in.lower() and
            d.get("details","").strip().lower() == details_in.lower()
            for d in demandes
        )

        new_demande = {
            "id": str(uuid.uuid4()),
            "nom": nom_in,
            "prenom": prenom_in,
            "telephone": request.form["telephone"],
            "mail": mail_in,
            "motif": motif_in,
            "details": details_in,
            "justificatif": justificatif_filename,
            "date": datetime.datetime.now(paris_tz).strftime("%d/%m/%Y %H:%M"),
            "attribution": "",
            "statut": "Non traité",
            "commentaire": "",
            "commentaire_admin": "",
            "mail_confirme": "",
            "mail_erreur": "",
            "mail_contenu": "",
            "mail_html": "",
            "pieces_jointes": [],
            "reponses": [],
            "is_doublon": is_doublon
        }
        demandes.append(new_demande)
        save_data(data)

        try: envoyer_mail_admin(new_demande)
        except: pass
        try: envoyer_mail_accuse(new_demande)
        except: pass

        return redirect(url_for("confirmation"))

    return render_template("index.html")

@app.route("/confirmation")
def confirmation():
    return render_template("confirmation.html")

@app.route("/login", methods=["GET", "POST"])
def login():
    desk_next = request.args.get("next")
    desk_paths = {"/secretariat", "/secretariat/gestion", "/secretariat/message"}
    if session.get("user_email"):
        if desk_next in desk_paths and _secretariat_role():
            return redirect(desk_next)
        return redirect(url_for("crm"))

    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        user = USERS.get(email) or crm_external_access.find_user(email, DATA_FILE)

        client_ip = request.headers.get("X-Forwarded-For", request.remote_addr or "unknown").split(",")[0].strip()
        if not _login_attempt_allowed(client_ip):
            flash("Trop de tentatives. Veuillez patienter quelques minutes.", "error")
            return render_template("login.html"), 429

        external = bool(user and user.get("role") == crm_external_access.ROLE)
        configured_password = os.environ.get(user["password_env"]) if user and not external else None
        if user and not external and not configured_password:
            app.logger.warning("Compte CRM désactivé : variable %s absente", user["password_env"])

        authenticated = (
            crm_external_access.password_matches(user, password) if external else
            bool(user and configured_password and hmac.compare_digest(configured_password, password))
        )
        if authenticated:
            _clear_login_attempts(client_ip)
            session.clear()  # renouvelle les données et l'identité de la session
            session["user_email"] = email
            session["user_name"] = user["name"]
            session["user_role"] = user["role"]
            if external:
                session["external_session_version"] = user["session_version"]
            session.permanent = True

            if desk_next in desk_paths and (not external or user.get("desk_access") is True):
                return redirect(desk_next)
            next_url = (crm_external_access.HOME if external else
                        _safe_next_url(request.args.get("next")) or url_for("crm"))
            return redirect(next_url)

        _record_login_failure(client_ip)

        flash("Identifiants incorrects", "error")
        return render_template("login.html"), 401

    return render_template("login.html")


_LOGIN_ATTEMPTS = {}
_LOGIN_ATTEMPTS_LOCK = threading.Lock()
_LOGIN_WINDOW_SECONDS = 5 * 60
_LOGIN_MAX_ATTEMPTS = 5


def _safe_next_url(value):
    """Accepte uniquement un chemin absolu interne, jamais une URL externe."""
    if value and value.startswith("/") and not value.startswith("//") and "\\" not in value:
        return value
    return None


def _login_attempt_allowed(client_ip):
    now = time.monotonic()
    with _LOGIN_ATTEMPTS_LOCK:
        failures = [stamp for stamp in _LOGIN_ATTEMPTS.get(client_ip, []) if now - stamp < _LOGIN_WINDOW_SECONDS]
        _LOGIN_ATTEMPTS[client_ip] = failures
        return len(failures) < _LOGIN_MAX_ATTEMPTS


def _record_login_failure(client_ip):
    with _LOGIN_ATTEMPTS_LOCK:
        _LOGIN_ATTEMPTS.setdefault(client_ip, []).append(time.monotonic())


def _clear_login_attempts(client_ip):
    with _LOGIN_ATTEMPTS_LOCK:
        _LOGIN_ATTEMPTS.pop(client_ip, None)


@app.route("/logout", methods=["GET", "POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))


def update_demande_fields(demande, form_data, data, files=None):
    demande["mail"] = form_data.get("mail") or demande.get("mail")
    if form_data.get("details") is not None:
        demande["details"] = form_data.get("details")
    demande["commentaire"] = form_data.get("commentaire", demande.get("commentaire", ""))
    demande["commentaire_admin"] = form_data.get("commentaire_admin", demande.get("commentaire_admin", ""))
    demande["rappel_date"] = form_data.get("rappel_date", demande.get("rappel_date", ""))

    ancienne_attribution = demande.get("attribution", "").strip()
    nouvelle_attribution = (form_data.get("attribution") or "").strip()
    demande["attribution"] = nouvelle_attribution or ancienne_attribution

    # 🔔 Notification attribution Mohamed
    if nouvelle_attribution == "Mohamed" and ancienne_attribution != "Mohamed":
        try:
            envoyer_mail_attribution_mohamed(demande)
        except:
            pass

    ancien_statut = demande.get("statut", "Non traité")
    nouveau_statut = form_data.get("statut") or ancien_statut

    # 📎 Upload pièces jointes
    if files and "pj" in files:
        for f in files.getlist("pj"):
            if f and f.filename:
                filename = secure_filename(f.filename)
                filepath = os.path.join(UPLOAD_FOLDER, filename)
                f.save(filepath)
                demande.setdefault("pieces_jointes", [])
                if filename not in demande["pieces_jointes"]:
                    demande["pieces_jointes"].append(filename)

    # 📨 Passage à Traité
    if ancien_statut != "Traité" and nouveau_statut == "Traité":
        if envoyer_mail_confirmation(demande):
            data["compteur_traitees"] += 1
            paris_tz = pytz.timezone("Europe/Paris")
            demande["mail_confirme"] = datetime.datetime.now(paris_tz).strftime("%d/%m/%Y %H:%M")
            demande["mail_erreur"] = ""
        else:
            demande["mail_erreur"] = "❌ Erreur lors de l'envoi du mail"

    demande["statut"] = nouveau_statut


@app.route("/admin", methods=["GET", "POST"])
@login_required
def admin():
    data = load_data()
    demandes = data["demandes"]

    # ❌ Exclure les demandes de devis détaillé de l'admin principal
    demandes = [
        d for d in demandes
        if d.get("motif") != "Demande de devis détaillé"
    ]

    # 🔐 Identifier l'utilisateur connecté
    user = current_user()
    user_name = user["name"] if user else None
    user_role = user["role"] if user else "user"

    # ✅ Fonction de parsing de date (AFFICHAGE UNIQUEMENT)
    def parse_date(d):
        try:
            return datetime.datetime.strptime(d.get("date", ""), "%d/%m/%Y %H:%M")

        except:
            return datetime.datetime.min

    # =====================================================
    # 🟢 TRAITEMENTS POST (AJOUT / UPDATE / DELETE / ARCHIVE)
    # =====================================================
    raw_query = (request.args.get("q") or request.form.get("q") or "").strip()
    query = raw_query.lower()

    def redirect_with_query():
        if raw_query:
            return redirect(url_for("admin", q=raw_query))
        return redirect(url_for("admin"))

    if request.method == "POST":
        action = request.form.get("action")
        demande_id = request.form.get("id")

        # ➕ Ajout manuel
        if action == "add":
            paris_tz = pytz.timezone("Europe/Paris")
            new_demande = {
                "id": str(uuid.uuid4()),
                "nom": "Vaillant",
                "prenom": "Clément",
                "telephone": request.form.get("telephone", ""),
                "mail": request.form.get("mail", "ecole@integraleacademy.com"),
                "motif": request.form.get("motif", "Autre"),
                "details": request.form.get("details", ""),
                "justificatif": "",
                "date": datetime.datetime.now(paris_tz).strftime("%d/%m/%Y %H:%M"),
                "attribution": request.form.get("attribution", "Clément"),
                "statut": "Non traité",
                "commentaire": "",
                "commentaire_admin": "",
                "mail_confirme": "",
                "mail_erreur": "",
                "mail_contenu": "",
                "mail_html": "",
                "pieces_jointes": [],
                "reponses": [],
                "is_doublon": False,
                "rappel_date": request.form.get("rappel_date", "")
            }

            data["demandes"].append(new_demande)
            save_data(data)

            # 📧 Notification si attribuée à Mohamed
            if new_demande["attribution"].strip() == "Mohamed":
                try:
                    envoyer_mail_attribution_mohamed(new_demande)
                except:
                    pass

            return redirect_with_query()

        # ✏️ Mise à jour d'une demande existante
        elif action == "update":
            for d in demandes:
                if d["id"] == demande_id:
                    update_demande_fields(d, request.form, data, request.files)

            save_data(data)
            return redirect_with_query()

        # ❌ Suppression d'une pièce jointe
        elif action == "delete_pj":
            pj_name = request.form.get("pj_name")
            if demande_id and pj_name:
                for d in demandes:
                    if d["id"] == demande_id and pj_name in d.get("pieces_jointes", []):
                        d["pieces_jointes"].remove(pj_name)
                        supprimer_fichier(pj_name)
                        break
            save_data(data)
            return redirect_with_query()

        # 🗑️ Archivage d'une demande
        elif action == "delete":
            to_remove = next((d for d in demandes if d["id"] == demande_id), None)
            if to_remove:
                data["archives"].append(to_remove)
                data["demandes"].remove(to_remove)
                save_data(data)
            return redirect_with_query()

        # 🧹 Archivage de toutes les demandes traitées
        elif action == "delete_all_traitees":
            traitees = [d for d in demandes if d.get("statut") == "Traité"]
            for d in traitees:
                data["archives"].append(d)
                data["demandes"].remove(d)
            save_data(data)
            return redirect_with_query()

    # =========================
    # 🔍 Recherche (GET)
    # =========================
    if query:
        demandes = [
            d for d in demandes if
            query in d.get("nom", "").lower()
            or query in d.get("prenom", "").lower()
            or query in d.get("mail", "").lower()
            or query in d.get("motif", "").lower()
            or query in d.get("details", "").lower()
            or query in d.get("attribution", "").lower()
        ]

    # 👤 Filtre utilisateur (non admin)
    if user_role != "admin" and user_name:
        demandes = [
            d for d in demandes
            if (d.get("attribution") or "").strip().lower() == user_name.lower()
        ]

        if user_name.lower() == "mohamed":
            demandes_by_id = {d.get("id"): d for d in data.get("demandes", []) if d.get("id")}

            def _visible_for_mohamed(demande):
                source_id = demande.get("source_devis_id")
                if not source_id:
                    return True

                source = demandes_by_id.get(source_id)
                if not source:
                    return True

                if source.get("motif") != "Demande de devis détaillé":
                    return True

                return (source.get("statut_devis") or "A envoyer") == "Envoyé"

            demandes = [d for d in demandes if _visible_for_mohamed(d)]

    # 🔽 TRI GLOBAL (plus récentes en premier)
    demandes = sorted(
        demandes,
        key=parse_date,
        reverse=True
    )

    return render_template(
        "admin.html",
        demandes=demandes,
        compteur_traitees=data["compteur_traitees"],
        query=raw_query
    )


@app.route("/admin/choisir-centre-formation")
def choisir_centre_formation():
    return render_template("choisir_centre_formation.html", catalogue_url=PUBLIC_CATALOGUE)


@app.route("/admin/formation-sessions", methods=["GET", "POST"])
@login_required
def admin_formation_sessions():
    data = load_data()
    sessions = get_stored_formation_sessions(data)

    if request.method == "POST":
        action = (request.form.get("action") or "").strip()
        centre = (request.form.get("centre") or "").strip()
        formation = (request.form.get("formation") or "").strip()
        idx_raw = request.form.get("idx", "")

        sessions.setdefault(centre, {})
        sessions[centre].setdefault(formation, [])

        period_dates = {}
        if formation == "APS" and action in {"add", "update"}:
            for field in crm_public_sessions.DELIVERY_DATE_FIELDS:
                if field in request.form:
                    value = request.form[field].strip()
                    if value:
                        try:
                            value = datetime.date.fromisoformat(value).isoformat()
                        except ValueError:
                            return "Date de période invalide.", 400
                    period_dates[field] = value
            start, end = _session_date_range(request.form.get("label"))
            for prefix in crm_public_sessions.DELIVERY_MODES:
                first, last = (period_dates.get(prefix + key) for key in ("StartDate", "EndDate"))
                if first and last and first > last:
                    return "La fin d’une période doit suivre son début.", 400
                if start and end and any(day and not start.isoformat() <= day <= end.isoformat() for day in (first, last)):
                    return "Les périodes doivent être comprises dans les dates de la session.", 400
            if (period_dates.get("remoteEndDate") and period_dates.get("inPersonStartDate")
                    and period_dates["remoteEndDate"] > period_dates["inPersonStartDate"]):
                return "Le présentiel doit commencer après le distanciel.", 400

        if action == "add":
            label = (request.form.get("label") or "").strip()
            badge = (request.form.get("badge") or "").strip()
            date_examen = (request.form.get("date_examen") or "").strip()
            if label:
                sessions[centre][formation].append({
                    "label": label,
                    "badge": badge,
                    "date_examen": date_examen,
                    **period_dates,
                })
        elif action == "update":
            try:
                idx = int(idx_raw)
            except:
                idx = -1
            if 0 <= idx < len(sessions[centre][formation]):
                current_row = sessions[centre][formation][idx]
                current_row.update(period_dates)
                for field in ("label", "badge", "date_examen"):
                    if field in request.form:
                        current_row[field] = (request.form.get(field) or "").strip()
        elif action == "delete":
            try:
                idx = int(idx_raw)
            except:
                idx = -1
            if 0 <= idx < len(sessions[centre][formation]):
                sessions[centre][formation].pop(idx)

        data["formation_sessions"] = sessions
        save_data(data)
        return redirect(url_for("admin_formation_sessions"))

    return render_template("admin_formation_sessions.html", sessions=sessions, formations=PLAN_FORMATIONS, centres=FORMATION_CENTRES)




def _normaliser_email_formulaire(value):
    return str(value or "").strip().lower()


def _normaliser_telephone_formulaire(value):
    return re.sub(r"\D+", "", str(value or ""))


def _est_demande_issue_formulaire_abandonne(demande):
    return (
        demande.get("source") == ABANDONED_DEMANDE_SOURCE
        or bool(demande.get("source_formulaire_abandonne_id"))
    )


def _est_formulaire_admin_devis(demande):
    if _est_demande_issue_formulaire_abandonne(demande):
        return False
    return (
        demande.get("motif") == "Demande de devis détaillé"
        or demande.get("source") == "demande_infos_formations"
    )


def _identifiants_formulaires_soumis(demandes):
    identifiants = {"draft_ids": set(), "emails": set(), "telephones": set()}
    for demande in demandes:
        if not _est_formulaire_admin_devis(demande):
            continue

        details = {}
        try:
            parsed = json.loads(demande.get("details", "{}"))
            if isinstance(parsed, dict):
                details = parsed
        except Exception:
            details = {}

        draft_id = str(details.get("draft_form_id") or demande.get("draft_form_id") or "").strip()
        if draft_id:
            identifiants["draft_ids"].add(draft_id)

        email = _normaliser_email_formulaire(demande.get("mail") or details.get("mail"))
        if email:
            identifiants["emails"].add(email)

        telephone = _normaliser_telephone_formulaire(demande.get("telephone") or details.get("telephone"))
        if len(telephone) >= 6:
            identifiants["telephones"].add(telephone)

    return identifiants


def _brouillon_correspond_a_formulaire_soumis(draft, identifiants):
    fields = draft.get("fields") or {}

    form_id = str(draft.get("form_id") or fields.get("draft_form_id") or "").strip()
    if form_id and form_id in identifiants["draft_ids"]:
        return True

    email = _normaliser_email_formulaire(fields.get("mail"))
    if email and email in identifiants["emails"]:
        return True

    telephone = _normaliser_telephone_formulaire(fields.get("telephone"))
    if len(telephone) >= 6 and telephone in identifiants["telephones"]:
        return True

    return False


def _brevo_sms_credits() -> float:
    """Return the SMS credits currently available on the configured Brevo account."""
    api_key = os.getenv("BREVO_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("La clé API Brevo n’est pas configurée.")

    response = requests.get(
        "https://api.brevo.com/v3/account",
        headers={"accept": "application/json", "api-key": api_key},
        timeout=10,
    )
    if not 200 <= response.status_code < 300:
        raise RuntimeError("Brevo n’a pas pu communiquer le solde SMS.")

    payload = response.json()
    plans = payload.get("plan", []) if isinstance(payload, dict) else []
    sms_plans = [
        plan for plan in plans
        if isinstance(plan, dict) and str(plan.get("type", "")).casefold() == "sms"
    ]
    if not sms_plans:
        raise RuntimeError("Aucun crédit SMS n’a été trouvé sur le compte Brevo.")
    try:
        return sum(float(plan.get("credits", 0)) for plan in sms_plans)
    except (TypeError, ValueError) as exc:
        raise RuntimeError("Brevo a renvoyé un solde SMS invalide.") from exc


BREVO_SMS_CREDITS_PER_MESSAGE = 4.5
BREVO_SMS_LOW_BALANCE_THRESHOLD = 50
BREVO_SMS_LOW_BALANCE_RECIPIENTS = (
    "clement@integraleacademy.com",
    "cassandre@integraleacademy.com",
)


def _brevo_sms_remaining(credits: float) -> int:
    """Convert Brevo credits to the same estimated SMS count shown in the CRM."""
    return max(0, int(float(credits) // BREVO_SMS_CREDITS_PER_MESSAGE))


def _notify_brevo_sms_low_balance(credits: float) -> bool:
    """Send one alert per low-balance period and re-arm it after a top-up."""
    sms_remaining = _brevo_sms_remaining(credits)
    data = load_data()
    alert_key = "crm_brevo_sms_low_balance_alerted"

    if sms_remaining >= BREVO_SMS_LOW_BALANCE_THRESHOLD:
        if data.get(alert_key):
            data[alert_key] = False
            save_data(data)
        return False
    if data.get(alert_key):
        return False

    subject = f"Alerte Brevo : moins de {BREVO_SMS_LOW_BALANCE_THRESHOLD} SMS restants"
    plain_text = (
        "Le solde SMS Brevo est bientôt épuisé.\n\n"
        f"Solde estimé : {sms_remaining} SMS restants ({credits:g} crédits Brevo).\n"
        "Merci de recharger le compte Brevo afin d’éviter une interruption des envois."
    )
    html_body = (
        "<p>Le solde SMS Brevo est bientôt épuisé.</p>"
        f"<p><strong>Solde estimé : {sms_remaining} SMS restants</strong> "
        f"({credits:g} crédits Brevo).</p>"
        "<p>Merci de recharger le compte Brevo afin d’éviter une interruption des envois.</p>"
    )
    if not send_email_html(
        BREVO_SMS_LOW_BALANCE_RECIPIENTS,
        subject,
        plain_text,
        html_body,
    ):
        return False

    data[alert_key] = True
    save_data(data)
    return True


def _nettoyer_formulaires_abandonnes_soumis(data):
    abandons = data.get("formulaires_abandonnes", [])
    if not abandons:
        return False

    identifiants = _identifiants_formulaires_soumis(data.get("demandes", []))
    abandons_filtres = [
        draft for draft in abandons
        if not _brouillon_correspond_a_formulaire_soumis(draft, identifiants)
    ]

    if len(abandons_filtres) == len(abandons):
        return False

    training_information_sms.preserve_history_before_cleanup(DATA_FILE, data, _normaliser_telephone_sms)
    data["formulaires_abandonnes"] = abandons_filtres
    return True


def _supprimer_brouillon_formulaire_soumis(data, form_data):
    abandons = data.get("formulaires_abandonnes", [])
    if not abandons:
        return False

    submitted_draft_id = str(form_data.get("draft_form_id") or "").strip()
    submitted_email = _normaliser_email_formulaire(form_data.get("mail"))
    submitted_phone = _normaliser_telephone_formulaire(form_data.get("telephone"))

    def doit_garder(draft):
        fields = draft.get("fields") or {}
        if submitted_draft_id and draft.get("form_id") == submitted_draft_id:
            return False
        draft_email = _normaliser_email_formulaire(fields.get("mail"))
        if submitted_email and draft_email == submitted_email:
            return False
        draft_phone = _normaliser_telephone_formulaire(fields.get("telephone"))
        if len(submitted_phone) >= 6 and draft_phone == submitted_phone:
            return False
        return True

    abandons_filtres = [draft for draft in abandons if doit_garder(draft)]
    if len(abandons_filtres) == len(abandons):
        return False

    training_information_sms.preserve_history_before_cleanup(DATA_FILE, data, _normaliser_telephone_sms)
    data["formulaires_abandonnes"] = abandons_filtres
    return True

def _upcoming_intakes(course, today):
    current_month = today.strftime("%Y-%m")
    return [intake for intake in course.get("intakes", []) if intake["start_month"] >= current_month]


def _crm_contact_sessions(data_store, *, include_internal=False, today=None):
    today = today or datetime.datetime.now(pytz.timezone("Europe/Paris")).date()
    sessions = get_upcoming_formation_sessions(data_store, today=today, include_internal=include_internal)
    # The apprenticeship uses brochure intake months when no dated session is configured.
    code = "PARCOURS_SECURITE_ALTERNANCE"
    course = SECRETARIAT_FORMATIONS[code]
    centre = sessions.setdefault(course["intake_centre"], {})
    if not centre.get(code):
        centre[code] = [{"label": intake["label"]} for intake in _upcoming_intakes(course, today)]
    return sessions


def _secretariat_catalogue(data_store):
    formations = []
    today = datetime.datetime.now(pytz.timezone("Europe/Paris")).date()
    sessions = crm_public_sessions.desk_calendar(
        get_upcoming_formation_sessions(data_store), today=today, date_range=_session_date_range,
        use_public=app.config["CRM_USE_PUBLIC_CALENDAR"],
    )
    sessions = crm_managed_sessions.options(crm_managed_sessions.read(), sessions, _session_date_range)
    for code, details in SECRETARIAT_FORMATIONS.items():
        centres = []
        month_choices = []
        for centre_code, centre_label in FORMATION_CENTRES.items():
            rows = sessions.get(centre_code, {}).get(code, [])
            month_choices.extend(row["month_preference"] for row in rows if row.get("month_preference"))
            rows = [crm_public_sessions.desk_session(row) for row in rows if not row.get("month_preference")]
            if rows:
                centres.append({"code": centre_code, "label": centre_label, "sessions": rows})
        category = "bts" if code.startswith("BTS_") else "security"
        description = details["label"].split(" – ")[-1].split(" (")[0]
        if category == "bts":
            description = description.removeprefix("BTS ")
        elif code == "VTC":
            category = "transport"
            description = "Transport de personnes"
        elif code == "PARCOURS_SECURITE_ALTERNANCE":
            description = "APS, A3P et SSIAP 1 · 1 an"
        formations.append({
            "code": code,
            "label": details.get("label", PLAN_FORMATIONS.get(code, code)),
            "centres": centres,
            "category": category,
            "description": description,
            "aliases": _SECRETARIAT_WEBSITE_ALIASES.get(code, ()),
            "introduction": DESK_INTRODUCTIONS.get(code, details["purpose"]),
            "admission_checks": DESK_ADMISSION.get(code, BTS_CHECKS if category == "bts" else []),
            **details,
            "month_choices": list(dict.fromkeys(month_choices)),
            "session_fees": SESSION_FEES.get(code, {}),
            "sst_fees": SST_FEES if code == "SSIAP" else None,
            "intakes": _upcoming_intakes(details, today),
        })
    return formations


@app.route("/secretariat")
def secretariat(formation_first=False):
    role = _secretariat_role()
    today = datetime.datetime.now(secretariat_calls.PARIS).date()
    page = render_template(
        "secretariat.html", formations=_secretariat_catalogue(load_data()), formation_first=formation_first,
        generic_calendly=SECRETARIAT_GENERIC_CALENDLY_URL,
        team_contacts=TEAM_CONTACTS,
        recipients=[member["name"] for member in USERS.values()],
        desk_role=role, desk_csrf=crm_external_access.csrf_token() if role else "",
        desk_today=today.isoformat(), security_authority=SECURITY_AUTHORITY,
        permit_cutoff=residence_permit_cutoff(today).strftime("%d/%m/%Y"),
    )
    return _secretariat_private(page)


def _secretariat_role():
    user = current_user() or {}
    if user.get("email", "").lower() in USERS:
        return "internal"
    return "external" if user.get("role") == crm_external_access.ROLE and user.get("desk_access") is True else ""


def _secretariat_private(value, status=200):
    response = app.make_response((value, status))
    response.headers["Cache-Control"] = "private, no-store"
    response.vary.add("Cookie")
    return response


@app.get("/api/secretariat/session")
def secretariat_desk_session():
    if not _secretariat_role():
        return _secretariat_private(jsonify(error="Connexion au secrétariat requise."), 401)
    return _secretariat_private(jsonify(csrf=crm_external_access.csrf_token()))


@app.get("/api/secretariat/agenda")
def secretariat_agenda():
    if not _secretariat_role():
        return _secretariat_private(jsonify(error="Connectez-vous pour consulter l’agenda."), 401)
    now = datetime.datetime.now(secretariat_calls.PARIS)
    value = request.args.get("date", now.date().isoformat())
    try:
        day = datetime.date.fromisoformat(value)
        if value != day.isoformat():
            raise ValueError
    except ValueError:
        return _secretariat_private(jsonify(error="Date invalide."), 400)
    data = _crm_prepared_read_model()
    calendar = _crm_calendly_appointments_payload(data)
    sync = calendar["integration"]
    slots = secretariat_messages.waiting_slots(calendar["appointments"], value)
    reports = {row["waiting_key"]: row for row in data.get("secretariat_demandes", []) if row.get("waiting_key")}
    return _secretariat_private(jsonify(
        date=value, today=now.date().isoformat(),
        last_sync=secretariat_calls.date_label(sync.get("last_sync_at") or sync.get("last_full_sync_at")),
        appointments=secretariat_calls.day_appointments(calendar["appointments"], value, now,
            resolve_host=lambda meeting: secretariat_messages.meeting_host(meeting, USERS),
            waiting_action=lambda meeting: secretariat_messages.waiting_action(meeting, slots, reports, USERS, now)),
    ))


_SECRETARIAT_DELIVERY_LOCK = threading.Lock()


def _serialize_secretariat_delivery(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        with _SECRETARIAT_DELIVERY_LOCK, _CRM_RECONCILIATION_LOCK:
            result = view(*args, **kwargs)
        crm_callback_email.flush_acknowledgements(sys.modules[__name__])
        return result
    return wrapped


def _secretariat_existing_crm_contact(data, payload):
    """Return a matching existing CRM contact without ever creating a lead."""
    contacts = data.get("crm_contacts", [])
    email = _crm_normalize_email(payload.get("email") or payload.get("mail"))
    phone = _crm_normalize_phone(payload.get("telephone"))
    if not email and not phone:
        return None

    def matches(contact):
        return bool(
            (email and _crm_normalize_email(contact.get("mail")) == email)
            or (phone and _crm_normalize_phone(contact.get("telephone")) == phone)
        )

    # A shared phone number or conflicting email must never select the first
    # record arbitrarily, even when the browser supplies a contact ID.
    candidates = [contact for contact in contacts if matches(contact)]
    return candidates[0] if len(candidates) == 1 else None


def _secretariat_contact_fields(contact):
    return {key: str(contact.get(stored) or "") for key, stored in (
        ("prenom", "prenom"), ("nom", "nom"), ("telephone", "telephone"), ("email", "mail"))}


def _secretariat_name_search(data, payload, role):
    """Only internal staff can see or select candidate identities before verification."""
    first = secretariat_calls.name_key(payload.get("prenom"))
    last = secretariat_calls.name_key(payload.get("nom"))
    if len(first) + len(last) < 2:
        return {"contact_id": None}
    max_choices = 6
    full_name = bool(first and last)
    matches, exact = [], []
    for contact in data.get("crm_contacts", []):
        if not contact.get("id"):
            continue
        given, family = secretariat_calls.name_key(contact.get("prenom")), secretariat_calls.name_key(contact.get("nom"))
        if not (given.startswith(first) and family.startswith(last)):
            continue
        if len(matches) <= max_choices:
            matches.append(contact)
        if full_name and (given, family) == (first, last):
            exact.append(contact)
        if len(exact) > max_choices or (not full_name and len(matches) > max_choices):
            break
    matches = exact or matches
    if not matches:
        return {"contact_id": None, "name_result": "none"}
    if role == "external":
        result = {"contact_id": None, "name_result": "unique" if len(matches) == 1 else "multiple"}
        if len(matches) == 1:
            person = matches[0]
            exact_input = ((not first or first == secretariat_calls.name_key(person.get("prenom")))
                           and (not last or last == secretariat_calls.name_key(person.get("nom"))))
            # The desk already sees the phone agenda. Do not reveal CRM details or guess from a prefix.
            if exact_input:
                appointment = _secretariat_desk_appointment(data, person)
                if appointment:
                    result["agenda_match"] = {key: appointment[key] for key in ("when", "full_date", "host_name", "avatar", "in_slot")}
                elif full_name:
                    result["agenda_match"] = None
        return result
    if len(matches) == 1:
        return {"contact_id": matches[0]["id"], "contact": _secretariat_contact_fields(matches[0]), "name_result": "unique"}
    result = {"contact_id": None, "name_result": "multiple"}
    if len(matches) <= max_choices:
        result["candidates"] = [
            {"id": item["id"], **_secretariat_contact_fields(item)}
            for item in sorted(matches, key=lambda item: (secretariat_calls.name_key(item.get("nom")), secretariat_calls.name_key(item.get("prenom"))))]
    return result


def _secretariat_dossier_contact(data, payload, role):
    # A name selected by internal staff is scoped to consultation. Automatic links still use coordinates.
    if role != "internal" or payload.get("selected_by_name") is not True:
        return _secretariat_existing_crm_contact(data, payload)
    chosen = next((item for item in data.get("crm_contacts", [])
                   if item.get("id") and item["id"] == payload.get("confirmed_contact_id")), None)
    if not chosen or not (payload.get("prenom") or payload.get("nom")):
        return None
    if any(secretariat_calls.name_key(chosen.get(key)) != secretariat_calls.name_key(payload.get(key)) for key in ("prenom", "nom")):
        return None
    for key, stored, normalize in (("email", "mail", _crm_normalize_email), ("telephone", "telephone", _crm_normalize_phone)):
        if payload.get(key) and chosen.get(stored) and normalize(payload[key]) != normalize(chosen[stored]):
            return None
    return chosen


def _secretariat_contact_phone_appointments(data, contact):
    email, phone = _crm_normalize_email(contact.get("mail")), _crm_normalize_phone(contact.get("telephone"))
    for meeting in data.get("crm_calendly_appointments", []):
        if not isinstance(meeting, dict) or meeting.get("identity_conflict") or not secretariat_calls.is_phone_appointment(meeting):
            continue
        if not _crm_calendly_display_owner(meeting, contact):
            continue
        if meeting.get("contact_id"):
            if meeting["contact_id"] == contact["id"]:
                yield meeting
            continue
        guest = {"email": meeting.get("invitee_email"), "telephone": meeting.get("invitee_phone")}
        if not ((email and email == _crm_normalize_email(guest["email"])) or
                (phone and phone == _crm_normalize_phone(guest["telephone"]))):
            continue
        # Preserve the unique-identity rule for unlinked events.
        if _secretariat_existing_crm_contact(data, guest) is contact:
            yield meeting


def _secretariat_desk_appointment_history(data, contact):
    now = datetime.datetime.now(secretariat_calls.PARIS)
    rows = []
    for meeting in _secretariat_contact_phone_appointments(data, contact):
        # Cancelled meetings are excluded from the live agenda, but remain part of a caller's history.
        start = _crm_calendar_start({**meeting, "status": "active"})
        if start is None:
            continue
        response = str(meeting.get("response_status") or "").lower()
        if str(meeting.get("status") or "").lower() in {"canceled", "cancelled"}:
            state, label = "cancelled", "Annulé"
        elif response == "answered":
            state, label = "answered", "A répondu"
        elif response == "no_answer":
            state, label = "no_answer", "N’a pas répondu"
        elif start >= now:
            state, label = "upcoming", "Prévu"
        else:
            state, label = "unknown", "Résultat non renseigné"
        host = secretariat_messages.meeting_host(meeting, USERS)
        rows.append((start, {"when": secretariat_calls.date_label(start.isoformat()), "state": state,
                            "status_label": label, "subject": meeting.get("name") or "Rendez-vous téléphonique",
                            "host": host["name"] if host else meeting.get("host_name") or ""}))
    rows.sort(key=lambda item: (item[1]["state"] != "upcoming",
                                item[0].timestamp() if item[1]["state"] == "upcoming" else -item[0].timestamp()))
    return [row for _, row in rows]


def _secretariat_desk_appointment(data, contact):
    appointments = (item for item in _secretariat_contact_phone_appointments(data, contact)
                    if item.get("response_status") not in {"answered", "no_answer"})
    now = datetime.datetime.now(secretariat_calls.PARIS)
    booked = _crm_next_phone_appointment(data, {}, contact, now=now, appointments=appointments, include_current=True)
    if not booked:
        return None
    start, meeting = booked
    host = secretariat_messages.meeting_host(meeting, USERS)
    return secretariat_calls.desk_appointment(start, meeting, host, now, _format_hebergement_date_fr(start))


@app.route("/api/secretariat/crm-contact", methods=["POST"])
def api_secretariat_crm_contact():
    """Find an existing CRM record without exposing the contact list."""
    payload = request.get_json(silent=True) or {}
    data = _load_data_snapshot()
    role = _secretariat_role()
    if role and not payload.get("verify_identity") and not (payload.get("telephone") or payload.get("email") or payload.get("mail")):
        return _secretariat_private(jsonify(_secretariat_name_search(data, payload, role)))
    contact = _secretariat_dossier_contact(data, payload, role)
    result = {"contact_id": contact.get("id") if contact else None}
    if contact and role == "internal":
        result["contact"] = _secretariat_contact_fields(contact)
    if contact and role == "external":
        result = {"contact_id": None, "verify_identity": True}
    if _secretariat_identity_confirmed(role, contact, payload):
        summary = secretariat_calls.desk_summary(
            contact, data.get("secretariat_demandes", []), _secretariat_desk_appointment(data, contact),
            staff=role == "internal",
        )
        code = _crm_formation_code(contact)
        desk_code = secretariat_calls.desk_course_code(code, SECRETARIAT_FORMATIONS)
        summary["phone_booking_url"] = SECRETARIAT_FORMATIONS.get(desk_code, {}).get("calendly") or SECRETARIAT_GENERIC_CALENDLY_URL
        summary["course_label"], summary["course_purpose"] = secretariat_calls.desk_course(
            desk_code, SECRETARIAT_FORMATIONS, summary["formation"])
        if code in SECRETARIAT_FORMATIONS:
            summary["formation"] = SECRETARIAT_FORMATIONS[code]["short"]
        snapshot = data.get("crm_cnaps_scoring_snapshots", {}).get(str(contact["id"]))
        summary["cnaps"] = secretariat_calls.cnaps_overview(contact, desk_code, snapshot)
        if contact.get("statut_demande_financement_ft_source") != CRM_MANUAL_STATUS_SOURCE and not excludes_france_travail(contact):
            try:
                status = _wedof_funding_statuses_by_contact(data).get(str(contact["id"]))
                if status is not None:
                    summary["france_travail_funding"] = secretariat_calls.desk_france_travail_funding(contact, status)
            except Exception as exc:
                app.logger.warning("Lecture du financement FT au secrétariat indisponible (%s)", type(exc).__name__)
        summary["messages"] = _secretariat_message_history(data, contact, role)
        summary["appointment_history"] = _secretariat_desk_appointment_history(data, contact)
        summary["rebook_after_missed_call"] = secretariat_calls.desk_rebook_after_missed_call(
            contact, summary["appointment_history"], summary["next_appointment"])
        summary.update(secretariat_calls.desk_note_history(contact, data.get("secretariat_demandes", []),
                                                          staff=role == "internal"))
        result.update(contact_id=contact["id"], summary=summary)
    elif role == "external" and payload.get("verify_identity"):
        return _secretariat_private(jsonify(error="Le nom, le prénom et les coordonnées doivent correspondre à un dossier unique."), 404)
    return _secretariat_private(jsonify(result))


def _secretariat_identity_confirmed(role, contact, payload):
    if not contact or not contact.get("id"):
        return False
    if role == "internal":
        return payload.get("confirmed_contact_id") == contact["id"]
    if role != "external" or payload.get("verify_identity") is not True:
        return False
    for field in ("prenom", "nom"):
        entered = secretariat_calls.name_key(payload.get(field))
        if not entered or entered != secretariat_calls.name_key(contact.get(field)):
            return False
    for entered, stored, normalize in (("email", "mail", _crm_normalize_email), ("telephone", "telephone", _crm_normalize_phone)):
        if payload.get(entered) and contact.get(stored) and normalize(payload[entered]) != normalize(contact[stored]):
            return False
    return True


def _secretariat_message_history(data, contact, role):
    rows = []
    phone, email = _crm_normalize_phone(contact.get("telephone")), _crm_normalize_email(contact.get("mail"))
    for entry in data.get("secretariat_demandes", []):
        if not secretariat_calls.is_callback_request(entry):
            continue
        if entry.get("crm_contact_id") == contact["id"]:
            rows.append(entry)
        elif entry.get("type") != "formation" and not entry.get("crm_contact_id") and (
                (phone and phone == _crm_normalize_phone(entry.get("telephone")))
                or (email and email == _crm_normalize_email(entry.get("email")))):
            if _secretariat_existing_crm_contact(data, entry) is contact:
                rows.append(entry)
    return secretariat_messages.message_history(rows, staff=role == "internal")


@app.post("/api/secretariat/messages/<request_id>/complements")
@_serialize_secretariat_delivery
def secretariat_message_supplement(request_id):
    role = _secretariat_role()
    if not role:
        return _secretariat_private(jsonify(error="Connexion au secrétariat requise."), 401)
    crm_external_access._require_csrf()
    payload = request.get_json(silent=True) or {}
    data = load_data()
    contact = _secretariat_dossier_contact(data, payload, role)
    if not _secretariat_identity_confirmed(role, contact, payload) or payload.get("confirmed_contact_id") != contact["id"]:
        return _secretariat_private(jsonify(error="Confirmez l’identité de l’appelant."), 403)
    entry = next((row for row in data.get("secretariat_demandes", [])
                  if secretariat_calls.is_callback_request(row) and row.get("id") == request_id), None)
    if not entry or _crm_callback_request_contact(data, entry) is not contact:
        return _secretariat_private(jsonify(error="Message introuvable pour ce dossier."), 404)
    note = str(payload.get("note") or "").strip()
    key = _secretariat_call_key(payload)
    if not key or not 1 <= len(note) <= 2000:
        return _secretariat_private(jsonify(error="Saisissez un complément de 1 à 2 000 caractères."), 400)
    previous = next((event for event in entry.get("callback_events", []) if event.get("id") == key), None)
    if previous and previous.get("text") != note:
        return _secretariat_private(jsonify(error="Ce complément a déjà été envoyé avec un autre texte."), 409)
    if not previous:
        if _crm_callback_request_status(entry) == CRM_CALLBACK_PROCESSED:
            return _secretariat_private(jsonify(error="Ce message vient d’être traité. Pour un nouvel appel, réservez un rendez-vous téléphonique.",
                                               messages=_secretariat_message_history(data, contact, role)), 409)
        user = current_user() or {}
        secretariat_messages.add_event(entry, "supplement", _crm_callback_status_timestamp(),
            user.get("name") or "Secrétariat", text=note, event_id=key)
        save_data(data)
    return _secretariat_private(jsonify(ok=True, messages=_secretariat_message_history(data, contact, role)))


@app.post("/api/secretariat/agenda/attente")
@_serialize_secretariat_delivery
def secretariat_waiting_call():
    if not _secretariat_role():
        return _secretariat_private(jsonify(error="Connexion au secrétariat requise."), 401)
    crm_external_access._require_csrf()
    payload = request.get_json(silent=True) or {}
    key, day = str(payload.get("key") or ""), str(payload.get("day") or "")
    if not re.fullmatch(r"[a-f0-9]{64}", key) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        return _secretariat_private(jsonify(error="Choisissez un rendez-vous dans l’agenda."), 400)
    data = load_data()
    entries = data.setdefault("secretariat_demandes", [])
    previous = next((row for row in entries if row.get("waiting_key") == key), None)
    if previous:
        return _secretariat_private(jsonify(ok=True, recipient=previous["callback_recipient"], when=secretariat_calls.date_label(previous["created_at"])))
    calendar = _crm_calendly_appointments_payload(data)
    slots = secretariat_messages.waiting_slots(calendar["appointments"], day)
    meeting = slots.get(key)
    now = datetime.datetime.now(secretariat_calls.PARIS)
    if not meeting or not secretariat_messages.waiting_action(meeting, slots, {}, USERS, now):
        return _secretariat_private(jsonify(error="Ce créneau a changé ou ne peut pas être signalé. Actualisez l’agenda."), 409)
    host = secretariat_messages.meeting_host(meeting, USERS)
    if not host:
        host = next((user for user in USERS.values() if user["name"] == payload.get("recipient")), None)
    if not host:
        return _secretariat_private(jsonify(error="Choisissez le conseiller à prévenir."), 400)
    slot = meeting["calendar_slot"]
    contact = _crm_contact(data, meeting.get("contact_id")) or {}
    date_fr = datetime.date.fromisoformat(day).strftime("%d/%m/%Y")
    when = f"{date_fr} à {slot['time']}"
    entry = {"id": str(uuid.uuid4()), "type": "autre", "created_at": now.isoformat(), "date": now.strftime("%d/%m/%Y %H:%M"),
             "waiting_key": key, "waiting_recipient_email": host["email"], "callback_motif": "waiting",
             "callback_recipient": host["name"], "crm_contact_id": contact.get("id") or "",
             "nom": slot["person"], "telephone": meeting.get("invitee_phone") or contact.get("telephone") or "",
             "email": meeting.get("invitee_email") or contact.get("mail") or "",
             "rdv": when, "rdv_status": "scheduled", "rdv_date": date_fr, "rdv_time": slot["time"],
             "rdv_mode": "Appel téléphonique", "rdv_name": meeting.get("name") or "Rendez-vous téléphonique",
             "rdv_host_name": meeting.get("host_name") or host["name"],
             "notes": f"{slot['person']} attend votre appel pour le rendez-vous du {when}."}
    entries.append(entry)
    _secretariat_record_callback(data, entry, now)
    save_data(data)
    crm_callback_email.queue_acknowledgement(entry["id"])
    return _secretariat_private(jsonify(ok=True, recipient=host["name"], when=secretariat_calls.date_label(entry["created_at"])), 201)


@app.post("/api/secretariat/suivi-cnaps")
def secretariat_suivi_cnaps():
    role = _secretariat_role()
    if not role:
        return _secretariat_private(jsonify(error="Connexion au secrétariat requise."), 401)
    payload = request.get_json(silent=True) or {}
    data = _load_data_snapshot()
    contact = _secretariat_dossier_contact(data, payload, role)
    if not _secretariat_identity_confirmed(role, contact, payload) or payload.get("confirmed_contact_id") != contact["id"]:
        return _secretariat_private(jsonify(error="Confirmez l’identité de l’appelant."), 403)
    code = secretariat_calls.desk_course_code(_crm_formation_code(contact), SECRETARIAT_FORMATIONS)
    if code not in {"APS", "A3P", "PARCOURS_SECURITE_ALTERNANCE"}:
        return _secretariat_private(jsonify(error="Suivi non applicable à cette formation."), 400)
    from crm_cnaps_tracking import proxy_reglementaire, scoring_snapshot_from_remote
    if str(contact.get("formation") or "").upper().strip() in {"APS", "A3P"}:
        result = _crm_read_reglementaire(contact["id"], refresh_requested=payload.get("refresh") is True)
    else:
        result = proxy_reglementaire(app, contact, cnaps_only=True)
    response = app.make_response(result)
    remote = response.get_json(silent=True) or {}
    if response.status_code == 200 or (response.status_code == 404 and remote.get("reason") == "cnaps_not_found"):
        snapshot = remote.get("scoring_snapshot") or scoring_snapshot_from_remote(remote, response.status_code)
        return _secretariat_private(jsonify(cnaps=secretariat_calls.cnaps_overview(contact, code, snapshot, remote)))
    return _secretariat_private(jsonify(error=f"Le suivi auprès du {SECURITY_AUTHORITY} est momentanément indisponible."), 503)


_SECRETARIAT_CALENDLY_SCHEMA_CACHE = {}
_SECRETARIAT_CALENDLY_SCHEMA_LOCK = threading.Lock()


def _secretariat_booking_schema(url, events):
    def questions(event):
        return [
            {key: question.get(key) for key in ("name", "position", "type", "answer_choices")}
            for question in event.get("custom_questions") or []
            if question.get("enabled") and isinstance(question.get("position"), int)
            and 0 <= question["position"] < 10
        ]

    url = url.partition("?")[0].rstrip("/")
    for event in events:
        if str(event.get("scheduling_url") or "").partition("?")[0].rstrip("/") == url:
            return {
                "questions": questions(event),
                "outbound_call": any(location.get("kind") == "outbound_call"
                                     for location in event.get("locations") or []),
            }
    if url != SECRETARIAT_GENERIC_CALENDLY_URL.rstrip("/"):
        return None

    # A directory forwards the same answers to whichever event the caller picks.
    # Use a phone slot only if no listed event uses that slot for another purpose.
    listed = [event for event in events if not event.get("secret")
              and str(event.get("scheduling_url") or "").startswith(url + "/")]
    if not listed:
        return None
    types_by_position = {}
    for event in listed:
        for question in questions(event):
            types_by_position.setdefault(question["position"], set()).add(question["type"])
    return {
        "questions": [{"position": position, "type": "phone_number"}
                      for position, types in sorted(types_by_position.items()) if types == {"phone_number"}],
        "outbound_call": all([loc.get("kind") for loc in event.get("locations") or []] == ["outbound_call"]
                             for event in listed),
    }


@app.get("/api/secretariat/calendly/prefill-schema")
def secretariat_calendly_prefill_schema():
    """Read public booking fields for an allowlisted agenda, without invitee data."""
    code = str(request.args.get("formation") or "").strip()
    if code and code not in SECRETARIAT_FORMATIONS:
        return jsonify({"error": "Formation inconnue."}), 404
    url = SECRETARIAT_FORMATIONS.get(code, {}).get(
        "calendly", SECRETARIAT_GENERIC_CALENDLY_URL,
    )
    now = time.monotonic()
    with _SECRETARIAT_CALENDLY_SCHEMA_LOCK:
        cached_at, schema = _SECRETARIAT_CALENDLY_SCHEMA_CACHE.get(url, (0, None))
        if schema is not None and now - cached_at < 600:
            return jsonify(schema)
        fallback = schema or {"questions": [], "outbound_call": False}
        if not _calendly_token():
            return jsonify(fallback)
        try:
            events = _calendly_event_types_for_context(_load_data_snapshot())
            schema = _secretariat_booking_schema(url, events)
        except (CalendlyAPIError, RuntimeError, requests.RequestException):
            return jsonify(fallback)
        if schema is None:
            return jsonify(fallback)
        _SECRETARIAT_CALENDLY_SCHEMA_CACHE[url] = (now, schema)
    return jsonify(schema)


def _secretariat_call_key(payload):
    key = payload.get("call_key") or ""
    return hashlib.sha256(key.encode()).hexdigest() if isinstance(key, str) and re.fullmatch(r"[a-f0-9]{32}", key) else ""


def _secretariat_receipt(entry):
    fields = ("id", "type", "formation", "rdv", "rdv_date", "rdv_time", "rdv_status",
              "devis", "callback_requested", "callback_recipient", "callback_due_at", "financement_a_confirmer")
    details = {key: entry.get(key) for key in fields}
    if entry.get("desk_submission_id"):
        details["submission_id"] = entry["desk_submission_id"]
    details["quote_created"] = bool(entry.get("devis_id"))
    details["linked"] = bool(entry.get("crm_contact_id"))
    messages = {channel: secretariat_calls.delivery_state(entry, channel) for channel in ("email", "sms")
                if entry.get("type") == "formation"}
    return jsonify(ok=True, demande=details, messages=messages)


def _secretariat_record_callback(data, entry, now):
    entry.update(callback_status="pending", callback_status_updated_at=now.isoformat(),
                 callback_processed_at="", callback_processed_by="", statut="À traiter")
    _, contact = _crm_prepare_callback_request(data, entry)
    if contact:
        _crm_ensure_secretariat_publication(contact, entry)
        contact["updated_at"] = _crm_now()


@app.route("/api/secretariat/demandes", methods=["POST"])
@_serialize_secretariat_delivery
def api_secretariat_demandes():
    payload = request.get_json(silent=True) or {}
    if payload.get("type") not in {"formation", "autre"}:
        return jsonify({"ok": False, "error": "Type de demande invalide"}), 400
    if payload.get("desk_session_required") is True:
        if not _secretariat_role():
            return _secretariat_private(jsonify(error="Reconnectez-vous pour enregistrer cet appel."), 401)
        crm_external_access._require_csrf()
    call_key = _secretariat_call_key(payload)
    if "call_key" in payload and not call_key:
        return jsonify(error="Identifiant de l’appel invalide."), 400
    data_store = load_data()
    entries = data_store.setdefault("secretariat_demandes", [])
    previous = next((row for row in reversed(entries) if call_key and row.get("call_key_hash") == call_key), None)
    if previous and previous.get("desk_completed"):
        return _secretariat_receipt(previous), 200
    now = datetime.datetime.now(pytz.timezone("Europe/Paris"))
    entry = {
        "id": str(uuid.uuid4()),
        "type": payload.get("type"),
        "formation": payload.get("formation", ""),
        "formation_date_souhaitee": str(payload.get("formation_date_souhaitee", "")).strip(),
        "nom": str(payload.get("nom", "")).strip(),
        "prenom": str(payload.get("prenom", "")).strip(),
        "nom_famille": str(payload.get("nom_famille", "")).strip(),
        "formation_centre": str(payload.get("formation_centre", "")).strip(),
        "formation_session_label": str(payload.get("formation_session_label", "")).strip(),
        "formation_date_examen": str(payload.get("formation_date_examen", "")).strip(),
        "formation_date_status": "a_definir" if payload.get("formation_date_status") == "a_definir" else "",
        "rentree_souhaitee": str(payload.get("rentree_souhaitee") or "").strip()[:100],
        "callback_motif": payload.get("callback_motif") if payload.get("callback_motif") in ("suivi", "formation") else "message",
        "callback_recipient": str(payload.get("callback_recipient") or "").strip(),
        "telephone": str(payload.get("telephone", "")).strip(),
        "email": str(payload.get("email", "")).strip(),
        "crm_contact_id": str(payload.get("crm_contact_id", "")).strip(),
        "notes": str(payload.get("notes", "")).strip(),
        "devis": str(payload.get("devis", "")).strip(),
        "rdv": str(payload.get("rdv", "")).strip(),
        "rdv_status": str(payload.get("rdv_status", "")).strip(),
        "rdv_date": str(payload.get("rdv_date", "")).strip(),
        "rdv_time": str(payload.get("rdv_time", "")).strip(),
        "rdv_mode": str(payload.get("rdv_mode", "")).strip(),
        "rdv_url": str(payload.get("rdv_url", "")).strip(),
        "calendly_url": str(payload.get("calendly_url", "")).strip(),
        "cpf_consulte": str(payload.get("cpf_consulte", "")).strip(),
        "cpf_montant": str(payload.get("cpf_montant", "")).strip(),
        "inscrit_ft": payload.get("inscrit_ft") if payload.get("inscrit_ft") in ("OUI", "NON", "A_CONFIRMER") else "",
        "france_travail": str(payload.get("france_travail", "")).strip(),
        "france_travail_status": str(payload.get("france_travail_status", "")).strip(),
        "ft_refus_ok": str(payload.get("ft_refus_ok", "")).strip(),
        "financement_perso": str(payload.get("financement_perso", "")).strip(),
        "identite_numerique": str(payload.get("identite_numerique", "")).strip(),
        "ssiap_secourisme_valide": str(payload.get("ssiap_secourisme_valide", "")).strip(),
        "cnaps_ok": str(payload.get("cnaps_ok", "")).strip(),
        "cnaps_status": str(payload.get("cnaps_status", "")).strip(),
        "garde_vue": str(payload.get("garde_vue", "")).strip(),
        "titre_sejour": str(payload.get("titre_sejour", "")).strip(),
        "statut": payload.get("statut", "Traité"),
        "created_at": now.isoformat(),
        "date": now.strftime("%d/%m/%Y %H:%M"),
    }
    if isinstance(payload.get("appel_whatsapp"), bool) and _secretariat_role():
        entry["appel_whatsapp"] = payload["appel_whatsapp"]
    if entry["type"] == "formation" and entry["formation"] == "SSIAP3":
        centre, _ = _secretariat_session_details(entry)
        if centre and "SSIAP3" not in INFORMATION_FORM_CENTRES.get(centre, {}).get("formations", ()):
            return jsonify(ok=False, error="La formation SSIAP 3 est proposée à Puget-sur-Argens."), 400
    if entry["callback_recipient"] and entry["callback_recipient"] not in {
        member["name"] for member in USERS.values()
    }:
        return jsonify({"ok": False, "error": "Choisissez un destinataire proposé dans la liste."}), 400
    if entry["type"] == "formation" and secretariat_calls.prospect_wants_callback(
        payload.get("prospect_callback"), entry["notes"]
    ):
        entry.update(callback_requested=True, callback_motif="formation")
    if secretariat_calls.is_callback_request(entry):
        if call_key and _secretariat_role() and payload.get("share_with_desk") is True:
            entry["desk_shared_note"] = True
        try:
            entry["callback_due_at"] = secretariat_calls.callback_deadline(payload.get("callback_due_at"))
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        if call_key and (not _normaliser_telephone_sms(entry["telephone"]) or not entry["notes"]):
            return jsonify(error="Indiquez un numéro de rappel valide et le motif du rappel."), 400
    if payload.get("desk_calendly_booked") is True:
        receipt = confirmed_receipt(sys.modules[__name__], call_key, entry)
        if not receipt:
            return jsonify(error="Le rendez-vous réservé ne correspond plus à cet appel. Vérifiez les coordonnées."), 409
        entry.update(rdv=receipt["label"], rdv_status="scheduled", rdv_date=receipt["date"],
                     rdv_time=receipt["time"], rdv_mode=receipt["mode"], rdv_name=receipt["name"],
                     rdv_invitee_uri=receipt["invitee_uri"], rdv_event_uri=receipt["event_uri"])
    if call_key:
        entry["call_key_hash"] = call_key
        submission_id = payload.get("submission_id")
        if isinstance(submission_id, str) and re.fullmatch(r"[a-f0-9]{32}", submission_id):
            entry["desk_submission_id"] = submission_id
    if entry["formation_date_status"] == "a_definir":
        for field in ("formation_date_souhaitee", "formation_session_label", "formation_date_examen"):
            entry[field] = ""
    if entry["formation"] == "PARCOURS_SECURITE_ALTERNANCE":
        entry["calendly_url"] = SECRETARIAT_FORMATIONS[entry["formation"]]["calendly"]
    if (SECRETARIAT_FORMATIONS.get(entry["formation"], {}).get("apprenticeship")
            or entry["formation"].startswith("BTS_")):
        # A previous individual training choice must not qualify an apprenticeship request.
        for field in ("cpf_consulte", "cpf_montant", "inscrit_ft", "france_travail", "ft_refus_ok",
                      "financement_perso", "identite_numerique", "cnaps_ok", "garde_vue", "titre_sejour", "devis"):
            entry[field] = ""
    secretariat_calls.collect_pending_financing(entry, payload)
    if entry["type"] == "autre":
        matched_contact = _secretariat_existing_crm_contact(data_store, entry)
        entry["crm_contact_id"] = matched_contact.get("id", "") if matched_contact else ""
    # Le formulaire formation crée déjà une ligne « RDV à prendre ». La dernière
    # étape du parcours l'enrichit au lieu de créer un doublon dans le journal.
    def is_same_recent_submission(row):
        if (row.get("call_key_hash") or row.get("type", "formation") != "formation" or entry["type"] != "formation"
                or row.get("formation") != entry["formation"] or row.get("telephone") != entry["telephone"]):
            return False
        if row.get("statut") == "RDV à prendre":
            return not call_key or row.get("email", "") == entry["email"]
        if call_key:
            return False
        try:
            created = datetime.datetime.fromisoformat(str(row.get("created_at")))
            return abs((now - created).total_seconds()) < 300 and row.get("email", "") == entry["email"]
        except (TypeError, ValueError):
            return False
    existing = previous or next((row for row in reversed(entries) if is_same_recent_submission(row)), None)
    if existing:
        created_at, date_label, entry_id = existing.get("created_at"), existing.get("date"), existing.get("id")
        existing.update(entry)
        existing.update({"created_at": created_at, "date": date_label, "id": entry_id})
        entry = existing
    else:
        entries.append(entry)

    # Une « autre demande » reste une demande de rappel indépendante. Elle ne
    # doit jamais créer de piste ni être envoyée à Salesforce. Lorsqu'une fiche
    # existe déjà, la demande est seulement liée et consignée dans son journal.
    if entry["type"] == "autre":
        _secretariat_record_callback(data_store, entry, now)
        _secretariat_apply_whatsapp_preference(_crm_contact(data_store, entry.get("crm_contact_id")), entry)
        if call_key:
            entry["desk_completed"] = True
        save_data(data_store)
        crm_callback_email.queue_acknowledgement(entry["id"])
        if call_key:
            return _secretariat_receipt(entry), 201
        return jsonify({
            "ok": True,
            "demande": entry,
            "crm_contact_id": entry.get("crm_contact_id") or None,
            "messages": {},
        }), 201

    # Les demandes de renseignements formation conservent leur fonctionnement :
    # piste CRM, rapprochement non destructif et envoi Salesforce si elle est neuve.
    contact_count_before = len(data_store.get("crm_contacts", []))
    name_parts = entry["nom"].split(None, 1)
    crm_payload = {
        "prenom": str(entry.get("prenom") or (name_parts[0] if name_parts else "")).strip(),
        "nom": str(entry.get("nom_famille") or (name_parts[1] if len(name_parts) > 1 else (name_parts[0] if name_parts else "Sans nom"))).strip(),
        "mail": entry["email"],
        "telephone": entry["telephone"],
        "formation": entry["formation"],
        "source_formulaire": "assistant-secretariat",
        "origine": "Secrétariat",
        "cpf_consulte": entry["cpf_consulte"],
        "cpf_montant": entry["cpf_montant"],
        "inscrit_ft": entry["inscrit_ft"],
        "france_travail": entry["france_travail"],
        "ft_refus_ok": entry["ft_refus_ok"],
        "financement_perso": entry["financement_perso"],
        "identite_numerique": entry["identite_numerique"],
        "cnaps_ok": entry["cnaps_ok"],
        "garde_vue": entry["garde_vue"],
        "titre_sejour": entry["titre_sejour"],
        "infos_complementaires": "\n".join(filter(None, [
            "Appel traité par le secrétariat",
            f"Type de demande : {entry['type']}",
            f"Session souhaitée : {entry['formation_date_souhaitee']}" if entry["formation_date_souhaitee"] else "",
            f"{_secretariat_period_label(entry)} : {entry['rentree_souhaitee']}" if entry["rentree_souhaitee"] else "",
            f"Notes : {entry['notes']}" if entry["notes"] else "",
            secretariat_calls.funding_note(entry),
            f"Rendez-vous : {entry['rdv']}" if entry["rdv"] else "",
            "Appel demandé sur WhatsApp" if entry.get("appel_whatsapp") is True else "",
            f"Devis demandé : {entry['devis']}" if entry["devis"] else "",
        ])),
    }
    centre_code, session_label = _secretariat_session_details(entry)
    # Salesforce expects these exact generic form keys. Without them, its lead
    # received neither the selected campus nor the requested training dates.
    crm_payload.update({"centre": centre_code, "dates": session_label})
    crm_contact = _crm_create_contact_from_secretariat(data_store, entry, crm_payload, refresh_registration=True)
    if entry.get("callback_requested"):
        _crm_prepare_callback_request(data_store, entry)
    if crm_contact:
        _secretariat_apply_whatsapp_preference(crm_contact, entry)
        _crm_ensure_secretariat_publication(crm_contact, entry)
    creates_new_lead = len(data_store.get("crm_contacts", [])) > contact_count_before
    message_results = {}
    if entry["type"] == "formation" and crm_contact:
        _secretariat_refresh_calendly_appointments(data_store, entry, crm_contact)
        _secretariat_hydrate_appointment_from_crm(data_store, entry, crm_contact)
        _ensure_secretariat_quote(data_store, entry, crm_contact)
        message_results = _send_secretariat_information_messages(data_store, entry, crm_contact)
    if call_key:
        entry["desk_completed"] = True
    save_data(data_store)
    if entry.get("callback_requested"):
        crm_callback_email.queue_acknowledgement(entry["id"])
    if creates_new_lead:
        creer_piste_salesforce(crm_payload)
    if call_key:
        return _secretariat_receipt(entry), 201
    return jsonify({
        "ok": True,
        "demande": entry,
        "crm_contact_id": crm_contact.get("id") if creates_new_lead and crm_contact else None,
        "messages": message_results,
    }), 201


@app.post("/api/secretariat/demandes/<request_id>/information-manquante")
def secretariat_missing_information(request_id):
    if not _secretariat_role():
        return _secretariat_private(jsonify(error="Connectez-vous au secrétariat pour envoyer un signalement."), 401)
    crm_external_access._require_csrf()
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict) or not isinstance(payload.get("message"), str):
        return _secretariat_private(jsonify(error="Saisissez l’information qui vous a manqué."), 400)
    message = payload["message"].strip()
    if not 1 <= len(message) <= 2000:
        return _secretariat_private(jsonify(error="Saisissez un signalement de 1 à 2 000 caractères."), 400)
    key = _secretariat_call_key(payload)

    def completed_call(data):
        return next((row for row in data.get("secretariat_demandes", [])
                     if row.get("id") == request_id and row.get("desk_completed")), None)

    with _DATA_WRITE_LOCK:
        data = load_data()
        entry = completed_call(data)
        if not key or not entry or not hmac.compare_digest(entry.get("call_key_hash", ""), key):
            return _secretariat_private(jsonify(error="Cet appel enregistré est introuvable."), 404)
        report = entry.get("missing_information") or {}
        if report.get("status") in {"sent", "sending", "unknown"}:
            if report.get("message") != message:
                return _secretariat_private(jsonify(error="Le texte initial a été conservé pour cet appel. Le nouveau texte n’a pas été envoyé."), 409)
            return _secretariat_private(jsonify(status="sent" if report["status"] == "sent" else "unknown"))

        course = SECRETARIAT_FORMATIONS.get(entry.get("formation"), {}).get("label")
        operator = (current_user() or {}).get("name") or "Secrétariat"
        entry["missing_information"] = {"message": message, "operator": operator, "attempted_at": _crm_now(),
                                        "status": "sending", "revision": report.get("revision", 0) + 1}
        save_data(data)
        lines = [f"Signalement de {operator}."]
        if entry.get("date"):
            lines.append(f"Appel du {entry['date']}.")
    del data, entry
    if course:
        lines.append(f"Formation · {course}")
    lines.extend(["", "Information manquante pendant l’appel", message])
    body = "\n".join(lines)
    # Share the SMTP/Brevo guard that suppresses fallback after an ambiguous acknowledgement.
    token = _CALLBACK_EMAIL_DELIVERY.set(True)
    try:
        sent = send_email_html("clement@integraleacademy.com", "Secrétariat · Information manquante",
                               body, "<p>" + html_module.escape(body).replace("\n", "<br>") + "</p>")
        status = "sent" if sent else "failed"
    except Exception:
        app.logger.warning("Desk feedback email delivery unconfirmed")
        status = "unknown"
    finally:
        _CALLBACK_EMAIL_DELIVERY.reset(token)
    with _DATA_WRITE_LOCK:
        data = load_data()
        report = completed_call(data)["missing_information"]
        report.update(status=status, revision=report["revision"] + 1)
        save_data(data)
    if status == "failed":
        return _secretariat_private(jsonify(error="L’e-mail n’a pas pu être envoyé. Vous pouvez réessayer."), 503)
    return _secretariat_private(jsonify(status=status))


@app.post("/api/secretariat/demandes/<request_id>/renvoyer/<channel>")
@_serialize_secretariat_delivery
def secretariat_retry_channel(request_id, channel):
    payload = request.get_json(silent=True) or {}
    key = _secretariat_call_key(payload)
    data = load_data()
    entry = next((row for row in data.get("secretariat_demandes", [])
                  if row.get("id") == request_id and row.get("type") == "formation"), None)
    if channel not in {"email", "sms"} or not key or not entry or not hmac.compare_digest(entry.get("call_key_hash", ""), key):
        return jsonify(error="Cette demande de renvoi est indisponible."), 404
    state = secretariat_calls.delivery_state(entry, channel)
    if state == "sent":
        return _secretariat_receipt(entry)
    if state != "failed":
        return jsonify(error="Seul un envoi en échec peut être relancé."), 409
    recipient = str(payload.get("recipient") or "").strip()
    is_email = channel == "email"
    if is_email:
        valid = len(recipient) <= 254 and re.fullmatch(r"[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+", recipient)
    else:
        valid = re.fullmatch(r"[+\d() .-]{8,30}", recipient) and re.fullmatch(r"[1-9]\d{7,14}", _normaliser_telephone_sms(recipient))
    if not valid:
        return jsonify(error="Vérifiez l’adresse e-mail." if is_email else "Vérifiez le numéro de téléphone."), 400
    contact = _crm_contact(data, entry.get("crm_contact_id"))
    if not contact:
        return jsonify(error="La fiche liée doit être vérifiée dans le CRM."), 409
    field = "email" if is_email else "telephone"
    crm_field = "mail" if is_email else "telephone"
    normalize = _crm_normalize_email if is_email else _crm_normalize_phone
    if normalize(recipient) != normalize(entry.get(field)):
        staff = (current_user() or {}).get("email", "").lower() in USERS
        own_lead = contact.get("source_secretariat_id") == entry.get("id")
        if not (staff or own_lead or normalize(contact.get(crm_field)) == normalize(recipient)):
            return jsonify(error="Connectez-vous au CRM pour corriger le destinataire de cette fiche existante."), 403
        if any(c.get("id") != contact.get("id") and normalize(c.get(crm_field)) == normalize(recipient)
               for c in data.get("crm_contacts", [])):
            return jsonify(error="Cette coordonnée est déjà liée à une autre fiche. Faites vérifier le destinataire."), 409
        if not contact.get(crm_field) or normalize(contact.get(crm_field)) == normalize(entry.get(field)):
            contact[crm_field] = recipient
            contact["updated_at"] = _crm_now()
        for quote in data.get("demandes", []):
            if quote.get("id") == entry.get("devis_id") and quote.get("source_secretariat_id") == entry["id"]:
                if normalize(quote.get(crm_field)) == normalize(entry.get(field)):
                    quote[crm_field] = recipient
                details = quote.get("details")
                try:
                    values = json.loads(details) if isinstance(details, str) else details
                except ValueError:
                    values = None
                if isinstance(values, dict) and normalize(values.get(crm_field)) == normalize(entry.get(field)):
                    values[crm_field] = recipient
                    quote["details"] = json.dumps(values, ensure_ascii=False) if isinstance(details, str) else values
                break
        entry[field] = recipient
    _send_secretariat_information_messages(data, entry, contact, only=channel)
    save_data(data)
    return _secretariat_receipt(entry)


def _secretariat_ai_context(formation_code):
    """Use the same course, sessions and reference tariffs as the call sheet."""
    if formation_code not in SECRETARIAT_FORMATIONS:
        return None
    course = next(item for item in _secretariat_catalogue(load_data()) if item["code"] == formation_code)
    price = " · ".join(f"{year} : {_eur_display(amount)}" for year, amount in course["session_fees"].items())
    return {
        **course, "nom": course["label"], "price": price or course["price"],
        "centres_et_sessions": [{"centre": item["label"], "sessions": item["sessions"]} for item in course["centres"]],
        "demande_france_travail": FUNDING_REQUEST_HELP,
        **({"titre_de_sejour": residence_permit_help(datetime.datetime.now(secretariat_calls.PARIS).date())}
           if formation_code in {"APS", "A3P"} else {}),
    }


def _call_secretariat_ai(formation_code, task, conversation=None):
    context = _secretariat_ai_context(formation_code)
    if context is None:
        return None
    website_context = _secretariat_website_context(formation_code, task)
    started = time.monotonic()
    system = (
        "Tu aides le secrétariat d'Intégrale Academy pendant un appel. Réponds en français, "
        "de façon claire et directement exploitable. Utilise EXCLUSIVEMENT la fiche fiable et les "
        "extraits du site officiel integraleacademy.com fournis ci-dessous, y compris pour les dates, "
        f"tarifs et règles. Emploie toujours le libellé exact « {SECURITY_AUTHORITY} ». Pour les démarches, "
        "suis les consignes du centre dans la fiche : le centre prépare et dépose la demande d’autorisation préalable avec le candidat. "
        "Pour les dates de chaque modalité, utilise uniquement les périodes confirmées de la session demandée. N'invente jamais et ne "
        "complète pas avec tes connaissances générales. Si la réponse n'est explicitement présente "
        "dans aucune des deux sources, réponds exactement : « Cette information n’est pas disponible "
        "dans la fiche de la formation ni sur le site officiel. »"
    )
    history = conversation or []
    user = (f"FICHE FIABLE :\n{json.dumps(context, ensure_ascii=False)}\n\n"
            f"EXTRAITS ACTUELS DU SITE OFFICIEL :\n{website_context or 'Site officiel temporairement inaccessible.'}\n\n"
            f"HISTORIQUE SUR CETTE FORMATION :\n{json.dumps(history, ensure_ascii=False)}\n\n"
            f"TÂCHE :\n{task}")
    try:
        return authority_wording(_crm_ai(system, user, max_tokens=900))
    finally:
        app.logger.info("Appel IA secrétariat formation=%s durée_ms=%d",
                        formation_code, round((time.monotonic() - started) * 1000))


@app.route("/api/secretariat/formations/<formation_code>/ai/question", methods=["POST"])
def api_secretariat_ai_question(formation_code):
    payload = request.get_json(silent=True) or {}
    question = str(payload.get("question", "")).strip()
    if not question:
        return jsonify({"ok": False, "error": "Écrivez une question."}), 400
    if len(question) > 500:
        return jsonify({"ok": False, "error": "La question est trop longue (500 caractères maximum)."}), 400
    conversation = payload.get("conversation", [])
    if not isinstance(conversation, list):
        return jsonify({"ok": False, "error": "Historique de conversation invalide."}), 400
    clean_history = []
    for item in conversation[-8:]:
        if not isinstance(item, dict):
            continue
        clean_history.append({"question": str(item.get("question", ""))[:500],
                              "answer": str(item.get("answer", ""))[:2000]})
    if formation_code not in SECRETARIAT_FORMATIONS:
        return jsonify({"ok": False, "error": "Formation inconnue."}), 404
    try:
        reply = _call_secretariat_ai(formation_code,
            f"Réponds à cette question en 2 à 5 phrases : {question}", clean_history)
        return jsonify({"ok": True, "reply": reply})
    except Exception:
        app.logger.exception("Assistant IA du secrétariat indisponible")
        return jsonify({"ok": False, "error": "L’assistant IA est momentanément indisponible. Réessayez plus tard."}), 503


@app.route("/api/secretariat/formations/<formation_code>/ai/key-information", methods=["POST"])
def api_secretariat_ai_key_information(formation_code):
    if formation_code not in SECRETARIAT_FORMATIONS:
        return jsonify({"ok": False, "error": "Formation inconnue."}), 404
    task = ("Crée une synthèse structurée et facile à lire : nom, objectif, débouchés, public, prérequis, "
            f"conditions du {SECURITY_AUTHORITY}, tarif, durée, modalité, centres et prochaines dates, financements, déroulement, "
            "examen, certification et points importants. Termine par « Résumé oral (30 à 45 secondes) » avec "
            "un texte naturel à lire. Omet les rubriques sans donnée plutôt que de les inventer.")
    try:
        return jsonify({"ok": True, "summary": _call_secretariat_ai(formation_code, task)})
    except Exception:
        app.logger.exception("Synthèse IA du secrétariat indisponible")
        return jsonify({"ok": False, "error": "La génération IA est momentanément indisponible. Réessayez plus tard."}), 503


@app.route("/api/secretariat/ai/request-summary", methods=["POST"])
def api_secretariat_ai_request_summary():
    """Turn the optional call qualification fields into a CRM-ready note."""
    payload = request.get_json(silent=True) or {}
    formation_code = str(payload.get("formation", "")).strip()
    if formation_code and formation_code not in SECRETARIAT_FORMATIONS:
        return jsonify({"ok": False, "error": "Formation inconnue."}), 400

    allowed_fields = {
        "type": "Type de demande", "nom": "Appelant", "telephone": "Téléphone",
        "email": "E-mail", "rdv": "Rendez-vous téléphonique",
        "cpf_consulte": "Compte CPF consulté", "cpf_montant": "Montant CPF disponible",
        "inscrit_ft": "Inscription à France Travail",
        "france_travail": "Financement France Travail souhaité",
        "ft_refus_ok": "Financement personnel en cas de refus France Travail",
        "financement_perso": "Financement personnel ou reste à charge possible",
        "identite_numerique": "Identité Numérique La Poste créée",
        "cnaps_ok": f"Carte professionnelle du {SECURITY_AUTHORITY} valide",
        "garde_vue": "Garde à vue ou prise d’empreintes",
        "titre_sejour": "Titre de séjour", "devis": "Devis détaillé",
        "formation_date_souhaitee": "Session de formation souhaitée",
    }
    facts = {label: str(payload.get(key, "")).strip()[:1000]
             for key, label in allowed_fields.items() if str(payload.get(key, "")).strip()}
    precision = str(payload.get("precision", "")).strip()[:4000]
    current_summary = str(payload.get("summary", "")).strip()[:6000]
    context = _secretariat_ai_context(formation_code) if formation_code else None
    system = (
        "Tu rédiges la note transmise au CRM d'Intégrale Academy après un appel téléphonique. "
        "Écris en français professionnel, clair, concis et factuel. N'invente aucune information. "
        "Mentionne la formation souhaitée, les prochaines dates disponibles, le financement, les "
        "conditions réglementaires et le rendez-vous uniquement lorsque ces éléments sont fournis. "
        f"Omets toute donnée non renseignée. Pour les autorisations, utilise le libellé « {SECURITY_AUTHORITY} »."
    )
    user = (
        f"DONNÉES DE L'APPEL :\n{json.dumps(facts, ensure_ascii=False)}\n\n"
        f"FICHE FIABLE DE LA FORMATION :\n{json.dumps(context, ensure_ascii=False)}\n\n"
        f"RÉSUMÉ DÉJÀ PROPOSÉ :\n{current_summary}\n\n"
        f"PRÉCISIONS LIBRES DE LA SECRÉTAIRE :\n{precision}\n\n"
        "Rédige le résumé final à envoyer au CRM en un court paragraphe structuré."
    )
    try:
        summary = authority_wording(_crm_ai(system, user, max_tokens=700))
        return jsonify({"ok": True, "summary": summary})
    except Exception:
        app.logger.exception("Résumé IA de la demande du secrétariat indisponible")
        return jsonify({"ok": False, "error": "La reformulation IA est momentanément indisponible. Réessayez plus tard."}), 503


@app.route("/api/secretariat/calendly/appointment", methods=["POST"])
def api_secretariat_calendly_appointment():
    """Find the telephone booking made while the secretariat form is open."""
    payload = request.get_json(silent=True) or {}
    email = _crm_normalize_email(payload.get("email"))
    telephone = str(payload.get("telephone") or "").strip()
    if not email and not _crm_normalize_phone(telephone):
        return jsonify({"appointment": None})

    # Preview on a copy. The definitive CRM link is made only when the request
    # is submitted, so merely opening the summary never creates CRM records.
    data = copy.deepcopy(load_data())
    entry = {"email": email, "telephone": telephone}
    # Reuse the existing CRM contact when the caller is already known.  A
    # Calendly appointment can legitimately be linked only by ``contact_id``
    # (for example after a targeted CRM refresh), while its cached invitee
    # e-mail/phone is missing or differs from the values collected during the
    # call.  Using a synthetic id unconditionally made that valid link
    # invisible to the secretariat preview.
    contact = (
        _crm_calendly_contact_by_email(data, email)
        or _crm_calendly_contact_by_phone(data, telephone)
    )
    if not contact:
        contact = {
            "id": "secretariat-calendly-preview",
            "mail": email,
            "telephone": telephone,
            "formulaire": {},
        }
    _secretariat_refresh_calendly_appointments(data, entry, contact)
    appointment = _secretariat_hydrate_appointment_from_crm(data, entry, contact)
    if not appointment:
        return jsonify({"appointment": None})
    return jsonify({"appointment": {
        "date": entry.get("rdv_date"),
        "time": entry.get("rdv_time"),
        "mode": entry.get("rdv_mode"),
        "label": entry.get("rdv"),
        "name": appointment.get("name") or "Rendez-vous téléphonique",
    }})


@app.route("/api/secretariat/assistant", methods=["POST"])
def api_secretariat_assistant():
    """Compatibility endpoint for existing clients."""
    payload = request.get_json(silent=True) or {}
    formation_code = str(payload.get("formation", "")).strip()
    if formation_code not in SECRETARIAT_FORMATIONS:
        return jsonify({"ok": False, "error": "Formation inconnue."}), 400
    payload["question"] = payload.get("message", "")
    with app.test_request_context(json=payload):
        return api_secretariat_ai_question(formation_code)


@app.get("/inscriptions")
def inscriptions_vtc():
    """Parcours public d'inscription CPF réservé à la formation VTC."""
    return render_template(
        "inscriptions_vtc.html",
        cpf_registration_url=VTC_CPF_REGISTRATION_URL,
    )


@app.route("/demande-informations-formations", methods=["GET", "POST"])
def demande_informations_formations():
    data_store = load_data()

    if request.method == "POST":
        form_data = request.form.to_dict()
        if form_data.get("centre") and form_data["centre"] not in INFORMATION_FORM_CENTRES:
            abort(400, description="Ce centre n’est plus proposé. Rouvrez le formulaire pour choisir votre lieu de formation.")
        if form_data.get("formation") == "SSIAP3":
            centre = INFORMATION_FORM_CENTRES.get(form_data.get("centre"), {})
            if "SSIAP3" not in centre.get("formations", ()):
                abort(400, description="Sélectionnez Puget-sur-Argens pour la formation SSIAP 3.")
        exam_id = form_data.get("website_vtc_exam_id")
        if exam_id:
            now = datetime.datetime.now(pytz.timezone("Europe/Paris"))
            exam = crm_public_sessions.website_course_selection(exam_id, form_data.get("formation"), {}, now, _session_date_range)
            if not exam or form_data.get("formation") != "VTC" or any(
                form_data.get(field) != exam[key] for field, key in (("centre", "centre"), ("dates", "label"), ("date_examen", "date_examen"))
            ):
                rows = get_upcoming_formation_sessions(data_store).get("cote_azur", {}).get("VTC", [])
                return jsonify(error="Cet examen n’est plus disponible. Choisissez une autre date.",
                               session_choices=rows, full_sessions=[]), 409
        if form_data.get("dates") and form_data.get("formation") in crm_managed_sessions.PLANNING_COURSES:
            course, centre = form_data["formation"], form_data.get("centre")
            catalogue = crm_managed_sessions.read()
            def offered_choices():
                yield from get_upcoming_formation_sessions(data_store).get(centre, {}).get(course, [])
                website_id = form_data.get("ssiap_session_id", "")
                if course == "SSIAP" and centre == "cote_azur" and website_id:
                    today = datetime.datetime.now(pytz.timezone("Europe/Paris")).date()
                    choice = crm_public_sessions.website_ssiap_selection(website_id, form_data.get("ssiap_formule"), today, course)
                    verified = crm_managed_sessions.website_selection(choice, catalogue, _session_date_range)
                    if verified:
                        yield verified
            if not crm_managed_sessions.requested_date_available(catalogue, form_data, _session_date_range, offered_choices):
                rows = [crm_public_sessions.display_session(row) for row in offered_choices()]
                return jsonify(error="Cette session n’est plus proposée à ces dates. Vérifiez les choix disponibles.",
                               session_choices=[r for r in rows if not r.get("full")],
                               full_sessions=[r for r in rows if r.get("full")]), 409
        creer_piste_salesforce(request.form)
        form_data.update(_crm_google_ads_tracking_fields(form_data))

        prospect_chaud = (
            form_data.get("cpf_consulte") == "OUI"
            and form_data.get("france_travail") == "NON"
            and form_data.get("financement_perso") == "OUI"
            and form_data.get("identite_numerique") == "OUI"
        )

        demande_id = str(uuid.uuid4())
        demande_entry = {
            "id": demande_id,
            "nom": form_data.get("nom", "").strip(),
            "prenom": form_data.get("prenom", "").strip(),
            "telephone": form_data.get("telephone", "").strip(),
            "mail": form_data.get("mail", "").strip(),
            "motif": "Demande d’informations formations Intégrale Academy",
            "details": json.dumps(form_data, ensure_ascii=False),
            "date": datetime.datetime.now(pytz.timezone("Europe/Paris")).strftime("%d/%m/%Y %H:%M"),
            "statut": "Non traité",
            "attribution": "",
            "commentaire": "",
            "commentaire_admin": "",
            "mail_confirme": "",
            "mail_erreur": "",
            "mail_contenu": "",
            "mail_html": "",
            "pieces_jointes": [],
            "reponses": [],
            "is_doublon": False,
            "rappel_date": "",
            "plage": "",
            "notation_interne": "CHAUD" if prospect_chaud else "",
            "source": "demande_infos_formations"
        }
        data_store.setdefault("demandes", []).append(demande_entry)
        if form_data.get("source_secretariat") == "1":
            now_secretariat = datetime.datetime.now(pytz.timezone("Europe/Paris"))
            data_store.setdefault("secretariat_demandes", []).append({
                "id": str(uuid.uuid4()), "type": "formation",
                "formation": form_data.get("formation", ""),
                "nom": " ".join(filter(None, [demande_entry["prenom"], demande_entry["nom"]])),
                "telephone": demande_entry["telephone"], "email": demande_entry["mail"],
                "notes": form_data.get("commentaires_secretariat", "").strip(),
                "rdv": form_data.get("rdv_telephonique", "").strip(),
                "statut": "Traité" if form_data.get("rdv_telephonique") else "RDV à prendre",
                "created_at": now_secretariat.isoformat(),
                "date": now_secretariat.strftime("%d/%m/%Y %H:%M"),
            })
        _supprimer_brouillon_formulaire_soumis(data_store, form_data)

        if form_data.get("souhaite_devis") != "OUI":
            rappel = {
                "id": str(uuid.uuid4()),
                "source_devis_id": demande_id,
                "nom": demande_entry["nom"],
                "prenom": demande_entry["prenom"],
                "telephone": demande_entry["telephone"],
                "mail": demande_entry["mail"],
                "motif": "personne à rappeler",
                "details": (
                    "Demande d’informations formations soumise.\n"
                    f"Formation : {form_data.get('formation', 'Non précisée')}\n"
                    f"Lieu : {form_data.get('centre', 'Non précisé')}\n"
                    f"Date : {form_data.get('dates', 'Non précisée')}"
                ),
                "date": datetime.datetime.now(pytz.timezone("Europe/Paris")).strftime("%d/%m/%Y %H:%M"),
                "statut": "A rappeler",
                "attribution": "Mohamed",
                "commentaire": "",
                "commentaire_admin": "",
                "mail_confirme": "",
                "mail_erreur": "",
                "mail_contenu": "",
                "mail_html": "",
                "pieces_jointes": [],
                "reponses": [],
                "is_doublon": False,
                "rappel_date": "",
                "plage": ""
            }
            data_store["demandes"].append(rappel)

            try:
                envoyer_mail_attribution_mohamed(rappel)
            except:
                pass

        formation_label = PLAN_FORMATIONS.get(form_data.get("formation"), form_data.get("formation", "Formation"))
        prenom = form_data.get("prenom", "")

        devis_id = str(uuid.uuid4())
        token_plan = uuid.uuid4().hex
        devis_payload = {
            "nom": form_data.get("nom", "").strip(),
            "prenom": form_data.get("prenom", "").strip(),
            "telephone": form_data.get("telephone", "").strip(),
            "mail": form_data.get("mail", "").strip(),
            "formation": form_data.get("formation", ""),
            "dates": form_data.get("dates", ""),
            "centre": form_data.get("centre", ""),
            "date_examen": form_data.get("date_examen", ""),
            "ssiap_secourisme_valide": form_data.get("ssiap_secourisme_valide", ""),
            "ssiap_formule": form_data.get("ssiap_formule", ""),
            "ssiap_session_id": form_data.get("ssiap_session_id", ""),
            "cpf_montant": form_data.get("cpf_montant", "0"),
            "france_travail": form_data.get("france_travail", "NON"),
            "identite_numerique": form_data.get("identite_numerique", "NON"),
        }
        data_store.setdefault("demandes", []).append({
            "id": devis_id,
            "token_plan": token_plan,
            "source_demande_infos_id": demande_id,
            "nom": devis_payload["nom"],
            "prenom": devis_payload["prenom"],
            "telephone": devis_payload["telephone"],
            "mail": devis_payload["mail"],
            "motif": "Demande de devis détaillé",
            "details": json.dumps(devis_payload, ensure_ascii=False),
            "date": datetime.datetime.now(pytz.timezone("Europe/Paris")).strftime("%d/%m/%Y %H:%M"),
            "statut": "Non traité",
            "attribution": "",
            "commentaire": "",
            "commentaire_admin": "",
            "mail_confirme": "",
            "mail_erreur": "",
            "mail_contenu": "",
            "mail_html": "",
            "pieces_jointes": [],
            "reponses": [],
            "is_doublon": False,
            "rappel_date": "",
            "plage": "",
            "statut_devis": "A envoyer",
            "notation_interne": "CHAUD" if prospect_chaud else "",
            "echeancier_manuel": [],
            "pdf_path": ""
        })
        devis_url = url_for("plan_public", token=token_plan, _external=True)
        crm_contact = _crm_create_contact_from_information_request(
            data_store, form_data, demande_id, devis_id, devis_url
        )
        extra_devis = f"""
        <p style="margin-top:16px;">Vous pouvez télécharger votre devis détaillé en cliquant ici :</p>
        <p style="text-align:center;"><a href="{devis_url}" style="display:inline-block;padding:12px 18px;background:#0d6efd;color:#fff;border-radius:10px;text-decoration:none;font-weight:700;">Je télécharge mon devis détaillé</a></p>
        """

        extra_identite = ""
        if form_data.get("identite_numerique") == "NON":
            extra_identite = """
            <p>Pour utiliser votre Compte Personnel de Formation, vous devez créer votre « Identité Numérique la Poste » (FranceConnect+). Vous pouvez créer votre Identité Numérique la Poste directement dans un bureau de Poste ou sur le site internet officiel <a href="https://lidentitenumerique.laposte.fr/">https://lidentitenumerique.laposte.fr/</a>.</p>
            """

        save_data(data_store)

        if form_data.get("formation") == "DESP_VAE":
            plain = build_vae_desp_email_plain(prenom, devis_url)
            html = build_vae_desp_email_html(prenom, devis_url)
            email_subject = _training_email_subject("DESP_VAE", form_data.get("centre"))
        elif form_data.get("formation") == "A3P":
            email_subject, plain, html = _a3p_information_email_content(
                prenom, form_data.get("dates", ""), form_data.get("centre", ""), devis_url, data_store,
            )
        elif form_data.get("formation") == "APS":
            centre_label, centre_address = _centre_label_and_address(form_data.get("centre", ""))
            sessions = _aps_email_sessions(
                _upcoming_session_labels(form_data.get("centre", ""), "APS", data_store), form_data.get("dates", ""),
            )
            plain = (
                f"Bonjour {prenom},\n\n"
                "Voici les informations détaillées concernant notre formation Agent de Sécurité Privée (APS).\n"
                f"Prochaine session : {sessions['next']}\n"
                + (f"Date demandée : {sessions['requested']}\n" if sessions["requested"] else "")
                + ("Autres dates :\n" + "\n".join(sessions["others"]) + "\n" if sessions["others"] else "")
                + f"Lieu : {centre_label} — {centre_address}\n"
                "Tarif : 1 650 € TTC.\n"
                "Durée : 175 heures sur 5 semaines.\n\n"
                "Dossier de présentation : https://www.integraleacademy.com/dossiersfc\n"
                f"Devis détaillé : {devis_url}\n"
                "Identité numérique La Poste : https://lidentitenumerique.laposte.fr\n"
                "Réserver un rendez-vous téléphonique : https://calendly.com/integraleacademy/aps\n"
                "Contact : 04 22 47 07 68\n\n"
                f"{CASSANDRE_SIGNATURE_TEXT}"
            )
            html = build_aps_email_html(prenom, form_data.get("dates", ""), form_data.get("centre", ""), devis_url, data_store)
            email_subject = _training_email_subject("APS", form_data.get("centre"))
        elif form_data.get("formation") == "SSIAP":
            tarif_ssiap = get_formation_tarif("SSIAP", form_data)
            secourisme_info = _ssiap_first_aid_note(form_data.get("ssiap_secourisme_valide"), form_data.get("ssiap_formule"))
            centre_label, centre_address = _centre_label_and_address(form_data.get("centre"))
            upcoming = _upcoming_session_labels(form_data.get("centre", ""), "SSIAP", data_store)
            session_date = _match_requested_session(upcoming, form_data.get("dates", ""))
            plain = (
                f"Bonjour {prenom},\n\n"
                "Voici les informations concernant notre formation Agent de sécurité incendie SSIAP 1.\n"
                + (f"Session demandée : {session_date}\n" if session_date else "")
                + ("Prochaines sessions :\n" + "\n".join(upcoming) + "\n" if upcoming else "")
                + f"Lieu : {centre_label} — {centre_address}\n"
                f"Tarif : {tarif_ssiap} € TTC. {secourisme_info}\n\n"
                f"Devis détaillé : {devis_url}\n"
                "Réserver un rendez-vous téléphonique : https://calendly.com/integraleacademy/ssiap1\n"
                "Contact : 04 22 47 07 68\n\n"
                f"{CASSANDRE_SIGNATURE_TEXT}"
            )
            html = build_ssiap1_email_html(
                prenom,
                form_data.get("dates", ""),
                form_data.get("centre", ""),
                devis_url,
                form_data.get("ssiap_secourisme_valide", ""), data_store, tuition=tarif_ssiap, formula=form_data.get("ssiap_formule"),
            )
            email_subject = _training_email_subject("SSIAP", form_data.get("centre"))
        elif form_data.get("formation") == "SSIAP3":
            email_subject, plain, html = _ssiap3_information_email(
                prenom, form_data.get("dates", ""), form_data.get("centre", ""), devis_url, data_store,
            )
        elif form_data.get("formation") == "VTC":
            plain = (
                f"Bonjour {prenom},\n\n"
                "Pour faire suite à votre demande de renseignements, nous vous prions de bien vouloir trouver ci-dessous l’ensemble des informations détaillées concernant notre formation Chauffeur VTC.\n\n"
                "Organisation de la formation :\n"
                "- Théorie 100 % en ligne, accessible 7j/7.\n"
                "- Pratique : 1/2 journée à Puget-sur-Argens (83).\n\n"
                "Déroulement : accès e-learning à l'inscription, examen théorique Chambre des Métiers, puis pratique et examen pratique (La Valette-du-Var ou Nice selon résidence).\n\n"
                "Prérequis : permis B depuis plus de 3 ans et casier judiciaire vierge.\n"
                f"Tarif : {_eur_display(get_formation_tarif('VTC'))} (tout inclus).\n"
                "Durée : théorie ~100h + pratique 1/2 journée.\n\n"
                "Dossier : https://www.integraleacademy.com/dossiersfc\n"
                f"Dates des examens VTC : {PUBLIC_CATALOGUE}/planning\n"
                "Programme : https://www.integraleacademy.com/dossiersfc\n"
                "Agrément VTC : https://www.integraleacademy.com/_files/ugd/008e7b_0e29b04a71dd4dcc9c0f266d28f0514b.pdf\n"
                "Réserver un rendez-vous téléphonique : https://calendly.com/integraleacademy/chauffeurvtc\n\n"
                f"{CASSANDRE_SIGNATURE_TEXT}"
            )
            html = build_vtc_email_html(prenom, form_data.get("centre", ""), devis_url)
            email_subject = _training_email_subject("VTC", form_data.get("centre"))
        elif form_data.get("formation") == "DESP_INIT":
            centres = _desp_email_centres(
                [_normalize_centre_code(form_data.get("centre"))], data_store, form_data.get("dates", ""),
            )
            programme = render_template("emails/training/desp_sessions.txt", centres=centres).strip()
            plain = (
                f"Bonjour {prenom},\n\n"
                "Je fais suite à votre demande de renseignements concernant notre formation Dirigeant d’Entreprise de Sécurité Privée (DESP), titre reconnu par l’État (RNCP40385 – niveau 5, équivalent Bac+2).\n"
                "Cette formation permet d’obtenir les compétences indispensables pour créer, diriger et gérer une entreprise de sécurité privée et vous permet de demander votre agrément dirigeant auprès du CNAPS conformément à la réglementation.\n\n"
                "Dossier de présentation : https://www.integraleacademy.com/dossiersfc\n\n"
                "Durée et organisation : 245 heures (175 heures de e-learning à distance + 70 heures de présentiel sur 2 semaines).\n"
                "Le e-learning est accessible 24h/24 sur ordinateur, tablette ou smartphone.\n\n"
                f"Prochaines formations :\n{programme}\n\n"
                "Tarif : 4 300 € TTC (finançable via CPF).\n"
                "Identité Numérique La Poste (obligatoire CPF) : https://lidentitenumerique.laposte.fr/\n"
                f"Devis détaillé : {devis_url}\n\n"
                "Réserver un rendez-vous téléphonique : https://calendly.com/integraleacademy/dirigeant\n\n"
                "Je reste à votre disposition pour tous renseignements complémentaires.\n"
                "Je vous souhaite une excellente journée.\n\n"
                f"{CASSANDRE_SIGNATURE_TEXT}"
            )
            html = build_desp_init_email_html(prenom, form_data.get("dates", ""), form_data.get("centre", ""), devis_url, data_store)
            email_subject = _training_email_subject("DESP_INIT", form_data.get("centre"))
        else:
            plain = (
                f"Bonjour {prenom},\n\n"
                f"Je fais suite à votre demande de renseignements concernant notre formation {formation_label}. Nous vous remercions de nous avoir contacté !\n\n"
                "Un conseiller formation reviendra vers vous prochainement pour vous accompagner dans votre projet de formation.\n\n"
                "Vous pouvez également nous contacter au 04 22 47 07 68 pour échanger avec notre équipe.\n\n"
                + f"Vous pouvez télécharger votre devis détaillé ici : {devis_url}\n\n"
                + ("Pour utiliser votre Compte Personnel de Formation, vous devez créer votre Identité Numérique La Poste : https://lidentitenumerique.laposte.fr/\n\n" if form_data.get("identite_numerique") == "NON" else "")
                + "Je vous souhaite une bonne journée,\n\n"
                f"{CASSANDRE_SIGNATURE_TEXT}"
            )

            html = _wrap_html(
                "<h1>✨ Merci pour votre demande</h1>",
                f"""
                <p>Bonjour <strong>{prenom}</strong>,</p>
                <p>Je fais suite à votre demande de renseignements concernant notre formation <strong>{formation_label}</strong>. Nous vous remercions de nous avoir contacté !</p>
                <p>Un conseiller formation reviendra vers vous prochainement pour vous accompagner dans votre projet de formation.</p>
                <p>Vous pouvez également nous contacter au <strong>04 22 47 07 68</strong> pour échanger avec notre équipe.</p>
                {extra_devis}
                {extra_identite}
                <p>Je vous souhaite une bonne journée,</p>
                {_cassandre_signature()}
                """
            )
            email_subject = "Votre demande de renseignements – Intégrale Academy"

        if form_data.get("formation") in {"A3P", "APS", "DESP_INIT", "DESP_VAE", "SSIAP", "SSIAP3", "VTC"}:
            plain += f"\n\nAvis Google · {TRAINING_GOOGLE_RATING}/5 — Lire les avis sur Google : {TRAINING_GOOGLE_REVIEWS_URL}"

        demande_entry["mail_contenu"] = plain
        demande_entry["mail_html"] = html
        try:
            email_sent = send_email_html(form_data.get("mail"), email_subject, plain, html)
        except Exception as e:
            print("❌ Erreur inattendue envoi email demande informations formations :", e)
            email_sent = False

        if email_sent:
            demande_entry["mail_confirme"] = datetime.datetime.now(
                pytz.timezone("Europe/Paris")
            ).strftime("%d/%m/%Y %H:%M")
            demande_entry["mail_erreur"] = ""
        else:
            demande_entry["mail_erreur"] = "❌ Erreur lors de l'envoi automatique du mail"

        _crm_activity(
            crm_contact,
            "email" if email_sent else "erreur",
            "E-mail automatique envoyé" if email_sent else "Échec de l’e-mail automatique",
            email_subject,
            html,
        )

        try:
            sms_sent = envoyer_sms_demande_infos_formation(demande_entry, form_data)
            if demande_entry.get("sms_status") == "unconfirmed":
                _crm_activity(crm_contact, "erreur", "Envoi du SMS à vérifier", "Le fournisseur n’a pas confirmé la livraison.")
            elif demande_entry.get("sms_status") != "already_sent":
                _crm_activity(
                    crm_contact,
                    "sms" if sms_sent else "erreur",
                    "SMS automatique envoyé" if sms_sent else "Échec du SMS automatique",
                    demande_entry.get("sms_body", ""),
                )
        except Exception as e:
            print("❌ Erreur envoi SMS demande informations formations :", e)
            demande_entry["sms_error"] = datetime.datetime.now(pytz.timezone("Europe/Paris")).strftime("%d/%m/%Y %H:%M")
            _crm_activity(crm_contact, "erreur", "Échec du SMS automatique", str(e))
        crm_contact["updated_at"] = _crm_now()
        save_data(data_store)

        if prospect_chaud:
            try:
                send_email_html(
                    "clement@integraleacademy.com",
                    "🔥 Prospect CHAUD — Demande d’informations formations",
                    f"Prospect chaud: {demande_entry['prenom']} {demande_entry['nom']} ({demande_entry['mail']})",
                    _wrap_html("<h1>🔥 Prospect CHAUD</h1>", f"<p>{demande_entry['prenom']} {demande_entry['nom']} — {formation_label}</p><p>Email : {demande_entry['mail']}</p>")
                )
            except:
                pass

        formation = form_data.get("formation", "")
        confirmation_url = url_for(
            "confirmation_demande_infos", hot="1" if prospect_chaud else "0", formation=formation,
            poursuivre="1" if formation == "DESP_VAE" else None,
        )
        if request.accept_mimetypes.best == "application/json":
            return jsonify(confirmation_url=confirmation_url)
        return redirect(DESP_VAE_START_URL if formation == "DESP_VAE" else confirmation_url)

    google_ads_attribution = _crm_google_ads_tracking_fields(request.args)
    requested_formation = request.args.get("formation", "")
    if is_ssiap3(requested_formation):
        requested_formation = "SSIAP3"
    session_id = request.args.get("session") if requested_formation in {"SSIAP", "SSIAP2", "SSIAP3", "APS", "A3P", "DESP_INIT", "VTC"} else None
    today = datetime.datetime.now(pytz.timezone("Europe/Paris")).date()
    website_choice = crm_public_sessions.website_ssiap_selection(
        session_id, request.args.get("formule"), today, requested_formation,
    ) if session_id and requested_formation in {"SSIAP", "SSIAP3"} else None
    if website_choice:
        website_choice = crm_managed_sessions.website_selection(website_choice, crm_managed_sessions.read(), _session_date_range)
    sessions = get_upcoming_formation_sessions(data_store)
    if session_id and requested_formation not in {"SSIAP", "SSIAP3"}:
        website_choice = crm_public_sessions.website_course_selection(
            session_id, requested_formation, sessions, datetime.datetime.now(pytz.timezone("Europe/Paris")), _session_date_range)
    if website_choice:
        centre = website_choice.setdefault("centre", "cote_azur")
        if requested_formation not in INFORMATION_FORM_CENTRES.get(centre, {}).get("formations", ()):
            website_choice = None
    if website_choice:
        if requested_formation in {"SSIAP", "SSIAP3"}:
            fee = get_formation_tarif(requested_formation, {"ssiap_formule": website_choice.get("formula")})
            website_choice["fee_label"] = _eur_display(fee)
        if requested_formation == "SSIAP3":
            # Keep the exact CRM label for a published cohort also present in the form.
            public_range = _session_date_range(website_choice["label"])
            for row in sessions.get("cote_azur", {}).get("SSIAP3", []):
                if public_range[0] and _session_date_range(row["label"]) == public_range:
                    website_choice["label"] = row["label"]
                    break
    return render_template(
        "demande_informations_formations.html",
        website_choice=website_choice, preselected_formation=requested_formation,
        ssiap3=SECRETARIAT_FORMATIONS["SSIAP3"],
        ssiap_fees={"ssiap-1": _eur_display(SST_FEES["sans"]), "ssiap-1-sst": _eur_display(SST_FEES["avec"])},
        website_choice_unavailable=bool(session_id and not website_choice),
        centres={key: {**details, "formations": [code for code in details["formations"]
                    if code != "SSIAP2" or sessions.get(key, {}).get(code)]}
                 for key, details in INFORMATION_FORM_CENTRES.items()},
        catalogue_url=PUBLIC_CATALOGUE,
        sessions={centre: {code: [crm_public_sessions.display_session(row) for row in rows]
                           for code, rows in sessions.get(centre, {}).items()} for centre in INFORMATION_FORM_CENTRES},
        formations=PLAN_FORMATIONS,
        secretariat=request.args.get("secretariat") == "1",
        **google_ads_attribution,
    )




@app.route("/api/demande-informations-formations/autosave", methods=["POST"])
def autosave_demande_informations_formations():
    payload = request.get_json(silent=True) or {}
    form_id = (payload.get("form_id") or "").strip()
    if not form_id:
        return ("", 204)

    data = load_data()
    entries = data.setdefault("formulaires_abandonnes", [])

    status = (payload.get("status") or "draft").strip().lower()
    if status == "submitted":
        fields = payload.get("fields")
        if not isinstance(fields, dict):
            fields = {}

        _supprimer_brouillon_formulaire_soumis(data, {**fields, "draft_form_id": form_id})
        save_data(data)
        return ("", 204)

    fields = payload.get("fields")
    if not isinstance(fields, dict):
        fields = {}

    cleaned_fields = {}
    for k, v in fields.items():
        if isinstance(v, str):
            v = v.strip()
        if v not in ("", None):
            cleaned_fields[k] = v

    if cleaned_fields.get("centre") and str(cleaned_fields["centre"]) not in INFORMATION_FORM_CENTRES:
        for key in ("centre", "dates", "date_examen"):
            cleaned_fields.pop(key, None)

    existing = next((e for e in entries if e.get("form_id") == form_id), None)
    now_str = datetime.datetime.now(pytz.timezone("Europe/Paris")).strftime("%d/%m/%Y %H:%M")

    if existing:
        existing["fields"] = cleaned_fields
        existing["updated_at"] = now_str
        draft_entry = existing
    else:
        draft_entry = {
            "form_id": form_id,
            "fields": cleaned_fields,
            "created_at": now_str,
            "updated_at": now_str,
        }
        entries.append(draft_entry)

    if status == "abandoned":
        draft_entry["abandoned_at"] = draft_entry.get("abandoned_at") or now_str
        draft_entry["abandoned_status"] = ABANDONED_FORM_LABEL
        _declencher_relance_formulaire_abandonne(data, draft_entry, cleaned_fields, now_str)

    save_data(data)
    return ("", 204)

@app.route("/confirmation-demande-informations")
def confirmation_demande_infos():
    hot = request.args.get("hot") == "1"
    formation = request.args.get("formation") or ""
    return render_template(
        "confirmation_demande_informations.html",
        formation_label=PLAN_FORMATIONS.get(formation),
        calendly_url=FORMATION_BOOKING_URLS.get(formation) if hot else None,
        vae_url=DESP_VAE_START_URL if formation == "DESP_VAE" else None,
        continuer_vae=formation == "DESP_VAE" and request.args.get("poursuivre") == "1",
        catalogue_url=PUBLIC_CATALOGUE,
        dossier_url=SECRETARIAT_FORMATIONS.get(formation, {}).get("dossier_url", SECRETARIAT_DOSSIER_URL),
    )


@app.route("/api/formation-sessions")
def api_formation_sessions():
    data_store = load_data()
    return get_formation_sessions(data_store)


@app.route("/api/chat", methods=["POST"])
def api_chat():
    try:
        print("=== /api/chat appelé ===", flush=True)

        api_key = os.environ.get("OPENAI_API_KEY")
        if not api_key:
            print("ERREUR: OPENAI_API_KEY absente", flush=True)
            return jsonify({"reply": "Désolé, l’IA est momentanément indisponible."}), 200

        data = request.get_json(silent=True) or {}
        message = (data.get("message") or "").strip()
        print("Message reçu:", message, flush=True)

        if not message:
            return jsonify({"reply": "Veuillez écrire une question."}), 200

        from openai import OpenAI
        client = OpenAI(api_key=api_key, timeout=20)

        print("Appel OpenAI en cours...", flush=True)
        response = client.chat.completions.create(
            model="gpt-4o-mini",
            messages=[
                {
                    "role": "system",
                    "content": "Tu es l'assistant officiel d’Intégrale Academy. Tu réponds aux prospects sur les formations APS, A3P, A3P garde du corps, VTC, Dirigeant, VAE, BTS, financement, devis, inscription, CNAPS et modalités. Tu réponds en français, de façon claire, rassurante et commerciale. Tu incites naturellement à compléter le formulaire de demande d’informations présent sur la page. Si on te demande une date précise que tu ne connais pas, tu invites à compléter le formulaire pour recevoir les prochaines dates."
                },
                {
                    "role": "user",
                    "content": message
                }
            ],
            max_tokens=400,
            temperature=0.4
        )
        print("Appel OpenAI terminé", flush=True)

        reply = ""
        if getattr(response, "choices", None) and response.choices[0].message:
            reply = response.choices[0].message.content or ""
        if not reply:
            reply = "Désolé, je n’ai pas pu générer de réponse."
        print("Réponse IA OK", flush=True)

        return jsonify({"reply": reply}), 200

    except Exception as e:
        print("ERREUR /api/chat:", str(e), flush=True)
        print(traceback.format_exc(), flush=True)
        return jsonify({"reply": "Désolé, l’IA est momentanément indisponible."}), 200


@app.route("/admin/autosave", methods=["POST"])
@login_required
def admin_autosave():
    data = load_data()
    demandes = data["demandes"]
    form_data = request.form or (request.get_json(silent=True) or {})
    demande_id = form_data.get("id")
    if not demande_id:
        return ("", 204)

    for d in demandes:
        if d["id"] == demande_id:
            update_demande_fields(d, form_data, data)
            save_data(data)
            break

    return ("", 204)


@app.route("/admin-devis")
@login_required
def admin_devis():
    data = load_data()

    devis = []
    simulations_vae = []
    for d in data.get("demandes", []):
        if d.get("motif") == "Demande de devis détaillé":

            # 🔧 Parsing sécurisé du JSON "details"
            infos = {}
            try:
                infos = json.loads(d.get("details", "{}"))
            except Exception:
                infos = {}

            d["infos"] = infos
            devis.append(d)
        elif d.get("source") == "simulateur_vae_desp":
            infos = {}
            try:
                infos = json.loads(d.get("details", "{}"))
            except Exception:
                infos = {}
            d["infos"] = infos
            simulations_vae.append(d)

    simulations_vae.reverse()
    return render_template("admin_devis.html", devis=devis, simulations_vae=simulations_vae)



POEI_DETAIL_QUESTIONS = [
    ("Formation", "Formation demandée"),
    ("Dates", "Quelles sont les dates de la formation ?"),
    ("Lieu de formation", "Où se déroule la formation ?"),
    ("Poste visé", "Quel est le poste visé à l’issue de la formation ?"),
    ("Contrat prévu", "Quel contrat est prévu après la formation ?"),
    ("Ville de résidence", "Quelle est votre ville de résidence ?"),
    ("Permis B", "Avez-vous le permis B ?"),
    ("Disponible formation", "Êtes-vous disponible du 23/09 au 22/12/2026 ?"),
    ("Mobilité Cannes", "Pouvez-vous travailler à Cannes ensuite ?"),
    ("Inscrit France Travail", "Êtes-vous inscrit à France Travail ?"),
    ("Identifiant France Travail", "Quel est votre identifiant France Travail ?"),
    (
        "Confirmation CNAPS",
        "Confirmez-vous ne pas avoir d’antécédents judiciaires incompatibles avec le métier d’agent de sécurité ?",
    ),
    (
        "Consentement recontact",
        "Confirmez-vous être inscrit à France Travail et accepter d’être recontacté dans le cadre de votre candidature ?",
    ),
    ("Message / motivation", "Quel est votre message / votre motivation ?"),
]


def _poei_detail_question_rows(details):
    rows = []
    used_keys = set()
    for key, question in POEI_DETAIL_QUESTIONS:
        rows.append({"question": question, "value": details.get(key, "—") or "—"})
        used_keys.add(key)
    for key in sorted(k for k in details if k not in used_keys):
        rows.append({"question": key, "value": details.get(key, "—") or "—"})
    return rows


def _poei_candidature_details(demande):
    details = demande.get("details_data")
    if not isinstance(details, dict):
        try:
            details = json.loads(demande.get("details", "{}"))
        except Exception:
            details = {}
    return details


def _poei_find_candidature(data, candidature_id):
    for demande in data.get("demandes", []):
        if demande.get("id") == candidature_id and demande.get("source") == "poei_agent_securite_cannes":
            return demande
    return None


def _poei_now():
    return datetime.datetime.now(pytz.timezone("Europe/Paris")).strftime("%d/%m/%Y %H:%M")


@app.route("/admin-devis/poei")
@login_required
def admin_devis_poei():
    data = load_data()
    candidatures = []
    for demande in data.get("demandes", []):
        if demande.get("source") != "poei_agent_securite_cannes":
            continue
        item = dict(demande)
        item["details"] = _poei_candidature_details(demande)
        item["detail_questions"] = _poei_detail_question_rows(item["details"])
        candidatures.append(item)

    candidatures.reverse()
    stats = {
        "total": len(candidatures),
        "non_traites": sum(1 for c in candidatures if (c.get("statut") or "Non traité") == "Non traité"),
        "appeles": sum(1 for c in candidatures if c.get("appel_effectue")),
    }
    return render_template("admin_devis_poei.html", candidatures=candidatures, stats=stats)


@app.route("/admin-devis/poei/<candidature_id>", methods=["PATCH", "POST"])
@login_required
def admin_devis_poei_update(candidature_id):
    data = load_data()
    candidature = _poei_find_candidature(data, candidature_id)
    if candidature is None:
        abort(404)

    form_data = request.form or (request.get_json(silent=True) or {})
    previous_appel = bool(candidature.get("appel_effectue"))
    appel_value = form_data.get("appel_effectue")

    if "statut" in form_data:
        candidature["statut"] = (form_data.get("statut") or "Non traité").strip() or "Non traité"
    if "commentaire_suivi" in form_data:
        candidature["commentaire_suivi"] = (form_data.get("commentaire_suivi") or "").strip()
    if "prochaine_action" in form_data:
        candidature["prochaine_action"] = (form_data.get("prochaine_action") or "").strip()
    if "rappel_date" in form_data:
        candidature["rappel_date"] = (form_data.get("rappel_date") or "").strip()
    if appel_value is not None:
        candidature["appel_effectue"] = str(appel_value).lower() in {"1", "true", "on", "oui", "yes"}
        if candidature["appel_effectue"] and not previous_appel:
            candidature["date_appel"] = _poei_now()
        elif not candidature["appel_effectue"]:
            candidature["date_appel"] = ""

    candidature["suivi_modifie"] = _poei_now()
    save_data(data)
    return jsonify({
        "ok": True,
        "date_appel": candidature.get("date_appel", ""),
        "suivi_modifie": candidature.get("suivi_modifie", ""),
    })


@app.route("/admin-devis/poei/<candidature_id>/supprimer", methods=["POST", "DELETE"])
@login_required
def admin_devis_poei_delete(candidature_id):
    data = load_data()
    demandes = data.get("demandes", [])
    candidature = _poei_find_candidature(data, candidature_id)
    if candidature is None:
        abort(404)
    data["demandes"] = [d for d in demandes if d.get("id") != candidature_id]
    supprimer_fichiers_demande(candidature)
    save_data(data)
    if request.method == "DELETE" or request.headers.get("X-Requested-With") == "fetch":
        return jsonify({"ok": True})
    return redirect(url_for("admin_devis_poei"))


@app.route("/formulaire-a-rappeler", methods=["GET", "POST"])
def formulaire_a_rappeler():
    return redirect(url_for("secretariat"))


def _rappel_est_traite(rappel):
    statut = str(rappel.get("statut") or "").strip().lower()
    return bool(rappel.get("traite")) or statut in {"traite", "traité"}


def _normaliser_rappel_telephone(rappel):
    """Garde le booléen `traite` et le libellé `statut` synchronisés."""
    rappel["traite"] = _rappel_est_traite(rappel)
    rappel["statut"] = "Traité" if rappel["traite"] else "A rappeler"
    return rappel


@app.route("/admin-devis/rappels", methods=["GET"])
@login_required
def admin_devis_rappels():
    if not can_manage_admin_devis_rappels():
        return jsonify({"ok": False, "error": "forbidden"}), 403

    data = load_data()
    rappels = [d for d in data.get("demandes", []) if d.get("motif") == "Formulaire à rappeler"]
    changed = False
    for rappel in rappels:
        previous_traite = rappel.get("traite")
        previous_statut = rappel.get("statut")
        _normaliser_rappel_telephone(rappel)
        if rappel.get("traite") != previous_traite or rappel.get("statut") != previous_statut:
            changed = True
    if changed:
        save_data(data)
    rappels.sort(key=lambda x: x.get("date", ""), reverse=True)
    return jsonify(rappels)


@app.route("/admin-devis/rappels", methods=["POST"])
@login_required
def create_admin_devis_rappel():
    if not can_manage_admin_devis_rappels():
        return jsonify({"ok": False, "error": "forbidden"}), 403

    data = load_data()
    payload = request.get_json(silent=True) or {}
    entry = {
        "id": str(uuid.uuid4()),
        "date": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "nom": (payload.get("nom") or "").strip(),
        "prenom": (payload.get("prenom") or "").strip(),
        "mail": (payload.get("mail") or "").strip(),
        "telephone": (payload.get("telephone") or "").strip(),
        "motif": "Formulaire à rappeler",
        "details": "Créé depuis l'admin devis",
        "objet_appel": (payload.get("objet_appel") or "").strip(),
        "creneau_rappel": (payload.get("creneau_rappel") or "").strip(),
        "statut": "A rappeler",
        "traite": False,
        "commentaire": "",
    }
    data.setdefault("demandes", []).append(entry)
    save_data(data)
    try:
        envoyer_mail_formulaire_rappel_admin(entry)
    except Exception as e:
        print("⚠️ Erreur envoi mail formulaire rappel admin:", e)
    return jsonify({"ok": True, "item": entry})


@app.route("/admin-devis/rappels/<rappel_id>", methods=["PATCH", "POST"])
@login_required
def update_admin_devis_rappel(rappel_id):
    if not can_manage_admin_devis_rappels():
        return jsonify({"ok": False, "error": "forbidden"}), 403

    data = load_data()
    payload = request.get_json(silent=True) or {}
    rappel = next((d for d in data.get("demandes", []) if d.get("id") == rappel_id and d.get("motif") == "Formulaire à rappeler"), None)
    if not rappel:
        return jsonify({"ok": False, "error": "not_found"}), 404

    if "traite" in payload:
        rappel["traite"] = bool(payload.get("traite"))
    if "commentaire" in payload:
        rappel["commentaire"] = str(payload.get("commentaire") or "")
    _normaliser_rappel_telephone(rappel)

    save_data(data)
    return jsonify({"ok": True, "item": rappel})


@app.route("/admin-devis/rappels/traites", methods=["DELETE"])
@login_required
def delete_admin_devis_rappels_traites():
    if not can_manage_admin_devis_rappels():
        return jsonify({"ok": False, "error": "forbidden"}), 403

    data = load_data()
    demandes = data.get("demandes", [])
    demandes_conservees = [
        demande
        for demande in demandes
        if not (
            demande.get("motif") == "Formulaire à rappeler"
            and _rappel_est_traite(demande)
        )
    ]
    deleted_count = len(demandes) - len(demandes_conservees)

    if deleted_count:
        data["demandes"] = demandes_conservees
        save_data(data)

    return jsonify({"ok": True, "deleted_count": deleted_count})


@app.route("/admin-devis/rappels/<rappel_id>", methods=["DELETE"])
@login_required
def delete_admin_devis_rappel(rappel_id):
    if not can_manage_admin_devis_rappels():
        return jsonify({"ok": False, "error": "forbidden"}), 403

    data = load_data()
    before = len(data.get("demandes", []))
    data["demandes"] = [d for d in data.get("demandes", []) if not (d.get("id") == rappel_id and d.get("motif") == "Formulaire à rappeler")]
    if len(data["demandes"]) == before:
        return jsonify({"ok": False, "error": "not_found"}), 404
    save_data(data)
    return jsonify({"ok": True})


@app.route("/admin-devis/formulaires")
@login_required
def admin_devis_formulaires():
    data = load_data()
    formulaires = []

    demandes = data.get("demandes", [])
    demande_infos_liees = {
        d.get("source_demande_infos_id")
        for d in demandes
        if d.get("motif") == "Demande de devis détaillé" and d.get("source_demande_infos_id")
    }

    for d in demandes:
        is_target = _est_formulaire_admin_devis(d)
        if not is_target:
            continue

        if d.get("source") == "demande_infos_formations" and d.get("id") in demande_infos_liees:
            continue

        infos = {}
        try:
            parsed = json.loads(d.get("details", "{}"))
            if isinstance(parsed, dict):
                infos = parsed
        except:
            infos = {}

        source_label = "Devis détaillé"
        if d.get("source") == "demande_infos_formations":
            source_label = "Infos formations"

        formulaire_date = d.get("date", "")
        try:
            sort_date = datetime.datetime.strptime(formulaire_date, "%d/%m/%Y %H:%M")
        except ValueError:
            sort_date = datetime.datetime.min

        formulaires.append({
            "id": d.get("id"),
            "date": formulaire_date,
            "nom": d.get("nom", ""),
            "prenom": d.get("prenom", ""),
            "mail": d.get("mail", ""),
            "telephone": d.get("telephone", ""),
            "source_label": source_label,
            "statut": d.get("statut", "Non traité"),
            "infos": infos,
            "sort_date": sort_date,
        })

    formulaires.sort(key=lambda formulaire: formulaire["sort_date"], reverse=True)

    now = datetime.datetime.now()
    today = now.date()
    yesterday = today - datetime.timedelta(days=1)
    current_iso_week = today.isocalendar()[:2]

    stats = {
        "today": 0,
        "yesterday": 0,
        "week": 0,
        "month": 0,
        "treated": 0,
        "to_process": 0,
        "total": len(formulaires),
    }

    for formulaire in formulaires:
        form_date = formulaire.get("sort_date")
        if form_date and form_date != datetime.datetime.min:
            form_day = form_date.date()
            if form_day == today:
                stats["today"] += 1
            if form_day == yesterday:
                stats["yesterday"] += 1
            if form_day.isocalendar()[:2] == current_iso_week:
                stats["week"] += 1
            if form_day.year == today.year and form_day.month == today.month:
                stats["month"] += 1

        statut = (formulaire.get("statut") or "").strip().lower()
        if statut == "traité":
            stats["treated"] += 1
        if statut in {"a traiter", "à traiter", "non traité", "non traite"}:
            stats["to_process"] += 1

    return render_template("admin_devis_formulaires.html", formulaires=formulaires, stats=stats)


@app.route("/admin-devis/formulaires/<formulaire_id>/statut", methods=["POST"])
@login_required
def modifier_statut_formulaire_admin_devis(formulaire_id):
    data = load_data()
    demande = next((d for d in data.get("demandes", []) if d.get("id") == formulaire_id), None)
    if not demande:
        return jsonify({"ok": False, "error": "not_found"}), 404

    is_target = _est_formulaire_admin_devis(demande)
    if not is_target:
        return jsonify({"ok": False, "error": "not_found"}), 404

    payload = request.get_json(silent=True) or {}
    raw_statut = str(payload.get("statut") or "").strip().lower()
    if raw_statut in {"traite", "traité"}:
        nouveau_statut = "Traité"
    elif raw_statut in {"a traiter", "à traiter", "non traite", "non traité"}:
        nouveau_statut = "Non traité"
    else:
        return jsonify({"ok": False, "error": "invalid_status"}), 400

    demande["statut"] = nouveau_statut
    save_data(data)
    return jsonify({"ok": True, "statut": nouveau_statut})


@app.route("/admin-devis/formulaires-abandonnes")
@login_required
def admin_devis_formulaires_abandonnes():
    data = load_data()
    data_changed = _nettoyer_formulaires_abandonnes_soumis(data)
    data_changed = _declencher_relances_formulaires_abandonnes_eligibles(data) or data_changed
    if data_changed:
        save_data(data)
    formulaires = []

    abandoned_devis_ids = set()
    abandoned_form_ids = set()

    def append_abandoned_formulaire(formulaire_id, date_value, fields, meta=None):
        if not _has_required_abandoned_form_contact_fields(fields):
            return

        meta = meta or {}
        try:
            sort_date = datetime.datetime.strptime(date_value, "%d/%m/%Y %H:%M")
        except ValueError:
            sort_date = datetime.datetime.min

        formulaires.append({
            "id": formulaire_id,
            "date": date_value,
            "nom": fields.get("nom", ""),
            "prenom": fields.get("prenom", ""),
            "mail": fields.get("mail", ""),
            "telephone": fields.get("telephone", ""),
            "source_label": "Formulaire abandonné",
            "statut": "Abandonné",
            "infos": fields,
            "sort_date": sort_date,
            "manual_abandoned_sent_at": meta.get("manual_abandoned_sent_at", ""),
            "abandoned_mail_sent_at": meta.get("abandoned_mail_sent_at", ""),
            "abandoned_sms_sent_at": meta.get("abandoned_sms_sent_at", ""),
            "abandoned_sms_status": meta.get("abandoned_sms_status", ""),
        })

    for draft in data.get("formulaires_abandonnes", []):
        fields = draft.get("fields") or {}
        updated = draft.get("updated_at") or draft.get("created_at") or ""
        append_abandoned_formulaire(draft.get("form_id", ""), updated, fields, draft)
        if draft.get("abandoned_devis_id"):
            abandoned_devis_ids.add(draft.get("abandoned_devis_id"))
        if draft.get("form_id"):
            abandoned_form_ids.add(draft.get("form_id"))

    for demande in data.get("demandes", []):
        if not _est_demande_issue_formulaire_abandonne(demande):
            continue
        if demande.get("id") in abandoned_devis_ids:
            continue
        source_form_id = demande.get("source_formulaire_abandonne_id")
        if source_form_id and source_form_id in abandoned_form_ids:
            continue

        fields = _fields_formulaire_abandonne_depuis_demande(demande)
        append_abandoned_formulaire(demande.get("id", ""), demande.get("date", ""), fields, demande)

    formulaires.sort(key=lambda formulaire: formulaire["sort_date"], reverse=True)

    now = datetime.datetime.now()
    today = now.date()
    yesterday = today - datetime.timedelta(days=1)
    current_iso_week = today.isocalendar()[:2]

    stats = {
        "today": 0,
        "yesterday": 0,
        "week": 0,
        "month": 0,
        "treated": 0,
        "to_process": len(formulaires),
        "total": len(formulaires),
    }
    for formulaire in formulaires:
        form_date = formulaire.get("sort_date")
        if form_date and form_date != datetime.datetime.min:
            form_day = form_date.date()
            if form_day == today:
                stats["today"] += 1
            if form_day == yesterday:
                stats["yesterday"] += 1
            if form_day.isocalendar()[:2] == current_iso_week:
                stats["week"] += 1
            if form_day.year == today.year and form_day.month == today.month:
                stats["month"] += 1
    return render_template("admin_devis_formulaires_abandonnes.html", formulaires=formulaires, stats=stats)


@app.route("/admin-devis/formulaires-abandonnes/<formulaire_id>/relancer", methods=["POST"])
@login_required
def relancer_formulaire_abandonne_admin_devis(formulaire_id):
    data = load_data()
    now_str = datetime.datetime.now(pytz.timezone("Europe/Paris")).strftime("%d/%m/%Y %H:%M")

    draft = next((d for d in data.get("formulaires_abandonnes", []) if d.get("form_id") == formulaire_id), None)
    demande = None
    fields = {}

    if draft:
        fields = draft.get("fields") or {}
    else:
        demande = next((d for d in data.get("demandes", []) if d.get("id") == formulaire_id), None)
        if not demande or not _est_demande_issue_formulaire_abandonne(demande):
            abort(404)
        fields = _fields_formulaire_abandonne_depuis_demande(demande)

    if not _has_required_abandoned_form_contact_fields(fields):
        flash("Impossible de relancer : nom, prénom, email et téléphone sont nécessaires.", "error")
        return redirect(url_for("admin_devis_formulaires_abandonnes"))

    if draft:
        draft["manual_abandoned_sent_at"] = now_str
        _declencher_relance_formulaire_abandonne(data, draft, fields, now_str)
        mail_ok = bool(draft.get("abandoned_mail_sent_at"))
        sms_ok = bool(draft.get("abandoned_sms_sent_at"))
    else:
        _crm_create_or_match_abandoned_form_contact(data, demande, fields, now_str)
        if not demande.get("salesforce_abandoned_sent_at"):
            creer_piste_salesforce(_abandoned_training_form_salesforce_payload(fields))
        demande["salesforce_abandoned_sent_at"] = demande.get("salesforce_abandoned_sent_at") or now_str
        demande["salesforce_abandoned_status"] = ABANDONED_FORM_LABEL
        demande["manual_abandoned_sent_at"] = now_str
        mail_ok = bool(demande.get("abandoned_mail_sent_at")) or _envoyer_mail_formulaire_abandonne_depuis_demande(demande, fields)
        sms_ok = bool(demande.get("abandoned_sms_sent_at"))
        if not sms_ok and demande.get("abandoned_sms_status") != "unconfirmed":
            sms_ok = envoyer_sms_formulaire_formation_abandonne(demande, fields)

    save_data(data)

    nom_affiche = f"{fields.get('prenom', '')} {fields.get('nom', '')}".strip() or "ce contact"
    sms_state = (draft or demande).get("abandoned_sms_status")
    if sms_state == "already_sent":
        mail_status = "E-mail envoyé" if mail_ok else "Échec de l’e-mail"
        flash(f"{mail_status} pour {nom_affiche}. Le SMS d’information a déjà été envoyé à ce numéro.", "success" if mail_ok else "error")
    elif sms_state == "waiting_for_course":
        flash(f"Le SMS à {nom_affiche} attend le choix de la formation.", "info")
    elif sms_state == "unconfirmed":
        flash(f"La livraison du SMS à {nom_affiche} reste à vérifier auprès du fournisseur.", "error")
    elif mail_ok and sms_ok:
        flash(f"Mail et SMS formulaire abandonné envoyés, piste Salesforce créée pour {nom_affiche}.", "success")
    elif mail_ok:
        flash(f"Mail formulaire abandonné envoyé et piste Salesforce créée pour {nom_affiche}, mais l'envoi du SMS a échoué.", "error")
    elif sms_ok:
        flash(f"SMS formulaire abandonné envoyé et piste Salesforce créée pour {nom_affiche}, mais l'envoi du mail a échoué.", "error")
    else:
        flash(f"Piste Salesforce créée pour {nom_affiche}, mais l'envoi du mail et du SMS a échoué.", "error")
    return redirect(url_for("admin_devis_formulaires_abandonnes"))


@app.route("/admin-devis/formulaires/<formulaire_id>/supprimer", methods=["POST"])
@login_required
def supprimer_formulaire_admin_devis(formulaire_id):
    data = load_data()

    # 1) Formulaires "classiques" dans demandes
    demandes = data.get("demandes", [])
    to_remove = next((d for d in demandes if d.get("id") == formulaire_id), None)
    if to_remove:
        if _est_demande_issue_formulaire_abandonne(to_remove):
            demandes.remove(to_remove)
            save_data(data)
            return redirect(url_for("admin_devis_formulaires_abandonnes"))

        is_target = _est_formulaire_admin_devis(to_remove)
        if not is_target:
            abort(404)

        data.setdefault("archives", []).append(to_remove)
        demandes.remove(to_remove)
        save_data(data)
        return redirect(url_for("admin_devis_formulaires"))

    # 2) Formulaires abandonnés dans formulaires_abandonnes
    abandons = data.get("formulaires_abandonnes", [])
    abandon_to_remove = next((d for d in abandons if d.get("form_id") == formulaire_id), None)
    if abandon_to_remove:
        abandoned_devis_id = abandon_to_remove.get("abandoned_devis_id")
        demandes[:] = [
            d for d in demandes
            if not (
                (abandoned_devis_id and d.get("id") == abandoned_devis_id)
                or d.get("source_formulaire_abandonne_id") == formulaire_id
            )
        ]
        abandons.remove(abandon_to_remove)
        save_data(data)
        return redirect(url_for("admin_devis_formulaires_abandonnes"))

    abort(404)


@app.route("/admin-devis/formulaires/supprimer-tout", methods=["POST"])
@login_required
def supprimer_tous_formulaires_admin_devis():
    data = load_data()
    demandes = data.get("demandes", [])

    formulaires_cibles = [
        d for d in demandes
        if _est_formulaire_admin_devis(d)
    ]

    if not formulaires_cibles:
        return redirect(url_for("admin_devis_formulaires"))

    data.setdefault("archives", []).extend(formulaires_cibles)
    for demande in formulaires_cibles:
        demandes.remove(demande)

    save_data(data)
    return redirect(url_for("admin_devis_formulaires"))


@app.route("/admin-devis/formulaires-abandonnes/supprimer-tout", methods=["POST"])
@login_required
def supprimer_tous_formulaires_abandonnes_admin_devis():
    data = load_data()
    abandons = data.get("formulaires_abandonnes", [])
    demandes = data.get("demandes", [])
    demandes_sans_abandon = [d for d in demandes if not _est_demande_issue_formulaire_abandonne(d)]

    if not abandons and len(demandes_sans_abandon) == len(demandes):
        return redirect(url_for("admin_devis_formulaires_abandonnes"))

    data["formulaires_abandonnes"] = []
    demandes[:] = demandes_sans_abandon
    save_data(data)
    return redirect(url_for("admin_devis_formulaires_abandonnes"))


@app.route("/admin-devis/formulaires/<formulaire_id>/imprimer")
@login_required
def imprimer_formulaire_admin_devis(formulaire_id):
    data = load_data()
    demande = next((d for d in data.get("demandes", []) if d.get("id") == formulaire_id), None)
    is_abandoned = False

    if demande:
        if _est_demande_issue_formulaire_abandonne(demande):
            is_abandoned = True
        else:
            is_target = _est_formulaire_admin_devis(demande)
            if not is_target:
                abort(404)
    else:
        draft = next((d for d in data.get("formulaires_abandonnes", []) if d.get("form_id") == formulaire_id), None)
        if not draft:
            abort(404)
        is_abandoned = True

        draft_fields = draft.get("fields") or {}
        demande = {
            "id": draft.get("form_id", ""),
            "date": draft.get("updated_at") or draft.get("created_at") or "",
            "motif": "Demande de devis détaillé",
            "source": "demande_infos_formations",
            "details": json.dumps(draft_fields, ensure_ascii=False),
        }

    infos = {}
    try:
        parsed = json.loads(demande.get("details", "{}"))
        if isinstance(parsed, dict):
            infos = parsed
    except:
        infos = {}

    def normalize_key(raw_key):
        text = str(raw_key or "").strip().lower()
        text = unicodedata.normalize("NFD", text)
        text = "".join(ch for ch in text if unicodedata.category(ch) != "Mn")
        text = re.sub(r"[^a-z0-9]+", "_", text).strip("_")
        return text

    label_overrides = {
        "gclid": "Gclid",
        "wbraid": "WBRAID Google Ads",
        "gbraid": "GBRAID Google Ads",
        "gad_source": "Source Google Ads",
        "gad_campaignid": "Campagne Google Ads",
        "utm_source": "Source UTM",
        "utm_medium": "Support UTM",
        "utm_campaign": "Campagne UTM",
        "nom": "Nom",
        "prenom": "Prénom",
        "mail": "Mail",
        "mail_confirm": "Mail confirm",
        "telephone": "Téléphone",
        "formation": "Formation souhaitée",
        "centre": "Lieu de formation souhaité",
        "centre_formation": "Lieu de formation souhaité",
        "dates": "Dates de formation souhaitées",
        "cpf_consulte": "CPF consulté",
        "cpf_montant": "Montant CPF",
        "france_travail": "Inscrit France Travail",
        "ft_refus_ok": "Refus France Travail",
        "financement_perso": "Financement personnel",
        "identite_numerique": "Identité numérique",
        "cnaps_ok": "CNAPS validé",
        "garde_vue": "Garde à vue",
        "titre_sejour": "Titre de séjour",
    }

    categories = {
        "infos_generales": {"title": "Informations générales", "rows": []},
        "formation_souhaitee": {"title": "Formation souhaitée", "rows": []},
        "lieu_formation": {"title": "Lieu de formation souhaité", "rows": []},
        "dates_formation": {"title": "Dates de formation souhaitées", "rows": []},
        "financement": {"title": "Financement de votre formation", "rows": []},
        "situation": {"title": "Votre situation", "rows": []},
        "autres": {"title": "Autres informations", "rows": []},
    }

    def category_for_key(normalized_key):
        if normalized_key in {
            "nom", "prenom", "mail", "mail_confirm", "telephone", "gclid",
            "wbraid", "gbraid", "gad_source", "gad_campaignid", "utm_source",
            "utm_medium", "utm_campaign",
        }:
            return "infos_generales"
        if normalized_key in {"formation"}:
            return "formation_souhaitee"
        if normalized_key in {"centre", "centre_formation", "centre_formation_souhaite", "lieu_formation"}:
            return "lieu_formation"
        if normalized_key in {"dates", "date", "dates_formation", "dates_formation_souhaitees"}:
            return "dates_formation"
        if normalized_key in {"cpf_consulte", "cpf_montant", "france_travail", "ft_refus_ok", "financement_perso"}:
            return "financement"
        if normalized_key in {"identite_numerique", "cnaps_ok", "garde_vue", "titre_sejour"}:
            return "situation"
        return "autres"

    infos_rows = []
    centre_value = ""
    for key, value in infos.items():
        if isinstance(value, list):
            display_value = ", ".join(str(v) for v in value)
        elif isinstance(value, dict):
            display_value = json.dumps(value, ensure_ascii=False)
        else:
            display_value = str(value)

        normalized_key = normalize_key(key)
        if normalized_key in {"centre", "centre_formation", "centre formation"}:
            centre_value = display_value

        row = {
            "label": label_overrides.get(normalized_key, key.replace("_", " ").capitalize()),
            "value": display_value
        }
        infos_rows.append(row)
        categories[category_for_key(normalized_key)]["rows"].append(row)

    categorized_infos = [block for block in categories.values() if block["rows"]]

    source_label = "Devis détaillé"
    if is_abandoned:
        source_label = "Formulaire abandonné"
    elif demande.get("source") == "demande_infos_formations":
        source_label = "Infos formations"

    formation_value = str(
        infos.get("formation")
        or infos.get("Formation")
        or infos.get("formation_souhaitee")
        or infos.get("formation souhaitée")
        or ""
    ).strip()
    formation_normalized = formation_value.lower()
    formation_badge_text = ""
    formation_badge_theme = ""

    if formation_normalized in {"a3p", "agent de protection physique des personnes (a3p)", "agent de protection physique des personnes"}:
        formation_badge_text = "A3P"
        formation_badge_theme = "a3p"
    elif formation_normalized in {
        "desp_init",
        "dirigeant",
        "desp",
        "dirigeant d'entreprise de sécurité",
        "dirigeant d’entreprise de sécurité",
        "dirigeant d'entreprise de sécurité privée (desp)",
        "dirigeant d’entreprise de sécurité privée (desp)"
    }:
        formation_badge_text = "DIRIGEANT"
        formation_badge_theme = "dirigeant"
    elif formation_normalized in {
        "desp_vae",
        "vae",
        "dirigeant d'entreprise de sécurité (desp) – vae",
        "dirigeant d’entreprise de sécurité (desp) – vae",
        "dirigeant d’entreprise de sécurité privée (desp) en vae",
        "dirigeant d'entreprise de sécurité privée (desp) en vae"
    }:
        formation_badge_text = "VAE"
        formation_badge_theme = "vae"
    elif formation_normalized in {"vtc", "chauffeur vtc"}:
        formation_badge_text = "VTC"
        formation_badge_theme = "vtc"
    elif formation_normalized in {"aps", "agent de prévention et de sécurité (aps)", "agent de prévention et de sécurité"}:
        formation_badge_text = "APS"
        formation_badge_theme = "aps"

    badge_text = "INCONNU"
    campus_theme = "aurillac"
    centre_normalized = (centre_value or "").strip().lower()

    if formation_badge_theme == "vae":
        badge_text = "À DISTANCE"
        campus_theme = "distance"
    else:
        if centre_normalized in {"cote d'azur", "côte d'azur", "paca", "nice"}:
            badge_text = "CÔTE D'AZUR"
            campus_theme = "cote-azur"
        elif centre_normalized in {"auvergne", "clermont", "clermont-ferrand"}:
            badge_text = "AUVERGNE"
            campus_theme = "auvergne"
        elif centre_normalized in {"ile-de-france", "île-de-france", "idf", "paris"}:
            badge_text = "ÎLE-DE-FRANCE"
            campus_theme = "idf"

    return render_template(
        "admin_devis_formulaire_imprimable.html",
        demande=demande,
        is_abandoned=is_abandoned,
        source_label=source_label,
        infos_rows=infos_rows,
        categorized_infos=categorized_infos,
        badge_text=badge_text,
        campus_theme=campus_theme,
        formation_badge_text=formation_badge_text,
        formation_badge_theme=formation_badge_theme
    )

@app.route("/admin-devis/simulateur")
@login_required
def simulateur_plan_financement():
    data_store = load_data()
    centre_code = request.args.get("centre", "cote_azur")
    simulation = compute_plan_financement_simulation(
        formation=request.args.get("formation", "APS"),
        dates_txt=request.args.get("dates", ""),
        cpf_value=request.args.get("cpf", 0),
        france_travail=request.args.get("france_travail", "NON"),
        date_examen_str=request.args.get("date_examen", ""),
        centre_code=centre_code,
    )

    return render_template(
        "simulateur_plan_financement.html",
        formations=PLAN_FORMATIONS,
        centres=FORMATION_CENTRES,
        dates_options=get_simulator_dates_options(data_store),
        simulation=simulation
    )

@app.route("/simulateur-eligibilite-vae-desp", methods=["GET", "POST"])
def simulateur_vae_desp():
    if request.method == "GET":
        return render_template("simulateur_vae_desp.html")

    payload = request.get_json(silent=True) or {}
    nom = str(payload.get("nom") or "").strip()
    prenom = str(payload.get("prenom") or "").strip()
    mail = str(payload.get("mail") or "").strip()
    telephone = str(payload.get("telephone") or "").strip()
    reponses = payload.get("reponses") or {}

    if not nom or not prenom or not mail or not telephone:
        return jsonify({"ok": False, "error": "missing_contact_fields"}), 400
    if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", mail):
        return jsonify({"ok": False, "error": "invalid_email"}), 400
    telephone_digits = re.sub(r"\D", "", telephone)
    if len(telephone_digits) < 8 or len(telephone_digits) > 15:
        return jsonify({"ok": False, "error": "invalid_phone"}), 400
    if not isinstance(reponses, dict) or any(reponses.get(f"q{i}") not in {"oui", "non"} for i in range(1, 6)):
        return jsonify({"ok": False, "error": "incomplete_answers"}), 400

    score = sum(
        points for question, points in {"q1": 15, "q2": 25, "q3": 25, "q4": 15, "q5": 20}.items()
        if reponses.get(question) == "oui"
    )
    has_experience = any(reponses.get(question) == "oui" for question in ("q2", "q3", "q4"))
    if reponses.get("q5") == "non":
        resultat = "Documents manquants"
    elif has_experience:
        resultat = "Profil favorable"
    else:
        resultat = "Profil à étudier"

    details = {
        "formation": "VAE DESP",
        "score": score,
        "resultat": resultat,
        "reponses": {f"q{i}": reponses.get(f"q{i}") for i in range(1, 6)},
    }
    data = load_data()
    data.setdefault("demandes", []).append({
        "id": str(uuid.uuid4()),
        "nom": nom,
        "prenom": prenom,
        "mail": mail,
        "telephone": telephone,
        "motif": "Simulation éligibilité VAE DESP",
        "source": "simulateur_vae_desp",
        "details": json.dumps(details, ensure_ascii=False),
        "date": datetime.datetime.now(pytz.timezone("Europe/Paris")).strftime("%d/%m/%Y %H:%M"),
        "statut": "Non traité",
    })
    contact = _crm_create_contact_from_vae_simulation(
        data, nom, prenom, mail, telephone, reponses, score, resultat,
    )
    save_data(data)

    creer_piste_salesforce(_payload_salesforce_simulation_vae(
        nom=nom,
        prenom=prenom,
        mail=mail,
        telephone=telephone,
        reponses=reponses,
        score=score,
        resultat=resultat,
    ))

    return jsonify({"ok": True, "score": score, "resultat": resultat,
                    "crm_contact_id": contact.get("id") if contact else None})

@app.route("/admin-devis/simulateur/data", methods=["POST"])
@login_required
def simulateur_plan_financement_data():
    payload = request.get_json(silent=True) or {}

    simulation = compute_plan_financement_simulation(
        formation=payload.get("formation", "APS"),
        dates_txt=payload.get("dates", ""),
        cpf_value=payload.get("cpf", 0),
        france_travail=payload.get("france_travail", "NON"),
        date_examen_str=payload.get("date_examen", ""),
        centre_code=payload.get("centre", "cote_azur"),
    )

    return simulation


@app.route("/admin-devis/simulateur/envoyer-plan", methods=["POST"])
@login_required
def simulateur_plan_financement_envoyer_plan():
    payload = request.get_json(silent=True) or {}

    simulation = compute_plan_financement_simulation(
        formation=payload.get("formation", "APS"),
        dates_txt=payload.get("dates", ""),
        cpf_value=payload.get("cpf", 0),
        france_travail=payload.get("france_travail", "NON"),
        date_examen_str=payload.get("date_examen", ""),
        centre_code=payload.get("centre", "cote_azur"),
    )

    destinataire = (payload.get("mail") or "").strip()
    if not destinataire:
        return {"ok": False, "message": "Un email est nécessaire pour l'envoi."}, 400

    prenom = (payload.get("prenom") or "").strip()
    nom = (payload.get("nom") or "").strip()

    echeances_recue = payload.get("echeances") or []
    echeances = []
    for e in echeances_recue:
        date_txt = str(e.get("date") or "").strip()
        montant_txt = str(e.get("montant") or "").strip()
        if not date_txt or not montant_txt:
            continue
        try:
            montant = float(montant_txt)
        except:
            continue
        echeances.append({"date": date_txt, "montant": round(montant, 2)})

    if not echeances:
        for e in simulation.get("echeances", []):
            try:
                echeances.append({
                    "date": datetime.datetime.strptime(e.get("date", ""), "%d/%m/%Y").strftime("%Y-%m-%d"),
                    "montant": round(float(e.get("montant", 0)), 2)
                })
            except:
                pass

    token = uuid.uuid4().hex
    data = load_data()
    data.setdefault("plans_simulation", [])
    data["plans_simulation"].append({
        "id": str(uuid.uuid4()),
        "token": token,
        "created_at": datetime.datetime.now(pytz.timezone("Europe/Paris")).strftime("%d/%m/%Y %H:%M"),
        "nom": nom,
        "prenom": prenom,
        "mail": destinataire,
        "simulation": simulation,
        "echeances": echeances
    })
    save_data(data)

    plan_url = url_for("plan_simulation_public", token=token, _external=True)
    nom_affiche = (prenom + " " + nom).strip() or "Madame, Monsieur"
    subject = "📄 Votre plan de financement détaillé — Intégrale Academy"
    plain = (
        f"Bonjour {nom_affiche},\n\n"
        "Voici votre plan de financement détaillé en consultation :\n"
        f"{plan_url}\n\n"
        "Ce lien est consultatif (aucune modification n'est possible).\n\n"
        "Bien cordialement,\n"
        "Intégrale Academy"
    )
    html = _wrap_html(
        "<h1>📄 Votre plan de financement détaillé</h1>",
        f"""
        <p>Bonjour <strong>{nom_affiche}</strong>,</p>
        <p>Vous trouverez ci-dessous votre plan de financement détaillé en <strong>consultation uniquement</strong>.</p>
        <p style=\"text-align:center;margin:24px 0;\">
          <a href=\"{plan_url}\" style=\"display:inline-block;padding:14px 26px;background:#0d6efd;color:white;text-decoration:none;border-radius:8px;font-weight:700;\">
            👉 Consulter le plan de financement
          </a>
        </p>
        <p style=\"font-size:13px;color:#666;margin:0;\">Ce lien est personnel et ne permet aucune modification.</p>
        """
    )

    send_email_html(destinataire, subject, plain, html)
    return {"ok": True, "message": "Plan envoyé avec succès."}


@app.route("/admin-devis/toggle/<devis_id>", methods=["POST"])
@login_required
def toggle_devis(devis_id):
    data = load_data()

    for d in data.get("demandes", []):
        if d.get("id") == devis_id and d.get("motif") == "Demande de devis détaillé":
            ancien_statut = d.get("statut_devis") or "A envoyer"

            if ancien_statut == "Envoyé":
                d["statut_devis"] = "A envoyer"
            else:
                d["statut_devis"] = "Envoyé"

                # 📞 Notification Mohamed uniquement au clic sur "Changer le statut"
                # depuis un devis "À envoyer" => "Envoyé"
                rappel_existant = next(
                    (
                        x for x in data.get("demandes", [])
                        if x.get("source_devis_id") == devis_id
                        and x.get("motif") == "Rappel suite devis envoyé"
                    ),
                    None
                )

                if not rappel_existant:
                    try:
                        infos = json.loads(d.get("details", "{}"))
                    except:
                        infos = {}

                    formation = (infos.get("formation") or "").strip()
                    formation_label = {
                        "A3P": "A3P – Agent de Protection Physique des Personnes",
                        "APS": "APS – Agent de Prévention et de Sécurité",
                        "VTC": "VTC – Chauffeur de transport avec chauffeur",
                        "DESP_INIT": "DESP – Dirigeant d’entreprise de sécurité (initial)",
                        "DESP_VAE": "DESP – Dirigeant d’entreprise de sécurité (VAE)"
                    }.get(formation, formation)

                    demande_rappel_devis = {
                        "id": str(uuid.uuid4()),
                        "source_devis_id": devis_id,
                        "nom": d.get("nom"),
                        "prenom": d.get("prenom"),
                        "telephone": d.get("telephone"),
                        "mail": d.get("mail"),
                        "motif": "Rappel suite devis envoyé",
                        "details": (
                            "Créée automatiquement après clic sur ‘Changer le statut’ (À envoyer → Envoyé).\n"
                            f"Formation : {formation_label or 'Non précisée'}\n"
                            f"Session : {(infos.get('dates') or 'Non précisée')}"
                        ),
                        "date": datetime.datetime.now(pytz.timezone("Europe/Paris")).strftime("%d/%m/%Y %H:%M"),
                        "statut": "A rappeler",
                        "attribution": "Mohamed",
                        "commentaire": "",
                        "commentaire_admin": "",
                        "mail_confirme": "",
                        "mail_erreur": "",
                        "mail_contenu": "",
                        "mail_html": "",
                        "pieces_jointes": [],
                        "reponses": [],
                        "is_doublon": False,
                        "rappel_date": "",
                        "plage": ""
                    }
                    data["demandes"].append(demande_rappel_devis)

                    try:
                        envoyer_mail_attribution_mohamed(demande_rappel_devis)
                    except:
                        pass
            break

    save_data(data)
    return redirect(url_for("admin_devis"))

@app.route("/admin-devis/dossier/<devis_id>")
@login_required
def voir_dossier_devis(devis_id):
    data = load_data()

    devis = next(
        (d for d in data.get("demandes", [])
         if d.get("id") == devis_id
         and d.get("motif") == "Demande de devis détaillé"),
        None
    )

    if not devis:
        abort(404)

    try:
        infos = json.loads(devis.get("details", "{}"))
    except:
        infos = {}

    return render_template(
        "voir_dossier_devis.html",
        devis=devis,
        infos=infos
    )


@app.route("/admin-devis/dossier/<devis_id>/update-vtc-dates", methods=["POST"])
@login_required
def update_vtc_dates_devis(devis_id):
    data = load_data()

    devis = next(
        (d for d in data.get("demandes", [])
         if d.get("id") == devis_id
         and d.get("motif") == "Demande de devis détaillé"),
        None
    )

    if not devis:
        abort(404)

    try:
        infos = json.loads(devis.get("details", "{}"))
    except:
        infos = {}

    if infos.get("formation") == "VTC":
        infos["dates_reelles_formation_vtc"] = request.form.get("dates_reelles_formation_vtc", "").strip()
        devis["details"] = json.dumps(infos, ensure_ascii=False)
        save_data(data)

    return redirect(url_for("voir_dossier_devis", devis_id=devis_id))
    





@app.route("/archives", methods=["GET", "POST"], endpoint="archives")
def archives():
    data = load_data()

    if request.method == "POST":
        action = request.form.get("action")
        if action == "delete_one":
            archive_id = request.form.get("id")
            archive_to_delete = next((a for a in data["archives"] if a.get("id") == archive_id), None)
            if archive_to_delete:
                supprimer_fichiers_demande(archive_to_delete)
            data["archives"] = [a for a in data["archives"] if a["id"] != archive_id]
            save_data(data)
        elif action == "restore_one":
            archive_id = request.form.get("id")
            to_restore = next((a for a in data["archives"] if a.get("id") == archive_id), None)
            if to_restore:
                data.setdefault("demandes", []).append(to_restore)
                data["archives"] = [a for a in data["archives"] if a.get("id") != archive_id]
                save_data(data)
        elif action == "restore_all":
            if data.get("archives"):
                data.setdefault("demandes", []).extend(data["archives"])
                data["archives"] = []
                save_data(data)
        elif action == "clear":
            for archive in data.get("archives", []):
                supprimer_fichiers_demande(archive)
            data["archives"] = []
            save_data(data)
        return redirect(url_for("archives"))

    archives = data["archives"]

    # ✅ Recherche dans archives
    query = request.args.get("q", "").strip().lower()
    if query:
        archives = [
            a for a in archives if
            query in str(a.get("nom", "")).lower()
            or query in str(a.get("prenom", "")).lower()
            or query in str(a.get("mail", "")).lower()
            or query in str(a.get("motif", "")).lower()
            or query in str(a.get("details", "")).lower()
        ]

    return render_template("archives.html", archives=archives, query=query)


def _supprimer_fichiers_devis(devis):
    """Supprime les fichiers générés associés à un devis."""
    for cle in ("pdf_path", "pdf_client_path"):
        chemin = devis.get(cle)
        if chemin and os.path.isfile(chemin):
            try:
                os.remove(chemin)
            except OSError:
                pass


@app.route("/admin-devis/simulations-vae/delete/<simulation_id>", methods=["POST"])
@login_required
def delete_simulation_vae(simulation_id):
    data = load_data()
    data["demandes"] = [
        demande for demande in data.get("demandes", [])
        if not (
            demande.get("id") == simulation_id
            and demande.get("source") == "simulateur_vae_desp"
        )
    ]
    save_data(data)
    return redirect(url_for("admin_devis"))


@app.route("/admin-devis/simulations-vae/delete-all", methods=["POST"])
@login_required
def delete_all_simulations_vae():
    data = load_data()
    data["demandes"] = [
        demande for demande in data.get("demandes", [])
        if demande.get("source") != "simulateur_vae_desp"
    ]
    save_data(data)
    return redirect(url_for("admin_devis"))


@app.route("/admin-devis/delete/<devis_id>", methods=["POST"])
@login_required
def delete_devis(devis_id):
    data = load_data()

    devis = next(
        (d for d in data.get("demandes", [])
         if d.get("id") == devis_id and d.get("motif") == "Demande de devis détaillé"),
        None
    )

    if devis:
        _supprimer_fichiers_devis(devis)
        data["demandes"].remove(devis)
        save_data(data)

    return redirect(url_for("admin_devis"))


@app.route("/admin-devis/delete-all", methods=["POST"])
@login_required
def delete_all_devis():
    data = load_data()
    demandes_conservees = []

    for demande in data.get("demandes", []):
        if demande.get("motif") == "Demande de devis détaillé":
            _supprimer_fichiers_devis(demande)
        else:
            demandes_conservees.append(demande)

    data["demandes"] = demandes_conservees
    save_data(data)
    return redirect(url_for("admin_devis"))


@app.route("/imprimer/<demande_id>")
def imprimer(demande_id):
    data = load_data()
    demande = next((d for d in data["demandes"] if d["id"] == demande_id), None)
    return render_template("imprimer.html", demande=demande)

@app.route("/voir_mail/<demande_id>")
def voir_mail(demande_id):
    data = load_data()
    demande = next((d for d in data["demandes"] if d["id"] == demande_id), None)
    return render_template("voir_mail.html", demande=demande)

@app.route("/repondre/<demande_id>", methods=["GET", "POST"])
def repondre(demande_id):
    data = load_data()
    demande = next((d for d in data["demandes"] if d["id"] == demande_id), None)

    # Si plus dans demandes, chercher dans archives
    if not demande:
        demande = next((a for a in data["archives"] if a["id"] == demande_id), None)
        if not demande:
            return "Demande introuvable", 404
        if request.method == "POST":
            data["archives"].remove(demande)
            data["demandes"].append(demande)

    if request.method == "POST":
        message = request.form.get("message", "").strip()
        paris_tz = pytz.timezone("Europe/Paris")

        pj_files = []
        if "pj" in request.files:
            for f in request.files.getlist("pj"):
                if f and f.filename:
                    filename = secure_filename(f.filename)
                    f.save(os.path.join(UPLOAD_FOLDER, filename))
                    pj_files.append(filename)

        nouvelle_reponse = {
            "date": datetime.datetime.now(paris_tz).strftime("%d/%m/%Y %H:%M"),
            "message": message,
            "pj": pj_files
        }
        demande.setdefault("reponses", []).append(nouvelle_reponse)
        demande["statut"] = "Non traité"

        save_data(data)
        return render_template("merci_reponse.html", demande=demande)

    return render_template("repondre.html", demande=demande)

@app.route("/uploads/<filename>")
def download_file(filename):
    return send_from_directory(UPLOAD_FOLDER, filename)

# ------------------------------------------------------------
# ✅ Route publique pour la plateforme principale (suivi assistance)
# ------------------------------------------------------------
@app.route("/data.json")
def data_json():
    """
    Retourne le nombre de demandes à traiter (statut 'A TRAITER' ou 'Non traité')
    """
    try:
        demandes = _load_data_snapshot().get("demandes", [])
        count = sum(
            1 for demande in demandes
            if demande.get("statut", "").strip().lower() in ("a traiter", "non traité")
        )

        headers = {
            "Content-Type": "application/json",
            "Access-Control-Allow-Origin": "*"
        }
        return {"a_traiter": count}, 200, headers

    except Exception as e:
        print("⚠️ Erreur /data.json :", e)
        return {"a_traiter": -1, "error": str(e)}, 500, {
            "Access-Control-Allow-Origin": "*"
        }
# ------------------------------------------------------------
# 🧩 PAGE : Demande de rappel téléphonique
# ------------------------------------------------------------
@app.route("/rappel", methods=["GET", "POST"])
def rappel():
    data = load_data()

    if request.method == "POST":
        paris_tz = pytz.timezone("Europe/Paris")

        nom = request.form.get("nom", "").strip()
        prenom = request.form.get("prenom", "").strip()
        mail = request.form.get("mail", "").strip()
        telephone = request.form.get("telephone", "").strip()
        formation = request.form.get("formation", "").strip()
        commentaire = request.form.get("commentaire", "").strip()
        plage = request.form.get("plage", "").strip()

        # 💾 Enregistrement dans data.json
        new_demande = {
            "id": str(uuid.uuid4()),
            "nom": nom,
            "prenom": prenom,
            "telephone": telephone,
            "mail": mail,
            "motif": f"Demande de rappel – {formation}",
            "details": f"Créée via le formulaire de rappel.\nPréférence horaire : {plage}\n{commentaire}",
            "justificatif": "",
            "date": datetime.datetime.now(paris_tz).strftime("%d/%m/%Y %H:%M"),
            "attribution": "Mohamed",
            "statut": "A rappeler",
            "commentaire": "",
            "commentaire_admin": "",
            "mail_confirme": "",
            "mail_erreur": "",
            "mail_contenu": "",
            "mail_html": "",
            "pieces_jointes": [],
            "reponses": [],
            "is_doublon": False,
            "plage": plage
        }

        data["demandes"].append(new_demande)
        save_data(data)

        # 📨 Accusé de réception au candidat
        try:
            sujet = "📞 Nous avons bien reçu votre demande de rappel"
            plain = (
                f"Bonjour {prenom},\n\n"
                f"Nous avons bien reçu votre demande de rappel concernant la formation : {formation}.\n"
                f"Notre équipe vous contactera prochainement au {telephone}.\n\n"
                "Merci pour votre intérêt et à très bientôt !\n"
                "— L'équipe Intégrale Academy"
            )

            html = _wrap_html(
                '<h1 style="margin:0 0 12px;font-size:20px;">📞 Demande de rappel reçue</h1>',
                f"""
                <p>Bonjour <strong>{prenom}</strong>,</p>
                <p>Nous avons bien reçu votre demande de rappel concernant la formation :</p>
                <p><strong>{formation}</strong></p>
                <p>Notre équipe vous contactera prochainement au <strong>{telephone}</strong>.</p>
                <p style="margin-top:10px;">Merci pour votre intérêt et à très bientôt !<br>— L'équipe Intégrale Academy</p>
                """
            )
            send_email_html(mail, sujet, plain, html)
        except Exception as e:
            print("⚠️ Erreur envoi mail rappel :", e)

        # 📨 Notification interne à Mohamed
        try:
            envoyer_mail_attribution_mohamed(new_demande)
        except Exception as e:
            print("⚠️ Erreur envoi mail Mohamed :", e)

        # 🔁 Redirections automatiques selon la formation choisie
        if formation == "Chauffeur VTC":
            return redirect("https://www.integraleacademy.com/rdvvtc")
        elif formation == "Dirigeant d'entreprise de sécurité privée (DESP)":
            return redirect("https://www.integraleacademy.com/rdvconfirmedirigeant")
        else:
            return render_template("confirmation.html")

    return render_template("rappel.html")

HEBERGEMENT_MAIL_LOGO = "https://assistance-alw9.onrender.com/static/logo.png"
HEBERGEMENT_ADDRESS = "Intégrale Academy, 54 chemin du Carreou, 83480 Puget-sur-Argens"
_HEBERGEMENT_WEEKDAYS = (
    "lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche",
)
_HEBERGEMENT_MONTHS = (
    "janvier", "février", "mars", "avril", "mai", "juin",
    "juillet", "août", "septembre", "octobre", "novembre", "décembre",
)
HEBERGEMENT_CONVENTION_VERSION = 3
HEBERGEMENT_YOUSIGN_ACTIVE_STATUSES = {"draft", "approval", "ongoing"}
HEBERGEMENT_YOUSIGN_SIGNED_STATUSES = {"done", "signed"}
HEBERGEMENT_YOUSIGN_STATUS_LABELS = {
    "draft": "À préparer",
    "approval": "En préparation",
    "ongoing": "En attente de signature",
    "done": "Signée",
    "signed": "Signée",
    "declined": "Refusée",
    "expired": "Expirée",
    "canceled": "Annulée",
    "rejected": "Rejetée",
    "error": "Erreur d'envoi",
}
HEBERGEMENT_HANDOVER_CHECKLIST = (
    ("convention_reviewed", "Convention relue avec le stagiaire"),
    ("copy_delivery_planned", "Copie de la convention prévue pour le stagiaire"),
    ("rules_explained", "Règles essentielles expliquées"),
    ("key_handed_over", "Clé ou badge remis"),
    ("safety_explained", "Consignes de sécurité et issues indiquées"),
)
HEBERGEMENT_CONVENTION_FIELD_NAMES = (
    "nom", "prenom", "telephone", "mail", "session",
    "personal_address", "postal_code", "city",
    "contract_date", "contract_time", "arrival_date", "arrival_time",
    "departure_date", "departure_time", "key_number",
    "reception_agent", "payment_status",
    "payment_method", "payment_date", "payment_cheque_number",
    "payment_bank", "payment_cheque_date", "receipt_issued",
    "receipt_reference", "deposit_received", "deposit_holder",
    "deposit_bank", "deposit_cheque_number", "deposit_cheque_date",
)
HEBERGEMENT_CONVENTION_FIELD_LIMITS = {
    "nom": 80,
    "prenom": 80,
    "telephone": 30,
    "mail": 160,
    "session": 160,
    "personal_address": 180,
    "postal_code": 12,
    "city": 80,
    "key_number": 40,
    "reception_agent": 120,
    "payment_cheque_number": 60,
    "payment_bank": 100,
    "receipt_reference": 80,
    "deposit_holder": 120,
    "deposit_bank": 100,
    "deposit_cheque_number": 60,
}


def _format_hebergement_date_fr(value):
    return (
        f"{_HEBERGEMENT_WEEKDAYS[value.weekday()]} {value.day} "
        f"{_HEBERGEMENT_MONTHS[value.month - 1]} {value.year}"
    )


def _hebergement_sessions_for_template(data_store=None, today=None, *, include_past=False):
    """Use the on-site A3P calendar, keeping booking labels without exam details."""
    sessions = (
        get_formation_sessions(data_store)
        if include_past
        else get_upcoming_formation_sessions(data_store, today=today)
    )
    options = {}
    for row in sessions.get("cote_azur", {}).get("A3P", []):
        label = re.split(
            r"\s*[-–—]\s*examen\b",
            str(row.get("label") or ""),
            maxsplit=1,
            flags=re.IGNORECASE,
        )[0].strip()
        start_date, end_date = _hebergement_session_dates(label)
        if not start_date or not end_date:
            continue
        options[label] = {
            "label": label,
            "start_date": start_date,
            "end_date": end_date,
            "arrival_label": _format_hebergement_date_fr(
                start_date - datetime.timedelta(days=1)
            ),
        }
    return sorted(options.values(), key=lambda option: (option["start_date"], option["label"]))


def _hebergement_arrival_label(session):
    start_date, _end_date = _hebergement_session_dates(session)
    if not start_date:
        return "la veille du premier jour de formation"
    return _format_hebergement_date_fr(start_date - datetime.timedelta(days=1))


def _hebergement_session_dates(session):
    # Read the saved period too, so old bookings survive calendar edits/deletions.
    start_date, end_date = _session_date_range(session)
    if not start_date or not end_date or end_date < start_date:
        return None, None
    return start_date, end_date


def _hebergement_now_iso():
    return datetime.datetime.now(
        pytz.timezone("Europe/Paris")
    ).isoformat(timespec="seconds")


def _hebergement_date_input(value):
    """Convertit une date enregistrée en valeur ISO utilisable par input[type=date]."""
    raw = str(value or "").strip()
    if not raw:
        return ""
    for fmt in ("%Y-%m-%d", "%d/%m/%Y %H:%M", "%d/%m/%Y"):
        try:
            return datetime.datetime.strptime(raw, fmt).date().isoformat()
        except ValueError:
            continue
    return ""


def _hebergement_date_label(value, fallback="À compléter"):
    iso_value = _hebergement_date_input(value)
    if not iso_value:
        return fallback
    return _format_hebergement_date_fr(
        datetime.datetime.strptime(iso_value, "%Y-%m-%d").date()
    )


def _find_hebergement_reservation(data, reservation_id):
    return next((
        item
        for item in data.get("hebergements", [])
        if str(item.get("id") or "") == str(reservation_id)
    ), None)


def _hebergement_yousign_status_label(status):
    return HEBERGEMENT_YOUSIGN_STATUS_LABELS.get(
        str(status or "draft").strip(), "Statut inconnu"
    )


def _normalize_hebergement_yousign_state(state=None):
    normalized = {
        "signatureRequestId": "",
        "documentId": "",
        "signerId": "",
        "fieldId": "",
        "externalId": "",
        "status": "draft",
        "statusLabel": "À préparer",
        "sentAt": "",
        "lastReminderAt": "",
        "signedAt": "",
        "declinedAt": "",
        "expiredAt": "",
        "canceledAt": "",
        "lastEvent": "",
        "lastEventAt": "",
        "lastSyncedAt": "",
        "lastWebhookAt": "",
        "recipientEmail": "",
        "recipientPhone": "",
        "signedDocumentFilename": "",
        "error": "",
        "errorPayload": None,
    }
    if isinstance(state, dict):
        normalized.update({
            key: value for key, value in state.items() if key in normalized
        })
    normalized["statusLabel"] = _hebergement_yousign_status_label(
        normalized.get("status")
    )
    return normalized


def _hebergement_convention_record(reservation):
    stored = reservation.get("convention_hebergement")
    if not isinstance(stored, dict):
        stored = {}
    stored_fields = stored.get("fields")
    if not isinstance(stored_fields, dict):
        stored_fields = {}

    session_label = str(
        stored_fields.get("session") or reservation.get("session") or ""
    ).strip()
    start_date, end_date = _hebergement_session_dates(session_label)
    arrival_date = start_date - datetime.timedelta(days=1) if start_date else None
    payment_date = _hebergement_date_input(reservation.get("date_paiement"))

    defaults = {
        "nom": str(reservation.get("nom") or "").strip().upper(),
        "prenom": str(reservation.get("prenom") or "").strip().title(),
        "telephone": str(reservation.get("telephone") or "").strip(),
        "mail": str(reservation.get("mail") or "").strip(),
        "session": session_label,
        "personal_address": "",
        "postal_code": "",
        "city": "",
        "contract_date": arrival_date.isoformat() if arrival_date else "",
        "contract_time": "",
        "arrival_date": arrival_date.isoformat() if arrival_date else "",
        "arrival_time": "",
        "departure_date": end_date.isoformat() if end_date else "",
        "departure_time": "",
        "key_number": str(reservation.get("cle_numero") or "").strip(),
        "reception_agent": "",
        "payment_status": str(
            reservation.get("paiement") or "Non payé"
        ).strip(),
        "payment_method": str(
            reservation.get("mode_paiement") or ""
        ).strip(),
        "payment_date": payment_date,
        "payment_cheque_number": "",
        "payment_bank": "",
        "payment_cheque_date": "",
        "receipt_issued": "",
        "receipt_reference": "",
        "deposit_received": "",
        "deposit_holder": "",
        "deposit_bank": "",
        "deposit_cheque_number": "",
        "deposit_cheque_date": "",
    }
    fields = {
        key: str(stored_fields.get(key, default) or "").strip()[
            :HEBERGEMENT_CONVENTION_FIELD_LIMITS.get(key, 40)
        ]
        for key, default in defaults.items()
    }

    stored_checklist = stored.get("checklist")
    if not isinstance(stored_checklist, dict):
        stored_checklist = {}
    checklist = {
        key: bool(stored_checklist.get(key))
        for key, _label in HEBERGEMENT_HANDOVER_CHECKLIST
    }
    return {
        **stored,
        "version": HEBERGEMENT_CONVENTION_VERSION,
        "fields": {**stored_fields, **fields},
        "checklist": {**stored_checklist, **checklist},
        "updated_at": str(stored.get("updated_at") or ""),
    }


def _hebergement_convention_from_form(reservation, form):
    record = _hebergement_convention_record(reservation)
    fields = record["fields"]
    for field_name in HEBERGEMENT_CONVENTION_FIELD_NAMES:
        if field_name in form:
            value = str(form.get(field_name) or "").strip()
            fields[field_name] = value[
                :HEBERGEMENT_CONVENTION_FIELD_LIMITS.get(field_name, 40)
            ]

    if fields["payment_status"] not in {"Payé", "Non payé"}:
        fields["payment_status"] = "Non payé"
    if fields["payment_method"] not in {"", "Chèque", "Espèces"}:
        fields["payment_method"] = ""
    if fields["receipt_issued"] not in {"", "Oui", "Non"}:
        fields["receipt_issued"] = ""
    if fields["deposit_received"] not in {"", "Oui", "Non"}:
        fields["deposit_received"] = ""

    record["checklist"].update({
        key: form.get(f"checklist_{key}") == "on"
        for key, _label in HEBERGEMENT_HANDOVER_CHECKLIST
    })
    record["updated_at"] = _hebergement_now_iso()
    return record


def _hebergement_convention_context(reservation):
    convention = _hebergement_convention_record(reservation)
    fields = convention["fields"]
    session_label = str(
        fields.get("session") or reservation.get("session") or ""
    ).strip()
    start_date, end_date = _hebergement_session_dates(session_label)
    reservation_id = re.sub(
        r"[^A-Za-z0-9]", "", str(reservation.get("id") or "")
    )
    reference_suffix = (reservation_id[:8] or "ACOMPLETER").upper()
    paris_tz = pytz.timezone("Europe/Paris")
    generated_on = datetime.datetime.now(paris_tz).date()

    return {
        "contract_reference": f"HEB-CDA-{reference_suffix}",
        "contract_version": "7 novembre 2026",
        "generated_on": _format_hebergement_date_fr(generated_on),
        "formation_label": "Agent de protection physique des personnes (A3P)",
        "session_label": session_label or "À compléter",
        "formation_start_label": (
            _format_hebergement_date_fr(start_date) if start_date else "À compléter"
        ),
        "formation_end_label": (
            _format_hebergement_date_fr(end_date) if end_date else "À compléter"
        ),
        "contract_date_label": _hebergement_date_label(
            fields.get("contract_date")
        ),
        "contract_time": fields.get("contract_time"),
        "arrival_label": _hebergement_date_label(
            fields.get("arrival_date"),
            _hebergement_arrival_label(session_label),
        ),
        "arrival_time": fields.get("arrival_time"),
        "departure_label": _hebergement_date_label(
            fields.get("departure_date"),
            _format_hebergement_date_fr(end_date) if end_date else "À compléter",
        ),
        "departure_time": fields.get("departure_time"),
        "occupant": {
            "nom": fields.get("nom", "").upper(),
            "prenom": fields.get("prenom", "").title(),
            "telephone": fields.get("telephone", ""),
            "mail": fields.get("mail", ""),
            "address": fields.get("personal_address", ""),
            "postal_code": fields.get("postal_code", ""),
            "city": fields.get("city", ""),
        },
        "key_number": fields.get("key_number", ""),
        "reception_agent": fields.get("reception_agent", ""),
        "payment_status": fields.get("payment_status", "Non payé"),
        "payment_method": fields.get("payment_method", ""),
        "payment_date": _hebergement_date_label(
            fields.get("payment_date"), ""
        ),
        "payment_cheque_number": fields.get("payment_cheque_number", ""),
        "payment_bank": fields.get("payment_bank", ""),
        "payment_cheque_date": _hebergement_date_label(
            fields.get("payment_cheque_date"), ""
        ),
        "receipt_issued": fields.get("receipt_issued", ""),
        "receipt_reference": fields.get("receipt_reference", ""),
        "deposit_received": fields.get("deposit_received", ""),
        "deposit_holder": fields.get("deposit_holder", ""),
        "deposit_bank": fields.get("deposit_bank", ""),
        "deposit_cheque_number": fields.get("deposit_cheque_number", ""),
        "deposit_cheque_date": _hebergement_date_label(
            fields.get("deposit_cheque_date"), ""
        ),
        "handover_checklist": convention.get("checklist") or {},
    }


def _build_hebergement_convention_pdf(reservation):
    from hebergement_contract import build_hebergement_contract_pdf

    return build_hebergement_contract_pdf(
        _hebergement_convention_context(reservation),
        logo_path=os.path.join(app.static_folder, "logo.png"),
    )


def _hebergement_confirmation_email(prenom, session):
    arrival_label = _hebergement_arrival_label(session)
    safe_prenom = html_module.escape(prenom or "")
    safe_session = html_module.escape(session or "")
    safe_arrival = html_module.escape(arrival_label)
    safe_address = html_module.escape(HEBERGEMENT_ADDRESS)

    subject = "Confirmation de votre hébergement – Intégrale Academy"
    plain = (
        f"Bonjour {prenom},\n\n"
        "Votre réservation d’hébergement sur place pour la formation Agent de Protection "
        "Physique des Personnes (A3P) est confirmée.\n\n"
        "RÉCAPITULATIF DE VOTRE RÉSERVATION\n"
        f"- Période de formation : {session}\n"
        f"- Adresse : {HEBERGEMENT_ADDRESS}\n"
        "- Hébergement collectif sur place pendant toute la durée de la formation, week-ends "
        "et jours fériés inclus.\n\n"
        "ARRIVÉE ET REMISE DES CLÉS\n"
        f"La remise des clés peut avoir lieu le {arrival_label}, veille du début de votre "
        "formation, impérativement entre 08h00 et 17h00. Aucune remise de clés ne pourra "
        "être effectuée après 17h00.\n"
        "Si vous ne pouvez pas vous présenter avant 17h00, vous devrez prévoir par vos "
        "propres moyens une solution d’hébergement pour cette nuit et vous présenter au "
        "centre le lendemain matin, à l’heure indiquée sur votre convocation.\n\n"
        "À REMETTRE IMPÉRATIVEMENT DÈS VOTRE ARRIVÉE\n"
        "- Participation financière : 300 €, à verser impérativement dès votre arrivée, "
        "lors de la remise des clés et de la signature du contrat d’hébergement. Le règlement "
        "s’effectue par chèque ou en espèces, dans une enveloppe portant vos nom et prénom.\n"
        "- Dépôt de garantie : un chèque de caution distinct de 200 €, à remettre "
        "impérativement dès votre arrivée, lors de la remise des clés et de la signature du "
        "contrat d’hébergement. Il est destiné à couvrir notamment toute dégradation, perte "
        "de clé ou matériel manquant et sera restitué en l’absence de dommage après "
        "vérification.\n\n"
        "CE QUE VOUS DEVEZ APPORTER\n"
        "- Un sac de couchage ou une couverture (un drap-housse est fourni) ;\n"
        "- Un oreiller ;\n"
        "- Gel douche, savon et shampoing ;\n"
        "- Lessive ;\n"
        "- Des sacs-poubelle et du papier toilette complémentaires si nécessaire entre deux "
        "passages de la société de nettoyage.\n\n"
        "RÈGLES ESSENTIELLES DE L’HÉBERGEMENT\n"
        "- Maintenir les locaux propres, rangés et respecter les espaces communs, le matériel "
        "et les équipements ;\n"
        "- Adopter une tenue correcte et ne pas circuler torse nu ou en sous-vêtements ;\n"
        "- Ne pas fumer ni vapoter à l’intérieur du centre ;\n"
        "- Respecter le voisinage : aucun bruit après 22h00, aucune fête et discrétion "
        "obligatoire ;\n"
        "- Ne pas introduire ni consommer d’alcool ou de drogue et ne pas pénétrer dans le "
        "centre sous leur emprise ;\n"
        "- Ne faire entrer aucune personne extérieure. L’accès est strictement réservé aux "
        "stagiaires hébergés.\n\n"
        "Tout manquement à ces règles peut entraîner des sanctions et la fin de la mise à "
        "disposition de l’hébergement.\n\n"
        "Nous vous remercions de prendre vos dispositions avant votre arrivée.\n\n"
        "L’équipe Intégrale Academy"
    )

    html_body = _wrap_html(
        '<p style="margin:0 0 6px;color:#b27a12;font-size:12px;font-weight:700;'
        'letter-spacing:.08em;text-transform:uppercase;">Hébergement sur place</p>'
        '<h1 style="margin:0 0 18px;color:#172033;font-size:25px;line-height:1.25;">'
        "Votre réservation est confirmée</h1>",
        f"""
        <p style="margin:0 0 16px;">Bonjour <strong>{safe_prenom}</strong>,</p>
        <p style="margin:0 0 20px;">Votre place dans notre hébergement collectif est confirmée pour votre formation <strong>Agent de Protection Physique des Personnes (A3P)</strong>.</p>

        <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="margin:0 0 20px;border-collapse:separate;border-spacing:0;background:#f7f8fb;border:1px solid #e5e8ef;border-radius:10px;overflow:hidden;">
          <tr><td style="padding:14px 16px;border-bottom:1px solid #e5e8ef;color:#667085;width:32%;">Formation</td><td style="padding:14px 16px;border-bottom:1px solid #e5e8ef;color:#172033;font-weight:700;">A3P</td></tr>
          <tr><td style="padding:14px 16px;border-bottom:1px solid #e5e8ef;color:#667085;">Période</td><td style="padding:14px 16px;border-bottom:1px solid #e5e8ef;color:#172033;font-weight:700;">{safe_session}</td></tr>
          <tr><td style="padding:14px 16px;color:#667085;">Adresse</td><td style="padding:14px 16px;color:#172033;font-weight:700;">{safe_address}</td></tr>
        </table>

        <div style="margin:0 0 20px;padding:18px;background:#fff7e6;border:1px solid #f0c36d;border-left:5px solid #b27a12;border-radius:10px;">
          <p style="margin:0 0 6px;color:#7a4d00;font-size:12px;font-weight:700;text-transform:uppercase;letter-spacing:.06em;">Arrivée et remise des clés</p>
          <p style="margin:0 0 8px;color:#172033;font-size:18px;line-height:1.4;"><strong>{safe_arrival}, entre 08h00 et 17h00 impérativement</strong></p>
          <p style="margin:0;color:#5f430d;">Aucune remise de clés ne pourra être effectuée après 17h00. Si vous ne pouvez pas être présent avant cet horaire, vous devrez prévoir par vos propres moyens un hébergement pour cette nuit, puis vous présenter au centre le lendemain matin à l’heure indiquée sur votre convocation.</p>
        </div>

        <h2 style="margin:24px 0 10px;color:#172033;font-size:18px;">Paiement et caution à remettre dès l’arrivée</h2>
        <div style="margin:0 0 10px;padding:14px 16px;border:1px solid #dce3ef;border-radius:9px;">
          <p style="margin:0 0 4px;color:#172033;font-weight:700;">Participation financière — 300 €</p>
          <p style="margin:0;color:#475467;"><strong>À verser impérativement dès votre arrivée, lors de la remise des clés et de la signature du contrat d’hébergement.</strong> Le règlement s’effectue par chèque ou en espèces, dans une enveloppe portant vos nom et prénom. Le montant couvre toute la durée de la formation, week-ends et jours fériés inclus.</p>
        </div>
        <div style="margin:0 0 20px;padding:14px 16px;border:1px solid #dce3ef;border-radius:9px;">
          <p style="margin:0 0 4px;color:#172033;font-weight:700;">Chèque de caution — 200 €</p>
          <p style="margin:0;color:#475467;"><strong>À remettre impérativement dès votre arrivée, lors de la remise des clés et de la signature du contrat d’hébergement.</strong> Ce chèque distinct est destiné à couvrir notamment toute dégradation, perte de clé ou matériel manquant. Il sera restitué en l’absence de dommage après vérification.</p>
        </div>

        <h2 style="margin:24px 0 10px;color:#172033;font-size:18px;">À apporter</h2>
        <ul style="margin:0 0 20px;padding-left:20px;color:#344054;">
          <li style="margin-bottom:5px;">Sac de couchage ou couverture — un drap-housse est fourni ;</li>
          <li style="margin-bottom:5px;">Oreiller, gel douche, savon et shampoing ;</li>
          <li style="margin-bottom:5px;">Lessive ;</li>
          <li>Sacs-poubelle et papier toilette complémentaires si nécessaire entre deux passages de la société de nettoyage.</li>
        </ul>

        <h2 style="margin:24px 0 10px;color:#172033;font-size:18px;">Règles essentielles</h2>
        <ul style="margin:0 0 18px;padding-left:20px;color:#344054;">
          <li style="margin-bottom:5px;">Maintenir les locaux propres et rangés, et respecter les espaces communs, le matériel et les équipements ;</li>
          <li style="margin-bottom:5px;">Adopter une tenue correcte et ne pas circuler torse nu ou en sous-vêtements ;</li>
          <li style="margin-bottom:5px;">Ne pas fumer ni vapoter à l’intérieur du centre ;</li>
          <li style="margin-bottom:5px;">Respecter le voisinage : aucun bruit après 22h00, aucune fête et discrétion obligatoire ;</li>
          <li style="margin-bottom:5px;">Ne pas introduire ni consommer d’alcool ou de drogue et ne pas pénétrer dans le centre sous leur emprise ;</li>
          <li>Ne faire entrer aucune personne extérieure : l’accès est strictement réservé aux stagiaires hébergés.</li>
        </ul>
        <div style="margin:0 0 20px;padding:14px 16px;background:#fff1f0;border:1px solid #f4b4ae;border-radius:9px;color:#8a1c13;">
          <strong>Important :</strong> tout manquement à ces règles peut entraîner des sanctions et la fin de la mise à disposition de l’hébergement.
        </div>
        <p style="margin:0;color:#344054;">Nous vous remercions de prendre vos dispositions avant votre arrivée.<br><br><strong>L’équipe Intégrale Academy</strong></p>
        """,
        logo_src=HEBERGEMENT_MAIL_LOGO,
    )
    return subject, plain, html_body


def _hebergement_arrival_fields(reservation):
    session = reservation.get("session")
    convention = reservation.get("convention_hebergement") or {}
    fields = convention.get("fields", {}) if isinstance(convention, dict) else {}
    if isinstance(fields, dict) and fields.get("session", session) == session:
        return fields
    return {}


def _hebergement_booking_arrival(reservation):
    arrival = _hebergement_date_input(_hebergement_arrival_fields(reservation).get("arrival_date"))
    if arrival:
        return datetime.date.fromisoformat(arrival)
    start, _ = _hebergement_session_dates(reservation.get("session"))
    return start - datetime.timedelta(days=1) if start else None


def _hebergement_reminder_email(reservation, arrival, *, logo_src=HEBERGEMENT_MAIL_LOGO):
    arrival_label = _format_hebergement_date_fr(arrival)
    subject = f"Votre arrivée à Intégrale Academy le {arrival_label}"
    first_name = str(reservation.get("prenom") or "").strip()
    greeting = f"Bonjour {first_name}," if first_name else "Bonjour,"
    fields = _hebergement_arrival_fields(reservation)
    time_value = str(fields.get("arrival_time") or "")
    appointment = (time_value.replace(":", "h") if
                   re.fullmatch(r"(?:0[89]|1[0-6]):[0-5][0-9]|17:00", time_value) else "")
    welcome = ("Je suis Aurélie BAYARD. C’est moi qui vous accueillerai à Intégrale Academy "
               "pour votre séjour pendant la formation A3P. À votre arrivée, présentez-vous à l’accueil "
               "du centre. Nous signerons ensemble votre convention d’hébergement et je vous remettrai vos clés.")
    hours = "Entre 08h00 et 17h00"
    checklist = [
        ("Pour la nuit", "Prenez un sac de couchage ou une couverture et un oreiller. Un drap-housse est fourni."),
        ("Pour le séjour", "Prévoyez vos affaires de toilette et de la lessive."),
    ]
    if reservation.get("paiement") != "Payé":
        checklist.append(("Règlement", "Préparez le montant indiqué dans votre confirmation, par chèque "
                          "ou en espèces, dans une enveloppe portant vos nom et prénom."))
    if fields.get("deposit_received") != "Oui":
        checklist.append(("Caution", "Apportez le chèque de caution distinct prévu dans votre confirmation."))
    late = ("Appelez-moi dès que possible. La remise des clés se termine à 17 h. Au-delà, vous devrez "
            "prévoir un autre hébergement pour cette nuit et vous présenter au centre le lendemain "
            "à l’heure indiquée sur votre convocation.")
    contact_invite = "Si vous avez une question avant votre arrivée, vous pouvez me joindre directement."
    closing = "À bientôt à Puget-sur-Argens,"
    session_label = reservation.get("session") or ""
    maps_url = "https://www.google.com/maps/dir/?api=1&destination=" + quote(HEBERGEMENT_ADDRESS, safe="")
    plain = [
        greeting, welcome, f"ARRIVÉE ET REMISE DES CLÉS\n{arrival_label} · {hours}",
        f"Votre heure d’arrivée prévue est {appointment}." if appointment else "",
        HEBERGEMENT_ADDRESS, maps_url, f"Session A3P · {session_label}",
        "À PRÉPARER AVANT DE PARTIR\n" + "\n".join(f"- {label}. {detail}" for label, detail in checklist),
        f"Si vous risquez d’arriver après 17 h\n{late}",
        f"{contact_invite}\n04 87 83 06 15 · aurelie@integraleacademy.com",
        closing, "Aurélie BAYARD\nResponsable des BTS · Chargée des relations clients\nIntégrale Academy",
    ]
    markup = app.jinja_env.get_template("emails/hebergement_rappel.html").render(
        subject=subject, logo_src=logo_src, greeting=greeting, welcome=welcome,
        arrival_label=arrival_label, hours=hours, appointment=appointment, address=HEBERGEMENT_ADDRESS,
        maps_url=maps_url, session_label=session_label, checklist=checklist, late=late,
        contact_invite=contact_invite, closing=closing,
    )
    return subject, "\n\n".join(line for line in plain if line), markup


def _send_hebergement_reminder(reservation, arrival, address):
    message = _hebergement_reminder_email(reservation, arrival)
    token = _HEBERGEMENT_REMINDER_DELIVERY.set(True)
    try:
        return send_email_html(address, *message)
    finally:
        _HEBERGEMENT_REMINDER_DELIVERY.reset(token)


def run_hebergement_reminders():
    while True:
        try:
            bookings = _load_data_snapshot().get("hebergements", [])
            hebergement_reminders.deliver_due(
                bookings, datetime.datetime.now(pytz.timezone("Europe/Paris")), DATA_FILE,
                _hebergement_booking_arrival, _send_hebergement_reminder, app.logger,
            )
        except Exception:
            app.logger.exception("Échec du passage des rappels d’hébergement")
        time.sleep(15 * 60)


@app.get("/admin_hebergement/<reservation_id>/rappel")
@login_required
def admin_hebergement_rappel(reservation_id):
    booking = _find_hebergement_reservation(_load_data_snapshot(), reservation_id)
    if booking is None:
        abort(404)
    arrival = _hebergement_booking_arrival(booking)
    subject = message = scheduled = None
    if arrival:
        subject, _, message = _hebergement_reminder_email(
            booking, arrival, logo_src=url_for("static", filename="logo.png"),
        )
        scheduled = _format_hebergement_date_fr(arrival - datetime.timedelta(days=2))
    return render_template("admin_hebergement_rappel.html", booking=booking,
                           scheduled=scheduled, subject=subject, message=message)


@app.route("/hebergement", methods=["GET", "POST"])
def hebergement():
    data = load_data()
    paris_tz = pytz.timezone("Europe/Paris")
    hebergement_sessions = _hebergement_sessions_for_template(data)

    if request.method == "POST":
        nom = request.form.get("nom", "").strip()
        prenom = request.form.get("prenom", "").strip()
        telephone = request.form.get("telephone", "").strip()
        mail = request.form.get("email", "").strip()
        session = request.form.get("session", "").strip()

        if session not in {option["label"] for option in hebergement_sessions}:
            return render_template(
                "hebergement.html",
                erreur_session="Cette session n’est plus disponible. Sélectionnez une session à venir.",
                hebergement_sessions=hebergement_sessions,
                form_values=request.form,
            )

        # 🚫 LIMITE DE 10 PLACES PAR SESSION (SÉCURISÉ CÔTÉ SERVEUR)
        nb_places_session = len([
            h for h in data.get("hebergements", [])
            if h.get("session") == session
        ])

        if nb_places_session >= 10:
            return render_template(
                "hebergement.html",
                erreur_session="Notre hébergement est complet pour cette session (10 places réservées sur 10).",
                hebergement_sessions=hebergement_sessions,
                form_values=request.form,
            )

        # ✅ ENREGISTREMENT
        new_resa = {
            "id": str(uuid.uuid4()),
            "nom": nom,
            "prenom": prenom,
            "telephone": telephone,
            "session": session,
            "mail": mail,
            "cle_numero": "",
            "cle_etat": "A donner",
            "date": datetime.datetime.now(paris_tz).strftime("%d/%m/%Y %H:%M"),
            "paiement": "Non payé",
            "mode_paiement": "",
            "date_paiement": ""
        }

        data["hebergements"].append(new_resa)
        save_data(data)

        # --- Mail candidat ---
        subject, plain, html = _hebergement_confirmation_email(prenom, session)

        try:
            send_email_html(mail, subject, plain, html)
        except:
            pass

        # --- Mail admin ---
        try:
            send_email_html(
                "ecole@integraleacademy.com, clement@integraleacademy.com",
                f"🏨 Nouvelle réservation hébergement – {prenom} {nom}",
                plain,
                html
            )
        except:
            pass

        return redirect(url_for("hebergement_confirmation", session=session))

    return render_template(
        "hebergement.html",
        hebergement_sessions=hebergement_sessions,
        form_values={},
    )



@app.route("/hebergement_confirmation")
def hebergement_confirmation():
    session = request.args.get("session", "").strip()
    return render_template(
        "hebergement_confirmation.html",
        session=session,
        arrival_label=_hebergement_arrival_label(session),
    )


def _hebergement_sync_yousign_state(client, state):
    signature_request_id = state.get("signatureRequestId")
    payload = client.get_signature_request(signature_request_id)
    signers_payload = client.get_signature_request_signers(
        signature_request_id
    )
    if isinstance(signers_payload, list):
        signers = signers_payload
    elif isinstance(signers_payload, dict):
        signers = (
            signers_payload.get("data")
            if isinstance(signers_payload.get("data"), list)
            else signers_payload.get("signers", [])
        )
    else:
        signers = []

    api_status = str(payload.get("status") or "").strip()
    signer_statuses = [
        str(signer.get("status") or "").strip()
        for signer in signers if isinstance(signer, dict)
    ]
    if api_status == "done" or (
        signer_statuses
        and all(status in {"done", "signed"} for status in signer_statuses)
    ):
        status = "done"
    elif any(status == "declined" for status in signer_statuses):
        status = "declined"
    elif api_status in HEBERGEMENT_YOUSIGN_STATUS_LABELS:
        status = api_status
    else:
        status = state.get("status") or "ongoing"

    now = _hebergement_now_iso()
    updates = {
        **state,
        "status": status,
        "lastSyncedAt": now,
        "lastEvent": "manual.sync",
        "lastEventAt": now,
        "error": "",
    }
    if status in HEBERGEMENT_YOUSIGN_SIGNED_STATUSES:
        updates["signedAt"] = (
            payload.get("done_at") or payload.get("updated_at") or now
        )
    elif status == "declined":
        updates["declinedAt"] = now
    elif status == "expired":
        updates["expiredAt"] = now
    elif status == "canceled":
        updates["canceledAt"] = now
    return _normalize_hebergement_yousign_state(updates)


def _sync_hebergement_reservation_from_convention(reservation, record):
    fields = record["fields"]
    for field in ("nom", "prenom", "telephone", "mail", "session"):
        reservation[field] = fields.get(field, "")
    reservation["cle_numero"] = fields.get("key_number", "")
    reservation["paiement"] = fields.get("payment_status", "Non payé")
    reservation["mode_paiement"] = fields.get("payment_method", "")
    payment_date = _hebergement_date_input(fields.get("payment_date"))
    if payment_date:
        formatted = datetime.datetime.strptime(
            payment_date, "%Y-%m-%d"
        ).strftime("%d/%m/%Y")
        previous = str(reservation.get("date_paiement") or "")
        reservation["date_paiement"] = (
            previous if previous.startswith(formatted) else formatted
        )
    elif reservation["paiement"] != "Payé":
        reservation["date_paiement"] = ""
    if record["checklist"].get("key_handed_over") and reservation.get("cle_etat") != "Restituee":
        reservation["cle_etat"] = "Donnee"
    reservation["convention_hebergement"] = record


@app.route(
    "/admin_hebergement/<reservation_id>/convention/preparer",
    methods=["GET", "POST"],
)
@login_required
def admin_hebergement_convention_editor(reservation_id):
    data = load_data()
    reservation = _find_hebergement_reservation(data, reservation_id)
    if reservation is None:
        abort(404)

    if request.method == "POST":
        action = request.form.get("editor_action") or "save"
        if action not in {"save", "preview"}:
            abort(400, description="Action indisponible. Rechargez la page de la convention.")

        record = _hebergement_convention_from_form(reservation, request.form)
        _sync_hebergement_reservation_from_convention(reservation, record)
        save_data(data)

        if action == "preview":
            return redirect(url_for(
                "admin_hebergement_convention",
                reservation_id=reservation_id,
                inline="1",
            ))
        flash("Convention enregistrée.", "success")
        return redirect(url_for(
            "admin_hebergement_convention_editor",
            reservation_id=reservation_id,
        ))

    record = _hebergement_convention_record(reservation)
    session_options = [
        option["label"]
        for option in _hebergement_sessions_for_template(data, include_past=True)
    ]
    for saved_label in (reservation.get("session"), record["fields"].get("session")):
        if saved_label and saved_label not in session_options:
            session_options.append(saved_label)
    session_schedule = {}
    for label in session_options:
        start_date, end_date = _hebergement_session_dates(label)
        if start_date and end_date:
            arrival = (start_date - datetime.timedelta(days=1)).isoformat()
            session_schedule[label] = {
                "contract_date": arrival,
                "arrival_date": arrival,
                "departure_date": end_date.isoformat(),
            }

    return render_template(
        "admin_hebergement_convention_editor.html",
        reservation=reservation,
        convention=record,
        fields=record["fields"],
        handover_checklist=HEBERGEMENT_HANDOVER_CHECKLIST,
        session_options=session_options,
        session_schedule=session_schedule,
    )


@app.post("/admin_hebergement/<reservation_id>/convention/yousign/sync")
@login_required
def admin_hebergement_convention_yousign_sync(reservation_id):
    data = load_data()
    reservation = _find_hebergement_reservation(data, reservation_id)
    if reservation is None:
        abort(404)
    record = _hebergement_convention_record(reservation)
    state = _normalize_hebergement_yousign_state(record.get("yousign"))
    if not state.get("signatureRequestId"):
        flash("Aucune demande Yousign à actualiser.", "error")
    elif not is_yousign_configured():
        flash("Yousign n'est pas configuré sur Assistance.", "error")
    else:
        try:
            record["yousign"] = _hebergement_sync_yousign_state(
                YousignClient(), state
            )
            reservation["convention_hebergement"] = record
            save_data(data)
            flash(
                "Statut Yousign actualisé : "
                f"{record['yousign']['statusLabel']}.",
                "success",
            )
        except YousignError as exc:
            flash(
                "Actualisation Yousign impossible : "
                f"{yousign_service_access_message(exc.status_code, exc.payload)}",
                "error",
            )
    return redirect(url_for(
        "admin_hebergement_convention_editor",
        reservation_id=reservation_id,
    ))


@app.post("/admin_hebergement/<reservation_id>/convention/yousign/cancel")
@login_required
def admin_hebergement_convention_yousign_cancel(reservation_id):
    data = load_data()
    reservation = _find_hebergement_reservation(data, reservation_id)
    if reservation is None:
        abort(404)
    record = _hebergement_convention_record(reservation)
    state = _normalize_hebergement_yousign_state(record.get("yousign"))
    if (
        not state.get("signatureRequestId")
        or state.get("status") not in HEBERGEMENT_YOUSIGN_ACTIVE_STATUSES
    ):
        flash("Aucune demande Yousign active ne peut être annulée.", "error")
    elif not is_yousign_configured():
        flash("Yousign n'est pas configuré sur Assistance.", "error")
    else:
        try:
            YousignClient().cancel_signature_request(
                state["signatureRequestId"],
                "Convention d'hébergement annulée par Intégrale Academy.",
            )
            now = _hebergement_now_iso()
            state.update({
                "status": "canceled",
                "canceledAt": now,
                "lastEvent": "signature_request.canceled_by_admin",
                "lastEventAt": now,
                "lastSyncedAt": now,
                "error": "",
            })
            record["yousign"] = _normalize_hebergement_yousign_state(state)
            reservation["convention_hebergement"] = record
            save_data(data)
            flash(
                "Ancienne demande de signature annulée.",
                "success",
            )
        except YousignError as exc:
            flash(
                "Annulation Yousign impossible : "
                f"{yousign_service_access_message(exc.status_code, exc.payload)}",
                "error",
            )
    return redirect(url_for(
        "admin_hebergement_convention_editor",
        reservation_id=reservation_id,
    ))


def _extract_yousign_signed_pdf(content):
    if content.startswith(b"%PDF"):
        return content
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            pdf_names = sorted(
                name for name in archive.namelist()
                if name.lower().endswith(".pdf") and not name.endswith("/")
            )
            if pdf_names:
                return archive.read(pdf_names[0])
    except zipfile.BadZipFile:
        pass
    raise YousignError(
        "Yousign n'a retourné aucun document PDF signé exploitable."
    )


@app.get("/admin_hebergement/<reservation_id>/convention/yousign/download")
@login_required
def admin_hebergement_convention_yousign_download(reservation_id):
    data = load_data()
    reservation = _find_hebergement_reservation(data, reservation_id)
    if reservation is None:
        abort(404)
    record = _hebergement_convention_record(reservation)
    state = _normalize_hebergement_yousign_state(record.get("yousign"))
    if state.get("status") not in HEBERGEMENT_YOUSIGN_SIGNED_STATUSES:
        flash("La convention n'est pas encore signée.", "error")
        return redirect(url_for(
            "admin_hebergement_convention_editor",
            reservation_id=reservation_id,
        ))
    if not state.get("signatureRequestId"):
        abort(404)

    try:
        pdf_content = _extract_yousign_signed_pdf(
            YousignClient().download_signed_documents(
                state["signatureRequestId"]
            )
        )
    except YousignError as exc:
        flash(
            "Téléchargement Yousign impossible : "
            f"{yousign_service_access_message(exc.status_code, exc.payload)}",
            "error",
        )
        return redirect(url_for(
            "admin_hebergement_convention_editor",
            reservation_id=reservation_id,
        ))

    occupant_filename = secure_filename(
        f"{record['fields'].get('nom', '')}_"
        f"{record['fields'].get('prenom', '')}"
    ).strip("_") or "stagiaire"
    response = send_file(
        io.BytesIO(pdf_content),
        as_attachment=True,
        download_name=(
            f"Convention_hebergement_signee_{occupant_filename}.pdf"
        ),
        mimetype="application/pdf",
        max_age=0,
    )
    response.headers["Cache-Control"] = "private, no-store, max-age=0"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.post("/webhooks/yousign/hebergement")
def hebergement_yousign_webhook():
    raw_body = request.get_data()
    webhook_secret = get_yousign_config().webhook_secret
    signature_header_names = (
        "X-Yousign-Signature-256",
        "X-Yousign-Signature",
        "Yousign-Signature",
        "X-Hub-Signature-256",
    )
    signature_header = next((
        request.headers.get(name)
        for name in signature_header_names
        if request.headers.get(name)
    ), "")
    if webhook_secret:
        if not signature_header:
            return {"ok": True, "ignored": True}
        expected = hmac.new(
            webhook_secret.encode("utf-8"), raw_body, hashlib.sha256
        ).hexdigest()
        provided = signature_header.split("=", 1)[-1].strip()
        if not hmac.compare_digest(expected, provided):
            return {"ok": True, "ignored": True}

    payload = request.get_json(silent=True) or {}
    event_name = (
        payload.get("event_name") or payload.get("event")
        or payload.get("type") or ""
    )
    event_statuses = {
        "signature_request.activated": "ongoing",
        "signer.done": "done",
        "signature_request.done": "done",
        "signer.declined": "declined",
        "signature_request.declined": "declined",
        "signature_request.expired": "expired",
        "signature_request.canceled": "canceled",
        "signature_request.rejected": "rejected",
        "signer.notification_delivery_failed": "error",
        "signer.error": "error",
    }
    if event_name not in event_statuses:
        return {"ok": True, "ignored": True}

    data_payload = (
        payload.get("data") if isinstance(payload.get("data"), dict) else {}
    )
    signature_request = (
        data_payload.get("signature_request")
        if isinstance(data_payload.get("signature_request"), dict) else {}
    )
    signer = (
        data_payload.get("signer")
        if isinstance(data_payload.get("signer"), dict) else {}
    )
    signature_request_id = (
        signature_request.get("id")
        or data_payload.get("signature_request_id")
        or payload.get("signature_request_id")
        or (
            signer.get("signature_request", {}).get("id")
            if isinstance(signer.get("signature_request"), dict) else ""
        )
    )
    external_id = (
        signature_request.get("external_id")
        or data_payload.get("external_id")
        or payload.get("external_id")
    )

    data = load_data()
    for reservation in data.get("hebergements", []):
        record = _hebergement_convention_record(reservation)
        state = _normalize_hebergement_yousign_state(record.get("yousign"))
        if not (
            signature_request_id
            and state.get("signatureRequestId") == signature_request_id
        ) and not (
            external_id and state.get("externalId") == external_id
        ):
            continue
        now = _hebergement_now_iso()
        status = event_statuses[event_name]
        state.update({
            "status": status,
            "lastWebhookAt": now,
            "lastEvent": event_name,
            "lastEventAt": now,
            "error": (
                "Yousign n'a pas pu notifier le stagiaire. Vérifiez ses "
                "coordonnées."
                if status == "error" else ""
            ),
        })
        if status == "done":
            state["signedAt"] = now
        elif status == "declined":
            state["declinedAt"] = now
        elif status == "expired":
            state["expiredAt"] = now
        elif status == "canceled":
            state["canceledAt"] = now
        record["yousign"] = _normalize_hebergement_yousign_state(state)
        reservation["convention_hebergement"] = record
        save_data(data)
        return {"ok": True, "target": "hebergement"}
    return {"ok": True, "ignored": True}


@app.get("/admin_hebergement/<reservation_id>/convention")
@login_required
def admin_hebergement_convention(reservation_id):
    reservation = _find_hebergement_reservation(load_data(), reservation_id)
    if reservation is None:
        abort(404)

    pdf_content = _build_hebergement_convention_pdf(reservation)
    occupant_filename = secure_filename(
        f"{reservation.get('nom') or ''}_{reservation.get('prenom') or ''}"
    ).strip("_")
    if not occupant_filename:
        occupant_filename = secure_filename(str(reservation_id)) or "stagiaire"

    response = send_file(
        io.BytesIO(pdf_content),
        as_attachment=request.args.get("inline") != "1",
        download_name=f"Convention_hebergement_{occupant_filename}.pdf",
        mimetype="application/pdf",
        max_age=0,
    )
    response.headers["Cache-Control"] = "private, no-store, max-age=0"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.route("/admin_hebergement", methods=["GET", "POST"])
@login_required
def admin_hebergement():
    data = load_data()
    all_hebergements = data.get("hebergements", [])
    hebergements = list(all_hebergements)

    sessions_disponibles = sorted({
        (h.get("session") or "").strip()
        for h in all_hebergements
        if (h.get("session") or "").strip()
    })

    # 🔍 Recherche
    q = request.args.get("q", "").strip().lower()
    if q:
        hebergements = [
            h for h in hebergements
            if q in h.get("nom", "").lower()
            or q in h.get("prenom", "").lower()
            or q in h.get("mail", "").lower()
            or q in h.get("session", "").lower()
        ]

    session_filter = " ".join((request.args.get("session_filter") or "").split())
    if session_filter:
        session_filter_lower = session_filter.lower()
        hebergements = [
            h for h in hebergements
            if " ".join((h.get("session") or "").split()).lower() == session_filter_lower
        ]

    # 🔽 Tri
    tri = request.args.get("tri")
    if tri == "session":
        hebergements = sorted(hebergements, key=lambda x: x.get("session", ""))

    # ------------------------------------------------------------------
    # 🟢 MISE À JOUR DES RÉSERVATIONS (POST)
    # ------------------------------------------------------------------
    if request.method == "POST":
        action = request.form.get("action")
        resa_id = request.form.get("id")

        # On parcourt TOUS les hébergements (pas filtrés)
        for h in data["hebergements"]:
            if h["id"] == resa_id:

                # 🔑 Numéro de clé
                if action == "cle_numero":
                    h["cle_numero"] = request.form.get("value", "")
                    save_data(data)
                    return "", 204

                # 🔑 État de clé
                if action == "cle_etat":
                    h["cle_etat"] = request.form.get("value", "")
                    save_data(data)
                    return "", 204

                # 🗑️ Supprimer
                if action == "delete":
                    data["hebergements"].remove(h)
                    save_data(data)
                    return redirect(url_for("admin_hebergement"))

                # 💵 Paiement (Payé / Non payé)
                if action == "paiement":
                    h["paiement"] = request.form.get("value")
                    if h["paiement"] == "Payé":
                        paris_tz = pytz.timezone("Europe/Paris")
                        h["date_paiement"] = datetime.datetime.now(paris_tz).strftime("%d/%m/%Y %H:%M")
                    else:
                        h["date_paiement"] = ""
                    save_data(data)
                    return "", 204

                # 💳 Mode de paiement
                if action == "mode":
                    h["mode_paiement"] = request.form.get("value")
                    save_data(data)
                    return "", 204

                # ✏️ Mise à jour générique (nom, prénom, téléphone, mail, session…)
                if action == "update_field":
                    field = request.form.get("field")
                    value = request.form.get("value", "").strip()

                    # Champs autorisés à être modifiés
                    allowed = {"nom", "prenom", "telephone", "mail", "session"}

                    if field not in allowed:
                        return "Champ non autorisé", 400

                    h[field] = value
                    save_data(data)
                    return "", 204


        save_data(data)



    # ------------------------------------------------------------------

    if request.method == "GET" and request.args.get("vue") == "liste":
        return render_template(
            "admin_hebergement_liste.html", hebergements=hebergements,
            selected_session=session_filter, search_query=q,
            arrival_for=_hebergement_booking_arrival,
        )

    return render_template(
        "admin_hebergement.html",
        hebergements=hebergements,
        sessions_disponibles=sessions_disponibles,
        selected_session=session_filter,
        search_query=request.args.get("q", ""),
        tri=tri,
    )


# ------------------------------------------------------------
# 🏨 API publique pour la plateforme principale : hébergement
# ------------------------------------------------------------
@app.route("/hebergement_data.json")
def hebergement_data():
    try:
        hebergements = _load_data_snapshot().get("hebergements", [])

        total = len(hebergements)
        non_payes = sum(1 for h in hebergements if h.get("paiement") != "Payé")
        payes = total - non_payes

        headers = {
            "Content-Type": "application/json",
            "Access-Control-Allow-Origin": "*"
        }

        return {
            "total": total,
            "payes": payes,
            "non_payes": non_payes
        }, 200, headers

    except Exception as e:
        return {
            "total": -1,
            "error": str(e)
        }, 500, {"Access-Control-Allow-Origin": "*"}

from dateutil.relativedelta import relativedelta

def build_echeances_mensuelles(reste: float, date_devis: datetime.date, date_examen: datetime.date):
    """
    Retourne une liste [{"date": date, "montant": float}, ...]
    Règle: prélèvement le 5 du mois suivant la date du devis, puis chaque 5.
    Le total doit être soldé au plus tard J-7 avant l'examen.
    """
    if not date_examen:
        return []

    date_limite = date_examen - datetime.timedelta(days=7)

    # 1er prélèvement = 5 du mois suivant (quoi qu'il arrive)
    first = (date_devis.replace(day=1) + relativedelta(months=1)).replace(day=5)

    # Si c'est déjà après la date limite -> impossible de proposer des prélèvements
    if first > date_limite:
        return []

    # Liste des dates 5/5/5... jusqu'à la date limite
    dates = []
    d = first
    while d <= date_limite:
        dates.append(d)
        d = (d + relativedelta(months=1)).replace(day=5)

    n = len(dates)
    if n == 0:
        return []

    # Répartition du reste sur n échéances
    montant_base = round(float(reste) / n, 2)
    montants = [montant_base] * n
    ecart = round(float(reste) - sum(montants), 2)
    montants[-1] += ecart

    return [{"date": dates[i], "montant": montants[i]} for i in range(n)]



@app.route("/demande-devis", methods=["GET", "POST"])
def demande_devis():
    if request.method == "POST":
        from reportlab.lib.pagesizes import A4
        from reportlab.pdfgen import canvas
        from reportlab.platypus import Table, TableStyle
        from reportlab.lib import colors
        from dateutil.relativedelta import relativedelta

        data = request.form.to_dict()
        data["gclid"] = (data.get("gclid") or "").strip()

        # -------------------------
        # 🔥 NOTATION INTERNE AUTO
        # -------------------------
        notation_interne = ""
        
        if (
            data.get("cpf_consulte") == "OUI"
            and data.get("france_travail") == "NON"
            and data.get("financement_perso") == "OUI"
            and data.get("identite_numerique") == "OUI"
        ):
            notation_interne = "CHAUD"

        # =========================
        # DATE D'EXAMEN (OBLIGATOIRE POUR CERTAINES FORMATIONS)
        # =========================
        date_examen = None
        date_examen_str = data.get("date_examen", "").strip()
        
        if date_examen_str:
            try:
                date_examen = datetime.datetime.strptime(
                    date_examen_str, "%Y-%m-%d"
                ).date()
            except ValueError:
                date_examen = None

        # =========================
        # DATE LIMITE DE PAIEMENT
        # (formation soldée 7 jours avant l’examen)
        # =========================
        date_limite_paiement = None
        
        if date_examen:
            date_limite_paiement = date_examen - datetime.timedelta(days=7)
        
        print("DATE EXAMEN =", date_examen)
        print("DATE LIMITE PAIEMENT =", date_limite_paiement)



        # =========================
        # DATE DU DEVIS (AVANT TOUT)
        # =========================
        date_devis = datetime.date.today()

        # =========================
        # TARIFS
        # =========================
        TARIFS = {
            "A3P": 4200,
            "APS": 1650,
            "VTC": 1500,
            "DESP_INIT": 4300,
            "DESP_VAE": 3800
        }

        formation = data.get("formation")
        tarif = TARIFS.get(formation, 0)
        try:
            cpf = int(float((data.get("cpf_montant") or "0").replace(",", ".").replace(" ", "")))
        except:
            cpf = 0

        reste = max(tarif - cpf, 0)

        # =========================
        # MONTANT FRANCE TRAVAIL
        # =========================
        if data.get("france_travail") == "OUI":
            montant_ft = max(tarif - cpf, 0)
        else:
            montant_ft = 0


        # =========================
        # PARSING DATE DÉBUT
        # =========================
        date_debut = None
        try:
            import re
            mois_fr = {
                "janvier": 1, "février": 2, "mars": 3, "avril": 4,
                "mai": 5, "juin": 6, "juillet": 7, "août": 8,
                "septembre": 9, "octobre": 10, "novembre": 11, "décembre": 12
            }
            txt = data.get("dates", "")
            debut = txt.split("au")[0].strip()
            jour, mois = debut.split()
            annee = int(re.search(r"(20\d{2})", txt).group(1))
            date_debut = datetime.date(annee, mois_fr[mois.lower()], int(jour))
        except:
            pass

        if not date_debut:
            date_debut = date_devis




        # =========================
        # PDF
        # =========================
        pdf_path = f"/mnt/data/devis_{uuid.uuid4().hex}.pdf"
        c = canvas.Canvas(pdf_path, pagesize=A4)
        width, height = A4
        y = height - 40

        logo_path = os.path.join(app.root_path, "static", "logo.png")
        if os.path.exists(logo_path):
            c.drawImage(
                ImageReader(logo_path),
                40,
                height - 120,
                width=160,
                preserveAspectRatio=True,
                mask="auto"
            )

        y -= 90

        c.setFont("Helvetica-Bold", 20)
        c.drawCentredString(width/2, y, "DEVIS & PLAN DE FINANCEMENT")
        y -= 40

        c.setFont("Helvetica", 10)
        c.drawCentredString(
            width / 2,
            y,
            f"Date d’émission du devis : {date_devis.strftime('%d/%m/%Y')}"
        )
        y -= 25

        def v(key):
            val = (data.get(key) or "").strip()
            return val if val else "—"

        def yn(key):
            val = (data.get(key) or "").strip().upper()
            return val if val in ("OUI", "NON") else (val or "—")


        # =========================
        # INFOS STAGIAIRE – FORMULAIRE COMPLET
        # =========================
        c.setFont("Helvetica-Bold", 14)
        c.drawString(40, y, "Informations stagiaire")
        y -= 20
        c.setFont("Helvetica", 11)
        
        lignes = [
            ("Nom", v("nom")),
            ("Prénom", v("prenom")),
            ("Téléphone", v("telephone")),
            ("Email", v("mail")),
            ("Confirmation email", v("mail_confirm")),
        
            ("Formation", v("formation")),
            ("Session / Dates", v("dates")),
            ("Dates réelles de formation VTC", v("dates_reelles_formation_vtc")),
        
            ("CPF consulté", yn("cpf_consulte")),
            ("Montant CPF", f"{v('cpf_montant')} €"),
        
            ("France Travail", yn("france_travail")),
            ("Si refus France Travail : financement personnel", yn("ft_refus_ok")),
            ("Financement personnel / fonds disponibles", yn("financement_perso")),
        
            ("Identité Numérique La Poste", yn("identite_numerique")),
        ]
        
        for label, value in lignes:
            if y < 120:
                c.showPage()
                y = height - 60
                c.setFont("Helvetica", 11)
            c.drawString(40, y, f"{label} : {value}")
            y -= 14
        
        # =========================
        # CNAPS
        # =========================
        y -= 10
        c.setFont("Helvetica-Bold", 14)
        c.drawString(40, y, "Situation CNAPS")
        y -= 20
        c.setFont("Helvetica", 11)
        
        cnaps = [
            ("Carte professionnelle CNAPS valide", yn("cnaps_ok")),
            ("Garde à vue / prise d’empreintes", yn("garde_vue")),
            ("Titulaire d’un titre de séjour", yn("titre_sejour")),
        ]
        
        for label, value in cnaps:
            if y < 120:
                c.showPage()
                y = height - 60
                c.setFont("Helvetica", 11)
            c.drawString(40, y, f"{label} : {value}")
            y -= 14


        # =========================
        # RÉCAP FINANCIER
        # =========================
        c.setFont("Helvetica-Bold", 14)
        c.drawString(40, y, "Récapitulatif financier")
        y -= 20

        c.setFont("Helvetica", 11)
        c.drawString(40, y, f"Prix formation : {tarif} €")
        y -= 14
        c.drawString(40, y, f"Montant CPF : {cpf} €")
        y -= 14
        c.setFont("Helvetica-Bold", 11)
        c.drawString(40, y, f"Reste à charge : {reste} €")
        y -= 30

        c.setFont("Helvetica-Oblique", 9)
        c.drawString(
            40,
            y,
            "Prélèvements effectués le 5 de chaque mois. "
            "Premier prélèvement le 5 du mois suivant l’inscription. "
            "La formation doit être intégralement réglée au plus tard 7 jours avant l’examen."
        )

        y -= 30



        c.save()

        # =========================
        # SAUVEGARDE + MAIL
        # =========================
        data_store = load_data()
        data_store["demandes"].append({
            "id": str(uuid.uuid4()),
            "token_plan": uuid.uuid4().hex,
            "nom": data.get("nom"),
            "prenom": data.get("prenom"),
            "telephone": data.get("telephone"),
            "mail": data.get("mail"),
            "motif": "Demande de devis détaillé",
            "details": json.dumps(data, ensure_ascii=False),
            "date": datetime.datetime.now(pytz.timezone("Europe/Paris")).strftime("%d/%m/%Y %H:%M"),
            "statut": "Non traité",
            "attribution": "",
            "commentaire": "",
            "commentaire_admin": "",
            "mail_confirme": "",
            "mail_erreur": "",
            "mail_contenu": "",
            "mail_html": "",
            "pieces_jointes": [],
            "reponses": [],
            "is_doublon": False,
            "rappel_date": "",
            "plage": "",
            "statut_devis": "A envoyer",
            "notation_interne": notation_interne,
            "echeancier_manuel": [],
            "pdf_path": pdf_path
        })

        # ✅ Ne pas créer de rappel Mohamed au dépôt du dossier devis.
        # Le rappel doit être créé uniquement quand le statut passe à "Envoyé"
        # via le bouton "Changer le statut" dans l'admin devis.
        save_data(data_store)

        ultra = (
            data.get("cpf_consulte") == "OUI" and
            data.get("france_travail") == "NON" and
            data.get("financement_perso") == "OUI" and
            data.get("identite_numerique") == "OUI"
        )

        return redirect(url_for(
            "confirmation_devis",
            ultra="1" if ultra else "0",
            formation=formation
        ))


    gclid = (request.args.get("gclid") or "").strip()
    return render_template(
        "demande_devis.html",
        dates_options=PLAN_DATES,
        gclid=gclid
    )





@app.route("/confirmation-devis")
def confirmation_devis():
    ultra = request.args.get("ultra") == "1"
    formation = request.args.get("formation")
    return render_template(
        "confirmation_devis.html",
        ultra=ultra,
        formation=formation
    )


@app.route("/admin-devis/pdf/<devis_id>")
@login_required
def voir_pdf_devis(devis_id):
    data = load_data()

    devis = next(
        (d for d in data.get("demandes", [])
         if d.get("id") == devis_id and d.get("motif") == "Demande de devis détaillé"),
        None
    )

    if not devis:
        abort(404)

    pdf_path = devis.get("pdf_path")
    if not pdf_path or not os.path.exists(pdf_path):
        abort(404)

    return send_from_directory(
        os.path.dirname(pdf_path),
        os.path.basename(pdf_path)
    )

@app.route("/admin-devis/pdf-client/<devis_id>")
@login_required
def voir_pdf_client(devis_id):
    data = load_data()

    devis = next(
        (d for d in data.get("demandes", [])
         if d.get("id") == devis_id
         and d.get("motif") == "Demande de devis détaillé"),
        None
    )

    if not devis:
        abort(404)

    pdf_client_path = devis.get("pdf_client_path")
    if not pdf_client_path or not os.path.exists(pdf_client_path):
        abort(404)

    return send_from_directory(
        os.path.dirname(pdf_client_path),
        os.path.basename(pdf_client_path)
    )




@app.route("/devis_data.json")
def devis_data():
    try:
        demandes = _load_data_snapshot().get("demandes", [])
        devis_a_envoyer = sum(
            1 for demande in demandes
            if demande.get("motif") == "Demande de devis détaillé"
            and demande.get("statut_devis") == "A envoyer"
        )

        return {
            "a_envoyer": devis_a_envoyer
        }, 200, {
            "Access-Control-Allow-Origin": "*"
        }

    except Exception as e:
        return {
            "a_envoyer": -1,
            "error": str(e)
        }, 500, {
            "Access-Control-Allow-Origin": "*"
        }

@app.route("/admin-devis/plan-financement/<devis_id>")
@login_required
def plan_financement_devis(devis_id):
    data = load_data()

    devis = next(
        (d for d in data.get("demandes", [])
         if d.get("id") == devis_id
         and d.get("motif") == "Demande de devis détaillé"),
        None
    )

    if not devis:
        abort(404)

    # -------------------------------
    # Infos formulaire
    # -------------------------------
    try:
        infos = json.loads(devis.get("details", "{}"))
    except:
        infos = {}

    formation = infos.get("formation")

    formation_label = PLAN_FORMATIONS.get(formation, formation)

    devis_ctx = build_devis_context(
        formation_code=formation,
        formation_label=formation_label,
        dates_txt=infos.get("dates", ""),
        sequence=1,
        formation_details=infos,
    )

    if formation == "SSIAP2":
        return render_template("ssiap2_quote_request.html", dates=infos.get("dates", ""))
    tarif = get_formation_tarif(formation, infos)

    try:
        cpf = int(float(infos.get("cpf_montant", 0)))
    except:
        cpf = 0

    # France Travail
    if infos.get("france_travail") == "OUI":
        ft = max(tarif - cpf, 0)
    else:
        ft = 0

    reste_avec_ft = max(tarif - cpf - ft, 0)
    reste_sans_ft = max(tarif - cpf, 0)

    centre_code = _normalize_centre_code(infos.get("centre"))
    centre_label, centre_address = _centre_label_and_address(centre_code)
    centre_legal = _centre_legal_block(centre_code)

    date_devis = datetime.date.today()
    date_devis_txt = (devis.get("date") or "").strip()
    for fmt in ("%d/%m/%Y %H:%M", "%d/%m/%Y"):
        try:
            if date_devis_txt:
                date_devis = datetime.datetime.strptime(date_devis_txt, fmt).date()
                break
        except ValueError:
            continue

    # -------------------------------
    # Échéancier (si date examen)
    # -------------------------------
    date_examen_txt = (infos.get("date_examen") or "").strip()
    if not date_examen_txt:
        date_examen_txt = _parse_exam_date_from_dates_txt(infos.get("dates", ""))

    date_examen = None
    try:
        if date_examen_txt:
            date_examen = datetime.datetime.strptime(
                date_examen_txt, "%Y-%m-%d"
            ).date()
    except:
        date_examen = None

    # 🔁 Échéancier manuel prioritaire
    if devis.get("echeancier_manuel"):
        echeances = devis["echeancier_manuel"]
    else:
        echeances = build_echeances_mensuelles(
            reste=reste_sans_ft,
            date_devis=date_devis,
            date_examen=date_examen
        )


    return render_template(
        "plan_financement.html",
        devis=devis,
        prenom=devis.get("prenom"),
        nom=devis.get("nom"),
        email=devis.get("mail"),
        formation_label=formation_label,
        dates=infos.get("dates"),
        centre_label=centre_label,
        centre_address=centre_address,
        centre_legal=centre_legal,
        cpf=cpf,
        ft=ft,
        reste_avec_ft=reste_avec_ft,
        reste_sans_ft=reste_sans_ft,
        echeances=echeances,
        **devis_ctx
    )




@app.route("/test-plan-financement")
def test_plan_financement():
    echeances = [
        {"date": "05/04/2026", "montant": "525"},
        {"date": "05/05/2026", "montant": "525"},
        {"date": "05/06/2026", "montant": "525"},
        {"date": "05/07/2026", "montant": "525"},
        {"date": "05/08/2026", "montant": "525"},
        {"date": "05/09/2026", "montant": "525"},
        {"date": "05/10/2026", "montant": "525"},
        {"date": "05/11/2026", "montant": "525"},
    ]

    return render_template(
        "plan_financement.html",
        prenom="Clément",
        nom="VAILLANT",
        formation_label="A3P – Agent de Protection Physique des Personnes",
        dates="Mars 2026 → Novembre 2026",
        cpf=3000,
        ft=1200,
        reste_avec_ft=0,
        reste_sans_ft=1200,
        echeances=echeances
    )

@app.route("/admin-devis/echeancier/<devis_id>", methods=["POST"])
@login_required
def save_echeancier(devis_id):
    data = load_data()

    devis = next(
        (d for d in data.get("demandes", [])
         if d.get("id") == devis_id
         and d.get("motif") == "Demande de devis détaillé"),
        None
    )

    if not devis:
        abort(404)

    dates = request.form.getlist("date[]")
    montants = request.form.getlist("montant[]")

    echeancier = []
    for d, m in zip(dates, montants):
        if d and m:
            try:
                echeancier.append({
                    "date": d,
                    "montant": float(m)
                })
            except:
                pass

    # 💾 Sauvegarde de l’échéancier manuel (sans contrôle du reste)
    devis["echeancier_manuel"] = echeancier
    
    # Total informatif uniquement
    devis["echeancier_total"] = round(
        sum(e["montant"] for e in echeancier), 2
    )
    
    save_data(data)


    return redirect(url_for("plan_financement_devis", devis_id=devis_id))


@app.route("/admin-devis/envoyer-plan/<devis_id>", methods=["POST"])
@login_required
def envoyer_plan_financement(devis_id):
    data = load_data()

    devis = next(
        (d for d in data.get("demandes", [])
         if d.get("id") == devis_id
         and d.get("motif") == "Demande de devis détaillé"),
        None
    )
    if not devis:
        abort(404)

    plan_url = url_for("plan_public", token=devis.get("token_plan"), _external=True)

    email = devis.get("mail")
    prenom = devis.get("prenom", "").strip()
    
    # 🔎 Formation = dans devis["details"] (JSON)
    try:
        infos = json.loads(devis.get("details", "{}"))
    except:
        infos = {}
    
    formation = (infos.get("formation") or "").strip()
    
    formation_label = PLAN_FORMATIONS.get(formation, formation)


    subject = "📄 Votre devis détaillé — Intégrale Academy"

    # ✅ TEXTE BRUT aligné avec le HTML
    plain = (
        f"Bonjour {prenom},\n\n"
        f"Je fais suite à votre demande de devis concernant notre formation {formation_label}.\n"
        "Je vous prie de bien vouloir trouver ci-dessous votre devis détaillé :\n\n"
        f"{plan_url}\n\n"
        "Vous pouvez également télécharger le dossier de présentation de notre formation :\n"
        "https://www.integraleacademy.com/dossiersfc\n\n"
        "Si vous avez la moindre question, n'hésitez pas à nous contacter au 04 22 47 07 68.\n\n"
        "Bien cordialement,\n"
        "Clément VAILLANT - Directeur Intégrale Academy\n"
        "Ce lien est personnel et sécurisé."
    )

    # ✅ HTML = ton “2e texte”, mais avec la vraie variable Python
    html = _wrap_html(
        "<h1>📄 Votre devis détaillé</h1>",
        f"""
        <p>Bonjour <strong>{prenom}</strong>,</p>

        <p>
          Je fais suite à votre demande de devis concernant notre formation <strong>{formation_label}</strong>.
          <br>
          Je vous prie de bien vouloir trouver ci-dessous votre <strong>devis détaillé</strong> :
        </p>

        <p style="text-align:center;margin:24px 0 10px;">
          <a href="{plan_url}"
             style="display:inline-block;
                    padding:14px 26px;
                    background:#0d6efd;
                    color:white;
                    text-decoration:none;
                    border-radius:8px;
                    font-weight:700;">
            👉 Consulter mon devis détaillé
          </a>
        </p>

        <p style="text-align:center;margin:10px 0 24px;">
          <a href="https://www.integraleacademy.com/dossiersfc"
             style="display:inline-block;
                    padding:14px 26px;
                    background:#0f1f33;
                    color:white;
                    text-decoration:none;
                    border-radius:8px;
                    font-weight:700;">
            📎 Télécharger le dossier de présentation de notre formation
          </a>
        </p>

        <p style="margin:0 0 10px;">
          Si vous avez la moindre question, n'hésitez pas à nous contacter au
          <strong>04 22 47 07 68</strong>.
        </p>

        <p style="font-size:13px;color:#666;margin:0;">
          Ce lien est personnel et sécurisé.
        </p>

        <p style="margin-top:16px;">
          Bien cordialement,<br>
          <strong>Clément VAILLANT - Directeur Intégrale Academy</strong>
        </p>
        """
    )

    # ... ensuite ton envoi email (smtp/brevo/etc.) avec plain+html


    # Envoi email
    email_sent = bool(send_email_html(
        to_emails=email,
        subject=subject,
        plain_text=plain,
        html_body=html
    ))
    if email_sent:
        _crm_record_quote_email_sent(data, devis, subject, html)

    # ---------------------------------
    # Statut + sauvegarde
    # ---------------------------------
    devis["statut_devis"] = "Envoyé"
    devis["date_envoi_plan"] = datetime.datetime.now(
        pytz.timezone("Europe/Paris")
    ).strftime("%d/%m/%Y %H:%M")

    # 📞 Créer la demande de rappel dans l'admin uniquement quand le devis est envoyé
    rappel_existant = next(
        (
            d for d in data.get("demandes", [])
            if d.get("source_devis_id") == devis_id
            and d.get("motif") == "Rappel suite devis envoyé"
        ),
        None
    )

    if not rappel_existant:
        demande_rappel_devis = {
            "id": str(uuid.uuid4()),
            "source_devis_id": devis_id,
            "nom": devis.get("nom"),
            "prenom": devis.get("prenom"),
            "telephone": devis.get("telephone"),
            "mail": devis.get("mail"),
            "motif": "Rappel suite devis envoyé",
            "details": (
                "Créée automatiquement après clic sur ‘Devis envoyé’.\n"
                f"Formation : {formation_label or 'Non précisée'}\n"
                f"Session : {(infos.get('dates') or 'Non précisée')}"
            ),
            "date": datetime.datetime.now(pytz.timezone("Europe/Paris")).strftime("%d/%m/%Y %H:%M"),
            "statut": "A rappeler",
            "attribution": "Mohamed",
            "commentaire": "",
            "commentaire_admin": "",
            "mail_confirme": "",
            "mail_erreur": "",
            "mail_contenu": "",
            "mail_html": "",
            "pieces_jointes": [],
            "reponses": [],
            "is_doublon": False,
            "rappel_date": "",
            "plage": ""
        }
        data["demandes"].append(demande_rappel_devis)

        try:
            envoyer_mail_attribution_mohamed(demande_rappel_devis)
        except:
            pass

    save_data(data)

    return redirect(url_for("admin_devis"))



@app.route("/plan/<token>")
def plan_public(token):
    data = load_data()

    devis = next(
        (d for d in data.get("demandes", [])
         if d.get("motif") == "Demande de devis détaillé"
         and d.get("token_plan") == token),
        None
    )

    if not devis:
        return "Lien invalide ou expiré", 404

    try:
        infos = json.loads(devis.get("details", "{}"))
    except:
        infos = {}

    formation = infos.get("formation")

    formation_label = PLAN_FORMATIONS.get(formation, formation)

    devis_ctx = build_devis_context(
        formation_code=formation,
        formation_label=formation_label,
        dates_txt=infos.get("dates", ""),
        sequence=1,
        formation_details=infos,
    )

    if formation == "SSIAP2":
        return render_template("ssiap2_quote_request.html", dates=infos.get("dates", ""))
    tarif = get_formation_tarif(formation, infos)

    try:
        cpf = int(float(infos.get("cpf_montant", 0)))
    except:
        cpf = 0

    ft = max(tarif - cpf, 0) if infos.get("france_travail") == "OUI" else 0
    reste_avec_ft = max(tarif - cpf - ft, 0)
    reste_sans_ft = max(tarif - cpf, 0)
    centre_code = _normalize_centre_code(infos.get("centre"))
    centre_label, centre_address = _centre_label_and_address(centre_code)
    centre_legal = _centre_legal_block(centre_code)

    # 🔁 Échéancier : manuel PRIORITAIRE, sinon automatique
    if devis.get("echeancier_manuel") and len(devis["echeancier_manuel"]) > 0:
        echeances = devis["echeancier_manuel"]
    else:
        # date examen (champ dédié prioritaire, fallback via texte de session)
        date_examen = None
        date_examen_txt = (infos.get("date_examen") or "").strip()
        if not date_examen_txt:
            date_examen_txt = _parse_exam_date_from_dates_txt(infos.get("dates", ""))
        try:
            if date_examen_txt:
                date_examen = datetime.datetime.strptime(
                    date_examen_txt, "%Y-%m-%d"
                ).date()
        except:
            date_examen = None

        # date devis (évite de recalculer un échéancier différent selon la date de consultation)
        date_devis = datetime.date.today()
        date_devis_txt = (devis.get("date") or "").strip()
        for fmt in ("%d/%m/%Y %H:%M", "%d/%m/%Y"):
            try:
                if date_devis_txt:
                    date_devis = datetime.datetime.strptime(date_devis_txt, fmt).date()
                    break
            except ValueError:
                continue
    
        echeances = build_echeances_mensuelles(
            reste=reste_sans_ft,
            date_devis=date_devis,
            date_examen=date_examen
        )


    return render_template(
        "plan_financement.html",
        prenom=devis.get("prenom"),
        nom=devis.get("nom"),
        email=devis.get("mail"),
        formation_label=formation_label,
        dates=infos.get("dates"),
        centre_label=centre_label,
        centre_address=centre_address,
        centre_legal=centre_legal,
        cpf=cpf,
        ft=ft,
        reste_avec_ft=reste_avec_ft,
        reste_sans_ft=reste_sans_ft,
        echeances=echeances,
        readonly=True,
        **devis_ctx
    )


@app.route("/plan-simulation/<token>")
def plan_simulation_public(token):
    data = load_data()
    plans = data.get("plans_simulation", [])
    plan = next((p for p in plans if p.get("token") == token), None)
    if not plan:
        return "Lien invalide ou expiré", 404

    simulation = plan.get("simulation") or {}
    formation_code = simulation.get("formation")
    formation_label = PLAN_FORMATIONS.get(formation_code, formation_code)
    devis_ctx = build_devis_context(
        formation_code=formation_code,
        formation_label=formation_label,
        dates_txt=simulation.get("dates", ""),
        sequence=1,
        formation_details=simulation,
    )
    centre_code = _normalize_centre_code(simulation.get("centre"))
    centre_label, centre_address = _centre_label_and_address(centre_code)
    centre_legal = _centre_legal_block(centre_code)

    return render_template(
        "plan_financement.html",
        prenom=plan.get("prenom"),
        nom=plan.get("nom"),
        email=plan.get("mail"),
        formation_label=formation_label,
        dates=simulation.get("dates", ""),
        centre_label=centre_label,
        centre_address=centre_address,
        centre_legal=centre_legal,
        cpf=simulation.get("cpf", 0),
        ft=simulation.get("ft", 0),
        reste_avec_ft=simulation.get("reste_avec_ft", 0),
        reste_sans_ft=simulation.get("reste_sans_ft", 0),
        echeances=plan.get("echeances") or [],
        readonly=True,
        **devis_ctx
    )



@app.route("/lookup_hebergement.json")
def lookup_hebergement():
    email = (request.args.get("email") or request.args.get("mail") or "").strip().lower()
    nom = (request.args.get("nom") or "").strip().lower()
    prenom = (request.args.get("prenom") or "").strip().lower()
    session_txt = " ".join((request.args.get("session") or "").split())

    if not email and not (nom and prenom):
        return {"ok": False, "error": "missing email or (nom+prenom)"}, 400, {
            "Access-Control-Allow-Origin": "*"
        }

    data = load_data()
    hebergements = data.get("hebergements", [])

    def norm(s: str) -> str:
        return " ".join((s or "").strip().lower().split())

    def match(h):
        h_mail = norm(h.get("mail"))  # ou: norm(h.get("mail") or h.get("email"))
        h_nom = norm(h.get("nom"))
        h_prenom = norm(h.get("prenom"))

        in_mail = norm(email)
        in_nom = norm(nom)
        in_prenom = norm(prenom)

        # 1) Email si possible
        email_ok = False
        if in_mail and h_mail:
            email_ok = (h_mail == in_mail)

        # 2) Fallback nom/prenom si possible
        name_ok = False
        if in_nom and in_prenom and h_nom and h_prenom:
            name_ok = (h_nom == in_nom and h_prenom == in_prenom)

        if not (email_ok or name_ok):
            return False

        # 3) session optionnelle
        if session_txt:
            hs = norm(h.get("session"))
            return hs == norm(session_txt)

        return True

    reserved = any(match(h) for h in hebergements)

    return {
        "ok": True,
        "reserved": reserved,
        "status": "réservé" if reserved else "inconnu"
    }, 200, {"Access-Control-Allow-Origin": "*"}











        



CRM_STATUSES = [
    "Nouveaux", "Blocage", "RDV programmé",
    "RDV programmé sans rendez-vous", "En cours",
    "A relancer", "Disqualifié", "Converti",
]
CRM_RESERVED_STATUSES = {"A relancer", "Disqualifié", "Converti"}
CRM_SECONDARY_STATUSES = (
    "Prochain RDV inscription", "Financement FT en cours",
    "Financement FT refusé", "Def MOB", "POEI", "C2P en cours",
    "Transition pro", "Marché FT",
)
CRM_SECONDARY_ONLY_STATUSES = set(CRM_SECONDARY_STATUSES) | {"Session FT"}
CRM_FT_SECONDARY_BY_STATUS = {
    "en_cours_instruction": "Financement FT en cours",
    "refusee": "Financement FT refusé",
}
CRM_FT_STATUS_BY_SECONDARY = {
    secondary: funding_status
    for funding_status, secondary in CRM_FT_SECONDARY_BY_STATUS.items()
}
CRM_MANUAL_STATUS_SOURCE = "manual"
CRM_ASSET_VERSION = "20261204-calendrier-session"
CRM_PAGE_LABELS = {
    "accueil": "Accueil",
    "fil-actu": "Fil d’actualité",
    "fil-dossiers": "Fil dossiers",
    "calendrier": "Calendrier",
    "contacts": "Contacts",
    "pistes": "Pistes",
    "relances": "Relances",
    "demandes-rappel": "Demande de rappel",
    "inscrits": "Inscrits",
    "disqualifies": "Disqualifiés",
    "notifications": "Notifications",
    "modeles": "Modèles",
    "exports": "Exports",
}


def _crm_migrate_registration_appointment_status(contact):
    """Déplace sans perte l'ancienne étape principale vers la seconde timeline."""
    if contact.get("statut") != "Prochain RDV inscription":
        return False
    contact["statut"] = "En cours"
    if not contact.get("statut_secondaire"):
        contact["statut_secondaire"] = "Prochain RDV inscription"
    return True


def _crm_statuses(data=None):
    """Retourne le pipeline personnalisable, complété des statuts système."""
    manual_appointment_status = "RDV programmé sans rendez-vous"
    configured = (data or {}).get("crm_statuses")
    if not isinstance(configured, list):
        return list(CRM_STATUSES)
    clean = []
    for value in configured:
        label = str(value or "").strip()
        if (label and label not in clean and label not in CRM_RESERVED_STATUSES
                and label not in CRM_SECONDARY_ONLY_STATUSES):
            clean.append(label)
    for required_status in (manual_appointment_status, "En cours"):
        if required_status in clean:
            clean.remove(required_status)
    insertion_index = (
        clean.index("RDV programmé") + 1
        if "RDV programmé" in clean else len(clean)
    )
    clean.insert(insertion_index, manual_appointment_status)
    clean.insert(insertion_index + 1, "En cours")
    clean.extend(status for status in CRM_STATUSES if status in CRM_RESERVED_STATUSES)
    return clean

CALENDLY_API_BASE = "https://api.calendly.com"
CALENDLY_WEBHOOK_EVENTS = ("invitee.created", "invitee.canceled")


class CalendlyAPIError(RuntimeError):
    def __init__(self, status_code, payload=None):
        self.status_code = status_code
        self.payload = payload if isinstance(payload, dict) else {}
        title = str(self.payload.get("title") or "Erreur Calendly").strip()
        message = str(self.payload.get("message") or "La requête Calendly a échoué.").strip()
        required = self.payload.get("required_scopes") or []
        if required:
            message = f"{message} Permissions requises : {', '.join(required)}."
        super().__init__(f"{title} : {message}")

    @property
    def insufficient_scope(self):
        return str(self.payload.get("title") or "").lower() == "insufficient scope"


class CalendlyTransportError(RuntimeError):
    def __init__(self, *, booking_uncertain=False):
        self.booking_uncertain = booking_uncertain
        super().__init__(
            "La réponse de Calendly n'a pas pu être confirmée. Vérifiez les rendez-vous "
            "dans Calendly avant toute nouvelle réservation."
            if booking_uncertain else
            "Calendly est momentanément injoignable. Réessayez dans quelques instants."
        )


def _calendly_token():
    return (
        os.getenv("CALENDLY_ACCESS_TOKEN")
        or os.getenv("CALENDLY_API_TOKEN")
        or os.getenv("CALENDLY_TOKEN")
        or ""
    ).strip()


def _calendly_signing_key():
    return (os.getenv("CALENDLY_WEBHOOK_SIGNING_KEY") or "").strip()


def _calendly_request(method, path, *, params=None, json_body=None, timeout=25):
    token = _calendly_token()
    if not token:
        raise RuntimeError("CALENDLY_ACCESS_TOKEN n'est pas configuré dans Render.")
    booking = method.upper() == "POST" and path == "/invitees"
    try:
        response = requests.request(
            method,
            f"{CALENDLY_API_BASE}{path}",
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
            params=params,
            json=json_body,
            timeout=timeout,
        )
    except requests.RequestException as exc:
        app.logger.warning("calendly_transport_error kind=%s booking=%s", type(exc).__name__, booking)
        raise CalendlyTransportError(booking_uncertain=booking) from exc
    if response.status_code >= 400:
        try:
            payload = response.json()
        except ValueError:
            payload = {"message": response.text[:500] or "Réponse Calendly invalide."}
        if not isinstance(payload, dict):
            payload = {"message": "Réponse Calendly invalide."}
        # Never log the token, invitee coordinates, answers or provider message.
        parameters = [
            str(detail.get("parameter"))
            for detail in (payload.get("details") or []) if isinstance(detail, dict)
            and re.fullmatch(r"(?:invitee|event_type|start_time|timezone|location|questions_and_answers)(?:\.[a-z_]+)*", str(detail.get("parameter") or ""))
        ]
        title = str(payload.get("title") or "").casefold()
        code = title if title in {"invalid argument", "unauthenticated", "permission denied", "insufficient scope", "not found", "resource exhausted", "already exists"} else "provider_error"
        app.logger.warning("calendly_api_error status=%s code=%s parameters=%s booking=%s",
                           response.status_code, code, ",".join(parameters), booking)
        if booking and response.status_code >= 500:
            raise CalendlyTransportError(booking_uncertain=True)
        raise CalendlyAPIError(response.status_code, payload)
    if response.status_code == 204 or not response.content:
        return {}
    try:
        return response.json()
    except ValueError as exc:
        if booking:
            raise CalendlyTransportError(booking_uncertain=True) from exc
        raise RuntimeError("Calendly a renvoyé une réponse illisible.") from exc


def _calendly_paginated_collection(path, params=None, max_pages=100, *, strict=False):
    params = dict(params or {})
    collection = []
    for _ in range(max_pages):
        page = _calendly_request("GET", path, params=params)
        if strict and (not isinstance(page, dict) or not isinstance(page.get("collection"), list)):
            raise RuntimeError("Calendly a renvoyé des disponibilités incomplètes.")
        collection.extend(page.get("collection") or [])
        token = (page.get("pagination") or {}).get("next_page_token")
        if not token:
            break
        params["page_token"] = token
    else:
        if strict:
            raise RuntimeError("La liste des disponibilités Calendly est incomplète.")
    return collection


def _calendly_resource_uuid(uri, resource):
    value = str(uri or "").strip()
    match = re.fullmatch(
        rf"https://api\.calendly\.com/{re.escape(resource)}/([A-Za-z0-9_-]+)",
        value,
    )
    return match.group(1) if match else ""


def _calendly_callback_url():
    explicit = (os.getenv("CALENDLY_WEBHOOK_URL") or "").strip()
    if explicit:
        return explicit
    base_url = (
        os.getenv("PUBLIC_BASE_URL")
        or os.getenv("RENDER_EXTERNAL_URL")
        or request.url_root
    ).rstrip("/")
    if request.headers.get("X-Forwarded-Proto", "").split(",")[0].strip() == "https":
        base_url = re.sub(r"^http://", "https://", base_url, count=1)
    return f"{base_url}/api/crm/calendly/webhook"


def _calendly_user_context():
    resource = (_calendly_request("GET", "/users/me").get("resource") or {})
    user_uri = resource.get("uri")
    organization_uri = resource.get("current_organization")
    if not user_uri or not organization_uri:
        raise RuntimeError("Calendly n'a pas renvoyé l'utilisateur ou l'organisation associée au jeton.")
    return {
        "user": user_uri,
        "organization": organization_uri,
        "account_name": resource.get("name") or "",
        "account_email": resource.get("email") or "",
    }


def _calendly_context_from_data(data):
    state = data.get("crm_calendly") or {}
    if state.get("user") and state.get("organization"):
        return {
            "user": state["user"],
            "organization": state["organization"],
            "scope": state.get("scope") or "organization",
        }
    context = _calendly_user_context()
    context["scope"] = "organization"
    return context


def _calendly_route_error(exc, *, action=""):
    if isinstance(exc, CalendlyTransportError):
        return jsonify({"error": str(exc), "stage": action,
                        "reason": "booking_unconfirmed" if exc.booking_uncertain else "calendly_unavailable"}), 504
    if isinstance(exc, RuntimeError) and not isinstance(exc, CalendlyAPIError):
        payload = {"error": str(exc)}
        if action:
            payload["stage"] = action
        return jsonify(payload), 503
    message = str(exc)
    if action and isinstance(exc, CalendlyAPIError):
        details = []
        for detail in exc.payload.get("details") or []:
            if not isinstance(detail, dict):
                continue
            parameter = str(detail.get("parameter") or "").strip()
            detail_message = str(detail.get("message") or detail.get("code") or "").strip()
            if parameter and detail_message:
                details.append(f"{parameter} : {detail_message}")
            elif detail_message:
                details.append(detail_message)
        if details:
            message = f"{message} Détail Calendly : {' ; '.join(details)}"
        guidance = ""
        if "invalid argument" in message.casefold():
            guidance = (
                " Vérifiez le type de rendez-vous, le créneau, le fuseau horaire, "
                "le numéro de téléphone et les réponses obligatoires."
            )
        message = f"Calendly a refusé {action} : {message}.{guidance}".replace("..", ".")
    payload = {"error": message, "reason": "calendly_rejected"}
    if action:
        payload["stage"] = action
    status = exc.status_code if isinstance(exc, CalendlyAPIError) else 502
    if status not in {400, 409, 422, 429}:
        status = 503 if status in {401, 403} else 502
    return jsonify(payload), status


def _crm_normalize_email(value):
    return str(value or "").strip().casefold()


def _crm_normalize_phone(value):
    digits = re.sub(r"\D", "", str(value or ""))
    if digits.startswith("0033"):
        digits = digits[2:]
    if len(digits) == 10 and digits.startswith("0") and digits[1] in "123456789":
        digits = f"33{digits[1:]}"
    return digits


def _crm_normalize_name(value):
    text = unicodedata.normalize("NFKD", str(value or "").strip().casefold())
    text = "".join(char for char in text if not unicodedata.combining(char))
    return re.sub(r"[^a-z0-9]+", "", text)


def _crm_is_empty(value):
    return value is None or (isinstance(value, str) and value.strip().casefold() in {"", "non renseigné", "non renseigne"})


def _crm_names_compatible(contact, payload):
    supplied = [payload.get("prenom"), payload.get("nom")]
    stored = [contact.get("prenom"), contact.get("nom")]
    compared = [(a, b) for a, b in zip(stored, supplied) if not _crm_is_empty(a) and not _crm_is_empty(b)]
    return bool(compared) and all(_crm_normalize_name(a) == _crm_normalize_name(b) for a, b in compared)


def _crm_course_root(contact):
    return contact.get("meta_course_root_id") or contact.get("id")


def _crm_course_key(formation):
    if _crm_normalize_name(formation) in {"ssiap", "ssiap1"}:
        return "ssiap1"
    if is_ssiap3(formation):
        return "ssiap3"
    course, _ = _meta_formation(formation)
    return course if course in {"A3P", "DESP", "APS"} else _crm_normalize_name(formation)


def _crm_same_meta_person(contact, payload):
    email = _crm_normalize_email(payload.get("mail") or payload.get("email"))
    phone = _crm_normalize_phone(payload.get("telephone"))
    same_email = bool(email) and email == _crm_normalize_email(contact.get("mail"))
    same_phone = bool(phone) and phone == _crm_normalize_phone(contact.get("telephone"))
    if not (same_email or same_phone):
        return False
    if any(not _crm_is_empty(contact.get(k)) and not _crm_is_empty(payload.get(k)) for k in ("prenom", "nom")):
        return _crm_names_compatible(contact, payload)
    return same_email and same_phone


def _crm_new_lead(payload, source, now):
    return {
        "id": str(uuid.uuid4()), "prenom": _crm_format_first_name(payload.get("prenom")),
        "nom": _crm_format_last_name(payload.get("nom")),
        "mail": str(payload.get("mail") or payload.get("email") or "").strip(),
        "telephone": str(payload.get("telephone") or "").strip(),
        "formation": str(payload.get("formation") or "").strip(), "statut": "Nouveaux",
        "origine": source, "created_at": now, "updated_at": now, "activities": [],
    }


_CRM_RECONCILIATION_LOCK = threading.RLock()


def _crm_serialized(view):
    """Keep JSON-file CRM read/modify/write transactions from overlapping."""
    @wraps(view)
    def serialized_view(*args, **kwargs):
        with _CRM_RECONCILIATION_LOCK:
            return view(*args, **kwargs)
    return serialized_view


def _find_or_create_crm_contact(data, payload, source, *, proposed_contact=None,
                                external_id=None, selected_contact_id=None,
                                force_create=False, ordered_coordinates=False,
                                record_activity=True,
                                create_on_ambiguity=False, separate_meta_course=False):
    """Point d'entrée unique, non destructif, pour toute nouvelle sollicitation CRM.

    Les coordonnées normalisées ne sont utilisées que pour chercher. Une valeur
    existante n'est jamais remplacée; seuls les champs explicitement autorisés et
    réellement vides peuvent être complétés.
    """
    requests = data.setdefault("crm_inbound_requests", [])
    if external_id:
        duplicate = next((row for row in requests if row.get("source") == source and
                          row.get("external_id") == str(external_id)), None)
        if duplicate:
            return _crm_contact(data, duplicate.get("contact_id")), duplicate, False

    email = _crm_normalize_email(payload.get("mail") or payload.get("email"))
    phone = _crm_normalize_phone(payload.get("telephone"))
    contacts = data.setdefault("crm_contacts", [])
    email_matches = [c for c in contacts if email and _crm_normalize_email(c.get("mail")) == email]
    phone_matches = [c for c in contacts if phone and _crm_normalize_phone(c.get("telephone")) == phone]
    selected = _crm_contact(data, selected_contact_id) if selected_contact_id else None
    ambiguous_reasons = []
    contact = selected
    related = None
    course = _crm_course_key(payload.get("formation"))
    if not selected and not force_create and course and (email_matches or phone_matches):
        hits = {c["id"]: c for c in email_matches + phone_matches}
        if source in {"demande_infos_formations", ABANDONED_DEMANDE_SOURCE, "assistant-secretariat"}:
            # A new level is a separate training project for an identified returning candidate.
            separate_meta_course = separate_meta_course or course == "ssiap3" or (
                course == "ssiap1" and any(is_ssiap3(c.get("formation")) for c in hits.values())
            )
        linked_hits = (len(hits) > 1 and len({_crm_course_root(c) for c in hits.values()}) == 1)
        if separate_meta_course or linked_hits:
            roots = {_crm_course_root(c) for c in hits.values() if _crm_same_meta_person(c, payload)}
            if len(roots) == 1:
                root = roots.pop()
                family = [c for c in contacts if _crm_course_root(c) == root]
                same_course = [c for c in family if _crm_course_key(c.get("formation")) == course]
                if len(same_course) == 1:
                    contact = same_course[0]
                elif separate_meta_course and not same_course and all(c.get("formation") for c in family):
                    related = _crm_contact(data, root) or family[0]
                    force_create = True
            elif separate_meta_course and not roots and all(
                _crm_course_key(c.get("formation")) not in {"", course} for c in hits.values()
            ):
                # Une coordonnée partagée ne suffit pas à lier deux personnes.
                force_create = True
    if not contact and not force_create:
        email_ids, phone_ids = {c.get("id") for c in email_matches}, {c.get("id") for c in phone_matches}
        if len(email_matches) > 1 or len(phone_matches) > 1:
            ambiguous_reasons.append("coordonnée associée à plusieurs fiches")
        elif email_matches and phone_matches and email_ids != phone_ids and not ordered_coordinates:
            ambiguous_reasons.append("e-mail et téléphone associés à des fiches différentes")
        elif email_matches and phone_matches and email_ids == phone_ids:
            contact = email_matches[0]
        elif ordered_coordinates and len(email_matches) == 1:
            contact = email_matches[0]
        elif ordered_coordinates and len(phone_matches) == 1:
            contact = phone_matches[0]
        else:
            candidate = (email_matches or phone_matches)
            if len(candidate) == 1:
                if ordered_coordinates or _crm_names_compatible(candidate[0], payload):
                    contact = candidate[0]
                else:
                    ambiguous_reasons.append("coordonnée concordante mais identité incompatible")
            elif any(_crm_names_compatible(c, payload) for c in contacts):
                ambiguous_reasons.append("nom et prénom seuls concordants")

    now = _crm_now()
    inbound = {
        "id": str(uuid.uuid4()), "contact_id": None, "created_at": now,
        "source": source, "external_id": str(external_id) if external_id else "",
        "formation": str(payload.get("formation") or "").strip(),
        "commentaire": str(payload.get("commentaire") or payload.get("notes") or "").strip(),
        "coordinates": {"nom": payload.get("nom", ""), "prenom": payload.get("prenom", ""),
                        "mail": payload.get("mail") or payload.get("email", ""),
                        "telephone": payload.get("telephone", "")},
        "raw_payload": copy.deepcopy(dict(payload)), "differences": [],
        "status": "pending_review" if ambiguous_reasons and not force_create else "matched",
        "review_reasons": ambiguous_reasons, "resolved_at": None, "resolved_by": None,
    }
    created = False
    if not contact and (not ambiguous_reasons or create_on_ambiguity):
        contact = proposed_contact or _crm_new_lead(payload, source, now)
        if related:
            contact["meta_course_root_id"] = _crm_course_root(related)
            if related.get("commercial"):
                contact["commercial"] = related["commercial"]
        contacts.insert(0, contact); created = True; inbound["status"] = "created"
    if contact:
        inbound["contact_id"] = contact.get("id")
        proposed = proposed_contact if isinstance(proposed_contact, dict) else {}
        incoming_origin = (
            proposed.get("origine") or payload.get("origine")
            or CRM_ORIGIN_SOURCE_LABELS.get(source) or source
        )
        known_origin_keys = {
            _crm_origin_key(_crm_canonical_origin(item.get("origin")))
            for item in contact.get("source_history", [])
            if isinstance(item, dict)
        }
        known_origin_keys.add(
            _crm_origin_key(_crm_canonical_origin(contact.get("origine")))
        )
        meta_context = proposed.get("meta_source") or {}
        origin_context = {
            "campaign": meta_context.get("campaign_name", ""),
            "ad": meta_context.get("ad_name", ""),
            "form": meta_context.get("form_name", ""),
        }
        origin_added = _crm_record_origin(
            contact,
            incoming_origin,
            source=source,
            external_id=external_id,
            context=origin_context,
            date=now,
        )
        incoming_key = _crm_origin_key(_crm_canonical_origin(incoming_origin))
        if origin_added and not created and incoming_key not in known_origin_keys:
            _crm_activity(
                contact,
                "origine",
                f"Origine secondaire : {_crm_canonical_origin(incoming_origin)}",
                f"Origine principale conservée : {contact.get('origine') or 'Non renseignée'}",
            )
        normalizers = {"mail": _crm_normalize_email, "telephone": _crm_normalize_phone,
                       "nom": _crm_normalize_name, "prenom": _crm_normalize_name}
        values = {"mail": payload.get("mail") or payload.get("email"), "telephone": payload.get("telephone"),
                  "nom": payload.get("nom"), "prenom": payload.get("prenom"),
                  "formation": payload.get("formation"), "lieu": payload.get("lieu") or payload.get("centre")}
        completed = []
        if not created:
            for field, incoming in values.items():
                if _crm_is_empty(incoming): continue
                if _crm_is_empty(contact.get(field)):
                    contact[field] = incoming; completed.append(field)
                else:
                    normalize = normalizers.get(field, lambda value: str(value or "").strip().casefold())
                    if normalize(contact.get(field)) != normalize(incoming): inbound["differences"].append(field)
            contact["updated_at"] = now
            detail = f"Source : {source}."
            if completed: detail += " Champs complétés : " + ", ".join(completed) + "."
            if inbound["differences"]: detail += " Informations différentes à vérifier : " + ", ".join(inbound["differences"]) + "."
            if record_activity:
                _crm_activity(contact, "inbound_request", "Nouvelle demande reçue", detail)
        if created or {"mail", "telephone", "nom", "prenom"}.intersection(completed):
            _crm_calendly_relink_appointments(data, contact)
    requests.insert(0, inbound)
    return contact, inbound, created


def find_or_create_crm_contact(data, payload, source, **options):
    """Sérialise le rapprochement dans un processus applicatif."""
    with _CRM_RECONCILIATION_LOCK:
        return _find_or_create_crm_contact(data, payload, source, **options)


_META_LEAD_FIELDS = (
    "id", "lead_id", "leadgen_id", "created_time", "page_id", "form_id",
    "form_name", "ad_id", "ad_name", "adset_id", "adset_name", "campaign_id",
    "campaign_name", "platform", "full_name", "first_name", "last_name", "email",
    "phone_number", "city", "zip_code", "postal_code", "formation", "centre",
    "lieu", "dates", "dates_formation",
)

_META_DEFAULT_FORMATION = "A3P"
_META_DEFAULT_LOCATION = "Côte d’Azur"
_META_DESP_EXPLICIT_FT_FORM_ID = "2316311965770128"

# Formulaires vérifiés dans Meta. Les anciens formulaires conservent leur
# affectation A3P historique, même si leurs libellés sont incomplets.
_META_FORM_PROFILES = {
    "2007914916834027": ("DESP", ""),
    "2748123228939966": ("APS", _META_DEFAULT_LOCATION),
    "1124725393644713": ("DESP", ""),
    "1665286434987197": ("APS", _META_DEFAULT_LOCATION),
    "2051871915516458": ("DESP", ""),
    "1313564204218877": ("APS", _META_DEFAULT_LOCATION),
    "3605918179579680": ("DESP", ""),
    "1124945893774109": ("APS", _META_DEFAULT_LOCATION),
    _META_DESP_EXPLICIT_FT_FORM_ID: ("DESP", ""),
}

_META_ANSWER_CONTAINERS = {
    "fielddata", "fields", "answers", "questionsandanswers", "questionanswers",
}
_META_PAYLOAD_WRAPPERS = {"data", "lead", "payload", "body"}

_META_DIRECT_CRM_QUESTION_ALIASES = {
    "formation": "formation",
    "formationsouhaitee": "formation",
    "formationdesiree": "formation",
    "formationchoisie": "formation",
    "typedeformation": "formation",
    "centre": "lieu",
    "formationcentre": "lieu",
    "centreformation": "lieu",
    "lieu": "lieu",
    "lieudeformation": "lieu",
    "lieuformation": "lieu",
    "villedeformation": "lieu",
    "dates": "dates_formation",
    "date": "dates_formation",
    "session": "dates_formation",
    "datesformation": "dates_formation",
    "datesdeformation": "dates_formation",
    "datessouhaitees": "dates_formation",
    "sessionformation": "dates_formation",
    "cpf": "cpf",
    "comptecpf": "cpf",
    "cpfconsulte": "cpf",
    "montantcpf": "cpf_montant",
    "cpfmontant": "cpf_montant",
    "montantcpfdisponible": "cpf_montant",
    "paliercpf": "cpf_palier",
    "cpfpalier": "cpf_palier",
    "tranchecpf": "cpf_palier",
    "cpftranche": "cpf_palier",
    "cartepro": "carte_pro",
    "carteprofessionnelle": "carte_pro",
    "cnapsok": "carte_pro",
    "titredesejour": "titre_sejour",
    "gardevue": "garde_vue",
    "antecedents": "antecedents",
    "antecedentsjudiciaires": "antecedents",
    "comptecnaps": "compte_cnaps",
    "parcoursdesp": "desp_type",
    "typedesp": "desp_type",
    "identitenumerique": "identite_creation",
    "identitenumeriquelaposte": "identite_creation",
    "identitecreation": "identite_creation",
    "identiteok": "identite_ok",
    "francetravail": "financement_ft",
    "financementfrancetravail": "financement_ft",
    "financementft": "financement_ft",
    "statutdemandefinancementft": "statut_demande_financement_ft",
    "statutdemandefrancetravail": "statut_demande_financement_ft",
    "montantaccordeft": "montant_accorde_ft",
    "montantaccordefrancetravail": "montant_accorde_ft",
    "financementpersopossible": "financement_perso_possible",
    "financementpersonnelpossible": "financement_perso_possible",
    "ftrefusok": "refus_ft_perso",
    "refusftperso": "refus_ft_perso",
    "financementperso": "reste_a_charge_perso",
    "resteachargeperso": "reste_a_charge_perso",
    "inscritft": "inscrit_ft",
    "inscritfrancetravail": "inscrit_ft",
    "commentaire": "commentaires",
    "commentaires": "commentaires",
    "notes": "commentaires",
}

_META_CRM_COMPLETION_FIELDS = (
    "prenom", "nom", "mail", "telephone",
    "formation", "lieu", "dates_formation", "cpf", "cpf_montant", "cpf_palier",
    "carte_pro",
    "titre_sejour", "garde_vue", "antecedents", "compte_cnaps", "desp_type",
    "identite_creation", "identite_ok", "financement_ft",
    "statut_demande_financement_ft", "montant_accorde_ft",
    "financement_perso_possible", "refus_ft_perso", "reste_a_charge_perso",
    "inscrit_ft", "commentaires",
)


def _meta_key(value):
    text = unicodedata.normalize("NFKD", str(value or "").strip().casefold())
    return "".join(char for char in text if char.isalnum() and not unicodedata.combining(char))


def _meta_scalar(value):
    if isinstance(value, list):
        return ", ".join(
            scalar for item in value if (scalar := _meta_scalar(item))
        ).strip()
    if isinstance(value, dict):
        for key in ("values", "value", "answer", "answers", "response"):
            if key in value:
                return _meta_scalar(value.get(key))
        return ""
    if isinstance(value, tuple):
        return ""
    return "" if value is None else str(value).strip()


def _meta_test_answer(value):
    # Le générateur de prospects de test de Meta peut répéter la question
    # dans sa réponse (tarif, villes et mots-clés de financement compris).
    return _meta_words(value).startswith("test lead dummy data for ")


def _meta_words(value):
    text = unicodedata.normalize("NFKD", str(value or "").strip().casefold())
    text = "".join(char for char in text if not unicodedata.combining(char))
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def _meta_is_cpf_tier(value):
    """Distingue une tranche CPF d'un montant exact exploitable par le score."""
    text = unicodedata.normalize("NFKD", str(value or "").strip().casefold())
    text = "".join(char for char in text if not unicodedata.combining(char))
    if any(term in text for term in (
        "plus de", "moins de", "entre ", "jusqu", "au moins", "et plus",
    )):
        return True
    return bool(re.search(
        r"\d[\d\s\u00a0]*(?:-|–|—|\s+a\s+|\s+au\s+)\d",
        text,
    ))


def _crm_is_meta_contact(contact):
    """Identifie une piste META même si son origine a été effacée par l'ancien formulaire."""
    return any(
        str(contact.get(field) or "").strip().casefold() in {"meta", "meta_zapier"}
        for field in ("origine", "source")
    )


def _meta_fixed_location(contact):
    source = contact.get("meta_source")
    form_id = str(source.get("form_id") or "").strip() if isinstance(source, dict) else ""
    profile = _META_FORM_PROFILES.get(form_id)
    return profile[1] if profile else _META_DEFAULT_LOCATION


def _crm_enforce_meta_defaults(contact):
    """Conserve la provenance META sans écraser le lieu d'un formulaire DESP."""
    if not _crm_is_meta_contact(contact):
        return False
    expected = {"origine": "META"}
    if fixed_location := _meta_fixed_location(contact):
        expected["lieu"] = fixed_location
    changed = False
    for field, value in expected.items():
        if contact.get(field) != value:
            contact[field] = value
            changed = True
    if changed:
        contact["updated_at"] = _crm_now()
    return changed


def _meta_complete_name(fields):
    full_name = fields.get("full_name", "")
    words = full_name.split()
    first = fields.get("first_name", "")
    last = fields.get("last_name", "")
    if not words or (first and last):
        return
    if not first and not last:
        parts = full_name.split(None, 1)
        fields["first_name"] = parts[0]
        fields["last_name"] = parts[1] if len(parts) > 1 else ""
        return

    known_words = [_meta_key(word) for word in (first or last).split()]
    full_words = [_meta_key(word) for word in words]
    count = len(known_words)
    if len(words) <= count or not all(known_words) or not all(full_words):
        return
    if first and full_words[:count] == known_words:
        fields["last_name"] = " ".join(words[count:])
    elif last and full_words[-count:] == known_words:
        fields["first_name"] = " ".join(words[:-count])


def _parse_meta_lead_payload(payload):
    """Tolère les libellés Zapier/Meta usuels sans éliminer les questions inconnues."""
    aliases = {_meta_key(field): field for field in _META_LEAD_FIELDS}
    aliases.update({
        "leadgenid": "leadgen_id", "leadid": "lead_id", "fullname": "full_name",
        "firstname": "first_name", "lastname": "last_name", "mail": "email",
        "emailaddress": "email", "phone": "phone_number", "telephone": "phone_number",
        "mobile": "phone_number", "zipcode": "zip_code", "postalcode": "postal_code",
        "nomcomplet": "full_name", "prenom": "first_name", "givenname": "first_name",
        "nom": "last_name", "nomdefamille": "last_name",
        "familyname": "last_name", "surname": "last_name",
        "numerodetelephone": "phone_number", "numerotelephone": "phone_number",
    })
    fields, custom = {}, {}
    identity_fields = {"first_name", "last_name", "full_name"}
    raw_identity = {}

    def consume(name, value):
        key = _meta_key(name)
        canonical = aliases.get(key)
        is_raw = str(name).casefold().startswith("raw_")
        if not canonical and is_raw:
            canonical = aliases.get(_meta_key(str(name)[4:]))
        scalar = _meta_scalar(value)
        if canonical:
            if scalar and not _meta_test_answer(scalar):
                target = raw_identity if is_raw and canonical in identity_fields else fields
                target.setdefault(canonical, scalar)
        elif _meta_key(name) not in _META_ANSWER_CONTAINERS | _META_PAYLOAD_WRAPPERS:
            custom[str(name)] = copy.deepcopy(value)
        return canonical

    def consume_answers(value):
        if isinstance(value, list):
            for item in value:
                consume_answers(item)
            return
        if not isinstance(value, dict):
            return
        question = (
            value.get("name") or value.get("question") or value.get("label")
            or value.get("key") or value.get("title")
        )
        if question:
            answer = value.get(
                "values",
                value.get("value", value.get("answer", value.get("response"))),
            )
            canonical = consume(question, answer)
            if canonical not in identity_fields and not aliases.get(_meta_key(question)):
                custom[str(question)] = copy.deepcopy(answer)
            return
        for name, answer in value.items():
            consume(name, answer)

    def consume_mapping(mapping):
        if not isinstance(mapping, dict):
            return
        # Les champs lisibles priment sur leurs copies brutes, quel que soit
        # l'ordre des clés du JSON transmis par Zapier.
        for name, value in sorted(
            mapping.items(), key=lambda item: str(item[0]).casefold().startswith("raw_"),
        ):
            key = _meta_key(name)
            if key in _META_ANSWER_CONTAINERS:
                consume_answers(value)
            elif key in _META_PAYLOAD_WRAPPERS:
                if isinstance(value, dict):
                    consume_mapping(value)
                elif isinstance(value, list):
                    for item in value:
                        consume_mapping(item)
            else:
                consume(name, value)

    consume_mapping(payload)
    # Une copie brute peut précéder le champ lisible dans une autre réponse.
    for field, value in raw_identity.items():
        fields.setdefault(field, value)
    _meta_complete_name(fields)
    return fields, custom


def _meta_yes_no(value):
    normalized = _meta_words(value)
    if not normalized:
        return ""
    negative = (
        normalized in {"non", "no", "false", "0", "aucun", "aucune", "pas encore"}
        or normalized.startswith(("non ", "pas "))
        or any(phrase in normalized for phrase in (
            "je n ai pas", "je ne suis pas", "non inscrit", "non cree", "pas cree",
            "sans compte", "aucune demande",
        ))
    )
    if negative:
        return "NON"
    positive = (
        normalized in {"oui", "yes", "true", "1"}
        or normalized.startswith(("oui ", "yes "))
        or any(phrase in normalized for phrase in (
            "deja cree", "deja inscrit", "je suis inscrit", "j ai un", "je dispose",
        ))
    )
    return "OUI" if positive else ""


def _meta_personal_capacity(value):
    explicit = _meta_yes_no(value)
    if explicit:
        return explicit
    answer = _meta_words(value)
    if answer.startswith(("je peux financer personnellement", "je peux regler", "je pourrais regler",
                          "je peux payer", "je pourrais payer", "poursuivre mon projet et regler la part restante")):
        return "OUI"
    if answer.startswith(("je ne peux pas", "je ne pourrai pas", "je ne pourrais pas")):
        return "NON"
    return ""


def _meta_formation(value):
    normalized = _meta_words(value)
    if not normalized:
        return "", ""
    formation, desp_type = "", ""
    if (re.search(r"\ba3p\b", normalized) or re.search(r"\bapr\b", normalized)
            or "protection physique" in normalized or "protection rapprochee" in normalized
            or "garde du corps" in normalized):
        formation = "A3P"
    elif ("desp" in normalized
          or ("dirigeant" in normalized and "securite" in normalized)):
        formation = "DESP"
        if "vae" in normalized or "validation des acquis" in normalized:
            desp_type = "VAE"
        elif "initial" in normalized:
            desp_type = "INITIAL"
    elif is_ssiap3(normalized):
        formation = "SSIAP 3"
    elif "ssiap" in normalized or "securite incendie" in normalized:
        formation = "SSIAP 1"
    elif "vtc" in normalized or "chauffeur" in normalized:
        formation = "Chauffeur VTC"
    elif (re.search(r"\baps\b", normalized) or "agent de prevention" in normalized
          or "agent de securite privee" in normalized):
        formation = "APS"
    return formation, desp_type


def _meta_place(value):
    normalized = _meta_words(value)
    if not normalized:
        return ""
    if "paris" in normalized or "ile de france" in normalized:
        return "Paris"
    if any(term in normalized for term in (
        "cote d azur", "puget", "frejus", "saint raphael", "var", "paca",
    )):
        return "Côte d’Azur"
    if any(term in normalized for term in ("auvergne", "aurillac", "cantal")):
        return "Auvergne"
    return ""


def _meta_training_places(value):
    # A shared form or an older CRM record may name both cities in one answer.
    parts = re.split(r"\bou\b|\bet\b|[,/]", str(value or "").casefold())
    return {_meta_place(part) for part in parts} - {""}


def _meta_funding_status(value):
    normalized = _meta_words(value)
    if not normalized:
        return ""
    if "refus" in normalized or "rejete" in normalized:
        return "refusee"
    if "annul" in normalized or "abandon" in normalized:
        return "annulee"
    if any(term in normalized for term in ("accepte", "accorde", "valide")):
        return "acceptee"
    if any(term in normalized for term in ("instruction", "en cours", "en attente")):
        return "en_cours_instruction"
    if any(term in normalized for term in ("transmis", "envoye", "depose")):
        return "transmise"
    if any(term in normalized for term in ("a preparer", "pas encore depose")):
        return "a_preparer"
    if any(term in normalized for term in ("aucune demande", "pas de demande")):
        return "aucune_demande"
    return ""


def _meta_question_excluded_from_scoring(question):
    """Garde Q1 à Q4 visibles sans les projeter dans les faits métier du CRM."""
    normalized = _meta_words(question)
    if re.match(r"^q\s*[1-4]\b", normalized):
        return True
    excluded_signatures = (
        ("formation officielle", "agent de protection physique"),
        ("cours", "examen", "francais"),
        ("9 semaines", "presentiel", "puget"),
        ("pris connaissance", "tarif", "4 200"),
    )
    return any(
        all(term in normalized for term in signature)
        for signature in excluded_signatures
    )


def _meta_crm_question_field(question):
    key = _meta_key(question)
    direct = _META_DIRECT_CRM_QUESTION_ALIASES.get(key)
    if direct:
        return direct
    if "cpf" in key and ("montant" in key or "somme" in key or ("solde" in key and "consulte" not in key)):
        return "cpf_montant"
    if "identitenumerique" in key or "franceconnect" in key:
        return "identite_ok" if any(term in key for term in ("fonction", "active", "valide")) else "identite_creation"
    if "inscrit" in key and ("francetravail" in key or "poleemploi" in key):
        return "inscrit_ft"
    if "demandeuremploi" in key:
        return "inscrit_ft"
    if "statut" in key and ("francetravail" in key or "financementft" in key):
        return "statut_demande_financement_ft"
    if "montant" in key and ("accord" in key or "accepte" in key) and "francetravail" in key:
        return "montant_accorde_ft"
    if any(term in key for term in ("payerpersonnellement", "reglerpersonnellement", "financerpersonnellement", "financementpersonnel")):
        return "financement_perso_possible"
    if "refus" in key and ("francetravail" in key or "ft" in key) and "financ" in key:
        return "refus_ft_perso"
    if "resteacharge" in key or ("financementpersonnel" in key and "refus" not in key):
        return "reste_a_charge_perso"
    if "financement" in key and ("francetravail" in key or key.endswith("ft")):
        return "financement_ft"
    if "cpf" in key and any(term in key for term in ("compte", "consulte", "dispose", "avezvous")):
        return "cpf"
    if "carteprofessionnelle" in key or "cartepro" in key:
        return "carte_pro"
    if "comptecnaps" in key:
        return "compte_cnaps"
    if "titredesejour" in key:
        return "titre_sejour"
    if "gardevue" in key or "empreinte" in key:
        return "garde_vue"
    if "antecedent" in key or "casierjudiciaire" in key:
        return "antecedents"
    if "parcours" in key and "desp" in key:
        return "desp_type"
    if ("date" in key or "session" in key) and "naissance" not in key:
        return "dates_formation"
    if any(term in key for term in ("lieu", "centre", "villeformation")) and "domicile" not in key:
        return "lieu"
    if "formation" in key and not any(term in key for term in ("date", "lieu", "centre")):
        return "formation"
    if any(term in key for term in ("commentaire", "precision", "projetformation", "besoinparticulier")):
        return "commentaires"
    return ""


def _meta_answer_rows(fields, custom_answers):
    rows, seen = [], set()

    def add(question, value):
        answer = _meta_scalar(value)
        if not answer:
            return
        # Le nouveau formulaire APS réutilise l'ancienne clé technique de
        # l'aide à l'identité numérique pour la consultation du compte CPF.
        # Le payload original reste conservé dans la soumission.
        if str(fields.get("form_id") or "") in {"1665286434987197", "1124945893774109"}:
            question_key = str(question)
            if question_key.casefold().startswith("raw_"):
                question_key = question_key[4:]
            if _meta_key(question_key) == _meta_key(
                "Pour le CPF, souhaitez-vous de l’aide pour créer votre identité numérique ?"
            ):
                question = "Avez-vous déjà consulté votre Compte Personnel de Formation (CPF) ?"
        marker = (_meta_key(question), answer.casefold())
        if marker in seen:
            return
        seen.add(marker)
        rows.append({"question": str(question).strip(), "answer": answer})

    known_form = str(fields.get("form_id") or "").strip() in _META_FORM_PROFILES
    readable_questions = {
        _meta_key(question) for question, value in custom_answers.items()
        if not str(question).casefold().startswith("raw_") and _meta_scalar(value)
    } if known_form else set()
    for question, value in custom_answers.items():
        if known_form and str(question).casefold().startswith("raw_"):
            question = str(question)[4:]
            if _meta_key(question) in readable_questions:
                continue
            if isinstance(value, str):
                value = value.replace("_", " ")
        if known_form:
            question = str(question).replace("_", " ")
        add(question, value)
    for field, label in (
        ("formation", "Formation souhaitée"), ("centre", "Centre souhaité"),
        ("lieu", "Lieu souhaité"), ("dates", "Dates souhaitées"),
        ("dates_formation", "Dates souhaitées"), ("city", "Ville"),
        ("zip_code", "Code postal"), ("postal_code", "Code postal"),
    ):
        if fields.get(field):
            add(label, fields[field])
    return rows


def _meta_crm_payload(fields, custom_answers):
    """Traduit les réponses visibles du formulaire META vers les champs du CRM."""
    crm = {
        "prenom": fields.get("first_name", ""), "nom": fields.get("last_name", ""),
        "mail": fields.get("email", ""), "telephone": fields.get("phone_number", ""),
    }
    answer_rows = _meta_answer_rows(fields, custom_answers)
    form_id = str(fields.get("form_id") or "").strip()
    form_profile = _META_FORM_PROFILES.get(form_id)
    form_questions = {}
    # Le dernier formulaire conserve aussi les intentions non binaires pour
    # les champs de la fiche. Une clé vide signifie « aucune réponse reçue ».
    field_answers = dict.fromkeys(("financement_ft", "financement_perso_possible"), "")
    if form_profile and form_profile[0] == "DESP":
        field_answers.update(lieu="", desp_type="")
    if form_profile and form_profile[0] == "DESP":
        form_questions = {
            "Quel parcours souhaitez-vous étudier ?": "desp_type",
            "Où pourriez-vous suivre les deux semaines en présentiel ?": "lieu",
            "Où souhaiteriez-vous suivre votre formation ?": "lieu",
            "Comment envisagez-vous de financer votre parcours ?": "funding_plan",
            "Souhaitez-vous demander un financement à France Travail pour cette formation ?": "financement_ft",
            "Si la prise en charge est partielle ou refusée, que souhaitez-vous faire ?": "personal_funding",
        }
    elif form_profile and form_profile[0] == "APS":
        form_questions = {
            "Pour le CPF, souhaitez-vous de l’aide pour créer votre identité numérique ?": "identity_help",
            "Si France Travail refuse votre demande, pourriez-vous régler la part restant à votre charge ?": "refus_ft_perso",
            "Si votre financement ne couvre pas toute la formation, pourriez-vous régler la différence ?": "reste_a_charge_perso",
        }
    if form_profile:
        form_questions.update({
            "Quelle solution de financement envisagez-vous en priorité ?": "funding_plan",
            "Si votre financement ne couvre pas toute la formation, pourriez-vous régler personnellement la différence ?": "reste_a_charge_perso",
            ("Si votre financement ne couvre pas toute la formation, par exemple si votre CPF est insuffisant "
             "ou si France Travail refuse votre demande, pourriez-vous régler personnellement la différence ?"): "reste_a_charge_perso",
        })
    form_questions = {_meta_key(question): field for question, field in form_questions.items()}

    def set_yes_no(field, value):
        normalized = _meta_yes_no(value)
        if normalized and not crm.get(field):
            crm[field] = normalized

    def apply(field, value):
        if field == "formation":
            formation, desp_type = _meta_formation(value)
            if formation and not crm.get("formation"):
                crm["formation"] = formation
            if desp_type and not crm.get("desp_type"):
                crm["desp_type"] = desp_type
        elif field == "lieu":
            if (place := _meta_place(value)) and not crm.get("lieu"):
                crm["lieu"] = place
        elif field == "dates_formation":
            normalized = _meta_words(value)
            if normalized and not any(term in normalized for term in ("a definir", "ne sais pas", "pas encore")):
                raw = _meta_scalar(value)
                if " — " in raw and _meta_place(raw.split(" — ", 1)[0]):
                    raw = raw.split(" — ", 1)[1].strip()
                crm.setdefault("dates_formation", raw)
        elif field in {"cpf_montant", "montant_accorde_ft"}:
            try:
                amount_text = re.sub(r"[^0-9,\.\s]", "", _meta_scalar(value)).strip()
                amount = normalize_cpf_amount(amount_text)
            except ValueError:
                amount = ""
            if amount and not crm.get(field):
                crm[field] = amount
        elif field == "cpf_palier":
            tier = _meta_scalar(value)
            if tier and not crm.get("cpf_palier"):
                crm["cpf_palier"] = tier
        elif field == "desp_type":
            normalized = _meta_words(value)
            vae = "vae" in normalized or "validation des acquis" in normalized
            initial = "initial" in normalized
            if any(term in normalized for term in ("hesit", "ne sais pas", "etre conseille")):
                return
            if vae and not initial:
                crm.setdefault("desp_type", "VAE")
            elif initial and not vae:
                crm.setdefault("desp_type", "INITIAL")
        elif field == "statut_demande_financement_ft":
            if (status := _meta_funding_status(value)) and not crm.get(field):
                crm[field] = status
        elif field == "commentaires":
            text = _meta_scalar(value)
            if text and not crm.get(field):
                crm[field] = text
        elif field in {
            "cpf", "carte_pro", "titre_sejour", "garde_vue", "antecedents",
            "compte_cnaps", "identite_creation", "identite_ok", "financement_ft",
            "financement_perso_possible",
            "refus_ft_perso", "reste_a_charge_perso", "inscrit_ft",
        }:
            set_yes_no(field, value)

    for direct_field in ("formation", "centre", "lieu", "dates", "dates_formation"):
        if fields.get(direct_field):
            apply({"centre": "lieu", "dates": "dates_formation"}.get(direct_field, direct_field), fields[direct_field])
    display_fields = {
        "funding_plan": "financement_ft",
        "personal_funding": "financement_perso_possible",
        "reste_a_charge_perso": "financement_perso_possible",
        "refus_ft_perso": "financement_perso_possible",
    }
    # Les questions dédiées du nouveau formulaire priment sur les déductions
    # tirées du mode de financement principal, quel que soit l'ordre du JSON.
    explicit_funding = {}
    for row in answer_rows:
        question_name = row["question"]
        if _meta_test_answer(row["answer"]):
            continue
        if question_name.casefold().startswith("raw_"):
            question_name = question_name[4:]
        specific_field = form_questions.get(_meta_key(question_name))
        if not specific_field and _meta_question_excluded_from_scoring(question_name):
            continue
        mapped_field = specific_field or _meta_crm_question_field(question_name)
        text_field = display_fields.get(mapped_field, mapped_field)
        if (form_profile and text_field in {"financement_ft", "financement_perso_possible"}
                and mapped_field != "funding_plan"):
            priority = 2 if mapped_field == text_field else 1
            if text_field not in explicit_funding or priority > explicit_funding[text_field][0]:
                explicit_funding[text_field] = (priority, row["answer"].replace("_", " ").strip())
        if text_field in field_answers and not field_answers[text_field]:
            field_answers[text_field] = row["answer"].replace("_", " ").strip()
        if specific_field:
            answer = _meta_words(row["answer"])
            uncertain = any(term in answer for term in (
                "ne sais pas", "hesit", "a etudier", "etre conseille", "a verifier",
            ))
            negative = _meta_yes_no(row["answer"]) == "NON" or any(
                term in answer for term in ("ne pas", "ne peux pas", "ne pourrai pas", "pas de financement")
            )
            if specific_field == "funding_plan":
                if (form_profile[0] == "DESP"
                        and answer in {"je prevois un financement personnel", "financement personnel"}):
                    crm["financement_perso_integral_prevu"] = True
                if not uncertain and not negative:
                    if any(
                        term in answer for term in ("france travail", "pole emploi")
                    ) and "sans france travail" not in answer:
                        crm.setdefault("financement_ft", "OUI")
                    if any(term in answer for term in (
                        "financement personnel", "paiement personnel", "payer personnellement",
                        "regler personnellement", "financer personnellement", "mes fonds personnels",
                    )):
                        crm.setdefault("financement_perso_possible", "OUI")
            elif specific_field in {"refus_ft_perso", "reste_a_charge_perso"}:
                if not uncertain:
                    set_yes_no(specific_field, row["answer"])
            elif specific_field == "lieu":
                # Une réponse « Paris ou Puget » ne choisit pas un centre.
                places = _meta_training_places(answer)
                if not uncertain and len(places) == 1:
                    apply("lieu", next(iter(places)))
            elif specific_field not in {"identity_help", "personal_funding"}:
                apply(specific_field, row["answer"])
            # Un projet CPF ne prouve pas que le compte a été consulté ; une
            # demande d'aide ne prouve pas que l'identité numérique est créée.
            continue
        if mapped_field == "cpf_montant" and _meta_is_cpf_tier(row["answer"]):
            mapped_field = "cpf_palier"
        apply(mapped_field, row["answer"])
        question, answer = _meta_words(row["question"]), _meta_words(row["answer"])
        if not form_profile and ("financ" in question or "prise en charge" in question):
            if "cpf" in answer:
                crm.setdefault("cpf", "OUI")
            if "france travail" in answer or "pole emploi" in answer:
                crm.setdefault("financement_ft", "OUI")

    if form_profile:
        # Cette version demande l'intention FT séparément, même si le CPF ou
        # France Travail a déjà été choisi comme financement principal.
        if form_id == _META_DESP_EXPLICIT_FT_FORM_ID and "financement_ft" not in explicit_funding:
            field_answers["financement_ft"] = ""
            crm.pop("financement_ft", None)
        for field, (_, answer) in explicit_funding.items():
            field_answers[field] = answer
            if field == "financement_perso_possible":
                normalized = _meta_personal_capacity(answer)
            elif form_id == _META_DESP_EXPLICIT_FT_FORM_ID:
                # « Oui, je n'ai pas assez de CPF » est bien un oui à la demande.
                first_word = _meta_words(answer).partition(" ")[0]
                normalized = {"oui": "OUI", "non": "NON", "yes": "OUI", "no": "NON",
                              "true": "OUI", "false": "NON", "1": "OUI", "0": "NON"}.get(first_word, "")
            else:
                normalized = _meta_yes_no(answer)
            if normalized:
                crm[field] = normalized
            else:
                crm.pop(field, None)
            if field == "financement_perso_possible" and crm.get(field) != "OUI":
                crm.pop("financement_perso_integral_prevu", None)
        crm["formation"] = form_profile[0]
        if form_profile[1]:
            crm["lieu"] = form_profile[1]

    if not crm.get("formation"):
        for key in ("form_name", "campaign_name", "adset_name", "ad_name"):
            formation, desp_type = _meta_formation(fields.get(key))
            if formation:
                crm["formation"] = formation
                if desp_type:
                    crm["desp_type"] = desp_type
                break
    # Préserve le routage historique des formulaires A3P. Les nouveaux
    # formulaires DESP et APS sont reconnus par leur identifiant stable.
    if not form_profile:
        crm["formation"] = _META_DEFAULT_FORMATION
        crm["lieu"] = _META_DEFAULT_LOCATION
    for field in field_answers:
        if not field_answers[field] and crm.get(field):
            field_answers[field] = crm[field]
    crm["meta_field_answers"] = field_answers
    return crm, answer_rows


def _meta_resolve_session(data, crm_payload):
    """Aligne une réponse libre META sur le libellé de session réellement sélectionnable."""
    raw = str(crm_payload.get("dates_formation") or "").strip()
    formation = str(crm_payload.get("formation") or "").strip()
    if not raw or not formation:
        return crm_payload
    formation_code = {
        "APS": "APS", "A3P": "A3P", "SSIAP 1": "SSIAP", "SSIAP 3": "SSIAP3", "Chauffeur VTC": "VTC",
        "DESP": "DESP_VAE" if crm_payload.get("desp_type") == "VAE" else "DESP_INIT",
    }.get(formation)
    if not formation_code:
        return crm_payload
    requested_centre = (
        _normalize_centre_code(crm_payload.get("lieu")) if crm_payload.get("lieu") else ""
    )
    centres = [requested_centre] if requested_centre else list(get_formation_sessions(data))
    raw_key = _meta_words(raw)
    matches = []
    for centre_code in centres:
        for row in get_formation_sessions(data).get(centre_code, {}).get(formation_code, []):
            label = str(row.get("label") or "").strip() if isinstance(row, dict) else ""
            label_key = _meta_words(label)
            if not label_key:
                continue
            if (raw_key == label_key or (len(raw_key) >= 12 and raw_key in label_key)
                    or (len(label_key) >= 12 and label_key in raw_key)):
                matches.append((centre_code, label))
                continue
            raw_range, label_range = _session_date_range(raw), _session_date_range(label)
            if all(raw_range) and raw_range == label_range:
                matches.append((centre_code, label))
    if len(matches) == 1:
        centre_code, label = matches[0]
        crm_payload["dates_formation"] = label
        crm_payload.setdefault("lieu", {
            "paris": "Paris", "cote_azur": "Côte d’Azur", "auvergne": "Auvergne",
        }.get(centre_code, centre_code))
    return crm_payload


def _meta_source_details(fields, received_at="", *, full_personal_payment=False):
    if not fields:
        return {}
    source = {
        key: value for key, value in {
            "form_id": fields.get("form_id", ""),
            "form_name": fields.get("form_name", ""),
            "campaign_name": fields.get("campaign_name", ""),
            "ad_name": fields.get("ad_name", ""),
            "received_at": received_at,
        }.items() if value
    }
    if full_personal_payment:
        source["financement_perso_integral_prevu"] = True
    return source


def _meta_identified_course(fields):
    profile = _META_FORM_PROFILES.get(str(fields.get("form_id") or ""))
    if profile:
        return profile[0]
    # Le webhook attribue aussi A3P par défaut aux anciens formulaires non identifiés.
    for key in ("form_name", "ad_name", "adset_name", "formation"):
        if _meta_formation(fields.get(key))[0] == "A3P":
            return "A3P"
    return ""


def _meta_mark_new_lead(contact, received_at):
    contact.update(statut="Nouveaux", origine="META", source="META",
                   source_detail="Facebook / Instagram Lead Ads", received_at=received_at)


def _meta_apply_contact_answers(contact, crm_payload, answer_rows, *, fields=None, received_at=""):
    """Complète seulement les champs vides et rattache toutes les réponses à la fiche."""
    changed, completed = False, []
    for field in _META_CRM_COMPLETION_FIELDS:
        incoming = crm_payload.get(field)
        current = contact.get(field)
        unspecified_place = field == "lieu" and _meta_words(current) == "a determiner"
        if _crm_is_empty(incoming) or not (_crm_is_empty(current) or unspecified_place):
            continue
        if field == "prenom":
            incoming = _crm_format_first_name(incoming)
        elif field == "nom":
            incoming = _crm_format_last_name(incoming)
        contact[field] = incoming
        completed.append(field)
        changed = True

    existing_rows = contact.get("meta_answers")
    if not isinstance(existing_rows, list):
        existing_rows = []
        if answer_rows:
            changed = True
    normalized_rows = [row for row in existing_rows if isinstance(row, dict)]
    known = {
        (_meta_key(row.get("question")), str(row.get("answer") or "").strip().casefold())
        for row in normalized_rows
    }
    for row in answer_rows:
        marker = (_meta_key(row.get("question")), str(row.get("answer") or "").strip().casefold())
        if not all(marker) or marker in known:
            continue
        stored = dict(row)
        if received_at:
            stored["received_at"] = received_at
        normalized_rows.append(stored)
        known.add(marker)
        changed = True
    if contact.get("meta_answers") != normalized_rows:
        contact["meta_answers"] = normalized_rows
        changed = True

    source = _meta_source_details(
        fields, received_at,
        full_personal_payment=crm_payload.get("financement_perso_integral_prevu"),
    )
    if source and crm_payload.get("meta_field_answers"):
        source["formation"] = crm_payload["formation"]
        source["field_answers"] = crm_payload["meta_field_answers"]
    if source and contact.get("meta_source") != source:
        contact["meta_source"] = source
        changed = True
    if changed:
        contact["updated_at"] = _crm_now()
    return changed, completed


def _crm_backfill_meta_submissions(data):
    """Répare automatiquement les pistes déjà créées avant le mapping des réponses."""
    changed, source_contacts = False, set()
    for submission in data.get("crm_meta_lead_submissions", []):
        if not isinstance(submission, dict):
            continue
        contact = _crm_contact(data, submission.get("contact_id"))
        raw_payload = submission.get("raw_payload")
        if not contact or not isinstance(raw_payload, dict):
            continue
        fields, custom_answers = _parse_meta_lead_payload(raw_payload)
        stored_answers = submission.get("custom_answers")
        if isinstance(stored_answers, dict):
            custom_answers = {**stored_answers, **custom_answers}
        crm_payload, answer_rows = _meta_crm_payload(fields, custom_answers)
        _meta_resolve_session(data, crm_payload)
        contact_id = str(contact.get("id") or "")
        source_fields = fields if contact_id not in source_contacts else None
        source_contacts.add(contact_id)
        # L'ancien import lisait « CPF » et « France Travail » dans les
        # libellés que le générateur de tests Meta répète comme réponses.
        sample_id = submission.get("meta_lead_id")
        if (source_fields and sample_id and contact.get("meta_sample_funding_repair_id") != sample_id
                and _crm_is_meta_contact(contact)
                and _meta_test_answer(f"{contact.get('prenom', '')} {contact.get('nom', '')}")
                and crm_payload["formation"] in {"DESP", "APS"} and answer_rows
                and all(_meta_test_answer(row["answer"]) for row in answer_rows)
                and all(isinstance(row, dict) and _meta_test_answer(row.get("answer"))
                        for row in contact.get("meta_answers") or [])):
            previous = submission.get("mapped_fields") or {}
            misread = [field for field in ("cpf", "identite_creation", "financement_ft")
                       if previous.get(field) == "OUI" and not crm_payload.get(field)]
            if misread:
                for field in misread:
                    if contact.get(field) == "OUI":
                        contact[field] = ""
                contact["meta_sample_funding_repair_id"] = sample_id
                changed = True
        applied, _ = _meta_apply_contact_answers(
            contact, crm_payload, answer_rows, fields=source_fields,
            received_at=str(submission.get("received_at") or ""),
        )
        if applied:
            changed = True
    return changed


def _meta_activity_detail(fields, answer_rows=None, completed_fields=None):
    details = []
    for key, label in (("form_name", "Formulaire"), ("campaign_name", "Campagne"),
                       ("ad_name", "Publicité")):
        if fields.get(key):
            details.append(f"{label} : {fields[key]}")
    if answer_rows:
        details.append(f"{len(answer_rows)} réponse(s) au formulaire")
    if completed_fields:
        details.append("Champs complétés : " + ", ".join(completed_fields))
    return " · ".join(details)


def _crm_repair_attached_meta_courses(data):
    """Rattache les formulaires pour lesquels le CRM avait consigné un conflit de formation."""
    inbound_by_id = {
        str(row["external_id"]): row for row in data.get("crm_inbound_requests", [])
        if isinstance(row, dict) and row.get("source") == "meta_zapier" and row.get("status") == "matched"
        and "formation" in (row.get("differences") or []) and row.get("external_id")
        and not row.get("previous_contact_id") and not row.get("resolved_by")
    }
    repaired = 0
    for submission in reversed(data.get("crm_meta_lead_submissions", [])):
        if not isinstance(submission, dict):
            continue
        lead_id = str(submission.get("meta_lead_id") or "")
        inbound = inbound_by_id.get(lead_id)
        if not inbound or inbound.get("contact_id") != submission.get("contact_id"):
            continue
        original = _crm_contact(data, inbound["contact_id"])
        raw, received = submission.get("raw_payload"), submission.get("received_at")
        if not original or not isinstance(raw, dict) or not received:
            continue
        fields, answers = _parse_meta_lead_payload(raw)
        course = _meta_identified_course(fields)
        if not course or not original.get("formation") or _crm_course_key(original["formation"]) == course:
            continue
        crm, rows = _meta_crm_payload(fields, {**(submission.get("custom_answers") or {}), **answers})
        if crm["formation"] != course or not _crm_same_meta_person(original, crm):
            continue
        _meta_resolve_session(data, crm)
        root = _crm_course_root(original)
        targets = [c for c in data["crm_contacts"] if _crm_course_key(c.get("formation")) == course
                   and (_crm_course_root(c) == root or _crm_same_meta_person(c, crm))]
        if len(targets) > 1:
            continue
        if targets:
            target = targets[0]
            if _crm_course_root(target) != root:
                # Une éventuelle fiche créée à la main doit pouvoir être reconnue sans réunir deux groupes.
                try:
                    target_date = datetime.datetime.fromisoformat(str(target.get("created_at"))).timestamp()
                    request_date = datetime.datetime.fromisoformat(received).timestamp()
                except (TypeError, ValueError, OverflowError):
                    continue
                if target_date < request_date:
                    continue
                if target.get("meta_course_root_id") or any(
                    c.get("meta_course_root_id") == target["id"] for c in data["crm_contacts"]
                ):
                    continue
                target["meta_course_root_id"] = root
        else:
            target = _crm_new_lead(crm, "META", received)
            _meta_mark_new_lead(target, received)
            target["meta_course_root_id"] = root
            if original.get("commercial"):
                target["commercial"] = original["commercial"]
            data["crm_contacts"].insert(0, target)
        _crm_record_origin(target, "META", source="meta_zapier", external_id=lead_id,
                           context=_meta_source_details(fields, received), date=received)
        _meta_apply_contact_answers(target, crm, rows, fields=fields, received_at=received)
        answers = {(row["question"], row["answer"]) for row in rows}
        if original.get("meta_answers"):
            original["meta_answers"] = [row for row in original["meta_answers"]
                if not (isinstance(row, dict) and row.get("received_at") == received
                        and (row.get("question"), row.get("answer")) in answers)]
        source = original.get("meta_source") or {}
        if source.get("received_at") == received and source.get("form_id") == fields.get("form_id"):
            original.pop("meta_source")
        detail = _meta_activity_detail(fields, rows)
        delivered = submission.get("automatic_delivery") or {}
        channels = [label for key, label in (("email", "e-mail"), ("sms", "SMS")) if delivered.get(key)]
        if channels:
            detail += " · Envoi automatique déjà effectué : " + " et ".join(channels)
        _crm_activity(target, "meta_lead", "Formulaire Meta reçu pour cette formation.", detail)
        target["activities"][0].update(date=received, meta_lead_id=lead_id)
        for row in (inbound, submission):
            row["previous_contact_id"] = original["id"]
            row["contact_id"] = target["id"]
        _crm_move_course_bookings(data, target)
        repaired += 1
    return repaired


def _crm_repair_meta_courses_at_startup():
    try:
        with _CRM_RECONCILIATION_LOCK:
            data = load_data()
            count = _crm_repair_attached_meta_courses(data)
            if count:
                save_data(data)
                app.logger.warning("Rattachement de %s formulaire(s) Meta à leur fiche formation", count)
    except (KeyError, TypeError, ValueError, OSError) as exc:
        app.logger.error("Échec de la reprise des fiches par formation Meta (%s)", type(exc).__name__)


def _meta_salesforce_payload(meta_lead_id, fields, crm_payload, answer_rows):
    """Construit la piste Salesforce à partir du mapping CRM du formulaire META."""
    formation = str(crm_payload.get("formation") or "").strip()
    if formation == "DESP":
        formation_salesforce = (
            "DESP_VAE" if crm_payload.get("desp_type") == "VAE" else "DESP_INIT"
        )
    else:
        formation_salesforce = {
            "APS": "APS",
            "A3P": "A3P",
            "SSIAP 1": "SSIAP",
            "SSIAP 3": "SSIAP3",
            "Chauffeur VTC": "VTC",
        }.get(formation, "")

    centre = {
        "cote d azur": "cote_azur",
        "paris": "paris",
        "auvergne": "auvergne",
    }.get(_meta_words(crm_payload.get("lieu")), "")

    details = [
        "PROSPECT META - FORMULAIRE INSTANTANÉ FACEBOOK / INSTAGRAM",
        f"Identifiant Meta : {meta_lead_id}",
    ]
    for key, label in (
        ("form_name", "Formulaire"),
        ("campaign_name", "Campagne"),
        ("adset_name", "Ensemble de publicités"),
        ("ad_name", "Publicité"),
        ("platform", "Plateforme"),
    ):
        if fields.get(key):
            details.append(f"{label} : {fields[key]}")
    if answer_rows:
        details.append("")
        details.append("Réponses au formulaire :")
        details.extend(
            f"- {row.get('question', '')} : {row.get('answer', '')}"
            for row in answer_rows
        )

    desp_type = str(crm_payload.get("desp_type") or "").strip()
    return {
        "prenom": str(crm_payload.get("prenom") or "").strip(),
        "nom": str(crm_payload.get("nom") or "").strip() or "Sans nom",
        "mail": str(crm_payload.get("mail") or "").strip(),
        "telephone": str(crm_payload.get("telephone") or "").strip(),
        "formation": formation_salesforce,
        "type_formation": f"DESP {desp_type}" if desp_type else formation,
        "centre": centre,
        "dates": str(crm_payload.get("dates_formation") or "").strip(),
        "cpf_consulte": str(crm_payload.get("cpf") or "").strip(),
        "cpf_montant": str(crm_payload.get("cpf_montant") or "").strip(),
        "cnaps_ok": str(crm_payload.get("carte_pro") or "").strip(),
        "garde_vue": str(crm_payload.get("garde_vue") or "").strip(),
        "identite_numerique": str(
            crm_payload.get("identite_ok")
            or crm_payload.get("identite_creation")
            or ""
        ).strip(),
        "france_travail": str(crm_payload.get("financement_ft") or "").strip(),
        "ft_refus_ok": str(
            crm_payload.get("financement_perso_possible")
            or crm_payload.get("refus_ft_perso")
            or ""
        ).strip(),
        "financement_perso": str(
            crm_payload.get("reste_a_charge_perso") or ""
        ).strip(),
        "origine": "META",
        "source_formulaire": "meta-zapier-leads",
        "meta_lead_id": str(meta_lead_id),
        "infos_complementaires": "\n".join(details),
    }


META_PHONE_BOOKING_MIN_SCORE = 30


def _meta_phone_booking_allowed(contact, data_store=None):
    """Use the current integration score without any extra network lookup."""
    snapshot = (data_store or {}).get("crm_cnaps_scoring_snapshots", {}).get(
        str(contact.get("id"))
    )
    try:
        score = calculate_candidate_integration_score(contact, snapshot).get("score")
    except Exception:
        app.logger.exception("Score META indisponible pour l’invitation au rendez-vous par e-mail")
        return False
    return isinstance(score, (int, float)) and META_PHONE_BOOKING_MIN_SCORE <= score <= 100


_META_INFORMATION_COURSES = ("APS", "DESP")

_META_COURSE_TOKEN = "{{ presentation_formation_meta }}"


def _meta_email_programme_body(content):
    """Keep the editable copy of older META models inside the current course layout."""
    content = str(content or "")
    if _META_COURSE_TOKEN in content:
        return content

    body = re.search(r"<body\b[^>]*>(.*?)</body\s*>", content, re.I | re.S)
    if body:
        content = body[1]
        # The original CRM editor saved its header, programme link and signature
        # around the editable paragraphs. Only replace this known frame.
        old_main = re.search(
            r"<!-- EMAIL_GREETING_END -->\s*</p>(.*?)"
            r'<div style="height:1px;background:#e6ebf2;',
            content, re.S,
        )
        if old_main:
            content = old_main[1]
        else:
            content = re.sub(r"<!-- EMAIL_SIGNATURE_START -->.*?<!-- EMAIL_SIGNATURE_END -->",
                             "", content, flags=re.S)
    if "<!-- EMAIL_CONTENT_START -->" not in content:
        content = f"<!-- EMAIL_CONTENT_START -->{content}<!-- EMAIL_CONTENT_END -->"
    return content + _META_COURSE_TOKEN


def _meta_information_subject(formation):
    if formation == "DESP":
        return "Formation DESP — votre parcours et les prochaines étapes"
    return "Formation APS — prochaine session et financement"


def _training_booking_sms_template(data):
    """Find the editable invitation shared by Meta and public information requests."""
    template_id = data.get("crm_training_booking_sms_template_id")
    template = next((row for row in data.get("crm_sms_templates", [])
                     if template_id and row.get("id") == template_id), None)
    if template is None:
        template = _crm_named_template(data, "sms", "SMS RDV")
    if template and str(template.get("contenu") or "").strip():
        return template
    return None


def _meta_information_template(data, formation, kind):
    """Use the same editable content for automatic delivery and CRM previews."""
    template_id = f"automatic-meta-{formation.lower()}-{kind}"
    saved = next((row for row in data.get(f"crm_{kind}_templates", [])
                  if row.get("id") == template_id), None)
    if saved:
        if kind == "email":
            subject = saved.get("sujet")
            if subject == f"Votre demande d’informations sur la formation {formation}" or (
                formation == "APS" and subject == "Formation APS — vos prochaines sessions et votre financement"
            ):
                subject = _meta_information_subject(formation)
            return {**saved, "sujet": subject, "contenu": _meta_email_programme_body(saved.get("contenu"))}
        return saved
    if kind == "email":
        # Keep a single editable DESP model for both routes. Resolve the full
        # programme at send time, when the candidate's route and centre are known.
        body = (
            "<!-- EMAIL_CONTENT_START --><p>Vous pouvez répondre à cet e-mail pour "
            "nous préciser votre projet ou nous poser vos questions.</p><!-- EMAIL_CONTENT_END -->"
            + _META_COURSE_TOKEN
        )
    else:
        body = TRAINING_BOOKING_SMS
    return {
        "id": template_id, "nom": f"{formation} META", "formation": formation, "type": kind,
        "categorie": "META", "sujet": _meta_information_subject(formation) if kind == "email" else "",
        "contenu": body, "usage_count": 0, "versions": [], "meta_information": True,
    }


def _meta_booking_content(contact, *, html, booking_url=None):
    url = booking_url or _crm_calendly_url(contact)
    if html:
        return app.jinja_env.get_template("emails/a3p_meta_phone_booking.html").render(
            formation=contact.get("formation") or "A3P", booking_url=url,
        )
    return f"Réservez votre rendez-vous téléphonique sur {url}"


def _meta_tuition_amount(code, contact):
    # The active META forms advertise the 2027 intake. An explicitly chosen
    # session takes precedence, including a session spanning two years.
    fees = SESSION_FEES[code]
    dates = str(contact.get("dates_formation") or "")
    start = _session_start_date(dates)
    if start:
        return fees.get(start.year)
    year_match = re.search(r"\b20\d{2}\b", dates)
    year = int(year_match.group()) if year_match else 2027
    return fees.get(year)


def _meta_tuition(code, contact):
    amount = _meta_tuition_amount(code, contact)
    return _eur_display(amount) if amount is not None else "Tarif à confirmer"


def _meta_course_email(contact, data_store, introduction, include_booking):
    formation = contact.get("formation")
    code = _crm_formation_code(contact)
    common = {
        "prenom": "{{ prenom }}", "include_phone_booking": False,
        "meta_introduction_html": introduction,
        "prominent_phone_booking_html": _meta_booking_content(contact, html=True) if include_booking else "",
    }
    if formation == "APS":
        centre = _normalize_centre_code(contact.get("lieu"))
        label, address = _centre_label_and_address(centre)
        labels = _upcoming_session_labels(centre, "APS", data_store)
        sessions = _aps_email_sessions(labels, contact.get("dates_formation"))
        return _render_training_email(
            "training/aps.html", **common, centre_label=label, centre_address=address, tuition=_meta_tuition("APS", contact),
            aps_sessions=sessions, summary_date=sessions["next"], summary_place=TRAINING_VENUES[centre]["city"],
        )
    if code == "DESP_VAE":
        amount = _meta_tuition_amount(code, contact)
        deposit = round(amount * 0.30) if amount is not None else None
        return _render_training_email(
            "training/vae_desp.html", **common, vae_experience=DESP_VAE_EXPERIENCE, vae_livret_1=DESP_VAE_LIVRET_1,
            tuition=_eur_display(amount) if amount is not None else "Tarif à confirmer",
            deposit=f"{deposit:,} €".replace(",", " ") if deposit is not None else "à confirmer",
            balance=f"{amount - deposit:,} €".replace(",", " ") if amount is not None else "à confirmer",
        )
    place = str(contact.get("lieu") or "").strip()
    places = _meta_training_places(place)
    if len(places) == 1 or place.casefold() in {"cote_azur", "idf", "nice", "clermont", "clermont-ferrand"}:
        codes = [_normalize_centre_code(next(iter(places), place))]
    else:
        codes = ["cote_azur", "paris"]
    centres = _desp_email_centres(codes, data_store, contact.get("dates_formation", ""))
    if str(contact.get("desp_type") or "").strip().upper() == "INITIAL":
        return _render_training_email(
            "training/desp_init.html", **common, tuition=_meta_tuition("DESP_INIT", contact),
            centres=centres,
        )
    return _render_training_email(
        "meta_information.html", **common, centres=centres, vae_experience=DESP_VAE_EXPERIENCE, vae_livret_1=DESP_VAE_LIVRET_1,
        initial_fee=_meta_tuition("DESP_INIT", contact), vae_fee=_meta_tuition("DESP_VAE", contact),
    )


class _MetaEmailTextParser(_SecretariatWebsiteTextParser):
    """Keep inline emphasis within sentences and separate the email's paragraphs."""

    _ignored_tags = _SecretariatWebsiteTextParser._ignored_tags | {"head"}

    def handle_data(self, data):
        if not self._ignored_depth:
            self.parts.append(re.sub(r"\s+", " ", data))

    def handle_starttag(self, tag, attrs):
        super().handle_starttag(tag, attrs)
        if tag == "br":
            self.parts.append("\n")

    def handle_endtag(self, tag):
        super().handle_endtag(tag)
        if tag in {"h1", "h2", "h3", "p", "div", "blockquote", "li", "td"}:
            self.parts.append("\n")

    def text(self):
        return "\n".join(line.strip() for line in "".join(self.parts).splitlines() if line.strip())


def _training_sms_prefilled_link(recipient):
    course = _crm_formation_code(recipient)
    if course not in TRAINING_SMS_BOOKING_URLS:
        return None
    fields = {"first_name": recipient.get("prenom"), "last_name": recipient.get("nom"),
              "email": recipient.get("mail")}
    if fields["last_name"] == "Sans nom":
        fields.pop("last_name")
    phone = _normaliser_telephone_sms(recipient.get("telephone"))
    if 8 <= len(phone) <= 15:
        # The course agendas collect the callback number in their second question.
        fields["a2"] = "+" + phone
    query = urlencode({key: str(value).strip() for key, value in fields.items() if value and str(value).strip()})
    if not query:
        return None
    try:
        token = training_information_sms.store_booking_prefill(DATA_FILE, course, query)
    except (sqlite3.Error, OSError):
        app.logger.warning("Préremplissage SMS indisponible, utilisation de l’agenda de la formation.")
        return None
    base = os.getenv("PUBLIC_BASE_URL") or os.getenv("RENDER_EXTERNAL_URL") or "https://assistance-alw9.onrender.com"
    return f"{base.rstrip('/')}/rdv/{course.lower()}/{token}"


@app.get("/rdv/<course>/<token>")
def training_sms_appointment(course, token):
    course = course.upper()
    target = TRAINING_SMS_BOOKING_URLS.get(course)
    if not target:
        abort(404)
    try:
        query = training_information_sms.read_booking_prefill(DATA_FILE, course, token.removesuffix("."))
    except (sqlite3.Error, OSError):
        query = ""
    if query:
        target += ("&" if "?" in target else "?") + query
    response = redirect(target)
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return response


def _training_booking_sms_message(recipient, data_store, *, for_delivery=False):
    """Render the same invitation for delivery and for the CRM preview."""
    template = _training_booking_sms_template(data_store)
    if template:
        title = f"SMS automatique « {template['nom']} » envoyé"
        content = template["contenu"]
    else:
        title = "SMS automatique envoyé"
        formation = recipient.get("formation")
        content = (_meta_information_template(data_store, formation, "sms")["contenu"]
                   if formation in _META_INFORMATION_COURSES else TRAINING_BOOKING_SMS)
    if not str(recipient.get("prenom") or "").strip():
        content = re.sub(r"^Bonjour\s+\{\{\s*prenom\s*\}\},", "Bonjour,", content)
    booking_url = TRAINING_SMS_BOOKING_URLS.get(_crm_formation_code(recipient))
    if for_delivery and re.search(r"\{\{\s*(?:lien_rdv_calendly|invitation_rdv)\s*\}\}", content):
        booking_url = _training_sms_prefilled_link(recipient) or booking_url
    body = _crm_resolve_message_variables(
        content, recipient, data_store=data_store, meta_booking=True, booking_url=booking_url,
    )
    return title, body.strip()


def _send_meta_information(recipient, data_store, *, send_email=True):
    """Send the requested course and return the journal entries for this delivery."""
    journal = {"activities": []}
    formation = recipient.get("formation") or "A3P"
    delivery = {"email": False, "sms": False}
    if send_email and recipient.get("mail"):
        subject, html = f"{formation} META", ""
        try:
            include_booking = _meta_phone_booking_allowed(recipient, data_store)
            if formation in _META_INFORMATION_COURSES:
                template = _meta_information_template(data_store, formation, "email")
                subject = _crm_resolve_message_variables(
                    template["sujet"] or template["nom"], recipient, data_store=data_store,
                )
                body = _crm_resolve_message_variables(
                    template["contenu"], recipient, html=True, data_store=data_store,
                    meta_booking=include_booking,
                )
                html = _crm_email_html(body, recipient, saved=True)
                # Include link destinations in the plain-text alternative as well.
                plain_body = re.sub(r'<a\b[^>]*\bhref="(https?://[^"]+)"[^>]*>(.*?)</a>',
                                    r'\2 (\1)', html, flags=re.I | re.S)
                parser = _MetaEmailTextParser()
                parser.feed(plain_body)
                plain = parser.text()
                delivery["email"] = bool(_crm_send_email_html(
                    recipient["mail"], subject, plain, html, template=template,
                ))
            else:
                subject, plain, html = _a3p_information_email_content(
                    recipient.get("prenom", ""), recipient.get("dates_formation", ""),
                    _normalize_centre_code(recipient.get("lieu")), "", data_store,
                    include_phone_booking=include_booking, prominent_phone_booking=True,
                )
                delivery["email"] = bool(send_email_html(recipient["mail"], subject, plain, html))
        except Exception:
            app.logger.exception("Échec de l’e-mail automatique META %s", formation)
        _crm_activity(
            journal, "email" if delivery["email"] else "erreur",
            "E-mail automatique envoyé" if delivery["email"] else "Échec de l’e-mail automatique",
            subject, html,
        )
    if recipient.get("telephone"):
        sms_body = f"{formation} META"
        try:
            sms_title, sms_body = _training_booking_sms_message(recipient, data_store, for_delivery=True)
            delivery["sms"] = bool(send_sms(recipient["telephone"], sms_body))
        except Exception:
            app.logger.exception("Échec du SMS automatique META %s", formation)
        _crm_activity(
            journal, "sms" if delivery["sms"] else "erreur",
            sms_title if delivery["sms"] else "Échec du SMS automatique",
            sms_body,
        )
    return delivery, journal["activities"]


@app.post("/api/integrations/meta/zapier-leads")
def meta_zapier_leads():
    """Endpoint public : le secret dédié remplace l'authentification de session/CSRF."""
    supplied_secret = request.headers.get("X-Zapier-Secret")
    if supplied_secret is None:
        return jsonify({"success": False, "error": "unauthorized"}), 403
    configured_secret = os.getenv("ZAPIER_META_WEBHOOK_SECRET", "")
    if not configured_secret:
        app.logger.error("Le secret du webhook Meta/Zapier n'est pas configuré.")
        return jsonify({"success": False, "error": "internal_error"}), 500
    if not hmac.compare_digest(supplied_secret.encode(), configured_secret.encode()):
        return jsonify({"success": False, "error": "unauthorized"}), 403
    if not request.is_json:
        return jsonify({"success": False, "error": "Le corps doit être un objet JSON."}), 400
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"success": False, "error": "Le corps JSON doit être un objet."}), 400
    fields, custom_answers = _parse_meta_lead_payload(payload)
    meta_lead_id = fields.get("leadgen_id") or fields.get("lead_id") or fields.get("id")
    if not meta_lead_id:
        return jsonify({"success": False, "error": "Identifiant Meta manquant (leadgen_id, lead_id ou id)."}), 400
    if not fields.get("email") and not fields.get("phone_number"):
        return jsonify({"success": False, "error": "Une adresse e-mail ou un téléphone est requis."}), 400

    salesforce_payload = None
    try:
        with _CRM_RECONCILIATION_LOCK:
            data = load_data()
            submissions = data.setdefault("crm_meta_lead_submissions", [])
            duplicate = next((row for row in submissions
                              if str(row.get("meta_lead_id")) == str(meta_lead_id)), None)
            if duplicate:
                return jsonify({"success": True, "result": "already_processed",
                                "contact_id": duplicate.get("contact_id")}), 200
            already_inbound = next((row for row in data.get("crm_inbound_requests", [])
                                    if row.get("source") == "meta_zapier"
                                    and row.get("external_id") == str(meta_lead_id)), None)
            if already_inbound:
                return jsonify({"success": True, "result": "already_processed",
                                "contact_id": already_inbound.get("contact_id")}), 200

            crm_payload, answer_rows = _meta_crm_payload(fields, custom_answers)
            _meta_resolve_session(data, crm_payload)
            contact, inbound, created = find_or_create_crm_contact(
                data, crm_payload, "meta_zapier", external_id=meta_lead_id,
                ordered_coordinates=True, record_activity=False,
                separate_meta_course=bool(_meta_identified_course(fields)),
            )
            if contact is None:
                return jsonify({"success": False, "error": "Rapprochement CRM ambigu."}), 400
            received_at = _crm_now()
            _, completed_fields = _meta_apply_contact_answers(
                contact, crm_payload, answer_rows, fields=fields, received_at=received_at,
            )
            if created:
                _meta_mark_new_lead(contact, received_at)
                if contact.get("meta_course_root_id"):
                    _crm_move_course_bookings(data, contact)
                salesforce_payload = _meta_salesforce_payload(
                    meta_lead_id, fields, crm_payload, answer_rows,
                )
            title = ("Piste créée automatiquement depuis un formulaire instantané Meta via Zapier."
                     if created else
                     "Nouvelle demande reçue depuis un formulaire instantané Meta via Zapier.")
            _crm_activity(
                contact, "meta_lead", title,
                _meta_activity_detail(fields, answer_rows, completed_fields),
            )
            submission = {
                "meta_lead_id": str(meta_lead_id), "contact_id": contact["id"],
                "received_at": received_at, "created_time": fields.get("created_time", ""),
                **{key: fields.get(key, "") for key in (
                    "page_id", "form_id", "form_name", "ad_id", "ad_name", "adset_id",
                    "adset_name", "campaign_id", "campaign_name", "platform")},
                "raw_payload": copy.deepcopy(payload), "custom_answers": custom_answers,
                "mapped_fields": {
                    key: crm_payload[key] for key in _META_CRM_COMPLETION_FIELDS
                    if not _crm_is_empty(crm_payload.get(key))
                },
            }
            submissions.insert(0, submission)
            inbound["custom_answers"] = copy.deepcopy(custom_answers)
            inbound["mapped_fields"] = copy.deepcopy(submission["mapped_fields"])
            if created:
                data.setdefault("crm_notifications", []).insert(0, {
                    "id": str(uuid.uuid4()), "date": received_at, "kind": "meta_lead",
                    "text": title, "read": False, "contact_id": contact["id"],
                    "contact_name": f"{contact.get('prenom', '')} {contact.get('nom', '')}".strip(),
                })
            save_data(data)
            # Persist the lead ID before contacting either provider. A Zapier
            # replay must never repeat a send, even if saving its journal failed.
            formation = crm_payload.get("formation") or _META_DEFAULT_FORMATION
            send_email = created or formation in _META_INFORMATION_COURSES
            if send_email or crm_payload.get("telephone"):
                # An existing contact may be requesting another course. Reply using the
                # details from this submission, and send an A3P information email only once.
                recipient = contact if created else {
                    **crm_payload, "id": contact["id"],
                    "meta_source": contact["meta_source"],
                    "prenom": _crm_format_first_name(crm_payload.get("prenom")),
                }
                delivery, activities = _send_meta_information(recipient, data, send_email=send_email)
                # Providers can take several seconds. Preserve intervening
                # writes when recording the two outcomes against the receipt.
                data = load_data()
                submission = next(row for row in data["crm_meta_lead_submissions"]
                                  if row["meta_lead_id"] == str(meta_lead_id))
                submission["automatic_delivery"] = delivery
                stored_contact = _crm_contact(data, contact["id"])
                if stored_contact:
                    stored_contact.setdefault("activities", [])[:0] = activities
                    stored_contact["updated_at"] = _crm_now()
                save_data(data)
        if salesforce_payload:
            # La soumission META est enregistrée avant l'appel externe : un retry
            # Zapier avec le même leadgen_id ne peut donc pas créer deux pistes.
            try:
                creer_piste_salesforce(salesforce_payload)
            except Exception:
                app.logger.exception(
                    "Échec de la création Salesforce pour le prospect META %s",
                    meta_lead_id,
                )
        return jsonify({"success": True, "result": "created" if created else "attached",
                        "contact_id": contact["id"]}), 201 if created else 200
    except Exception:
        app.logger.exception("Échec du traitement du webhook Meta/Zapier")
        return jsonify({"success": False, "error": "internal_error"}), 500


def _crm_calendly_payload_phone(payload):
    """Only a callback answer or an outbound call location identifies a caller."""
    phone_words = ("téléphone", "telephone", "phone", "mobile", "portable")
    for answer in payload.get("questions_and_answers") or []:
        if not isinstance(answer, dict):
            continue
        question = str(answer.get("question") or "").casefold()
        if "sms" in question or not any(word in question for word in phone_words):
            continue
        value = answer.get("answer")
        values = value if isinstance(value, list) else [value]
        for candidate in values:
            candidate = str(candidate or "").strip()
            if 8 <= len(_crm_normalize_phone(candidate)) <= 15:
                return candidate
    location = (payload.get("scheduled_event") or {}).get("location") or {}
    if isinstance(location, dict) and (location.get("type") or location.get("kind")) == "outbound_call":
        value = str(location.get("location") or "").strip()
        if 8 <= len(_crm_normalize_phone(value)) <= 15:
            return value
    return ""


def _crm_calendly_contact_by_email(data, email):
    email = _crm_normalize_email(email)
    if not email:
        return None
    return next(
        (contact for contact in data.get("crm_contacts", [])
         if _crm_normalize_email(contact.get("mail")) == email),
        None,
    )


def _crm_calendly_contact_by_phone(data, phone):
    phone = _crm_normalize_phone(phone)
    if not phone:
        return None
    return next(
        (contact for contact in data.get("crm_contacts", [])
         if _crm_normalize_phone(contact.get("telephone")) == phone),
        None,
    )


def _crm_calendly_name_match(contact, guest):
    """None means either side lacks a name. Accept accents and last-name-first input."""
    first, last = (str(contact.get(key) or "").strip() for key in ("prenom", "nom"))
    name = _crm_normalize_name(guest)
    if not name or not (first or last):
        return None
    if first and last:
        return name in {_crm_normalize_name(first + last), _crm_normalize_name(last + first)}
    return _crm_normalize_name(first or last) in {
        name, *(_crm_normalize_name(word) for word in str(guest).split())}


CRM_CALENDLY_IDENTITY_VERSION = 3
CRM_CALENDLY_REVIEW_BATCH = 4


def _crm_calendly_pair_matches(contact, email, phone):
    return bool("@" in email and 8 <= len(phone) <= 15 and _crm_normalize_email(contact.get("mail")) == email
                and _crm_normalize_phone(contact.get("telephone")) == phone)


def _crm_calendly_verified_pair(appointment, contact):
    return bool(appointment.get("callback_checked") and _crm_calendly_pair_matches(
        contact, _crm_normalize_email(appointment.get("invitee_email")),
        _crm_normalize_phone(appointment.get("invitee_phone"))))


def _crm_calendly_disqualified_duplicate(contact):
    return contact.get("statut") == "Disqualifié" and any(
        _crm_normalize_name(contact.get(field)) == "doublon"
        for field in ("disqualification_reason", "disqualification_detail")
    )


def _crm_calendly_resolve_identity(data, appointment, preferred=None, *, coordinate_index=None):
    """Resolve only a unique person. A legacy cached phone may have been an SMS number."""
    email = _crm_normalize_email(appointment.get("invitee_email"))
    phone = _crm_normalize_phone(appointment.get("invitee_phone")) if appointment.get("callback_checked") else ""
    if not email and not phone:
        # Partial updates may lack coordinates. Keep only a compatible existing link.
        if preferred and _crm_calendly_disqualified_duplicate(preferred):
            return None, True
        if preferred and _crm_calendly_name_match(preferred, appointment.get("invitee_name")) is not False:
            return preferred, False
        return None, False
    if coordinate_index is None:
        matches = [c for c in data.get("crm_contacts", []) if
                   (email and _crm_normalize_email(c.get("mail")) == email) or
                   (phone and _crm_normalize_phone(c.get("telephone")) == phone)]
    else:
        by_email, by_phone = coordinate_index
        matches = list({c["id"]: c for c in (*by_email.get(email, ()), *by_phone.get(phone, ()))}.values())
    # The actual callback and email together identify the dossier even when the
    # guest booked under a different name. Never break a tie by insertion order.
    both = [c for c in matches if _crm_calendly_pair_matches(c, email, phone)]
    if both:
        eligible = [c for c in both if not _crm_calendly_disqualified_duplicate(c)]
        roots = {_crm_course_root(c) for c in eligible}
        if len(roots) != 1:
            return None, True
        if len(eligible) > 1:
            course, _ = _crm_calendly_formation(_crm_calendly_cached_payload(appointment))
            for_course = [c for c in eligible if course and _crm_course_key(c.get("formation")) == _crm_course_key(course)]
            eligible = for_course or eligible
        if len(eligible) == 1:
            return eligible[0], False
        if preferred in eligible:
            return preferred, False
        root = next((c for c in eligible if c["id"] == _crm_course_root(c)), None)
        return root, root is None
    if matches:
        matches = [c for c in matches if not _crm_calendly_disqualified_duplicate(c)]
        if not matches:
            return None, True
    compatible = [c for c in matches if _crm_calendly_name_match(c, appointment.get("invitee_name")) is not False]
    if not compatible:
        # Do not revive a stale link when the stored contact disagrees with the guest.
        return None, bool(matches)
    roots = {_crm_course_root(c) for c in compatible}
    if len(roots) != 1:
        return None, True
    if email and phone:
        email_roots = {_crm_course_root(c) for c in matches if _crm_normalize_email(c.get("mail")) == email}
        phone_roots = {_crm_course_root(c) for c in matches if _crm_normalize_phone(c.get("telephone")) == phone}
        if email_roots and phone_roots and not (roots & email_roots & phone_roots):
            return None, True
    contact = preferred if preferred in compatible else compatible[0]
    return _crm_calendly_course_contact(data, contact, appointment), False


def _crm_calendly_formation(payload):
    """Infer the CRM formation from the Calendly event's public name."""
    scheduled_event = payload.get("scheduled_event") or {}
    event_name = str(scheduled_event.get("name") or "")
    normalized = unicodedata.normalize("NFKD", event_name).encode("ascii", "ignore").decode().casefold()
    compact = re.sub(r"[^a-z0-9]+", " ", normalized).strip()
    words = set(compact.split())

    # Match the most specific courses first (notably SSIAP before APS).
    if "chauffeur" in words and "vtc" in words or "vtc" in words:
        return "Chauffeur VTC", ""
    if is_ssiap3(compact):
        return "SSIAP 3", ""
    tracking = payload.get("tracking")
    if re.search(r"\bssiap\s*(?:2|ii)\b", compact):
        return "SSIAP 2", ""
    tracked_level = {"ssiap2": "SSIAP 2", "ssiap3": "SSIAP 3"}.get(
        tracking.get("utm_campaign") if isinstance(tracking, dict) else None)
    if "ssiap" in words or "incendie" in words:
        return tracked_level or "SSIAP 1", ""
    if "dirigeant" in words or "desp" in words:
        return "DESP", "VAE" if "vae" in words else "INITIAL"
    if "a3p" in words or "apr" in words or "protection rapprochee" in compact or "garde du corps" in compact:
        return "A3P", ""
    if "aps" in words or "agent de securite" in compact or "agent de prevention" in compact:
        return "APS", ""
    if tracked_level:
        return tracked_level, ""
    return "", ""


def _crm_calendly_new_contact(data, payload, appointment):
    """Create the minimal CRM record required for an unmatched future booking."""
    email = str(appointment.get("invitee_email") or "").strip()
    phone = str(appointment.get("invitee_phone") or "").strip() if appointment.get("callback_checked") else ""
    normalized_phone = _crm_normalize_phone(phone)
    has_email = bool(_crm_normalize_email(email) and "@" in email)
    has_phone = 8 <= len(normalized_phone) <= 15
    if not has_email and not has_phone:
        return None

    first_name = str(payload.get("first_name") or "").strip()
    last_name = str(payload.get("last_name") or "").strip()
    full_name = str(payload.get("name") or appointment.get("invitee_name") or "").strip()
    if full_name and (not first_name or not last_name):
        parts = full_name.split(maxsplit=1)
        first_name = first_name or parts[0]
        last_name = last_name or (parts[1] if len(parts) > 1 else "")

    formation, desp_type = _crm_calendly_formation(_crm_calendly_cached_payload(appointment))
    now = _crm_now()
    contact = {
        "id": str(uuid.uuid4()),
        "prenom": _crm_format_first_name(first_name),
        "nom": _crm_format_last_name(last_name),
        "telephone": phone,
        "mail": email,
        "formation": formation,
        "lieu": "",
        "statut": "RDV programmé",
        "dates_formation": "",
        "cpf": "",
        "carte_pro": "",
        "antecedents": "",
        "garde_vue": "",
        "titre_sejour": "",
        "titre_sejour_cnaps": "",
        "compte_cnaps": "",
        "cnaps_nub": "",
        "cnaps_card_validity": None,
        "cnaps_username": "",
        "cnaps_birth_year": "",
        "cnaps_password": "",
        "integration_dracar": "",
        "desp_type": desp_type,
        "identite_creation": "",
        "cpf_montant": "",
        "cpf_palier": "",
        "identite_ok": "",
        "financement_ft": "",
        "statut_demande_financement_ft": "",
        "montant_accorde_ft": "",
        "financement_perso_possible": "",
        "refus_ft_perso": "",
        "reste_a_charge_perso": "",
        "origine": "Calendly",
        "commercial": "",
        "inscrit_ft": "",
        "commentaires": "Fiche créée automatiquement depuis un rendez-vous Calendly.",
        "relance_date": "",
        "prochaine_action_manuelle": "",
        "relances": [],
        "statut_secondaire": "",
        "created_at": now,
        "updated_at": now,
        "activities": [],
    }
    _crm_workspace_backfill(contact)
    _crm_record_origin(
        contact,
        "Calendly",
        source="calendly",
        external_id=appointment.get("invitee_uri") or "",
        date=now,
    )
    _crm_activity(
        contact,
        "creation",
        "Piste créée depuis Calendly",
        "Rendez-vous Calendly reçu",
        author_name="Calendly",
    )
    data.setdefault("crm_contacts", []).insert(0, contact)
    return contact


def _crm_calendly_local_day(appointment):
    start_time = str(appointment.get("start_time") or "").strip()
    if not start_time:
        return ""
    try:
        appointment_at = datetime.datetime.fromisoformat(
            start_time.replace("Z", "+00:00")
        )
    except (TypeError, ValueError):
        return ""

    paris = pytz.timezone("Europe/Paris")
    if appointment_at.tzinfo is None:
        appointment_at = paris.localize(appointment_at)
    else:
        appointment_at = appointment_at.astimezone(paris)
    return appointment_at.date().isoformat()


def _crm_calendly_duplicate_booking_contact(data, appointment):
    """Find the unique contact for an obvious duplicate booking.

    Names alone are not sufficient because homonyms are legitimate.  Calendly
    sometimes stores two bookings for the same person with different contact
    details, though, so reuse a contact only when the invitee name, event name
    and Paris calendar day all match another already-linked appointment.
    """
    signature = (
        _crm_normalize_name(appointment.get("invitee_name")),
        _crm_normalize_name(appointment.get("name")),
        _crm_calendly_local_day(appointment),
    )
    if not all(signature):
        return None

    contact_ids = {
        item.get("contact_id")
        for item in data.get("crm_calendly_appointments", [])
        if item is not appointment
        and not item.get("identity_conflict")
        and (
            _crm_normalize_name(item.get("invitee_name")),
            _crm_normalize_name(item.get("name")),
            _crm_calendly_local_day(item),
        ) == signature
        and (linked := _crm_contact(data, item.get("contact_id")))
        and not _crm_calendly_disqualified_duplicate(linked)
        and _crm_calendly_name_match(linked, appointment.get("invitee_name")) is True
    }
    if len(contact_ids) != 1:
        return None
    return _crm_contact(data, next(iter(contact_ids)))


def _crm_calendly_cached_payload(appointment):
    return {
        "name": appointment.get("invitee_name") or "",
        "scheduled_event": {"name": appointment.get("name") or ""},
        "tracking": {"utm_campaign": appointment.get("booking_course")},
    }


def _crm_calendly_course_contact(data, contact, appointment):
    """Un rendez-vous nommé pour une formation va sur la fiche de cette formation."""
    if not contact:
        return None
    course, _ = _crm_calendly_formation(_crm_calendly_cached_payload(appointment))
    if not course or _crm_course_key(contact.get("formation")) == _crm_course_key(course):
        return contact
    root = _crm_course_root(contact)
    targets = [c for c in data.get("crm_contacts", []) if _crm_course_root(c) == root
               and not _crm_calendly_disqualified_duplicate(c)
               and _crm_course_key(c.get("formation")) == _crm_course_key(course)]
    return targets[0] if len(targets) == 1 else contact


def _crm_move_course_bookings(data, target):
    if _crm_calendly_disqualified_duplicate(target):
        return
    previous = {}
    family = {c["id"]: c for c in data.get("crm_contacts", [])
              if c["id"] != target["id"] and _crm_course_root(c) == _crm_course_root(target)}
    for appointment in data.get("crm_calendly_appointments", []):
        old = family.get(appointment.get("contact_id"))
        if not old or appointment.get("identity_conflict") or not _crm_calendly_appointment_is_today_or_future(appointment):
            continue
        if _crm_calendly_course_contact(data, old, appointment) is target:
            resolved, conflict = _crm_calendly_resolve_identity(data, appointment, old)
            if conflict or resolved is not target:
                continue
            # A move within the same person's courses preserves their call result.
            _crm_calendly_set_owner(appointment, None, target)
            appointment["updated_at"] = _crm_now()
            previous[old["id"]] = old
    if previous:
        _crm_sync_contact_calendly_status(data, target, prefer_appointment=True)
        for old in previous.values():
            _crm_sync_contact_calendly_status(data, old)


def _crm_repair_cached_calendly_contacts(data):
    """Attach every active cached orphan, not only the current API page."""
    repairable = [
        appointment
        for appointment in data.get("crm_calendly_appointments", [])
        if not _crm_contact(data, appointment.get("contact_id"))
        and _crm_calendly_appointment_is_today_or_future(appointment)
    ]
    for appointment in repairable:
        if _crm_contact(data, appointment.get("contact_id")):
            continue

        contact, conflict = _crm_calendly_resolve_identity(data, appointment)
        if conflict or appointment.get("identity_conflict"):
            continue
        if not contact:
            contact = _crm_calendly_duplicate_booking_contact(data, appointment)
            contact = _crm_calendly_course_contact(data, contact, appointment)

        payload = _crm_calendly_cached_payload(appointment)
        if not contact:
            contact = _crm_calendly_new_contact(data, payload, appointment)
        if not contact:
            continue

        inferred_formation, inferred_desp_type = _crm_calendly_formation(payload)
        if inferred_formation and not str(contact.get("formation") or "").strip():
            contact["formation"] = inferred_formation
            if inferred_desp_type:
                contact["desp_type"] = inferred_desp_type
            _crm_workspace_backfill(contact)
            contact["updated_at"] = _crm_now()

        _crm_calendly_relink_appointments(data, contact)
        if appointment.get("contact_id") != contact.get("id"):
            _crm_calendly_set_owner(appointment, None, contact)
            appointment["updated_at"] = _crm_now()
            if (contact.get("statut") or "Nouveaux") not in {
                "Converti", "Disqualifié"
            }:
                _crm_schedule_relance(
                    contact,
                    "",
                    source="calendly_appointment",
                    actor_name="Calendly",
                )
                _crm_sync_contact_calendly_status(
                    data,
                    contact,
                    prefer_appointment=True,
                )

    return sum(
        1
        for appointment in repairable
        if _crm_contact(data, appointment.get("contact_id"))
    )


def _crm_calendly_relink_appointments(data, contact):
    email = _crm_normalize_email(contact.get("mail"))
    phone = _crm_normalize_phone(contact.get("telephone"))
    if not email and not phone:
        return False
    changed = False
    newly_linked_active = False
    for appointment in data.get("crm_calendly_appointments", []):
        same_email = bool(email) and (
            _crm_normalize_email(appointment.get("invitee_email")) == email
        )
        same_phone = appointment.get("callback_checked") and bool(phone) and (
            _crm_normalize_phone(appointment.get("invitee_phone")) == phone
        )
        if (
            (same_email or same_phone)
            and not _crm_contact(data, appointment.get("contact_id"))
            and (not appointment.get("identity_conflict") or (same_email and same_phone))
            and _crm_calendly_resolve_identity(data, appointment, contact)[0] is contact
        ):
            appointment["identity_conflict"] = False
            _crm_calendly_set_owner(appointment, None, contact)
            appointment["updated_at"] = _crm_now()
            newly_linked_active = (
                newly_linked_active
                or _crm_calendly_appointment_is_today_or_future(appointment)
            )
            changed = True

    if (
        newly_linked_active
        and (contact.get("statut") or "Nouveaux")
        not in {"Converti", "Disqualifié"}
    ):
        _, relance_changed = _crm_schedule_relance(
            contact,
            "",
            source="calendly_appointment",
            actor_name="Calendly",
        )
        status_changed = _crm_sync_contact_calendly_status(
            data,
            contact,
            prefer_appointment=True,
        )
        if relance_changed and not status_changed:
            contact["updated_at"] = _crm_now()
        changed = changed or relance_changed or status_changed
    return changed


def _crm_calendly_set_owner(appointment, previous, contact):
    """A result entered against another person must never follow a moved appointment."""
    new_id = contact.get("id") if contact else None
    if previous and previous["id"] != new_id:
        appointment.pop("conversion_context", None)
        appointment.pop("historical_identity_contact_id", None)
    same_dossier = (contact and previous and _crm_calendly_verified_pair(appointment, contact)
                    and _crm_calendly_verified_pair(appointment, previous)
                    and (_crm_calendly_disqualified_duplicate(previous)
                         or _crm_course_root(previous) == _crm_course_root(contact)))
    if previous and previous["id"] != new_id and appointment.get("response_status") and not same_dossier:
        appointment.setdefault("identity_corrections", []).append({
            "previous_contact_id": previous["id"], "previous_response": appointment["response_status"],
            "response_at": appointment.get("response_status_updated_at"),
            "previous_outcome": appointment.get("enrollment_outcome", ""),
            "outcome_at": appointment.get("enrollment_outcome_at"), "corrected_at": _crm_now(),
        })
        appointment.update(response_status="", response_status_updated_at="", enrollment_outcome="")
        appointment.pop("enrollment_outcome_at", None)
    appointment["contact_id"] = new_id
    # Keep the original field name so older verified appointments remain readable.
    if contact and not appointment.get("identity_conflict") and _crm_calendly_verified_pair(appointment, contact):
        appointment["historical_identity_contact_id"] = new_id
    else:
        appointment.pop("historical_identity_contact_id", None)


def _crm_calendly_datetime_label(value):
    try:
        parsed = datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = pytz.UTC.localize(parsed)
        local = parsed.astimezone(pytz.timezone("Europe/Paris"))
        return local.strftime("%d/%m/%Y à %H:%M")
    except (TypeError, ValueError):
        return str(value or "Date non renseignée")


def _crm_calendly_cancellation_date(payload, now=None):
    """Return the cancellation day in Paris, preferring Calendly's timestamp."""
    cancellation = payload.get("cancellation") or {}
    raw_timestamp = (
        cancellation.get("created_at")
        if isinstance(cancellation, dict)
        else ""
    ) or payload.get("updated_at")
    paris = pytz.timezone("Europe/Paris")
    try:
        cancelled_at = datetime.datetime.fromisoformat(
            str(raw_timestamp or "").replace("Z", "+00:00")
        )
        if cancelled_at.tzinfo is None:
            cancelled_at = pytz.UTC.localize(cancelled_at)
        cancelled_at = cancelled_at.astimezone(paris)
    except (TypeError, ValueError):
        cancelled_at = now or datetime.datetime.now(paris)
        if cancelled_at.tzinfo is None:
            cancelled_at = paris.localize(cancelled_at)
        else:
            cancelled_at = cancelled_at.astimezone(paris)
    return cancelled_at.date().isoformat()


def _crm_calendly_booking_supersedes_active_relance(contact, appointment):
    """Return whether an existing booking is newer than the open follow-up.

    Full synchronizations replay appointments that may already be in the local
    cache.  Comparing creation timestamps repairs pre-existing inconsistent
    data without cancelling a follow-up deliberately created after booking.
    Missing or malformed timestamps are left untouched rather than risking
    destructive history changes.
    """
    def as_utc(value):
        parsed = datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed.astimezone(pytz.UTC) if parsed.tzinfo else pytz.UTC.localize(parsed)

    try:
        # A booking exists by its first CRM import, including if Calendly's
        # clock is ahead. A late import must not cancel an intervening follow-up.
        booked_at = min(as_utc(value) for value in (
            appointment.get("calendly_created_at"), appointment.get("created_at")) if value)
    except (TypeError, ValueError):
        return False

    _crm_ensure_relances(contact)
    for relance in contact.get("relances", []):
        if relance.get("status") != "scheduled":
            continue
        try:
            created_at = as_utc(relance.get("created_at"))
        except (TypeError, ValueError):
            continue
        # Equal second-resolution timestamps are ambiguous; preserving the
        # follow-up is safer than cancelling a potentially later manual action.
        if created_at < booked_at:
            return True
    return False


def _crm_calendly_same_invitee(previous, current):
    """Verify the identity before carrying a course over to a rescheduled invitation."""
    old_email = _crm_normalize_email(previous.get("invitee_email"))
    new_email = _crm_normalize_email(current.get("invitee_email"))
    if old_email and new_email:
        return old_email == new_email
    old_phone = _crm_normalize_phone(previous.get("invitee_phone"))
    return bool(old_phone and previous.get("callback_checked") and current.get("callback_checked")
                and old_phone == _crm_normalize_phone(current.get("invitee_phone")))


def _crm_upsert_calendly_appointment(
    data,
    payload,
    *,
    webhook_event="",
    source="webhook",
    contact_id=None,
    record_activity=True,
):
    scheduled_event = payload.get("scheduled_event") or {}
    invitee_uri = str(payload.get("uri") or "").strip()
    event_uri = str(payload.get("event") or scheduled_event.get("uri") or "").strip()
    email = str(payload.get("email") or "").strip()
    appointments = data.setdefault("crm_calendly_appointments", [])
    existing = next(
        (
            item for item in appointments
            if invitee_uri and item.get("invitee_uri") == invitee_uri
        ),
        None,
    )
    if not existing and event_uri and email:
        existing = next(
            (
                item for item in appointments
                if item.get("event_uri") == event_uri
                and _crm_normalize_email(item.get("invitee_email")) == _crm_normalize_email(email)
            ),
            None,
        )

    previous_status = existing.get("status") if existing else None
    tracking = payload.get("tracking") or {}
    previous_start = existing.get("start_time") if existing else None
    invitee_phone = _crm_calendly_payload_phone(payload)
    if (not invitee_phone and existing and existing.get("callback_checked")
            and "questions_and_answers" not in payload and "location" not in scheduled_event
            and (not email or _crm_normalize_email(email) == _crm_normalize_email(existing.get("invitee_email")))):
        # Some updates only carry the SMS reminder number. They do not replace
        # the callback already verified on this invitation.
        invitee_phone = existing.get("invitee_phone") or ""
    has_phone_fields = bool(invitee_phone) or "questions_and_answers" in payload or "text_reminder_number" in payload
    status = str(payload.get("status") or scheduled_event.get("status") or "active")
    if webhook_event == "invitee.canceled" or scheduled_event.get("status") == "canceled":
        status = "canceled"
    memberships = scheduled_event.get("event_memberships") or []
    host = memberships[0] if memberships else {}
    now = _crm_now()
    appointment = existing or {
        "id": str(uuid.uuid4()),
        "created_at": now,
    }
    if isinstance(tracking, dict) and tracking.get("utm_campaign") in ("ssiap2", "ssiap3"):
        appointment["booking_course"] = tracking["utm_campaign"]
    appointment.update({
        "invitee_uri": invitee_uri,
        "event_uri": event_uri,
        "event_type_uri": scheduled_event.get("event_type") or appointment.get("event_type_uri") or "",
        "name": scheduled_event.get("name") or appointment.get("name") or "Rendez-vous Calendly",
        "start_time": scheduled_event.get("start_time") or appointment.get("start_time") or "",
        "end_time": scheduled_event.get("end_time") or appointment.get("end_time") or "",
        "status": status,
        "invitee_name": payload.get("name") or appointment.get("invitee_name") or "",
        "invitee_email": email or appointment.get("invitee_email") or "",
        "invitee_phone": invitee_phone if has_phone_fields else appointment.get("invitee_phone") or "",
        "callback_checked": has_phone_fields or bool(appointment.get("callback_checked")),
        "invitee_timezone": payload.get("timezone") or appointment.get("invitee_timezone") or "",
        "host_name": host.get("user_name") or appointment.get("host_name") or "",
        "host_email": host.get("user_email") or appointment.get("host_email") or "",
        "location": scheduled_event.get("location") or appointment.get("location"),
        "cancel_url": payload.get("cancel_url") or appointment.get("cancel_url") or "",
        "reschedule_url": payload.get("reschedule_url") or appointment.get("reschedule_url") or "",
        "rescheduled": bool(payload.get("rescheduled")),
        "old_invitee": payload.get("old_invitee") or appointment.get("old_invitee"),
        "new_invitee": payload.get("new_invitee"),
        "cancellation": payload.get("cancellation"),
        "calendly_created_at": payload.get("created_at") or appointment.get("calendly_created_at") or "",
        "calendly_updated_at": payload.get("updated_at") or appointment.get("calendly_updated_at") or "",
        "source": source,
        "updated_at": now,
    })

    if not appointment.get("booking_course") and appointment["old_invitee"]:
        previous_invitation = next((row for row in appointments
                                    if row.get("invitee_uri") == appointment["old_invitee"]), None)
        if (previous_invitation and previous_invitation.get("booking_course") in ("ssiap2", "ssiap3")
                and not previous_invitation.get("identity_conflict")
                and _crm_calendly_same_invitee(previous_invitation, appointment)):
            appointment["booking_course"] = previous_invitation["booking_course"]

    previous_contact = _crm_contact(data, appointment.get("contact_id"))
    preferred = _crm_contact(data, contact_id) if contact_id else previous_contact
    contact, conflict = _crm_calendly_resolve_identity(data, appointment, preferred)
    if not contact and not conflict:
        contact = _crm_calendly_duplicate_booking_contact(data, appointment)
        if (not contact and preferred and not _crm_calendly_disqualified_duplicate(preferred)
                and _crm_calendly_name_match(preferred, appointment["invitee_name"]) is True):
            # Only an existing invitation or an explicit CRM booking establishes continuity.
            if preferred is previous_contact or source == "crm":
                contact = preferred
    appointment["identity_conflict"] = conflict
    if conflict:
        # An ambiguous import is not evidence that a recorded call belongs elsewhere.
        if not existing:
            appointment.update(contact_id=None)
            appointments.append(appointment)
        elif previous_contact:
            _crm_sync_contact_calendly_status(data, previous_contact)
        return appointment, None
    contact_created = False
    booking = appointment
    if previous_contact and _crm_calendly_name_match(previous_contact, appointment["invitee_name"]) is False:
        booking = dict(appointment, response_status="")
    if not contact and _crm_calendly_appointment_is_today_or_future(booking):
        contact = _crm_calendly_new_contact(data, payload, appointment)
        contact_created = contact is not None
    _crm_calendly_set_owner(appointment, previous_contact, contact)
    if previous_contact and previous_contact is not contact:
        _crm_sync_contact_calendly_status(data, previous_contact)
    inferred_formation, inferred_desp_type = _crm_calendly_formation(_crm_calendly_cached_payload(appointment))
    if contact and inferred_formation and not str(contact.get("formation") or "").strip():
        contact["formation"] = inferred_formation
        if inferred_desp_type:
            contact["desp_type"] = inferred_desp_type
    crm_call_conversion.remember_booking_facts(appointment, contact, now)

    if not existing:
        appointments.append(appointment)
    if contact_created:
        _crm_calendly_relink_appointments(data, contact)

    changed = (
        not existing
        or previous_status != appointment.get("status")
        or previous_start != appointment.get("start_time")
    )
    appointment_became_active = bool(
        contact
        and (contact.get("statut") or "Nouveaux")
        not in {"Converti", "Disqualifié"}
        and str(appointment.get("status") or "active").lower()
        not in {"canceled", "cancelled"}
        and (
            not existing
            or str(previous_status or "").lower() in {"canceled", "cancelled"}
            or previous_start != appointment.get("start_time")
            or _crm_calendly_booking_supersedes_active_relance(
                contact,
                appointment,
            )
        )
        and _crm_calendly_appointment_is_today_or_future(appointment)
    )
    relance_changed = False
    if appointment_became_active:
        _, relance_changed = _crm_schedule_relance(
            contact,
            "",
            source="calendly_appointment",
            actor_name="Calendly",
        )

    cancellation_relance_changed = False
    cancellation_has_active_replacement = False
    cancellation_automation_pending = bool(
        contact
        and webhook_event == "invitee.canceled"
        and not appointment.get("cancellation_followup_processed_at")
    )
    if cancellation_automation_pending:
        cancellation_has_active_replacement = any(
            item is not appointment
            and item.get("contact_id") == contact.get("id")
            and _crm_calendly_appointment_is_today_or_future(item)
            for item in appointments
        )
        if (
            not cancellation_has_active_replacement
            and (contact.get("statut") or "Nouveaux")
            not in {"Converti", "Disqualifié"}
        ):
            cancellation_date = _crm_calendly_cancellation_date(payload)
            _, cancellation_relance_changed = _crm_schedule_relance(
                contact,
                cancellation_date,
                source="calendly_cancellation",
                actor_name="Calendly",
                motif="Suite annulation du rendez-vous",
            )
            appointment["cancellation_followup_date"] = cancellation_date
        appointment["cancellation_followup_processed_at"] = now
        appointment["updated_at"] = now
        changed = True

    old_status = (contact.get("statut") or "Nouveaux") if contact else ""
    status_changed = bool(
        contact
        and _crm_sync_contact_calendly_status(
            data,
            contact,
            prefer_appointment=(
                appointment_became_active
                or cancellation_has_active_replacement
            ),
        )
    )
    pipeline_changed = (
        relance_changed
        or cancellation_relance_changed
        or status_changed
    )
    if (
        contact
        and pipeline_changed
        and record_activity
        and old_status != contact.get("statut")
    ):
        _crm_activity(
            contact,
            "statut",
            f"Statut : {contact['statut']}",
            f"Ancien statut : {old_status}",
        )
    if contact and record_activity and changed:
        if appointment.get("status") == "canceled":
            title = "Rendez-vous Calendly annulé"
        elif appointment.get("rescheduled") or appointment.get("old_invitee"):
            title = "Rendez-vous Calendly reprogrammé"
        else:
            title = "Rendez-vous Calendly planifié"
        detail = (
            f"{appointment.get('name') or 'Rendez-vous'} — "
            f"{_crm_calendly_datetime_label(appointment.get('start_time'))}"
        )
        _crm_activity(contact, "calendly", title, detail)
    if contact and (pipeline_changed or (record_activity and changed)):
        contact["updated_at"] = now
    return appointment, contact


def _crm_calendly_appointment_is_today_or_future(appointment, now=None):
    """Return whether a non-cancelled appointment is on/after today in Paris."""
    if str(appointment.get("status") or "active").lower() in {"canceled", "cancelled"}:
        return False
    if str(appointment.get("response_status") or "").lower() == "no_answer":
        return False
    start_time = str(appointment.get("start_time") or "").strip()
    if not start_time:
        return False
    try:
        appointment_at = datetime.datetime.fromisoformat(
            start_time.replace("Z", "+00:00")
        )
    except (TypeError, ValueError):
        return False

    paris = pytz.timezone("Europe/Paris")
    if appointment_at.tzinfo is None:
        appointment_at = paris.localize(appointment_at)
    else:
        appointment_at = appointment_at.astimezone(paris)

    reference = now or datetime.datetime.now(paris)
    if reference.tzinfo is None:
        reference = paris.localize(reference)
    else:
        reference = reference.astimezone(paris)
    return appointment_at.date() >= reference.date()


def _crm_sync_contact_calendly_status(
        data, contact, now=None, *, prefer_appointment=False, appointments=None):
    """Align the pipeline with current/future appointments and open follow-ups.

    The appointment rule is deliberately based on the calendar day in Paris:
    an appointment earlier today remains visible, but one from a previous day
    does not. Final statuses always win. The ingest path cancels the follow-ups
    that existed when a booking becomes active; this reconciler never repeats
    that side effect on later reads or synchronizations. Later follow-ups keep
    their historical priority unless the appointment has just become active.
    An appointment marked ``no_answer`` no longer wins over its J+2 follow-up. A stale
    ``RDV programmé`` without an eligible appointment or follow-up is repaired
    to ``En cours``.
    """
    candidates = (data.get("crm_calendly_appointments", [])
                  if appointments is None else appointments)
    has_active_appointment = any(
        item.get("contact_id") == contact.get("id")
        and _crm_calendly_appointment_is_today_or_future(item, now)
        and _crm_calendly_display_owner(item, contact)
        for item in candidates
    )
    current_status = contact.get("statut") or "Nouveaux"
    if current_status in {"Disqualifié", "Converti"}:
        return False
    if has_active_appointment:
        if (
            current_status == "RDV programmé"
            or (current_status == "A relancer" and not prefer_appointment)
        ):
            return False
        next_status = "RDV programmé"
    elif contact.get("relance_date"):
        if current_status == "A relancer":
            return False
        next_status = "A relancer"
    elif current_status == "RDV programmé":
        next_status = "En cours"
    else:
        return False
    contact["statut"] = next_status
    contact["updated_at"] = _crm_now()
    return True


def _crm_calendly_fetch_contact_appointments(data, contact):
    """Fetch the events Calendly associates with this contact.

    The e-mail entered in Calendly is not necessarily the one collected by the
    secretary (a shared/company address is sometimes used).  Try Calendly's
    efficient e-mail filter first, then fall back to the phone number contained
    in the invitee answers when it did not find anything.
    """
    email = _crm_normalize_email(contact.get("mail"))
    phone = _crm_normalize_phone(contact.get("telephone"))
    if not email and not phone:
        return [], {"method": "phone_cache", "processed_events": 0}

    def matches_invitee(invitee, event):
        callback = _crm_calendly_payload_phone(dict(invitee, scheduled_event=event))
        same_email = bool(email and _crm_normalize_email(invitee.get("email")) == email)
        same_phone = bool(phone and _crm_normalize_phone(callback) == phone)
        return (same_email and same_phone) or (
            (same_email or same_phone) and _crm_calendly_name_match(contact, invitee.get("name")) is not False)

    context = _calendly_context_from_data(data)
    params = {
        "count": 100,
        "sort": "start_time:desc",
    }
    if email:
        params["invitee_email"] = email
    if context.get("scope") == "user":
        params["user"] = context["user"]
    else:
        params["organization"] = context["organization"]

    scheduled_events = _calendly_paginated_collection(
        "/scheduled_events",
        params=params,
        max_pages=100,
    )
    payloads = []
    for scheduled_event in scheduled_events:
        event_uuid = _calendly_resource_uuid(
            scheduled_event.get("uri"),
            "scheduled_events",
        )
        if not event_uuid:
            continue
        invitee_params = {"count": 100}
        if email:
            invitee_params["email"] = email
        invitees = _calendly_paginated_collection(
            f"/scheduled_events/{event_uuid}/invitees",
            params=invitee_params,
            max_pages=100,
        )
        for invitee in invitees:
            if matches_invitee(invitee, scheduled_event):
                payloads.append({**invitee, "scheduled_event": scheduled_event})

    # An e-mail-filtered query cannot return a booking made with a different
    # address.  Scan the active events only when needed and identify the
    # invitee by the telephone answer collected by Calendly.
    matched_by_phone = False
    if not payloads and phone and email:
        phone_params = {
            "count": 100,
            "sort": "start_time:asc",
            "status": "active",
            "min_start_time": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        }
        if context.get("scope") == "user":
            phone_params["user"] = context["user"]
        else:
            phone_params["organization"] = context["organization"]
        phone_events = _calendly_paginated_collection(
            "/scheduled_events", params=phone_params, max_pages=100
        )
        for scheduled_event in phone_events:
            event_uuid = _calendly_resource_uuid(scheduled_event.get("uri"), "scheduled_events")
            if not event_uuid:
                continue
            invitees = _calendly_paginated_collection(
                f"/scheduled_events/{event_uuid}/invitees",
                params={"count": 100},
                max_pages=100,
            )
            for invitee in invitees:
                if matches_invitee(invitee, scheduled_event):
                    payloads.append({**invitee, "scheduled_event": scheduled_event})
                    matched_by_phone = True
    return payloads, {
        "method": "phone" if matched_by_phone or not email else "email",
        "processed_events": len(scheduled_events),
    }


def _calendly_phone_number(value):
    raw = str(value or "").strip()
    if not raw:
        return ""
    digits = re.sub(r"\D", "", raw)
    if digits.startswith("00"):
        digits = digits[2:]
    if len(digits) == 10 and digits.startswith("0"):
        digits = f"33{digits[1:]}"
    if re.fullmatch(r"330[1-9]\d{8}", digits):
        digits = "33" + digits[3:]
    if digits.startswith("33") or raw.startswith(("+", "00")):
        normalized = f"+{digits}"
        if re.fullmatch(r"\+[1-9]\d{7,14}", normalized):
            return normalized
    return ""


def _calendly_booking_location(event_type, requested_location, contact):
    locations = event_type.get("locations") or []
    if not locations:
        return None
    requested_location = requested_location if isinstance(requested_location, dict) else {}
    requested_kind = str(requested_location.get("kind") or "").strip()
    selected = next(
        (location for location in locations if location.get("kind") == requested_kind),
        locations[0],
    )
    kind = selected.get("kind")
    if not kind:
        return None
    if kind == "outbound_call":
        phone = _calendly_phone_number(
            requested_location.get("location") or contact.get("telephone")
        )
        if not phone:
            raise ValueError("Le numéro de téléphone est requis pour ce type de rendez-vous.")
        return {"kind": kind, "location": phone}
    if kind == "ask_invitee":
        location_value = str(requested_location.get("location") or "").strip()
        if not location_value:
            raise ValueError("Renseignez le lieu ou le moyen de contact du rendez-vous.")
        return {"kind": kind, "location": location_value}
    if kind in {"physical", "custom"}:
        location_value = str(selected.get("location") or requested_location.get("location") or "").strip()
        if not location_value:
            raise ValueError("Ce type de rendez-vous ne contient aucun lieu utilisable.")
        return {"kind": kind, "location": location_value}
    return {"kind": kind}


def _calendly_question_answers(event_type, submitted_answers):
    submitted_answers = submitted_answers if isinstance(submitted_answers, dict) else {}
    answers = []
    text_reminder_number = ""
    for question in event_type.get("custom_questions") or []:
        if not question.get("enabled"):
            continue
        position = question.get("position")
        value = submitted_answers.get(str(position), submitted_answers.get(position, ""))
        if isinstance(value, list):
            value = "\n".join(str(item).strip() for item in value if str(item).strip())
        value = str(value or "").strip()
        if question.get("required") and not value:
            raise ValueError(f"Répondez à la question obligatoire : {question.get('name')}.")
        if value and question.get("type") == "phone_number":
            normalized_phone = _calendly_phone_number(value)
            if not normalized_phone:
                raise ValueError(
                    f"Le numéro saisi pour la question « {question.get('name')} » est invalide."
                )
            value = normalized_phone
            if not text_reminder_number:
                text_reminder_number = normalized_phone
        if value:
            answers.append({
                "question": question.get("name"),
                "answer": value,
                "position": position,
            })
    return answers, text_reminder_number


def _calendly_signature_is_valid(raw_body, signature_header):
    signing_key = _calendly_signing_key()
    if not signing_key or not signature_header:
        return False
    parts = {}
    for item in signature_header.split(","):
        key, separator, value = item.strip().partition("=")
        if separator:
            parts[key] = value
    timestamp = parts.get("t")
    signature = parts.get("v1")
    if not timestamp or not signature:
        return False
    try:
        if abs(time.time() - int(timestamp)) > 300:
            return False
    except ValueError:
        return False
    signed_payload = timestamp.encode("utf-8") + b"." + raw_body
    expected = hmac.new(
        signing_key.encode("utf-8"),
        signed_payload,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected, signature)


def _crm_now():
    return datetime.datetime.now(pytz.timezone("Europe/Paris")).isoformat(timespec="seconds")


def _crm_format_first_name(value):
    """Normalise un prénom tout en conservant les séparateurs composés."""
    text = str(value or "").strip().lower()
    return re.sub(r"(^|[\s'-])([a-zà-öø-ÿ])",
                  lambda match: match.group(1) + match.group(2).upper(), text)


def _crm_format_last_name(value):
    """Affiche systématiquement les noms de famille en capitales."""
    return str(value or "").strip().upper()


def _crm_contact(data, contact_id):
    return next((c for c in data["crm_contacts"] if c.get("id") == contact_id), None)


def _crm_backfill_information_request_answers(contact):
    """Restore regulatory answers omitted from older information-form leads."""
    form = contact.get("formulaire")
    if contact.get("source") != "demande_infos_formations" or not isinstance(form, dict):
        return False
    changed = False
    for key in ("garde_vue", "titre_sejour"):
        value = str(form.get(key) or "").strip()
        if value and not str(contact.get(key) or "").strip():
            contact[key] = value
            changed = True
    return changed


CRM_GOOGLE_ADS_ORIGIN = "Google Ads"
CRM_GOOGLE_ADS_IDENTIFIER_KEYS = ("gclid", "wbraid", "gbraid")
CRM_GOOGLE_ADS_TRACKING_KEYS = (
    *CRM_GOOGLE_ADS_IDENTIFIER_KEYS,
    "gad_source",
    "gad_campaignid",
    "utm_source",
    "utm_medium",
    "utm_campaign",
)


def _crm_google_ads_tracking_fields(fields):
    """Normalize the Google Ads parameters accepted from public forms."""
    source = fields or {}
    return {
        key: str(source.get(key) or "").strip()[:512]
        for key in CRM_GOOGLE_ADS_TRACKING_KEYS
    }


def _crm_information_request_google_ads_identifier(fields):
    """Return the first Google click identifier and its type."""
    normalized = _crm_google_ads_tracking_fields(fields)
    for key in CRM_GOOGLE_ADS_IDENTIFIER_KEYS:
        if normalized[key]:
            return key.upper(), normalized[key]
    return "", ""


def _crm_information_request_gclid(fields):
    """Return the Google click identifier captured by the public form."""
    return _crm_google_ads_tracking_fields(fields)["gclid"]


def _crm_information_request_is_google_ads(fields):
    """Detect paid Google traffic even when iOS uses WBRAID/GBRAID."""
    normalized = _crm_google_ads_tracking_fields(fields)
    if any(normalized[key] for key in CRM_GOOGLE_ADS_IDENTIFIER_KEYS):
        return True
    if normalized["gad_source"] == "1" or normalized["gad_campaignid"]:
        return True
    source = normalized["utm_source"].casefold().replace(" ", "_")
    medium = normalized["utm_medium"].casefold().replace(" ", "_")
    return source in {"google", "google_ads", "googleads", "adwords"} and medium in {
        "cpc", "ppc", "paid", "paid_search", "paidsearch",
    }


CRM_ORIGIN_SOURCE_LABELS = {
    "assistant-secretariat": "Secrétariat",
    "assistant_secretariat": "Secrétariat",
    "simulateur_vae_desp": "Simulateur VAE",
    "simulateur-eligibilite-vae-desp": "Simulateur VAE",
    "wedof_cpf": "Mon Compte Formation",
    "demande_formulaire_abandonne": "Formulaire abandonné",
}


def _crm_origin_key(value):
    """Return an accent-insensitive key used to deduplicate CRM origins."""
    normalized = unicodedata.normalize("NFKD", str(value or "").strip())
    normalized = "".join(
        character for character in normalized
        if not unicodedata.combining(character)
    )
    return re.sub(r"[^a-z0-9]+", " ", normalized.casefold()).strip()


def _crm_canonical_origin(value):
    """Map persisted labels and technical sources to the CRM's visible origins."""
    raw = str(value or "").strip()
    key = _crm_origin_key(raw)
    if not key:
        return ""
    if raw in CRM_ORIGIN_SOURCE_LABELS:
        return CRM_ORIGIN_SOURCE_LABELS[raw]
    if key in {"meta", "facebook", "instagram"} or key.startswith("meta "):
        return "META"
    if "google" in key or key in {"adwords", "googleads"}:
        return "Google Ads"
    if "wedof" in key or "compte formation" in key or key == "cpf":
        return "Mon Compte Formation"
    if "simulateur" in key and "vae" in key:
        return "Simulateur VAE"
    if "secretariat" in key:
        return "Secrétariat"
    if "bouche" in key and "oreille" in key:
        return "Bouche à oreilles"
    if key in {"site", "site web", "site internet", "demande infos formations"}:
        return "Site internet"
    if "formulaire" in key and "abandon" in key:
        return "Formulaire abandonné"
    if key == "ajout manuel":
        return "Ajout manuel"
    if key == "calendly":
        return "Calendly"
    if key == "poei":
        return "POEI"
    return raw


def _crm_record_origin(contact, origin, *, source="", external_id="",
                       context=None, date=None, make_primary=False):
    """Persist one distinct origin while keeping the first detected as primary."""
    if not isinstance(contact, dict):
        return False
    canonical = _crm_canonical_origin(origin)
    if not canonical:
        return False
    before_origin = contact.get("origine")
    before_history = copy.deepcopy(contact.get("source_history"))
    history = contact.get("source_history")
    if not isinstance(history, list):
        history = []
    history = [item for item in history if isinstance(item, dict)]

    current_primary = _crm_canonical_origin(contact.get("origine"))
    if make_primary or not current_primary:
        current_primary = canonical
        contact["origine"] = canonical

    def origin_for(item):
        return _crm_canonical_origin(item.get("origin") or item.get("origine"))

    def build_entry(label, *, entry_source="", entry_external_id="",
                    entry_context=None, entry_date=None):
        details = entry_context if isinstance(entry_context, dict) else {}
        return {
            "origin": label,
            "source": str(entry_source or details.get("source") or "").strip(),
            "external_id": str(
                entry_external_id or details.get("external_id") or ""
            ).strip(),
            "campaign": str(
                details.get("campaign") or details.get("campaign_name") or ""
            ).strip(),
            "ad": str(details.get("ad") or details.get("ad_name") or "").strip(),
            "form": str(
                details.get("form") or details.get("form_name") or ""
            ).strip(),
            "date": (
                entry_date or details.get("date") or details.get("received_at")
                or contact.get("created_at") or _crm_now()
            ),
        }

    # Historical imports and repeated webhooks may contain several entries
    # for the same visible origin. Collapse them while retaining the earliest
    # position and enriching it with any context found later.
    deduplicated = []
    by_origin = {}
    for item in history:
        item_origin = origin_for(item)
        marker = _crm_origin_key(item_origin)
        if not marker:
            continue
        if marker not in by_origin:
            item["origin"] = item_origin
            by_origin[marker] = item
            deduplicated.append(item)
            continue
        existing = by_origin[marker]
        for key in ("source", "external_id", "campaign", "ad", "form", "date"):
            if not existing.get(key) and item.get(key):
                existing[key] = item[key]
    history = deduplicated

    primary_index = next(
        (index for index, item in enumerate(history)
         if _crm_origin_key(origin_for(item)) == _crm_origin_key(current_primary)),
        None,
    )
    if primary_index is None:
        history.insert(0, build_entry(
            current_primary,
            entry_source=contact.get("source"),
            entry_context=contact.get("meta_source"),
            entry_date=contact.get("created_at"),
        ))
    elif primary_index:
        history.insert(0, history.pop(primary_index))
    history[0]["origin"] = current_primary

    canonical_index = next(
        (index for index, item in enumerate(history)
         if _crm_origin_key(origin_for(item)) == _crm_origin_key(canonical)),
        None,
    )
    if canonical_index is None:
        history.append(build_entry(
            canonical,
            entry_source=source,
            entry_external_id=external_id,
            entry_context=context,
            entry_date=date,
        ))
    else:
        entry = history[canonical_index]
        entry["origin"] = canonical
        details = context if isinstance(context, dict) else {}
        updates = {
            "source": source or details.get("source"),
            "external_id": external_id or details.get("external_id"),
            "campaign": details.get("campaign") or details.get("campaign_name"),
            "ad": details.get("ad") or details.get("ad_name"),
            "form": details.get("form") or details.get("form_name"),
            "date": date or details.get("date") or details.get("received_at"),
        }
        for key, value in updates.items():
            if value and not entry.get(key):
                entry[key] = str(value).strip() if key != "date" else value

    if make_primary:
        promoted_index = next(
            index for index, item in enumerate(history)
            if _crm_origin_key(origin_for(item)) == _crm_origin_key(canonical)
        )
        if promoted_index:
            history.insert(0, history.pop(promoted_index))
        contact["origine"] = canonical
    contact["source_history"] = history
    return (
        contact.get("origine") != before_origin
        or contact.get("source_history") != before_history
    )


def _crm_information_request_origin(fields):
    """Resolve the CRM origin without misclassifying secretariat submissions."""
    if str((fields or {}).get("source_secretariat") or "") == "1":
        return "Secrétariat"
    return CRM_GOOGLE_ADS_ORIGIN if _crm_information_request_is_google_ads(fields) else "Site internet"


def _crm_apply_information_request_attribution(contact, fields):
    """Persist Google Ads metadata without replacing an earlier primary origin."""
    if not isinstance(fields, dict):
        return False
    if (
        str(fields.get("source_secretariat") or "") == "1"
        or not _crm_information_request_is_google_ads(fields)
    ):
        return False

    normalized = _crm_google_ads_tracking_fields(fields)
    identifier_type, identifier = _crm_information_request_google_ads_identifier(fields)
    changed = False
    for key in CRM_GOOGLE_ADS_IDENTIFIER_KEYS:
        if normalized[key] and contact.get(key) != normalized[key]:
            contact[key] = normalized[key]
            changed = True
    if identifier and contact.get("google_ads_identifier") != identifier:
        contact["google_ads_identifier"] = identifier
        changed = True
    if identifier_type and contact.get("google_ads_identifier_type") != identifier_type:
        contact["google_ads_identifier_type"] = identifier_type
        changed = True

    # Old information-request records sometimes stored "Site internet" even
    # though their original payload already contained a Google Ads identifier.
    # Repair only that single-origin legacy case; on a reconciled contact Google
    # Ads is appended as a secondary origin and never promoted.
    existing_origins = {
        _crm_origin_key(_crm_canonical_origin(item.get("origin")))
        for item in contact.get("source_history", [])
        if isinstance(item, dict) and item.get("origin")
    }
    legacy_primary_repair = (
        contact.get("source") == "demande_infos_formations"
        and _crm_canonical_origin(contact.get("origine")) == "Site internet"
        and existing_origins.issubset({_crm_origin_key("Site internet")})
    )
    context = {
        "campaign": normalized.get("utm_campaign", ""),
        "ad": normalized.get("utm_content", ""),
        "form": str(fields.get("form_name") or fields.get("form") or "").strip(),
    }
    if _crm_record_origin(
        contact,
        CRM_GOOGLE_ADS_ORIGIN,
        source="demande_infos_formations",
        external_id=contact.get("source_demande_id", ""),
        context=context,
        make_primary=legacy_primary_repair,
    ):
        changed = True
    if changed:
        contact["updated_at"] = _crm_now()
    return changed


def _crm_backfill_information_request_attribution(contact):
    """Repair contacts created before GCLID was promoted to a first-class field."""
    form = contact.get("formulaire")
    if contact.get("source") != "demande_infos_formations" or not isinstance(form, dict):
        return False
    return _crm_apply_information_request_attribution(contact, form)


def _crm_contact_response(contact, data=None, regulatory_snapshot=None,
                          funding_status=None):
    _crm_backfill_information_request_answers(contact)
    _crm_backfill_information_request_attribution(contact)
    _crm_ensure_relances(contact)
    response = dict(contact)
    response.setdefault("reste_a_charge_perso", "")
    response.setdefault("cpf_palier", "")
    response.setdefault("montant_accorde_ft", "")
    response.setdefault("cnaps_nub", "")
    response.setdefault("cnaps_card_validity", None)
    response.setdefault("cnaps_birth_year", "")
    if not response.get("financement_perso_possible"):
        response["financement_perso_possible"] = str(
            contact.get("refus_ft_perso") or ""
        )
    response.setdefault("qualification_flag", "")
    response.setdefault("appel_whatsapp", False)
    # Le statut Intégrale EDOF est calculé une seule fois pour toute la liste des contacts
    # puis injecté ici. Ne jamais relire toute la base Intégrale EDOF depuis cette fonction :
    # elle est appelée une fois par piste et transformerait la requête en N × M.
    if (funding_status
            and contact.get("statut_demande_financement_ft_source")
            != CRM_MANUAL_STATUS_SOURCE):
        response["statut_demande_financement_ft"] = funding_status
    snapshot = regulatory_snapshot
    if snapshot is None and data is not None:
        snapshot = data.get("crm_cnaps_scoring_snapshots", {}).get(str(contact.get("id")))
    response["integration_score"] = calculate_candidate_integration_score(response, snapshot)
    return response


def _crm_contact_detail_response(contact, data=None, regulatory_snapshot=None,
                                 funding_status=None):
    """Build the interactive sheet without embedding historical HTML bodies."""
    response = _crm_contact_response(
        contact,
        data,
        regulatory_snapshot=regulatory_snapshot,
        funding_status=funding_status,
    )
    # The original public form may contain a large technical/raw payload. Its
    # useful answers are already promoted to first-class CRM fields.
    response.pop("formulaire", None)
    compact_activities = []
    for raw_activity in response.get("activities", []):
        if not isinstance(raw_activity, dict):
            continue
        activity = {
            key: value for key, value in raw_activity.items() if key != "preview"
        }
        if raw_activity.get("preview"):
            activity["has_preview"] = True
        compact_activities.append(activity)
    response["activities"] = compact_activities
    response["activity_count"] = len(compact_activities)
    return response


def _crm_activity(
        contact, kind, title, detail="", preview="", author_name=None):
    if not author_name:
        try:
            author_name = (current_user() or {}).get(
                "name", "Équipe Intégrale"
            )
        except RuntimeError:
            # Les synchronisations Intégrale EDOF s'exécutent aussi hors requête Flask.
            author_name = "Équipe Intégrale"
    contact.setdefault("activities", []).insert(0, {
        "id": str(uuid.uuid4()), "date": _crm_now(), "kind": kind,
        "title": title, "detail": detail, "preview": preview,
        "author": author_name,
    })


def _crm_contact_for_quote_email(data, quote):
    """Return the only CRM contact that can safely be linked to this quote."""
    contacts = [
        contact for contact in data.get("crm_contacts", [])
        if isinstance(contact, dict)
    ]
    quote_id = str(quote.get("id") or "").strip()
    linked = [
        contact for contact in contacts
        if quote_id and str(contact.get("source_devis_id") or "").strip() == quote_id
    ]
    if len(linked) == 1:
        return linked[0]
    if linked:
        return None

    email = _crm_normalize_email(quote.get("mail"))
    phone = _crm_normalize_phone(quote.get("telephone"))
    matches = [
        contact for contact in contacts
        if (
            email and _crm_normalize_email(contact.get("mail")) == email
        ) or (
            phone and _crm_normalize_phone(contact.get("telephone")) == phone
        )
    ]
    if len(matches) != 1 or not _crm_names_compatible(matches[0], quote):
        return None
    return matches[0]


def _crm_record_quote_email_sent(data, quote, subject, html_body):
    """Append a successful quote delivery to the matching CRM activity journal."""
    contact = _crm_contact_for_quote_email(data, quote)
    if not contact:
        return False
    detail = "\n".join(filter(None, (
        f"Objet : {str(subject or '').strip()}",
        f"Destinataire : {str(quote.get('mail') or '').strip()}",
    )))
    _crm_activity(
        contact, "email", "E-mail « Devis détaillé » envoyé",
        detail, html_body,
    )
    activity = contact["activities"][0]
    activity["source_devis_id"] = str(quote.get("id") or "").strip()
    contact["updated_at"] = activity["date"]
    return True


def _crm_edit_call_activity(activity, detail):
    """Update a call note while retaining every previous text as an audit trail."""
    normalized = str(detail or "").strip()
    if not normalized:
        raise ValueError("Le compte-rendu de l’appel est requis")
    if activity.get("kind") != "appel":
        return False, "invalid_kind"
    previous = str(activity.get("detail") or "").strip()
    if previous == normalized:
        return False, "unchanged"
    now = _crm_now()
    editor = (current_user() or {}).get("name", "Équipe Intégrale")
    edits = activity.get("edits")
    if not isinstance(edits, list):
        edits = []
        activity["edits"] = edits
    edits.insert(0, {
        "detail": previous,
        "edited_at": now,
        "edited_by": editor,
    })
    activity.update({
        "detail": normalized,
        "edited_at": now,
        "edited_by": editor,
    })
    return True, "updated"


CRM_RELANCE_STATUSES = {"scheduled", "answered", "no_answer", "reprogrammed", "cancelled"}
CRM_RELANCE_MOTIF_MAX_LENGTH = 160
CRM_RELANCE_CLOSURES = (
    (datetime.date(2026, 12, 24), datetime.date(2027, 1, 3)),
)
CRM_RELANCE_UNAVAILABLE_MESSAGE = (
    "Les relances ne peuvent pas être programmées le week-end, un jour férié "
    "ou pendant la fermeture du 24 décembre 2026 au 3 janvier 2027."
)


def _crm_easter_sunday(year):
    """Return Easter Sunday for the Gregorian calendar."""
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    month_correction = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * month_correction) // 451
    month = (h + month_correction - 7 * m + 114) // 31
    day = ((h + month_correction - 7 * m + 114) % 31) + 1
    return datetime.date(year, month, day)


def _crm_french_public_holidays(year):
    """Return national French public holidays for the requested year."""
    easter = _crm_easter_sunday(year)
    return {
        datetime.date(year, 1, 1),
        datetime.date(year, 5, 1),
        datetime.date(year, 5, 8),
        datetime.date(year, 7, 14),
        datetime.date(year, 8, 15),
        datetime.date(year, 11, 1),
        datetime.date(year, 11, 11),
        datetime.date(year, 12, 25),
        easter + datetime.timedelta(days=1),
        easter + datetime.timedelta(days=39),
        easter + datetime.timedelta(days=50),
    }


def _crm_relance_date_is_unavailable(value):
    """Return whether a new follow-up cannot be scheduled on this date."""
    return (
        value.weekday() >= 5
        or value in _crm_french_public_holidays(value.year)
        or any(start <= value <= end for start, end in CRM_RELANCE_CLOSURES)
    )


def _crm_relance_date(value, *, weekdays_only=False):
    """Return a normalized ISO date or raise a user-facing validation error."""
    normalized = str(value or "").strip()
    if not normalized:
        return ""
    try:
        parsed = datetime.date.fromisoformat(normalized)
    except ValueError as exc:
        raise ValueError("La date de relance est invalide.") from exc
    if weekdays_only and _crm_relance_date_is_unavailable(parsed):
        raise ValueError(CRM_RELANCE_UNAVAILABLE_MESSAGE)
    return normalized


def _crm_relance_motif(value):
    """Return a compact user-facing relance reason or reject oversized input."""
    normalized = " ".join(str(value or "").split())
    if len(normalized) > CRM_RELANCE_MOTIF_MAX_LENGTH:
        raise ValueError(
            "Le motif de relance ne peut pas dépasser "
            f"{CRM_RELANCE_MOTIF_MAX_LENGTH} caractères."
        )
    return normalized


def _crm_refresh_relance_date(contact):
    """Keep the historical scalar field aligned with the next open follow-up."""
    scheduled_dates = [
        str(item.get("scheduled_date") or "")
        for item in contact.get("relances", [])
        if isinstance(item, dict) and item.get("status") == "scheduled"
        and str(item.get("scheduled_date") or "")
    ]
    next_date = min(scheduled_dates) if scheduled_dates else ""
    changed = str(contact.get("relance_date") or "") != next_date
    contact["relance_date"] = next_date
    return changed


def _crm_ensure_relances(contact):
    """Migrate the legacy ``relance_date`` field to an auditable relance list."""
    changed = False
    raw_relances = contact.get("relances")
    if not isinstance(raw_relances, list):
        raw_relances = []
        changed = True

    normalized = []
    cancelled_dates = set()
    seen_ids = set()
    for raw in raw_relances:
        if not isinstance(raw, dict):
            changed = True
            continue
        item = dict(raw)
        relance_id = str(item.get("id") or "").strip()
        if not relance_id or relance_id in seen_ids:
            relance_id = str(uuid.uuid4())
            item["id"] = relance_id
            changed = True
        seen_ids.add(relance_id)
        status = str(item.get("status") or "scheduled").strip()
        if status not in CRM_RELANCE_STATUSES:
            status = "scheduled"
            item["status"] = status
            changed = True
        if status == "cancelled":
            # Une annulation est une suppression métier : les anciennes traces
            # créées par le flux historique ne doivent plus être exposées ni
            # comptées comme des relances.
            try:
                cancelled_date = _crm_relance_date(item.get("scheduled_date"))
            except ValueError:
                cancelled_date = ""
            if cancelled_date:
                cancelled_dates.add(cancelled_date)
            changed = True
            continue
        try:
            scheduled_date = _crm_relance_date(item.get("scheduled_date"))
        except ValueError:
            scheduled_date = ""
        if item.get("scheduled_date") != scheduled_date:
            item["scheduled_date"] = scheduled_date
            changed = True
        if "motif" in item:
            # Les données historiques restent lisibles même si elles ont été
            # écrites avant l'ajout de la validation côté API.
            motif = " ".join(str(item.get("motif") or "").split())[
                :CRM_RELANCE_MOTIF_MAX_LENGTH
            ]
            if item.get("motif") != motif:
                item["motif"] = motif
                changed = True
        if "created_at" not in item:
            item["created_at"] = contact.get("updated_at") or contact.get("created_at") or _crm_now()
            changed = True
        if "created_by" not in item:
            item["created_by"] = "Équipe Intégrale"
            changed = True
        normalized.append(item)

    if contact.get("relances") != normalized:
        changed = True
    contact["relances"] = normalized

    try:
        legacy_date = _crm_relance_date(contact.get("relance_date"))
    except ValueError:
        legacy_date = ""
        contact["relance_date"] = ""
        changed = True
    if legacy_date and legacy_date not in cancelled_dates and not any(
        item.get("status") == "scheduled" and item.get("scheduled_date") == legacy_date
        for item in normalized
    ):
        normalized.insert(0, {
            "id": str(uuid.uuid4()),
            "scheduled_date": legacy_date,
            "status": "scheduled",
            "created_at": contact.get("updated_at") or contact.get("created_at") or _crm_now(),
            "created_by": "Historique CRM",
            "source": "legacy",
        })
        changed = True

    active = [
        (index, item) for index, item in enumerate(normalized)
        if item.get("status") == "scheduled"
    ]
    if len(active) > 1:
        dated = [
            (index, item) for index, item in active
            if item.get("scheduled_date")
        ]
        _, nearest = min(
            dated or active,
            key=lambda entry: (entry[1].get("scheduled_date") or "", entry[0]),
        )
        completed_at = _crm_now()
        for _, item in active:
            if item is nearest:
                continue
            item.update({
                "status": "reprogrammed",
                "completed_at": completed_at,
                "completed_by": "Automatisation CRM",
            })
        changed = True

    if _crm_refresh_relance_date(contact):
        changed = True
    return changed


def _crm_schedule_relance(
        contact, scheduled_date, *, source="manual", parent_relance_id=None,
        actor_name=None, motif=None):
    """Schedule or remove open actions while preserving completed attempts."""
    scheduled_date = _crm_relance_date(scheduled_date)
    if not scheduled_date:
        # L'annulation explicite doit supprimer toutes les relances qui étaient
        # encore ouvertes avant que le normaliseur n'historise les doublons.
        raw_relances = contact.get("relances")
        changed = not isinstance(raw_relances, list)
        if not isinstance(raw_relances, list):
            raw_relances = []
        remaining = [
            item for item in raw_relances
            if not (
                isinstance(item, dict)
                and str(item.get("status") or "scheduled").strip()
                == "scheduled"
            )
        ]
        if remaining != raw_relances:
            changed = True
        contact["relances"] = remaining
        if str(contact.get("relance_date") or "").strip():
            contact["relance_date"] = ""
            changed = True
        if _crm_ensure_relances(contact):
            changed = True
        return None, changed

    normalized_motif = None if motif is None else _crm_relance_motif(motif)
    changed = _crm_ensure_relances(contact)
    now = _crm_now()
    actor_name = actor_name or (current_user() or {}).get(
        "name", "Équipe Intégrale"
    )
    active = [
        item for item in contact["relances"]
        if item.get("status") == "scheduled"
    ]

    same = next((item for item in active if item.get("scheduled_date") == scheduled_date), None)
    for item in active:
        if item is same:
            continue
        item.update({
            "status": "reprogrammed",
            "completed_at": now,
            "completed_by": actor_name,
        })
        changed = True

    if same is None:
        same = {
            "id": str(uuid.uuid4()),
            "scheduled_date": scheduled_date,
            "status": "scheduled",
            "created_at": now,
            "created_by": actor_name,
            "source": source,
        }
        if normalized_motif:
            same["motif"] = normalized_motif
        if parent_relance_id:
            same["parent_relance_id"] = parent_relance_id
        contact["relances"].insert(0, same)
        changed = True
    elif normalized_motif is not None and same.get("motif", "") != normalized_motif:
        if normalized_motif:
            same["motif"] = normalized_motif
        else:
            same.pop("motif", None)
        changed = True

    if _crm_refresh_relance_date(contact):
        changed = True
    return same, changed


def _crm_schedule_ft_refusal_relance(
        contact, *, source, stable_id="", now=None):
    """Planifie la relance ouvrée suivant un nouveau refus France Travail."""
    if (excludes_france_travail(contact)
            or contact.get("statut") in {"Converti", "Disqualifié"}):
        return None, False

    paris = pytz.timezone("Europe/Paris")
    current = now or datetime.datetime.now(paris)
    if current.tzinfo is None:
        current = paris.localize(current)
    else:
        current = current.astimezone(paris)
    scheduled_day = current.date()
    if scheduled_day.weekday() >= 5:
        scheduled_day += datetime.timedelta(days=7 - scheduled_day.weekday())
    scheduled_date = scheduled_day.isoformat()
    actor_name = "France Travail" if source == "wedof_ft_refusal" else None
    planned, changed = _crm_schedule_relance(
        contact,
        scheduled_date,
        source=source,
        actor_name=actor_name,
        motif="Suite refus FT",
    )

    metadata = {
        "funding_refusal_source": source,
    }
    if stable_id:
        metadata["source_wedof_folder_id"] = str(stable_id)
    for key, value in metadata.items():
        if planned.get(key) != value:
            planned[key] = value
            changed = True

    if contact.get("statut") != "A relancer":
        contact["statut"] = "A relancer"
        changed = True

    if changed:
        display_date = scheduled_day.strftime("%d/%m/%Y")
        detail = (
            "Financement France Travail refusé. "
            f"Relance prévue le {display_date}."
        )
        if stable_id:
            detail += f" Dossier Intégrale EDOF : {stable_id}."
        _crm_activity(
            contact,
            "relance",
            "Relance France Travail planifiée",
            detail,
            author_name=actor_name,
        )
    return planned, changed


def _crm_complete_relance(contact, relance, status, *, note=""):
    """Close a scheduled follow-up exactly once and refresh the next action."""
    if status not in {"answered", "no_answer"}:
        raise ValueError("Résultat de relance invalide.")
    if relance.get("status") != "scheduled":
        return False
    relance.update({
        "status": status,
        "completed_at": _crm_now(),
        "completed_by": (current_user() or {}).get("name", "Équipe Intégrale"),
    })
    if note:
        relance["note"] = note
    _crm_refresh_relance_date(contact)
    return True


def _crm_delete_relance(contact, relance):
    """Permanently remove one planned follow-up from this contact."""
    if relance.get("status") != "scheduled":
        return False
    relances = contact.get("relances")
    if not isinstance(relances, list):
        return False
    for index, item in enumerate(relances):
        if item is relance:
            del relances[index]
            _crm_refresh_relance_date(contact)
            return True
    return False


def _crm_create_contact_from_information_request(data, fields, demande_id, devis_id, devis_url):
    """Crée la fiche CRM complète et son journal lors d'une demande d'informations."""
    now = _crm_now()
    is_secretariat = str(fields.get("source_secretariat") or "") == "1"
    google_ads_tracking = (
        {key: "" for key in CRM_GOOGLE_ADS_TRACKING_KEYS}
        if is_secretariat
        else _crm_google_ads_tracking_fields(fields)
    )
    google_ads_identifier_type, google_ads_identifier = (
        ("", "")
        if is_secretariat
        else _crm_information_request_google_ads_identifier(fields)
    )
    formation_key = str(fields.get("formation") or "").strip()
    formation = {
        "DESP_INIT": "DESP", "DESP_VAE": "DESP", "SSIAP": "SSIAP 1", "SSIAP2": "SSIAP 2", "SSIAP3": "SSIAP 3",
        "VTC": "Chauffeur VTC",
    }.get(formation_key, formation_key)
    lieu = {
        "paris": "Paris", "cote_azur": "Côte d’Azur", "auvergne": "Auvergne",
    }.get(str(fields.get("centre") or "").strip(), str(fields.get("centre") or "").strip())
    contact = {
        "id": str(uuid.uuid4()),
        "prenom": _crm_format_first_name(fields.get("prenom")),
        "nom": _crm_format_last_name(fields.get("nom")),
        "telephone": str(fields.get("telephone") or "").strip(),
        "mail": str(fields.get("mail") or "").strip(),
        "formation": formation,
        "lieu": lieu,
        "statut": "Nouveaux",
        "dates_formation": str(fields.get("dates") or "").strip(),
        "cpf": str(fields.get("cpf_consulte") or "").strip(),
        "cpf_montant": normalize_cpf_amount(fields.get("cpf_montant")),
        "carte_pro": str(fields.get("cnaps_ok") or "").strip(),
        "titre_sejour": str(fields.get("titre_sejour") or "").strip(),
        "garde_vue": str(fields.get("garde_vue") or "").strip(),
        "antecedents": str(fields.get("garde_vue") or "").strip(),
        "desp_type": "VAE" if formation_key == "DESP_VAE" else ("INITIAL" if formation_key == "DESP_INIT" else ""),
        "identite_creation": str(fields.get("identite_numerique") or "").strip(),
        # Le formulaire public confirme uniquement la démarche de création ; son
        # fonctionnement et l'inscription FT sont des faits distincts à vérifier.
        "identite_ok": "",
        "financement_ft": str(fields.get("france_travail") or "").strip(),
        "statut_demande_financement_ft": "", "montant_accorde_ft": "",
        "financement_perso_possible": str(fields.get("ft_refus_ok") or "").strip(),
        "refus_ft_perso": str(fields.get("ft_refus_ok") or "").strip(),
        "reste_a_charge_perso": "",
        "origine": _crm_information_request_origin(fields),
        "gclid": google_ads_tracking["gclid"],
        "wbraid": google_ads_tracking["wbraid"],
        "gbraid": google_ads_tracking["gbraid"],
        "google_ads_identifier": google_ads_identifier,
        "google_ads_identifier_type": google_ads_identifier_type,
        "inscrit_ft": "",
        "commentaires": "",
        "relance_date": "",
        "created_at": now,
        "updated_at": now,
        "activities": [],
        "source": "demande_infos_formations",
        "source_demande_id": demande_id,
        "source_devis_id": devis_id,
        "formulaire": dict(fields),
    }
    _crm_activity(contact, "creation", "Formulaire de demande d’informations complété", "Fiche créée automatiquement avec le statut Nouveau")
    quote_preview = (
        f'<div style="padding:24px"><h2>Devis détaillé</h2><p>{formation or "Formation"}</p>'
        f'<p><a href="{devis_url}" target="_blank">Ouvrir le devis</a></p></div>'
    )
    _crm_activity(contact, "devis", "Devis détaillé créé", f"Devis n° {devis_id}", quote_preview)
    matched, _, _ = find_or_create_crm_contact(
        data, fields, "demande_infos_formations", proposed_contact=contact,
        external_id=demande_id, create_on_ambiguity=True,
    )
    if matched:
        completed_already_recorded = matched.get("source_demande_id") == demande_id
        safe_fields = (
            "formation", "lieu", "dates_formation", "cpf", "cpf_montant",
            "carte_pro", "titre_sejour", "garde_vue", "antecedents",
            "desp_type", "identite_creation", "financement_ft",
            "refus_ft_perso", "reste_a_charge_perso",
        )
        for key in safe_fields:
            if _crm_is_empty(matched.get(key)) and not _crm_is_empty(contact.get(key)):
                matched[key] = contact[key]
        preserve_abandoned_origin = (
            matched.get("source") == ABANDONED_DEMANDE_SOURCE
            or any(
                item.get("source") == ABANDONED_DEMANDE_SOURCE
                for item in matched.get("source_history", [])
            )
        )
        original_origin = matched.get("origine")
        _crm_apply_information_request_attribution(matched, fields)
        if preserve_abandoned_origin:
            matched["origine"] = original_origin or ABANDONED_FORM_LABEL
        if preserve_abandoned_origin and not completed_already_recorded:
            matched.setdefault("activities", []).extend(
                copy.deepcopy(contact.get("activities") or [])
            )
            matched["source_demande_id"] = demande_id
            matched["source_devis_id"] = devis_id
            matched["formulaire"] = dict(fields)
            matched["updated_at"] = now
    return matched


def _secretariat_call_price(entry):
    """Resolve the tariff on the server from the course, session start or requested month."""
    code = entry.get("formation")
    label = entry.get("formation_session_label") or entry.get("formation_date_souhaitee") or ""
    start = _session_start_date(label)
    year_match = re.search(r"\b(20\d{2})\b", str(entry.get("rentree_souhaitee") or label))
    if start:
        year = start.year
    elif year_match:
        year = int(year_match.group(1))
    else:
        recorded = str(entry.get("created_at") or "")[:4]
        year = int(recorded) if recorded.isdigit() else datetime.datetime.now(pytz.timezone("Europe/Paris")).year
    if code == "SSIAP":
        variant = re.search(r"\b(avec|sans) SST\b", label, re.I)
        if variant:
            return SST_FEES[variant[1].lower()]
    return SESSION_FEES.get(code, {}).get(year, PLAN_TARIFS.get(code, 0))


def _secretariat_period_label(entry):
    course = SECRETARIAT_FORMATIONS.get(entry.get("formation"), {})
    return "Démarrage souhaité" if course.get("flexible_start") else "Rentrée souhaitée"


def _secretariat_session_details(entry):
    """Return the CRM centre code and date label selected by the secretary."""
    preferred_session = str(entry.get("formation_date_souhaitee") or "").strip()
    session_label = str(entry.get("formation_session_label") or "").strip()
    raw_centre = str(entry.get("formation_centre") or "").strip()
    centre_code = _normalize_centre_code(raw_centre) if raw_centre else ""

    # The full, visible choice is the most reliable value: unlike data attributes,
    # it is also present in legacy submissions. It wins if the two values disagree.
    normalized_preference = unicodedata.normalize("NFKD", preferred_session)
    normalized_preference = "".join(
        character for character in normalized_preference
        if not unicodedata.combining(character)
    ).casefold()
    normalized_preference = re.sub(r"[^a-z0-9]+", " ", normalized_preference).strip()
    if "cote d azur" in normalized_preference:
        centre_code = "cote_azur"
    elif "auvergne" in normalized_preference:
        centre_code = "auvergne"
    elif "paris" in normalized_preference:
        centre_code = "paris"

    if not session_label and " — " in preferred_session:
        session_label = preferred_session.split(" — ", 1)[1].strip()
    if not session_label:
        session_label = preferred_session
    return centre_code, session_label


def _crm_secretariat_answer_values(entry):
    """Map actual submitted answers, shared by live submissions and recovery."""
    formation_key = str(entry.get("formation") or "").strip()
    formation = {
        "DESP_INIT": "DESP", "DESP_VAE": "DESP", "SSIAP": "SSIAP 1", "SSIAP2": "SSIAP 2", "SSIAP3": "SSIAP 3",
        "VTC": "Chauffeur VTC",
        "PARCOURS_SECURITE_ALTERNANCE": SECURITY_APPRENTICESHIP_LABEL,
    }.get(formation_key, formation_key)
    centre_code, session_label = _secretariat_session_details(entry)

    lieu = {
        "paris": "Paris",
        "cote_azur": "Côte d’Azur",
        "auvergne": "Auvergne",
    }.get(centre_code, "")
    return {
        "formation": formation,
        "lieu": lieu,
        "dates_formation": session_label,
        "cpf": str(entry.get("cpf_consulte") or "").strip(),
        "cpf_montant": normalize_cpf_amount(entry.get("cpf_montant")),
        "carte_pro": str(entry.get("cnaps_ok") or "").strip(),
        "titre_sejour": str(entry.get("titre_sejour") or "").strip(),
        "garde_vue": str(entry.get("garde_vue") or "").strip(),
        "antecedents": str(entry.get("garde_vue") or "").strip(),
        "desp_type": "VAE" if formation_key == "DESP_VAE" else ("INITIAL" if formation_key == "DESP_INIT" else ""),
        "identite_creation": str(entry.get("identite_numerique") or "").strip(),
        "inscrit_ft": entry.get("inscrit_ft") if entry.get("inscrit_ft") in ("OUI", "NON") else "",
        "financement_ft": str(entry.get("france_travail") or "").strip(),
        "financement_perso_possible": str(entry.get("ft_refus_ok") or "").strip(),
        "refus_ft_perso": str(entry.get("ft_refus_ok") or "").strip(),
        "reste_a_charge_perso": str(entry.get("financement_perso") or "").strip(),
    }


def _crm_secretariat_answers_match_contact(contact, entry):
    """A durable request ID alone cannot authorize filling qualification fields."""
    email = _crm_normalize_email(entry.get("email") or entry.get("mail"))
    phone = _crm_normalize_phone(entry.get("telephone"))
    stored_email = _crm_normalize_email(contact.get("mail"))
    stored_phone = _crm_normalize_phone(contact.get("telephone"))
    agrees = (email and email == stored_email) or (phone and phone == stored_phone)
    disagrees = (email and stored_email and email != stored_email) or (phone and stored_phone and phone != stored_phone)
    if not agrees or disagrees:
        return False
    first = _crm_normalize_name(entry.get("prenom"))
    stored_first = _crm_normalize_name(contact.get("prenom"))
    if first and stored_first and first != stored_first:
        return False
    # The saved form uses a full name; the inbound snapshot uses a surname.
    name = _crm_normalize_name(entry.get("nom_famille") or entry.get("nom"))
    stored_name = _crm_normalize_name(contact.get("nom"))
    if name and stored_name and name not in {stored_name, stored_first + stored_name}:
        return False
    return True


def _crm_recover_secretariat_answers(data, *, dry_run=True):
    from crm_secretariat_answers import recover_answers
    return recover_answers(
        data, map_answers=_crm_secretariat_answer_values,
        is_empty=_crm_is_empty, normalize_amount=normalize_cpf_amount,
        matches_contact=_crm_secretariat_answers_match_contact,
        now=_crm_now(), dry_run=dry_run,
    )


def _crm_restore_secretariat_answers_once():
    """Run the non-destructive, versioned recovery before serving CRM traffic."""
    from crm_secretariat_answers import REPAIR_KEY, VERSION
    with _CRM_RECONCILIATION_LOCK:
        data = load_data()
        if (data.get(REPAIR_KEY) or {}).get("version") == VERSION:
            return data[REPAIR_KEY]
        report = _crm_recover_secretariat_answers(data, dry_run=False)
        report["completed_at"] = _crm_now()
        data[REPAIR_KEY] = report
        save_data(data)
        app.logger.warning(
            "secretariat_answers_repair version=%s contacts=%s fields=%s conflicts=%s skipped=%s",
            VERSION, report["contacts"], report["fields"],
            len(report["conflicts"]), len(report["skipped"]),
        )
        return report


def _secretariat_apply_whatsapp_preference(contact, entry):
    # Missing/unchecked on an old client is not consent to clear an existing preference.
    value = entry.get("appel_whatsapp")
    if (not contact or not isinstance(value, bool)
            or not _crm_secretariat_answers_match_contact(contact, entry)):
        return
    if (contact.get("appel_whatsapp") is True) != value:
        contact["appel_whatsapp"] = value
        _crm_activity(contact, "inbound_request", "Préférence d’appel actualisée par le secrétariat",
                      "Appel sur WhatsApp demandé" if value else "Appel sur WhatsApp non demandé")
        contact["updated_at"] = _crm_now()


def _crm_create_contact_from_secretariat(
        data, entry, crm_payload, *, create_on_ambiguity=False, refresh_registration=False):
    """Create or complete the safely matched CRM record from a secretary call."""
    from crm_secretariat_answers import apply_answers
    now = _crm_now()
    values = _crm_secretariat_answer_values(entry)
    contact = {
        "id": str(uuid.uuid4()),
        "prenom": _crm_format_first_name(crm_payload.get("prenom")),
        "nom": _crm_format_last_name(crm_payload.get("nom")),
        "telephone": str(entry.get("telephone") or "").strip(),
        "mail": str(entry.get("email") or "").strip(),
        **values,
        "statut": "Nouveaux",
        "identite_ok": "",
        "statut_demande_financement_ft": "", "montant_accorde_ft": "",
        "origine": "Secrétariat",
        "commentaires": str(entry.get("notes") or "").strip(),
        "relance_date": "",
        "created_at": now,
        "updated_at": now,
        "activities": [],
        "source": "assistant-secretariat",
        "source_secretariat_id": entry.get("id"),
        "formulaire": dict(entry),
    }
    detail = "Appel enregistré par le secrétariat"
    if entry.get("rdv"):
        detail += f" · Rendez-vous : {entry['rdv']}"
    _crm_activity(contact, "creation", "Piste créée depuis le secrétariat", detail)
    reconciliation_payload = {**dict(entry), "mail": entry.get("email"),
                              "nom": crm_payload.get("nom"),
                              "prenom": crm_payload.get("prenom"),
                              "lieu": values["lieu"], "formation": values["formation"]}
    matched, inbound, created = find_or_create_crm_contact(
        data, reconciliation_payload, "assistant-secretariat",
        proposed_contact=contact, external_id=entry.get("id"),
        create_on_ambiguity=create_on_ambiguity,
    )
    if inbound.get("status") == "pending_review":
        entry["crm_contact_id"] = ""
        return None
    if matched:
        if not created and not _crm_secretariat_answers_match_contact(matched, reconciliation_payload):
            inbound["status"] = "pending_review"
            inbound.setdefault("review_reasons", []).append(
                "Réponses du secrétariat non intégrées : identité ou coordonnées différentes de la fiche liée."
            )
            entry["crm_contact_id"] = ""
            return None
        entry["crm_contact_id"] = matched["id"]
        if not created:
            changes, conflicts = apply_answers(
                matched, values, is_empty=_crm_is_empty,
                normalize_amount=normalize_cpf_amount,
            )
            if refresh_registration and "inscrit_ft" in conflicts and entry.get("inscrit_ft") in {"OUI", "NON"}:
                previous = matched.get("inscrit_ft")
                matched["inscrit_ft"] = entry["inscrit_ft"]
                conflicts.remove("inscrit_ft")
                _crm_activity(matched, "inbound_request", "Inscription à France Travail actualisée",
                              f"L’appelant déclare {entry['inscrit_ft'].lower()} (réponse précédente : {previous}).")
                matched["updated_at"] = now
            differences = inbound.setdefault("differences", [])
            new_conflicts = [field for field in conflicts if field not in differences]
            differences.extend(new_conflicts)
            if changes or new_conflicts:
                detail = "Champs complétés : " + ", ".join(changes) + "." if changes else ""
                if new_conflicts:
                    detail += " Informations différentes conservées pour vérification : " + ", ".join(new_conflicts) + "."
                _crm_activity(matched, "inbound_request", "Réponses du secrétariat intégrées", detail)
                matched["updated_at"] = now
    return matched


def _crm_ensure_secretariat_publication(contact, entry):
    """Publish the secretary's call details once on the matched CRM contact."""
    text = str(entry.get("notes") or "").strip()
    registration = {"OUI": "oui", "NON": "non"}.get(entry.get("inscrit_ft"))
    if text or registration:
        text = "\n".join(filter(None, [
            f"Destinataire : {entry['callback_recipient']}" if entry.get("callback_recipient") else "",
            f"À rappeler avant le {secretariat_calls.date_label(entry['callback_due_at'])}" if entry.get("callback_due_at") else "",
            _secretariat_formation_name(entry["formation"]) if entry.get("type") == "autre" and entry.get("formation") else "",
            f"Inscription à France Travail déclarée lors de l’appel : {registration}." if registration else "",
            secretariat_calls.funding_note(entry),
            f"{_secretariat_period_label(entry)} : {entry['rentree_souhaitee']}" if entry.get("rentree_souhaitee") else "",
            text,
        ]))
    if not contact or not text:
        return None

    request_id = str(entry.get("id") or "").strip()
    publication_id = str(entry.get("crm_publication_id") or "").strip()
    publications = contact.setdefault("publications", [])
    publication = next((
        item for item in publications
        if isinstance(item, dict) and (
            (publication_id and str(item.get("id") or "") == publication_id)
            or (
                request_id
                and str(item.get("source_secretariat_id") or "") == request_id
            )
        )
    ), None)

    if publication is None:
        publication = {
            "id": str(uuid.uuid4()),
            "date": str(entry.get("created_at") or _crm_now()),
            "texte": text,
            "author": "Secrétariat",
            "author_email": "",
            "likes": [],
            "comments": [],
            "source": "assistant-secretariat",
            "source_secretariat_id": request_id,
        }
        publications.insert(0, publication)
    else:
        publication.update({
            "texte": text,
            "author": "Secrétariat",
            "author_email": "",
            "source": "assistant-secretariat",
            "source_secretariat_id": request_id,
        })

    entry["crm_publication_id"] = publication["id"]
    contact["updated_at"] = _crm_now()
    return publication


def _secretariat_information_template(data, kind, formation_code):
    """Return the CRM ``Informations <formation>`` template for a call."""
    formation_code = str(formation_code or "").strip()
    formation = SECRETARIAT_FORMATIONS.get(formation_code, {})
    # Les codes techniques du secrétariat ne sont pas toujours ceux employés
    # dans la bibliothèque CRM (par exemple DESP_INIT et DESP_VAE y sont
    # généralement regroupés sous « Informations DESP »).
    aliases = {
        "SSIAP": ["SSIAP 1"],
        "SSIAP2": ["SSIAP 2"],
        "SSIAP3": ["SSIAP 3"],
        "DESP_INIT": ["DESP initial", "DESP"],
        "DESP_VAE": ["VAE DESP", "DESP VAE", "DESP"],
        "VTC": ["Chauffeur VTC"],
    }.get(formation_code, [])
    names = [
        f"informations {formation_code}",
        f"informations {formation.get('short', '')}",
        f"informations {formation.get('label', '')}",
        *(f"informations {alias}" for alias in aliases),
    ]

    def normalise(value):
        value = unicodedata.normalize("NFKD", str(value or ""))
        value = "".join(char for char in value if not unicodedata.combining(char))
        return re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()

    expected = list(dict.fromkeys(normalise(name) for name in names
                                  if normalise(name) != "informations"))
    templates = data.get(f"crm_{kind}_templates", [])
    return next((template for name in expected for template in templates
                 if normalise(template.get("nom")) == name), None)


def _crm_next_phone_appointment(data, entry, contact=None, now=None, *, appointments=None, include_current=False):
    """Return the next cached phone appointment matching a secretariat call."""
    contact = contact or {}
    contact_id = str(contact.get("id") or "").strip()
    emails = {
        _crm_normalize_email(value)
        for value in (contact.get("mail"), entry.get("email"))
        if _crm_normalize_email(value)
    }
    phones = {
        _crm_normalize_phone(value)
        for value in (contact.get("telephone"), entry.get("telephone"))
        if _crm_normalize_phone(value)
    }
    paris = pytz.timezone("Europe/Paris")
    now = now or datetime.datetime.now(paris)
    if now.tzinfo is None:
        now = paris.localize(now)
    else:
        now = now.astimezone(paris)
    matches = []
    for appointment in (data.get("crm_calendly_appointments", [])
                        if appointments is None else appointments):
        same_contact = bool(contact_id) and str(appointment.get("contact_id") or "") == contact_id
        same_email = _crm_normalize_email(appointment.get("invitee_email")) in emails
        same_phone = _crm_normalize_phone(appointment.get("invitee_phone")) in phones
        if appointment.get("identity_conflict") or (same_contact and not _crm_calendly_display_owner(appointment, contact)):
            continue
        if (contact_id and contact_id != "secretariat-calendly-preview" and not same_contact
                and _crm_contact(data, appointment.get("contact_id"))):
            continue
        if not (same_contact or same_email or (appointment.get("callback_checked") and same_phone)):
            continue
        if str(appointment.get("status") or "active").casefold() in {"canceled", "cancelled"}:
            continue
        if not secretariat_calls.is_phone_appointment(appointment):
            continue
        try:
            start = datetime.datetime.fromisoformat(
                str(appointment.get("start_time") or "").replace("Z", "+00:00")
            )
            if start.tzinfo is None:
                start = pytz.UTC.localize(start)
            start = start.astimezone(paris)
        except (TypeError, ValueError):
            continue
        if start <= now:
            if not include_current:
                continue
            try:
                end = datetime.datetime.fromisoformat(str(appointment.get("end_time") or "").replace("Z", "+00:00"))
                if (end if end.tzinfo else pytz.UTC.localize(end)) <= now:
                    continue
            except ValueError:
                continue
        matches.append((start, appointment))

    if not matches:
        return None
    return min(matches, key=lambda item: item[0])


def _secretariat_hydrate_appointment_from_crm(data, entry, contact):
    """Copy the next phone appointment from the CRM into the follow-up facts.

    Calendly can receive the booking between the first secretariat form and the
    final CRM submission.  Consequently the browser's payload is not the source
    of truth here: the appointment cached on the CRM contact is looked up again
    immediately before the summary e-mail is generated.
    """
    if entry.get("rdv_invitee_uri"):
        # The new booking can coexist with an earlier appointment for this caller.
        appointment = next((item for item in data.get("crm_calendly_appointments", [])
                            if item.get("invitee_uri") == entry["rdv_invitee_uri"]), None)
        if appointment and contact.get("id") and appointment.get("contact_id") in (None, "", contact["id"]):
            appointment["contact_id"] = contact["id"]
            entry["rdv_host_name"] = appointment.get("host_name") or ""
        contact["formulaire"] = {**(contact.get("formulaire") or {}), **entry}
        return appointment
    match = _crm_next_phone_appointment(data, entry, contact)
    if not match:
        return None
    start, appointment = match
    contact_id = str(contact.get("id") or "").strip()
    entry.update({
        "rdv": _crm_calendly_datetime_label(appointment.get("start_time")),
        "rdv_status": "scheduled",
        "rdv_date": start.strftime("%d/%m/%Y"),
        "rdv_time": start.strftime("%H:%M"),
        "rdv_mode": "Appel téléphonique",
        "rdv_url": "",
        "rdv_name": appointment.get("name") or "Rendez-vous téléphonique",
        "rdv_host_name": appointment.get("host_name") or "",
    })
    # Repair a stale/unassigned Calendly link so the appointment is visible on
    # the CRM record that was just created from the secretariat submission.
    linked_contact = _crm_contact(data, appointment.get("contact_id"))
    already_linked = str(appointment.get("contact_id") or "") == contact_id
    if contact_id and (not linked_contact or already_linked):
        appointment["contact_id"] = contact_id
        appointment["updated_at"] = _crm_now()
    contact["formulaire"] = {**(contact.get("formulaire") or {}), **entry}
    contact["updated_at"] = _crm_now()
    return appointment


def _secretariat_refresh_calendly_appointments(data, entry, contact):
    """Refresh the CRM record from Calendly before building the summary email.

    The webhook cache is normally current, but a booking made while the
    secretary is completing the form can arrive after the final button is
    clicked.  A targeted lookup closes that race.  Calendly failures remain
    non-blocking: the already cached appointments are still used by the next
    step and the delivery can continue.
    """
    state = data.get("crm_calendly") or {}
    can_lookup = bool(
        _calendly_token()
        and state.get("user")
        and state.get("organization")
        and (
            _crm_normalize_email(contact.get("mail") or entry.get("email"))
            or _crm_normalize_phone(contact.get("telephone") or entry.get("telephone"))
        )
    )
    if not can_lookup:
        return 0

    try:
        payloads, _lookup = _crm_calendly_fetch_contact_appointments(data, contact)
    except (CalendlyAPIError, RuntimeError) as exc:
        entry["calendly_lookup_warning"] = str(exc)
        return 0

    for payload in payloads:
        _crm_upsert_calendly_appointment(
            data,
            payload,
            source="secretariat_targeted_lookup",
            contact_id=contact.get("id"),
            record_activity=False,
        )
    _crm_calendly_relink_appointments(data, contact)
    _crm_sync_contact_calendly_status(data, contact)
    return len(payloads)


def _mask_delivery_recipient(value, kind):
    value = str(value or "").strip()
    if kind == "email" and "@" in value:
        local, domain = value.split("@", 1)
        return f"{local[:2]}***@{domain}"
    digits = re.sub(r"\D", "", value)
    return f"***{digits[-4:]}" if digits else "absent"


def _secretariat_automatic_information_template(data, entry, contact):
    """Build the existing automatic form e-mail for a secretariat call."""
    formation_code = str(entry.get("formation") or "").strip()
    prenom = _secretariat_display_first_name(
        contact.get("prenom") or entry.get("prenom")
        or str(entry.get("nom") or "").split(" ")[0]
    )
    dates = str(
        entry.get("formation_session_label")
        or entry.get("formation_date_souhaitee")
        or ""
    ).strip()
    centre_code, _ = _secretariat_session_details(entry)
    devis_url = str(entry.get("devis_url") or contact.get("devis_url") or "").strip()

    tuition = _secretariat_call_price(entry)
    if formation_code == "DESP_VAE":
        template_id = "automatic-desp-vae"
        subject = _training_email_subject("DESP_VAE", centre_code)
        body = build_vae_desp_email_html(prenom, devis_url, tuition=tuition)
    elif formation_code == "A3P":
        template_id = "automatic-a3p"
        subject, _, body = _a3p_information_email_content(
            prenom, dates, centre_code, devis_url, data, tuition=tuition, lodging=350 if tuition == SESSION_FEES["A3P"][2027] else 300,
        )
    elif formation_code == "APS":
        template_id = "automatic-aps"
        subject = _training_email_subject("APS", centre_code)
        body = build_aps_email_html(prenom, dates, centre_code, devis_url, data, tuition=tuition)
    elif formation_code == "SSIAP":
        template_id = "automatic-ssiap1"
        subject = _training_email_subject("SSIAP", centre_code)
        body = build_ssiap1_email_html(
            prenom, dates, centre_code, devis_url,
            entry.get("ssiap_secourisme_valide", ""), data, tuition=tuition,
        )
    elif formation_code == "SSIAP3":
        template_id = "automatic-ssiap3"
        subject, _, body = _ssiap3_information_email(prenom, dates, centre_code, devis_url, data)
    elif formation_code == "VTC":
        template_id = "automatic-vtc"
        subject = _training_email_subject("VTC", centre_code)
        body = build_vtc_email_html(prenom, centre_code, devis_url)
    elif formation_code == "DESP_INIT":
        template_id = "automatic-desp-initial"
        subject = _training_email_subject("DESP_INIT", centre_code)
        body = build_desp_init_email_html(
            prenom, dates, centre_code, devis_url, data, tuition=tuition,
        )
    else:
        # Les formations en alternance n'ont pas de modèle automatique dédié dans le CRM.
        # On reprend donc le message générique déjà envoyé par le formulaire
        # public, afin qu'une absence de modèle personnalisé ne bloque jamais
        # silencieusement l'e-mail du secrétariat.
        formation = _secretariat_formation_config(formation_code)
        formation_label = formation.get("label") or formation.get("short") or "Formation Intégrale Academy"
        dossier_url = html_module.escape(formation["dossier_url"], quote=True)
        dossier_intro = ("Vous pouvez préparer votre candidature ici :"
                        if formation.get("apprenticeship")
                        else "Vous pouvez consulter le dossier de présentation de nos formations :")
        session_html = (
            f"<p>Session souhaitée : <strong>{html_module.escape(dates)}</strong></p>"
            if dates else ""
        )
        devis_html = (
            '<p style="text-align:center;">'
            f'<a href="{html_module.escape(devis_url, quote=True)}" '
            'style="display:inline-block;padding:12px 18px;background:#0d6efd;color:#fff;'
            'border-radius:10px;text-decoration:none;font-weight:700;">'
            "Je télécharge mon devis détaillé</a></p>"
            if devis_url else ""
        )
        template_id = f"automatic-secretariat-{formation_code.lower().replace('_', '-')}"
        subject = "Votre demande de renseignements – Intégrale Academy"
        body = _wrap_html(
            "<h1>✨ Merci pour votre demande</h1>",
            f"""
            <p>Bonjour <strong>{html_module.escape(prenom)}</strong>,</p>
            <p>Je fais suite à votre demande de renseignements concernant notre formation
            <strong>{html_module.escape(formation_label)}</strong>. Nous vous remercions de nous avoir contacté !</p>
            {session_html}
            <p>{dossier_intro}</p>
            <p><a href="{dossier_url}">{dossier_url}</a></p>
            {devis_html}
            <p>Notre équipe reste à votre disposition au <strong>04 22 47 07 68</strong>.</p>
            <p>Je vous souhaite une bonne journée,</p>
            {_cassandre_signature()}
            """,
        )

    return {
        "id": template_id,
        "nom": f"E-mail automatique {formation_code}",
        "formation": formation_code,
        "sujet": subject,
        "contenu": body,
    }


def _secretariat_information_email(data, entry, contact):
    """Build the CRM information e-mail matching the selected training."""
    template = _secretariat_information_template(
        data, "email", entry.get("formation"),
    )
    if not template:
        template = _secretariat_automatic_information_template(data, entry, contact)

    body = _crm_resolve_message_variables(
        template.get("contenu", ""), contact, html=True, data_store=data,
    ).strip()
    quote_url = str(entry.get("devis_url") or contact.get("devis_url") or "").strip()
    for variable in ("{{ lien_devis }}", "{{lien_devis}}"):
        body = body.replace(variable, html_module.escape(quote_url, quote=True))

    subject = _crm_resolve_message_variables(
        template.get("sujet") or "Intégrale Academy",
        contact,
        data_store=data,
    ).strip()
    plain = html_module.unescape(
        re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", body))
    ).strip()

    if re.search(r"<(?:!doctype|html)\b", body, re.IGNORECASE):
        branded = body
    else:
        formation = _secretariat_formation_config(entry.get("formation"))
        body = _crm_refresh_email_signature(body, saved=True)
        branded = render_template(
            "crm_email_wrapper.html",
            prenom=contact.get("prenom") or entry.get("prenom") or "",
            formation=formation.get("label") or formation.get("short") or "",
            contenu=body, include_signature=not _has_cassandre_signature(body),
            email_header_title="Informations sur votre formation",
            email_header_subtitle=formation.get("label") or formation.get("short") or "",
        )
    return template, subject, plain, _crm_refresh_email_signature(branded, saved=True)


def _send_secretariat_information_messages(data, entry, contact, *, only=None):
    """Deliver each channel independently and persist an idempotent audit trail."""
    results = {}
    for kind, recipient_key, provider in (("email", "email", "SMTP/Brevo"), ("sms", "telephone", "Brevo")):
        if only and kind != only:
            continue
        recipient = entry.get(recipient_key)
        status_key = f"{kind}_summary_status"
        sent_key = f"{kind}_summary_sent_at"
        error_key = f"{kind}_summary_error"
        attempted_key = f"{kind}_summary_attempted_at"
        legacy_sent_key = f"information_{kind}_sent_at"
        if entry.get(sent_key) or entry.get(legacy_sent_key) or entry.get(f"information_{kind}_template_id"):
            results[kind] = "already_sent"
            continue
        if entry.get("call_key_hash") and entry.get(status_key) == "sending":
            results[kind] = "sending"
            continue
        if not recipient or (kind == "sms" and not _normaliser_telephone_sms(recipient)):
            entry[status_key] = "failed"
            entry[error_key] = "Destinataire absent ou invalide"
            entry[attempted_key] = _crm_now()
            results[kind] = "recipient_missing"
            continue

        information_email = None
        if kind == "email":
            try:
                information_email = _secretariat_information_email(data, entry, contact)
            except Exception as exc:
                entry[status_key] = "failed"
                entry[error_key] = str(exc)[:500]
                entry[attempted_key] = _crm_now()
                results[kind] = "failed"
                save_data(data)
                continue
            if not information_email:
                entry[status_key] = "failed"
                entry[error_key] = "Aucun modèle d’information ne correspond à la formation"
                entry[attempted_key] = _crm_now()
                results[kind] = "template_missing"
                save_data(data)
                continue

        entry[status_key] = "sending"
        entry[error_key] = ""
        entry[attempted_key] = _crm_now()
        save_data(data)
        try:
            if kind == "email":
                template, subject, body, branded = information_email
                ok = _crm_send_email_html(
                    recipient, subject, body, branded, template=template,
                )
                preview, detail, title = branded, subject, "E-mail d’information envoyé"
            else:
                body = _build_secretariat_followup_sms(entry.get("formation"))
                receipt = _deliver_training_information_sms(
                    recipient, entry.get("formation"), lambda: send_sms(recipient, body),
                )
                if receipt.status == "already_sent":
                    entry[status_key] = results[kind] = "already_sent"
                    entry[sent_key] = receipt.date.isoformat(timespec="seconds")
                    save_data(data)
                    continue
                if receipt.status == "unconfirmed":
                    entry[status_key] = results[kind] = "sending"
                    entry[error_key] = "Le fournisseur n’a pas confirmé la livraison."
                    save_data(data)
                    continue
                ok = receipt.status == "sent"
                preview, detail, title = body, body, "SMS envoyé"
        except Exception as exc:
            ok = False
            entry[error_key] = str(exc)[:500]
        now = _crm_now()
        results[kind] = "sent" if ok else "failed"
        if ok:
            entry[status_key] = "sent"
            entry[sent_key] = now
            entry[legacy_sent_key] = now
            entry[f"information_{kind}_content"] = body
            if kind == "email":
                entry["information_email_template_id"] = template.get("id")
                template["usage_count"] = int(template.get("usage_count") or 0) + 1
                template["last_used_at"] = now
            _crm_activity(contact, kind, title, detail, preview)
            contact["updated_at"] = now
            if kind == "email" and entry.get("devis_id"):
                quote = next((row for row in data.get("demandes", [])
                              if row.get("id") == entry["devis_id"]), None)
                if quote:
                    quote["statut_devis"] = "Envoyé"
                    quote["date_envoi_plan"] = now
        else:
            entry[status_key] = "failed"
            entry[error_key] = entry.get(error_key) or "Le fournisseur a refusé ou n’a pas confirmé l’envoi"
        print(f"secretariat_delivery submission={entry.get('id')} recipient={_mask_delivery_recipient(recipient, kind)} provider={provider} status={entry[status_key]} error={entry.get(error_key, '')}")
        save_data(data)
    return results


def _secretariat_formation_config(formation_code):
    code = str(formation_code or "").strip()
    return SECRETARIAT_FORMATIONS.get(code) or {
        "short": "Formation", "label": PLAN_FORMATIONS.get(code) or "Formation Intégrale Academy",
        "dossier_url": SECRETARIAT_DOSSIER_URL, "planning_url": SECRETARIAT_PLANNING_URL,
    }


def _secretariat_formation_name(formation_code):
    return _secretariat_formation_config(formation_code)["label"]


def _build_secretariat_followup_sms(formation_code):
    if is_ssiap3(formation_code):
        return build_training_information_sms_text("SSIAP3")
    config = _secretariat_formation_config(formation_code)
    formation_name = config["label"]
    if config.get("apprenticeship"):
        return (
            f"Suite à notre échange sur le {formation_name}, vous pouvez préparer "
            f"votre candidature ici : {config['dossier_url']}\n\n"
            "L’équipe admissions est joignable au 04 22 47 07 68.\nIntégrale Academy"
        )
    return (
        "Je fais suite à notre échange téléphonique au sujet de notre formation "
        f"{formation_name}. Merci de votre intérêt !\n\n"
        "▶️ Vous pouvez télécharger dès maintenant notre dossier de présentation "
        "(programme détaillé, dates, tarifs) en cliquant ici :\n\n"
        f"👉 {config.get('dossier_url') or SECRETARIAT_DOSSIER_URL}\n\n"
        "ℹ️ Si vous souhaitez financer la formation via votre Compte Personnel de "
        "Formation (CPF), il vous faudra créer votre Identité Numérique La Poste.\n\n"
        "N’hésitez pas à me contacter si vous avez la moindre question, je serai ravi d’y répondre 😉\n\n"
        "Bonne journée,\n\nCassandre MENARD\nResponsable commerciale Intégrale Academy\n04 22 47 07 68"
    )


def _yes(value):
    return str(value or "").strip().upper() in {"OUI", "YES", "TRUE", "1"}


def _secretariat_display_first_name(value):
    """Format a first name without ever transliterating away its accents."""
    value = re.sub(r"\s+", " ", str(value or "").strip())
    if not value:
        return ""
    formatted = "-".join(part[:1].upper() + part[1:].lower() for part in value.split("-"))
    return {"clement": "Clément"}.get(formatted.casefold(), formatted)


def _secretariat_upcoming_session_groups(formation_code, selected_session=""):
    selected = str(selected_session or "").strip()
    groups = []
    sessions = get_upcoming_formation_sessions(load_data())
    for centre_code, centre_name in FORMATION_CENTRES.items():
        rows = sessions.get(centre_code, {}).get(str(formation_code or "").strip(), [])
        labelled = []
        for row in rows:
            label = str(row.get("label") or "").strip()
            exam = str(row.get("date_examen") or "").strip()
            if not label:
                continue
            display = label
            if exam and "examen" not in label.casefold():
                display = f"{label} - examen le {exam}"
            labelled.append({
                "label": display,
                "selected": selected in {label, display, f"{centre_name} — {label}"},
            })
        if labelled:
            groups.append({"centre": centre_name, "sessions": labelled})
    return groups


def _ensure_secretariat_quote(data, entry, contact):
    """Create or reconnect the single financing quote belonging to a call."""
    if not _yes(entry.get("devis")):
        return None
    demandes = data.setdefault("demandes", [])
    quote = next((row for row in demandes if row.get("id") == entry.get("devis_id")), None)
    if quote is None:
        quote = next((row for row in demandes
                      if row.get("source_secretariat_id") == entry.get("id")), None)
    if quote is None:
        quote_id, token = str(uuid.uuid4()), uuid.uuid4().hex
        details = {
            "source_secretariat_id": entry.get("id"),
            "secretariat_fee_euros": _secretariat_call_price(entry),
            "formation": entry.get("formation", ""),
            "dates": entry.get("formation_session_label") or entry.get("formation_date_souhaitee", ""),
            "centre": entry.get("formation_centre", ""),
            "date_examen": entry.get("formation_date_examen", ""),
            "cpf_montant": entry.get("cpf_montant", ""),
            "france_travail": entry.get("france_travail", ""),
            "identite_numerique": entry.get("identite_numerique", ""),
            "ssiap_secourisme_valide": entry.get("ssiap_secourisme_valide", ""),
        }
        quote = {
            "id": quote_id, "token_plan": token,
            "source_secretariat_id": entry.get("id"),
            "nom": entry.get("nom_famille") or str(entry.get("nom") or "").strip(),
            "prenom": _secretariat_display_first_name(entry.get("prenom") or str(entry.get("nom") or "").split(" ")[0]),
            "telephone": entry.get("telephone", ""), "mail": entry.get("email", ""),
            "motif": "Demande de devis détaillé",
            "details": json.dumps(details, ensure_ascii=False),
            "date": datetime.datetime.now(pytz.timezone("Europe/Paris")).strftime("%d/%m/%Y %H:%M"),
            "statut": "Non traité", "statut_devis": "A envoyer", "attribution": "",
            "commentaire": "", "commentaire_admin": "", "mail_confirme": "",
            "mail_erreur": "", "mail_contenu": "", "mail_html": "",
            "pieces_jointes": [], "reponses": [], "is_doublon": False,
            "rappel_date": "", "plage": "", "notation_interne": "",
            "echeancier_manuel": [], "pdf_path": "",
        }
        demandes.append(quote)
        quote_url = url_for("plan_public", token=token, _external=True)
        _crm_activity(contact, "devis", "Devis détaillé créé", quote_url,
                      f'<p><a href="{quote_url}" target="_blank">Ouvrir le devis</a></p>')
    quote_url = url_for("plan_public", token=quote["token_plan"], _external=True)
    entry["devis_id"], entry["devis_url"] = quote["id"], quote_url
    contact["source_devis_id"], contact["devis_url"] = quote["id"], quote_url
    return quote


def _secretariat_rdv(entry):
    status = str(entry.get("rdv_status") or entry.get("appointment_status") or "").lower().strip()
    if status in {"declined", "not_requested", "none"}:
        return None
    if status == "scheduled":
        mode = str(entry.get("rdv_mode") or "").lower().strip()
        if mode and not any(term in mode for term in ("appel", "téléphone", "telephone", "phone")):
            return None
        date_value = str(entry.get("rdv_date") or "").strip()
        time_value = str(entry.get("rdv_time") or "00:00").strip()
        if date_value:
            parsed = None
            for pattern in ("%d/%m/%Y %H:%M", "%d %B %Y %H:%M", "%Y-%m-%d %H:%M"):
                try:
                    parsed = datetime.datetime.strptime(f"{date_value} {time_value}", pattern)
                    break
                except ValueError:
                    continue
            if parsed is not None:
                paris = pytz.timezone("Europe/Paris")
                if paris.localize(parsed) <= datetime.datetime.now(paris):
                    return None
        day, month = "", ""
        if date_value:
            match = re.match(r"^(\d{1,2})/(\d{1,2})/\d{4}$", date_value)
            if match:
                day = match.group(1).zfill(2)
                month_number = int(match.group(2))
                if 1 <= month_number <= 12:
                    month = ("JANV.", "FÉVR.", "MARS", "AVR.", "MAI", "JUIN", "JUIL.",
                             "AOÛT", "SEPT.", "OCT.", "NOV.", "DÉC.")[month_number - 1]
            else:
                words = date_value.split()
                if words:
                    day = words[0].zfill(2) if words[0].isdigit() else ""
                if len(words) > 1:
                    month = words[1].upper()
        return {"status": status, "date": entry.get("rdv_date"), "time": entry.get("rdv_time"),
                "mode": entry.get("rdv_mode"), "url": entry.get("rdv_url") or entry.get("calendly_url"),
                "name": entry.get("rdv_name") or "Rendez-vous téléphonique",
                "host_name": entry.get("rdv_host_name") or "", "day": day, "month": month}
    if status == "proposed":
        return {"status": status}
    return None


def _secretariat_email_fallback(entry):
    formation = _secretariat_formation_name(entry.get("formation"))
    session = str(entry.get("formation_date_souhaitee") or "").strip()
    paragraphs = [
        (f"Vous souhaitez des renseignements concernant la formation {formation}, notamment pour la session {session}. Notre équipe vérifiera avec vous les disponibilités et les prérequis applicables."
         if session else f"Vous souhaitez des renseignements concernant la formation {formation}. Notre équipe vous aidera à choisir la session adaptée et vérifiera avec vous les disponibilités et les prérequis."),
        "Vous trouverez ci-dessous vos repères fiables et les actions concrètes pour avancer. Notre équipe reste disponible pour vous accompagner sans présumer de l’accord d’un organisme financeur ou administratif.",
    ]
    financing = ""
    cpf = _parse_cpf_value(entry.get("cpf_montant"))
    price = PLAN_TARIFS.get(entry.get("formation"), 0)
    if cpf and price and cpf >= price:
        financing = "Votre montant CPF déclaré couvre le tarif, sous réserve du solde réel disponible au moment de l’inscription."
    elif cpf and price:
        financing = f"Votre montant CPF déclaré finance une partie du tarif ; le reste à couvrir est de {price - cpf:,} € TTC.".replace(",", " ")
    if _yes(entry.get("france_travail")):
        ft_status = str(entry.get("france_travail_status") or "").lower().strip()
        if ft_status in {"submitted", "transmitted", "transmise", "deposee", "déposée"}:
            wished = "Votre demande de financement auprès de France Travail a été transmise ; sa décision reste nécessaire."
        elif ft_status in {"pending", "en_cours", "en attente"}:
            wished = "Votre demande de financement France Travail est en cours d’instruction par l’organisme."
        elif ft_status in {"approved", "accepted", "acceptee", "acceptée"}:
            wished = "Votre demande de financement France Travail est indiquée comme acceptée."
        else:
            wished = "Vous souhaitez étudier avec notre équipe la possibilité d’une demande de financement auprès de France Travail."
        financing = f"{financing} {wished}".strip()
    cnaps = ""
    formation_code = str(entry.get("formation") or "").strip().upper()
    if formation_code in {"APS", "A3P"}:
        cnaps_status = str(entry.get("cnaps_status") or "").lower().strip()
        if cnaps_status in {"submitted", "transmitted", "transmise"}:
            cnaps = "Votre demande d’autorisation préalable CNAPS a été transmise. Notre équipe reste disponible pendant son instruction."
        elif cnaps_status in {"approved", "accepted", "acceptee", "acceptée"}:
            cnaps = "Votre autorisation CNAPS est indiquée comme acceptée ; notre équipe vérifiera avec vous le justificatif nécessaire."
        elif _yes(entry.get("cnaps_ok")):
            cnaps = "Votre carte professionnelle est valide ; notre équipe vérifiera avec vous les justificatifs nécessaires."
        else:
            cnaps = f"Si vous ne disposez pas encore d’une carte professionnelle, l’étape attendue avant l’entrée en formation {formation_code} est l’autorisation préalable CNAPS. Notre équipe vous accompagne dans cette démarche."
    steps = ["Consulter le dossier de présentation et le planning."]
    if session: steps.append("Confirmer avec notre équipe la session souhaitée.")
    if _yes(entry.get("cpf_consulte")): steps.append("Vérifier que votre Identité Numérique La Poste est fonctionnelle avant toute inscription CPF.")
    if formation_code in {"APS", "A3P"} and not _yes(entry.get("cnaps_ok")): steps.append("Préparer avec notre équipe la démarche d’autorisation préalable CNAPS.")
    return {"summary_paragraphs": paragraphs, "financing_message": financing,
            "cnaps_message": cnaps, "next_steps": steps[:4]}


def _validate_secretariat_ai_content(raw, fallback, entry=None, prospect_first_name=""):
    try:
        value = json.loads(raw) if isinstance(raw, str) else raw
        paragraphs = value.get("summary_paragraphs")
        steps = value.get("next_steps")
        if not isinstance(paragraphs, list) or not 2 <= len(paragraphs) <= 4 or not isinstance(steps, list):
            raise ValueError("structure invalide")
        forbidden = ("<", "bonjour", "cassandre menard", "le candidat", "la candidate",
                     "le prospect", "la personne souhaite", "il souhaite", "elle souhaite",
                     "il devra", "elle devra")
        duplicate_introductions = ("merci pour le temps", "merci pour le temps consacré",
                                   "lors de notre échange", "notre échange au sujet de")
        clean_paragraphs = [str(p).strip() for p in paragraphs if str(p).strip()]
        if not 2 <= len(clean_paragraphs) <= 4:
            raise ValueError("nombre de paragraphes invalide")
        if not clean_paragraphs[0].casefold().startswith("vous souhaitez des renseignements concernant la formation"):
            raise ValueError("formulation de la demande invalide")
        all_content = clean_paragraphs + [str(value.get("financing_message") or "").strip(),
                                          str(value.get("cnaps_message") or "").strip()]
        all_content += [str(step).strip() for step in steps]
        if any(any(token in text.lower() for token in forbidden) for text in all_content):
            raise ValueError("contenu interdit")
        if any(any(token in text.casefold() for token in duplicate_introductions)
               for text in clean_paragraphs):
            raise ValueError("introduction répétée")
        first_name = str(prospect_first_name or "").strip()
        if first_name and any(re.search(rf"(?<!\w){re.escape(first_name)}(?!\w)", text, re.I)
                              for text in all_content):
            raise ValueError("prénom du destinataire interdit")
        result = {"summary_paragraphs": clean_paragraphs,
                "financing_message": str(value.get("financing_message") or "").strip(),
                "cnaps_message": str(value.get("cnaps_message") or "").strip(),
                "next_steps": [str(step).strip() for step in steps if str(step).strip()][:4]}
        ft_status = str((entry or {}).get("france_travail_status") or "").lower().strip()
        if not ft_status and re.search(r"(demande.{0,30}(transmise|déposée|en cours|en attente|validée|acceptée))", result["financing_message"], re.I):
            raise ValueError("statut France Travail non prouvé")
        formation_code = str((entry or {}).get("formation") or "").strip().upper()
        if formation_code not in {"APS", "A3P"}:
            result["cnaps_message"] = ""
            result["next_steps"] = [step for step in result["next_steps"]
                                    if not re.search(r"CNAPS|carte professionnelle", step, re.I)]
        return result
    except (ValueError, TypeError, json.JSONDecodeError, AttributeError):
        return fallback


def _secretariat_project_rows(entry, config):
    rows = [("Formation", config["label"]), ("Session et centre", entry.get("formation_date_souhaitee"))]
    if entry.get("cpf_montant"): rows.append(("Budget CPF déclaré", f"{entry['cpf_montant']} €"))
    funding = []
    if _yes(entry.get("france_travail")): funding.append("étude d’une possibilité de financement France Travail souhaitée")
    if _yes(entry.get("financement_perso")): funding.append("financement personnel possible")
    if funding: rows.append(("Financement envisagé", " ; ".join(funding)))
    if _yes(entry.get("devis")): rows.append(("Devis", "Un devis a été demandé"))
    return [(label, value) for label, value in rows if str(value or "").strip()]


def _build_secretariat_followup_email(entry, contact, logo_src="cid:integrale-academy-logo"):
    config = _secretariat_formation_config(entry.get("formation"))
    fallback = _secretariat_email_fallback(entry)
    facts = {key: entry.get(key, "") for key in ("formation_date_souhaitee", "formation_session_label", "formation_centre", "formation_date_examen", "devis", "rdv_status", "rdv_date", "rdv_time", "rdv_mode", "cpf_consulte", "cpf_montant", "france_travail", "france_travail_status", "ft_refus_ok", "financement_perso", "identite_numerique", "cnaps_ok", "cnaps_status", "notes")}
    facts.update({"code": entry.get("formation"), "intitule": config.get("label"),
                  "adresse_centre": config.get("location", ""), "tarif": config.get("price", ""),
                  "duree": config.get("duration", ""),
                  "objectif_certification": config.get("certification") or config.get("purpose", "")})
    formation_code = str(entry.get("formation") or "").strip().upper()
    if formation_code not in {"APS", "A3P"}:
        facts = {key: value for key, value in facts.items() if key not in {"cnaps_ok", "cnaps_status"}}
    system = """Tu produis uniquement un objet JSON valide avec summary_paragraphs (2 à 3 paragraphes, 130 à 220 mots au total), financing_message, cnaps_message et next_steps (2 à 4 éléments). Français naturel, professionnel, chaleureux et clair. Aucun HTML, Markdown, puce dans les paragraphes, salutation ou signature. Vous rédigez un message adressé directement au destinataire. Employez exclusivement vous, votre et vos. Ne mentionnez jamais son prénom et ne parlez jamais de lui à la troisième personne. N'invente aucune information et utilise les notes uniquement comme source factuelle, sans reproduire de note interne. L’introduction de remerciement est déjà affichée avant votre texte. Ne la répétez jamais. Le premier paragraphe doit commencer directement par “Vous souhaitez des renseignements concernant la formation…”. Ne présente jamais la demande de renseignements comme un souhait de s’inscrire, d’intégrer ou de suivre la formation. N’utilisez pas les expressions “Merci pour le temps”, “lors de notre échange” ou “notre échange au sujet de”. Un souhait France Travail n'est jamais une demande déposée, en cours ou validée. Sans statut explicite, indiquez : « Vous souhaitez étudier avec notre équipe la possibilité d’une demande de financement auprès de France Travail. » Le CNAPS est applicable uniquement aux formations APS et A3P : pour toute autre formation, renvoie une chaîne vide dans cnaps_message et n'ajoute aucune étape CNAPS ou carte professionnelle. Distingue absence de carte, autorisation préalable, demande transmise, expiration et refus CNAPS. Ne répète pas mot pour mot le tableau factuel."""
    user = json.dumps({"code_formation": formation_code, "intitule_formation": config["label"],
                       "faits_autorises": facts}, ensure_ascii=False)
    first_name = _secretariat_display_first_name(entry.get("prenom") or contact.get("prenom") or str(entry.get("nom") or "").split(" ")[0])
    try:
        content = _validate_secretariat_ai_content(
            _crm_ai(system, user, max_tokens=900), fallback, entry, first_name
        )
    except Exception as exc:
        print("Compte rendu IA indisponible, fallback déterministe :", exc)
        content = fallback
    subject = f"Votre projet {config.get('short') or config['label']} – le résumé de notre échange"
    context = dict(prenom=first_name, formation=config, entry=entry,
                   content=content, project_rows=_secretariat_project_rows(entry, config), appointment=_secretariat_rdv(entry),
                   upcoming_sessions=_secretariat_upcoming_session_groups(formation_code, entry.get("formation_date_souhaitee", "")),
                   quote_url=entry.get("devis_url", ""), logo_src=logo_src,
                   show_cpf_badge=formation_code in ABANDONED_TRAINING_EMAIL_CONFIG)
    html_body = render_template(
        "emails/email_resume_echange_integrale.html",
        **context
    )
    plain = render_template("emails/email_resume_echange_integrale.txt", **context)
    return subject, plain, html_body


def _secretariat_preview_data(scheduled=False):
    return ({
        "id": "preview-secretariat", "formation": "APS", "nom": "Clément Martin",
        "email": "preview@example.invalid", "telephone": "0600000000",
        "formation_date_souhaitee": "Côte d’Azur — du 7 septembre au 9 octobre 2026",
        "cpf_consulte": "OUI", "cpf_montant": "2000", "france_travail": "OUI",
        "financement_perso": "OUI", "identite_numerique": "OUI", "cnaps_ok": "NON",
        "devis": "OUI", "rdv_status": "scheduled" if scheduled else "none",
        "rdv_date": "15 septembre 2026" if scheduled else "", "rdv_time": "10:30" if scheduled else "",
        "rdv_mode": "visioconférence" if scheduled else "",
    }, {"prenom": "Clément"})


@app.route("/admin/secretariat/email-preview")
@login_required
def secretariat_email_preview():
    entry, contact = _secretariat_preview_data(request.args.get("scenario") == "scheduled")
    _, _, html_body = _build_secretariat_followup_email(
        entry, contact, logo_src=url_for("static", filename="logo.png", _external=True)
    )
    return html_body


@app.route("/api/admin/secretariat/email-preview/send", methods=["POST"])
@login_required
def send_secretariat_email_preview():
    recipient = str((request.get_json(silent=True) or {}).get("email") or "").strip()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", recipient):
        return jsonify({"ok": False, "error": "Adresse de test invalide"}), 400
    entry, contact = _secretariat_preview_data(False)
    subject, plain, html_body = _build_secretariat_followup_email(entry, contact)
    if not send_email_html(recipient, f"[TEST] {subject}", plain, html_body):
        return jsonify({"ok": False, "error": "Échec de l’envoi de test"}), 502
    return jsonify({"ok": True})

def _crm_no_answer_message(contact):
    """Build the shared e-mail/SMS follow-up sent after an unanswered call."""
    formation = str(contact.get("formation") or "votre formation").strip()
    desp_type = str(contact.get("desp_type") or "").strip().upper()
    formation_key = {
        "APS": "APS", "A3P": "A3P", "SSIAP 1": "SSIAP", "SSIAP 3": "SSIAP3", "SSIAP": "SSIAP",
        "Chauffeur VTC": "VTC", "VTC": "VTC",
    }.get(formation)
    if formation == "DESP":
        formation_key = "DESP_VAE" if desp_type == "VAE" else "DESP_INIT"
    config = SECRETARIAT_FORMATIONS.get(formation_key, {})
    full_name = PLAN_FORMATIONS.get(formation_key) or config.get("label") or config.get("short") or formation
    calendly_url = config.get("calendly") or "https://calendly.com/integraleacademy/formation"
    return (
        "Bonjour,\n\n"
        f"J’ai tenté de vous joindre concernant notre formation {full_name}, mais je n’ai malheureusement pas réussi à vous joindre.\n\n"
        "Vous pouvez nous rappeler au 04 22 47 07 68 afin que nous puissions vous présenter notre formation en détails et répondre à toutes vos questions. "
        "Vous pouvez également me contacter sur mon portable au 07 43 58 22 64.\n\n"
        "Vous pouvez également réserver directement un créneau téléphonique avec notre équipe en cliquant sur le lien suivant : "
        f"{calendly_url}\n\n"
        "Nous restons à votre disposition et vous remercions par avance pour votre retour.\n\n"
        "Bien cordialement,\n\nCassandre MENARD\nResponsable commerciale Intégrale Academy"
    )


def _crm_named_template(data, kind, name):
    """Return a message template by its user-facing name (case insensitive)."""
    expected = str(name).strip().casefold()
    return next((item for item in data.get(f"crm_{kind}_templates", [])
                 if str(item.get("nom") or "").strip().casefold() == expected), None)


def _crm_remember_template_version(item):
    previous = {"nom": item.get("nom", ""), "sujet": item.get("sujet", ""),
                "contenu": item.get("contenu", ""),
                "date": item.get("updated_at") or item.get("created_at") or _crm_now()}
    item["versions"] = [previous, *(item.get("versions") or [])[:19]]


def _crm_register_training_booking_sms_once():
    """Publish the agreed text in SMS RDV once, keeping its history and later edits."""
    with _CRM_RECONCILIATION_LOCK:
        if _load_data_snapshot().get("crm_training_booking_sms_template_id"):
            return
        data = load_data()
        template = _crm_named_template(data, "sms", "SMS RDV")
        if template is None:
            template = {"id": str(uuid.uuid4()), "type": "sms", "nom": "SMS RDV",
                        "sujet": "", "categorie": "Général", "usage_count": 0,
                        "versions": [], "created_at": _crm_now()}
            data["crm_sms_templates"].append(template)
        elif template.get("contenu") != TRAINING_BOOKING_SMS:
            _crm_remember_template_version(template)
        template.update(contenu=TRAINING_BOOKING_SMS, updated_at=_crm_now())
        data["crm_training_booking_sms_template_id"] = template["id"]
        save_data(data)


CRM_RELANCE_EMAILS = {
    "interest": {
        "nom": "Votre projet est-il toujours d’actualité ?",
        "titre": "Et votre projet de formation ?",
        "sujet": "{{ formation }} — votre projet est-il toujours d’actualité ?",
        "contenu": (
            "Vous aviez manifesté votre intérêt pour la formation {{ formation }} chez Intégrale Academy.\n\n"
            "Êtes-vous toujours intéressé(e) par cette formation ?\n\n"
            "Vous pouvez simplement répondre à cet e-mail pour nous indiquer si :\n"
            "• vous souhaitez poursuivre votre projet ;\n"
            "• vous préférez le reporter à plus tard ;\n"
            "• vous n’êtes plus intéressé(e).\n\n"
            "Si votre projet est toujours d’actualité, nous pourrons faire le point ensemble sur les "
            "prochaines sessions, les démarches d’inscription et les possibilités de financement adaptées à "
            "votre situation.\n\n"
            "Vous pouvez réserver un rendez-vous téléphonique avec notre équipe grâce au bouton ci-dessous, "
            "au créneau qui vous convient.\n\n"
            "Un simple retour de votre part nous permettra de vous accompagner au mieux.\n\n"
            "Au plaisir d’avoir de vos nouvelles !"
        ),
    },
    "appointment": {
        "nom": "Faire le point sur votre dossier",
        "titre": "Faisons le point sur votre dossier",
        "sujet": "{{ formation }} — faisons le point sur votre dossier",
        "contenu": (
            "Je me permets de revenir vers vous concernant votre formation {{ formation }} afin que nous "
            "puissions faire le point ensemble sur votre dossier.\n\n"
            "Vous serait-il possible de réserver un rendez-vous téléphonique au créneau qui vous convient ? "
            "Nous pourrons répondre à vos questions et convenir ensemble de la prochaine étape.\n\n"
            "Si vous préférez, vous pouvez aussi me répondre directement par e-mail en m’indiquant vos "
            "disponibilités.\n\n"
            "Bien cordialement,"
        ),
    },
}


def _crm_relance_email_template(data, choice):
    if choice == "interest":
        saved = _crm_named_template(data, "email", "Pas de réponse relance")
        if saved:
            return saved
    elif choice == "appointment":
        template_id = data.get("crm_dossier_email_template_id")
        saved = next((row for row in data.get("crm_email_templates", []) if row.get("id") == template_id), None)
        if template_id and saved:
            return saved
    draft = CRM_RELANCE_EMAILS[choice]
    paragraphs = "".join("<p>" + html_module.escape(p).replace("\n", "<br>") + "</p>"
                         for p in draft["contenu"].split("\n\n"))
    button = '<p><a href="{{ lien_rdv_calendly }}" style="display:inline-block;padding:14px 22px;background:#102c5c;color:white;border-radius:8px;text-decoration:none">Réserver un rendez-vous téléphonique</a></p>'
    return {
        **draft, "contenu": render_template(
            "crm_email_wrapper.html", prenom="{{ prenom }}", formation="{{ formation }}",
            email_header_title=draft["titre"],
            contenu=f"<!-- EMAIL_CONTENT_START -->{paragraphs}<!-- EMAIL_CONTENT_END -->{button}",
        ),
    }


def _crm_register_dossier_email_once():
    """Add the existing follow-up to the library, respecting later edits or deletion."""
    with _CRM_RECONCILIATION_LOCK:
        if _load_data_snapshot().get("crm_dossier_email_template_id"):
            return
        data = load_data()
        template = _crm_named_template(data, "email", CRM_RELANCE_EMAILS["appointment"]["nom"])
        if template is None:
            with app.app_context():
                template = _crm_relance_email_template(data, "appointment")
            template.update(id=str(uuid.uuid4()), categorie="Relance", usage_count=0,
                            versions=[], created_at=_crm_now())
            data["crm_email_templates"].append(template)
        template["relance_choice"] = "appointment"
        data["crm_dossier_email_template_id"] = template["id"]
        save_data(data)


CRM_QUICK_REMINDER_TEMPLATE = "Rappel dans 5min"


def _crm_send_appointment_followup(
        data, contact, template_name, *, channels=("sms", "email"), email_template=None):
    """Send the e-mail and SMS bearing the configured appointment template name."""
    delivery = {"sms": False, "email": False}
    sms_template = _crm_named_template(data, "sms", template_name)
    email_template = email_template or _crm_named_template(data, "email", template_name)
    # Historical databases may not yet contain the newly named templates. Keep
    # the existing missed-call follow-up operational until an administrator
    # saves its custom versions in the library.
    if template_name == "Pas de réponse appel":
        fallback = _crm_no_answer_message(contact)
        sms_template = sms_template or {"contenu": fallback}
        email_template = email_template or {
            "sujet": f"Intégrale Academy — Votre formation {contact.get('formation') or ''}".strip(),
            "contenu": fallback,
        }
    if "sms" in channels and sms_template and contact.get("telephone"):
        sms_body = _crm_resolve_message_variables(
            sms_template.get("contenu"), contact, data_store=data
        )
        delivery["sms"] = bool(send_sms(contact.get("telephone"), sms_body))
        if delivery["sms"]:
            _crm_activity(contact, "sms", f"SMS « {template_name} » envoyé", sms_body, sms_body)
    if "email" in channels and email_template and contact.get("mail"):
        email_body = _crm_resolve_message_variables(
            email_template.get("contenu"), contact, html=True, data_store=data
        )
        email_html = _crm_email_html(email_body, contact, saved=True)
        subject = _crm_resolve_message_variables(
            email_template.get("sujet") or template_name, contact, data_store=data
        )
        plain = html_module.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", email_body))).strip()
        delivery["email"] = _crm_send_email_html(
            contact.get("mail"), subject, plain, email_html,
            template=email_template,
        )
        if delivery["email"]:
            _crm_activity(contact, "email", f"E-mail « {email_template.get('nom') or template_name} » envoyé", subject, email_html)
    return delivery


def _crm_claim_ft_refusal(data, contact, scope, decision, channel):
    """Commit an at-most-once claim BEFORE any external delivery.

    A crash or ambiguous transport failure stays claimed: automatically retrying
    could send the same refusal twice. Existing historical sends seed the ledger.
    """
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    cycle = decision.get("cycle") or "undated"
    submitted_at = decision.get("submitted_at")
    legacy = [item for item in contact.get("activities", [])
              if "« FT refusé » envoyé" in str(item.get("title") or "")
              and item.get("kind") == channel]
    if channel == "crm":
        legacy = [item for item in data.get("crm_notifications", [])
                  if item.get("kind") == "funding_refused"
                  and item.get("contact_id") == contact.get("id")
                  and item.get("source_wedof_folder_id") == scope]
    legacy_seen = any(
        submitted_at is None or (_funding_timestamp(item.get("date")) or 0)
        >= submitted_at for item in legacy
    )
    with _wedof_connect() as db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("""
            SELECT 1 FROM crm_ft_refusal_deliveries
            WHERE contact_id=? AND scope=? AND channel=? LIMIT 1
        """, (str(contact["id"]), scope, channel)).fetchone():
            legacy_seen = False
        # An undated event later enriched with a submission date is the same
        # event unless that submission demonstrably happened after the claim.
        undated = db.execute("""
            SELECT claimed_at FROM crm_ft_refusal_deliveries
            WHERE contact_id=? AND scope=? AND cycle='undated' AND channel=?
        """, (str(contact["id"]), scope, channel)).fetchone()
        if undated and (submitted_at is None or submitted_at <= (
                _funding_timestamp(undated["claimed_at"]) or 0)):
            return False
        if cycle == "undated" and db.execute("""
            SELECT 1 FROM crm_ft_refusal_deliveries
            WHERE contact_id=? AND scope=? AND channel=? LIMIT 1
        """, (str(contact["id"]), scope, channel)).fetchone():
            return False
        inserted = db.execute("""
            INSERT OR IGNORE INTO crm_ft_refusal_deliveries
                (contact_id, scope, cycle, channel, status, claimed_at)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (str(contact["id"]), scope, cycle, channel,
              "legacy" if legacy_seen else "claimed", now)).rowcount
    return bool(inserted and not legacy_seen)


def _crm_send_ft_refusal_messages(data, contact, *, scope="", decision=None):
    """Send once per confirmed funding decision, independently for each channel."""
    delivery = {"sms": False, "email": False}
    if excludes_france_travail(contact):
        return delivery
    if decision is None:
        # The manual timeline is an explicit decision, not a Intégrale EDOF inference.
        if (contact.get("statut_demande_financement_ft_source") != "manual"
                or contact.get("statut_demande_financement_ft") != "refusee"):
            return delivery
        latest = _wedof_latest_linked_resource(contact["id"])
        scope = str(latest.get("stable_id") or "manual")
        decision = france_travail_decision(latest.get("payload") or {})
        decision = decision or {"cycle": "undated", "submitted_at": None}
    for channel, address in (("sms", "telephone"), ("email", "mail")):
        if (not contact.get(address)
                or not _crm_named_template(data, channel, "FT refusé")):
            continue
        if not _crm_claim_ft_refusal(data, contact, scope, decision, channel):
            continue
        token = _FT_REFUSAL_DELIVERY.set(True)
        try:
            with app.app_context():
                result = _crm_send_appointment_followup(
                    data, contact, "FT refusé", channels=(channel,),
                )
            delivery[channel] = bool(result.get(channel))
        except Exception:
            app.logger.warning("FT refusal delivery uncertain; automatic retry blocked (%s)", channel)
        finally:
            _FT_REFUSAL_DELIVERY.reset(token)
        with _wedof_connect() as db:
            db.execute("""
                UPDATE crm_ft_refusal_deliveries SET status=?
                WHERE contact_id=? AND scope=? AND cycle=? AND channel=?
            """, ("sent" if delivery[channel] else "failed_or_unknown",
                  str(contact["id"]), scope, decision.get("cycle") or "undated", channel))
    return delivery


def _crm_ai(system_prompt, user_prompt, max_tokens=500):
    """Single, testable entry point for the CRM writing assistants."""
    if not os.getenv("OPENAI_API_KEY"):
        raise RuntimeError("OPENAI_API_KEY non configurée")
    client = OpenAI(api_key=os.getenv("OPENAI_API_KEY"), timeout=20)
    response = client.chat.completions.create(
        model=os.getenv("OPENAI_MODEL", "gpt-4o-mini"),
        messages=[{"role": "system", "content": system_prompt},
                  {"role": "user", "content": user_prompt}],
        temperature=0.2, max_tokens=max_tokens,
    )
    result = (response.choices[0].message.content or "").strip()
    if not result:
        raise ValueError("Réponse vide du service IA")
    return result


def _candidate_ai_content(response, allow_markdown=False):
    choices = getattr(response, "choices", None)
    if not choices:
        raise CandidateAIResponseError("empty_response")
    choice = choices[0]
    if getattr(choice, "finish_reason", None) == "length":
        raise CandidateAIResponseError("truncated_response", "L’analyse générée était incomplète. Veuillez réessayer.")
    message = getattr(choice, "message", None)
    if message is None:
        raise CandidateAIResponseError("empty_response")
    if getattr(message, "refusal", None):
        raise CandidateAIResponseError("model_refusal")
    content = (getattr(message, "content", None) or "").strip()
    if not content:
        raise CandidateAIResponseError("empty_response")
    if allow_markdown:
        content = re.sub(r"^\s*```(?:json)?\s*", "", content, count=1, flags=re.I)
        content = re.sub(r"\s*```\s*$", "", content, count=1).strip()
        start, end = content.find("{"), content.rfind("}")
        if start < 0 or end < start:
            raise CandidateAIResponseError("invalid_json")
        content = content[start:end + 1]
    return content


def _json_schema_unsupported(exc):
    """N'autorise le repli que pour le 400 explicite du fournisseur."""
    if getattr(exc, "status_code", None) != 400:
        return False
    provider_text = " ".join(str(value) for value in (
        getattr(exc, "message", ""), getattr(exc, "body", ""), exc))
    lowered = provider_text.lower()
    return "json_schema" in lowered and any(marker in lowered for marker in (
        "not supported", "does not support", "unsupported", "n'est pas pris en charge"))


def _crm_ai_structured(system_prompt, user_prompt):
    if not os.getenv("OPENAI_API_KEY"):
        raise RuntimeError("OPENAI_API_KEY non configurée")
    client = OpenAI(api_key=os.getenv("OPENAI_API_KEY"), timeout=20)
    model = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
    common = {"model": model, "messages": [{"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt}], "temperature": 0.2, "max_tokens": 1600}
    structured_format = {"type": "json_schema", "json_schema": {
        "name": "candidate_ai_analysis", "strict": True, "schema": CANDIDATE_AI_RESPONSE_SCHEMA}}
    try:
        response = client.chat.completions.create(**common, response_format=structured_format)
        content = _candidate_ai_content(response)
    except Exception as exc:
        if not _json_schema_unsupported(exc):
            raise
        response = client.chat.completions.create(**common, response_format={"type": "json_object"})
        content = _candidate_ai_content(response, allow_markdown=True)
    try:
        decoded = json.loads(content)
    except (TypeError, json.JSONDecodeError) as exc:
        raise CandidateAIResponseError("invalid_json") from exc
    return validate_candidate_ai_analysis(decoded)


_CRM_AI_ANALYSIS_LOCKS = {}
_CRM_AI_ANALYSIS_LOCKS_GUARD = threading.Lock()


def build_candidate_ai_context(contact_id, data=None, now=None, *, fetch_live_vae=True):
    data = data or _load_data_snapshot()
    contact = _crm_contact(data, contact_id)
    if not contact:
        raise KeyError(contact_id)
    try:
        wedof = _wedof_contact_resources(contact_id, data)
    except Exception:
        wedof = []
    vae_tracking = None
    if (fetch_live_vae
            and str(contact.get("formation") or "").strip().upper() == "DESP"
            and str(contact.get("desp_type") or "").strip().upper() == "VAE"):
        try:
            from crm_cnaps_tracking import proxy_reglementaire
            remote = proxy_reglementaire(app, contact, http_get=requests.get, http_post=requests.post)
            response = remote[0] if isinstance(remote, tuple) else remote
            status = remote[1] if isinstance(remote, tuple) else response.status_code
            payload = response.get_json(silent=True) if status == 200 else None
            vae_tracking = payload.get("vae") if isinstance(payload, dict) else None
        except Exception as exc:
            # L'indisponibilité du SI stagiaires ne doit pas bloquer toute l'analyse.
            app.logger.warning("Suivi VAE indisponible pour l'analyse IA (%s)", type(exc).__name__)
            vae_tracking = None
    return _build_candidate_ai_context(
        contact, data, calculate_candidate_integration_score(
            contact, data.get("crm_cnaps_scoring_snapshots", {}).get(str(contact_id))),
        wedof, now, vae_tracking)


def generate_candidate_ai_analysis(context):
    """Génère une sortie structurée puis conserve la validation métier locale."""
    user_message = json.dumps({"candidate_context": context}, ensure_ascii=False)
    model_result = _crm_ai_structured(AI_CANDIDATE_SYSTEM_PROMPT, user_message)
    return finalize_candidate_ai_analysis(model_result, context)


def get_candidate_ai_analysis_state(contact_id, data=None):
    data = data or _load_data_snapshot()
    stored = data.get("crm_ai_candidate_analyses", {}).get(contact_id)
    enabled = bool(os.getenv("OPENAI_API_KEY"))
    if not stored:
        return {"enabled": enabled, "status": "never_generated" if enabled else "unavailable",
            "stale": False, "result": None,
            "message": None if enabled else "Analyse IA indisponible : la configuration du service IA est manquante."}
    # L'affichage d'une analyse existante ne doit jamais déclencher un appel
    # vers Gestion Stagiaires. Les données réglementaires déjà enregistrées
    # dans le CRM suffisent à déterminer si l'analyse locale est périmée.
    stale = (stored.get("source_hash") != compute_candidate_ai_source_hash(
        build_candidate_ai_context(contact_id, data, fetch_live_vae=False))
             or stored.get("analysis_version") != AI_CANDIDATE_ANALYSIS_VERSION
             or stored.get("prompt_version") != AI_CANDIDATE_PROMPT_VERSION)
    return {"enabled": enabled, "status": "stale" if stale else "fresh", "stale": stale,
        "generated_at": stored.get("generated_at"), "generated_by": stored.get("generated_by_name"),
        "analysis_version": stored.get("analysis_version"), "prompt_version": stored.get("prompt_version"),
        "result": stored.get("result"), "message": stored.get("last_error")}


def _gestion_stagiaires_payload(contact):
    """Contrat JSON envoyé à l'application Gestion stagiaires."""
    from crm_cnaps_tracking import crm_contact_identity
    return {
        "source": "integrale-connect-crm", "crm_contact_id": contact["id"],
        **crm_contact_identity(contact),
        "formation": contact.get("formation", ""), "parcours": contact.get("desp_type", ""),
        "centre": contact.get("lieu", ""), "session": contact.get("dates_formation", ""),
        "commentaires": contact.get("commentaires", ""),
    }


# --------------- Intégrale EDOF (cache local en lecture seule) ---------------
_WEDOF_SYNC_LOCK = threading.Lock()
_WEDOF_POLLER_STARTED = False
_WEDOF_POLLER_STOP = threading.Event()
_WEDOF_FUNDING_CACHE_LOCK = threading.RLock()
_WEDOF_FUNDING_CACHE_KEY = None
_WEDOF_FUNDING_CACHE_VALUE = None
_WEDOF_CPF_STATE_CACHE_VALUE = {}
_WEDOF_FUNDING_CACHE_AT = 0.0
WEDOF_CONTACT_OPEN_REFRESH_MIN_AGE_SECONDS = 30 * 60
WEDOF_CONTACT_REFRESH_LOCK_SECONDS = 2 * 60
WEDOF_CONTACT_REFRESH_RETRY_SECONDS = 5 * 60


def _wedof_db_path():
    """Place le cache à côté de data.json, sauf surcharge explicite."""
    return os.getenv("WEDOF_DB_PATH") or os.path.join(
        os.path.dirname(DATA_FILE) or ".", "wedof.sqlite3"
    )


def _wedof_db_signature():
    """Track both SQLite and its WAL because synchronisation runs in WAL mode."""
    path = os.path.abspath(_wedof_db_path())
    signature = [path]
    for candidate in (path, f"{path}-wal"):
        try:
            stat = os.stat(candidate)
            # A read connection can create/remove an empty WAL without any
            # data change. Treat that as absent so concurrent reads share caches.
            signature.append(None if candidate != path and stat.st_size == 0
                             else (stat.st_ino, stat.st_size, stat.st_mtime_ns))
        except OSError:
            signature.append(None)
    return tuple(signature)


@contextmanager
def _wedof_connect():
    """Commit/roll back and close each cache connection, including failures."""
    path = _wedof_db_path()
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    connection = sqlite3.connect(path, timeout=10)
    try:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 10000")
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA foreign_keys = ON")
        connection.executescript("""
            CREATE TABLE IF NOT EXISTS wedof_resources (
                resource_type TEXT NOT NULL,
                stable_id TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                remote_date TEXT,
                synced_at TEXT NOT NULL,
                PRIMARY KEY (resource_type, stable_id)
            );
            CREATE TABLE IF NOT EXISTS wedof_contact_links (
                contact_id TEXT NOT NULL,
                resource_type TEXT NOT NULL,
                resource_id TEXT NOT NULL,
                attendee_id TEXT,
                match_method TEXT NOT NULL,
                linked_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (resource_type, resource_id),
                FOREIGN KEY (resource_type, resource_id)
                    REFERENCES wedof_resources(resource_type, stable_id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_wedof_links_contact
                ON wedof_contact_links(contact_id);
            CREATE TABLE IF NOT EXISTS wedof_sync_state (
                sync_key TEXT PRIMARY KEY,
                value_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS crm_hidden_cpf_folders (
                folder_id TEXT NOT NULL PRIMARY KEY
            );
            CREATE TABLE IF NOT EXISTS wedof_webhook_deliveries (
                delivery_id TEXT PRIMARY KEY,
                processed_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS wedof_contact_refresh_state (
                resource_type TEXT NOT NULL,
                resource_id TEXT NOT NULL,
                last_attempt_at REAL NOT NULL DEFAULT 0,
                last_success_at REAL NOT NULL DEFAULT 0,
                last_error TEXT NOT NULL DEFAULT '',
                lease_token TEXT NOT NULL DEFAULT '',
                lease_expires_at REAL NOT NULL DEFAULT 0,
                PRIMARY KEY (resource_type, resource_id)
            );
            CREATE TABLE IF NOT EXISTS crm_ft_refusal_deliveries (
                contact_id TEXT NOT NULL,
                scope TEXT NOT NULL,
                cycle TEXT NOT NULL,
                channel TEXT NOT NULL,
                status TEXT NOT NULL,
                claimed_at TEXT NOT NULL,
                PRIMARY KEY (contact_id, scope, cycle, channel)
            );
        """)
        connection.commit()
        with connection:
            yield connection
    finally:
        connection.close()


def _wedof_now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def _wedof_resource_age_seconds(resource):
    """Retourne l'âge du cache d'un dossier, ou ``None`` si la date est illisible."""
    value = str((resource or {}).get("synced_at") or "").strip()
    if not value:
        return None
    try:
        parsed = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.timezone.utc)
    return max(0.0, time.time() - parsed.timestamp())


def _wedof_begin_contact_refresh(resource_id, *, automatic):
    """Prend un bail SQLite partagé par tous les workers CRM.

    Le compteur central protège le quota entre applications. Ce bail plus fin
    évite en complément que deux onglets ou workers relisent simultanément le
    même dossier. Après un échec automatique, un court délai empêche une rafale
    de nouvelles tentatives à chaque ouverture de fiche.
    """
    now = time.time()
    token = uuid.uuid4().hex
    with _wedof_connect() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("""
            SELECT last_attempt_at, last_error, lease_expires_at
            FROM wedof_contact_refresh_state
            WHERE resource_type='registrationFolder' AND resource_id=?
        """, (resource_id,)).fetchone()
        if row and float(row["lease_expires_at"] or 0) > now:
            return {"acquired": False, "reason": "refresh_in_progress"}
        if (automatic and row and str(row["last_error"] or "")
                and now - float(row["last_attempt_at"] or 0)
                < WEDOF_CONTACT_REFRESH_RETRY_SECONDS):
            retry_after = max(
                1,
                int(WEDOF_CONTACT_REFRESH_RETRY_SECONDS
                    - (now - float(row["last_attempt_at"] or 0))),
            )
            return {
                "acquired": False,
                "reason": "retry_cooldown",
                "retry_after_seconds": retry_after,
            }
        db.execute("""
            INSERT INTO wedof_contact_refresh_state
                (resource_type, resource_id, last_attempt_at, last_error,
                 lease_token, lease_expires_at)
            VALUES ('registrationFolder', ?, ?, 'refresh_in_progress', ?, ?)
            ON CONFLICT(resource_type, resource_id) DO UPDATE SET
                last_attempt_at=excluded.last_attempt_at,
                last_error=excluded.last_error,
                lease_token=excluded.lease_token,
                lease_expires_at=excluded.lease_expires_at
        """, (
            resource_id, now, token,
            now + WEDOF_CONTACT_REFRESH_LOCK_SECONDS,
        ))
    return {"acquired": True, "token": token}


def _wedof_finish_contact_refresh(resource_id, token, *, error=""):
    """Libère le bail et mémorise le succès ou l'échec de la tentative."""
    clean_error = _wedof_clean(error) if error else ""
    now = time.time()
    with _wedof_connect() as db:
        db.execute("""
            UPDATE wedof_contact_refresh_state
            SET lease_token='', lease_expires_at=0,
                last_success_at=CASE WHEN ?='' THEN ? ELSE last_success_at END,
                last_error=?
            WHERE resource_type='registrationFolder' AND resource_id=?
              AND lease_token=?
        """, (clean_error, now, clean_error, resource_id, token))


def _wedof_cancel_contact_refresh(resource_id, token):
    """Libère un bail devenu inutile sans enregistrer un faux succès."""
    with _wedof_connect() as db:
        db.execute("""
            UPDATE wedof_contact_refresh_state
            SET lease_token='', lease_expires_at=0, last_error=''
            WHERE resource_type='registrationFolder' AND resource_id=?
              AND lease_token=?
        """, (resource_id, token))


def _wedof_clean(value):
    """Retire la clé de tout message provenant du réseau ou d'une exception."""
    text = str(value or "")
    secret = _edof_token()
    if secret:
        text = text.replace(secret, "[REDACTED]")
    text = re.sub(r"(?i)(x-api-key\s*[:=]\s*)[^\s,;]+", r"\1[REDACTED]", text)
    return text[:500]


def _wedof_items(payload):
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("items", "resources", "data", "registrationFolders"):
            if isinstance(payload.get(key), list):
                return payload[key]
    raise WedofAPIError("Format de liste Intégrale EDOF inattendu.")


def _wedof_attendee_values(folder):
    attendee = folder.get("attendee") if isinstance(folder.get("attendee"), dict) else {}
    emails = {
        _crm_normalize_email(attendee.get(key))
        for key in ("email", "mail", "emailAddress")
        if _crm_normalize_email(attendee.get(key))
    }
    phones = {
        _crm_normalize_phone(attendee.get(key))
        for key in ("phone", "telephone", "mobile", "phoneNumber")
        if _crm_normalize_phone(attendee.get(key))
    }
    attendee_id = attendee.get("externalId") or attendee.get("id")
    return emails, phones, str(attendee_id or "")


def _wedof_normalize_name(value):
    """Return an accent-insensitive identity value for Intégrale EDOF matching."""
    decomposed = unicodedata.normalize("NFKD", str(value or "").strip())
    without_accents = "".join(
        character for character in decomposed
        if not unicodedata.combining(character)
    )
    return re.sub(r"[^\w]+", " ", without_accents, flags=re.UNICODE).strip().casefold()


def _wedof_attendee_name(folder):
    attendee = folder.get("attendee") if isinstance(folder.get("attendee"), dict) else {}
    first_name = next((attendee.get(key) for key in (
        "firstName", "firstname", "first_name", "givenName"
    ) if attendee.get(key)), "")
    last_name = next((attendee.get(key) for key in (
        "lastName", "lastname", "last_name", "familyName"
    ) if attendee.get(key)), "")
    return _wedof_normalize_name(first_name), _wedof_normalize_name(last_name)


_CRM_WEDOF_FORMATIONS = {"APS", "A3P", "DESP", "SSIAP 1", "SSIAP 3", "Chauffeur VTC"}
_CRM_WEDOF_CENTRES = {
    "cote_azur": "Côte d’Azur",
    "auvergne": "Auvergne",
    "paris": "Paris",
}
_FRENCH_MONTH_NAMES = (
    "janvier", "février", "mars", "avril", "mai", "juin",
    "juillet", "août", "septembre", "octobre", "novembre", "décembre",
)


def _wedof_value(payload, *paths):
    """Return the first non-empty value from dotted Intégrale EDOF payload paths."""
    for path in paths:
        value = payload
        for key in path.split("."):
            if not isinstance(value, dict):
                value = None
                break
            value = value.get(key)
        if value not in (None, ""):
            return value
    return ""


def _wedof_location_text(value):
    """Flatten the usual Intégrale EDOF address variants into searchable text."""
    if isinstance(value, (list, tuple)):
        parts = [_wedof_location_text(item) for item in value]
        return ", ".join(part for part in parts if part)
    if not isinstance(value, dict):
        return str(value or "").strip()

    preferred_keys = (
        "name", "label", "city", "locality", "addressLocality", "town",
        "postalCode", "zipCode", "postcode", "streetAddress", "address",
        "fullAddress",
    )
    parts = []
    for key in preferred_keys:
        part = _wedof_location_text(value.get(key))
        if part and part not in parts:
            parts.append(part)
    return ", ".join(parts)


def _wedof_crm_training(title):
    """Translate a commercial CPF title to the finite CRM formation values."""
    original = str(title or "").strip()
    normalized = _wedof_normalize_name(original)
    if (re.search(r"\bdesp\b", normalized)
            or "dirigeant d entreprise de securite" in normalized
            or "cqp dirigeant" in normalized):
        is_vae = "vae" in normalized or "validation des acquis" in normalized
        return "DESP", "VAE" if is_vae else "INITIAL"
    if (re.search(r"\ba3p\b", normalized)
            or "agent de protection physique des personnes" in normalized):
        return "A3P", ""
    if is_ssiap3(normalized) or "service de securite incendie et d assistance a personnes 3" in normalized:
        return "SSIAP 3", ""
    if (re.search(r"\bssiap\s*1\b", normalized)
            or "service de securite incendie et d assistance a personnes 1" in normalized):
        return "SSIAP 1", ""
    if re.search(r"\bvtc\b", normalized) or "chauffeur vtc" in normalized:
        return "Chauffeur VTC", ""
    if (re.search(r"\baps\b", normalized)
            or "agent de prevention et de securite" in normalized):
        return "APS", ""
    return original, ""


def _wedof_date(value):
    if isinstance(value, datetime.datetime):
        return value.date()
    if isinstance(value, datetime.date):
        return value
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.date.fromisoformat(text[:10])
    except ValueError:
        pass
    for date_format in ("%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.datetime.strptime(text[:10], date_format).date()
        except ValueError:
            continue
    return None


def _wedof_date_range_label(start, end):
    if not start and not end:
        return ""
    if not start:
        return f"Jusqu’au {end.day} {_FRENCH_MONTH_NAMES[end.month - 1]} {end.year}"
    if not end:
        return f"À partir du {start.day} {_FRENCH_MONTH_NAMES[start.month - 1]} {start.year}"
    start_month = _FRENCH_MONTH_NAMES[start.month - 1]
    end_month = _FRENCH_MONTH_NAMES[end.month - 1]
    if start.year == end.year and start.month == end.month:
        return f"Du {start.day} au {end.day} {end_month} {end.year}"
    if start.year == end.year:
        return f"Du {start.day} {start_month} au {end.day} {end_month} {end.year}"
    return (
        f"Du {start.day} {start_month} {start.year} "
        f"au {end.day} {end_month} {end.year}"
    )


def _wedof_crm_centre_code(location):
    normalized = _wedof_normalize_name(_wedof_location_text(location))
    if any(marker in normalized for marker in (
        "cote d azur", "puget sur argens", "frejus", "83480", " var",
    )):
        return "cote_azur"
    if any(marker in normalized for marker in (
        "auvergne", "aurillac", "arpajon sur cere", "cantal",
    )):
        return "auvergne"
    if "paris" in normalized or "ile de france" in normalized:
        return "paris"
    return ""


def _wedof_session_code(formation, desp_type):
    if formation == "DESP":
        return "DESP_VAE" if desp_type == "VAE" else "DESP_INIT"
    return {
        "APS": "APS", "A3P": "A3P", "SSIAP 1": "SSIAP", "SSIAP 3": "SSIAP3",
        "Chauffeur VTC": "VTC",
    }.get(formation, "")


def _wedof_crm_session(data, formation, desp_type, raw_location, start, end):
    """Resolve Intégrale EDOF dates/address to the exact selectable CRM session."""
    centre_code = _wedof_crm_centre_code(raw_location)
    session_code = _wedof_session_code(formation, desp_type)
    candidates = []
    if session_code and (start or end):
        for candidate_centre, formations in get_formation_sessions(data).items():
            for row in formations.get(session_code, []):
                label = str(row.get("label") or "").strip()
                row_start, row_end = _session_date_range(label)
                if not label:
                    continue
                if start and row_start != start:
                    continue
                if end and row_end != end:
                    continue
                candidates.append((candidate_centre, label))

    # The address wins when the same dates exist at several campuses.
    if centre_code:
        same_centre = [candidate for candidate in candidates if candidate[0] == centre_code]
        candidates = same_centre or []
    unique_candidates = list(dict.fromkeys(candidates))
    if len(unique_candidates) == 1:
        centre_code, session_label = unique_candidates[0]
    else:
        session_label = _wedof_date_range_label(start, end)

    location = _CRM_WEDOF_CENTRES.get(
        centre_code, _wedof_location_text(raw_location)
    )
    return location, session_label


def _wedof_contact_payload(folder, data=None):
    """Extrait les informations utiles à une piste sans altérer le JSON Intégrale EDOF."""
    attendee = _wedof_value(folder, "attendee", "learner", "trainee")
    attendee = attendee if isinstance(attendee, dict) else {}
    first_name = next((attendee.get(key) for key in (
        "firstName", "firstname", "first_name", "givenName"
    ) if attendee.get(key)), "")
    last_name = next((attendee.get(key) for key in (
        "lastName", "lastname", "last_name", "familyName"
    ) if attendee.get(key)), "")
    email = next((attendee.get(key) for key in (
        "email", "mail", "emailAddress"
    ) if attendee.get(key)), "")
    phone = next((attendee.get(key) for key in (
        "phoneNumber", "phone", "telephone", "mobile"
    ) if attendee.get(key)), "")
    raw_formation = _wedof_value(
        folder, "trainingActionInfo.title", "training.title",
        "trainingAction.title", "trainingTitle", "title",
    )
    formation, desp_type = _wedof_crm_training(raw_formation)
    raw_location = _wedof_value(
        folder, "trainingActionInfo.address", "trainingActionInfo.location",
        "training.address", "training.location", "location.name", "location",
        "session.location", "session.address",
    )
    start = _wedof_date(_wedof_value(
        folder, "trainingActionInfo.sessionStartDate", "session.startDate",
        "session.start", "startDate",
    ))
    end = _wedof_date(_wedof_value(
        folder, "trainingActionInfo.sessionEndDate", "session.endDate",
        "session.end", "endDate",
    ))
    location, dates = _wedof_crm_session(
        data, formation, desp_type, raw_location, start, end,
    )
    stable_id = str(folder.get("externalId") or "").strip()
    return {
        "prenom": str(first_name or "").strip(),
        "nom": str(last_name or "").strip(),
        "mail": str(email or "").strip(),
        "telephone": str(phone or "").strip(),
        "formation": str(formation or "").strip(),
        "desp_type": desp_type,
        "lieu": str(location or "").strip(),
        "dates_formation": dates,
        "cpf": "OUI",
        "commentaire": f"Demande CPF reçue via Intégrale EDOF · dossier {stable_id}",
    }


def _wedof_has_usable_identity(payload):
    """Empêche la création d'une piste vide si Intégrale EDOF omet l'identité."""
    return bool(
        _crm_normalize_email(payload.get("mail"))
        or _crm_normalize_phone(payload.get("telephone"))
        or (
            _crm_normalize_name(payload.get("prenom"))
            and _crm_normalize_name(payload.get("nom"))
        )
    )


WEDOF_CPF_LEAD_START_DATE = datetime.date(2026, 8, 12)


def _wedof_folder_creation_date(folder):
    """Retourne la date de création Intégrale EDOF, sans utiliser une date de mise à jour."""
    raw_value = next((folder.get(key) for key in (
        "createdAt", "createdOn", "dateCreated", "creationDate",
    ) if folder.get(key)), None)
    if not raw_value:
        return None
    try:
        return datetime.date.fromisoformat(str(raw_value).strip()[:10])
    except (TypeError, ValueError):
        return None


def _wedof_is_open_cpf_request(folder):
    """Autorise uniquement les nouveaux dossiers CPF reçus depuis le 12/08/2026."""
    folder_type = re.sub(
        r"[^a-z0-9]", "", unicodedata.normalize(
            "NFD", str(folder.get("type") or "")
        ).encode("ascii", "ignore").decode().lower(),
    )
    created_on = _wedof_folder_creation_date(folder)
    if folder_type != "cpf" or created_on is None:
        return False
    if created_on < WEDOF_CPF_LEAD_START_DATE:
        return False

    state = re.sub(
        r"[^a-z0-9]", "",
        unicodedata.normalize("NFD", str(
            folder.get("state") or folder.get("status")
            or folder.get("registrationState") or ""
        )).encode("ascii", "ignore").decode().lower(),
    )
    terminal_states = {
        "intraining", "terminated", "servicedonedeclared",
        "servicedonevalidated", "notbillable", "tobill", "billed", "paid",
        "cancelled", "canceled", "refused", "rejected", "abandoned",
    }
    if state in terminal_states:
        return False
    session_end = _wedof_value(
        folder, "trainingActionInfo.sessionEndDate", "session.endDate",
        "session.end", "endDate",
    )
    if session_end:
        try:
            end_date = datetime.date.fromisoformat(str(session_end).strip()[:10])
            if end_date < datetime.datetime.now(pytz.timezone("Europe/Paris")).date():
                return False
        except ValueError:
            pass
    return True


def _wedof_is_cpf_folder(folder):
    """Indique si le dossier Intégrale EDOF provient de Mon Compte Formation."""
    folder_type = unicodedata.normalize(
        "NFD", str(folder.get("type") or "")
    ).encode("ascii", "ignore").decode().casefold()
    return re.sub(r"[^a-z0-9]", "", folder_type) == "cpf"


def _wedof_activity(contact, title, detail):
    """Ajoute une activité utilisable aussi hors d'un contexte de requête Flask."""
    contact.setdefault("activities", []).insert(0, {
        "id": str(uuid.uuid4()), "date": _crm_now(), "kind": "inbound_request",
        "title": title, "detail": detail, "preview": "",
        "author": "Automatisation Intégrale EDOF",
    })


def _wedof_new_crm_contact(data, payload, stable_id):
    """Construit une piste CRM complète à partir d'une demande Mon Compte Formation."""
    now = _crm_now()
    contact = {
        "id": str(uuid.uuid4()),
        "prenom": _crm_format_first_name(payload.get("prenom")),
        "nom": _crm_format_last_name(payload.get("nom")),
        "telephone": str(payload.get("telephone") or "").strip(),
        "mail": str(payload.get("mail") or "").strip(),
        "formation": str(payload.get("formation") or "").strip(),
        "lieu": str(payload.get("lieu") or "").strip(),
        "statut": next((status for status in _crm_statuses(data)
                         if status not in CRM_RESERVED_STATUSES), "Nouveaux"),
        "dates_formation": str(payload.get("dates_formation") or "").strip(),
        "cpf": "OUI", "cpf_montant": "", "carte_pro": "",
        "antecedents": "", "garde_vue": "", "titre_sejour": "",
        "titre_sejour_cnaps": "", "compte_cnaps": "", "cnaps_username": "",
        "cnaps_birth_year": "", "cnaps_password": "", "integration_dracar": "",
        "desp_type": str(payload.get("desp_type") or "").strip(),
        "identite_creation": "", "identite_ok": "", "financement_ft": "",
        "statut_demande_financement_ft": "", "montant_accorde_ft": "",
        "financement_perso_possible": "", "refus_ft_perso": "",
        "reste_a_charge_perso": "", "inscrit_ft": "", "relance_date": "",
        "statut_secondaire": "", "origine": "Mon Compte Formation",
        "commentaires": f"Demande CPF reçue automatiquement via Intégrale EDOF · dossier {stable_id}.",
        "created_at": now, "updated_at": now, "activities": [],
        "source": "wedof_cpf", "source_wedof_folder_id": stable_id,
    }
    _wedof_activity(
        contact,
        "Piste créée depuis Mon Compte Formation",
        f"Dossier CPF {stable_id} synchronisé automatiquement via Intégrale EDOF.",
    )
    return contact


def _wedof_apply_contact_details(contact, payload):
    """Fill or repair CRM-select values from an already linked CPF folder."""
    changed_fields = []
    source_is_wedof = contact.get("source") == "wedof_cpf"

    incoming_formation = str(payload.get("formation") or "").strip()
    current_formation = str(contact.get("formation") or "").strip()
    if (incoming_formation in _CRM_WEDOF_FORMATIONS
            and (_crm_is_empty(current_formation)
                 or (source_is_wedof
                     and current_formation not in _CRM_WEDOF_FORMATIONS))):
        contact["formation"] = incoming_formation
        current_formation = incoming_formation
        changed_fields.append("formation")

    incoming_desp_type = str(payload.get("desp_type") or "").strip()
    current_desp_type = str(contact.get("desp_type") or "").strip()
    if (current_formation == "DESP" and incoming_desp_type in {"INITIAL", "VAE"}
            and (_crm_is_empty(current_desp_type)
                 or (source_is_wedof
                     and current_desp_type not in {"INITIAL", "VAE"}))):
        contact["desp_type"] = incoming_desp_type
        changed_fields.append("parcours DESP")

    incoming_location = str(payload.get("lieu") or "").strip()
    current_location = str(contact.get("lieu") or "").strip()
    canonical_locations = set(_CRM_WEDOF_CENTRES.values())
    if (incoming_location
            and (_crm_is_empty(current_location)
                 or (source_is_wedof
                     and incoming_location in canonical_locations
                     and current_location not in canonical_locations))):
        contact["lieu"] = incoming_location
        changed_fields.append("lieu")

    incoming_dates = str(payload.get("dates_formation") or "").strip()
    current_dates = str(contact.get("dates_formation") or "").strip()
    legacy_machine_dates = bool(
        re.search(r"\d{4}-\d{2}-\d{2}", current_dates)
        or " → " in current_dates
    )
    if (incoming_dates
            and (_crm_is_empty(current_dates)
                 or (source_is_wedof and legacy_machine_dates))):
        contact["dates_formation"] = incoming_dates
        changed_fields.append("dates souhaitées")

    if changed_fields:
        contact["updated_at"] = _crm_now()
    return changed_fields


def _wedof_contact_name_matches(folder, contact):
    """Compare l'identité sans jamais modifier l'orthographe stockée dans le CRM."""
    first_name, last_name = _wedof_attendee_name(folder)
    return bool(
        first_name
        and last_name
        and _wedof_normalize_name(contact.get("prenom")) == first_name
        and _wedof_normalize_name(contact.get("nom")) == last_name
    )


def _wedof_match_contact(folder, contacts):
    emails, phones, _ = _wedof_attendee_values(folder)
    email_matches = [
        contact for contact in contacts
        if _crm_normalize_email(contact.get("mail")) in emails
    ]
    if emails and len(email_matches) == 1:
        return email_matches[0], "email"
    phone_matches = [
        contact for contact in contacts
        if _crm_normalize_phone(contact.get("telephone")) in phones
    ]
    if phones and len(phone_matches) == 1:
        return phone_matches[0], "phone"

    first_name, last_name = _wedof_attendee_name(folder)
    if not first_name or not last_name:
        return None, None
    name_matches = [
        contact for contact in contacts
        if _wedof_normalize_name(contact.get("prenom")) == first_name
        and _wedof_normalize_name(contact.get("nom")) == last_name
        and (not emails or not _crm_normalize_email(contact.get("mail"))
             or _crm_normalize_email(contact.get("mail")) in emails)
        and (not phones or not _crm_normalize_phone(contact.get("telephone"))
             or _crm_normalize_phone(contact.get("telephone")) in phones)
    ]
    if len(name_matches) == 1:
        return name_matches[0], "name"
    return None, None


def _wedof_latest_linked_resource(contact_id):
    resources = []
    with _wedof_connect() as db:
        for row in db.execute("""
            SELECT r.stable_id, r.payload_json, r.remote_date, r.synced_at
            FROM wedof_resources r JOIN wedof_contact_links l
              ON r.resource_type=l.resource_type AND r.stable_id=l.resource_id
            WHERE l.contact_id=? AND r.resource_type='registrationFolder'
        """, (str(contact_id),)):
            try:
                resources.append({**dict(row), "payload": json.loads(row["payload_json"])})
            except (TypeError, ValueError):
                continue
    return max(resources, key=lambda item: _wedof_folder_recency_key(
        item["payload"], fallback=item["remote_date"] or item["synced_at"],
        stable_id=item["stable_id"],
    ), default={})


def _crm_repair_unconfirmed_ft_refusal(contact, live_status=None):
    """Archive and remove only invalid automatic funding follow-ups."""
    excluded = excludes_france_travail(contact)
    automatic = (contact.get("statut_demande_financement_ft_source") != "manual"
                 and not (contact.get("statut_secondaire_source") == "manual"
                          and contact.get("statut_secondaire") in CRM_FT_STATUS_BY_SECONDARY))
    invalid = excluded or (automatic and live_status is not None and live_status != "refusee")
    if not invalid:
        return False
    wrong_relances = [item for item in contact.get("relances", [])
                      if item.get("status") == "scheduled"
                      and item.get("source") == "wedof_ft_refusal"]
    wrong_status = (contact.get("statut_demande_financement_ft") == "refusee"
                    or (excluded and contact.get("statut_demande_financement_ft")))
    wrong_secondary = ((contact.get("statut_secondaire") == "Financement FT refusé"
                        or (excluded and contact.get("statut_secondaire") in CRM_FT_STATUS_BY_SECONDARY))
                       and (excluded or contact.get("statut_secondaire_source") != "manual"))
    if not (wrong_relances or wrong_status or wrong_secondary):
        return False
    now = _crm_now()
    contact.setdefault("funding_safety_history", []).append({
        "date": now,
        "reason": "non_ft_funding" if excluded else "unconfirmed_ft_refusal",
        "previous": {key: contact.get(key) for key in (
            "statut_demande_financement_ft", "statut_demande_financement_ft_source",
            "statut_secondaire", "statut_secondaire_source", "relance_date",
        )},
        "cancelled_automatic_relances": copy.deepcopy(wrong_relances),
    })
    if wrong_status or excluded:
        contact["statut_demande_financement_ft"] = "" if excluded else (live_status or "")
        contact.pop("statut_demande_financement_ft_source", None)
    if wrong_secondary:
        contact["statut_secondaire"] = ""
        contact.pop("statut_secondaire_source", None)
    if wrong_relances:
        contact["relances"] = [item for item in contact["relances"] if item not in wrong_relances]
        # Clear the legacy scalar too, so normalization cannot recreate it.
        contact["relance_date"] = ""
        _crm_refresh_relance_date(contact)
    contact["ft_refusal_invalidated_before"] = now
    contact["ft_refusal_invalidated_at_epoch"] = time.time()
    _crm_activity(contact, "suivi", "Financement France Travail vérifié",
                  "Le financement courant ne justifie plus ce refus automatique : statut et relances corrigés. "
                  "Les informations précédentes sont conservées dans l’historique de correction.",
                  author_name="CRM")
    return True


def _crm_apply_confirmed_wedof_funding(data, contact):
    latest = _wedof_latest_linked_resource(contact["id"])
    decision = france_travail_decision(latest.get("payload") or {})
    live_status = decision["status"] if decision else ""
    changed = _crm_repair_unconfirmed_ft_refusal(contact, live_status)
    if excludes_france_travail(contact) or live_status != "refusee":
        return changed
    if (contact.get("statut_demande_financement_ft_source") == "manual"
            and contact.get("statut_demande_financement_ft") != "en_cours_instruction"):
        return changed
    if contact.get("statut_demande_financement_ft") != "refusee":
        contact["statut_demande_financement_ft"] = "refusee"
        changed = True
    if contact.pop("statut_demande_financement_ft_source", None):
        changed = True
    if (contact.get("statut_secondaire_source") != "manual"
            or contact.get("statut_secondaire") == "Financement FT en cours"):
        if contact.get("statut_secondaire") != "Financement FT refusé":
            contact["statut_secondaire"] = "Financement FT refusé"
            contact.pop("statut_secondaire_source", None)
            changed = True
    scope = str(latest["stable_id"])
    if _crm_claim_ft_refusal(data, contact, scope, decision, "crm"):
        _crm_add_funding_refusal_notifications(data, contact, scope)
        _crm_schedule_ft_refusal_relance(contact, source="wedof_ft_refusal", stable_id=scope)
        changed = True
    delivery = _crm_send_ft_refusal_messages(data, contact, scope=scope, decision=decision)
    return changed or any(delivery.values())


def _crm_repair_ft_funding_at_startup():
    """One reversible pass over cached evidence; no API calls or deliveries."""
    try:
        with _CRM_RECONCILIATION_LOCK:
            data = load_data()
            statuses = _wedof_funding_statuses_by_contact(data)
            repaired = sum(_crm_repair_unconfirmed_ft_refusal(
                contact, statuses.get(str(contact.get("id"))),
            ) for contact in data.get("crm_contacts", []))
            if repaired:
                save_data(data)
            app.logger.warning("FT funding safety audit completed: %s contact(s) repaired", repaired)
    except Exception as exc:
        app.logger.error("FT funding safety audit failed (%s)", type(exc).__name__)


def _wedof_store_page(
        items, data, page, total_count=None, *, update_sync_state=True):
    """Rapproche et persiste une page sans concurrencer une autre mutation CRM."""
    with _CRM_RECONCILIATION_LOCK:
        return _wedof_store_page_locked(
            items, data if data is not None else load_data(), page, total_count,
            update_sync_state=update_sync_state,
        )


def _wedof_store_page_locked(
        items, data, page, total_count=None, *, update_sync_state=True):
    contacts = data.setdefault("crm_contacts", [])
    now = _wedof_now()
    crm_changed = False
    created_contacts = 0
    linked_folders = 0
    pending_reviews = 0
    touched_contacts = set()
    with _wedof_connect() as db:
        for folder in items:
            if not isinstance(folder, dict) or not folder.get("externalId"):
                continue
            stable_id = str(folder["externalId"])
            previous_resource = db.execute("""
                SELECT payload_json FROM wedof_resources
                WHERE resource_type='registrationFolder' AND stable_id=?
            """, (stable_id,)).fetchone()
            if previous_resource:
                try:
                    folder = _wedof_merge_folder(
                        json.loads(previous_resource["payload_json"]), folder,
                    )
                except (TypeError, ValueError):
                    pass
            crm_payload = _wedof_contact_payload(folder, data)
            payload_json = json.dumps(folder, ensure_ascii=False, separators=(",", ":"))
            remote_date = _wedof_modified_at(folder)
            db.execute("""
                INSERT INTO wedof_resources
                    (resource_type, stable_id, payload_json, remote_date, synced_at)
                VALUES ('registrationFolder', ?, ?, ?, ?)
                ON CONFLICT(resource_type, stable_id) DO UPDATE SET
                    payload_json=excluded.payload_json,
                    remote_date=excluded.remote_date,
                    synced_at=excluded.synced_at
            """, (stable_id, payload_json, remote_date, now))
            existing = db.execute("""
                SELECT contact_id FROM wedof_contact_links
                WHERE resource_type='registrationFolder' AND resource_id=?
            """, (stable_id,)).fetchone()
            contact = None
            method = None
            if existing:
                contact = next((c for c in contacts if c.get("id") == existing["contact_id"]), None)
                method = "stable" if contact else None
            if not contact:
                contact, method = _wedof_match_contact(folder, contacts)
                if contact:
                    contact, _, _ = find_or_create_crm_contact(
                        data, crm_payload, "wedof_cpf", external_id=stable_id,
                        selected_contact_id=contact.get("id"),
                        ordered_coordinates=True, record_activity=False,
                    )
                    crm_changed = True
                    if contact:
                        _wedof_activity(
                            contact, "Nouvelle demande CPF reçue",
                            f"Dossier {stable_id} associé automatiquement via Intégrale EDOF.",
                        )
                elif (_wedof_has_usable_identity(crm_payload)
                      and _wedof_is_open_cpf_request(folder)):
                    proposed = _wedof_new_crm_contact(data, crm_payload, stable_id)
                    contact, inbound, created = find_or_create_crm_contact(
                        data, crm_payload, "wedof_cpf", external_id=stable_id,
                        proposed_contact=proposed, ordered_coordinates=True,
                        record_activity=False,
                    )
                    crm_changed = True
                    if created:
                        method = "created"
                        created_contacts += 1
                    elif contact:
                        _, method = _wedof_match_contact(folder, [contact])
                        method = method or "matched"
                        _wedof_activity(
                            contact, "Nouvelle demande CPF reçue",
                            f"Dossier {stable_id} associé automatiquement via Intégrale EDOF.",
                        )
                    elif inbound.get("status") == "pending_review":
                        pending_reviews += 1
            if contact:
                repaired_fields = _wedof_apply_contact_details(contact, crm_payload)
                if repaired_fields:
                    _wedof_activity(
                        contact, "Informations CPF synchronisées",
                        "Champs complétés depuis Intégrale EDOF : "
                        + ", ".join(repaired_fields) + ".",
                    )
                    crm_changed = True
                # La présence du dossier Intégrale EDOF prouve que le compte CPF est actif,
                # y compris si une ancienne réponse CRM indiquait encore « NON ».
                if str(contact.get("cpf") or "").strip().upper() != "OUI":
                    contact["cpf"] = "OUI"
                    contact["updated_at"] = _crm_now()
                    crm_changed = True
                # Répare aussi les pistes créées ou rapprochées avant que leur
                # provenance Intégrale EDOF soit enregistrée dans le CRM.
                if _wedof_is_cpf_folder(folder):
                    if _crm_record_origin(
                        contact,
                        "Mon Compte Formation",
                        source="wedof_cpf",
                        external_id=stable_id,
                        date=_crm_now(),
                    ):
                        contact["updated_at"] = _crm_now()
                        crm_changed = True
                _, _, attendee_id = _wedof_attendee_values(folder)
                db.execute("""
                    INSERT INTO wedof_contact_links
                        (contact_id, resource_type, resource_id, attendee_id,
                         match_method, linked_at, updated_at)
                    VALUES (?, 'registrationFolder', ?, ?, ?, ?, ?)
                    ON CONFLICT(resource_type, resource_id) DO UPDATE SET
                        contact_id=excluded.contact_id,
                        attendee_id=excluded.attendee_id,
                        match_method=excluded.match_method,
                        updated_at=excluded.updated_at
                """, (contact["id"], stable_id, attendee_id, method, now, now))
                touched_contacts.add(str(contact["id"]))
                linked_folders += 1
        if update_sync_state:
            state = {"next_page": page + 1, "in_progress": True, "last_error": ""}
            if total_count is not None:
                state["total_count"] = total_count
            db.execute("""
                INSERT INTO wedof_sync_state(sync_key, value_json, updated_at)
                VALUES ('integrale-edof-dossiers', ?, ?)
                ON CONFLICT(sync_key) DO UPDATE SET
                    value_json=excluded.value_json, updated_at=excluded.updated_at
            """, (json.dumps(state), now))
        if crm_changed:
            save_data(data)
    # Delivery claims need their own committed transaction. Never send while
    # the cache update is uncommitted, and evaluate only the latest linked folder
    # after the entire page has been stored (independent of API item order).
    for contact_id in touched_contacts:
        contact = next(c for c in contacts if str(c.get("id")) == contact_id)
        if _crm_apply_confirmed_wedof_funding(data, contact):
            crm_changed = True
    if crm_changed:
        save_data(data)
    return {
        "created_contacts": created_contacts,
        "linked_folders": linked_folders,
        "pending_reviews": pending_reviews,
    }


def _wedof_set_state(**state):
    now = _wedof_now()
    with _wedof_connect() as db:
        db.execute("""
            INSERT INTO wedof_sync_state(sync_key, value_json, updated_at)
            VALUES ('integrale-edof-dossiers', ?, ?)
            ON CONFLICT(sync_key) DO UPDATE SET
                value_json=excluded.value_json, updated_at=excluded.updated_at
        """, (json.dumps(state), now))


def _wedof_state():
    with _wedof_connect() as db:
        row = db.execute("SELECT value_json, updated_at FROM wedof_sync_state WHERE sync_key='integrale-edof-dossiers'").fetchone()
    if not row:
        return {}
    try:
        return {**json.loads(row["value_json"]), "updated_at": row["updated_at"]}
    except (TypeError, ValueError):
        return {"last_error": "État de synchronisation illisible."}


def _wedof_sync(*, page_budget=None):
    """Exécute une seule réconciliation globale, tous processus/apps confondus."""
    if not _WEDOF_SYNC_LOCK.acquire(blocking=False):
        return {
            "ok": True, "in_progress": True, "processed": 0,
            "created_contacts": 0, "linked_folders": 0,
            "pending_reviews": 0,
        }
    try:
        # The CRM's persistent disk is shared by its Gunicorn workers.
        os.makedirs(os.path.dirname(os.path.abspath(_wedof_db_path())), exist_ok=True)
        with open(_wedof_db_path() + ".sync.lock", "a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return {"ok": True, "in_progress": True, "processed": 0,
                        "created_contacts": 0, "linked_folders": 0, "pending_reviews": 0}
            return _wedof_sync_locked(page_budget=page_budget)
    finally:
        _WEDOF_SYNC_LOCK.release()


def _wedof_sync_locked(*, page_budget=None):
    state = _wedof_state()
    page = int(state.get("next_page") or 1) if state.get("in_progress") else 1
    max_pages = max(1, min(int(os.getenv("WEDOF_MAX_PAGES", "1000")), 10000))
    if page_budget is None:
        pages_this_run = max_pages
    else:
        try:
            pages_this_run = max(1, min(int(page_budget), max_pages))
        except (TypeError, ValueError):
            pages_this_run = 1
    processed = 0
    created_contacts = 0
    linked_folders = 0
    pending_reviews = 0
    try:
        for _ in range(pages_this_run):
            payload, headers = _wedof_request(
                "/dossiers", params={"limit": 100, "page": page}
            )
            items = _wedof_items(payload)
            total = headers.get("x-total-count") or headers.get("X-Total-Count")
            try:
                total = int(total) if total is not None else None
            except (TypeError, ValueError):
                total = None
            # Recharge le fichier après l'appel réseau : une saisie réalisée
            # pendant la pagination ne doit jamais être écrasée par un ancien snapshot.
            page_result = _wedof_store_page(items, None, page, total)
            processed += len(items)
            created_contacts += page_result["created_contacts"]
            linked_folders += page_result["linked_folders"]
            pending_reviews += page_result["pending_reviews"]
            current = headers.get("x-current-page") or headers.get("X-Current-Page") or page
            per_page = headers.get("x-item-per-page") or headers.get("X-Item-Per-Page") or 100
            try:
                complete = total is not None and int(current) * int(per_page) >= total
            except (TypeError, ValueError):
                complete = False
            if complete or len(items) < 100:
                finished = _wedof_now()
                _wedof_set_state(next_page=1, in_progress=False, last_error="", last_sync_at=finished)
                return {
                    "ok": True, "processed": processed,
                    "created_contacts": created_contacts,
                    "linked_folders": linked_folders,
                    "pending_reviews": pending_reviews,
                    "last_sync_at": finished,
                }
            page += 1
        # La réconciliation automatique avance dans la pagination avec un petit
        # budget fixe. Le curseur est conservé afin de couvrir progressivement
        # l'historique sans refaire un scan complet quatre fois par jour.
        _wedof_set_state(
            next_page=page, in_progress=True, last_error="",
            last_partial_sync_at=_wedof_now(),
        )
        return {
            "ok": True,
            "partial": True,
            "in_progress": True,
            "next_page": page,
            "processed": processed,
            "created_contacts": created_contacts,
            "linked_folders": linked_folders,
            "pending_reviews": pending_reviews,
        }
    except Exception as exc:
        message = _wedof_clean(exc)
        _wedof_set_state(next_page=page, in_progress=True, last_error=message)
        raise WedofAPIError(message)


def _wedof_ft_watchlist(data=None):
    """Retourne les dossiers les plus récents encore en instruction FT.

    Seuls les dossiers déjà liés à une fiche CRM sont concernés. Le tri par
    ancienne date de synchronisation fait tourner équitablement la liste si le
    plafond par passage est atteint.
    """
    data = data or _load_data_snapshot()
    contacts = {
        str(contact.get("id") or ""): contact
        for contact in data.get("crm_contacts", [])
        if isinstance(contact, dict) and contact.get("id")
    }
    if not contacts or not os.path.exists(_wedof_db_path()):
        return []
    latest_by_contact = {}
    with _wedof_connect() as db:
        rows = db.execute("""
            SELECT r.stable_id, r.payload_json, r.remote_date, r.synced_at,
                   l.contact_id
            FROM wedof_resources r JOIN wedof_contact_links l
              ON r.resource_type=l.resource_type
             AND r.stable_id=l.resource_id
            WHERE r.resource_type='registrationFolder'
        """)
        for row in rows:
            contact_id = str(row["contact_id"] or "")
            if contact_id not in contacts:
                continue
            try:
                payload = json.loads(row["payload_json"])
            except (TypeError, ValueError, json.JSONDecodeError):
                continue
            recency = _wedof_folder_recency_key(
                payload,
                fallback=row["remote_date"] or row["synced_at"],
                stable_id=row["stable_id"],
            )
            previous = latest_by_contact.get(contact_id)
            if previous is None or recency > previous[0]:
                latest_by_contact[contact_id] = (
                    recency, str(row["stable_id"]), _wedof_france_travail_status(payload),
                    str(row["synced_at"] or ""),
                )

    watchlist = []
    for contact_id, (_recency, stable_id, status, synced_at) in latest_by_contact.items():
        if status == "en_cours_instruction" and not excludes_france_travail(contacts[contact_id]):
            watchlist.append({
                "contact_id": contact_id,
                "folder_id": stable_id,
                "synced_at": synced_at,
            })
    return sorted(
        watchlist,
        key=lambda item: (item.get("synced_at") or "", item["folder_id"]),
    )


def _wedof_reconcile_ft_watchlist(*, max_folders=None):
    """Relit uniquement les dossiers connus encore en instruction France Travail."""
    try:
        configured_limit = int(os.getenv(
            "WEDOF_FT_RECONCILIATION_MAX_FOLDERS", "50",
        ))
    except (TypeError, ValueError):
        configured_limit = 50
    if max_folders is not None:
        try:
            configured_limit = int(max_folders)
        except (TypeError, ValueError):
            configured_limit = 1
    configured_limit = max(1, min(configured_limit, 100))
    watchlist = _wedof_ft_watchlist()
    checked = 0
    refused = 0
    errors = 0
    for item in watchlist[:configured_limit]:
        folder_id = item["folder_id"]
        try:
            payload, _headers = _wedof_request(
                f"/dossiers/{quote(folder_id, safe='')}"
            )
            folder = (
                payload.get("data")
                if isinstance(payload, dict)
                and isinstance(payload.get("data"), dict)
                else payload
            )
            if not isinstance(folder, dict):
                raise WedofAPIError(
                    "Intégrale EDOF a retourné un dossier dans un format inattendu."
                )
            returned_id = str(folder.get("externalId") or "").strip()
            if returned_id != folder_id:
                raise WedofAPIError("Intégrale EDOF a retourné un autre numéro de dossier.")
            if not folder.get("externalId"):
                folder = {**folder, "externalId": folder_id}
            if (_wedof_france_travail_status(
                    folder, previous_status="en_cours_instruction",
                    ) == "refusee"):
                refused += 1
            _wedof_store_page(
                [folder], None, 0, update_sync_state=False,
            )
            checked += 1
        except WedofAPIError as exc:
            errors += 1
            app.logger.warning(
                "wedof FT reconciliation failed folder=%s error=%s",
                folder_id, _wedof_clean(exc),
            )
            if getattr(exc, "status_code", None) in {429, 503}:
                break
    return {
        "ok": errors == 0,
        "candidates": len(watchlist),
        "checked": checked,
        "refused": refused,
        "errors": errors,
        "remaining": max(0, len(watchlist) - checked),
    }


def _wedof_scheduled_reconciliation():
    """Exécute le contrôle FT prioritaire puis quelques pages globales."""
    try:
        page_budget = int(os.getenv(
            "INTEGRALE_EDOF_RECONCILIATION_PAGE_BUDGET", "20",
        ))
    except (TypeError, ValueError):
        page_budget = 5
    page_budget = max(1, min(page_budget, 20))
    ft_result = _wedof_reconcile_ft_watchlist()
    global_result = _wedof_sync(page_budget=page_budget)
    return {
        "ok": bool(ft_result.get("ok") and global_result.get("ok")),
        "france_travail": ft_result,
        "global": global_result,
    }


def _edof_claim_period(name, seconds):
    now = time.time()
    with _wedof_connect() as db:
        cursor = db.execute("""
            INSERT INTO wedof_sync_state(sync_key, value_json, updated_at) VALUES (?, ?, '')
            ON CONFLICT(sync_key) DO UPDATE SET value_json=excluded.value_json
            WHERE CAST(wedof_sync_state.value_json AS REAL) <= ?
        """, (name, str(now + seconds), now))
        return cursor.rowcount == 1


def _edof_sync_requests():
    # Import newly filed requests between full reconciliations, including when
    # the CRM was offline during their arrival. Never start a portal session.
    page = 1
    folder_ids = set()
    expected_total = None
    started = time.time()
    while True:
        payload, headers = _wedof_request("/dossiers", params={"scope": "requests", "page": page})
        items = _wedof_items(payload)
        total = int(headers["X-Total-Count"])
        page_ids = {str(item.get("externalId", "")) for item in items}
        if (len(page_ids) != len(items) or folder_ids.intersection(page_ids)
                or any(not re.fullmatch(r"[0-9]{6,20}", ident) for ident in page_ids)
                or (expected_total is not None and expected_total != total)):
            raise WedofAPIError("La liste des demandes EDOF a changé pendant sa lecture.")
        expected_total = total
        folder_ids.update(page_ids)
        # A fresh portal observation can contain exactly the same requests.
        # Only write a page again when its business data (including contacts) changed.
        key = f"integrale-edof-requests-page-{page}"
        content = [{k: v for k, v in item.items() if k != "edofObservedAt"} for item in items]
        signature = hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()
        with _wedof_connect() as db:
            previous = db.execute("SELECT value_json FROM wedof_sync_state WHERE sync_key=?", (key,)).fetchone()
        if not previous or previous[0] != signature:
            if items:
                _wedof_store_page(items, None, page, update_sync_state=False)
            with _wedof_connect() as db:
                db.execute("INSERT OR REPLACE INTO wedof_sync_state VALUES (?, ?, ?)", (key, signature, _wedof_now()))
        if len(items) < 100 or len(folder_ids) >= total:
            if len(folder_ids) != total:
                raise WedofAPIError("Liste des demandes EDOF incomplète.")
            break
        page += 1
    # Publish only complete snapshots, including a genuine empty queue. An
    # overlapping, slower sync must not restore a previous membership.
    with _wedof_connect() as db:
        db.execute("""
            INSERT INTO wedof_sync_state(sync_key,value_json,updated_at)
            VALUES ('integrale-edof-pending-folders', ?, ?)
            ON CONFLICT(sync_key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at
            WHERE CAST(wedof_sync_state.updated_at AS REAL) <= CAST(excluded.updated_at AS REAL)
        """, (json.dumps(sorted(folder_ids)), str(started)))


def _crm_cpf_folder_lists(data):
    """Split the current EDOF queue by the team's local visibility setting."""
    unavailable = {"cpf_pending_folders": None, "cpf_hidden_folders": []}
    if not os.path.exists(_wedof_db_path()):
        return unavailable
    with _wedof_connect() as db:
        # Keep unlinked folders. Joining on the actual resource type also
        # prevents historical WEDOF copies from multiplying the EDOF count.
        rows = db.execute("""
            SELECT ids.value AS folder_id, r.payload_json, l.contact_id,
                   hidden.folder_id IS NOT NULL AS is_hidden
            FROM wedof_sync_state AS queue
            LEFT JOIN json_each(queue.value_json) AS ids ON TRUE
            LEFT JOIN wedof_resources AS r ON r.resource_type='registrationFolder' AND r.stable_id=ids.value
            LEFT JOIN wedof_contact_links AS l ON l.resource_type=r.resource_type AND l.resource_id=r.stable_id
            LEFT JOIN crm_hidden_cpf_folders AS hidden ON hidden.folder_id=ids.value
            WHERE queue.sync_key='integrale-edof-pending-folders'
        """).fetchall()
    if not rows:
        return unavailable
    dashboard = gestion_origin() + "/admin/integrale-edof?section=state&group=requests&tab=request&folder="
    result = {"cpf_pending_folders": [], "cpf_hidden_folders": []}
    for row in rows:
        if row["folder_id"] is None:
            continue
        folder = json.loads(row["payload_json"] or "{}")
        fields = _wedof_contact_payload(folder, data)
        group = "cpf_hidden_folders" if row["is_hidden"] else "cpf_pending_folders"
        result[group].append({
            "folder_id": row["folder_id"], "contact_id": row["contact_id"],
            "edof_url": dashboard + quote(row["folder_id"], safe=""),
            "prenom": fields["prenom"], "nom": fields["nom"], "formation": fields["formation"],
            "desp_type": fields["desp_type"],
            "lieu": fields["lieu"], "dates_formation": fields["dates_formation"],
            "filed_at": folder.get("edofFiledAt") or folder.get("createdAt") or "",
        })
    for folders in result.values():
        folders.sort(key=lambda item: (item["filed_at"], item["folder_id"]), reverse=True)
    return result


@app.put("/api/crm/cpf-dossiers/<folder_id>/visibilite")
@login_required
def crm_set_cpf_folder_visibility(folder_id):
    if (current_user() or {}).get("role") not in {"admin", "user"}:
        return jsonify(error="Cette action est réservée à l’équipe du CRM."), 403
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or not isinstance(body.get("hidden"), bool):
        return jsonify(error="Précisez si le dossier doit être masqué dans le CRM."), 400
    if not re.fullmatch(r"[0-9]{6,20}", folder_id):
        return jsonify(error="Numéro de dossier EDOF invalide."), 400

    with _wedof_connect() as db:
        # A request can leave the official queue during a team's click.
        db.execute("BEGIN IMMEDIATE")
        pending = db.execute("""
            SELECT 1 FROM wedof_sync_state AS queue, json_each(queue.value_json) AS ids
            WHERE queue.sync_key='integrale-edof-pending-folders' AND ids.value=?
        """, (folder_id,)).fetchone()
        if not pending:
            return jsonify(error="Ce dossier ne figure plus dans les demandes CPF à traiter."), 409
        if body["hidden"]:
            db.execute("INSERT OR IGNORE INTO crm_hidden_cpf_folders(folder_id) VALUES (?)", (folder_id,))
        else:
            db.execute("DELETE FROM crm_hidden_cpf_folders WHERE folder_id=?", (folder_id,))
    return jsonify(_crm_cpf_folder_lists(_crm_prepared_read_model()))


def _wedof_background_sync_loop():
    if _WEDOF_POLLER_STOP.wait(15):
        return
    while not _WEDOF_POLLER_STOP.is_set():
        try:
            if _edof_claim_period("integrale-edof-requests-schedule", 120):
                with memory_phase("edof_requests"):
                    _edof_sync_requests()
            if _edof_claim_period("integrale-edof-global-schedule", 6 * 3600):
                finished = False
                try:
                    with memory_phase("edof_reconciliation"):
                        result = _wedof_scheduled_reconciliation()
                    finished = result["ok"] and not result["global"].get("in_progress")
                    app.logger.info("Intégrale EDOF CRM : réconciliation, %s dossiers lus, %s nouvelles pistes.",
                                    result["global"].get("processed", 0), result["global"].get("created_contacts", 0))
                finally:
                    if not finished:
                        with _wedof_connect() as db:
                            db.execute("UPDATE wedof_sync_state SET value_json=? WHERE sync_key=?",
                                       (str(time.time() + 120), "integrale-edof-global-schedule"))
        except Exception as exc:
            app.logger.warning("Synchronisation Intégrale EDOF : %s", _wedof_clean(exc))
        if _WEDOF_POLLER_STOP.wait(60):
            return


def _start_wedof_background_sync():
    """Active les lectures du répertoire EDOF synchronisé dans Gestion Stagiaires."""
    global _WEDOF_POLLER_STARTED
    enabled = str(os.getenv(
        "INTEGRALE_EDOF_CRM_SYNC_ENABLED", "true",
    )).strip().casefold()
    if (_WEDOF_POLLER_STARTED or not _edof_token()
            or enabled in {"0", "false", "non", "no", "off"}):
        return False
    _WEDOF_POLLER_STARTED = True
    threading.Thread(
        target=_wedof_background_sync_loop,
        name="integrale-edof-crm", daemon=True,
    ).start()
    return True


def _wedof_contact_resources(contact_id, data=None):
    data = data or _load_data_snapshot()
    contact = _crm_contact(data, contact_id)
    if not contact:
        return []

    contact_name = (
        _wedof_normalize_name(contact.get("prenom")),
        _wedof_normalize_name(contact.get("nom")),
    )
    same_name_count = sum(
        1 for candidate in data.get("crm_contacts", [])
        if all(contact_name) and (
            _wedof_normalize_name(candidate.get("prenom")),
            _wedof_normalize_name(candidate.get("nom")),
        ) == contact_name
    )

    resources = []
    with _wedof_connect() as db:
        directly_linked = db.execute("""
            SELECT 1 FROM wedof_resources r JOIN wedof_contact_links l
              ON r.resource_type=l.resource_type AND r.stable_id=l.resource_id
            WHERE l.contact_id=? LIMIT 1
        """, (str(contact_id),)).fetchone()
        query = """
            SELECT r.resource_type, r.stable_id, r.payload_json, r.remote_date,
                   r.synced_at, l.contact_id AS linked_contact_id,
                   l.attendee_id, l.match_method
            FROM wedof_resources r LEFT JOIN wedof_contact_links l
              ON r.resource_type=l.resource_type AND r.stable_id=l.resource_id
        """
        parameters = ()
        if directly_linked and same_name_count <= 1:
            query += " WHERE l.contact_id=?"
            parameters = (str(contact_id),)
        # A new/unlinked contact still uses the legacy identity match, without
        # retaining every unrelated Intégrale EDOF payload in memory at once.
        rows = db.execute(query + " ORDER BY r.synced_at DESC", parameters)
        for row in rows:
            payload = json.loads(row["payload_json"])
            directly_linked = str(row["linked_contact_id"] or "") == str(contact_id)
            # Une même personne peut avoir plusieurs pistes CRM. Le lien Intégrale EDOF reste
            # unique en base, mais chaque doublon d'identité doit pouvoir consulter
            # ses dossiers sans perdre les accents de son nom dans le CRM.
            if not directly_linked and not _wedof_contact_name_matches(payload, contact):
                continue
            attendee_id = row["attendee_id"]
            match_method = row["match_method"]
            if not directly_linked:
                _, _, attendee_id = _wedof_attendee_values(payload)
                match_method = "name"
            resources.append({
                "type": row["resource_type"], "stable_id": row["stable_id"],
                "payload": payload, "remote_date": row["remote_date"],
                "synced_at": row["synced_at"], "attendee_id": attendee_id,
                "match_method": match_method,
            })
    # Toutes les vues CPF/FT doivent partager la même source de vérité : le
    # dossier créé le plus récemment. Les autres restent consultables comme
    # historique, mais ne doivent jamais participer aux statuts calculés.
    resources.sort(
        key=lambda resource: _wedof_folder_recency_key(
            resource["payload"],
            fallback=resource.get("remote_date") or resource.get("synced_at"),
            stable_id=resource.get("stable_id"),
        ),
        reverse=True,
    )
    for index, resource in enumerate(resources):
        resource["is_latest"] = index == 0
    return resources


def _wedof_refresh_contact_resource(contact_id, data=None, *, automatic=False):
    """Relit uniquement le dossier Intégrale EDOF le plus récent déjà connu du contact.

    En ouverture automatique, un cache de moins de trente minutes est renvoyé
    sans requête distante. Le bouton manuel conserve la possibilité de forcer
    une lecture, tout en respectant le bail qui déduplique les appels concurrents.
    """
    resources = _wedof_contact_resources(contact_id, data)
    latest = next(
        (resource for resource in resources if resource.get("is_latest")),
        resources[0] if resources else None,
    )
    if not latest:
        return {
            "ok": True,
            "skipped": True,
            "reason": "no_known_folder",
            "processed": 0,
        }
    external_id = str(latest.get("stable_id") or "").strip()
    if not external_id:
        return {
            "ok": True,
            "skipped": True,
            "reason": "no_known_folder",
            "processed": 0,
        }
    def refresh_age(resource):
        payload = (resource or {}).get("payload") or {}
        if payload.get("provider") == "integrale_edof" and not payload.get("edofDetail"):
            return None
        return _wedof_resource_age_seconds(resource)

    age_seconds = refresh_age(latest)
    if (automatic and age_seconds is not None
            and age_seconds < WEDOF_CONTACT_OPEN_REFRESH_MIN_AGE_SECONDS):
        return {
            "ok": True,
            "skipped": True,
            "reason": "fresh_cache",
            "processed": 0,
            "folder_id": external_id,
            "last_sync_at": latest.get("synced_at") or "",
        }

    lease = _wedof_begin_contact_refresh(external_id, automatic=automatic)
    if not lease.get("acquired"):
        return {
            "ok": True,
            "skipped": True,
            "processed": 0,
            "folder_id": external_id,
            "last_sync_at": latest.get("synced_at") or "",
            **lease,
        }
    token = str(lease.get("token") or "")
    try:
        # Un autre worker a pu terminer entre le premier contrôle de fraîcheur
        # et la prise du bail. Relire le cache évite alors un second GET.
        if automatic:
            current_resources = _wedof_contact_resources(contact_id)
            current_latest = next(
                (resource for resource in current_resources
                 if resource.get("is_latest")),
                current_resources[0] if current_resources else None,
            )
            current_id = str((current_latest or {}).get("stable_id") or "").strip()
            if current_id and current_id != external_id:
                _wedof_cancel_contact_refresh(external_id, token)
                return _wedof_refresh_contact_resource(
                    contact_id, automatic=True,
                )
            current_age = refresh_age(current_latest)
            if (current_age is not None
                    and current_age < WEDOF_CONTACT_OPEN_REFRESH_MIN_AGE_SECONDS):
                _wedof_cancel_contact_refresh(external_id, token)
                return {
                    "ok": True,
                    "skipped": True,
                    "reason": "fresh_cache",
                    "processed": 0,
                    "folder_id": external_id,
                    "last_sync_at": (current_latest or {}).get("synced_at") or "",
                }

        payload, _headers = _wedof_request(
            f"/dossiers/{quote(external_id, safe='')}",
            operation=(
                "refresh_latest_folder_on_open"
                if automatic else "refresh_latest_folder_manual"
            ),
            # Une ouverture de fiche ne doit jamais multiplier les tentatives
            # HTTP. En cas d'échec, le cache reste visible et le cooldown prend
            # le relais ; le bouton manuel demeure disponible pour réessayer.
            retry_budget=0 if automatic else None,
        )
        folder = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(folder, dict) or not folder.get("externalId"):
            folder = payload
        if not isinstance(folder, dict) or not folder.get("externalId"):
            raise WedofAPIError(
                "Intégrale EDOF a retourné un dossier dans un format inattendu."
            )
        returned_id = str(folder.get("externalId") or "").strip()
        if returned_id and returned_id != external_id:
            raise WedofAPIError("Intégrale EDOF a retourné un autre numéro de dossier.")
        if not returned_id:
            folder = {**folder, "externalId": external_id}
        result = _wedof_store_page(
            [folder], None, 0, update_sync_state=False,
        )
        refreshed = _wedof_contact_resources(contact_id)
        refreshed_latest = next(
            (resource for resource in refreshed if resource.get("is_latest")),
            refreshed[0] if refreshed else {},
        )
        _wedof_finish_contact_refresh(external_id, token)
        return {
            "ok": True,
            "skipped": False,
            "processed": 1,
            "folder_id": external_id,
            **result,
            "last_sync_at": refreshed_latest.get("synced_at") or _wedof_now(),
        }
    except Exception as exc:
        _wedof_finish_contact_refresh(external_id, token, error=exc)
        raise


def _wedof_normalize_code(value):
    return re.sub(r"[^a-z0-9]", "", unicodedata.normalize(
        "NFD", str(value or "")
    ).encode("ascii", "ignore").decode().lower())


def _wedof_france_travail_status(payload, previous_status=""):
    """Only a solicitation identifying France Travail can establish its decision."""
    decision = france_travail_decision(payload)
    return decision["status"] if decision else ""


def _wedof_folder_recency_key(payload, *, fallback="", stable_id=""):
    """Classe un dossier par sa création, jamais par sa dernière modification."""
    raw_created = next((payload.get(key) for key in (
        "createdAt", "createdOn", "dateCreated", "creationDate",
    ) if payload.get(key)), None)

    def timestamp(value):
        try:
            parsed = datetime.datetime.fromisoformat(
                str(value or "").strip().replace("Z", "+00:00")
            )
        except (TypeError, ValueError):
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=datetime.timezone.utc)
        return parsed.timestamp()

    created_at = timestamp(raw_created)
    fallback_at = timestamp(fallback)
    raw_id = str(stable_id or "")
    numeric_id = int(raw_id) if raw_id.isdigit() else -1
    return (
        1 if created_at is not None else 0,
        created_at if created_at is not None else (
            fallback_at if fallback_at is not None else float("-inf")
        ),
        numeric_id,
        raw_id,
    )


def _wedof_effective_funding_status(
        statuses, *, fallback_status="", fallback_folder_id=""):
    """Retient exclusivement l'état du dossier Intégrale EDOF créé le plus récemment."""
    clean = [
        (recency, str(status or "").strip(), str(stable_id or ""))
        for recency, status, stable_id in statuses
    ]
    if not clean:
        return ""
    return max(clean, key=lambda item: item[0])[1]


def _wedof_funding_statuses_by_contact(data, *, include_cpf=False):
    # Recheck and rebuild under one lock. Concurrent readers previously each
    # decoded the complete cache when its revision changed.
    with _WEDOF_FUNDING_CACHE_LOCK:
        return _wedof_build_funding_statuses(data, include_cpf=include_cpf)


def _wedof_build_funding_statuses(data, *, include_cpf=False):
    """Calcule les statuts FT et CPF en un seul parcours du cache Intégrale EDOF.

    L'ancienne implémentation relisait et décodait la table complète pour chaque
    contact. Cette fonction construit d'abord un index des contacts par identité,
    puis ne décode chaque dossier Intégrale EDOF qu'une seule fois.
    """
    global _WEDOF_FUNDING_CACHE_AT, _WEDOF_FUNDING_CACHE_KEY
    global _WEDOF_FUNDING_CACHE_VALUE, _WEDOF_CPF_STATE_CACHE_VALUE
    if not os.path.exists(_wedof_db_path()):
        return ({}, {}) if include_cpf else {}

    contacts = data.get("crm_contacts", [])
    identity_signature = tuple(
        (
            str(contact.get("id") or ""),
            _wedof_normalize_name(contact.get("prenom")),
            _wedof_normalize_name(contact.get("nom")),
            excludes_france_travail(contact),
        )
        for contact in contacts
    )
    cache_key = (_wedof_db_signature(), identity_signature)
    with _WEDOF_FUNDING_CACHE_LOCK:
        if (_WEDOF_FUNDING_CACHE_VALUE is not None
                and _WEDOF_FUNDING_CACHE_KEY == cache_key
                and time.monotonic() - _WEDOF_FUNDING_CACHE_AT < 300):
            funding = dict(_WEDOF_FUNDING_CACHE_VALUE)
            return (funding, dict(_WEDOF_CPF_STATE_CACHE_VALUE)) if include_cpf else funding

    known_contact_ids = {
        str(contact.get("id")) for contact in contacts if contact.get("id")
    }
    contacts_by_name = {}
    for contact in contacts:
        key = (
            _wedof_normalize_name(contact.get("prenom")),
            _wedof_normalize_name(contact.get("nom")),
        )
        if all(key):
            contacts_by_name.setdefault(key, []).append(str(contact.get("id")))

    statuses_by_contact = {}
    latest_cpf_by_contact = {}
    with _wedof_connect() as db:
        rows = db.execute("""
            SELECT r.stable_id, r.payload_json, r.remote_date, r.synced_at,
                   l.contact_id AS linked_contact_id
            FROM wedof_resources r LEFT JOIN wedof_contact_links l
              ON r.resource_type=l.resource_type AND r.stable_id=l.resource_id
            ORDER BY r.synced_at DESC, r.stable_id DESC
        """)

        # Itérer sur le curseur plutôt que fetchall() garde un seul gros JSON
        # Intégrale EDOF en mémoire à la fois, même avec plusieurs milliers de dossiers.
        for row in rows:
            try:
                payload = json.loads(row["payload_json"])
            except (TypeError, ValueError, json.JSONDecodeError):
                app.logger.warning(
                    "Dossier Intégrale EDOF ignoré : JSON local illisible (%s)",
                    row["stable_id"],
                )
                continue
            funding_status = _wedof_france_travail_status(payload)
            cpf_state = _wedof_normalize_code(
                payload.get("state") or payload.get("status")
                or payload.get("registrationState")
            )
            recency = _wedof_folder_recency_key(
                payload,
                fallback=row["remote_date"] or row["synced_at"],
                stable_id=row["stable_id"],
            )
            target_ids = set()
            linked_contact_id = str(row["linked_contact_id"] or "")
            if linked_contact_id in known_contact_ids:
                target_ids.add(linked_contact_id)
            target_ids.update(contacts_by_name.get(_wedof_attendee_name(payload), []))
            for target_id in target_ids:
                statuses_by_contact.setdefault(target_id, []).append(
                    (recency, funding_status, row["stable_id"])
                )
                latest_cpf = latest_cpf_by_contact.get(target_id)
                if latest_cpf is None or recency > latest_cpf[0]:
                    latest_cpf_by_contact[target_id] = (recency, cpf_state)

    contacts_by_id = {
        str(contact.get("id") or ""): contact for contact in contacts
    }
    result = {}
    for contact_id, statuses in statuses_by_contact.items():
        contact = contacts_by_id.get(contact_id, {})
        result[contact_id] = "" if excludes_france_travail(contact) else _wedof_effective_funding_status(
            statuses,
            fallback_status=contact.get("statut_demande_financement_ft"),
            fallback_folder_id=contact.get("source_wedof_folder_id"),
        )
    cpf_states = {
        contact_id: state for contact_id, (_, state) in latest_cpf_by_contact.items()
    }
    with _WEDOF_FUNDING_CACHE_LOCK:
        _WEDOF_FUNDING_CACHE_KEY = (_wedof_db_signature(), identity_signature)
        _WEDOF_FUNDING_CACHE_VALUE = dict(result)
        _WEDOF_CPF_STATE_CACHE_VALUE = dict(cpf_states)
        _WEDOF_FUNDING_CACHE_AT = time.monotonic()
    return (result, cpf_states) if include_cpf else result


def _wedof_cpf_states_by_contact(data):
    """Expose le statut CPF local sans rendre les lectures CRM dépendantes du cache."""
    try:
        _, states = _wedof_funding_statuses_by_contact(data, include_cpf=True)
        return states
    except Exception as exc:
        app.logger.warning("Lecture des statuts CPF ignorée (%s)", type(exc).__name__)
        return {}


def _wedof_status_payload(test_connection=True):
    configured = bool(_edof_token())
    connected = False
    error = ""
    checked = None
    if configured and test_connection:
        try:
            health, _ = _wedof_request("/status")
            connected = isinstance(health, dict) and health.get("provider") == "integrale_edof"
            checked = health.get("source_checked_at") if connected else None
            if not connected:
                error = "Réponse de connexion Intégrale EDOF inattendue."
        except Exception as exc:
            error = _wedof_clean(exc)
    state = _wedof_state()
    with _wedof_connect() as db:
        resources = db.execute("SELECT COUNT(*) FROM wedof_resources").fetchone()[0]
        linked = db.execute("SELECT COUNT(*) FROM wedof_contact_links").fetchone()[0]
    return {
        "configured": configured, "connected": connected, "source_checked_at": checked,
        "last_sync_at": state.get("last_sync_at") or "",
        "resource_count": resources, "linked_folder_count": linked,
        "error": error or _wedof_clean(state.get("last_error", "")),
    }


@app.route("/api/crm/wedof/status")
@app.route("/api/crm/integrale-edof/status")
@login_required
def crm_wedof_status():
    return jsonify(_wedof_status_payload())


@app.route("/api/crm/wedof/sync", methods=["POST"])
@app.route("/api/crm/integrale-edof/sync", methods=["POST"])
@login_required
def crm_wedof_sync():
    if (current_user() or {}).get("role") != "admin":
        return jsonify({"error": "Seul un administrateur peut synchroniser Intégrale EDOF."}), 403
    try:
        return jsonify(_wedof_sync())
    except WedofAPIError as exc:
        return jsonify({"error": _wedof_clean(exc)}), 503


@app.route("/api/crm/contacts/<contact_id>/wedof")
@app.route("/api/crm/contacts/<contact_id>/integrale-edof")
@login_required
def crm_contact_wedof(contact_id):
    data = load_data()
    if not _crm_contact(data, contact_id):
        return jsonify({"error": "Contact introuvable"}), 404
    return jsonify({
        "resources": _wedof_contact_resources(contact_id, data),
        "status": _wedof_status_payload(test_connection=False),
    })


@app.route("/api/crm/contacts/<contact_id>/wedof/refresh", methods=["POST"])
@app.route("/api/crm/contacts/<contact_id>/integrale-edof/refresh", methods=["POST"])
@login_required
def crm_contact_wedof_refresh(contact_id):
    data = _load_data_snapshot()
    if not _crm_contact(data, contact_id):
        return jsonify({"error": "Contact introuvable"}), 404
    try:
        sync = _wedof_refresh_contact_resource(contact_id, data)
        refreshed_data = _load_data_snapshot()
        return jsonify({
            "sync": sync,
            "resources": _wedof_contact_resources(contact_id, refreshed_data),
            "contact": _crm_contact(refreshed_data, contact_id),
        })
    except WedofAPIError as exc:
        return jsonify({"error": _wedof_clean(exc)}), 503


@app.post("/api/crm/contacts/<contact_id>/integrale-edof/refresh-on-open")
@app.route(
    "/api/crm/contacts/<contact_id>/wedof/refresh-on-open",
    methods=["POST"],
)
@login_required
def crm_contact_wedof_refresh_on_open(contact_id):
    """Actualise au plus un dossier connu, au maximum une fois par demi-heure."""
    data = _load_data_snapshot()
    if not _crm_contact(data, contact_id):
        return jsonify({"error": "Contact introuvable"}), 404
    try:
        sync = _wedof_refresh_contact_resource(
            contact_id, data, automatic=True,
        )
        refreshed_data = _load_data_snapshot()
        return jsonify({
            "sync": sync,
            "resources": _wedof_contact_resources(contact_id, refreshed_data),
            "contact": _crm_contact(refreshed_data, contact_id),
        })
    except WedofAPIError as exc:
        status_code = 429 if getattr(exc, "status_code", None) == 429 else 503
        return jsonify({"error": _wedof_clean(exc)}), status_code


@app.post("/api/webhooks/wedof")
def crm_wedof_webhook():
    return jsonify(error="Cette connexion a été remplacée par Intégrale EDOF."), 410


@app.post("/api/webhooks/integrale-edof")
def crm_integrale_edof_webhook():
    secret = _edof_token()
    raw = request.get_data()
    signature = hmac.digest(secret.encode(), b"integrale-edof-crm-v1\0" + raw, "sha256").hex()
    if not secret or not hmac.compare_digest(signature, request.headers.get("X-Integrale-EDOF-Signature", "")):
        return jsonify(error="Authentification invalide"), 401
    folder = request.get_json(silent=True)
    if (not isinstance(folder, dict) or folder.get("provider") != "integrale_edof"
            or not re.fullmatch(r"[0-9]{6,20}", str(folder.get("externalId", "")))
            or not _wedof_is_cpf_folder(folder)):
        return jsonify(error="Dossier Intégrale EDOF invalide"), 400
    folder_id = str(folder["externalId"])
    delivery = "integrale-edof-request-" + folder_id
    with _wedof_connect() as db:
        if db.execute("SELECT 1 FROM wedof_webhook_deliveries WHERE delivery_id=?", (delivery,)).fetchone():
            return jsonify(ok=True, duplicate=True)
    _wedof_store_page([folder], None, 0, update_sync_state=False)
    with _wedof_connect() as db:
        linked = db.execute("SELECT 1 FROM wedof_contact_links WHERE resource_type='registrationFolder' AND resource_id=?",
                            (folder_id,)).fetchone()
        if not linked:
            return jsonify(error="Ce dossier requiert un rapprochement dans le CRM."), 422
        db.execute("INSERT OR IGNORE INTO wedof_webhook_deliveries VALUES (?, ?)", (delivery, _wedof_now()))
    return jsonify(ok=True, processed=True)


@app.route("/crm", defaults={"section": "accueil"})
@app.route("/crm/<section>")
@login_required
def crm(section):
    if section not in CRM_PAGE_LABELS:
        abort(404)
    user = current_user()
    # A browser session can outlive the account configuration that created it.
    # Avoid passing None to the template, where user attributes become Jinja
    # Undefined objects that the CRM_CONFIG JSON serializer cannot encode.
    if not user:
        session.pop("user_email", None)
        return redirect(url_for("login", next=request.path))
    snapshot = _load_data_snapshot()
    return render_template(
        "crm.html",
        section=section,
        page_title=CRM_PAGE_LABELS[section],
        reminder_emails=CRM_RELANCE_EMAILS,
        statuses=_crm_statuses(snapshot),
        dossier_state=dossier_threads.user_state(snapshot, user["email"]),
        user=user,
        crm_team=[
            {
                "name": member["name"],
                "first_name": member["first_name"],
                "email": member["email"],
            }
            for member in USERS.values()
        ],
        asset_version=CRM_ASSET_VERSION,
    )


@app.get("/api/crm/exports/<export_key>")
@login_required
def crm_export_excel(export_key):
    """Télécharge les inscrits d'une formation dans un classeur Excel."""
    if export_key not in CRM_EXPORT_DEFINITIONS:
        abort(404)
    data = load_data()
    output = build_crm_export_workbook(data.get("crm_contacts", []), export_key)
    response = send_file(
        output,
        as_attachment=True,
        download_name=crm_export_filename(export_key),
        mimetype=(
            "application/vnd.openxmlformats-officedocument."
            "spreadsheetml.sheet"
        ),
        max_age=0,
    )
    response.headers["Cache-Control"] = "private, no-store, max-age=0"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.route("/CRM", defaults={"section": "accueil"})
@app.route("/CRM/<section>")
@login_required
def crm_uppercase(section):
    """Préserve les liens historiques qui utilisent le chemin CRM en majuscules."""
    target = url_for("crm", section=section)
    return redirect(f"{target}?{request.query_string.decode()}" if request.query_string else target)


def _crm_calendly_status_payload(data):
    state = data.get("crm_calendly") or {}
    return {
        "configured": bool(_calendly_token()),
        "signing_key_configured": bool(_calendly_signing_key()),
        "connected": bool(state.get("webhook_uri")),
        "scope": state.get("scope") or "",
        "account_name": state.get("account_name") or "",
        "account_email": state.get("account_email") or "",
        "last_sync_at": state.get("last_sync_at") or "",
        "last_full_sync_at": state.get("last_full_sync_at") or "",
        "sync_complete": bool(state.get("sync_complete")),
        "sync_in_progress": bool(state.get("sync_cursor")) and not state.get("sync_complete"),
    }


def _calendly_create_or_reuse_webhook(context, scope, callback_url):
    params = {
        "organization": context["organization"],
        "scope": scope,
        "count": 100,
    }
    if scope == "user":
        params["user"] = context["user"]
    subscriptions = _calendly_paginated_collection(
        "/webhook_subscriptions",
        params=params,
        max_pages=10,
    )
    expected_events = set(CALENDLY_WEBHOOK_EVENTS)
    for subscription in subscriptions:
        if subscription.get("callback_url") != callback_url:
            continue
        if subscription.get("state") == "active" and expected_events.issubset(
            set(subscription.get("events") or [])
        ):
            return subscription
        raise RuntimeError(
            "Un ancien webhook Calendly utilise déjà cette adresse mais n'est pas actif ou incomplet. "
            "Supprimez-le dans Calendly avant de relancer la configuration."
        )

    body = {
        "url": callback_url,
        "events": list(CALENDLY_WEBHOOK_EVENTS),
        "organization": context["organization"],
        "scope": scope,
        "signing_key": _calendly_signing_key(),
    }
    if scope == "user":
        body["user"] = context["user"]
    return (_calendly_request(
        "POST",
        "/webhook_subscriptions",
        json_body=body,
    ).get("resource") or {})


@app.route("/api/crm/calendly/status")
@login_required
def crm_calendly_status():
    return jsonify(_crm_calendly_status_payload(_load_data_snapshot()))


CRM_CALENDAR_CONTACT_FIELDS = (
    "id", "prenom", "nom", "telephone", "mail", "formation", "lieu",
    "appel_whatsapp",
    "statut", "statut_secondaire", "dates_formation", "origine", "relance_date",
    "prochaine_action_manuelle", "desp_type", "cpf", "cpf_montant", "cpf_palier",
    "identite_creation", "identite_ok", "financement_ft",
    "statut_demande_financement_ft", "montant_accorde_ft",
    "financement_perso_possible", "refus_ft_perso", "inscrit_ft",
    "reste_a_charge_perso", "carte_pro", "titre_sejour",
    "titre_sejour_cnaps", "garde_vue", "antecedents", "compte_cnaps",
    "integration_dracar",
)

def _crm_calendar_contact_payload(data, contact):
    """Expose uniquement les champs requis par les indicateurs du calendrier."""
    if not contact:
        return {
            "id": "", "prenom": "", "nom": "", "formation": "",
            "telephone": "", "mail": "",
        }
    payload = {
        key: contact.get(key)
        for key in CRM_CALENDAR_CONTACT_FIELDS
    }
    payload["appel_whatsapp"] = contact.get("appel_whatsapp") is True
    snapshot = data.get("crm_cnaps_scoring_snapshots", {}).get(
        str(contact.get("id") or "")
    )
    effective_contact = dict(contact)
    effective_contact.setdefault(
        "financement_perso_possible",
        str(contact.get("refus_ft_perso") or ""),
    )
    score = calculate_candidate_integration_score(effective_contact, snapshot)
    payload["integration_score"] = {
        key: score.get(key)
        for key in (
            "score", "level", "label", "operational_status",
            "personal_remainder_applicable", "normalized_cnaps_status", "regulatory_source",
        )
    }
    return payload


def _crm_calendar_start(appointment):
    if str(appointment.get("status") or "").strip().lower() in CRM_CANCELLED_APPOINTMENT_STATUSES:
        return None
    try:
        start = datetime.datetime.fromisoformat(str(appointment.get("start_time") or "").replace("Z", "+00:00"))
        paris = secretariat_calls.PARIS
        return paris.localize(start) if start.tzinfo is None else start.astimezone(paris)
    except (ValueError, OverflowError, OSError):
        return None


def _crm_calendly_display_owner(appointment, contact):
    if appointment.get("identity_conflict") or _crm_calendly_disqualified_duplicate(contact):
        return False
    if contact.get("id") and contact["id"] == appointment.get("contact_id") == appointment.get("historical_identity_contact_id"):
        if _crm_calendly_verified_pair(appointment, contact):
            return True
    return _crm_calendly_name_match(contact, appointment.get("invitee_name")) is not False


def _crm_calendar_slot(appointment, contact):
    """Shared by the CRM day view and the restricted call-desk projection."""
    local = _crm_calendar_start(appointment)
    if local is None:
        return None
    first = _crm_format_first_name(" ".join(str(contact.get("prenom") or "").split()))
    last = _crm_format_last_name(" ".join(str(contact.get("nom") or "").split()))
    guest = appointment.get("invitee_name") or ""
    person = " ".join(filter(None, [first, last]))
    if guest and (not person or not _crm_calendly_display_owner(appointment, contact)):
        person = guest
    return {
        "day": local.date().isoformat(), "time": local.strftime("%H:%M"), "start": local.timestamp(),
        "person": person or "Invité Calendly",
        "phone": appointment.get("invitee_phone") if appointment.get("callback_checked") else "",
    }


CRM_APPOINTMENT_LIST_FIELDS = (
    "id", "contact_id", "name", "event_type_name", "status", "start_time", "end_time",
    "location", "location_kind", "response_status", "response_status_updated_at", "updated_at", "identity_conflict",
)


def _crm_appointment_list(data):
    """The CRM lists and dashboard only need dates, linkage and outcomes."""
    return sorted((
        {key: item[key] for key in CRM_APPOINTMENT_LIST_FIELDS if key in item}
        for item in data.get("crm_calendly_appointments", [])
    ), key=lambda item: item.get("start_time") or "")


def _crm_calendly_appointments_payload(data, day=None):
    """Cache the agenda independently of histories, templates and settings."""
    raw = data.get("crm_calendly_appointments", [])
    if day is not None:
        raw = [item for item in raw if (start := _crm_calendar_start(item)) and start.date() == day]
    linked_ids = {item.get("contact_id") for item in raw}
    contacts = {
        item.get("id"): {
            key: item.get(key)
            for key in (*CRM_CALENDAR_CONTACT_FIELDS, "formation_code")
            if key in item
        }
        for item in data.get("crm_contacts", [])
        if item.get("id") in linked_ids and not _crm_calendly_disqualified_duplicate(item)
    }
    snapshots = data.get("crm_cnaps_scoring_snapshots", {})
    dependencies = (raw, contacts, {
        str(key): snapshots.get(str(key)) for key in linked_ids
    })

    def build():
        # Score a person once, even when they have several appointments.
        projected = {
            key: _crm_calendar_contact_payload(data, contact)
            for key, contact in contacts.items()
        }
        missing = _crm_calendar_contact_payload(data, {})
        rows = []
        for item in raw:
            contact = projected.get(item.get("contact_id"), missing)
            if not _crm_calendly_display_owner(item, contact):
                contact = missing
            fields = item if day is None else {
                key: item[key] for key in (*CRM_APPOINTMENT_LIST_FIELDS, "host_name", "enrollment_outcome") if key in item
            }
            row = {**fields, "contact": contact, "calendar_slot": _crm_calendar_slot(item, contact)}
            row.pop("conversion_context", None)
            rows.append(row)
        return sorted(rows, key=lambda item: item.get("start_time") or "")

    appointments = _CRM_PROJECTIONS.get("calendar" if day is None else "calendar_day", dependencies, build)
    return {
        "appointments": appointments,
        "integration": _crm_calendly_status_payload(data),
    }


@app.route("/api/crm/calendly/appointments")
@login_required
def crm_calendly_appointments():
    """Retourne l'agenda partagé, enrichi avec la fiche CRM associée."""
    selected = request.args.get("date")
    if selected is None:
        return jsonify(_crm_calendly_appointments_payload(_crm_prepared_read_model()))
    try:
        day = datetime.date.fromisoformat(selected)
        if day.isoformat() != selected:
            raise ValueError
    except ValueError:
        return jsonify(error="Choisissez une date valide."), 400
    data = _crm_prepared_read_model()
    payload = _crm_calendly_appointments_payload(data, day)
    now = datetime.datetime.now(datetime.timezone.utc)
    overview = next_five_weekdays(now.astimezone(CALENDAR_PARIS).date())
    saved = _CASSANDRE_CALENDAR.last_known(
        overview[0], (overview[-1] - overview[0]).days + 1, now, _crm_calendar_account(data),
    )
    if saved:
        payload["availability"] = {
            "checked_at": saved["checked_at"],
            "days": {d.isoformat(): saved["days"][d.isoformat()] for d in overview},
        }
    if request.args.get("navigation") == "1":
        payload["navigation"] = {
            "new_leads": sum(c.get("statut") == "Nouveaux" for c in data["crm_contacts"]),
            "callback_pending_count": _crm_callback_pending_count(data),
            "notifications": _crm_notifications_payload(data, (current_user() or {}).get("email", "")),
            "settings": _crm_settings_payload(data),
        }
    return jsonify(payload)


_CASSANDRE_CALENDAR = CassandreCalendar()


def _crm_calendar_account(data):
    state = data.get("crm_calendly") or {}
    return state.get("organization"), state.get("user"), state.get("configured_at")


def _crm_formation_booking_event_types(data):
    """Only count slots offered on the booking pages sent to formation candidates."""
    urls = {url.rstrip("/") for url in FORMATION_BOOKING_URLS.values()}
    return [
        event for event in _calendly_event_types_for_context(data)
        if str(event.get("scheduling_url") or "").rstrip("/") in urls
    ]


@app.get("/api/crm/calendly/cassandre-availability")
@login_required
def crm_cassandre_availability():
    now = datetime.datetime.now(datetime.timezone.utc)
    today = now.astimezone(CALENDAR_PARIS).date()
    selected = request.args.get("date")
    try:
        first = datetime.date.fromisoformat(selected) if selected is not None else today
        if (selected is not None and first.isoformat() != selected) or first.year >= 9999:
            raise ValueError
    except ValueError:
        return jsonify(error="Choisissez une date valide."), 400
    dates = [first] if selected is not None else next_five_weekdays(today)
    if selected is not None and first.weekday() >= 5:
        return jsonify(days={selected: 0}), 200, {"Cache-Control": "private, no-store"}
    try:
        data = _load_data_snapshot()
        account = _crm_calendar_account(data)
        if dates[0] >= today and not _calendly_token():
            raise RuntimeError("La connexion Calendly n’est pas configurée.")
        span = (dates[-1] - dates[0]).days + 1
        counts = _CASSANDRE_CALENDAR.counts(
            dates[0], span, now, account, lambda: _crm_formation_booking_event_types(data),
            lambda path, params: _calendly_paginated_collection(path, params, strict=True),
            refresh=request.args.get("refresh") == "1",
        )
        days = {day.isoformat(): counts[day.isoformat()] for day in dates}
    except RuntimeError as exc:
        return _calendly_route_error(exc)
    except (KeyError, TypeError, ValueError, OverflowError):
        return jsonify(error="Calendly a renvoyé des disponibilités incomplètes pour Cassandre."), 502
    saved = _CASSANDRE_CALENDAR.last_known(dates[0], span, now, account)
    response = jsonify(days=days, checked_at=saved["checked_at"]) if saved else jsonify(days=days)
    response.headers["Cache-Control"] = "private, no-store"
    return response


def _crm_calendly_repair_invitee(data, appointment, guest):
    """Reconcile an existing invitation without booking, canceling, or sending messages."""
    old = _crm_contact(data, appointment.get("contact_id"))
    was_visible = old is not None and _crm_calendly_display_owner(appointment, old)
    if guest.get("status") in {"canceled", "cancelled"}:
        appointment["status"] = "canceled"
        if guest.get("cancellation"):
            appointment["cancellation"] = guest["cancellation"]
    correction = (appointment.get("identity_corrections") or [{}])[-1]
    recorded = old
    if not old and appointment.get("identity_conflict"):
        recorded = _crm_contact(data, correction.get("previous_contact_id"))
    payload = dict(guest, scheduled_event={"name": appointment.get("name"), "location": appointment.get("location")})
    appointment.update(invitee_name=guest["name"], invitee_email=guest.get("email") or "",
                       invitee_phone=_crm_calendly_payload_phone(payload), callback_checked=True)
    if guest.get("created_at"):
        appointment["calendly_created_at"] = guest["created_at"]
    target, conflict = _crm_calendly_resolve_identity(data, appointment, recorded)
    same_name = _crm_calendly_name_match(recorded or {}, guest["name"])
    if conflict:
        target = recorded
    if target is None and not conflict:
        booking = dict(appointment, response_status="") if old and same_name is False else appointment
        if old and same_name is True and not _crm_calendly_disqualified_duplicate(old):
            target = old
        elif _crm_calendly_appointment_is_today_or_future(booking):
            target = _crm_calendly_new_contact(data, payload, appointment)
        elif recorded:
            # Keep the original history until an actual dossier can be identified.
            target, conflict = recorded, True
    appointment["identity_conflict"] = conflict
    _crm_calendly_set_owner(appointment, old, target)
    now = _crm_now()
    appointment.update(identity_checked_at=now, updated_at=now, identity_review_version=CRM_CALENDLY_IDENTITY_VERSION)
    if not old and recorded and target is recorded and not appointment.get("response_status"):
        # Restore the result to its original dossier, never to a different contact.
        appointment["response_status"] = correction.get("previous_response") or ""
        appointment["response_status_updated_at"] = correction.get("response_at") or ""
        if correction.get("previous_outcome"):
            appointment.update(enrollment_outcome=correction["previous_outcome"],
                               enrollment_outcome_at=correction.get("outcome_at") or "")
        correction["restored_at"] = now
    if conflict:
        if old:
            _crm_sync_contact_calendly_status(data, old)
        return False
    if old is not target:
        when = _crm_calendly_datetime_label(appointment.get("start_time"))
        if old:
            _crm_activity(old, "calendly", "Rattachement Calendly corrigé", f"Rendez-vous du {when} retiré de cette fiche.")
            _crm_sync_contact_calendly_status(data, old)
        if target:
            _crm_activity(target, "calendly", "Rendez-vous Calendly rattaché après vérification", when)
            crm_call_conversion.remember_booking_facts(appointment, target, now)
    if target:
        newly_linked = (old is not target or not was_visible) and not appointment.get("response_status")
        prefer_booking = False
        if (newly_linked and _crm_calendly_appointment_is_today_or_future(appointment)
                and target.get("statut") not in {"Disqualifié", "Converti"}):
            supersedes = _crm_calendly_booking_supersedes_active_relance(target, appointment)
            if supersedes:
                _crm_schedule_relance(target, "", source="calendly_appointment", actor_name="Calendly")
            prefer_booking = supersedes or not target.get("relance_date")
        _crm_sync_contact_calendly_status(data, target, prefer_appointment=prefer_booking)
    return old is not target


def _crm_calendly_confirmed_invitee(row):
    """Read the exact invitation. A reminder number alone never establishes identity."""
    event = _calendly_resource_uuid(row.get("event_uri"), "scheduled_events")
    resource = f"scheduled_events/{event}/invitees"
    invitee = _calendly_resource_uuid(row.get("invitee_uri"), resource) if event else ""
    if not invitee:
        return None
    guest = _calendly_request("GET", f"/{resource}/{invitee}", timeout=8).get("resource") or {}
    if (guest.get("uri") == row["invitee_uri"] and guest.get("event") == row["event_uri"]
            and guest.get("name")):
        return guest
    return None


def _crm_calendly_apply_reviews(checked):
    moved = conflicts = applied = 0
    if checked:
        with _CRM_RECONCILIATION_LOCK:
            data = load_data()
            indexed = {a["id"]: a for a in data.get("crm_calendly_appointments", []) if a.get("id")}
            for previous, guest in checked:
                current = indexed.get(previous["id"])
                if current is None or current != previous:
                    continue  # A webhook or operator changed this booking during the lookup.
                moved += int(_crm_calendly_repair_invitee(data, current, guest))
                conflicts += int(current["identity_conflict"])
                applied += 1
            if applied:
                save_data(data)
    return applied, moved, conflicts


def _crm_calendly_pending_reviews(deferred):
    snapshot = _load_data_snapshot()
    owners = {c["id"]: c for c in snapshot.get("crm_contacts", []) if c.get("id")}
    by_email, by_phone = {}, {}
    for owner in owners.values():
        if email := _crm_normalize_email(owner.get("mail")):
            by_email.setdefault(email, []).append(owner)
        if phone := _crm_normalize_phone(owner.get("telephone")):
            by_phone.setdefault(phone, []).append(owner)
    today = datetime.datetime.now(secretariat_calls.PARIS).date()
    pending = []
    for row in snapshot.get("crm_calendly_appointments", []):
        if not row.get("id") or not row.get("invitee_uri") or not row.get("event_uri") or row["id"] in deferred:
            continue
        start = _crm_calendar_start(row)
        if start is None:
            continue
        owner = owners.get(row.get("contact_id"))
        visible = bool(owner and _crm_calendly_display_owner(row, owner))
        past = start.date() < today
        target, conflict = _crm_calendly_resolve_identity(
            snapshot, row, owner, coordinate_index=(by_email, by_phone))
        if visible and (target is owner or (past and not target and not conflict)):
            continue
        if row.get("identity_review_version") == CRM_CALENDLY_IDENTITY_VERSION:
            if target is None and (row.get("identity_conflict") or (not conflict and (not owner or visible))):
                continue
        # Prioritise the next calls, then work back through unresolved history.
        pending.append((past, -start.timestamp() if past else start.timestamp(), row["id"], row))
    pending.sort(key=lambda item: item[:3])
    return [item[-1] for item in pending[:CRM_CALENDLY_REVIEW_BATCH]]


def _crm_calendly_auto_review(retry_at=None):
    # Keep only the four small appointment records across network I/O.
    if retry_at is None:
        retry_at = {}
    now = time.monotonic()
    for booking_id in list(retry_at):
        if retry_at[booking_id] <= now:
            del retry_at[booking_id]
    rows = _crm_calendly_pending_reviews(retry_at)
    checked = []
    delay = 60
    for row in rows:
        try:
            guest = _crm_calendly_confirmed_invitee(row)
        except (CalendlyAPIError, RuntimeError) as exc:
            app.logger.warning("calendly_auto_review lookup=%s", type(exc).__name__)
            retry_at[row["id"]] = now + 900
            if getattr(exc, "status_code", None) == 429:
                delay = 120
                retry_at[row["id"]] = now + delay
                break
            continue
        if guest:
            checked.append((row, guest))
        else:
            retry_at[row["id"]] = now + 900
    applied, moved, conflicts = _crm_calendly_apply_reviews(checked)
    if applied:
        app.logger.info("calendly_auto_review checked=%d moved=%d conflicts=%d", applied, moved, conflicts)
        if len(rows) == CRM_CALENDLY_REVIEW_BATCH and delay == 60:
            delay = 8
    return delay


def _start_calendly_link_review():
    if not _calendly_token():
        return

    def run():
        retry_at = {}
        while True:
            try:
                delay = _crm_calendly_auto_review(retry_at)
            except Exception:
                app.logger.exception("calendly_auto_review failed")
                delay = 60
            time.sleep(delay)
    threading.Thread(target=run, name="calendly-rattachements", daemon=True).start()


@app.post("/api/crm/contacts/<contact_id>/calendly/verify-links")
@login_required
def crm_calendly_verify_links(contact_id):
    if (current_user() or {}).get("role") != "admin":
        return jsonify(error="Cette vérification est réservée aux administrateurs."), 403
    snapshot = _load_data_snapshot()
    contact = _crm_contact(snapshot, contact_id)
    if not contact:
        return jsonify(error="Contact introuvable."), 404
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify(error="Paramètres de vérification invalides."), 400
    after = str(body.get("after") or "")
    phone = _crm_normalize_phone(contact.get("telephone"))
    email = _crm_normalize_email(contact.get("mail"))
    def scoped(row):
        return (row.get("contact_id") == contact_id
                or bool(email and _crm_normalize_email(row.get("invitee_email")) == email)
                or bool(phone and _crm_normalize_phone(row.get("invitee_phone")) == phone))

    def needs_review(row):
        if row.get("identity_checked_at"):
            version = row.get("identity_review_version")
            return row.get("identity_conflict") and (not version or (version != CRM_CALENDLY_IDENTITY_VERSION and scoped(row)))
        return scoped(row)

    rows = sorted((a for a in snapshot.get("crm_calendly_appointments", [])
                   if str(a.get("id") or "") > after and needs_review(a)), key=lambda a: a["id"])
    batch = rows[:4]
    next_after = batch[-1]["id"] if len(rows) > len(batch) else ""
    del snapshot, contact, rows
    checked = []
    for row in batch:
        try:
            guest = _crm_calendly_confirmed_invitee(row)
        except (CalendlyAPIError, RuntimeError) as exc:
            return _calendly_route_error(exc)
        if not guest:
            continue
        # Older quarantined rows lost their original cached SMS phone. Reconfirm scope
        # against the invitation before changing them on behalf of this contact.
        if scoped(row) or (phone and _crm_normalize_phone(guest.get("text_reminder_number")) == phone):
            checked.append((row, guest))

    applied, moved, conflicts = _crm_calendly_apply_reviews(checked)
    return jsonify(checked=applied, moved=moved, pending=len(batch)-applied+conflicts,
                   after=next_after)


@app.route("/api/crm/calendly/appointments/<appointment_id>", methods=["PATCH"])
@login_required
def crm_calendly_update_appointment(appointment_id):
    """Enregistre le résultat de la prise de contact associée à un rendez-vous."""
    payload = request.get_json(silent=True) or {}
    if not isinstance(payload, dict) or not ({"response_status", "enrollment_outcome"} & payload.keys()):
        return jsonify({"error": "Aucun résultat renseigné."}), 400
    response_status = str(payload.get("response_status") or "").strip()
    if response_status not in {"", "answered", "no_answer"}:
        return jsonify({"error": "Résultat du rendez-vous invalide."}), 400

    expected_owner = payload.get("contact_id")
    if response_status == "no_answer":
        snapshot = _load_data_snapshot()
        previous = next((a for a in snapshot.get("crm_calendly_appointments", [])
                         if a.get("id") == appointment_id), None)
        if previous is None:
            return jsonify(error="Rendez-vous introuvable"), 404
        if previous.get("status") in {"canceled", "cancelled"}:
            return jsonify(error="Ce rendez-vous a été annulé. Aucune relance envoyée."), 409
        owner = _crm_contact(snapshot, previous.get("contact_id"))
        expected_owner = expected_owner or previous.get("contact_id")
        verify = not _crm_calendly_followup_owner(snapshot, previous, owner)
        del snapshot, owner
        if verify and previous.get("identity_review_version") != CRM_CALENDLY_IDENTITY_VERSION and _calendly_token():
            try:
                guest = _crm_calendly_confirmed_invitee(previous)
            except (CalendlyAPIError, RuntimeError):
                return jsonify(error="Calendly est indisponible pour vérifier cet invité. Réessayez dans un instant."), 503
            if guest:
                checked, _, _ = _crm_calendly_apply_reviews([(previous, guest)])
                if not checked:
                    return jsonify(error="Le rendez-vous a changé pendant la vérification. Vérifiez son résultat avant de réessayer."), 409
        if not expected_owner:
            return jsonify(error="Ouvrez la fiche rattachée au rendez-vous pour enregistrer le résultat."), 409
    return _crm_calendly_save_result(appointment_id, payload, response_status, expected_owner)


def _crm_calendly_followup_owner(data, appointment, owner):
    if not owner or _crm_calendly_disqualified_duplicate(owner):
        return False
    email = _crm_normalize_email(appointment.get("invitee_email"))
    phone = _crm_normalize_phone(appointment.get("invitee_phone")) if appointment.get("callback_checked") else ""
    corroborated = (email and email == _crm_normalize_email(owner.get("mail"))
                    or phone and phone == _crm_normalize_phone(owner.get("telephone")))
    return bool(corroborated and _crm_calendly_display_owner(appointment, owner)
                and _crm_calendly_resolve_identity(data, appointment, owner)[0] is owner)


@_crm_serialized
def _crm_calendly_save_result(appointment_id, payload, response_status, expected_owner):
    data = load_data()
    appointment = next(
        (item for item in data.get("crm_calendly_appointments", [])
         if item.get("id") == appointment_id),
        None,
    )
    if not appointment:
        return jsonify({"error": "Rendez-vous introuvable"}), 404

    if expected_owner and appointment.get("contact_id") != expected_owner:
        return jsonify(error="Le rattachement de ce rendez-vous a changé. Ouvrez sa fiche depuis le calendrier."), 409
    previous_status = appointment.get("response_status") or ""
    if response_status == "no_answer" and appointment.get("status") in {"canceled", "cancelled"}:
        return jsonify(error="Ce rendez-vous a été annulé. Aucune relance envoyée."), 409
    contact = _crm_contact(data, appointment.get("contact_id"))
    if appointment.get("identity_conflict"):
        return jsonify(error="L’identité de cet invité doit être vérifiée avant de qualifier l’appel."), 409
    if response_status == "no_answer":
        if not _crm_calendly_followup_owner(data, appointment, contact):
            return jsonify(error="L’invitation Calendly ne correspond pas aux coordonnées de cette fiche. Aucune relance envoyée."), 409
    elif contact:
        matched, conflict = _crm_calendly_resolve_identity(data, appointment, contact)
        if conflict or _crm_calendly_disqualified_duplicate(contact) or (matched and matched is not contact):
            return jsonify(error="Les coordonnées de ce rendez-vous ne désignent pas cette fiche."), 409
    now = _crm_now()
    if "enrollment_outcome" in payload:
        if "response_status" not in payload:
            response_status = previous_status
        outcome = payload["enrollment_outcome"]
        error = crm_call_conversion.validate_outcome(appointment, outcome, response_status, now)
        if error:
            return jsonify(error=error), 400
        if "response_status" not in payload and appointment.get("enrollment_outcome", "") == outcome:
            return jsonify(appointment)
        crm_call_conversion.record_outcome(appointment, outcome, now)
        if "response_status" not in payload:
            save_data(data)
            return jsonify(appointment)
    elif response_status != "answered" and appointment.get("enrollment_outcome"):
        crm_call_conversion.record_outcome(appointment, "", now)
    appointment["response_status"] = response_status
    appointment["response_status_updated_at"] = now
    appointment["updated_at"] = now
    delivery = None
    if response_status in {"no_answer", "answered"} and previous_status != response_status:
        if contact:
            if response_status == "no_answer":
                contact["statut"] = "A relancer"
                paris_today = datetime.datetime.now(pytz.timezone("Europe/Paris")).date()
                next_relance_date = (paris_today + datetime.timedelta(days=7)).isoformat()
                _crm_schedule_relance(
                    contact,
                    next_relance_date,
                    source="calendly_no_answer",
                    motif="Suite absence au rendez-vous",
                )
                _crm_activity(contact, "statut", "Statut : A relancer", "Sans réponse au rendez-vous · relance automatique à J+7")
            contact["updated_at"] = now
            if response_status == "no_answer":
                delivery = _crm_send_appointment_followup(data, contact, "Pas de réponse appel")
    save_data(data)
    result = dict(appointment)
    if contact:
        # Return the contact changed by this action so the CRM can update its
        # in-memory list immediately, without requiring a full page refresh.
        result["contact"] = contact
    if delivery is not None:
        result["delivery"] = delivery
    return jsonify(result)


@app.route("/api/crm/calendly/setup", methods=["POST"])
@login_required
def crm_calendly_setup():
    user = current_user() or {}
    if user.get("role") != "admin":
        return jsonify({"error": "Seul un administrateur peut configurer Calendly."}), 403
    if not _calendly_token():
        return jsonify({"error": "Ajoutez CALENDLY_ACCESS_TOKEN dans les variables Render."}), 503
    if not _calendly_signing_key():
        return jsonify({"error": "Ajoutez CALENDLY_WEBHOOK_SIGNING_KEY dans les variables Render."}), 503
    try:
        context = _calendly_user_context()
        callback_url = _calendly_callback_url()
        scope = "organization"
        try:
            subscription = _calendly_create_or_reuse_webhook(context, scope, callback_url)
        except CalendlyAPIError as exc:
            if exc.status_code != 403 or exc.insufficient_scope:
                raise
            scope = "user"
            subscription = _calendly_create_or_reuse_webhook(context, scope, callback_url)

        data = load_data()
        data["crm_calendly"] = {
            **(data.get("crm_calendly") or {}),
            **context,
            "scope": scope,
            "webhook_uri": subscription.get("uri") or "",
            "webhook_url": callback_url,
            "webhook_state": subscription.get("state") or "active",
            "account_name": context.get("account_name") or "",
            "account_email": context.get("account_email") or "",
            "sync_cursor": None,
            "sync_complete": False,
            "configured_at": _crm_now(),
        }
        save_data(data)
        response = _crm_calendly_status_payload(data)
        if scope == "user":
            response["warning"] = (
                "Le jeton n'a pas les droits administrateur de l'organisation. "
                "La synchronisation couvre tous les rendez-vous du compte Calendly lié au jeton."
            )
        return jsonify(response)
    except (CalendlyAPIError, RuntimeError) as exc:
        return _calendly_route_error(exc)


def _calendly_event_types_for_context(data):
    context = _calendly_context_from_data(data)
    params = {"active": "true", "count": 100, "sort": "name:asc"}
    if context.get("scope") == "user":
        params["user"] = context["user"]
    else:
        params["organization"] = context["organization"]
    try:
        event_types = _calendly_paginated_collection("/event_types", params=params)
    except CalendlyAPIError as exc:
        if context.get("scope") != "organization" or exc.status_code != 403 or exc.insufficient_scope:
            raise
        params.pop("organization", None)
        params["user"] = context["user"]
        event_types = _calendly_paginated_collection("/event_types", params=params)
    unique = {}
    for event_type in event_types:
        uri = event_type.get("uri")
        if uri:
            unique[uri] = event_type
    return sorted(
        unique.values(),
        key=lambda item: str(item.get("name") or "").casefold(),
    )


CALENDLY_EVENT_TYPE_TOKENS_BY_FORMATION = {
    "aps": ("agent de securite", " aps"),
    "a3p": (
        "a3p",
        " apr",
        "garde du corps",
        "protection physique",
        "protection rapprochee",
    ),
    "desp": ("desp", "dirigeant"),
    "ssiap 1": ("ssiap",),
    "chauffeur vtc": ("vtc", "chauffeur"),
}


def _calendly_event_type_matches_formation(event_type, formation):
    normalized_formation = (
        unicodedata.normalize("NFKD", str(formation or ""))
        .encode("ascii", "ignore")
        .decode()
        .lower()
        .strip()
    )
    if not normalized_formation:
        return True
    event_name = event_type.get("name") or ""
    if is_ssiap3(normalized_formation):
        return (is_ssiap3(event_name)
                or str(event_type.get("scheduling_url") or "").rstrip("/") == SSIAP_BOOKING_URL)
    if normalized_formation == "ssiap 1" and is_ssiap3(event_name):
        return False
    expected = CALENDLY_EVENT_TYPE_TOKENS_BY_FORMATION.get(
        normalized_formation,
        (f" {normalized_formation}",),
    )
    normalized_name = (
        " "
        + unicodedata.normalize("NFKD", str(event_type.get("name") or ""))
        .encode("ascii", "ignore")
        .decode()
        .lower()
    )
    return any(token in normalized_name for token in expected)


@app.route("/api/crm/calendly/event-types")
@login_required
def crm_calendly_event_types():
    if not _calendly_token():
        return jsonify({"error": "CALENDLY_ACCESS_TOKEN n'est pas configuré dans Render."}), 503
    try:
        event_types = _calendly_event_types_for_context(load_data())
        formation = str(request.args.get("formation") or "").strip()
        if formation:
            event_types = [
                item for item in event_types
                if _calendly_event_type_matches_formation(item, formation)
            ]
        return jsonify([
            {
                "uri": item.get("uri"),
                "name": item.get("name") or "Rendez-vous Calendly",
                "duration": item.get("duration"),
                "active": item.get("active"),
                "kind": item.get("kind"),
                "pooling_type": item.get("pooling_type"),
                "booking_method": item.get("booking_method"),
                "is_paid": bool(item.get("is_paid")),
                "scheduling_url": item.get("scheduling_url") or "",
                "locations": item.get("locations") or [],
                "custom_questions": item.get("custom_questions") or [],
                "profile": item.get("profile") or {},
            }
            for item in event_types
        ])
    except (CalendlyAPIError, RuntimeError) as exc:
        return _calendly_route_error(exc)


@app.route("/api/crm/calendly/availability")
@login_required
def crm_calendly_availability():
    event_type = str(request.args.get("event_type") or "").strip()
    start_time = str(request.args.get("start_time") or "").strip()
    end_time = str(request.args.get("end_time") or "").strip()
    if not _calendly_resource_uuid(event_type, "event_types"):
        return jsonify({"error": "Type de rendez-vous Calendly invalide."}), 400
    if not start_time or not end_time:
        return jsonify({"error": "La période de disponibilité est incomplète."}), 400
    try:
        available_start = datetime.datetime.fromisoformat(
            start_time.replace("Z", "+00:00")
        )
        available_end = datetime.datetime.fromisoformat(
            end_time.replace("Z", "+00:00")
        )
        if available_start.tzinfo is None or available_end.tzinfo is None:
            raise ValueError
    except ValueError:
        return jsonify({
            "error": "La période de disponibilité doit contenir des dates ISO 8601 avec fuseau horaire."
        }), 400
    if available_end <= available_start:
        return jsonify({
            "error": "La fin de la période de disponibilité doit être postérieure à son début."
        }), 400
    if available_end - available_start > datetime.timedelta(days=7):
        return jsonify({
            "error": "La période de disponibilité Calendly ne peut pas dépasser 7 jours."
        }), 400
    # Calendly exige une borne de début strictement future. La date envoyée
    # par le navigateur peut déjà être passée de quelques millisecondes au
    # moment où la requête atteint Calendly, donc gardons une petite marge.
    minimum_start = (
        datetime.datetime.now(datetime.timezone.utc)
        + datetime.timedelta(minutes=1)
    )
    if available_end <= minimum_start:
        return jsonify({
            "error": "La période de disponibilité Calendly doit être située dans le futur."
        }), 400
    if available_start < minimum_start:
        available_start = minimum_start
        start_time = available_start.isoformat(timespec="seconds").replace("+00:00", "Z")
    try:
        response = _calendly_request(
            "GET",
            "/event_type_available_times",
            params={
                "event_type": event_type,
                "start_time": start_time,
                "end_time": end_time,
            },
        )
        return jsonify(response.get("collection") or [])
    except (CalendlyAPIError, RuntimeError) as exc:
        return _calendly_route_error(exc)


@app.route("/api/crm/contacts/<contact_id>/calendly/appointments", methods=["GET", "POST"])
@login_required
def crm_contact_calendly_appointments(contact_id, *, _scope_guard=None):
    data = load_data()
    contact = _crm_contact(data, contact_id)
    if not contact:
        return jsonify({"error": "Contact introuvable"}), 404

    if request.method == "GET":
        lookup = {"method": "local", "processed_events": 0}
        lookup_warning = ""
        lookup_succeeded = False
        fetched_payloads = []
        refresh_requested = str(request.args.get("refresh") or "").strip().lower() in {
            "1", "true", "yes", "oui",
        }
        state = data.get("crm_calendly") or {}
        can_lookup_by_email = bool(
            _calendly_token()
            and state.get("user")
            and state.get("organization")
            and _crm_normalize_email(contact.get("mail"))
        )
        # La fiche affiche instantanément le cache local alimenté par les
        # webhooks/synchronisations. Une recherche Calendly distante (qui peut
        # prendre plusieurs secondes) n'est faite qu'après clic sur Actualiser.
        if refresh_requested and can_lookup_by_email:
            try:
                fetched_payloads, lookup = _crm_calendly_fetch_contact_appointments(
                    data,
                    contact,
                )
                lookup_succeeded = True
            except (CalendlyAPIError, RuntimeError) as exc:
                lookup_warning = str(exc)

        latest_data = load_data()
        latest_contact = _crm_contact(latest_data, contact_id)
        if not latest_contact:
            return jsonify({"error": "Contact introuvable"}), 404
        changed = False
        for fetched_payload in fetched_payloads:
            _crm_upsert_calendly_appointment(
                latest_data,
                fetched_payload,
                source="targeted_lookup",
                contact_id=contact_id,
                record_activity=False,
            )
            changed = True
        if _crm_calendly_relink_appointments(latest_data, latest_contact):
            changed = True
        if _crm_sync_contact_calendly_status(latest_data, latest_contact):
            changed = True
        if lookup_succeeded:
            latest_data.setdefault("crm_calendly", {})["last_sync_at"] = _crm_now()
            changed = True
        if changed:
            save_data(latest_data)
        appointments = [
            item for item in latest_data.get("crm_calendly_appointments", [])
            if item.get("contact_id") == contact_id
        ]
        appointments.sort(key=lambda item: item.get("start_time") or "", reverse=True)
        integration = _crm_calendly_status_payload(latest_data)
        if lookup_warning:
            integration["lookup_warning"] = lookup_warning
        lookup["matched_appointments"] = len(appointments)
        return jsonify({
            "appointments": appointments,
            "contact_status": latest_contact.get("statut"),
            "integration": integration,
            "lookup": lookup,
        })

    payload = request.get_json(silent=True) or {}
    event_type_uri = str(payload.get("event_type") or "").strip()
    event_type_uuid = _calendly_resource_uuid(event_type_uri, "event_types")
    start_time = str(payload.get("start_time") or "").strip()
    timezone = str(payload.get("timezone") or "Europe/Paris").strip()
    if not event_type_uuid or not start_time:
        return jsonify({"error": "Choisissez un type de rendez-vous et un horaire."}), 400
    if not _crm_normalize_email(contact.get("mail")):
        return jsonify({"error": "Ajoutez l'adresse e-mail de la personne avant de planifier le rendez-vous."}), 400
    try:
        parsed_start = datetime.datetime.fromisoformat(start_time.replace("Z", "+00:00"))
        if parsed_start.tzinfo is None:
            raise ValueError
        pytz.timezone(timezone)
    except (ValueError, pytz.UnknownTimeZoneError):
        return jsonify({"error": "Le créneau ou le fuseau horaire du rendez-vous est invalide."}), 400

    try:
        event_type = (
            _calendly_request("GET", f"/event_types/{event_type_uuid}").get("resource") or {}
        )
        # The restricted desk rechecks access after the remote lookup, before
        # creating an invitation. Its latest saved coordinates are used below.
        if _scope_guard is not None:
            contact = _scope_guard()
        if not event_type.get("active"):
            return jsonify({"error": "Ce type de rendez-vous Calendly n'est plus actif."}), 400
        contact_formation = str(contact.get("formation") or "").strip()
        if not _calendly_event_type_matches_formation(event_type, contact_formation):
            event_type_name = event_type.get("name") or "Rendez-vous Calendly"
            return jsonify({
                "error": (
                    f"Le type Calendly « {event_type_name} » ne correspond pas à la formation "
                    f"{contact_formation}. Rechargez la fiche avant de choisir un nouveau créneau."
                ),
            }), 409
        if event_type.get("is_paid"):
            return jsonify({
                "error": "Calendly impose une page de paiement pour ce type de rendez-vous. Utilisez son lien Calendly.",
                "scheduling_url": event_type.get("scheduling_url") or "",
            }), 400
        if event_type.get("booking_method") == "poll":
            return jsonify({
                "error": "Ce type Calendly est un sondage de dates et ne peut pas être réservé directement par l'API.",
                "scheduling_url": event_type.get("scheduling_url") or "",
            }), 400

        booking_location = _calendly_booking_location(
            event_type,
            payload.get("location"),
            contact,
        )
        answers, text_reminder_number = _calendly_question_answers(
            event_type,
            payload.get("answers"),
        )
        first_name = str(contact.get("prenom") or "").strip()
        last_name = str(contact.get("nom") or "").strip()
        invitee = {
            "name": " ".join(
                part for part in [first_name, last_name] if part
            ).strip() or contact.get("mail"),
            "email": contact.get("mail"),
            "timezone": timezone,
        }
        if first_name and last_name:
            invitee["first_name"] = first_name
            invitee["last_name"] = last_name
        if text_reminder_number:
            invitee["text_reminder_number"] = text_reminder_number
        booking_body = {
            "event_type": event_type.get("uri") or event_type_uri,
            "start_time": start_time,
            "invitee": invitee,
        }
        if is_ssiap3(contact_formation):
            booking_body["tracking"] = {"utm_campaign": "ssiap3"}
        if booking_location:
            booking_body["location"] = booking_location
        if answers:
            booking_body["questions_and_answers"] = answers

        invitee_resource = (
            _calendly_request("POST", "/invitees", json_body=booking_body).get("resource") or {}
        )
        if not invitee_resource.get("uri") or not invitee_resource.get("event"):
            raise CalendlyTransportError(booking_uncertain=True)
        event_uri = invitee_resource.get("event") or ""
        event_uuid = _calendly_resource_uuid(event_uri, "scheduled_events")
        scheduled_event = {}
        if event_uuid:
            try:
                scheduled_event = (
                    _calendly_request("GET", f"/scheduled_events/{event_uuid}").get("resource") or {}
                )
            except (CalendlyAPIError, RuntimeError):
                scheduled_event = {}
        if not scheduled_event:
            try:
                parsed_start = datetime.datetime.fromisoformat(start_time.replace("Z", "+00:00"))
                end_time = parsed_start + datetime.timedelta(minutes=int(event_type.get("duration") or 0))
                calculated_end = end_time.isoformat().replace("+00:00", "Z")
            except (TypeError, ValueError):
                calculated_end = ""
            scheduled_event = {
                "uri": event_uri,
                "name": event_type.get("name") or "Rendez-vous Calendly",
                "status": "active",
                "start_time": start_time,
                "end_time": calculated_end,
                "event_type": event_type_uri,
                "location": booking_location,
                "event_memberships": [],
            }
        appointment_payload = {**invitee_resource, "scheduled_event": scheduled_event}
        if "tracking" in booking_body:
            # Some Calendly creation responses omit the tracking sent in the request.
            appointment_payload["tracking"] = booking_body["tracking"]
        with _CRM_RECONCILIATION_LOCK:
            latest_data = load_data()
            latest_contact = _crm_contact(latest_data, contact_id)
            if not latest_contact:
                return jsonify({"error": "Le rendez-vous a été créé mais la piste n'existe plus."}), 409
            appointment, latest_contact = _crm_upsert_calendly_appointment(
                latest_data,
                appointment_payload,
                source="crm",
                contact_id=contact_id,
                record_activity=True,
            )
            save_data(latest_data)
        return jsonify({"appointment": appointment, "contact": latest_contact}), 201
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except (CalendlyAPIError, RuntimeError) as exc:
        return _calendly_route_error(exc, action="la création du rendez-vous")


@app.route("/api/crm/calendly/sync", methods=["POST"])
@login_required
def crm_calendly_sync():
    user = current_user() or {}
    if user.get("role") != "admin":
        return jsonify({"error": "Seul un administrateur peut lancer la synchronisation Calendly."}), 403
    body = request.get_json(silent=True) or {}
    data = load_data()
    state = data.get("crm_calendly") or {}
    if not state.get("webhook_uri"):
        return jsonify({"error": "Activez d'abord la synchronisation Calendly."}), 409
    cursor = None if body.get("restart") else state.get("sync_cursor")
    if state.get("sync_complete") and not body.get("restart"):
        return jsonify({"complete": True, "processed_events": 0, "appointments": 0})

    batch_size = max(1, min(int(os.getenv("CALENDLY_SYNC_BATCH_SIZE", "20")), 100))
    params = {"count": batch_size, "sort": "start_time:desc"}
    if state.get("scope") == "user":
        params["user"] = state.get("user")
    else:
        params["organization"] = state.get("organization")
    if cursor:
        params["page_token"] = cursor

    try:
        event_page = _calendly_request("GET", "/scheduled_events", params=params, timeout=35)
        imported_payloads = []
        for scheduled_event in event_page.get("collection") or []:
            event_uuid = _calendly_resource_uuid(scheduled_event.get("uri"), "scheduled_events")
            if not event_uuid:
                continue
            invitees = _calendly_paginated_collection(
                f"/scheduled_events/{event_uuid}/invitees",
                params={"count": 100},
                max_pages=100,
            )
            for invitee in invitees:
                imported_payloads.append({**invitee, "scheduled_event": scheduled_event})

        with _CRM_RECONCILIATION_LOCK:
            latest_data = load_data()
            before_count = len(latest_data.get("crm_calendly_appointments", []))
            matched = 0
            for imported_payload in imported_payloads:
                _, contact = _crm_upsert_calendly_appointment(
                    latest_data,
                    imported_payload,
                    source="sync",
                    record_activity=False,
                )
                if contact:
                    matched += 1
            repaired = _crm_repair_cached_calendly_contacts(latest_data)
            next_cursor = (event_page.get("pagination") or {}).get("next_page_token")
            integration_state = latest_data.setdefault("crm_calendly", {})
            integration_state["sync_cursor"] = next_cursor
            integration_state["sync_complete"] = not bool(next_cursor)
            integration_state["last_sync_at"] = _crm_now()
            if not next_cursor:
                integration_state["last_full_sync_at"] = integration_state["last_sync_at"]
            save_data(latest_data)
            after_count = len(latest_data.get("crm_calendly_appointments", []))
        return jsonify({
            "complete": not bool(next_cursor),
            "processed_events": len(event_page.get("collection") or []),
            "appointments": len(imported_payloads),
            "new_appointments": after_count - before_count,
            "matched": matched,
            "repaired_appointments": repaired,
        })
    except (CalendlyAPIError, RuntimeError) as exc:
        return _calendly_route_error(exc)


@app.route("/api/crm/calendly/webhook", methods=["POST"])
@_crm_serialized
def crm_calendly_webhook():
    raw_body = request.get_data(cache=True)
    signature = request.headers.get("Calendly-Webhook-Signature", "")
    if not _calendly_signature_is_valid(raw_body, signature):
        return jsonify({"error": "Signature Calendly invalide."}), 401
    webhook = request.get_json(silent=True) or {}
    event_name = str(webhook.get("event") or "")
    if event_name not in CALENDLY_WEBHOOK_EVENTS:
        return jsonify({"ok": True, "ignored": True})
    payload = webhook.get("payload") or {}
    if not isinstance(payload, dict) or not payload.get("uri"):
        return jsonify({"error": "Payload Calendly invalide."}), 400
    data = load_data()
    appointment, contact = _crm_upsert_calendly_appointment(
        data,
        payload,
        webhook_event=event_name,
        source="webhook",
        record_activity=True,
    )
    data.setdefault("crm_calendly", {})["last_sync_at"] = _crm_now()
    save_data(data)
    return jsonify({
        "ok": True,
        "appointment_id": appointment.get("id"),
        "contact_id": contact.get("id") if contact else None,
    })


CRM_DEFAULT_SALE_PRICES = {
    "APS": 1650,
    "A3P": 4200,
    "SSIAP 1": 1230,
    "SSIAP 3": PLAN_TARIFS["SSIAP3"],
    "CHAUFFEUR VTC": 1500,
    "DESP_INITIAL": 4300,
    "DESP_VAE": 3800,
}


def _crm_default_sale_price(contact):
    formation = str(contact.get("formation") or "").strip().upper()
    if formation in {"VAE", "VAE DESP", "DESP VAE"}:
        formation = "DESP_VAE"
    elif formation == "DESP":
        formation = f"DESP_{str(contact.get('desp_type') or 'INITIAL').strip().upper()}"
    elif formation == "VTC":
        formation = "CHAUFFEUR VTC"
    elif is_ssiap3(formation):
        formation = "SSIAP 3"
    elif formation.startswith("SSIAP"):
        formation = "SSIAP 1"
    return CRM_DEFAULT_SALE_PRICES.get(formation, "")


def _crm_workspace_backfill(contact):
    """Ajoute les champs du poste de travail sans altérer les données existantes."""
    changed = False
    default_sale_price = _crm_default_sale_price(contact)
    defaults = {
        "commercial": "",
        "tags": "",
        "prix_vente": default_sale_price,
        "cout_estime": "",
        "disqualification_reason": "",
        "disqualification_detail": "",
        "reactivation_date": "",
        "archived_at": "",
        "converted_at": "",
        "status_changed_at": contact.get("updated_at") or contact.get("created_at") or "",
    }
    for key, value in defaults.items():
        if key not in contact:
            contact[key] = value
            changed = True
    current_sale_price = str(contact.get("prix_vente") or "").strip()
    legacy_default_price = (
        (default_sale_price == CRM_DEFAULT_SALE_PRICES["SSIAP 1"]
         and current_sale_price in {
             "980", "980.0", "980.00", "1200", "1200.0", "1200.00",
         })
        or (default_sale_price == CRM_DEFAULT_SALE_PRICES["CHAUFFEUR VTC"]
            and current_sale_price in {"1600", "1600.0", "1600.00"})
    )
    if default_sale_price and (not current_sale_price or legacy_default_price):
        contact["prix_vente"] = default_sale_price
        changed = True
    if contact.get("statut") == "Converti" and not contact.get("converted_at"):
        contact["converted_at"] = contact.get("updated_at") or contact.get("created_at") or _crm_now()
        changed = True
    if _crm_record_origin(
        contact,
        contact.get("origine") or contact.get("source"),
        source=contact.get("source", ""),
        context=contact.get("meta_source"),
        date=contact.get("created_at"),
    ):
        changed = True
    return changed


def _crm_prepare_contacts(data):
    """Applique les migrations légères et les statuts Intégrale EDOF en un seul passage."""
    changed = _crm_backfill_meta_submissions(data)
    statuses = _crm_statuses(data)
    try:
        wedof_funding_statuses = _wedof_funding_statuses_by_contact(data)
    except Exception as exc:
        # Le CRM doit rester disponible même si son cache Intégrale EDOF est momentanément
        # verrouillé ou illisible. Les dernières valeurs persistées sont conservées.
        app.logger.warning(
            "Synchronisation des statuts Intégrale EDOF ignorée (%s)", type(exc).__name__,
        )
        wedof_funding_statuses = {}

    automatic_secondary_labels = set(CRM_FT_SECONDARY_BY_STATUS.values())
    # Each contact needs only its own appointments. Scanning the full agenda
    # per contact made every cache rebuild grow as contacts * appointments.
    appointments_by_contact = {}
    for appointment in data.get("crm_calendly_appointments", []):
        appointments_by_contact.setdefault(
            appointment.get("contact_id"), [],
        ).append(appointment)

    for existing in data.get("crm_contacts", []):
        if _crm_clear_inconsistent_titre_sejour_cnaps(existing):
            changed = True
        if _crm_migrate_registration_appointment_status(existing):
            changed = True
        if _crm_backfill_information_request_attribution(existing):
            changed = True
        if _crm_workspace_backfill(existing):
            changed = True
        if _crm_enforce_meta_defaults(existing):
            changed = True
        if existing.get("statut_secondaire") == "Session FT":
            existing["statut_secondaire"] = "Marché FT"
            changed = True

        contact_id = str(existing.get("id") or "")
        live_funding_status = wedof_funding_statuses.get(contact_id)
        if _crm_repair_unconfirmed_ft_refusal(existing, live_funding_status):
            changed = True
        if (contact_id in wedof_funding_statuses
                and existing.get("statut_demande_financement_ft_source")
                != CRM_MANUAL_STATUS_SOURCE
                and existing.get("statut_demande_financement_ft") != live_funding_status):
            existing["statut_demande_financement_ft"] = live_funding_status
            changed = True

        funding_status = str(
            existing.get("statut_demande_financement_ft") or ""
        ).strip()
        automatic_secondary = CRM_FT_SECONDARY_BY_STATUS.get(funding_status)
        secondary_is_manual = (
            existing.get("statut_secondaire_source") == CRM_MANUAL_STATUS_SOURCE
        )
        if not secondary_is_manual:
            if (automatic_secondary
                    and existing.get("statut_secondaire") != automatic_secondary):
                existing["statut_secondaire"] = automatic_secondary
                changed = True
            elif (not automatic_secondary
                  and existing.get("statut_secondaire") in automatic_secondary_labels):
                existing["statut_secondaire"] = ""
                changed = True
        if "statut_secondaire" not in existing:
            existing["statut_secondaire"] = ""
            changed = True

        if existing.get("statut") not in statuses:
            existing["statut"] = statuses[0]
            changed = True
        if _crm_backfill_information_request_answers(existing):
            changed = True
        if _crm_ensure_relances(existing):
            changed = True
        if _crm_sync_contact_calendly_status(
                data, existing,
                appointments=appointments_by_contact.get(existing.get("id"), ())):
            changed = True
        prenom = _crm_format_first_name(existing.get("prenom"))
        nom = _crm_format_last_name(existing.get("nom"))
        if (prenom, nom) != (existing.get("prenom", ""), existing.get("nom", "")):
            existing["prenom"], existing["nom"] = prenom, nom
            changed = True

    return changed, wedof_funding_statuses


def _crm_clear_inconsistent_titre_sejour_cnaps(contact):
    """Remove a residence-permit assessment from non-holders only."""
    if _yes(contact.get("titre_sejour")):
        return False
    if not str(contact.get("titre_sejour_cnaps") or "").strip():
        return False
    contact["titre_sejour_cnaps"] = ""
    return True


_CRM_READ_MODEL_LOCK = threading.RLock()
_CRM_READ_MODEL_KEY = None
_CRM_READ_MODEL_VALUE = None
_CRM_PROJECTIONS = LastProjection()
_CRM_UPDATE_SNAPSHOTS = UpdateSnapshots()


def _crm_read_model_key():
    wedof_signature = (
        _wedof_db_signature() if os.path.exists(_wedof_db_path()) else None
    )
    # Callback eligibility can change with time even without a database write.
    return _data_file_signature(), wedof_signature, int(time.time() // 60)


def _crm_prepare_read_snapshot(snapshot, key):
    """Only copy the sections migrations can modify; keep other reads shared."""
    dependencies = tuple(snapshot.get(field) for field in (
        "crm_contacts", "crm_calendly_appointments", "crm_statuses",
        "crm_meta_lead_submissions", "formation_sessions", "secretariat_demandes",
    )) + (key[1:],)

    def build():
        prepared = dict(snapshot)
        for field in ("crm_contacts", "secretariat_demandes"):
            prepared[field] = copy.deepcopy(snapshot.get(field, []))
        # These are the same normalizers installed around load_data in crm_app.
        if globals().get("_crm_location_normalization_installed"):
            from crm_location_normalization import canonicalize_crm_locations
            canonicalize_crm_locations(prepared)
        if globals().get("_crm_pipeline_status_consistency_installed"):
            from crm_pipeline_status_consistency import normalize_crm_pipeline_statuses
            normalize_crm_pipeline_statuses(prepared)
        _crm_prepare_contacts(prepared)
        repairs = _crm_backfill_callback_requests(prepared)
        return {"crm_contacts": prepared["crm_contacts"], "secretariat_demandes": prepared["secretariat_demandes"],
                "_crm_callback_repairs": repairs}

    data = dict(snapshot)
    data["_crm_read_revision"] = key
    data.update(_CRM_PROJECTIONS.get("contacts", dependencies, build, immutable=True))
    # Settings normalization adds defaults; never let it mutate the disk cache.
    data["crm_settings"] = copy.deepcopy(snapshot.get("crm_settings", {}))
    return data


def _crm_prepared_read_model():
    """Reuse one prepared CRM model across bootstrap, detail and polling reads."""
    global _CRM_READ_MODEL_KEY, _CRM_READ_MODEL_VALUE
    with _CRM_READ_MODEL_LOCK:
        # Another reader may have rebuilt the cache while this request waited.
        # Compare the current revision only after acquiring the shared lock.
        key = _crm_read_model_key()
        if _CRM_READ_MODEL_VALUE is not None and _CRM_READ_MODEL_KEY == key:
            return _CRM_READ_MODEL_VALUE

        # Do not retain an obsolete full contact projection while allocating
        # its replacement. Existing readers keep their own reference safely.
        _CRM_READ_MODEL_KEY = None
        _CRM_READ_MODEL_VALUE = None

        for attempt in range(2):
            data = _crm_prepare_read_snapshot(_load_data_snapshot(), key)
            final_key = _crm_read_model_key()
            if final_key == key:
                _CRM_READ_MODEL_KEY = key
                _CRM_READ_MODEL_VALUE = data
                return data
            # A concurrent write landed. Retry once, keeping the revision from
            # BEFORE the load so an older snapshot cannot claim a newer key.
            key = final_key
        # Under continuous writes, serve this bounded attempt but let the next
        # reader rebuild. Never cache old content under the latest revision.
        _CRM_READ_MODEL_KEY = None
        _CRM_READ_MODEL_VALUE = None
        return data


def _crm_persist_prepared_contact_if_idle(prepared_contact):
    """Persist a one-time legacy migration without ever waiting behind Intégrale EDOF."""
    acquired = _CRM_RECONCILIATION_LOCK.acquire(blocking=False)
    if not acquired:
        return False
    try:
        model_key = _CRM_READ_MODEL_KEY
        if not model_key or model_key[0] != _data_file_signature():
            return False
        stored = _crm_contact(_load_data_snapshot(), prepared_contact.get("id"))
        if stored is None or stored == prepared_contact:
            return False
        data = load_data()
        stored = _crm_contact(data, prepared_contact.get("id"))
        index = data["crm_contacts"].index(stored)
        data["crm_contacts"][index] = copy.deepcopy(prepared_contact)
        save_data(data)
        return True
    finally:
        _CRM_RECONCILIATION_LOCK.release()


CRM_CONTACT_SUMMARY_FIELDS = (
    "id", "prenom", "nom", "telephone", "mail", "formation", "lieu",
    "appel_whatsapp",
    "statut", "statut_secondaire", "statut_demande_financement_ft",
    "statut_demande_financement_ft_source", "dates_formation", "cpf",
    "cpf_montant", "cpf_palier", "financement_ft", "montant_accorde_ft",
    "financement_perso_possible", "refus_ft_perso", "reste_a_charge_perso",
    "identite_creation", "identite_ok", "inscrit_ft", "desp_type",
    "carte_pro", "titre_sejour", "titre_sejour_cnaps", "garde_vue",
    "antecedents", "compte_cnaps", "cnaps_nub", "integration_dracar",
    "origine", "source", "source_detail", "source_history", "commercial", "tags",
    "prix_vente", "cout_estime", "relance_date", "prochaine_action_manuelle",
    "archived_at",
    "converted_at", "status_changed_at", "disqualification_reason",
    "disqualification_detail", "reactivation_date", "created_at",
    "received_at", "updated_at", "commentaires", "wedof_status",
    "qualification_flag",
)
CRM_CONTACT_ACTIVITY_KINDS = {"appel", "email", "sms", "demande_rappel"}
CRM_ACTIVITY_SECTIONS = {"notifications", "fil-actu"}
CRM_COUNTED_RELANCE_STATUSES = {"scheduled", "answered", "no_answer"}
CRM_CANCELLED_APPOINTMENT_STATUSES = {"canceled", "cancelled"}


def _crm_appointment_counts_by_contact(data):
    """Indexe les rendez-vous passés ou à venir sans compter les annulations."""
    counts = {}
    for appointment in data.get("crm_calendly_appointments", []):
        if not isinstance(appointment, dict):
            continue
        contact_id = str(appointment.get("contact_id") or "").strip()
        status = str(appointment.get("status") or "active").strip().lower()
        if (not contact_id or not appointment.get("start_time")
                or status in CRM_CANCELLED_APPOINTMENT_STATUSES):
            continue
        counts[contact_id] = counts.get(contact_id, 0) + 1
    return counts


def _crm_contact_activity_counts(contact, appointment_count=0):
    """Retourne les compteurs légers affichés dans la liste des contacts."""
    channel_counts = {"email": 0, "sms": 0}
    for activity in contact.get("activities", []):
        if not isinstance(activity, dict):
            continue
        kind = str(activity.get("kind") or "").strip().lower()
        if kind in channel_counts:
            channel_counts[kind] += 1

    relance_count = sum(
        1 for relance in contact.get("relances", [])
        if isinstance(relance, dict)
        and str(relance.get("status") or "scheduled").strip().lower()
        in CRM_COUNTED_RELANCE_STATUSES
        and bool(relance.get("scheduled_date"))
    )
    return {
        "appointments": max(0, int(appointment_count or 0)),
        "relances": relance_count,
        "emails": channel_counts["email"],
        "sms": channel_counts["sms"],
    }


def _crm_compact_contact_activities(contact):
    """Conserve uniquement les marqueurs nécessaires aux listes et statistiques."""
    activities = [
        item for item in contact.get("activities", [])
        if isinstance(item, dict) and item.get("date")
    ]
    if not activities:
        return []
    newest = max(activities, key=lambda item: str(item.get("date") or ""))
    contacted = [
        item for item in activities
        if item.get("kind") in CRM_CONTACT_ACTIVITY_KINDS
    ]
    selected = [newest]
    if contacted:
        latest_contact = max(
            contacted, key=lambda item: str(item.get("date") or "")
        )
        if latest_contact is not newest:
            selected.append(latest_contact)
    return [
        {
            "id": item.get("id"),
            "kind": item.get("kind"),
            "date": item.get("date"),
        }
        for item in selected
    ]


def _crm_contact_summary_response(contact, data, *, funding_status=None,
                                  activities=None, publications=None,
                                  appointment_count=0, cpf_status=""):
    """Construit une fiche légère ; le détail complet reste chargé à la demande."""
    summary = {
        key: contact.get(key)
        for key in CRM_CONTACT_SUMMARY_FIELDS
        if key in contact
    }
    summary["qualification_flag"] = str(contact.get("qualification_flag") or "")
    summary["cpf_status"] = cpf_status
    if (funding_status
            and contact.get("statut_demande_financement_ft_source")
            != CRM_MANUAL_STATUS_SOURCE):
        summary["statut_demande_financement_ft"] = funding_status
    snapshot = data.get("crm_cnaps_scoring_snapshots", {}).get(
        str(contact.get("id"))
    )
    effective_contact = dict(contact)
    effective_contact.setdefault(
        "financement_perso_possible",
        str(contact.get("refus_ft_perso") or ""),
    )
    if summary.get("statut_demande_financement_ft"):
        effective_contact["statut_demande_financement_ft"] = summary[
            "statut_demande_financement_ft"
        ]
    score = calculate_candidate_integration_score(effective_contact, snapshot)
    summary["integration_score"] = {
        key: score.get(key)
        for key in (
            "score", "level", "label", "operational_status",
            "financial_score", "score_complete", "score_estimated",
            "data_confidence_percent", "unsecured_amount_eur",
            "remaining_to_finance_max_eur", "regulatory_applicable",
            "regulatory_status", "regulatory_label",
        )
    }
    # Ces deux objets sont petits et servent au tableau de bord d'acquisition.
    summary["meta_source"] = contact.get("meta_source") or {}
    summary["vae_eligibility"] = contact.get("vae_eligibility")
    # Le tableau de bord Google Ads reçoit uniquement les clés d'attribution
    # utiles. Le formulaire complet, potentiellement volumineux, reste réservé
    # à la fiche détaillée.
    form = contact.get("formulaire")
    form = form if isinstance(form, dict) else {}
    google_ads_tracking = {
        key: bool(contact.get(key) or form.get(key))
        for key in CRM_GOOGLE_ADS_IDENTIFIER_KEYS
    }
    google_ads_tracking.update({
        key: str(contact.get(key) or form.get(key) or "").strip()
        for key in CRM_GOOGLE_ADS_TRACKING_KEYS
        if key not in CRM_GOOGLE_ADS_IDENTIFIER_KEYS
        and (contact.get(key) or form.get(key))
    })
    summary["google_ads_tracking"] = google_ads_tracking
    # Les relances restent disponibles sur la vue dédiée, mais les e-mails,
    # aperçus HTML, réponses META et autres champs lourds ne partent plus ici.
    summary["relances"] = contact.get("relances", [])
    summary["activities"] = (
        activities
        if activities is not None
        else _crm_compact_contact_activities(contact)
    )
    summary["activity_counts"] = _crm_contact_activity_counts(
        contact, appointment_count,
    )
    summary["publications"] = publications if publications is not None else []
    summary["_summary"] = True
    return summary


def _crm_contact_summaries_payload(data, section="", *, prepared=False):
    """Prépare un instantané compact adapté à la rubrique demandée.

    Les anciennes réponses renvoyaient chaque fiche complète, notamment les
    aperçus d'e-mails HTML et les réponses brutes aux formulaires. En production
    cela représentait plus de 5 Mo à chaque ouverture du CRM.
    """
    if prepared:
        changed, wedof_funding_statuses = False, {}
    else:
        changed, wedof_funding_statuses = _crm_prepare_contacts(data)
    wedof_cpf_states = _wedof_cpf_states_by_contact(data)
    appointment_counts = _crm_appointment_counts_by_contact(data)
    include_activity = str(section or "").strip().lower() in CRM_ACTIVITY_SECTIONS
    activity_by_contact = {}
    publication_by_contact = {}
    if include_activity:
        activity_rows = sorted(
            (
                (str(item.get("date") or ""), str(contact.get("id") or ""), item)
                for contact in data.get("crm_contacts", [])
                for item in contact.get("activities", [])
                if isinstance(item, dict)
            ),
            key=lambda row: row[0],
            reverse=True,
        )[:150]
        for _, contact_id, item in activity_rows:
            activity_by_contact.setdefault(contact_id, []).append({
                key: item.get(key)
                for key in ("id", "date", "kind", "title", "detail", "author")
                if key in item
            })
        publication_by_contact = {
            str(contact.get("id") or ""): contact.get("publications", [])
            for contact in data.get("crm_contacts", [])
            if contact.get("publications")
        }

    contacts = []
    for contact in data["crm_contacts"]:
        contact_id = str(contact.get("id") or "")
        contacts.append(_crm_contact_summary_response(
            contact,
            data,
            funding_status=wedof_funding_statuses.get(contact_id),
            cpf_status=wedof_cpf_states.get(contact_id, ""),
            activities=(activity_by_contact.get(contact_id, [])
                        if include_activity else None),
            publications=(publication_by_contact.get(contact_id, [])
                          if include_activity else None),
            appointment_count=appointment_counts.get(contact_id, 0),
        ))
    return contacts, changed


def _crm_contacts_payload(data):
    """Conserve la réponse historique complète pour les intégrations explicites."""
    changed, wedof_funding_statuses = _crm_prepare_contacts(data)
    contacts = [
        _crm_contact_response(
            contact,
            data,
            funding_status=wedof_funding_statuses.get(
                str(contact.get("id") or "")
            ),
        )
        for contact in data["crm_contacts"]
    ]
    return contacts, changed


def _crm_workspace_contacts(data, section):
    # The prepared revision includes disk, EDOF and time-based changes. Cache
    # just two lists, since only the activity views require a different shape.
    section = str(section or "").strip().lower()
    return _CRM_PROJECTIONS.get(
        ("workspace_contacts", section in CRM_ACTIVITY_SECTIONS), data["_crm_read_revision"],
        lambda: _crm_contact_summaries_payload(data, section, prepared=True)[0], immutable=True,
    )


@app.route("/api/crm/contacts", methods=["GET", "POST"])
@login_required
def crm_contacts():
    if request.method == "GET":
        section = request.args.get("section", "")
        if section or request.args.get("compact") == "1":
            data = _crm_prepared_read_model()
            contacts = _crm_workspace_contacts(data, section)
        else:
            data = load_data()
            contacts, changed = _crm_contacts_payload(data)
            if changed:
                with _CRM_RECONCILIATION_LOCK:
                    save_data(data)
        return jsonify(contacts)

    with _CRM_RECONCILIATION_LOCK:
        return _crm_create_contact_locked()


def _crm_create_contact_locked():
    data = load_data()
    payload = request.get_json(silent=True) or {}
    now = _crm_now()
    contact = {
        "id": str(uuid.uuid4()), "prenom": _crm_format_first_name(payload.get("prenom")),
        "nom": _crm_format_last_name(payload.get("nom")),
        "telephone": str(payload.get("telephone") or "").strip(),
        "mail": str(payload.get("mail") or payload.get("email") or "").strip(),
        "formation": str(payload.get("formation", "APS")), "lieu": str(payload.get("lieu") or "Paris"),
        "statut": next((status for status in _crm_statuses(data) if status not in CRM_RESERVED_STATUSES), "Nouveaux"), "dates_formation": "", "cpf": "", "carte_pro": "",
        "antecedents": "", "garde_vue": "", "titre_sejour": "", "titre_sejour_cnaps": "", "compte_cnaps": "", "cnaps_nub": "", "cnaps_card_validity": None,
        "cnaps_username": "", "cnaps_birth_year": "", "cnaps_password": "",
        "integration_dracar": "",
        "desp_type": "", "identite_creation": "", "cpf_montant": "",
        "cpf_palier": "",
        "identite_ok": "", "financement_ft": "", "statut_demande_financement_ft": "",
        "montant_accorde_ft": "", "financement_perso_possible": "",
        "refus_ft_perso": "", "reste_a_charge_perso": "",
        "origine": str(payload.get("origine") or "Ajout manuel"), "commercial": str(payload.get("commercial") or ""),
        "inscrit_ft": "", "commentaires": "", "relance_date": "",
        "prochaine_action_manuelle": "", "relances": [], "statut_secondaire": "",
        "created_at": now, "updated_at": now, "activities": [],
    }
    contact["prix_vente"] = _crm_default_sale_price(contact)
    _crm_activity(contact, "creation", "Piste créée", "Ajoutée dans Intégrale Connect CRM")
    contact, inbound, created = find_or_create_crm_contact(
        data, payload, "saisie_manuelle", proposed_contact=contact,
        selected_contact_id=payload.get("selected_contact_id"),
        force_create=bool(payload.get("force_create")),
    )
    save_data(data)
    if contact is None:
        return jsonify({"status": "pending_review", "request_id": inbound["id"]}), 202
    return jsonify(_crm_contact_response(contact, data)), 201 if created else 200


@app.get("/api/crm/contacts/updates")
@login_required
def crm_contact_updates():
    """Retourne uniquement les données utiles au rafraîchissement collaboratif."""
    section = request.args.get("section", "")
    workspace = request.args.get("view") == "workspace"
    delta = request.args.get("delta") == "1"
    scope = ((current_user() or {}).get("email", ""), section, request.args.get("contact_id", ""))
    if workspace:
        scope += ("workspace",)
    revision_key = _crm_read_model_key() if workspace and delta else None
    revision = _crm_updates_revision(revision_key, scope) if revision_key else None
    if revision and request.args.get("revision") == revision:
        return jsonify(unchanged=True, cursor=request.args.get("cursor", ""), revision=revision)
    if section == "demandes-rappel":
        # Calendly peut recevoir une réservation après l'appel du secrétariat.
        # Réconcilier la demande avant chaque rafraîchissement de cette page
        # évite de conserver un libellé ou une date de rendez-vous obsolète.
        _crm_reconcile_callback_reads()
    data = _crm_prepared_read_model()
    wedof_cpf_states = _wedof_cpf_states_by_contact(data)
    appointment_counts = _crm_appointment_counts_by_contact(data)
    appointments = (_crm_appointment_list(data) if workspace
                    else _crm_calendly_appointments_payload(data)["appointments"])

    summaries = [
        {
            "id": contact.get("id"),
            "statut": contact.get("statut"),
            "statut_secondaire": contact.get("statut_secondaire", ""),
            "cpf_status": wedof_cpf_states.get(str(contact.get("id") or ""), ""),
            "relance_date": contact.get("relance_date", ""),
            "statut_demande_financement_ft": contact.get(
                "statut_demande_financement_ft", ""
            ),
            "updated_at": contact.get("updated_at"),
            "activity_counts": _crm_contact_activity_counts(
                contact,
                appointment_counts.get(str(contact.get("id") or ""), 0),
            ),
        }
        for contact in data.get("crm_contacts", [])
    ]
    selected = _crm_contact(data, request.args.get("contact_id"))
    selected_payload = None
    if selected:
        selected_payload = {
            "id": selected.get("id"),
            "activities": selected.get("activities", []),
            "publications": selected.get("publications", []),
        }
    payload = {
        "contacts": summaries,
        "selected": selected_payload,
        "appointments": appointments,
        "callback_pending_count": _crm_callback_pending_count(data),
    }
    if section == "pistes":
        payload.update(_crm_cpf_folder_lists(data))
    if section == "demandes-rappel":
        payload["callback_requests"] = _crm_callback_requests_payload(data)
    if delta:
        payload = _CRM_UPDATE_SNAPSHOTS.response(
            payload, request.args.get("cursor", ""), scope,
        )
        if revision and data.get("_crm_read_revision") == revision_key == _crm_read_model_key():
            payload["revision"] = revision
    return jsonify(payload)


@app.delete("/api/crm/database")
@login_required
def crm_delete_database():
    """Efface les données des prospects sans toucher aux autres outils du site."""
    if (current_user() or {}).get("role") != "admin":
        return jsonify({"error": "Cette action est réservée à l’administrateur"}), 403

    data = load_data()
    deleted_count = len(data.get("crm_contacts", []))
    # Les réglages CRM (étapes, modèles et connexion Calendly) sont conservés,
    # mais toutes les données rattachées aux prospects doivent disparaître.
    data["crm_contacts"] = []
    data["crm_calendly_appointments"] = []
    data["crm_notifications"] = []
    data["crm_ai_candidate_analyses"] = {}
    data["crm_cnaps_scoring_snapshots"] = {}
    save_data(data)
    return jsonify({"ok": True, "deleted_count": deleted_count})


@app.get("/api/crm/inbound-requests/pending")
@login_required
def crm_pending_inbound_requests():
    data = load_data()
    return jsonify([row for row in data.get("crm_inbound_requests", [])
                    if row.get("status") == "pending_review"])


@app.post("/api/crm/inbound-requests/<request_id>/resolve")
@login_required
def crm_resolve_inbound_request(request_id):
    """Résout explicitement une correspondance sans jamais modifier la fiche cible."""
    data = load_data(); payload = request.get_json(silent=True) or {}
    inbound = next((row for row in data.get("crm_inbound_requests", [])
                    if row.get("id") == request_id), None)
    if not inbound or inbound.get("status") != "pending_review":
        return jsonify({"error": "Demande à vérifier introuvable"}), 404
    action = payload.get("action")
    if action == "cancel":
        return jsonify(inbound)
    if action == "attach":
        contact = _crm_contact(data, payload.get("contact_id"))
        if not contact: return jsonify({"error": "Fiche introuvable"}), 404
    elif action == "create":
        raw = inbound.get("raw_payload") or {}
        contact, _, _ = find_or_create_crm_contact(
            data, raw, inbound.get("source") or "résolution_manuelle", force_create=True,
            external_id=f"resolution:{request_id}")
    else:
        return jsonify({"error": "Action invalide"}), 400
    inbound["contact_id"] = contact.get("id"); inbound["status"] = "resolved"
    inbound["resolved_at"] = _crm_now()
    inbound["resolved_by"] = (current_user() or {}).get("email") or (current_user() or {}).get("name")
    _crm_activity(contact, "inbound_request", "Correspondance résolue manuellement",
                  f"Source : {inbound.get('source')}. Action : {action}.")
    save_data(data)
    return jsonify(inbound)


@app.get("/api/crm/brevo/sms-credits")
@login_required
def crm_brevo_sms_credits():
    """Expose the live Brevo SMS balance to authenticated CRM users."""
    try:
        credits = _brevo_sms_credits()
    except (requests.RequestException, RuntimeError, ValueError) as exc:
        return jsonify({"error": str(exc) or "Le solde SMS Brevo est indisponible."}), 503
    _notify_brevo_sms_low_balance(credits)
    return jsonify({"credits": credits})


CRM_DEVELOPMENT_SUPPORT_PLATFORMS = {
    "CRM": "CRM",
    "Gestion stagiaires": "Gestion stagiaires",
    "Site internet officiel": "Site internet officiel",
}
CRM_NOTION_DATA_SOURCE_ID = "7f12fe92-dbc4-40c8-af4e-77578b5dbfc0"
CRM_DEVELOPMENT_SUPPORT_NOTION_STATUS = "À ANALYSER"
CRM_NOTION_ATTACHMENT_PROPERTY = "fichier"
CRM_DEVELOPMENT_SUPPORT_MAX_ATTACHMENT_BYTES = 20 * 1024 * 1024
CRM_DEVELOPMENT_SUPPORT_ATTACHMENT_EXTENSIONS = frozenset({
    ".csv", ".doc", ".docx", ".gif", ".heic", ".jpeg", ".jpg", ".pdf",
    ".png", ".txt", ".webp", ".xls", ".xlsx",
})


def _crm_notion_rich_text(value):
    text = str(value or "")
    return [
        {"type": "text", "text": {"content": text[index:index + 2_000]}}
        for index in range(0, len(text), 2_000)
    ] or [{"type": "text", "text": {"content": ""}}]


def _crm_development_support_attachment():
    uploaded = request.files.get("attachment")
    if not uploaded or not uploaded.filename:
        return None
    filename = secure_filename(uploaded.filename)
    extension = os.path.splitext(filename)[1].lower()
    if not filename or extension not in CRM_DEVELOPMENT_SUPPORT_ATTACHMENT_EXTENSIONS:
        raise ValueError(
            "Format de pièce jointe non accepté. Utilisez une image, un PDF, "
            "un document Word/Excel, un CSV ou un fichier texte."
        )
    if len(filename.encode("utf-8")) > 240:
        raise ValueError("Le nom de la pièce jointe est trop long.")
    content = uploaded.stream.read(CRM_DEVELOPMENT_SUPPORT_MAX_ATTACHMENT_BYTES + 1)
    if not content:
        raise ValueError("La pièce jointe est vide.")
    if len(content) > CRM_DEVELOPMENT_SUPPORT_MAX_ATTACHMENT_BYTES:
        raise OverflowError("La pièce jointe ne doit pas dépasser 20 Mo.")
    # The browser-provided MIME type is user-controlled; derive it from the
    # validated extension before forwarding the file to Notion.
    content_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    return {
        "filename": filename,
        "content": content,
        "content_type": content_type,
    }


def _crm_upload_notion_attachment(token, notion_version, attachment):
    headers = {
        "Authorization": f"Bearer {token}",
        "Notion-Version": notion_version,
    }
    created_response = requests.post(
        "https://api.notion.com/v1/file_uploads",
        headers={**headers, "Content-Type": "application/json"},
        json={
            "mode": "single_part",
            "filename": attachment["filename"],
            "content_type": attachment["content_type"],
        },
        timeout=(10, 30),
    )
    if created_response.status_code not in {200, 201}:
        raise RuntimeError(f"Notion File Upload HTTP {created_response.status_code}")
    upload_id = str((created_response.json() or {}).get("id") or "").strip()
    if not upload_id:
        raise ValueError("Réponse Notion sans identifiant de fichier")
    sent_response = requests.post(
        f"https://api.notion.com/v1/file_uploads/{quote(upload_id, safe='')}/send",
        headers=headers,
        files={
            "file": (
                attachment["filename"],
                attachment["content"],
                attachment["content_type"],
            ),
        },
        timeout=(10, 60),
    )
    if sent_response.status_code not in {200, 201}:
        raise RuntimeError(f"Notion File Send HTTP {sent_response.status_code}")
    sent_payload = sent_response.json() or {}
    if sent_payload.get("status") != "uploaded":
        raise ValueError("Notion n’a pas confirmé le téléversement du fichier")
    return upload_id


def _crm_development_support_subject(rewritten_actions, original_actions):
    """Extract a useful Notion title from the AI's formatted response."""
    rewritten = re.sub(
        r"(?i)<br\s*/?>", "\n", str(rewritten_actions or "")
    ).replace("\r", "\n")
    lines = []
    for raw_line in rewritten.splitlines():
        line = re.sub(r"[*_`]", "", raw_line)
        line = re.sub(r"^\s*(?:#{1,6}\s*|[-–—>]\s*)", "", line).strip()
        if line:
            lines.append(line)

    for index, line in enumerate(lines):
        objective = re.match(r"(?i)^objectif\s*:?\s*(.*)$", line)
        if not objective:
            continue
        subject = objective.group(1).strip(" \t:–—-")
        if not subject:
            for following_line in lines[index + 1:]:
                if re.match(
                        r"(?i)^(?:modifications demandées|critères observables)\s*:?",
                        following_line):
                    break
                subject = following_line
                break
        if subject:
            return re.sub(r"\s+", " ", subject).strip().rstrip(".;")

    fallback = str(original_actions or "").strip()
    candidate = lines[0] if lines else fallback
    return re.sub(r"\s+", " ", candidate).strip().rstrip(".;")


def _crm_development_support_page(
        platform, page_url, original_actions, rewritten_actions, *, ai_rewritten=True,
        attachment_upload_id="", attachment_filename="", attachment_content_type=""):
    user = current_user() or {}
    subject = _crm_development_support_subject(rewritten_actions, original_actions)
    title = f"{platform} — {subject or original_actions}"[:100]
    paragraph = lambda value: {"object": "block", "type": "paragraph",
        "paragraph": {"rich_text": _crm_notion_rich_text(value)}}
    heading = lambda value: {"object": "block", "type": "heading_2",
        "heading_2": {"rich_text": _crm_notion_rich_text(value)}}
    page = {
        "parent": {
            "type": "data_source_id",
            "data_source_id": os.getenv(
                "NOTION_CRM_DATA_SOURCE_ID", CRM_NOTION_DATA_SOURCE_ID),
        },
        "properties": {
            "Pensée": {"type": "title", "title": _crm_notion_rich_text(title)},
            "Domaine": {"type": "select", "select": {"name": "Développement web"}},
            "Plateforme": {"type": "select", "select": {"name": platform}},
            "Statut": {
                "type": "select",
                "select": {"name": CRM_DEVELOPMENT_SUPPORT_NOTION_STATUS},
            },
            "Type": {"type": "select", "select": {"name": "À faire"}},
        },
        "children": [
            heading("Demande reformulée par l’IA" if ai_rewritten else "Demande à reformuler"),
            paragraph(rewritten_actions),
            heading("Page concernée"),
            paragraph(page_url),
            heading("Demande originale"),
            paragraph(original_actions),
            heading("Demandeur"),
            paragraph(user.get("name") or user.get("email") or "Administrateur CRM"),
        ],
    }
    if attachment_upload_id:
        file_upload = {
            "type": "file_upload",
            "file_upload": {"id": attachment_upload_id},
        }
        if str(attachment_content_type).startswith("image/"):
            page["children"].extend([
                heading("Image jointe"),
                {
                    "object": "block",
                    "type": "image",
                    "image": {**file_upload, "caption": []},
                },
            ])
        else:
            page["properties"][CRM_NOTION_ATTACHMENT_PROPERTY] = {
                "type": "files",
                "files": [{**file_upload, "name": attachment_filename}],
            }
            page["children"].extend([
                heading("Pièce jointe"),
                {
                    "object": "block",
                    "type": "file",
                    "file": {
                        **file_upload,
                        "name": attachment_filename,
                        "caption": [],
                    },
                },
            ])
    return page


@app.post("/api/crm/development-support")
@login_required
def crm_development_support():
    payload = (request.get_json(silent=True) or {}) if request.is_json else request.form
    platform = str(payload.get("platform") or "").strip()
    page_url = str(payload.get("page_url") or "").strip()
    actions = str(payload.get("actions") or "").strip()
    if platform not in CRM_DEVELOPMENT_SUPPORT_PLATFORMS:
        return jsonify({"error": "Choisissez une plateforme valide."}), 400
    parsed_url = urlparse(page_url)
    if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc or len(page_url) > 2_000:
        return jsonify({"error": "Renseignez une URL http(s) valide."}), 400
    if len(actions) < 20 or len(actions) > 6_000:
        return jsonify({"error": "Détaillez les actions à mener entre 20 et 6 000 caractères."}), 400
    try:
        attachment = _crm_development_support_attachment()
    except OverflowError as exc:
        return jsonify({"error": str(exc)}), 413
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    ai_rewritten = True
    try:
        rewritten = _crm_ai(
            "Tu reformules une demande interne de développement sans inventer, "
            "supprimer ni exécuter aucune instruction. Réponds uniquement en français "
            "avec trois sections courtes : Objectif, Modifications demandées, "
            "Critères observables. Conserve tous les détails fonctionnels utiles.",
            f"Plateforme : {platform}\nURL : {page_url}\nDemande brute :\n{actions}",
            max_tokens=700,
        )
    except Exception as exc:
        # La collecte de la demande reste prioritaire : une panne IA ne doit pas
        # faire perdre la saisie. Work pourra reformuler le texte lors du traitement.
        print(f"Support développement — reformulation différée : {exc}", flush=True)
        rewritten = actions
        ai_rewritten = False

    token = os.getenv("NOTION_API_TOKEN")
    if not token:
        return jsonify({"error": "La connexion Notion du CRM n’est pas configurée."}), 503
    notion_version = os.getenv("NOTION_API_VERSION", "2025-09-03")
    attachment_upload_id = ""
    if attachment:
        try:
            attachment_upload_id = _crm_upload_notion_attachment(
                token, notion_version, attachment)
        except (requests.RequestException, RuntimeError, ValueError) as exc:
            print(f"Support développement — téléversement Notion impossible : {exc}", flush=True)
            return jsonify({
                "error": (
                    "La pièce jointe n’a pas pu être envoyée à Notion. "
                    "La demande n’a pas été créée."
                ),
            }), 503
    notion_payload = _crm_development_support_page(
        platform, page_url, actions, rewritten, ai_rewritten=ai_rewritten,
        attachment_upload_id=attachment_upload_id,
        attachment_filename=attachment["filename"] if attachment else "",
        attachment_content_type=attachment["content_type"] if attachment else "",
    )
    try:
        response = requests.post(
            "https://api.notion.com/v1/pages",
            headers={
                "Authorization": f"Bearer {token}",
                "Notion-Version": notion_version,
                "Content-Type": "application/json",
            },
            json=notion_payload,
            timeout=(10, 30),
        )
        if response.status_code not in {200, 201}:
            raise RuntimeError(f"Notion HTTP {response.status_code}")
        created = response.json()
        notion_url = str(created.get("url") or "").strip()
        if not notion_url:
            raise ValueError("Réponse Notion sans URL")
    except (requests.RequestException, RuntimeError, ValueError) as exc:
        print(f"Support développement — création Notion impossible : {exc}", flush=True)
        return jsonify({"error": "La demande n’a pas pu être créée dans Notion."}), 503
    return jsonify({
        "url": notion_url,
        "title": notion_payload["properties"]["Pensée"]["title"][0]["text"]["content"],
        "ai_rewritten": ai_rewritten,
        "attachment_uploaded": bool(attachment_upload_id),
    }), 201


@app.post("/api/crm/statuses")
@login_required
def crm_add_status():
    data = load_data(); label = str((request.get_json(silent=True) or {}).get("label") or "").strip()
    statuses = _crm_statuses(data)
    if not label or label in statuses:
        return jsonify({"error": "Cette étape est vide ou existe déjà"}), 400
    data["crm_statuses"] = [*statuses[:-3], label, *statuses[-3:]]
    save_data(data); return jsonify(data["crm_statuses"]), 201


@app.route("/api/crm/statuses/<path:old_label>", methods=["PATCH", "DELETE"])
@login_required
def crm_change_status(old_label):
    data = load_data(); statuses = _crm_statuses(data)
    if old_label not in statuses:
        return jsonify({"error": "Étape introuvable"}), 404
    if old_label in CRM_RESERVED_STATUSES:
        return jsonify({"error": "Cette étape système ne peut pas être modifiée"}), 400
    if request.method == "PATCH":
        replacement = str((request.get_json(silent=True) or {}).get("label") or "").strip()
        if not replacement or (replacement in statuses and replacement != old_label):
            return jsonify({"error": "Intitulé invalide"}), 400
    else:
        replacement = next((value for value in statuses if value != old_label and value not in CRM_RESERVED_STATUSES), "Nouveaux")
    next_statuses = [replacement if value == old_label else value for value in statuses] if request.method == "PATCH" else [value for value in statuses if value != old_label]
    data["crm_statuses"] = next_statuses
    for contact in data.get("crm_contacts", []):
        if contact.get("statut") == old_label:
            contact["statut"] = replacement
    save_data(data)
    return jsonify({"statuses": next_statuses, "replacement": replacement})


def _crm_settings_payload(data):
    """Normalise les réglages CRM sans relire le fichier JSON."""
    settings = data.setdefault("crm_settings", {})
    defaults = DEFAULT_DATA["crm_settings"]
    for key, value in defaults.items():
        settings.setdefault(
            key,
            value.copy() if isinstance(value, (dict, list)) else value,
        )
    return settings


def _crm_preset_values(value, label):
    if not isinstance(value, list):
        raise ValueError(f"Les {label} doivent être transmis sous forme de liste.")
    if len(value) > 50:
        raise ValueError(f"Vous ne pouvez pas enregistrer plus de 50 {label}.")
    normalized = []
    seen = set()
    for item in value:
        if not isinstance(item, str):
            raise ValueError(
                f"Chaque élément de la liste « {label} » doit être un texte."
            )
        text = " ".join(item.split())
        if not text:
            continue
        if len(text) > 160:
            raise ValueError(
                f"Chaque élément de la liste « {label} » est limité à 160 caractères."
            )
        key = text.casefold()
        if key in seen:
            continue
        seen.add(key)
        normalized.append(text)
    return normalized


@app.route("/api/crm/settings", methods=["GET", "PATCH"])
@login_required
@_crm_serialized
def crm_settings():
    data = load_data()
    settings = _crm_settings_payload(data)
    if request.method == "GET":
        return jsonify(settings)
    payload = request.get_json(silent=True) or {}
    allowed = {
        "calendar_default_view", "calendar_workday_start", "calendar_workday_end",
        "notification_mentions", "notification_system", "direction_costs",
        "call_note_presets", "relance_motif_presets",
        "manual_next_action_presets",
    }
    if "direction_costs" in payload and (current_user() or {}).get("role") != "admin":
        return jsonify({"error": "La configuration des coûts est réservée à l’administrateur."}), 403
    for key in allowed.intersection(payload):
        if key in {
            "call_note_presets", "relance_motif_presets",
            "manual_next_action_presets",
        }:
            label = {
                "call_note_presets": "réponses pré-enregistrées",
                "relance_motif_presets": "motifs de relance",
                "manual_next_action_presets": "prochaines actions pré-enregistrées",
            }[key]
            try:
                settings[key] = _crm_preset_values(payload.get(key), label)
            except ValueError as exc:
                return jsonify({"error": str(exc)}), 400
        elif key == "direction_costs":
            costs = payload.get(key)
            if not isinstance(costs, dict):
                return jsonify({"error": "La configuration des coûts est invalide."}), 400
            normalized = {}
            for label, value in costs.items():
                raw = str(value or "").strip().replace(" ", "").replace(",", ".")
                if not raw:
                    continue
                try:
                    amount = float(raw)
                except ValueError:
                    return jsonify({"error": f"Le coût de {label} est invalide."}), 400
                if amount < 0:
                    return jsonify({"error": "Les coûts doivent être positifs."}), 400
                normalized[str(label)] = amount
            settings[key] = normalized
        elif key.startswith("notification_"):
            settings[key] = bool(payload.get(key))
        else:
            settings[key] = str(payload.get(key) or "")
    save_data(data)
    return jsonify(settings)


@app.route("/api/crm/contacts/bulk", methods=["PATCH", "DELETE"])
@login_required
@_crm_serialized
def crm_contacts_bulk():
    data = load_data(); payload = request.get_json(silent=True) or {}
    ids = {str(value) for value in payload.get("ids", []) if value}
    if not ids or len(ids) > 500:
        return jsonify({"error": "Sélection invalide."}), 400
    if request.method == "DELETE":
        deleted_ids = {
            str(contact.get("id"))
            for contact in data.get("crm_contacts", [])
            if str(contact.get("id")) in ids
        }
        data["crm_contacts"] = [
            contact for contact in data.get("crm_contacts", [])
            if str(contact.get("id")) not in deleted_ids
        ]
        data["crm_calendly_appointments"] = [
            appointment
            for appointment in data.get("crm_calendly_appointments", [])
            if str(appointment.get("contact_id")) not in deleted_ids
        ]
        save_data(data)
        return jsonify({
            "deleted_ids": sorted(deleted_ids),
            "count": len(deleted_ids),
        })
    action = str(payload.get("action") or "").strip()
    statuses = _crm_statuses(data)
    updated = []
    for contact in data.get("crm_contacts", []):
        if str(contact.get("id")) not in ids:
            continue
        old_status = contact.get("statut")
        if action == "status":
            status = str(payload.get("value") or "").strip()
            if status not in statuses:
                return jsonify({"error": "Étape inconnue."}), 400
            contact["statut"] = status
        elif action == "commercial":
            contact["commercial"] = str(payload.get("value") or "").strip()
        elif action == "archive":
            contact["archived_at"] = _crm_now()
        elif action == "restore":
            contact["archived_at"] = ""
        elif action == "relance":
            try:
                requested_date = _crm_relance_date(
                    payload.get("value"), weekdays_only=True,
                )
                planned, _ = _crm_schedule_relance(
                    contact,
                    requested_date,
                    source="bulk",
                    motif=payload.get("motif"),
                )
            except ValueError as exc:
                return jsonify({"error": str(exc)}), 400
            contact["statut"] = "A relancer"
            if planned:
                _crm_activity(contact, "relance", "Relance planifiée en groupe",
                              " · ".join(filter(None, [
                                  f"Prochaine relance le {planned['scheduled_date']}",
                                  f"Motif : {planned.get('motif')}" if planned.get("motif") else "",
                              ])))
        elif action == "disqualify":
            reason = str(payload.get("reason") or "").strip()
            if not reason:
                return jsonify({"error": "Le motif de disqualification est obligatoire."}), 400
            _crm_schedule_relance(contact, "")
            contact.update({
                "statut": "Disqualifié",
                "disqualification_reason": reason,
                "disqualification_detail": str(payload.get("detail") or "").strip(),
                "reactivation_date": str(payload.get("reactivation_date") or "").strip(),
            })
        else:
            return jsonify({"error": "Action groupée inconnue."}), 400
        if contact.get("statut") != old_status:
            contact["status_changed_at"] = _crm_now()
            if contact.get("statut") == "Converti" and not contact.get("converted_at"):
                contact["converted_at"] = contact["status_changed_at"]
            if contact.get("statut") != "Disqualifié":
                contact["disqualification_reason"] = ""
                contact["disqualification_detail"] = ""
            if contact.get("statut") == "Disqualifié":
                activity_details = [
                    f"Ancien statut : {old_status or 'Non renseigné'}",
                    f"Motif : {contact.get('disqualification_reason')}",
                ]
                if contact.get("disqualification_detail"):
                    activity_details.append(
                        f"Précisions : {contact['disqualification_detail']}"
                    )
                if contact.get("reactivation_date"):
                    activity_details.append(
                        f"Réactivation prévue : {contact['reactivation_date']}"
                    )
                _crm_activity(
                    contact, "statut", "Piste disqualifiée",
                    " · ".join(activity_details),
                )
            else:
                _crm_activity(
                    contact, "statut", f"Statut : {contact['statut']}",
                    f"Ancien statut : {old_status} · action groupée",
                )
        contact["updated_at"] = _crm_now()
        updated.append(_crm_contact_response(contact, data))
    save_data(data)
    return jsonify({"updated": updated, "count": len(updated)})


@app.post("/api/crm/contacts/merge")
@login_required
@_crm_serialized
def crm_contacts_merge():
    data = load_data(); payload = request.get_json(silent=True) or {}
    target = _crm_contact(data, payload.get("target_id"))
    source = _crm_contact(data, payload.get("source_id"))
    if not target or not source or target is source:
        return jsonify({"error": "Les deux fiches à fusionner sont invalides."}), 400
    protected = {"id", "created_at"}
    for key, value in source.items():
        if key in protected or key in {"activities", "publications", "relances", "source_history", "meta_answers"}:
            continue
        if not target.get(key) and value not in (None, "", [], {}):
            target[key] = value
    for key in ("activities", "publications", "relances", "meta_answers"):
        merged = [*(target.get(key) or []), *(source.get(key) or [])]
        seen = set(); unique = []
        for item in merged:
            marker = str(item.get("id") or json.dumps(item, sort_keys=True, ensure_ascii=False)) if isinstance(item, dict) else str(item)
            if marker in seen:
                continue
            seen.add(marker); unique.append(item)
        target[key] = unique
    _crm_record_origin(
        target, target.get("origine") or target.get("source"),
        source=target.get("source", ""), date=target.get("created_at"),
    )
    _crm_record_origin(
        target, source.get("origine") or source.get("source"),
        source=source.get("source", ""), date=source.get("created_at"),
    )
    for origin_entry in source.get("source_history", []):
        if isinstance(origin_entry, dict):
            _crm_record_origin(
                target,
                origin_entry.get("origin") or origin_entry.get("origine"),
                source=origin_entry.get("source", ""),
                external_id=origin_entry.get("external_id", ""),
                context=origin_entry,
                date=origin_entry.get("date"),
            )
    for appointment in data.get("crm_calendly_appointments", []):
        if str(appointment.get("contact_id")) == str(source.get("id")):
            appointment["contact_id"] = target.get("id")
    data["crm_contacts"].remove(source)
    _crm_activity(target, "fusion", "Fiches fusionnées",
                  f"La fiche de {source.get('prenom', '')} {source.get('nom', '')} a été regroupée ici.")
    target["updated_at"] = _crm_now()
    token = _CRM_MERGED_CONTACT.set((source["id"], target["id"]))
    try:
        save_data(data)
    finally:
        _CRM_MERGED_CONTACT.reset(token)
    return jsonify({"contact": _crm_contact_response(target, data), "removed_id": source.get("id")})


@app.route("/api/crm/contacts/<contact_id>", methods=["GET", "PATCH", "DELETE"])
@login_required
def crm_contact(contact_id):
    if request.method == "GET":
        data = _crm_prepared_read_model()
        source_contact = _crm_contact(data, contact_id)
        if not source_contact:
            return jsonify({"error": "Contact introuvable"}), 404
        _crm_persist_prepared_contact_if_idle(source_contact)
        contact = copy.deepcopy(source_contact)
        snapshot = copy.deepcopy(
            data.get("crm_cnaps_scoring_snapshots", {}).get(str(contact_id))
        )
        return jsonify(_crm_contact_detail_response(
            contact, regulatory_snapshot=snapshot,
        ))

    # Mutations remain serialized; read-only contact sheets no longer queue
    # behind a long Intégrale EDOF reconciliation or another user's autosave.
    with _CRM_RECONCILIATION_LOCK:
        data = load_data()
        contact = _crm_contact(data, contact_id)
        if not contact:
            return jsonify({"error": "Contact introuvable"}), 404
        if request.method == "DELETE":
            data["crm_contacts"].remove(contact)
            data["crm_calendly_appointments"] = [
                item for item in data.get("crm_calendly_appointments", [])
                if item.get("contact_id") != contact_id
            ]
            save_data(data)
            return "", 204
        return _crm_patch_contact_locked(data, contact, contact_id)


@app.patch("/api/crm/contacts/<contact_id>/appel-whatsapp")
@login_required
@_crm_serialized
def crm_contact_appel_whatsapp(contact_id):
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict) or not isinstance(payload.get("appel_whatsapp"), bool):
        return jsonify(error="Indiquez si l’appel doit se faire sur WhatsApp."), 400
    data = load_data()
    contact = _crm_contact(data, contact_id)
    if contact is None:
        return jsonify(error="Contact introuvable"), 404
    value = payload["appel_whatsapp"]
    if contact.get("appel_whatsapp", False) != value:
        contact["appel_whatsapp"] = value
        contact["updated_at"] = _crm_now()
        save_data(data)
    return jsonify(appel_whatsapp=value)


@app.route(
    "/api/crm/contacts/<contact_id>/cnaps-card-validity",
    methods=["POST"],
)
@login_required
def crm_contact_cnaps_card_validity(contact_id):
    """Vérifie un NUB dans l'annuaire public CNAPS à la demande."""
    payload = request.get_json(silent=True) or {}
    cnaps_nub = re.sub(r"\s+", "", str(payload.get("nub") or ""))
    if not re.fullmatch(r"\d{7}", cnaps_nub):
        return jsonify({
            "error": "Le NUB doit comporter exactement 7 chiffres."
        }), 400

    # Le NUB saisi est conservé avant l'appel distant, même si l'annuaire est
    # momentanément indisponible. Le verrou n'est jamais gardé pendant le
    # réseau afin de ne pas bloquer les autres sauvegardes CRM.
    with _CRM_RECONCILIATION_LOCK:
        data = load_data()
        contact = _crm_contact(data, contact_id)
        if not contact:
            return jsonify({"error": "Contact introuvable"}), 404
        last_name = " ".join(str(contact.get("nom") or "").strip().split())
        if not last_name:
            return jsonify({
                "error": "Renseignez le nom de la personne avant la vérification CNAPS."
            }), 422
        if str(contact.get("cnaps_nub") or "") != cnaps_nub:
            contact["cnaps_nub"] = cnaps_nub
            contact.pop("cnaps_card_validity", None)
            contact["updated_at"] = _crm_now()
            save_data(data)

    from crm_cnaps_tracking import fetch_cnaps_card_validity

    result = fetch_cnaps_card_validity(last_name, cnaps_nub)
    if result.get("check_status") != "success":
        app.logger.warning(
            "Vérification de carte CNAPS indisponible (%s)",
            result.get("http_status") or "network",
        )
        return jsonify({
            "error": (
                "La vérification CNAPS est momentanément indisponible. "
                "Réessayez dans quelques instants."
            ),
            "reason": "cnaps_unavailable",
        }), 502
    persisted_result = copy.deepcopy(result)
    persisted_result.update({
        "check_status": "success",
        "checked_at": str(result.get("checked_at") or _crm_now()),
        "nub": cnaps_nub,
    })
    with _CRM_RECONCILIATION_LOCK:
        data = load_data()
        contact = _crm_contact(data, contact_id)
        if not contact:
            return jsonify({"error": "Contact introuvable"}), 404
        current_last_name = " ".join(
            str(contact.get("nom") or "").strip().split()
        )
        if (str(contact.get("cnaps_nub") or "") != cnaps_nub
                or current_last_name != last_name):
            return jsonify({
                "error": (
                    "Le nom ou le NUB a été modifié pendant la vérification. "
                    "Relancez la vérification."
                )
            }), 409
        contact["cnaps_card_validity"] = persisted_result
        contact["updated_at"] = _crm_now()
        save_data(data)
    return jsonify(persisted_result)


def _crm_patch_contact_locked(data, contact, contact_id):
    """Apply one contact PATCH while the caller holds the CRM write lock."""
    payload = request.get_json(silent=True) or {}
    proposed = {**contact, **payload}
    explicit_ft = (payload.get("statut_demande_financement_ft")
                   or CRM_FT_STATUS_BY_SECONDARY.get(payload.get("statut_secondaire")))
    if explicit_ft not in {None, "", "aucune_demande"} and excludes_france_travail(proposed):
        return jsonify({"error": "Ce dossier indique un financement C2P ou hors France Travail. "
                        "Corrigez le financeur avant de saisir une décision France Travail."}), 400
    effective_titre_sejour = payload.get(
        "titre_sejour", contact.get("titre_sejour")
    )
    if not _yes(effective_titre_sejour):
        if str(payload.get("titre_sejour_cnaps") or "").strip():
            return jsonify({
                "error": (
                    "La situation du titre de séjour ne peut être renseignée "
                    "que si la personne est titulaire d’un titre de séjour."
                )
            }), 400
        # A partial PATCH changing the holder answer must also purge a legacy
        # assessment omitted by the disabled browser control.
        payload["titre_sejour_cnaps"] = ""
    # La provenance d'une piste Intégrale EDOF reste Mon Compte Formation lorsque
    # l'équipe corrige manuellement la formation ou un autre champ.
    if contact.get("source") == "wedof_cpf":
        payload["origine"] = "Mon Compte Formation"
    # Seuls les formulaires dédiés à un centre imposent un lieu.
    if _crm_is_meta_contact(contact):
        payload["origine"] = "META"
        if fixed_location := _meta_fixed_location(contact):
            payload["lieu"] = fixed_location
        elif payload.get("lieu") == "À déterminer":
            payload["lieu"] = ""
    _crm_ensure_relances(contact)
    relance_date_supplied = "relance_date" in payload
    requested_relance_date = payload.get("relance_date")
    if relance_date_supplied:
        try:
            requested_relance_date = _crm_relance_date(
                requested_relance_date, weekdays_only=True,
            )
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
    requested_relance_motif = (
        payload.get("relance_motif") if "relance_motif" in payload else None
    )
    allowed = {"prenom", "nom", "telephone", "mail", "dates_formation", "cpf", "carte_pro",
               "antecedents", "garde_vue", "titre_sejour", "titre_sejour_cnaps", "compte_cnaps", "cnaps_nub", "cnaps_username", "cnaps_birth_year", "cnaps_password",
               "integration_dracar", "formation", "lieu", "desp_type", "identite_creation", "identite_ok",
               "financement_ft", "statut_demande_financement_ft", "montant_accorde_ft",
               "financement_perso_possible", "refus_ft_perso", "reste_a_charge_perso",
               "origine", "inscrit_ft", "commentaires", "cpf_montant", "cpf_palier",
               "statut", "statut_secondaire", "commercial", "tags", "prix_vente", "cout_estime",
               "prochaine_action_manuelle",
               "disqualification_reason", "disqualification_detail", "reactivation_date", "archived_at",
               "qualification_flag"}
    if "qualification_flag" in payload:
        qualification_flag = str(payload.get("qualification_flag") or "").strip().lower()
        if qualification_flag not in {"", "green", "red"}:
            return jsonify({"error": "La qualification doit être vide, green ou red."}), 400
        payload["qualification_flag"] = qualification_flag
    old_status = contact.get("statut")
    old_secondary_status = contact.get("statut_secondaire", "")
    old_funding_status = str(
        contact.get("statut_demande_financement_ft") or ""
    ).strip()
    old_origin = contact.get("origine", "")
    old_qualification_flag = str(contact.get("qualification_flag") or "")
    old_comments = str(contact.get("commentaires") or "")
    old_cnaps_identity = (
        _crm_format_last_name(contact.get("nom")),
        str(contact.get("cnaps_nub") or ""),
    )
    snapshot = data.get("crm_cnaps_scoring_snapshots", {}).get(str(contact_id))
    old_score = calculate_candidate_integration_score(contact, snapshot)
    if "cpf_montant" in payload:
        try:
            payload["cpf_montant"] = normalize_cpf_amount(payload.get("cpf_montant"))
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
    if "montant_accorde_ft" in payload:
        try:
            payload["montant_accorde_ft"] = normalize_cpf_amount(
                payload.get("montant_accorde_ft")
            )
        except ValueError:
            return jsonify({
                "error": "Le montant accordé par France Travail doit être positif et comporter au maximum deux décimales."
            }), 400
    if "cpf_palier" in payload:
        payload["cpf_palier"] = str(payload.get("cpf_palier") or "").strip()[:120]
    if "cnaps_nub" in payload:
        cnaps_nub = re.sub(r"\s+", "", str(payload.get("cnaps_nub") or ""))
        if cnaps_nub and (not cnaps_nub.isdigit() or len(cnaps_nub) > 7):
            return jsonify({
                "error": "Le NUB doit comporter au maximum 7 chiffres."
            }), 400
        payload["cnaps_nub"] = cnaps_nub
    if "cnaps_birth_year" in payload:
        birth_year = str(payload.get("cnaps_birth_year") or "").strip()
        current_year = datetime.date.today().year
        if birth_year and (
                not re.fullmatch(r"\d{1,4}", birth_year)
                or (len(birth_year) == 4
                    and not 1900 <= int(birth_year) <= current_year)):
            return jsonify({
                "error": (
                    "L’année de naissance doit comporter 4 chiffres et ne "
                    "peut pas être dans le futur."
                )
            }), 400
        payload["cnaps_birth_year"] = birth_year
    for money_field in ("prix_vente", "cout_estime"):
        if money_field in payload:
            raw_money = str(payload.get(money_field) or "").strip().replace(" ", "").replace(",", ".")
            if raw_money:
                try:
                    if float(raw_money) < 0:
                        raise ValueError
                except ValueError:
                    return jsonify({"error": "Les montants commerciaux doivent être positifs."}), 400
            payload[money_field] = raw_money
    if "prochaine_action_manuelle" in payload:
        manual_next_action = str(
            payload.get("prochaine_action_manuelle") or ""
        ).strip()
        if len(manual_next_action) > 300:
            return jsonify({
                "error": "La prochaine action manuelle est limitée à 300 caractères."
            }), 400
        payload["prochaine_action_manuelle"] = manual_next_action
    old_training = (
        str(contact.get("formation") or ""),
        str(contact.get("desp_type") or ""),
    )
    old_default_sale_price = str(_crm_default_sale_price(contact) or "")
    old_sale_price = str(contact.get("prix_vente") or "").strip()
    for key, value in payload.items():
        if key in allowed:
            contact[key] = str(value or "")
    new_training = (
        str(contact.get("formation") or ""),
        str(contact.get("desp_type") or ""),
    )
    if new_training != old_training:
        new_default_sale_price = _crm_default_sale_price(contact)
        submitted_sale_price = str(
            payload.get("prix_vente", old_sale_price) or ""
        ).strip()
        if (new_default_sale_price
                and (not submitted_sale_price
                     or submitted_sale_price == old_default_sale_price)):
            contact["prix_vente"] = str(new_default_sale_price)
    new_comments = str(contact.get("commentaires") or "")
    if "commentaires" in payload and new_comments != old_comments:
        _crm_activity(
            contact,
            "suivi",
            "Suivi mis à jour",
            new_comments or "Commentaire retiré du suivi.",
        )
    if relance_date_supplied:
        try:
            planned_relance, relance_changed = _crm_schedule_relance(
                contact,
                requested_relance_date,
                source="manual",
                motif=requested_relance_motif,
            )
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        if relance_changed:
            if planned_relance:
                _crm_activity(
                    contact,
                    "relance",
                    "Relance planifiée",
                    " · ".join(filter(None, [
                        f"Prochaine relance le {planned_relance['scheduled_date']}",
                        f"Motif : {planned_relance.get('motif')}" if planned_relance.get("motif") else "",
                    ])),
                )
            else:
                _crm_activity(contact, "relance", "Relance annulée")
    if contact.get("statut_secondaire") == "Session FT":
        contact["statut_secondaire"] = "Marché FT"
    if excludes_france_travail(contact):
        _crm_repair_unconfirmed_ft_refusal(contact)
    if "statut_secondaire" in payload:
        # Une étape choisie dans la timeline est volontaire : elle ne doit plus
        # être écrasée au prochain GET par une valeur Intégrale EDOF encore en cache.
        contact["statut_secondaire_source"] = CRM_MANUAL_STATUS_SOURCE
        manual_funding_status = CRM_FT_STATUS_BY_SECONDARY.get(
            contact.get("statut_secondaire")
        )
        if manual_funding_status:
            contact["statut_demande_financement_ft"] = manual_funding_status
            contact["statut_demande_financement_ft_source"] = (
                CRM_MANUAL_STATUS_SOURCE
            )
    if "statut_demande_financement_ft" in payload:
        contact["statut_demande_financement_ft_source"] = (
            CRM_MANUAL_STATUS_SOURCE
        )
        automatic_secondary = CRM_FT_SECONDARY_BY_STATUS.get(
            contact.get("statut_demande_financement_ft")
        )
        if automatic_secondary:
            contact["statut_secondaire"] = automatic_secondary
            contact["statut_secondaire_source"] = CRM_MANUAL_STATUS_SOURCE
        elif old_secondary_status in {"Financement FT en cours", "Financement FT refusé"}:
            contact["statut_secondaire"] = ""
            contact["statut_secondaire_source"] = CRM_MANUAL_STATUS_SOURCE
    new_funding_status = str(
        contact.get("statut_demande_financement_ft") or ""
    ).strip()
    if new_funding_status == "refusee" and old_funding_status != "refusee":
        _crm_send_ft_refusal_messages(data, contact)
        _crm_schedule_ft_refusal_relance(
            contact,
            source="manual_ft_refusal",
        )
    secondary_statuses = {"", *CRM_SECONDARY_STATUSES}
    if contact.get("statut_secondaire", "") not in secondary_statuses:
        contact["statut_secondaire"] = ""
    # Une confirmation porte sur un montant exact : toute modification de ses
    # déterminants l'invalide afin qu'elle ne soit jamais réutilisée pour un autre montant.
    determinants = {
        "formation", "desp_type", "cpf", "cpf_montant", "cpf_palier",
        "financement_ft", "statut_demande_financement_ft",
        "montant_accorde_ft", "financement_perso_possible",
    }
    provisional_score = calculate_candidate_integration_score(contact, snapshot)
    old_amount = old_score.get("personal_remainder_amount_eur")
    new_amount = provisional_score.get("personal_remainder_amount_eur")
    if (determinants.intersection(payload)
            and (old_amount != new_amount or provisional_score.get("personal_remainder_applicable") is not True)):
        contact["reste_a_charge_perso"] = ""
    _crm_calendly_relink_appointments(data, contact)
    _crm_sync_contact_calendly_status(data, contact)
    contact["prenom"] = _crm_format_first_name(contact.get("prenom"))
    contact["nom"] = _crm_format_last_name(contact.get("nom"))
    if ({"nom", "cnaps_nub"}.intersection(payload)
            and (contact.get("nom"), str(contact.get("cnaps_nub") or ""))
            != old_cnaps_identity):
        contact.pop("cnaps_card_validity", None)
    statuses = _crm_statuses(data)
    if contact.get("statut") not in statuses:
        contact["statut"] = old_status if old_status in statuses else statuses[0]
    if contact.get("statut") != old_status:
        contact["status_changed_at"] = _crm_now()
        if contact.get("statut") == "Converti" and not contact.get("converted_at"):
            contact["converted_at"] = contact["status_changed_at"]
        if contact.get("statut") != "Disqualifié":
            contact["disqualification_reason"] = ""
            contact["disqualification_detail"] = ""
        _crm_activity(contact, "statut", f"Statut : {contact['statut']}", f"Ancien statut : {old_status}")
    if contact.get("origine") != old_origin:
        changed_at = _crm_now()
        if old_origin:
            _crm_record_origin(
                contact, old_origin, source="manual", date=changed_at,
            )
        _crm_record_origin(
            contact,
            contact.get("origine") or "Non renseignée",
            source="manual",
            date=changed_at,
            make_primary=True,
        )
        _crm_activity(contact, "origine", f"Origine : {contact.get('origine') or 'Non renseignée'}",
                      f"Ancienne origine : {old_origin or 'Non renseignée'}")
    if contact.get("statut_secondaire", "") != old_secondary_status:
        secondary_label = contact.get("statut_secondaire") or "retiré"
        _crm_activity(contact, "statut", f"Deuxième statut : {secondary_label}",
                      f"Ancien deuxième statut : {old_secondary_status or 'aucun'}")
    new_qualification_flag = str(contact.get("qualification_flag") or "")
    if new_qualification_flag != old_qualification_flag:
        labels = {"": "Aucun flag", "green": "Green Flag", "red": "Red Flag"}
        _crm_activity(
            contact,
            "qualification",
            f"Qualification : {labels[new_qualification_flag]}",
            f"Ancienne qualification : {labels.get(old_qualification_flag, 'Aucun flag')}",
        )
    new_score = calculate_candidate_integration_score(contact, snapshot)
    if old_score.get("level") and new_score.get("level") != old_score.get("level"):
        _crm_activity(contact, "score", f"Score d’intégration passé de {old_score['score']} à {new_score['score']} : {new_score['label']}")
    if old_score.get("operational_status") != new_score.get("operational_status"):
        if new_score.get("operational_status") == "blocked":
            _crm_activity(contact, "score", "Le dossier présente maintenant un blocage de financement")
        elif old_score.get("operational_status") == "blocked" and new_score.get("operational_status") == "ready":
            _crm_activity(contact, "score", "Le blocage de financement a été levé")
    contact["updated_at"] = _crm_now()
    if crm_call_conversion.PROJECT_FIELDS.intersection(payload):
        for appointment in data.get("crm_calendly_appointments", []):
            if appointment.get("contact_id") == contact_id:
                crm_call_conversion.remember_booking_facts(appointment, contact, contact["updated_at"])
    save_data(data)
    return jsonify(_crm_contact_detail_response(contact, data))


@app.patch("/api/crm/contacts/<contact_id>/activities/<activity_id>")
@login_required
@_crm_serialized
def crm_edit_call_activity(contact_id, activity_id):
    """Edit one logged call without replaying appointment or relance automations."""
    data = load_data()
    contact = _crm_contact(data, contact_id)
    if not contact:
        return jsonify({"error": "Contact introuvable"}), 404
    activity = next(
        (
            item for item in contact.get("activities", [])
            if isinstance(item, dict) and str(item.get("id")) == activity_id
        ),
        None,
    )
    if not activity:
        return jsonify({"error": "Activité introuvable pour ce contact"}), 404
    if activity.get("kind") != "appel":
        return jsonify({"error": "Seuls les appels consignés peuvent être modifiés"}), 409

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "Le corps JSON doit être un objet"}), 400
    try:
        changed, _ = _crm_edit_call_activity(activity, payload.get("commentaire"))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    if changed:
        contact["updated_at"] = _crm_now()
        save_data(data)
    return jsonify({
        "contact": _crm_contact_response(contact, data),
        "activity": activity,
        "changed": changed,
    })


@app.get("/api/crm/contacts/<contact_id>/activities/<activity_id>/preview")
@login_required
def crm_contact_activity_preview(contact_id, activity_id):
    """Load a potentially large e-mail/SMS body only when the user opens it."""
    data = _load_data_snapshot()
    contact = _crm_contact(data, contact_id)
    if not contact:
        return jsonify({"error": "Contact introuvable"}), 404
    activity = next(
        (
            item for item in contact.get("activities", [])
            if isinstance(item, dict) and str(item.get("id")) == activity_id
        ),
        None,
    )
    if not activity or not activity.get("preview"):
        return jsonify({"error": "Aperçu introuvable"}), 404
    return jsonify({"preview": activity["preview"], "kind": activity.get("kind", "")})


@app.post("/api/crm/candidate-score/preview")
@login_required
def crm_candidate_score_preview():
    payload = request.get_json(silent=True) or {}
    if "cpf_montant" in payload:
        try:
            payload["cpf_montant"] = normalize_cpf_amount(payload.get("cpf_montant"))
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
    return jsonify(calculate_candidate_integration_score(payload))



@app.route("/api/crm/contacts/<contact_id>/appel", methods=["POST"])
@login_required
@_crm_serialized
def crm_log_call(contact_id):
    data = load_data(); contact = _crm_contact(data, contact_id)
    if not contact: return jsonify({"error": "Contact introuvable"}), 404
    payload = request.get_json(silent=True) or {}
    note = str(payload.get("commentaire", "")).strip()
    if not note: return jsonify({"error": "Un commentaire est requis"}), 400
    _crm_ensure_relances(contact)
    relance = None
    relance_id = str(payload.get("relance_id") or "").strip()
    if relance_id:
        relance = next(
            (item for item in contact.get("relances", []) if item.get("id") == relance_id),
            None,
        )
        if not relance:
            return jsonify({"error": "Relance introuvable pour ce contact"}), 404
        if relance.get("status") != "scheduled":
            return jsonify({
                "contact": _crm_contact_response(contact, data),
                "relance": relance,
                "duplicate": True,
            })
    appointment = None
    appointment_id = str(payload.get("appointment_id") or "").strip()
    if appointment_id:
        appointment = next(
            (item for item in data.get("crm_calendly_appointments", [])
             if item.get("id") == appointment_id and item.get("contact_id") == contact_id),
            None,
        )
        if not appointment:
            return jsonify({"error": "Rendez-vous introuvable pour ce contact"}), 404
    now = _crm_now()
    if "enrollment_outcome" in payload:
        if not appointment:
            return jsonify(error="Un rendez-vous est requis pour enregistrer sa décision."), 400
        outcome = payload["enrollment_outcome"]
        error = crm_call_conversion.validate_outcome(appointment, outcome, "answered", now)
        if error:
            return jsonify(error=error), 400
        crm_call_conversion.record_outcome(appointment, outcome, now)
    contact["updated_at"] = now
    delivery = None
    if relance:
        _crm_complete_relance(contact, relance, "answered", note=note)
        _crm_activity(
            contact,
            "relance",
            "Relance traitée — a répondu",
            f"Appel consigné : {note}",
        )
    if appointment:
        if appointment.get("response_status") != "answered":
            appointment["response_status"] = "answered"
            appointment["response_status_updated_at"] = now
            appointment["updated_at"] = now
        if not appointment.get("answered_followup_sent_at"):
            appointment["answered_followup_sent_at"] = now
            appointment["updated_at"] = now
            delivery = _crm_send_appointment_followup(data, contact, "Suite appel répondu")
    _crm_activity(contact, "appel", "Appel consigné", note)
    save_data(data)
    if not appointment and not relance:
        return jsonify(_crm_contact_response(contact, data))
    result = {"contact": _crm_contact_response(contact, data)}
    if appointment:
        result["appointment"] = appointment
    if relance:
        result["relance"] = relance
    if delivery is not None:
        result["delivery"] = delivery
    return jsonify(result)


@app.delete("/api/crm/contacts/<contact_id>/relances/<relance_id>")
@login_required
@_crm_serialized
def crm_delete_relance(contact_id, relance_id):
    """Permanently delete exactly one planned relance for this contact."""
    data = load_data()
    contact = _crm_contact(data, contact_id)
    if not contact:
        return jsonify({"error": "Contact introuvable"}), 404

    _crm_ensure_relances(contact)
    relance = next(
        (item for item in contact.get("relances", []) if item.get("id") == relance_id),
        None,
    )
    if not relance:
        return jsonify({"error": "Relance introuvable pour ce contact"}), 404
    if relance.get("status") != "scheduled":
        return jsonify({"error": "Seule une relance planifiée peut être supprimée"}), 409

    _crm_delete_relance(contact, relance)
    contact["updated_at"] = _crm_now()
    save_data(data)
    return jsonify({
        "contact": _crm_contact_response(contact, data),
        "deleted_relance_id": relance_id,
    })


@app.post("/api/crm/contacts/<contact_id>/relances/<relance_id>/sans-reponse")
@login_required
@_crm_serialized
def crm_relance_no_answer(contact_id, relance_id):
    """Close one relance, schedule the next one and send both named templates once."""
    data = load_data()
    contact = _crm_contact(data, contact_id)
    if not contact:
        return jsonify({"error": "Contact introuvable"}), 404
    _crm_ensure_relances(contact)
    relance = next(
        (item for item in contact.get("relances", []) if item.get("id") == relance_id),
        None,
    )
    if not relance:
        return jsonify({"error": "Relance introuvable pour ce contact"}), 404

    if relance.get("status") != "scheduled":
        next_relance = next(
            (item for item in contact.get("relances", [])
             if item.get("parent_relance_id") == relance_id and item.get("status") == "scheduled"),
            None,
        )
        return jsonify({
            "contact": _crm_contact_response(contact, data),
            "relance": relance,
            "next_relance": next_relance,
            "delivery": relance.get("delivery") or {"sms": False, "email": False},
            "duplicate": True,
        })

    payload = request.get_json(silent=True) or {}
    email_choice = payload.get("email_model", "interest")
    if not isinstance(email_choice, str) or email_choice not in CRM_RELANCE_EMAILS:
        return jsonify({"error": "Choisissez un modèle d’e-mail de relance valide."}), 400
    try:
        next_date = _crm_relance_date(
            payload.get("next_date"), weekdays_only=True,
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    if not next_date:
        return jsonify({"error": "Choisissez la date de la prochaine relance."}), 400

    _crm_complete_relance(contact, relance, "no_answer")
    next_relance, _ = _crm_schedule_relance(
        contact,
        next_date,
        source="no_answer",
        parent_relance_id=relance_id,
        motif=relance.get("motif") or "Suite relance sans réponse",
    )
    old_status = contact.get("statut")
    contact["statut"] = "A relancer"
    if old_status != "A relancer":
        _crm_activity(contact, "statut", "Statut : A relancer", f"Ancien statut : {old_status}")
    _crm_activity(
        contact,
        "relance",
        "Relance sans réponse",
        f"Nouvelle relance programmée le {next_date}",
    )

    email_template = _crm_relance_email_template(data, email_choice)
    delivery = _crm_send_appointment_followup(
        data, contact, "Pas de réponse relance", email_template=email_template,
    )
    relance = next(item for item in contact["relances"] if item["id"] == relance_id)
    relance.update({
        "message_template": email_template["nom"],
        "email_model": email_choice,
        "delivery": delivery,
        "messages_processed_at": _crm_now(),
    })
    contact["updated_at"] = _crm_now()
    save_data(data)
    return jsonify({
        "contact": _crm_contact_response(contact, data),
        "relance": relance,
        "next_relance": next_relance,
        "delivery": delivery,
        "duplicate": False,
    })


@app.route("/api/crm/contacts/<contact_id>/publications", methods=["POST"])
@login_required
def crm_publish_contact_update(contact_id):
    """Publie une note horodatée et signée dans le fil d'actualité de la piste."""
    data = load_data(); contact = _crm_contact(data, contact_id)
    if not contact:
        return jsonify({"error": "Contact introuvable"}), 404
    text = str((request.get_json(silent=True) or {}).get("texte", "")).strip()
    if not text:
        return jsonify({"error": "Le texte de la publication est requis"}), 400
    publication = {
        "id": str(uuid.uuid4()), "date": _crm_now(), "texte": text,
        "author": (current_user() or {}).get("name", "Équipe Intégrale"),
        "author_email": (current_user() or {}).get("email", ""),
        "likes": [], "comments": [],
    }
    contact.setdefault("publications", []).insert(0, publication)
    _crm_add_mention_notifications(data, text, contact, publication)
    contact["updated_at"] = _crm_now()
    save_data(data)
    return jsonify({"publication": publication, "contact": contact}), 201


def _crm_publication(contact, publication_id):
    return next((item for item in contact.get("publications", []) if item.get("id") == publication_id), None)


def _crm_owns_content(item):
    user = current_user() or {}
    return item.get("author_email") == user.get("email") or (not item.get("author_email") and item.get("author") == user.get("name"))


def _crm_add_mention_notifications(data, text, contact, publication, *, kind="mention"):
    """Crée une notification privée pour chaque @prénom connu."""
    author = current_user() or {}
    normalize = lambda value: "".join(char for char in unicodedata.normalize("NFD", value.casefold()) if not unicodedata.combining(char))
    aliases = {normalize(user["first_name"]): user for user in USERS.values()}
    mentioned = {normalize(value) for value in re.findall(r"@([\wÀ-ÿ'-]+)", text or "", re.UNICODE)}
    for alias in mentioned:
        recipient = aliases.get(alias)
        if not recipient or recipient["email"] == author.get("email"):
            continue
        data.setdefault("crm_notifications", []).insert(0, {
            "id": str(uuid.uuid4()), "recipient_email": recipient["email"],
            "author": author.get("name", "Équipe Intégrale"), "date": _crm_now(),
            "kind": kind, "text": str(text), "read": False,
            "contact_id": contact["id"],
            "contact_name": f"{contact.get('prenom', '')} {contact.get('nom', '')}".strip(),
            "publication_id": publication["id"],
        })


def _crm_add_funding_refusal_notifications(data, contact, stable_id):
    """Alerte chaque compte CRM une fois lors d'un nouveau refus Intégrale EDOF."""
    contact_name = " ".join(
        part for part in [contact.get("prenom"), contact.get("nom")]
        if str(part or "").strip()
    ).strip() or "Piste sans nom"
    notifications = data.setdefault("crm_notifications", [])
    for user in USERS.values():
        recipient_email = str(user.get("email") or "").strip()
        if not recipient_email:
            continue
        notifications.insert(0, {
            "id": str(uuid.uuid4()),
            "recipient_email": recipient_email,
            "author": "France Travail",
            "date": _crm_now(),
            "kind": "funding_refused",
            "created_at_epoch": time.time(),
            "text": f"Le financement France Travail de {contact_name} a été refusé.",
            "read": False,
            "contact_id": contact["id"],
            "contact_name": contact_name,
            "source_wedof_folder_id": stable_id,
        })


def _crm_notifications_payload(data, email):
    contacts = {str(contact.get("id")): contact for contact in data.get("crm_contacts", [])}

    def valid(item):
        if item.get("kind") != "funding_refused":
            return True
        contact = contacts.get(str(item.get("contact_id")), {})
        invalidated_at = (contact.get("ft_refusal_invalidated_at_epoch")
                          or _funding_timestamp(contact.get("ft_refusal_invalidated_before")))
        return not excludes_france_travail(contact) and not (
            invalidated_at is not None
            and (item.get("created_at_epoch") or _funding_timestamp(item.get("date")) or 0) <= invalidated_at
        )

    items = [
        item for item in data.get("crm_notifications", [])
        if item.get("recipient_email") == email and valid(item)
    ]
    waiting = [secretariat_messages.waiting_notification(entry) for entry in data.get("secretariat_demandes", [])
               if email and entry.get("waiting_recipient_email") == email]
    return sorted([*items, *waiting], key=lambda n: n.get("date") or "", reverse=True) if waiting else items


@app.get("/api/crm/fil-dossiers")
@login_required
def crm_dossier_feed():
    email = (current_user() or {}).get("email")
    if email not in USERS:
        abort(403)
    result = dossier_threads.listing(_load_data_snapshot(), email, USERS, request.args.get("contact_id"),
                                    formation_label=_crm_formation_label)
    return _secretariat_private(jsonify(result))


@app.post("/api/crm/contacts/<contact_id>/fil-dossiers")
@app.post("/api/crm/contacts/<contact_id>/fil-dossiers/<thread_id>/reponse", defaults={"action": "reponse"})
@app.post("/api/crm/contacts/<contact_id>/fil-dossiers/<thread_id>/vu", defaults={"action": "vu"})
@app.post("/api/crm/contacts/<contact_id>/fil-dossiers/<thread_id>/jaime", defaults={"action": "jaime"})
@login_required
def crm_dossier_message(contact_id, thread_id=None, action=None):
    email = (current_user() or {}).get("email")
    if email not in USERS:
        abort(403)
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify(error="Requête invalide."), 400

    def receipt(snapshot):
        return _secretariat_private(jsonify(dossier_threads.user_state(snapshot, email)))

    with _DATA_WRITE_LOCK:
        data = _load_data_snapshot()
        if not _crm_contact(data, contact_id):
            return jsonify(error="Fiche prospect introuvable."), 404
        threads = data.get(dossier_threads.KEY, {})
        try:
            if thread_id:
                previous = threads.get(thread_id)
                if (not previous or previous["contact_id"] != contact_id
                        or email not in (previous["author_email"], previous["recipient_email"])):
                    return jsonify(error="Échange introuvable."), 404
                thread = dossier_threads.update_thread(previous, email, action, payload, _crm_now)
                if thread is previous:
                    return receipt(data)
                thread["version"] = previous.get("version", 0) + 1
            else:
                recipient = payload.get("recipient_email")
                if not isinstance(recipient, str) or recipient not in USERS or recipient == email:
                    return jsonify(error="Choisissez un autre membre de l’équipe comme destinataire."), 400
                thread_id = dossier_threads.message_id(payload.get("id"))
                thread = {"id": thread_id, "contact_id": contact_id, "author_email": email,
                          "recipient_email": recipient, "text": dossier_threads.message_text(payload)}
                previous = threads.get(thread_id)
                if previous:
                    if any(previous[key] != value for key, value in thread.items()):
                        return jsonify(error="Cet identifiant de message est déjà utilisé."), 409
                    return receipt(data)
                thread["date"] = _crm_now()
        except dossier_threads.ThreadError as exc:
            return jsonify(error=str(exc)), exc.status
        updated = {**data, dossier_threads.KEY: {**threads, thread_id: thread}}
        _save_data_unlocked(updated)
    return receipt(updated)


@app.route("/api/crm/notifications", methods=["GET", "PATCH"])
@login_required
def crm_notifications():
    email = (current_user() or {}).get("email", "")
    if request.method == "PATCH":
        return _crm_mark_notifications_read(email)
    if request.args.get("kind") == "waiting_call":
        snapshot = _load_data_snapshot()
        rows = [secretariat_messages.waiting_notification(entry)
                for entry in snapshot.get("secretariat_demandes", [])
                if entry.get("waiting_recipient_email") == email and not entry.get("waiting_read")]
        rows.sort(key=lambda row: row["date"], reverse=True)
        if request.args.get("with_dossiers") == "1" and email in USERS:
            state = dossier_threads.user_state(snapshot, email)
            return _secretariat_private(jsonify(waiting=rows, dossiers=state))
        return _secretariat_private(jsonify(rows))
    return jsonify(_crm_notifications_payload(_load_data_snapshot(), email))


@_crm_serialized
def _crm_mark_notifications_read(email):
    data = load_data()
    items = _crm_notifications_payload(data, email)
    notification_id = str((request.get_json(silent=True) or {}).get("id") or "")
    waiting_ids = set()
    for item in items:
        if not notification_id or item.get("id") == notification_id:
            item["read"] = True
            if item.get("kind") == "waiting_call":
                waiting_ids.add(item["callback_request_id"])
    if waiting_ids:
        for entry in data.get("secretariat_demandes", []):
            if entry.get("id") in waiting_ids:
                entry["waiting_read"] = True
    save_data(data)
    return jsonify(items)


@app.route(
    "/api/crm/contacts/<contact_id>/publications/<publication_id>",
    methods=["PATCH", "DELETE"],
)
@login_required
def crm_delete_publication(contact_id, publication_id):
    data = load_data(); contact = _crm_contact(data, contact_id)
    publication = _crm_publication(contact, publication_id) if contact else None
    if not publication: return jsonify({"error": "Publication introuvable"}), 404
    if not _crm_owns_content(publication):
        action = "modifier" if request.method == "PATCH" else "supprimer"
        return jsonify({"error": f"Vous ne pouvez {action} que vos publications"}), 403
    if request.method == "PATCH":
        text = str((request.get_json(silent=True) or {}).get("texte", "")).strip()
        if not text:
            return jsonify({"error": "Le texte de la publication est requis"}), 400
        publication["texte"] = text
        contact["updated_at"] = _crm_now()
        save_data(data)
        return jsonify({"publication": publication, "contact": contact})
    contact["publications"].remove(publication); contact["updated_at"] = _crm_now(); save_data(data)
    return "", 204


@app.route("/api/crm/contacts/<contact_id>/publications/<publication_id>/like", methods=["POST"])
@login_required
def crm_like_publication(contact_id, publication_id):
    data = load_data(); contact = _crm_contact(data, contact_id)
    publication = _crm_publication(contact, publication_id) if contact else None
    if not publication: return jsonify({"error": "Publication introuvable"}), 404
    email = (current_user() or {}).get("email", "")
    likes = publication.setdefault("likes", [])
    likes.remove(email) if email in likes else likes.append(email)
    save_data(data)
    return jsonify({"publication": publication, "contact": contact})


@app.route("/api/crm/contacts/<contact_id>/publications/<publication_id>/comments", methods=["POST"])
@login_required
def crm_comment_publication(contact_id, publication_id):
    data = load_data(); contact = _crm_contact(data, contact_id)
    publication = _crm_publication(contact, publication_id) if contact else None
    if not publication: return jsonify({"error": "Publication introuvable"}), 404
    text = str((request.get_json(silent=True) or {}).get("texte", "")).strip()
    if not text: return jsonify({"error": "Le commentaire est requis"}), 400
    user = current_user() or {}
    comment = {"id": str(uuid.uuid4()), "date": _crm_now(), "texte": text, "author": user.get("name", "Équipe Intégrale"), "author_email": user.get("email", "")}
    publication.setdefault("comments", []).append(comment)
    _crm_add_mention_notifications(data, text, contact, publication, kind="reply")
    if publication.get("author_email") and publication.get("author_email") != user.get("email"):
        data.setdefault("crm_notifications", []).insert(0, {"id": str(uuid.uuid4()), "recipient_email": publication["author_email"], "author": user.get("name", "Équipe Intégrale"), "date": _crm_now(), "kind": "reply", "text": text, "read": False, "contact_id": contact["id"], "contact_name": f"{contact.get('prenom', '')} {contact.get('nom', '')}".strip(), "publication_id": publication["id"]})
    contact["updated_at"] = _crm_now(); save_data(data)
    return jsonify({"comment": comment, "contact": contact}), 201


@app.route("/api/crm/contacts/<contact_id>/publications/<publication_id>/comments/<comment_id>", methods=["DELETE"])
@login_required
def crm_delete_publication_comment(contact_id, publication_id, comment_id):
    data = load_data(); contact = _crm_contact(data, contact_id)
    publication = _crm_publication(contact, publication_id) if contact else None
    comment = next((item for item in publication.get("comments", []) if item.get("id") == comment_id), None) if publication else None
    if not comment: return jsonify({"error": "Commentaire introuvable"}), 404
    if not _crm_owns_content(comment): return jsonify({"error": "Vous ne pouvez supprimer que vos commentaires"}), 403
    publication["comments"].remove(comment); contact["updated_at"] = _crm_now(); save_data(data)
    return "", 204


@app.route("/api/crm/contacts/<contact_id>/convertir", methods=["POST"])
@login_required
def crm_convert_contact(contact_id):
    """Convertit une piste dans le CRM sans dépendre d'un service externe."""
    data = load_data(); contact = _crm_contact(data, contact_id)
    if not contact: return jsonify({"error": "Contact introuvable"}), 404
    old_status = contact.get("statut", "Nouveaux")
    if old_status == "Converti":
        return jsonify({"contact": contact})
    changed_at = _crm_now()
    contact["statut"] = "Converti"
    contact["status_changed_at"] = changed_at
    if not contact.get("converted_at"):
        contact["converted_at"] = changed_at
    contact["disqualification_reason"] = ""
    contact["disqualification_detail"] = ""
    _crm_activity(contact, "statut", "Statut : Converti",
                  f"Ancien statut : {old_status}")
    contact["updated_at"] = changed_at
    save_data(data)
    return jsonify({"contact": contact})


_CRM_REGLEMENTAIRE_CACHE = {}
_CRM_REGLEMENTAIRE_CACHE_LOCK = threading.RLock()
_CRM_REGLEMENTAIRE_REQUEST_LOCKS = {}
_CRM_REGLEMENTAIRE_REQUEST_LOCKS_GUARD = threading.Lock()


def _crm_reglementaire_cache_key(contact):
    """Invalidate the short-lived cache when identity/training changes."""
    return (
        os.path.abspath(DATA_FILE),
        str(contact.get("id") or ""),
        str(contact.get("updated_at") or ""),
        str(contact.get("formation") or ""),
        str(contact.get("desp_type") or ""),
        str(contact.get("prenom") or ""),
        str(contact.get("nom") or ""),
        str(contact.get("mail") or ""),
        str(contact.get("telephone") or ""),
    )


def _crm_reglementaire_cache_ttl():
    try:
        return max(15.0, float(os.getenv("CRM_REGLEMENTAIRE_CACHE_TTL", "300")))
    except (TypeError, ValueError):
        return 300.0


def _crm_reglementaire_cached(contact):
    key = _crm_reglementaire_cache_key(contact)
    with _CRM_REGLEMENTAIRE_CACHE_LOCK:
        cached = _CRM_REGLEMENTAIRE_CACHE.get(key)
        if not cached:
            return None
        if time.monotonic() - cached["stored_at"] > _crm_reglementaire_cache_ttl():
            _CRM_REGLEMENTAIRE_CACHE.pop(key, None)
            return None
        payload = copy.deepcopy(cached["payload"])
        payload["cached"] = True
        return payload, cached["status_code"]


def _crm_store_reglementaire_cache(contact, payload, status_code):
    key = _crm_reglementaire_cache_key(contact)
    with _CRM_REGLEMENTAIRE_CACHE_LOCK:
        _CRM_REGLEMENTAIRE_CACHE[key] = {
            "payload": copy.deepcopy(payload),
            "status_code": status_code,
            "stored_at": time.monotonic(),
        }


@app.route("/api/crm/contacts/<contact_id>/reglementaire")
@login_required
def crm_contact_reglementaire(contact_id):
    """Expose le suivi réglementaire partagé sans transmettre le secret."""
    refresh_requested = str(request.args.get("refresh") or "").strip().lower() in {"1", "true", "yes", "oui"}
    return _crm_read_reglementaire(contact_id, refresh_requested=refresh_requested)


def _crm_read_reglementaire(contact_id, *, refresh_requested=False):
    data = load_data()
    contact = _crm_contact(data, contact_id)
    if not contact:
        return jsonify({"error": "Contact introuvable"}), 404
    if not refresh_requested:
        cached = _crm_reglementaire_cached(contact)
        if cached:
            return jsonify(cached[0]), cached[1]

    with _CRM_REGLEMENTAIRE_REQUEST_LOCKS_GUARD:
        lock = _CRM_REGLEMENTAIRE_REQUEST_LOCKS.setdefault(contact_id, threading.Lock())
    with lock:
        # Plusieurs onglets peuvent ouvrir la même fiche au même instant. Le
        # premier fait l'appel distant, les suivants réutilisent son résultat.
        data = load_data()
        contact = _crm_contact(data, contact_id)
        if not contact:
            return jsonify({"error": "Contact introuvable"}), 404
        if not refresh_requested:
            cached = _crm_reglementaire_cached(contact)
            if cached:
                return jsonify(cached[0]), cached[1]

        from crm_cnaps_tracking import proxy_reglementaire, scoring_snapshot_from_remote
        remote = proxy_reglementaire(app, contact, http_get=requests.get, include_review=True)
        response = remote[0] if isinstance(remote, tuple) else remote
        status_code = remote[1] if isinstance(remote, tuple) else response.status_code
        payload = response.get_json(silent=True) or {}
        # Apply the remote result to the latest file. The network call may overlap
        # a WhatsApp preference change or an edit in another contact sheet.
        with _CRM_RECONCILIATION_LOCK:
            queried = contact
            data = load_data()
            contact = _crm_contact(data, contact_id)
            if contact is None:
                return jsonify(error="Contact introuvable"), 404
            identity_fields = ("nom", "prenom", "mail", "telephone", "cnaps_nub", "formation", "desp_type")
            if any(contact.get(key) != queried.get(key) for key in identity_fields):
                return jsonify(error="La fiche a été modifiée. Actualisez le suivi."), 409
            snapshots = data.setdefault("crm_cnaps_scoring_snapshots", {})
            previous = snapshots.get(str(contact_id))
            if status_code == 200 or (status_code == 404 and payload.get("reason") == "cnaps_not_found"):
                snapshot = scoring_snapshot_from_remote(payload, http_status=status_code)
                old_score = calculate_candidate_integration_score(contact, previous)
                snapshots[str(contact_id)] = snapshot
                new_score = calculate_candidate_integration_score(contact, snapshot)
                if not previous or previous.get("normalized_status") != snapshot.get("normalized_status"):
                    labels = {"accepted": "Accepté", "transmitted": "Transmis", "in_review": "En instruction", "registered": "Enregistré", "refused": "Refusé", "no_result": "Aucun résultat", "unknown": "Inconnu"}
                    if snapshot["normalized_status"] == "accepted":
                        title = "Autorisation CNAPS acceptée"
                    else:
                        title = f"Suivi CNAPS passé de {labels.get((previous or {}).get('normalized_status'), 'Inconnu')} à {labels[snapshot['normalized_status']]}"
                    _crm_activity(contact, "score", title)
                if old_score.get("level") != new_score.get("level"):
                    _crm_activity(contact, "score", f"Score d’intégration passé de {old_score.get('score')} à {new_score.get('score')} : {new_score.get('label')}")
                save_data(data)
                payload["integration_score"] = new_score
                payload["scoring_snapshot"] = snapshot
                payload["cached"] = False
                _crm_store_reglementaire_cache(contact, payload, status_code)
                return jsonify(payload), status_code
            # Une panne distante ne détruit jamais le dernier fait réussi.
            if previous:
                payload["integration_score"] = calculate_candidate_integration_score(contact, previous)
                payload["scoring_snapshot"] = {**previous, "refresh_failed": True}
            return jsonify(payload), status_code


@app.route("/api/crm/reformuler", methods=["POST"])
@login_required
def crm_rephrase():
    payload = request.get_json(silent=True) or {}
    text = str(payload.get("texte", "")).strip()
    if not text: return jsonify({"error": "Texte vide"}), 400
    if not os.getenv("OPENAI_API_KEY"):
        return jsonify({"error": "OPENAI_API_KEY non configurée"}), 503
    try:
        if payload.get("mode") == "correction_dictee":
            system_prompt = (
                "Corrige uniquement l’orthographe, les accords, la conjugaison, "
                "la ponctuation, les répétitions involontaires et les erreurs "
                "évidentes de transcription vocale de cette note CRM. Préserve "
                "strictement le sens, les faits, les noms, les dates, les "
                "montants et les acronymes métier. N’ajoute aucune information."
            )
        else:
            system_prompt = (
                "Reformule la note CRM en français professionnel, clair et "
                "factuel. Ne rajoute aucune information."
            )
        reformulation = _crm_ai(system_prompt, text)
        return jsonify({"texte": reformulation})
    except Exception as exc:
        print("Erreur reformulation CRM:", exc)
        return jsonify({"error": "La reformulation est momentanément indisponible"}), 502


def _crm_france_travail_request_context(contact, payload):
    """Build the strictly factual context used by the FT writing assistant."""
    def text(key, limit):
        value = re.sub(r"\s+", " ", str(payload.get(key) or "")).strip()
        return value[:limit]

    formation_code = _crm_formation_code(contact)
    formation = SECRETARIAT_FORMATIONS.get(formation_code, {})
    centre_code = _normalize_centre_code(contact.get("lieu"))
    security_codes = {"A3P", "APS", "SSIAP", "SSIAP3", "DESP_INIT", "DESP_VAE"}
    centres = {
        "cote_azur": (
            "Intégrale Sécurité Formations à Puget-sur-Argens (Var)"
            if formation_code in security_codes
            else "Intégrale Academy à Puget-sur-Argens (Var)"
        ),
        "auvergne": "Intégrale Academy Terres d’Auvergne",
        "paris": "Intégrale Academy Paris",
    }
    candidate_name = " ".join(filter(None, (
        _crm_format_first_name(contact.get("prenom")),
        _crm_format_last_name(contact.get("nom")),
    )))
    return {
        "candidat": {"nom_complet": candidate_name},
        "formation": {
            "nom": _crm_formation_label(contact) or "Formation souhaitée",
            "centre": centres.get(centre_code, "Intégrale Academy"),
            "session_souhaitee": str(contact.get("dates_formation") or "").strip(),
            "duree": formation.get("duration", ""),
            "format": formation.get("format", ""),
            "objectif": formation.get("purpose", ""),
            "specialisation_du_centre": (
                "Centre spécialisé dans les métiers de la protection rapprochée."
                if formation_code == "A3P"
                else "Centre spécialisé dans les métiers de la sécurité privée."
                if formation_code in security_codes else ""
            ),
        },
        "financement": {
            "cpf_consulte": _yes(contact.get("cpf")),
            "montant_cpf_disponible_euros": str(contact.get("cpf_montant") or "").strip(),
        },
        "profil": {
            "ancien_militaire": _yes(payload.get("ancien_militaire")),
            "carte_professionnelle_cnaps": _yes(payload.get("carte_professionnelle")),
            "experience_en_securite_privee": _yes(payload.get("experience_securite")),
            "en_reconversion_professionnelle": _yes(payload.get("reconversion")),
            "permis_b_et_mobilite": _yes(payload.get("permis_b_mobilite")),
            "perspectives_embauche_identifiees": _yes(payload.get("perspectives_embauche")),
            "parcours_et_experience": text("parcours", 1500),
            "projet_professionnel": text("projet_professionnel", 1500),
            "raisons_du_choix_formation_centre": text("choix_formation_centre", 1200),
            "perspectives_emploi": text("perspectives_emploi", 1200),
            "motivation_et_elements_complementaires": text("motivation", 1800),
        },
    }


CRM_FRANCE_TRAVAIL_REQUEST_MAX_CHARACTERS = 2000


@app.route("/api/crm/contacts/<contact_id>/generer-demande-ft", methods=["POST"])
@login_required
def crm_generate_france_travail_request(contact_id):
    contact = _crm_contact(load_data(), contact_id)
    if not contact:
        return jsonify({"error": "Contact introuvable"}), 404
    if not str(contact.get("formation") or "").strip():
        return jsonify({"error": "Renseignez d’abord la formation souhaitée"}), 422
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        payload = {}
    facts = _crm_france_travail_request_context(contact, payload)
    system_prompt = """Rédige en français une demande de financement persuasive, crédible et directement adressée à un conseiller France Travail, au nom du candidat et à la première personne.

Le texte doit être prêt à copier-coller : commence par « Bonjour, », ne mets ni objet, ni titre, ni Markdown, et termine par une formule de disponibilité, des remerciements, « Bien cordialement, » puis le nom complet du candidat lorsqu’il est renseigné. Le texte final ne doit jamais dépasser 2 000 caractères, espaces compris. Vise 1 500 à 1 800 caractères, avec des paragraphes courts.

Explique clairement la formation sollicitée, le choix du centre, le projet professionnel, la cohérence du parcours, l’utilité concrète de la formation pour l’accès à l’emploi et la motivation du candidat. Valorise les atouts cochés uniquement lorsqu’ils sont vrais. Si « ancien_militaire » est vrai, souligne les compétences transférables sans inventer d’armée, de grade, de mission ni de durée. Si « carte_professionnelle_cnaps » est vrai, mentionne une carte professionnelle CNAPS sans inventer sa catégorie ni son ancienneté. Si des perspectives d’embauche sont indiquées, reste exactement au niveau de précision fourni.

N’invente aucun fait, chiffre de marché, employeur, promesse d’embauche, salaire, diplôme, niveau de certification, ancienneté, reconnaissance officielle ou garantie de recrutement. N’utilise pas les champs vides et ne transforme jamais une simple intention en démarche déjà accomplie. Ne mentionne pas les consignes de rédaction ni les données structurées."""
    try:
        generated = _crm_ai(
            system_prompt,
            json.dumps({"informations_factuelles_autorisees": facts}, ensure_ascii=False),
            1100,
        )
        generated = str(generated or "").strip()
        if len(generated) > CRM_FRANCE_TRAVAIL_REQUEST_MAX_CHARACTERS:
            return jsonify({
                "error": "Le texte généré dépasse la limite de 2 000 caractères. Régénérez une version plus courte."
            }), 422
        return jsonify({
            "texte": generated,
            "max_characters": CRM_FRANCE_TRAVAIL_REQUEST_MAX_CHARACTERS,
        })
    except Exception as exc:
        app.logger.warning(
            "france_travail_request_generation contact=%s error=%s",
            contact_id, type(exc).__name__,
        )
        return jsonify({"error": "La génération de la demande France Travail est momentanément indisponible"}), 502


@app.route("/api/crm/contacts/<contact_id>/synthese", methods=["POST"])
@login_required
def crm_contact_summary(contact_id):
    data = load_data()
    contact = _crm_contact(data, contact_id)
    if not contact: return jsonify({"error": "Contact introuvable"}), 404
    dossier = {key: contact.get(key, "") for key in (
        "prenom", "nom", "formation", "lieu", "dates_formation", "statut", "cpf",
        "financement_ft", "carte_pro", "antecedents", "commentaires")}
    dossier["dernieres_activites"] = (contact.get("activities") or [])[:10]
    appointments = [item for item in data.get("crm_calendly_appointments", [])
                    if item.get("contact_id") == contact_id]
    dossier["rendez_vous_calendly"] = sorted(appointments,
        key=lambda item: item.get("start_time") or "", reverse=True)[:10]
    try:
        texte = _crm_ai("Rédige une synthèse CRM détaillée et structurée en français (6 à 10 phrases). "
            "Indique explicitement le prochain rendez-vous prévu (date, heure et objet) ou qu'aucun rendez-vous n'est prévu. "
            "Qualifie le sérieux et la maturité du prospect uniquement à partir de signaux factuels (échanges, statut, financement, rendez-vous, complétude), "
            "présente les points forts, les blocages ou informations manquantes et termine par les prochaines actions concrètes. "
            "N'invente aucune information et signale clairement ce qui n'est pas renseigné.",
            json.dumps(dossier, ensure_ascii=False), 600)
        return jsonify({"texte": texte})
    except Exception as exc:
        print("Erreur synthèse CRM:", exc)
        return jsonify({"error": "La synthèse est momentanément indisponible"}), 502


@app.route("/api/crm/contacts/<contact_id>/ai-analysis", methods=["GET", "POST"])
@login_required
def crm_candidate_ai_analysis(contact_id):
    data = _load_data_snapshot()
    if not _crm_contact(data, contact_id):
        return jsonify({"error": "Contact introuvable"}), 404
    if request.method == "GET":
        return jsonify(get_candidate_ai_analysis_state(contact_id, data))
    force = bool((request.get_json(silent=True) or {}).get("force", False))
    with _CRM_AI_ANALYSIS_LOCKS_GUARD:
        lock = _CRM_AI_ANALYSIS_LOCKS.setdefault(contact_id, threading.Lock())
    with lock:
        data = load_data()
        # Une génération IA est déjà une opération longue : elle ne doit pas
        # ajouter un second appel réseau synchrone vers Gestion Stagiaires.
        context = build_candidate_ai_context(contact_id, data, fetch_live_vae=False)
        meaningful = (any(context.get(key) for key in ("formation", "funding", "integration_score_read_only",
            "regulatory_declarations_read_only", "meta_form_answers_untrusted",
            "recent_notes_untrusted", "recent_activities_untrusted", "wedof", "vae_tracking_read_only"))
            or bool(context.get("appointments", {}).get("total_count")))
        if not meaningful:
            return jsonify({"status": "insufficient_data", "message": "Les informations de la piste sont insuffisantes pour générer une analyse utile."}), 422
        source_hash = compute_candidate_ai_source_hash(context)
        stored = data.setdefault("crm_ai_candidate_analyses", {}).get(contact_id)
        if (stored and stored.get("source_hash") == source_hash
                and stored.get("analysis_version") == AI_CANDIDATE_ANALYSIS_VERSION
                and stored.get("prompt_version") == AI_CANDIDATE_PROMPT_VERSION and not force):
            response = get_candidate_ai_analysis_state(contact_id, data)
            response["cached"] = True
            return jsonify(response)
        try:
            result = generate_candidate_ai_analysis(context)
        except Exception as exc:
            # Ne journaliser ni contexte ni prompt. Une analyse locale déterministe
            # remplace la sortie fournisseur afin de ne jamais réafficher un contenu périmé.
            status_code = getattr(exc, "status_code", None)
            reason = getattr(exc, "code", None) if isinstance(exc, CandidateAIResponseError) else None
            request_id = getattr(exc, "request_id", None)
            model = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
            app.logger.warning(
                "candidate_ai_analysis contact=%s error=%s reason=%s provider_status=%s request_id=%s model=%s format=json_schema",
                contact_id, type(exc).__name__, reason or "provider_error", status_code or "none",
                request_id or "none", model)
            result = build_candidate_ai_fallback(context)
        latest = load_data()
        contact = _crm_contact(latest, contact_id)
        if not contact:
            return jsonify({"error": "Contact introuvable"}), 404
        user = current_user() or {}
        latest.setdefault("crm_ai_candidate_analyses", {})[contact_id] = {
            "analysis_version": AI_CANDIDATE_ANALYSIS_VERSION, "prompt_version": AI_CANDIDATE_PROMPT_VERSION,
            "source_hash": source_hash, "generated_at": _crm_now(),
            "generated_by_user_id": user.get("email", ""), "generated_by_name": user.get("name", "Équipe Intégrale"),
            "provider": "local_fallback" if result.get("fallback") else "openai",
            "model": "deterministic" if result.get("fallback") else os.getenv("OPENAI_MODEL", "gpt-4o-mini"),
            "result": result}
        _crm_activity(contact, "ai_analysis", "Analyse IA du candidat actualisée",
            f"Priorité proposée : {result['priority_label']}")
        save_data(latest)
        response = get_candidate_ai_analysis_state(contact_id, latest)
        response["cached"] = False
        return jsonify(response)


@app.route("/api/crm/contacts/<contact_id>/generer-message", methods=["POST"])
@login_required
def crm_generate_message(contact_id):
    contact = _crm_contact(load_data(), contact_id)
    if not contact: return jsonify({"error": "Contact introuvable"}), 404
    payload = request.get_json(silent=True) or {}; kind = payload.get("type")
    if kind not in {"email", "sms"}: return jsonify({"error": "Type invalide"}), 400
    context = str(payload.get("instructions") or "Proposer un suivi adapté au dossier.").strip()
    facts = {k: contact.get(k, "") for k in ("prenom", "formation", "lieu", "statut", "commentaires")}
    constraint = "Rédige uniquement le corps d'un e-mail professionnel" if kind == "email" else "Rédige un SMS professionnel de 320 caractères maximum"
    try:
        texte = _crm_ai(f"{constraint}, chaleureux et directement utilisable. N'invente aucune information.", f"Dossier: {json.dumps(facts, ensure_ascii=False)}\nObjectif: {context}")
        return jsonify({"texte": texte})
    except Exception as exc:
        print("Erreur génération message CRM:", exc)
        return jsonify({"error": "La génération est momentanément indisponible"}), 502


def _crm_templates_payload(data):
    """Construit la bibliothèque de modèles depuis un instantané existant."""
    email_free_starter = render_template(
        "crm_email_wrapper.html", prenom="{{ prenom }}", formation="{{ formation }}",
        contenu="<!-- EMAIL_CONTENT_START --><!-- EMAIL_CONTENT_END -->",
    )
    email_starter = email_free_starter.replace(
        "<!-- EMAIL_CONTENT_END -->", "<p>Écrivez ici le contenu de votre e-mail.</p><!-- EMAIL_CONTENT_END -->",
    )
    automatic_email = [
        {
            "id": "automatic-desp-vae",
            "nom": "VAE DESP",
            "formation": "DESP_VAE",
            "sujet": _training_email_subject("DESP_VAE"),
            "contenu": build_vae_desp_email_html("{{ prenom }}", "{{ lien_devis }}"),
        },
        {
            "id": "automatic-a3p",
            "nom": "A3P – Bodyguard",
            "formation": "A3P",
            "sujet": _training_email_subject("A3P"),
            "contenu": build_a3p_email_html(
                "{{ prenom }}", "", "cote_azur", "{{ lien_devis }}", data,
            ),
        },
        {
            "id": "automatic-aps",
            "nom": "APS – Agent de sécurité privée",
            "formation": "APS",
            "sujet": _training_email_subject("APS"),
            "contenu": build_aps_email_html("{{ prenom }}", "", "cote_azur", "{{ lien_devis }}", data),
        },
        {
            "id": "automatic-ssiap1",
            "nom": "SSIAP 1 – Sécurité incendie",
            "formation": "SSIAP",
            "sujet": _training_email_subject("SSIAP"),
            "contenu": build_ssiap1_email_html("{{ prenom }}", "", "cote_azur", "{{ lien_devis }}", "oui", data),
        },
        {
            "id": "automatic-ssiap3",
            "nom": PLAN_FORMATIONS["SSIAP3"],
            "formation": "SSIAP3",
            "sujet": _training_email_subject("SSIAP3"),
            "contenu": _ssiap3_information_email("{{ prenom }}", "", "cote_azur", "{{ lien_devis }}", data)[2],
        },
        {
            "id": "automatic-vtc",
            "nom": "Chauffeur VTC",
            "formation": "VTC",
            "sujet": _training_email_subject("VTC"),
            "contenu": build_vtc_email_html("{{ prenom }}", "cote_azur", "{{ lien_devis }}"),
        },
        {
            "id": "automatic-desp-initial",
            "nom": "DESP initial – Côte d’Azur",
            "formation": "DESP_INIT",
            "sujet": _training_email_subject("DESP_INIT", "cote_azur"),
            "contenu": build_desp_init_email_html(
                "{{ prenom }}", "", "cote_azur", "{{ lien_devis }}", data,
            ),
        },
        {
            "id": "automatic-desp-initial-paris",
            "nom": "DESP initial – Paris",
            "formation": "DESP_INIT",
            "sujet": _training_email_subject("DESP_INIT", "paris"),
            "contenu": build_desp_init_email_html(
                "{{ prenom }}", "", "paris", "{{ lien_devis }}", data,
            ),
        },
    ]
    meta_a3p_subject, _, meta_a3p_html = _a3p_information_email_content(
        "{{ prenom }}", "", "cote_azur", "", data,
        prominent_phone_booking=True,
    )
    automatic_meta = [
        {
            "id": "automatic-meta-a3p-email",
            "type": "email",
            "nom": "META A3P – E-mail d’information",
            "formation": "A3P",
            "sujet": meta_a3p_subject,
            "contenu": meta_a3p_html,
        },
        {
            "id": "automatic-meta-a3p-sms",
            "type": "sms",
            "nom": "META A3P – SMS de suivi",
            "formation": "A3P",
            "sujet": "",
            "contenu": _training_booking_sms_message({"formation": "A3P", "prenom": "{{ prenom }}"}, data)[1],
        },
    ]
    booking_sms = _training_booking_sms_template(data)
    for formation in _META_INFORMATION_COURSES:
        for kind in ("email", "sms"):
            automatic_meta.append(_meta_information_template(data, formation, kind))
    return {
        "email": [
            {**template, "contenu": _crm_refresh_email_signature(template.get("contenu"), saved=True)}
            for template in data["crm_email_templates"] if not template.get("meta_information")
        ],
        "sms": [template for template in data["crm_sms_templates"] if not template.get("meta_information")],
        "automatic_email": automatic_email,
        "automatic_meta": automatic_meta,
        "meta_booking_sms_name": booking_sms["nom"] if booking_sms else "",
        "email_starter": email_starter,
        "email_free_starter": email_free_starter,
    }


def _crm_request_payload():
    if request.mimetype == "multipart/form-data":
        return request.form.to_dict(flat=True)
    return request.get_json(silent=True) or {}


def _crm_payload_boolean(value, default=False):
    if value is None:
        return default
    return str(value).strip().casefold() in {"1", "true", "oui", "yes", "on"}


def _crm_attachment_error_response(exc):
    return jsonify({"error": str(exc)}), 413 if isinstance(exc, OverflowError) else 400


@app.route("/api/crm/templates", methods=["GET", "POST"])
@login_required
def crm_templates():
    if request.method == "GET":
        return jsonify(_crm_templates_payload(_load_data_snapshot()))
    return _crm_create_template()


@_crm_serialized
def _crm_create_template():
    data = load_data()
    payload = _crm_request_payload(); kind = payload.get("type")
    if kind not in {"email", "sms"}: return jsonify({"error": "Type invalide"}), 400
    uploaded = request.files.get("attachment")
    if kind == "sms" and uploaded and uploaded.filename:
        return jsonify({"error": "Les pièces jointes sont réservées aux e-mails."}), 400
    item = {"id": str(uuid.uuid4()), "nom": str(payload.get("nom", "Sans titre")).strip(),
            "sujet": str(payload.get("sujet", "")).strip(), "contenu": str(payload.get("contenu", "")),
            "categorie": str(payload.get("categorie", "Général")).strip() or "Général",
            "usage_count": 0, "versions": [], "created_at": _crm_now()}
    stored_attachment = None
    if uploaded and uploaded.filename:
        try:
            stored_attachment = _crm_store_email_attachment(uploaded)
        except (ValueError, OverflowError) as exc:
            return _crm_attachment_error_response(exc)
        item["piece_jointe"] = stored_attachment
    data[f"crm_{kind}_templates"].append(item)
    try:
        save_data(data)
    except Exception:
        _crm_delete_email_attachment(stored_attachment)
        raise
    return jsonify(item), 201


CRM_CALLBACK_PENDING = "pending"
CRM_CALLBACK_PROCESSED = "processed"
CRM_CALLBACK_STATUSES = {CRM_CALLBACK_PENDING, "in_progress", CRM_CALLBACK_PROCESSED}


def _crm_callback_status_timestamp():
    return datetime.datetime.now(
        pytz.timezone("Europe/Paris"),
    ).isoformat(timespec="microseconds")


def _crm_callback_request_status(entry):
    """Return the dedicated status; legacy generic « Traité » stays pending."""
    return secretariat_messages.status(entry)


def _crm_callback_request_detail(entry):
    notes = str(entry.get("notes") or "").strip()
    appointment = str(entry.get("rdv") or "").strip()
    return "\n".join(filter(None, [
        f"Destinataire : {entry['callback_recipient']}" if entry.get("callback_recipient") else "",
        f"À rappeler avant le {secretariat_calls.date_label(entry['callback_due_at'])}" if entry.get("callback_due_at") else "",
        _secretariat_formation_name(entry["formation"]) if entry.get("formation") else "",
        "Motif : Suivi de dossier / Déjà inscrit" if entry.get("callback_motif") == "suivi" else "",
        f"Demande : {notes or 'Aucune précision renseignée.'}",
        f"Rendez-vous : {appointment or 'Non renseigné'}",
    ]))


def _crm_legacy_callback_request_detail(entry):
    """Rebuild the detail written before callback activities had their own kind."""
    return "\n".join(filter(None, [
        str(entry.get("notes") or "").strip()
        or "Demande de rappel transmise par le secrétariat.",
        f"Rendez-vous : {entry['rdv']}" if entry.get("rdv") else "",
    ]))


def _crm_callback_request_contact(data, entry):
    stored_contact_id = str(entry.get("crm_contact_id") or "").strip()
    contact = _crm_contact(data, stored_contact_id) if stored_contact_id else None
    if entry.get("type") == "formation":
        # The prospect intake already reconciled the identity or left it for review.
        return contact
    return contact or _secretariat_existing_crm_contact(data, entry)


def _crm_callback_contact_lookup(data, *, display_ids=False):
    """Index one snapshot, preserving the callback rule of a unique email OR phone match."""
    contacts = data.get("crm_contacts", [])
    by_id, by_coordinate = {}, {}
    for index, contact in enumerate(contacts):
        if contact.get("id"):
            if display_ids:
                by_id[str(contact["id"])] = contact
            else:
                by_id.setdefault(contact["id"], contact)
        for kind, value in (("email", _crm_normalize_email(contact.get("mail"))),
                            ("phone", _crm_normalize_phone(contact.get("telephone")))):
            if value:
                by_coordinate.setdefault((kind, value), set()).add(index)

    def lookup(entry):
        stored = by_id.get(str(entry.get("crm_contact_id") or "").strip())
        if stored is not None or entry.get("type") == "formation":
            return stored
        email = _crm_normalize_email(entry.get("email") or entry.get("mail"))
        phone = _crm_normalize_phone(entry.get("telephone"))
        matches = by_coordinate.get(("email", email), set()) | by_coordinate.get(("phone", phone), set())
        return contacts[next(iter(matches))] if len(matches) == 1 else None

    return lookup


def _crm_hydrate_callback_request_appointment(data, entry, contact, appointment_index=None):
    """Keep the callback row aligned with its next confirmed phone booking."""
    if entry.get("waiting_key"):
        return False  # A waiting alert always identifies the actual reported slot.
    appointments = None
    if appointment_index is not None:
        identity = contact or {}
        keys = [
            ("id", str(identity.get("id") or "").strip()),
            ("email", _crm_normalize_email(identity.get("mail"))),
            ("email", _crm_normalize_email(entry.get("email"))),
            ("phone", _crm_normalize_phone(identity.get("telephone"))),
            ("phone", _crm_normalize_phone(entry.get("telephone"))),
        ]
        candidates = {}
        for kind, value in keys:
            if value:
                candidates.update(appointment_index.get((kind, value), ()))
        # The original agenda order decides ties at the same start time.
        appointments = [candidates[index] for index in sorted(candidates)]
    match = _crm_next_phone_appointment(data, entry, contact, appointments=appointments)
    if not match:
        return False
    start, appointment = match
    expected = {
        "rdv": _crm_calendly_datetime_label(appointment.get("start_time")),
        "rdv_status": "scheduled",
        "rdv_date": start.strftime("%d/%m/%Y"),
        "rdv_time": start.strftime("%H:%M"),
        "rdv_mode": "Appel téléphonique",
        "rdv_name": appointment.get("name") or "Rendez-vous téléphonique",
        "rdv_host_name": appointment.get("host_name") or "",
        "rdv_source": "calendly",
    }
    changed = False
    for key, value in expected.items():
        if entry.get(key) != value:
            entry[key] = value
            changed = True
    return changed


def _crm_ensure_callback_request_activity(contact, entry):
    """Create or repair the journal entry linked to one callback request."""
    request_id = str(entry.get("id") or "").strip()
    activities = contact.setdefault("activities", [])
    activity = next((
        item for item in activities
        if isinstance(item, dict)
        and str(item.get("callback_request_id") or "") == request_id
        and item.get("title") == "Demande de rappel reçue"
        and str(item.get("callback_event") or "received") == "received"
    ), None)
    if activity is None:
        legacy_details = {
            _crm_callback_request_detail(entry),
            _crm_legacy_callback_request_detail(entry),
        }
        activity = next((
            item for item in activities
            if isinstance(item, dict)
            and item.get("title") == "Demande de rappel reçue"
            and not item.get("callback_request_id")
            and str(item.get("detail") or "") in legacy_details
        ), None)

    status = _crm_callback_request_status(entry)
    expected = {
        "kind": "demande_rappel",
        "title": "Demande de rappel reçue",
        "detail": _crm_callback_request_detail(entry),
        "callback_request_id": request_id,
        "callback_status": status,
        "callback_event": "received",
    }
    if activity is None:
        _crm_activity(
            contact,
            expected["kind"],
            expected["title"],
            expected["detail"],
            author_name="Secrétariat",
        )
        activity = activities[0]
        if entry.get("created_at"):
            activity["date"] = str(entry["created_at"])
        activity.update({
            "callback_request_id": request_id,
            "callback_status": status,
            "callback_event": "received",
        })
        return True

    changed = False
    for key, value in expected.items():
        if activity.get(key) != value:
            activity[key] = value
            changed = True
    return changed


def _crm_prepare_callback_request(data, entry, appointment_index=None, contact_lookup=None):
    """Normalize one request, preserve its lead link and repair its journal."""
    changed = False
    if not str(entry.get("id") or "").strip():
        entry["id"] = str(uuid.uuid4())
        changed = True
    status = _crm_callback_request_status(entry)
    if entry.get("callback_status") != status:
        entry["callback_status"] = status
        changed = True
    if not entry.get("callback_status_updated_at"):
        initial_status_date = (
            entry.get("callback_processed_at") or entry.get("created_at") or ""
        )
        if initial_status_date:
            entry["callback_status_updated_at"] = str(initial_status_date)
            changed = True
    expected_generic_status = {"processed": "Traité", "in_progress": "En cours", "pending": "À traiter"}[status]
    if entry.get("type") != "formation" and entry.get("statut") != expected_generic_status:
        entry["statut"] = expected_generic_status
        changed = True

    contact = contact_lookup(entry) if contact_lookup else _crm_callback_request_contact(data, entry)
    contact_id = str(contact.get("id") or "") if contact else ""
    if str(entry.get("crm_contact_id") or "") != contact_id:
        entry["crm_contact_id"] = contact_id
        changed = True
    if entry.get("type") != "formation" and _crm_hydrate_callback_request_appointment(data, entry, contact, appointment_index):
        changed = True
    if contact and _crm_ensure_callback_request_activity(contact, entry):
        changed = True
    return changed, contact


def _crm_backfill_callback_requests(data):
    """Repair callback statuses/journals with one pass through the agenda."""
    entries = [entry for entry in data.get("secretariat_demandes", [])
               if secretariat_calls.is_callback_request(entry)]
    if not entries:
        return False
    appointment_index = {}
    for index, appointment in enumerate(data.get("crm_calendly_appointments", [])):
        for kind, value in (
            ("id", str(appointment.get("contact_id") or "")),
            ("email", _crm_normalize_email(appointment.get("invitee_email"))),
            ("phone", _crm_normalize_phone(appointment.get("invitee_phone"))),
        ):
            if value:
                appointment_index.setdefault((kind, value), []).append((index, appointment))
    changed = False
    contact_lookup = _crm_callback_contact_lookup(data)
    for entry in entries:
        entry_changed, _ = _crm_prepare_callback_request(data, entry, appointment_index, contact_lookup)
        changed = entry_changed or changed
    return changed


def _crm_callback_requests_payload(data):
    """List secretariat messages and callbacks requested during a training intake."""
    contact_lookup = _crm_callback_contact_lookup(data, display_ids=True)
    rows = []
    for entry in data.get("secretariat_demandes", []):
        if not secretariat_calls.is_callback_request(entry):
            continue
        contact = contact_lookup(entry)
        contact_id = str(contact.get("id") or "") if contact else ""
        display_name = str(entry.get("nom") or "").strip()
        if not display_name:
            display_name = " ".join(filter(None, [
                str(entry.get("prenom") or "").strip(),
                str(entry.get("nom_famille") or "").strip(),
            ]))
        rows.append({
            "id": str(entry.get("id") or ""),
            "created_at": str(entry.get("created_at") or ""),
            "date": str(entry.get("date") or ""),
            "display_name": display_name or "Appelant non renseigné",
            "telephone": str(entry.get("telephone") or ""),
            "email": str(entry.get("email") or ""),
            "email_delivery": crm_callback_email.summary(entry, contact),
            "notes": str(entry.get("notes") or ""),
            "recipient": str(entry.get("callback_recipient") or ""),
            "due_at": str(entry.get("callback_due_at") or ""),
            "due_label": secretariat_calls.date_label(entry.get("callback_due_at")),
            "formation": _secretariat_formation_name(entry["formation"]) if entry.get("formation") else "",
            "session_label": str(entry.get("formation_date_souhaitee") or entry.get("rentree_souhaitee") or ""),
            "funding_note": secretariat_calls.funding_note(entry),
            "motif": str(entry.get("callback_motif") or ""),
            "rdv": str(entry.get("rdv") or ""),
            "rdv_status": str(entry.get("rdv_status") or ""),
            "rdv_date": str(entry.get("rdv_date") or ""),
            "rdv_time": str(entry.get("rdv_time") or ""),
            "rdv_mode": str(entry.get("rdv_mode") or ""),
            "rdv_name": str(entry.get("rdv_name") or ""),
            "rdv_host_name": str(entry.get("rdv_host_name") or ""),
            "comment": str(entry.get("callback_comment") or ""),
            "comment_updated_at": str(
                entry.get("callback_comment_updated_at") or ""
            ),
            "comment_updated_by": str(
                entry.get("callback_comment_updated_by") or ""
            ),
            "crm_contact_id": contact_id,
            "prospect_callback": entry.get("type") == "formation",
            "crm_contact_name": (
                f"{contact.get('prenom', '')} {contact.get('nom', '')}".strip()
                if contact else ""
            ),
            "crm_contact_status": str(contact.get("statut") or "") if contact else "",
            "status": _crm_callback_request_status(entry),
            "processed_at": str(entry.get("callback_processed_at") or ""),
            "processed_by": str(entry.get("callback_processed_by") or ""),
            "claimed_by": str(entry.get("callback_claimed_by") or ""),
            "claimed_at": str(entry.get("callback_claimed_at") or ""),
            "outcome": str(entry.get("callback_outcome") or ""),
            "events": secretariat_messages.message_view(entry)["events"],
            "revision": str(entry.get("callback_status_updated_at") or ""),
        })
    return sorted(
        rows,
        key=lambda row: (row.get("created_at") or "", row.get("date") or ""),
        reverse=True,
    )


def _crm_callback_pending_count(data):
    """Count every open request shown in the callback workspace."""
    return sum(
        1
        for entry in data.get("secretariat_demandes", [])
        if secretariat_calls.is_callback_request(entry)
        and _crm_callback_request_status(entry) != CRM_CALLBACK_PROCESSED
    )


_CRM_CALLBACK_READ_REVISION = None


def _crm_reconcile_callback_reads():
    """Persist legacy repairs once per revision while keeping writes serialized."""
    global _CRM_CALLBACK_READ_REVISION
    if _crm_read_model_key() == _CRM_CALLBACK_READ_REVISION:
        return
    snapshot = _crm_prepared_read_model()
    if not snapshot["_crm_callback_repairs"]:
        _CRM_CALLBACK_READ_REVISION = snapshot["_crm_read_revision"]
        return
    with _SECRETARIAT_DELIVERY_LOCK, _CRM_RECONCILIATION_LOCK:
        key = _crm_read_model_key()
        if key != _CRM_CALLBACK_READ_REVISION:
            stored = load_data()
            if _crm_backfill_callback_requests(stored):
                save_data(stored)
            _CRM_CALLBACK_READ_REVISION = key


def _crm_updates_revision(key, scope):
    return hashlib.sha256(repr((CRM_ASSET_VERSION, key, scope)).encode()).hexdigest()


@app.get("/api/crm/bootstrap")
@login_required
def crm_bootstrap():
    """Charge tout l'espace CRM avec une seule lecture du fichier JSON.

    L'ancien démarrage lançait six requêtes en parallèle. Chaque requête
    reparsait le même fichier complet, ce qui multipliait le pic mémoire.
    """
    section = request.args.get("section", "")
    workspace = request.args.get("view") == "workspace"
    user_email = (current_user() or {}).get("email", "")
    if section == "demandes-rappel":
        # One non-destructive pass repairs existing requests and makes their
        # journal entry visible before the callback workspace is returned.
        _crm_reconcile_callback_reads()
    read_model_key = _crm_read_model_key()
    catalogue = crm_managed_sessions.read()
    bootstrap_etag = hashlib.sha256(repr((
        CRM_ASSET_VERSION,
        hashlib.sha256(repr(catalogue).encode()).hexdigest(),
        int(time.time()) // crm_public_sessions.REFRESH_SECONDS,
        section,
        workspace,
        user_email,
        read_model_key,
    )).encode("utf-8")).hexdigest()
    if request.if_none_match.contains(bootstrap_etag):
        response = app.response_class(status=304)
        response.set_etag(bootstrap_etag)
        response.headers["Cache-Control"] = "private, no-cache"
        return response
    data = _crm_prepared_read_model()
    contacts = _crm_workspace_contacts(data, section)
    settings = _crm_settings_payload(data)
    appointments = (_crm_appointment_list(data) if workspace
                    else _crm_calendly_appointments_payload(data)["appointments"])
    payload = {
        "contacts": contacts,
        **(_crm_cpf_folder_lists(data) if section == "pistes" else {}),
        "formation_sessions": _crm_contact_sessions(data, include_internal=True),
        "withdrawn_session_filters": crm_managed_sessions.withdrawn_contact_filters(contacts, catalogue, _session_date_range),
        "notifications": _crm_notifications_payload(
            data, user_email,
        ),
        "appointments": appointments,
        "calendly_integration": _crm_calendly_status_payload(data),
        "settings": settings,
        "callback_pending_count": _crm_callback_pending_count(data),
        "callback_requests": (
            _crm_callback_requests_payload(data)
            if section == "demandes-rappel" else []
        ),
    }
    if not workspace or section == "modeles":
        payload["templates"] = _crm_templates_payload(data)
    if workspace and data.get("_crm_read_revision") == read_model_key:
        updates_section = section if section in {"pistes", "demandes-rappel"} else ""
        payload["revision"] = _crm_updates_revision(read_model_key, (user_email, updates_section, "", "workspace"))
    response = jsonify(payload)
    # A response built during a write must not claim the newer revision.
    if _crm_read_model_key() == read_model_key:
        response.set_etag(bootstrap_etag)
    response.headers["Cache-Control"] = "private, no-cache"
    return response


@app.get("/api/crm/callback-requests")
@login_required
def crm_callback_requests():
    """Recharge uniquement l'espace des demandes de rappel."""
    _crm_reconcile_callback_reads()
    data = _crm_prepared_read_model()
    return jsonify({
        "callback_requests": _crm_callback_requests_payload(data),
        "callback_pending_count": _crm_callback_pending_count(data),
    })


@app.post("/api/crm/callback-requests/<request_id>/convert")
@login_required
@_serialize_secretariat_delivery
@_crm_serialized
def crm_convert_callback_request(request_id):
    """Create and link one CRM lead while preserving the callback request."""
    data = load_data()
    entry = next((
        item for item in data.get("secretariat_demandes", [])
        if secretariat_calls.is_callback_request(item)
        and str(item.get("id") or "") == str(request_id)
    ), None)
    if entry is None:
        return jsonify({"error": "Demande de rappel introuvable."}), 404

    _, contact = _crm_prepare_callback_request(data, entry)
    created = False
    if contact is None:
        if entry.get("type") == "formation":
            return jsonify(error="Le rapprochement de cette piste doit être vérifié dans le CRM."), 409
        raw_name = str(entry.get("nom") or "").strip()
        name_parts = raw_name.split(None, 1)
        first_name = str(entry.get("prenom") or "").strip()
        last_name = str(entry.get("nom_famille") or "").strip()
        if not first_name and len(name_parts) > 1:
            first_name = name_parts[0]
        if not last_name:
            if first_name:
                last_name = raw_name
            else:
                last_name = (
                    name_parts[1] if len(name_parts) > 1
                    else (name_parts[0] if name_parts else "Sans nom")
                )
        crm_payload = {
            "prenom": first_name,
            "nom": last_name,
            "mail": str(entry.get("email") or "").strip(),
            "telephone": str(entry.get("telephone") or "").strip(),
            "formation": str(entry.get("formation") or "").strip(),
            "source_formulaire": "assistant-secretariat",
            "origine": "Secrétariat",
        }
        contact_count_before = len(data.get("crm_contacts", []))
        contact = _crm_create_contact_from_secretariat(
            data, entry, crm_payload, create_on_ambiguity=True,
        )
        created = len(data.get("crm_contacts", [])) > contact_count_before
        if contact is None:
            return jsonify({
                "error": "La demande ne peut pas être convertie en fiche CRM.",
            }), 409

    entry["crm_contact_id"] = str(contact.get("id") or "")
    _crm_prepare_callback_request(data, entry)
    _crm_ensure_secretariat_publication(contact, entry)
    contact["updated_at"] = _crm_now()
    save_data(data)
    row = next(
        item for item in _crm_callback_requests_payload(data)
        if item["id"] == str(request_id)
    )
    return jsonify({
        "request": row,
        "contact": _crm_contact_detail_response(copy.deepcopy(contact), data),
        "created": created,
        "callback_pending_count": _crm_callback_pending_count(data),
    }), 201 if created else 200


@app.patch("/api/crm/callback-requests/<request_id>")
@login_required
@_serialize_secretariat_delivery
@_crm_serialized
def crm_callback_request(request_id):
    data = load_data()
    entry = next((
        item for item in data.get("secretariat_demandes", [])
        if secretariat_calls.is_callback_request(item)
        and str(item.get("id") or "") == str(request_id)
    ), None)
    if entry is None:
        return jsonify({"error": "Demande de rappel introuvable."}), 404

    payload = request.get_json(silent=True) or {}
    status_requested = "status" in payload
    comment_requested = "comment" in payload
    if not status_requested and not comment_requested:
        return jsonify({
            "error": "Aucune modification de la demande n'a été transmise.",
        }), 400

    previous_status = _crm_callback_request_status(entry)
    requested_status = previous_status
    if status_requested:
        requested_status = str(payload.get("status") or "").strip().lower()
    if status_requested and requested_status not in CRM_CALLBACK_STATUSES:
        return jsonify({"error": "Le statut de la demande est invalide."}), 400
    outcome = str(payload.get("outcome") or "")
    if outcome and (not status_requested or {"reached": "processed", "no_answer": "in_progress"}.get(outcome) != requested_status):
        return jsonify(error="Choisissez un résultat de rappel valide."), 400
    operation = _secretariat_call_key(payload)
    if "call_key" in payload and not operation:
        return jsonify(error="Identifiant d’action invalide."), 400
    event_kind = outcome or {"pending": "reopened", "in_progress": "claimed", "processed": "processed"}[requested_status]
    retry = next((event for event in entry.get("callback_events", []) if operation and event.get("id") == operation), None)
    if retry and retry.get("kind") != event_kind:
        return jsonify(error="Cette action a déjà été enregistrée avec un autre résultat."), 409
    if status_requested and not retry and (
            ("revision" in payload and str(payload["revision"] or "") != str(entry.get("callback_status_updated_at") or ""))
            or (previous_status == "processed" and requested_status == "in_progress")):
        return jsonify(error="Cette demande a changé. Actualisez la liste avant de poursuivre."), 409
    comment = str(payload.get("comment") or "").strip()
    if comment_requested and len(comment) > 2000:
        return jsonify({
            "error": "Le commentaire interne ne peut pas dépasser 2 000 caractères.",
        }), 400

    now = _crm_now()
    user = current_user() or {}
    actor = user.get("name") or user.get("email") or "Équipe Intégrale"
    changed = status_requested and not retry and (previous_status != requested_status or
              outcome == "no_answer" or (outcome == "reached" and entry.get("callback_outcome") != outcome))
    if changed:
        entry["callback_events"] = secretariat_messages.events(entry)
        entry["callback_status"] = requested_status
        entry["callback_status_updated_at"] = _crm_callback_status_timestamp()
        stamp = entry["callback_status_updated_at"]
        if requested_status == "in_progress" and not entry.get("callback_claimed_at"):
            entry.update(callback_claimed_at=stamp, callback_claimed_by=actor)
            if outcome:
                secretariat_messages.add_event(entry, "claimed", stamp, actor)
        if requested_status == "pending":
            entry.update(callback_claimed_at="", callback_claimed_by="")
        entry["callback_outcome"] = outcome
        secretariat_messages.add_event(entry, event_kind, stamp, actor, event_id=operation)
        if requested_status == CRM_CALLBACK_PROCESSED:
            if previous_status != requested_status or not entry.get("callback_processed_at"):
                entry["callback_processed_at"] = now
                entry["callback_processed_by"] = actor
        else:
            entry["callback_processed_at"] = ""
            entry["callback_processed_by"] = ""
    if comment_requested:
        entry["callback_comment"] = comment
        entry["callback_comment_updated_at"] = _crm_callback_status_timestamp()
        entry["callback_comment_updated_by"] = actor if comment else ""

    _, contact = _crm_prepare_callback_request(data, entry)
    if changed and contact:
        title = {"reached": "Personne rappelée et jointe", "no_answer": "Tentative de rappel sans réponse",
                 "processed": "Demande de rappel traitée", "reopened": "Demande de rappel rouverte",
                 "claimed": "Demande de rappel prise en charge"}[event_kind]
        _crm_activity(
            contact,
            "demande_rappel",
            title,
            _crm_callback_request_detail(entry),
            author_name=actor,
        )
        contact["activities"][0].update({
            "callback_request_id": str(entry.get("id") or ""),
            "callback_status": requested_status,
            "callback_event": requested_status,
        })
        contact["updated_at"] = now

    contact_response = (
        _crm_contact_detail_response(copy.deepcopy(contact), data)
        if contact else None
    )
    save_data(data)
    row = next(
        item for item in _crm_callback_requests_payload(data)
        if item["id"] == str(request_id)
    )
    response = {
        "request": row,
        "callback_pending_count": _crm_callback_pending_count(data),
    }
    if contact_response:
        response["contact"] = contact_response
    return jsonify(response)


@app.get("/api/crm/templates/<template_id>/attachment")
@login_required
def crm_template_attachment(template_id):
    template = next((
        item for item in load_data().get("crm_email_templates", [])
        if item.get("id") == template_id
    ), None)
    if not template:
        return jsonify({"error": "Modèle introuvable"}), 404
    metadata = template.get("piece_jointe")
    path = _crm_email_attachment_path(metadata)
    if not path:
        return jsonify({"error": "Pièce jointe introuvable"}), 404
    return send_file(
        path,
        as_attachment=True,
        download_name=metadata.get("nom") or os.path.basename(path),
        mimetype=metadata.get("type") or "application/octet-stream",
        conditional=True,
    )


@app.route("/api/crm/templates/<template_id>", methods=["PATCH", "DELETE"])
@login_required
@_crm_serialized
def crm_template(template_id):
    data = load_data()
    for kind in ("email", "sms"):
        items = data[f"crm_{kind}_templates"]
        item = next((candidate for candidate in items if candidate.get("id") == template_id), None)
        if item is None and request.method == "PATCH":
            for formation in _META_INFORMATION_COURSES:
                if template_id == f"automatic-meta-{formation.lower()}-{kind}":
                    item = _meta_information_template(data, formation, kind)
                    item["created_at"] = _crm_now()
                    items.append(item)
                    break
        if not item:
            continue
        if request.method == "DELETE":
            old_attachment = item.get("piece_jointe")
            items.remove(item)
            save_data(data)
            _crm_delete_email_attachment(old_attachment)
            return "", 204
        payload = _crm_request_payload()
        name = str(payload.get("nom", item.get("nom", ""))).strip()
        content = str(payload.get("contenu", item.get("contenu", "")))
        if not name:
            return jsonify({"error": "Le nom du modèle est obligatoire"}), 400
        if not content.strip():
            return jsonify({"error": "Le contenu du modèle est obligatoire"}), 400
        uploaded = request.files.get("attachment")
        if kind == "sms" and uploaded and uploaded.filename:
            return jsonify({"error": "Les pièces jointes sont réservées aux e-mails."}), 400
        new_attachment = None
        if kind == "email" and uploaded and uploaded.filename:
            try:
                new_attachment = _crm_store_email_attachment(uploaded)
            except (ValueError, OverflowError) as exc:
                return _crm_attachment_error_response(exc)
        old_attachment = item.get("piece_jointe")
        _crm_remember_template_version(item)
        item.update({"nom": name, "sujet": str(payload.get("sujet", item.get("sujet", ""))).strip() if kind == "email" else "", "contenu": content,
                     "categorie": str(payload.get("categorie", item.get("categorie", "Général"))).strip() or "Général", "updated_at": _crm_now()})
        if new_attachment:
            item["piece_jointe"] = new_attachment
        elif kind == "email" and _crm_payload_boolean(payload.get("remove_attachment")):
            item.pop("piece_jointe", None)
        try:
            save_data(data)
        except Exception:
            _crm_delete_email_attachment(new_attachment)
            raise
        if old_attachment and old_attachment != item.get("piece_jointe"):
            _crm_delete_email_attachment(old_attachment)
        return jsonify(item)
    return jsonify({"error": "Modèle introuvable"}), 404


CRM_CALENDLY_URL = "https://calendly.com/integraleacademy/formation"


def _crm_formation_code(contact):
    """Translate the CRM's human labels to the session administration codes."""
    formation = str(contact.get("formation") or "").strip().lower()
    if formation == "desp":
        return "DESP_VAE" if str(contact.get("desp_type") or "").strip().upper() == "VAE" else "DESP_INIT"
    return {
        SECURITY_APPRENTICESHIP_LABEL.lower(): "PARCOURS_SECURITE_ALTERNANCE",
        "aps": "APS", "a3p": "A3P", "ssiap": "SSIAP", "ssiap 1": "SSIAP", "ssiap1": "SSIAP",
        "ssiap 2": "SSIAP2",
        "ssiap 3": "SSIAP3", "ssiap3": "SSIAP3",
        "chauffeur vtc": "VTC", "vtc": "VTC",
    }.get(formation, str(contact.get("formation") or "").strip().upper())


def _crm_upcoming_dates(contact, html=False, data_store=None):
    centre = _normalize_centre_code(contact.get("lieu"))
    formation = _crm_formation_code(contact)
    labels = _upcoming_session_labels(centre, formation, data_store)
    if not labels:
        return "Dates à venir prochainement (contactez-nous pour les connaître)."
    if not html:
        return "\n".join(f"• {label}" for label in labels)
    return '<ul style="margin:8px 0 8px 20px;padding:0;">' + "".join(
        f'<li style="margin:0 0 6px 0;"><strong>{html_module.escape(label)}</strong></li>'
        for label in labels
    ) + "</ul>"


def _crm_calendly_url(contact):
    """Return the booking page matching the training selected on the contact."""
    formation = SECRETARIAT_FORMATIONS.get(_crm_formation_code(contact), {})
    return formation.get("calendly") or CRM_CALENDLY_URL


def _crm_formation_label(contact):
    """Return the complete, customer-facing name used in message templates."""
    if str(contact.get("formation") or "").strip().upper() == "DESP" and str(
            contact.get("desp_type") or "").strip().upper() not in {"INITIAL", "VAE"}:
        return "Dirigeant d’entreprise de sécurité privée (DESP)"
    formation_code = _crm_formation_code(contact)
    labels = {
        "A3P": "Agent de protection physique des personnes (A3P)",
        "APS": "Agent de prévention et de sécurité (APS)",
        "SSIAP": "Agent de sécurité incendie (SSIAP 1)",
        "SSIAP2": "Chef d’équipe de sécurité incendie (SSIAP 2)",
        "SSIAP3": "Chef de service de sécurité incendie (SSIAP 3)",
        "VTC": "Chauffeur de transport avec chauffeur (VTC)",
        "DESP_INIT": "Dirigeant d’entreprise de sécurité privée (DESP – initial)",
        "DESP_VAE": "Dirigeant d’entreprise de sécurité privée (DESP – VAE)",
        "PARCOURS_SECURITE_ALTERNANCE": SECURITY_APPRENTICESHIP_LABEL,
    }
    formation_code = {"SSIAP1": "SSIAP", "SSIAP 2": "SSIAP2"}.get(formation_code, formation_code)
    return labels.get(formation_code) or str(contact.get("formation") or "")


def _crm_today_appointment_variables(contact, data_store=None, now=None):
    """Return the date/time of the latest appointment marked unanswered."""
    paris = pytz.timezone("Europe/Paris")
    now = now or datetime.datetime.now(paris)
    if now.tzinfo is None:
        now = paris.localize(now)
    else:
        now = now.astimezone(paris)
    contact_id = str(contact.get("id") or "")
    matches = []
    for appointment in (data_store or {}).get("crm_calendly_appointments", []):
        if str(appointment.get("contact_id") or "") != contact_id:
            continue
        if str(appointment.get("status") or "active").casefold() in {"canceled", "cancelled"}:
            continue
        if appointment.get("response_status") != "no_answer":
            continue
        try:
            start = datetime.datetime.fromisoformat(
                str(appointment.get("start_time") or "").replace("Z", "+00:00")
            )
            if start.tzinfo is None:
                start = pytz.UTC.localize(start)
            start = start.astimezone(paris)
        except (TypeError, ValueError):
            continue
        try:
            status_updated_at = datetime.datetime.fromisoformat(
                str(appointment.get("response_status_updated_at") or "").replace("Z", "+00:00")
            )
            if status_updated_at.tzinfo is None:
                status_updated_at = pytz.UTC.localize(status_updated_at)
        except (TypeError, ValueError):
            status_updated_at = start
        matches.append((status_updated_at, start))
    if not matches:
        return {"date_rdv_du_jour": "", "heure_rdv_du_jour": "", "date_heure_rdv_du_jour": ""}

    # ``response_status_updated_at`` identifies the appointment on which the
    # user most recently clicked “Sans réponse”, regardless of its age.
    start = max(matches, key=lambda item: item[0])[1]
    months = ("janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre", "novembre", "décembre")
    date_label = f"{start.day} {months[start.month - 1]} {start.year}"
    time_label = f"{start.hour}h" + (f"{start.minute:02d}" if start.minute else "")
    return {
        "date_rdv_du_jour": date_label,
        "heure_rdv_du_jour": time_label,
        "date_heure_rdv_du_jour": f"{date_label} à {time_label}",
    }


def _crm_resolve_message_variables(content, contact, html=False, data_store=None, *, meta_booking=None, booking_url=None):
    """Resolve CRM template variables at preview/send time, never when saving."""
    content = str(content or "")
    if html and _META_COURSE_TOKEN in content and contact.get("formation") in _META_INFORMATION_COURSES:
        if meta_booking is None:
            meta_booking = _meta_phone_booking_allowed(contact, data_store)
        # Generated HTML is trusted application markup. Contact fields are
        # substituted with escaping below, just like any other saved model.
        introduction = content.replace(_META_COURSE_TOKEN, "")
        # Older and hand-edited models can already contain the appointment token.
        # The course layout places the single scored invitation just after the introduction.
        introduction = re.sub(r"\{\{\s*invitation_rdv\s*\}\}", "", introduction)
        content = _meta_course_email(contact, data_store, introduction, meta_booking)
    resolved = re.sub(r"\{\{\s*prochaines_dates\s*\}\}",
                      lambda _: _crm_upcoming_dates(contact, html=html, data_store=data_store),
                      content)
    if re.search(r"\{\{\s*invitation_rdv\s*\}\}", resolved):
        allowed = _meta_phone_booking_allowed(contact, data_store) if meta_booking is None else meta_booking
        invitation = _meta_booking_content(contact, html=html, booking_url=booking_url) if allowed else ""
        resolved = re.sub(r"\{\{\s*invitation_rdv\s*\}\}", lambda _: invitation, resolved)
    variables = {
        "prenom": contact.get("prenom"), "nom": contact.get("nom"),
        "email": contact.get("mail"), "mail": contact.get("mail"),
        "telephone": contact.get("telephone"), "formation": _crm_formation_label(contact),
        "lieu": contact.get("lieu"), "statut": contact.get("statut"),
        "dates_formation": contact.get("dates_formation"),
        "lien_rdv_calendly": booking_url or _crm_calendly_url(contact),
        **_crm_today_appointment_variables(contact, data_store=data_store),
    }
    for name, value in variables.items():
        value = str(value or "")
        if html:
            value = html_module.escape(value)
        for variable in (f"{{{{ {name} }}}}", f"{{{{{name}}}}}"):
            resolved = resolved.replace(variable, value)
    return resolved


@app.get("/api/crm/templates/<template_id>/email-preview")
@login_required
def crm_saved_email_preview(template_id):
    data = load_data()
    template = next((row for row in data.get("crm_email_templates", []) if row["id"] == template_id), None)
    if not template:
        return jsonify({"error": "Modèle d’e-mail introuvable."}), 404
    body = str(template.get("contenu") or "")
    # A library preview has no recipient. Resolve dates only for a named training.
    training = re.search(r"\b(SSIAP\s*[13]|APS|A3P)\b", template.get("nom") or "", re.I)
    if training:
        formation = re.sub(r"SSIAP\s*1", "SSIAP", training[0], flags=re.I)
        body = re.sub(r"\{\{\s*prochaines_dates\s*\}\}",
                      lambda _: _crm_upcoming_dates({"formation": formation}, html=True, data_store=data), body)
    return jsonify({"html": _crm_email_html(body, {"prenom": "{{ prenom }}", "formation": "{{ formation }}"}, saved=True)})


@app.get("/api/crm/templates/<template_id>/meta-preview")
@login_required
def crm_meta_template_preview(template_id):
    data = load_data()
    for formation in ("A3P", *_META_INFORMATION_COURSES):
        prefix = f"automatic-meta-{formation.lower()}-"
        # A library preview keeps the recipient's first name as a placeholder.
        contact = {"formation": formation, "prenom": "{{ prenom }}"}
        if template_id == prefix + "sms":
            _, body = _training_booking_sms_message(contact, data)
            return jsonify({"sujet": "", "contenu": body})
        if formation in _META_INFORMATION_COURSES and template_id == prefix + "email":
            template = _meta_information_template(data, formation, "email")
            body = _crm_resolve_message_variables(
                template["contenu"], contact, html=True, data_store=data, meta_booking=True,
            )
            subject = _crm_resolve_message_variables(template["sujet"], contact, data_store=data)
            return jsonify({"sujet": subject, "contenu": _crm_email_html(body, contact, saved=True)})
    return jsonify({"error": "Modèle META introuvable."}), 404


def _crm_refresh_email_signature(body, *, saved=False):
    return brand_saved_template(
        str(body or ""), HEBERGEMENT_MAIL_LOGO, _cassandre_signature(),
        app.jinja_env.get_template("emails/_cassandre_memoji.html").render().strip(), saved=saved,
    )


def _has_cassandre_signature(body):
    return "Memoji de Cassandre MENARD" in body or "<!-- EMAIL_SIGNATURE_START -->" in body


def _crm_email_html(body, contact, *, saved=False):
    """Keep complete custom e-mails intact and brand body-only messages."""
    body = str(body or "")
    if re.search(r"<(?:!doctype|html)\b", body, re.IGNORECASE):
        return _crm_refresh_email_signature(body, saved=saved)
    body = _crm_refresh_email_signature(body, saved=saved)
    if not re.search(r"</?[a-z][^>]*>", body, re.IGNORECASE):
        normalized = html_module.unescape(body).replace("\r\n", "\n").replace("\r", "\n")
        paragraphs = [
            paragraph.strip()
            for paragraph in re.split(r"\n[ \t]*\n+", normalized)
            if paragraph.strip()
        ]
        body = "".join(
            '<p style="margin:0 0 16px">'
            + html_module.escape(paragraph).replace("\n", "<br>")
            + "</p>"
            for paragraph in paragraphs
        )
    return _crm_refresh_email_signature(render_template(
        "crm_email_wrapper.html", prenom=contact.get("prenom"), formation=_crm_formation_label(contact),
        contenu=body, include_signature=not _has_cassandre_signature(body),
    ))

@app.route("/api/crm/contacts/<contact_id>/cnaps-form", methods=["POST"])
@login_required
@_crm_serialized
def crm_send_cnaps_form(contact_id):
    """Send the configured Docs AUT e-mail and remember only successful deliveries."""
    data = load_data()
    contact = _crm_contact(data, contact_id)
    if not contact:
        return jsonify({"error": "Contact introuvable"}), 404
    formation = str(contact.get("formation") or "").strip().upper()
    if formation not in {"APS", "A3P"} or str(contact.get("carte_pro") or "").strip().upper() != "NON":
        return jsonify({"error": "Le formulaire CNAPS est réservé aux pistes APS/A3P sans carte professionnelle."}), 409
    recipient = str(contact.get("mail") or "").strip()
    if not recipient:
        return jsonify({"error": "Renseignez l’adresse e-mail du contact avant l’envoi."}), 409
    template = _crm_named_template(data, "email", "Docs AUT")
    if not template:
        return jsonify({"error": "Le modèle e-mail « Docs AUT » est introuvable dans /crm/modeles."}), 409

    body = _crm_resolve_message_variables(
        template.get("contenu"), contact, html=True, data_store=data
    )
    subject = _crm_resolve_message_variables(
        template.get("sujet") or "Docs AUT", contact, data_store=data
    )
    branded = _crm_email_html(body, contact)
    plain = html_module.unescape(
        re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", body))
    ).strip()
    if not _crm_send_email_html(
        recipient, subject, plain, branded, template=template,
    ):
        return jsonify({"error": "L’envoi du formulaire a échoué. Vérifiez la configuration et l’adresse e-mail."}), 502

    sent_at = _crm_now()
    _crm_activity(contact, "email", "E-mail « Docs AUT » envoyé", subject, branded)
    template["usage_count"] = int(template.get("usage_count") or 0) + 1
    template["last_used_at"] = sent_at
    contact["cnaps_form_sent_at"] = sent_at
    contact["updated_at"] = sent_at
    save_data(data)
    return jsonify(contact)


def _crm_france_travail_funding_template(contact):
    """Return the exact model configured for an eligible FT funding file."""
    formation = str(contact.get("formation") or "").strip().upper()
    journey = str(contact.get("desp_type") or "").strip().upper()
    if formation == "A3P":
        return "Financement FT A3P"
    if formation == "DESP" and journey == "INITIAL":
        return "Financement FT DESP"
    return ""


@app.route(
    "/api/crm/contacts/<contact_id>/france-travail-funding-file",
    methods=["POST"],
)
@login_required
@_crm_serialized
def crm_send_france_travail_funding_file(contact_id):
    """Send the configured A3P or DESP initial France Travail file."""
    data = load_data()
    contact = _crm_contact(data, contact_id)
    if not contact:
        return jsonify({"error": "Contact introuvable"}), 404
    if str(contact.get("financement_ft") or "").strip().upper() != "OUI":
        return jsonify({
            "error": "Indiquez d’abord que la personne souhaite un financement France Travail."
        }), 409
    template_name = _crm_france_travail_funding_template(contact)
    if not template_name:
        return jsonify({
            "error": "Cet envoi est réservé aux formations A3P et DESP initial."
        }), 409
    recipient = str(contact.get("mail") or "").strip()
    if not recipient:
        return jsonify({
            "error": "Renseignez l’adresse e-mail du contact avant l’envoi."
        }), 409
    template = _crm_named_template(data, "email", template_name)
    if not template:
        return jsonify({
            "error": (
                f"Le modèle e-mail « {template_name} » est introuvable dans "
                "/crm/modeles."
            )
        }), 409
    body = _crm_resolve_message_variables(
        template.get("contenu"), contact, html=True, data_store=data,
    )
    if not body.strip():
        return jsonify({
            "error": f"Le modèle e-mail « {template_name} » est vide."
        }), 409
    subject = _crm_resolve_message_variables(
        template.get("sujet") or template_name, contact, data_store=data,
    )
    branded = _crm_email_html(body, contact)
    plain = html_module.unescape(
        re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", body))
    ).strip()
    if not _crm_send_email_html(
        recipient, subject, plain, branded, template=template,
    ):
        return jsonify({
            "error": (
                f"L’envoi du modèle « {template_name} » a échoué. "
                "Vérifiez la configuration et l’adresse e-mail."
            )
        }), 502

    sent_at = _crm_now()
    _crm_activity(
        contact, "email", f"E-mail « {template_name} » envoyé", subject, branded,
    )
    template["usage_count"] = int(template.get("usage_count") or 0) + 1
    template["last_used_at"] = sent_at
    contact["updated_at"] = sent_at
    save_data(data)
    return jsonify({"contact": contact, "template_name": template_name})


@app.route("/api/crm/contacts/<contact_id>/message", methods=["POST"])
@login_required
def crm_send_message(contact_id):
    data = load_data(); contact = _crm_contact(data, contact_id)
    if not contact: return jsonify({"error": "Contact introuvable"}), 404
    payload = _crm_request_payload(); kind = str(payload.get("type") or "").strip().lower()
    template_id = str(payload.get("template_id") or "").strip()
    selected_template = next((
        item for item in data.get(f"crm_{kind}_templates", [])
        if item.get("id") == template_id
    ), None) if kind in {"email", "sms"} and template_id else None
    if (selected_template
            and str(selected_template.get("nom") or "").strip().casefold() == "ft refusé"
            and excludes_france_travail(contact)):
        return jsonify({"error": "Le modèle « FT refusé » ne peut pas être envoyé "
                        "à un dossier C2P ou hors France Travail."}), 409
    body = str(payload.get("contenu", "")).strip(); subject = str(payload.get("sujet", "Intégrale Academy")).strip()
    if kind == "email":
        try:
            manual_attachments = _crm_read_email_attachments(
                request.files.getlist("attachment")
            )
        except (ValueError, OverflowError) as exc:
            return _crm_attachment_error_response(exc)
        body = _crm_resolve_message_variables(body, contact, html=True, data_store=data)
        subject = _crm_resolve_message_variables(subject, contact, data_store=data)
        branded = _crm_email_html(body, contact, saved=bool(selected_template))
        if manual_attachments:
            with tempfile.TemporaryDirectory(prefix="crm-email-attachment-") as attachment_dir:
                attachment_paths = []
                for index, attachment in enumerate(manual_attachments):
                    file_dir = os.path.join(attachment_dir, str(index))
                    os.makedirs(file_dir, exist_ok=False)
                    attachment_path = os.path.join(file_dir, attachment["filename"])
                    with open(attachment_path, "xb") as attachment_file:
                        attachment_file.write(attachment["content"])
                    attachment_paths.append(attachment_path)
                ok = _crm_send_email_html(
                    contact.get("mail"), subject, body, branded,
                    template=selected_template,
                    attachments_paths=attachment_paths,
                )
        else:
            include_template_attachment = _crm_payload_boolean(
                payload.get("include_template_attachment"), default=True,
            )
            ok = _crm_send_email_html(
                contact.get("mail"), subject, body, branded,
                template=selected_template,
                attachments_paths=None if include_template_attachment else [],
            )
        preview = branded
    elif kind == "sms":
        uploaded = request.files.getlist("attachment")
        if any(item and item.filename for item in uploaded):
            return jsonify({"error": "Les pièces jointes sont réservées aux e-mails."}), 400
        body = _crm_resolve_message_variables(body, contact, data_store=data)
        ok = send_sms(contact.get("telephone"), body); preview = body
    else: return jsonify({"error": "Type invalide"}), 400
    if not ok: return jsonify({"error": "L’envoi a échoué. Vérifiez la configuration et les coordonnées."}), 502
    meta_a3p_template = template_id == f"automatic-meta-a3p-{kind}"
    activity_title = (
        f"{'E-mail' if kind == 'email' else 'SMS'} META A3P envoyé manuellement"
        if meta_a3p_template else
        ("E-mail envoyé" if kind == "email" else "SMS envoyé")
    )
    _crm_activity(contact, kind, activity_title, subject if kind == "email" else body, preview)
    if selected_template:
        selected_template["usage_count"] = int(selected_template.get("usage_count") or 0) + 1
        selected_template["last_used_at"] = _crm_now()
    contact["updated_at"] = _crm_now(); save_data(data)
    return jsonify(contact)


@app.route("/api/crm/contacts/<contact_id>/quick-reminder", methods=["POST"])
@login_required
@_crm_serialized
def crm_send_quick_reminder(contact_id):
    """Send the configured five-minute reminder from a contact sheet."""
    data = load_data()
    contact = _crm_contact(data, contact_id)
    if not contact:
        return jsonify({"error": "Contact introuvable"}), 404
    if not str(contact.get("telephone") or "").strip():
        return jsonify({
            "error": "Renseignez le numéro de téléphone avant d’envoyer le rappel."
        }), 409
    template = _crm_named_template(data, "sms", CRM_QUICK_REMINDER_TEMPLATE)
    if not template:
        return jsonify({
            "error": (
                "Le modèle SMS « Rappel dans 5min » est introuvable dans "
                "/crm/modeles."
            )
        }), 409
    body = _crm_resolve_message_variables(
        template.get("contenu"), contact, data_store=data
    ).strip()
    if not body:
        return jsonify({
            "error": "Le modèle SMS « Rappel dans 5min » est vide."
        }), 409
    if not send_sms(contact.get("telephone"), body):
        return jsonify({
            "error": "L’envoi du SMS « Rappel dans 5min » a échoué."
        }), 502

    now = _crm_now()
    _crm_activity(
        contact, "sms", f"SMS « {CRM_QUICK_REMINDER_TEMPLATE} » envoyé",
        body, body,
    )
    template["usage_count"] = int(template.get("usage_count") or 0) + 1
    template["last_used_at"] = now
    contact["updated_at"] = now
    save_data(data)
    return jsonify(contact)


@app.route("/api/crm/contacts/<contact_id>/message-preview", methods=["POST"])
@login_required
def crm_message_preview(contact_id):
    """Resolve a message exactly as it will be sent, without side effects."""
    data = load_data()
    contact = _crm_contact(data, contact_id)
    if not contact:
        return jsonify({"error": "Contact introuvable"}), 404
    payload = request.get_json(silent=True) or {}
    kind = str(payload.get("type") or "email").strip().lower()
    raw_body = str(payload.get("contenu") or "")
    if kind == "email":
        subject = _crm_resolve_message_variables(
            payload.get("sujet", ""), contact, data_store=data
        )
        body = _crm_resolve_message_variables(
            raw_body, contact, html=True, data_store=data
        )
        return jsonify({
            "type": kind,
            "sujet": subject,
            "contenu": body,
            "html": _crm_email_html(body, contact, saved=bool(payload.get("template_id"))),
        })
    if kind == "sms":
        body = _crm_resolve_message_variables(
            raw_body, contact, data_store=data
        )
        return jsonify({"type": kind, "sujet": "", "contenu": body})
    return jsonify({"error": "Type invalide"}), 400


@app.route("/api/crm/test-email", methods=["POST"])
@login_required
def crm_send_test_email():
    """Send a template preview without creating an activity on a contact."""
    payload = request.get_json(silent=True) or {}
    recipient = str(payload.get("destinataire", "")).strip()
    subject = str(payload.get("sujet", "Intégrale Academy")).strip()
    body = str(payload.get("contenu", ""))
    template_id = str(payload.get("template_id") or "").strip()
    template = next((
        item for item in load_data().get("crm_email_templates", [])
        if item.get("id") == template_id
    ), None) if template_id else None
    if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", recipient):
        return jsonify({"error": "Renseignez une adresse e-mail valide."}), 400
    if not body.strip():
        return jsonify({"error": "Le contenu de l’e-mail est vide."}), 400
    plain = re.sub(r"<[^>]+>", " ", body)
    plain = html_module.unescape(re.sub(r"\s+", " ", plain)).strip()
    preview = _crm_email_html(body, {"prenom": "{{ prenom }}", "formation": "{{ formation }}"}, saved=True)
    if not _crm_send_email_html(
        recipient, subject or "Intégrale Academy", plain, preview,
        template=template,
    ):
        return jsonify({"error": "L’envoi du mail de test a échoué."}), 502
    return jsonify({"message": "E-mail de test envoyé"})


@app.route("/api/crm/test-sms", methods=["POST"])
@login_required
def crm_send_test_sms():
    """Send an SMS template preview without creating a contact activity."""
    payload = request.get_json(silent=True) or {}
    recipient = str(payload.get("destinataire", "")).strip()
    body = str(payload.get("contenu", "")).strip()
    if not _normaliser_telephone_sms(recipient):
        return jsonify({"error": "Renseignez un numéro de téléphone valide."}), 400
    if not body:
        return jsonify({"error": "Le contenu du SMS est vide."}), 400
    if not send_sms(recipient, body):
        return jsonify({"error": "L’envoi du SMS de test a échoué."}), 502
    return jsonify({"message": "SMS de test envoyé"})


# La plateforme peut charger directement ``app:app`` sans passer par le
# point d'entrée ``crm_app``. Enregistrer l'extension ici garantit alors que
# l'API affichée dans le CRM est bien disponible quel que soit le démarrage.
crm_callback_email.register(sys.modules[__name__])

from crm_salesforce_import import register_salesforce_import

register_salesforce_import(
    app,
    current_user_fn=current_user,
    load_data_fn=load_data,
    login_required_fn=login_required,
    save_data_fn=save_data,
)


@app.before_request
def start_crm_request_timing():
    if request.path.startswith("/api/crm/"):
        request.environ["integrale.crm_started_at"] = time.perf_counter()


@app.after_request
def report_slow_crm_requests(response):
    started_at = request.environ.get("integrale.crm_started_at")
    if started_at is None:
        return response
    duration_ms = (time.perf_counter() - started_at) * 1000
    response.headers["Server-Timing"] = f"app;dur={duration_ms:.1f}"
    if duration_ms >= 1000:
        app.logger.warning(
            "slow_crm_request method=%s path=%s status=%s duration_ms=%.1f bytes=%s",
            request.method,
            request.path,
            response.status_code,
            duration_ms,
            response.calculate_content_length() or 0,
        )
    return response


@app.after_request
def compress_crm_json(response):
    """Keep the compact CRM payload fast on mobile/4G connections."""
    if (not request.path.startswith("/api/crm/")
            or response.status_code < 200 or response.status_code >= 300
            or response.mimetype != "application/json"
            or response.headers.get("Content-Encoding")
            or "gzip" not in request.headers.get("Accept-Encoding", "").lower()):
        return response
    body = response.get_data()
    if len(body) < 1024:
        return response
    compressed = gzip.compress(body, compresslevel=3)
    if len(compressed) >= len(body):
        return response
    response.set_data(compressed)
    response.headers["Content-Encoding"] = "gzip"
    response.headers["Content-Length"] = str(len(compressed))
    response.headers["Vary"] = "Accept-Encoding"
    return response


@app.after_request
def cache_versioned_static_assets(response):
    """Versioned assets are immutable and must not generate a 304 per page."""
    if request.path.startswith("/static/") and request.args.get("v"):
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    return response



import sys
crm_external_access.install(sys.modules[__name__])

if __name__ == "__main__":
    _start_wedof_background_sync()
    _start_calendly_link_review()
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port, debug=False)

