"""One short-lived receipt per saved request. Never expose form answers to a tag."""
import re
import uuid

from flask import current_app, request, url_for
from itsdangerous import BadData, URLSafeTimedSerializer

LIFETIME = 120
COOKIE = "ia_ads_receipt_"
CLICK_KEYS = ("gclid", "wbraid", "gbraid")


def _signer():
    return URLSafeTimedSerializer(current_app.secret_key, salt="training-ads-receipt-v1")


def prepare_receipt(fields, consent):
    if not consent or request.headers.get("Sec-GPC") == "1" or request.headers.get("DNT") == "1":
        return None
    for key in CLICK_KEYS:
        value = fields.get(key, "")
        if re.fullmatch(r"[a-zA-Z0-9._~+=/-]{1,512}", value):
            return {"id": uuid.uuid4().hex, "key": key, "value": value,
                    "formation": fields.get("formation", "")}
    return None


def attach_receipt(response, receipt):
    response.headers["Cache-Control"] = "private, no-store"
    if receipt:
        response.set_cookie(COOKIE + receipt["id"], _signer().dumps(receipt),
                            path=url_for("confirmation_demande_infos"), max_age=LIFETIME,
                            secure=True, httponly=True, samesite="Lax")
    return response


def read_receipt(formation):
    ref = request.args.get("ref", "")
    if not re.fullmatch("[0-9a-f]{32}", ref):
        return None
    value = request.cookies.get(COOKIE + ref)
    if not value or request.headers.get("Sec-GPC") == "1" or request.headers.get("DNT") == "1":
        return None
    try:
        receipt = _signer().loads(value, max_age=LIFETIME)
    except BadData:
        return None
    if receipt["id"] == ref and receipt["formation"] == formation:
        return receipt


def consume_receipt(response, receipt):
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    if receipt:
        response.delete_cookie(COOKIE + receipt["id"], path=url_for("confirmation_demande_infos"),
                               secure=True, httponly=True, samesite="Lax")
    return response
