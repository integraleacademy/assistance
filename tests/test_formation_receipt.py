from urllib.parse import parse_qs, urlsplit

import pytest

import app as application


FORM = "/demande-informations-formations"
RECEIPT = "/confirmation-demande-informations"


@pytest.mark.parametrize("formation", sorted(application.PLAN_FORMATIONS))
@pytest.mark.parametrize("hot", [False, True])
def test_public_receipt_offers_booking_regardless_of_qualification(monkeypatch, formation, hot):
    store = {}
    monkeypatch.setattr(application, "load_data", lambda: store)
    monkeypatch.setattr(application, "save_data", lambda *_: None)
    monkeypatch.setattr(application, "creer_piste_salesforce", lambda *_: None)
    monkeypatch.setattr(application, "send_email_html", lambda *_: True)
    monkeypatch.setattr(application, "envoyer_sms_demande_infos_formation", lambda *_: True)
    monkeypatch.setattr(application, "get_upcoming_formation_sessions", lambda *args, **kwargs: {})
    client = application.app.test_client()
    fields = {"formation": formation, "centre": "cote_azur", "souhaite_devis": "OUI",
              "mail": "prospect@example.invalid", "accord_transmission": "sans_mesure"}
    if hot:
        fields.update(cpf_consulte="OUI", france_travail="NON", financement_perso="OUI", identite_numerique="OUI")
    else:
        fields.update(cpf_consulte="NON", france_travail="OUI", ft_refus_ok="NON", identite_numerique="NON")
    response = client.post(FORM + "?ia_ads=off", data=fields, headers={"Accept": "application/json"})
    assert response.status_code == 200
    request_row, = (row for row in store["demandes"] if row.get("source") == "demande_infos_formations")
    assert request_row["notation_interne"] == ("CHAUD" if hot else "")
    url = response.get_json()["confirmation_url"]
    assert urlsplit(url).path == RECEIPT
    page = client.get(url).get_data(as_text=True)
    assert application.PLAN_FORMATIONS[formation] in page
    assert "Réserver mon rendez-vous téléphonique" in page and 'href="#rendez-vous"' in page
    assert 'class="receipt-calendar calendly-inline-widget"' in page and 'data-resize="true"' in page
    assert "training_ads_receipt" not in page
    agenda = application.TRAINING_SMS_BOOKING_URLS[formation]
    assert f'href="{agenda}"' in page and f'data-url="{agenda}' in page
    assert f'src="{application.PUBLIC_CATALOGUE}/images/illustrations-2026/campus-accompagnement.webp"' in page
    if formation == "DESP_VAE":
        assert application.DESP_VAE_START_URL in page and 'id="vaeForward"' not in page
        assert urlsplit(client.post(FORM, data=fields).location).path == RECEIPT
    else:
        assert "Consulter le dossier de présentation" in page


@pytest.mark.parametrize("hot", [False, True])
def test_desk_receipt_keeps_existing_booking_rules(hot):
    with application.app.test_request_context(FORM + "?secretariat=1", method="POST"):
        data = {"source_secretariat": "1", "formation": "APS"}
        result = application._training_confirmation(data, hot, False)
        page = application.app.test_client().get(result.location).text
        assert ('href="#rendez-vous"' in page) == hot
        data["formation"] = "DESP_VAE"
        assert application._training_confirmation(data, hot, False).location == application.DESP_VAE_START_URL


def test_browser_waits_for_receipt_and_recovers_from_error(monkeypatch):
    playwright = pytest.importorskip("playwright.sync_api")
    monkeypatch.setattr(application, "load_data", lambda: {})
    monkeypatch.setattr(application, "get_upcoming_formation_sessions", lambda *_: {})
    client = application.app.test_client()
    pending = []
    google_requests = []
    drafts = []

    def local_page(route):
        url = urlsplit(route.request.url)
        if url.hostname != "formation.test":
            if url.hostname == "www.googletagmanager.com":
                google_requests.append(url.path)
            route.abort()
        elif route.request.method == "POST" and url.path == FORM:
            pending.append(route)
        elif route.request.method == "POST":
            if url.path.endswith("/autosave"):
                drafts.append(route.request.post_data_json["fields"])
            route.fulfill(status=204)
        else:
            result = client.get(url.path, query_string=url.query)
            route.fulfill(status=result.status_code, content_type=result.content_type, body=result.get_data())

    with playwright.sync_playwright() as engine:
        try:
            browser = engine.chromium.launch()
        except playwright.Error as exc:
            if "Executable doesn't exist" in str(exc):
                pytest.skip("Chromium is not installed")
            raise
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page.route("**/*", local_page)
        page.goto("https://formation.test" + FORM + "?formation=DESP_INIT&gclid=Test%2BCase%3D")
        dialog = page.locator("#sendingDialog")
        page.locator("#infosForm").evaluate("(form) => form.requestSubmit()")
        playwright.expect(dialog).to_be_hidden()
        assert not pending and not google_requests
        choice = page.locator('#requestConsent')
        playwright.expect(choice).to_be_hidden()
        next_step = page.locator('[data-nav="next"]:visible')
        for field, value in (
            ("nom", "Test"), ("prenom", "Camille"), ("mail", "prospect@example.invalid"),
            ("mail_confirm", "prospect@example.invalid"), ("telephone", "0600000000"),
        ):
            page.locator("#" + field).fill(value)
        next_step.click()
        next_step.click()
        page.get_by_role("button", name="Paris", exact=False).click()
        next_step.click()

        def answer(question, value):
            page.locator(f'[data-for="{question}"] button[data-value="{value}"]').click()

        answer("cpfConsulte", "NON")
        answer("franceTravail", "NON")
        answer("financementPerso", "NON")
        answer("identiteNumerique", "NON")
        answer("souhaiteDevis", "NON")
        playwright.expect(page.locator("#journeyReview")).to_be_visible()
        playwright.expect(page.locator("#reviewAnswers")).to_contain_text("Camille")
        submit = page.locator('[data-nav="submit"]:visible')
        playwright.expect(choice).to_be_visible()
        assert not choice.is_checked() and choice.get_attribute("required") is not None
        playwright.expect(submit).to_be_disabled()
        full_notice = (
            "En cliquant sur « Envoyer », je consens à transmettre mes informations à Intégrale Academy "
            "pour répondre à ma demande d'informations. Conformément à la politique de confidentialité, "
            "j’autorise Intégrale Academy à vérifier avec Google si l’une de ses publicités m’a amené à remplir ce formulaire."
        )
        playwright.expect(choice).to_have_accessible_name(full_notice)
        privacy = page.locator('#submissionChoice').get_by_role("link", name="Politique de confidentialité")
        playwright.expect(privacy).to_have_attribute("href", "https://integraleacademy.com/politique-confidentialite#cookies")
        assert page.locator('#step5 input[type="checkbox"]').count() == 1
        for width in (390, 1440):
            page.set_viewport_size({"width": width, "height": 844})
            assert choice.bounding_box()["y"] < submit.bounding_box()["y"]
            assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
        page.set_viewport_size({"width": 390, "height": 844})
        page.locator("#infosForm").evaluate("(form) => form.requestSubmit()")
        assert not pending and not google_requests
        choice.check()
        playwright.expect(submit).to_be_enabled()
        choice.uncheck()
        playwright.expect(submit).to_be_disabled()
        page.get_by_role("button", name="Je confirme sans mesure publicitaire").click()
        playwright.expect(choice).to_be_checked()
        playwright.expect(submit).to_be_enabled()
        submit.click()
        playwright.expect(dialog).to_be_visible()
        playwright.expect(submit).to_be_disabled()
        page.keyboard.press("Escape")
        page.locator("#infosForm").evaluate("(form) => form.requestSubmit()")
        playwright.expect(dialog).to_be_visible()
        assert len(pending) == 1
        assert parse_qs(pending[0].request.post_data)["formation"] == ["DESP_INIT"]
        assert "gclid" not in parse_qs(pending[0].request.post_data)
        assert parse_qs(pending[0].request.post_data)["accord_transmission"] == ["sans_mesure"]
        assert not urlsplit(pending[0].request.url).query and not google_requests
        pending[0].fulfill(status=503)
        playwright.expect(dialog).to_contain_text("Envoi non confirmé")
        page.get_by_role("button", name="Revenir au formulaire").click()
        playwright.expect(dialog).to_be_hidden()
        playwright.expect(page.locator("#mail")).to_have_value("prospect@example.invalid")
        page.get_by_role("button", name="Revoir le choix avec mesure publicitaire").click()
        playwright.expect(submit).to_be_disabled()
        playwright.expect(choice).not_to_be_checked()
        playwright.expect(choice).to_have_accessible_name(full_notice)
        choice.check()
        assert not google_requests
        submit.click()
        playwright.expect(dialog).to_be_visible()
        assert parse_qs(pending[1].request.post_data)["gclid"] == ["Test+Case="]
        assert parse_qs(pending[1].request.post_data)["accord_transmission"] == ["avec_mesure"]
        assert parse_qs(pending[1].request.post_data)["version_accord_mesure"] == [application.TRAINING_ADS_NOTICE_VERSION]
        assert not urlsplit(pending[1].request.url).query
        assert all(not {"gclid", "accord_transmission", "version_accord_mesure"}.intersection(draft) for draft in drafts)
        pending[1].fulfill(json={"confirmation_url": RECEIPT + "?formation=DESP_INIT"})
        page.wait_for_url("**" + RECEIPT + "*")
        fireworks = page.locator("#receiptFireworks")
        playwright.expect(fireworks).to_be_visible()
        assert fireworks.bounding_box() == {"x": 0, "y": 0, "width": 390, "height": 844}
        playwright.expect(page.get_by_role("link", name="Consulter le dossier")).to_be_visible()
        playwright.expect(fireworks).to_be_hidden(timeout=6000)
        page.emulate_media(reduced_motion="reduce")
        page.goto("https://formation.test" + RECEIPT + "?hot=1&formation=DESP_INIT")
        playwright.expect(fireworks).to_be_hidden()
        reserve = page.get_by_role("link", name="Réserver mon rendez-vous téléphonique")
        widget = page.locator(".receipt-calendar")
        scene = page.locator(".receipt-welcome-scene")
        for width, height in [(1360, 768), (768, 800), (390, 844), (320, 568)]:
            page.set_viewport_size({"width": width, "height": height})
            page.evaluate("window.scrollTo(0, 0)")
            box = reserve.bounding_box()
            assert 0 <= box["y"] < box["y"] + box["height"] <= height
            illustration = scene.bounding_box()
            assert (
                illustration["x"] >= box["x"] + box["width"]
                or illustration["y"] + illustration["height"] <= box["y"]
            )
            assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
            assert widget.bounding_box()["width"] >= 320
            reserve.click()
            assert page.url.endswith("#rendez-vous")
            playwright.expect(widget).to_be_in_viewport()
            assert page.evaluate("document.activeElement.id") == "rendez-vous"
            # The inline widget applies the height of each booking step on this element.
            for step_height in (1120, 670):
                widget.evaluate("(el, h) => { el.style.height = h + 'px'; }", step_height)
                assert widget.bounding_box()["height"] == step_height
        playwright.expect(page.get_by_role("link", name="Ouvrir l’agenda en plein écran")).to_be_visible()
        page.clock.install()
        vae_receipt = "https://formation.test" + RECEIPT + "?formation=DESP_VAE&poursuivre=1"
        page.goto(vae_receipt)
        playwright.expect(page.get_by_role("link", name="Accéder à mon espace VAE")).to_be_visible()
        playwright.expect(reserve).to_be_visible()
        reserve.click()
        page.clock.fast_forward(7000)
        assert page.url == vae_receipt + "#rendez-vous"
        playwright.expect(widget).to_be_in_viewport()
        desk_vae = vae_receipt + "&secretariat=1"
        page.goto(desk_vae)
        page.get_by_role("button", name="Rester sur cette page").click()
        page.clock.fast_forward(7000)
        assert page.url == desk_vae
        page.goto(desk_vae + "&hot=1")
        with page.expect_request(application.DESP_VAE_START_URL):
            page.clock.fast_forward(7000)
        browser.close()
