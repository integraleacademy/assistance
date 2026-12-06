"""Aggregate checks on active editable models when publishing a tariff change."""
import html
import re

from secretariat_catalogue import A3P_LODGING_FEES, SESSION_FEES

_MARKUP = re.compile(r"<!--.*?-->|<(?:style|script)\b[^>]*>.*?</(?:style|script)>|<[^>]+>", re.I | re.S)
_OLD_FEES = {fees[2026] for fees in SESSION_FEES.values()} | {A3P_LODGING_FEES[2026]}
_OLD_VAE = SESSION_FEES["DESP_VAE"][2026]
_OLD_DEPOSIT = round(_OLD_VAE * 0.30)
_OLD_FEES.update((_OLD_DEPOSIT, _OLD_VAE - _OLD_DEPOSIT))
_VISIBLE_NUMBER = re.compile(r"(?<![\w\d.,])(\d{1,3}(?:[.\u00a0\u202f ]\d{3})+|\d+)(?!\d)")


def price_inventory(data):
    """Count models and former fees without recording their text, names or identifiers."""
    result = {}
    for channel in ("email", "sms"):
        models = data.get(f"crm_{channel}_templates") or []
        matches = {}
        for model in models:
            body = " ".join(str(model.get(key) or "") for key in ("nom", "sujet", "contenu"))
            visible = html.unescape(_MARKUP.sub(" ", body))
            amounts = {int(re.sub(r"\D", "", number)) for number in _VISIBLE_NUMBER.findall(visible)
                       if len(number) < 10}
            for amount in amounts & _OLD_FEES:
                matches[amount] = matches.get(amount, 0) + 1
        result[channel] = {"modeles": len(models), "anciens_montants": matches}
    return result
