import re
from pathlib import Path
from xml.etree import ElementTree


TEMPLATE = Path(__file__).resolve().parents[1] / "templates" / "index.html"


def test_assistance_homepage_routes_visitors_to_the_right_contact():
    from app import app
    from crm_team_contacts import TEAM_CONTACTS

    client = app.test_client()
    response = client.get("/")
    assert response.status_code == 200
    source = response.get_data(as_text=True)
    assert "Qui peut" in source and "vous aider" in source
    assert "Aurélie BAYARD-CHAUSSEZ" in client.get("/poei-agent-securite-cannes").get_data(as_text=True)

    cards = re.findall(r"<article\b.*?</article>", source, re.S)
    assert len(cards) == 2
    for person_id, role, topic in (
        ("aurelie", "Responsable des BTS et chargée des relations clients", "alternance"),
        ("cassandre", "Responsable commerciale", "financement"),
    ):
        contact = next(p for p in TEAM_CONTACTS if p["id"] == person_id)
        card, = [c for c in cards if contact["name"] in c]
        assert role in card and topic in card
        for key in ("direct", "mobile"):
            number = contact[key]
            assert number in card
            assert card.count('href="tel:+33' + number[1:].replace(" ", "") + '"') == 1
        assert card.count(f'href="mailto:{contact["email"]}"') == 1
        assert card.count(f'aria-label="Appeler {contact["name"]}') == 2


def test_assistance_homepage_shows_only_the_two_local_portraits_without_decorations():
    from app import app

    client = app.test_client()
    source = client.get("/").get_data(as_text=True)
    assert "<svg" not in re.search(r"<h1>.*?</h1>", source, re.S).group()
    for person_id, name in (("aurelie", "Aurélie BAYARD-CHAUSSEZ"), ("cassandre", "Cassandre MENARD")):
        path = f"/static/images/assistance/{person_id}.svg"
        assert re.search(rf'<img src="{re.escape(path)}[^"]*"[^>]+alt="Memoji [^"]*{name}"', source)
        portrait = client.get(path)
        assert portrait.status_code == 200 and portrait.mimetype == "image/svg+xml"
        svg = ElementTree.fromstring(portrait.data)
        assert [node.tag.rsplit("}", 1)[-1] for node in svg.iter()] == ["svg", "title", "image"]
        assert svg.findtext("{*}title") == name
        assert svg.find("{*}image").get("href").startswith("data:image/webp;base64,")


def test_assistance_homepage_keeps_standard_without_online_form_or_cannes_promotion():
    source = TEMPLATE.read_text(encoding="utf-8")

    assert "04 22 47 07 68" in source
    assert 'href="tel:+33422470768"' in source
    assert 'href="mailto:ecole@integraleacademy.com"' in source
    assert 'width="80" height="80"' in source
    assert "topbar-cta" not in source
    assert "Vous hésitez sur le service à contacter" not in source
    assert "<form" not in source
    assert "Demande en ligne" not in source
    assert "toggleJustificatif" not in source
    assert "Cannes" not in source
    assert "poei_agent_securite_cannes" not in source
