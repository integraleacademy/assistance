"""Private question-and-answer threads attached to CRM contacts."""

import hashlib
import uuid

from crm_location_normalization import canonical_crm_location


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


def messages(thread):
    """Expose the original question and legacy answer in the same permanent order as follow-ups."""
    items = [{"id": thread["id"], "author_email": thread["author_email"],
              "text": thread["text"], "date": thread["date"]}]
    if reply := thread.get("reply"):
        items.append({**reply, "id": reply.get("id") or f'{thread["id"]}-reply',
                      "author_email": thread["recipient_email"]})
    return items + thread.get("followups", [])


def seen_through(thread, email):
    # The first-generation CRM only allowed the recipient to reply after reading the question.
    default = int(bool(thread.get("reply")) and email == thread["recipient_email"])
    return thread.get("seen_through", {}).get(email, default)


def unread_count(thread, email, items):
    return sum(message["author_email"] != email for message in items[seen_through(thread, email):])


def mark_seen(thread, email, through):
    if through <= seen_through(thread, email):
        return thread
    return {**thread, "seen_through": {**thread.get("seen_through", {}), email: through}}


class ThreadError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def message_id(value):
    try:
        return str(uuid.UUID(str(value)))
    except ValueError:
        raise ThreadError("Identifiant de message invalide.") from None


def message_text(payload):
    value = payload.get("text")
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 4000:
        raise ThreadError("Rédigez un message de 1 à 4 000 caractères.")
    return value.strip()


def _read_position(payload, items):
    position = payload.get("through")
    if type(position) is not int or not 1 <= position <= len(items):
        raise ThreadError("Le message à marquer comme vu est introuvable.")
    return position


def update_thread(thread, email, action, payload, now):
    items = messages(thread)
    if action == "vu":
        return mark_seen(thread, email, _read_position(payload, items))
    if action == "jaime":
        target = next((msg for msg in items if msg["id"] == payload.get("message_id")), None)
        if not target or target["author_email"] == email:
            raise ThreadError("Message reçu introuvable.", 404)
        liked = payload.get("liked")
        if type(liked) is not bool:
            raise ThreadError("Réaction invalide.")
        likes = dict(thread.get("likes", {}))
        if bool(likes.get(target["id"])) == liked:
            return thread
        if liked:
            likes[target["id"]] = True
        else:
            likes.pop(target["id"], None)
        return {**thread, "likes": likes}

    text = message_text(payload)
    if "id" not in payload:  # Older open tabs submit a single answer without a UUID.
        if email != thread["recipient_email"]:
            raise ThreadError("Demande introuvable.", 404)
        previous = next((msg for msg in items if msg["author_email"] == email), None)
        if previous:
            if previous["text"] != text:
                raise ThreadError("Actualisez le fil pour envoyer une nouvelle réponse.", 409)
            return thread
        key = str(uuid.uuid4())
        through = 1
    else:
        key = message_id(payload["id"])
        previous = next((msg for msg in items if msg["id"] == key), None)
        if previous:
            if previous["author_email"] != email or previous["text"] != text:
                raise ThreadError("Cet identifiant de message est déjà utilisé.", 409)
            return thread
        through = _read_position(payload, items)

    thread = mark_seen(thread, email, through)
    reply = {"id": key, "text": text, "date": now()}
    if len(items) == 1 and email == thread["recipient_email"]:
        return {**thread, "reply": reply}
    return {**thread, "followups": [*thread.get("followups", []), {**reply, "author_email": email}]}


def _state(threads, email):
    pending = 0
    revision = hashlib.sha256()
    by_contact = {}
    for row in threads:
        pending += unread_count(row, email, messages(row))
        contact_id = row["contact_id"]
        by_contact[contact_id] = by_contact.get(contact_id, 0) + 1
        revision.update(f'{row["id"]}/{contact_id}/{bool(row.get("reply"))}/{row.get("version", 0)}\n'.encode())
    return {"pending": pending, "by_contact": by_contact, "revision": revision.hexdigest()[:20]}


def user_state(data, email):
    return _state(_personal_threads(data, email), email)


def listing(data, email, users, contact_id=None, *, formation_label):
    threads = _personal_threads(data, email)
    contacts = {c["id"]: c for c in data.get("crm_contacts", []) if c.get("id")}
    rows = []
    for thread in threads:
        if contact_id and thread["contact_id"] != contact_id:
            continue
        contact = contacts.get(thread["contact_id"])
        if not contact:
            continue
        author, recipient = thread["author_email"], thread["recipient_email"]
        items = messages(thread)
        likes = thread.get("likes", {})
        rows.append({
            **{key: thread[key] for key in ("id", "contact_id", "author_email", "recipient_email", "text", "date")},
            "reply": thread.get("reply"),
            "contact_name": " ".join(filter(None, (contact.get("prenom"), contact.get("nom")))) or "Prospect",
            "formation": formation_label(contact),
            "centre": canonical_crm_location(contact.get("lieu")),
            "session": str(contact.get("dates_formation") or "").strip(),
            "author_name": users.get(author, {}).get("name") or author,
            "recipient_name": users.get(recipient, {}).get("name") or recipient,
            "unread": unread_count(thread, email, items),
            "messages": [
                {**msg, "seen": index <= seen_through(thread, recipient if msg["author_email"] == author else author),
                 "liked": bool(likes.get(msg["id"]))}
                for index, msg in enumerate(items, 1)
            ],
        })
    rows.sort(key=lambda row: (bool(row["unread"]), row["messages"][-1]["date"]), reverse=True)
    return {"threads": rows, "state": _state(threads, email)}
