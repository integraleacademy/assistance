"""Private, read-only projection of priced conversions. No contact or tracking data."""
from datetime import datetime
from decimal import Decimal
import hashlib
import hmac
import os
import re
from zoneinfo import ZoneInfo

from flask import abort, jsonify, request

from crm_google_data_manager import _price

PARIS = ZoneInfo("Europe/Paris")
PATH = "/api/integrations/finance/sales"


def _day(value):
    try:
        stamp = datetime.fromisoformat(str(value))
        if stamp.tzinfo:
            stamp = stamp.astimezone(PARIS)
        return stamp.date().isoformat()
    except (ValueError, OverflowError):
        return None


def _course(value):
    label = " ".join(str(value or "").upper().split())
    match = re.match(r"^(SSIAP\s*[123]|A3P|APR|APS|DESP|DSSP|VTC|BTS|BACHELOR|FPA|SST|AFC|ALTERNANCE|TP|TITRE PROFESSIONNEL)\b", label)
    return match.group(1).replace("SSIAP", "SSIAP ").replace("  ", " ") if match else "Autre / à préciser"


def project(snapshot, now):
    contacts = snapshot.get("crm_contacts")
    if not isinstance(contacts, list):
        raise ValueError("CRM snapshot unavailable")
    first = f"{now.year - 1}-01-01"
    sales, seen, excluded = [], set(), 0
    for contact in contacts:
        if not isinstance(contact, dict) or contact.get("statut") != "Converti" or contact.get("deleted_at"):
            continue
        key = str(contact.get("id") or "").strip()
        day = _day(contact.get("converted_at"))
        if day and day < first:
            continue
        price = _price(contact.get("prix_vente"))
        if not key or key in seen or not day or day > now.date().isoformat() or not price:
            excluded += 1
            continue
        seen.add(key)
        sales.append({
            "ref": "CRM-" + hashlib.sha256(key.encode()).hexdigest()[:16],
            "date": day, "course": _course(contact.get("formation")),
            "amount": int(Decimal(price) * 100),
        })
    return {"source": "crm", "version": 1, "as_of": now.isoformat(timespec="seconds"),
            "since": first, "sales": sales, "excluded": excluded}


def register(legacy):
    @legacy.app.get(PATH)
    def finance_sales():
        key = os.environ.get("FINANCE_CRM_READ_KEY", "")
        if len(key) < 32 or not hmac.compare_digest(
            request.headers.get("Authorization", "").encode(), ("Bearer " + key).encode()
        ):
            abort(403)
        try:
            result = project(legacy._load_data_snapshot(), datetime.now(PARIS))
        except (ValueError, OSError, TypeError):
            abort(503)
        return jsonify(result), 200, {"Cache-Control": "private, no-store"}
