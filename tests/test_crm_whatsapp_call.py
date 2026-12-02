from pathlib import Path
import subprocess

import app as application


def test_calendar_and_contact_share_one_persistent_preference(tmp_path, monkeypatch):
    monkeypatch.setattr(application, "DATA_FILE", str(tmp_path / "crm.json"))
    application.app.config.update(TESTING=True, SESSION_COOKIE_SECURE=False)
    client = application.app.test_client()
    with client.session_transaction() as session:
        session["user_email"] = "clement@integraleacademy.com"
    contact = client.post("/api/crm/contacts", json={"nom": "Martin", "prenom": "Lou"}).json
    cid = contact["id"]
    source = application.load_data()
    source["crm_calendly_appointments"] = [
        {"id": key, "contact_id": cid, "invitee_name": "Lou Martin", "start_time": "2026-11-30T09:00:00Z"}
        for key in ["morning", "second"]
    ]
    application.save_data(source)
    path = f"/api/crm/contacts/{cid}"
    assert client.get(path).json["appel_whatsapp"] is False
    for value in (True, False):
        assert client.patch(path + "/appel-whatsapp", json={"appel_whatsapp": value}).json == {"appel_whatsapp": value}
        assert client.get(path).json["appel_whatsapp"] is value
        rows = client.get("/api/crm/calendly/appointments?date=2026-11-30").json["appointments"]
        assert len(rows) == 2 and all(row["contact"]["appel_whatsapp"] is value for row in rows)
    assert client.patch(path + "/appel-whatsapp", json={"appel_whatsapp": "false"}).status_code == 400
    assert client.patch("/api/crm/contacts/missing/appel-whatsapp", json={"appel_whatsapp": True}).status_code == 404


def test_cnaps_review_formats_source_dates_and_distinguishes_document_states():
    js = (Path(__file__).parents[1] / "static" / "crm.js").read_text()
    functions = js[js.index("function cnapsStatusDay("):js.index("function renderReglementaire(")]
    subprocess.run(["node", "-e", functions + """
        const assert=require('node:assert/strict'), esc=value=>value;
        const html=cnapsReviewMarkup({
          status_history:[{status:'TRANSMIS',date:'2026-11-25'},{status:'ACCEPTÉ',date:'2026-12-01'}],
          documents:[{label:'Photo',status:'non_conforme'},{label:'Identité',status:'conforme'},
                     {label:'Hébergement',status:'missing'},{label:'Domicile',status:'pending'}]
        });
        for(const term of ['25/11/2026','01/12/2026','1 / 3','Non conforme','À vérifier','1 pièce manquante'])assert.ok(html.includes(term),term);
        assert.equal(cnapsStatusDay('2026-02-31'),'Date non renseignée');
        assert.ok(cnapsReviewMarkup({status_history:[],documents:[]}).includes('Aucune pièce reçue'));
        assert.ok(cnapsReviewMarkup(null).includes('indisponibles'));
        assert.ok(cnapsReviewMarkup({status_history:[],documents:[{label:'Photo',status:'conforme'}]}).includes('Toutes les pièces reçues sont conformes'));
    """], check=True)
