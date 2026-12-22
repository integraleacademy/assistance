"""Consignes de Noël sur la page de gestion des appels. Aucun accès au CRM."""
from datetime import datetime
from pathlib import Path
import unittest

from jinja2 import Environment, FileSystemLoader

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


@unittest.skipUnless(sync_playwright, "Playwright requis pour le test d’affichage")
class ChristmasNoticeTest(unittest.TestCase):
    def setUp(self):
        templates = Path(__file__).resolve().parents[1] / "templates"
        env = Environment(loader=FileSystemLoader(templates), autoescape=True)
        html = env.get_template("secretariat_noel.html").render()
        runner = sync_playwright().start()
        self.addCleanup(runner.stop)
        browser = runner.chromium.launch()
        self.addCleanup(browser.close)
        self.page = browser.new_page(timezone_id="America/New_York", reduced_motion="reduce")
        self.page.route("**/*", lambda route: route.fulfill(content_type="text/html; charset=utf-8", body=f"<!doctype html><body>{html}</body>"))
        self.notice = self.page.locator("#deskChristmas[open]")

    def open_at(self, instant):
        self.page.clock.install(time=datetime.fromisoformat(instant))
        self.page.goto("https://desk.test/secretariat/gestion")

    def test_open_at_start_then_show_again_on_every_reload(self):
        self.open_at("2026-12-21T22:59:50Z")
        self.page.clock.pause_at(datetime.fromisoformat("2026-12-21T22:59:59Z"))
        self.assertFalse(self.notice.is_visible())
        self.page.clock.run_for(1000)
        self.assertTrue(self.notice.is_visible())
        self.page.get_by_role("button", name="Fermer", exact=True).click()
        self.assertFalse(self.notice.is_visible())
        self.page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        self.assertFalse(self.notice.is_visible())
        self.page.reload()
        self.assertTrue(self.notice.is_visible())
        self.page.keyboard.press("Escape")
        self.assertFalse(self.notice.is_visible())
        self.page.reload()
        self.assertTrue(self.notice.is_visible())
        self.page.locator(".noel-close").click()
        self.assertFalse(self.notice.is_visible())
        self.page.reload()
        self.assertTrue(self.notice.is_visible())

    def test_notice_precedes_closure_and_switches_at_paris_midnight(self):
        self.open_at("2026-12-22T08:15:00Z")
        self.assertTrue(self.notice.is_visible())
        text = self.notice.locator("#noelAdvance:visible, #noelRestrictions:visible")
        self.assertIn("À partir du 23 décembre", text.inner_text())
        self.page.clock.pause_at(datetime.fromisoformat("2026-12-22T22:59:59Z"))
        self.assertIn("ne sera possible", text.inner_text())
        self.page.clock.run_for(1000)
        self.assertIn("n’est possible", text.inner_text())
        self.assertTrue(self.notice.is_visible())

    def test_phone_appointments_resume_after_offices_reopen(self):
        self.open_at("2026-12-22T09:00:00Z")
        for day in ("2026-12-22", "2026-12-23"):
            with self.subTest(day=day):
                notice = " ".join(self.notice.inner_text().split())
                self.assertIn("Réouverture des bureaux le lundi 4 janvier", notice)
                self.assertIn("Les rendez-vous téléphoniques reprennent le mardi 5 janvier 2027", notice)
                self.assertIn("Rendez-vous du 5 janvier", notice)
                self.assertNotIn("4 et 5 janvier", notice)
            if day == "2026-12-22":
                self.page.clock.fast_forward(24 * 3600 * 1000)

    def test_return_from_history_does_not_skip_the_notice(self):
        self.open_at("2026-12-28T10:00:00Z")
        self.page.get_by_role("button", name="Fermer", exact=True).click()
        self.page.evaluate("window.dispatchEvent(new PageTransitionEvent('pageshow', {persisted:true}))")
        self.assertTrue(self.notice.is_visible())

    def test_close_at_deadline_even_without_reload(self):
        self.open_at("2027-01-03T15:59:50Z")
        self.page.clock.pause_at(datetime.fromisoformat("2027-01-03T15:59:59Z"))
        self.assertTrue(self.notice.is_visible())
        self.page.clock.run_for(1000)
        self.assertFalse(self.notice.is_visible())
        self.page.reload()
        self.assertFalse(self.notice.is_visible())
