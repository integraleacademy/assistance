"""Informations du catalogue utilisables pendant un appel au secrétariat."""

import calendar
import datetime
import re
import unicodedata


def is_ssiap3(value):
    """Recognise the level written in contact labels, imports and call transcripts."""
    text = unicodedata.normalize("NFKD", str(value or "")).encode("ascii", "ignore").decode().casefold()
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return bool(re.search(r"\b(?:ssiap|ssiape|siappe?)\s*(?:3|iii|trois)\b", text)
                or "chef de service de securite incendie" in text)


PUBLIC_CATALOGUE = "https://integraleacademyofficiel-1.onrender.com"
BTS_ADMISSIONS = "https://admissions.integraleconnect.com/"

SSIAP_BOOKING_URL = "https://calendly.com/integraleacademy/ssiap1"
SSIAP2_BOOKING_URL = SSIAP_BOOKING_URL + "?utm_campaign=ssiap2"
SSIAP3_BOOKING_URL = SSIAP_BOOKING_URL + "?utm_campaign=ssiap3"

SECURITY_AUTHORITY = "Ministère de l'intérieur (CNAPS)"
_MINISTRY_NAME = r"ministère de l['’]intérieur"
_COUNCIL_NAME = r"conseil national des activités privées de sécurité"
_AUTHORITY_MENTION = re.compile(
    rf"(?<![\w/.-])(?:(?:{_MINISTRY_NAME}|{_COUNCIL_NAME})\s*\(CNAPS\)|"
    rf"CNAPS(?:\s*\((?:{_MINISTRY_NAME}|{_COUNCIL_NAME})\))?|{_COUNCIL_NAME})(?![\w/-]|\.\w)", re.I,
)


def authority_wording(text):
    """Use the desk's name for the authority in prose returned by external sources."""
    return _AUTHORITY_MENTION.sub(SECURITY_AUTHORITY, text)

AUTHORIZATION_HELP = (
    "Avez-vous déjà une carte professionnelle ou une autorisation préalable en cours de validité ? "
    "Le centre vérifie l’activité couverte et la date de validité. Si une autorisation est nécessaire, "
    f"le centre de formation prépare et dépose votre demande auprès du {SECURITY_AUTHORITY}, avec votre accord et vos justificatifs. "
    "L’autorisation doit être obtenue avant le premier jour de formation. Pour l’APS, c’est le premier jour de distanciel."
)
FUNDING_REQUEST_HELP = (
    "Le centre de formation s’occupe de votre demande de financement auprès de France Travail. "
    "Pour la démarche que nous proposons, vous devez être inscrit à France Travail et avoir une Identité Numérique La Poste active. "
    "Pendant le rendez-vous téléphonique, notre conseiller prépare la demande de financement avec vous sur Mon Compte Formation. Vous la validez vous-même sur votre téléphone. "
    "France Travail étudie ensuite le dossier et vous communique sa décision."
)
PERMIT_REQUIREMENT = (
    "En règle générale, si vous êtes ressortissant d’un pays hors Union européenne et Espace économique européen, prévoyez un titre valide "
    "autorisant le travail en France et les justificatifs d’au moins cinq ans de détention d’un titre de séjour. "
    "Si votre carte a été renouvelée, les titres successifs peuvent établir cette ancienneté."
)


def residence_permit_cutoff(today):
    year = today.year - 5
    return today.replace(year=year, day=min(today.day, calendar.monthrange(year, today.month)[1]))


def residence_permit_help(today):
    cutoff = residence_permit_cutoff(today)
    return (f"{PERMIT_REQUIREMENT} Pour une demande le {today:%d/%m/%Y}, il faut pouvoir justifier "
            f"la détention d’un titre depuis le {cutoff:%d/%m/%Y} au plus tard. "
            "Pour un ressortissant français ou de l’UE/EEE, cette condition de cinq ans ne s’applique pas. "
            "Si vous relevez d’un régime particulier, par exemple comme membre de famille d’un citoyen européen, le conseiller vérifiera les pièces applicables avec vous.")


PUBLIC_FEE_YEAR = 2027
A3P_LODGING_FEES = {2026: 300, 2027: 350}
SST_FEES = {"avec": 1230, "sans": 980}

# Tarifs des sessions par année de début, y compris celles à cheval sur deux ans.
SESSION_FEES = {
    "A3P": {2026: 4200, 2027: 4250},
    "APS": {2026: 1650, 2027: 1700},
    "DESP_INIT": {2026: 4300, 2027: 4350},
    "DESP_VAE": {2026: 3800, 2027: 3850},
}

_FRENCH_MONTH_NUMBERS = {
    "janvier": 1, "fevrier": 2, "mars": 3, "avril": 4,
    "mai": 5, "juin": 6, "juillet": 7, "aout": 8,
    "septembre": 9, "octobre": 10, "novembre": 11, "decembre": 12,
}


def _session_date_range(label, *, full_match=False):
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
    if not end or (full_match and remainder[end.end():].strip()):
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


def _session_fee_year(label):
    label = str(label or "")
    # A desk selection may prefix the period with a centre or a weekday.
    period = re.split(r"\b(?=du\s+\d)", label, maxsplit=1, flags=re.I)[-1]
    start = _session_start_date(period)
    if start:
        return start.year
    year = re.search(r"\b(20\d{2})\b", label)
    return int(year[1]) if year else PUBLIC_FEE_YEAR


# Le portail d’admission annonce la campagne 2027. Le jour de convocation
# dépend de la promotion, le mois de rentrée reste un souhait dans le CRM.
BTS_INTAKES = [{
    "start_month": "2027-09", "label": "Septembre 2027",
    "detail": "Promotion 2027–2029 · Jour de rentrée communiqué par l’école.",
}]

# Arrêté du 2 mai 2005, art. 5 (conditions d’entrée) et annexe III (formation SSIAP 2).
SSIAP2_ADMISSION = [
    ("Qualification", "SSIAP 1 ou autre qualification prévue à l’article 4, paragraphe 2, de l’arrêté du 2 mai 2005."),
    ("Expérience", "Au moins 1 607 heures comme agent de sécurité incendie sur les 24 derniers mois, justifiées par l’employeur ou le contrat de travail."),
    ("Secourisme", "AFPS ou PSC de moins de deux ans, ou SST ou PSE 1 en cours de validité."),
    ("Aptitude physique", "Certificat médical de moins de trois mois conforme à l’annexe VII de l’arrêté."),
]

# These stable public URLs render a fresh calendar on the Academy site.
# Keep the download online so even an older message opens the current edition.
def _brochure_url(slug):
    return f"https://integraleacademy.com/documents/doubles-pages/brochure-{slug}-2027.pdf"


PROFESSIONAL_COURSES = {
    "PARCOURS_SECURITE_ALTERNANCE": {
        "assessment": "Évaluations des deux titres professionnels et examen SSIAP 1 à l’issue de leurs modules respectifs.",
        "careers": "Surveillance de sites, protection rapprochée et sécurité incendie, selon les qualifications et autorisations obtenues.",
        "rhythm": "Périodes de cours et missions en entreprise sur un an.",
        "employers": "Entreprises de sécurité privée et services de sécurité recrutant en apprentissage.",
    },
    "A3P": {
        "source_url": PUBLIC_CATALOGUE + "/formations-securite/a3p-apr",
        "dossier_url": _brochure_url("a3p"),
        "audience": "Personnes qui souhaitent exercer la protection rapprochée de particuliers ou de personnalités.",
        "prerequisites": AUTHORIZATION_HELP,
        "duration": "328 h hors examen", "training_hours": "Environ 9 semaines",
        "format": "Présentiel", "rhythm": "41 h de socle commun et 287 h de spécialité.",
        "location": "Puget-sur-Argens (83)",
        "topics": ["Cadre légal, gestion des conflits et secours", "Analyse des menaces et préparation d’une mission", "Reconnaissances, déplacements à pied et en véhicule", "Protection en équipe et mise à l’abri"],
        "certification": "TFP Agent de protection physique des personnes, niveau 4.",
        "assessment": "Questionnaires de connaissances et mise en situation de protection rapprochée devant un jury.",
        "careers": "Agent de protection rapprochée, garde du corps ou membre d’une équipe de protection.",
        "extra_label": "Hébergement", "extra": "Dortoir collectif sur réservation. Pour un départ en 2027, 350 € TTC pour la durée du parcours.",
    },
    "APS": {
        "source_url": PUBLIC_CATALOGUE + "/formations-securite/aps",
        "dossier_url": _brochure_url("aps"),
        "audience": "Candidats à un premier poste de surveillance humaine ou de gardiennage.",
        "prerequisites": AUTHORIZATION_HELP,
        "format": "E-learning et présentiel", "rhythm": "175 heures au total. Vous commencez par 51 heures en distanciel, puis vous suivez 124 heures en présentiel à Puget-sur-Argens.",
        "location": "Puget-sur-Argens (83)", "capacity": "12 personnes maximum",
        "topics": ["Secourisme, prévention incendie et gestion des conflits", "Cadre légal et consignes de sécurité", "Accueil, filtrage, rondes et interventions", "Alarmes, surveillance électronique et compte rendu"],
        "certification": f"TFP Agent de prévention et de sécurité. Après réussite, la carte professionnelle se demande auprès du {SECURITY_AUTHORITY} avant de pouvoir exercer.",
        "assessment": "Questions de connaissances et mises en situation individuelles. L’examen se déroule en présentiel.",
        "careers": "Agent de sécurité en entreprise, en magasin, sur un site industriel ou lors d’événements.",
    },
    "SSIAP": {
        "source_url": PUBLIC_CATALOGUE + "/formations-securite/ssiap-1",
        "dossier_url": _brochure_url("ssiap-1"),
        "audience": "Candidats à un poste de sécurité incendie dans un établissement recevant du public ou un immeuble de grande hauteur.",
        "prerequisites": "Secourisme en cours de validité, certificat médical de moins de trois mois et aptitude à renseigner une main courante.",
        "location": "Puget-sur-Argens (83)", "rhythm": "Cours, exercices pratiques et rondes sur installations techniques.",
        "topics": ["Feu, propagation et moyens d’extinction", "Prévention et installations de sécurité incendie", "Rondes, poste de sécurité, alerte et évacuation", "Assistance aux personnes et accueil des secours"],
        "certification": "Diplôme SSIAP 1, agent des services de sécurité incendie et d’assistance à personnes.",
        "assessment": "QCM et ronde pratique avec anomalies et intervention sur un sinistre.",
        "careers": "Agent de sécurité incendie dans un centre commercial, un hôpital, un site événementiel ou un immeuble de grande hauteur.",
        "funding": "Employeur, France Travail ou financement personnel. CPF pour les offres éligibles selon le dossier.",
        "extra_label": "Choix de la formule", "extra": "SSIAP 1 seul si le secourisme est valable. Choisir une session avec SST si le candidat doit aussi préparer le secourisme.",
    },
    "SSIAP2": {
        "audience": "Agents de sécurité incendie expérimentés qui souhaitent encadrer une équipe.",
        "prerequisites": " ".join(detail for _, detail in SSIAP2_ADMISSION),
        "funding": "Un devis peut être remis à l’employeur ou à l’organisme de financement pour étude.",
        "topics": ["Encadrement et formation des agents", "Utilisation des systèmes de sécurité incendie",
                   "Sécurité au travail et commissions de sécurité", "Conduite du poste de sécurité en situation de crise"],
        "certification": "Diplôme SSIAP 2 de chef d’équipe de sécurité incendie et d’assistance à personnes.",
        "assessment": "QCM, animation d’une séance de formation et exercice pratique de gestion du poste de sécurité.",
        "careers": "Chef d’équipe de sécurité incendie dans un établissement recevant du public ou un immeuble de grande hauteur.",
    },
    "SSIAP3": {
        "source_url": PUBLIC_CATALOGUE + "/formations-securite/ssiap-3",
        "dossier_url": _brochure_url("ssiap-3"),
        "audience": "Professionnels souhaitant diriger un service de sécurité incendie en ERP ou en IGH.",
        "prerequisites": "Diplôme de niveau 4 minimum, ou SSIAP 2 (ou ancien ERP 2 / IGH 2) avec trois ans d’exercice comme chef d’équipe. PSC de moins de deux ans, SST ou PSE 1 en cours de validité.",
        "location": "Puget-sur-Argens (83)", "capacity": "10 stagiaires maximum",
        "rhythm": "Cours en présentiel, études de cas et préparation aux épreuves.",
        "topics": ["Réglementation incendie et étude de plans", "Gestion des risques et commissions de sécurité", "Conseil au chef d’établissement", "Management et budget du service"],
        "certification": "Diplôme SSIAP 3 de chef de service de sécurité incendie et d’assistance à personnes.",
        "assessment": "QCM, rédaction d’une notice technique de sécurité et entretien devant un jury.",
        "careers": "Chef de service de sécurité incendie en établissement recevant du public ou en immeuble de grande hauteur.",
    },
    "DESP_INIT": {
        "source_url": PUBLIC_CATALOGUE + "/formations-securite/desp-initial",
        "dossier_url": _brochure_url("desp"),
        "audience": "Créateurs, repreneurs et futurs responsables d’une entreprise de sécurité privée.",
        "prerequisites": "Être majeur et maîtriser le français. L’admission est possible avec un niveau bac ou équivalent, une expérience à responsabilités ou un avis favorable à l’entretien d’admission.",
        "location": "Puget-sur-Argens ou Paris selon la session",
        "format": "Distanciel et présentiel", "rhythm": "5 semaines à distance (175 h), puis 2 semaines en centre (70 h).",
        "topics": ["Créer ou reprendre une entreprise de sécurité", "Respecter les obligations réglementaires", "Construire un budget et une offre commerciale", "Gérer le personnel et piloter les prestations"],
        "certification": f"Titre Dirigeant d’entreprise de sécurité privée, niveau 5. L’agrément dirigeant relève ensuite du {SECURITY_AUTHORITY}.",
        "assessment": "Évaluations de connaissances, mises en situation de gestion et passage devant le jury.",
        "careers": "Dirigeant d’entreprise de sécurité, directeur d’agence ou responsable d’exploitation.",
    },
    "DESP_VAE": {
        "source_url": PUBLIC_CATALOGUE + "/formations-securite/desp-vae",
        "dossier_url": _brochure_url("desp"),
        "audience": "Professionnels ayant déjà exercé des responsabilités de gestion, de management ou de direction en sécurité privée.",
        "prerequisites": "Expérience directement liée aux activités du titre. Le dossier de faisabilité permet d’étudier la recevabilité.",
        "location": "Accompagnement à distance", "duration": "Calendrier individuel",
        "format": "Accompagnement à distance", "rhythm": "Entretiens et rédaction du dossier à son rythme, puis convocation au jury.",
        "topics": ["Analyser les activités déjà exercées", "Préparer le dossier de faisabilité", "Rédiger le dossier de validation et réunir les preuves", "Présenter son expérience au jury"],
        "certification": "Même titre DESP de niveau 5 que par la voie initiale, après décision du jury.",
        "assessment": "Examen du dossier de validation et entretien avec le jury selon la convocation du certificateur.",
        "careers": "Faire reconnaître son expérience pour diriger une structure de sécurité ou évoluer vers la direction d’agence.",
        "start_summary": "Calendrier individuel après étude de faisabilité.",
        "flexible_start": "Le démarrage de l’accompagnement se définit après l’étude de faisabilité. Le jury fait l’objet d’une convocation distincte.",
    },
    "VTC": {
        "label": "Chauffeur VTC",
        "source_url": PUBLIC_CATALOGUE + "/vtc",
        "dossier_url": _brochure_url("vtc"),
        "audience": "Candidats au métier de conducteur de voiture de transport avec chauffeur.",
        "prerequisites": "Permis B depuis 3 ans (2 ans en conduite accompagnée). Vérifier l’aptitude médicale et les conditions de délivrance de la carte VTC.",
        "duration": "105 h estimées", "format": "E-learning et pratique",
        "rhythm": "Théorie en ligne à son rythme, puis préparation pratique sur rendez-vous.",
        "location": "Théorie à distance · pratique en Côte d’Azur",
        "topics": ["Réglementation du transport, sécurité routière et gestion", "Français, anglais et relation client", "Préparer un itinéraire et une prestation commerciale", "Conduite en véhicule à double commande"],
        "certification": "Préparation à l’examen VTC de la Chambre de métiers et de l’artisanat. La carte professionnelle se demande après réussite.",
        "assessment": "Épreuves théoriques d’admissibilité puis épreuve pratique de conduite et de prise en charge d’un client.",
        "careers": "Chauffeur VTC salarié ou exploitant indépendant.",
        "start_summary": "Théorie accessible dès la finalisation de l’inscription.",
        "flexible_start": "La théorie démarre après la finalisation de l’inscription. La CMA fixe séparément les dates d’examen.",
        "extra_label": "Examen pratique uniquement",
        "extra": "Pour les candidats déjà admissibles. Prêt du véhicule à 150 €, ou préparation pratique avec prêt à 600 €. Examen à Saint-Laurent-du-Var (06) ou La Valette-du-Var (83).",
        "action_url": "https://admissions.integraleconnect.com/vtc", "action_label": "Formules pratiques VTC",
    },
}

BTS_COURSES = {
    "BTS_MOS": {
        "path": "mos", "audience": "Candidats qui souhaitent préparer et encadrer des prestations de sécurité.",
        "prerequisites": f"Bac ou titre équivalent, puis étude du dossier. Pour ce parcours en sécurité privée, détenir la carte professionnelle du {SECURITY_AUTHORITY} avant l’entrée en formation.",
        "rhythm": "15 jours à l’école, puis 15 jours en entreprise.", "training_hours": "1 350 h de formation",
        "topics": ["Analyser les risques et préparer un dispositif de sécurité", "Organiser les équipes et leurs plannings", "Piloter la prestation, la qualité et la relation client"],
        "assessment": "Épreuves du BTS sur la préparation d’une prestation, le management des équipes et la relation client, en plus des matières générales.",
        "employers": "Entreprises de sécurité privée, services de sécurité internes et prestataires événementiels.",
        "careers": "Chef de site, chef d’équipe ou assistant d’exploitation en sécurité.",
        "rncp": "41000",
    },
    "BTS_MCO": {
        "path": "mco", "audience": "Candidats attirés par la vente, la gestion d’un point de vente et l’animation d’équipe.",
        "topics": ["Conseiller et fidéliser les clients", "Mettre en valeur l’offre et animer le point de vente", "Suivre les stocks, les marges et les résultats", "Répartir les missions de l’équipe commerciale"],
        "assessment": "Situations professionnelles de vente et d’animation commerciale, gestion opérationnelle et management d’équipe.",
        "employers": "Magasins spécialisés, grandes enseignes, réseaux de distribution ou agences de services.",
        "careers": "Conseiller de vente, manager adjoint ou responsable de rayon.",
        "rncp": "38362",
    },
    "BTS_NDRC": {
        "path": "ndrc", "audience": "Candidats intéressés par la prospection, la négociation et les outils de relation client en ligne.",
        "topics": ["Prospecter et négocier une offre", "Suivre un portefeuille et fidéliser à distance", "Animer les canaux de vente numériques", "Développer un réseau de distributeurs ou de partenaires"],
        "assessment": "Épreuves de négociation-vente, de relation client à distance et de digitalisation, et présentation d’activités d’animation de réseaux.",
        "employers": "Services commerciaux, agences, distributeurs, centres de relation client ou réseaux de vente.",
        "careers": "Commercial terrain ou sédentaire, chargé de clientèle ou animateur de réseau.",
        "rncp": "38368",
    },
    "BTS_CI": {
        "path": "commerce-international", "audience": "Candidats qui souhaitent travailler en langues étrangères et organiser des opérations internationales.",
        "topics": ["Communiquer en contexte interculturel", "Coordonner transport, documents et opérations d’import-export", "Identifier des marchés et des partenaires à l’étranger", "Préparer et suivre la prospection internationale"],
        "assessment": "Épreuves de relation commerciale interculturelle, d’opérations internationales, de développement commercial et de langues vivantes.",
        "employers": "Services import-export, transitaires, transporteurs ou entreprises qui commercialisent à l’étranger.",
        "careers": "Assistant import-export, gestionnaire ADV export ou agent de transit.",
        "rncp": "41759",
    },
    "BTS_PI": {
        "path": "professions-immobilieres", "audience": "Candidats qui souhaitent accompagner les clients dans leurs projets de vente, de location ou de copropriété.",
        "topics": ["Prospecter, évaluer un bien et organiser les visites", "Préparer les baux et assurer la gestion locative", "Participer aux assemblées et au suivi des copropriétés", "Conseiller sur les travaux et la rénovation"],
        "assessment": "Épreuves professionnelles sur les projets immobiliers, la gestion des copropriétés et le conseil au client.",
        "employers": "Agences immobilières, cabinets d’administration de biens, syndics et bailleurs sociaux.",
        "careers": "Conseiller immobilier, gestionnaire locatif ou assistant de copropriété.",
    },
    "BTS_CG": {
        "path": "comptabilite-gestion", "audience": "Candidats intéressés par les chiffres, l’organisation comptable et l’analyse financière.",
        "topics": ["Contrôler et enregistrer les opérations comptables", "Préparer les déclarations fiscales et les éléments de paie", "Analyser les coûts, la trésorerie et la performance", "Fiabiliser les données avec les logiciels de gestion"],
        "assessment": "Épreuves de traitement comptable, fiscal et social, analyse de gestion et présentation de situations professionnelles.",
        "employers": "Cabinets d’expertise comptable, services comptables d’entreprises, PME ou associations.",
        "careers": "Assistant comptable, collaborateur de cabinet ou comptable clients et fournisseurs.",
        "rncp": "39159",
    },
}


# Conditions d’entrée présentées sur la fiche avant le questionnaire téléphonique.
PRIVATE_SECURITY_CHECKS = [
    ("Accès à la formation", f"Carte professionnelle valide ou autorisation préalable ou provisoire du {SECURITY_AUTHORITY} dès le premier jour, y compris à distance."),
    ("Français", "Réussite au test de compréhension et d’expression écrite du centre. Pour les ressortissants étrangers, justificatif reconnu de niveau B1 minimum."),
    ("Enquête administrative", "Antécédents compatibles avec l’activité de sécurité privée. L’enquête porte notamment sur le bulletin n° 2 du casier judiciaire et le traitement des antécédents judiciaires."),
    ("Séjour", "Pour les ressortissants hors UE/EEE, sauf situation particulière, titre autorisant le travail en France et justificatifs de séjour sous titre depuis au moins cinq ans consécutifs."),
    ("Domicile", "Justificatif de moins de trois mois. En cas d’hébergement, attestation signée de l’hébergeant, copie de sa pièce d’identité et justificatif de domicile."),
    ("Pièces d’identité", "Pièce valide (carte d’identité ou titre de séjour recto verso, ou page d’identité du passeport). Selon la situation, extrait de casier judiciaire étranger de moins de trois mois traduit en français."),
]
BTS_CHECKS = [
    ("Diplôme", "Baccalauréat ou titre de niveau équivalent."),
    ("Admission", "Étude du dossier et du projet professionnel par le service BTS."),
    ("Alternance", "Contrat d’apprentissage avec une entreprise pour suivre le BTS en alternance."),
]
FIRST_AID_CHECK = ("Secourisme", "PSC ou PSC1 de moins de deux ans, ou SST ou PSE 1 en cours de validité.")

DESK_ADMISSION = {
    "A3P": [*PRIVATE_SECURITY_CHECKS, ("Protection rapprochée", "L’autorisation préalable demandée doit couvrir la protection physique des personnes. La formation comprend des exercices pratiques avec aménagements étudiés selon les besoins.")],
    "APS": PRIVATE_SECURITY_CHECKS,
    "SSIAP": [
        FIRST_AID_CHECK,
        ("Aptitude physique", "Certificat médical réglementaire de moins de trois mois à l’entrée en formation."),
        ("Expression écrite", "Compréhension des consignes et capacité à décrire un incident dans une main courante."),
    ],
    "SSIAP2": SSIAP2_ADMISSION,
    "SSIAP3": [
        ("Diplôme ou expérience", "Diplôme de niveau 4 minimum, ou SSIAP 2, ERP 2 ou IGH 2 avec trois ans d’exercice comme chef d’équipe."),
        FIRST_AID_CHECK,
    ],
    "DESP_INIT": [
        ("Âge et langue", "Être majeur et maîtriser le français à l’oral et à l’écrit."),
        ("Admission", "Niveau bac ou équivalent, expérience professionnelle à responsabilités ou avis favorable à l’entretien d’admission."),
    ],
    "DESP_VAE": [
        ("Expérience", "Expérience de responsabilités en lien direct avec le titre de dirigeant d’entreprise de sécurité privée."),
        ("Recevabilité", "Dossier de faisabilité accompagné de justificatifs d’activité, étudié par le certificateur."),
    ],
    "VTC": [
        ("Permis", "Permis B depuis trois ans minimum, ou deux ans après la conduite accompagnée."),
        ("Aptitude à la conduite", "Avis favorable d’un médecin agréé par la préfecture pour exercer le métier."),
    ],
    "PARCOURS_SECURITE_ALTERNANCE": [
        ("Profil", "Moins de 26 ans, permis B et possibilité de se déplacer entre le centre et l’entreprise."),
        ("Apprentissage", "Droit de travailler en France et disponibilité pour un an en alternance."),
        ("Accès aux modules", f"Titre d’accès du {SECURITY_AUTHORITY} pour les modules de sécurité privée. Secourisme et aptitude médicale requis pour le SSIAP 1."),
    ],
    "BTS_MOS": [*BTS_CHECKS, ("Sécurité privée", f"Carte professionnelle du {SECURITY_AUTHORITY} valide à l’entrée dans le parcours MOS de l’école.")],
}

DESK_INTRODUCTIONS = {
    "A3P": "Vous voulez travailler comme garde du corps ? Cette formation vous prépare à protéger un client au quotidien, à organiser ses déplacements et à réagir si sa sécurité est menacée. Le métier s’appelle aussi agent de protection rapprochée (APR).",
    "APS": "Vous pouvez débuter en sécurité privée sans expérience dans le métier. Cette formation prépare aux missions d’un agent de sécurité. Sur un site, vous contrôlez les accès, effectuez des rondes et intervenez en cas d’incident. Après réussite à l’examen, vous pouvez demander la carte professionnelle nécessaire pour exercer.",
    "SSIAP": "Le SSIAP 1 prépare au métier d’agent de sécurité incendie. Dans un hôpital, un centre commercial ou un immeuble de grande hauteur, vous surveillez les installations, donnez l’alerte et aidez le public à évacuer.",
    "SSIAP2": "Le SSIAP 2 prépare les agents de sécurité incendie à encadrer une équipe, former leurs collègues et coordonner le poste de sécurité en cas d’alerte.",
    "SSIAP3": "Le SSIAP 3 prépare à diriger un service de sécurité incendie. Vous encadrez les équipes, conseillez la direction du bâtiment et préparez les visites de la commission de sécurité.",
    "DESP_INIT": "Ce parcours prépare à créer, reprendre ou diriger une entreprise de sécurité privée. Vous apprenez à chiffrer une prestation, organiser les équipes et respecter les obligations du dirigeant.",
    "DESP_VAE": "Si vous avez déjà exercé des responsabilités en sécurité privée, la validation des acquis de l’expérience (VAE) vous permet de présenter ce que vous savez faire à un jury pour obtenir le titre de dirigeant.",
    "VTC": "Vous souhaitez transporter des clients sur réservation ? Le parcours prépare aux deux épreuves de l’examen de chauffeur VTC, avec la théorie en ligne et la préparation à la conduite avec un formateur.",
    "PARCOURS_SECURITE_ALTERNANCE": "En un an, vous préparez trois qualifications pour travailler dans la surveillance, la protection rapprochée et la sécurité incendie. Vous alternez les cours à l’école et les missions en entreprise.",
    "BTS_MOS": "Ce BTS prépare à organiser la sécurité d’un site ou d’un événement. Vous apprenez à dimensionner une équipe, préparer son planning et suivre la prestation avec le client.",
    "BTS_MCO": "Ce BTS prépare à gérer un rayon ou un point de vente. Vous apprenez à conseiller les clients, suivre les ventes et les stocks, et animer une équipe.",
    "BTS_NDRC": "Ce BTS forme aux métiers commerciaux. Vous apprenez à trouver des clients, négocier une vente et fidéliser votre clientèle en rendez-vous, par téléphone et en ligne.",
    "BTS_CI": "Ce BTS prépare à travailler avec des clients et fournisseurs à l’étranger. Vous apprenez à suivre les ventes, les achats et les expéditions à l’international.",
    "BTS_PI": "Ce BTS prépare aux métiers de l’immobilier en agence ou chez un syndic. Vous apprenez à accompagner une vente, mettre un bien en location et participer à la gestion d’une copropriété.",
    "BTS_CG": "Ce BTS prépare à travailler dans un service comptable ou en cabinet. Vous apprenez à enregistrer les opérations, contrôler les factures et préparer les déclarations de l’entreprise.",
}
