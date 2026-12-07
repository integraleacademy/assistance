from pathlib import Path
import json
import subprocess

import pytest

import app as application
from candidate_scoring import calculate_candidate_integration_score


ROOT = Path(__file__).resolve().parents[1]
CRM_JS = ROOT / "static" / "crm.js"
CRM_CSS = ROOT / "static" / "crm.css"
CRM_WORKSPACE_JS = ROOT / "static" / "crm_workspace.js"


def crm_client(tmp_path, monkeypatch):
    monkeypatch.setattr(application, "DATA_FILE", str(tmp_path / "data.json"))
    application._DATA_CACHE_PAYLOAD = None
    application._DATA_CACHE_SIGNATURE = None
    application.app.config.update(TESTING=True, SESSION_COOKIE_SECURE=False)
    client = application.app.test_client()
    with client.session_transaction() as session:
        session["user_email"] = "clement@integraleacademy.com"
    return client


@pytest.mark.parametrize(("contact", "expected"), [
    ({"formation": "APS"}, 1700),
    ({"formation": "A3P"}, 4250),
    ({"formation": "Chauffeur VTC"}, 1500),
    ({"formation": "VTC"}, 1500),
    ({"formation": "DESP", "desp_type": "INITIAL"}, 4350),
    ({"formation": "DESP", "desp_type": "VAE"}, 3850),
    ({"formation": "VAE"}, 3850),
    ({"formation": "SSIAP 1"}, 1230),
])
def test_requested_sale_prices_are_used_by_the_backend(contact, expected):
    assert application._crm_default_sale_price(contact) == expected


def test_ssiap_price_is_consistent_and_legacy_defaults_are_migrated():
    score = calculate_candidate_integration_score({"formation": "SSIAP 1"})
    assert score["training_price_eur"] == 1230

    for legacy_price in ("1200",):
        contact = {"formation": "SSIAP 1", "prix_vente": legacy_price}
        assert application._crm_workspace_backfill(contact) is True
        assert contact["prix_vente"] == 1230

    without_sst = {"formation": "SSIAP 1", "prix_vente": "980", "ssiap_formule": "ssiap-1"}
    application._crm_workspace_backfill(without_sst)
    assert without_sst["prix_vente"] == "980"

    custom = {"formation": "SSIAP 1", "prix_vente": "1100"}
    application._crm_workspace_backfill(custom)
    assert custom["prix_vente"] == "1100"

    vtc = {"formation": "Chauffeur VTC", "prix_vente": "1600"}
    assert application._crm_workspace_backfill(vtc) is True
    assert vtc["prix_vente"] == 1500


def test_requested_prices_are_used_by_quotes_and_secretariat_content():
    vtc_quote = application.build_devis_context(
        "VTC", application.PLAN_FORMATIONS["VTC"], ""
    )

    assert vtc_quote["devis_total"] == "1500 €"
    assert application.get_formation_tarif(
        "SSIAP", {"ssiap_secourisme_valide": "OUI"}
    ) == 1230
    assert application.get_formation_tarif(
        "SSIAP", {"ssiap_secourisme_valide": "NON"}
    ) == 1230
    assert application.SECRETARIAT_FORMATIONS["SSIAP"]["price"] == "980 € seul · 1 230 € avec SST"
    assert application.SECRETARIAT_FORMATIONS["SSIAP3"]["price"] == "3 900 € TTC"
    assert application.SECRETARIAT_FORMATIONS["VTC"]["price"] == "1 500 € TTC"


def test_training_changes_refresh_the_default_sale_price_without_overwriting_custom_prices(
        tmp_path, monkeypatch):
    client = crm_client(tmp_path, monkeypatch)
    contact = client.post(
        "/api/crm/contacts", json={"prenom": "Lina", "formation": "APS"}
    ).get_json()
    assert contact["prix_vente"] == 1700

    vtc = client.patch(
        f"/api/crm/contacts/{contact['id']}",
        json={"formation": "Chauffeur VTC"},
    ).get_json()
    assert vtc["prix_vente"] == "1500"

    custom = client.patch(
        f"/api/crm/contacts/{contact['id']}", json={"prix_vente": "1400"}
    ).get_json()
    assert custom["prix_vente"] == "1400"

    a3p = client.patch(
        f"/api/crm/contacts/{contact['id']}", json={"formation": "A3P"}
    ).get_json()
    assert a3p["prix_vente"] == "1400"


def test_requested_sale_prices_are_used_by_the_contact_form():
    javascript = CRM_JS.read_text(encoding="utf-8")
    helper = javascript[
        javascript.index("const CRM_SALE_PRICES"):javascript.index(
            "const calendlyAppointmentCutoff"
        )
    ]
    config = {"fee_grids": application.CRM_FEE_GRIDS, "fee_year": application.PUBLIC_FEE_YEAR}
    script = "const C=" + json.dumps(config) + ";\n" + helper + r"""
if(crmSalePriceFor('A3P','','Du 9 décembre au 15 janvier 2027')!==4200)throw new Error('Session à cheval');
const cases=[
 ['APS','',1700],['A3P','',4250],['Chauffeur VTC','',1500],
 ['VTC','',1500],['DESP','INITIAL',4350],['DESP','VAE',3850],
 ['VAE','',3850],['SSIAP 1','',1230]
];
for(const [formation,despType,expected] of cases){
 const actual=crmSalePriceFor(formation,despType);
 if(actual!==expected)throw new Error(`${formation}/${despType}: ${actual}`);
}
console.log('CRM sale prices: OK');
"""
    completed = subprocess.run(
        ["node", "-e", script],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )

    assert "CRM sale prices: OK" in completed.stdout
    assert "form.prix_vente.value=String(nextDefault)" in javascript


def test_2027_fee_banner_follows_the_original_creation_time():
    source = CRM_JS.read_text(encoding="utf-8")
    banner = source[source.index("const CRM_FEE_2027_START"):source.index("function contactHeaderBadges")]
    assert '<div class="contact-head">\n    ${contactFeeBanner(c)}' in source
    script = banner + """
const assert = require('node:assert/strict');
const crmIcon = () => '';
const label = 'Application du tarif 2027';
for (const zone of ['Europe/Paris', 'America/Montreal']) {
  process.env.TZ = zone;
  for (const created_at of [undefined, null, '', 'inconnue', '2026-12-07',
                            '2026-12-07T10:22:51.999+01:00', '2026-12-07T10:22:51']) {
    assert.equal(contactFeeBanner({created_at, updated_at: '2027-01-01T10:00:00Z'}), '');
  }
  for (const created_at of ['2026-12-07T10:22:52+01:00', '2026-12-07T09:22:52Z',
                            '2026-12-07 10:22:52', '2027-01-01T10:00:00+01:00']) {
    assert.ok(contactFeeBanner({created_at}).includes(label));
  }
}
"""
    subprocess.run(["node", "-e", script], cwd=ROOT, check=True, capture_output=True, text=True)


def test_contact_identity_is_edited_in_the_header_without_a_duplicate_block():
    javascript = CRM_JS.read_text(encoding="utf-8")
    stylesheet = CRM_CSS.read_text(encoding="utf-8")

    assert "function contactHeaderEditor(c,last)" in javascript
    assert 'form="contactForm" data-header-contact-field name="${name}"' in javascript
    for marker in (
        "input('prenom','Prénom','text'",
        "input('nom','Nom','text'",
        "coordinate('telephone','Téléphone','tel'",
        "coordinate('mail','E-mail','email'",
    ):
        assert marker in javascript
    assert 'data-copy-field="${name}"' in javascript
    assert "headerContactEditor.oninput=handleContactInput" in javascript
    assert 'class="form-section section-user"' not in javascript
    assert ".contact-header-editor input{" in stylesheet


def test_next_phone_appointment_is_displayed_beside_the_next_action():
    javascript = CRM_JS.read_text(encoding="utf-8")
    stylesheet = CRM_CSS.read_text(encoding="utf-8")

    header = javascript[javascript.index('page.innerHTML=`${contactBackLink'):]
    assert header.index('class="contact-next-row"') < header.index(
        "${contactTimelines(c)}"
    )
    next_row = header[header.index('class="contact-next-row"'):header.index(
        "${contactTimelines(c)}"
    )]
    assert next_row.index('class="next-action"') < next_row.index(
        "PROCHAIN RDV TÉLÉPHONIQUE"
    )
    assert "function nextTelephoneAppointment(c,now=Date.now())" in javascript
    assert "if(contact)renderContactAppointmentSummary(contact)" in javascript
    summary = javascript.split("function renderContactAppointmentSummary(c){", 1)[1].split("\n}", 1)[0]
    assert "renderContactNextTelephoneAppointment(c)" in summary
    assert ".contact-next-row{grid-column:2/-1;display:grid" in stylesheet

    calendly_helpers = javascript[
        javascript.index("const CALENDLY_APPOINTMENT_PAST_DELAY_MS"):javascript.index(
            "const calendlyAppointmentIsPast"
        )
    ] + javascript[
        javascript.index("function isTelephoneAppointment"):javascript.index(
            "function telephoneAppointmentLabel"
        )
    ]
    script = r"""
let crmAppointments=[];
const window={};
""" + (ROOT / "static/crm_appointment_state.js").read_text(encoding="utf-8") + calendly_helpers + r"""
const now=Date.parse('2026-09-01T08:00:00Z');
crmAppointments=[
 {id:'video',contact_id:'contact-1',name:'Visio',start_time:'2026-09-01T09:00:00Z',status:'active'},
 {id:'past',contact_id:'contact-1',name:'Appel passé',start_time:'2026-09-01T07:59:00Z',status:'active'},
 {id:'done',contact_id:'contact-1',name:'Appel terminé',start_time:'2026-09-01T08:30:00Z',status:'active',response_status:'answered'},
 {id:'other',contact_id:'contact-2',name:'Appel découverte',start_time:'2026-09-01T08:45:00Z',status:'active'},
 {id:'phone',contact_id:'contact-1',name:'Appel découverte',start_time:'2026-09-01T10:00:00Z',status:'active'},
];
if(!isTelephoneAppointment({location:'outbound_call'}))throw new Error('String phone location not detected');
if(!isTelephoneAppointment({name:'RDV téléphonique'}))throw new Error('French phone event not detected');
if(nextTelephoneAppointment({id:'contact-1'},now)?.id!=='phone')throw new Error('Wrong next phone appointment');
console.log('CRM next phone appointment: OK');
"""
    completed = subprocess.run(
        ["node", "-e", script], cwd=ROOT, check=True, capture_output=True, text=True
    )
    assert "CRM next phone appointment: OK" in completed.stdout


def test_tracking_and_activity_panels_use_the_requested_default_layout():
    javascript = CRM_JS.read_text(encoding="utf-8")
    workspace = CRM_WORKSPACE_JS.read_text(encoding="utf-8")

    assert (
        '<details class="card form-section section-activity tracking-details">'
        '<summary>'
    ) in javascript
    assert '<label>Coût estimé (€)</label>' not in workspace
    assert "let activityExpanded=false,activityFilter='all'" in javascript
    filters = javascript[javascript.index("const activityFilterDefinitions=["):]
    assert filters.index("{key:'all',label:'Tout'") < filters.index(
        "{key:'appel',label:'Appels consignés'"
    )
    assert (
        'class="publications-card activity-publications-panel" '
        'id="activityPublicationsPanel" hidden'
    ) in javascript
    assert "activityPublicationsPanel.hidden=!showPublications" in javascript


def test_training_place_dates_and_cpf_tier_offer_explicit_choices():
    javascript = CRM_JS.read_text(encoding="utf-8")

    assert "emptyLocation=metaLocation?'':'À déterminer'" in javascript
    assert "esc(metaLocation||'À déterminer')" in javascript
    assert (
        'form.dates_formation.innerHTML=`<option value="À déterminer">'
        'À déterminer</option>'
    ) in javascript
    assert 'return`<select name="cpf_palier">' in javascript
    for tier in (
        "0 à 1 000 €",
        "1 000 à 2 000 €",
        "2 000 à 3 000 €",
        "3 000 à 4 000 €",
        "Plus de 4 000 €",
    ):
        assert tier in javascript


def test_meta_answers_are_visible_and_distinct_from_financial_confirmations():
    source = CRM_JS.read_text(encoding="utf-8")
    helpers = source[source.index("function metaFieldPlaceholder("):source.index("function selectField(")]
    escape = "\n".join(line for line in source.splitlines() if line.startswith(("const escapeHtml=", "const esc=")))
    script = escape + helpers + r"""
const assert=require('node:assert/strict');
global.window=global;
require('./static/crm_workspace.js');
const answers={lieu:'',desp_type:'je souhaite être conseillé.',financement_ft:'faire le point.',financement_perso_possible:'examiner le <devis>.'};
const c={formation:'DESP',lieu:'À déterminer',cpf:'NON',meta_source:{formation:'DESP',field_answers:answers}};
assert.equal(metaFieldPlaceholder(c,'lieu'),'Aucun lieu communiqué dans Meta');
assert.equal(metaFieldPlaceholder(c,'desp_type'),'Meta · Je souhaite être conseillé.');
assert.equal(metaFieldPlaceholder(c,'desp_type','APS'),'');
const html=selectHtml('financement_perso_possible','Paiement personnel',c);
assert.match(html,/Meta · Examiner le &lt;devis&gt;\./);
assert(!html.includes('checked'));
assert(selectHtml('financement_ft','France Travail',{...c,financement_ft:'NON'}).includes('value="NON" checked'));
const fields=Object.fromEntries(CRMWorkspace.contactCompletenessDetails(c).requirements.map(item=>[item.key,item.complete]));
assert.equal(fields.lieu,false);
for(const key of ['desp_type','financement_ft','financement_perso_possible'])assert.equal(fields[key],true);
assert(!('statut_demande_financement_ft' in fields));
assert.equal(metaFieldPlaceholder({formation:'DESP'},'lieu'),'');
"""
    subprocess.run(["node", "-e", script], cwd=ROOT, capture_output=True, text=True, check=True)


def test_personal_funding_question_is_hidden_when_cpf_covers_training():
    javascript = CRM_JS.read_text(encoding="utf-8")

    assert 'data-show="personal-financing"' in javascript
    assert (
        "cpfCoversTraining=yes('cpf')&&Number.isFinite(cpfAmount)&&"
        "trainingPrice!==null&&cpfAmount>=trainingPrice"
    ) in javascript
    assert (
        "document.querySelector('[data-show=personal-financing]')?.classList."
        "toggle('hidden',cpfCoversTraining)"
    ) in javascript


def test_booking_lookup_renders_the_new_status_count_and_date_in_the_open_sheet():
    source = CRM_JS.read_text(encoding="utf-8")
    renderers = source[source.index("function renderContactPrimaryStatus("):source.index("function replaceContactAppointments(")]
    lookup = source[source.index("let calendlyLookupRevision="):source.index("async function setupCalendly(")]
    script = r"""
const assert=require('node:assert/strict');
const C={}, S=['Nouveaux','RDV programmé'], location={search:'?fiche=one'};
const contact={id:'one',statut:'Nouveaux'}, badgeEl={}, counter={}, steps=S.map(label=>({
  dataset:{primaryStep:label},classList:{toggle(key,value){this[key]=value;}}
}));
const document={querySelectorAll:()=>steps,querySelector:key=>({
  '.contact-header-statuses .badge':badgeEl,'.contact-activity-summary':counter
})[key]||null};
const badge=s=>s, contactHeaderActivitySummary=c=>c.count;
const renderContactNextTelephoneAppointment=c=>{dateShown=c.date;};
const mergeContactInStore=(id,data)=>Object.assign(contact,data);
const replaceContactAppointments=(id,rows)=>{
  contact.count=rows.length;contact.date=rows[0]?.start_time;
  renderContactAppointmentSummary(contact);
};
const updateVisibleAppointmentData=()=>{}, renderCalendlyAppointments=()=>{};
let activeCalendlyContactId='',dateShown;
const pending=[];
const api=()=>new Promise(resolve=>pending.push(resolve));
""" + renderers + lookup + r"""
(async()=>{
  const stale=loadCalendlyAppointments(contact), latest=loadCalendlyAppointments(contact);
  pending[1]({contact_status:'RDV programmé',appointments:[{start_time:'2099-01-02'}]});
  await latest;
  pending[0]({contact_status:'Nouveaux',appointments:[]});
  await stale;
  assert.equal(badgeEl.outerHTML,'RDV programmé');
  assert.equal(steps[1].classList.current,true);
  assert.equal(steps[0].classList.done,true);
  assert.equal(counter.outerHTML,1);
  assert.equal(dateShown,'2099-01-02');
})().catch(e=>{console.error(e);process.exitCode=1;});
"""
    subprocess.run(["node", "-e", script], check=True, capture_output=True, text=True)


def test_session_year_and_agreed_price_drive_crm_and_financing():
    for label, amount in [("Du 9 décembre au 15 janvier 2027", 4200), ("2027-01-19", 4250)]:
        contact = {"formation": "A3P", "dates_formation": label}
        assert application._crm_default_sale_price(contact) == amount
        assert calculate_candidate_integration_score(contact)["training_price_eur"] == amount
    for agreed in (4000, 0):
        contact = {"formation": "A3P", "dates_formation": "2027-01-19", "prix_vente": agreed}
        application._crm_workspace_backfill(contact)
        assert contact["prix_vente"] == agreed
        assert calculate_candidate_integration_score(contact)["training_price_eur"] == agreed
