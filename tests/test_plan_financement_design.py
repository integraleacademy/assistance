"""Contrats d’affichage de la vue commune CRM / bénéficiaire, sans données réelles."""
import datetime
import unittest
from pathlib import Path

from jinja2 import Environment, FileSystemLoader


def _url_for(endpoint, **values):
    if endpoint == "static":
        return "/static/" + values["filename"]
    if endpoint == "save_echeancier":
        return "/admin-devis/echeancier/" + values["devis_id"]
    raise AssertionError(endpoint)


class PlanFinancementViewTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        base = Path(__file__).resolve().parents[1]
        env = Environment(loader=FileSystemLoader(base / "templates"), autoescape=True)
        env.globals["url_for"] = _url_for
        cls.view = env.get_template("plan_financement.html")

    def render(self, **overrides):
        data = dict(
            prenom="Camille", nom="Exemple", email="camille@example.com",
            formation_label="APS – Agent de Prévention et de Sécurité",
            dates="Du 8 janvier au 11 février 2027 – examen le 12 février 2027",
            centre_label="Intégrale Academy Côte d’Azur", centre_address="Adresse du centre",
            centre_legal="Société test\nSiège\nVille\nRCS test\nNDA test\nCNAPS test\nQualiopi test",
            devis_num="EX-001", devis_date="14/12/2026", devis_valid_until="14/01/2027",
            devis_lignes=[
                dict(intitule="Formation\nOption incluse", quantite=1, prix_unitaire="1700 €", total="1700 €"),
                dict(intitule="Frais de dossier", quantite=1, prix_unitaire="OFFERTS", total="0 €"),
            ],
            devis_total="1700 €", cpf=1000, ft=700, reste_sans_ft=700, reste_avec_ft=0,
            echeances=[
                dict(date=datetime.date(2027, 1, 5), montant=349.5),
                dict(date="2027-02-05", montant=350.5),
            ],
        )
        return self.view.render(**{**data, **overrides})

    def test_mastheads_use_the_transparent_logo_without_round_cropping(self):
        static = Path(__file__).resolve().parents[1] / "static"
        self.assertTrue((static / "devis-logo-academy.svg").is_file())
        css = (static / "devis-academy.css").read_text(encoding="utf-8")
        self.assertNotRegex(css, r"\.logo\s*\{[^}]*(border-radius|clip-path)")
        for context in ({"readonly": True}, {"devis": {"id": "test"}}, {"example": True}):
            html = self.render(**context)
            self.assertEqual(html.count('src="/static/devis-logo-academy.svg"'), 2)

    def test_public_quote_contains_terms_and_no_editable_controls(self):
        html = self.render(readonly=True)
        self.assertNotIn("<input", html)
        self.assertNotIn("<form", html)
        self.assertNotIn("/admin-devis/", html)
        for value in ("EX-001", "14/12/2026", "14/01/2027", "examen le 12 février 2027",
                      "Adresse du centre", "NDA test", "CNAPS test", "Qualiopi test",
                      "Option incluse", "Offerts", "1 700 €", "1 000 €", "700 €",
                      "Sous réserve d’acceptation", "5 janvier 2027", "350,50 €"):
            self.assertIn(value, html)
        self.assertIn('id="download"', html)

    def test_simulation_accepts_french_dates_and_string_amounts(self):
        html = self.render(readonly=True, echeances=[{"date": "05/09/2027", "montant": "700.00"}])
        self.assertIn("5 septembre 2027", html)
        self.assertIn('class="payment-amount">700 €', html)

    def test_admin_posts_the_original_ordered_fields(self):
        html = self.render(devis={"id": "test"})
        self.assertIn('action="/admin-devis/echeancier/test"', html)
        self.assertIn('data-reste="700"', html)
        self.assertEqual(html.count('name="date[]" aria-label'), 2)
        self.assertEqual(html.count('name="montant[]" aria-label'), 2)
        for value in ("2027-01-05", "349.5", "2027-02-05", "350.5"):
            self.assertIn('value="' + value + '"', html)
        self.assertNotIn("<form", self.render(devis={"id": "test"}, readonly=True))

    def test_no_aid_or_payment_is_invented(self):
        html = self.render(ft=0, reste_avec_ft=700, echeances=[])
        self.assertNotIn("Avec l’accord de France Travail", html)
        self.assertIn("Aucun échéancier", html)
        html = self.render(ft=0, cpf=1700, reste_sans_ft=0, echeances=[dict(date="05/09/2027", montant="0.00")])
        self.assertIn("Aucun prélèvement personnel", html)
        self.assertNotIn('id="table-echeancier"', html)

    def test_example_stays_noncontractual_and_input_is_escaped(self):
        html = self.render(example=True, nom="<test>", dates="<session>")
        self.assertIn("Exemple de devis sans valeur contractuelle", html)
        self.assertNotIn("html2pdf", html)
        self.assertNotIn('id="download"', html)
        self.assertIn("&lt;TEST&gt;", html)
        self.assertIn("&lt;session&gt;", html)
