"""Private, read-only Google Ads Data Manager source for confirmed CRM sales.

Google fetches a rolling CSV over HTTPS. A fetch is not proof of attribution.
Never expose applicant details, old queue entries or the CRM session secret.
"""
import csv
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import hmac
from io import StringIO
import os
import re
from zoneinfo import ZoneInfo

from flask import Response, abort, jsonify, make_response, render_template, request

ORIGIN = "https://assistance-alw9.onrender.com"
PATH = "/integrations/google-ads/inscriptions.csv"
USERNAME = "integrale-ads"
ACTION = "Inscription formation – CRM"
STATE = "google_ads_offline_conversion"
SOURCE = "data_manager_https"
NOTICE = "2026-12-12.1"
WINDOW = timedelta(days=90)
PARIS = ZoneInfo("Europe/Paris")
COLUMNS = ("GCLID", "GBRAID", "WBRAID", "Conversion Date and Time", "Conversion Value",
           "Conversion Currency", "Order ID", "Event Source", "Ad User Data", "Ad Personalization",
           "Record Type")


def configured():
    return len(os.environ.get("GOOGLE_ADS_DM_KEY", "").strip()) >= 32


def _password():
    # A dedicated credential, unrelated to user passwords, session cookies or OAuth.
    key = os.environ.get("GOOGLE_ADS_DM_KEY", "").strip()
    if not configured():
        raise RuntimeError("Source Google Ads non configurée.")
    return hmac.new(key.encode(), b"google-ads/1818834145/7728585067/read-only/v1",
                    hashlib.sha256).hexdigest()


def _stamp(value):
    try:
        date = datetime.fromisoformat(str(value))
        if date.tzinfo:
            return date.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        pass
    return None


def _price(value):
    # Reject ranges, default placeholders, ambiguous amounts and non-finite floats.
    text = str(value).strip().removesuffix("€").strip().replace(",", ".")
    if not re.fullmatch(r"(?:[0-9]{1,8}|[0-9]{1,3}(?:[ \xa0\u202f][0-9]{3}){1,2})(?:\.[0-9]{1,2})?", text):
        return None
    try:
        amount = Decimal("".join(text.split()))
        if amount > 0:
            return format(amount, ".2f")
    except InvalidOperation:
        pass
    return None


def _permitted_click(contact):
    approved = contact.get("training_request_ads_click")
    if not isinstance(approved, dict) or len(approved) != 1:
        return None
    key, value = next(iter(approved.items()))
    if (key not in ("gclid", "gbraid", "wbraid") or not isinstance(value, str)
            or not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9._~+/=-]{0,511}", value)
            or value.startswith("IA_AUDIT_")):
        return None
    # Matched contacts can retain an earlier form. Only the latest explicit
    # choice and its own click are eligible, never a manually edited GCLID.
    permission = contact.get("training_ads_permission", contact.get("formulaire"))
    if not isinstance(permission, dict) or permission.get("version_accord_mesure") != NOTICE:
        return None
    if (permission.get("accord_mesure_google_ads") != "oui" or permission.get("accord_transmission") != "oui"
            or permission.get("source_secretariat") == "1" or permission.get(key) != value
            or contact.get("google_ads_ad_user_data_consent") == "DENIED"):
        return None
    date = _stamp(permission.get("mesure_clic_acceptee_le"))
    return (key, value, date) if date else None


def _fingerprint(click):
    key, value, date = click
    return hashlib.sha256(f"{key}:{value}:{date.isoformat()}".encode()).hexdigest()


def _sale_is_current(contact, now):
    if contact.get("statut") != "Converti":
        return None
    date = _stamp(contact.get("converted_at"))
    if date is None or not now - WINDOW <= date <= now:
        return None
    click = _permitted_click(contact)
    if not click or not date - WINDOW <= click[2] <= date:
        return None
    return date, click


def record_sale(contact, *, now=None):
    """Called only on an actual conversion transition, never on a read or a retry."""
    now = now or datetime.now(timezone.utc)
    if not configured() or contact.get(STATE) or not contact.get("id"):
        return False
    sale = _sale_is_current(contact, now)
    price = _price(contact.get("prix_vente"))
    if not sale or not price:
        return False
    date, click = sale
    # CRM sets both fields in the same transition. A second transition after
    # reopening an old contact must not requalify a prior sale.
    if date != _stamp(contact.get("status_changed_at")) or now - date > timedelta(minutes=5):
        return False
    contact[STATE] = {
        "source": SOURCE, "status": "available", "conversion_date_time": date.isoformat(),
        "conversion_value": price, "currency_code": "EUR",
        "order_id": "ia-" + hashlib.sha256(str(contact["id"]).encode()).hexdigest()[:32],
        "permission_hash": _fingerprint(click),
    }
    return True


def feed_rows(snapshot, *, now=None):
    now = now or datetime.now(timezone.utc)
    seen = set()
    for contact in snapshot.get("crm_contacts") or []:
        if not isinstance(contact, dict):
            continue
        state = contact.get(STATE)
        if not isinstance(state, dict) or state.get("source") != SOURCE or state.get("status") != "available":
            continue
        order = state.get("order_id")
        if not isinstance(order, str) or not re.fullmatch("ia-[0-9a-f]{32}", order) or order in seen:
            continue
        sale = _sale_is_current(contact, now)
        price = _price(state.get("conversion_value"))
        if not sale or not price or not _price(contact.get("prix_vente")):
            continue
        date, click = sale
        if date != _stamp(state.get("conversion_date_time")) or state.get("permission_hash") != _fingerprint(click):
            continue
        key, value, _ = click
        seen.add(order)
        identifiers = [value if name == key else "" for name in ("gclid", "gbraid", "wbraid")]
        yield (*identifiers, date.astimezone(PARIS).isoformat(timespec="seconds"), price,
               "EUR", order, "OTHER", "GRANTED", "DENIED", "VENTE")


def _private(response):
    response.headers["Cache-Control"] = "private, no-store, max-age=0"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Frame-Options"] = "DENY"
    return response


def _secure():
    return request.is_secure or request.headers.get("X-Forwarded-Proto", "").split(",")[0].strip() == "https"


def register(legacy):
    app = legacy.app

    @app.get(PATH)
    def google_ads_inscriptions_csv():
        if not configured() or not _secure():
            return _private(Response(status=404))
        auth = request.authorization
        if (not auth or auth.type != "basic" or auth.username != USERNAME
                or not hmac.compare_digest(str(auth.password or "").encode(), _password().encode())):
            return _private(Response(status=401, headers={"WWW-Authenticate": 'Basic realm="Google Ads"'}))
        stream = StringIO(newline="")
        writer = csv.writer(stream)
        writer.writerow(COLUMNS)
        rows = list(feed_rows(legacy._load_data_snapshot()))
        writer.writerows(rows)
        if not rows:
            # Data Manager cannot discover the schema of a header-only CSV.
            # Filter on Record Type = VENTE in Google. Even without that filter
            # this line has no click, timestamp, price, order or consent.
            marker = {"Record Type": "STRUCTURE", "Ad User Data": "DENIED",
                      "Ad Personalization": "DENIED"}
            writer.writerow([marker.get(column, "") for column in COLUMNS])
        if request.method == "GET":
            app.logger.info("Google Data Manager HTTPS lecture autorisée, lignes=%d", len(rows))
        response = _private(Response(stream.getvalue(), mimetype="text/csv"))
        response.headers["Content-Disposition"] = 'attachment; filename="inscriptions.csv"'
        response.vary.add("Authorization")
        return response

    def admin_only():
        if (legacy.current_user() or {}).get("role") != "admin" or not _secure():
            abort(403)

    @app.get("/admin/google-ads")
    @legacy.login_required
    def google_ads_settings():
        admin_only()
        available = sum(1 for _ in feed_rows(legacy._load_data_snapshot())) if configured() else 0
        return _private(make_response(render_template(
            "crm_google_data_manager.html", configured=configured(), available=available,
            source_url=ORIGIN + PATH, username=USERNAME, action=ACTION,
        )))

    @app.post("/admin/google-ads/copier")
    @legacy.login_required
    def google_ads_copy_password():
        admin_only()
        if (request.headers.get("Origin") != ORIGIN or request.headers.get("X-CRM-Action") != "copy"
                or not configured()):
            abort(403)
        return _private(jsonify(password=_password()))
