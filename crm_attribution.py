"""Google click evidence shared by CRM origins, imports and exports."""


def contact_gclid(contact):
    form = contact.get("formulaire")
    records = (contact, form) if isinstance(form, dict) else (contact,)
    for fields in records:
        value = fields.get("gclid")
        if isinstance(value, str) and value.strip():
            return value.strip()
        if str(fields.get("google_ads_identifier_type") or "").strip().casefold() == "gclid":
            value = fields.get("google_ads_identifier")
            if isinstance(value, str) and value.strip():
                return value.strip()
    return ""


def qualify_google_origin(label, contact, *, source=""):
    """Keep the declared Google channel separate from a verified ad click."""
    key = str(label or "").strip().casefold()
    if "google" not in key and key != "adwords":
        return label
    if contact_gclid(contact):
        return "Google Ads"
    if key != "google" and (source or contact.get("source")) == "demande_infos_formations":
        return "Site internet"
    return "Google"
