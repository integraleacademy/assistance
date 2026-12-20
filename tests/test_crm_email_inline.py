"""Offline checks for the two mail transports. No recipient is contacted."""
import base64
import re
import smtplib
from unittest.mock import MagicMock, Mock

import pytest

import app as crm
import crm_email_inline as artwork


@pytest.fixture
def delivery(monkeypatch):
    monkeypatch.setattr(crm, "_gmail_retry_after", 0.0)
    monkeypatch.setenv("SMTP_USER", "office@example.test")
    monkeypatch.setenv("SMTP_PASS", "placeholder")
    monkeypatch.setenv("BREVO_API_KEY", "unused")
    smtp = MagicMock()
    server = smtp.return_value.__enter__.return_value
    server.esmtp_features = {"auth": "PLAIN LOGIN"}
    post = Mock(return_value=Mock(status_code=201))
    monkeypatch.setattr(crm.smtplib, "SMTP_SSL", smtp)
    monkeypatch.setattr(crm.requests, "post", post)
    return smtp, server, post


def _check_images(body, ids):
    sources = re.findall(r'<img\b[^>]*?\ssrc="([^"]+)"', body, re.I)
    assert sources and set(sources) == {"cid:" + cid for cid in ids}
    assert not re.search(r'<img\b[^>]*?\ssrc=["\'](?:https?:|/)', body, re.I)


@pytest.mark.parametrize("course", ["A3P", "APS", "DESP_INIT", "DESP_VAE", "SSIAP", "SSIAP3", "VTC", "BTS_MOS"])
@pytest.mark.parametrize("brevo", [True, False])
def test_automatic_templates_have_only_embedded_images(course, brevo, tmp_path, monkeypatch):
    monkeypatch.setattr(crm, "DATA_FILE", str(tmp_path / "empty.json"))
    with crm.app.test_request_context():
        source = crm._secretariat_automatic_information_template(
            {}, {"formation": course, "devis_url": "https://example.test/devis"}, {"prenom": "Camille"}
        )["contenu"]
    body, images = artwork.prepare_images(source, brevo=brevo)
    _check_images(body, [i.cid for i in images])
    assert len({i.name for i in images}) == len(images)
    assert sum(i.name.endswith("-academy.png") for i in images) == 1
    assert any(i.name.endswith("-cassandre.png") for i in images)
    assert "cid:" not in source
    assert re.findall('href="(.*?)"', source) == re.findall('href="(.*?)"', body)
    assert sum(len(i.content) for i in images) < 220000
    if brevo:
        assert all(i.name == i.cid for i in images)


def test_prospect_brevo_fallback_keeps_files_and_pauses_bad_login(delivery, tmp_path, caplog, monkeypatch):
    smtp, server, post = delivery
    server.login.side_effect = smtplib.SMTPAuthenticationError(535, b"secret not for the logs")
    file = tmp_path / "devis.pdf"
    file.write_bytes(b"fixture")
    source = crm._wrap_html("<h1>Prospect CHAUD</h1>", "<p>Message</p>")
    for _ in range(2):
        assert crm.send_email_html("one@example.test", "Test", "Message", source, [file])
    assert server.esmtp_features["auth"] == "PLAIN"
    assert smtp.call_count == 1 and post.call_count == 2
    assert "code=535" in caplog.text and "secret not for the logs" not in caplog.text
    for call in post.call_args_list:
        payload = call.kwargs["json"]
        assert payload["to"] == [{"email": "one@example.test"}]
        assert payload["textContent"] == "Message"
        pdf, logo = payload["attachment"]
        assert pdf["name"] == "devis.pdf" and base64.b64decode(pdf["content"]) == b"fixture"
        assert set(logo) == {"name", "content"} and logo["name"].endswith("-academy.png")
        _check_images(payload["htmlContent"], [logo["name"]])
        assert base64.b64decode(logo["content"]).startswith(b"\x89PNG")
    monkeypatch.setattr(crm, "_gmail_retry_after", crm.time.monotonic() - 1)
    server.login.side_effect = None
    assert crm.send_email_html("one@example.test", "Test", "Message", source)
    assert smtp.call_count == post.call_count == 2
    server.send_message.assert_called_once()


def test_smtp_mime_and_brevo_cover_the_same_images_and_files(delivery, tmp_path):
    _, server, post = delivery
    with crm.app.test_request_context():
        source = crm._wrap_html("", crm._cassandre_signature() + crm.render_template(
            "emails/_signature_aurelie.html", aurelie_name="Aurélie Test"
        ) + crm.render_template("emails/_identity_logos.html"))
    pdf = tmp_path / "devis.pdf"
    pdf.write_bytes(b"file")
    args = ("one@example.test", "Test", "Contenu", source, [pdf])
    assert crm.send_email_html(*args)
    assert not post.called
    parts = list(server.send_message.call_args.args[0].walk())
    body = next(p.get_payload(decode=True).decode() for p in parts if p.get_content_type() == "text/html")
    images = [p for p in parts if p.get_content_maintype() == "image"]
    assert len(images) == 6 and all(p.get_content_disposition() == "inline" for p in images)
    _check_images(body, [p["Content-ID"][1:-1] for p in images])
    assert [p.get_filename() for p in parts if p.get_content_disposition() == "attachment"] == ["devis.pdf"]
    assert crm._send_email_brevo(*args)
    payload = post.call_args.kwargs["json"]
    docs = payload["attachment"]
    assert docs[0]["name"] == "devis.pdf"
    _check_images(payload["htmlContent"], [i["name"] for i in docs[1:]])
    assert {base64.b64decode(i["content"]) for i in docs[1:]} == {p.get_payload(decode=True) for p in images}


def test_saved_logo_aliases_are_deduplicated_and_arbitrary_urls_are_never_loaded(monkeypatch):
    monkeypatch.setattr(crm.requests, "get", lambda *a, **k: pytest.fail("No network for images"))
    external = '<img src="https://example.test/static/logo.png">'
    source = ("""<IMG SRC = '/static/logo.png?v=2'><img src="cid:logo_cid">
        <img src=cid:integrale-academy-logo><img src="https://integraleacademy.file.force.com/file-asset-public/Logo_old">"""
        + external)
    body, images = artwork.prepare_images(source, brevo=True)
    assert len(images) == 1 and body.count("cid:" + images[0].name) == 4
    assert external in body and "Logo_old" not in body
    monkeypatch.setattr(artwork, "_artwork", lambda: {})
    body, images = artwork.prepare_images('<img src="cid:logo_cid">')
    assert images == [] and body == "Intégrale Academy"


@pytest.mark.parametrize("ack", [True, False])
def test_callback(ack):
    with crm.app.test_request_context():
        source = crm.crm_callback_email.render_mail("Réponse", "Message", acknowledgement=ack)
    body, images = artwork.prepare_images(source, brevo=True)
    _check_images(body, [i.name for i in images])
    assert len(images) == (1 if ack else 2)


def test_smtp_close_failure_after_acceptance_never_resends(delivery):
    smtp, _, post = delivery
    smtp.return_value.__exit__.side_effect = smtplib.SMTPServerDisconnected("quit")
    assert crm.send_email_html("one@example.test", "Test", "Message", "<p>Message</p>")
    post.assert_not_called()


def test_one_auth_attempt_preserves_gmail_535(monkeypatch):
    # Exercise the real smtplib.login method without starting a connection.
    server = smtplib.SMTP()
    server.ehlo_resp = b"ready"
    server.does_esmtp = True
    server.esmtp_features = {"auth": "PLAIN LOGIN"}
    server.auth = Mock(side_effect=smtplib.SMTPAuthenticationError(535, b"denied"))
    with pytest.raises(smtplib.SMTPAuthenticationError):
        crm._gmail_login(server)
    assert server.auth.call_count == 1


def test_template_catalogue_does_not_depend_on_remote_images(tmp_path, monkeypatch):
    monkeypatch.setattr(crm, "DATA_FILE", str(tmp_path / "empty.json"))
    with crm.app.test_request_context():
        catalogue = crm._crm_templates_payload(crm.load_data())
    checked = set()
    for template in catalogue["automatic_email"] + catalogue["automatic_meta"]:
        if "<img" not in template["contenu"]:
            continue
        body, images = artwork.prepare_images(template["contenu"], brevo=True)
        _check_images(body, [i.name for i in images])
        assert sum(i.name.endswith("-academy.png") for i in images) == 1
        checked.add(template["id"])
    assert {"automatic-a3p", "automatic-ssiap1", "automatic-meta-a3p-email"} <= checked


def test_ambiguous_submission_is_not_sent_a_second_time(delivery):
    _, server, post = delivery
    server.send_message.side_effect = smtplib.SMTPServerDisconnected("DATA")
    assert not crm.send_email_html("one@example.test", "Test", "Message", "<p>Message</p>")
    post.assert_not_called()
