"""Assertions shared by the public form and Meta SMS delivery tests."""

import re
from urllib.parse import urlsplit


def sms_link(body):
    link, = re.findall(r"https?://[^\s]+", body)
    return link.removesuffix(".")


def booking_destination(client, body):
    link = urlsplit(sms_link(body))
    assert link.path.startswith("/rdv/") and not link.query
    response = client.get(link.path)
    assert response.status_code == 302
    assert response.headers["Cache-Control"] == "private, no-store"
    assert response.headers["Referrer-Policy"] == "no-referrer"
    return response.location
