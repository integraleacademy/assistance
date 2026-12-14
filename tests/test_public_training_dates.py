"""Public course-date display and navigation, using the real Jinja form offline."""
import os
import shutil
import unittest
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

ROWS = [
    dict(label="Du 4 janvier 2097 au 18 février 2097", session_name="DIRIGEANT JANVIER 2097 ( PARIS)",
         date_examen="2097-02-19", badge="6 places restantes", catalogue_id="janvier"),
    dict(label="Du 5 mars 2097 au 22 avril 2097", session_name="DESP MARS 2097 (PARIS)",
         date_examen="2097-04-23", badge="10 places restantes", catalogue_id="mars"),
    dict(label="Du 7 mai 2097 au 24 juin 2097", session_name="DESP MAI 2097 (PARIS)",
         date_examen="2097-06-25", badge="12 places restantes", catalogue_id="mai"),
]


@unittest.skipUnless(sync_playwright, "Playwright is required for the browser checks")
class TestTrainingDates(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pw = sync_playwright().start()
        cls.addClassCleanup(cls.pw.stop)
        exe = os.environ.get("CHROMIUM_PATH") or shutil.which("chromium")
        if not exe and not Path(cls.pw.chromium.executable_path).exists():
            raise unittest.SkipTest("Chromium is required for the browser checks")
        cls.browser = cls.pw.chromium.launch(executable_path=exe)
        cls.addClassCleanup(cls.browser.close)
        cls.template = Environment(
            loader=FileSystemLoader(Path(__file__).resolve().parents[1] / "templates"),
            autoescape=select_autoescape(["html"]),
        ).get_template("demande_informations_formations.html")

    def render(self, rows=ROWS, secretariat=False, preset=None, course="DESP_INIT"):
        page = self.browser.new_page(offline=True, reduced_motion="reduce", locale="fr-FR")
        self.addCleanup(page.close)
        page.set_default_timeout(2200)
        page.on("pageerror", lambda e: self.errors.append(str(e)))
        centres = {
            "paris": {"name": "Paris", "formations": ["DESP_INIT"]},
            "cote_azur": {"name": "Côte d’Azur", "formations": ["DESP_INIT", "A3P", "APS", "SSIAP", "SSIAP2", "SSIAP3", "VTC"]},
        }
        centre = "paris" if course == "DESP_INIT" else "cote_azur"
        sessions = {"paris": {}, "cote_azur": {}}
        sessions[centre][course] = rows
        page.set_content(self.template.render(
            request={"args": {}}, secretariat=secretariat, ads_disabled=True, google_campaign=False,
            website_choice=preset, preselected_formation=course, centres=centres, formations={},
            sessions=sessions, url_for=lambda *a, **k: "#",
            ssiap3={"price": ""}, lodging_fees={2026:"",2097:""},
        ).replace("<head>", """<head><meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; form-action 'none';">"""))
        if course == "DESP_VAE":
            page.evaluate("goToSlide(1)")
        else:
            page.evaluate("centreId => document.getElementById('name-' + centreId).closest('button').click()", centre)
        return page

    def setUp(self):
        self.errors = []

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def test_compact_dates(self):
        page = self.render()
        for w in [320, 360, 375, 390, 430, 540, 768, 820, 821, 993, 1081, 1200, 1260, 1440, 1920]:
            with self.subTest(width=w):
                page.set_viewport_size({"width":w, "height":820})
                self.assertTrue(page.evaluate("""() => {
                  const rows = [...document.querySelectorAll('button.session-pill')];
                  return rows.length === 3 && rows.every((row,i) => {
                    const start = row.querySelector('.session-start').getBoundingClientRect();
                    const end = row.querySelector('.session-end').getBoundingClientRect();
                    return Math.abs(start.y-end.y) < 3 && row.scrollWidth <= row.clientWidth+1 &&
                      (i===0 || row.getBoundingClientRect().y > rows[i-1].getBoundingClientRect().bottom);
                  });
                }"""))
        self.assertEqual(page.locator('.session-exam').first.inner_text(),'Examen le 19 février')
        self.assertEqual(page.locator('.session-pill-badge').all_inner_texts(), [r['badge'] for r in ROWS])
        self.assertEqual(page.locator('.session-details:visible').count(),0)
        self.assertIn('janvier',page.locator('.session-pill-title').first.inner_text())
        self.assertEqual(page.locator('#datesSelect').input_value(), '')

    def test_hybrid_dates_do_not_change_the_selected_session(self):
        periods = ("À distance du 4 janvier 2097 au 5 février 2097 · "
                   "Au centre de formation du 8 février 2097 au 18 février 2097")
        page = self.render([dict(ROWS[0], periods=periods)])
        button = page.locator("button.session-pill")
        self.assertEqual(button.locator(".session-period strong").all_inner_texts(),
                         ["Distanciel", "Présentiel", "Examen"])
        self.assertEqual([d.replace("\u00a0", " ") for d in button.locator(".session-period > span").all_inner_texts()],
                         ["4 janv. → 5 févr.", "8 → 18 févr.", "19 février"])
        spoken = button.get_attribute("aria-label")
        self.assertIn("Distanciel du 4 janvier 2097 au 5 février 2097", spoken)
        self.assertIn("Présentiel du 8 février 2097 au 18 février 2097", spoken)
        self.assertIn("Examen le 19 février 2097", spoken)
        for w in [320, 360, 390, 430, 820, 1081, 1200, 1440]:
            with self.subTest(width=w):
                page.set_viewport_size({"width": w, "height": 850})
                self.assertTrue(button.evaluate("""b => [b, ...b.querySelectorAll('.session-period, .session-period > span')]
                    .every(el => el.scrollWidth <= el.clientWidth + 1)"""))
        button.press("Enter")
        self.assertTrue(page.locator("#step5").is_visible())
        self.assertEqual(page.locator("#datesSelect").input_value(), ROWS[0]["label"])
        self.assertEqual(page.locator("#catalogueSessionId").input_value(), "janvier")
        self.assertEqual(page.locator("#dateExamen").input_value(), ROWS[0]["date_examen"])

    def test_only_list_supplied_periods_and_keep_years_when_needed(self):
        rows = [
            dict(label="Du 1er décembre 2097 au 15 janvier 2098",
                 periods="À distance du 1er décembre 2097 au 5 janvier 2098"),
            dict(label="Du 1er au 10 juin 2098 (présentiel du 2 au 3 juin)",
                 periods="Au centre de formation du 4 juin 2098 au 4 juin 2098"),
            dict(label="Du 7 au 25 octobre 2098",
                 periods="Présentiel du 07/10/2098 au 12/10/2098, puis du 19/10/2098 au 25/10/2098"),
            dict(label="Du 2 au 20 novembre 2098"),
        ]
        page = self.render(rows, course="APS")
        cards = page.locator("button.session-pill")
        self.assertEqual(cards.locator(".session-remote:visible").count(), 1)
        self.assertEqual(cards.locator(".session-onsite:visible").count(), 2)
        self.assertEqual(cards.locator(".session-exam:visible").count(), 0)
        self.assertEqual(cards.nth(0).locator(".session-remote > span").inner_text().replace("\u00a0", " "),
                         "1er déc. 2097 → 5 janv. 2098")
        self.assertEqual(cards.nth(1).locator(".session-onsite > span").inner_text().replace("\u00a0", " "), "4 juin")
        self.assertNotIn("2 au 3 juin", cards.nth(1).get_attribute("aria-label"))
        self.assertIn("puis du 19/10/2098", cards.nth(2).inner_text())
        self.assertFalse(cards.nth(3).locator(".session-schedule").is_visible())

    def test_local_periods_and_legacy_labels(self):
        stored = dict(label="Du 4 janvier 2097 au 18 février 2097",
                      remoteStartDate="2097-01-04", remoteEndDate="2097-02-05",
                      inPersonStartDate="2097-02-08", inPersonEndDate="2097-02-18")
        page = self.render([
            stored,
            dict(stored, catalogue_id="managed-without-periods"),
            dict(stored, remoteEndDate="", inPersonEndDate="2097-02-30"),
            dict(label="Du 5 octobre au 19 novembre 2097 (A distance du 05/10 au 06/11/2097 – Présentiel du 09/11 au 19/11/2097)"),
        ], course="APS")
        cards = page.locator("button.session-pill")
        self.assertIn("Distanciel du 4 janvier 2097 au 5 février 2097", cards.first.get_attribute("aria-label"))
        self.assertIn("Présentiel du 8 février 2097 au 18 février 2097", cards.first.get_attribute("aria-label"))
        for index in (1, 2):
            self.assertFalse(cards.nth(index).locator(".session-schedule").is_visible())
        self.assertIn("06/11/2097", cards.last.locator(".session-remote").inner_text())
        self.assertIn("19/11/2097", cards.last.locator(".session-onsite").inner_text())

    def test_website_preset_uses_only_the_matching_formula_periods(self):
        rows = [
            dict(label="Du 5 au 19 octobre 2097 (avec SST)", formula="ssiap-1-sst",
                 catalogue_id="autumn", periods="Au centre de formation du 5 au 19 octobre 2097"),
            dict(label="Du 7 au 19 octobre 2097 (sans SST)", formula="ssiap-1",
                 catalogue_id="autumn", periods="Au centre de formation du 7 au 19 octobre 2097"),
        ]
        preset = dict(label="Du 7 au 19 octobre 2097 · SSIAP 1 sans SST", formula="ssiap-1",
                      formation="SSIAP", centre="cote_azur", catalogue_id="autumn", id="autumn-sans-sst")
        page = self.render(rows, course="SSIAP", preset=preset)
        self.assertEqual(page.locator("button.session-pill").count(), 2)
        self.assertIn("Présentiel du 7 au 19 octobre 2097",
                      page.locator("button.session-pill.active").get_attribute("aria-label"))
        self.assertIn("Présentiel du 5 au 19 octobre 2097",
                      page.locator("button.session-pill").last.get_attribute("aria-label"))
        self.assertEqual(page.locator("#websiteFormula").input_value(), "ssiap-1")

    def test_selection_back_and_compare(self):
        page = self.render()
        page.locator('#sessionPills button').nth(1).press('Enter')
        self.assertTrue(page.locator('#step5').is_visible())
        self.assertEqual(page.locator('#datesSelect').input_value(), ROWS[1]['label'])
        self.assertEqual(page.locator('#catalogueSessionId').input_value(), 'mars')
        self.assertEqual(page.locator('#dateExamen').input_value(), ROWS[1]['date_examen'])
        page.locator('.current [data-nav=prev]').click()
        self.assertTrue(page.locator('#step4').is_visible())
        self.assertEqual(page.locator('button.session-pill.active').get_attribute('aria-pressed'),'true')
        page.locator('#centreSwitchNote').click()
        self.assertTrue(page.locator('[data-step="3"]').is_visible())
        page.locator("button.location-choice").last.click()
        self.assertEqual(page.locator('#sessionCentre').inner_text(),'Côte d’Azur')
        self.assertEqual(page.locator('#dateExamen').input_value(), '')
        self.assertTrue(page.locator('#centreSwitchNote').is_visible())
        self.assertTrue(page.locator('.current [data-nav=next]').is_visible())

    def test_special_cases(self):
        full = dict(ROWS[0], full=True, badge='Complet')
        page = self.render([full])
        self.assertTrue(page.locator('#sessionPills button').is_disabled())
        self.assertEqual(page.locator('#datesSelect').input_value(), '')
        self.assertTrue(page.locator('.current [data-nav=next]').is_visible())
        page = self.render([dict(label='Du 1er décembre 2097 au 12 janvier 2098 (présentiel du 3 au 12 janvier) - examen le 13 janvier 2098'),
                            dict(label='Entrée en continu',session_name='Formule du soir',venue='Site annexe')])
        self.assertIn('2097', page.locator('.session-start').inner_text())
        self.assertIn('2098', page.locator('.session-finish').first.inner_text())
        self.assertIn('3 au 12 janvier', page.locator('.session-onsite').first.inner_text())
        self.assertIn('13 janvier 2098',page.locator('.session-exam').first.inner_text())
        other = page.locator('#sessionPills button').last
        self.assertIn('Entrée en continu', other.inner_text())
        self.assertIn('Site annexe', other.inner_text())

    def test_preset_and_telephone_desk(self):
        page = self.render(preset=dict(ROWS[2],formation='DESP_INIT',centre='paris'))
        self.assertEqual(page.locator('#dateExamen').input_value(), '2097-06-25')
        self.assertEqual(page.locator('#sessionPills button').count(),3)
        self.assertEqual(page.locator('button.session-pill.active').get_attribute('data-value'), ROWS[2]['label'])
        desk = self.render(secretariat=True)
        self.assertEqual(desk.locator('#datesSelect').input_value(), ROWS[0]['label'])
        self.assertEqual(desk.locator('#sessionContent').count(), 0)

    def test_courses_without_or_with_an_embedded_exam(self):
        for course in ["A3P", "APS", "SSIAP2", "SSIAP3", "VTC"]:
            with self.subTest(course=course):
                rows = [
                    dict(label="Du 12 au 27 octobre 2097", badge="1 place restante"),
                    dict(label="Du 1er septembre au 15 octobre 2097 — examen le 18 octobre 2097"),
                ]
                page = self.render(rows, course=course)
                self.assertEqual(page.locator(".session-calendar:visible").count(), 2)
                self.assertEqual(page.locator(".session-exam:visible").inner_text(), "Examen le 18 octobre")
                self.assertEqual(page.locator(".session-month").first.inner_text().lower(), "oct")
                self.assertFalse(page.locator("#centreSwitchNote").is_visible())
                page.locator("button.session-pill").first.click()
                self.assertEqual(page.locator("#datesSelect").input_value(), rows[0]["label"])
                self.assertEqual(page.locator("#dateExamen").input_value(), "")
                self.assertTrue(page.locator("#step5").is_visible())

    def test_ssiap_choices_retain_the_formula_and_catalogue(self):
        rows = [dict(label="Du 5 au 19 octobre 2097 (avec SST)", formula="ssiap-1-sst",
                     date_examen="2097-10-20", catalogue_id="autumn"),
                dict(label="Du 7 au 19 octobre 2097 (sans SST)", formula="ssiap-1",
                     date_examen="2097-10-20", catalogue_id="autumn")]
        page = self.render(rows, course="SSIAP")
        self.assertEqual(page.locator(".session-variant").all_inner_texts(), ["Avec SST", "Sans SST"])
        self.assertEqual(page.locator(".session-calendar:visible").count(), 2)
        page.locator("button.session-pill").last.click()
        self.assertEqual(page.locator("#websiteFormula").input_value(), "ssiap-1")
        self.assertEqual(page.locator("#catalogueSessionId").input_value(), "autumn")
        self.assertEqual(page.locator("#dateExamen").input_value(), "2097-10-20")
        self.assertEqual(page.locator("#datesSelect").input_value(), rows[1]["label"])

    def test_website_vtc_and_vae_skip(self):
        preset = dict(id="theory", centre="cote_azur", formation="VTC", date_examen="2097-01-26",
                      label="Examen théorique · semaine du 26 janvier 2097 · pratique semaine du 22 février 2097")
        page = self.render([], course="VTC", preset=preset)
        content = page.locator("button.session-pill").inner_text()
        self.assertEqual(content.count("26 janvier"), 1)
        self.assertIn("Pratique semaine du 22 février", content)
        self.assertEqual(content.count("2097"), 1)
        self.assertEqual(page.locator("#websiteVtcExamId").input_value(), "theory")
        page = self.render([], course="DESP_VAE")
        page.locator(".current [data-nav=next]").click()
        self.assertTrue(page.locator("#step5").is_visible())
        self.assertFalse(page.locator("#step4").is_visible())
