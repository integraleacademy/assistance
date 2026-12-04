"""Private question-and-answer threads attached to CRM contacts."""

import hashlib


KEY = "crm_dossier_threads"


def retain_for_contacts(threads, contacts, merged=None):
    """Keep discussions attached to the surviving contact on merge or deletion."""
    contact_ids = {contact["id"] for contact in contacts if contact.get("id")}
    retained = {}
    for key, thread in threads.items():
        if merged and thread["contact_id"] == merged[0]:
            thread = {**thread, "contact_id": merged[1]}
        if thread["contact_id"] in contact_ids:
            retained[key] = thread
    return retained


def _personal_threads(data, email):
    return [thread for thread in data.get(KEY, {}).values()
            if email in (thread["author_email"], thread["recipient_email"])]


def _state(threads, email):
    pending = sum(row["recipient_email"] == email and not row.get("reply") for row in threads)
    revision = hashlib.sha256()
    by_contact = {}
    for row in threads:
        contact_id = row["contact_id"]
        by_contact[contact_id] = by_contact.get(contact_id, 0) + 1
        revision.update(f'{row["id"]}/{row["contact_id"]}/{bool(row.get("reply"))}\n'.encode())
    return {"pending": pending, "by_contact": by_contact, "revision": revision.hexdigest()[:20]}


def user_state(data, email):
    return _state(_personal_threads(data, email), email)


def listing(data, email, users, contact_id=None):
    threads = _personal_threads(data, email)
    contacts = {c["id"]: c for c in data.get("crm_contacts", []) if c.get("id")}
    rows = []
    for thread in threads:
        if contact_id and thread["contact_id"] != contact_id:
            continue
        contact = contacts.get(thread["contact_id"])
        if not contact:
            continue
        rows.append({
            **thread,
            "contact_name": " ".join(filter(None, (contact.get("prenom"), contact.get("nom")))) or "Prospect",
            "author_name": users.get(thread["author_email"], {}).get("name") or thread["author_email"],
            "recipient_name": users.get(thread["recipient_email"], {}).get("name") or thread["recipient_email"],
        })
    rows.sort(key=lambda row: (
        row["recipient_email"] == email and not row.get("reply"),
        (row.get("reply") or row)["date"],
    ), reverse=True)
    return {"threads": rows, "state": _state(threads, email)}
