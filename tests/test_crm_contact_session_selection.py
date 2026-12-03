from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

import pytest

import app as crm


APPRENTICESHIP = "PARCOURS_SECURITE_ALTERNANCE"
COURSE_LABEL = "Parcours sécurité en alternance"
CENTRE = "Côte d’Azur"


def test_contact_sessions_offer_current_intakes_at_the_configured_centre(monkeypatch):
    monkeypatch.setattr(crm.crm_managed_sessions, "read", lambda: [])
    calendar = crm._crm_contact_sessions({}, today=date(2027, 2, 1))
    assert calendar["cote_azur"][APPRENTICESHIP] == [{"label": "Juin 2027"}]
    assert APPRENTICESHIP not in calendar["paris"]
    assert crm._crm_contact_sessions({}, today=date(2027, 7, 1))["cote_azur"][APPRENTICESHIP] == []
    configured = [{"label": "Du 8 juin 2027 au 10 juin 2028"}]
    data = {"formation_sessions": {"cote_azur": {APPRENTICESHIP: configured}}}
    assert crm._crm_contact_sessions(data, today=date(2027, 2, 1))["cote_azur"][APPRENTICESHIP] == configured


def test_selecting_and_saving_a_session_in_both_contact_forms(tmp_path, monkeypatch):
    pw = pytest.importorskip("playwright.sync_api")
    monkeypatch.setattr(crm, "DATA_FILE", str(tmp_path / "contacts.json"))
    client = crm.app.test_client()
    with client.session_transaction() as session:
        session["user_email"] = next(iter(crm.USERS))

    contact = {"id": "test-contact", "nom": "Test", "prenom": "Camille", "statut": "Nouveaux",
               "formation": "APS", "lieu": "Paris", "dates_formation": "À déterminer"}
    session_label = "Du 8 janvier au 11 février 2027"
    catalogue = {"cote_azur": {"APS": [{"label": session_label}], APPRENTICESHIP: [{"label": "Juin 2027"}]},
                 "paris": {"DESP_INIT": [{"label": "Session initiale Paris"}]}}
    page_path = "/crm/contacts"
    api_path = "/api/crm/contacts/" + contact["id"]
    patches = []
    html = client.get(page_path).get_data(as_text=True)

    def serve(route):
        path = urlsplit(route.request.url).path
        if path == page_path:
            return route.fulfill(content_type="text/html", body=html)
        if path.startswith("/static/"):
            return route.fulfill(path=Path(crm.app.static_folder, path.removeprefix("/static/")))
        if path == "/api/crm/bootstrap":
            return route.fulfill(json={"contacts": [contact], "formation_sessions": catalogue})
        if path == api_path and route.request.method == "PATCH":
            patch = route.request.post_data_json
            contact.update(patch)
            patches.append(patch)
            return route.fulfill(json=contact)
        return route.fulfill(json={})

    with pw.sync_playwright() as driver:
        try:
            browser = driver.chromium.launch(args=["--no-sandbox"])
        except pw.Error as exc:
            pytest.skip(f"Chromium indisponible : {exc}")
        page = browser.new_page()
        page.route("**/*", serve)
        page.goto("http://crm.test" + page_path + "?fiche=" + contact["id"])
        form = page.locator("#contactForm")
        pw.expect(form.locator("[data-session-help]")).to_contain_text(CENTRE)
        page.locator(".contact-completeness-action").click()
        dialog = page.locator("#completenessForm")
        pw.expect(dialog.locator("[name=lieu]")).to_have_value("Paris")
        dialog.locator("[name=lieu]").select_option("À déterminer")
        pw.expect(dialog.locator("[name=dates_formation] optgroup")).to_have_attribute("label", CENTRE)
        dialog.locator("[name=dates_formation]").select_option(session_label)
        pw.expect(dialog.locator("[name=lieu]")).to_have_value(CENTRE)
        page.locator("#cancelCompleteness").click()
        pw.expect(form.locator("[name=lieu]")).to_have_value("Paris")
        assert not patches

        page.locator(".contact-completeness-action").click()
        dialog.locator("[name=formation]").select_option("DESP")
        pw.expect(dialog.locator("[name=desp_type]")).to_be_visible()
        dialog.locator("[name=desp_type]").select_option("VAE")
        pw.expect(dialog.locator("[name=dates_formation] option")).to_have_count(1)
        dialog.locator("[name=formation]").select_option(COURSE_LABEL)
        pw.expect(dialog.locator("[name=desp_type]")).to_be_hidden()
        dialog.locator("[name=lieu]").select_option(CENTRE)
        dialog.locator("[name=dates_formation]").select_option("Juin 2027")
        dialog.locator("[name=mail]").fill("simulation@example.test")
        page.locator("#saveCompleteness").click()
        pw.expect(dialog).to_have_count(0)
        assert patches == [{"formation": COURSE_LABEL, "lieu": CENTRE,
                            "dates_formation": "Juin 2027", "mail": "simulation@example.test"}]
        pw.expect(form.locator("[name=dates_formation]")).to_have_value("Juin 2027")

        form.locator("[name=formation]").select_option("APS")
        pw.expect(form.locator("[name=dates_formation]")).to_have_value("À déterminer")
        form.locator("[name=dates_formation]").select_option(session_label)
        pw.expect(page.locator("#saveState")).to_contain_text("Enregistré")
        page.reload()
        pw.expect(form.locator("[name=dates_formation]")).to_have_value(session_label)
        browser.close()
