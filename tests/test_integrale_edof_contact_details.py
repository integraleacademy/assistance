import subprocess
from pathlib import Path

from crm_funding_safety import merge_folder


def test_new_detail_replaces_previous_snapshot_and_survives_directory_reads():
    original = {"provider":"integrale_edof","edofDetail":{"readAt":10,"files":[{"name":"Ancien.pdf"}],"attendee":{"phoneNumber":"old"}}}
    current = {"provider":"integrale_edof","edofDetail":{"readAt":20,"files":[],"attendee":{"email":"new@example.test"}}}
    updated = merge_folder(original,current)
    assert updated["edofDetail"] == current["edofDetail"]
    assert merge_folder(updated,original)["edofDetail"] == current["edofDetail"]
    assert merge_folder(updated,{"provider":"integrale_edof","state":"accepted"})["edofDetail"] == current["edofDetail"]


def test_contact_card_uses_official_details_and_leaves_unreported_terms_unknown():
    root = Path(__file__).resolve().parents[1]
    script = r"""
const fs=require('fs'),vm=require('vm'),assert=require('node:assert/strict');
const source=fs.readFileSync('static/crm.js','utf8');
const helpers=source.slice(source.indexOf('const wedofLabels='),source.indexOf('function renderWedof(c,'));
const env={URL, C:{is_admin:false}, esc:text=>String(text)};
vm.runInNewContext(helpers+'; globalThis.card=wedofFolder;globalThis.money=wedofMoney;',env);
const card={stable_id:'123456',payload:{provider:'integrale_edof',state:'notProcessed',
  trainingActionInfo:{totalIncl:'0.0',indicativeDuration:'0.0',hoursInCenter:'0.0',hoursInCompany:'0.0'},
  attendee:{firstName:'Exemple',lastName:'Test'}}};
const summary=env.card(card,0,{mail:'crm@example.test'});
assert.doesNotMatch(summary,/0,00\s*€|0\.0 h/);
assert.match(summary,/Non renseigné par EDOF/);
assert.match(summary,/Coordonnées de la fiche CRM/);
assert.match(summary,/liste des pièces n’a pas été transmise/);
card.payload.edofDetail={readAt:1810000000,trainingActionInfo:{totalIncl:'3900,50',indicativeDuration:'70',hoursInCompany:'0'},
  attendee:{email:'officiel@example.test',phoneNumber:'0600000000'},certification:{name:'Diplôme',externalId:'RNCP99999'},
  history:[{state:'accepted',date:'2026-11-06'}],files:[{name:'Proposition.pdf'}]};
const detail=env.card(card,0,{mail:'crm@example.test'});
for(const text of ['70 h','0 h','officiel@example.test','0600000000','RNCP99999','Proposition.pdf','Accepté'])assert.ok(detail.includes(text),text);
assert.match(detail,/3.900,50.€/); assert.doesNotMatch(detail,/crm@example.test/);
assert.equal(env.money('inconnu'),'Non renseigné');
"""
    subprocess.run(["node","-e",script],cwd=root,check=True)


def test_contact_panel_renders_france_travail_labels_only_for_explicit_decisions():
    root = Path(__file__).resolve().parents[1]
    script = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('static/crm.js', 'utf8');
const panel = {};
const env = {
  URL, C: {is_admin: false}, esc: String, relativeSync: () => '',
  document: {querySelector: selector => selector === '#contactWedofPanel' ? panel : null},
};
vm.runInNewContext(source.slice(source.indexOf('const wedofLabels='), source.indexOf('const wedofContactIsCurrent=')), env);
for (const [solicitations, expected] of [
  [[{fundingType: 9, status: 'pending'}], 'En cours d’instruction'],
  [[{fundingType: 9, status: 'accepted'}], 'Accepté'],
  [[{fundingType: 9, status: 'refused'}], 'Refusé'],
  [[{fundingType: 9, status: 'cancelled'}], 'Annulé'],
  [[{fundingType: 29, status: 'refused'}], null],
  [[], null],
]) {
  const payload = {provider: 'integrale_edof', state: 'validated', trainingActionInfo: {solicitations}};
  env.renderWedof({}, {resources: [{stable_id: '123456', payload}]});
  assert.match(panel.innerHTML, /1 dossier lié/);
  assert.match(panel.innerHTML, /Dossier 123456/);
  const row = panel.innerHTML.match(/<small>Statut France Travail<\/small><strong>([^<]*)<\/strong>/);
  assert.equal(row && row[1], expected);
}
"""
    subprocess.run(["node", "-e", script], cwd=root, check=True)


def test_edof_panel_preserves_chronology_and_uses_first_folder_for_both_badges():
    root = Path(__file__).resolve().parents[1]
    script = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs'), vm = require('node:vm');
const source = fs.readFileSync('static/crm.js','utf8');
const panel = {}, badges = {};
const env = {URL, C:{is_admin:false}, esc:String, relativeSync:()=>'',
  document:{querySelector:s=>({'#contactWedofPanel':panel,'#fundingBadges':badges}[s])}};
vm.runInNewContext(source.slice(source.indexOf('const wedofLabels='),source.indexOf('const wedofContactIsCurrent=')),env);
const make = (id, time, source, state, status, latest=false) => ({
  stable_id:id, is_latest:latest, folder_date:{source,value:'2026-12-02T'+time+':00+01:00'},
  synced_at:'2026-12-06T15:00:00Z', payload:{state,
    trainingActionInfo:{solicitations:status?[{fundingType:9,status}]:[]}}
});
const resources=[make('example-current','14:24','filed','waitingAcceptation','pending',true),
  make('example-cancelled','14:20','updated','cancelled','refused'),
  make('example-training','08:00','created','inTraining','')];
const contact = {financement_ft:'OUI',statut_demande_financement_ft:'refusee'};
env.renderWedof(contact,{resources});
const cards=panel.innerHTML.split('<details class="wedof-folder ').slice(1);
assert.equal(cards.length,3);
for(let i=0;i<cards.length;i++) {
  const summary=cards[i].split('</summary>')[0];
  assert.ok(summary.includes(resources[i].stable_id));
  assert.equal(summary.includes('open>'),i===0);
  assert.ok(summary.includes(['Déposé le','Mis à jour le','Créé le'][i]));
  assert.ok(summary.includes(['14:24','14:20','08:00'][i]));
}
assert.equal(env.contactWedofStatusDetails(resources,contact).state,'ft-pending');
env.updateFundingBadges(contact,resources);
assert.match(badges.innerHTML,/Demande FT en cours d’instruction/);
assert.doesNotMatch(badges.innerHTML,/refusée/);
"""
    subprocess.run(["node", "-e", script], cwd=root, check=True)
