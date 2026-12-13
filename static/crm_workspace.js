(function(){
'use strict';
const state={view:'kanban',selected:new Set(),filters:{},calendarView:'week',calendarTab:'agenda',calendarDate:new Date(),activityTab:'all',directionPeriod:'year'};
const normalize=value=>String(value||'').normalize('NFD').replace(/[\u0300-\u036f]/g,'').toLowerCase().trim();
const dateValue=value=>{const date=new Date(value);return Number.isNaN(date.getTime())?null:date};
const dayKey=value=>{const date=value instanceof Date?value:dateValue(value);return date?`${date.getFullYear()}-${String(date.getMonth()+1).padStart(2,'0')}-${String(date.getDate()).padStart(2,'0')}`:''};
const money=value=>new Intl.NumberFormat('fr-FR',{style:'currency',currency:'EUR',maximumFractionDigits:0}).format(Number(value)||0);
const daysSince=value=>{const date=dateValue(value);return date?Math.max(0,Math.floor((Date.now()-date.getTime())/86400000)):0};
const teamName=(contact,C)=>contact.commercial||C.first_name||'Non assigné';
const lastActivity=contact=>(contact.activities||[]).filter(item=>item.date).sort((a,b)=>new Date(b.date)-new Date(a.date))[0];
const hasValue=value=>value!==null&&value!==undefined&&String(value).trim()!=='';
const isYes=value=>normalize(value)==='oui';
function contactCompletenessDetails(contact){
 const requirements=[];
 const require=(key,label,complete=hasValue(contact[key]))=>requirements.push({key,label,complete:Boolean(complete)});
 const metaAnswers=contact.meta_source?.formation===contact.formation?contact.meta_source?.field_answers:null;
 // Une réponse peut documenter une hésitation sans confirmer un centre ou un financement.
 const answered=key=>hasValue(metaAnswers?.[key]);
 require('prenom','Prénom');
 require('nom','Nom');
 require('telephone','Téléphone');
 require('mail','E-mail');
 require('formation','Formation souhaitée');
 require('lieu','Lieu',answered('lieu')||(hasValue(contact.lieu)&&normalize(contact.lieu)!=='a determiner'));
 require('dates_formation','Dates souhaitées',hasValue(contact.dates_formation)&&normalize(contact.dates_formation)!=='a determiner');
 require('origine','Origine');
 if(normalize(contact.formation)==='desp')require('desp_type','Parcours DESP',hasValue(contact.desp_type)||answered('desp_type'));
 require('cpf','Compte CPF');
 const cpfDeclared=hasValue(contact.cpf_montant)||hasValue(contact.cpf_palier);
 if(isYes(contact.cpf))require('cpf_montant','Montant ou palier CPF',cpfDeclared);
 const cpfExact=Number(String(contact.cpf_montant||'').replace(',','.'))||0;
 const cpfRoute=(isYes(contact.cpf)||cpfDeclared)&&(cpfExact>0||hasValue(contact.cpf_palier));
 if(cpfRoute)require('identite_creation','Création de l’identité numérique');
 if(cpfRoute&&isYes(contact.identite_creation))require('identite_ok','Identité numérique fonctionnelle');
 require('financement_ft','Projet de financement France Travail',hasValue(contact.financement_ft)||answered('financement_ft'));
 const rawFtStatus=normalize(contact.statut_demande_financement_ft).replace(/\s+/g,'_');
 const ftStatus=rawFtStatus==='non_demandee'?'aucune_demande':rawFtStatus;
 const ftRelevant=isYes(contact.financement_ft);
 if(ftRelevant)require('statut_demande_financement_ft','Statut de la demande France Travail');
 if(ftRelevant&&ftStatus==='acceptee')require('montant_accorde_ft','Montant accordé par France Travail');
 if(isYes(contact.financement_ft)&&(!ftStatus||['aucune_demande','a_preparer'].includes(ftStatus)))require('inscrit_ft','Inscription France Travail');
 const unsecured=contact.integration_score?.unsecured_amount_eur;
 const personalRequired=unsecured!=null
  ? Number(unsecured)>0
  : normalize(contact.cpf)==='non';
 if(personalRequired)require('financement_perso_possible','Capacité de financement personnel',hasValue(contact.financement_perso_possible)||hasValue(contact.refus_ft_perso)||answered('financement_perso_possible'));
 if(contact.integration_score?.personal_remainder_applicable===true)require('reste_a_charge_perso','Financement personnel du reste à charge');
 if(['aps','a3p'].includes(normalize(contact.formation))){
  require('carte_pro','Carte professionnelle');
  if(normalize(contact.carte_pro)==='non'){
   require('titre_sejour','Titre de séjour');
   if(isYes(contact.titre_sejour))require('titre_sejour_cnaps','Situation du titre de séjour');
   require('garde_vue','Garde à vue ou prise d’empreintes');
   require('antecedents','Antécédents judiciaires');
   require('compte_cnaps','Compte CNAPS');
   if(isYes(contact.compte_cnaps))require('integration_dracar','Intégration DRACAR');
  }
 }
 const missing=requirements.filter(item=>!item.complete);
 const completed=requirements.length-missing.length;
 return{percent:Math.round(completed/requirements.length*100),completed,total:requirements.length,missing:missing.map(item=>item.label),requirements};
}
const contactCompleteness=contact=>contactCompletenessDetails(contact).percent;
const hasContact=contact=>(contact.activities||[]).some(item=>['appel','email','sms'].includes(item.kind));
const isOverdue=contact=>contact.relance_date&&new Date(`${contact.relance_date}T23:59:59`)<new Date();
function priority(contact){let score=0;if(!hasContact(contact))score+=35;if(isOverdue(contact))score+=30;score+=Math.min(20,daysSince(lastActivity(contact)?.date||contact.created_at));if(contactCompleteness(contact)<60)score+=5;return Math.min(100,score)}
function duplicateMap(contacts){const map=new Map();contacts.forEach(contact=>{const keys=[normalize(contact.mail),String(contact.telephone||'').replace(/\D/g,''),normalize(`${contact.prenom} ${contact.nom}`)].filter(value=>value.length>3);keys.forEach(key=>map.set(key,[...(map.get(key)||[]),contact.id]))});const duplicates=new Map();map.forEach(ids=>{if(ids.length>1)ids.forEach(id=>duplicates.set(id,[...new Set([...(duplicates.get(id)||[]),...ids.filter(other=>other!==id)])]))});return duplicates}
const workspaceOriginOptions=['META','Google Ads','Google','Site internet','Bouche à oreilles','Mon Compte Formation','Secrétariat','Simulateur VAE','Calendly','Autre'];
const workspaceLeadOriginOptions=[...workspaceOriginOptions.slice(0,-1),'Pistes abandonnées','Autre'];
function sourceLabel(contact){return canonicalCrmOrigin(contact)}
function sourceLabels(contact){return[sourceLabel(contact)]}
function reminderOriginMatches(contact,selectedOrigin,excludeMeta){const label=sourceLabel(contact);return(!selectedOrigin||label===selectedOrigin)&&(!excludeMeta||label!=='META')}
function leadOriginMatches(contact,excludeMeta){return!excludeMeta||sourceLabel(contact)!=='META'}
function nextAction(contact){if(contact.archived_at)return'Fiche archivée';const manual=String(contact.prochaine_action_manuelle||'').trim();if(manual)return manual;if(contact.statut==='Disqualifié')return contact.reactivation_date?`Réactivation prévue le ${new Date(contact.reactivation_date+'T12:00:00').toLocaleDateString('fr-FR')}`:'Aucune réactivation planifiée';if(isOverdue(contact))return`Relance en retard depuis le ${new Date(contact.relance_date+'T12:00:00').toLocaleDateString('fr-FR')}`;if(contact.relance_date)return`Relance prévue le ${new Date(contact.relance_date+'T12:00:00').toLocaleDateString('fr-FR')}`;if(!contact.telephone&&!contact.mail)return'Compléter les coordonnées';if(!hasContact(contact))return'Contacter cette nouvelle piste';if(!contact.formation||!contact.lieu)return'Compléter le projet de formation';if(contact.statut==='Converti')return'Suivre le dossier d’inscription';return'Programmer la prochaine action'}
function filterOptions(values,current,label,esc){return`<option value="">${esc(label)}</option>${[...new Set(values.filter(Boolean))].sort((a,b)=>String(a).localeCompare(String(b),'fr')).map(value=>`<option value="${esc(value)}" ${current===value?'selected':''}>${esc(value)}</option>`).join('')}`}
function filteredContacts(type,ctx,duplicates=duplicateMap(ctx.contacts)){const filters=state.filters[type]||{},q=normalize(filters.q),flagRank={green:0,'':1,red:2};return ctx.contacts.filter(contact=>{if(type==='pistes'&&['Converti','Disqualifié'].includes(contact.statut))return false;if(type==='inscrits'&&contact.statut!=='Converti')return false;if(type==='disqualifies'&&contact.statut!=='Disqualifié')return false;if(!filters.archived&&contact.archived_at)return false;if(filters.archived==='only'&&!contact.archived_at)return false;if(filters.formation&&contact.formation!==filters.formation)return false;if(filters.lieu&&contact.lieu!==filters.lieu)return false;if(filters.origin&&sourceLabel(contact)!==filters.origin)return false;if(type==='pistes'&&!leadOriginMatches(contact,filters.excludeMeta))return false;if(filters.commercial&&teamName(contact,ctx.C)!==filters.commercial)return false;if(filters.flag==='none'&&(contact.qualification_flag||''))return false;if(['green','red'].includes(filters.flag)&&contact.qualification_flag!==filters.flag)return false;if(filters.priority==='high'&&priority(contact)<50)return false;if(filters.priority==='stale'&&daysSince(lastActivity(contact)?.date||contact.created_at)<3)return false;if(filters.priority==='duplicate'&&!duplicates.has(contact.id))return false;if(q&&!normalize(`${contact.prenom} ${contact.nom} ${contact.mail} ${contact.telephone} ${contact.formation} ${contact.commentaires}`).includes(q))return false;return true}).sort((a,b)=>filters.sort==='flag'?(flagRank[a.qualification_flag||'']-flagRank[b.qualification_flag||'']||priority(b)-priority(a)||new Date(b.created_at)-new Date(a.created_at)):(priority(b)-priority(a)||new Date(b.created_at)-new Date(a.created_at)))}
function listToolbar(type,ctx){const f=state.filters[type]||{},origins=[...workspaceLeadOriginOptions,...ctx.contacts.map(sourceLabel)],commercials=ctx.contacts.map(c=>teamName(c,ctx.C));return`<section class="workspace-toolbar"><div class="workspace-search"><span>⌕</span><input id="workspaceSearch" value="${ctx.esc(f.q||'')}" placeholder="Rechercher nom, e-mail, téléphone…"></div><select id="workspaceFormation">${filterOptions(ctx.contacts.map(c=>c.formation),f.formation,'Toutes les formations',ctx.esc)}</select><select id="workspaceLocation">${filterOptions(ctx.contacts.map(c=>c.lieu),f.lieu,'Tous les lieux',ctx.esc)}</select><select id="workspaceOrigin">${filterOptions(origins,f.origin,'Toutes les origines principales',ctx.esc)}</select>${type==='pistes'?`<label class="reminder-origin-exclusion"><input type="checkbox" id="workspaceExcludeMeta" ${f.excludeMeta?'checked':''}> Exclure META</label>`:''}<select id="workspaceCommercial">${filterOptions(commercials,f.commercial,'Tous les commerciaux',ctx.esc)}</select><select id="workspaceFlag"><option value="">Tous les flags</option><option value="green" ${f.flag==='green'?'selected':''}>Green Flag</option><option value="none" ${f.flag==='none'?'selected':''}>Sans flag</option><option value="red" ${f.flag==='red'?'selected':''}>Red Flag</option></select><select id="workspaceSort"><option value="priority" ${f.sort!=='flag'?'selected':''}>Tri par priorité</option><option value="flag" ${f.sort==='flag'?'selected':''}>Tri Green → aucun → Red</option></select><select id="workspacePriority"><option value="">Toutes les priorités</option><option value="high" ${f.priority==='high'?'selected':''}>Priorité élevée</option><option value="stale" ${f.priority==='stale'?'selected':''}>Sans contact récent</option><option value="duplicate" ${f.priority==='duplicate'?'selected':''}>Doublons détectés</option></select><select id="workspaceArchive"><option value="" ${!f.archived?'selected':''}>Fiches actives</option><option value="all" ${f.archived==='all'?'selected':''}>Actives et archivées</option><option value="only" ${f.archived==='only'?'selected':''}>Archives uniquement</option></select><button class="btn" id="saveWorkspaceFilter">☆ Enregistrer le filtre</button>${type==='pistes'?`<div class="workspace-view-toggle"><button data-workspace-view="kanban" class="${state.view==='kanban'?'active':''}">Kanban</button><button data-workspace-view="table" class="${state.view==='table'?'active':''}">Tableau</button></div>`:''}</section><div class="workspace-saved" id="workspaceSavedFilters"></div><div class="workspace-bulk" id="workspaceBulk" hidden><b><span id="workspaceSelectedCount">0</span> sélectionnée(s)</b><select id="workspaceBulkAction"><option value="">Choisir une action…</option><optgroup label="Statut">${ctx.S.map(status=>`<option value="status::${ctx.esc(status)}">${ctx.esc(status)}</option>`).join('')}</optgroup><optgroup label="Affecter">${ctx.C.team.map(member=>`<option value="commercial::${ctx.esc(member.first_name)}">${ctx.esc(member.name)}</option>`).join('')}</optgroup><option value="relance">Planifier une relance</option><option value="disqualify">Disqualifier avec un motif</option><option value="archive">Archiver</option><option value="restore">Restaurer</option></select><button class="btn blue" id="workspaceApplyBulk">Appliquer</button><button class="btn" id="workspaceClearSelection">Annuler</button></div>`}
function priorityBadge(contact){const value=priority(contact),tone=value>=60?'danger':value>=35?'warning':'normal';return`<span class="workspace-priority ${tone}">${value>=60?'Urgent':value>=35?'À suivre':'Normal'} · ${value}</span>`}
function appointmentCountsByContact(ctx){const counts=new Map();(ctx.appointments()||[]).forEach(appointment=>{const id=String(appointment.contact_id||''),status=normalize(appointment.status||'active');if(!id||!appointment.start_time||['canceled','cancelled'].includes(status))return;counts.set(id,(counts.get(id)||0)+1)});return counts}
function contactActivityCounts(contact,appointmentCount=0){const stored=contact.activity_counts||{},full=!contact._summary,activities=Array.isArray(contact.activities)?contact.activities:[],relances=Array.isArray(contact.relances)?contact.relances:[],count=value=>{const number=Number(value);return Number.isFinite(number)?Math.max(0,Math.trunc(number)):0},countedRelances=new Set(['scheduled','answered','no_answer']);return{appointments:Math.max(count(stored.appointments),count(appointmentCount)),relances:full?relances.filter(item=>item&&item.scheduled_date&&countedRelances.has(normalize(item.status||'scheduled'))).length:count(stored.relances),emails:full?activities.filter(item=>normalize(item?.kind)==='email').length:count(stored.emails),sms:full?activities.filter(item=>normalize(item?.kind)==='sms').length:count(stored.sms)}}
function contactActivityBadges(contact,appointmentCount=0){const counts=contactActivityCounts(contact,appointmentCount),badges=[['appointments','rdv','RDV téléphonique'],['relances','relance','relance'],['emails','mail','mail'],['sms','sms','SMS']].filter(([key])=>counts[key]>0);if(!badges.length)return'<span class="workspace-activity-empty">Aucune activité</span>';return`<div class="workspace-activity-tags">${badges.map(([key,tone,label])=>`<span class="workspace-activity-tag ${tone}"><strong>${counts[key]}</strong> ${label}${counts[key]>1&&key!=='sms'?'s':''}</span>`).join('')}</div>`}
function originTone(label){const normalized=normalize(label);return label==='META'?'meta':normalized==='google ads'?'google-ads':normalized==='site internet'?'site':normalized.includes('compte formation')?'cpf':'other'}
function originBadge(contact,ctx){const label=sourceLabel(contact);return`<span class="workspace-origin-group" aria-label="Origine principale de la piste"><span class="workspace-origin-badge ${originTone(label)} primary"><small>Principale</small>${ctx.esc(label)}</span></span>`}
function contactFlagBadge(contact,variant=''){const flag=contact.qualification_flag||'';if(!['green','red'].includes(flag))return'';const label=flag==='green'?'Green Flag':'Red Flag',modifier=variant?` is-${variant}`:'';return`<span class="contact-flag-badge ${flag}${modifier}" role="img" aria-label="${label}" title="${label}"><svg class="contact-flag-icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path d="M5 3v18M6 4h11l-2.5 4L17 12H6z"/></svg><span class="contact-flag-label">${label}</span></span>`}

function kanbanCard(contact,ctx,duplicates){const last=lastActivity(contact);return`<article class="pipeline-card" draggable="true" data-contact-id="${contact.id}"><label class="workspace-check"><input type="checkbox" data-select-contact="${contact.id}" ${state.selected.has(contact.id)?'checked':''}><span></span></label><button class="pipeline-card-open" type="button"><header><span class="avatar">${ctx.initials(contact)}</span><div><b>${ctx.esc(ctx.displayName(contact))}</b>${contactFlagBadge(contact)}<small>${ctx.esc(contact.formation||'Formation à définir')} · ${ctx.esc(contact.lieu||'Lieu à définir')}</small></div></header><div class="pipeline-card-tags"><span class="source ${sourceLabel(contact)==='META'?'meta':''}">${ctx.esc(sourceLabel(contact))}</span>${priorityBadge(contact)}${duplicates.has(contact.id)?'<span class="duplicate">Doublon</span>':''}</div><p>${ctx.esc(nextAction(contact))}</p><footer><span>${ctx.esc(teamName(contact,ctx.C))}</span><time>${last?ctx.fmt(last.date):`Créée il y a ${daysSince(contact.created_at)} j`}</time></footer></button></article>`}
function tableHead(type){if(type==='inscrits')return'<th>CONTACT</th><th>SESSION / CENTRE</th><th>FINANCEMENT</th><th>Intégrale EDOF / DOSSIER</th><th>CA IDENTIFIÉ</th><th>ACTION</th>';if(type==='disqualifies')return'<th>CONTACT</th><th>MOTIF</th><th>ORIGINE</th><th>RÉACTIVATION</th><th>COMMERCIAL</th><th>ACTION</th>';if(type==='contacts')return'<th>CONTACT</th><th>ORIGINE</th><th>ACTIVITÉS</th><th>PROJET</th><th>PRIORITÉ</th><th>PROCHAINE ACTION</th><th>COMPLÉTUDE</th>';return'<th>CONTACT</th><th>PROJET</th><th>ORIGINE</th><th>ACTIVITÉS</th><th>PRIORITÉ</th><th>PROCHAINE ACTION</th><th>COMPLÉTUDE</th>'}
function tableRow(contact,type,ctx,duplicates,appointmentCount=0){let cells;if(type==='inscrits')cells=`<td><b>${ctx.esc(ctx.displayName(contact))}</b>${contactFlagBadge(contact)}<small>${ctx.esc(contact.mail||contact.telephone||'Coordonnées manquantes')}</small></td><td><b>${ctx.esc(contact.dates_formation||'Session non affectée')}</b><small>${ctx.esc(contact.formation||'—')} · ${ctx.esc(contact.lieu||'Centre non renseigné')}</small></td><td>${ctx.esc(contact.statut_demande_financement_ft||contact.cpf||'Non renseigné')}</td><td>${contact.wedof_status?ctx.esc(contact.wedof_status):'Ouvrir la fiche pour le suivi'}</td><td><b>${money(contact.prix_vente)}</b></td><td><button class="btn" data-open-contact="${contact.id}">Ouvrir</button></td>`;else if(type==='disqualifies')cells=`<td><b>${ctx.esc(ctx.displayName(contact))}</b>${contactFlagBadge(contact)}<small>${ctx.esc(contact.formation||'Formation non renseignée')}</small></td><td><b>${ctx.esc(contact.disqualification_reason||'Motif à compléter')}</b><small>${ctx.esc(contact.disqualification_detail||'')}</small></td><td>${ctx.esc(sourceLabel(contact))}</td><td>${contact.reactivation_date?new Date(contact.reactivation_date+'T12:00:00').toLocaleDateString('fr-FR'):'Non planifiée'}</td><td>${ctx.esc(teamName(contact,ctx.C))}</td><td><button class="btn blue" data-reactivate="${contact.id}">Réactiver</button></td>`;else if(type==='contacts')cells=`<td><b>${ctx.esc(ctx.displayName(contact))}</b>${contactFlagBadge(contact)}<small>${ctx.esc(contact.mail||contact.telephone||'Coordonnées manquantes')}${duplicates.has(contact.id)?' · Doublon détecté':''}</small></td><td>${originBadge(contact,ctx)}</td><td>${contactActivityBadges(contact,appointmentCount)}</td><td><b>${ctx.esc(contact.formation||'À définir')}</b><small>${ctx.esc(contact.lieu||'Lieu à définir')}</small></td><td>${priorityBadge(contact)}</td><td>${ctx.esc(nextAction(contact))}</td><td><div class="workspace-completeness"><i style="width:${contactCompleteness(contact)}%"></i></div><small>${contactCompleteness(contact)} %</small></td>`;else cells=`<td><b>${ctx.esc(ctx.displayName(contact))}</b>${contactFlagBadge(contact)}<small>${ctx.esc(contact.mail||contact.telephone||'Coordonnées manquantes')}${duplicates.has(contact.id)?' · Doublon détecté':''}</small></td><td><b>${ctx.esc(contact.formation||'À définir')}</b><small>${ctx.esc(contact.lieu||'Lieu à définir')}</small></td><td>${originBadge(contact,ctx)}</td><td>${contactActivityBadges(contact,appointmentCount)}</td><td>${priorityBadge(contact)}</td><td>${ctx.esc(nextAction(contact))}</td><td><div class="workspace-completeness"><i style="width:${contactCompleteness(contact)}%"></i></div><small>${contactCompleteness(contact)} %</small></td>`;return`<tr data-contact-row="${contact.id}" class="${contact.archived_at?'archived':''}"><td class="workspace-select-cell"><input type="checkbox" data-select-contact="${contact.id}" ${state.selected.has(contact.id)?'checked':''}></td>${cells}</tr>`}
function listPage(type,ctx){const titles={pistes:['PIPELINE COMMERCIAL','Pistes','Priorisez les opportunités et faites avancer chaque dossier.'],inscrits:['SUIVI OPÉRATIONNEL','Inscrits','Sessions, financements et dossiers des candidats convertis.'],disqualifies:['ANALYSE DES PERTES','Disqualifiés','Comprenez les motifs de perte et programmez les réactivations.'],contacts:['BASE CLIENTS','Contacts','Une base complète, dédoublonnée et segmentable.']},title=titles[type]||titles.contacts;return ctx.header(...title)+listToolbar(type,ctx)+`<section id="workspaceList" class="workspace-list"></section>`}
function renderSavedFilters(type,ctx){const root=document.querySelector('#workspaceSavedFilters');if(!root)return;const rows=JSON.parse(localStorage.getItem(`crm-saved-filters-${type}`)||'[]');root.innerHTML=rows.map((row,index)=>`<button type="button" data-load-filter="${index}">☆ ${ctx.esc(row.name)}</button>`).join('');root.querySelectorAll('[data-load-filter]').forEach(button=>button.onclick=()=>{state.filters[type]=rows[Number(button.dataset.loadFilter)].filters||{};ctx.render()})}
const contactBatchSize=50;
function renderContactDirectory(root,ctx,rows,duplicates,appointmentCounts){
 const total=rows.length;
 const matchingIds=new Set(rows.map(row=>String(row.id)));
 // A bulk operation must never include a contact excluded by the current filters.
 for(const id of state.selected)if(!matchingIds.has(id))state.selected.delete(id);
 root.className='workspace-list card workspace-table-card';
 root.innerHTML=`
  <div class="workspace-result-head"><b>${total} résultat${total>1?'s':''}</b><span>${duplicates.size} fiche(s) avec un doublon potentiel</span></div>
  <div class="directory-choice" hidden>
   <span></span><button type="button" class="btn"></button>
  </div>
  <div class="table-wrap">
   <table class="workspace-table workspace-contacts-table">
    <thead><tr><th><input type="checkbox" id="workspaceSelectAll" aria-label="Sélectionner les contacts affichés"></th>${tableHead('contacts')}</tr></thead>
    <tbody></tbody>
   </table>
  </div>
  <div class="directory-more">
   <span role="status" aria-live="polite"></span>
   <button type="button" class="btn" aria-controls="workspaceList">Afficher la suite</button>
  </div>`;
 const body=root.querySelector('tbody'),all=root.querySelector('#workspaceSelectAll');
 const choice=root.querySelector('.directory-choice'),choose=choice.querySelector('button');
 const footer=root.querySelector('.directory-more'),more=footer.querySelector('button');
 let shown=0,observer;
 const syncSelection=()=>{
  const selected=body.querySelectorAll('[data-select-contact]:checked').length;
  all.checked=shown>0&&selected===shown;
  all.indeterminate=selected>0&&selected<shown;
  all.disabled=!shown;
  all.title=`Sélectionner les ${shown} contacts affichés`;
  const hidden=state.selected.size-selected;
  choice.hidden=!hidden&&(!all.checked||shown===total);
  choice.querySelector('span').textContent=hidden
   ? `${hidden} contact${hidden>1?'s':''} sélectionné${hidden>1?'s':''} hors des lignes affichées`
   : `${selected} contacts affichés sélectionnés`;
  choose.textContent=hidden?'Désélectionner les contacts non affichés':`Sélectionner les ${total} résultats`;
  updateBulk();
 };
 const selectVisible=checked=>{
  body.querySelectorAll('[data-select-contact]').forEach(input=>{
   input.checked=checked;
   if(checked)state.selected.add(input.dataset.selectContact);
   else state.selected.delete(input.dataset.selectContact);
  });
  syncSelection();
 };
 all.onchange=()=>selectVisible(all.checked);
 choose.onclick=()=>{
  if(state.selected.size>body.querySelectorAll('[data-select-contact]:checked').length){
   state.selected.clear();
   body.querySelectorAll('[data-select-contact]:checked').forEach(input=>state.selected.add(input.dataset.selectContact));
  }else matchingIds.forEach(id=>state.selected.add(id));
  syncSelection();
 };
 body.onchange=event=>{
  const input=event.target.closest('[data-select-contact]');
  if(!input)return;
  if(input.checked)state.selected.add(input.dataset.selectContact);
  else state.selected.delete(input.dataset.selectContact);
  syncSelection();
 };
 body.onclick=event=>{
  if(event.target.closest('input,button,select,a'))return;
  const row=event.target.closest('[data-contact-row]');
  if(row)ctx.showContact(row.dataset.contactRow);
 };
 function appendBatch(){
  if(!footer.isConnected||shown>=total){observer?.disconnect();return}
  const batch=rows.slice(shown,shown+contactBatchSize);
  body.insertAdjacentHTML('beforeend',batch.map(contact=>tableRow(contact,'contacts',ctx,duplicates,appointmentCounts.get(String(contact.id))||0)).join(''));
  shown+=batch.length;
  footer.querySelector('span').textContent=`${shown} sur ${total} contacts affichés`;
  more.hidden=shown===total;
  more.textContent=`Afficher les ${Math.min(contactBatchSize,total-shown)} suivants`;
  if(more.hidden)observer?.disconnect();
  syncSelection();
 }
 more.onclick=appendBatch;
 if(!total){
  body.innerHTML='<tr><td colspan="8" class="empty">Aucun résultat.</td></tr>';
  footer.hidden=true;
  syncSelection();
  return;
 }
 appendBatch();
 if(shown<total&&'IntersectionObserver' in window){
  observer=new IntersectionObserver(entries=>{
   if(!footer.isConnected){observer.disconnect();return}
   if(entries.some(entry=>entry.isIntersecting))appendBatch();
  },{rootMargin:'0px 0px 240px 0px'});
  observer.observe(footer);
  root.stopContactBatches=()=>observer.disconnect();
 }
}
function renderDirectory(type,ctx){
 const root=document.querySelector('#workspaceList');
 if(!root)return;
 root.stopContactBatches?.();
 if(state.selectionType!==type){
  state.selected.clear();
  state.selectionType=type;
 }
 const duplicates=duplicateMap(ctx.contacts),rows=filteredContacts(type,ctx,duplicates);
 const appointmentCounts=appointmentCountsByContact(ctx);
 if(type==='contacts')return renderContactDirectory(root,ctx,rows,duplicates,appointmentCounts);
 const columnCount=type==='pistes'?8:7;
 if(type==='pistes'&&state.view==='kanban'){root.className='workspace-list pipeline-board';root.innerHTML=ctx.S.filter(status=>!['Converti','Disqualifié'].includes(status)).map(status=>{const items=rows.filter(contact=>contact.statut===status);return`<section class="pipeline-column" data-drop-status="${ctx.esc(status)}"><header><b>${ctx.esc(status)}</b><span>${items.length}</span></header><div>${items.map(contact=>kanbanCard(contact,ctx,duplicates)).join('')||'<p class="pipeline-column-empty">Déposez une piste ici</p>'}</div></section>`}).join('')}else{root.className='workspace-list card workspace-table-card';root.innerHTML=`<div class="workspace-result-head"><b>${rows.length} résultat${rows.length>1?'s':''}</b><span>${type==='contacts'?`${duplicates.size} fiche(s) avec un doublon potentiel`:''}</span></div><div class="table-wrap"><table class="workspace-table ${['contacts','pistes'].includes(type)?'workspace-contacts-table':''}"><thead><tr><th><input type="checkbox" id="workspaceSelectAll"></th>${tableHead(type)}</tr></thead><tbody>${rows.map(contact=>tableRow(contact,type,ctx,duplicates,appointmentCounts.get(String(contact.id))||0)).join('')||`<tr><td colspan="${columnCount}" class="empty">Aucun résultat.</td></tr>`}</tbody></table></div>`}
 root.querySelectorAll('[data-contact-row],[data-contact-id]').forEach(element=>element.addEventListener('click',event=>{if(event.target.closest('input,button,select,a'))return;const id=element.dataset.contactRow||element.dataset.contactId;ctx.showContact(id)}));root.querySelectorAll('[data-open-contact]').forEach(button=>button.onclick=()=>ctx.showContact(button.dataset.openContact));root.querySelectorAll('[data-reactivate]').forEach(button=>button.onclick=async()=>{await ctx.api('/api/crm/contacts/bulk',{method:'PATCH',body:JSON.stringify({ids:[button.dataset.reactivate],action:'status',value:'Nouveaux'})});await ctx.reloadContacts();ctx.render()});root.querySelectorAll('[data-select-contact]').forEach(input=>input.onchange=()=>{input.checked?state.selected.add(input.dataset.selectContact):state.selected.delete(input.dataset.selectContact);updateBulk()});document.querySelector('#workspaceSelectAll')?.addEventListener('change',event=>{rows.forEach(contact=>event.target.checked?state.selected.add(contact.id):state.selected.delete(contact.id));renderDirectory(type,ctx);updateBulk()});if(type==='pistes'&&state.view==='kanban'){root.querySelectorAll('.pipeline-card').forEach(card=>card.ondragstart=event=>event.dataTransfer.setData('text/plain',card.dataset.contactId));root.querySelectorAll('[data-drop-status]').forEach(column=>{column.ondragover=event=>{event.preventDefault();column.classList.add('drag-over')};column.ondragleave=()=>column.classList.remove('drag-over');column.ondrop=async event=>{event.preventDefault();column.classList.remove('drag-over');const id=event.dataTransfer.getData('text/plain'),contact=ctx.contacts.find(item=>item.id===id);if(!contact||contact.statut===column.dataset.dropStatus)return;Object.assign(contact,await ctx.api(`/api/crm/contacts/${id}`,{method:'PATCH',body:JSON.stringify({statut:column.dataset.dropStatus})}));ctx.toast('Piste déplacée');renderDirectory(type,ctx)}})}updateBulk()}
function updateBulk(){const bar=document.querySelector('#workspaceBulk');if(!bar)return;bar.hidden=!state.selected.size;document.querySelector('#workspaceSelectedCount').textContent=state.selected.size}
async function applyBulk(type,ctx){
 const value=document.querySelector('#workspaceBulkAction').value;if(!value||!state.selected.size)return;
 let payload={ids:[...state.selected]},[action,actionValue]=value.split('::');payload.action=action;if(actionValue)payload.value=actionValue;
 if(action==='relance'){
  const date=prompt('Date de la relance au format AAAA-MM-JJ :',new Date(Date.now()+86400000).toISOString().slice(0,10));if(!date)return;
  const motifPrompt=prompt('Motif de la relance (facultatif) :','');if(motifPrompt===null)return;const motif=motifPrompt.trim();
  payload.value=date;payload.motif=motif;
 }
 if(action==='disqualify'){const reason=prompt('Motif obligatoire : financement, prix, distance, prérequis, injoignable, autre…');if(!reason)return;payload.reason=reason;payload.detail=prompt('Précision éventuelle :','')||'';payload.reactivation_date=prompt('Date de réactivation éventuelle (AAAA-MM-JJ) :','')||''}
 const result=await ctx.api('/api/crm/contacts/bulk',{method:'PATCH',body:JSON.stringify(payload)});result.updated.forEach(updated=>Object.assign(ctx.contacts.find(contact=>contact.id===updated.id)||{},updated));state.selected.clear();ctx.toast(`${result.count} fiche(s) mise(s) à jour`);renderDirectory(type,ctx)
}
function bindList(type,ctx){const f=state.filters[type]||(state.filters[type]={});const bindings={workspaceSearch:'q',workspaceFormation:'formation',workspaceLocation:'lieu',workspaceOrigin:'origin',workspaceCommercial:'commercial',workspaceFlag:'flag',workspaceSort:'sort',workspacePriority:'priority',workspaceArchive:'archived'};Object.entries(bindings).forEach(([id,key])=>document.querySelector('#'+id)?.addEventListener('input',event=>{f[key]=event.target.value;renderDirectory(type,ctx)}));document.querySelector('#workspaceExcludeMeta')?.addEventListener('change',event=>{f.excludeMeta=event.target.checked;renderDirectory(type,ctx)});document.querySelectorAll('[data-workspace-view]').forEach(button=>button.onclick=()=>{state.view=button.dataset.workspaceView;ctx.render()});document.querySelector('#workspaceApplyBulk').onclick=()=>applyBulk(type,ctx).catch(error=>ctx.toast(error.message,true));document.querySelector('#workspaceClearSelection').onclick=()=>{state.selected.clear();renderDirectory(type,ctx)};document.querySelector('#saveWorkspaceFilter').onclick=()=>{const name=prompt('Nom du filtre :');if(!name)return;const key=`crm-saved-filters-${type}`,rows=JSON.parse(localStorage.getItem(key)||'[]');rows.push({name,filters:{...f}});localStorage.setItem(key,JSON.stringify(rows.slice(-12)));renderSavedFilters(type,ctx)};renderSavedFilters(type,ctx);renderDirectory(type,ctx)}
function reminderDate(contact){const value=String(contact.relance_date||'').trim(),parts=value.match(/^(\d{4})-(\d{2})-(\d{2})$/);if(!parts)return'';const date=new Date(`${value}T12:00:00`);return!Number.isNaN(date.getTime())&&dayKey(date)===value?value:''}
function hasReminderStatus(contact){return!contact.archived_at&&!['Converti','Disqualifié'].includes(contact.statut)&&(contact.statut==='A relancer'||contact.statut_secondaire==='A relancer')}
function reminderStatus(contact){const date=reminderDate(contact);if(!date)return['Sans relance','missing'];if(isOverdue(contact))return['En retard','overdue'];if(date===dayKey(new Date()))return["Aujourd’hui",'today'];const tomorrow=new Date();tomorrow.setDate(tomorrow.getDate()+1);if(date===dayKey(tomorrow))return['Demain','soon'];return['À venir','future']}
function reminderCardControl(target){return target.closest('button,a,input,select,textarea,label')}
function bindReminderCardNavigation(card,contact,ctx){
 const open=()=>ctx.showContact(contact.id,'contactRelanceTab');
 card.onclick=event=>{if(reminderCardControl(event.target))return;open()};
 card.onkeydown=event=>{if(reminderCardControl(event.target)||!['Enter',' '].includes(event.key))return;event.preventDefault();open()};
 return open;
}
function bindReminderLinkNavigation(link,open){
 link.onclick=event=>{if(event.button!==0||event.metaKey||event.ctrlKey||event.shiftKey||event.altKey)return;event.preventDefault();open()};
}
function reminderPeriodMatches(contact,mode,selectedDate){const date=reminderDate(contact);if(mode==='missing')return!date;if(mode==='overdue')return Boolean(date)&&isOverdue(contact);if(mode==='planned')return Boolean(date);return date===selectedDate}
function reminderDisqualifyModal(rows,ctx,onUpdated){
 if(!rows.length)return ctx.toast('Sélectionnez au moins une piste',true);
 const reasons=['Injoignable','Projet abandonné','Projet reporté','Financement refusé','Prix trop élevé','Distance / mobilité','Prérequis non remplis','Choix d’un autre organisme','Autre'];
 ctx.modal(`Disqualifier ${rows.length} piste${rows.length>1?'s':''}`,`<p>Les <strong>${rows.length} pistes sélectionnées</strong> seront déplacées dans « Disqualifiés » et leurs relances programmées seront annulées. Leurs fiches et leur historique seront conservés.</p><div class="field"><label for="reminderDisqualifyReason">Motif obligatoire</label><select id="reminderDisqualifyReason"><option value="">Choisir un motif…</option>${reasons.map(reason=>`<option>${ctx.esc(reason)}</option>`).join('')}</select></div><div class="field"><label for="reminderDisqualifyDetail">Précisions (facultatif)</label><textarea id="reminderDisqualifyDetail"></textarea></div><p id="reminderDisqualifyProgress" role="status"></p>`,`<button class="btn" id="cancelReminderDisqualify">Annuler</button><button class="btn danger" id="confirmReminderDisqualify">Confirmer la disqualification</button>`,'reminder-disqualify-modal');
 const confirm=document.querySelector('#confirmReminderDisqualify'),cancel=document.querySelector('#cancelReminderDisqualify'),reason=document.querySelector('#reminderDisqualifyReason'),detail=document.querySelector('#reminderDisqualifyDetail'),progress=document.querySelector('#reminderDisqualifyProgress'),close=document.querySelector('.reminder-disqualify-modal .close');
 let pending=rows.map(contact=>String(contact.id)),running=false,completed=0;
 cancel.onclick=ctx.closeModal;
 confirm.onclick=async()=>{
  if(running)return;
  if(!reason.value)return ctx.toast('Choisissez un motif de disqualification',true);
  running=true;[confirm,cancel,reason,detail,close].forEach(control=>{if(control)control.disabled=true});
  try{
   while(pending.length){
    const batch=pending.slice(0,500);
    progress.textContent=`Disqualification en cours : ${completed} / ${rows.length}`;
    const result=await ctx.api('/api/crm/contacts/bulk',{method:'PATCH',body:JSON.stringify({ids:batch,action:'disqualify',reason:reason.value,detail:detail.value})});
    result.updated.forEach(updated=>Object.assign(ctx.contacts.find(contact=>String(contact.id)===String(updated.id))||{},updated));
    const done=result.updated.map(contact=>String(contact.id));
    completed+=done.length;pending=pending.slice(batch.length);onUpdated(done);
   }
   ctx.closeModal();ctx.toast(`${completed} piste${completed>1?'s':''} disqualifiée${completed>1?'s':''}`);
  }catch(error){progress.textContent=`${completed} piste(s) disqualifiée(s). ${error.message}`;ctx.toast(error.message,true)}
  finally{running=false;[confirm,cancel,reason,detail,close].forEach(control=>{if(control)control.disabled=false})}
 };
}
function remindersPage(ctx){
 const followUpContacts=ctx.contacts.filter(hasReminderStatus);
 const planned=followUpContacts.filter(contact=>reminderDate(contact));
 const missing=followUpContacts.filter(contact=>!reminderDate(contact));
 const history=ctx.contacts.flatMap(contact=>(contact.relances||[]).filter(item=>item.status!=='scheduled').map(item=>({contact,item})));
 const answered=history.filter(row=>row.item.status==='answered').length;
 const noAnswer=history.filter(row=>row.item.status==='no_answer').length;
 const today=dayKey(new Date());
 let selectedDate=today;
 let periodMode='date';
 const selectedReminderIds=new Set();
 let visibleReminders=[];
 const longDate=value=>{
  const date=new Date(`${value}T12:00:00`);
  return Number.isNaN(date.getTime())?value:date.toLocaleDateString('fr-FR',{weekday:'long',day:'numeric',month:'long',year:'numeric'});
 };
 ctx.page.innerHTML=ctx.header('SUIVI COMMERCIAL','Relances','Traitez immédiatement les retards, réponses et prochaines actions.')+`<div class="workspace-metrics reminder-metrics"><article class="metric-action missing-metric" id="reminderMissing" role="button" tabindex="0" aria-pressed="false"><span>Sans relance</span><b>${missing.length}</b><small>Afficher les pistes sans relance</small></article><article class="metric-action overdue-metric" id="reminderOverdue" role="button" tabindex="0" aria-pressed="false"><span>En retard</span><b>${planned.filter(isOverdue).length}</b><small>Afficher les relances échues</small></article><article class="metric-action today-metric" id="reminderTodayMetric" role="button" tabindex="0" aria-pressed="true"><span>Aujourd’hui</span><b>${planned.filter(c=>reminderDate(c)===today).length}</b><small>Afficher les relances du jour</small></article><article class="metric-action planned-metric" id="reminderPlanned" role="button" tabindex="0" aria-pressed="false"><span>Planifiées</span><b>${planned.length}</b><small>Afficher toutes les relances</small></article><article><span>Taux de réponse</span><b>${answered+noAnswer?Math.round(answered/(answered+noAnswer)*100):0} %</b></article></div><section class="reminder-date-toolbar" aria-label="Choisir le jour des relances"><div class="reminder-date-navigation"><button class="btn reminder-date-arrow" id="reminderPreviousDay" type="button" aria-label="Jour précédent">‹</button><label for="workspaceReminderDate"><span>Date affichée</span><input id="workspaceReminderDate" type="date" value="${selectedDate}"></label><button class="btn reminder-date-arrow" id="reminderNextDay" type="button" aria-label="Jour suivant">›</button><button class="btn" id="reminderToday" type="button">Aujourd’hui</button></div><div class="reminder-date-context" aria-live="polite"><span id="reminderDateLabel"></span><b id="reminderDateCount"></b></div><button class="btn blue" id="reminderShowAll" type="button">Voir toutes les relances</button></section><section class="workspace-toolbar"><div class="workspace-search"><span>⌕</span><input id="reminderSearch" placeholder="Rechercher une personne…"></div><select id="reminderCommercial">${filterOptions(followUpContacts.map(c=>teamName(c,ctx.C)),'','Tous les commerciaux',ctx.esc)}</select><select id="reminderFormation">${filterOptions(followUpContacts.map(c=>c.formation),'','Toutes les formations',ctx.esc)}</select><select id="reminderOrigin">${filterOptions(followUpContacts.map(sourceLabel),'','Toutes les origines',ctx.esc)}</select><label class="reminder-origin-exclusion"><input id="reminderExcludeMeta" type="checkbox"> Exclure META</label></section><section class="reminder-bulk-toolbar" aria-label="Actions groupées sur les relances"><label class="reminder-select-all"><input id="reminderSelectAll" type="checkbox"><span id="reminderSelectAllLabel">Tout sélectionner</span></label><span id="reminderSelectionCount" aria-live="polite">Aucune sélection</span><div><button class="btn" id="reminderClearSelection" type="button" disabled>Tout désélectionner</button><button class="btn danger" id="reminderBulkDisqualify" type="button" disabled>Disqualifier</button><button class="btn blue" id="reminderBulkEmail" type="button" disabled>Préparer un e-mail</button></div></section><section class="reminder-command-list" id="reminderCommandList"></section>`;
 const search=document.querySelector('#reminderSearch');
 const commercialFilter=document.querySelector('#reminderCommercial');
 const formationFilter=document.querySelector('#reminderFormation');
 const originFilter=document.querySelector('#reminderOrigin');
 const excludeMetaFilter=document.querySelector('#reminderExcludeMeta');
 const dateInput=document.querySelector('#workspaceReminderDate');
 const dateLabel=document.querySelector('#reminderDateLabel');
 const dateCount=document.querySelector('#reminderDateCount');
 const showAllButton=document.querySelector('#reminderShowAll');
 const missingMetric=document.querySelector('#reminderMissing');
 const overdueMetric=document.querySelector('#reminderOverdue');
 const todayMetric=document.querySelector('#reminderTodayMetric');
 const plannedMetric=document.querySelector('#reminderPlanned');
 const selectAll=document.querySelector('#reminderSelectAll');
 const selectionCount=document.querySelector('#reminderSelectionCount');
 const bulkEmailButton=document.querySelector('#reminderBulkEmail');
 const bulkDisqualifyButton=document.querySelector('#reminderBulkDisqualify');
 const clearSelectionButton=document.querySelector('#reminderClearSelection');
 const updateSelection=()=>{
  const count=selectedReminderIds.size;
  selectAll.checked=visibleReminders.length>0&&count===visibleReminders.length;
  selectAll.indeterminate=count>0&&count<visibleReminders.length;
  selectAll.disabled=!visibleReminders.length;
  document.querySelector('#reminderSelectAllLabel').textContent=`Tout sélectionner (${visibleReminders.length})`;
  selectionCount.textContent=count?`${count} relance${count>1?'s':''} sélectionnée${count>1?'s':''}`:'Aucune sélection';
  bulkEmailButton.disabled=!count;
  bulkDisqualifyButton.disabled=!count;
  clearSelectionButton.disabled=!count;
  document.querySelectorAll('[data-select-reminder]').forEach(input=>{
   input.checked=selectedReminderIds.has(input.dataset.selectReminder);
   input.closest('.reminder-command').classList.toggle('is-selected',input.checked);
  });
 };
 selectAll.onchange=()=>{visibleReminders.forEach(contact=>{const id=String(contact.id);if(selectAll.checked)selectedReminderIds.add(id);else selectedReminderIds.delete(id)});updateSelection()};
 clearSelectionButton.onclick=()=>{selectedReminderIds.clear();updateSelection()};
 bulkEmailButton.onclick=()=>ctx.bulkReminderEmailModal(visibleReminders.filter(contact=>selectedReminderIds.has(String(contact.id))),sentIds=>{sentIds.forEach(id=>selectedReminderIds.delete(String(id)));updateSelection()});
 const renderRows=()=>{
  const currentFollowUps=ctx.contacts.filter(hasReminderStatus),currentPlanned=currentFollowUps.filter(contact=>reminderDate(contact));
  missingMetric.querySelector('b').textContent=currentFollowUps.length-currentPlanned.length;
  overdueMetric.querySelector('b').textContent=currentPlanned.filter(isOverdue).length;
  todayMetric.querySelector('b').textContent=currentPlanned.filter(contact=>reminderDate(contact)===today).length;
  plannedMetric.querySelector('b').textContent=currentPlanned.length;
  const q=normalize(search.value),commercial=commercialFilter.value,formation=formationFilter.value,origin=originFilter.value;
  const rows=currentFollowUps.filter(contact=>reminderPeriodMatches(contact,periodMode,selectedDate)&&(!q||normalize(ctx.displayName(contact)).includes(q))&&(!commercial||teamName(contact,ctx.C)===commercial)&&(!formation||contact.formation===formation)&&reminderOriginMatches(contact,origin,excludeMetaFilter.checked)).sort((a,b)=>(reminderDate(a)||'9999').localeCompare(reminderDate(b)||'9999')||ctx.displayName(a).localeCompare(ctx.displayName(b),'fr'));
  visibleReminders=rows;
  const visibleIds=new Set(rows.map(contact=>String(contact.id)));
  selectedReminderIds.forEach(id=>{if(!visibleIds.has(id))selectedReminderIds.delete(id)});
  const root=document.querySelector('#reminderCommandList');
  dateInput.value=selectedDate;
  dateLabel.textContent=periodMode==='missing'?'Pistes sans relance programmée':periodMode==='overdue'?'Relances en retard':periodMode==='planned'?'Toutes les relances planifiées':selectedDate===today?`Aujourd’hui · ${longDate(selectedDate)}`:longDate(selectedDate);
  dateCount.textContent=periodMode==='missing'?`${rows.length} piste${rows.length>1?'s':''}`:`${rows.length} relance${rows.length>1?'s':''}`;
  showAllButton.textContent=periodMode==='planned'?'Voir la journée sélectionnée':'Voir toutes les relances';
  const todayActive=periodMode==='date'&&selectedDate===today;
  missingMetric.classList.toggle('active',periodMode==='missing');
  missingMetric.setAttribute('aria-pressed',String(periodMode==='missing'));
  overdueMetric.classList.toggle('active',periodMode==='overdue');
  overdueMetric.setAttribute('aria-pressed',String(periodMode==='overdue'));
  todayMetric.classList.toggle('active',todayActive);
  todayMetric.setAttribute('aria-pressed',String(todayActive));
  plannedMetric.classList.toggle('active',periodMode==='planned');
  plannedMetric.setAttribute('aria-pressed',String(periodMode==='planned'));
  const emptyMessage=periodMode==='missing'?'Toutes les pistes à relancer ont une date programmée.':periodMode==='overdue'?'Aucune relance en retard correspondant aux filtres.':periodMode==='planned'?'Aucune relance correspondant aux filtres.':`Aucune relance prévue le ${longDate(selectedDate)}.`;
  root.innerHTML=rows.map(contact=>{const [label,tone]=reminderStatus(contact),date=reminderDate(contact),relance=(contact.relances||[]).find(item=>item.status==='scheduled'&&item.scheduled_date===date),contactUrl=`/crm/contacts?fiche=${encodeURIComponent(contact.id)}`,dateCard=date?`<time><strong>${new Date(date+'T12:00:00').getDate()}</strong><span>${new Date(date+'T12:00:00').toLocaleDateString('fr-FR',{month:'short'})}</span></time>`:'<time class="reminder-no-date"><strong>—</strong><span>À planifier</span></time>',actions=date?`<button class="btn success" data-reminder-answered>A répondu</button><button class="btn warning" data-reminder-no-answer ${relance?'':'disabled'}>Pas de réponse</button><button class="btn" data-reminder-reschedule>Reprogrammer</button><a class="btn" data-reminder-open href="${contactUrl}">Ouvrir</a>`:`<button class="btn blue" data-reminder-reschedule>Planifier</button><a class="btn" data-reminder-open href="${contactUrl}">Ouvrir</a>`;return`<article class="reminder-command ${tone}" data-reminder-contact="${contact.id}" role="link" tabindex="0" aria-label="Ouvrir le suivi des relances de ${ctx.esc(ctx.displayName(contact))}"><label class="reminder-select"><input type="checkbox" data-select-reminder="${ctx.esc(contact.id)}" aria-label="Sélectionner ${ctx.esc(ctx.displayName(contact))}"></label>${dateCard}<div><span class="reminder-tone">${label}</span><h3><a class="reminder-contact-link" data-reminder-name href="${contactUrl}">${ctx.esc(ctx.displayName(contact))}</a></h3><p>${ctx.esc(contact.formation||'Formation à définir')} · ${ctx.esc(sourceLabel(contact))} · ${ctx.esc(teamName(contact,ctx.C))}</p><small>${(contact.relances||[]).filter(item=>item.status==='no_answer').length} tentative(s) sans réponse</small></div><div class="reminder-command-actions">${actions}</div></article>`}).join('')||`<div class="empty">${ctx.esc(emptyMessage)}</div>`;
  root.querySelectorAll('[data-reminder-contact]').forEach(card=>{const contact=ctx.contacts.find(c=>c.id===card.dataset.reminderContact),relance=(contact.relances||[]).find(item=>item.status==='scheduled'&&item.scheduled_date===contact.relance_date),open=bindReminderCardNavigation(card,contact,ctx),answeredButton=card.querySelector('[data-reminder-answered]');bindReminderLinkNavigation(card.querySelector('[data-reminder-open]'),open);bindReminderLinkNavigation(card.querySelector('[data-reminder-name]'),open);card.querySelector('[data-reminder-reschedule]').onclick=()=>ctx.relaunchModal(contact,{returnTab:'contactRelanceTab'});if(answeredButton)answeredButton.onclick=()=>ctx.callModal(contact,{relance,returnTab:'contactRelanceTab'});if(relance)card.querySelector('[data-reminder-no-answer]').onclick=()=>ctx.noAnswerRelanceModal(contact,relance)});
  root.querySelectorAll('[data-reminder-contact]').forEach(card=>{
   const contact=ctx.contacts.find(item=>item.id===card.dataset.reminderContact);
   const relance=(contact?.relances||[]).find(item=>item.status==='scheduled'&&item.scheduled_date===contact.relance_date);
   const details=card.querySelector('small');
   if(relance?.motif&&details)details.insertAdjacentHTML('beforebegin',`<small class="reminder-motif"><b>Motif :</b> ${ctx.esc(relance.motif)}</small>`);
  });
  root.querySelectorAll('[data-select-reminder]').forEach(input=>input.onchange=()=>{if(input.checked)selectedReminderIds.add(input.dataset.selectReminder);else selectedReminderIds.delete(input.dataset.selectReminder);updateSelection()});
  updateSelection();
 };
 bulkDisqualifyButton.onclick=()=>reminderDisqualifyModal(visibleReminders.filter(contact=>selectedReminderIds.has(String(contact.id))),ctx,updatedIds=>{updatedIds.forEach(id=>selectedReminderIds.delete(id));renderRows()});
 const moveDate=offset=>{const date=new Date(`${selectedDate}T12:00:00`);date.setDate(date.getDate()+offset);selectedDate=dayKey(date);periodMode='date';renderRows()};
 const showToday=()=>{selectedDate=today;periodMode='date';renderRows()};
 const toggleMissing=()=>{periodMode=periodMode==='missing'?'date':'missing';renderRows()};
 const togglePlanned=()=>{periodMode=periodMode==='planned'?'date':'planned';renderRows()};
 const toggleOverdue=()=>{periodMode=periodMode==='overdue'?'date':'overdue';renderRows()};
 const bindMetricActivation=(metric,activate)=>{metric.onclick=activate;metric.onkeydown=event=>{if(event.key==='Enter'||event.key===' '){event.preventDefault();activate()}}};
 document.querySelector('#reminderPreviousDay').onclick=()=>moveDate(-1);
 document.querySelector('#reminderNextDay').onclick=()=>moveDate(1);
 document.querySelector('#reminderToday').onclick=showToday;
 dateInput.onchange=()=>{if(!dateInput.value)return;selectedDate=dateInput.value;periodMode='date';renderRows()};
 showAllButton.onclick=togglePlanned;
 bindMetricActivation(missingMetric,toggleMissing);
 bindMetricActivation(overdueMetric,toggleOverdue);
 bindMetricActivation(todayMetric,showToday);
 bindMetricActivation(plannedMetric,togglePlanned);
 [search,commercialFilter,formationFilter,originFilter,excludeMetaFilter].forEach(input=>input.oninput=renderRows);
 renderRows();
}
function calendarRange(){const anchor=new Date(state.calendarDate);anchor.setHours(0,0,0,0);if(state.calendarView==='day')return[anchor,new Date(anchor.getTime()+86400000)];if(state.calendarView==='week'){anchor.setDate(anchor.getDate()-((anchor.getDay()+6)%7));return[anchor,new Date(anchor.getTime()+7*86400000)]}const start=new Date(anchor.getFullYear(),anchor.getMonth(),1),end=new Date(anchor.getFullYear(),anchor.getMonth()+1,1);return[start,end]}
function calendarPage(ctx){state.calendarView=ctx.settings.calendar_default_view||state.calendarView;const render=()=>{const [start,end]=calendarRange(),appointments=ctx.appointments().filter(item=>{const date=dateValue(item.start_time);return date&&date>=start&&date<end}),active=appointments.filter(item=>item.status!=='canceled'),answered=active.filter(item=>item.response_status==='answered'),missed=active.filter(item=>item.response_status==='no_answer');ctx.page.innerHTML=ctx.header('AGENDA COMMERCIAL','Calendrier','Pilotez les rendez-vous, absences et conversions de toute l’équipe.')+`<nav class="workspace-tabs"><button data-calendar-tab="agenda" class="${state.calendarTab==='agenda'?'active':''}">Agenda</button><button data-calendar-tab="stats" class="${state.calendarTab==='stats'?'active':''}">Statistiques</button><button data-calendar-tab="settings" class="${state.calendarTab==='settings'?'active':''}">Paramètres</button></nav>${state.calendarTab==='agenda'?`<section class="calendar-pro-toolbar"><div class="workspace-view-toggle"><button data-calendar-view="day" class="${state.calendarView==='day'?'active':''}">Jour</button><button data-calendar-view="week" class="${state.calendarView==='week'?'active':''}">Semaine</button><button data-calendar-view="month" class="${state.calendarView==='month'?'active':''}">Mois</button></div><div><button class="btn" id="calendarPrev">‹</button><input type="date" id="calendarProDate" value="${dayKey(state.calendarDate)}"><button class="btn" id="calendarNext">›</button><button class="btn" id="calendarProToday">Aujourd’hui</button><button class="btn blue" id="calendarProRefresh">↻ Actualiser</button></div></section><section class="calendar-pro-grid">${renderCalendarDays(start,end,active,ctx)}</section>`:state.calendarTab==='stats'?`<div class="workspace-metrics"><article><span>Rendez-vous</span><b>${active.length}</b></article><article><span>Ont répondu</span><b>${answered.length}</b></article><article><span>Sans réponse</span><b>${missed.length}</b></article><article><span>Taux de contact</span><b>${active.length?Math.round(answered.length/active.length*100):0} %</b></article></div><section class="card calendar-stats-card"><div class="card-head"><h2>Résultats par interlocuteur</h2></div><div class="metric-list">${[...new Set(active.map(item=>item.host_name||'Non renseigné'))].map(host=>{const rows=active.filter(item=>(item.host_name||'Non renseigné')===host);return`<div><span>${ctx.esc(host)}</span><b>${rows.length} RDV · ${rows.filter(item=>item.response_status==='answered').length} joints · ${rows.filter(item=>item.response_status==='no_answer').length} absents</b></div>`}).join('')||'<p class="empty">Aucune donnée sur la période.</p>'}</div></section>`:`<section class="card calendar-settings"><div class="card-head"><div><h2>Paramètres de l’agenda</h2><small>Ces réglages sont conservés pour le CRM.</small></div></div><div class="fields"><div class="field"><label>Vue par défaut</label><select id="calendarSettingView"><option value="day" ${ctx.settings.calendar_default_view==='day'?'selected':''}>Jour</option><option value="week" ${ctx.settings.calendar_default_view==='week'?'selected':''}>Semaine</option><option value="month" ${ctx.settings.calendar_default_view==='month'?'selected':''}>Mois</option></select></div><div class="field"><label>Début de journée</label><input id="calendarSettingStart" type="time" value="${ctx.esc(ctx.settings.calendar_workday_start||'08:00')}"></div><div class="field"><label>Fin de journée</label><input id="calendarSettingEnd" type="time" value="${ctx.esc(ctx.settings.calendar_workday_end||'19:00')}"></div></div><button class="btn blue" id="saveCalendarSettings">Enregistrer les paramètres</button></section>`}`;document.querySelectorAll('[data-calendar-tab]').forEach(button=>button.onclick=()=>{state.calendarTab=button.dataset.calendarTab;render()});document.querySelectorAll('[data-calendar-view]').forEach(button=>button.onclick=()=>{state.calendarView=button.dataset.calendarView;render()});document.querySelector('#calendarPrev')?.addEventListener('click',()=>{state.calendarDate.setDate(state.calendarDate.getDate()-(state.calendarView==='day'?1:state.calendarView==='week'?7:30));render()});document.querySelector('#calendarNext')?.addEventListener('click',()=>{state.calendarDate.setDate(state.calendarDate.getDate()+(state.calendarView==='day'?1:state.calendarView==='week'?7:30));render()});document.querySelector('#calendarProToday')?.addEventListener('click',()=>{state.calendarDate=new Date();render()});document.querySelector('#calendarProDate')?.addEventListener('change',event=>{state.calendarDate=new Date(event.target.value+'T12:00:00');render()});document.querySelector('#calendarProRefresh')?.addEventListener('click',async()=>{const data=await ctx.api('/api/crm/calendly/appointments');ctx.setAppointments(data.appointments||[]);ctx.toast('Agenda actualisé');render()});document.querySelector('#saveCalendarSettings')?.addEventListener('click',async()=>{Object.assign(ctx.settings,await ctx.api('/api/crm/settings',{method:'PATCH',body:JSON.stringify({calendar_default_view:calendarSettingView.value,calendar_workday_start:calendarSettingStart.value,calendar_workday_end:calendarSettingEnd.value})}));state.calendarView=ctx.settings.calendar_default_view;ctx.toast('Paramètres enregistrés');render()});document.querySelectorAll('[data-open-calendar-contact]').forEach(button=>button.onclick=()=>ctx.showContact(button.dataset.openCalendarContact));ctx.bindAppointmentResponseControls(active,render)};render()}
function renderCalendarDays(start,end,appointments,ctx){const days=[];for(let cursor=new Date(start);cursor<end;cursor.setDate(cursor.getDate()+1)){const date=new Date(cursor),rows=appointments.filter(item=>dayKey(item.start_time)===dayKey(date));if(state.calendarView==='month'&&!rows.length)days.push(`<section class="calendar-pro-day empty-day"><header><b>${date.getDate()}</b><span>${date.toLocaleDateString('fr-FR',{weekday:'short'})}</span></header></section>`);else days.push(`<section class="calendar-pro-day"><header><div><b>${date.getDate()}</b><span>${date.toLocaleDateString('fr-FR',{weekday:'long',month:'short'})}</span></div><small>${rows.length} RDV</small></header><div>${rows.map(item=>{const contact=ctx.contacts.find(c=>String(c.id)===String(item.contact_id))||item.contact||{},name=ctx.displayName(contact)||item.invitee_name||'Invité';return`<article class="calendar-pro-event"><time>${new Date(item.start_time).toLocaleTimeString('fr-FR',{hour:'2-digit',minute:'2-digit'})}</time><div><b>${ctx.esc(name)}</b><span>${ctx.esc(contact.formation||item.name||'Rendez-vous')}</span><small>${ctx.esc(item.host_name||'Interlocuteur non renseigné')}</small></div>${ctx.appointmentResponseControl(item)}${contact.id?`<button class="btn" data-open-calendar-contact="${contact.id}">Ouvrir</button>`:''}</article>`}).join('')||'<p>Aucun rendez-vous</p>'}</div></section>`)}return days.join('')}
function waitingCallNotification(ctx,item){
 return `<article class="activity-center-item ${item.read?'':'unread'}"><span class="activity-center-icon">☎</span><div><b>Le secrétariat signale un appel attendu</b><time>${ctx.fmt(item.date)}</time><p>${ctx.esc(item.text)}</p></div><a class="btn" href="/crm/demandes-rappel#rappel-${encodeURIComponent(item.callback_request_id)}">Ouvrir le message</a></article>`;
}
function activityPage(ctx,initial='all'){state.activityTab=initial==='publications'?'publications':state.activityTab;const render=()=>{const system=ctx.contacts.flatMap(contact=>(contact.activities||[]).map(item=>({contact,item}))).sort((a,b)=>new Date(b.item.date)-new Date(a.item.date)).slice(0,150),publications=ctx.contacts.flatMap(contact=>(contact.publications||[]).map(item=>({contact,item}))).sort((a,b)=>new Date(b.item.date)-new Date(a.item.date)),notifications=ctx.notifications;ctx.page.innerHTML=ctx.header('CENTRE D’ACTIVITÉ','Activité et notifications','Mentions, publications, changements importants et actions commerciales.')+`<nav class="workspace-tabs"><button data-activity-tab="all" class="${state.activityTab==='all'?'active':''}">Tout</button><button data-activity-tab="mentions" class="${state.activityTab==='mentions'?'active':''}">Mentions <span>${notifications.filter(item=>!item.read).length}</span></button><button data-activity-tab="publications" class="${state.activityTab==='publications'?'active':''}">Publications</button><button data-activity-tab="system" class="${state.activityTab==='system'?'active':''}">Activité CRM</button></nav><section class="activity-center-toolbar"><input id="activitySearch" placeholder="Rechercher dans l’activité…"><button class="btn" id="markAllNotifications">Tout marquer comme lu</button></section><section class="activity-center" id="activityCenter"></section>`;const draw=()=>{const q=normalize(activitySearch.value),root=activityCenter;if(state.activityTab==='publications'){root.innerHTML=`<div class="publication-feed">${publications.filter(row=>!q||normalize(`${ctx.displayName(row.contact)} ${row.item.texte}`).includes(q)).map(row=>ctx.publicationCard(row.item,row.contact,true)).join('')||'<div class="empty">Aucune publication.</div>'}</div>`;ctx.bindPublicationFeed(null,root.querySelector('.publication-feed'));return}const mentionRows=notifications.filter(item=>!q||normalize(`${item.author} ${item.text} ${item.contact_name}`).includes(q)).map(item=>item.kind==='waiting_call'?waitingCallNotification(ctx,item):`<article class="activity-center-item ${item.read?'':'unread'}"><span class="activity-center-icon">@</span><div><b>${ctx.esc(item.author)} ${item.kind==='mention'?'vous a mentionné(e)':'vous a répondu'}</b><time>${ctx.fmt(item.date)} · ${ctx.esc(item.contact_name)}</time><p>${ctx.esc(item.text)}</p></div><a class="btn" href="/crm/contacts?fiche=${item.contact_id}">Ouvrir</a></article>`),systemRows=system.filter(row=>!q||normalize(`${ctx.displayName(row.contact)} ${row.item.title} ${row.item.detail}`).includes(q)).map(row=>`<article class="activity-center-item"><span class="activity-center-icon system">${row.item.kind==='statut'?'↗':'•'}</span><div><b>${ctx.esc(row.item.title)}</b><time>${ctx.fmt(row.item.date)} · ${ctx.esc(ctx.displayName(row.contact))}</time><p>${ctx.esc(row.item.detail||'')}</p></div><a class="btn" href="/crm/contacts?fiche=${row.contact.id}">Ouvrir</a></article>`);root.innerHTML=(state.activityTab==='mentions'?mentionRows:state.activityTab==='system'?systemRows:[...mentionRows,...systemRows].slice(0,150)).join('')||'<div class="empty">Aucune activité.</div>'};activitySearch.oninput=draw;markAllNotifications.onclick=async()=>{await ctx.api('/api/crm/notifications',{method:'PATCH',body:'{}'});ctx.notifications.forEach(item=>item.read=true);ctx.updateNotificationCount();ctx.toast('Notifications marquées comme lues');render()};document.querySelectorAll('[data-activity-tab]').forEach(button=>button.onclick=()=>{state.activityTab=button.dataset.activityTab;render()});draw()};render()}
function enhanceTemplates(ctx){const first=document.querySelector('.automatic-template-card'),toolbar=document.createElement('section');toolbar.className='template-workspace-toolbar';toolbar.innerHTML=`<div class="workspace-search"><span>⌕</span><input id="templateWorkspaceSearch" placeholder="Rechercher un modèle…"></div><select id="templateWorkspaceCategory"><option value="">Toutes les catégories</option><option>Général</option><option>Commercial</option><option>Relance</option><option>Rendez-vous</option><option>Financement</option><option>META</option></select>`;(first||document.querySelector('.template-variables')).insertAdjacentElement('beforebegin',toolbar);document.querySelectorAll('.template-row').forEach(row=>{const actions=row.querySelector('.template-actions'),name=row.querySelector('b')?.textContent||'',template=[...ctx.templates.email,...ctx.templates.sms].find(item=>item.nom===name);if(template&&actions){const duplicate=document.createElement('button');duplicate.className='btn';duplicate.textContent='Dupliquer';duplicate.onclick=async()=>{const type=ctx.templates.email.includes(template)?'email':'sms',copy=await ctx.api('/api/crm/templates',{method:'POST',body:JSON.stringify({type,nom:`${template.nom} — copie`,sujet:template.sujet,contenu:template.contenu,categorie:template.categorie||'Général'})});ctx.templates[type].push(copy);ctx.templatesPage();ctx.toast('Modèle dupliqué')};actions.appendChild(duplicate);if((template.versions||[]).length){const history=document.createElement('button');history.className='btn';history.textContent=`Historique (${template.versions.length})`;history.onclick=()=>ctx.modal('Historique du modèle',`<div class="template-history">${template.versions.map(version=>`<article><b>${ctx.esc(version.nom)}</b><time>${ctx.fmt(version.date)}</time><p>${ctx.esc(version.sujet||'SMS')}</p></article>`).join('')}</div>`,'<button class="btn" onclick="closeModal()">Fermer</button>');actions.appendChild(history)}const usage=document.createElement('span');usage.className='template-usage';usage.textContent=`${template.usage_count||0} utilisation(s)`;row.querySelector('.template-summary').appendChild(usage)}});const filter=()=>{const q=normalize(templateWorkspaceSearch.value),category=templateWorkspaceCategory.value;document.querySelectorAll('.template-row').forEach(row=>{const name=normalize(row.textContent),template=[...ctx.templates.email,...ctx.templates.sms].find(item=>name.includes(normalize(item.nom))),matchesCategory=!category||template?.categorie===category||(category==='META'&&name.includes('meta'));row.hidden=!!q&&!name.includes(q)||!matchesCategory})};templateWorkspaceSearch.oninput=filter;templateWorkspaceCategory.oninput=filter}
function contactDisqualificationSummary(contact,ctx){if(contact.statut!=='Disqualifié')return'';const reactivation=contact.reactivation_date?new Date(contact.reactivation_date+'T12:00:00').toLocaleDateString('fr-FR'):'';return`<section class="card contact-disqualification-summary"><span>PISTE DISQUALIFIÉE</span><b>${ctx.esc(contact.disqualification_reason||'Motif non renseigné')}</b>${contact.disqualification_detail?`<p>${ctx.esc(contact.disqualification_detail)}</p>`:''}${reactivation?`<small>Réactivation prévue le ${ctx.esc(reactivation)}</small>`:''}</section>`}
function enhanceContact(contact,ctx){const form=document.querySelector('#contactForm'),tracking=form?.querySelector('.tracking-card .section-fields');if(tracking){tracking.insertAdjacentHTML('afterbegin',`<div class="field"><label>Commercial responsable</label><select name="commercial"><option value="">Non assigné</option>${ctx.C.team.map(member=>`<option value="${ctx.esc(member.first_name)}" ${(contact.commercial||ctx.C.first_name)===member.first_name?'selected':''}>${ctx.esc(member.name)}</option>`).join('')}</select></div><div class="field"><label>Tags / segments</label><input name="tags" value="${ctx.esc(contact.tags||'')}" placeholder="Ex. urgent, entreprise, septembre"></div><div class="field"><label>Prix de vente identifié (€)</label><input name="prix_vente" type="number" min="0" step="1" value="${ctx.esc(contact.prix_vente||'')}"></div>`)}const head=document.querySelector('.contact-head'),missing=[['Téléphone',!contact.telephone],['E-mail',!contact.mail],['Formation',!contact.formation],['Lieu',!contact.lieu],['Origine',!contact.origine]].filter(([,value])=>value);head.insertAdjacentHTML('afterend',contactDisqualificationSummary(contact,ctx)+`<section class="contact-command-center"><div class="contact-completeness"><div><span>COMPLÉTUDE DU DOSSIER</span><b>${contactCompleteness(contact)} %</b></div><i><span style="width:${contactCompleteness(contact)}%"></span></i><small>${missing.length?`À compléter : ${missing.map(row=>row[0]).join(', ')}`:'Toutes les informations essentielles sont présentes.'}</small></div><div class="contact-attribution"><span>ORIGINE PRINCIPALE</span>${originBadge(contact,ctx)}<small>Origine utilisée sur l’ensemble du CRM.</small></div><div class="contact-financial"><span>VALEUR COMMERCIALE</span><b>${money(contact.prix_vente)}</b><small>Tarif de vente associé à la formation.</small></div></section>`);const activity=document.querySelector('#contactActivityPanel .activity-card');if(activity){const appointments=ctx.appointments().filter(item=>String(item.contact_id)===String(contact.id)),journey=document.createElement('section');journey.className='contact-journey-summary';journey.innerHTML=`<div><span>Création</span><b>${ctx.fmt(contact.created_at)}</b></div><div><span>Dernier contact</span><b>${lastActivity(contact)?ctx.fmt(lastActivity(contact).date):'Aucun'}</b></div><div><span>Rendez-vous</span><b>${appointments.length}</b></div><div><span>Origine principale</span><b>${ctx.esc(sourceLabel(contact))}</b></div>`;activity.querySelector('.card-head').insertAdjacentElement('afterend',journey)}}
function refreshContactCompleteness(contact){
 const details=contactCompletenessDetails(contact),card=document.querySelector('.contact-completeness');
 if(!card)return;
 const value=card.querySelector('b'),bar=card.querySelector('i span'),summary=card.querySelector('small'),action=card.querySelector('.contact-completeness-action');
 if(value)value.textContent=`${details.percent} %`;
 if(bar)bar.style.width=`${details.percent}%`;
 if(summary){
  summary.textContent=details.missing.length?`À compléter : ${details.missing.join(', ')}`:'Toutes les informations obligatoires sont présentes.';
  summary.title='';
 }
 if(action){
  action.hidden=!details.missing.length;
  action.disabled=!details.missing.length;
  action.textContent=details.missing.length?`Compléter les éléments (${details.missing.length})`:'Dossier complet';
 }
}
const trainingCompletenessKeys=['formation','desp_type','lieu','dates_formation'];
const completenessGroups=[
 {title:'Identité et contact',keys:['prenom','nom','telephone','mail']},
 {title:'Formation',keys:trainingCompletenessKeys},
 {title:'Financement',keys:['cpf','cpf_montant','cpf_palier','identite_creation','identite_ok','financement_ft','statut_demande_financement_ft','montant_accorde_ft','financement_perso_possible','refus_ft_perso','inscrit_ft','reste_a_charge_perso']},
 {title:'Suivi',keys:['origine']},
 {title:'Réglementaire',keys:['carte_pro','titre_sejour','titre_sejour_cnaps','garde_vue','antecedents','compte_cnaps','integration_dracar']},
];
function openCompletenessModal(contact,ctx){
 const details=contactCompletenessDetails(contact),missing=details.requirements.filter(item=>!item.complete);
 if(!missing.length)return ctx.toast('Le dossier est déjà complet.');
 const editTraining=missing.some(item=>trainingCompletenessKeys.includes(item.key));
 const fields=details.requirements.filter(item=>!item.complete||(editTraining&&trainingCompletenessKeys.includes(item.key)));
 if(editTraining&&!fields.some(item=>item.key==='desp_type'))fields.push({key:'desp_type',label:'Parcours DESP'});
 const sections=completenessGroups.map(group=>{
  const rows=group.keys.map(key=>fields.find(item=>item.key===key)).filter(Boolean);
  return rows.length?`<section class="completeness-modal-group"><h3>${ctx.esc(group.title)}</h3>${rows.map(item=>`<div class="completeness-modal-field" data-completeness-key="${ctx.esc(item.key)}"><label>${ctx.esc(item.label)}</label><div class="completeness-control"></div></div>`).join('')}</section>`:'';
 }).join('');
 ctx.modal('Compléter les éléments',`<p class="completeness-modal-intro">Tous les éléments manquants du dossier sont regroupés ci-dessous.</p><form id="completenessForm" class="completeness-modal-form">${sections}</form>`,`<button class="btn" id="cancelCompleteness">Annuler</button><button class="btn blue" id="saveCompleteness">Enregistrer les modifications</button>`,'completeness-modal');
 const sourceForm=document.querySelector('#contactForm'),modalForm=document.querySelector('#completenessForm');
 fields.forEach(item=>{
  const target=modalForm.querySelector(`[data-completeness-key="${item.key}"] .completeness-control`);
  if(!target)return;
  const controls=[...sourceForm.elements].filter(control=>control.name===item.key);
  if(!controls.length){
   target.innerHTML='<small>Ce champ est disponible dans le formulaire principal.</small>';
   return;
  }
  const choice=controls[0].closest('.binary-choice');
  if(choice){
   const clone=choice.cloneNode(true);
   clone.querySelectorAll('[id]').forEach(node=>node.removeAttribute('id'));
   target.appendChild(clone);
  }else{
   const clone=controls[0].cloneNode(true);
   clone.removeAttribute('id');
   clone.removeAttribute('hidden');
   clone.removeAttribute('form');
   clone.value=controls[0].value;
   target.appendChild(clone);
  }
 });
 if(editTraining){
  const help=document.createElement('small');
  help.className='field-help';
  help.dataset.sessionHelp='';
  help.setAttribute('aria-live','polite');
  modalForm.dates_formation.after(help);
  const updateDespVisibility=()=>{
   const desp=modalForm.desp_type;
   desp.closest('[data-completeness-key]').hidden=modalForm.formation.value!=='DESP';
   desp.disabled=modalForm.formation.value!=='DESP'||sourceForm.desp_type.disabled;
  };
  updateDespVisibility();
  ctx.refreshContactSessionFields(modalForm,contact,modalForm.lieu.value,modalForm.dates_formation.value,true);
  modalForm.addEventListener('change',event=>{
   if(event.target.name==='formation')updateDespVisibility();
   ctx.updateContactSessionFields(modalForm,contact,event.target.name);
  });
 }
 const initialValues=Object.fromEntries(new FormData(modalForm));
 const close=()=>ctx.closeModal();
 document.querySelector('#cancelCompleteness').onclick=close;
 const dialog=document.querySelector('.completeness-modal');
 dialog?.addEventListener('keydown',event=>{if(event.key==='Escape')close()});
 modalForm.querySelector('input,select,button')?.focus();
 document.querySelector('#saveCompleteness').onclick=async()=>{
  const values=Object.fromEntries(new FormData(modalForm)),payload={};
  for(const [key,value] of Object.entries(values)){
   if(hasValue(value)&&value!==initialValues[key])payload[key]=value;
  }
  if(!Object.keys(payload).length)return ctx.toast('Aucune nouvelle valeur à enregistrer.',true);
  const save=document.querySelector('#saveCompleteness'),cancel=document.querySelector('#cancelCompleteness');
  save.disabled=true;cancel.disabled=true;save.textContent='Enregistrement…';
  try{
   const updated=await ctx.api(`/api/crm/contacts/${contact.id}`,{method:'PATCH',body:JSON.stringify(payload)});
   Object.assign(contact,updated);
   ctx.closeModal();
   ctx.showContact(contact.id);
   ctx.toast('Dossier mis à jour');
  }catch(error){
   save.disabled=false;cancel.disabled=false;save.textContent='Enregistrer les modifications';
   ctx.toast(error.message,true);
  }
 };
}
function enhanceContactWithCompleteness(contact,ctx){
 enhanceContact(contact,ctx);
 const contactTitle=document.querySelector('.contact-identity .contact-title-line h1');
 if(contactTitle&&!contactTitle.querySelector('.contact-flag-badge')){
  const flagBadge=contactFlagBadge(contact,'header');
  if(flagBadge)contactTitle.insertAdjacentHTML('afterbegin',flagBadge);
 }
 const quickActions=document.querySelector('.contact-quick-actions');
 if(quickActions&&!quickActions.querySelector('.contact-flag-control')){
  quickActions.insertAdjacentHTML('beforeend',`<div class="contact-flag-control" role="group" aria-label="Qualification du prospect"><span>Qualification</span><button type="button" data-contact-flag="" class="${!contact.qualification_flag?'active':''}">Aucun</button><button type="button" data-contact-flag="green" class="${contact.qualification_flag==='green'?'active':''}">Green</button><button type="button" data-contact-flag="red" class="${contact.qualification_flag==='red'?'active':''}">Red</button></div>`);
  quickActions.querySelectorAll('[data-contact-flag]').forEach(button=>button.onclick=async()=>{
   const value=button.dataset.contactFlag;
   if(value===(contact.qualification_flag||''))return;
   quickActions.querySelectorAll('[data-contact-flag]').forEach(item=>item.disabled=true);
   try{
    Object.assign(contact,await ctx.api(`/api/crm/contacts/${contact.id}`,{method:'PATCH',body:JSON.stringify({qualification_flag:value})}));
    ctx.showContact(contact.id);
    ctx.toast(value?(`${value==='green'?'Green':'Red'} Flag enregistré`):'Qualification retirée');
   }catch(error){
    quickActions.querySelectorAll('[data-contact-flag]').forEach(item=>item.disabled=false);
    ctx.toast(error.message,true);
   }
  });
 }
 const card=document.querySelector('.contact-completeness');
 if(card&&!card.querySelector('.contact-completeness-action')){
  const action=document.createElement('button');
  action.type='button';
  action.className='btn contact-completeness-action';
  action.onclick=()=>openCompletenessModal(contact,ctx);
  card.appendChild(action);
 }
 refreshContactCompleteness(contact);
 document.querySelector('#contactForm')?.addEventListener('input',event=>{
  const form=event.currentTarget,draft={...contact,...Object.fromEntries(new FormData(form))};
  refreshContactCompleteness(draft);
 });
}
function bindContactActions(contact,ctx){const menu=document.querySelector('#actionsMenu'),buttons=menu?.querySelectorAll('button');if(!buttons)return;const merge=buttons[0],disqualify=buttons[1],exportButton=buttons[2];merge.onclick=()=>mergeModal(contact,ctx);disqualify.onclick=()=>disqualifyModal(contact,ctx);exportButton.onclick=()=>{const blob=new Blob([JSON.stringify(contact,null,2)],{type:'application/json'}),link=document.createElement('a');link.href=URL.createObjectURL(blob);link.download=`fiche-${normalize(ctx.displayName(contact)).replace(/\s+/g,'-')}.json`;link.click();URL.revokeObjectURL(link.href)};const archive=document.createElement('button');archive.textContent=contact.archived_at?'Restaurer la fiche':'Archiver la fiche';archive.onclick=async()=>{const result=await ctx.api('/api/crm/contacts/bulk',{method:'PATCH',body:JSON.stringify({ids:[contact.id],action:contact.archived_at?'restore':'archive'})});Object.assign(contact,result.updated[0]);ctx.showContact(contact.id);ctx.toast(contact.archived_at?'Fiche archivée':'Fiche restaurée')};menu.insertBefore(archive,menu.querySelector('.delete-action'));document.querySelector('[data-primary-step="Disqualifié"]')?.addEventListener('click',event=>{event.preventDefault();event.stopImmediatePropagation();disqualifyModal(contact,ctx)},true);const missing=['telephone','mail','formation','lieu'].filter(key=>!contact[key]);document.querySelector('#convertBtn')?.addEventListener('click',event=>{if(missing.length&& !confirm(`Informations manquantes : ${missing.join(', ')}. Convertir quand même ?`)){event.preventDefault();event.stopImmediatePropagation()}},true)}
function disqualifyModal(contact,ctx){const reasons=['Financement refusé','Prix trop élevé','Distance / mobilité','Prérequis non remplis','Injoignable','Choix d’un autre organisme','Projet reporté','Autre'];ctx.modal('Disqualifier la piste',`<div class="field"><label>Motif obligatoire</label><select id="disqualifyReason"><option value="">Choisir…</option>${reasons.map(reason=>`<option>${ctx.esc(reason)}</option>`).join('')}</select></div><div class="field"><label>Précisions</label><textarea id="disqualifyDetail"></textarea></div><div class="field"><label>Date de réactivation éventuelle</label><input id="disqualifyReactivation" type="date"></div>`,`<button class="btn" id="cancelDisqualify">Annuler</button><button class="btn danger" id="confirmDisqualify">Disqualifier</button>`);cancelDisqualify.onclick=ctx.closeModal;confirmDisqualify.onclick=async()=>{if(!disqualifyReason.value)return ctx.toast('Choisissez un motif',true);const result=await ctx.api('/api/crm/contacts/bulk',{method:'PATCH',body:JSON.stringify({ids:[contact.id],action:'disqualify',reason:disqualifyReason.value,detail:disqualifyDetail.value,reactivation_date:disqualifyReactivation.value})});Object.assign(contact,result.updated[0]);ctx.closeModal();ctx.showContact(contact.id);ctx.toast('Piste disqualifiée')}}
function mergeModal(contact,ctx){const duplicates=duplicateMap(ctx.contacts).get(contact.id)||[],candidates=ctx.contacts.filter(item=>item.id!==contact.id&&(duplicates.includes(item.id)||normalize(item.nom)===normalize(contact.nom))).slice(0,12);ctx.modal('Fusionner la fiche',`<p>Choisissez la fiche à regrouper dans <b>${ctx.esc(ctx.displayName(contact))}</b>. Les activités, relances, publications et rendez-vous seront conservés.</p><div class="merge-candidates">${candidates.map(item=>`<label><input type="radio" name="mergeSource" value="${item.id}"><span><b>${ctx.esc(ctx.displayName(item))}</b><small>${ctx.esc(item.mail||item.telephone||'Sans coordonnées')} · ${ctx.esc(item.formation||'')}</small></span></label>`).join('')||'<div class="empty">Aucun doublon potentiel détecté.</div>'}</div>`,`<button class="btn" id="cancelMerge">Annuler</button><button class="btn blue" id="confirmMerge">Fusionner</button>`);cancelMerge.onclick=ctx.closeModal;confirmMerge.onclick=async()=>{const source=document.querySelector('[name=mergeSource]:checked');if(!source)return ctx.toast('Choisissez une fiche',true);if(!confirm('Confirmer la fusion ? La fiche secondaire sera supprimée.'))return;const result=await ctx.api('/api/crm/contacts/merge',{method:'POST',body:JSON.stringify({target_id:contact.id,source_id:source.value})});Object.assign(contact,result.contact);ctx.removeContact(result.removed_id);ctx.closeModal();ctx.showContact(contact.id);ctx.toast('Fiches fusionnées')}}
function directionPage(ctx){const now=new Date(),periodStart=state.directionPeriod==='month'?new Date(now.getFullYear(),now.getMonth(),1):state.directionPeriod==='year'?new Date(now.getFullYear(),0,1):new Date(0),converted=ctx.contacts.filter(contact=>contact.statut==='Converti'&&!contact.archived_at&&dateValue(contact.converted_at||contact.updated_at||contact.created_at)>=periodStart),formationKey=contact=>contact.formation==='DESP'?`DESP ${contact.desp_type||'INITIAL'}`:contact.formation||'Non renseignée',costFor=contact=>Number(contact.cout_estime||ctx.settings.direction_costs?.[formationKey(contact)]||0),priceFor=contact=>Number(contact.prix_vente||0),turnover=converted.reduce((sum,c)=>sum+priceFor(c),0),knownMarginRows=converted.filter(c=>priceFor(c)&&costFor(c)),margin=knownMarginRows.reduce((sum,c)=>sum+priceFor(c)-costFor(c),0),centres=[...new Set([...converted.map(c=>c.lieu||'Non renseigné'),'Côte d’Azur','Paris','Auvergne'])],sessions=new Set(converted.filter(c=>c.dates_formation).map(c=>`${c.formation}|${c.lieu}|${c.dates_formation}`)).size;return ctx.header('PILOTAGE FINANCIER','Espace Direction','Chiffre d’affaires, marge identifiée et ventes par centre.')+`<nav class="dashboard-mode-tabs"><button data-dashboard-mode="acquisition">Acquisition</button><button data-dashboard-mode="direction" class="active">Direction</button></nav><section class="direction-toolbar"><div class="workspace-view-toggle"><button data-direction-period="month" class="${state.directionPeriod==='month'?'active':''}">Mois</button><button data-direction-period="year" class="${state.directionPeriod==='year'?'active':''}">Année</button><button data-direction-period="all" class="${state.directionPeriod==='all'?'active':''}">Depuis le début</button></div><button class="btn" id="directionCosts">⚙ Configurer les coûts</button></section><div class="workspace-metrics direction-metrics"><article><span>Chiffre d’affaires identifié</span><b>${money(turnover)}</b><small>${converted.length} inscription(s)</small></article><article><span>Marge connue</span><b>${money(margin)}</b><small>${knownMarginRows.length}/${converted.length} dossier(s) avec coût</small></article><article><span>Taux de marge connu</span><b>${turnover?Math.round(margin/turnover*100):0} %</b></article><article><span>Sessions vendues</span><b>${sessions}</b></article></div><section class="direction-centres">${centres.map(centre=>{const rows=converted.filter(c=>(c.lieu||'Non renseigné')===centre),ca=rows.reduce((sum,c)=>sum+priceFor(c),0),known=rows.filter(c=>priceFor(c)&&costFor(c)),centreMargin=known.reduce((sum,c)=>sum+priceFor(c)-costFor(c),0);return`<article class="card"><span>CENTRE</span><h2>${ctx.esc(centre)}</h2><div><b>${rows.length}</b><small>inscriptions</small></div><div><b>${money(ca)}</b><small>chiffre d’affaires</small></div><div><b>${money(centreMargin)}</b><small>marge connue</small></div></article>`}).join('')}</section><section class="card direction-table"><div class="card-head"><div><h2>Ventes par formation</h2><small>Les montants proviennent des fiches converties. Les coûts manquants sont signalés.</small></div></div><div class="table-wrap"><table><thead><tr><th>FORMATION</th><th>INSCRIPTIONS</th><th>CA</th><th>COÛTS CONNUS</th><th>MARGE</th></tr></thead><tbody>${[...new Set(converted.map(formationKey))].map(label=>{const rows=converted.filter(c=>formationKey(c)===label),ca=rows.reduce((sum,c)=>sum+priceFor(c),0),costs=rows.reduce((sum,c)=>sum+costFor(c),0);return`<tr><td><b>${ctx.esc(label)}</b></td><td>${rows.length}</td><td>${money(ca)}</td><td>${money(costs)}${rows.some(c=>!costFor(c))?' · incomplets':''}</td><td><b>${money(ca-costs)}</b></td></tr>`}).join('')||'<tr><td colspan="5" class="empty">Aucune inscription sur cette période.</td></tr>'}</tbody></table></div></section>`}
function bindDirection(ctx){document.querySelectorAll('[data-direction-period]').forEach(button=>button.onclick=()=>{state.directionPeriod=button.dataset.directionPeriod;ctx.render()});document.querySelector('#directionCosts')?.addEventListener('click',()=>{const labels=['APS','A3P','SSIAP 1','SSIAP 3','Chauffeur VTC','DESP INITIAL','DESP VAE'];ctx.modal('Coûts moyens par formation',`<p>Ces coûts servent uniquement au calcul de la marge lorsqu’aucun coût individuel n’est renseigné dans la fiche.</p><div class="fields">${labels.map(label=>`<div class="field"><label>${ctx.esc(label)}</label><input type="number" min="0" step="1" data-direction-cost="${ctx.esc(label)}" value="${ctx.esc(ctx.settings.direction_costs?.[label]||'')}"></div>`).join('')}</div>`,`<button class="btn" id="cancelDirectionCosts">Annuler</button><button class="btn blue" id="saveDirectionCosts">Enregistrer</button>`);cancelDirectionCosts.onclick=ctx.closeModal;saveDirectionCosts.onclick=async()=>{const costs={};document.querySelectorAll('[data-direction-cost]').forEach(input=>{if(input.value)costs[input.dataset.directionCost]=input.value});Object.assign(ctx.settings,await ctx.api('/api/crm/settings',{method:'PATCH',body:JSON.stringify({direction_costs:costs})}));ctx.closeModal();ctx.toast('Coûts enregistrés');ctx.render()}})}
function enhancedActivityPage(ctx,initial='all'){
 state.activityTab=initial==='publications'?'publications':initial==='mentions'?'mentions':'all';
 activityPage(ctx,initial);
 const toolbar=document.querySelector('.activity-center-toolbar');
 if(!toolbar)return;
 const settings=document.createElement('button');
 settings.className='btn';
 settings.textContent='⚙ Préférences';
 settings.onclick=()=>{
  ctx.modal('Préférences de notifications',`<label class="notification-setting"><input id="notificationMentions" type="checkbox" ${ctx.settings.notification_mentions!==false?'checked':''}><span><b>Mentions et réponses</b><small>Afficher les notifications lorsque votre prénom est mentionné.</small></span></label><label class="notification-setting"><input id="notificationSystem" type="checkbox" ${ctx.settings.notification_system!==false?'checked':''}><span><b>Activité du CRM</b><small>Afficher les changements de statut et les actions commerciales.</small></span></label>`,`<button class="btn" id="cancelNotificationSettings">Annuler</button><button class="btn blue" id="saveNotificationSettings">Enregistrer</button>`);
  const cancel=document.querySelector('#cancelNotificationSettings'),save=document.querySelector('#saveNotificationSettings'),mentions=document.querySelector('#notificationMentions'),system=document.querySelector('#notificationSystem');
  if(cancel)cancel.onclick=ctx.closeModal;
  if(save)save.onclick=async()=>{
   Object.assign(ctx.settings,await ctx.api('/api/crm/settings',{method:'PATCH',body:JSON.stringify({notification_mentions:mentions.checked,notification_system:system.checked})}));
   ctx.closeModal();
   ctx.toast('Préférences enregistrées');
  };
 };
 toolbar.appendChild(settings);
}
function createContactModal(ctx){ctx.modal('Créer une nouvelle piste',`<div class="fields"><div class="field"><label>Prénom</label><input id="workspaceNewFirst"></div><div class="field"><label>Nom</label><input id="workspaceNewLast"></div><div class="field"><label>Téléphone</label><input id="workspaceNewPhone" type="tel"></div><div class="field"><label>E-mail</label><input id="workspaceNewEmail" type="email"></div><div class="field"><label>Formation</label><select id="workspaceNewTraining"><option>APS</option><option>A3P</option><option>DESP</option><option>SSIAP 1</option><option>SSIAP 3</option><option>Chauffeur VTC</option></select></div><div class="field"><label>Lieu</label><select id="workspaceNewLocation"><option>Paris</option><option>Côte d’Azur</option><option>Auvergne</option></select></div><div class="field"><label>Origine</label><select id="workspaceNewOrigin"><option>Ajout manuel</option><option>Google</option><option>Site internet</option><option>Simulateur VAE</option><option>Mon Compte Formation</option><option>Calendly</option><option>META</option><option>Autre</option></select></div><div class="field"><label>Commercial</label><select id="workspaceNewCommercial">${ctx.C.team.map(member=>`<option value="${ctx.esc(member.first_name)}" ${member.first_name===ctx.C.first_name?'selected':''}>${ctx.esc(member.name)}</option>`).join('')}</select></div></div>`,`<button class="btn" id="cancelWorkspaceContact">Annuler</button><button class="btn blue" id="saveWorkspaceContact">Créer la piste</button>`);const trainingSelect=document.getElementById('workspaceNewTraining');
 const locationSelect=document.getElementById('workspaceNewLocation');
 trainingSelect.addEventListener('change',()=>{
  const coteAzurOnly=trainingSelect.value==='SSIAP 3';
  for(const option of locationSelect.options)option.disabled=coteAzurOnly&&option.value!=='Côte d’Azur';
  if(coteAzurOnly)locationSelect.value='Côte d’Azur';
 });
 cancelWorkspaceContact.onclick=ctx.closeModal;saveWorkspaceContact.onclick=async()=>{if(!workspaceNewFirst.value&&!workspaceNewLast.value)return ctx.toast('Renseignez au moins un nom',true);saveWorkspaceContact.disabled=true;try{const contact=await ctx.api('/api/crm/contacts',{method:'POST',body:JSON.stringify({prenom:workspaceNewFirst.value,nom:workspaceNewLast.value,telephone:workspaceNewPhone.value,mail:workspaceNewEmail.value,formation:workspaceNewTraining.value,lieu:workspaceNewLocation.value,origine:workspaceNewOrigin.value,commercial:workspaceNewCommercial.value})});ctx.contacts.unshift(contact);ctx.closeModal();ctx.showContact(contact.id);ctx.toast('Nouvelle piste créée')}catch(error){saveWorkspaceContact.disabled=false;ctx.toast(error.message,true)}}}
function addCalendarFilters(ctx){const toolbar=document.querySelector('.calendar-pro-toolbar');if(!toolbar||document.querySelector('.calendar-filterbar'))return;const bar=document.createElement('section');bar.className='calendar-filterbar';bar.innerHTML=`<select id="calendarFilterFormation">${filterOptions(ctx.contacts.map(c=>c.formation),'','Toutes les formations',ctx.esc)}</select><select id="calendarFilterOrigin">${filterOptions(ctx.contacts.map(sourceLabel),'','Toutes les origines principales',ctx.esc)}</select><select id="calendarFilterHost">${filterOptions(ctx.appointments().map(item=>item.host_name),'','Tous les commerciaux',ctx.esc)}</select><select id="calendarFilterType">${filterOptions(ctx.appointments().map(item=>item.name||item.event_type_name),'','Tous les types de RDV',ctx.esc)}</select>`;toolbar.insertAdjacentElement('afterend',bar);const apply=()=>{document.querySelectorAll('.calendar-pro-event').forEach(card=>{const id=card.querySelector('[data-appointment-response]')?.dataset.appointmentResponse,appointment=ctx.appointments().find(item=>String(item.id)===String(id)),contact=ctx.contacts.find(item=>String(item.id)===String(appointment?.contact_id))||appointment?.contact||{},show=(!calendarFilterFormation.value||contact.formation===calendarFilterFormation.value)&&(!calendarFilterOrigin.value||sourceLabel(contact)===calendarFilterOrigin.value)&&(!calendarFilterHost.value||appointment?.host_name===calendarFilterHost.value)&&(!calendarFilterType.value||(appointment?.name||appointment?.event_type_name)===calendarFilterType.value);card.hidden=!show})};bar.querySelectorAll('select').forEach(select=>select.oninput=apply)}
function enhancedCalendarPage(ctx){calendarPage(ctx);addCalendarFilters(ctx);const observer=new MutationObserver(()=>addCalendarFilters(ctx));observer.observe(ctx.page,{childList:true,subtree:true});setTimeout(()=>observer.disconnect(),120000)}
function directionComparison(ctx){if(state.directionPeriod==='all')return;const now=new Date(),currentStart=state.directionPeriod==='month'?new Date(now.getFullYear(),now.getMonth(),1):new Date(now.getFullYear(),0,1),previousStart=state.directionPeriod==='month'?new Date(now.getFullYear(),now.getMonth()-1,1):new Date(now.getFullYear()-1,0,1),previousEnd=state.directionPeriod==='month'?new Date(now.getFullYear(),now.getMonth(),1):new Date(now.getFullYear(),0,1),lastYearStart=new Date(currentStart),lastYearEnd=new Date(now);lastYearStart.setFullYear(lastYearStart.getFullYear()-1);lastYearEnd.setFullYear(lastYearEnd.getFullYear()-1);const sum=(start,end)=>ctx.contacts.filter(contact=>contact.statut==='Converti'&&dateValue(contact.converted_at||contact.updated_at||contact.created_at)>=start&&dateValue(contact.converted_at||contact.updated_at||contact.created_at)<end).reduce((total,contact)=>total+Number(contact.prix_vente||0),0),current=sum(currentStart,new Date(now.getTime()+1)),previous=sum(previousStart,previousEnd),lastYear=sum(lastYearStart,lastYearEnd),delta=reference=>reference?Math.round((current-reference)/reference*100):current?100:0;document.querySelector('.direction-toolbar')?.insertAdjacentHTML('afterend',`<section class="direction-comparison"><div><span>Période affichée</span><b>${money(current)}</b></div><div><span>Vs période précédente</span><b class="${delta(previous)>=0?'positive':'negative'}">${delta(previous)>=0?'↑':'↓'} ${Math.abs(delta(previous))} %</b><small>${money(previous)}</small></div><div><span>Vs année précédente</span><b class="${delta(lastYear)>=0?'positive':'negative'}">${delta(lastYear)>=0?'↑':'↓'} ${Math.abs(delta(lastYear))} %</b><small>${money(lastYear)}</small></div></section>`)}
function enhancedBindDirection(ctx){bindDirection(ctx);directionComparison(ctx)}
window.CRMWorkspace={listPage,bindList,remindersPage,calendarPage:enhancedCalendarPage,activityPage:enhancedActivityPage,enhanceTemplates,enhanceContact:enhanceContactWithCompleteness,refreshContactCompleteness,bindContactActions,directionPage,bindDirection:enhancedBindDirection,nextAction,sourceLabel,sourceLabels,originBadge,contactCompleteness,contactCompletenessDetails,priority,disqualifyModal,createContactModal};
})();
