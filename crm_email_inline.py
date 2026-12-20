"""Embed the CRM's own artwork at delivery time, including in saved templates.

No URL supplied by a form, a contact or the template editor is ever fetched.
The asset bundle is generated offline by scripts/build_mail_images.sh.
"""
import base64
import html
import json
import logging
import re
import uuid
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit


_IMG = re.compile(r"<img\b[^>]*>", re.I)
_SRC = re.compile(r"""\ssrc\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""", re.I)
_WORDMARK = re.compile(r"""<span\b[^>]*\sclass=["']academy-wordmark["'][^>]*>""", re.I)
_ICON = ('<img src="/static/logo.png" width="30" height="30" alt="" '
         'style="display:inline-block;width:30px;height:30px;vertical-align:middle;'
         'margin-right:8px;border:0;border-radius:4px">')
_COVERS = {
    "a3p/manuel/protection.webp": "a3p.jpg",
    "aps/manuel/equipe.webp": "aps.jpg",
    "desp/manuel/pilotage.webp": "desp.jpg",
    "desp/manuel/direction.webp": "vae.jpg",
    "ssiap-1/manuel/prevention.webp": "ssiap1.jpg",
    "ssiap-3/chef-service.webp": "ssiap3.jpg",
    "vtc/manuel/accueil.webp": "vtc.jpg",
}
_LABELS = {
    "academy.png": "Intégrale Academy",
    "wordmark.png": "Intégrale Academy",
    "identite.png": "L’Identité Numérique La Poste",
    "cpf.png": "Mon Compte Formation",
}


def _asset(source):
    source = html.unescape(source).strip()
    if source.lower() in {"cid:logo_cid", "cid:integrale-academy-logo", "cid:integrale-academy-logo.png"}:
        return "academy.png"
    try:
        url = urlsplit(source)
        host = url.hostname or ""
    except ValueError:
        return None
    path = url.path
    if path == "/static/logo.png" and host in {"", "assistance-alw9.onrender.com"}:
        return "academy.png"
    if host == "integraleacademy.file.force.com" and path.startswith("/file-asset-public/Logo_"):
        return "academy.png"
    if host == "static.wixstatic.com" and path.endswith("/Integrale_Academy.png"):
        return "wordmark.png"
    if host == "media.stonly.com" and path == "/media/images/4ea9d0ff-de54-4fd4-8c47-c11171d6c49f.png":
        return "identite.png"
    if host == "i-fle.univ-nantes.fr" and path.endswith("/logo-cpf-sans-fond_1728979585890-jpg"):
        return "cpf.png"
    if host == "raw.githubusercontent.com":
        if path.startswith("/integraleacademy/inscriptionsbts/") and path.endswith("/static/messaging/aurelie.png"):
            return "aurelie.png"
        if path.startswith("/integraleacademy/integraleacademyofficiel/"):
            path = path.partition("/public/")[2]
            if path == "images/team/cassandre.png":
                return "cassandre.png"
            return _COVERS.get(path.removeprefix("images/"))
    if host in {"integraleacademyofficiel-1.onrender.com", "integraleacademy.com", "www.integraleacademy.com"}:
        return _COVERS.get(path.removeprefix("/images/"))
    return None


@lru_cache(maxsize=1)
def _artwork():
    try:
        data = json.loads(Path(__file__).with_name("crm_mail_images.json").read_text(encoding="ascii"))
        # Verify the bundle once. An absent asset must never stop an automatic reply.
        for key, value in data.items():
            raw = base64.b64decode(value, validate=True)
            if not raw.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")):
                raise ValueError(f"Bad email image: {key}")
        return data
    except (OSError, ValueError, TypeError, AttributeError):
        logging.getLogger(__name__).exception("CRM email artwork unavailable")
        return {}


@dataclass(frozen=True)
class InlineImage:
    name: str
    cid: str
    content: str


def prepare_images(body, *, brevo=False):
    """Return one HTML copy and only the distinct assets referenced in that copy."""
    images = {}
    bundle = _artwork()
    # Brevo associates a cid with an attachment by its exact filename, including
    # the extension. A per-message prefix avoids collisions with regular files.
    prefix = "ia-crm-" + uuid.uuid4().hex[:12] + "-"

    def substitute(match):
        tag = match.group()
        attr = _SRC.search(tag)
        if not attr:
            return tag
        source = next(value for value in attr.groups() if value is not None)
        key = _asset(source)
        if key is None:
            return tag
        if key not in bundle:
            return html.escape(_LABELS.get(key, ""))
        if key not in images:
            name = prefix + key
            cid = "integrale-academy-logo" if key == "academy.png" and not brevo else name
            images[key] = InlineImage(name, cid, bundle[key])
        return tag[:attr.start()] + ' src="cid:' + images[key].cid + '"' + tag[attr.end():]

    result = _IMG.sub(substitute, body)
    # The course and callback headers already have a styled, readable name.
    # Add the emblem to it without changing stored HTML or the preview URLs.
    if "academy.png" not in images and "academy.png" in bundle and _WORDMARK.search(result):
        icon = _IMG.sub(substitute, _ICON)
        result = _WORDMARK.sub(lambda m: m.group() + icon, result, count=1)
    return result, list(images.values())
