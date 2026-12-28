const C=window.CRM_CONFIG,PRIMARY_EXCLUDED_STATUSES=new Set(['Prochain RDV inscription','POEI','Session FT','Def MOB','Financement FT en cours','Financement FT refusé']),S=C.statuses.filter(status=>!PRIMARY_EXCLUDED_STATUSES.has(status)),SECONDARY_STATUSES=['Prochain RDV inscription','Financement FT en cours','Financement FT refusé','Def MOB','POEI','C2P en cours','Transition pro','Marché FT'];let contacts=[],templates={email:[],sms:[]},formationSessions={},notifications=[],callbackRequests=[],callbackRequestPendingCount=0,crmAppointments=[],crmSettings={},statusFilter='',callbackRequestFilter='pending',callbackRequestSearch='',calendarSelectedDate,reminderSelectedDate,reminderShowAll=false,dashboardPeriod='today',dashboardOffset=0,dashboardMode='acquisition',leadScoreSort='',visibleLeadIds=[],activeWedofContactId='',activeCalendlyContactId='';const selectedLeadIds=new Set(),page=document.querySelector('#page');
const callComposerRoot=document.querySelector('#callComposerRoot');
const CALENDLY_AVAILABILITY_WINDOW_DAYS=7;
const calendlyBookingsInFlight=new Set();
const CALENDLY_APPOINTMENT_PAST_DELAY_MS=2*60*60*1000;
const CALENDLY_COMPLETED_RESPONSE_STATUSES=new Set(['answered','no_answer']);
const CRM_SALE_PRICES=()=>C.fee_grids;
function crmSessionFeeYear(dates=''){
 const label=String(dates||'').normalize('NFD').replace(/[\u0300-\u036f]/g,'').toLowerCase();
 const years=label.match(/\b20\d{2}\b/g)||[];
 if(!years.length)return C.fee_year;
 const months=['janvier','fevrier','mars','avril','mai','juin','juillet','aout','septembre','octobre','novembre','decembre'];
 const range=label.match(/(?:^|\bdu\s+)\d{1,2}(?:er)?\s+([a-z]+)\s+au\s+\d{1,2}(?:er)?\s+([a-z]+)/);
 const crossesYear=years.length===1&&range&&months.includes(range[2])&&months.indexOf(range[1])>months.indexOf(range[2]);
 return Math.max(2026, Math.min(C.fee_year, Number(years[0])-(crossesYear?1:0)));
}
function isSsiap3(label){
 return /\bSSIAP[\s_-]*(?:3|III|TROIS)\b/i.test(label)||/chef de service de s[ée]curit[ée] incendie/i.test(label);
}
function crmSalePriceFor(formation,despType='',dates='',formula=''){
 const prices=CRM_SALE_PRICES()[crmSessionFeeYear(dates)];
 const normalized=String(formation||'').trim().toUpperCase();
 if(normalized==='DESP')return prices[String(despType||'').trim().toUpperCase()==='VAE'?'DESP_VAE':'DESP_INITIAL'];
 if(['VAE','VAE DESP','DESP VAE'].includes(normalized))return prices.DESP_VAE;
 if(normalized==='VTC'||normalized==='CHAUFFEUR VTC')return prices.VTC;
 if(isSsiap3(normalized))return prices.SSIAP_3;
 if(normalized.startsWith('SSIAP'))return formula==='ssiap-1'?prices.SSIAP_1_SEUL:prices.SSIAP_1;
 return prices[normalized]??null;
}
const calendlyAppointmentCutoff=appointment=>new Date(appointment?.start_time||0).getTime()+CALENDLY_APPOINTMENT_PAST_DELAY_MS;
const calendlyAppointmentHasResult=appointment=>CALENDLY_COMPLETED_RESPONSE_STATUSES.has(appointment?.response_status);
const calendlyAppointmentIsUpcoming=(appointment,now=Date.now())=>appointment?.status!=='canceled'&&!calendlyAppointmentHasResult(appointment)&&calendlyAppointmentCutoff(appointment)>=now;
const calendlyAppointmentIsPast=(appointment,now=Date.now())=>appointment?.status!=='canceled'&&(calendlyAppointmentHasResult(appointment)||calendlyAppointmentCutoff(appointment)<now);
const escapeHtml=s=>String(s??'').replace(/[&<>'"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;',"'":'&#39;','"':'&quot;'}[c]));
const esc=s=>escapeHtml(String(s??'').replace(/rendez-vouss/gi,'rendez-vous'));
const api=async(url,opt={})=>{if(C.external_meta)return window.CRMExternalMeta.api(url,opt);const{timeout=20000,...requestOptions}=opt,controller=new AbortController(),timer=setTimeout(()=>controller.abort(),timeout);try{const r=await fetch(url,{headers:{'Content-Type':'application/json'},...requestOptions,signal:requestOptions.signal||controller.signal});if(!r.ok){const payload=await r.json().catch(()=>({})),error=Error(payload.error||'Une erreur est survenue');error.status=r.status;error.reason=payload.reason;throw error}return r.status===204?null:r.json()}catch(error){if(error.name==='AbortError')throw Error('Le serveur met trop de temps à répondre. Réessayez dans quelques secondes.');throw error}finally{clearTimeout(timer)}};
let toastTimer,pendingStatusSaves=0;
const toast=(m,bad=false,pending=false)=>{const t=document.querySelector('#toast');clearTimeout(toastTimer);t.textContent=m;t.className=`toast is-visible ${bad?'is-error':pending?'is-pending':'is-success'}`;t.setAttribute('role',bad?'alert':'status');t.setAttribute('aria-live',bad?'assertive':'polite');if(!pending)toastTimer=setTimeout(()=>t.classList.remove('is-visible'),bad?7000:4500)};
const beginStatusSave=message=>{pendingStatusSaves+=1;toast(message,false,true)};
const finishStatusSave=(message,bad=false)=>{pendingStatusSaves=Math.max(0,pendingStatusSaves-1);toast(pendingStatusSaves?'Enregistrement en cours…':message,bad&&pendingStatusSaves===0,pendingStatusSaves>0)};
const statusSaveControls=()=>document.querySelectorAll('[data-primary-step],[data-secondary-step],#addSecondaryTimeline,#removeSecondaryTimeline');
window.addEventListener('beforeunload',event=>{if(!pendingStatusSaves)return;event.preventDefault();event.returnValue=''})
const initials=c=>`${(c.prenom||'?')[0]}${(c.nom||'')[0]}`.toUpperCase();
const formatFirstName=window.CRMDocumentTitle.formatFirstName;
const formatLastName=window.CRMDocumentTitle.formatLastName;
const displayName=window.CRMDocumentTitle.displayName;
function formatContactPhone(value){
 const raw=String(value??'').trim();
 if(!raw)return'';
 const digits=raw.replace(/\D/g,'');
 if(/^0[1-9]\d{8}$/.test(digits))return digits.match(/\d{2}/g).join(' ');
 const international=digits.match(/^(?:0033|33)0?([1-9]\d{8})$/);
 if(!international)return raw;
 const national=international[1];
 return `+33 ${national[0]} ${national.slice(1).match(/\d{2}/g).join(' ')}`;
}
function compactContactPhone(value){
 const raw=String(value??'').trim();
 if(!raw)return'';
 if(!/^[+\d\s().-]+$/.test(raw))return raw;
 const digits=raw.replace(/\D/g,'');
 return `${raw.startsWith('+')?'+':''}${digits}`;
}
const contactFormPayload=form=>{const payload=Object.fromEntries(new FormData(form));if('telephone' in payload)payload.telephone=compactContactPhone(payload.telephone);return C.external_meta?window.CRMExternalMeta.formPayload(form,payload):payload};
const contactSaveIsCurrent=(saveRevision,currentRevision)=>saveRevision===currentRevision;
async function copyContactCoordinate(value){
 const text=String(value??'');
 if(!text)return false;
 try{
  if(!navigator.clipboard?.writeText)throw Error('Clipboard API unavailable');
  await navigator.clipboard.writeText(text);
  return true;
 }catch(_){
  const area=document.createElement('textarea');
  area.value=text;
  area.setAttribute('readonly','');
  area.style.cssText='position:fixed;opacity:0;pointer-events:none';
  document.body.appendChild(area);
  area.select();
  try{
   if(!document.execCommand('copy'))throw Error('Copy command failed');
   return true;
  }finally{area.remove()}
 }
}
const contactCoordinateSummary=contact=>[contact.mail,formatContactPhone(contact.telephone)].filter(Boolean).join(' · ')||'Coordonnées à compléter';
const contactInStore=id=>contacts.find(contact=>String(contact.id)===String(id));
const contactReturnSection=(search=location.search,section=C.section)=>new URLSearchParams(search).get('retour')==='pistes'||section==='pistes'?'pistes':'contacts';
const contactListUrl=section=>section==='pistes'?'/crm/pistes':'/crm/contacts';
const contactBackLabel=section=>C.external_meta?'Nouveaux META':section==='pistes'?'Toutes les pistes':'Tous les contacts';
const contactBackLink=section=>`<a class="btn back-contact" id="backList" href="${contactListUrl(section)}">← ${contactBackLabel(section)}</a>`;
const contactSheetUrl=(id,section=C.section)=>`/crm/${C.external_meta?'pistes':'contacts'}?fiche=${encodeURIComponent(id)}${section==='pistes'?'&retour=pistes':''}`;
function openContactInNewTab(id){const opened=window.open(contactSheetUrl(id),'_blank','noopener');if(opened)opened.opener=null}
function mergeContactInStore(id,values){const stored=contactInStore(id);if(stored)Object.assign(stored,values);return stored}
const parisDateKey=value=>{const date=new Date(value),parts=Number.isNaN(date.getTime())?[]:new Intl.DateTimeFormat('fr-FR',{timeZone:'Europe/Paris',year:'numeric',month:'2-digit',day:'2-digit'}).formatToParts(date);return ['year','month','day'].map(type=>parts.find(part=>part.type===type)?.value||'').join('-')};
const relativeSync=value=>{if(!value)return'pas encore synchronisé';const date=new Date(value);if(Number.isNaN(date.getTime()))return'pas encore synchronisé';const time=new Intl.DateTimeFormat('fr-FR',{timeZone:'Europe/Paris',hour:'2-digit',minute:'2-digit'}).format(date),isToday=parisDateKey(date)===parisDateKey(new Date()),seconds=Math.max(0,Math.round((Date.now()-date.getTime())/1000));if(isToday&&seconds<60)return'il y a moins d’une minute';if(isToday&&seconds<3600)return`il y a ${Math.floor(seconds/60)} min`;if(isToday)return`aujourd’hui à ${time}`;const day=new Intl.DateTimeFormat('fr-FR',{timeZone:'Europe/Paris',day:'2-digit',month:'2-digit',year:'numeric'}).format(date);return`le ${day} à ${time}`};
const contactContactActivityKinds=new Set(['appel','email','sms','demande_rappel']);
const contactLastContact=c=>{
 const activityContacts=(c.activities||[]).filter(a=>contactContactActivityKinds.has(a.kind)&&a.date).map(a=>({date:a.date}));
 const answeredAppointments=window.CRMAppointmentState.rowsForContact(c.id,crmAppointments).filter(a=>a.response_status==='answered').map(a=>({date:a.response_status_updated_at||a.start_time})).filter(a=>a.date);
 return [...activityContacts,...answeredAppointments].sort((a,b)=>new Date(b.date)-new Date(a.date))[0];
};
const contactJourney=c=>c.formation==='DESP'&&c.desp_type?`${c.formation} · Parcours ${c.desp_type}`:(c.formation||'Formation à définir');
const contactFormationOptions = ['APS', 'A3P', 'DESP', 'SSIAP 1', 'SSIAP 2', 'SSIAP 3', 'Chauffeur VTC', 'Parcours sécurité en alternance'];
const contactFormationTone=c=>{const formation=String(c?.formation||'').trim().toUpperCase();if(formation==='A3P')return'formation-a3p';if(formation==='APS')return'formation-aps';if(formation==='VTC'||formation==='CHAUFFEUR VTC')return'formation-vtc';if(formation==='DESP'||formation==='VAE'||formation==='DESP VAE')return'formation-desp';if(formation.startsWith('SSIAP'))return'formation-ssiap';return'formation-empty'};
const isFranceTravailFundingFileEligible=(formation,despType='')=>String(formation||'').trim().toUpperCase()==='A3P'||(String(formation||'').trim().toUpperCase()==='DESP'&&String(despType||'').trim().toUpperCase()==='INITIAL');
const isDespVae=c=>String(c?.formation||'').trim().toUpperCase()==='DESP'&&String(c?.desp_type||'').trim().toUpperCase()==='VAE';
const needsCnaps=c=>['APS','A3P'].includes(String(c?.formation||'').trim().toUpperCase());
const needsCnapsTracking=c=>needsCnaps(c)&&String(c?.carte_pro||'').trim().toUpperCase()!=='OUI';
const contactCnapsStatusLabels={accepted:'Accepté',transmitted:'Transmis',in_review:'En instruction',registered:'Enregistré',refused:'Refusé',no_result:'Aucun résultat',unknown:'Inconnu'};
function contactCnapsStatusDetails(c){
 if(!needsCnaps(c))return null;
 const hasDeclaredCard=String(c.carte_pro||'').trim().toUpperCase()==='OUI';
 if(hasDeclaredCard||c.integration_score?.regulatory_source==='verified_cnaps_title')return{status:'professional_card',label:'Carte professionnelle'};
 const value=String(c?.integration_score?.normalized_cnaps_status||'unknown');
 const status=contactCnapsStatusLabels[value]?value:'unknown';
 return{status,label:contactCnapsStatusLabels[status]};
}
function contactCnapsStatusMarkup(c, {inHeader = true} = {}){
 const details=contactCnapsStatusDetails(c);
 if(!details)return inHeader?'<span class="contact-cnaps-status" id="contactCnapsStatus" hidden></span>':'';
 const separator=details.status==='professional_card'?' - ':' · ';
 const anchor=inHeader?' id="contactCnapsStatus"':'';
 return `<span class="contact-cnaps-status ${details.status}"${anchor} aria-label="Statut CNAPS : ${esc(details.label)}">CNAPS${separator}${esc(details.label)}</span>`;
}
function renderContactCnapsStatus(c){const current=document.querySelector('#contactCnapsStatus');if(current)current.outerHTML=contactCnapsStatusMarkup(c)}
const isActiveLead=c=>!['Converti','Disqualifié'].includes(c.statut);
const NEW_META_PIPELINE_STATUS='Nouveaux META';
const CPF_PENDING_PIPELINE_STATUS='CPF à traiter';
const FT_PENDING_PIPELINE_STATUS='Financement FT en cours';
const FT_REVIEW_PIPELINE_STATUS='Financement FT à vérifier';
let ftPendingFolders=null;
const ftPendingContacts=new Set(),ftPendingIds=new Set();
function setFtPendingFolders(folders){
 ftPendingFolders=folders;
 ftPendingContacts.clear();
 ftPendingIds.clear();
 for(const folder of folders||[]){
  ftPendingIds.add(String(folder.folder_id));
  if(folder.contact_id)ftPendingContacts.add(String(folder.contact_id));
 }
}
const isFolderQueue=status=>status===CPF_PENDING_PIPELINE_STATUS||status===FT_PENDING_PIPELINE_STATUS;
let cpfPendingFolders=null;
let cpfHiddenFolders=[],cpfVisibilitySaving=false,cpfVisibilityRevision=0;
const MISSING_RELANCE_PIPELINE_STATUS='À relancer sans relance programmée';
const contactPipelineStatuses=c=>{
 const statuses=new Set([c.statut,c.statut_secondaire].filter(Boolean));
 const pending=ftPendingContacts.has(String(c.id));
 const declared=statuses.delete(FT_PENDING_PIPELINE_STATUS);
 const eligible=!contactExcludesFranceTravail(c);
 const internal=eligible&&String(c.financement_ft||'').trim().toUpperCase()==='OUI'?String(c.statut_demande_financement_ft||'').trim():'';
 const fundingStatus=pending?'en_cours_instruction':internal==='en_cours_instruction'?'':internal;
 if(pending)statuses.delete('Financement FT refusé');
 else if(eligible&&(declared||internal==='en_cours_instruction')&&!['acceptee','refusee','annulee'].includes(internal))statuses.add(FT_REVIEW_PIPELINE_STATUS);
 if(fundingStatus==='en_cours_instruction')statuses.add('Financement FT en cours');
 if(fundingStatus==='refusee')statuses.add('Financement FT refusé');
 return [...statuses];
};
const contactHasAnyPipelineStatus=(c,status)=>contactPipelineStatuses(c).includes(status);
const contactHasPipelineStatus=(c,status)=>{
 if(status===FT_PENDING_PIPELINE_STATUS)return Boolean(c.ft_folder_id)||ftPendingContacts.has(String(c.id));
 if(status===CPF_PENDING_PIPELINE_STATUS)return Boolean(c.cpf_folder_id)&&!c.ft_folder_id;
 if(!isActiveLead(c))return false;
 if(status===MISSING_RELANCE_PIPELINE_STATUS)return !c.archived_at&&relanceStatusDetails(c)?.tone==='missing';
 const isMeta=canonicalCrmOrigin(c)==='META';
 if(status===NEW_META_PIPELINE_STATUS)return isMeta&&contactHasAnyPipelineStatus(c,'Nouveaux');
 if(status==='Nouveaux')return !isMeta&&contactHasAnyPipelineStatus(c,status);
 return contactHasAnyPipelineStatus(c,status);
};
const manualNextActionValue=c=>String(c?.prochaine_action_manuelle||'').trim();
const nextProgrammedAppointmentDate=c=>{
 if(!contactHasAnyPipelineStatus(c,'RDV programmé'))return'';
 return window.CRMAppointmentState.dateLabel(c.id,crmAppointments);
};
function isTelephoneAppointment(appointment){
 const rawLocation=typeof appointment?.location==='string'?appointment.location:'',location=appointment?.location&&typeof appointment.location==='object'?appointment.location:{},kind=String(location.kind||location.type||appointment?.location_kind||rawLocation).toLowerCase();
 const text=[appointment?.name,appointment?.event_type_name,typeof appointment?.location==='string'?appointment.location:'',location.location].filter(Boolean).join(' ').normalize('NFD').replace(/[\u0300-\u036f]/g,'').toLowerCase();
 return ['outbound_call','inbound_call','phone','telephone'].includes(kind)||/(telephoni|appel|phone|call)/.test(text);
}
function nextTelephoneAppointment(c,now=Date.now()){
 const appointments=window.CRMAppointmentState.rowsForContact(c.id,crmAppointments).filter(appointment=>{const start=Date.parse(appointment?.start_time||''),status=String(appointment?.status||'active').toLowerCase();return isTelephoneAppointment(appointment)&&!['canceled','cancelled'].includes(status)&&!calendlyAppointmentHasResult(appointment)&&Number.isFinite(start)&&start>now});
 return window.CRMAppointmentState.nextAppointment(c.id,appointments,now);
}
function telephoneAppointmentLabel(c,now=Date.now()){
 const appointment=nextTelephoneAppointment(c,now);
 if(!appointment)return'Aucun rendez-vous programmé';
 const date=new Date(appointment.start_time),day=new Intl.DateTimeFormat('fr-FR',{timeZone:'Europe/Paris',day:'2-digit',month:'2-digit',year:'numeric'}).format(date),time=new Intl.DateTimeFormat('fr-FR',{timeZone:'Europe/Paris',hour:'2-digit',minute:'2-digit',hour12:false}).format(date);
 return`${day} à ${time}`;
}
function renderContactNextTelephoneAppointment(c){
 const value=document.querySelector('#nextTelephoneAppointmentValue');
 if(!value)return;
 const appointment=nextTelephoneAppointment(c);
 value.textContent=telephoneAppointmentLabel(c);
 value.closest('.next-telephone-appointment')?.classList.toggle('empty',!appointment);
}
function activeRelanceMotif(c){
 const activeDate=String(c?.relance_date||'').trim();
 const relance=(c?.relances||[]).find(item=>item?.status==='scheduled'&&item.scheduled_date===activeDate);
 return String(relance?.motif||'').trim();
}
function relanceActionWithMotif(c,label){
 const motif=activeRelanceMotif(c),value=String(label||'');
 return motif&&/^Relance (?:prévue|en retard)/.test(value)?`${value} - Motif : ${motif}`:value;
}
function relanceStatusDetails(c,today=parisDateKey(new Date())){
 if(!contactPipelineStatuses(c).includes('A relancer'))return null;
 const value=String(c.relance_date||'').trim(),parts=value.match(/^(\d{4})-(\d{2})-(\d{2})$/);
 if(parts){
  const parsed=new Date(`${value}T12:00:00Z`);
  if(!Number.isNaN(parsed.getTime())&&parsed.toISOString().slice(0,10)===value){
   if(value<today)return{tone:'overdue',label:`Relance en retard depuis le ${parts[3]}/${parts[2]}/${parts[1]}`};
   return{tone:'scheduled',label:`Relance prévue le ${parts[3]}/${parts[2]}/${parts[1]}`};
  }
 }
 return{tone:'missing',label:'Aucune relance prévue'};
}
function contactRelanceStatusMarkup(c){const details=relanceStatusDetails(c);return details?`<small class="pipeline-relance-date ${details.tone==='scheduled'?'':details.tone}">${esc(details.label)}</small>`:''}
function renderContactPrimaryStatus(c){
 document.querySelectorAll('[data-primary-step]').forEach((step,i)=>{
  step.classList.toggle('current',step.dataset.primaryStep===c.statut);
  step.classList.toggle('done',i<S.indexOf(c.statut));
 });
 const statusBadge=document.querySelector('.contact-header-statuses .badge');
 if(statusBadge)statusBadge.outerHTML=badge(c.statut);
}
function renderContactAppointmentSummary(c){
 if(new URLSearchParams(location.search).get('fiche')!==String(c.id))return;
 renderContactPrimaryStatus(c);
 const counts=document.querySelector('.contact-activity-summary');
 if(counts)counts.outerHTML=contactHeaderActivitySummary(c);
 renderContactNextTelephoneAppointment(c);
}
function replaceContactAppointments(contactId,appointments){
 crmAppointments=window.CRMAppointmentState.replaceContact(crmAppointments,contactId,appointments);
 const contact=contactInStore(contactId);
 if(contact)contact.activity_counts={...(contact.activity_counts||{}),appointments:window.CRMAppointmentState.contactAppointments(contactId,crmAppointments).length};
 if(contact)renderContactAppointmentSummary(contact);
 document.querySelector('#activityFilters')?.dispatchEvent(new Event('crm:refresh'));
}
function sortVisibleAppointmentRows(rows,appointments,status=statusFilter){
 const list=[...(rows||[])];
 if(status!=='RDV programmé')return list;
 const rowsById=new Map(list.map(row=>[String(row.dataset.id),row]));
 const visibleContacts=list.map(row=>contactInStore(row.dataset.id)).filter(Boolean);
 return window.CRMAppointmentState.sortContactsByNextAppointment(visibleContacts,appointments)
  .map(contact=>rowsById.get(String(contact.id))).filter(Boolean);
}
function updateVisibleAppointmentData(){
 const rows=[...document.querySelectorAll('#resultTable tr[data-id]')];
 rows.forEach(row=>{
  const contact=contactInStore(row.dataset.id);
  if(!contact)return;
  const activities=row.querySelector('[data-crm-cell="activities"]');
  const status=row.querySelector('[data-crm-cell="status"]');
  if(activities)(activities.querySelector('.crm-row-link')||activities).innerHTML=listActivityBadges(contact);
  if(status)(status.querySelector('.crm-row-link')||status).innerHTML=contactPipelineStatusMarkup(contact);
 });
 const body=document.querySelector('#resultTable tbody');
 if(body&&statusFilter==='RDV programmé')sortVisibleAppointmentRows(rows,crmAppointments).forEach(row=>body.appendChild(row));
}
const contactPipelineStatusMarkup=c=>{
 const appointmentDate=nextProgrammedAppointmentDate(c),relanceMarkup=contactRelanceStatusMarkup(c);
 return `<div class="pipeline-status-stack">${contactPipelineStatuses(c).map(badge).join(' ')}${appointmentDate?`<small class="pipeline-appointment-date">${esc(appointmentDate)}</small>`:''}${relanceMarkup}</div>`;
};
const pipelineOverviewStatuses=()=>[...new Set([...S.flatMap(status=>status==='Nouveaux'?[status,NEW_META_PIPELINE_STATUS]:[status]),...SECONDARY_STATUSES].map(status=>status==='Disqualifié'?CPF_PENDING_PIPELINE_STATUS:status).flatMap(status=>status==='A relancer'?[status,MISSING_RELANCE_PIPELINE_STATUS]:status===FT_PENDING_PIPELINE_STATUS?[status,FT_REVIEW_PIPELINE_STATUS]:[status]))];
const timelineButtons=(statuses,current,kind,confirmed=false)=>statuses.map((status,index)=>`<button type="button" data-${kind}-step="${esc(status)}" class="${status===current?'current':index<statuses.indexOf(current)?'done':''}">${esc(kind==='secondary'&&status===FT_PENDING_PIPELINE_STATUS&&!confirmed?FT_REVIEW_PIPELINE_STATUS:status)}</button>`).join('');
const secondaryTimelineRow=(current,confirmed=false)=>`<div class="timeline-row"><div class="timeline timeline-secondary">${timelineButtons(SECONDARY_STATUSES,current,'secondary',confirmed)}</div><button type="button" class="timeline-toggle timeline-remove" id="removeSecondaryTimeline" aria-label="Retirer la deuxième timeline" title="Retirer la deuxième timeline">−</button></div>`;
const contactTimelines=c=>`<div class="timelines"><div class="timeline-row"><div class="timeline timeline-primary">${timelineButtons(S,c.statut,'primary')}</div>${c.statut_secondaire?'':`<button type="button" class="timeline-toggle timeline-add" id="addSecondaryTimeline" aria-label="Ajouter une deuxième timeline" title="Ajouter une deuxième timeline">+</button>`}</div>${c.statut_secondaire?secondaryTimelineRow(c.statut_secondaire,ftPendingContacts.has(String(c.id))):''}</div>`;
function updateLeadCount(){const count=contacts.filter(c=>c.statut==='Nouveaux').length;if(leadCount)leadCount.textContent=count}
const fmt=d=>d?new Intl.DateTimeFormat('fr-FR',{dateStyle:'medium',timeStyle:'short'}).format(new Date(d)):'—';
const mentionAliases=()=>new Map((C.team||[]).map(member=>[String(member.first_name||'').toLocaleLowerCase('fr-FR'),member]));
function richText(value){const aliases=mentionAliases();return esc(value).replace(/(^|[^\wÀ-ÿ])@([\wÀ-ÿ'-]+)/gu,(match,prefix,name)=>aliases.has(name.toLocaleLowerCase('fr-FR'))?`${prefix}<span class="mention">@${name}</span>`:match)}
function bindMentions(input){
 const menu=document.createElement('div'),confirmation=document.createElement('div');menu.className='mention-menu';menu.hidden=true;confirmation.className='mention-confirmation';input.insertAdjacentElement('afterend',menu);menu.insertAdjacentElement('afterend',confirmation);
 const state=()=>{const before=input.value.slice(0,input.selectionStart),match=before.match(/(?:^|\s)@([\wÀ-ÿ'-]*)$/u);return match?{query:match[1],start:input.selectionStart-match[1].length-1}:null};
 const refresh=()=>{const current=state(),aliases=mentionAliases(),named=[...input.value.matchAll(/@([\wÀ-ÿ'-]+)/gu)].map(match=>aliases.get(match[1].toLocaleLowerCase('fr-FR'))).filter(Boolean);confirmation.innerHTML=named.length?`Mention${named.length>1?'s':''} : ${[...new Map(named.map(x=>[x.email,x])).values()].map(x=>`<span class="mention">@${esc(x.first_name)}</span>`).join(' ')}`:'';if(!current){menu.hidden=true;return}const results=(C.team||[]).filter(member=>member.first_name.toLocaleLowerCase('fr-FR').startsWith(current.query.toLocaleLowerCase('fr-FR'))).slice(0,5);menu.innerHTML=results.map(member=>`<button type="button" data-mention="${esc(member.first_name)}"><span class="mention-avatar">${esc(member.first_name[0])}</span><span><b>${esc(member.name)}</b><small>${esc(member.email)}</small></span></button>`).join('');menu.hidden=!results.length;menu.querySelectorAll('button').forEach(button=>button.onmousedown=event=>{event.preventDefault();const selected=state();if(!selected)return;input.setRangeText(`@${button.dataset.mention} `,selected.start,input.selectionStart,'end');menu.hidden=true;input.focus();refresh()})};
 input.addEventListener('input',refresh);input.addEventListener('click',refresh);input.addEventListener('blur',()=>setTimeout(()=>menu.hidden=true,120));refresh();
}
const euro=value=>value==null?'—':new Intl.NumberFormat('fr-FR',{style:'currency',currency:'EUR',maximumFractionDigits:2}).format(value);
const euroRange=(minimum,maximum,open=false)=>{if(minimum==null&&maximum==null)return'—';if(open&&minimum!=null)return`Plus de ${euro(minimum)}`;if(minimum==null)return euro(maximum);if(maximum==null||Number(minimum)===Number(maximum))return euro(minimum);return`${euro(minimum)} – ${euro(maximum)}`};
const brevoCreditsToSms=credits=>{if(credits===null||credits===undefined||credits==='')return null;const numericCredits=Number(credits);return Number.isFinite(numericCredits)?Math.max(0,Math.floor(numericCredits/4.5)):null};
const formatBrevoCredits=credits=>new Intl.NumberFormat('fr-FR',{maximumFractionDigits:2}).format(Number(credits));
const shortScoreLabel={excellent:'Très bon',good:'Bon',qualify:'À qualifier',fragile:'Fragile'};
const integrationStatusLabels={ready:'Prêt',action_required:'Actions requises',blocked:'Bloqué'};
function hasIntegrationScore(score){return!!score&&!!score.label&&!!integrationStatusLabels[score.operational_status]}
function integrationScoreHeaderMarkup(c){const score=c.integration_score;if(!hasIntegrationScore(score))return'<span class="contact-score-unavailable">Score indisponible</span>';const value=score.score==null?'—':esc(score.score),estimated=score.score_estimated?'<small class="contact-score-estimated">PROVISOIRE</small>':'';return`<span class="contact-score-value">${value} <small>/ 100</small>${estimated}</span><span class="contact-score-label">${esc(score.label)}</span><span class="contact-score-status ${score.operational_status}"><span aria-hidden="true">${score.operational_status==='ready'?'✓':score.operational_status==='blocked'?'!':'●'}</span>${integrationStatusLabels[score.operational_status]}</span>`}
function renderContactHeaderScore(c){const headerScore=document.querySelector('#contactHeaderScore');if(headerScore)headerScore.innerHTML=integrationScoreHeaderMarkup(c);renderContactCnapsStatus(c)}
const crmIcon=name=>{const paths={bell:'<path d="M18 8a6 6 0 1 0-12 0c0 7-3 7-3 9h18c0-2-3-2-3-9Z"/><path d="M13.7 21a2 2 0 0 1-3.4 0"/>',users:'<path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M23 21v-2a4 4 0 0 0-3-3.9"/><path d="M16 3.1a4 4 0 0 1 0 7.8"/>',alarm:'<path d="M12 6v6l4 2"/><circle cx="12" cy="13" r="8"/><path d="m5 3-2 2m16-2 2 2M9 21h6"/>',user:'<path d="M20 21a8 8 0 0 0-16 0m12-13a4 4 0 1 1-8 0 4 4 0 0 1 8 0Z"/>',phone:'<path d="M22 16.9v3a2 2 0 0 1-2.2 2 19.8 19.8 0 0 1-8.6-3.1 19.5 19.5 0 0 1-6-6A19.8 19.8 0 0 1 2.1 4.2 2 2 0 0 1 4.1 2h3a2 2 0 0 1 2 1.7c.1 1 .4 2 .7 2.8a2 2 0 0 1-.5 2.1L8.1 9.9a16 16 0 0 0 6 6l1.3-1.3a2 2 0 0 1 2.1-.5c.9.3 1.8.6 2.8.7a2 2 0 0 1 1.7 2.1Z"/>',mail:'<path d="M4 4h16a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2Z"/><path d="m22 6-10 7L2 6"/>',message:'<path d="M21 15a4 4 0 0 1-4 4H8l-5 3 1.7-5A8 8 0 1 1 21 15Z"/>',calendar:'<path d="M7 3v3m10-3v3M4 9h16M5 5h14a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2Z"/>',refresh:'<path d="M20 7v5h-5M4 17v-5h5"/><path d="M6.1 8a7 7 0 0 1 11.6-2.6L20 8M4 16l2.3 2.6A7 7 0 0 0 18 16"/>',check:'<path d="m5 12 4 4L19 6"/>',sparkles:'<path d="m12 3-1.4 3.6L7 8l3.6 1.4L12 13l1.4-3.6L17 8l-3.6-1.4L12 3Z"/><path d="m5 15-.8 2.2L2 18l2.2.8L5 21l.8-2.2L8 18l-2.2-.8L5 15Z"/>',book:'<path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"/><path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2Z"/>',shield:'<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10Z"/><path d="m9 12 2 2 4-4"/>',wallet:'<path d="M20 7V5a2 2 0 0 0-2-2H5a3 3 0 0 0 0 6h15v10a2 2 0 0 1-2 2H5a3 3 0 0 1-3-3V6"/><path d="M16 13h2"/>',activity:'<path d="M3 12h4l3-9 4 18 3-9h4"/>'};return `<svg class="crm-icon" viewBox="0 0 24 24" aria-hidden="true">${paths[name]||paths.user}</svg>`};
const header=(tag,title,sub)=>`<div class="page-title"><div><span class="eyebrow">${tag}</span><h1>${title}</h1><p>${sub}</p></div><span class="date-chip">${new Intl.DateTimeFormat('fr-FR',{dateStyle:'long'}).format(new Date())}</span></div>`;
const workspaceContext=()=>({
 C,S,contacts,templates,notifications,settings:crmSettings,page,api,esc,fmt,toast,header,initials,displayName,
 appointments:()=>crmAppointments,setAppointments:rows=>{crmAppointments=rows},showContact,render,modal,closeModal,
 relaunchModal,noAnswerRelanceModal,callModal,appointmentResponseControl,bindAppointmentResponseControls,
 publicationCard,bindPublicationFeed,templatesPage,updateNotificationCount,refreshContactSessionFields,updateContactSessionFields,
 bulkReminderEmailModal:(selected,onSent)=>bulkMessageModal('email',{selected,reminder:true,onSent}),
 reloadContacts:async()=>{contacts=await api(`/api/crm/contacts?section=${encodeURIComponent(C.section)}`);return contacts},
 removeContact:id=>{contacts=contacts.filter(contact=>String(contact.id)!==String(id))},
});
const badge=s=>`<span class="badge ${s==='Converti'?'converti':s==='Disqualifié'?'disqualifie':''}">${esc(s||'Nouveaux')}</span>`;
function scoreBadge(c){const eligibility=c.vae_eligibility;if(eligibility&&eligibility.score!=null)return `<span class="score-badge vae-eligibility-score" title="Test d’éligibilité VAE DESP">VAE ${Number(eligibility.score)} %</span>`;const score=c.integration_score,rawScore=score?.score,numericScore=Number(rawScore);if(rawScore===null||rawScore===undefined||rawScore===''||!Number.isFinite(numericScore))return '<span class="score-badge unavailable">Non calculable</span>';const provisional=score.score_estimated||score.score_complete===false,blocked=score.operational_status==='blocked',stateClass=blocked?' blocked':provisional?' provisional':'',label=blocked?'Bloqué':provisional?'Provisoire':shortScoreLabel[score.level],title=provisional?' title="Score provisoire fondé sur les informations actuellement connues"':'';const shield=score.regulatory_applicable?`<i class="score-shield ${score.regulatory_status}" title="${esc(score.regulatory_label)}" aria-label="${esc(score.regulatory_label)}">◆</i>`:'';return `<span class="score-badge ${score.level}${stateClass}"${title}>${numericScore}${provisional?' ~':''} — ${label}${shield}</span>`}
function contactScoreValue(contact){const value=contact.vae_eligibility?.score??contact.integration_score?.score;if(value===null||value===undefined||value==='')return null;const numeric=Number(value);return Number.isFinite(numeric)?numeric:null}
function leadRecencyValue(contact){const raw=contact.received_at||contact.created_at||'';const timestamp=raw?new Date(raw).getTime():Number.NaN;return Number.isFinite(timestamp)?timestamp:0}
function sortLeadsByScore(list,direction){return [...list].sort((a,b)=>{const recency=leadRecencyValue(b)-leadRecencyValue(a);if(!direction)return recency;const first=contactScoreValue(a),second=contactScoreValue(b);if(first===null&&second===null)return recency;if(first===null)return 1;if(second===null)return-1;return(direction==='asc'?first-second:second-first)||recency})}
function followupDateValue(contact){const match=String(contact?.relance_date||'').trim().match(/^(\d{4})-(\d{2})-(\d{2})$/);if(!match)return null;const year=Number(match[1]),month=Number(match[2]),day=Number(match[3]),timestamp=Date.UTC(year,month-1,day),date=new Date(timestamp);return date.getUTCFullYear()===year&&date.getUTCMonth()===month-1&&date.getUTCDate()===day?timestamp:null}
function sortContactsByNextFollowup(list){return [...list].sort((a,b)=>{const first=followupDateValue(a),second=followupDateValue(b);if(first===null&&second===null)return 0;if(first===null)return 1;if(second===null)return-1;return first-second})}
function sortPipelineLeads(list,direction,status=statusFilter){if(isFolderQueue(status)&&!direction)return list;const sorted=sortLeadsByScore(list,direction);if(status==='RDV programmé')return window.CRMAppointmentState.sortContactsByNextAppointment(sorted,crmAppointments);return status==='A relancer'?sortContactsByNextFollowup(sorted):sorted}
function nextLeadScoreSortDirection(direction){return direction==='asc'?'desc':'asc'}
function scoreSortHeader(enabled){if(!enabled)return'<th>SCORE</th>';const ariaSort=leadScoreSort==='asc'?'ascending':leadScoreSort==='desc'?'descending':'none',next=nextLeadScoreSortDirection(leadScoreSort),label=next==='asc'?'Trier les scores du plus petit au plus grand':'Trier les scores du plus grand au plus petit';return `<th class="crm-score-heading" aria-sort="${ariaSort}"><button type="button" class="crm-score-sort" data-score-sort aria-label="${label}" title="${label}"><span>SCORE</span><span class="crm-score-sort-arrows ${leadScoreSort||'none'}" aria-hidden="true"><i class="up"></i><i class="down"></i></span></button></th>`}
const vaeEligibilityQuestions=['Possède une carte professionnelle CNAPS','Expérience en direction d’une entreprise de sécurité','Expérience d’encadrement dans la sécurité privée','Formation ou diplôme lié à la sécurité privée','Dispose de justificatifs de son expérience'];
function vaeEligibilityCard(c){const test=c.vae_eligibility;if(!test)return'';const answers=test.reponses||{},score=Math.max(0,Math.min(100,Number(test.score)||0)),tone=score>=70?'success':score>=40?'warning':'danger';return `<section class="card vae-eligibility-card ${tone}"><div class="vae-eligibility-head"><span class="vae-eligibility-icon" aria-hidden="true">${crmIcon('shield')}</span><div><span class="vae-eligibility-kicker">SIMULATEUR VAE</span><h2>Test d’éligibilité VAE DESP</h2><small>Complété le ${esc(fmt(test.completed_at))}</small></div><div class="vae-eligibility-score"><strong>${score}</strong><span>/ 100</span></div></div><div class="vae-eligibility-main"><div class="vae-eligibility-result"><span class="vae-result-dot" aria-hidden="true"></span>${esc(test.resultat||'Résultat non renseigné')}</div><div class="vae-eligibility-progress" role="progressbar" aria-label="Score d’éligibilité VAE" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${score}"><i style="width:${score}%"></i></div></div><details><summary><span>Voir le détail des réponses</span><span class="vae-details-chevron" aria-hidden="true">⌄</span></summary><dl>${vaeEligibilityQuestions.map((label,index)=>{const yes=answers[`q${index+1}`]==='oui';return `<div><dt>${esc(label)}</dt><dd class="${yes?'yes':'no'}"><span aria-hidden="true">${yes?'✓':'×'}</span>${yes?'Oui':'Non'}</dd></div>`}).join('')}</dl></details></section>`}
function listOriginTone(label){const normalized=label.toLowerCase();return label==='META'?'meta':normalized==='google ads'?'google-ads':normalized==='site internet'?'site':normalized.includes('compte formation')?'cpf':'other'}
function listOriginBadge(contact){const label=canonicalCrmOrigin(contact);return`<span class="workspace-origin-group" aria-label="Origine principale de la piste"><span class="workspace-origin-badge ${listOriginTone(label)} primary"><small>Principale</small>${esc(label)}</span></span>`}
function listActivityCounts(contact){const stored=contact.activity_counts||{},full=!contact._summary,activities=Array.isArray(contact.activities)?contact.activities:[],relances=Array.isArray(contact.relances)?contact.relances:[],count=value=>{const number=Number(value);return Number.isFinite(number)?Math.max(0,Math.trunc(number)):0},dynamicAppointments=window.CRMAppointmentState.rowsForContact(contact.id,crmAppointments).filter(item=>item.start_time&&!['canceled','cancelled'].includes(String(item.status||'active').toLowerCase())).length,countedRelances=new Set(['scheduled','answered','no_answer']);return{appointments:Math.max(count(stored.appointments),dynamicAppointments),relances:full?relances.filter(item=>item&&item.scheduled_date&&countedRelances.has(String(item.status||'scheduled').toLowerCase())).length:count(stored.relances),emails:full?activities.filter(item=>String(item?.kind||'').toLowerCase()==='email').length:count(stored.emails),sms:full?activities.filter(item=>String(item?.kind||'').toLowerCase()==='sms').length:count(stored.sms)}}
function listActivityBadges(contact){const counts=listActivityCounts(contact),badges=[['appointments','rdv','RDV téléphonique'],['relances','relance','relance'],['emails','mail','mail'],['sms','sms','SMS']].filter(([key])=>counts[key]>0);if(!badges.length)return'<span class="workspace-activity-empty">Aucune activité</span>';return`<div class="workspace-activity-tags">${badges.map(([key,tone,label])=>`<span class="workspace-activity-tag ${tone}"><strong>${counts[key]}</strong> ${label}${counts[key]>1&&key!=='sms'?'s':''}</span>`).join('')}</div>`}
function contactHeaderActivitySummary(contact){
 const counts=listActivityCounts(contact);
 const items=[['RDV',counts.appointments],['E-mails',counts.emails],['SMS',counts.sms],['Relances',counts.relances]];
 return `<div class="contact-activity-summary" role="list" aria-label="Activité du contact">${items.map(([label,value])=>`<span class="contact-activity-pill" role="listitem"><strong>${value}</strong><small>${label}</small></span>`).join('')}</div>`;
}
function listQualificationFlag(contact){const flag=contact.qualification_flag||'';if(!['green','red'].includes(flag))return'';const label=flag==='green'?'Green Flag':'Red Flag';return `<span class="contact-flag-badge is-list ${flag}" role="img" aria-label="${label}" title="${label}"><svg class="contact-flag-icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path d="M5 3v18M6 4h11l-2.5 4L17 12H6z"/></svg><span class="contact-flag-label">${label}</span></span>`}
function leadScoreCell(contact){return `<div class="crm-score-cell">${listQualificationFlag(contact)}${scoreBadge(contact)}</div>`}
function leadCompletenessValue(contact){const calculated=window.CRMWorkspace?.contactCompleteness?.(contact),numeric=Number(calculated);return Number.isFinite(numeric)?Math.max(0,Math.min(100,Math.round(numeric))):0}
function leadCompletenessCell(contact){const percent=leadCompletenessValue(contact);return `<div class="crm-list-completeness"><div class="workspace-completeness" role="progressbar" aria-label="Complétude du dossier" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${percent}"><i style="width:${percent}%"></i></div><small>${percent} %</small></div>`}
function despJourneyBadge(contact){const formation=String(contact?.formation||'').trim().toUpperCase(),journey=String(contact?.desp_type||'').trim().toUpperCase();return formation==='DESP'&&['INITIAL','VAE'].includes(journey)?`<span class="crm-desp-journey">${esc(journey)}</span>`:''}
function globalContactName(contact){return `<span class="global-search-contact-name">${listQualificationFlag(contact)}<b>${esc(displayName(contact))}</b></span>`}
function table(list,{selectable=false,scoreSortable=false,showCompleteness=false,showDespJourney=false,cpfView=false}={}){
 const selectionHead=selectable?'<th class="lead-select-cell"><input type="checkbox" id="leadSelectAll" aria-label="Sélectionner toutes les pistes affichées"></th>':'';
 const selectionCell=contact=>{
  if(!selectable)return '';
  const checkbox=contact.id?`<input type="checkbox" data-lead-select="${esc(contact.id)}" aria-label="Sélectionner ${esc(displayName(contact))}" ${selectedLeadIds.has(String(contact.id))?'checked':''}>`:'';
  return `<td class="lead-select-cell">${checkbox}</td>`;
 };
 const columns=`<colgroup>${selectable?'<col class="crm-col-select">':''}<col class="crm-col-contact"><col class="crm-col-origin"><col class="crm-col-activities"><col class="crm-col-formation"><col class="crm-col-score"><col class="${showCompleteness?'crm-col-completeness':'crm-col-location'}"><col class="crm-col-status"><col class="crm-col-updated"></colgroup>`;
 const projectCell=contact=>`<div class="crm-list-formation-line"><b class="crm-list-formation">${esc(contact.formation||'À définir')}</b>${showDespJourney?despJourneyBadge(contact):''}</div>${showCompleteness?`<small class="crm-list-location">${esc(contact.lieu||'Lieu à définir')}</small>`:''}${cpfView&&contact.dates_formation?`<small class="crm-cpf-session">${esc(contact.dates_formation)}</small>`:''}`;
 const rowLink=(contact,content,primary=false)=>`<a class="crm-row-link${primary?' crm-row-link-primary':''}" href="${contactSheetUrl(contact.id,'pistes')}"${primary?` aria-label="Ouvrir la fiche de ${esc(displayName(contact))}"`:' tabindex="-1"'}>${content}</a>`;
 const cell=(row,content,attributes='',primary=false,detail='')=>{
  const linked=selectable&&row.id;
  return `<td${linked?' class="crm-row-link-cell"':''}${attributes?` ${attributes}`:''}>${linked?rowLink(row,content,primary):content}${detail}</td>`;
 };
 const rows=list.map(row=>{
  const c=cpfView?row.crm_contact:row;
  const person=`<div class="person"><span class="avatar">${esc(initials(row))}</span><div><b>${esc(displayName(row)||'Identité à compléter')}</b><small>${esc(contactCoordinateSummary(row))}</small></div></div>`;
  return `<tr${row.id?` data-id="${esc(row.id)}"`:''}${cpfView?` data-cpf-folder="${esc(row.cpf_folder_id)}"`:''}>
   ${selectionCell(row)}${cell(row,person,'',true,cpfView?cpfFolderReference(row):'')}
   ${cell(row,listOriginBadge(c||row))}${cell(row,c?listActivityBadges(c):'—','data-crm-cell="activities"')}
   ${cell(row,projectCell(row))}${cell(row,c?leadScoreCell(c):'—')}
   ${cell(row,c?(showCompleteness?leadCompletenessCell(c):esc(c.lieu)):'—')}
   ${cell(row,c?contactPipelineStatusMarkup(c):(row.ft_folder_id?badge(FT_PENDING_PIPELINE_STATUS):'')+badge('Sans fiche CRM'),'data-crm-cell="status"')}${cell(row,fmt(c?.updated_at))}
  </tr>`;
 }).join('')||`<tr><td colspan="${selectable?9:8}" class="empty">${cpfView&&statusFilter===FT_PENDING_PIPELINE_STATUS?(ftPendingFolders===null?'Liste France Travail indisponible.':'Aucun dossier France Travail en instruction pour ces critères.'):cpfView?(cpfPendingFolders===null?'La liste EDOF n’est pas encore synchronisée.':'Aucun dossier CPF à traiter pour ces critères.'):'Aucun contact dans cette vue.<br>Créez votre première piste pour commencer.'}</td></tr>`;
 return `<div class="card table-card"><div class="table-wrap"><table class="crm-activity-table">${columns}<thead><tr>${selectionHead}<th>CONTACT</th><th>ORIGINE</th><th>ACTIVITÉS</th><th>FORMATION</th>${scoreSortHeader(scoreSortable)}<th>${showCompleteness?'COMPLÉTUDE':'LIEU'}</th><th>STATUT</th><th>DERNIÈRE MODIFICATION</th></tr></thead><tbody>${rows}</tbody></table></div></div>`;
}
const dashboardPeriods={today:'Aujourd’hui',yesterday:'Hier',week:'Semaine',month:'Mois',quarter:'Trimestre',year:'Année'};
const crmExportDefinitions=[
 {key:'a3p',title:'Fichier A3P',formation:'A3P'},
 {key:'aps',title:'Fichier APS',formation:'APS'},
 {key:'desp-initial',title:'Fichier DESP initial',formation:'DESP initial'},
 {key:'desp-vae',title:'Fichier DESP VAE',formation:'DESP VAE'},
 {key:'ssiap',title:'Fichier SSIAP 1',formation:'SSIAP 1'},
 {key:'ssiap-3',title:'Fichier SSIAP 3',formation:'SSIAP 3'},
 {key:'chauffeur-vtc',title:'Fichier Chauffeur VTC',formation:'Chauffeur VTC'},
];
function crmExportKey(contact){
 const normalize=value=>String(value||'').normalize('NFD').replace(/[\u0300-\u036f]/g,'').toLocaleUpperCase('fr-FR').replace(/[^A-Z0-9]+/g,' ').trim(),formation=normalize(contact.formation),despType=normalize(contact.desp_type),combined=`${formation} ${despType}`;
 if(formation.includes('DESP')||formation.includes('DIRIGEANT'))return combined.includes('VAE')?'desp-vae':'desp-initial';
 if(formation.includes('A3P'))return'a3p';
 if(formation.split(' ').includes('APS'))return'aps';
 if(isSsiap3(formation))return'ssiap-3';
 if(formation.includes('SSIAP'))return'ssiap';
 if(formation.includes('VTC'))return'chauffeur-vtc';
 return'';
}
const dashboardExportButton=`<div class="dashboard-home-actions"><a class="dashboard-export-button" id="dashboardExportsButton" href="/crm/exports"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3v12m0 0 5-5m-5 5-5-5M5 21h14a2 2 0 0 0 2-2v-3M3 16v3a2 2 0 0 0 2 2"/></svg><span>Exports</span></a></div>`;
function exportsPage(){
 const converted=contacts.filter(contact=>contact.statut==='Converti');
 return header('DONNÉES CRM','Exports','Téléchargez les inscriptions par formation dans un fichier Excel prêt à utiliser.')+`<div class="exports-toolbar"><a class="exports-back" href="/crm">← Retour à l’accueil</a><span>${converted.length} inscrit${converted.length>1?'s':''} dans le CRM</span></div><section class="exports-rule"><span>✓</span><div><b>Uniquement les inscrits</b><p>Chaque fichier contient seulement les personnes dont le statut CRM est « Converti ».</p></div></section><section class="exports-grid">${crmExportDefinitions.map(definition=>{const count=converted.filter(contact=>crmExportKey(contact)===definition.key).length;return`<article class="export-card"><div class="export-file-icon"><b>XLS</b><span>X</span></div><div class="export-card-copy"><span>EXPORT EXCEL</span><h2>${esc(definition.title)}</h2><p>${count} personne${count>1?'s':''} inscrite${count>1?'s':''} · ${esc(definition.formation)}</p></div><a href="/api/crm/exports/${encodeURIComponent(definition.key)}" class="export-download-button" aria-label="Télécharger ${esc(definition.title)}"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3v12m0 0 5-5m-5 5-5-5M5 21h14a2 2 0 0 0 2-2v-3M3 16v3a2 2 0 0 0 2 2"/></svg>Télécharger</a></article>`}).join('')}</section>`;
}
const dashboardDate=value=>{const date=new Date(value);return Number.isNaN(date.getTime())?null:date};
const dashboardContactDate=contact=>dashboardDate(contact.created_at||contact.received_at||contact.updated_at);
function dashboardFullRange(period,offset=0){
 const now=new Date(),start=new Date(now);start.setHours(0,0,0,0);
 if(period==='today'){start.setDate(start.getDate()+offset)}
 else if(period==='yesterday'){start.setDate(start.getDate()-1+offset)}
 else if(period==='week'){start.setDate(start.getDate()-((start.getDay()+6)%7)+offset*7)}
 else if(period==='month'){start.setDate(1);start.setMonth(start.getMonth()+offset)}
 else if(period==='quarter'){start.setDate(1);start.setMonth(Math.floor(start.getMonth()/3)*3+offset*3)}
 else{start.setMonth(0,1);start.setFullYear(start.getFullYear()+offset)}
 const end=new Date(start);
 if(period==='today'||period==='yesterday')end.setDate(end.getDate()+1);
 else if(period==='week')end.setDate(end.getDate()+7);
 else if(period==='month')end.setMonth(end.getMonth()+1);
 else if(period==='quarter')end.setMonth(end.getMonth()+3);
 else end.setFullYear(end.getFullYear()+1);
 return{start,end};
}
function dashboardRanges(){
 const current=dashboardFullRange(dashboardPeriod,dashboardOffset),now=new Date();
 if(dashboardOffset===0&&current.end>now)current.end=new Date(now.getTime()+1);
 const previous=dashboardFullRange(dashboardPeriod,dashboardOffset-1),duration=current.end-current.start;
 previous.end=new Date(Math.min(previous.end.getTime(),previous.start.getTime()+duration));
 const lastYear={start:new Date(current.start),end:new Date(current.end)};
 lastYear.start.setFullYear(lastYear.start.getFullYear()-1);lastYear.end.setFullYear(lastYear.end.getFullYear()-1);
 return{current,previous,lastYear};
}
const dashboardInRange=(value,range)=>{const date=dashboardDate(value);return !!date&&date>=range.start&&date<range.end};
const crmActiveContacts=()=>contacts.filter(contact=>!contact.archived_at);
const dashboardContactsIn=range=>crmActiveContacts().filter(contact=>{const date=dashboardContactDate(contact);return !!date&&date>=range.start&&date<range.end});
const crmOriginFilterValues=['META','Google Ads','Google','Site internet','Bouche à oreilles','Mon Compte Formation','Secrétariat','Simulateur VAE','Calendly','Autre'];
const crmLeadOriginFilterValues=[...crmOriginFilterValues.slice(0,-1),'Pistes abandonnées','Autre'];
const crmOriginKey=value=>String(value||'').normalize('NFD').replace(/[\u0300-\u036f]/g,'').toLocaleLowerCase('fr-FR').replace(/[_-]+/g,' ').replace(/\s+/g,' ').trim();
function contactGoogleClickValue(contact, key) {
  for (const fields of [contact, contact.formulaire]) {
    if (!fields) continue;
    const direct = fields[key];
    if (typeof direct === 'string' && direct.trim()) return direct.trim();
    const typed = String(fields.google_ads_identifier_type || '').trim().toLowerCase();
    const identifier = fields.google_ads_identifier;
    if (typed === key && typeof identifier === 'string' && identifier.trim()) return identifier.trim();
  }
  return '';
}
function crmOriginHasGclid(contact){
 return contact.google_ads_tracking?.gclid===true || Boolean(contactGoogleClickValue(contact,'gclid'));
}
function canonicalCrmOriginValue(value,contact={}){
 const raw=String(value||'').trim(),normalized=crmOriginKey(raw);
 if(!raw){
  if(contact.meta_source&&Object.keys(contact.meta_source).length)return'META';
  if(crmOriginHasGclid(contact))return'Google Ads';
  return'Autre';
 }
 if(/(^|\s)(meta|facebook|instagram)(\s|$)/i.test(raw))return'META';
 if(normalized.includes('google')||normalized==='adwords'){
  if(crmOriginHasGclid(contact))return'Google Ads';
  return normalized!=='google'&&contact.source==='demande_infos_formations'?'Site internet':'Google';
 }
 if(normalized.includes('wedof')||normalized.includes('cpf')||normalized.includes('compte formation'))return'Mon Compte Formation';
 if(normalized.includes('simulateur')&&normalized.includes('vae'))return'Simulateur VAE';
 if(normalized.includes('secretariat'))return'Secrétariat';
 if(normalized.includes('bouche')&&normalized.includes('oreille'))return'Bouche à oreilles';
 if(normalized.includes('abandon'))return'Pistes abandonnées';
 if(normalized.includes('site internet')||normalized.includes('site web')||normalized==='site'||normalized==='demande infos formations')return'Site internet';
 return crmOriginFilterValues.includes(raw)?raw:'Autre';
}
function crmOriginLabels(contact){
 return[canonicalCrmOriginValue(contact.origine||contact.source,contact)];
}
function canonicalCrmOrigin(contact){return crmOriginLabels(contact)[0]}
function dashboardOrigin(contact){return canonicalCrmOrigin(contact)}
function leadOriginFilterOptions(){return[...crmLeadOriginFilterValues]}
const dashboardHasContact=contact=>(contact.activities||[]).some(activity=>contactContactActivityKinds.has(activity.kind))||window.CRMAppointmentState.rowsForContact(contact.id,crmAppointments).some(appointment=>appointment.response_status==='answered');
const dashboardHasAppointment=contact=>window.CRMAppointmentState.rowsForContact(contact.id,crmAppointments).some(appointment=>appointment.status!=='canceled');
const dashboardIsMetaLead=contact=>dashboardOrigin(contact)==='META';
const dashboardIsOtherLead=contact=>!['META','Google Ads'].includes(dashboardOrigin(contact));
const dashboardHasOverdueCallback=contact=>isActiveLead(contact)&&Boolean(contact.relance_date)&&new Date(`${contact.relance_date}T00:00:00`)<=new Date();
const dashboardRate=(numerator,denominator)=>denominator?Math.round(numerator/denominator*100):0;
function dashboardDelta(current,reference,label){
 const difference=reference?Math.round((current-reference)/reference*100):(current?100:0),tone=difference>0?'up':difference<0?'down':'flat';
 return `<span class="analytics-delta ${tone}">${difference>0?'↑':difference<0?'↓':'→'} ${Math.abs(difference)} % <small>${label}</small></span>`;
}
const dashboardRangeLabel=range=>{const format=new Intl.DateTimeFormat('fr-FR',{day:'numeric',month:'short',year:range.start.getFullYear()!==new Date().getFullYear()?'numeric':undefined}),last=new Date(range.end.getTime()-1);return ['today','yesterday'].includes(dashboardPeriod)?format.format(range.start):`${format.format(range.start)} – ${format.format(last)}`};
const dashboardDrilldownViews={
 created:{label:'Pistes créées sur la période',matches:()=>true},
 google:{label:'Pistes Google Ads',matches:contact=>dashboardOrigin(contact)==='Google Ads'},
 meta:{label:'Pistes META',matches:dashboardIsMetaLead},
 other:{label:'Autres pistes',matches:dashboardIsOtherLead},
 converted:{label:'Pistes converties',matches:contact=>contact.statut==='Converti'},
 appointments:{label:'Pistes avec RDV',matches:dashboardHasAppointment},
 contacted:{label:'Pistes contactées',matches:dashboardHasContact},
 overdue:{label:'Relances échues',allPeriods:true,matches:dashboardHasOverdueCallback},
};
function dashboardDrilldownUrl(view,range,filters={}){
 const params=new URLSearchParams({dashboard_view:view});
 if(range){params.set('from',range.start.toISOString());params.set('to',range.end.toISOString())}
 Object.entries(filters).forEach(([key,value])=>{if(value)params.set(key,value)});
 return `/crm/pistes?${params.toString()}`;
}
function dashboardDrilldownState(search=location.search){
 const params=new URLSearchParams(search),key=params.get('dashboard_view'),origin=params.get('origin'),definition=key==='origin-converted'&&crmOriginFilterValues.includes(origin)?{label:`Inscrits · ${origin}`,matches:contact=>contact.statut==='Converti'&&dashboardOrigin(contact)===origin}:dashboardDrilldownViews[key];
 if(!definition)return null;
 if(definition.allPeriods)return{key,...definition};
 const start=dashboardDate(params.get('from')),end=dashboardDate(params.get('to'));
 return start&&end&&start<end?{key,...definition,start,end}:null;
}
function dashboardDrilldownContacts(list,state){
 if(!state)return list;
 const scoped=state.allPeriods?list:list.filter(contact=>{const date=dashboardContactDate(contact);return date&&date>=state.start&&date<state.end});
 return scoped.filter(state.matches);
}
function dashboardDrilldownRangeLabel(state){
 if(state.allPeriods)return'Toutes les périodes';
 const format=new Intl.DateTimeFormat('fr-FR',{day:'numeric',month:'short',year:'numeric'}),last=new Date(state.end.getTime()-1),startLabel=format.format(state.start),endLabel=format.format(last);
 return startLabel===endLabel?startLabel:`${startLabel} – ${endLabel}`;
}
function dashboardGroup(list,labelFor){
 const groups=new Map();
 list.forEach(contact=>{const label=labelFor(contact)||'Non renseignée',row=groups.get(label)||{label,contacts:[],count:0,contacted:0,appointments:0,converted:0};row.contacts.push(contact);row.count++;if(dashboardHasContact(contact))row.contacted++;if(dashboardHasAppointment(contact))row.appointments++;if(contact.statut==='Converti')row.converted++;groups.set(label,row)});
 return [...groups.values()].sort((a,b)=>b.count-a.count||b.converted-a.converted||a.label.localeCompare(b.label,'fr'));
}
function dashboardOriginGroups(list){
 const groups=new Map(crmOriginFilterValues.map(label=>[label,{label,contacts:[],count:0,contacted:0,appointments:0,converted:0}]));
 list.forEach(contact=>{
  const label=dashboardOrigin(contact),normalized=crmOriginFilterValues.includes(label)?label:'Autre',row=groups.get(normalized);
  row.contacts.push(contact);row.count++;
  if(dashboardHasContact(contact))row.contacted++;
  if(dashboardHasAppointment(contact))row.appointments++;
  if(contact.statut==='Converti')row.converted++;
 });
 return [...groups.values()];
}
function dashboardOriginTable(groups,total,range){
 return `<div class="analytics-table-wrap"><table class="analytics-table analytics-origin-table"><thead><tr><th>Origine</th><th>Pistes</th><th>Part</th><th>Contactées</th><th>Avec RDV</th><th>Inscrites</th><th>Conversion</th></tr></thead><tbody>${groups.map(group=>`<tr class="${group.label==='META'?'meta-row':''}"><td><b>${esc(group.label)}</b>${group.label==='META'?'<small>Facebook / Instagram</small>':''}</td><td><strong>${group.count}</strong></td><td>${dashboardRate(group.count,total)} %<small>des pistes de la période</small></td><td>${group.contacted}<small>${dashboardRate(group.contacted,group.count)} %</small></td><td>${group.appointments}<small>${dashboardRate(group.appointments,group.count)} %</small></td><td>${group.converted?`<a class="analytics-origin-drilldown" href="${esc(dashboardDrilldownUrl('origin-converted',range,{origin:group.label}))}" aria-label="${group.converted===1?'Voir la personne inscrite':`Voir les ${group.converted} personnes inscrites`} provenant de ${esc(group.label)}">${group.converted}</a>`:'0'}</td><td><span class="analytics-conversion">${dashboardRate(group.converted,group.count)} %</span></td></tr>`).join('')}</tbody></table></div>`;
}
function dashboardBarRows(groups,total,limit=8){
 const max=Math.max(1,...groups.map(group=>group.count));
 return groups.slice(0,limit).map(group=>`<div class="analytics-bar-row"><div class="analytics-bar-label"><b>${esc(group.label)}</b><span>${group.count} · ${dashboardRate(group.count,total)} % des pistes · ${dashboardRate(group.converted,group.count)} % converties</span></div><div class="analytics-bar-track"><i style="width:${Math.max(4,group.count/max*100)}%"></i></div></div>`).join('')||'<p class="analytics-empty">Aucune donnée sur cette période.</p>';
}
function dashboardBuckets(range,period,list){
 const sizes={today:36e5,yesterday:36e5,week:864e5,month:864e5,quarter:7*864e5},size=sizes[period],buckets=[];
 if(period==='year'){
  for(let cursor=new Date(range.start);cursor<range.end;cursor.setMonth(cursor.getMonth()+1)){const start=new Date(cursor),end=new Date(cursor);end.setMonth(end.getMonth()+1);buckets.push({start,end,label:new Intl.DateTimeFormat('fr-FR',{month:'short'}).format(start),value:0})}
 }else{
  for(let cursor=range.start.getTime();cursor<range.end.getTime();cursor+=size){const start=new Date(cursor),end=new Date(Math.min(range.end.getTime(),cursor+size)),label=['today','yesterday'].includes(period)?new Intl.DateTimeFormat('fr-FR',{hour:'2-digit'}).format(start):period==='quarter'?`S${buckets.length+1}`:new Intl.DateTimeFormat('fr-FR',{day:'numeric',month:'short'}).format(start);buckets.push({start,end,label,value:0})}
 }
 list.forEach(contact=>{const date=dashboardContactDate(contact),bucket=buckets.find(item=>date&&date>=item.start&&date<item.end);if(bucket)bucket.value++});
 return buckets;
}
function dashboardTrend(currentRange,previousRange,currentContacts,previousContacts){
 const current=dashboardBuckets(currentRange,dashboardPeriod,currentContacts),previous=dashboardBuckets(previousRange,dashboardPeriod,previousContacts),count=Math.max(current.length,previous.length,2),max=Math.max(1,...current.map(item=>item.value),...previous.map(item=>item.value)),points=values=>values.map((item,index)=>`${8+index/(count-1)*84},${54-item.value/max*44}`).join(' '),labels=[current[0],current[Math.floor((current.length-1)/2)],current[current.length-1]].filter((item,index,array)=>item&&array.indexOf(item)===index);
 return `<div class="analytics-chart"><div class="analytics-chart-legend"><span><i class="current"></i>Période affichée</span><span><i class="previous"></i>Période précédente</span></div><svg viewBox="0 0 100 60" preserveAspectRatio="none" role="img" aria-label="Évolution des pistes créées sur la période sélectionnée"><line x1="8" y1="54" x2="92" y2="54"></line><polyline class="previous" points="${points(previous)}"></polyline><polyline class="current" points="${points(current)}"></polyline></svg><div class="analytics-chart-labels">${labels.map(item=>`<span>${esc(item.label)}</span>`).join('')}</div></div>`;
}
function dashboardKpi(label,value,suffix,previous,lastYear,accent='blue',view='',range=null){
 const content=`<span>${esc(label)}</span><strong>${value}${suffix}</strong><div>${dashboardDelta(value,previous,'période préc.')}${dashboardDelta(value,lastYear,'année préc.')}</div>${view?'<small class="analytics-kpi-link">Voir les pistes →</small>':''}`;
 return view?`<a class="analytics-kpi ${accent}" href="${esc(dashboardDrilldownUrl(view,range))}" aria-label="${esc(label)} : voir les pistes correspondantes">${content}</a>`:`<article class="analytics-kpi ${accent}">${content}</article>`;
}
function dashboard(){
 if(dashboardMode==='direction'&&window.CRMWorkspace)return CRMWorkspace.directionPage(workspaceContext());
 const ranges=dashboardRanges();
 const todayMarker=dashboardPeriod==='today'&&dashboardOffset===0?` data-dashboard-today-start="${ranges.current.start.getTime()}"`:'';
 const current=dashboardContactsIn(ranges.current),previous=dashboardContactsIn(ranges.previous),lastYear=dashboardContactsIn(ranges.lastYear);
 const converted=current.filter(contact=>contact.statut==='Converti'),previousConverted=previous.filter(contact=>contact.statut==='Converti'),lastYearConverted=lastYear.filter(contact=>contact.statut==='Converti');
 const googleAdsContacts=current.filter(contact=>dashboardOrigin(contact)==='Google Ads'),previousGoogleAds=previous.filter(contact=>dashboardOrigin(contact)==='Google Ads'),lastYearGoogleAds=lastYear.filter(contact=>dashboardOrigin(contact)==='Google Ads');
 const metaContacts=current.filter(dashboardIsMetaLead),previousMeta=previous.filter(dashboardIsMetaLead),lastYearMeta=lastYear.filter(dashboardIsMetaLead);
 const otherContacts=current.filter(dashboardIsOtherLead),previousOther=previous.filter(dashboardIsOtherLead),lastYearOther=lastYear.filter(dashboardIsOtherLead);
 const appointmentContacts=current.filter(dashboardHasAppointment),previousAppointments=previous.filter(dashboardHasAppointment),lastYearAppointments=lastYear.filter(dashboardHasAppointment);
 const contacted=current.filter(dashboardHasContact),primaryOrigins=dashboardOriginGroups(current),formations=dashboardGroup(current,contact=>contact.formation||'Non renseignée'),locations=dashboardGroup(current,contact=>contact.lieu||'Non renseigné');
 const activeCurrent=current.filter(isActiveLead),dueCallbacks=contacts.filter(dashboardHasOverdueCallback),uncontacted=activeCurrent.filter(contact=>!dashboardHasContact(contact)),withoutNextAction=activeCurrent.filter(contact=>!contact.relance_date),missingEssentials=activeCurrent.filter(contact=>!contact.telephone||!contact.mail||!contact.formation||!contact.lieu||!contact.origine);
 const missingOrigin=current.filter(contact=>!contact.origine&&!contact.source).length,missingFormation=current.filter(contact=>!contact.formation).length,missingLocation=current.filter(contact=>!contact.lieu).length;
 const currentConversion=dashboardRate(converted.length,current.length),previousConversion=dashboardRate(previousConverted.length,previous.length),lastYearConversion=dashboardRate(lastYearConverted.length,lastYear.length);
 return header('TABLEAU DE BORD',`Bonjour ${esc(C.first_name)} 👋`,'Acquisition et priorités commerciales, avec comparaison dans le temps.')
  +`<section class="analytics-toolbar"${todayMarker}><div class="analytics-period-tabs">${Object.entries(dashboardPeriods).map(([value,label])=>`<button type="button" data-dashboard-period="${value}" class="${dashboardPeriod===value?'active':''}">${label}</button>`).join('')}</div><div class="analytics-period-nav"><button type="button" data-dashboard-shift="-1" aria-label="Période précédente">‹</button><b>${esc(dashboardRangeLabel(ranges.current))}</b><button type="button" data-dashboard-shift="1" aria-label="Période suivante" ${dashboardOffset===0?'disabled':''}>›</button></div></section>`
  +`<div class="analytics-kpis">${dashboardKpi('Pistes créées sur la période',current.length,'',previous.length,lastYear.length,'blue','created',ranges.current)}${dashboardKpi('Pistes Google Ads',googleAdsContacts.length,'',previousGoogleAds.length,lastYearGoogleAds.length,'google','google',ranges.current)}${dashboardKpi('Pistes META',metaContacts.length,'',previousMeta.length,lastYearMeta.length,'social','meta',ranges.current)}${dashboardKpi('Autres pistes',otherContacts.length,'',previousOther.length,lastYearOther.length,'slate','other',ranges.current)}${dashboardKpi('Taux de conversion',currentConversion,' %',previousConversion,lastYearConversion,'green','converted',ranges.current)}${dashboardKpi('Pistes avec RDV',appointmentContacts.length,'',previousAppointments.length,lastYearAppointments.length,'purple','appointments',ranges.current)}${dashboardKpi('Pistes contactées',contacted.length,'',previous.filter(dashboardHasContact).length,lastYear.filter(dashboardHasContact).length,'amber','contacted',ranges.current)}<a class="analytics-kpi red" href="${esc(dashboardDrilldownUrl('overdue'))}" aria-label="Relances échues : voir les pistes correspondantes"><span>Relances échues</span><strong>${dueCallbacks.length}</strong><p>À traiter maintenant, toutes périodes</p><small class="analytics-kpi-link">Voir les pistes →</small></a></div>`
  +`<div class="analytics-grid analytics-grid-top"><section class="card analytics-card analytics-trend-card"><div class="analytics-card-head"><div><span>VOLUME D’ACQUISITION</span><h2>Évolution des pistes créées</h2></div><b>${current.length} pistes</b></div>${dashboardTrend(ranges.current,ranges.previous,current,previous)}</section><section class="card analytics-card"><div class="analytics-card-head"><div><span>PARCOURS COMMERCIAL</span><h2>Entonnoir de conversion</h2></div></div><div class="analytics-funnel"><div><strong>${current.length}</strong><span>Pistes</span><i style="width:100%"></i></div><div><strong>${contacted.length}</strong><span>Contactées · ${dashboardRate(contacted.length,current.length)} %</span><i style="width:${dashboardRate(contacted.length,current.length)}%"></i></div><div><strong>${appointmentContacts.length}</strong><span>Avec RDV · ${dashboardRate(appointmentContacts.length,current.length)} %</span><i style="width:${dashboardRate(appointmentContacts.length,current.length)}%"></i></div><div><strong>${converted.length}</strong><span>Inscrites · ${currentConversion} %</span><i style="width:${currentConversion}%"></i></div></div></section></div>`
  +`<section class="card analytics-card analytics-acquisition"><div class="analytics-card-head"><div><span>ATTRIBUTION PRINCIPALE</span><h2>Origines principales</h2><p>Une seule origine principale est utilisée pour chaque piste. Toutes les origines restent visibles, même à zéro.</p></div></div>${dashboardOriginTable(primaryOrigins,current.length,ranges.current)}</section>`
  +`<section class="card analytics-card analytics-sales-priorities"><div class="analytics-card-head"><div><span>ACTIONS COMMERCIALES</span><h2>Priorités de vente</h2><p>Périmètre : pistes actives créées sur la période, sauf les relances échues qui couvrent toutes les périodes.</p></div></div><div class="sales-priority-grid"><a href="/crm/pistes"><span>Jamais contactées</span><b>${uncontacted.length}</b><small>Appel, e-mail ou SMS à initier</small></a><a href="/crm/relances"><span>Relances échues</span><b>${dueCallbacks.length}</b><small>À traiter aujourd’hui</small></a><a href="/crm/pistes"><span>Sans prochaine action</span><b>${withoutNextAction.length}</b><small>Aucune relance programmée</small></a><a href="/crm/pistes"><span>Données essentielles manquantes</span><b>${missingEssentials.length}</b><small>Coordonnées, projet ou origine à compléter</small></a></div></section>`
  +`<div class="analytics-grid analytics-breakdowns"><section class="card analytics-card"><div class="analytics-card-head"><div><span>DEMANDE</span><h2>Formations souhaitées</h2></div></div><div class="analytics-bars">${dashboardBarRows(formations,current.length)}</div></section><section class="card analytics-card"><div class="analytics-card-head"><div><span>GÉOGRAPHIE</span><h2>Lieux demandés</h2></div></div><div class="analytics-bars">${dashboardBarRows(locations,current.length)}</div></section><section class="card analytics-card analytics-quality"><div class="analytics-card-head"><div><span>QUALITÉ DES DONNÉES</span><h2>Informations à compléter</h2></div></div><div class="analytics-quality-list"><div><span>Origine absente</span><b>${missingOrigin}</b></div><div><span>Formation absente</span><b>${missingFormation}</b></div><div><span>Lieu absent</span><b>${missingLocation}</b></div><div><span>Pistes disqualifiées</span><b>${current.filter(contact=>contact.statut==='Disqualifié').length}</b></div></div></section></div>`;
}
function bindDashboard(){
 if(dashboardMode==='acquisition'&&!document.querySelector('.dashboard-mode-tabs'))document.querySelector('.page-title')?.insertAdjacentHTML('afterend','<nav class="dashboard-mode-tabs"><button data-dashboard-mode="acquisition" class="active">Acquisition</button><button data-dashboard-mode="direction">Direction</button></nav>');
 document.querySelectorAll('[data-dashboard-mode]').forEach(button=>button.onclick=()=>{dashboardMode=button.dataset.dashboardMode;render()});
 if(dashboardMode==='direction'&&window.CRMWorkspace)CRMWorkspace.bindDirection(workspaceContext());
 document.querySelectorAll('[data-dashboard-period]').forEach(button=>button.onclick=()=>{dashboardPeriod=button.dataset.dashboardPeriod;dashboardOffset=0;render()});
 document.querySelectorAll('[data-dashboard-shift]').forEach(button=>button.onclick=()=>{dashboardOffset=Math.min(0,dashboardOffset+Number(button.dataset.dashboardShift));render()});
}
function notificationPresentation(n){
 if(n.kind==='waiting_call')return{author:'Le secrétariat',action:'signale une personne en attente de votre appel',reply:false};
 if(n.kind==='funding_refused')return{author:n.author||'France Travail',action:'a signalé un refus de financement',reply:false};
 return{author:n.author||'Équipe Intégrale',action:n.kind==='mention'?'vous a mentionné(e)':'vous a répondu',reply:true};
}
function notificationsPage(){
 page.innerHTML=header('ÉQUIPE','Notifications','Vos alertes France Travail, mentions et réponses, visibles uniquement depuis votre compte.')+`<section class="card notification-list">${notifications.map(n=>{const presentation=notificationPresentation(n),replyActions=presentation.reply?'<input placeholder="Répondre directement…"><button class="btn blue" data-notification-reply>Répondre</button>':'';return `<article class="notification-item ${n.read?'':'unread'}" data-notification="${n.id}"><span class="publication-avatar">${esc((presentation.author||'?')[0])}</span><div><b>${esc(presentation.author)} ${esc(presentation.action)}</b><time>${fmt(n.date)} · ${esc(n.contact_name)}</time><p>${esc(n.text)}</p><div class="notification-actions">${n.kind==='waiting_call'?`<a class="btn" href="/crm/demandes-rappel#rappel-${encodeURIComponent(n.callback_request_id)}">Ouvrir le message</a>`:`<a class="btn" href="/crm/contacts?fiche=${n.contact_id}">Ouvrir la fiche</a>`}${replyActions}</div></div></article>`}).join('')||'<div class="empty">Vous n’avez aucune notification.</div>'}</section>`;
 document.querySelectorAll('[data-notification-reply]').forEach(button=>button.onclick=async()=>{const item=button.closest('[data-notification]'),n=notifications.find(x=>x.id===item.dataset.notification),input=item.querySelector('input'),texte=input.value.trim();if(!texte)return;button.disabled=true;try{await api(`/api/crm/contacts/${n.contact_id}/publications/${n.publication_id}/comments`,{method:'POST',body:JSON.stringify({texte})});await api('/api/crm/notifications',{method:'PATCH',body:JSON.stringify({id:n.id})});n.read=true;notificationsPage();updateNotificationCount();toast('Réponse publiée')}catch(e){button.disabled=false;toast(e.message,true)}});
 api('/api/crm/notifications',{method:'PATCH',body:'{}'}).then(()=>{notifications.forEach(n=>n.read=true);updateNotificationCount()});
}
function updateNotificationCount(){const count=notifications.filter(n=>!n.read).length,badge=document.querySelector('#notificationCount');if(!badge)return;badge.textContent=count;badge.hidden=!count}

function showWaitingCallNotice(items){
 const previous=document.getElementById('waitingCallNotice');
 const notice=items.find(item=>item.kind==='waiting_call'&&!item.read&&item.awaiting_pickup);
 if(!notice){previous?.remove();return}
 if(previous?.dataset.id===notice.id)return;
 const panel=previous||document.createElement('aside');
 panel.id='waitingCallNotice';
 panel.dataset.id=notice.id;
 panel.setAttribute('role','status');
 const title=document.createElement('strong'),message=document.createElement('p');
 title.textContent='Une personne attend votre appel';
 message.textContent=notice.text;
 const link=document.createElement('a'),dismiss=document.createElement('button');
 link.href='/crm/demandes-rappel#rappel-'+encodeURIComponent(notice.callback_request_id);
 link.textContent='Ouvrir le message';
 dismiss.type='button';
 dismiss.textContent='Marquer comme lu';
 async function markRead(){
  await api('/api/crm/notifications',{method:'PATCH',body:JSON.stringify({id:notice.id})});
  const saved=notifications.find(item=>item.id===notice.id);
  if(saved)saved.read=true;
  notice.read=true;
  updateNotificationCount();
  showWaitingCallNotice(items);
 }
 dismiss.onclick=async()=>{dismiss.disabled=true;try{await markRead()}catch(error){dismiss.disabled=false;toast(error.message,true)}};
 link.onclick=async event=>{
  if(event.ctrlKey||event.metaKey||event.shiftKey||event.altKey)return;
  event.preventDefault();
  const destination=link.href;
  try{await markRead()}finally{window.location.assign(destination)}
 };
 const actions=document.createElement('div');
 actions.className='waiting-crm-actions';
 actions.append(link,dismiss);
 panel.replaceChildren(title,message,actions);
 if(!previous)document.body.append(panel);
}

let checkingWaitingCalls=false;
async function refreshWaitingCallNotice(){
 if(C.external_meta||document.hidden||checkingWaitingCalls)return;
 checkingWaitingCalls=true;
 try{
  const startedAt=dossierFeed.mutationNumber();
  const result=await api('/api/crm/notifications?kind=waiting_call&with_dossiers=1');
  const rows=result.waiting;
  dossierFeed.poll(result.dossiers,startedAt);
  const unread=new Map(rows.map(item=>[item.id,item]));
  for(const saved of notifications){
   if(saved.kind!=='waiting_call')continue;
   const current=unread.get(saved.id);
   if(current)Object.assign(saved,current);
   else saved.read=true;
  }
  for(const item of rows){
   if(!notifications.some(saved=>saved.id===item.id))notifications.unshift(item);
  }
  updateNotificationCount();
  showWaitingCallNotice(rows);
 }catch(_){/* A transient failure is retried on the next visible poll. */}
 finally{checkingWaitingCalls=false}
}
function updateCallbackRequestNavCount(){const count=Math.max(0,Number(callbackRequestPendingCount)||0),badge=document.querySelector('#callbackRequestNavCount');if(!badge)return;badge.textContent=count;badge.hidden=!count;const link=badge.closest('[data-nav="demandes-rappel"]'),suffix=count?` · ${count} à traiter`:'';if(link){link.dataset.label=`Demande de rappel${suffix}`;link.setAttribute('aria-label',count?`Demande de rappel : ${count} demande${count>1?'s':''} à traiter`:'Demande de rappel')}}
const sessionFilterSeparator='\u001f';
let withdrawnSessionFilters = new Set();
function sessionFilterRows(){
 const centreLabels={paris:'Paris',cote_azur:'Côte d’Azur',auvergne:'Auvergne'};
 const formationLabels={SSIAP:'SSIAP 1',SSIAP2:'SSIAP 2',SSIAP3:'SSIAP 3',VTC:'Chauffeur VTC',PARCOURS_SECURITE_ALTERNANCE:'Parcours sécurité en alternance',DESP_INIT:'DESP',DESP_VAE:'DESP'};
 const rows=new Map();
 contacts.filter(c=>c.formation&&c.dates_formation).forEach(c=>{
  const row={formation:c.formation,lieu:c.lieu||'',label:c.dates_formation},key=sessionFilterValue(row);
  if(!withdrawnSessionFilters.has(key))rows.set(key,row);
 });
 Object.entries(formationSessions).forEach(([centre,formations])=>Object.entries(formations||{}).forEach(([formation,sessions])=>(sessions||[]).forEach(session=>{
  const row={formation:formationLabels[formation]||formation,lieu:centreLabels[centre]||centre,label:session.label,sessionName:session.session_name,venue:session.venue};
  if(row.label)rows.set(sessionFilterValue(row),row);
 })));
 return [...rows.values()].sort((a,b)=>`${a.formation} ${a.label} ${a.lieu}`.localeCompare(`${b.formation} ${b.label} ${b.lieu}`,'fr',{numeric:true}));
}
function sessionFilterValue(row){return [row.formation,row.lieu,row.label].join(sessionFilterSeparator)}
function callbackRequestInitials(row){return String(row.display_name||'?').trim().split(/\s+/).slice(0,2).map(part=>part[0]||'').join('').toUpperCase()||'?'}
function callbackRequestReceivedAt(row){if(row.created_at){const date=new Date(row.created_at);if(!Number.isNaN(date.getTime()))return fmt(row.created_at)}return esc(row.date||'—')}
function callbackRequestAppointment(row){
 if(row.rdv_status==='scheduled'){
  const detail=[row.rdv_name,row.rdv_host_name?`Avec ${row.rdv_host_name}`:''].filter(Boolean).join(' · ');
  return `<div class="callback-request-appointment is-scheduled"><span><i aria-hidden="true"></i>Programmé</span><b>${esc(row.rdv||[row.rdv_date,row.rdv_time].filter(Boolean).join(' à ')||'Horaire confirmé')}</b>${detail?`<small>${esc(detail)}</small>`:''}</div>`;
 }
 return `<div class="callback-request-appointment is-empty"><span>Aucun créneau confirmé</span>${row.rdv?`<small>${esc(row.rdv)}</small>`:''}</div>`;
}
function callbackRequestCommentRow(row){
 const audit=row.comment_updated_at?`${fmt(row.comment_updated_at)}${row.comment_updated_by?` · ${esc(row.comment_updated_by)}`:''}`:'';
 return `<tr class="callback-request-comment-row ${row.comment?'has-comment':''}" data-callback-request="${esc(row.id)}"><td colspan="8"><div class="callback-request-comment-panel"><div class="callback-request-comment-display"><b>Commentaire interne</b>${row.comment?`<p>${esc(row.comment)}</p>${audit?`<small>${audit}</small>`:''}`:'<p>Aucune indication ajoutée pour l’équipe.</p>'}</div><div class="callback-request-comment-editor"><textarea maxlength="2000" aria-label="Commentaire interne pour cette demande" placeholder="Ajouter une indication visible par vos collègues…">${esc(row.comment||'')}</textarea><button class="btn callback-request-comment-save" type="button">Enregistrer</button></div></div></td></tr>`;
}
async function saveCallbackRequestStatus(requestId,nextStatus,outcome=''){
 const current=callbackRequests.find(item=>String(item.id)===String(requestId));
 const payload={status:nextStatus,outcome,call_key:crypto.randomUUID().replaceAll('-','')};
 if(current?.revision)payload.revision=current.revision;
 return updateCallbackRequest(requestId,payload);
}
async function updateCallbackRequest(requestId,payload,headers={}){
 const result=await api('/api/crm/callback-requests/'+encodeURIComponent(requestId),{
  method:'PATCH',headers:{'Content-Type':'application/json',...headers},body:JSON.stringify(payload)
 }),index=callbackRequests.findIndex(item=>String(item.id)===String(requestId));
 if(index>=0)callbackRequests[index]=result.request;
 if(result.callback_pending_count!==undefined)callbackRequestPendingCount=Math.max(0,Number(result.callback_pending_count)||0);
 else if(index>=0)callbackRequestPendingCount=callbackRequests.filter(row=>row.status!=='processed').length;
 updateCallbackRequestNavCount();
 if(result.contact?.id){const stored=contactInStore(result.contact.id);if(stored){Object.assign(stored,result.contact);delete stored._summary}}
 return result;
}
function callbackAssignee(row){
 return (row.status==='in_progress'&&row.claimed_by)||row.recipient||'';
}
function editCallbackAssignment(row,trigger){
 const current=callbackAssignee(row),pending=row.status==='pending';
 const options=(C.team||[]).map(({name})=>`<option value="${esc(name)}"${name===current?' selected':''}>${esc(name)}</option>`).join('');
 modal('Modifier la prise en charge',`
  <div class="field"><label for="callbackAssignee">Qui doit rappeler ${esc(row.display_name)} ?</label>
  <select id="callbackAssignee"><option value="" disabled${current?'':' selected'}>Choisir une personne</option>${options}</select></div>
  ${pending?'<label class="callback-claim"><input type="checkbox" id="callbackClaim"> Marquer la demande comme prise en charge</label>':''}
  <p>${pending?'Sans cocher la case, la demande reste à traiter.':'La demande reste en cours.'} Aucun e-mail ne sera envoyé.</p>`,
  '<button type="button" class="btn" id="cancelAssignment">Annuler</button><button type="button" class="btn blue" id="saveAssignment" disabled>Enregistrer</button>',
  'callback-assignment-modal');
 const dialog=document.querySelector('.callback-assignment-modal'),select=dialog.querySelector('select');
 const save=dialog.querySelector('#saveAssignment'),claim=dialog.querySelector('#callbackClaim');
 const cancel=dialog.querySelector('#cancelAssignment'),close=dialog.querySelector('.close');
 const dismiss=()=>{closeModal();trigger.focus({preventScroll:true})};
 close.onclick=cancel.onclick=dismiss;
 dialog.onkeydown=event=>{if(event.key==='Escape'&&!cancel.disabled)dismiss()};
 dialog.onchange=()=>{save.disabled=!select.value||(select.value===current&&!claim?.checked)};
 select.focus();
 save.onclick=async()=>{
  const payload={recipient:select.value,revision:row.revision,claim:!!claim?.checked};
  const controls=dialog.querySelectorAll('button,select,input');
  controls.forEach(control=>control.disabled=true);
  save.textContent='Enregistrement…';
  try{
   const session=await api('/api/secretariat/session');
   await updateCallbackRequest(row.id,payload,{'X-CSRF-Token':session.csrf});
   if(dialog.isConnected)closeModal();
   drawCallbackRequests();
   document.getElementById('rappel-'+row.id)?.querySelector('.callback-assign')?.focus({preventScroll:true});
   toast('Rappel attribué à '+payload.recipient);
  }catch(error){
   if(error.status===409){
    if(dialog.isConnected)closeModal();
    await refreshCrmSectionData('demandes-rappel');
   }else{
    controls.forEach(control=>control.disabled=false);
    save.textContent='Enregistrer';
   }
   toast(error.message,true);
  }
 };
}
function callbackRequestBrief(row,editable=false) {
 const lines = [];
 if(editable&&row.status!=='processed'&&!C.external_meta){
  const name=callbackAssignee(row);
  lines.push(`<button type="button" class="callback-assign" aria-label="Modifier la prise en charge de ${esc(row.display_name)}"><span>Prise en charge</span><b>${esc(name||'Toute l’équipe')}</b><strong>${name?'Modifier':'Attribuer'}</strong></button>`);
 }else if(row.recipient)lines.push(`<b>À rappeler par ${esc(row.recipient)}</b>`);
 if (row.due_label) lines.push(`<b>Avant le ${esc(row.due_label)}</b>`);
 if (row.motif === 'suivi') lines.push('<small>Suivi de dossier / Déjà inscrit</small>');
 if (row.formation) lines.push(`<small>${esc([row.formation, row.session_label].filter(Boolean).join(' · '))}</small>`);
 if (row.funding_note) lines.push(`<small>${esc(row.funding_note)}</small>`);
 lines.push(`<span class="callback-request-note">${esc(row.notes || 'Aucune précision renseignée.')}</span>`);
 for(const event of row.events||[]){
  if(event.text)lines.push('<small><b>Complément du '+esc(event.when)+'</b> · '+esc(event.by)+'</small><span class="callback-request-note">'+esc(event.text)+'</span>');
 }
 return lines.join('<br>');
}
function callbackRequestStatus(row){
 const closed=row.status==='processed',claimed=row.status==='in_progress';
 const label=row.outcome==='reached'?'Personne rappelée et jointe':row.outcome==='no_answer'?'Appel sans réponse':closed?'Traité':claimed?'Pris en charge':'À traiter';
 const lastOutcome=row.outcome && (row.events||[]).filter(event=>event.kind===row.outcome).at(-1);
 const detail=lastOutcome?[lastOutcome.when,lastOutcome.by]:closed?[row.processed_at&&fmt(row.processed_at),row.processed_by]:claimed?[row.claimed_at&&fmt(row.claimed_at),row.claimed_by]:[];
 return '<div class="callback-request-status '+(closed?'processed':'pending')+'"><b>'+label+'</b><small>'+esc(detail.filter(Boolean).join(' · '))+'</small></div>';
}
function callbackTeamNotification(row){
 const info=row.team_notification;
 if(!info)return '';
 if(info.status==='available'&&row.status!=='processed')return '<button type="button" class="btn callback-team-notify">'+(row.recipient?'Notifier par mail':'Notifier l’équipe par mail')+'</button>';
 const progress=info.total>1?` (${info.sent}/${info.total})`:'';
 if(info.status==='sent')return `<small>Notification interne envoyée${progress}</small>`;
 if(info.status==='pending')return `<small>Notification interne en cours${progress}</small>`;
 if(info.status==='failed'||info.status==='unknown'){
  const label=info.status==='unknown'?'Réception à vérifier':'Échec de la notification';
  const retry=info.retryable&&row.status!=='processed'?'<button type="button" class="btn callback-team-notify">Réessayer les envois échoués</button>':'';
  return `<small>${label}${progress}</small>`+retry;
 }
 if(info.status==='unassigned_address'&&row.status!=='processed')return '<small>Aucune adresse de notification configurée</small>';
 return '';
}
function callbackRequestActions(row){
 const button=(status,label,outcome='')=>'<button type="button" class="btn callback-request-action" data-callback-status="'+status+'" data-callback-outcome="'+outcome+'">'+label+'</button>';
 const reply='<button type="button" class="btn blue callback-reply-open">Écrire un e-mail</button><button type="button" class="btn callback-history-open">Historique des mails ('+(Number(row.email_delivery?.sent_count)||0)+')</button>';
 if(row.status==='processed')return reply+button('pending','Rouvrir');
 const claim=row.status==='pending'?button('in_progress','Prendre en charge'):'';
 return reply+claim+'<details class="callback-results"><summary>Indiquer le résultat</summary>'+button('processed','Personne rappelée et jointe','reached')+button('in_progress','Appel sans réponse','no_answer')+button('processed','Marquer comme traitée')+'</details>';
}
async function callbackEmailHistoryModal(row){
 const endpoint='/api/crm/callback-requests/'+encodeURIComponent(row.id)+'/emails';
 const contactLink=row.crm_contact_id?`<a class="btn" href="/crm/contacts?fiche=${encodeURIComponent(row.crm_contact_id)}">Fiche CRM complète</a>`:'';
 modal('Historique des mails',`<p class="callback-history-intro">Les accusés de réception et les réponses envoyés pour la demande de <strong>${esc(row.display_name)}</strong>.</p><div class="callback-history-layout"><div id="callbackHistoryList" class="callback-history-list" aria-label="Mails envoyés"><p>Chargement de l’historique…</p></div><section class="callback-history-detail"><div id="callbackHistoryHeading"></div><p id="callbackHistoryFeedback" role="status" aria-live="polite">Sélectionnez un mail pour le consulter.</p><iframe id="callbackHistoryFrame" title="E-mail envoyé" sandbox referrerpolicy="no-referrer" hidden></iframe></section></div>`,`${contactLink}<button class="btn" id="callbackHistoryClose" type="button">Fermer</button>`,'callback-email-history-modal');
 const dialog=document.querySelector('.callback-email-history-modal'),get=id=>dialog.querySelector('#'+id),list=get('callbackHistoryList'),heading=get('callbackHistoryHeading'),feedback=get('callbackHistoryFeedback');
 let frame=get('callbackHistoryFrame'),selection=0;
 get('callbackHistoryClose').onclick=closeModal;
 dialog.addEventListener('keydown',event=>{if(event.key==='Escape'){event.preventDefault();closeModal()}});
 const selectMessage=async(message,index)=>{
  const current=++selection;
  list.querySelectorAll('button[data-email-index]').forEach(button=>{const active=Number(button.dataset.emailIndex)===index;button.classList.toggle('is-active',active);button.setAttribute('aria-pressed',String(active))});
  heading.innerHTML=`<h3>${esc(message.subject)}</h3><p><strong>À :</strong> ${esc(message.recipient)}</p><p>Envoyé le ${esc(fmt(message.sent_at))}${message.actor?' · '+esc(message.actor):''}</p>`;
  frame.hidden=true;feedback.textContent='Chargement du mail…';
  try{
   const result=await api(endpoint+'/'+encodeURIComponent(message.id)+'/preview');
   if(!dialog.isConnected||selection!==current)return;
   // Mount a populated, visible frame to avoid a blank layout after hidden navigation.
   const next=frame.cloneNode(false);next.hidden=false;next.srcdoc=result.html;
   frame.replaceWith(next);frame=next;
   feedback.textContent=result.original?'Copie du mail envoyé.':'Texte archivé — présentation reconstituée.';
  }catch(error){if(dialog.isConnected&&selection===current)feedback.textContent=error.message}
 };
 const loadHistory=async()=>{
  try{
   const result=await api(endpoint);
   if(!dialog.isConnected)return;
   if(!result.messages.length){list.innerHTML='<p>Aucun mail envoyé pour cette demande.</p>';feedback.textContent='Les mails apparaîtront ici après leur envoi.';return}
   list.innerHTML=result.messages.map((message,index)=>`<button type="button" data-email-index="${index}" aria-pressed="false"><span class="callback-history-kind">${message.kind==='acknowledgement'?'Accusé de réception':'Réponse à la demande'}</span><strong>${esc(message.subject)}</strong><span>${esc(message.recipient)}</span><time>${esc(fmt(message.sent_at))}</time></button>`).join('');
   list.querySelectorAll('button[data-email-index]').forEach(button=>button.onclick=()=>selectMessage(result.messages[Number(button.dataset.emailIndex)],Number(button.dataset.emailIndex)));
   await selectMessage(result.messages[0],0);
  }catch(error){if(dialog.isConnected){list.innerHTML='<button class="btn" type="button" id="callbackHistoryRetry">Réessayer</button>';feedback.textContent=error.message;get('callbackHistoryRetry').onclick=loadHistory}}
 };
 await loadHistory();
}
const callbackReplyDrafts=new Map();
function callbackReplyModal(row){
 const draft=callbackReplyDrafts.get(row.id)||{recipient:row.email_delivery?.recipient||row.email||'',subject:'Suite à votre demande – Intégrale Academy',body:'',instructions:'',booking_enabled:false,booking_formation:'',booking_courses:[]};
 const bookingMarkup=`<div class="callback-reply-booking"><button class="btn" id="callbackReplyBookingToggle" type="button" aria-expanded="${Boolean(draft.booking_enabled)}">${draft.booking_enabled?'Retirer le rendez-vous téléphonique':'Ajouter un rendez-vous téléphonique'}</button><div class="field" id="callbackReplyBookingFields" ${draft.booking_enabled?'':'hidden'}><label for="callbackReplyBookingCourse">Formation du rendez-vous</label><select id="callbackReplyBookingCourse"><option value="">Choisir une formation…</option>${(draft.booking_courses||[]).map(course=>`<option value="${esc(course.code)}" ${course.code===draft.booking_formation?'selected':''}>${esc(course.label)}</option>`).join('')}</select><small>Un encart avec le bouton de réservation sera ajouté au mail.</small></div></div>`;
 const operation=crypto.randomUUID().replaceAll('-',''),endpoint='/api/crm/callback-requests/'+encodeURIComponent(row.id);
 const acknowledgement={sent:'Accusé de réception envoyé',failed:'Accusé de réception : envoi échoué',missing_email:'Accusé de réception non envoyé : adresse e-mail manquante ou invalide',sending:'Accusé de réception : envoi en cours ou à vérifier',unknown:'Accusé de réception : envoi à vérifier'}[row.email_delivery?.ack_status]||'';
 modal('Répondre à la demande de rappel',`<div class="callback-reply-layout"><aside class="callback-reply-context"><span class="callback-reply-kicker">L’APPEL AU SECRÉTARIAT</span><h3>${esc(row.display_name)}</h3><div class="callback-reply-original">${callbackRequestBrief(row)}</div>${acknowledgement?`<p class="callback-reply-receipt">${esc(acknowledgement)}</p>`:''}<div class="field"><div class="voice-input-heading"><label for="callbackReplyInstructions">Éléments de réponse <small>(facultatif)</small></label><button class="voice-input-button" id="dictateCallbackReply" type="button" aria-pressed="false"><span class="voice-input-icon" aria-hidden="true"></span><span data-voice-label>Dicter</span></button></div><textarea id="callbackReplyInstructions" maxlength="6000" rows="7" placeholder="Écrivez ou dictez les informations à transmettre. Vous pouvez aussi laisser ce champ vide.">${esc(draft.instructions)}</textarea><small id="dictateCallbackReplyStatus" class="voice-input-status" aria-live="polite">Dites « point », « virgule » ou « à la ligne » pour ponctuer.</small></div><button class="btn blue" id="callbackReplyGenerate" type="button">Générer la réponse avec l’IA</button><p class="callback-reply-hint">L’IA s’appuie sur la demande et vos indications. Relisez la proposition avant de l’envoyer.</p></aside><section class="callback-reply-editor"><div class="callback-reply-editor-heading"><div><span class="callback-reply-kicker">VOTRE E-MAIL</span><h3>Une réponse prête à envoyer</h3></div><button class="btn" id="callbackReplyPreview" type="button">Aperçu du mail</button></div><div class="field"><label for="callbackReplyRecipient">Destinataire</label><input id="callbackReplyRecipient" type="email" maxlength="254" required autocomplete="off" value="${esc(draft.recipient)}" placeholder="Adresse e-mail de la personne"></div><div class="field"><label for="callbackReplySubject">Objet</label><input id="callbackReplySubject" maxlength="200" required value="${esc(draft.subject)}"></div>${bookingMarkup}<div class="field" id="callbackReplyTextArea"><label for="callbackReplyBody">Message <small>Vous pouvez tout modifier</small></label><textarea id="callbackReplyBody" maxlength="12000" rows="15" placeholder="Votre réponse apparaîtra ici. Vous pouvez aussi la rédiger directement.">${esc(draft.body)}</textarea></div><iframe id="callbackReplyFrame" title="Aperçu de l’e-mail signé Cassandre" sandbox="allow-same-origin" referrerpolicy="no-referrer" hidden></iframe><div class="callback-reply-signature"><strong>Cassandre MENARD</strong><span>Responsable commerciale · Intégrale Academy</span><small>La signature et la mise en page sont ajoutées automatiquement.</small></div></section></div><p id="callbackReplyFeedback" class="callback-reply-feedback" role="status" aria-live="polite">${row.status==='processed'?'Cette demande est déjà traitée. Rouvrez-la dans la liste pour envoyer une nouvelle réponse.':'L’envoi sans clôture conserve le statut actuel de la demande de rappel.'}</p>`, '<button class="btn" id="callbackReplyClose" type="button">Fermer</button><button class="btn" id="callbackReplySend" type="button">Envoyer et marquer comme traitée</button><button class="btn blue" id="callbackReplySendOnly" type="button">Envoyer sans clôturer</button>', 'callback-reply-modal');
 const dialog=document.querySelector('.callback-reply-modal'),get=id=>dialog.querySelector('#'+id);
 const instructions=get('callbackReplyInstructions'),subject=get('callbackReplySubject'),body=get('callbackReplyBody'),recipient=get('callbackReplyRecipient'),generate=get('callbackReplyGenerate'),send=get('callbackReplySend'),sendOnly=get('callbackReplySendOnly'),preview=get('callbackReplyPreview'),frame=get('callbackReplyFrame'),textArea=get('callbackReplyTextArea'),feedback=get('callbackReplyFeedback'),voiceButton=get('dictateCallbackReply'),bookingButton=get('callbackReplyBookingToggle'),bookingFields=get('callbackReplyBookingFields'),bookingCourse=get('callbackReplyBookingCourse');
 const voice=bindVoiceDictation(instructions,voiceButton,get('dictateCallbackReplyStatus'),{waitForEnd:true,completeOnEnd:true,onComplete:async text=>(await api('/api/crm/reformuler',{method:'POST',body:JSON.stringify({texte:text,mode:'correction_dictee'})})).texte});
 const voiceUnavailable=voiceButton.disabled;
 let busy=false,sending=false,previewing=false,previewObserver=null;
 const remember=()=>{Object.assign(draft,{instructions:instructions.value,subject:subject.value,body:body.value,recipient:recipient.value,booking_formation:bookingCourse.value});callbackReplyDrafts.set(row.id,draft)};
 const invalidBooking=()=>draft.booking_enabled&&!bookingCourse.value;
 const refresh=()=>{sendOnly.disabled=send.disabled=invalidBooking()||busy||row.status==='processed'||!body.value.trim()||!subject.value.trim()||!recipient.value.trim()||!recipient.checkValidity();preview.disabled=invalidBooking()||busy||!body.value.trim()||!subject.value.trim()};
 const editing=()=>{previewObserver?.disconnect();previewing=false;frame.hidden=true;textArea.hidden=false;preview.textContent='Aperçu du mail'};
 const setBusy=value=>{busy=value;generate.disabled=value;bookingButton.disabled=value;bookingCourse.disabled=value;voiceButton.disabled=value||voiceUnavailable||Boolean(voice.isProcessing?.());[recipient,subject,body,instructions].forEach(field=>field.readOnly=value);get('callbackReplyClose').disabled=sending;dialog.querySelector('.close').disabled=sending;refresh()};
 const close=()=>{if(sending)return;remember();previewObserver?.disconnect();voice();closeModal()};
 // With scripts disabled, same-origin access only lets the parent size the preview.
 frame.onload=()=>{
  if(!dialog.isConnected||frame.hidden)return;
  previewObserver?.disconnect();
  const content=frame.contentDocument?.body;
  if(!content)return;
  const resize=()=>{if(dialog.isConnected&&!frame.hidden)frame.style.height=Math.ceil(content.getBoundingClientRect().height+2)+'px'};
  content.querySelectorAll('img').forEach(img=>img.addEventListener('load',resize,{once:true}));
  if(window.ResizeObserver){previewObserver=new ResizeObserver(resize);previewObserver.observe(content)}
  resize();
 };
 bookingCourse.addEventListener('change',()=>{remember();editing();refresh()});
 bookingButton.onclick=async()=>{
  if(busy)return;
  if(draft.booking_enabled){draft.booking_enabled=false;bookingFields.hidden=true;bookingButton.textContent='Ajouter un rendez-vous téléphonique';bookingButton.setAttribute('aria-expanded','false');remember();editing();refresh();return}
  setBusy(true);
  try{
   if(!draft.booking_courses?.length){
    const result=await api(endpoint+'/booking-options');
    if(!dialog.isConnected)return;
    draft.booking_courses=result.courses;draft.booking_formation=draft.booking_formation||result.selected;
    bookingCourse.innerHTML='<option value="">Choisir une formation…</option>'+result.courses.map(course=>`<option value="${esc(course.code)}">${esc(course.label)}</option>`).join('');
    bookingCourse.value=draft.booking_formation||'';
   }
   draft.booking_enabled=true;bookingFields.hidden=false;bookingButton.textContent='Retirer le rendez-vous téléphonique';bookingButton.setAttribute('aria-expanded','true');remember();editing();bookingCourse.focus();
  }catch(error){if(dialog.isConnected)feedback.textContent=error.message}
  finally{if(dialog.isConnected)setBusy(false)}
 };
 dialog.querySelector('.close').onclick=close;get('callbackReplyClose').onclick=close;
 [recipient,subject,body,instructions].forEach(field=>field.addEventListener('input',()=>{remember();refresh();if(field===subject||field===body)editing()}));
 // Keep keyboard focus inside this large dialog; closing also stops the microphone.
 dialog.addEventListener('keydown',event=>{
  if(event.key==='Escape'){event.preventDefault();close()}
  if(event.key==='Tab'){
   const nodes=[...dialog.querySelectorAll('button,input,select,textarea,iframe')].filter(node=>!node.disabled&&node.getClientRects().length);
   const first=nodes[0],last=nodes.at(-1);
   if(event.shiftKey&&document.activeElement===first){event.preventDefault();last.focus()}
   else if(!event.shiftKey&&document.activeElement===last){event.preventDefault();first.focus()}
  }
 });
 generate.onclick=async()=>{
  if(busy)return;
  if(body.value.trim()&&!confirm('Remplacer le texte actuel par une nouvelle proposition ?'))return;
  setBusy(true);generate.textContent='Rédaction en cours…';feedback.textContent='Préparation de votre réponse…';
  try{
   voice.stop(true);await voice.whenSettled();if(!dialog.isConnected)return;setBusy(true);
   const result=await api(endpoint+'/generate-reply',{method:'POST',body:JSON.stringify({instructions:instructions.value})});
   if(!dialog.isConnected)return;
   subject.value=result.subject;body.value=result.body;remember();editing();feedback.textContent='Votre réponse est prête. Vous pouvez la modifier et vérifier l’aperçu avant l’envoi.';body.focus();
  }catch(error){if(dialog.isConnected)feedback.textContent=error.message}
  finally{if(dialog.isConnected){generate.textContent=body.value.trim()?'Regénérer la réponse':'Générer la réponse avec l’IA';setBusy(false)}}
 };
 preview.onclick=async()=>{
  if(busy)return;
  if(previewing){editing();return}
  setBusy(true);
  try{
   const result=await api(endpoint+'/reply-preview',{method:'POST',body:JSON.stringify({subject:subject.value,body:body.value,booking_formation:draft.booking_enabled?bookingCourse.value:''})});
   if(!dialog.isConnected)return;
   frame.srcdoc=result.html;frame.hidden=false;textArea.hidden=true;previewing=true;preview.textContent='Modifier le texte';
  }catch(error){if(dialog.isConnected)feedback.textContent=error.message}
  finally{if(dialog.isConnected)setBusy(false)}
 };
 const sendReply=async(button,markProcessed)=>{
  if(busy||button.disabled)return;
  const label=button.textContent;
  remember();sending=true;setBusy(true);button.textContent='Envoi en cours…';feedback.textContent='Envoi de votre réponse…';
  try{
   voice.stop(true);await voice.whenSettled();setBusy(true);
   const result=await api(endpoint+'/reply',{method:'POST',body:JSON.stringify({recipient:recipient.value,subject:subject.value,body:body.value,revision:row.revision||'',operation_id:operation,mark_processed:markProcessed,booking_formation:draft.booking_enabled?bookingCourse.value:''})});
   const index=callbackRequests.findIndex(item=>String(item.id)===String(row.id));
   if(index>=0)callbackRequests[index]=result.request;
   callbackRequestPendingCount=Math.max(0,Number(result.callback_pending_count)||0);
   callbackReplyDrafts.delete(row.id);previewObserver?.disconnect();voice();closeModal();updateCallbackRequestNavCount();drawCallbackRequests();
   toast(result.request.status==='processed'?'Réponse envoyée. La demande est maintenant traitée.':'Réponse envoyée. La demande de rappel reste ouverte.');
  }catch(error){if(dialog.isConnected){feedback.textContent=error.message;remember()}}
  finally{sending=false;if(dialog.isConnected){button.textContent=label;setBusy(false)}}
 };
 sendOnly.onclick=()=>sendReply(sendOnly,false);
 send.onclick=()=>sendReply(send,true);
 refresh();instructions.focus();
}
function callbackRequestsTable(rows){
 if(!rows.length){
  const emptyTitle=callbackRequestFilter==='pending'?'Aucune demande à traiter':callbackRequestFilter==='processed'?'Aucune demande traitée':'Aucune demande de rappel';
  return`<section class="card callback-request-empty"><span aria-hidden="true">☎</span><b>${emptyTitle}</b><p>Aucune demande ne correspond à ce filtre ou à votre recherche.</p></section>`;
 }
 return `<section class="card table-card callback-request-card"><div class="table-wrap" tabindex="0" aria-label="Liste des demandes de rappel"><table class="callback-request-table"><colgroup><col class="callback-request-col-caller"><col class="callback-request-col-contact"><col class="callback-request-col-note"><col class="callback-request-col-appointment"><col class="callback-request-col-crm"><col class="callback-request-col-received"><col class="callback-request-col-status"><col class="callback-request-col-action"></colgroup><thead><tr><th>Appelant</th><th>Coordonnées</th><th>Demande</th><th>Rendez-vous</th><th>Fiche CRM</th><th>Reçue le</th><th>Statut</th><th>Action</th></tr></thead><tbody>${rows.map(row=>{
  const processed=row.status==='processed',contactMarkup=row.crm_contact_id?`<div class="callback-request-link"><span class="callback-request-linked">Fiche existante</span><b>${esc(row.crm_contact_name||row.display_name)}</b>${row.crm_contact_status?`<small>${esc(row.crm_contact_status)}</small>`:''}<a class="btn" href="/crm/contacts?fiche=${encodeURIComponent(row.crm_contact_id)}">Ouvrir la fiche</a></div>`:row.prospect_callback?'<div class="callback-request-link"><span class="callback-request-unlinked">Rapprochement à vérifier</span></div>':'<div class="callback-request-link"><span class="callback-request-unlinked">Aucune piste existante</span><small>Créez une fiche en conservant cette demande.</small><button class="btn blue callback-request-convert" type="button">Convertir en fiche</button></div>',phone=row.telephone?`<a href="tel:${encodeURIComponent(row.telephone)}">${esc(formatContactPhone(row.telephone))}</a>`:'<span>—</span>',email=row.email?`<a href="mailto:${encodeURIComponent(row.email)}">${esc(row.email)}</a>`:'',statusMarkup=callbackRequestStatus(row);
  return`<tr id="rappel-${esc(row.id)}" class="callback-request-row ${processed?'is-processed':'is-pending'}" data-callback-request="${esc(row.id)}"><td><div class="person"><span class="avatar">${esc(callbackRequestInitials(row))}</span><div><b>${esc(row.display_name)}</b><small>Demande de rappel</small></div></div></td><td><div class="callback-request-contact">${phone}${email}</div></td><td>${callbackRequestBrief(row,true)}</td><td>${callbackRequestAppointment(row)}</td><td>${contactMarkup}</td><td><time>${callbackRequestReceivedAt(row)}</time></td><td>${statusMarkup}${callbackTeamNotification(row)}</td><td>${callbackRequestActions(row)}</td></tr>${callbackRequestCommentRow(row)}`;
 }).join('')}</tbody></table></div></section>`;
}
function drawCallbackRequests(){
 const input=document.querySelector('#callbackRequestSearch'),results=document.querySelector('#callbackRequestResults'),count=document.querySelector('#callbackRequestCount');
 if(!input||!results||!count)return;
 const pending=callbackRequests.filter(row=>row.status!=='processed').length,processed=callbackRequests.length-pending;
 const stats={callbackRequestPendingStat:pending,callbackRequestProcessedStat:processed,callbackRequestTotalStat:callbackRequests.length};
 Object.entries(stats).forEach(([id,value])=>{const element=document.querySelector(`#${id}`);if(element)element.textContent=value});
 const pendingLabel=document.querySelector('#callbackRequestPendingLabel'),processedLabel=document.querySelector('#callbackRequestProcessedLabel');
 if(pendingLabel)pendingLabel.textContent=`demande${pending>1?'s':''} en attente`;
 if(processedLabel)processedLabel.textContent=`demande${processed>1?'s':''} clôturée${processed>1?'s':''}`;
 document.querySelectorAll('[data-callback-filter]').forEach(button=>{const value=button.dataset.callbackFilter,total=value==='pending'?pending:value==='processed'?processed:callbackRequests.length,buttonCount=button.querySelector('span');if(buttonCount)buttonCount.textContent=total});
 const query=normalizeGlobalSearch(callbackRequestSearch),filtered=callbackRequests.filter(row=>callbackRequestFilter==='all'||(callbackRequestFilter==='processed'?row.status==='processed':row.status!=='processed')).filter(row=>normalizeGlobalSearch([row.display_name,row.telephone,row.email,row.notes,row.recipient,row.claimed_by,row.motif,row.formation,row.due_label,row.funding_note,row.rdv,row.comment,row.crm_contact_name,row.crm_contact_status,row.processed_by].join(' ')).includes(query));
 const scrollLeft=results.querySelector('.table-wrap')?.scrollLeft||0,drafts=new Map();
 results.querySelectorAll('.callback-request-comment-row textarea:not(:disabled)').forEach(input=>{
  if(input.value!==input.defaultValue)drafts.set(input.closest('tr').dataset.callbackRequest,input.value);
 });
 results.innerHTML=callbackRequestsTable(filtered);
 if(scrollLeft&&results.querySelector('.table-wrap'))results.querySelector('.table-wrap').scrollLeft=scrollLeft;
 if(drafts.size)results.querySelectorAll('.callback-request-comment-row textarea').forEach(input=>{
  const id=input.closest('tr').dataset.callbackRequest;
  if(drafts.has(id))input.value=drafts.get(id);
 });
 count.textContent=`${filtered.length} demande${filtered.length>1?'s':''}`;
 results.querySelectorAll('.callback-assign').forEach(button=>button.onclick=()=>{
  const row=callbackRequests.find(item=>item.id===button.closest('tr').dataset.callbackRequest);
  if(row)editCallbackAssignment(row,button);
 });
 results.querySelectorAll('.callback-reply-open').forEach(button=>button.onclick=()=>{
  const row=callbackRequests.find(item=>String(item.id)===String(button.closest('[data-callback-request]')?.dataset.callbackRequest));
  if(row)callbackReplyModal(row);
 });
 results.querySelectorAll('.callback-team-notify').forEach(button=>button.onclick=async()=>{
  const row=callbackRequests.find(item=>item.id===button.closest('[data-callback-request]')?.dataset.callbackRequest);
  if(!row)return;
  button.disabled=true;
  try{
   const session=await api('/api/secretariat/session');
   const result=await api(`/api/crm/callback-requests/${encodeURIComponent(row.id)}/team-notification`,{
    method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':session.csrf},body:'{}'
   });
   row.team_notification=result.team_notification;
   drawCallbackRequests();
  }catch(error){button.disabled=false;toast(error.message,true)}
 });
 results.querySelectorAll('.callback-history-open').forEach(button=>button.onclick=()=>{
  const row=callbackRequests.find(item=>String(item.id)===String(button.closest('[data-callback-request]')?.dataset.callbackRequest));
  if(row)callbackEmailHistoryModal(row);
 });
 results.querySelectorAll('.callback-request-action').forEach(button=>button.onclick=async()=>{
  const row=button.closest('[data-callback-request]'),requestId=row?.dataset.callbackRequest,nextStatus=button.dataset.callbackStatus;
  if(!requestId)return;
  const label=button.textContent;
  button.disabled=true;
  button.textContent='Enregistrement…';
  try{
   await saveCallbackRequestStatus(requestId,nextStatus,button.dataset.callbackOutcome);
   drawCallbackRequests();
   toast('Suivi du message enregistré');
  }catch(error){button.disabled=false;button.textContent=label;toast(error.message,true);if(error.message.includes('a changé'))refreshCrmSectionData(C.section)}
 });
 results.querySelectorAll('.callback-request-comment-save').forEach(button=>button.onclick=async()=>{
  const row=button.closest('[data-callback-request]'),requestId=row?.dataset.callbackRequest,textarea=row?.querySelector('textarea'),comment=textarea?.value.trim()||'';
  if(!requestId||!textarea)return;
  button.disabled=true;textarea.disabled=true;button.textContent='Enregistrement…';
  try{
   const result=await api(`/api/crm/callback-requests/${encodeURIComponent(requestId)}`,{method:'PATCH',body:JSON.stringify({comment})}),index=callbackRequests.findIndex(item=>String(item.id)===String(requestId));
   if(index>=0)callbackRequests[index]=result.request;
   drawCallbackRequests();toast(comment?'Commentaire interne enregistré':'Commentaire interne supprimé');
  }catch(error){button.disabled=false;textarea.disabled=false;button.textContent='Enregistrer';toast(error.message,true)}
 });
 results.querySelectorAll('.callback-request-convert').forEach(button=>button.onclick=async()=>{
  const row=button.closest('[data-callback-request]'),requestId=row?.dataset.callbackRequest,oldLabel=button.textContent;
  if(!requestId)return;
  button.disabled=true;button.textContent='Création…';
  try{
   const result=await api(`/api/crm/callback-requests/${encodeURIComponent(requestId)}/convert`,{method:'POST',body:'{}'}),index=callbackRequests.findIndex(item=>String(item.id)===String(requestId));
   if(index>=0)callbackRequests[index]=result.request;
   if(result.contact){const contactIndex=contacts.findIndex(item=>String(item.id)===String(result.contact.id));contactIndex>=0?Object.assign(contacts[contactIndex],result.contact):contacts.unshift(result.contact)}
   if(result.callback_pending_count!==undefined)callbackRequestPendingCount=Math.max(0,Number(result.callback_pending_count)||0);
   updateCallbackRequestNavCount();drawCallbackRequests();toast(result.created?'Fiche prospect créée':'Fiche prospect déjà liée');
  }catch(error){button.disabled=false;button.textContent=oldLabel;toast(error.message,true)}
 });
}
let lastCallbackAnchor='';
function callbackRequestsPage(){
 const target=location.hash.startsWith('#rappel-')?location.hash.slice(1):'';
 const focusTarget=target && lastCallbackAnchor!==target;
 if(focusTarget){callbackRequestFilter='all';callbackRequestSearch=''}
 const pending=callbackRequests.filter(row=>row.status!=='processed').length,processed=callbackRequests.length-pending;
 page.innerHTML=header('SECRÉTARIAT','Demande de rappel','Retrouvez les messages du secrétariat et les prospects qui ont demandé à être rappelés.')+`<section class="callback-request-stats"><article class="is-pending"><span>À traiter</span><strong id="callbackRequestPendingStat">${pending}</strong><small id="callbackRequestPendingLabel">demande${pending>1?'s':''} en attente</small></article><article class="is-processed"><span>Traitées</span><strong id="callbackRequestProcessedStat">${processed}</strong><small id="callbackRequestProcessedLabel">demande${processed>1?'s':''} clôturée${processed>1?'s':''}</small></article><article><span>Total reçu</span><strong id="callbackRequestTotalStat">${callbackRequests.length}</strong><small>historique complet</small></article></section><div class="callback-request-toolbar"><div class="callback-request-status-filters" role="group" aria-label="Filtrer les demandes selon leur statut"><button type="button" data-callback-filter="pending" aria-pressed="${callbackRequestFilter==='pending'}" class="${callbackRequestFilter==='pending'?'active':''}">À traiter <span>${pending}</span></button><button type="button" data-callback-filter="processed" aria-pressed="${callbackRequestFilter==='processed'}" class="${callbackRequestFilter==='processed'?'active':''}">Traitées <span>${processed}</span></button><button type="button" data-callback-filter="all" aria-pressed="${callbackRequestFilter==='all'}" class="${callbackRequestFilter==='all'?'active':''}">Toutes <span>${callbackRequests.length}</span></button></div><div class="filters callback-request-filters"><input id="callbackRequestSearch" aria-label="Rechercher une demande de rappel" placeholder="⌕  Nom, e-mail, téléphone ou demande…" value="${esc(callbackRequestSearch)}"><span class="filter-result-count" id="callbackRequestCount"></span></div></div><div id="callbackRequestResults"></div>`;
 const input=document.querySelector('#callbackRequestSearch');
 input.oninput=()=>{callbackRequestSearch=input.value;drawCallbackRequests()};
 document.querySelectorAll('[data-callback-filter]').forEach(button=>button.onclick=()=>{callbackRequestFilter=button.dataset.callbackFilter;document.querySelectorAll('[data-callback-filter]').forEach(item=>{item.classList.toggle('active',item===button);item.setAttribute('aria-pressed',String(item===button))});drawCallbackRequests()});
 drawCallbackRequests();
 if(focusTarget){const row=document.getElementById(target);if(row){lastCallbackAnchor=target;row.scrollIntoView({block:'center'})}}
}
function listContactsForType(type,activeContacts=crmActiveContacts()){
 if(type==='pistes'){
  const dashboardView=dashboardDrilldownState();
  if(!dashboardView&&isFolderQueue(statusFilter)){
   const ft=statusFilter===FT_PENDING_PIPELINE_STATUS;
   return ((ft?ftPendingFolders:cpfPendingFolders)||[]).map(folder=>{
    const contact=folder.contact_id?contactInStore(folder.contact_id):null;
    return {...contact,id:contact?.id,crm_contact:contact,cpf_folder_id:folder.folder_id,edof_url:folder.edof_url,
     prenom:folder.prenom||contact?.prenom,nom:folder.nom||contact?.nom,
     ft_folder_id:ft?folder.folder_id:undefined,
     formation:folder.formation,desp_type:folder.desp_type,dates_formation:folder.dates_formation,lieu:folder.lieu||(ft?contact?.lieu:''),
     origine:contact?contact.origine:'Mon Compte Formation',filed_at:folder.filed_at};
   });
  }
  return dashboardView?dashboardDrilldownContacts(activeContacts,dashboardView):activeContacts.filter(contact=>!['Converti','Disqualifié'].includes(contact.statut));
 }
 if(type==='inscrits')return activeContacts.filter(contact=>contact.statut==='Converti');
 if(type==='disqualifies')return activeContacts.filter(contact=>contact.statut==='Disqualifié');
 if(type==='relances')return activeContacts.filter(contact=>contact.statut==='A relancer').sort((a,b)=>(a.relance_date||'9999').localeCompare(b.relance_date||'9999'));
 return [...activeContacts];
}
function pipelineStatusCount(activeContacts,s){
 if(s===FT_PENDING_PIPELINE_STATUS)return ftPendingFolders===null?'—':ftPendingFolders.length;
 if(s===CPF_PENDING_PIPELINE_STATUS)return cpfPendingFolders===null?'—':cpfPendingFolders.length;
 return activeContacts.filter(c=>contactHasPipelineStatus(c,s)).length;
}
function cpfFolderReference(row){
 const filed=/^(\d{4})-(\d{2})-(\d{2})/.exec(row.filed_at||'');
 const date=filed?` · ${filed[3]}/${filed[2]}/${filed[1]}`:'';
 const id=esc(row.cpf_folder_id);
 if(row.ft_folder_id)return `<small class="crm-cpf-reference"><a href="${esc(row.edof_url)}" target="_blank" rel="noopener noreferrer">Dossier ${id}</a>${date}</small>`;
 return `<small class="crm-cpf-reference"><a href="${esc(row.edof_url)}" target="_blank" rel="noopener noreferrer">Dossier ${id}</a>${date}<button type="button" class="crm-cpf-hide" data-cpf-hide="${id}" aria-label="Masquer dans le CRM le dossier ${id}"${cpfVisibilitySaving?' disabled':''}>Masquer dans le CRM</button></small>`;
}
function refreshHiddenCpfPanel(){
 const panel=document.querySelector('#cpfHiddenPanel');
 if(!panel)return;
 panel.hidden=!cpfHiddenFolders.length;
 if(panel.hidden)panel.open=false;
 panel.querySelector('summary').textContent=`Dossiers masqués (${cpfHiddenFolders.length})`;
 panel.querySelector('ul').innerHTML=cpfHiddenFolders.map(folder=>{
  const id=esc(folder.folder_id);
  return `<li><span><b>${esc(displayName(folder)||'Identité à compléter')}</b><small>Dossier ${id}${folder.formation?' · '+esc(folder.formation):''}</small></span><button type="button" class="btn" data-cpf-restore="${id}" aria-label="Réafficher le dossier ${id} dans le CRM"${cpfVisibilitySaving?' disabled':''}>Réafficher</button></li>`;
 }).join('');
}
async function changeCpfVisibility(folderId,hidden){
 if(cpfVisibilitySaving)return;
 cpfVisibilitySaving=true;
 cpfVisibilityRevision++;
 const controls=()=>document.querySelectorAll('[data-cpf-hide],[data-cpf-restore]');
 controls().forEach(button=>{button.disabled=true});
 try{
  const result=await api(`/api/crm/cpf-dossiers/${encodeURIComponent(folderId)}/visibilite`,{method:'PUT',body:JSON.stringify({hidden})});
  cpfPendingFolders=result.cpf_pending_folders;
  cpfHiddenFolders=result.cpf_hidden_folders;
  refreshPipelineQueues();
  toast(hidden?`Dossier ${folderId} masqué dans le CRM.`:`Dossier ${folderId} réaffiché dans le CRM.`);
 }catch(error){toast(error.message,true)}
 finally{
  cpfVisibilitySaving=false;
  cpfVisibilityRevision++;
  controls().forEach(button=>{button.disabled=false});
  crmUpdateCursor='';crmUpdateRevision='';
  scheduleCrmRefresh(1000);
 }
}
function listPage(type){const activeContacts=crmActiveContacts(),dashboardView=type==='pistes'?dashboardDrilldownState():null;let list=listContactsForType(type,activeContacts),title='Tous les contacts',sub='Votre base de contacts centralisée.';if(type==='pistes'){if(dashboardView){title=dashboardView.label;sub=`Pistes correspondant exactement à la carte du tableau de bord · ${dashboardDrilldownRangeLabel(dashboardView)}.`}else{title='Pipeline des pistes';sub='Pilotez vos opportunités et le financement de chaque candidat.'}}if(type==='inscrits'){title='Inscrits';sub='Les candidats convertis et inscrits en formation.'}if(type==='disqualifies'){title='Prospects disqualifiés';sub='Retrouvez tous les dossiers écartés dans une vue dédiée.'}if(type==='relances'){title='Relances';sub='Toutes les personnes à recontacter, classées par date.'}if(statusFilter)list=list.filter(c=>contactHasPipelineStatus(c,statusFilter));const isLeads=type==='pistes';
 const cpfView=isLeads&&!dashboardView&&isFolderQueue(statusFilter);if(isLeads)list=sortPipelineLeads(list,leadScoreSort);
 if(cpfView&&statusFilter===FT_PENDING_PIPELINE_STATUS)sub='Chaque numéro de dossier en instruction dans Intégrale EDOF est compté une seule fois.';
 if(isLeads&&!dashboardView&&statusFilter===FT_REVIEW_PIPELINE_STATUS)sub='Ces pistes sont signalées en cours dans le CRM. Intégrale EDOF ne confirme pas encore leur instruction par France Travail.';
 const folderOptions=!cpfView?[]:statusFilter===FT_PENDING_PIPELINE_STATUS?(ftPendingFolders||[]):[...(cpfPendingFolders||[]),...cpfHiddenFolders];
 const formations=cpfView?[...new Set(folderOptions.map(row=>row.formation).filter(Boolean))].sort():contactFormationOptions;const origins=isLeads?leadOriginFilterOptions(list):[],drilldownBanner=dashboardView?`<div class="dashboard-drilldown-banner"><a href="/crm">← Retour au tableau de bord</a><span>Filtre actif : <b>${esc(dashboardView.label)}</b> · ${esc(dashboardDrilldownRangeLabel(dashboardView))}</span></div>`:'',kpis=isLeads&&!dashboardView?`<div class="pipeline-heading"><h2>Étapes du pipeline</h2><button class="btn" id="manageStatuses">⚙ Gérer les étapes</button></div><div class="status-grid">${pipelineOverviewStatuses().map(s=>`<button type="button" class="status-kpi ${statusFilter===s?'active':''}" data-status="${esc(s)}" aria-pressed="${statusFilter===s}"><b>${pipelineStatusCount(activeContacts,s)}</b><span>${esc(s)}</span></button>`).join('')}</div>`:'',sessionFilter=isLeads?'<select id="sessionFilter" aria-label="Filtrer par session de formation"><option value="">Toutes les sessions</option></select>':'',originFilter=isLeads?`<select id="originFilter" aria-label="Filtrer selon l’origine"><option value="">Toutes les origines principales</option>${origins.map(origin=>`<option value="${esc(origin)}">${esc(origin)}</option>`).join('')}</select>`:'',bulkBar=isLeads?`<section class="lead-bulk-bar" id="leadBulkBar" hidden><div><b><span id="leadSelectedCount">0</span> piste(s) sélectionnée(s)</b><small>Choisissez l’action à appliquer à toutes les pistes sélectionnées.</small></div><div class="lead-bulk-actions"><button class="btn" type="button" id="changeSelectedLeadStatus">${crmIcon('check')} Changer le statut</button><button class="btn" type="button" data-bulk-message="email">${crmIcon('mail')} Envoyer un e-mail</button><button class="btn" type="button" data-bulk-message="sms">${crmIcon('message')} Envoyer un SMS</button><button class="btn danger" type="button" id="deleteSelectedLeads">⌫ Supprimer</button><button class="btn lead-clear-selection" type="button" id="clearLeadSelection">Annuler la sélection</button></div></section>`:'';return header('RELATION CLIENT',title,sub)+drilldownBanner+kpis+`<div class="filters${cpfView?' crm-cpf-filters':''}"><input id="listSearch" aria-label="Rechercher une piste" placeholder="⌕  Nom, e-mail ou téléphone…"><select id="formationFilter" aria-label="Filtrer par formation"><option value="">Toutes les formations</option>${formations.map(x=>`<option>${esc(x)}</option>`).join('')}</select>${sessionFilter}<select id="lieuFilter" aria-label="Filtrer par lieu"><option value="">Tous les lieux</option><option>Paris</option><option>Côte d’Azur</option><option>Auvergne</option></select>${originFilter}${isLeads?'<button class="btn lead-select-all-button" type="button" id="selectAllLeads">Tout sélectionner</button>':''}<span class="filter-result-count" id="filterResultCount">${list.length} ${cpfView?'dossier':'piste'}${list.length>1?'s':''}</span></div>${bulkBar}${cpfView&&statusFilter===CPF_PENDING_PIPELINE_STATUS?'<details id="cpfHiddenPanel" class="crm-cpf-hidden" hidden><summary>Dossiers masqués</summary><ul></ul></details>':''}<div id="resultTable">${table(list,{selectable:isLeads,scoreSortable:isLeads,showCompleteness:isLeads,showDespJourney:isLeads,cpfView})}</div>`}
function updateLeadSelectionControls(){const visible=new Set(visibleLeadIds),selectedVisible=visibleLeadIds.filter(id=>selectedLeadIds.has(id)).length,allVisible=visibleLeadIds.length>0&&selectedVisible===visibleLeadIds.length,checkbox=document.querySelector('#leadSelectAll'),button=document.querySelector('#selectAllLeads'),bar=document.querySelector('#leadBulkBar'),count=document.querySelector('#leadSelectedCount');if(checkbox){checkbox.checked=allVisible;checkbox.indeterminate=selectedVisible>0&&!allVisible}if(button){const label=statusFilter===CPF_PENDING_PIPELINE_STATUS?'Sélectionner les contacts':'Tout sélectionner';button.textContent=allVisible?'Tout désélectionner':`${label}${visible.size?` (${visible.size})`:''}`;button.disabled=!visible.size}if(count)count.textContent=selectedLeadIds.size;if(bar)bar.hidden=!selectedLeadIds.size}
function bindLeadSelection(list){const visible=new Set(list.filter(contact=>contact.id).map(contact=>String(contact.id)));visibleLeadIds=[...visible];[...selectedLeadIds].forEach(id=>{if(!visible.has(id))selectedLeadIds.delete(id)});document.querySelectorAll('[data-lead-select]').forEach(input=>input.onchange=()=>{const id=String(input.dataset.leadSelect);input.checked?selectedLeadIds.add(id):selectedLeadIds.delete(id);
 document.querySelectorAll('[data-lead-select]').forEach(other=>{if(other.dataset.leadSelect===id)other.checked=input.checked});
 updateLeadSelectionControls()});document.querySelector('#leadSelectAll')?.addEventListener('change',event=>{visibleLeadIds.forEach(id=>event.target.checked?selectedLeadIds.add(id):selectedLeadIds.delete(id));document.querySelectorAll('[data-lead-select]').forEach(input=>{input.checked=event.target.checked});updateLeadSelectionControls()});updateLeadSelectionControls()}
const bulkDisqualificationReasons=['Financement refusé','Prix trop élevé','Distance / mobilité','Prérequis non remplis','Injoignable','Choix d’un autre organisme','Projet reporté','Autre'];
function bulkLeadStatusModal(){
 const count=selectedLeadIds.size;if(!count)return toast('Sélectionnez au moins une piste',true);
 modal('Changer le statut des pistes',`<div class="bulk-message-summary"><span>${crmIcon('check')}</span><div><b>${count} piste${count>1?'s':''} sélectionnée${count>1?'s':''}</b><p>Le nouveau statut sera appliqué à toutes les fiches sélectionnées.</p></div></div><div class="field"><label>Nouveau statut</label><select id="bulkLeadStatus"><option value="">Choisir un statut…</option>${S.map(status=>`<option value="${esc(status)}">${esc(status)}</option>`).join('')}</select></div><div id="bulkDisqualificationFields" hidden><div class="field"><label>Motif de disqualification obligatoire</label><select id="bulkDisqualificationReason"><option value="">Choisir un motif…</option>${bulkDisqualificationReasons.map(reason=>`<option value="${esc(reason)}">${esc(reason)}</option>`).join('')}</select></div><div class="field"><label>Précisions facultatives</label><textarea id="bulkDisqualificationDetail" rows="3"></textarea></div><div class="field"><label>Date de réactivation facultative</label><input id="bulkReactivationDate" type="date"></div></div>`,`<button class="btn" id="cancelBulkLeadStatus">Annuler</button><button class="btn blue" id="confirmBulkLeadStatus" disabled>Appliquer</button>`);
 const status=document.querySelector('#bulkLeadStatus'),fields=document.querySelector('#bulkDisqualificationFields'),reason=document.querySelector('#bulkDisqualificationReason'),submit=document.querySelector('#confirmBulkLeadStatus');
 document.querySelector('#cancelBulkLeadStatus').onclick=closeModal;
 const refresh=()=>{const disqualifying=status.value==='Disqualifié';fields.hidden=!disqualifying;submit.disabled=!status.value||(disqualifying&&!reason.value)};
 status.onchange=refresh;reason.onchange=refresh;
 submit.onclick=async()=>{const ids=[...selectedLeadIds],payload={ids,action:'status',value:status.value};if(status.value==='Disqualifié')Object.assign(payload,{action:'disqualify',reason:reason.value,detail:document.querySelector('#bulkDisqualificationDetail').value.trim(),reactivation_date:document.querySelector('#bulkReactivationDate').value});submit.disabled=true;status.disabled=true;reason.disabled=true;try{const result=await api('/api/crm/contacts/bulk',{method:'PATCH',body:JSON.stringify(payload)});result.updated.forEach(updated=>mergeContactInStore(updated.id,updated));selectedLeadIds.clear();closeModal();render();toast(`${result.count} piste${result.count>1?'s':''} mise${result.count>1?'s':''} à jour`)}catch(error){submit.disabled=false;status.disabled=false;reason.disabled=false;toast(error.message,true)}};
}
function bulkLeadDeleteModal(){
 const count=selectedLeadIds.size;if(!count)return toast('Sélectionnez au moins une piste',true);
 modal('Supprimer les pistes sélectionnées',`<div class="database-delete-warning"><b>Cette action est irréversible.</b><p>Les ${count} piste${count>1?'s':''} sélectionnée${count>1?'s':''}, leur historique et leurs rendez-vous associés seront définitivement supprimés.</p><label for="bulkLeadDeleteConfirmation">Saisissez <strong>SUPPRIMER</strong> pour confirmer</label><input id="bulkLeadDeleteConfirmation" autocomplete="off" placeholder="SUPPRIMER"></div>`,`<button class="btn" id="cancelBulkLeadDelete">Annuler</button><button class="btn danger" id="confirmBulkLeadDelete" disabled>Supprimer définitivement</button>`,'database-delete-modal');
 const confirmation=document.querySelector('#bulkLeadDeleteConfirmation'),submit=document.querySelector('#confirmBulkLeadDelete');document.querySelector('#cancelBulkLeadDelete').onclick=closeModal;confirmation.oninput=()=>{submit.disabled=confirmation.value.trim()!=='SUPPRIMER'};submit.onclick=async()=>{const ids=[...selectedLeadIds];submit.disabled=true;submit.textContent='Suppression…';try{const result=await api('/api/crm/contacts/bulk',{method:'DELETE',body:JSON.stringify({ids})}),deleted=new Set(result.deleted_ids.map(String));contacts=contacts.filter(contact=>!deleted.has(String(contact.id)));crmAppointments=crmAppointments.filter(appointment=>!deleted.has(String(appointment.contact_id)));selectedLeadIds.clear();closeModal();render();toast(`${result.count} piste${result.count>1?'s':''} supprimée${result.count>1?'s':''}`)}catch(error){submit.disabled=false;submit.textContent='Supprimer définitivement';toast(error.message,true)}};confirmation.focus();
}
function bindList(type){const panel=document.querySelector('#cpfHiddenPanel');
 if(panel){
  refreshHiddenCpfPanel();
  document.querySelector('#resultTable').addEventListener('click',event=>{
   const button=event.target.closest('[data-cpf-hide]');
   if(button)changeCpfVisibility(button.dataset.cpfHide,true);
  });
  panel.addEventListener('click',event=>{
   const button=event.target.closest('[data-cpf-restore]');
   if(button)changeCpfVisibility(button.dataset.cpfRestore,false);
  });
 }
 let sessionSelect=document.querySelector('#sessionFilter');document.querySelectorAll('[data-status]').forEach(b=>b.onclick=()=>{statusFilter=statusFilter===b.dataset.status?'':b.dataset.status;selectedLeadIds.clear();render()});if(type==='pistes')document.querySelector('#manageStatuses')?.addEventListener('click',statusesModal);const refreshSessionOptions=()=>{if(!sessionSelect)return;const selected=sessionSelect.value,f=document.querySelector('#formationFilter').value,l=document.querySelector('#lieuFilter').value,rows=sessionFilterRows().filter(row=>(!f||row.formation===f)&&(!l||row.lieu===l));sessionSelect.innerHTML='<option value="">Toutes les sessions</option>'+rows.map(row=>`<option value="${esc(sessionFilterValue(row))}">${[row.formation,row.sessionName,row.lieu,row.venue,row.label].filter(Boolean).map(esc).join(' · ')}</option>`).join('');sessionSelect.value=[...sessionSelect.options].some(option=>option.value===selected)?selected:''};const filter=()=>{const cpfView=type==='pistes'&&!dashboardDrilldownState()&&isFolderQueue(statusFilter);let q=document.querySelector('#listSearch').value,f=document.querySelector('#formationFilter').value,l=document.querySelector('#lieuFilter').value,origin=document.querySelector('#originFilter')?.value||'',session=sessionSelect?.value.split(sessionFilterSeparator)||[],x=listContactsForType(type).filter(c=>(!statusFilter||contactHasPipelineStatus(c,statusFilter))&&(!f||c.formation===f)&&(!l||c.lieu===l)&&(!origin||canonicalCrmOrigin(c)===origin)&&(!sessionSelect?.value||(c.formation===session[0]&&(c.lieu||'')===session[1]&&c.dates_formation===session[2]))&&(contactMatchesSearch(c,q)||(cpfView&&c.cpf_folder_id.includes(q.trim()))));if(type==='pistes')x=sortPipelineLeads(x,leadScoreSort);document.querySelector('#resultTable').innerHTML=table(x,{selectable:type==='pistes',scoreSortable:type==='pistes',showCompleteness:type==='pistes',showDespJourney:type==='pistes',cpfView});const count=document.querySelector('#filterResultCount');if(count)count.textContent=`${x.length} ${cpfView?'dossier':'piste'}${x.length>1?'s':''}`;bindRows();if(type==='pistes'){document.querySelector('[data-score-sort]')?.addEventListener('click',()=>{leadScoreSort=nextLeadScoreSortDirection(leadScoreSort);filter()});bindLeadSelection(x)}};['formationFilter','lieuFilter'].forEach(id=>document.querySelector('#'+id).addEventListener('input',()=>{refreshSessionOptions();filter()}));['listSearch','sessionFilter','originFilter'].forEach(id=>document.querySelector('#'+id)?.addEventListener('input',filter));document.querySelector('#selectAllLeads')?.addEventListener('click',()=>{const allSelected=visibleLeadIds.length>0&&visibleLeadIds.every(id=>selectedLeadIds.has(id));visibleLeadIds.forEach(id=>allSelected?selectedLeadIds.delete(id):selectedLeadIds.add(id));document.querySelectorAll('[data-lead-select]').forEach(input=>{input.checked=!allSelected});updateLeadSelectionControls()});document.querySelector('#clearLeadSelection')?.addEventListener('click',()=>{selectedLeadIds.clear();document.querySelectorAll('[data-lead-select]').forEach(input=>{input.checked=false});updateLeadSelectionControls()});document.querySelector('#changeSelectedLeadStatus')?.addEventListener('click',bulkLeadStatusModal);document.querySelector('#deleteSelectedLeads')?.addEventListener('click',bulkLeadDeleteModal);document.querySelectorAll('[data-bulk-message]').forEach(button=>button.addEventListener('click',()=>bulkMessageModal(button.dataset.bulkMessage)));refreshSessionOptions();filter()}

const reservedStatuses=new Set(['A relancer','Disqualifié','Converti']);
function replaceStatuses(next){S.splice(0,S.length,...next);if(statusFilter&&!S.includes(statusFilter))statusFilter=''}
function statusesModal(){modal('Gérer les étapes du pipeline',`<p class="status-manager-intro">Ajoutez, renommez ou supprimez les étapes qui correspondent à votre processus commercial.</p><div class="status-manager">${S.map(s=>`<div class="status-manager-row"><span>${esc(s)}</span>${reservedStatuses.has(s)?'<small>Étape système</small>':`<button class="btn" data-edit-status="${esc(s)}">Modifier</button><button class="btn danger" data-delete-status="${esc(s)}">Supprimer</button>`}</div>`).join('')}</div><div class="status-add"><input id="newStatusLabel" maxlength="60" placeholder="Nom de la nouvelle étape"><button class="btn blue" id="addStatus">＋ Ajouter</button></div>`,'<button class="btn" id="closeStatuses">Fermer</button>','status-manager-modal');closeStatuses.onclick=closeModal;addStatus.onclick=async()=>{const label=newStatusLabel.value.trim();if(!label)return toast('Saisissez un intitulé',true);try{replaceStatuses(await api('/api/crm/statuses',{method:'POST',body:JSON.stringify({label})}));closeModal();render();toast('Étape ajoutée')}catch(e){toast(e.message,true)}};document.querySelectorAll('[data-edit-status]').forEach(button=>button.onclick=()=>editStatusModal(button.dataset.editStatus));document.querySelectorAll('[data-delete-status]').forEach(button=>button.onclick=()=>deleteStatus(button.dataset.deleteStatus))}
function editStatusModal(oldLabel){modal('Modifier l’étape',`<div class="field"><label>Intitulé</label><input id="editStatusLabel" maxlength="60" value="${esc(oldLabel)}"></div>`,`<button class="btn" id="cancelStatusEdit">Annuler</button><button class="btn blue" id="saveStatusEdit">Enregistrer</button>`);cancelStatusEdit.onclick=statusesModal;saveStatusEdit.onclick=async()=>{const label=editStatusLabel.value.trim();if(!label)return toast('Saisissez un intitulé',true);try{const result=await api(`/api/crm/statuses/${encodeURIComponent(oldLabel)}`,{method:'PATCH',body:JSON.stringify({label})});contacts.forEach(c=>{if(c.statut===oldLabel)c.statut=result.replacement});replaceStatuses(result.statuses);closeModal();render();toast('Étape renommée')}catch(e){toast(e.message,true)}}}
async function deleteStatus(label){if(!confirm(`Supprimer l’étape « ${label} » ? Les pistes concernées seront déplacées vers la première étape du pipeline.`))return;try{const result=await api(`/api/crm/statuses/${encodeURIComponent(label)}`,{method:'DELETE'});contacts.forEach(c=>{if(c.statut===label)c.statut=result.replacement});replaceStatuses(result.statuses);closeModal();render();toast('Étape supprimée')}catch(e){toast(e.message,true)}}

const calendarDateKey=date=>`${date.getFullYear()}-${String(date.getMonth()+1).padStart(2,'0')}-${String(date.getDate()).padStart(2,'0')}`;
function calendarFormationTone(appointment,contact={}){
  const value=[contact.formation,appointment?.name,appointment?.event_type_name].filter(Boolean).join(' ').normalize('NFD').replace(/[\u0300-\u036f]/g,'').toUpperCase();
  if(value.includes('DESP')||value.includes('DIRIGEANT'))return'desp';
  if(value.includes('SSIAP')||value.includes('SECURITE INCENDIE'))return'ssiap';
  if(value.includes('A3P')||value.includes('APR')||value.includes('GARDE DU CORPS')||value.includes('PROTECTION PHYSIQUE'))return'a3p';
  if(value.includes('VTC')||value.includes('CHAUFFEUR'))return'vtc';
  if(value.includes('APS')||value.includes('PREVENTION ET DE SECURITE'))return'aps';
  return'default';
}
function calendarAppointmentTreatment(appointment){
  const treatments={
    answered:{tone:'answered',label:'Traité · A répondu'},
    no_answer:{tone:'no-answer',label:'Traité · Sans réponse'},
  };
  return treatments[String(appointment?.response_status||'').toLowerCase()]||null;
}
function calendarContactMetrics(contact){
 if(!contact?.id)return'';
 const number=value=>{if(value===null||value===undefined||value==='')return null;const parsed=Number(value);return Number.isFinite(parsed)?Math.max(0,Math.min(100,Math.round(parsed))):null};
 const score=number(contact.integration_score?.score),sharedCompleteness=window.CRMWorkspace?.contactCompleteness?.(contact),completeness=number(sharedCompleteness);
 const tone=value=>value===null?'unavailable':value>=70?'good':value>=40?'watch':'low';
 const metric=(label,value,suffix)=>`<span class="calendar-contact-metric ${tone(value)}"><small>${label}</small><strong>${value===null?'Indisponible':`${value}${suffix}`}</strong></span>`;
 return `<div class="calendar-contact-metrics" aria-label="Indicateurs du dossier">${metric('Score d’intégration',score,' / 100')}${metric('Complétude du dossier',completeness,' %')}</div>`;
}
let calendarAvailability;
let lastCalendarOverview, calendarDayRequest, displayedCalendarDate, displayedCalendarRows;
const availabilityLifetime=45000,availabilityMaxAge=180000;
let availabilityTimer;

function createCalendarAvailability(panel) {
  const summary = panel.querySelector('.cassandre-days');
  const total = panel.querySelector('.cassandre-total strong');
  const notice = panel.querySelector('.cassandre-notice');
  const updated = panel.querySelector('.cassandre-updated');
  const clock = new Intl.DateTimeFormat('fr-FR', {timeZone:'Europe/Paris', hour:'2-digit', minute:'2-digit'});
  const cache = new Map();
  const dayLabel = new Intl.DateTimeFormat('fr-FR', {weekday:'short', day:'numeric', timeZone:'UTC'});
  const fullDate = new Intl.DateTimeFormat('fr-FR', {dateStyle:'full', timeZone:'UTC'});
  const rangeLabel = new Intl.DateTimeFormat('fr-FR', {day:'numeric', month:'long', timeZone:'UTC'});
  let today, lastDay;
  const isWeekday = date => date.getUTCDay() !== 0 && date.getUTCDay() !== 6;

  function isCountedDate() {
    const date = new Date(calendarSelectedDate + 'T12:00:00Z');
    return calendarSelectedDate >= today && isWeekday(date);
  }

  function updateDates() {
    const current = window.CRMAppointmentState.parisDayKey(new Date());
    if (today === current) return;
    today = current;
    cache.clear();
    const first = new Date(today + 'T12:00:00Z');
    while (!isWeekday(first)) first.setUTCDate(first.getUTCDate() + 1);
    const date = new Date(first);
    summary.replaceChildren();
    for (let index=0; index<5; index++) {
      if (index > 0) date.setUTCDate(date.getUTCDate() + (date.getUTCDay() === 5 ? 3 : 1));
      const tile = document.createElement('button');
      tile.type = 'button';
      tile.className = 'cassandre-day';
      tile.dataset.date = date.toISOString().slice(0,10);
      tile.title = fullDate.format(date);
      tile.innerHTML = `<span class="cassandre-day-date">${dayLabel.format(date)}</span><span class="cassandre-day-value"><b>—</b><small>libres</small></span>`;
      summary.append(tile);
    }
    lastDay = date.toISOString().slice(0,10);
    panel.querySelector('.cassandre-range').textContent = rangeLabel.formatRange(first,date);
  }

  function paint() {
    if (!panel.isConnected) return;
    const overview = cache.get('overview');
    for (const entry of cache.values()) {
      if (Date.now()-entry.checkedAt >= availabilityMaxAge) {
        delete entry.days;
        delete entry.checkedAt;
      }
    }
    const days = overview?.days;
    const appointmentsLabel = count => count > 1 ? 'places restantes' : 'place restante';
    total.textContent = days ? Object.values(days).reduce((sum,count)=>sum+count,0) : '—';
    summary.querySelectorAll('button').forEach(tile=>{
      const date = tile.dataset.date, count = days?.[date];
      tile.setAttribute('aria-pressed', String(date === calendarSelectedDate));
      tile.setAttribute('aria-label', `${tile.title}, ${count == null ? (overview?.error ? 'disponibilités inconnues' : 'disponibilités en attente') : `${count} ${appointmentsLabel(count)}`}`);
      tile.querySelector('b').textContent = count ?? '—';
      tile.querySelector('small').textContent = count == null || count > 1 ? 'libres' : 'libre';
      tile.classList.toggle('no-slots', count === 0);
    });
    const countedDate = isCountedDate();
    const inOverview = countedDate && calendarSelectedDate <= lastDay;
    const selected = inOverview ? overview : cache.get(calendarSelectedDate);
    const count = countedDate ? selected?.days?.[calendarSelectedDate] : 0;
    const badge = document.querySelector('#calendarDayFree');
    if (badge) {
      badge.dataset.state = count == null ? 'unknown' : count ? 'available' : 'empty';
      badge.textContent = count == null ? (selected?.error ? 'Disponibilité de Cassandre inconnue' : 'Disponibilités en cours…') : `${count} ${appointmentsLabel(count)} avec Cassandre`;
    }
    const error = overview?.error || selected?.error;
    updated.textContent = overview?.checkedAt
      ? `Mis à jour à ${clock.format(overview.checkedAt)}${overview.error ? ' · À revérifier' : overview.pending ? ' · Actualisation en cours…' : ''}`
      : overview?.error ? 'Disponibilités inconnues' : 'Recherche des disponibilités…';
    if (badge) badge.title = selected?.checkedAt ? `Disponibilités vérifiées à ${clock.format(selected.checkedAt)}` : '';
    notice.hidden = !error;
    if (error) notice.querySelector('span').textContent = error;
    panel.setAttribute('aria-busy', String(Boolean(overview?.pending)));
  }

  function seed(result) {
    const dates = [...summary.children].map(tile=>tile.dataset.date);
    const checkedAt = Date.parse(result?.checked_at);
    if (!dates.length || !Number.isFinite(checkedAt) || Date.now()-checkedAt>=availabilityMaxAge
        || window.CRMAppointmentState.parisDayKey(checkedAt)!==today
        || !dates.every(date=>Number.isInteger(result?.days?.[date]) && result.days[date]>=0)) return;
    const entry = cache.get('overview') || {};
    if (entry.checkedAt >= checkedAt) return;
    Object.assign(entry, {days:result.days, checkedAt, until:checkedAt+availabilityLifetime});
    delete entry.error;
    cache.set('overview',entry);
    lastCalendarOverview = result;
    paint();
  }

  // Only an open, visible calendar needs background requests. Reuse the
  // current totals while Calendly works and back off if the provider fails.
  function scheduleAvailability(){
    if(!panel.isConnected||document.hidden)return;
    clearTimeout(availabilityTimer);
    const active=[cache.get('overview')];
    if(calendarSelectedDate>lastDay&&isCountedDate())active.push(cache.get(calendarSelectedDate));
    const now=Date.now(),delays=[];
    for(const entry of active){
      if(!entry)continue;
      if(!entry.pending)delays.push(Math.max(5000,entry.until-now+1000));
      // Remove old figures even during a slow refresh or a retry backoff.
      if(entry.checkedAt)delays.push(Math.max(0,entry.checkedAt+availabilityMaxAge-now));
    }
    if(delays.length)availabilityTimer=setTimeout(()=>load(),Math.min(...delays,60000));
  }

  function fetchDays(key, dates, force) {
    const previous = cache.get(key);
    if (previous?.pending || (!force && previous?.until > Date.now())) return;
    const entry = previous || {};
    entry.pending = true;
    delete entry.error;
    if (!previous && cache.size >= 16) {
      const oldest = [...cache.keys()].find(value=>value !== 'overview');
      cache.delete(oldest);
    }
    cache.set(key,entry);
    const query = new URLSearchParams();
    if (key !== 'overview') query.set('date',key);
    if (force) query.set('refresh','1');
    api(`/api/crm/calendly/cassandre-availability?${query}`, {timeout:45000}).then(result=>{
      if (!dates.every(date=>Number.isInteger(result?.days?.[date]) && result.days[date] >= 0)) throw Error('Calendly a renvoyé des disponibilités incomplètes.');
      if (!panel.isConnected || cache.get(key)!==entry) return;
      const checkedAt = Date.parse(result.checked_at) || Date.now();
      if (entry.checkedAt > checkedAt) return;
      if (Date.now()-checkedAt>=availabilityMaxAge) throw Error('Les disponibilités doivent être revérifiées.');
      entry.days = Object.fromEntries(dates.map(date=>[date,result.days[date]]));
      entry.checkedAt = checkedAt;
      entry.until = checkedAt + availabilityLifetime;
      if (key==='overview') lastCalendarOverview = {days:entry.days, checked_at:new Date(checkedAt).toISOString()};
    }).catch(error=>{
      entry.error = error.message;
      entry.until = Date.now() + 60000;
    }).finally(()=>{ entry.pending=false; paint(); scheduleAvailability(); });
  }

  function load(force=false) {
    if (!panel.isConnected || document.hidden) return;
    updateDates();
    seed(lastCalendarOverview);
    const days = [...summary.children].map(tile=>tile.dataset.date);
    fetchDays('overview',days,force);
    if (calendarSelectedDate > lastDay && isCountedDate()) fetchDays(calendarSelectedDate,[calendarSelectedDate],force);
    paint();
    scheduleAvailability();
  }
  summary.onclick = event=>{
    const tile=event.target.closest('button[data-date]');
    if (tile) selectCalendarDate(tile.dataset.date);
  };
  notice.querySelector('button').onclick=()=>load(true);
  return {load,paint,seed};
}

function selectCalendarDate(date) {
  calendarSelectedDate=date;
  document.querySelector('#calendarDate').value=date;
  loadCalendar();
}
function changeCalendarDate(days) {
  const date=new Date(`${calendarSelectedDate}T12:00:00Z`);
  date.setUTCDate(date.getUTCDate()+days);
  selectCalendarDate(date.toISOString().slice(0,10));
}
function initialCalendarDay() {
 const requested = new URLSearchParams(location.search).get('date') || '';
 const date = new Date(requested + 'T12:00:00Z');
 if (/^\d{4}-\d{2}-\d{2}$/.test(requested) && Number.isFinite(date.getTime()) && date.toISOString().slice(0, 10) === requested) return requested;
 return window.CRMAppointmentState.parisDayKey(new Date());
}
function calendarPage(){
  calendarSelectedDate=initialCalendarDay();
  page.innerHTML=header('AGENDA COMMERCIAL','Calendrier','Rendez-vous et disponibilités de l’équipe commerciale.')+`
    <section id="cassandreAvailability" class="cassandre-panel" aria-labelledby="cassandreTitle">
      <div class="cassandre-heading">
        <span class="cassandre-portrait" aria-hidden="true"></span>
        <div><h2 id="cassandreTitle">Disponibilités de Cassandre</h2><p>Rendez-vous formation sur Calendly <span aria-hidden="true">·</span> Du lundi au vendredi <span aria-hidden="true">·</span> <span class="cassandre-range"></span></p><small class="cassandre-updated" aria-live="polite"></small></div>
      </div>
      <div class="cassandre-grid">
        <div class="cassandre-total" aria-live="polite"><span>Places restantes</span><strong>—</strong> <small>au total sur les 5 prochains jours</small></div>
        <div class="cassandre-days" role="group" aria-label="Places restantes par jour"></div>
      </div>
      <div class="cassandre-notice" role="status" hidden><span></span><button type="button">Réessayer</button></div>
    </section>
    <section class="calendar-shell"><div class="calendar-toolbar"><div class="calendar-date-picker"><button class="btn calendar-nav" id="calendarPrevious" aria-label="Jour précédent">‹</button><label for="calendarDate"><span>Date affichée</span><input id="calendarDate" type="date" value="${calendarSelectedDate}"></label><button class="btn calendar-nav" id="calendarNext" aria-label="Jour suivant">›</button><button class="btn" id="calendarToday">Aujourd’hui</button><span class="calendar-live"><i></i> Synchronisé avec Calendly</span></div><button class="btn blue" id="calendarRefresh">↻ Actualiser</button></div><div id="calendarContent" class="calendar-loading"><span class="sync-spinner"></span><p>Chargement de votre agenda…</p></div></section>`;
  calendarAvailability=createCalendarAvailability(document.querySelector('#cassandreAvailability'));
  calendarPrevious.onclick=()=>changeCalendarDate(-1);
  calendarNext.onclick=()=>changeCalendarDate(1);
  calendarToday.onclick=()=>selectCalendarDate(window.CRMAppointmentState.parisDayKey(new Date()));
  calendarDate.onchange=()=>{if(calendarDate.value)selectCalendarDate(calendarDate.value)};
  calendarRefresh.onclick=()=>loadCalendar(true);
  loadCalendar();
}
const pendingWhatsAppCalls=new Map();
const whatsAppUpdates=!C.external_meta && typeof BroadcastChannel==='function' ? new BroadcastChannel('crm-appel-whatsapp') : null;

function whatsAppCallCheckbox(contact){
 if(!contact.id || C.external_meta)return '';
 const id=String(contact.id),checked=pendingWhatsAppCalls.get(id) ?? (contact.appel_whatsapp===true);
 return `<label class="whatsapp-call"><input type="checkbox" data-whatsapp-contact="${esc(id)}" ${checked?'checked':''} ${pendingWhatsAppCalls.has(id)?'disabled':''}>Appel WhatsApp ?</label>`;
}
function showWhatsAppCall(id,checked){
 mergeContactInStore(id,{appel_whatsapp:checked});
 for(const row of displayedCalendarRows||[]){
  if(row.contact && String(row.contact.id)===id)row.contact.appel_whatsapp=checked;
 }
 for(const input of page.querySelectorAll('[data-whatsapp-contact]')){
  if(input.dataset.whatsappContact!==id)continue;
  input.checked=pendingWhatsAppCalls.get(id) ?? checked;
  input.disabled=pendingWhatsAppCalls.has(id);
 }
}
if(whatsAppUpdates)whatsAppUpdates.onmessage=({data})=>{
 if(typeof data?.id==='string' && typeof data.checked==='boolean')showWhatsAppCall(data.id,data.checked);
};
page.addEventListener('change',async event=>{
 const input=event.target.closest('input[data-whatsapp-contact]');
 if(!input)return;
 const id=input.dataset.whatsappContact,value=input.checked;
 if(pendingWhatsAppCalls.has(id))return;
 pendingWhatsAppCalls.set(id,value);
 showWhatsAppCall(id,value);
 let confirmed=!value;
 try{
  const result=await api(`/api/crm/contacts/${encodeURIComponent(id)}/appel-whatsapp`,{
   method:'PATCH',body:JSON.stringify({appel_whatsapp:value})
  });
  confirmed=result.appel_whatsapp;
  whatsAppUpdates?.postMessage({id,checked:confirmed});
 }catch(error){toast(error.message,true)}
 finally{pendingWhatsAppCalls.delete(id);showWhatsAppCall(id,confirmed)}
});
function calendarPhone(appointment,contact){
 const phone=appointment.calendar_slot.phone || contact.telephone;
 if(!phone && !contact.id)return '';
 return `<div class="calendar-phone-line">${phone?`<small class="calendar-phone">${esc(formatContactPhone(phone))}</small>`:''}${whatsAppCallCheckbox(contact)}</div>`;
}
function calendarDossierDetails(contact) {
  if (!contact.id) return '';
  const secondaryBadges = contactPipelineStatuses(contact)
    .filter(status => status === contact.statut_secondaire || status === 'Financement FT à vérifier' || SECONDARY_STATUSES.includes(status))
    .map(badge).join('');
  const session = String(contact.dates_formation || '').trim() || 'À préciser';
  const centre = String(contact.lieu || '').trim();
  return `<div class="calendar-dossier-badges" role="group" aria-label="Statuts et session souhaitée" tabindex="0">
    ${secondaryBadges}${contactCnapsStatusMarkup(contact, {inHeader: false})}
    <small class="calendar-desired-session">Session souhaitée · <strong>${esc(session)}</strong>${centre ? ` · ${esc(centre)}` : ''}</small>
  </div>`;
}
function renderCalendarAppointments(appointments){const root=document.querySelector('#calendarContent');if(!root)return;const date=new Date(`${calendarSelectedDate}T12:00:00`),items=(appointments||[]).filter(a=>a.calendar_slot?.day===calendarSelectedDate).sort((a,b)=>a.calendar_slot.start-b.calendar_slot.start);root.className='calendar-days';root.innerHTML=`<section class="calendar-day"><header><div class="calendar-date"><strong>${date.getDate()}</strong><span>${date.toLocaleDateString('fr-FR',{weekday:'long'})}<small>${date.toLocaleDateString('fr-FR',{month:'long',year:'numeric'})}</small></span></div><div class="calendar-day-counts"><span>${items.length} rendez-vous prévu${items.length>1?'s':''}</span><span class="calendar-free-count" id="calendarDayFree" aria-live="polite"></span></div></header>${items.length?`<div class="calendar-events">${items.map(a=>{const c=a.contact||{},name=a.calendar_slot.person,treatment=calendarAppointmentTreatment(a),treatmentClass=treatment?` calendar-treated-${treatment.tone}`:'';return `<article class="calendar-event calendar-appointment calendar-training-${calendarFormationTone(a,c)}${treatmentClass}" ${c.id?`data-id="${esc(c.id)}"`:''}>
  <time>${esc(a.calendar_slot.time)}</time><i></i>
  <div class="calendar-appointment-heading">
    <b>${esc(a.name||'Rendez-vous Calendly')}</b>
    <span>${esc(name)}${c.formation?` · ${esc(c.formation)}`:''}</span>
  </div>
  ${calendarDossierDetails(c)}
  <div class="calendar-appointment-details">
    ${calendarPhone(a,c)}
    <small class="calendar-host">Interlocuteur : ${esc(a.host_name||'Non renseigné')}</small>
    ${calendarContactMetrics(c)}
  </div>
  <div class="calendar-event-side">
    ${treatment?`<span class="calendar-treatment-badge ${treatment.tone}">✓ ${esc(treatment.label)}</span>`:''}
    <span class="calendar-duration">${a.end_time?Math.round((new Date(a.end_time)-new Date(a.start_time))/60000)+' min':'Calendly'}</span>
    ${appointmentResponseControl(a)}
  </div>
</article>`}).join('')}</div>`:'<div class="calendar-empty"><b>Aucun rendez-vous ce jour-là</b><span>Choisissez une autre date pour consulter l’agenda.</span></div>'}</section>`;calendarAvailability?.paint();bindRows();bindAppointmentResponseControls(items,()=>loadCalendar())}
async function loadCalendar(manual=false){
  const root=document.querySelector('#calendarContent'),button=document.querySelector('#calendarRefresh');
  if(!root)return;
  const date=calendarSelectedDate;
  calendarAvailability?.load(manual);
  if(calendarDayRequest?.root===root && calendarDayRequest.date===date && !manual)return;
  const request={root,date};
  calendarDayRequest=request;
  button.disabled=manual;
  if(displayedCalendarDate===date)renderCalendarAppointments(displayedCalendarRows);
  else {root.className='calendar-loading';root.innerHTML='<span class="sync-spinner"></span><p>Chargement des rendez-vous…</p>'}
  try{
    const data=await api(`/api/crm/calendly/appointments?date=${encodeURIComponent(date)}&navigation=1`);
    if(!root.isConnected || calendarDayRequest!==request)return;
    displayedCalendarDate=date;
    displayedCalendarRows=data.appointments||[];
    if(data.navigation){
      crmSettings=data.navigation.settings;
      notifications=data.navigation.notifications;
      callbackRequestPendingCount=data.navigation.callback_pending_count;
      if(leadCount)leadCount.textContent=data.navigation.new_leads;
      updateNotificationCount();updateCallbackRequestNavCount();showWaitingCallNotice(notifications);
    }
    calendarAvailability?.seed(data.availability);
    renderCalendarAppointments(displayedCalendarRows);
  }catch(e){
    if(!root.isConnected || calendarDayRequest!==request)return;
    if(displayedCalendarDate===date)toast(e.message,true);
    else {root.className='activity-empty error-text';root.textContent=e.message}
  }finally{if(calendarDayRequest===request){calendarDayRequest=null;button.disabled=false}}
}
function changeReminderDate(days){const date=new Date(`${reminderSelectedDate}T12:00:00`);date.setDate(date.getDate()+days);reminderSelectedDate=calendarDateKey(date);reminderDate.value=reminderSelectedDate;renderReminders()}
function remindersPage(){reminderSelectedDate=calendarDateKey(new Date());reminderShowAll=false;page.innerHTML=header('SUIVI COMMERCIAL','Relances','Les personnes à recontacter pour la journée sélectionnée.')+`<section class="calendar-shell reminder-shell"><div class="calendar-toolbar"><div class="calendar-date-picker"><button class="btn calendar-nav" id="reminderPrevious" aria-label="Jour précédent">‹</button><label for="reminderDate"><span>Date affichée</span><input id="reminderDate" type="date" value="${reminderSelectedDate}"></label><button class="btn calendar-nav" id="reminderNext" aria-label="Jour suivant">›</button><button class="btn" id="reminderToday">Aujourd’hui</button><span class="calendar-live reminder-live"><i></i> Planning des relances</span></div><button class="btn blue" id="reminderShowAll">Voir toutes les relances</button></div><div id="reminderContent" class="calendar-days"></div></section>`;reminderPrevious.onclick=()=>changeReminderDate(-1);reminderNext.onclick=()=>changeReminderDate(1);reminderToday.onclick=()=>{reminderSelectedDate=calendarDateKey(new Date());reminderDate.value=reminderSelectedDate;reminderShowAll=false;renderReminders()};reminderDate.onchange=()=>{if(reminderDate.value){reminderSelectedDate=reminderDate.value;reminderShowAll=false;renderReminders()}};reminderShowAll.onclick=()=>{reminderShowAll=!reminderShowAll;renderReminders()};renderReminders()}
function reminderEvent(c){return `<article class="calendar-event reminder-event" data-id="${c.id}"><span class="avatar">${initials(c)}</span><i></i><div><b>${esc(displayName(c))}</b><span>${esc(c.mail||c.telephone||'Coordonnées à compléter')}${c.lieu?` · ${esc(c.lieu)}`:''}</span></div><span class="calendar-duration">${esc(c.formation||'Formation à définir')}</span></article>`}
function reminderDay(dateKey,items){const date=new Date(`${dateKey}T12:00:00`);return `<section class="calendar-day"><header><div class="calendar-date"><strong>${date.getDate()}</strong><span>${date.toLocaleDateString('fr-FR',{weekday:'long'})}<small>${date.toLocaleDateString('fr-FR',{month:'long',year:'numeric'})}</small></span></div><span>${items.length} relance${items.length>1?'s':''}</span></header><div class="calendar-events">${items.map(reminderEvent).join('')}</div></section>`}
function renderReminders(){const root=document.querySelector('#reminderContent'),toggle=document.querySelector('#reminderShowAll');if(!root)return;toggle.textContent=reminderShowAll?'Voir la journée sélectionnée':'Voir toutes les relances';document.querySelectorAll('#reminderPrevious,#reminderNext,#reminderToday,#reminderDate').forEach(control=>control.disabled=reminderShowAll);const all=contacts.filter(c=>c.statut==='A relancer'&&c.relance_date).sort((a,b)=>a.relance_date.localeCompare(b.relance_date)||displayName(a).localeCompare(displayName(b),'fr'));if(reminderShowAll){const groups=all.reduce((dates,c)=>({...dates,[c.relance_date]:[...(dates[c.relance_date]||[]),c]}),{});root.innerHTML=all.length?Object.entries(groups).map(([date,items])=>reminderDay(date,items)).join(''):'<div class="calendar-empty"><b>Aucune relance planifiée</b><span>Les prochaines relances apparaîtront ici dès leur création.</span></div>'}else{const items=all.filter(c=>c.relance_date===reminderSelectedDate);root.innerHTML=items.length?reminderDay(reminderSelectedDate,items):`<section class="calendar-day"><div class="calendar-empty"><b>Aucune relance ce jour-là</b><span>Choisissez une autre date ou affichez toutes les relances.</span></div></section>`}bindRows()}
function bindRows(){
 document.querySelectorAll('[data-id]').forEach(row=>{
  const isLeadRow=C.section==='pistes'&&Boolean(row.closest('#resultTable'));
  const opensNewTab=C.section==='calendrier'&&Boolean(row.closest('#calendarContent'));
  if(opensNewTab){
   const person=row.querySelector('.person');
   if(person&&person.tagName!=='A'){
    const link=document.createElement('a');
    link.className=person.className;
    link.href=contactSheetUrl(row.dataset.id);
    link.target='_blank';
    link.rel='noopener';
    link.innerHTML=person.innerHTML;
    person.replaceWith(link);
   }
  }
  const isControl=event=>event.target.closest('input,button,select,textarea,label,a');
  row.onclick=event=>{
   const linkedLead=event.target.closest('a.crm-row-link');
   if(linkedLead){
    if(!event.ctrlKey&&!event.metaKey&&!event.shiftKey){event.preventDefault();showContact(row.dataset.id)}
    return;
   }
   if(isControl(event))return;
   if(isLeadRow&&(event.ctrlKey||event.metaKey)){openContactInNewTab(row.dataset.id);return}
   opensNewTab?openContactInNewTab(row.dataset.id):showContact(row.dataset.id);
  };
  row.onauxclick=event=>{
   if(event.button!==1||(!isLeadRow&&!opensNewTab)||isControl(event))return;
   openContactInNewTab(row.dataset.id);
  };
 });
}
function plannedRelances(c){return(c.relances||[]).filter(item=>item.status==='scheduled').sort((a,b)=>String(a.scheduled_date||'').localeCompare(String(b.scheduled_date||'')))}
function relanceDateMeta(value){const date=new Date(`${value}T12:00:00`),today=new Date();today.setHours(12,0,0,0);const days=Math.round((date-today)/86400000),valid=!Number.isNaN(date.getTime());if(!valid)return{day:'—',month:'Date',long:'Date non renseignée',relative:'À préciser',tone:'neutral'};const long=date.toLocaleDateString('fr-FR',{weekday:'long',day:'numeric',month:'long',year:'numeric'}),month=date.toLocaleDateString('fr-FR',{month:'short'}).replace('.','');if(days<0)return{day:date.getDate(),month,long,relative:`En retard de ${Math.abs(days)} j`,tone:'overdue'};if(days===0)return{day:date.getDate(),month,long,relative:"Aujourd’hui",tone:'today'};if(days===1)return{day:date.getDate(),month,long,relative:'Demain',tone:'soon'};return{day:date.getDate(),month,long,relative:`Dans ${days} j`,tone:'future'}}
function relanceHistoryLabel(item){return{answered:'A répondu',no_answer:'Pas de réponse',reprogrammed:'Reprogrammée',cancelled:'Annulée'}[item.status]||'Terminée'}
function relanceHistoryTone(item){return{answered:'answered',no_answer:'no-answer',reprogrammed:'reprogrammed',cancelled:'cancelled'}[item.status]||'neutral'}
function relanceDelivery(item){
 if(item.delivery_pending)return '<div class="relance-delivery"><span class="failed">Envoi à vérifier avant toute nouvelle tentative</span></div>';
 if(!item.delivery)return '';const mail=item.delivery.email,sms=item.delivery.sms;return`<div class="relance-delivery"><span class="${mail?'sent':'failed'}">${mail?'✓':'!'} E-mail ${mail?'envoyé':'non envoyé'}</span><span class="${sms?'sent':'failed'}">${sms?'✓':'!'} SMS ${sms?'envoyé':'non envoyé'}</span></div>`}
function relanceTracking(c){
  const all=(c.relances||[]).filter(item=>item&&item.status!=='cancelled'),planned=plannedRelances(c),history=all.filter(item=>item.status!=='scheduled').sort((a,b)=>String(b.completed_at||b.created_at||'').localeCompare(String(a.completed_at||a.created_at||''))),answered=history.filter(item=>item.status==='answered').length,noAnswer=history.filter(item=>item.status==='no_answer').length;
  const plannedHtml=planned.length?planned.map(item=>{const meta=relanceDateMeta(item.scheduled_date);return`<article class="relance-item relance-${meta.tone}" data-relance-id="${esc(item.id)}"><div class="relance-date-card"><strong>${meta.day}</strong><span>${esc(meta.month)}</span></div><div class="relance-item-main"><div class="relance-item-title"><div><span class="relance-status ${meta.tone}">${esc(meta.relative)}</span><h3>${esc(meta.long)}</h3></div><div class="relance-item-controls"><button class="relance-reschedule" data-relance-reschedule type="button">Reprogrammer</button><button class="relance-delete" data-relance-delete type="button" aria-label="Supprimer la relance du ${esc(meta.long)}">Supprimer</button></div></div><p>Relance téléphonique prévue · créée par ${esc(item.created_by||'Équipe Intégrale')}</p><div class="relance-actions"><button class="btn relance-answered" data-relance-answered type="button">${crmIcon('check')}<span>A répondu</span></button><button class="btn relance-no-answer" data-relance-no-answer type="button">${crmIcon('phone')}<span>Pas de réponse</span></button></div></div></article>`}).join(''):`<div class="relance-empty"><span class="relance-empty-icon">${crmIcon('alarm')}</span><h3>Aucune relance prévue</h3><p>Planifiez la prochaine prise de contact pour qu’elle ne soit jamais oubliée.</p><button class="btn blue" id="emptyPlanRelance" type="button">Planifier une relance</button></div>`;
  const historyHtml=history.length?`<details class="relance-history" ${planned.length?'':'open'}><summary><span>Historique des relances</span><b>${history.length}</b><i>⌄</i></summary><div class="relance-history-list">${history.map(item=>{const meta=relanceDateMeta(item.scheduled_date),tone=relanceHistoryTone(item);return`<article><span class="relance-history-dot ${tone}"></span><div><div class="relance-history-title"><b>${esc(relanceHistoryLabel(item))}</b><time>${fmt(item.completed_at||item.created_at)}</time></div><p>Relance prévue le ${esc(meta.long)}${item.note?` · ${esc(item.note)}`:''}</p>${item.message_template?`<small>Modèle utilisé : « ${esc(item.message_template)} »</small>`:''}${relanceDelivery(item)}</div></article>`}).join('')}</div></details>`:'';
  return`<section class="relance-tracking"><header class="relance-hero"><div class="relance-hero-icon">${crmIcon('alarm')}</div><div><span class="relance-eyebrow">SUIVI COMMERCIAL</span><h2>Suivi des relances</h2><p>Visualisez les tentatives, traitez les réponses et gardez toujours la prochaine action à jour.</p></div><button class="btn blue" id="planRelanceFromTracking" type="button">+ Planifier une relance</button></header><div class="relance-metrics"><article><span>À venir</span><b>${planned.length}</b><small>relance${planned.length>1?'s':''} planifiée${planned.length>1?'s':''}</small></article><article><span>Sans réponse</span><b>${noAnswer}</b><small>tentative${noAnswer>1?'s':''}</small></article><article><span>Ont répondu</span><b>${answered}</b><small>appel${answered>1?'s':''} consigné${answered>1?'s':''}</small></article><article><span>Total</span><b>${all.length}</b><small>relance${all.length>1?'s':''} suivie${all.length>1?'s':''}</small></article></div><section class="relance-planned"><div class="relance-section-head"><div><span>PROCHAINES ACTIONS</span><h2>Les relances prévues</h2></div>${planned.length?`<b>${planned.length}</b>`:''}</div><div class="relance-list">${plannedHtml}</div></section>${historyHtml}</section>`
}
const CRM_FEE_2027_START = '2026-12-07T10:22:52+01:00';
function contactFeeBanner({created_at: value}) {
  if (typeof value !== 'string' || !/^\d{4}-\d{2}-\d{2}(?:$|[T ])/.test(value)) return '';
  const createdAt = value.replace(' ', 'T');
  const timestamp = Date.parse(createdAt);
  if (!Number.isFinite(timestamp)) return '';
  // Une date CRM sans fuseau se compare en heure locale de Paris.
  const applies = /(?:Z|[+-]\d{2}:?\d{2})$/i.test(createdAt)
    ? timestamp >= Date.parse(CRM_FEE_2027_START)
    : createdAt >= CRM_FEE_2027_START.slice(0, 19);
  return applies
    ? `<div class="contact-fee-banner">${crmIcon('wallet')}<strong>Application du tarif 2027</strong></div>`
    : '';
}
function contactHeaderBadges(c){
 return`<div class="contact-header-badges" aria-label="Formation et statuts"><span class="contact-journey-label ${contactFormationTone(c)}">${esc(contactJourney(c))}</span><div class="contact-header-statuses">${badge(c.statut)}${contactWedofStatusMarkup([],c)}${contactCnapsStatusMarkup(c)}</div></div>`;
}
function contactTrackingClickFields(contact) {
  if (C.external_meta) return '';
  const gclid = contactGoogleClickValue(contact, 'gclid');
  const value = escapeHtml(gclid);
  const copy = gclid
    ? `<button type="button" class="contact-copy" data-copy-contact="${value}" data-copy-success="GCLID copié" aria-label="Copier le GCLID">Copier</button>`
    : '';
  const field = `<div class="field full"><label for="contactGclid">GCLID Google Ads</label><div class="tracking-click-value"><output id="contactGclid">${value || 'Aucun GCLID enregistré'}</output>${copy}</div></div>`;
  if (gclid) return field;
  const otherKey = ['wbraid', 'gbraid'].find(key => contactGoogleClickValue(contact, key));
  if (!otherKey) return field;
  const otherValue = escapeHtml(contactGoogleClickValue(contact, otherKey));
  return field + `<div class="field full"><label for="contactAlternateClick">${otherKey.toUpperCase()} Google Ads</label><input id="contactAlternateClick" type="text" value="${otherValue}" readonly></div>`;
}
function contactHeaderEditor(c,last){
 const input=(name,label,type,value,autocomplete)=>`<label><span>${label}</span><input form="contactForm" data-header-contact-field name="${name}" type="${type}" value="${esc(value)}" autocomplete="${autocomplete}"></label>`;
 const coordinate=(name,label,type,value,autocomplete,copyLabel,copySuccess)=>`<label class="contact-header-coordinate contact-header-coordinate-${name}"><span>${label}</span><div class="contact-header-coordinate-control"><input form="contactForm" data-header-contact-field name="${name}" type="${type}" value="${esc(value)}" autocomplete="${autocomplete}"><button type="button" class="contact-copy" data-copy-field="${name}" data-copy-success="${copySuccess}" aria-label="${copyLabel}" title="${copyLabel}">Copier</button></div></label>`;
 return`<div class="contact-header-editor"><div class="contact-title-line"><h1 class="contact-header-title">Fiche de ${esc(displayName(c))}</h1><div class="contact-header-name-fields">${input('prenom','Prénom','text',formatFirstName(c.prenom),'given-name')}${input('nom','Nom','text',c.nom,'family-name')}</div></div><div class="contact-essential"><span><b>Commercial :</b> ${esc(c.commercial||(!C.external_meta&&C.first_name)||'Non assigné')}</span><span><b>Origine :</b> ${esc(c.origine||'Non renseignée')}</span><span><b>Dernier contact :</b> ${last?fmt(last.date):'Aucun contact'}</span>${contactHeaderActivitySummary(c)}</div><div class="contact-header-coordinate-fields"><div class="contact-phone-field">${coordinate('telephone','Téléphone','tel',formatContactPhone(c.telephone),'tel','Copier le numéro de téléphone','Numéro de téléphone copié')}${whatsAppCallCheckbox(c)}</div>${coordinate('mail','E-mail','email',c.mail,'email','Copier l’adresse e-mail','Adresse e-mail copiée')}</div></div>`;
}
async function showContact(id,initialTab='contactInfoTab'){
  stopActiveVoiceDictation();
  activeWedofContactId=String(id);
  const returnSection=contactReturnSection();
  if(!crmWorkspaceLoaded){
    page.innerHTML='<div class="empty">Chargement de la fiche…</div>';
    try{await ensureCrmWorkspace()}
    catch(error){page.innerHTML=`${contactBackLink(returnSection)}<div class="empty">Impossible de charger la fiche.<br>${esc(error.message)}</div>`;return}
    if(activeWedofContactId!==String(id))return;
  }
  let c=contacts.find(x=>x.id===id);
  if(!c){window.CRMDocumentTitle.applySection(C.section,C.page_label);page.innerHTML='<div class="empty">Cette fiche n’existe plus ou n’est plus accessible.</div>';return}
  window.CRMDocumentTitle.applyContact(c,C.section,C.page_label);
  if(c._summary||C.external_meta){
    page.innerHTML='<div class="empty">Chargement de la fiche…</div>';
    try{
      const detail=await api(`/api/crm/contacts/${encodeURIComponent(id)}`,{timeout:10000});
      if(activeWedofContactId!==String(id))return;
      Object.assign(c,detail);
      delete c._summary;
      window.CRMDocumentTitle.applyContact(c,C.section,C.page_label);
    }catch(error){
      page.innerHTML=`${contactBackLink(returnSection)}<div class="empty">Impossible de charger la fiche.<br>${esc(error.message)}</div>`;
      return;
    }
  }
  updateLeadCount();
  if(C.external_meta)replaceContactAppointments(c.id,c.appointments||[]);
  saveRecent(c);
  if(C.external_meta&&new URLSearchParams(location.search).get('fiche')===String(id))history.replaceState({},'',contactSheetUrl(id,returnSection));
  else history.pushState({},'',contactSheetUrl(id,returnSection));
  const last=contactLastContact(c),manualNextAction=manualNextActionValue(c),baseNextAction=window.CRMWorkspace?CRMWorkspace.nextAction(c):manualNextAction||(c.relance_date?`Relance prévue le ${new Date(c.relance_date+'T12:00:00').toLocaleDateString('fr-FR',{day:'2-digit',month:'2-digit',year:'numeric'})}`:'Demander les informations manquantes');
  let nextAction=relanceActionWithMotif(c,baseNextAction);
  if(manualNextAction)nextAction=manualNextAction;
  page.innerHTML=`${contactBackLink(returnSection)}<div class="contact-head">
    ${contactFeeBanner(c)}<span class="avatar">${initials(c)}</span><div class="contact-identity">${contactHeaderEditor(c,last)}</div><div class="contact-quick-actions"><button class="btn quick-action" id="callBtn">${crmIcon('phone')}<span>Consigner</span></button><button class="btn quick-action" id="mailBtn">${crmIcon('mail')}<span>E-mail</span></button><button class="btn quick-action" id="smsBtn">${crmIcon('message')}<span>SMS</span></button><button class="btn quick-action quick-reminder-action" id="quickReminderBtn" aria-label="Envoyer le SMS Rappel dans 5min" title="Envoyer le modèle SMS « Rappel dans 5min »">${crmIcon('alarm')}<span>Rappel 5min</span></button><button class="btn quick-action" id="calendarBtn">${crmIcon('calendar')}<span>Planifier un RDV</span></button><button class="btn quick-action" id="reminderBtn" title="Programmer un rappel">${crmIcon('alarm')}<span>Créer une relance</span></button><button class="btn blue quick-action convert-action" id="convertBtn">${crmIcon('check')}<span>Convertir</span></button><div class="contact-header-actions-stack">${contactHeaderBadges(c)}<div class="contact-actions"><button class="btn" id="actionsBtn" aria-expanded="false">Actions ▾</button><div class="actions-menu" id="actionsMenu"><button>Fusionner la fiche</button><button>Disqualifier</button><button>Exporter</button><button class="delete-action" id="deleteBtn">⌫ Supprimer la fiche</button></div></div></div></div><div class="contact-next-row"><div class="next-action"><small>PROCHAINE ACTION</small><b>${esc(nextAction)}</b></div><div class="next-telephone-appointment${nextTelephoneAppointment(c)?'':' empty'}"><small>PROCHAIN RDV TÉLÉPHONIQUE</small><b id="nextTelephoneAppointmentValue">${esc(telephoneAppointmentLabel(c))}</b></div></div></div>${contactTimelines(c)}
	  <div class="contact-subnav"><nav class="wedof-tabs" role="tablist" aria-label="Sections de la fiche"><button class="wedof-tab wedof-tab-active" id="contactInfoTab" role="tab" aria-selected="true" aria-controls="contactInfoPanel">Informations</button><button class="wedof-tab" id="contactActivityTab" role="tab" aria-selected="false" aria-controls="contactActivityPanel">Journal d’activités</button><button class="wedof-tab" id="contactWedofTab" role="tab" aria-selected="false" aria-controls="contactWedofPanel">Intégrale EDOF<span class="wedof-tab-count" hidden></span></button>${isDespVae(c)?'<button class="wedof-tab" id="contactVaeTab" role="tab" aria-selected="false" aria-controls="contactVaePanel">Suivi du dossier VAE</button>':''}<button class="wedof-tab" id="contactRelanceTab" role="tab" aria-selected="false" aria-controls="contactRelancePanel">Suivi des relances<span class="relance-tab-count">${plannedRelances(c).length}</span></button>${C.external_meta?'':`<button class="wedof-tab" id="contactDossierTab" role="tab" aria-selected="false" aria-controls="contactDossierPanel">Fil dossiers<span id="dossierTabCount" class="relance-tab-count" data-contact="${esc(c.id)}">${dossierFeed.contactCount(c.id)}</span></button>`}</nav><div class="funding-badges" id="fundingBadges" aria-live="polite" hidden></div></div><div class="wedof-panel" id="contactInfoPanel" role="tabpanel" aria-labelledby="contactInfoTab">
  <section class="card candidate-ai-card" id="candidateAiCard" aria-live="polite"><div class="ai-generating"><span class="sync-spinner"></span><b>Chargement de l’analyse…</b><small>Lecture de la dernière analyse enregistrée.</small></div></section>
	  <form class="detail-grid" id="contactForm"><div class="contact-main-column"><section class="card form-card"><div class="card-head form-main-head"><h2>Informations de la fiche</h2><span class="save-state" id="saveState">✓ Enregistré</span></div><div class="fields">
  <div class="form-section section-book"><h3>${crmIcon('book')}<span>Formation</span></h3><div class="section-fields"><div class="field"><label>Formation souhaitée</label><select name="formation"><option value="">— À définir —</option>${contactFormationOptions.map(x=>`<option ${c.formation===x?'selected':''}>${x}</option>`).join('')}</select></div><div class="field"><label>Lieu</label><select name="lieu"></select></div><div class="field full"><label>Dates souhaitées</label><select name="dates_formation"></select><small class="field-help" id="sessionHelp" data-session-help aria-live="polite"></small></div><div class="field conditional" data-show="desp"><label>Parcours DESP</label><select name="desp_type"><option value="">${esc(metaFieldPlaceholder(c,'desp_type'))}</option><option ${c.desp_type==='INITIAL'?'selected':''}>INITIAL</option><option ${c.desp_type==='VAE'?'selected':''}>VAE</option></select></div></div></div>
	  <details class="form-section section-shield regulatory-section" data-show="reglementaire"><summary><h3>${crmIcon('shield')}<span>Réglementaire</span></h3><small class="section-ai-summary">${regulatorySummary(c)}</small></summary><div class="regulatory-workspace">
	    <section class="regulatory-card regulatory-card-eligibility"><div class="regulatory-card-head"><span class="regulatory-step" aria-hidden="true">01</span><div><h4>Situation réglementaire</h4><p>Carte professionnelle et éléments à vérifier avant la demande.</p></div></div><div class="section-fields regulatory-card-fields"><div class="field full">${selectHtml('carte_pro','La personne a-t-elle la carte professionnelle ?',c)}</div><div class="field full conditional cnaps-nub-field" data-show="with-card"><label for="cnapsNub">NUB</label><div class="cnaps-nub-control"><input id="cnapsNub" name="cnaps_nub" type="text" inputmode="numeric" pattern="[0-9]{7}" maxlength="7" value="${esc(c.cnaps_nub||'')}" placeholder="7 chiffres" autocomplete="off"><button type="button" class="btn blue" id="verifyCnapsCard">Vérifier la validité</button></div><div class="cnaps-card-validity-result" id="cnapsCardValidityResult" aria-live="polite" hidden></div><small class="field-help">La vérification interroge l’annuaire officiel CNAPS avec le nom de la personne et son NUB à 7 chiffres.</small></div>${cnapsFormAction(c)}<div class="field full conditional" data-show="without-card">${selectHtml('titre_sejour','Titulaire d’un titre de séjour ?',c)}</div><div class="field full conditional" data-show="residence-permit-holder"><label>Situation du titre de séjour au regard des conditions CNAPS</label><select name="titre_sejour_cnaps"><option value=""></option>${[['NON_CONCERNE','Non concerné'],['CONFORME','Conforme'],['A_VERIFIER','À vérifier'],['NON_CONFORME','Condition non remplie']].map(([v,l])=>`<option value="${v}" ${c.titre_sejour_cnaps===v?'selected':''}>${l}</option>`).join('')}</select><small class="field-help">À renseigner uniquement pour apprécier l’avancement administratif du dossier. La décision appartient au CNAPS.</small></div><div class="field conditional" data-show="without-card">${selectHtml('garde_vue','Garde à vue ou prise d’empreintes ?',c)}</div><div class="field conditional" data-show="without-card">${selectHtml('antecedents','Antécédents judiciaires ?',c)}</div></div></section>
	    <section class="regulatory-card regulatory-card-account conditional" data-show="without-card"><div class="regulatory-card-head"><span class="regulatory-step" aria-hidden="true">02</span><div><h4>Compte et accès CNAPS</h4><p>Créer les accès puis préparer l’intégration administrative.</p></div></div><div class="section-fields regulatory-card-fields"><div class="field full">${selectHtml('compte_cnaps','Compte CNAPS créé ?',c)}</div><div class="field conditional" data-show="cnaps-account"><label>Nom d’utilisateur</label><input name="cnaps_username" type="text" value="${esc(c.cnaps_username)}" autocomplete="off"></div><div class="field conditional" data-show="cnaps-account"><label>Mot de passe</label><input id="cnapsPassword" name="cnaps_password" type="password" value="${esc(c.cnaps_password)}" autocomplete="off"><button type="button" class="btn" id="cnapsPasswordToggle" aria-controls="cnapsPassword" aria-pressed="false">Afficher</button></div><div class="field full conditional" data-show="cnaps-account">${selectHtml('integration_dracar','Intégration DRACAR ?',c)}</div></div></section>
	    <section class="cnaps-panel conditional" data-show="without-card" id="cnapsPanel" aria-live="polite"><div class="cnaps-head"><div class="cnaps-head-title"><span class="cnaps-head-icon" aria-hidden="true">${crmIcon('activity')}</span><div><span class="cnaps-eyebrow">GESTION STAGIAIRES</span><h4>Suivi du dossier CNAPS</h4><small>Données synchronisées en lecture seule</small></div></div></div><div class="cnaps-loading-state"><span class="cnaps-loading-dot" aria-hidden="true"></span><div><b>Synchronisation en cours</b><small>Récupération du statut et des titres CNAPS…</small></div></div></section>
	  </div></details>
  <details class="form-section section-wallet funding-section"><summary><h3>${crmIcon('wallet')}<span>Financement</span></h3><small class="section-ai-summary">${fundingSummary(c)}</small></summary><div class="funding-workspace">
    <section class="funding-card funding-card-cpf"><div class="funding-card-head"><span class="funding-step" aria-hidden="true">01</span><div><h4>CPF et identité numérique</h4><p>Vérifier les droits disponibles et sécuriser l’accès au parcours CPF.</p></div></div><div class="section-fields funding-card-fields"><div class="field full">${selectHtml('cpf','Compte CPF consulté',c)}</div><div class="cpf-declared-values conditional" data-show="cpf-yes"><div class="field"><label>Montant CPF exact disponible (€)</label><input name="cpf_montant" type="number" min="0" step="0.01" value="${esc(c.cpf_montant)}"></div><div class="field"><label>Palier CPF déclaré</label>${cpfTierSelect(c.cpf_palier)}<small class="field-help">Palier CPF déclaré sur META ou par un conseiller ; conservé comme fourchette tant que le montant exact n’est pas confirmé.</small></div></div><div class="funding-identity-fields conditional" data-show="cpf-route">${selectField('identite_creation','Création identité numérique La Poste',c)}<div class="conditional" data-show="identity-created">${selectField('identite_ok','Identité numérique La Poste fonctionnelle',c)}</div></div></div></section>
    <section class="funding-card funding-card-ft"><div class="funding-card-head"><span class="funding-step" aria-hidden="true">02</span><div><h4>France Travail</h4><p>Préparer la demande puis suivre son avancement et le montant accordé.</p></div></div><div class="section-fields funding-card-fields">${selectField('inscrit_ft','Inscrit à France Travail',c)}<div class="field full">${selectHtml('financement_ft','Souhaite un financement France Travail',c)}</div><div class="field full conditional" data-show="ft-relevant"><label>Suivi France Travail dans le CRM</label><select name="statut_demande_financement_ft"><option value="">Non renseigné</option>${[['aucune_demande','Aucune demande'],['a_preparer','À préparer'],['transmise','Transmise'],['en_cours_instruction','Déclarée en cours'],['acceptee','Acceptée'],['refusee','Refusée'],['annulee','Annulée']].map(([v,l])=>`<option value="${v}" ${c.statut_demande_financement_ft===v?'selected':''}>${l}</option>`).join('')}</select><small class="field-help">Seule une demande confirmée par Intégrale EDOF est comptée en cours d’instruction.</small></div><div class="field conditional" data-show="ft-accepted"><label>Montant accordé par France Travail (€)</label><input name="montant_accorde_ft" type="number" min="0" step="0.01" value="${esc(c.montant_accorde_ft)}"><small class="field-help">À renseigner uniquement après confirmation de l’accord.</small></div></div></section>
    <section class="funding-card funding-card-personal conditional" data-show="personal-financing"><div class="funding-card-head"><span class="funding-step" aria-hidden="true">03</span><div><h4>Paiement personnel</h4><p id="personalPaymentDescription">Confirmer la capacité à couvrir tout ou partie du reste à charge.</p></div></div><div class="section-fields funding-card-fields"><div class="field full">${selectHtml('financement_perso_possible','Peut financer personnellement tout ou partie du reste à charge',c)}</div><div class="field full conditional" data-show="personal-remainder"><label id="personalRemainderLabel">Le candidat financera-t-il personnellement le reste à charge exact ?</label><div class="binary-choice" role="radiogroup" aria-labelledby="personalRemainderLabel"><label><input type="radio" name="reste_a_charge_perso" value="OUI" ${c.reste_a_charge_perso==='OUI'?'checked':''}>OUI</label><label><input type="radio" name="reste_a_charge_perso" value="NON" ${c.reste_a_charge_perso==='NON'?'checked':''}>NON</label></div><small class="field-help">Cette confirmation porte sur le montant exact calculé par le CRM.</small></div></div></section>
  </div></details>${metaAnswersSection(c)}
	  </div></section><details class="card form-section section-activity tracking-details"><summary><h3 class="tracking-card-head">${crmIcon('activity')}<span>Suivi</span></h3><small class="section-ai-summary">Origine, attribution et valeur commerciale</small></summary><section class="tracking-card" id="trackingCard"><div class="tracking-card-toolbar"><span>Informations de suivi</span><button type="button" class="tracking-expand" id="trackingExpand" aria-label="Agrandir le suivi" aria-expanded="false" title="Agrandir le suivi">⛶</button></div><div class="section-fields"><div class="field"><label>Origine</label><select name="origine"><option></option>${['Google Ads','Google','Site internet','Simulateur VAE','Réseaux sociaux','CPF','Mon Compte Formation','FT','POEI','Secrétariat','Formulaire abandonné','Ajout manuel','Autre','Calendly'].filter(x=>x!=='Google Ads'||crmOriginHasGclid(c)).map(x=>`<option ${c.origine===x?'selected':''}>${x}</option>`).join('')}</select></div>${contactTrackingClickFields(c)}</div></section></details></div><aside class="contact-side-column"><section class="card calendly-card" id="calendlyCard"><div class="card-head calendly-card-head"><div class="calendly-title"><span class="calendly-title-icon" aria-hidden="true"><svg viewBox="0 0 24 24"><path d="M7 3v3m10-3v3M4.5 9.5h15M6 5h12a2 2 0 0 1 2 2v11a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2Z"/></svg></span><div><h2>Rendez-vous Calendly</h2><small>Prochains rendez-vous et historique complet</small></div></div><button class="btn calendly-refresh" id="syncCalendlyBtn" hidden aria-hidden="true">Actualiser</button><span class="sync-status" id="calendlySyncStatus">Synchronisation automatique…</span></div><div class="appointment-list" id="appointmentList"><div class="activity-empty">Recherche des rendez-vous de cette personne…</div></div><div id="calendlyIntegration"></div></section>${vaeEligibilityCard(c)}<section class="card integration-score-card" id="integrationScoreCard"></section></aside></form></div><section class="wedof-panel" id="contactWedofPanel" role="tabpanel" aria-labelledby="contactWedofTab" hidden><div class="wedof-skeleton" aria-label="Chargement Intégrale EDOF"><i></i><i></i><i></i></div></section>${isDespVae(c)?`<section class="wedof-panel" id="contactVaePanel" role="tabpanel" aria-labelledby="contactVaeTab" hidden><section class="card vae-card vae-loading" id="vaeTrackingPanel" aria-live="polite"><div class="vae-head"><div><h2>Suivi du dossier VAE</h2><small>Données Gestion Stagiaires en lecture seule</small></div></div><div class="vae-state">Récupération du suivi VAE…</div></section></section>`:''}${C.external_meta?'':'<section class="wedof-panel dossier-panel" id="contactDossierPanel" role="tabpanel" aria-labelledby="contactDossierTab" hidden></section>'}<section class="wedof-panel contact-activity-panel" id="contactActivityPanel" role="tabpanel" aria-labelledby="contactActivityTab" hidden><section class="card activity-card"><div class="card-head"><h2>Journal d’activités</h2></div><div class="feed" id="activityFeed">${feed(c)}</div><section class="publications-card activity-publications-panel" id="activityPublicationsPanel" hidden><div class="card-head"><div><h2>Publications</h2><small>Fil d’actualité interne de la piste</small></div></div><div class="feed activity-publication-feed" id="publicationFeed">${feed(c,true,'publication')}</div><div class="publication-compose"><textarea id="publicationText" placeholder="Écrire une publication… (Entrée pour publier, Maj + Entrée pour une nouvelle ligne)"></textarea><div class="publication-compose-actions"><button class="btn" id="rephrasePublication" type="button">✦ Reformuler avec l’IA</button><button class="btn blue" id="publishBtn" type="button">Publier</button></div></div></section></section></section><section class="wedof-panel" id="contactRelancePanel" role="tabpanel" aria-labelledby="contactRelanceTab" hidden>${relanceTracking(c)}</section>`;
  const ftFundingField=page.querySelector('[name="financement_ft"]')?.closest('.field');
  if(ftFundingField)ftFundingField.insertAdjacentHTML('afterend',`<div class="field full conditional ft-request-launch" data-show="ft-yes"><button type="button" class="ft-request-launch-button" id="ftRequestGeneratorButton"><span class="ft-request-launch-icon" aria-hidden="true">✦</span><span><b>Générateur de demande FT</b><small>Préparer avec l’IA un texte personnalisé prêt à transmettre à France Travail.</small></span><i aria-hidden="true">→</i></button></div><div class="field full conditional ft-funding-file-action" data-show="ft-file-send"><button type="button" class="btn blue" id="sendFtFundingFile">Envoyer dossier financement FT</button><small>Le modèle correspondant à la formation, avec sa pièce jointe éventuelle, sera envoyé par e-mail.</small></div>`);
  const nextActionElement=page.querySelector('.next-action');
  if(nextActionElement){
   nextActionElement.classList.toggle('manual',Boolean(manualNextAction));
   if(manualNextAction)nextActionElement.querySelector('small')?.insertAdjacentHTML('beforeend','<em>MANUELLE</em>');
   nextActionElement.insertAdjacentHTML('beforeend',`<button type="button" class="next-action-edit" id="manualNextActionBtn">${manualNextAction?'Modifier':'Ajouter manuellement'}</button>`);
  }
  page.querySelector('.contact-identity .contact-title-line')?.insertAdjacentHTML('afterend',`<div class="contact-header-score" id="contactHeaderScore" aria-label="Score d’intégration" aria-live="polite">${integrationScoreHeaderMarkup(c)}</div>`);
  const originSelect=page.querySelector('[name="origine"]');
  if(originSelect&&c.origine==='META'&&![...originSelect.options].some(option=>option.value==='META')){
    originSelect.add(new Option('META','META'));
    originSelect.value='META';
  }
  if(window.CRMWorkspace)CRMWorkspace.enhanceContact(c,workspaceContext());
  if(C.external_meta)window.CRMExternalMeta.prepareForm(c);
  bindContact(c,initialTab);
  if(C.external_meta)window.CRMExternalMeta.restrictControls();
}
function cnapsFormDate(value){if(!value)return'';const date=new Date(value);return Number.isNaN(date.getTime())?'':new Intl.DateTimeFormat('fr-FR',{day:'2-digit',month:'2-digit',year:'numeric'}).format(date)}
function cnapsFormAction(c){const sentOn=cnapsFormDate(c.cnaps_form_sent_at);return `<div class="field full conditional cnaps-form-action" data-show="without-card"><span class="cnaps-form-icon" aria-hidden="true">${crmIcon('mail')}</span><div class="cnaps-form-copy"><b>Collecter les informations CNAPS</b><small>Envoyer à la personne le formulaire nécessaire à la création de son dossier.</small><span id="cnapsFormStatus" role="status" aria-live="polite">${sentOn?`Formulaire envoyé le ${sentOn}`:''}</span></div><button type="button" class="btn cnaps-form-send${sentOn?' is-sent':''}" id="sendCnapsForm">Envoyer formulaire</button></div>`}
function cnapsBirthYear(c){
 const metaAnswer=(Array.isArray(c.meta_answers)?c.meta_answers:[]).find(row=>String(row?.question||'').normalize('NFD').replace(/[\u0300-\u036f]/g,'').toLowerCase().includes('naissance'))?.answer;
 const currentYear=new Date().getFullYear();
 for(const value of [c.cnaps_birth_year,c.date_naissance,c.date_de_naissance,c.birth_date,c.dateOfBirth,metaAnswer]){
  const match=String(value||'').match(/(?:19|20)\d{2}/),year=Number(match?.[0]);
  if(year>=1900&&year<=currentYear)return String(year);
 }
 return'';
}
function cnapsGeneratedPassword(c){
 const compactName=String(c.nom||'').normalize('NFD').replace(/[\u0300-\u036f]/g,'').replace(/[^a-zA-Z0-9]/g,'');
 const year=cnapsBirthYear(c);
 if(!compactName||!year)return'';
 return`${compactName.charAt(0).toUpperCase()}${compactName.slice(1).toLowerCase()}${year}@`;
}
function metaFieldPlaceholder(contact,field,formation=contact.formation){
 const source=contact.meta_source;
 if(!source?.field_answers||source.formation!==formation||!Object.hasOwn(source.field_answers,field))return '';
 if(field==='lieu'){
  const location=String(contact.lieu||'').trim();
  if(location&&location!=='À déterminer')return '';
 }
 const answer=source.field_answers[field];
 if(answer)return `Meta · ${answer.charAt(0).toLocaleUpperCase('fr')}${answer.slice(1)}`;
 return field==='lieu'?'Aucun lieu communiqué dans Meta':'Aucune réponse transmise par Meta';
}
function selectHtml(n,l,c){
 const value=n==='financement_perso_possible'&&!c[n]?c.refus_ft_perso:c[n];
 const answer=metaFieldPlaceholder(c,n);
 const note=answer?`<span class="meta-funding-answer">${esc(answer)}</span>`:'';
 return `<label>${l}</label><div class="binary-choice" role="radiogroup" aria-label="${esc(l)}"><label><input type="radio" name="${n}" value="OUI" ${value==='OUI'?'checked':''}>OUI</label><label><input type="radio" name="${n}" value="NON" ${value==='NON'?'checked':''}>NON</label>${note}</div>`;
}
function selectField(n,l,c){return `<div class="field">${selectHtml(n,l,c)}</div>`}
function cpfTierSelect(value){
 const selected=String(value||'').trim(),tiers=[['0-1000 euros','0 à 1 000 €'],['1000-2000 euros','1 000 à 2 000 €'],['2000-3000 euros','2 000 à 3 000 €'],['3000-4000 euros','3 000 à 4 000 €'],['Plus de 4000 euros','Plus de 4 000 €']],known=tiers.some(([tier])=>tier===selected);
 return`<select name="cpf_palier"><option value="">— À déterminer —</option>${selected&&!known?`<option value="${esc(selected)}" selected>${esc(selected)} — valeur enregistrée</option>`:''}${tiers.map(([tier,label])=>`<option value="${tier}" ${selected===tier?'selected':''}>${label}</option>`).join('')}</select>`;
}
function metaAnswersSection(c){const rows=Array.isArray(c.meta_answers)?c.meta_answers.filter(row=>row&&row.question&&row.answer):[];if(!rows.length)return'';const source=c.meta_source||{},context=[source.form_name&&`Formulaire : ${source.form_name}`,source.campaign_name&&`Campagne : ${source.campaign_name}`,source.ad_name&&`Publicité : ${source.ad_name}`].filter(Boolean).join(' · ');return`<details class="form-section section-meta"><summary><h3>${crmIcon('message')}<span>Réponses du formulaire META</span></h3><small class="section-ai-summary">${rows.length} réponse${rows.length>1?'s':''} reçue${rows.length>1?'s':''}</small></summary>${context?`<p class="meta-answer-context">${esc(context)}</p>`:''}<dl class="meta-answer-list">${rows.map(row=>`<div><dt>${esc(row.question)}</dt><dd>${esc(row.answer)}</dd></div>`).join('')}</dl></details>`}
const sectionValues=(c,keys)=>keys.filter(k=>String(c[k]||'').trim()).map(k=>c[k]);
function regulatorySummary(c){const values=sectionValues(c,['carte_pro','titre_sejour_cnaps','garde_vue','antecedents','compte_cnaps']);return values.length?`${values.length} information${values.length>1?'s':''} réglementaire${values.length>1?'s':''} renseignée${values.length>1?'s':''}`:'Aucune information disponible'}
function fundingSummary(c){const ftSelected=String(c.financement_ft||'').trim().toUpperCase()==='OUI',keys=['cpf','cpf_montant','cpf_palier','financement_ft','identite_creation','identite_ok','inscrit_ft','financement_perso_possible','refus_ft_perso','reste_a_charge_perso',...(ftSelected?['statut_demande_financement_ft','montant_accorde_ft']:[])],values=sectionValues(c,keys);return values.length?`${values.length} information${values.length>1?'s':''} renseignée${values.length>1?'s':''}`:'Aucune information disponible'}
function publicationCard(p,c,global=false){
  const liked=(p.likes||[]).includes(C.user_email),mine=p.author_email===C.user_email||(!p.author_email&&p.author===C.user_name);
  const initialsFor=name=>String(name||'?').trim().split(/\s+/).slice(0,2).map(part=>part[0]).join('').toUpperCase();
  return `<article class="publication" data-publication="${p.id}" data-contact="${c.id}"><header><span class="publication-avatar" aria-hidden="true">${esc(initialsFor(p.author))}</span><div class="publication-content"><div class="publication-author"><b>${esc(p.author)}</b>${mine?'<span class="publication-author-actions"><button class="publication-edit-action" type="button" title="Modifier la publication" aria-label="Modifier la publication">✎<span>Modifier</span></button><button class="publication-delete" type="button" title="Supprimer la publication" aria-label="Supprimer la publication">⌫<span>Supprimer</span></button></span>':''}</div><div class="publication-meta"><time>${fmt(p.date)}</time>${global?`<span>·</span><a href="/crm/contacts?fiche=${c.id}">${esc(displayName(c))}</a>`:''}</div></div></header><p class="publication-text">${richText(p.texte)}</p>${mine?`<div class="publication-editor" hidden><label>Modifier la publication<textarea data-edit-publication>${esc(p.texte)}</textarea></label><div><button class="btn" type="button" data-cancel-publication-edit>Annuler</button><button class="btn blue" type="button" data-save-publication-edit>Enregistrer</button></div></div>`:''}<div class="publication-actions"><button type="button" data-like class="${liked?'liked':''}" aria-pressed="${liked}"><span aria-hidden="true">♡</span>${p.likes?.length||0} J’aime</button><button type="button" data-reply><span aria-hidden="true">↩</span>Répondre</button></div><div class="publication-comments">${(p.comments||[]).map(comment=>{const own=comment.author_email===C.user_email||(!comment.author_email&&comment.author===C.user_name);return `<div class="publication-comment" data-comment="${comment.id}"><span class="publication-comment-avatar" aria-hidden="true">${esc(initialsFor(comment.author))}</span><div><div class="publication-comment-meta"><b>${esc(comment.author)}</b><time>${fmt(comment.date)}</time>${own?'<button type="button" data-delete-comment aria-label="Supprimer la réponse" title="Supprimer la réponse">⌫</button>':''}</div><p>${richText(comment.texte)}</p></div></div>`}).join('')}<div class="publication-reply" hidden><div class="publication-reply-field"><input placeholder="Écrire une réponse… Utilisez @ pour mentionner" aria-label="Votre réponse"></div><button class="btn blue" type="button" data-send-reply>Envoyer</button></div></div></article>`
}
function publications(c,expanded=false){const items=c.publications||[],visible=expanded?items:items.slice(0,5);return visible.map(p=>publicationCard(p,c)).join('')+(items.length>5?`<button class="btn publication-more" id="publicationMore">${expanded?'Masquer':`Voir plus (${items.length-5})`}</button>`:'')||'<div class="empty">Aucune publication</div>'}
function newsPage(){const items=contacts.flatMap(c=>(c.publications||[]).map(p=>({p,c}))).sort((a,b)=>new Date(b.p.date)-new Date(a.p.date));page.innerHTML=header('ÉQUIPE','Fil actu','Toutes les publications de vos contacts, réunies au même endroit.')+`<section class="card news-feed"><div class="publication-feed" id="newsFeed">${items.map(({p,c})=>publicationCard(p,c,true)).join('')||'<div class="empty">Aucune publication pour le moment.</div>'}</div></section>`;bindPublicationFeed(null,newsFeed)}
function bindPublicationFeed(c,root=document,onActivityChanged=null){
 root.querySelectorAll('.publication-reply input').forEach(bindMentions);
 root.querySelectorAll('.publication-edit-action').forEach(button=>button.onclick=()=>{const article=button.closest('.publication'),editor=article.querySelector('.publication-editor'),text=article.querySelector('.publication-text');editor.hidden=false;text.hidden=true;editor.querySelector('textarea').focus()});
 root.querySelectorAll('[data-cancel-publication-edit]').forEach(button=>button.onclick=()=>{const article=button.closest('.publication'),contact=contacts.find(x=>x.id===article.dataset.contact),publication=(contact?.publications||[]).find(x=>x.id===article.dataset.publication);article.querySelector('[data-edit-publication]').value=publication?.texte||'';article.querySelector('.publication-editor').hidden=true;article.querySelector('.publication-text').hidden=false});
 root.querySelectorAll('[data-save-publication-edit]').forEach(button=>button.onclick=async()=>{const article=button.closest('.publication'),texte=article.querySelector('[data-edit-publication]').value.trim();if(!texte)return toast('Le texte de la publication est requis',true);await updatePublication(button,article.dataset.publication,{method:'PATCH',body:JSON.stringify({texte})})});
 root.querySelectorAll('[data-like]').forEach(button=>button.onclick=async()=>updatePublication(button,`${button.closest('.publication').dataset.publication}/like`,{method:'POST'}));
 root.querySelectorAll('[data-reply]').forEach(button=>button.onclick=()=>{const reply=button.closest('.publication').querySelector('.publication-reply');reply.hidden=!reply.hidden;if(!reply.hidden)reply.querySelector('input').focus()});
 root.querySelectorAll('[data-send-reply]').forEach(button=>{const send=async()=>{const article=button.closest('.publication'),input=article.querySelector('.publication-reply input'),texte=input.value.trim();if(!texte)return;await updatePublication(button,`${article.dataset.publication}/comments`,{method:'POST',body:JSON.stringify({texte})})};button.onclick=send;button.previousElementSibling.onkeydown=e=>{if(e.key==='Enter'&&!e.shiftKey){e.preventDefault();send()}}});
 root.querySelectorAll('.publication-delete').forEach(button=>button.onclick=async()=>{if(!confirm('Supprimer cette publication ?'))return;await updatePublication(button,button.closest('.publication').dataset.publication,{method:'DELETE'})});
 root.querySelectorAll('[data-delete-comment]').forEach(button=>button.onclick=async()=>{const article=button.closest('.publication');await updatePublication(button,`${article.dataset.publication}/comments/${button.closest('[data-comment]').dataset.comment}`,{method:'DELETE'})});
 async function updatePublication(button,path,opt){const article=button.closest('.publication'),contact=contacts.find(x=>x.id===article.dataset.contact);button.disabled=true;try{const result=await api(`/api/crm/contacts/${article.dataset.contact}/publications/${path}`,opt);if(result?.contact)Object.assign(contact,result.contact);else if(opt.method==='DELETE'){const fresh=await api(`/api/crm/contacts/${article.dataset.contact}`);Object.assign(contact,fresh)}if(typeof onActivityChanged==='function')onActivityChanged(contact);if(C.section==='fil-actu')newsPage();else{publicationFeed.innerHTML=publications(contact);bindPublicationFeed(contact,publicationFeed,onActivityChanged)}if(opt.method==='PATCH')toast('Publication modifiée')}catch(e){toast(e.message,true);button.disabled=false}}
 if(c){const more=root.querySelector('#publicationMore');if(more)more.onclick=()=>{const expanded=more.textContent.includes('Masquer');root.innerHTML=publications(c,!expanded);bindPublicationFeed(c,root,onActivityChanged)}}
}
function calendlyActivityDetail(appointment){
  const date=new Date(appointment?.start_time||'');
  if(Number.isNaN(date.getTime()))return'';
  const dateLabel=new Intl.DateTimeFormat('fr-FR',{timeZone:'Europe/Paris',day:'2-digit',month:'2-digit',year:'numeric'}).format(date);
  const timeLabel=new Intl.DateTimeFormat('fr-FR',{timeZone:'Europe/Paris',hour:'2-digit',minute:'2-digit',hour12:false}).format(date);
  return`${appointment.name||'Rendez-vous'} — ${dateLabel} à ${timeLabel}`;
}
function activityAppointment(c,activity){
  const kind=String(activity?.kind||'').trim().toLowerCase();
  if(!['calendly','rdv','appointment'].includes(kind))return null;
  const appointments=window.CRMAppointmentState.rowsForContact(c?.id,crmAppointments);
  const appointmentId=String(activity?.appointment_id||'');
  if(appointmentId){const exact=appointments.find(item=>String(item.id||'')===appointmentId);if(exact)return exact}
  const detail=String(activity?.detail||'').trim();
  return appointments.find(item=>calendlyActivityDetail(item)===detail)||null;
}
function appointmentActivityResult(c,activity,now=Date.now()){
  const appointment=activityAppointment(c,activity);
  if(!appointment)return /annul[eé]/i.test(String(activity?.title||''))?{tone:'canceled',label:'Annulé'}:null;
  const status=String(appointment.status||'active').toLowerCase(),response=String(appointment.response_status||'').toLowerCase();
  if(['canceled','cancelled'].includes(status))return{tone:'canceled',label:'Annulé'};
  if(response==='answered')return{tone:'answered',label:'A répondu'};
  if(response==='no_answer')return{tone:'no-answer',label:'Sans réponse'};
  const startsAt=Date.parse(appointment.start_time||'');
  return Number.isFinite(startsAt)&&startsAt>now?{tone:'upcoming',label:'À venir'}:{tone:'pending',label:'Résultat à renseigner'};
}
function activityTimeline(c){
  const items=(c.activities||[]).filter(item=>item&&typeof item==='object').map((item,index)=>({...item,_timelineIndex:index}));
  let timelineIndex=items.length;
  (c.publications||[]).forEach(publication=>{
    if(!publication||typeof publication!=='object')return;
    items.push({id:`publication-${publication.id||timelineIndex}`,date:publication.date,kind:'publication',title:'Publication ajoutée',detail:publication.texte,author:publication.author,_timelineIndex:timelineIndex++});
    (publication.comments||[]).forEach(comment=>{if(comment&&typeof comment==='object')items.push({id:`publication-comment-${comment.id||timelineIndex}`,date:comment.date,kind:'publication_comment',title:'Commentaire sur une publication',detail:comment.texte,author:comment.author,_timelineIndex:timelineIndex++})});
  });
  return items.sort((a,b)=>{const first=Date.parse(a.date||''),second=Date.parse(b.date||'');if(Number.isFinite(first)&&Number.isFinite(second)&&first!==second)return second-first;if(Number.isFinite(first)!==Number.isFinite(second))return Number.isFinite(second)?1:-1;return a._timelineIndex-b._timelineIndex});
}
const activityFilterDefinitions=[
  {key:'all',label:'Tout',icon:'activity'},
  {key:'appel',label:'Appels consignés',icon:'phone'},
  {key:'sms',label:'SMS',icon:'message'},
  {key:'email',label:'Mails',icon:'mail'},
  {key:'rdv',label:'RDV',icon:'calendar'},
  {key:'publication',label:'Publications',icon:'users'},
  {key:'other',label:'Autre',icon:'activity'},
];
function activityCategory(activity){
  const kind=String(activity?.kind||'').trim().toLowerCase();
  if(kind==='sms')return'sms';
  if(kind==='email')return'email';
  if(['calendly','rdv','appointment'].includes(kind))return'rdv';
  if(kind==='appel')return'appel';
  if(['publication','publication_comment'].includes(kind))return'publication';
  return'other';
}
function activityFilterBar(c,active='all'){
  const activities=activityTimeline(c),counts=Object.fromEntries(activityFilterDefinitions.map(item=>[item.key,0]));
  counts.all=activities.length;
  activities.forEach(activity=>{counts[activityCategory(activity)]+=1});
  return activityFilterDefinitions.map(item=>`<button type="button" class="activity-filter${item.key===active?' active':''}" data-activity-filter="${item.key}" aria-pressed="${item.key===active}">${crmIcon(item.icon)}<span>${item.label}</span><strong>${counts[item.key]}</strong></button>`).join('');
}
const activityTotalLabel=c=>{const count=activityTimeline(c).length;return`${count} activité${count===1?'':'s'}`};
function activityDateGroup(value){
  const date=new Date(value),invalid=Number.isNaN(date.getTime());
  if(invalid)return{key:'unknown',label:'Date inconnue'};
  const key=parisDateKey(date),today=parisDateKey(new Date()),yesterday=new Date();
  yesterday.setDate(yesterday.getDate()-1);
  if(key===today)return{key,label:'Aujourd’hui'};
  if(key===parisDateKey(yesterday))return{key,label:'Hier'};
  const formatted=new Intl.DateTimeFormat('fr-FR',{timeZone:'Europe/Paris',weekday:'long',day:'numeric',month:'long',year:'numeric'}).format(date);
  return{key,label:formatted.charAt(0).toUpperCase()+formatted.slice(1)};
}
function activityEmptyState(filter){
  const label=activityFilterDefinitions.find(item=>item.key===filter)?.label||'activité';
  return `<div class="activity-empty-state"><span class="activity-empty-icon">${crmIcon('activity')}</span><b>Aucune activité enregistrée</b><p>Les éléments « ${esc(label)} » apparaîtront ici dès qu’ils seront enregistrés.</p></div>`;
}
function feed(c,expanded=false){
  const filter=arguments[2]||'all',timeline=activityTimeline(c),activities=filter==='all'?timeline:timeline.filter(activity=>activityCategory(activity)===filter),visible=expanded?activities:activities.slice(0,5);
  if(!activities.length)return activityEmptyState(filter);
  const groups=[];
  visible.forEach(activity=>{const day=activityDateGroup(activity.date),last=groups[groups.length-1];if(last&&last.key===day.key)last.activities.push(activity);else groups.push({...day,activities:[activity]})});
  const content=groups.map(group=>`<section class="activity-day-group"><h3 class="activity-day-heading"><span>${esc(group.label)}</span><strong>${group.activities.length}</strong></h3><div class="activity-day-list">${group.activities.map(a=>{
    const category=activityCategory(a),definition=activityFilterDefinitions.find(item=>item.key===category),sms=category==='sms',callback=a.kind==='demande_rappel'||a.callback_request_id,attention=['calendly','erreur'].includes(a.kind),processed=a.callback_status==='processed',callbackReceipt=callback&&a.callback_request_id&&(a.callback_event==='received'||(!a.callback_event&&a.title==='Demande de rappel reçue')),editable=a.kind==='appel'&&!callback,callbackControls=callback?`<span class="feed-callback-controls"><span class="feed-callback-status ${processed?'processed':'pending'}">${processed?'Traité':a.callback_status==='in_progress'?'Pris en charge':'À traiter'}</span>${callbackReceipt?`<button class="feed-callback-action ${processed?'reopen':'process'}" type="button" data-callback-action="${esc(a.callback_request_id)}" data-callback-status="${processed?'pending':'processed'}">${processed?'Rouvrir':'Marquer comme traitée'}</button>`:''}</span>`:'',appointmentResult=category==='rdv'?appointmentActivityResult(c,a):null;
    return`<article class="feed-item activity-${category}${callback?' callback-activity':''}${attention?' attention-activity':''}" data-activity-id="${esc(a.id)}" data-activity-category="${category}"><span class="feed-icon">${crmIcon(definition.icon)}</span><div class="feed-content"><div class="feed-item-head"><div class="feed-title-block"><span class="feed-kind">${esc(definition.label)}</span><b>${esc(a.title)}</b></div>${appointmentResult?`<span class="feed-appointment-result ${appointmentResult.tone}">${esc(appointmentResult.label)}</span>`:''}${callbackControls}${editable?`<button class="feed-edit-call" type="button" data-edit-call="${esc(a.id)}" aria-label="Modifier le compte-rendu de l’appel">Modifier</button>`:''}</div>${sms?'':`<p>${esc(a.detail)}</p>`}<div class="feed-meta"><time>${fmt(a.date)}</time><span aria-hidden="true">•</span><span>${esc(a.author||'Équipe Intégrale')}</span></div>${a.edited_at?`<small class="feed-edited">Modifié ${fmt(a.edited_at)} · ${esc(a.edited_by||'Équipe Intégrale')}</small>`:''}${activityPreviewControl(a,sms)}</div></article>`
  }).join('')}</div></section>`).join('');
  const more=activities.length>5?`<button class="btn feed-more" id="feedMore">${expanded?'Voir moins':`Voir plus (${activities.length-5})`}</button>`:'';
  return content+more;
}
function activityPreviewControl(activity,sms){
  let target;
  if(typeof activity.preview==='string'&&activity.preview.trim()){
    target=`data-preview="${encodeURIComponent(activity.preview)}"`;
  }else if(activity.has_preview&&activity.id){
    target=`data-preview-id="${esc(activity.id)}"`;
  }else if(sms&&typeof activity.detail==='string'&&activity.detail.trim()){
    // Les SMS automatiques des formulaires et de Meta conservent le texte dans le détail.
    target=`data-preview="${encodeURIComponent(activity.detail)}"`;
  }else{
    return sms?'<p>Texte du SMS non enregistré.</p>':'';
  }
  return `<button type="button" class="btn preview-link" ${target} data-preview-type="${sms?'sms':'html'}">${sms?'Voir le SMS':'Prévisualiser'}</button>`;
}
async function openActivityPreview(c,link){const show=content=>previewModal(link.dataset.previewType==='sms'?smsPreviewHtml(content):content);if(link.dataset.preview){show(decodeURIComponent(link.dataset.preview));return}const activityId=link.dataset.previewId;if(!activityId)return;link.setAttribute('aria-busy','true');const old=link.textContent;link.textContent='Chargement…';try{const result=await api(`/api/crm/contacts/${encodeURIComponent(c.id)}/activities/${encodeURIComponent(activityId)}/preview`);show(result.preview)}catch(e){toast(e.message,true)}finally{link.removeAttribute('aria-busy');link.textContent=old}}
function editCallActivityModal(c,activity,onSaved){
  modal('Modifier l’appel consigné',`<div class="field"><label for="editCallNote">Compte-rendu</label><textarea id="editCallNote" placeholder="Corrigez le compte-rendu de l’appel…">${esc(activity.detail||'')}</textarea><small class="edit-call-help">La date et l’auteur d’origine sont conservés. L’ancien texte reste dans l’historique d’édition.</small></div>`,`<button class="btn" id="cancelEditCall" type="button">Annuler</button><button class="btn blue" id="saveEditCall" type="button">Enregistrer</button>`,'edit-call-modal');
  cancelEditCall.onclick=closeModal;
  saveEditCall.onclick=async()=>{
    const commentaire=editCallNote.value.trim();
    if(!commentaire)return toast('Saisissez un compte-rendu',true);
    saveEditCall.disabled=true;
    cancelEditCall.disabled=true;
    editCallNote.disabled=true;
    saveEditCall.textContent='Enregistrement…';
    try{
      const result=await api(`/api/crm/contacts/${encodeURIComponent(c.id)}/activities/${encodeURIComponent(activity.id)}`,{method:'PATCH',body:JSON.stringify({commentaire})});
      Object.assign(c,result.contact);
      mergeContactInStore(c.id,result.contact);
      closeModal();
      if(onSaved)onSaved();
      toast(result.changed?'Appel modifié':'Aucune modification');
    }catch(error){
      saveEditCall.disabled=false;
      cancelEditCall.disabled=false;
      editCallNote.disabled=false;
      saveEditCall.textContent='Enregistrer';
      toast(`L’appel n’a pas pu être modifié : ${error.message}`,true);
    }
  };
  editCallNote.focus();
}
function sessionKeys(c){const formation={'APS':'APS','A3P':'A3P','SSIAP 1':'SSIAP','SSIAP 2':'SSIAP2','SSIAP 3':'SSIAP3','Chauffeur VTC':'VTC'}[c.formation]||(c.formation==='DESP'?(c.desp_type==='VAE'?'DESP_VAE':'DESP_INIT'):'');return {formation,centre:{'Paris':'paris','Côte d’Azur':'cote_azur','Auvergne':'auvergne'}[c.lieu]||''}}
function renderIntegrationScore(c){
 renderContactHeaderScore(c);
 const score=c.integration_score,card=document.querySelector('#integrationScoreCard'),financial=document.querySelector('#scoreFinancialReadonly');if(!card)return;
 const statusLabels={ready:'Dossier prêt',action_required:'Actions nécessaires',blocked:'Dossier bloqué'};
 if(!hasIntegrationScore(score)){
  card.className='card integration-score-card unavailable';
  card.innerHTML='<div class="score-card-head"><div><h2>Score d’intégration</h2><small>Financement et maturité administrative</small></div></div><p class="score-unavailable">Score indisponible</p>';
  if(financial)financial.innerHTML='';
  return;
 }
 const regulatory=score.regulatory_applicable,partial=score.score==null;
 const cnapsLabels={accepted:'Accepté',transmitted:'Transmis',in_review:'En instruction',registered:'Enregistré',refused:'Refusé',no_result:'Aucun résultat',unknown:'Inconnu'};
 const cpfValue=score.cpf_amount_known===false?(score.cpf_consulted===false?'Non consulté — solde inconnu':'Solde à renseigner'):score.cpf_amount_estimated?euroRange(score.cpf_amount_min_eur,score.cpf_amount_max_eur,score.cpf_range_open_ended):score.cpf_amount_eur!=null?euro(score.cpf_amount_eur):score.cpf_amount_min_eur===0&&score.cpf_amount_max_eur===0?euro(0):'—';
 const coverageValue=score.cpf_coverage_min_percent==null?'Non déterminée':score.cpf_coverage_min_percent===score.cpf_coverage_max_percent?`${score.cpf_coverage_min_percent} %`:`${score.cpf_coverage_min_percent}–${score.cpf_coverage_max_percent} %`;
 const remainingValue=score.remaining_to_finance_max_eur==null?'À déterminer':euroRange(score.remaining_to_finance_min_eur,score.remaining_to_finance_max_eur);
 const confidence=Number(score.data_confidence_percent);
 const confidenceMarkup=Number.isFinite(confidence)?`<div class="score-confidence"><span>Complétude et niveau de vérification</span><b>${confidence} %</b></div>`:'';
 const dimensions=regulatory?`<div class="score-dimensions"><div><small>Financement</small><b>${score.financial_score==null?'Non renseigné':`${score.financial_score} / 100`}</b><span>Contribution : ${score.financial_contribution??'—'} / ${score.financial_weight}${score.financial_score_complete===false?' · provisoire':''}</span></div><div><small>Réglementaire</small><b>${score.regulatory_score==null?'Non renseigné':`${score.regulatory_score} / 100`}</b><span>${score.regulatory_score==null?'Contribution minimale provisoire : 0':'Contribution : '+score.regulatory_contribution} / ${score.regulatory_weight} · <em class="regulatory-badge ${score.regulatory_status}">${esc(score.regulatory_label)}</em></span></div></div>`:'';
 const remainingKnown=score.remaining_to_finance_max_eur!=null,states={confirmed:['Paiement personnel déclaré','green'],refused:['Non financé','red'],unknown:['À confirmer','orange'],not_applicable:remainingKnown?[score.remaining_to_finance_max_eur?'Solution à suivre':'Aucun reste à charge','green']:['À déterminer','orange']},state=states[score.personal_remainder_status]||states.unknown;
 const fullPersonalPlan = score.funding_solution_status === 'full_personal_payment_planned';
 const personalDescription = document.querySelector('#personalPaymentDescription');
 if(personalDescription){
  personalDescription.textContent = fullPersonalPlan
   ? `Le candidat prévoit de payer personnellement la totalité de la formation (${euro(score.training_price_eur)}).`
   : 'Confirmer la capacité à couvrir tout ou partie du reste à charge.';
 }
 const fundingAmounts = fullPersonalPlan
  ? `<span>Financement prévu<b>Paiement personnel intégral</b></span><span>Montant prévu<b>${euro(score.training_price_eur)}</b></span>`
  : `<span>Couverture CPF<b>${coverageValue}</b></span><span>Reste après CPF<b>${remainingValue}</b><span class="remainder-state ${state[1]}">${state[0]}</span></span>`;
 const mainValue=partial?'—':score.score,progress=partial?0:Math.max(0,Math.min(100,Number(score.score)||0));
 card.className=`card integration-score-card${partial?' incomplete':''}`;
 card.innerHTML=`<div class="score-card-head"><div><h2>Score d’intégration</h2><small>${regulatory?'Financement et faisabilité réglementaire':'Financement et maturité administrative'} · version ${esc(score.version||'—')}</small></div><span class="operational ${score.operational_status}">${statusLabels[score.operational_status]}</span></div><div class="score-main ${score.level||'incomplete'}"><strong>${mainValue} <small>/ 100</small></strong><span>${esc(score.label)}</span>${score.score_estimated?'<em>PROVISOIRE</em>':''}</div><div class="score-progress"><i style="width:${progress}%"></i></div>${dimensions}${confidenceMarkup}<div class="score-money"><span>Coût<b>${euro(score.training_price_eur)}</b></span><span>CPF${score.cpf_amount_estimated?'<small>Palier déclaré</small>':''}<b>${cpfValue}</b></span>${fundingAmounts}</div>${score.next_actions?.length?`<ul class="score-actions">${score.next_actions.slice(0,3).map(a=>`<li>${esc(a)}</li>`).join('')}</ul>`:''}<details class="score-details"><summary>Voir le détail du score</summary><h4>Financement et maturité administrative</h4>${(score.financial_breakdown||[]).map(row=>`<div><span>${esc(row.label)}${row.detail?` — ${esc(row.detail)}`:''}</span><b>${row.points} / ${row.max_points}</b></div>`).join('')}${(score.financial_adjustments||[]).map(row=>`<div><span>${esc(row.label)}</span><b>+${row.points} points</b></div>`).join('')}${regulatory?`<h4>Faisabilité réglementaire APS/A3P</h4>${score.regulatory_score==null?'<p class="score-alert warning">Situation réglementaire non renseignée : contribution minimale provisoire de 0 point.</p>':(score.regulatory_breakdown||[]).map(row=>`<div><span>${esc(row.label)}${row.detail?` — ${esc(row.detail)}`:''}</span><b>${row.points} / ${row.max_points}</b></div>`).join('')}<div><span>Statut CNAPS</span><b>${esc(cnapsLabels[score.normalized_cnaps_status]||cnapsLabels.unknown)}</b></div>`:''}${(score.blockers||[]).map(x=>`<p class="score-alert blocker">${esc(x)}</p>`).join('')}${(score.warnings||[]).map(x=>`<p class="score-alert warning">${esc(x)}</p>`).join('')}</details>`;
 if(financial && fullPersonalPlan){
  financial.innerHTML=`<div><small>Paiement personnel intégral prévu</small><b>${euro(score.training_price_eur)}</b></div>`;
  return;
 }
 if(financial)financial.innerHTML=score.training_price_eur==null?'':`<div><small>Coût de la formation</small><b>${euro(score.training_price_eur)}</b></div><div><small>Reste après CPF</small><b>${remainingValue}</b></div><p>Couverture CPF : ${coverageValue}${score.cpf_amount_estimated?' (estimation par palier)':''}</p><div class="cpf-coverage"><i style="width:${score.cpf_coverage_min_percent||0}%"></i></div>`;
}
const aiTiming={today:'aujourd’hui',within_24h:'sous 24 h',within_48h:'sous 48 h',this_week:'cette semaine',before_session:'avant la session',when_information_received:'à réception des informations',none:''};
function aiAnalysisDetail(result){
 const section=(title,content)=>content?`<section><h3>${title}</h3>${content}</section>`:'';
 const points=(items,verification=false)=>(items||[]).map(x=>`<article><b>${esc(x.label)}</b>${x.evidence?`<p><small>Élément constaté</small>${esc(x.evidence)}</p>`:''}${verification&&x.verification?`<p><small>Vérification</small>${esc(x.verification)}</p>`:''}</article>`).join('');
 const history=result.appointment_facts?.past_appointments||[];
 const historyHtml=history.slice().reverse().map(x=>`<li>${esc((x.date_label||'').split(' à ')[0])} — ${esc(x.channel_label)} — ${esc(x.outcome==='answered'?'Candidat joint':x.outcome==='no_answer'?'Sans réponse':'Résultat à renseigner')}</li>`).join('');
 const f=result.funding_analysis||{},list=x=>(x||[]).length?`<ul>${x.map(v=>`<li>${esc(v)}</li>`).join('')}</ul>`:'';
 return `<div class="ai-detail">${section('Synthèse',`<p>${esc(f.summary||result.general_summary||result.summary)}</p>`)}${section('Informations réglementaires déclarées',result.regulatory_summary?`<p>${esc(result.regulatory_summary)}</p>`:'')}${section('CPF et identité numérique',f.cpf_identity?`<p>${esc(f.cpf_identity)}</p>`:'')}${section('France Travail',f.france_travail?`<p>${esc(f.france_travail)}</p>`:'')}${section('Financement complémentaire',f.additional_funding?`<p>${esc(f.additional_funding)}</p>`:'')}${section('Points forts',list(f.strengths)||points(result.strengths))}${section('Points de vigilance',list(f.vigilance_points)||points(result.vigilance_points))}${section('Actions recommandées',list(f.recommended_actions))}${section('Conclusion',f.conclusion?`<p>${esc(f.conclusion)}</p>`:'')}${section('Historique des rendez-vous',historyHtml?`<p>${esc(result.appointment_summary)}</p><ul>${historyHtml}</ul>`:'')}${section('Incohérences à vérifier',points(result.inconsistencies,true))}</div>`;
}
function candidateAppointmentBadges(facts){
 if(!facts?.total_count)return'';
 const o=facts.past_outcomes||{},badges=[];
 if(facts.past_count)badges.push(`${facts.past_count} RDV passé${facts.past_count>1?'s':''}`);
 if(facts.upcoming_count)badges.push(`${facts.upcoming_count} prochain${facts.upcoming_count>1?'s':''} RDV`);else if(facts.past_count)badges.push('Aucun RDV à venir');
 if(o.answered_count)badges.push(`${o.answered_count} candidat${o.answered_count>1?'s':''} joint${o.answered_count>1?'s':''}`);
 if(o.no_answer_count)badges.push(`${o.no_answer_count} sans réponse`);
 if(o.unknown_count)badges.push(`${o.unknown_count} résultat${o.unknown_count>1?'s':''} à renseigner`);
 if(facts.canceled_count)badges.push(`${facts.canceled_count} RDV annulé${facts.canceled_count>1?'s':''}`);
 return `<div class="ai-appointment-facts">${badges.map(x=>`<span>${esc(x)}</span>`).join('')}</div>`;
}
function renderCandidateAi(c,state){
 const card=document.querySelector('#candidateAiCard');if(!card)return;
 const footer=`<footer><span aria-hidden="true">i</span><p><b>Recommandation indicative</b>L’analyse s’appuie sur les données enregistrées et doit être validée par un conseiller.</p></footer>`;
 const head=`<div class="ai-card-head"><span class="ai-card-icon">${crmIcon('sparkles')}</span><div><span class="ai-kicker">ASSISTANT COMMERCIAL</span><h2>Analyse IA du candidat</h2><small>Les informations essentielles pour décider de la prochaine étape</small></div></div>`;
 if(!state.result){card.innerHTML=head+`<div class="ai-empty"><b>${state.status==='unavailable'?'Analyse IA indisponible':'Aucune analyse IA générée'}</b><p>${esc(state.message||'Obtenez une synthèse des forces, points de vigilance et prochaines actions à partir des informations de cette piste.')}</p>${state.enabled?'<button class="btn blue" id="generateCandidateAi">Générer l’analyse</button>':''}<small>L’analyse ne modifie aucune donnée et doit être validée par un conseiller.</small></div>`+footer;bindCandidateAiActions(c,state);return}
 const r=state.result,warning=(r.vigilance_points||[]).slice(0,2),fresh=!state.stale;
 card.innerHTML=head+`<div class="ai-meta"><span class="ai-priority ${r.priority}"><i></i>${esc(r.priority_label)}</span><span class="ai-fresh ${fresh?'fresh':'stale'}">${fresh?'✓ Analyse à jour':'↻ À actualiser'}</span><time>Générée le ${fmt(state.generated_at)}</time></div>${state.stale?'<p class="ai-stale-message">Les données de la piste ont été modifiées depuis cette analyse.</p>':''}${state.message?`<p class="ai-error-message">${esc(state.message)}</p>`:''}<div class="ai-content"><section class="ai-summary-block"><span class="ai-section-label">Vue d’ensemble</span><p class="ai-summary">${esc(r.summary)}</p>${candidateAppointmentBadges(r.appointment_facts)}</section><aside class="ai-insights">${r.next_action?.label?`<div class="ai-next"><span class="ai-insight-icon">→</span><div><small>Action recommandée</small><b>${esc(r.next_action.label)}</b>${aiTiming[r.next_action.timing]?`<em>${aiTiming[r.next_action.timing]}</em>`:''}</div></div>`:''}${warning.length?`<div class="ai-vigilance"><span class="ai-insight-icon">!</span><div><small>Points de vigilance</small><ul>${warning.map(x=>`<li>${esc(x.label)}</li>`).join('')}</ul></div></div>`:''}</aside></div><div class="ai-actions"><button class="btn ai-detail-button" id="candidateAiDetail">Voir l’analyse complète <span>→</span></button><button class="btn blue" id="generateCandidateAi">↻ Actualiser</button></div>`+footer;bindCandidateAiActions(c,state);
}
function bindCandidateAiActions(c,state){
 const detail=document.querySelector('#candidateAiDetail');if(detail)detail.onclick=()=>modal('Analyse IA du candidat',aiAnalysisDetail(state.result),'','candidate-ai-modal');
 const button=document.querySelector('#generateCandidateAi');if(button)button.onclick=async()=>{if(button.disabled)return;button.disabled=true;const card=document.querySelector('#candidateAiCard'),old=card.innerHTML;card.classList.add('generating');card.innerHTML='<div class="ai-generating"><span class="sync-spinner"></span><b>Analyse en cours…</b><small>Aucune donnée de la piste ne sera modifiée.</small></div>';try{const fresh=await api(`/api/crm/contacts/${c.id}/ai-analysis`,{method:'POST',body:JSON.stringify({force:false}),timeout:30000});renderCandidateAi(c,fresh);if(!fresh.cached){const updated=await api(`/api/crm/contacts/${c.id}`);Object.assign(c,updated);document.querySelector('#activityFilters')?.dispatchEvent(new Event('crm:refresh'))}toast(fresh.cached?'Analyse déjà à jour':'Analyse IA actualisée')}catch(e){card.innerHTML=old;bindCandidateAiActions(c,state);toast(e.message,true)}finally{card.classList.remove('generating')}};
}
async function loadCandidateAi(c){if(C.external_meta)return;try{const state=await api(`/api/crm/contacts/${c.id}/ai-analysis`);renderCandidateAi(c,state)}catch(e){renderCandidateAi(c,{enabled:false,status:'unavailable',result:null,message:e.message})}}
function refreshContactSessionFields(form, contact, selectedLocation, selectedSession, keepStoredDate=false){
 const training=form.formation.value;
 const courseCodes={'APS':'APS','A3P':'A3P','SSIAP 1':'SSIAP','SSIAP 2':'SSIAP2','SSIAP 3':'SSIAP3','Chauffeur VTC':'VTC','Parcours sécurité en alternance':'PARCOURS_SECURITE_ALTERNANCE'};
 const course=training==='DESP'?(form.desp_type.value==='VAE'?'DESP_VAE':'DESP_INIT'):courseCodes[training];
 const centreLabels={paris:'Paris',cote_azur:'Côte d’Azur',auvergne:'Auvergne'};
 const available=Object.entries(formationSessions).filter(([,courses])=>courses[course]?.length);
 const availableLocations=available.map(([key])=>centreLabels[key]||key);
 const storedLocation=selectedLocation&&selectedLocation!=='À déterminer'&&!availableLocations.includes(selectedLocation)
  ? `<option value="${esc(selectedLocation)}">${esc(selectedLocation)} — valeur enregistrée</option>`:'';
 const metaLocation=metaFieldPlaceholder(contact,'lieu',training),emptyLocation=metaLocation?'':'À déterminer';
 form.lieu.innerHTML=`<option value="${emptyLocation}">${esc(metaLocation||'À déterminer')}</option>${storedLocation}`
  +availableLocations.map(location=>`<option value="${esc(location)}">${esc(location)}</option>`).join('');
 form.lieu.value=selectedLocation&&[...form.lieu.options].some(option=>option.value===selectedLocation)?selectedLocation:emptyLocation;
 form.desp_type.options[0].textContent=metaFieldPlaceholder(contact,'desp_type',training);
 const centre=available.find(([key])=>(centreLabels[key]||key)===form.lieu.value);
 const rows=centre?centre[1][course]:[];
 const chooseByDate=!form.lieu.value||form.lieu.value==='À déterminer';
 const offered=rows.some(row=>row.label===selectedSession);
 const storedOption=keepStoredDate&&selectedSession&&selectedSession!=='À déterminer'&&!offered
  ? `<option value="${esc(selectedSession)}" disabled>${esc(selectedSession)} — date enregistrée, non proposée</option>`:'';
 const optionsFor=sessions=>sessions.map(row=>`<option value="${esc(row.label)}">${[row.session_name,row.label,row.venue,row.badge].filter(Boolean).map(esc).join(' — ')}</option>`).join('');
 const options=chooseByDate?available.map(([key,courses])=>
  `<optgroup label="${esc(centreLabels[key]||key)}">${optionsFor(courses[course])}</optgroup>`
 ).join(''):optionsFor(rows);
 form.dates_formation.innerHTML=`<option value="À déterminer">À déterminer</option>${storedOption}${options}`;
 form.dates_formation.value=offered||storedOption?selectedSession:'À déterminer';
 const help=form.querySelector('[data-session-help]');
 if(!help)return;
 if(rows.length)help.textContent=course==='PARCOURS_SECURITE_ALTERNANCE'?'Choisissez la rentrée souhaitée.':'Choisissez la session souhaitée.';
 else if(!training)help.textContent='Choisissez d’abord la formation souhaitée.';
 else if(!available.length)help.textContent='Aucune session à venir pour cette formation.';
 else if(chooseByDate)help.textContent='Les dates sont classées par centre. Choisir une session renseignera aussi le lieu.';
 else {
  const hint=availableLocations.length===1
   ? `Choisissez « ${availableLocations[0]} » dans le champ Lieu pour voir les dates.`
   : `Choisissez un centre dans le champ Lieu (${availableLocations.join(', ')}).`;
  help.textContent=`Aucune date proposée pour le lieu « ${selectedLocation} ». ${hint}`;
 }
}
function updateContactSessionFields(form,contact,field){
 if(field==='dates_formation'){
  const group=form.dates_formation.selectedOptions[0]?.closest('optgroup');
  if(!group)return;
  form.lieu.value=group.label;
 }else if(!['formation','desp_type','lieu'].includes(field))return;
 refreshContactSessionFields(form,contact,form.lieu.value,form.dates_formation.value);
}
function bindContact(c,initialTab='contactInfoTab'){
		  let reglementaireLoaded=false;
		  const loadReglementaireOnce=()=>{if(reglementaireLoaded||(!needsCnapsTracking(c)&&!isDespVae(c)))return;reglementaireLoaded=true;loadReglementaire(c)};
		  const tabs=[contactInfoTab,contactActivityTab,contactWedofTab,document.querySelector('#contactVaeTab'),document.querySelector('#contactRelanceTab'),document.querySelector('#contactDossierTab')].filter(Boolean);
		  const selectContactTab=selected=>{if(selected.id!=='contactActivityTab')stopActiveVoiceDictation();tabs.forEach(tab=>{const active=tab===selected;tab.classList.toggle('wedof-tab-active',active);tab.setAttribute('aria-selected',String(active));document.querySelector(`#${tab.getAttribute('aria-controls')}`).hidden=!active});if(selected.id==='contactDossierTab')dossierFeed.open(document.getElementById('contactDossierPanel'),c.id,displayName(c));if(selected.id==='contactVaeTab')loadReglementaireOnce()};
	  tabs.forEach(tab=>tab.onclick=()=>selectContactTab(tab));
	  bindRelanceTracking(c);
	  const preferredTab=tabs.find(tab=>tab.id===initialTab);if(preferredTab)selectContactTab(preferredTab);
	  loadWedof(c);
  const activityCard=document.querySelector('#contactActivityPanel .activity-card'),activityHeader=activityCard.querySelector('.card-head'),activityFeedRoot=document.querySelector('#activityFeed'),activityPublicationsPanel=document.querySelector('#activityPublicationsPanel'),activityPublicationFeed=document.querySelector('#publicationFeed'),activityFiltersRoot=document.createElement('nav');
  activityHeader.classList.add('activity-card-head');
  activityHeader.innerHTML=`<div><span class="activity-kicker">HISTORIQUE DE LA PISTE</span><h2>Journal d’activités</h2><small>Les échanges et changements, du plus récent au plus ancien</small></div><span class="activity-total" id="activityTotal">${activityTotalLabel(c)}</span>`;
  activityFiltersRoot.className='activity-filters';activityFiltersRoot.id='activityFilters';activityFiltersRoot.setAttribute('aria-label','Filtrer le journal d’activités');activityCard.insertBefore(activityFiltersRoot,activityFeedRoot);
  let activityExpanded=false,activityFilter='all';
  const renderActivityFeed=()=>{const current=contacts.find(item=>item.id===c.id)||c,total=document.querySelector('#activityTotal'),showPublications=activityFilter==='publication';activityFiltersRoot.innerHTML=activityFilterBar(current,activityFilter);activityFeedRoot.hidden=showPublications;activityPublicationsPanel.hidden=!showPublications;if(showPublications)activityPublicationFeed.innerHTML=feed(current,true,'publication');else activityFeedRoot.innerHTML=feed(current,activityExpanded,activityFilter);if(total)total.textContent=activityTotalLabel(current)};
  activityFiltersRoot.onclick=event=>{const button=event.target.closest('[data-activity-filter]');if(!button)return;activityFilter=button.dataset.activityFilter;activityExpanded=false;renderActivityFeed()};
  activityFiltersRoot.addEventListener('crm:refresh',renderActivityFeed);
  renderActivityFeed();
  publicationText.insertAdjacentHTML('afterend','<small class="voice-input-status" id="dictatePublicationStatus" aria-live="polite">Dites « point », « virgule » ou « à la ligne » pour ponctuer.</small>');
  document.querySelector('.publication-compose-actions').insertAdjacentHTML('afterbegin','<button class="btn voice-input-button publication-voice-button" id="dictatePublication" type="button" aria-pressed="false"><span class="voice-input-icon" aria-hidden="true"></span><span data-voice-label>Dicter la publication</span></button>');
  const publicationVoiceButton=document.querySelector('#dictatePublication'),publicationVoiceStatus=document.querySelector('#dictatePublicationStatus'),pausePublicationVoice=()=>{if(publicationVoiceButton.getAttribute('aria-pressed')==='true')publicationVoiceButton.click()};
  bindVoiceDictation(publicationText,publicationVoiceButton,publicationVoiceStatus);
  const publish=async()=>{pausePublicationVoice();const texte=publicationText.value.trim();if(!texte)return toast('Écrivez une publication',true);publishBtn.disabled=true;try{const result=await api(`/api/crm/contacts/${c.id}/publications`,{method:'POST',body:JSON.stringify({texte})});Object.assign(c,result.contact);mergeContactInStore(c.id,result.contact);publicationText.value='';renderActivityFeed();toast('Publication ajoutée')}catch(e){toast(e.message,true)}finally{publishBtn.disabled=false}};
  bindMentions(publicationText);publishBtn.onclick=publish;publicationText.onkeydown=e=>{if(e.key==='Enter'&&!e.shiftKey&&!document.querySelector('.mention-menu:not([hidden])')){e.preventDefault();publish()}};rephrasePublication.onclick=async()=>{pausePublicationVoice();if(!publicationText.value.trim())return toast('Saisissez d’abord une publication',true);rephrasePublication.disabled=true;try{publicationText.value=(await api('/api/crm/reformuler',{method:'POST',body:JSON.stringify({texte:publicationText.value})})).texte}catch(e){toast(e.message,true)}finally{rephrasePublication.disabled=false}};
  updateFundingBadges(c);
  renderIntegrationScore(c);
  loadCandidateAi(c);
	  document.querySelectorAll('[data-copy-contact],[data-copy-field]').forEach(button=>button.onclick=async()=>{const label=button.textContent,value=button.dataset.copyContact||button.closest('label')?.querySelector('input')?.value||'';if(!String(value).trim())return toast('Le champ est vide.',true);button.disabled=true;try{await copyContactCoordinate(value);button.textContent='✓ Copié';toast(button.dataset.copySuccess||'Coordonnée copiée')}catch(_){toast('La copie a échoué. Sélectionnez la coordonnée manuellement.',true)}finally{button.disabled=false;setTimeout(()=>{if(button.isConnected)button.textContent=label},2000)}});
	  const reflectTrackingState=expanded=>{trackingExpand.setAttribute('aria-expanded',String(expanded));trackingExpand.setAttribute('aria-label',expanded?'Réduire le suivi':'Agrandir le suivi');trackingExpand.title=expanded?'Réduire le suivi':'Agrandir le suivi';trackingExpand.textContent=expanded?'×':'⛶';document.body.classList.toggle('tracking-open',expanded);if(!expanded)trackingCard.removeAttribute('popover')};
  const toggleTracking=()=>{if(trackingCard.matches(':popover-open'))trackingCard.hidePopover();else{trackingCard.setAttribute('popover','auto');trackingCard.showPopover()}};
  trackingCard.addEventListener('toggle',event=>reflectTrackingState(event.newState==='open'));trackingExpand.onclick=toggleTracking;
  activityFeedRoot.onclick=async event=>{const more=event.target.closest('#feedMore');if(more){activityExpanded=!activityExpanded;renderActivityFeed();return}const callbackAction=event.target.closest('[data-callback-action]');if(callbackAction){const requestId=callbackAction.dataset.callbackAction,nextStatus=callbackAction.dataset.callbackStatus,oldLabel=callbackAction.textContent;callbackAction.disabled=true;callbackAction.textContent='Enregistrement…';try{const result=await saveCallbackRequestStatus(requestId,nextStatus);if(result.contact)Object.assign(c,result.contact);renderActivityFeed();toast(nextStatus==='processed'?'Demande marquée comme traitée':'Demande rouverte')}catch(error){callbackAction.disabled=false;callbackAction.textContent=oldLabel;toast(error.message,true)}return}const edit=event.target.closest('[data-edit-call]');if(edit){const current=contacts.find(item=>item.id===c.id)||c,activity=(current.activities||[]).find(item=>item.id===edit.dataset.editCall);if(activity)editCallActivityModal(current,activity,renderActivityFeed);return}const preview=event.target.closest('[data-preview],[data-preview-id]');if(preview)openActivityPreview(c,preview)};
  let timer,contactSaveRevision=0;
	  const form=document.querySelector('#contactForm');
	  document.querySelector('#ftRequestGeneratorButton')?.addEventListener('click',()=>franceTravailRequestModal(c));
	  const sendFtFundingFile=document.querySelector('#sendFtFundingFile');
	  if(sendFtFundingFile)sendFtFundingFile.onclick=async()=>{if(sendFtFundingFile.disabled)return;sendFtFundingFile.disabled=true;sendFtFundingFile.textContent='Envoi…';try{clearTimeout(timer);const fundingPayload=contactFormPayload(form);if(fundingPayload.statut_demande_financement_ft===String(c.statut_demande_financement_ft||''))delete fundingPayload.statut_demande_financement_ft;const saved=await api(`/api/crm/contacts/${c.id}`,{method:'PATCH',body:JSON.stringify(fundingPayload)});Object.assign(c,saved);mergeContactInStore(c.id,saved);const result=await api(`/api/crm/contacts/${c.id}/france-travail-funding-file`,{method:'POST',body:'{}'});Object.assign(c,result.contact);mergeContactInStore(c.id,result.contact);renderActivityFeed();toast(`Dossier envoyé avec le modèle « ${result.template_name} »`)}catch(e){toast(e.message,true)}finally{sendFtFundingFile.disabled=false;sendFtFundingFile.textContent='Envoyer dossier financement FT'}};
	  const cnapsUsername=form.querySelector('[name=cnaps_username]'),cnapsPassword=form.querySelector('#cnapsPassword'),cnapsPasswordToggle=form.querySelector('#cnapsPasswordToggle');
	  const cnapsNub=form.querySelector('#cnapsNub'),verifyCnapsCard=form.querySelector('#verifyCnapsCard'),cnapsCardValidityResult=form.querySelector('#cnapsCardValidityResult');
	  const renderSavedCnapsCardValidity=()=>{if(!cnapsCardValidityResult)return;const saved=c.cnaps_card_validity,currentNub=String(cnapsNub?.value||'').replace(/\s+/g,''),matches=saved?.check_status==='success'&&String(saved.nub||'')===currentNub;cnapsCardValidityResult.hidden=!matches;if(matches){cnapsCardValidityResult.className='cnaps-card-validity-result';cnapsCardValidityResult.innerHTML=cnapsCardValidityMarkup(saved)}};
	  renderSavedCnapsCardValidity();
	  cnapsNub?.addEventListener('input',renderSavedCnapsCardValidity);
	  if(verifyCnapsCard)verifyCnapsCard.onclick=async()=>{const nub=String(cnapsNub?.value||'').replace(/\s+/g,'');if(!/^\d{7}$/.test(nub))return toast('Renseignez un NUB composé de 7 chiffres.',true);const label=verifyCnapsCard.textContent;verifyCnapsCard.disabled=true;verifyCnapsCard.textContent='Vérification…';cnapsCardValidityResult.hidden=false;cnapsCardValidityResult.className='cnaps-card-validity-result is-loading';cnapsCardValidityResult.textContent='Interrogation de l’annuaire CNAPS…';try{const result=await api(`/api/crm/contacts/${c.id}/cnaps-card-validity`,{method:'POST',body:JSON.stringify({nub}),timeout:30000});c.cnaps_nub=result.nub;c.cnaps_card_validity=result;mergeContactInStore(c.id,{cnaps_nub:result.nub,cnaps_card_validity:result});cnapsNub.value=result.nub;renderSavedCnapsCardValidity();toast(result.titles?.length?'Vérification CNAPS terminée et enregistrée':'Vérification CNAPS enregistrée : aucun titre trouvé')}catch(e){cnapsCardValidityResult.className='cnaps-card-validity-result is-error';cnapsCardValidityResult.innerHTML=`<b>Vérification impossible</b><span>${esc(e.message)}</span>`;toast(e.message,true)}finally{verifyCnapsCard.disabled=false;verifyCnapsCard.textContent=label}};
  if(cnapsUsername){cnapsUsername.id='cnapsUsername';const cnapsUsernameField=cnapsUsername.closest('.field');cnapsUsernameField?.querySelector('label')?.setAttribute('for','cnapsUsername');cnapsUsername.insertAdjacentHTML('afterend','<div class="cnaps-field-actions"><button type="button" class="btn" id="cnapsUsernameCopy" aria-label="Copier le nom d’utilisateur CNAPS">Copier</button></div>')}
  if(cnapsPassword){const cnapsPasswordField=cnapsPassword.closest('.field');cnapsPasswordField?.querySelector('label')?.setAttribute('for','cnapsPassword');cnapsPassword.insertAdjacentHTML('afterend','<div class="cnaps-field-actions"><button type="button" class="btn" id="cnapsPasswordGenerate">Générer</button><button type="button" class="btn" id="cnapsPasswordCopy" aria-label="Copier le mot de passe CNAPS">Copier</button></div>');cnapsPassword.parentElement.querySelector('.cnaps-field-actions')?.append(cnapsPasswordToggle);cnapsPasswordField?.insertAdjacentHTML('afterend',`<div class="field conditional" data-show="cnaps-account"><label for="cnapsBirthYear">Année de naissance</label><input id="cnapsBirthYear" name="cnaps_birth_year" type="text" inputmode="numeric" pattern="[0-9]{4}" maxlength="4" value="${esc(c.cnaps_birth_year||cnapsBirthYear(c))}" placeholder="Ex. 1993" autocomplete="bday-year"></div>`)}
  const cnapsBirthYearInput=form.querySelector('#cnapsBirthYear'),cnapsUsernameCopy=form.querySelector('#cnapsUsernameCopy'),cnapsPasswordGenerate=form.querySelector('#cnapsPasswordGenerate'),cnapsPasswordCopy=form.querySelector('#cnapsPasswordCopy');
  const copyCnapsField=async(input,button,success)=>{if(!input.value.trim())return toast('Le champ est vide.',true);const label=button.textContent;button.disabled=true;try{await copyContactCoordinate(input.value);button.textContent='✓ Copié';toast(success)}catch(_){toast('La copie a échoué. Sélectionnez la valeur manuellement.',true)}finally{button.disabled=false;setTimeout(()=>{if(button.isConnected)button.textContent=label},2000)}};
  if(cnapsUsername&&cnapsUsernameCopy)cnapsUsernameCopy.onclick=()=>copyCnapsField(cnapsUsername,cnapsUsernameCopy,'Nom d’utilisateur CNAPS copié');
  if(cnapsPassword&&cnapsPasswordCopy)cnapsPasswordCopy.onclick=()=>copyCnapsField(cnapsPassword,cnapsPasswordCopy,'Mot de passe CNAPS copié');
  if(cnapsPassword&&cnapsPasswordGenerate)cnapsPasswordGenerate.onclick=()=>{const generated=cnapsGeneratedPassword({...c,nom:form.nom?.value||c.nom,cnaps_birth_year:cnapsBirthYearInput?.value||''});if(!generated)return toast('Impossible de générer le mot de passe : nom ou année de naissance introuvable.',true);cnapsPassword.value=generated;cnapsPassword.dispatchEvent(new Event('input',{bubbles:true}));toast('Mot de passe CNAPS généré')};
  if(cnapsPassword&&cnapsPasswordToggle)cnapsPasswordToggle.onclick=()=>{const visible=cnapsPassword.type==='text';cnapsPassword.type=visible?'password':'text';cnapsPasswordToggle.textContent=visible?'Afficher':'Masquer';cnapsPasswordToggle.setAttribute('aria-pressed',String(!visible))};
  const cnapsFormButton=form.querySelector('#sendCnapsForm'),cnapsFormStatus=form.querySelector('#cnapsFormStatus');
  const renderCnapsFormState=()=>{if(!cnapsFormButton)return;const sentOn=cnapsFormDate(c.cnaps_form_sent_at);cnapsFormButton.classList.toggle('is-sent',Boolean(sentOn));cnapsFormButton.textContent='Envoyer formulaire';cnapsFormButton.disabled=false;if(cnapsFormStatus)cnapsFormStatus.textContent=sentOn?`Formulaire envoyé le ${sentOn}`:''};
  if(cnapsFormButton){renderCnapsFormState();cnapsFormButton.onclick=async()=>{if(cnapsFormButton.disabled)return;cnapsFormButton.disabled=true;cnapsFormButton.textContent='Envoi…';try{const cnapsPayload=contactFormPayload(form);if(cnapsPayload.statut_demande_financement_ft===String(c.statut_demande_financement_ft||''))delete cnapsPayload.statut_demande_financement_ft;clearTimeout(timer);const saved=await api(`/api/crm/contacts/${c.id}`,{method:'PATCH',body:JSON.stringify(cnapsPayload)});Object.assign(c,saved);mergeContactInStore(c.id,saved);const updated=await api(`/api/crm/contacts/${c.id}/cnaps-form`,{method:'POST'});Object.assign(c,updated);mergeContactInStore(c.id,updated);renderActivityFeed();toast('Formulaire CNAPS envoyé')}catch(e){toast(e.message,true)}finally{renderCnapsFormState()}}}

	  const conditional=()=>{
	   const yes=name=>form.querySelector(`[name=${name}]:checked`)?.value==='OUI',hasCpfValue=Boolean(String(form.elements.cpf_montant?.value||form.elements.cpf_palier?.value||c.cpf_montant||c.cpf_palier||'').trim()),cpfRoute=yes('cpf')||hasCpfValue,ftStatus=String(form.elements.statut_demande_financement_ft?.value||''),ftRelevant=yes('financement_ft'),ftAccepted=ftRelevant&&ftStatus==='acceptee';
	   document.querySelectorAll('[data-show=cpf-yes]').forEach(x=>x.classList.toggle('hidden',!cpfRoute));document.querySelectorAll('[data-show=cpf-route]').forEach(x=>x.classList.toggle('hidden',!cpfRoute));document.querySelectorAll('[data-show=identity-created]').forEach(x=>x.classList.toggle('hidden',!yes('identite_creation')));document.querySelectorAll('[data-show=ft-yes]').forEach(x=>x.classList.toggle('hidden',!ftRelevant));document.querySelectorAll('[data-show=ft-relevant]').forEach(x=>x.classList.toggle('hidden',!ftRelevant));document.querySelectorAll('[data-show=ft-accepted]').forEach(x=>x.classList.toggle('hidden',!ftAccepted));document.querySelectorAll('[data-show=ft-file-send]').forEach(x=>x.classList.toggle('hidden',!ftRelevant||!isFranceTravailFundingFileEligible(form.formation.value,form.desp_type?.value)));
	   const cpfAmount=Number(String(form.elements.cpf_montant?.value||'').replace(',','.')),trainingPrice=form.prix_vente?.value?.trim()?Number(form.prix_vente.value.replace(',','.')):crmSalePriceFor(form.formation.value,form.desp_type?.value,form.dates_formation?.value,c.ssiap_formule),cpfCoversTraining=yes('cpf')&&Number.isFinite(cpfAmount)&&trainingPrice!==null&&cpfAmount>=trainingPrice;document.querySelector('[data-show=personal-financing]')?.classList.toggle('hidden',cpfCoversTraining);const remainder=c.integration_score||{},showRemainder=!cpfCoversTraining&&remainder.personal_remainder_applicable===true,amount=Number(remainder.personal_remainder_amount_eur),remainderField=document.querySelector('[data-show=personal-remainder]'),remainderLabel=document.querySelector('#personalRemainderLabel');if(remainderField)remainderField.classList.toggle('hidden',!showRemainder);if(remainderLabel&&showRemainder&&Number.isFinite(amount)&&amount>=0)remainderLabel.textContent=`Le candidat financera-t-il personnellement le reste à charge exact de ${new Intl.NumberFormat('fr-FR',{maximumFractionDigits:2}).format(amount)} € ?`;
       form.querySelectorAll('.meta-funding-answer').forEach(note=>{
        note.hidden=c.meta_source?.formation!==form.formation.value;
       });
	   const f=form.formation.value,isSecurity=['APS','A3P'].includes(String(f).trim().toUpperCase()),withCard=form.carte_pro?.value==='OUI',withoutCard=form.carte_pro?.value==='NON',titleHolder=withoutCard&&yes('titre_sejour'),titleSituation=form.elements.titre_sejour_cnaps,hasCnapsAccount=form.compte_cnaps?.value==='OUI';document.querySelector('[data-show=reglementaire]').classList.toggle('hidden',!isSecurity);document.querySelectorAll('[data-show=with-card]').forEach(field=>field.classList.toggle('hidden',!withCard));document.querySelectorAll('[data-show=without-card]').forEach(field=>field.classList.toggle('hidden',!withoutCard));document.querySelectorAll('[data-show=residence-permit-holder]').forEach(field=>field.classList.toggle('hidden',!titleHolder));if(titleSituation){if(!titleHolder)titleSituation.value='';titleSituation.disabled=!titleHolder;titleSituation.required=titleHolder}document.querySelectorAll('[data-show=cnaps-account]').forEach(field=>field.classList.toggle('hidden',!withoutCard||!hasCnapsAccount));document.querySelector('[data-show=desp]').classList.toggle('hidden',f!=='DESP');
	  };
	  conditional();
	  const regulatorySection=document.querySelector('[data-show=reglementaire]');if(regulatorySection)regulatorySection.addEventListener('toggle',()=>{if(regulatorySection.open)loadReglementaireOnce()});
  refreshContactSessionFields(form,c,String(c.lieu||'').trim(),String(c.dates_formation||'').trim(),true);
  if(C.external_meta)window.CRMExternalMeta.captureForm(form);
  const autofillCnapsUsername=()=>{if(form.compte_cnaps?.value==='OUI'&&cnapsUsername&&!cnapsUsername.value.trim()&&form.mail.value.trim()){cnapsUsername.value=form.mail.value.trim();cnapsUsername.dispatchEvent(new Event('input',{bubbles:true}))}};
  const headerContactEditor=document.querySelector('.contact-header-editor');
  const headerPhoneInput=headerContactEditor?.querySelector('[name=telephone]');
  if(headerPhoneInput)headerPhoneInput.addEventListener('blur',()=>{headerPhoneInput.value=formatContactPhone(headerPhoneInput.value)});
  form.addEventListener('input',autofillCnapsUsername);
  headerContactEditor?.addEventListener('input',autofillCnapsUsername);
  const handleContactInput=e=>{if(e.target.matches('[data-whatsapp-contact]'))return;const saveRevision=++contactSaveRevision;conditional();if(e.target.name==='carte_pro'){c.carte_pro=form.carte_pro.value;if(c.carte_pro==='NON'&&regulatorySection?.open)loadReglementaireOnce()}const previousDefault=crmSalePriceFor(c.formation,c.desp_type,c.dates_formation,c.ssiap_formule);
  if(['formation','desp_type'].includes(e.target.name)){c.formation=form.formation.value;c.desp_type=form.desp_type.value;}
  updateContactSessionFields(form,c,e.target.name);
  if(['formation','desp_type','dates_formation'].includes(e.target.name)&&form.prix_vente&&!c.converted_at&&c.statut!=='Converti'){
   const nextDefault=crmSalePriceFor(c.formation,c.desp_type,form.dates_formation?.value,c.ssiap_formule);
   const entered=form.prix_vente.value.trim();
   if(nextDefault!==null&&(!entered||Number(entered.replace(',','.'))===previousDefault))form.prix_vente.value=String(nextDefault);
  }
  if(['lieu','dates_formation'].includes(e.target.name))c.lieu=form.lieu.value;
  saveState.textContent='Enregistrement…';clearTimeout(timer);timer=setTimeout(async()=>{try{const previousSecondary=c.statut_secondaire||'',payload=contactFormPayload(form);if(payload.statut_demande_financement_ft===String(c.statut_demande_financement_ft||''))delete payload.statut_demande_financement_ft;const updated=await api(`/api/crm/contacts/${c.id}`,{method:'PATCH',body:JSON.stringify(payload)});if(!contactSaveIsCurrent(saveRevision,contactSaveRevision))return;Object.assign(c,updated);mergeContactInStore(c.id,updated);renderSavedCnapsCardValidity();renderActivityFeed();if((c.statut_secondaire||'')!==previousSecondary){showContact(c.id);toast('Deuxième timeline mise à jour automatiquement');return}form.prenom.value=c.prenom;form.nom.value=c.nom;form.telephone.value=formatContactPhone(c.telephone);form.mail.value=c.mail;document.querySelector('.contact-head>.avatar').textContent=initials(c);document.querySelector('.contact-header-title').textContent=`Fiche de ${displayName(c)}`;const journeyLabel=document.querySelector('.contact-journey-label');journeyLabel.textContent=contactJourney(c);journeyLabel.className=`contact-journey-label ${contactFormationTone(c)}`;window.CRMDocumentTitle.applyContact(c,C.section,C.page_label);saveState.textContent='✓ Enregistré';renderIntegrationScore(c);const savedRemainder=form.querySelector('[name=reste_a_charge_perso]:checked');if(!c.reste_a_charge_perso&&savedRemainder)savedRemainder.checked=false;conditional();if(['cpf','financement_ft','statut_demande_financement_ft'].includes(e.target.name))refreshFundingBadges(c);if(['mail','telephone'].includes(e.target.name))scheduleContactIntegrations(c)}catch(e){if(!contactSaveIsCurrent(saveRevision,contactSaveRevision))return;saveState.textContent='Erreur';toast(e.message,true)}},550)};
  form.oninput=handleContactInput;
  if(headerContactEditor)headerContactEditor.oninput=handleContactInput;
  autofillCnapsUsername();
  document.querySelectorAll('[data-primary-step]').forEach(b=>b.onclick=async()=>{if(b.dataset.primaryStep==='A relancer')return relaunchModal(c);if(b.dataset.primaryStep==='Converti')return convertContact(c);const next=b.dataset.primaryStep;if(next===c.statut)return;statusSaveControls().forEach(step=>step.disabled=true);beginStatusSave('Enregistrement du statut…');try{const updated=await api(`/api/crm/contacts/${c.id}`,{method:'PATCH',body:JSON.stringify({statut:next})});Object.assign(c,updated);mergeContactInStore(c.id,updated);renderActivityFeed();renderContactPrimaryStatus(c);finishStatusSave('Statut enregistré')}catch(e){finishStatusSave(e.message,true)}finally{statusSaveControls().forEach(step=>step.disabled=false)}});
  const saveSecondaryStatus=async next=>{statusSaveControls().forEach(button=>button.disabled=true);beginStatusSave(next?'Enregistrement du deuxième statut…':'Suppression de la deuxième timeline…');try{const updated=await api(`/api/crm/contacts/${c.id}`,{method:'PATCH',body:JSON.stringify({statut_secondaire:next})});Object.assign(c,updated);mergeContactInStore(c.id,updated);showContact(c.id);finishStatusSave(next?'Deuxième statut enregistré':'Deuxième timeline retirée')}catch(e){statusSaveControls().forEach(button=>button.disabled=false);finishStatusSave(e.message,true)}};
  const bindSecondaryTimeline=()=>{document.querySelectorAll('[data-secondary-step]').forEach(button=>button.onclick=()=>saveSecondaryStatus(button.dataset.secondaryStep));const removeSecondary=document.querySelector('#removeSecondaryTimeline');if(removeSecondary)removeSecondary.onclick=()=>c.statut_secondaire?saveSecondaryStatus(''):showContact(c.id)};
  bindSecondaryTimeline();
  const addSecondary=document.querySelector('#addSecondaryTimeline');
  if(addSecondary)addSecondary.onclick=()=>{addSecondary.closest('.timeline-row').insertAdjacentHTML('afterend',secondaryTimelineRow(''));addSecondary.remove();bindSecondaryTimeline()};
  actionsBtn.onclick=e=>{e.stopPropagation();actionsMenu.classList.toggle('open');actionsBtn.setAttribute('aria-expanded',actionsMenu.classList.contains('open'))};
  document.onclick=e=>{if(!e.target.closest('.contact-actions'))document.getElementById('actionsMenu')?.classList.remove('open')};
  calendarBtn.onclick=()=>calendlyModal(c);
  callBtn.onclick=()=>callModal(c);
  mailBtn.onclick=()=>messageModal(c,'email');
  smsBtn.onclick=()=>messageModal(c,'sms');
  const quickReminderButton=document.querySelector('#quickReminderBtn');
  quickReminderButton.onclick=async()=>{if(quickReminderButton.disabled)return;quickReminderButton.disabled=true;quickReminderButton.setAttribute('aria-busy','true');const label=quickReminderButton.querySelector('span');label.textContent='Envoi…';try{const updated=await api(`/api/crm/contacts/${c.id}/quick-reminder`,{method:'POST',body:'{}'});Object.assign(c,updated);mergeContactInStore(c.id,updated);await showContact(c.id,initialTab);toast('SMS « Rappel dans 5min » envoyé')}catch(e){toast(e.message,true);quickReminderButton.disabled=false;quickReminderButton.removeAttribute('aria-busy');label.textContent='Rappel 5min'}};
  reminderBtn.onclick=()=>relaunchModal(c);
  document.querySelector('#manualNextActionBtn')?.addEventListener('click',()=>manualNextActionModal(c));
  convertBtn.onclick=()=>convertContact(c);
  deleteBtn.onclick=async()=>{if(!confirm(`Supprimer définitivement la fiche de ${displayName(c)} ?`))return;deleteBtn.disabled=true;try{await api(`/api/crm/contacts/${c.id}`,{method:'DELETE'});contacts=contacts.filter(item=>item.id!==c.id);history.pushState({},'',`/crm/contacts`);render();toast('Fiche supprimée')}catch(e){deleteBtn.disabled=false;toast(e.message,true)}};
  syncCalendlyBtn.onclick=()=>loadCalendlyAppointments(c,true);
  document.querySelectorAll('[data-preview],[data-preview-id]').forEach(a=>{if(!a.closest('#activityFeed'))a.onclick=()=>openActivityPreview(c,a)});
  loadCalendlyAppointments(c);
  if(window.CRMWorkspace)CRMWorkspace.bindContactActions(c,workspaceContext());
  // Le suivi réglementaire reste différé jusqu'à l'ouverture de sa section/onglet.
}
const cnapsValue=(data,...keys)=>{for(const key of keys)if(data?.[key]!==undefined&&data[key]!==null)return data[key];return ''};
const cnapsTone=value=>{const s=String(value||'').trim().toUpperCase();if(['ACCEPTÉ','ACCEPTE','CARTE PROFESSIONNELLE OK','ACTIF'].includes(s))return'green';if(['TRANSMIS','ENREGISTRÉ','ENREGISTRE','EN INSTRUCTION'].includes(s))return'blue';if(['REFUSÉ','REFUSE','INACTIF'].includes(s))return'red';return'amber'};
const cnapsDate=value=>{if(!value)return'—';const date=new Date(value);return Number.isNaN(date.getTime())?'—':new Intl.DateTimeFormat('fr-FR',{dateStyle:'medium'}).format(date)};
const cnapsCardTitleTone=title=>{const status=String(title?.status||'').trim().toUpperCase(),expiration=String(title?.expires_at||'').trim(),expired=expiration&&Date.parse(`${expiration}T23:59:59`)<Date.now();return status==='ACTIF'&&!expired?'is-active':status==='INACTIF'||expired?'is-inactive':'is-unknown'};
function cnapsCardValidityMarkup(data){const titles=Array.isArray(data?.titles)?data.titles:[];if(!titles.length)return'<div class="cnaps-card-validity-empty"><b>Aucun titre CNAPS trouvé</b><span>Aucun titre ne correspond à ce nom et à ce NUB.</span></div>';const chips=titles.map(title=>{const display=title.display_status||[title.code,title.status].filter(Boolean).join(' ')||'Titre CNAPS',expiration=title.expires_at?`<small>Expire le ${esc(cnapsDate(title.expires_at))}</small>`:'';return`<span class="cnaps-card-validity-chip ${cnapsCardTitleTone(title)}" title="${esc(title.label||display)}"><b>${esc(display)}</b>${expiration}</span>`}).join('');return`<div class="cnaps-card-validity-titles">${chips}</div><small class="cnaps-card-validity-checked">Vérifié ${esc(relativeSync(data.checked_at))}</small>`}
function safeAdminUrl(value){try{const url=new URL(String(value||''));return ['http:','https:'].includes(url.protocol)?url.href:''}catch(_){return''}}
function bindSharedRefresh(c){document.querySelectorAll('#cnapsRefresh,#vaeRefresh').forEach(button=>button.onclick=()=>loadReglementaire(c,true))}
function cnapsPanelHeader(actions=''){return `<div class="cnaps-head"><div class="cnaps-head-title"><span class="cnaps-head-icon" aria-hidden="true">${crmIcon('activity')}</span><div><span class="cnaps-eyebrow">GESTION STAGIAIRES</span><h4>Suivi du dossier CNAPS</h4><small>Données synchronisées en lecture seule</small></div></div>${actions?`<div class="cnaps-actions">${actions}</div>`:''}</div>`}
function cnapsErrorState(title,message){return `<div class="cnaps-empty-state cnaps-error"><span aria-hidden="true">!</span><div><b>${esc(title)}</b><p>${esc(message)}</p></div></div>`}
function cnapsStatusDay(value){
 const match=/^(\d{4})-(\d{2})-(\d{2})$/.exec(value||'');
 if(!match)return 'Date non renseignée';
 const date=new Date(value+'T12:00:00Z');
 return Number.isFinite(date.getTime()) && date.toISOString().slice(0,10)===value
  ? `${match[3]}/${match[2]}/${match[1]}` : 'Date non renseignée';
}
function cnapsReviewMarkup(review){
 if(!review || !Array.isArray(review.status_history) || !Array.isArray(review.documents)){
  return '<p class="cnaps-review">L’historique et le contrôle des pièces sont indisponibles.</p>';
 }
 const history=review.status_history.map(event=>`<li><span>${esc(event.status)}</span><time>${cnapsStatusDay(event.date)}</time></li>`).join('');
 const labels={conforme:'Conforme',non_conforme:'Non conforme',pending:'À vérifier',
  notified_expected:'Non conforme · remplacement attendu',missing:'Manquante'};
 const pieces=review.documents;
 const received=pieces.filter(doc=>doc.status!=='missing').length;
 const conform=pieces.filter(doc=>doc.status==='conforme').length;
 const missing=pieces.length-received;
 let summary='Aucune pièce reçue';
 if(received)summary=conform===pieces.length?'Toutes les pièces reçues sont conformes':`${conform} / ${received} pièces reçues conformes`;
 if(missing)summary+=` · ${missing} pièce${missing>1?'s manquantes':' manquante'}`;
 const rows=pieces.map(doc=>`<li><span>${esc(doc.label)}</span><strong>${esc(labels[doc.status]||'État non renseigné')}</strong></li>`).join('');
 return `<section class="cnaps-review"><h5>Historique des statuts</h5>${history?`<ol>${history}</ol>`:'<p>Aucun changement de statut daté dans le dossier CNAPS.</p>'}
  <h5>Contrôle des pièces</h5><p>${esc(summary)}</p>${rows?`<ul>${rows}</ul>`:''}</section>`;
}
function renderReglementaire(c,data){
 const box=document.querySelector('#cnapsPanel');
 if(!box||!needsCnapsTracking(c))return;
 if(data.found===false){
  const message='Aucun dossier CNAPS correspondant à ce nom et ce prénom n’a été trouvé dans le suivi CNAPS.';
  box.innerHTML=`${cnapsPanelHeader('<button type="button" class="btn" id="cnapsRefresh">Actualiser</button>')}${cnapsErrorState('Aucun dossier CNAPS retrouvé',message)}`;
  bindSharedRefresh(c);
  return;
 }
 const cnaps=data.cnaps||data,
  status=cnapsValue(cnaps,'cnaps_status','statut_cnaps','status','statut')||'INCONNU',
  history=cnaps.review?.status_history, latest=Array.isArray(history)?history.at(-1):null,
  statusDay=latest && latest.status===status?cnapsStatusDay(latest.date):'Date non renseignée',
  cardPro=data.card_pro||{},
  titles=cnapsValue(cardPro,'titles','titres')||cnapsValue(cnaps,'titles','titres','professional_titles')||[],
  checked=cnapsValue(cnaps,'last_checked_at','last_verification_at','date_derniere_verification','checked_at'),
  nub=cnapsValue(data,'nub')||cnapsValue(cnaps,'nub'),
  inscription=cnapsValue(data,'inscription')||cnapsValue(data.trainee||{},'inscription'),
  url=safeAdminUrl(cnapsValue(data,'source_url','trainee_admin_url','trainee_url','stagiaire_url','fiche_url','url')),
  actions=`<button type="button" class="btn" id="cnapsRefresh">Actualiser</button>${url?`<a class="btn blue" href="${esc(url)}" target="_blank" rel="noopener noreferrer">Ouvrir la fiche stagiaire</a>`:''}`,
  titlesMarkup=titles.length?`<section class="cnaps-titles-section"><div class="cnaps-titles-header"><div><span>TITRES ET AUTORISATIONS</span><h5>${titles.length} titre${titles.length>1?'s':''} retrouvé${titles.length>1?'s':''}</h5></div></div><div class="cnaps-titles">${titles.map(title=>{const name=cnapsValue(title,'type','title','titre','name')||'Titre CNAPS',state=cnapsValue(title,'state','status','etat')||'INCONNU',expiry=cnapsValue(title,'expires_at','expiration_date','date_expiration','valid_until');return`<article><div><strong>${esc(name)}</strong><b class="cnaps-badge ${cnapsTone(state)}">${esc(state)}</b></div><p>Expiration : ${cnapsDate(expiry)}</p>${title.expires_before_training===true?'<p class="cnaps-warning">Expiration avant la formation</p>':''}</article>`}).join('')}</div></section>`:'<div class="cnaps-empty cnaps-muted">Aucun titre CNAPS retourné.</div>';
 box.innerHTML=`${cnapsPanelHeader(actions)}<div class="cnaps-overview"><article class="cnaps-summary cnaps-summary-status"><span>Statut CNAPS</span><b class="cnaps-badge ${cnapsTone(status)}">${esc(status)}</b><small>${statusDay}</small></article><article class="cnaps-summary"><span>NUB</span><b>${esc(nub||'Non renseigné')}</b></article><article class="cnaps-summary"><span>Inscription</span><b>${esc(inscription||'Non renseignée')}</b></article></div>${cnapsReviewMarkup(cnaps.review)}${titlesMarkup}<div class="cnaps-footer"><p class="cnaps-checked">Dernière vérification : ${checked?fmt(checked):'Non disponible'}</p></div>${cnaps.nub_missing===true||cnaps.nub_present===false?'<p class="cnaps-notice">NUB absent : la vérification CNAPS est impossible.</p>':''}${cnaps.cnaps_unavailable===true?'<p class="cnaps-notice">Annuaire CNAPS indisponible lors de la dernière vérification.</p>':''}`;
 bindSharedRefresh(c);
}
const vaeDates={livret_1_received_at:'Livret 1 reçu',livret_1_validated_at:'Livret 1 validé',livret_1_transmitted_scotia_at:'Livret 1 transmis à Scotia',livret_2_received_at:'Livret 2 reçu',livret_2_validated_at:'Livret 2 validé',livret_2_transmitted_scotia_at:'Livret 2 transmis à Scotia',diploma_obtained_at:'Diplôme obtenu'};
const vaeScotiaTones=new Set(['neutral','info','success','warning','danger']);
function vaeScotiaTone(value){const tone=String(value||'').trim().toLowerCase();return vaeScotiaTones.has(tone)?`vae-scotia-tone-${tone}`:'vae-scotia-tone-neutral'}
function parseVaeDate(value){try{if(value===null||value===undefined||String(value).trim()==='')return null;const text=String(value).trim(),french=text.match(/^(\d{1,2})\/(\d{1,2})\/(\d{4})(?:\s+(?:à\s*)?(\d{1,2})(?:h|:)(\d{2}))?$/i),isoDate=text.match(/^(\d{4})-(\d{2})-(\d{2})$/);let date,hasTime=false,parts;if(french){parts={day:Number(french[1]),month:Number(french[2]),year:Number(french[3]),hour:Number(french[4]||0),minute:Number(french[5]||0)};hasTime=french[4]!==undefined;date=new Date(parts.year,parts.month-1,parts.day,parts.hour,parts.minute)}else if(isoDate){parts={year:Number(isoDate[1]),month:Number(isoDate[2]),day:Number(isoDate[3]),hour:0,minute:0};date=new Date(parts.year,parts.month-1,parts.day)}else{date=new Date(text);hasTime=/[T ]\d{2}:\d{2}/.test(text)}if(Number.isNaN(date.getTime()))return null;if(parts&&(date.getFullYear()!==parts.year||date.getMonth()!==parts.month-1||date.getDate()!==parts.day||date.getHours()!==parts.hour||date.getMinutes()!==parts.minute))return null;return{date,hasTime}}catch(_){return null}}
function formatVaeDate(value){try{const parsed=parseVaeDate(value);if(!parsed)return'Date non disponible';const options=parsed.hasTime?{dateStyle:'medium',timeStyle:'short'}:{dateStyle:'medium'};return new Intl.DateTimeFormat('fr-FR',options).format(parsed.date)}catch(_){return'Date non disponible'}}
function renderVaeTracking(c,vae){const box=document.querySelector('#vaeTrackingPanel');if(!box)return;if(!vae||vae.applicable===false){box.className='card vae-card vae-empty';box.innerHTML=vaeShell('<div class="vae-state">Le stagiaire lié n’est pas rattaché à une session DIRIGEANT VAE dans Gestion Stagiaires.</div>');bindSharedRefresh(c);return}const progress=Math.min(100,Math.max(0,Number(vae.progress_percent)||0)),result=vae.final_result||{},success=vae.is_success===true||String(result.code||vae.status_code||'').toLowerCase()==='certified',tone=success?'success':vae.is_blocked===true?'blocked':vae.is_terminal===true?'failed':'normal',dossier=vae.dossier||{},scotia=vae.scotia||{},actionDates=vae.action_dates||{},openUrl=safeAdminUrl(dossier.found===true?dossier.admin_url:vae.trainee_admin_url),dates=Object.entries(vaeDates).filter(([key])=>actionDates[key]).map(([key,label])=>`<li><span>${esc(label)}</span><time>${esc(formatVaeDate(actionDates[key]))}</time></li>`).join(''),jury=vae.jury||{};const content=`<div class="vae-main"><span class="vae-badge ${tone}">${esc(vae.status_label||'Statut non renseigné')}</span><strong>${progress} %</strong></div><div class="vae-progress" aria-label="Étape atteinte : ${progress} %"><i style="width:${progress}%"></i></div>${vae.next_action?.label?`<div class="vae-fact"><small>Prochaine action</small><b>${esc(vae.next_action.label)}</b></div>`:''}${vae.recevabilite?.status_label?`<div class="vae-fact"><small>Recevabilité</small><b>${esc(vae.recevabilite.status_label)}${vae.recevabilite.attestation_available===true?' · Attestation disponible':''}</b></div>`:''}${jury.scheduled===true&&jury.date?`<div class="vae-fact"><small>Jury</small><b>${esc(formatVaeDate(jury.date))}${jury.location?` · ${esc(jury.location)}`:''}</b></div>`:''}${result.label?`<div class="vae-result ${success?'success':''}">${success?'Diplôme obtenu':esc(result.label)}${result.diploma_obtained_at?` · ${esc(formatVaeDate(result.diploma_obtained_at))}`:''}</div>`:''}${vae.complements?.requested===true?'<div class="vae-warning">Des compléments sont demandés</div>':''}${dossier.found===false?'<div class="vae-state absent">Aucun dossier VAE administratif n’a encore été créé.</div>':`${dossier.status_label?`<div class="vae-fact"><small>Dossier VAE</small><b>${esc(dossier.status_label)}</b>${dossier.updated_at?`<time>Mis à jour ${esc(formatVaeDate(dossier.updated_at))}</time>`:''}</div>`:''}`}<div class="vae-scotia-fact"><small>Statut SCOTIA</small><span class="vae-scotia-badge ${vaeScotiaTone(scotia.status_tone)}">${esc(scotia.status_label||'—')}</span></div><div class="vae-scotia-fact vae-scotia-comment"><small>Commentaire SCOTIA</small><p>${esc(scotia.comment||'—')}</p></div>${dossier.multiple_dossiers===true?`<div class="vae-warning multiple">Plusieurs dossiers VAE sont liés${Number(dossier.dossier_count)>1?` (${Number(dossier.dossier_count)})`:''}.</div>`:''}${dates?`<ul class="vae-dates">${dates}</ul>`:''}${vae.updated_at?`<p class="vae-updated">Dernière mise à jour : ${esc(formatVaeDate(vae.updated_at))}</p>`:''}<div class="vae-actions">${openUrl?`<a class="btn blue" href="${esc(openUrl)}" target="_blank" rel="noopener noreferrer">Ouvrir dans Gestion Stagiaires</a>`:''}</div>`;box.className=`card vae-card vae-${tone}`;box.innerHTML=vaeShell(content);bindSharedRefresh(c)}
function vaeShell(content){return `<div class="vae-head"><div><h2>Suivi du dossier VAE</h2><small>Données Gestion Stagiaires en lecture seule</small></div></div><div class="vae-body">${content}</div>`}
function renderGestionError(c,status,reason){const reasonMessages={cnaps_not_found:'Aucun dossier CNAPS correspondant à ce nom et ce prénom n’a été trouvé dans le suivi CNAPS.',trainee_not_found:'Aucun stagiaire correspondant exactement à cette piste n’a été trouvé dans Gestion Stagiaires. Vérifiez son adresse e-mail et son numéro de téléphone.',conflicting_matches:'L’adresse e-mail et le téléphone correspondent à deux stagiaires différents dans Gestion Stagiaires. Le rattachement doit être vérifié manuellement.',ambiguous_match:'Plusieurs stagiaires correspondent à cette piste. Le rattachement doit être vérifié manuellement dans Gestion Stagiaires.',identity_mismatch:'L’adresse e-mail ou le téléphone a été retrouvé, mais le nom ou le prénom ne correspond pas. Vérifiez l’identité du stagiaire.',crm_contact_id_already_used:'Cette piste CRM est déjà rattachée à un autre stagiaire dans Gestion Stagiaires.',trainee_already_linked:'Le stagiaire retrouvé est déjà rattaché à une autre piste CRM.',insufficient_identity:'Le rattachement automatique nécessite le nom, le prénom et au moins une adresse e-mail ou un téléphone.'},messages={401:'L’intégration Gestion Stagiaires n’est pas correctement configurée.',404:'Cette piste n’est pas encore reliée à un stagiaire dans Gestion Stagiaires.',409:'Le rattachement doit être vérifié dans Gestion Stagiaires.'},message=reasonMessages[reason]||messages[status]||'Gestion Stagiaires est momentanément indisponible.',vae=document.querySelector('#vaeTrackingPanel'),cnaps=document.querySelector('#cnapsPanel');if(vae){vae.className=`card vae-card ${status===404?'vae-unlinked':status===409?'vae-multiple':'vae-error'}`;vae.innerHTML=vaeShell(`<div class="sync-unavailable"><b>Actualisation temporairement indisponible</b><p>${message}</p><small>Les dernières données connues restent affichées lorsqu’elles sont disponibles. Nouvelle tentative automatique en cours.</small></div>`)}if(cnaps&&needsCnapsTracking(c))cnaps.innerHTML=`${cnapsPanelHeader('<button type="button" class="btn" id="cnapsRefresh">Actualiser</button>')}${cnapsErrorState('Suivi temporairement indisponible',message)}`;bindSharedRefresh(c)}
const reglementaireRequests=new Map();
function renderVaeDisplayError(c){const box=document.querySelector('#vaeTrackingPanel');if(!box)return;box.className='card vae-card vae-error';box.innerHTML=vaeShell('<div class="vae-state">Les informations ont bien été reçues de Gestion Stagiaires, mais leur affichage a rencontré une erreur.</div><div class="vae-actions"><button type="button" class="btn" id="vaeRefresh">Actualiser</button></div>');bindSharedRefresh(c)}
function logDisplayError(label,error){console.error(label,{name:error?.name||'Error',message:error?.message||'Erreur inconnue'})}
async function loadReglementaire(c,force=false){if(C.external_meta)return;if(!needsCnapsTracking(c)&&!isDespVae(c))return;const current=reglementaireRequests.get(c.id);if(current&&!force)return current;document.querySelector('#cnapsPanel')?.classList.add('loading');if(document.querySelector('#vaeTrackingPanel'))document.querySelector('#vaeTrackingPanel').innerHTML=vaeShell('<div class="vae-state">Récupération du suivi VAE…</div>');const requestPromise=(async()=>{let data;try{data=await api(`/api/crm/contacts/${encodeURIComponent(c.id)}/reglementaire${force?'?refresh=1':''}`)}catch(error){if(new URLSearchParams(location.search).get('fiche')===c.id)renderGestionError(c,error.status,error.reason);return}if(new URLSearchParams(location.search).get('fiche')!==c.id)return;if(data.integration_score){c.integration_score=data.integration_score;const storedContact=contacts.find(item=>item.id===c.id);if(storedContact)storedContact.integration_score=data.integration_score;renderIntegrationScore(c);document.querySelectorAll(`tr[data-id="${CSS.escape(c.id)}"] td:nth-child(3)`).forEach(cell=>cell.innerHTML=scoreBadge(c))}if(needsCnapsTracking(c)){try{renderReglementaire(c,data)}catch(error){logDisplayError('Erreur de rendu du suivi CNAPS',error)}}if(isDespVae(c)){try{renderVaeTracking(c,data.vae)}catch(error){logDisplayError('Erreur de rendu du suivi VAE',error);renderVaeDisplayError(c)}}})().finally(()=>{if(reglementaireRequests.get(c.id)===requestPromise)reglementaireRequests.delete(c.id);if(new URLSearchParams(location.search).get('fiche')===c.id)document.querySelector('#cnapsPanel')?.classList.remove('loading')});reglementaireRequests.set(c.id,requestPromise);return requestPromise}
const wedofLabels={notProcessed:'Non traité',validated:'Validé',waitingAcceptation:'En attente d’acceptation du financeur',accepted:'Accepté',inTraining:'En formation',inProgress:'En cours',terminated:'Sortie de formation',completed:'Terminé',serviceDoneDeclared:'Service fait déclaré',serviceDoneValidated:'Service fait validé',notBillable:'Non facturable',toBill:'À facturer',billed:'Facturé',paid:'Payé',pending:'En attente',approved:'Approuvé',cancelled:'Annulé',canceled:'Annulé',refused:'Refusé',rejected:'Refusé',rejectedWithoutTitulaireSuite:'Refusé sans suite par le titulaire',unknown:'Inconnu',notApplicable:'Non applicable',notConcerned:'Non concerné',missing:'Manquant',noShow:'Absent',present:'Présent',absent:'Absent',cpf:'CPF',presentiel:'Présentiel',faceToFace:'Présentiel',onSite:'Sur site',remote:'À distance',email:'E-mail',phone:'Téléphone',refusedByAttendee:'Refusé par le participant',rejectedByAttendee:'Refusé par le participant',attendeeRefused:'Refusé par le participant',cancelledByAttendee:'Annulé par le participant',canceledByAttendee:'Annulé par le participant',attendeeCancelled:'Annulé par le participant',abandonedByAttendee:'Abandonné par le participant',refusedByTrainingOrganization:'Refusé par l’organisme de formation',rejectedByTrainingOrganization:'Refusé par l’organisme de formation',cancelledByTrainingOrganization:'Annulé par l’organisme de formation',canceledByTrainingOrganization:'Annulé par l’organisme de formation',refusedByOrganism:'Refusé par l’organisme de formation',rejectedByOrganism:'Refusé par l’organisme de formation',cancelledByOrganism:'Annulé par l’organisme de formation',canceledByOrganism:'Annulé par l’organisme de formation',attendeeState:'Statut du participant',billingState:'Statut de facturation',controlState:'Statut du contrôle',accessModality:'Modalité d’accès',type:'Type',cancellationRisk:'Risque d’annulation',completionRate:'Taux de réalisation',expectedCompletionRate:'Taux de réalisation attendu',pdpState:'État du PDP',pdpConcerned:'PDP concerné',pdpMissingData:'Données PDP manquantes',lastUpdate:'Dernière mise à jour',notes:'Notes',description:'Description',notProcessedDate:'Dossier non traité',validatedDate:'Dossier validé',waitingAcceptationDate:'Début de l’instruction du financeur',acceptedDate:'Dossier accepté',inTrainingDate:'Entrée en formation',terminatedDate:'Sortie de formation',serviceDoneDeclaredDate:'Service fait déclaré',serviceDoneValidatedDate:'Service fait validé',cancelledDate:'Dossier annulé',canceledDate:'Dossier annulé',refusedDate:'Dossier refusé',createdOn:'Création',updatedOn:'Mise à jour'};
const wedofLabelKey=v=>String(v??'').normalize('NFD').replace(/[\u0300-\u036f]/g,'').toLowerCase().replace(/[^a-z0-9]/g,'');
const wedofLabelsByCode=Object.fromEntries(Object.entries(wedofLabels).map(([code,label])=>[wedofLabelKey(code),label]));
const wedofLabel=v=>{const raw=String(v??'—').trim();return wedofLabels[raw]||wedofLabelsByCode[wedofLabelKey(raw)]||raw.replace(/([a-z])([A-Z])/g,'$1 $2').replace(/^./,x=>x.toUpperCase())};
const wedofGet=(o,...paths)=>{for(const path of paths){let v=o;for(const key of path.split('.'))v=v?.[key];if(v!==undefined&&v!==null&&v!=='')return v}return''};
const wedofDate=v=>{if(!v)return'—';const d=new Date(v);return Number.isNaN(d.valueOf())?String(v):new Intl.DateTimeFormat('fr-FR',{timeZone:'Europe/Paris',dateStyle:'medium',timeStyle:String(v).includes('T')?'short':undefined}).format(d)};
function edofNumber(value){
  if(typeof value!=='string'&&typeof value!=='number')return null;
  const text=String(value).trim().replace(/[ \u00a0\u202f]/g,'').replace(',','.');
  if(!/^\d+(?:\.\d+)?$/.test(text))return null;
  const n=Number(text);
  return Number.isFinite(n)?n:null;
}
const wedofMoney=v=>edofNumber(v)===null?'Non renseigné':new Intl.NumberFormat('fr-FR',{style:'currency',currency:'EUR'}).format(edofNumber(v));
const wedofNormalizeCode=v=>String(v??'').normalize('NFD').replace(/[\u0300-\u036f]/g,'').toLowerCase().replace(/[^a-z0-9]/g,'');
const wedofState=p=>wedofGet(p,'state','status','registrationState');
const wedofHistoryCodes=p=>{const history=wedofGet(p,'history','stateHistory','events')||{},values=[],present=value=>value!==undefined&&value!==null&&value!==''&&value!==false&&(!Array.isArray(value)||value.length>0)&&(typeof value!=='object'||Array.isArray(value)||Object.keys(value).length>0);const visit=value=>{if(Array.isArray(value))value.forEach(visit);else if(value&&typeof value==='object')Object.entries(value).forEach(([key,nested])=>{if(!present(nested))return;values.push(key);visit(nested)});else if(present(value))values.push(value)};visit(history);return values.map(wedofNormalizeCode)};
function contactExcludesFranceTravail(c={}){
 const normalize=value=>String(value||'').normalize('NFD').replace(/[\u0300-\u036f]/g,'').toLowerCase().replace(/[^a-z0-9]/g,''),secondary=normalize(c.statut_secondaire);
 return secondary.startsWith('c2p')||['transitionpro','defmob'].includes(secondary)||normalize(c.financement_ft)==='non';
}
function wedofFtSolicitationDecisions(p){
 const decisions=[];
 const visit=(value,funder='',submitted='')=>{
  if(Array.isArray(value)){value.forEach(item=>visit(item,funder,submitted));return}
  if(!value||typeof value!=='object')return;
  if(Object.hasOwn(value,'fundingType')){
   let type=value.fundingType;
   if(type&&typeof type==='object')type=['code','id','name','label'].map(key=>type[key]).find(item=>item!==undefined&&item!==null);
   funder=wedofNormalizeCode(type);
  }
  submitted=value.submissionDate||submitted;
  const status=['status','state','result'].map(key=>value[key]).find(item=>typeof item==='string'||typeof item==='number');
  if(status&&['9','poleemploi','francetravail'].includes(funder))decisions.push({status:wedofNormalizeCode(status),submitted:Date.parse(submitted)||0,returned:Date.parse(value.returnDate)||0});
  Object.entries(value).forEach(([key,nested])=>{if(key!=='fundingType'&&nested&&typeof nested==='object')visit(nested,funder,submitted)});
 };
 visit(wedofGet(p,'trainingActionInfo.solicitations'));
 return decisions;
}
const wedofSolicitationStatusCodes=p=>wedofFtSolicitationDecisions(p).map(item=>item.status);
const wedofFranceTravailLabels={
 en_cours_instruction:'En cours d’instruction',
 acceptee:'Accepté',
 refusee:'Refusé',
 annulee:'Annulé',
};
function wedofFranceTravailStatus(p){
 // Only the native directory provides the complete FT list. A cached
 // solicitation can outlive a dossier's departure from that list.
 const listed=p?.provider==='integrale_edof'&&p.externalId&&ftPendingFolders!==null;
 if(listed&&ftPendingIds.has(String(p.externalId)))return'en_cours_instruction';
 const decisions=wedofFtSolicitationDecisions(p).sort((a,b)=>b.submitted-a.submitted||b.returned-a.returned),latest=decisions[0];
 if(!latest||decisions.some(item=>item.status!==latest.status&&((item.submitted===latest.submitted&&item.returned===latest.returned)||(!item.submitted&&!item.returned))))return'';
 const status={refused:'refusee',rejected:'refusee',refuse:'refusee',accepted:'acceptee',approved:'acceptee',cancelled:'annulee',canceled:'annulee',pending:'en_cours_instruction',submitted:'en_cours_instruction',waiting:'en_cours_instruction',inprogress:'en_cours_instruction',waitingacceptation:'en_cours_instruction'}[latest.status]||'';
 return listed&&status==='en_cours_instruction'?'':status;
}
const wedofHasExplicitSolicitationRefusal=p=>wedofFranceTravailStatus(p)==='refusee';
function wedofMainStatusLabel(p){const ftStatus=wedofFranceTravailStatus(p),state=wedofState(p);if(ftStatus==='en_cours_instruction')return'En cours d’instruction France Travail';if(wedofNormalizeCode(state)==='validated')return'En attente d’acceptation du candidat';return wedofLabel(state)}
function wedofFolderDate(resource){
 if(resource.folder_date)return resource.folder_date;
 const p=resource.payload||{};
 for(const [source,value] of [['filed',p.edofFiledAt],['created',wedofGet(p,'createdAt','createdOn','dateCreated','creationDate')],['updated',resource.remote_date||p.updatedAt],['synced',resource.synced_at]]){
  if(value&&Number.isFinite(Date.parse(value)))return{source,value};
 }
 return{source:'',value:''};
}
function wedofOrderedResources(resources=[]){
 // The contact API already orders every folder and marks the first one.
 if(resources.length<2||resources[0]?.is_latest===true)return resources;
 const businessDate=date=>Boolean(date.source&&date.source!=='synced');
 const timestamp=date=>date.value?Date.parse(date.value):Number.NEGATIVE_INFINITY;
 return [...resources].sort((a,b)=>{
  if((a.is_latest===true)!==(b.is_latest===true))return a.is_latest===true?-1:1;
  const left=wedofFolderDate(a),right=wedofFolderDate(b);
  return Number(businessDate(right))-Number(businessDate(left))
   ||timestamp(right)-timestamp(left)
   ||String(b.stable_id||'').localeCompare(String(a.stable_id||''),undefined,{numeric:true});
 });
}
function wedofLatestResource(resources=[]){return wedofOrderedResources(resources)[0]||null}
const wedofCpfBadgeStates=new Set(['validated','waitingacceptation','accepted','intraining','terminated','servicedonedeclared','servicedonevalidated','tobill','billed','paid']);
function wedofFundingSummary(resources=[]){const latest=wedofLatestResource(resources),payload=latest?.payload||{},state=wedofNormalizeCode(wedofState(payload));return{latest,cpf:wedofCpfBadgeStates.has(state)?state:'',ft:latest?wedofFranceTravailStatus(payload):''}}
const wedofContactHeaderStatuses={
 notprocessed:{label:'CPF - À traiter',tone:'danger'},
 validated:{label:'CPF - En attente d’acceptation du titulaire',tone:'warning'},
 waitingacceptation:{label:'CPF - En attente du financeur',tone:'orange'},
 accepted:{label:'CPF - Accepté',tone:'success'},
 intraining:{label:'CPF - En formation',tone:'info'},
 inprogress:{label:'CPF - En cours',tone:'info'},
 terminated:{label:'CPF - Sortie de formation',tone:'info'},
 completed:{label:'CPF - Terminé',tone:'info'},
 servicedonedeclared:{label:'CPF - Service fait déclaré',tone:'info'},
 servicedonevalidated:{label:'CPF - Service fait validé',tone:'success'},
 notbillable:{label:'CPF - Non facturable',tone:'danger'},
 tobill:{label:'CPF - À facturer',tone:'info'},
 billed:{label:'CPF - Facturé',tone:'info'},
 paid:{label:'CPF - Payé',tone:'success'},
 pending:{label:'CPF - En attente',tone:'warning'},
 approved:{label:'CPF - Approuvé',tone:'success'},
 cancelled:{label:'CPF - Annulé',tone:'danger'},
 canceled:{label:'CPF - Annulé',tone:'danger'},
 refused:{label:'CPF - Refusé',tone:'danger'},
 rejected:{label:'CPF - Refusé',tone:'danger'},
 rejectedwithouttitulairesuite:{label:'CPF - Refusé sans suite par le titulaire',tone:'danger'},
 unknown:{label:'CPF - Statut inconnu',tone:'neutral'},
};
function contactWedofStatusDetails(resources=[],c={}){
 const latest=wedofLatestResource(resources);
 if(!latest)return null;
 const payload=latest.payload||{},state=wedofNormalizeCode(wedofState(payload))||'unknown',ftStatus=wedofFranceTravailStatus(payload);
 if(!contactExcludesFranceTravail(c)){
  if(ftStatus==='refusee')return{state:'ft-refused',label:'CPF - Demande FT refusée',tone:'danger'};
  if(ftStatus==='en_cours_instruction')return{state:'ft-pending',label:'CPF - Demande financement FT en cours',tone:'orange'};
 }
 return{state,...(wedofContactHeaderStatuses[state]||{label:`CPF - ${wedofMainStatusLabel(payload)||'Statut inconnu'}`,tone:'neutral'})};
}
function contactWedofStatusMarkup(resources=[],c={}){const details=contactWedofStatusDetails(resources,c);return details?`<span class="contact-wedof-status ${details.tone}" id="contactWedofStatus" aria-label="Statut Intégrale EDOF : ${esc(details.label)}">${esc(details.label)}</span>`:'<span class="contact-wedof-status" id="contactWedofStatus" hidden></span>'}
function renderContactWedofStatus(c,resources=[]){const latest=wedofLatestResource(resources),cpfStatus=latest?wedofNormalizeCode(wedofState(latest.payload||{})):'';c.cpf_status=cpfStatus;mergeContactInStore(c.id,{cpf_status:cpfStatus});const current=document.querySelector('#contactWedofStatus');if(current)current.outerHTML=contactWedofStatusMarkup(resources,c)}
function updateFundingBadges(c,resources=[]){
 const root=document.querySelector('#fundingBadges');
 if(!root)return;
 const funding=wedofFundingSummary(resources);
 const ftSelected=c.financement_ft==='OUI'&&!contactExcludesFranceTravail(c);
 const local=ftSelected?c.statut_demande_financement_ft:'';
 const manual=c.statut_demande_financement_ft_source==='manual';
 const confirmed=c.id&&ftPendingContacts.has(String(c.id));
 let status=ftSelected?(funding.ft||(manual?local:funding.latest?'':local||'a_preparer')):'';
 if(confirmed)status='en_cours_instruction';
 else if(status==='en_cours_instruction'&&funding.ft!=='en_cours_instruction')status='a_verifier';
 const labels={a_preparer:'Demande FT à préparer',transmise:'Demande FT transmise',en_cours_instruction:'Demande FT en cours d’instruction · Intégrale EDOF',a_verifier:'Financement FT à vérifier · Saisie CRM',acceptee:'Demande FT acceptée',refusee:'Demande FT refusée',annulee:'Demande FT annulée'};
 const icons={acceptee:'✓',refusee:'!',annulee:'!',a_verifier:'!'};
 const tone=labels[status]?status:'a_preparer';
 root.innerHTML=status?`<span class="funding-badge ft ${tone}"><i>${icons[tone]||'↻'}</i> ${labels[tone]}</span>`:'';
 root.hidden=!status;
}
function refreshFundingBadges(c){updateFundingBadges(c)}
const wedofLink=(href,label)=>{let url;try{url=new URL(href)}catch{return ''}return ['https:','http:'].includes(url.protocol)&&!/(?:^|\.)wedof\.(?:fr|com)\.?$/i.test(url.hostname)?`<a class="wedof-link" href="${esc(href)}" target="_blank" rel="noopener noreferrer">${label} ↗</a>`:''};
function updateWedofTabCount(count,tab=document.querySelector('#contactWedofTab')){const badge=tab?.querySelector('.wedof-tab-count');if(!badge)return;badge.hidden=false;badge.textContent=count;badge.setAttribute('aria-label',`${count} dossier${count>1?'s':''} Intégrale EDOF lié${count>1?'s':''}`)}
const wedofPresent=v=>v!==undefined&&v!==null&&v!=='';
const wedofValue=v=>typeof v==='boolean'?(v?'Oui':'Non'):typeof v==='string'?wedofLabel(v):Array.isArray(v)?v.map(wedofValue).join(', '):typeof v==='object'?Object.values(v).filter(wedofPresent).map(wedofValue).join(', '):String(v);
const wedofModality=v=>String(v)==='0'?'Présentiel':String(v)==='1'?'Mixte':String(v)==='2'?'À distance':wedofPresent(v)?wedofLabel(v):'';
const wedofDuration=v=>wedofPresent(v)?`${v}${/^\s*-?[\d.,]+\s*$/.test(String(v))?' h':''}`:'';
function wedofCategory(p){
  const s=String(wedofGet(p,'state','status')).toLowerCase();
  if(/cancel|refus|reject|abandon/.test(s))return'annule';
  const start=new Date(wedofGet(p,'trainingActionInfo.sessionStartDate','session.startDate','session.start','startDate')).getTime();
  const end=new Date(wedofGet(p,'trainingActionInfo.sessionEndDate','session.endDate','session.end','endDate')).getTime(),now=Date.now();
  if(/termin|service.?done|complete|closed/.test(s)||(Number.isFinite(end)&&end<now))return'termine';
  if(Number.isFinite(start)&&start>now)return'avenir';
  return'encours';
}
function wedofFolder(resource,index,contact={}){
  const p=resource.payload||{},state=wedofState(p),billing=wedofGet(p,'billingState','billing.state','invoiceState'),category=wedofCategory(p);
  const native=p.provider==='integrale_edof',detail=native?p.edofDetail:null;
  const stateLabel=wedofMainStatusLabel(p),franceTravailStatus=wedofFranceTravailStatus(p);
  const training={...(p.trainingActionInfo||{}),...(detail?.trainingActionInfo||{})};
  const title=training.title||wedofGet(p,'training.title','trainingAction.title','title')||`Dossier ${resource.stable_id||index+1}`;
  const start=wedofGet(p,'trainingActionInfo.sessionStartDate','session.startDate','startDate'),end=wedofGet(p,'trainingActionInfo.sessionEndDate','session.endDate','endDate');
  const attendee={...(wedofGet(p,'attendee','learner','trainee')||{}),...(detail?.attendee||{})};
  const history=wedofGet(p,'history','stateHistory','events')||{},files=detail?.files??(wedofGet(p,'files','documents','attachments')||[]);
  const links=p._links||p.links||{},href=x=>typeof x==='string'?x:x?.href;
  const tags=wedofGet(p,'tags')||[],metadata=wedofGet(p,'metadata','customFields')||{};
  const historicalCert=wedofGet(p,'certification','trainingActionInfo.certification','_links.certification')||{};
  const cert={...(typeof historicalCert==='object'?historicalCert:{}),...(detail?.certification||{})};
  const duration=training.indicativeDuration??wedofGet(p,'duration','trainingActionInfo.duration','session.duration');
  const progress=wedofGet(p,'completionRate','progress','realizationRate'),location=training.address||wedofGet(p,'location.name','location','session.location'),modality=training.teachingModalities??wedofGet(p,'modality','modalities');
  const amountHT=training.totalExcl??wedofGet(p,'amountHt','amountHT','amounts.excludingTax'),amountTTC=training.totalIncl??wedofGet(p,'amountTtc','amountTTC','amounts.includingTax'),toInvoice=wedofGet(p,'amountToInvoice','amounts.remainingToInvoice','remainingToBill');
  const pending=wedofNormalizeCode(state)==='notprocessed';
  const placeholder=v=>native&&edofNumber(v)===0&&(!detail||pending);
  const durationLabel=v=>(placeholder(v)||(native&&edofNumber(v)===null))?'':wedofDuration(v);
  const splitHours=v=>detail&&edofNumber(duration)>0&&edofNumber(v)===0?'0 h':durationLabel(v);
  const method=resource.match_method==='email'?'E-mail':resource.match_method==='phone'?'Téléphone':wedofLabel(resource.match_method||'Non précisée');
  const literalFields=['Identité','E-mail','Téléphone','Téléphone fixe','Nom','Code RNCP/RS','Code CertifInfo','Référence EDOF','Code de reconnaissance CPF'];
  const rows=items=>items.filter(([,v])=>wedofPresent(v)).map(([l,v])=>`<div class="wedof-fact"><small>${l}</small><strong>${esc(literalFields.includes(l)?String(v):wedofValue(v))}</strong></div>`).join('');
  const details=(title,value)=>wedofPresent(value)?`<details class="wedof-sub wedof-collapse"><summary>${title}</summary><p>${esc(wedofValue(value))}</p></details>`:'';
  const money=[['HT',placeholder(amountHT)?'':amountHT],['TTC',placeholder(amountTTC)?'':amountTTC],['Coût pédagogique',training.teachingFees],['Frais d’examen inclus',training.montantFraisCertificationInclus],['Frais supplémentaires',training.additionalFees],['Montant à facturer',toInvoice]].filter(([,v])=>wedofPresent(v));
  const historyRows=(Array.isArray(history)?history.flatMap((x,i)=>Object.entries(x).map(([name,date])=>({name:name==='date'?(x.state||x.status||x.type||`Événement ${i+1}`):name,date}))):Object.entries(history).map(([name,date])=>({name,date}))).filter(x=>wedofPresent(x.date)&&!Number.isNaN(new Date(x.date).getTime())).sort((a,b)=>new Date(a.date)-new Date(b.date));
  if(detail?.history?.length){
    const known=new Set(historyRows.map(x=>wedofLabelKey(x.name)+'|'+x.date));
    for(const event of detail.history){
      const key=wedofLabelKey(event.state)+'|'+event.date;
      if(!known.has(key)){historyRows.push({name:event.state,date:event.date});known.add(key)}
    }
    historyRows.sort((a,b)=>new Date(a.date)-new Date(b.date));
  }
  const contactFallback=native&&((!attendee.email&&contact.mail)||(!attendee.phoneNumber&&contact.telephone));
  const adminKeys=['state','attendeeState','billingState','controlState','accessModality','type','cancellationRisk','completionRate','expectedCompletionRate','pdpState','pdpConcerned','pdpMissingData','createdOn','updatedOn','lastUpdate','notes','description'];
  const folderDate=wedofFolderDate(resource),dateLabel={filed:'Déposé le',created:'Créé le',updated:'Mis à jour le',synced:'Synchronisé le'}[folderDate.source];
  const categoryLabel={avenir:'Dossier à venir',encours:'Formation en cours',termine:'Dossier terminé',annule:'Dossier annulé ou refusé'}[category];
  return `<details class="wedof-folder wedof-folder-${category}" ${index===0?'open':''}><summary><span class="wedof-folder-mark"></span><div><small>${categoryLabel}</small><h3>${esc(title)}</h3><p>${esc(resource.stable_id||'Identifiant non renseigné')} · ${dateLabel?dateLabel+' '+esc(wedofDate(folderDate.value)):'Date inconnue'}</p></div><span class="wedof-badge wedof-badge-${category}">${esc(stateLabel)}</span><span class="wedof-chevron">⌄</span></summary><div class="wedof-folder-body">
  ${native?`<p class="wedof-detail-source">${detail?.readAt?'Fiche détaillée lue dans EDOF le '+esc(wedofDate(new Date(detail.readAt*1000).toISOString())):'Résumé de la liste EDOF · La fiche détaillée sera recherchée lors d’une synchronisation du portail.'}</p>`:''}
  <div class="wedof-facts">${rows([['Statut principal',wedofPresent(state)?stateLabel:''],['Statut France Travail',franceTravailStatus?wedofFranceTravailLabels[franceTravailStatus]:''],['Facturation',wedofPresent(billing)?wedofLabel(billing):''],['Rapprochement',method],['Demande déposée le',p.edofFiledAt?wedofDate(p.edofFiledAt):''],['Début',start?wedofDate(start):''],['Fin',end?wedofDate(end):''],['Durée',durationLabel(duration)||(native?'Non renseignée par EDOF':'')],['Durée hebdomadaire',durationLabel(training.weeklyDuration)],['Heures en centre',splitHours(training.hoursInCenter)],['Heures en entreprise',splitHours(training.hoursInCompany)],['Lieu',location],['Modalité',wedofModality(modality)],['Rythmes',training.trainingPaces],['Taux de réalisation',wedofPresent(progress)?`${progress}${String(progress).includes('%')?'':' %'}`:'']])}</div>
  ${native&&(!wedofPresent(amountTTC)||placeholder(amountTTC))&&!money.some(([label])=>label==='TTC')?`<p class="wedof-detail-source"><b>Montant TTC</b> · Non renseigné par EDOF</p>`:''}
  ${money.length?`<section class="wedof-sub"><h4>Montants</h4><div class="wedof-money">${money.map(([l,v])=>`<div><small>${l}</small><b>${wedofMoney(v)}</b></div>`).join('')}</div></section>`:''}
  ${details('Objectifs de la formation',training.trainingGoal)}${details('Contenu de la formation',training.content)}${details('Résultats attendus',training.expectedResult)}${details('Prérequis',training.conditionsPrerequisitesDetails)}
  <div class="wedof-columns"><section class="wedof-sub"><h4>Apprenant</h4><dl class="wedof-metadata">${rows([['Identité',[attendee.firstName||attendee.firstname,attendee.lastName||attendee.lastname].filter(Boolean).join(' ')||attendee.name],['E-mail',attendee.email],['Téléphone',attendee.phoneNumber],['Téléphone fixe',attendee.phoneFixed],['Date de naissance',attendee.dateOfBirth?wedofDate(attendee.dateOfBirth):''],['Diplôme',attendee.degreeTitle],['E-mail validé',wedofPresent(attendee.emailValidated)?wedofValue(attendee.emailValidated):''],['Téléphone validé',wedofPresent(attendee.phoneNumberValidated)?wedofValue(attendee.phoneNumberValidated):'']]).replaceAll('wedof-fact','wedof-meta-row')}</dl>${contactFallback?`<h4>Coordonnées de la fiche CRM</h4><dl class="wedof-metadata">${rows([['E-mail',!attendee.email?contact.mail:''],['Téléphone',!attendee.phoneNumber?contact.telephone:'']]).replaceAll('wedof-fact','wedof-meta-row')}</dl>`:''}</section><section class="wedof-sub"><h4>Certification</h4><dl class="wedof-metadata">${rows([['Nom',cert.name],['Code RNCP/RS',cert.externalId],['Code CertifInfo',cert.certifInfo],['Code de reconnaissance CPF',cert.recognitionCode],['Référence EDOF',cert.referenceCode]]).replaceAll('wedof-fact','wedof-meta-row')}</dl>${wedofLink(href(cert)||href(historicalCert),'Voir la certification')}${!Object.values(cert).some(wedofPresent)&&native?'<p>Référence non communiquée par EDOF.</p>':''}</section></div>
  ${details('Coordonnées complètes',attendee.fullAddress)}
  <div class="wedof-columns"><section class="wedof-sub"><h4>Historique des états</h4>${historyRows.length?`<ol class="wedof-history">${historyRows.map(x=>`<li><b>${esc(wedofLabel(x.name))}</b><time>${wedofDate(x.date)}</time></li>`).join('')}</ol>`:native?'<p>Historique non communiqué par EDOF.</p>':'<p>Aucun historique disponible.</p>'}</section><section class="wedof-sub"><h4>Fichiers disponibles</h4>${files.length?`<ul class="wedof-files">${files.map(x=>`<li>${wedofLink(x.url||x.href||href(x._links?.download),esc(x.name||x.filename||'Télécharger'))||esc(x.name||x.filename||'Fichier')}</li>`).join('')}</ul>`:native&&!Array.isArray(detail?.files)?'<p>La liste des pièces n’a pas été transmise par EDOF.</p>':'<p>Aucun fichier disponible.</p>'}</section></div>
  ${adminKeys.some(k=>wedofPresent(p[k]))?`<details class="wedof-sub wedof-collapse"><summary>Informations administratives</summary><dl class="wedof-metadata">${rows(adminKeys.map(k=>[wedofLabel(k),p[k]])).replaceAll('wedof-fact','wedof-meta-row')}</dl></details>`:''}
  ${(Array.isArray(tags)&&tags.length)||Object.keys(metadata).length?`<section class="wedof-sub"><h4>Tags et métadonnées</h4><div class="wedof-tags">${(Array.isArray(tags)?tags:[]).map(x=>`<span>${esc(wedofValue(x.name||x))}</span>`).join('')}</div>${Object.keys(metadata).length?`<dl class="wedof-metadata">${Object.entries(metadata).map(([k,v])=>`<div><dt>${esc(wedofLabel(k))}</dt><dd>${esc(wedofValue(v))}</dd></div>`).join('')}</dl>`:''}</section>`:''}
  <div class="wedof-links">${/^\d{6,20}$/.test(resource.stable_id||'')?wedofLink('https://gestionstagiaires-r5no.onrender.com/admin/integrale-edof?section=state&folder='+encodeURIComponent(resource.stable_id),'Ouvrir dans Intégrale EDOF'):''}${wedofLink(href(links.attendeeLink)||p.attendeeLink,'Espace apprenant')}${wedofLink(href(links.externalLink)||p.externalLink,'Ouvrir dans Mon Compte Formation')}${wedofLink(href(links.surveyLink)||p.surveyLink,'Enquête')}${wedofLink(href(links.addToPassportLink)||p.addToPassportLink,'Passeport de prévention')}</div>${C.is_admin?`<details class="wedof-technical"><summary>Données techniques</summary><pre>${esc(JSON.stringify(p,null,2))}</pre></details>`:''}</div></details>`;
}
function renderWedof(c,data,status={}){const box=document.querySelector('#contactWedofPanel');if(!box)return;const resources=wedofOrderedResources(data.resources||[]),latest=resources[0];updateWedofTabCount(resources.length);if(status.configured===false&&!resources.length){box.innerHTML=`<div class="wedof-state"><span>⚙</span><h2>Intégrale EDOF n’est pas configuré</h2><p>La clé d’intégration doit être configurée côté serveur par un administrateur.</p></div>`;return}box.innerHTML=`<header class="wedof-header"><div><span class="wedof-kicker">SUIVI Intégrale EDOF</span><h2>${resources.length} dossier${resources.length>1?'s':''} lié${resources.length>1?'s':''}</h2><p>${latest?.payload?.edofObservedAt?`Dernière observation EDOF ${relativeSync(new Date(latest.payload.edofObservedAt*1000).toISOString())}`:`Dernière lecture du CRM ${relativeSync(status.last_sync_at||resources[0]?.synced_at)}`}</p></div>${resources.length?'<button type="button" class="wedof-refresh" id="wedofRefresh">↻ Actualiser ce dossier</button>':''}</header><div id="wedofNotice"></div>${resources.length?`<div class="wedof-folders">${resources.map((resource,index)=>wedofFolder(resource,index,c)).join('')}</div>`:`<div class="wedof-state"><span>◎</span><h2>Aucun rattachement Intégrale EDOF</h2><p>Aucun dossier connu n’est associé à ce contact. L’ouverture de la fiche consulte uniquement le cache local.</p></div>`}`;const refresh=document.querySelector('#wedofRefresh');if(refresh)refresh.onclick=()=>refreshWedof(c,status)}
const wedofContactIsCurrent=c=>activeWedofContactId===String(c.id)&&!!document.querySelector('#contactWedofPanel');
const wedofRefreshSkipMessage=reason=>({no_known_folder:'Aucun numéro de dossier connu : aucune requête Intégrale EDOF envoyée.',fresh_cache:'Le dernier dossier a déjà été vérifié il y a moins de 30 minutes.',refresh_in_progress:'Une vérification de ce dossier est déjà en cours.',retry_cooldown:'Une tentative récente a échoué : le cache est conservé quelques minutes avant le prochain essai.'}[reason]||'Aucune requête Intégrale EDOF supplémentaire n’a été nécessaire.');
function mergeWedofRefreshedContact(c,next){if(!next)return false;const keys=['statut_demande_financement_ft','statut_secondaire','cpf','formation','lieu','dates_formation','mail','telephone'],changed=keys.some(key=>String(c[key]??'')!==String(next[key]??''));Object.assign(c,next);mergeContactInStore(c.id,next);const funding=document.querySelector('#contactForm [name="statut_demande_financement_ft"]');if(funding&&document.activeElement!==funding)funding.value=c.statut_demande_financement_ft||'';return changed}
function rerenderWedofContactIfSafe(c,changed){if(!changed)return false;const form=document.querySelector('#contactForm'),save=document.querySelector('#saveState'),editing=form?.contains(document.activeElement),saved=!save||save.textContent.trim()==='✓ Enregistré';if(editing||!saved)return false;const activeTab=document.querySelector('.contact-subnav .wedof-tab-active')?.id||'contactInfoTab';void showContact(c.id,activeTab);return true}
async function loadWedof(c){if(C.external_meta)return;const box=document.querySelector('#contactWedofPanel');if(!box)return;box.innerHTML='<div class="wedof-loading"><span class="sync-spinner"></span><b>Données Intégrale EDOF en cours de chargement</b><small>Lecture des dernières données synchronisées…</small></div>';try{const cached=await api(`/api/crm/contacts/${c.id}/integrale-edof`);if(!wedofContactIsCurrent(c))return;const resources=cached.resources||[],status=cached.status||{};updateFundingBadges(c,resources);renderContactWedofStatus(c,resources);updateWedofTabCount(resources.length);renderWedof(c,cached,status);if(status.configured!==false&&resources.length)void refreshWedofOnOpen(c,status)}catch(e){if(!wedofContactIsCurrent(c))return;box.innerHTML=`<div class="wedof-state wedof-state-error"><span>!</span><h2>Impossible de charger Intégrale EDOF</h2><p>${esc(e.message)}</p><button class="wedof-refresh" id="wedofRetry">Réessayer</button></div>`;document.querySelector('#wedofRetry').onclick=()=>loadWedof(c)}}
async function refreshWedofOnOpen(c,status={}){if(!wedofContactIsCurrent(c))return;const button=document.querySelector('#wedofRefresh');if(!button||button.disabled)return;button.disabled=true;button.textContent='↻ Vérification…';try{const data=await api(`/api/crm/contacts/${c.id}/wedof/refresh-on-open`,{method:'POST',body:'{}',timeout:60000});if(!wedofContactIsCurrent(c))return;const changed=mergeWedofRefreshedContact(c,data.contact);if(data.sync?.skipped){button.disabled=false;button.textContent='↻ Actualiser ce dossier';return}updateFundingBadges(c,data.resources||[]);renderContactWedofStatus(c,data.resources||[]);renderWedof(c,data,{...status,last_sync_at:data.sync?.last_sync_at||status.last_sync_at});const notice=document.querySelector('#wedofNotice');if(notice)notice.innerHTML='<div class="wedof-notice">✓ Données synchronisées avec Gestion Stagiaires.</div>';rerenderWedofContactIfSafe(c,changed)}catch(e){if(!wedofContactIsCurrent(c))return;const currentButton=document.querySelector('#wedofRefresh');if(currentButton){currentButton.disabled=false;currentButton.textContent='↻ Actualiser ce dossier'}const notice=document.querySelector('#wedofNotice');if(notice)notice.innerHTML=`<div class="wedof-notice wedof-notice-error">La vérification automatique n’a pas abouti : ${esc(e.message)}. Les données en cache restent affichées.</div>`}}
async function refreshWedof(c,status={},options={}){if(!wedofContactIsCurrent(c))return;const button=document.querySelector('#wedofRefresh');if(!button||button.disabled)return;button.disabled=true;button.textContent='↻ Actualisation…';try{const data=await api(`/api/crm/contacts/${c.id}/integrale-edof/refresh`,{method:'POST',body:'{}',timeout:60000});if(!wedofContactIsCurrent(c))return;const changed=mergeWedofRefreshedContact(c,data.contact);updateFundingBadges(c,data.resources||[]);renderContactWedofStatus(c,data.resources||[]);renderWedof(c,data,{...status,last_sync_at:data.sync?.last_sync_at||status.last_sync_at});const notice=document.querySelector('#wedofNotice');if(notice)notice.innerHTML=data.sync?.skipped?`<div class="wedof-notice">${esc(wedofRefreshSkipMessage(data.sync.reason))}</div>`:'<div class="wedof-notice">✓ Dossier Intégrale EDOF actualisé avec succès.</div>';if(!rerenderWedofContactIfSafe(c,changed)&&!options.silent)toast(data.sync?.skipped?'Aucune requête Intégrale EDOF nécessaire':'Dossier Intégrale EDOF actualisé')}catch(e){if(!wedofContactIsCurrent(c))return;const currentButton=document.querySelector('#wedofRefresh');if(currentButton){currentButton.disabled=false;currentButton.textContent='↻ Actualiser ce dossier'}const notice=document.querySelector('#wedofNotice');if(notice)notice.innerHTML=`<div class="wedof-notice wedof-notice-error">L’actualisation n’a pas abouti : ${esc(e.message)}. Les données en cache restent affichées.</div>`;if(!options.silent)toast(e.message,true)}}
function modal(title,body,foot='',className=''){stopActiveVoiceDictation();modalRoot.innerHTML=`<div class="modal-bg"><div class="modal ${className}" role="dialog" aria-modal="true"><div class="modal-head"><h2>${title}</h2><button class="close" aria-label="Fermer">×</button></div><div class="modal-body">${body}</div>${foot?`<div class="modal-foot">${foot}</div>`:''}</div></div>`;document.querySelector('.close').onclick=closeModal}function closeModal(){stopActiveVoiceDictation();modalRoot.innerHTML=''}
function franceTravailRequestModal(c){
 const hasProfessionalCard=String(c.carte_pro||'').trim().toUpperCase()==='OUI';
 modal('Générateur de demande FT',`<section class="ft-request-intro"><span aria-hidden="true">✦</span><div><b>Créer une demande convaincante pour ${esc(displayName(c))}</b><p>Cochez uniquement les informations exactes et ajoutez les éléments utiles. L’IA préparera un texte personnalisé, sans inventer de faits.</p></div></section><fieldset class="ft-request-profile"><legend>Éléments forts du profil</legend><div class="ft-request-checks"><label class="ft-request-check"><input id="ftFormerMilitary" type="checkbox"><span><b>Ancien militaire</b><small>Parcours dans les forces armées</small></span></label><label class="ft-request-check"><input id="ftProfessionalCard" type="checkbox" ${hasProfessionalCard?'checked':''}><span><b>Carte professionnelle CNAPS</b><small>Déjà titulaire d’une carte professionnelle</small></span></label><label class="ft-request-check"><input id="ftSecurityExperience" type="checkbox"><span><b>Expérience en sécurité privée</b><small>A déjà exercé dans le secteur</small></span></label><label class="ft-request-check"><input id="ftCareerChange" type="checkbox"><span><b>Reconversion professionnelle</b><small>Projet de changement de métier</small></span></label><label class="ft-request-check"><input id="ftMobileDriver" type="checkbox"><span><b>Permis B et mobilité</b><small>Disponible pour se déplacer</small></span></label><label class="ft-request-check"><input id="ftJobOpportunities" type="checkbox"><span><b>Perspectives d’embauche</b><small>Contacts ou employeurs déjà identifiés</small></span></label></div></fieldset><div class="ft-request-fields"><div class="field"><label for="ftBackground">Parcours et expérience</label><textarea id="ftBackground" maxlength="1500" rows="3" placeholder="Ex. 8 ans dans l’armée de terre, puis 3 ans comme agent de sécurité…"></textarea></div><div class="field"><label for="ftProfessionalGoal">Projet professionnel et postes visés</label><textarea id="ftProfessionalGoal" maxlength="1500" rows="3" placeholder="Ex. exercer comme agent de protection rapprochée auprès de dirigeants et lors d’événements…"></textarea></div><div class="field"><label for="ftTrainingChoice">Pourquoi cette formation et ce centre ?</label><textarea id="ftTrainingChoice" maxlength="1200" rows="3" placeholder="Ex. programme adapté au projet, spécialisation du centre, recommandations reçues…"></textarea></div><div class="field"><label for="ftEmploymentProspects">Perspectives d’emploi concrètes</label><textarea id="ftEmploymentProspects" maxlength="1200" rows="3" placeholder="Ex. entreprises contactées, promesse d’entretien, besoins identifiés…"></textarea></div><div class="field full"><label for="ftMotivation">Motivation, sérieux et éléments complémentaires</label><textarea id="ftMotivation" maxlength="1800" rows="3" placeholder="Ex. disponibilité, assiduité, démarches déjà réalisées, contraintes levées…"></textarea></div></div><section class="ft-request-result" id="ftRequestResult" hidden><div><span>Texte généré</span><small>Vous pouvez encore le modifier avant de le copier.</small></div><textarea id="ftRequestGeneratedText" rows="18" aria-label="Demande de financement France Travail générée"></textarea></section>`,`<button class="btn" id="cancelFtRequest" type="button">Fermer</button><button class="btn" id="copyFtRequest" type="button" hidden>Copier le texte</button><button class="btn blue" id="generateFtRequest" type="button">✦ Générer la demande</button>`,'ft-request-modal');
 const value=id=>document.querySelector(`#${id}`)?.value.trim()||'',checked=id=>document.querySelector(`#${id}`)?.checked===true;
 const generate=document.querySelector('#generateFtRequest'),copy=document.querySelector('#copyFtRequest'),result=document.querySelector('#ftRequestResult'),output=document.querySelector('#ftRequestGeneratedText');
 document.querySelector('#cancelFtRequest').onclick=closeModal;
 generate.onclick=async()=>{const oldLabel=generate.textContent;generate.disabled=true;copy.disabled=true;generate.textContent='Génération en cours…';try{const payload={ancien_militaire:checked('ftFormerMilitary'),carte_professionnelle:checked('ftProfessionalCard'),experience_securite:checked('ftSecurityExperience'),reconversion:checked('ftCareerChange'),permis_b_mobilite:checked('ftMobileDriver'),perspectives_embauche:checked('ftJobOpportunities'),parcours:value('ftBackground'),projet_professionnel:value('ftProfessionalGoal'),choix_formation_centre:value('ftTrainingChoice'),perspectives_emploi:value('ftEmploymentProspects'),motivation:value('ftMotivation')};const response=await api(`/api/crm/contacts/${encodeURIComponent(c.id)}/generer-demande-ft`,{method:'POST',body:JSON.stringify(payload),timeout:45000});output.value=response.texte;result.hidden=false;copy.hidden=false;generate.textContent='↻ Régénérer la demande';result.scrollIntoView({behavior:'smooth',block:'start'});toast('Demande France Travail générée')}catch(error){generate.textContent=oldLabel;toast(error.message,true)}finally{generate.disabled=false;copy.disabled=false}};
 copy.onclick=async()=>{if(!output.value.trim())return;const oldLabel=copy.textContent;copy.disabled=true;try{await copyContactCoordinate(output.value);copy.textContent='✓ Texte copié';toast('Texte copié, prêt à être transmis à France Travail')}catch(_){toast('La copie a échoué. Sélectionnez le texte manuellement.',true)}finally{copy.disabled=false;setTimeout(()=>{if(copy.isConnected)copy.textContent=oldLabel},2000)}};
}
const crmPresetMeta={
 call_note_presets:{title:'Réponses pré-enregistrées',prompt:'Saisissez la nouvelle réponse pré-enregistrée :',empty:'Saisissez une réponse.',saved:'Réponse pré-enregistrée ajoutée'},
 relance_motif_presets:{title:'Motifs de relance',prompt:'Saisissez le nouveau motif de relance :',empty:'Saisissez un motif de relance.',saved:'Motif de relance ajouté'},
 manual_next_action_presets:{title:'Prochaines actions pré-enregistrées',prompt:'Saisissez la nouvelle prochaine action :',empty:'Saisissez une prochaine action.',saved:'Prochaine action pré-enregistrée ajoutée'},
};
function crmPresetValues(key){const values=crmSettings?.[key];return Array.isArray(values)?values.filter(value=>typeof value==='string'&&value.trim()):[]}
function crmPresetButtons(key){return crmPresetValues(key).map((value,index)=>`<button class="crm-preset-choice" type="button" data-crm-preset-index="${index}">${esc(value)}</button>`).join('')}
function crmPresetMarkup(key){const meta=crmPresetMeta[key];return`<section class="crm-preset-group" data-crm-preset-group="${esc(key)}"><div class="crm-preset-head"><span>${esc(meta.title)}</span><button class="crm-preset-add" type="button" data-crm-preset-add aria-label="Ajouter ${esc(meta.title.toLocaleLowerCase('fr-FR'))}" title="Ajouter">+</button></div><div class="crm-preset-list" data-crm-preset-list>${crmPresetButtons(key)}</div></section>`}
function applyCrmPreset(field,value,replace=false){const text=String(value||'').trim();if(!field||!text)return;if(replace)field.value=text;else{const start=Number.isInteger(field.selectionStart)?field.selectionStart:field.value.length,end=Number.isInteger(field.selectionEnd)?field.selectionEnd:start,before=field.value.slice(0,start),after=field.value.slice(end),prefix=before&&!/\s$/.test(before)?'\n':'',suffix=after&&!/^\s/.test(after)?'\n':'';field.setRangeText(`${prefix}${text}${suffix}`,start,end,'end')}field.dispatchEvent(new Event('input',{bubbles:true}));field.focus()}
function bindCrmPresetGroup(key,field,replace=false){
 const group=document.querySelector(`[data-crm-preset-group="${key}"]`),meta=crmPresetMeta[key];
 if(!group||!field||!meta)return;
 const bindChoices=()=>{const list=group.querySelector('[data-crm-preset-list]');list.innerHTML=crmPresetButtons(key);list.querySelectorAll('[data-crm-preset-index]').forEach(button=>button.onclick=()=>applyCrmPreset(field,crmPresetValues(key)[Number(button.dataset.crmPresetIndex)],replace))};
 bindChoices();
 const add=group.querySelector('[data-crm-preset-add]');
 add.onclick=async()=>{const raw=window.prompt(meta.prompt,'');if(raw===null)return;const value=raw.trim().replace(/\s+/g,' ');if(!value)return toast(meta.empty,true);if(value.length>160)return toast('Le texte est limité à 160 caractères.',true);const current=crmPresetValues(key),existing=current.find(item=>item.toLocaleLowerCase('fr-FR')===value.toLocaleLowerCase('fr-FR'));if(existing){applyCrmPreset(field,existing,replace);return toast('Ce choix est déjà enregistré')};add.disabled=true;try{crmSettings=await api('/api/crm/settings',{method:'PATCH',body:JSON.stringify({[key]:[...current,value]})});bindChoices();applyCrmPreset(field,value,replace);toast(meta.saved)}catch(error){toast(error.message,true)}finally{add.disabled=false}};
}
function manualNextActionModal(c){
 const current=manualNextActionValue(c),returnTab=document.querySelector('.contact-subnav .wedof-tab-active')?.id||'contactInfoTab';
 modal(current?'Modifier la prochaine action':'Ajouter une prochaine action',`<div class="field manual-next-action-field"><div class="field-label-row voice-input-heading"><label for="manualNextActionInput">Action à effectuer</label><button class="voice-input-button" id="dictateManualNextAction" type="button" aria-pressed="false"><span class="voice-input-icon" aria-hidden="true"></span><span data-voice-label>Dicter l’action</span></button></div><textarea id="manualNextActionInput" maxlength="300" rows="4" placeholder="Ex. Rappeler le candidat pour confirmer son financement">${esc(current)}</textarea><small class="voice-input-status" id="dictateManualNextActionStatus" aria-live="polite">Dites « point », « virgule » ou « à la ligne » pour ponctuer.</small><small class="field-help">Cette action sera affichée en orange à la place de la suggestion automatique. Sa suppression rétablira la suggestion.</small></div>${crmPresetMarkup('manual_next_action_presets')}`,`<button class="btn" id="cancelManualNextAction">Annuler</button>${current?'<button class="btn danger" id="deleteManualNextAction">Supprimer</button>':''}<button class="btn blue" id="saveManualNextAction">Enregistrer</button>`,'manual-next-action-modal');
 const input=document.querySelector('#manualNextActionInput'),save=document.querySelector('#saveManualNextAction'),cancel=document.querySelector('#cancelManualNextAction'),remove=document.querySelector('#deleteManualNextAction'),voiceButton=document.querySelector('#dictateManualNextAction'),voiceStatus=document.querySelector('#dictateManualNextActionStatus');
 const destroyVoiceDictation=bindVoiceDictation(input,voiceButton,voiceStatus),pauseVoiceDictation=()=>{if(voiceButton.getAttribute('aria-pressed')==='true')voiceButton.click()};
 bindCrmPresetGroup('manual_next_action_presets',input,true);
 const persist=async(value,button,successMessage)=>{const controls=[save,cancel,remove].filter(Boolean);controls.forEach(control=>control.disabled=true);const oldLabel=button.textContent;button.textContent='Enregistrement…';try{const updated=await api(`/api/crm/contacts/${encodeURIComponent(c.id)}`,{method:'PATCH',body:JSON.stringify({prochaine_action_manuelle:value})});Object.assign(c,updated);mergeContactInStore(c.id,updated);destroyVoiceDictation();closeModal();await showContact(c.id,returnTab);toast(successMessage)}catch(error){controls.forEach(control=>control.disabled=false);button.textContent=oldLabel;toast(error.message,true)}};
 const close=()=>{destroyVoiceDictation();closeModal()};
 document.querySelector('.close').onclick=close;
 cancel.onclick=close;
 save.onclick=()=>{pauseVoiceDictation();const value=input.value.trim();if(!value)return toast('Saisissez la prochaine action à effectuer.',true);persist(value,save,current?'Prochaine action modifiée':'Prochaine action ajoutée')};
 if(remove)remove.onclick=()=>{pauseVoiceDictation();if(confirm('Supprimer la prochaine action manuelle ?'))persist('',remove,'Suggestion automatique rétablie')};
 input.addEventListener('keydown',event=>{if(event.key==='Enter'&&(event.metaKey||event.ctrlKey)){event.preventDefault();save.click()}});
 input.focus();input.setSelectionRange(input.value.length,input.value.length);
}
const CRM_RELANCE_UNAVAILABLE_MESSAGE='Les relances ne peuvent pas être programmées le week-end, un jour férié ou pendant la fermeture du 24 décembre 2026 au 3 janvier 2027.';
const CRM_RELANCE_CLOSURES=[['2026-12-24','2027-01-03']];
function crmIsoDate(date){return date.toISOString().slice(0,10)}
function crmEasterSundayUtc(year){const a=year%19,b=Math.floor(year/100),c=year%100,d=Math.floor(b/4),e=b%4,f=Math.floor((b+8)/25),g=Math.floor((b-f+1)/3),h=(19*a+b-d-g+15)%30,i=Math.floor(c/4),k=c%4,l=(32+2*e+2*i-h-k)%7,m=Math.floor((a+11*h+22*l)/451),month=Math.floor((h+l-7*m+114)/31),day=(h+l-7*m+114)%31+1;return new Date(Date.UTC(year,month-1,day))}
function crmFrenchPublicHolidays(year){const holidays=new Set([`${year}-01-01`,`${year}-05-01`,`${year}-05-08`,`${year}-07-14`,`${year}-08-15`,`${year}-11-01`,`${year}-11-11`,`${year}-12-25`]),easter=crmEasterSundayUtc(year);[1,39,50].forEach(offset=>{const holiday=new Date(easter);holiday.setUTCDate(holiday.getUTCDate()+offset);holidays.add(crmIsoDate(holiday))});return holidays}
function relanceDateIsUnavailable(value){const normalized=String(value||''),parts=normalized.match(/^(\d{4})-(\d{2})-(\d{2})$/);if(!parts)return false;const date=new Date(Date.UTC(Number(parts[1]),Number(parts[2])-1,Number(parts[3])));return [0,6].includes(date.getUTCDay())||crmFrenchPublicHolidays(Number(parts[1])).has(normalized)||CRM_RELANCE_CLOSURES.some(([start,end])=>normalized>=start&&normalized<=end)}
function nextRelanceWeekday(offset=1,now=new Date()){const date=new Date(now);date.setUTCDate(date.getUTCDate()+offset);while(relanceDateIsUnavailable(crmIsoDate(date)))date.setUTCDate(date.getUTCDate()+1);return crmIsoDate(date)}
function relaunchModal(c,options={}){
  const tomorrow=nextRelanceWeekday();
  const active=(c.relances||[]).find(item=>item.status==='scheduled');
  modal('Planifier une relance',`<p class="relaunch-intro">Choisissez la date à laquelle <strong>${esc(displayName(c))}</strong> devra être recontacté(e).</p><label class="field"><span style="display:block;margin-bottom:7px">Date de la prochaine relance</span><div class="relaunch-date"><span>◫</span><input id="relaunchDate" type="date" min="${new Date().toISOString().slice(0,10)}" value="${c.relance_date||tomorrow}" required></div></label><label class="field"><span style="display:block;margin-bottom:7px">Motif de la relance (facultatif)</span><input id="relaunchMotif" maxlength="160" value="${esc(active?.motif||'')}" placeholder="Ex. Dossier de financement à compléter"></label>${crmPresetMarkup('relance_motif_presets')}`,`<button class="btn" id="cancelRelaunch">Annuler</button><button class="btn blue" id="saveRelaunch">Planifier la relance</button>`,'relaunch-modal');
  bindCrmPresetGroup('relance_motif_presets',document.querySelector('#relaunchMotif'),true);
  cancelRelaunch.onclick=closeModal;
  saveRelaunch.onclick=async()=>{
    if(!relaunchDate.value)return toast('Choisissez une date',true);
    if(relanceDateIsUnavailable(relaunchDate.value))return toast(CRM_RELANCE_UNAVAILABLE_MESSAGE,true);
    const motif=relaunchMotif.value.trim();
    const id=c.id,date=relaunchDate.value,next={statut:'A relancer',relance_date:date,relance_motif:motif};
    saveRelaunch.disabled=true;cancelRelaunch.disabled=true;relaunchDate.disabled=true;relaunchMotif.disabled=true;saveRelaunch.textContent='Enregistrement…';
    try{const updated=await api(`/api/crm/contacts/${id}`,{method:'PATCH',body:JSON.stringify(next)});Object.assign(c,updated);mergeContactInStore(id,updated);closeModal();showContact(id,options.returnTab||'contactInfoTab');toast('Relance planifiée')}
    catch(e){saveRelaunch.disabled=false;cancelRelaunch.disabled=false;relaunchDate.disabled=false;relaunchMotif.disabled=false;saveRelaunch.textContent='Planifier la relance';toast(`La relance n’a pas pu être planifiée : ${e.message}`,true)}
  }
}
function noAnswerRelanceModal(c,relance){
  const defaultDate=nextRelanceWeekday(7),meta=relanceDateMeta(relance.scheduled_date);
  modal('Pas de réponse',`<div class="relance-result-summary"><span>${crmIcon('phone')}</span><div><b>Relance du ${esc(meta.long)}</b><p>Le contact n’a pas répondu. Le CRM va enregistrer la tentative et préparer la suivante.</p></div></div><div class="relance-auto-message"><span>✦</span><div><b>Envoi automatique</b><p>Le SMS « Pas de réponse relance » accompagne l’e-mail choisi ci-dessous.</p></div></div><label class="field" for="noAnswerEmailModel">Modèle d’e-mail<select id="noAnswerEmailModel">${reminderEmailOptions()}</select></label><label class="field"><span style="display:block;margin-bottom:7px">Reprogrammer la prochaine relance</span><div class="relaunch-date"><span>◫</span><input id="nextRelanceDate" type="date" min="${new Date().toISOString().slice(0,10)}" value="${defaultDate}" required></div></label>`,`<button class="btn" id="cancelNoAnswer">Annuler</button><button class="btn relance-confirm-no-answer" id="confirmNoAnswer">Valider et envoyer</button>`,'relance-result-modal');cancelNoAnswer.onclick=closeModal;confirmNoAnswer.onclick=async()=>{if(!nextRelanceDate.value)return toast('Choisissez la date de la prochaine relance',true);if(relanceDateIsUnavailable(nextRelanceDate.value))return toast(CRM_RELANCE_UNAVAILABLE_MESSAGE,true);confirmNoAnswer.disabled=true;cancelNoAnswer.disabled=true;nextRelanceDate.disabled=true;confirmNoAnswer.textContent='Envoi en cours…';try{const result=await api(`/api/crm/contacts/${c.id}/relances/${relance.id}/sans-reponse`,{method:'POST',body:JSON.stringify({next_date:nextRelanceDate.value,email_model:document.querySelector('#noAnswerEmailModel').value.slice('reminder-'.length)})});Object.assign(c,result.contact);mergeContactInStore(c.id,result.contact);closeModal();showContact(c.id,'contactRelanceTab');const sent=result.delivery?.email&&result.delivery?.sms;toast(sent?'Relance reprogrammée · e-mail et SMS envoyés':'Relance reprogrammée · vérifiez l’envoi de l’e-mail et du SMS',!sent)}catch(e){confirmNoAnswer.disabled=false;cancelNoAnswer.disabled=false;nextRelanceDate.disabled=false;confirmNoAnswer.textContent='Valider et envoyer';toast(e.message,true)}}
}
async function deleteRelance(c,relance,button){
  const meta=relanceDateMeta(relance.scheduled_date);
  if(!confirm(`Supprimer la relance prévue le ${meta.long} ?\n\nCette action est définitive : la relance ne sera conservée ni dans l’historique ni dans les compteurs.`))return;
  const previousLabel=button.textContent;
  button.disabled=true;
  button.textContent='Suppression…';
  try{
    const result=await api(`/api/crm/contacts/${encodeURIComponent(c.id)}/relances/${encodeURIComponent(relance.id)}`,{method:'DELETE'});
    Object.assign(c,result.contact);
    mergeContactInStore(c.id,result.contact);
    showContact(c.id,'contactRelanceTab');
    toast('Relance supprimée');
  }catch(error){
    button.disabled=false;
    button.textContent=previousLabel;
    toast(`La relance n’a pas pu être supprimée : ${error.message}`,true);
  }
}
function bindRelanceTracking(c){
 const panel=document.querySelector('#contactRelancePanel');if(!panel)return;
 const history=(c.relances||[]).filter(item=>item&&item.status!=='scheduled'&&item.status!=='cancelled').sort((a,b)=>String(b.completed_at||b.created_at||'').localeCompare(String(a.completed_at||a.created_at||'')));
 panel.querySelectorAll('[data-relance-id]').forEach(card=>{const relance=(c.relances||[]).find(item=>item.id===card.dataset.relanceId),main=card.querySelector('.relance-item-main');if(relance?.motif&&main)main.querySelector('.relance-item-title')?.insertAdjacentHTML('afterend',`<p class="relance-reason"><b>Motif :</b> ${esc(relance.motif)}</p>`)});
 panel.querySelectorAll('.relance-history-list article').forEach((card,index)=>{const relance=history[index],detail=card.querySelector('p');if(relance?.motif&&detail)detail.insertAdjacentHTML('afterend',`<small class="relance-reason"><b>Motif :</b> ${esc(relance.motif)}</small>`)});
 const plan=()=>relaunchModal(c,{returnTab:'contactRelanceTab'});document.querySelector('#planRelanceFromTracking')?.addEventListener('click',plan);document.querySelector('#emptyPlanRelance')?.addEventListener('click',plan);panel.querySelectorAll('[data-relance-id]').forEach(card=>{const relance=(c.relances||[]).find(item=>item.id===card.dataset.relanceId);if(!relance)return;card.querySelector('[data-relance-reschedule]')?.addEventListener('click',plan);card.querySelector('[data-relance-delete]')?.addEventListener('click',event=>deleteRelance(c,relance,event.currentTarget));card.querySelector('[data-relance-no-answer]')?.addEventListener('click',()=>noAnswerRelanceModal(c,relance));card.querySelector('[data-relance-answered]')?.addEventListener('click',()=>callModal(c,{relance,returnTab:'contactRelanceTab'}))})
}
const calendlyDate=d=>d?new Intl.DateTimeFormat('fr-FR',{weekday:'long',day:'numeric',month:'long',year:'numeric',hour:'2-digit',minute:'2-digit'}).format(new Date(d)):'Date non renseignée';
function calendlyLocationLabel(location){
  if(!location)return'';
  if(typeof location==='string')return location;
  const kind=location.type||location.kind||'';
  const labels={outbound_call:'Appel sortant',inbound_call:'Appel entrant',zoom:'Zoom',zoom_conference:'Zoom',google_conference:'Google Meet',microsoft_teams_conference:'Microsoft Teams',physical:'Sur place',custom:'Lieu personnalisé',ask_invitee:'Lieu indiqué par la personne'};
  return [labels[kind]||kind,location.location||location.join_url||''].filter(Boolean).join(' · ');
}
function sortedAppointments(items){
  const now=Date.now();
  return [...items].sort((a,b)=>{
    const at=new Date(a.start_time||0).getTime(),bt=new Date(b.start_time||0).getTime();
    const ag=calendlyAppointmentIsUpcoming(a,now)?0:a.status!=='canceled'?1:2;
    const bg=calendlyAppointmentIsUpcoming(b,now)?0:b.status!=='canceled'?1:2;
    return ag!==bg?ag-bg:ag===0?at-bt:bt-at;
  });
}
function calendlyAppointmentGroups(ordered,now=Date.now()){
  const upcoming=ordered.filter(a=>calendlyAppointmentIsUpcoming(a,now));
  const past=ordered.filter(a=>calendlyAppointmentIsPast(a,now));
  const canceled=ordered.filter(a=>a.status==='canceled');
  const todayKey=parisDateKey(now),today=ordered.find(a=>a.status!=='canceled'&&!calendlyAppointmentHasResult(a)&&parisDateKey(a.start_time)===todayKey),next=upcoming.find(a=>a.id!==today?.id);
  return{upcoming,past,canceled,today,next};
}
function calendlyAppointmentDisplay(groups){
  const seen=new Set(),today=groups.today;
  let futureIndex=0;
  const spotlight=[today,...groups.upcoming].filter(Boolean).filter(appointment=>{
    const key=appointment.id??appointment;
    if(seen.has(key))return false;
    seen.add(key);
    return true;
  }).map(appointment=>{
    const isToday=appointment===today||(appointment.id&&appointment.id===today?.id);
    return[isToday?'Rendez-vous du jour':futureIndex++===0?'Prochain rendez-vous':'Rendez-vous à venir',appointment];
  });
  const spotlightIds=new Set(spotlight.map(([,appointment])=>appointment.id??appointment));
  const past=groups.past.filter(appointment=>!spotlightIds.has(appointment.id??appointment));
  const canceled=groups.canceled;
  return{spotlight,past,canceled,historyCount:past.length+canceled.length};
}
function calendlyDateParts(value){
  const date=value?new Date(value):new Date(NaN);
  if(Number.isNaN(date.getTime()))return{day:'—',month:'',time:'',short:'Date non renseignée'};
  return{
    day:new Intl.DateTimeFormat('fr-FR',{day:'2-digit'}).format(date),
    month:new Intl.DateTimeFormat('fr-FR',{month:'short'}).format(date).replace('.',''),
    time:new Intl.DateTimeFormat('fr-FR',{hour:'2-digit',minute:'2-digit'}).format(date),
    short:new Intl.DateTimeFormat('fr-FR',{weekday:'short',day:'numeric',month:'short',year:'numeric'}).format(date),
  };
}
function calendlyRelativeLabel(value){
  const date=value?new Date(value):new Date(NaN),today=new Date();
  if(Number.isNaN(date.getTime()))return'Date à confirmer';
  const target=new Date(date.getFullYear(),date.getMonth(),date.getDate());
  const current=new Date(today.getFullYear(),today.getMonth(),today.getDate());
  const days=Math.round((target-current)/86400000);
  if(days===0)return`Aujourd’hui · ${calendlyDateParts(value).time}`;
  if(days===1)return`Demain · ${calendlyDateParts(value).time}`;
  return days>1?`Dans ${days} jours`:'Date passée';
}
function calendlyMeta(a){
  const location=calendlyLocationLabel(a.location);
  return `<div class="calendly-meta">${a.host_name?`<span><i aria-hidden="true">●</i> Avec ${esc(a.host_name)}</span>`:''}${location?`<span><i aria-hidden="true">⌖</i> ${esc(location)}</span>`:''}</div>`;
}
const enrollmentOutcomes=[
 ['confirmed','Inscription confirmée pendant l’appel'],
 ['pending','Décision en attente'],
 ['declined','Refus pendant l’appel'],
];
function canRecordEnrollment(a){
 const kind=String(a?.location?.kind||a?.location?.type||a?.location||'').toLowerCase().replace(/[_-]/g,' ');
 if(['zoom','google conference','google meet','microsoft teams conference','physical','in person'].includes(kind))return false;
 return Boolean(a?.id&&a.contact_id&&!C.external_meta&&isTelephoneAppointment(a)
  &&!['canceled','cancelled'].includes(a.status)&&Date.parse(a.start_time)<=Date.now());
}
function enrollmentOptions(value=''){
 return '<option value="">À renseigner</option>'+enrollmentOutcomes.map(([key,label])=>
  `<option value="${key}" ${key===value?'selected':''}>${label}</option>`).join('');
}
function appointmentEnrollmentControl(a){
 if(a.response_status!=='answered'||!canRecordEnrollment(a))return '';
 return `<label class="appointment-response" onclick="event.stopPropagation()"><span>Issue de l’appel</span><select data-appointment-enrollment="${esc(a.id)}">${enrollmentOptions(a.enrollment_outcome)}</select></label>`;
}
function appointmentResponseControl(a,label='Réponse'){
  if(a.identity_conflict)return '<span class="appointment-response">Identité Calendly à vérifier</span>';
  const noAnswerAvailable=!['canceled','cancelled'].includes(String(a.status||'active').toLowerCase());

  return `<label class="appointment-response" onclick="event.stopPropagation()"><span>${esc(label)}</span><select data-appointment-response="${esc(a.id)}"><option value="" ${!a.response_status?'selected':''}>À renseigner</option><option value="answered" ${a.response_status==='answered'?'selected':''}>A répondu</option><option value="no_answer" ${noAnswerAvailable?'':'disabled'} ${a.response_status==='no_answer'?'selected':''}>Sans réponse</option></select></label>${appointmentEnrollmentControl(a)}`;
}
function bindAppointmentResponseControls(items,onSaved){
  document.querySelectorAll('[data-appointment-enrollment]').forEach(select=>select.onchange=async event=>{
    event.stopPropagation();
    const appointment=items.find(item=>item.id===select.dataset.appointmentEnrollment);
    if(!appointment)return;
    const previous=appointment.enrollment_outcome||'';
    select.disabled=true;
    try{
      const updated=await api(`/api/crm/calendly/appointments/${encodeURIComponent(appointment.id)}`,{
        method:'PATCH',body:JSON.stringify({enrollment_outcome:select.value})
      });
      Object.assign(appointment,updated);
      if(onSaved)onSaved();
      toast('Issue de l’appel enregistrée');
    }catch(error){select.value=previous;toast(error.message,true)}
    finally{select.disabled=false}
  });
  document.querySelectorAll('[data-appointment-response]').forEach(select=>select.onchange=async event=>{
    event.stopPropagation();
    const appointment=items.find(item=>item.id===select.dataset.appointmentResponse),previous=appointment?.response_status||'';
    if(select.value==='answered'){
      const contact=contacts.find(c=>c.id===appointment?.contact_id) || (appointment?.contact?.id ? appointment.contact : null);
      if(!contact){select.value=previous;return toast('Contact associé introuvable',true)}
      select.disabled=true;
      callModal(contact,{appointment,onSaved:updated=>{
        if(appointment&&updated.appointment)Object.assign(appointment,updated.appointment);
        renderContactNextTelephoneAppointment(contact);
        select.disabled=false;
        if(onSaved)onSaved();
      },onCancel:()=>{select.value=previous;select.disabled=false}});
      return;
    }
    select.disabled=true;
    try{
      const updated=await api(`/api/crm/calendly/appointments/${select.dataset.appointmentResponse}`,{method:'PATCH',body:JSON.stringify({response_status:select.value,contact_id:appointment?.contact_id})});
      if(appointment)Object.assign(appointment,updated);
      const contact=contacts.find(c=>c.id===appointment?.contact_id);
      if(contact&&updated.contact)Object.assign(contact,updated.contact);
      if(contact)renderContactAppointmentSummary(contact);
      document.querySelector('#activityFilters')?.dispatchEvent(new Event('crm:refresh'));
      const sent=updated.delivery&&updated.delivery.sms&&updated.delivery.email;
      toast(select.value==='no_answer'?(sent?'Sans réponse : relance à J+7 et messages envoyés':'Relance à J+7 créée ; vérifiez les coordonnées ou la configuration des envois'):'Résultat du rendez-vous enregistré',select.value==='no_answer'&&!sent);
      if(onSaved)onSaved();
    }catch(e){select.value=previous;select.disabled=false;toast(e.message,true)}
  });
}
function calendlyActions(a,primary=false){
  return `<div class="appointment-actions">${a.reschedule_url?`<a class="btn ${primary?'blue':''}" href="${esc(a.reschedule_url)}" target="_blank" rel="noopener">Reprogrammer</a>`:''}${a.cancel_url?`<a class="btn danger-light" href="${esc(a.cancel_url)}" target="_blank" rel="noopener">Annuler</a>`:''}</div>`;
}
function calendlyAppointmentCard(a,tone){
  const date=calendlyDateParts(a.start_time);
  const labels={upcoming:'À venir',past:'Passé',canceled:'Annulé'};
  return `<article class="appointment-item ${tone}"><div class="appointment-date"><span>${date.day}</span><small>${esc(date.month)}</small><em>${date.time}</em></div><div class="appointment-main"><div class="appointment-item-top"><span class="appointment-status ${tone}">${labels[tone]}</span><time>${esc(date.short)}</time></div><b>${esc(a.name||'Rendez-vous Calendly')}</b>${calendlyMeta(a)}${appointmentResponseControl(a)}</div>${tone==='upcoming'?calendlyActions(a):''}</article>`;
}
function calendlyAppointmentSection(title,items,tone){
  if(!items.length)return'';
  const icons={upcoming:'↗',past:'✓',canceled:'×'};
  return `<section class="appointment-section ${tone}"><div class="appointment-section-head"><div><span class="section-icon" aria-hidden="true">${icons[tone]}</span><h3>${title}</h3></div><span class="section-count">${items.length}</span></div><div class="appointment-grid">${items.map(a=>calendlyAppointmentCard(a,tone)).join('')}</div></section>`;
}
function renderCalendlyAppointments(c,items,integration){
  const list=document.querySelector('#appointmentList'),box=document.querySelector('#calendlyIntegration');
  if(!list||!box)return;
  const now=Date.now();
  const ordered=sortedAppointments(items);
  const groups=calendlyAppointmentGroups(ordered,now);
  const{spotlight,past,canceled,historyCount}=calendlyAppointmentDisplay(groups);
  const nextCard=spotlight.length?spotlight.map(([label,a])=>`<section class="next-appointment"><div class="next-appointment-label"><span></span> ${label}</div><div class="next-appointment-content"><div class="next-date"><span>${calendlyDateParts(a.start_time).day}</span><small>${esc(calendlyDateParts(a.start_time).month)}</small></div><div class="next-main"><div class="next-relative">${calendlyRelativeLabel(a.start_time)}</div><h3>${esc(a.name||'Rendez-vous Calendly')}</h3><p>${calendlyDate(a.start_time)}</p>${calendlyMeta(a)}</div><div class="next-appointment-side">${appointmentResponseControl(a,'Résultat du rendez-vous')}${calendlyActions(a,true)}</div></div></section>`).join(''):`<section class="next-appointment-empty"><span class="empty-calendar" aria-hidden="true">◷</span><div><b>Aucun prochain rendez-vous</b><small>Planifiez un nouveau créneau directement depuis cette fiche.</small></div><button type="button" class="btn blue" id="emptyCalendlyBook">Planifier un rendez-vous</button></section>`;
  const sections=historyCount?`<details class="appointment-history"><summary>Voir tous les rendez-vous <span>${historyCount}</span></summary><div class="appointment-sections">${calendlyAppointmentSection('Rendez-vous passés',past,'past')}${calendlyAppointmentSection('Rendez-vous annulés',canceled,'canceled')}</div></details>`:'';
  list.innerHTML=nextCard+sections;
  if(!integration.configured){
    box.innerHTML=`<div class="integration-banner warning"><div><b>Jeton Calendly non configuré</b><span>Ajoutez CALENDLY_ACCESS_TOKEN dans Render pour activer l’intégration.</span></div></div>`;
  }else if(!integration.signing_key_configured){
    box.innerHTML=`<div class="integration-banner warning"><div><b>Clé de signature manquante</b><span>Ajoutez CALENDLY_WEBHOOK_SIGNING_KEY dans Render.</span></div></div>`;
  }else if(!integration.connected){
    box.innerHTML=`<div class="integration-banner"><div><b>Calendly est prêt à être relié</b><span>Activez l’import de tous les rendez-vous et l’écoute en temps réel.</span></div>${C.is_admin?'<button class="btn blue" id="setupCalendlyBtn">Activer Calendly</button>':''}</div>`;
  }else if(integration.refresh_in_progress){
    box.innerHTML='<div class="integration-banner success compact"><div><b>Calendly : actualisation en cours…</b><span>Les rendez-vous déjà synchronisés restent visibles.</span></div></div>';
  }else{
    box.innerHTML=`<div class="integration-banner success compact"><div><b>Calendly synchronisé ${relativeSync(integration.last_sync_at)}</b><span>Synchronisation automatique active</span></div></div>`;
  }
  if(integration.lookup_warning)box.insertAdjacentHTML('beforeend',`<div class="integration-banner warning"><div><b>Recherche Calendly incomplète</b><span>${esc(integration.lookup_warning)}</span></div></div>`);
  if(C.is_admin && integration.connected && !C.external_meta){
    box.insertAdjacentHTML('beforeend','<button type="button" class="btn" id="verifyCalendlyLinks">Vérifier les rattachements Calendly</button>');
    const verify=box.querySelector('#verifyCalendlyLinks');
    verify.onclick=async()=>{
      verify.disabled=true;
      let after='',checked=0,moved=0,pending=0;
      try{
        do{
          verify.textContent=`Vérification en cours · ${checked}`;
          const result=await api(`/api/crm/contacts/${encodeURIComponent(c.id)}/calendly/verify-links`,{method:'POST',body:JSON.stringify({after}),timeout:60000});
          checked+=result.checked;moved+=result.moved;pending+=result.pending;after=result.after;
        }while(after);
        await loadCalendlyAppointments(c);
        toast(`${checked} rendez-vous vérifiés · ${moved} rattachements corrigés${pending?' · '+pending+' à vérifier':''}`,Boolean(pending));
      }catch(error){toast(error.message,true)}
      finally{verify.disabled=false;verify.textContent='Vérifier les rattachements Calendly'}
    };
  }
  const setup=document.querySelector('#setupCalendlyBtn');
  if(setup)setup.onclick=()=>setupCalendly(c);
  const sync=document.querySelector('#syncCalendlyBtn');
  if(sync){sync.style.display=C.is_admin&&integration.connected?'inline-flex':'none';sync.disabled=!!integration.refresh_in_progress;sync.textContent=integration.refresh_in_progress?'Actualisation…':'↻ Actualiser'}
  const emptyBook=document.querySelector('#emptyCalendlyBook');
  if(emptyBook)emptyBook.onclick=event=>{event.preventDefault();event.stopPropagation();calendlyModal(c)};
  bindAppointmentResponseControls(ordered,()=>renderCalendlyAppointments(c,ordered,integration));
}
let calendlyLookupRevision=0;
async function loadCalendlyAppointments(c,manual=false){
  if(C.external_meta){renderCalendlyAppointments(c,c.appointments||[],{configured:true,connected:true,signing_key_configured:true});document.querySelector('#calendlySyncStatus').textContent='Rendez-vous enregistrés';return}
  if(new URLSearchParams(location.search).get('fiche')!==String(c.id))return;
  const revision=++calendlyLookupRevision;
  activeCalendlyContactId=String(c.id);
  const initialStatus=c.statut;
  const button=document.querySelector('#syncCalendlyBtn'),list=document.querySelector('#appointmentList');
  if(button&&manual){button.disabled=true;button.textContent='Recherche…'}
  try{
    const result=await api(`/api/crm/contacts/${c.id}/calendly/appointments${manual?'?refresh=1':''}`,manual?{timeout:60000}:{});
    if(revision!==calendlyLookupRevision||activeCalendlyContactId!==String(c.id)||new URLSearchParams(location.search).get('fiche')!==String(c.id))return;
    if(result.contact_status&&c.statut===initialStatus){
      c.statut=result.contact_status;
      mergeContactInStore(c.id,{statut:c.statut});
    }
    const appointments=result.appointments||[];
    replaceContactAppointments(c.id,appointments);
    updateVisibleAppointmentData();
    renderCalendlyAppointments(c,appointments,result.integration||{});
  }catch(e){
    if(revision!==calendlyLookupRevision||new URLSearchParams(location.search).get('fiche')!==String(c.id))return;
    if(manual){
      const box=document.querySelector('#calendlyIntegration');
      if(box){box.querySelector('.calendly-lookup-warning')?.remove();box.insertAdjacentHTML('beforeend',`<div class="integration-banner warning calendly-lookup-warning"><div><b>Actualisation Calendly impossible</b><span>${esc(e.message)} Les rendez-vous déjà enregistrés restent affichés.</span></div><button class="btn" id="retryCalendlyLookup" type="button">Réessayer</button></div>`);document.querySelector('#retryCalendlyLookup').onclick=()=>loadCalendlyAppointments(c,true)}
    }else if(list)list.innerHTML=`<div class="activity-empty error-text">${esc(e.message)}</div>`;
  }finally{if(button&&manual){button.disabled=false;button.textContent='↻ Actualiser'}}
}
async function setupCalendly(c){
  const button=document.querySelector('#setupCalendlyBtn');
  if(button){button.disabled=true;button.textContent='Activation…'}
  try{
    const result=await api('/api/crm/calendly/setup',{method:'POST',body:'{}'});
    if(result.warning)toast(result.warning);
    await loadCalendlyAppointments(c,true);
    toast('Calendly activé');
  }catch(e){toast(e.message,true);if(button){button.disabled=false;button.textContent='Activer Calendly'}}
}
function calendlyQuestionHtml(question,c){
  const required=question.required?' required':'';
  const marker=question.required?' *':'';
  const value=question.type==='phone_number'?esc(c.telephone||''):'';
  if(question.type==='single_select')return `<div class="field full"><label>${esc(question.name)}${marker}</label><select data-question-position="${question.position}"${required}><option value="">— Choisir —</option>${(question.answer_choices||[]).map(x=>`<option value="${esc(x)}">${esc(x)}</option>`).join('')}</select></div>`;
  if(question.type==='multi_select')return `<div class="field full"><label>${esc(question.name)}${marker}</label><select multiple size="${Math.min(5,Math.max(2,(question.answer_choices||[]).length))}" data-question-position="${question.position}"${required}>${(question.answer_choices||[]).map(x=>`<option value="${esc(x)}">${esc(x)}</option>`).join('')}</select><small class="field-help">Maintenez Ctrl ou ⌘ pour choisir plusieurs réponses.</small></div>`;
  if(question.type==='text')return `<div class="field full"><label>${esc(question.name)}${marker}</label><textarea data-question-position="${question.position}"${required}></textarea></div>`;
  return `<div class="field full"><label>${esc(question.name)}${marker}</label><input type="${question.type==='phone_number'?'tel':'text'}" value="${value}" data-question-position="${question.position}"${required}></div>`;
}
async function calendlyModal(c){
  if(calendlyBookingsInFlight.has(String(c.id)))return toast('Une réservation est en cours ou reste à confirmer. Vérifiez les rendez-vous dans Calendly avant de recommencer.',true);
  if(C.external_meta){try{Object.assign(c,await window.CRMExternalMeta.flush(c.id))}catch(error){return toast(error.message,true)}}
  if(!c.mail)return toast('Ajoutez d’abord l’adresse e-mail de la personne.',true);
  modal('Planifier un rendez-vous',`<div class="calendly-booking-loading"><span class="sync-spinner" aria-hidden="true"></span><div><b>Préparation du rendez-vous</b><small>Chargement du type adapté à la formation et des disponibilités…</small></div></div>`,`<button class="btn" id="calCancel">Annuler</button><button class="btn blue" id="calBook" disabled>Confirmer le rendez-vous</button>`,'calendly-modal');
  const dialog=document.querySelector('.calendly-modal');
  const cancelButton=dialog.querySelector('#calCancel');
  cancelButton.onclick=closeModal;
  const bookButton=dialog.querySelector('#calBook');
  try{
    const types=await api(`/api/crm/calendly/event-types?formation=${encodeURIComponent(c.formation||'')}`);
    if(!types.length)throw Error(`Aucun type de rendez-vous Calendly actif ne correspond à la formation ${c.formation||'renseignée'}.`);
    let rangeStart=new Date(),selectedStart='',selectedType=types[0];
    rangeStart.setHours(0,0,0,0);
    dialog.querySelector('.modal-body').innerHTML=`<div class="calendly-booking-intro"><div><span>RENDEZ-VOUS CALENDLY</span><h3>Choisissez le meilleur créneau</h3><p>Le rendez-vous sera créé directement dans Calendly et ajouté à la fiche de ${esc(displayName(c))}.</p></div><div class="calendly-booking-progress" aria-label="Étapes de réservation"><span class="active"><b>1</b> Type</span><span><b>2</b> Créneau</span><span><b>3</b> Détails</span></div></div><div class="calendly-booking-grid"><section class="calendly-booking-choice"><div class="field"><label>Type de rendez-vous</label><select id="calEventType">${types.map((t,i)=>`<option value="${i}">${esc(t.name)}${t.duration?` · ${t.duration} min`:''}${t.profile?.name?` · ${esc(t.profile.name)}`:''}</option>`).join('')}</select></div><div id="calTypeInfo"></div><div class="availability-nav"><button class="btn" id="calPrev">← 7 jours</button><b id="calRange" aria-live="polite"></b><button class="btn" id="calNext">7 jours →</button></div><div id="calSlots" class="cal-slots" aria-live="polite"><div class="activity-empty">Chargement des disponibilités…</div></div></section><aside><div class="booking-person"><span class="avatar">${initials(c)}</span><div><b>${esc(displayName(c))}</b><small>${esc(c.mail)}${c.telephone?` · ${esc(c.telephone)}`:''}</small></div></div><div id="calLocationFields"></div><div class="fields calendly-questions" id="calQuestions"></div></aside></div>`;
    const typeSelect=document.querySelector('#calEventType'),slots=document.querySelector('#calSlots'),rangeLabel=document.querySelector('#calRange');
    const renderLocationFields=()=>{
      const root=document.querySelector('#calLocationFields'),locations=selectedType.locations||[];
      if(!locations.length){root.innerHTML='';return}
      const options=locations.map((location,i)=>`<option value="${i}">${esc({outbound_call:'Appel sortant',inbound_call:'Appel entrant',zoom_conference:'Zoom',google_conference:'Google Meet',microsoft_teams_conference:'Microsoft Teams',physical:'Sur place',custom:'Lieu personnalisé',ask_invitee:'Lieu choisi'}[location.kind]||location.kind)}</option>`).join('');
      root.innerHTML=`<div class="field"><label>Mode du rendez-vous</label><select id="calLocationKind">${options}</select></div><div id="calLocationValue"></div>`;
      const renderValue=()=>{const location=locations[Number(document.querySelector('#calLocationKind').value)]||locations[0],target=document.querySelector('#calLocationValue');if(location.kind==='outbound_call')target.innerHTML=`<div class="field"><label>Numéro à appeler</label><input id="calLocationText" type="tel" value="${esc(c.telephone||'')}"></div>`;else if(location.kind==='ask_invitee')target.innerHTML='<div class="field"><label>Lieu ou moyen de contact</label><input id="calLocationText" placeholder="Adresse, téléphone ou lien…"></div>';else target.innerHTML=location.location?`<p class="location-summary">${esc(location.location)}</p>`:''};
      document.querySelector('#calLocationKind').onchange=renderValue;renderValue();
    };
    const renderType=()=>{
      selectedType=types[Number(typeSelect.value)]||types[0];selectedStart='';bookButton.disabled=true;
      const unavailable=selectedType.is_paid||selectedType.booking_method==='poll';
      document.querySelector('#calPrev').disabled=unavailable;
      document.querySelector('#calNext').disabled=unavailable;
      document.querySelector('#calTypeInfo').innerHTML=unavailable?`<div class="integration-banner warning"><div><b>Réservation directe indisponible</b><span>${selectedType.is_paid?'Ce type demande un paiement Calendly.':'Ce type est un sondage de dates.'}</span></div>${selectedType.scheduling_url?`<a class="btn" target="_blank" rel="noopener" href="${esc(selectedType.scheduling_url)}">Ouvrir Calendly</a>`:''}</div>`:`<p class="type-summary">${selectedType.duration?`${selectedType.duration} minutes · `:''}${selectedType.kind==='group'?'Rendez-vous collectif':'Rendez-vous individuel'}</p>`;
      document.querySelector('#calQuestions').innerHTML=(selectedType.custom_questions||[]).filter(q=>q.enabled).map(q=>calendlyQuestionHtml(q,c)).join('');
      renderLocationFields();
      if(unavailable){slots.innerHTML='<div class="activity-empty">Utilisez le lien Calendly de ce type de rendez-vous.</div>';return}
      loadSlots();
    };
    const loadSlots=async()=>{
      selectedStart='';bookButton.disabled=true;slots.innerHTML='<div class="activity-empty">Chargement des disponibilités…</div>';
      const today=new Date();today.setHours(0,0,0,0);document.querySelector('#calPrev').disabled=rangeStart<=today;
      const windowEnd=new Date(rangeStart);windowEnd.setDate(windowEnd.getDate()+CALENDLY_AVAILABILITY_WINDOW_DAYS);
      const actualStart=rangeStart<=today?new Date():rangeStart;
      const maxCalendlyEnd=new Date(actualStart.getTime()+CALENDLY_AVAILABILITY_WINDOW_DAYS*86400000);
      const end=new Date(Math.min(windowEnd.getTime(),maxCalendlyEnd.getTime()));
      rangeLabel.textContent=`${rangeStart.toLocaleDateString('fr-FR',{day:'numeric',month:'short'})} – ${new Date(windowEnd.getTime()-86400000).toLocaleDateString('fr-FR',{day:'numeric',month:'short'})}`;
      try{
        const times=await api(`/api/crm/calendly/availability?event_type=${encodeURIComponent(selectedType.uri)}&start_time=${encodeURIComponent(actualStart.toISOString())}&end_time=${encodeURIComponent(end.toISOString())}`);
        const groups={};times.forEach(slot=>{const day=new Date(slot.start_time).toLocaleDateString('fr-FR',{weekday:'long',day:'numeric',month:'long'});(groups[day]??=[]).push(slot)});
        slots.innerHTML=times.length?Object.entries(groups).map(([day,daySlots])=>`<section class="slot-day"><h4>${esc(day)}</h4><div>${daySlots.map(slot=>`<button type="button" class="slot" data-slot="${esc(slot.start_time)}">${new Date(slot.start_time).toLocaleTimeString('fr-FR',{hour:'2-digit',minute:'2-digit'})}</button>`).join('')}</div></section>`).join(''):'<div class="activity-empty">Aucun créneau disponible sur cette période.</div>';
        document.querySelectorAll('[data-slot]').forEach(button=>button.onclick=()=>{if(calendlyBookingsInFlight.has(String(c.id)))return;document.querySelectorAll('[data-slot]').forEach(x=>x.classList.remove('selected'));button.classList.add('selected');selectedStart=button.dataset.slot;bookButton.disabled=false});
      }catch(e){slots.innerHTML=`<div class="activity-empty error-text">${esc(e.message)}</div>`}
    };
    typeSelect.onchange=renderType;
    document.querySelector('#calPrev').onclick=()=>{rangeStart.setDate(rangeStart.getDate()-CALENDLY_AVAILABILITY_WINDOW_DAYS);const today=new Date();today.setHours(0,0,0,0);if(rangeStart<today)rangeStart=today;loadSlots()};
    document.querySelector('#calNext').onclick=()=>{rangeStart.setDate(rangeStart.getDate()+CALENDLY_AVAILABILITY_WINDOW_DAYS);loadSlots()};
    bookButton.onclick=async()=>{
      if(calendlyBookingsInFlight.has(String(c.id)))return;
      if(!selectedStart)return toast('Choisissez un horaire.',true);
      const answers={};document.querySelectorAll('[data-question-position]').forEach(field=>{answers[field.dataset.questionPosition]=field.multiple?[...field.selectedOptions].map(x=>x.value):field.value});
      const locations=selectedType.locations||[],locationSelect=document.querySelector('#calLocationKind'),selectedLocation=locations[Number(locationSelect?.value||0)]||locations[0]||null;
      const location=selectedLocation?{kind:selectedLocation.kind,location:document.querySelector('#calLocationText')?.value||selectedLocation.location||''}:null;
      bookButton.disabled=true;bookButton.textContent='Création du rendez-vous…';
      calendlyBookingsInFlight.add(String(c.id));
      const controls=[...dialog.querySelectorAll('button,input,select,textarea')].map(control=>[control,control.disabled]);
      controls.forEach(([control])=>control.disabled=true);
      try{
        const result=await api(`/api/crm/contacts/${c.id}/calendly/appointments`,{method:'POST',timeout:110000,body:JSON.stringify({event_type:selectedType.uri,start_time:selectedStart,timezone:Intl.DateTimeFormat().resolvedOptions().timeZone||'Europe/Paris',location,answers})});
        calendlyBookingsInFlight.delete(String(c.id));
        if(C.external_meta&&window.CRMExternalMeta.finishBooking(result))return;
        Object.assign(c,result.contact||{});if(result.appointment){const index=crmAppointments.findIndex(item=>String(item.id)===String(result.appointment.id)),appointment={...result.appointment,contact:{id:c.id,prenom:c.prenom,nom:c.nom,formation:c.formation,telephone:c.telephone,mail:c.mail}};crmAppointments=index>=0?crmAppointments.map((row,i)=>i===index?appointment:row):[...crmAppointments,appointment];c.activity_counts={...(c.activity_counts||{}),appointments:crmAppointments.filter(item=>String(item.contact_id)===String(c.id)&&item.start_time&&!['canceled','cancelled'].includes(String(item.status||'active').toLowerCase())).length}}closeModal();showContact(c.id);toast('Rendez-vous Calendly planifié');
      }catch(e){
        const uncertain=e.reason==='booking_unconfirmed'||(!['calendly_rejected','calendly_unavailable'].includes(e.reason)&&(!e.status||e.status>=500));
        if(!uncertain)calendlyBookingsInFlight.delete(String(c.id));
        controls.forEach(([control,disabled])=>control.disabled=disabled);
        bookButton.disabled=uncertain;bookButton.textContent=uncertain?'Vérifiez la réservation dans Calendly':'Confirmer le rendez-vous';
        toast(uncertain?'La réservation n’a pas pu être confirmée. Vérifiez les rendez-vous dans Calendly avant toute nouvelle tentative.':e.message,true);
      }
    };
    renderType();
  }catch(e){dialog.querySelector('.modal-body').innerHTML=`<div class="activity-empty error-text">${esc(e.message)}</div>`;bookButton.style.display='none'}
}
async function convertContact(c){if(c.statut==='Converti')return toast('Cette piste est déjà convertie.');const controls=[document.querySelector('#convertBtn'),...document.querySelectorAll('[data-primary-step="Converti"]')].filter(Boolean);controls.forEach(control=>control.disabled=true);try{const result=await api(`/api/crm/contacts/${c.id}/convertir`,{method:'POST'});Object.assign(c,result.contact);mergeContactInStore(c.id,result.contact);await showContact(c.id);toast('Piste convertie')}catch(e){controls.forEach(control=>control.disabled=false);toast(e.message,true)}}
function formatVoiceDictation(value,capitalizeFirst=true){
 let text=String(value||'').trim();
 const commands=[
  [/(?:^|\s)nouveau paragraphe[,.!?;:]?(?=\s|$)/giu,'\n\n'],
  [/(?:^|\s)(?:(?:à|a) la ligne|nouvelle ligne|retour (?:à|a) la ligne)[,.!?;:]?(?=\s|$)/giu,'\n'],
  [/(?:^|\s)point d[’']interrogation[,.!?;:]?(?=\s|$)/giu,'?'],
  [/(?:^|\s)point d[’']exclamation[,.!?;:]?(?=\s|$)/giu,'!'],
  [/(?:^|\s)point[- ]virgule[,.!?;:]?(?=\s|$)/giu,';'],
  [/(?:^|\s)deux[- ]points?[,.!?;:]?(?=\s|$)/giu,':'],
  [/(?:^|\s)virgule[,.!?;:]?(?=\s|$)/giu,','],
  [/(?:^|\s)point[,.!?;:]?(?=\s|$)/giu,'.'],
 ];
 commands.forEach(([pattern,replacement])=>{text=text.replace(pattern,replacement)});
 text=text
  .replace(/[ \t]+([,.;:!?])/g,'$1')
  .replace(/([,;:])(?=[^\s\n])/g,'$1 ')
  .replace(/([.!?])(?=[^\s\n])/g,'$1 ')
  .replace(/[ \t]*\n[ \t]*/g,'\n')
  .replace(/\n{3,}/g,'\n\n')
  .replace(/[ \t]{2,}/g,' ')
  .replace(/^[ \t]+|[ \t]+$/g,'');
 return text.replace(/(^|[.!?]\s+|\n+)([a-zà-öø-ÿ])/g,(match,prefix,letter)=>{
  if(!prefix&&!capitalizeFirst)return match;
  return prefix+letter.toLocaleUpperCase('fr-FR')
 })
}
let activeVoiceDictationStop=null;
function stopActiveVoiceDictation(){
 const stop=activeVoiceDictationStop;
 activeVoiceDictationStop=null;
 if(stop)stop()
}
function bindVoiceDictation(field,button,status,options={}){
 const SpeechRecognition=window.SpeechRecognition||window.webkitSpeechRecognition,label=button.querySelector('[data-voice-label]'),idleLabel=label.textContent.trim()||'Dicter le résumé';
 if(!SpeechRecognition){
  button.disabled=true;
  button.title='La dictée vocale nécessite Chrome ou Edge.';
  label.textContent='Dictée indisponible';
  status.textContent='La dictée vocale nécessite Chrome ou Edge.';
  const destroy=()=>{button.onclick=null};
  destroy.stop=()=>{};
  destroy.whenSettled=()=>Promise.resolve();
  return destroy
 }
 const recognition=new SpeechRecognition();
 recognition.lang='fr-FR';
 recognition.continuous=true;
 recognition.interimResults=true;
 recognition.maxAlternatives=1;
 const onComplete=typeof options.onComplete==='function'?options.onComplete:null;
 let listening=false,stopping=false,correcting=false,destroyed=false,baseText='',finalText='',lastError='',sessionChanged=false,completeAfterEnd=false,completionPromise=Promise.resolve(),resolveCompletion=null,stopTimer=null;
 const combine=(first,second)=>[first,second].filter(Boolean).join(first&&second?' ':'');
 const setListening=value=>{
  listening=value;
  button.classList.toggle('is-listening',value);
  button.setAttribute('aria-pressed',String(value));
  label.textContent=value?'Arrêter la dictée':idleLabel;
  status.textContent=value?'Écoute en cours… Dites « point », « virgule » ou « à la ligne ».':'Dites « point », « virgule » ou « à la ligne » pour ponctuer.'
 };
 const releaseActive=()=>{if(activeVoiceDictationStop===stopListening)activeVoiceDictationStop=null};
 const stopListening=(complete=false)=>{
  if(!listening||stopping)return;
  stopping=true;
  completeAfterEnd=Boolean(complete&&onComplete&&(sessionChanged||options.waitForEnd));
  if(completeAfterEnd)completionPromise=new Promise(resolve=>{resolveCompletion=resolve});
  // Some browsers never deliver onend after stop. Preserve the visible words and settle.
  stopTimer=setTimeout(()=>{if(stopping&&!destroyed){try{recognition.abort()}catch(_){}if(stopping)recognition.onend()}},4000);
  try{recognition.stop()}catch(_){
   clearTimeout(stopTimer);stopping=false;
   recognition.abort();
   completeAfterEnd=false;
   setListening(false);
   releaseActive();
   if(resolveCompletion){resolveCompletion();resolveCompletion=null}
  }
 };
 const completeDictation=()=>{
  correcting=true;
  const resolve=resolveCompletion;
  resolveCompletion=null;
  const raw=field.value;
  button.disabled=true;
  status.textContent='Correction automatique de la dictée…';
  Promise.resolve().then(()=>onComplete(raw)).then(corrected=>{
   const value=String(corrected||'').trim();
   if(destroyed)return;
   if(field.value!==raw){
    status.textContent='Votre modification a été conservée ; la correction tardive n’a pas été appliquée.';
    return
   }
   if(!value){
    status.textContent='Correction automatique indisponible : la dictée brute a été conservée.';
    return
   }
   field.value=value;
   field.dispatchEvent(new Event('input',{bubbles:true}));
   field.scrollTop=field.scrollHeight;
   status.textContent='Dictée corrigée automatiquement. Relisez-la avant de continuer.'
  }).catch(()=>{
   if(!destroyed)status.textContent='Correction automatique indisponible : la dictée brute a été conservée.'
  }).finally(()=>{
   correcting=false;
   if(!destroyed)button.disabled=false;
   if(resolve)resolve()
  })
 };
 const render=interim=>{
  const capitalizeFirst=!baseText||/[.!?]\s*$|\n\s*$/.test(baseText),dictated=formatVoiceDictation(combine(finalText,interim),capitalizeFirst);
  field.value=!baseText?dictated:!dictated?baseText:baseText+(dictated.startsWith('\n')||/\n\s*$/.test(baseText)?'':' ')+dictated;
  field.dispatchEvent(new Event('input',{bubbles:true}));
  field.scrollTop=field.scrollHeight
 };
 const errorMessage=error=>({
  'not-allowed':'Autorisez l’accès au micro dans Chrome (icône à gauche de l’adresse), puis réessayez.',
  'service-not-allowed':'Autorisez l’accès au micro dans Chrome (icône à gauche de l’adresse), puis réessayez.',
  'audio-capture':'Aucun microphone n’a été détecté. Vérifiez le micro de l’ordinateur.',
  'network':'La dictée vocale est momentanément indisponible. Vérifiez votre connexion.',
  'no-speech':'Je n’ai rien entendu. Cliquez sur le micro et recommencez.'
 }[error]||'La dictée vocale s’est interrompue. Réessayez.');
 recognition.onstart=()=>{if(!destroyed)setListening(true)};
 recognition.onresult=event=>{
  if(destroyed||(!listening&&!stopping))return;
  // results is the full session snapshot, not a stream of new words. Rebuild it
  // so repeated finals and revised interim results never duplicate a sentence.
  finalText='';
  let interim='';
  for(let index=0;index<event.results.length;index++){
   const text=String(event.results[index][0]?.transcript||'').trim();
   if(!text)continue;
   if(event.results[index].isFinal)finalText=combine(finalText,text);
   else interim=combine(interim,text)
   sessionChanged=true
  }
  render(interim)
 };
 recognition.onerror=event=>{
  if(destroyed||event.error==='aborted')return;
  const message=errorMessage(event.error);
  completeAfterEnd=false;
  clearTimeout(stopTimer);stopping=false;
  if(resolveCompletion){resolveCompletion();resolveCompletion=null}
  lastError=message;
  setListening(false);
  releaseActive();
  status.textContent=message;
  if(event.error!=='no-speech')toast(message,true)
 };
 recognition.onend=()=>{
  if(destroyed)return;
  const mustComplete=completeAfterEnd||Boolean(options.completeOnEnd&&sessionChanged&&onComplete&&!lastError);
  const hasDictation=sessionChanged;sessionChanged=false;
  clearTimeout(stopTimer);stopping=false;
  if(mustComplete&&!resolveCompletion)completionPromise=new Promise(resolve=>{resolveCompletion=resolve});
  completeAfterEnd=false;
  setListening(false);
  releaseActive();
  if(lastError){status.textContent=lastError;lastError='';return}
  if(mustComplete&&hasDictation)completeDictation();
  else if(resolveCompletion){resolveCompletion();resolveCompletion=null}
 };
 button.onclick=()=>{
  if(stopping||correcting||button.disabled)return;
  if(listening){
   stopListening(true);
   return
  }
  stopActiveVoiceDictation();
  baseText=field.value.replace(/[ \t]+$/,'');
  finalText='';
  lastError='';
  sessionChanged=false;
  completionPromise=Promise.resolve();
  activeVoiceDictationStop=stopListening;
  setListening(true);
  try{recognition.start()}catch(_){
   setListening(false);
   releaseActive();
   toast('Impossible de démarrer la dictée vocale. Réessayez.',true)
  }
 };
 const destroy=()=>{
  if(destroyed)return;
  destroyed=true;
  clearTimeout(stopTimer);
  if(resolveCompletion){resolveCompletion();resolveCompletion=null}
  button.onclick=null;
  releaseActive();
  if(listening){try{recognition.abort()}catch(_){}}
  listening=false
 };
 destroy.stop=stopListening;
 destroy.isProcessing=()=>stopping||correcting;
 destroy.whenSettled=()=>completionPromise;
 return destroy
}
const CRM_CALL_DRAFT_PREFIX='crm-call-draft-v1';
const callDraftMemory=new Map();
let activeCallComposerKey='',activeCallComposerClose=null,activeCallComposerExpand=null;
function callDraftKey(c,options={}){
 const owner=String(C.user_email||C.user_name||'session'),context=options.appointment?.id?`appointment:${options.appointment.id}`:options.relance?.id?`relance:${options.relance.id}`:'manual';
 return`${CRM_CALL_DRAFT_PREFIX}:${encodeURIComponent(owner)}:${encodeURIComponent(c.id)}:${encodeURIComponent(context)}`
}
function readCallDraft(key){
 let draft=callDraftMemory.get(key)||null;
 try{
  const stored=localStorage.getItem(key),parsed=stored?JSON.parse(stored):null;
  if(parsed&&typeof parsed.text==='string'){draft=parsed;callDraftMemory.set(key,parsed)}
 }catch(_){/* Le brouillon mémoire reste disponible si le stockage local est indisponible. */}
 return draft&&typeof draft.text==='string'?draft:null
}
function saveCallDraft(key,text,outcome=''){
 const draft={text:String(text??''),outcome,updated_at:new Date().toISOString()};
 if(!draft.text&&!outcome){
  callDraftMemory.delete(key);
  try{localStorage.removeItem(key);return{...draft,persisted:true}}catch(_){return{...draft,persisted:false}}
 }
 callDraftMemory.set(key,draft);
 try{localStorage.setItem(key,JSON.stringify(draft));return{...draft,persisted:true}}catch(_){return{...draft,persisted:false}}
}
function clearCallDraft(key){
 callDraftMemory.delete(key);
 try{localStorage.removeItem(key)}catch(_){/* Le brouillon validé est déjà retiré de la mémoire. */}
}
function callModal(c,options={}){
 const draftKey=callDraftKey(c,options);
 if(activeCallComposerKey===draftKey&&activeCallComposerExpand){activeCallComposerExpand();return}
 if(activeCallComposerClose)activeCallComposerClose();
 stopActiveVoiceDictation();
 const restoredDraft=readCallDraft(draftKey),title=options.relance?'Consigner l’appel de relance':'Consigner un appel';
 const outcomeField=canRecordEnrollment(options.appointment)
  ?`<label class="field">Issue de l’appel<select id="callEnrollment">${enrollmentOptions(restoredDraft?.outcome??options.appointment.enrollment_outcome)}</select></label>`:'';
 callComposerRoot.innerHTML=`<div class="modal-bg call-composer-bg"><div class="modal call-modal" role="dialog" aria-modal="true" aria-labelledby="callComposerTitle" data-call-draft-key="${esc(draftKey)}"><div class="modal-head"><div class="call-composer-heading"><h2 id="callComposerTitle">${title}</h2><small><span>${esc(displayName(c))}</span><span aria-hidden="true">•</span><span id="callDraftMiniStatus">Brouillon auto-enregistré</span></small></div><button class="call-modal-minimize" id="minimizeCall" type="button" aria-expanded="true"><span class="call-modal-minimize-icon" aria-hidden="true">—</span><span data-call-minimize-label>Réduire</span></button><button class="close" type="button" aria-label="Fermer la consignation — le brouillon sera conservé" title="Fermer (brouillon conservé)">×</button></div><div class="modal-body"><div class="field"><label>Date de l’appel</label><input value="${new Date().toLocaleString('fr-FR')}" disabled></div>${options.relance?'<div class="relance-call-context"><span>✓</span><p>Après validation, cette relance sera classée dans « A répondu ».</p></div>':''}${outcomeField}<div class="field call-note-field"><div class="field-label-row call-note-heading"><label for="callNote">Compte-rendu</label><button class="voice-input-button" id="dictateCall" type="button" aria-pressed="false"><span class="voice-input-icon" aria-hidden="true"></span><span data-voice-label>Dicter le résumé</span></button></div><textarea id="callNote" placeholder="Résumez votre échange, les besoins et les prochaines étapes…">${esc(restoredDraft?.text||'')}</textarea><small class="voice-input-status" id="dictateCallStatus" aria-live="polite">Dites « point », « virgule » ou « à la ligne » pour ponctuer.</small><small class="call-draft-status" id="callDraftStatus" aria-live="polite">${restoredDraft?'Brouillon précédent restauré.':'Votre brouillon est enregistré automatiquement pendant la saisie.'}</small></div>${crmPresetMarkup('call_note_presets')}</div><div class="modal-foot"><button class="btn" id="aiBtn">✦ Reformuler avec l’IA</button><button class="btn blue" id="logCall">Consigner l’appel</button></div></div></div>`;
 const background=callComposerRoot.querySelector('.call-composer-bg'),dialog=callComposerRoot.querySelector('.call-modal'),body=dialog.querySelector('.modal-body'),foot=dialog.querySelector('.modal-foot'),heading=dialog.querySelector('.modal-head'),callNote=dialog.querySelector('#callNote'),voiceButton=dialog.querySelector('#dictateCall'),voiceStatus=dialog.querySelector('#dictateCallStatus'),draftStatus=dialog.querySelector('#callDraftStatus'),miniStatus=dialog.querySelector('#callDraftMiniStatus'),minimizeButton=dialog.querySelector('#minimizeCall'),minimizeLabel=minimizeButton.querySelector('[data-call-minimize-label]'),minimizeIcon=minimizeButton.querySelector('.call-modal-minimize-icon'),closeButton=dialog.querySelector('.close'),aiButton=dialog.querySelector('#aiBtn'),logButton=dialog.querySelector('#logCall');
 const stopVoiceDictation=bindVoiceDictation(callNote,voiceButton,voiceStatus,{onComplete:C.external_meta?null:async text=>(await api('/api/crm/reformuler',{method:'POST',body:JSON.stringify({texte:text,mode:'correction_dictee'})})).texte});
 const outcomeInput=dialog.querySelector('#callEnrollment');
 const persistDraft=()=>{
  const saved=saveCallDraft(draftKey,callNote.value,outcomeInput?.value||''),time=new Intl.DateTimeFormat('fr-FR',{hour:'2-digit',minute:'2-digit'}).format(new Date(saved.updated_at));
  draftStatus.textContent=saved.persisted?`Brouillon enregistré automatiquement à ${time}.`:'Brouillon conservé dans cet onglet ; le stockage de ce navigateur est indisponible.';
  miniStatus.textContent=saved.persisted?`Enregistré à ${time}`:'Conservé dans cet onglet'
 };
 const setMinimized=minimized=>{
  if(minimized&&voiceButton.getAttribute('aria-pressed')==='true')stopVoiceDictation.stop(false);
  persistDraft();
  background.classList.toggle('is-minimized',minimized);
  dialog.classList.toggle('is-minimized',minimized);
  dialog.setAttribute('aria-modal',String(!minimized));
  body.hidden=minimized;foot.hidden=minimized;
  minimizeButton.setAttribute('aria-expanded',String(!minimized));
  minimizeLabel.textContent=minimized?'Reprendre':'Réduire';
  minimizeIcon.textContent=minimized?'↗':'—';
  if(!minimized){callNote.focus();callNote.setSelectionRange(callNote.value.length,callNote.value.length)}
 };
 const dismiss=({cancelled=true,preserveDraft=true}={})=>{
  if(activeCallComposerKey!==draftKey)return;
  if(preserveDraft)persistDraft();
  stopVoiceDictation();
  callComposerRoot.innerHTML='';
  activeCallComposerKey='';activeCallComposerClose=null;activeCallComposerExpand=null;
  if(cancelled&&options.onCancel)options.onCancel()
 };
 activeCallComposerKey=draftKey;activeCallComposerClose=dismiss;activeCallComposerExpand=()=>setMinimized(false);
 callNote.addEventListener('input',persistDraft);
 outcomeInput?.addEventListener('change',persistDraft);
 bindCrmPresetGroup('call_note_presets',callNote);
 minimizeButton.onclick=()=>setMinimized(!dialog.classList.contains('is-minimized'));
 heading.onclick=event=>{if(dialog.classList.contains('is-minimized')&&!event.target.closest('button'))setMinimized(false)};
 closeButton.onclick=()=>dismiss();
 aiButton.onclick=async()=>{if(voiceButton.getAttribute('aria-pressed')==='true')stopVoiceDictation.stop(false);await stopVoiceDictation.whenSettled();if(!callNote.value.trim())return toast('Saisissez d’abord une note',true);aiButton.disabled=true;aiButton.textContent='Reformulation…';try{callNote.value=(await api('/api/crm/reformuler',{method:'POST',body:JSON.stringify({texte:callNote.value})})).texte;callNote.dispatchEvent(new Event('input',{bubbles:true}))}catch(e){toast(e.message,true)}finally{aiButton.disabled=false;aiButton.textContent='✦ Reformuler avec l’IA'}};
 logButton.onclick=async()=>{logButton.disabled=true;if(voiceButton.getAttribute('aria-pressed')==='true')stopVoiceDictation.stop(true);await stopVoiceDictation.whenSettled();const outcome=outcomeInput?.value;const note=callNote.value.trim()||enrollmentOutcomes.find(([value])=>value===outcome)?.[1];if(!note){logButton.disabled=false;return toast('Saisissez un compte-rendu ou choisissez une issue',true)}try{const result=await api(`/api/crm/contacts/${c.id}/appel`,{method:'POST',body:JSON.stringify({commentaire:note,appointment_id:options.appointment?.id,relance_id:options.relance?.id,...(outcomeInput&&outcome!==(options.appointment.enrollment_outcome||'')?{enrollment_outcome:outcome}:{})})});Object.assign(c,result.contact||result);mergeContactInStore(c.id,result.contact||result);clearCallDraft(draftKey);dismiss({cancelled:false,preserveDraft:false});if(options.onSaved)options.onSaved(result);showContact(c.id,options.returnTab||'contactInfoTab');const sent=result.delivery?.sms&&result.delivery?.email;toast(options.appointment?(sent?'Appel consigné ; e-mail et SMS envoyés':'Appel consigné ; vérifiez les coordonnées ou la configuration des envois'):options.relance?'Appel consigné · relance classée « A répondu »':'Appel consigné',!!options.appointment&&!sent)}catch(e){logButton.disabled=false;persistDraft();toast(e.message,true)}};
 if(restoredDraft)callNote.setSelectionRange(callNote.value.length,callNote.value.length);
}
function metaTemplatesForContact(contact,type){
 const formation=String(contact.formation||'').trim().toUpperCase();
 const meta=[contact.origine,contact.source].some(value=>String(value||'').trim().toUpperCase()==='META');
 return (templates.automatic_meta||[]).filter(template=>
  template.type===type&&(template.formation===formation||(meta&&!formation&&template.formation==='A3P'))&&
  (meta||formation==='A3P')
 );
}
function templateMessageBody(template){
 let body=template.message_source??template.contenu;
 for(const [amount,variable] of Object.entries(template.fee_variables||{}))body=body.replaceAll(amount,variable);
 return body;
}
function messageTemplateOptions(list,formation,showOthers=false){
 const name=String(formation||'').trim(),needle=name.toLocaleLowerCase('fr-FR'),isMetaTemplate=x=>String(x.id||'').startsWith('automatic-meta-'),isRelaunch=x=>x.relance_choice==='appointment'||String(x.nom||'').trim().toLocaleLowerCase('fr-FR')==='relance';
 const meta=list.filter(isMetaTemplate),common=list.filter(x=>!isMetaTemplate(x)&&isRelaunch(x)),matching=needle?list.filter(x=>!isMetaTemplate(x)&&!isRelaunch(x)&&String(x.nom||'').toLocaleLowerCase('fr-FR').includes(needle)):[],others=list.filter(x=>!meta.includes(x)&&!common.includes(x)&&!matching.includes(x)),option=x=>`<option value="${esc(x.id)}">${esc(x.nom)}</option>`;
 let html='<option value="">Message libre</option>';
 if(meta.length)html+=`<optgroup label="Messages META ${esc(meta[0].formation)}">${meta.map(option).join('')}</optgroup>`;
 if(common.length)html+=`<optgroup label="Tous les parcours">${common.map(option).join('')}</optgroup>`;
 if(name&&matching.length)html+=`<optgroup label="Modèles ${esc(name)}">${matching.map(option).join('')}</optgroup>`;
 if(showOthers&&others.length)html+=`<optgroup label="Autres modèles">${others.map(option).join('')}</optgroup>`;
 else if(others.length)html+='<option value="__other_templates__">Autres modèles…</option>';
 return html
}
function smsPreviewHtml(content){
 const message=document.createElement('div');
 message.textContent=content;
 return `<style>html,body{margin:0}.sms-preview{box-sizing:border-box;min-height:100vh;padding:48px 24px;background:#f5f7fb;font-family:Arial,sans-serif;color:#172033}.sms-preview-label{margin:0 auto 12px;max-width:420px;color:#718096;font-size:12px;font-weight:700;text-transform:uppercase;letter-spacing:.08em}.sms-preview-bubble{max-width:420px;margin:auto;padding:16px 18px;border-radius:20px 20px 5px 20px;background:#356ae6;color:#fff;white-space:pre-wrap;overflow-wrap:anywhere;line-height:1.45;box-shadow:0 8px 24px #356ae633}.sms-preview small{display:block;max-width:420px;margin:10px auto;color:#718096;text-align:right}</style><div class="sms-preview"><p class="sms-preview-label">Aperçu du SMS</p><div class="sms-preview-bubble">${message.innerHTML}</div><small>${String(content||'').length} caractère(s)</small></div>`}
const freeEmailFields=[['HEADER_TITLE','Titre du bandeau'],['HEADER_SUBTITLE','Sous-titre'],['HEADER_TAGLINE','Accroche du bandeau'],['GREETING','Formule de salutation'],['SIGNATURE','Signature',true],['FOOTER_TAGLINE','Accroche en bas du mail'],['FOOTER_DETAILS','Coordonnées et mentions',true],['FOOTER_NOTICE','Texte complémentaire',true],['BRAND','Nom au-dessus du titre'],['WEBSITE_LABEL','Texte du lien vers le site']];
function freeEmailPattern(key){return new RegExp(`<!-- EMAIL_${key}_START -->([\\s\\S]*?)<!-- EMAIL_${key}_END -->`)}
function freeEmailFieldText(html,key){
 const container=document.createElement('div');container.innerHTML=html;
 if(key==='SIGNATURE')container.querySelector('td[width="48"]')?.remove();
 return emailContentToText(container.innerHTML).replace(/\n[ \t]+/g,'\n').replace(/[ \t]+\n/g,'\n').trim()
}
function freeEmailFieldsMarkup(starter,values={}){
 const fields=freeEmailFields.map(([key,label,multiline])=>{
  const match=starter.match(freeEmailPattern(key));if(!match)return '';
  const value=values[key]??freeEmailFieldText(match[1],key),id=`freeEmail${key}`;
  return `<div class="field"><label for="${id}">${label}</label>${multiline?`<textarea id="${id}" data-free-email-field="${key}" rows="4" style="min-height:100px">${esc(value)}</textarea>`:`<input id="${id}" data-free-email-field="${key}" value="${esc(value)}">`}</div>`
 });
 return `<fieldset class="email-header-fields" id="freeEmailLayout"><legend>Personnaliser le mail libre</legend><small class="field-help">Modifiez ou effacez les textes pour cet envoi. Les variables {{ prenom }} et {{ formation }} sont remplacées automatiquement.</small>${fields.slice(0,3).join('')}<details class="email-code-details"><summary>Salutation, signature et pied de page</summary>${fields.slice(3).join('')}</details></fieldset>`
}
function buildFreeEmailHtml(starter,content,values){
 let html=starter;
 freeEmailFields.forEach(([key])=>{
  const pattern=freeEmailPattern(key),match=html.match(pattern);
  if(match&&Object.hasOwn(values,key)&&values[key]!==freeEmailFieldText(match[1],key)){
   const text=esc(values[key]).replace(/\r\n?|\n/g,'<br>');
   html=html.replace(pattern,()=>`<!-- EMAIL_${key}_START -->${text}<!-- EMAIL_${key}_END -->`)
  }
 });
 const body=/<\/?[a-z][^>]*>/i.test(content)?content:emailContentToHtml(content);
 return html.replace(emailContentPattern,()=>`<!-- EMAIL_CONTENT_START -->${body}<!-- EMAIL_CONTENT_END -->`)
}
function withMessageTemplates(open){
 const url=location.href;
 if(!templatesRequest){
  templatesRequest=api('/api/crm/templates').then(rows=>{templates=rows;templatesLoaded=true}).finally(()=>{templatesRequest=null});
 }
 templatesRequest.then(()=>{if(location.href===url)open()}).catch(error=>toast(error.message,true));
}
function messageModal(c,type,draft={}){
 if(!templatesLoaded)return withMessageTemplates(()=>messageModal(c,type,draft));
 const isMail=type==='email',initialDraft={contenu:String(draft.contenu??''),sujet:String(draft.sujet??'Intégrale Academy — Votre formation'),template_id:String(draft.template_id??'')},automaticMeta=metaTemplatesForContact(c,type),modelPool=[...(isMail?templates.automatic_email||[]:[]),...automaticMeta,...templates[type]],list=[...new Map(modelPool.map(template=>[String(template.id),template])).values()];
 let manualAttachments=Array.isArray(draft.attachments)?draft.attachments.filter(file=>file&&typeof file.name==='string'):(draft.attachment&&typeof draft.attachment.name==='string'?[draft.attachment]:[]),includeTemplateAttachment=draft.include_template_attachment!==false;
 modal(isMail?'Envoyer un e-mail':'Envoyer un SMS',`<div class="field"><label>Destinataire</label><input value="${esc(isMail?c.mail:c.telephone)}" disabled></div><div class="field"><label>Utiliser un modèle</label><select id="tpl">${messageTemplateOptions(list,c.formation)}</select></div>${isMail?`<div class="field"><label>Objet</label><input id="subject" value="${esc(initialDraft.sujet)}"></div>`:''}<div class="field message-body-field"><div class="field-label-row voice-input-heading"><label for="msg">Message ${isMail?'(HTML accepté)':''}</label><button class="voice-input-button" id="dictateMessage" type="button" aria-pressed="false"><span class="voice-input-icon" aria-hidden="true"></span><span data-voice-label>Dicter le message</span></button></div><textarea id="msg" placeholder="Votre message…">${esc(initialDraft.contenu)}</textarea><small class="voice-input-status" id="dictateMessageStatus" aria-live="polite">Dites « point », « virgule » ou « à la ligne » pour ponctuer.</small></div>${isMail?`<div class="field email-attachment-field"><label for="messageAttachment">Pièces jointes</label><input id="messageAttachment" type="file" multiple accept=".pdf,.doc,.docx,.xls,.xlsx,.ppt,.pptx,.csv,.txt,.png,.jpg,.jpeg,.gif,.webp,.heic"><small class="field-help">Plusieurs fichiers acceptés, jusqu’à 20 Mo au total. Les fichiers ajoutés ici remplacent celui du modèle pour cet envoi.</small><div class="email-attachment-state" id="messageAttachmentState" aria-live="polite"></div></div>`:''}`,`<button class="btn ai-button" id="generateMessage">✦ Générer avec l’IA</button><button class="btn" id="messagePreview">Prévisualiser</button><button class="btn blue" id="sendMessage">Envoyer</button>`,'message-modal');
 const generateButton=document.querySelector('#generateMessage'),templateSelect=document.querySelector('#tpl'),messageField=document.querySelector('#msg'),subjectField=document.querySelector('#subject'),previewButton=document.querySelector('#messagePreview'),sendButton=document.querySelector('#sendMessage'),voiceButton=document.querySelector('#dictateMessage'),voiceStatus=document.querySelector('#dictateMessageStatus'),attachmentInput=document.querySelector('#messageAttachment'),attachmentState=document.querySelector('#messageAttachmentState');
 if(initialDraft.template_id&&![...templateSelect.options].some(option=>option.value===initialDraft.template_id))templateSelect.innerHTML=messageTemplateOptions(list,c.formation,true);
 if(initialDraft.template_id&&[...templateSelect.options].some(option=>option.value===initialDraft.template_id))templateSelect.value=initialDraft.template_id;
 const freeStarter=isMail?templates.email_free_starter||'':'',isFreeEmail=()=>!!freeStarter&&!templateSelect.value&&!/<(?:!doctype|html)\b/i.test(messageField.value);
 if(freeStarter)messageField.closest('.message-body-field').insertAdjacentHTML('beforebegin',freeEmailFieldsMarkup(freeStarter,draft.email_layout||{}));
 const layoutRoot=document.querySelector('#freeEmailLayout'),emailLayoutValues=()=>Object.fromEntries([...(layoutRoot?.querySelectorAll('[data-free-email-field]')||[])].map(input=>[input.dataset.freeEmailField,input.value]));
 const syncEmailLayout=()=>{if(layoutRoot)layoutRoot.hidden=!isFreeEmail()},messageContent=()=>isFreeEmail()?buildFreeEmailHtml(freeStarter,messageField.value,emailLayoutValues()):messageField.value;
 messageField.addEventListener('input',syncEmailLayout);templateSelect.addEventListener('change',()=>queueMicrotask(syncEmailLayout));syncEmailLayout();
 const selectedTemplate=()=>list.find(x=>String(x.id)===String(templateSelect.value));
 const renderAttachmentState=()=>{
  if(!isMail||!attachmentState)return;
  const template=selectedTemplate(),stored=template?.piece_jointe;
  if(manualAttachments.length){attachmentState.innerHTML=manualAttachments.map((file,index)=>`<span class="email-attachment-chip"><b>📎 ${esc(file.name)}</b><span>${Math.max(1,Math.ceil(file.size/1024))} Ko</span><button type="button" data-remove-message-attachment="${index}">Retirer</button></span>`).join('')}
  else if(stored&&includeTemplateAttachment){attachmentState.innerHTML=`<span class="email-attachment-chip"><b>📎 ${esc(stored.nom)}</b><span>Pièce jointe du modèle</span><a href="/api/crm/templates/${encodeURIComponent(template.id)}/attachment" target="_blank" rel="noopener">Télécharger</a><button type="button" id="removeMessageAttachment">Ne pas joindre</button></span>`}
  else if(stored){attachmentState.innerHTML='<span class="email-attachment-empty">La pièce jointe du modèle ne sera pas envoyée. <button type="button" id="restoreTemplateAttachment">L’inclure</button></span>'}
  else{attachmentState.innerHTML='<span class="email-attachment-empty">Aucune pièce jointe sélectionnée.</span>'}
  attachmentState.querySelectorAll('[data-remove-message-attachment]').forEach(button=>button.onclick=()=>{manualAttachments.splice(Number(button.dataset.removeMessageAttachment),1);if(!manualAttachments.length&&attachmentInput)attachmentInput.value='';renderAttachmentState()});
  document.querySelector('#removeMessageAttachment')?.addEventListener('click',()=>{includeTemplateAttachment=false;renderAttachmentState()});
  document.querySelector('#restoreTemplateAttachment')?.addEventListener('click',()=>{includeTemplateAttachment=true;renderAttachmentState()});
 };
 if(attachmentInput)attachmentInput.onchange=()=>{const files=[...(attachmentInput.files||[])],total=files.reduce((sum,file)=>sum+file.size,0);if(total>20*1024*1024){attachmentInput.value='';manualAttachments=[];toast('L’ensemble des pièces jointes ne doit pas dépasser 20 Mo.',true)}else manualAttachments=files;renderAttachmentState()};
 renderAttachmentState();
 const destroyVoiceDictation=bindVoiceDictation(messageField,voiceButton,voiceStatus),pauseVoiceDictation=()=>{if(voiceButton.getAttribute('aria-pressed')==='true')voiceButton.click()};
 document.querySelector('.close').onclick=()=>{destroyVoiceDictation();closeModal()};
 generateButton.onclick=async()=>{pauseVoiceDictation();generateButton.disabled=true;generateButton.textContent='Génération…';try{messageField.value=(await api(`/api/crm/contacts/${c.id}/generer-message`,{method:'POST',body:JSON.stringify({type,instructions:messageField.value})})).texte;syncEmailLayout()}catch(e){toast(e.message,true)}finally{generateButton.disabled=false;generateButton.textContent='✦ Générer avec l’IA'}};
 templateSelect.onchange=()=>{pauseVoiceDictation();if(templateSelect.value==='__other_templates__'){templateSelect.innerHTML=messageTemplateOptions(list,c.formation,true);templateSelect.value='';renderAttachmentState();return}const t=list.find(x=>x.id===templateSelect.value);includeTemplateAttachment=true;if(t){messageField.value=templateMessageBody(t);if(isMail)subjectField.value=t.sujet}renderAttachmentState()};
 previewButton.onclick=async()=>{
  pauseVoiceDictation();previewButton.disabled=true;
  const draftState={contenu:messageField.value,sujet:isMail?subjectField.value:'',template_id:templateSelect.value};
  if(isMail){
   draftState.email_layout=emailLayoutValues();
   draftState.attachments=[...manualAttachments];
   draftState.include_template_attachment=includeTemplateAttachment;
  }
  try{
   const payload={type,contenu:isMail?messageContent():messageField.value,sujet:draftState.sujet,template_id:draftState.template_id};
   const result=await api(`/api/crm/contacts/${c.id}/message-preview`,{method:'POST',body:JSON.stringify(payload)});
   destroyVoiceDictation();
   const back=()=>messageModal(c,type,draftState);
   if(isMail)previewModal(result.html,true,null,null,back);
   else previewModal(smsPreviewHtml(result.contenu),false,null,{contenu:result.contenu,destinataire:c.telephone},back);
  }catch(e){toast(e.message,true)}finally{previewButton.disabled=false}
 };
 sendButton.onclick=async()=>{pauseVoiceDictation();sendButton.disabled=true;try{let options;if(isMail){const formData=new FormData();formData.append('type',type);formData.append('contenu',messageContent());formData.append('sujet',subjectField.value);formData.append('template_id',templateSelect.value);formData.append('include_template_attachment',String(includeTemplateAttachment));manualAttachments.forEach(file=>formData.append('attachment',file,file.name));options={method:'POST',headers:{},body:formData}}else{options={method:'POST',body:JSON.stringify({type,contenu:messageField.value,sujet:'',template_id:templateSelect.value})}}Object.assign(c,await api(`/api/crm/contacts/${c.id}/message`,options));destroyVoiceDictation();closeModal();showContact(c.id);toast(`${isMail?'E-mail':'SMS'} envoyé`)}catch(e){toast(e.message,true);sendButton.disabled=false}}
}
function bulkMessageRecipients(type,selected,deduplicate=false){
 const eligible=[],missing=[],duplicates=[],seen=new Set();
 selected.forEach(contact=>{
  const address=String((type==='email'?contact.mail:contact.telephone)||'').trim(),key=address.toLowerCase();
  if(!address||(deduplicate&&type==='email'&&!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(address)))missing.push(contact);
  else if(deduplicate&&seen.has(key))duplicates.push(contact);
  else{seen.add(key);eligible.push(contact)}
 });
 return{eligible,missing,duplicates};
}
function reminderEmailOptions(useLibraryIds=false){
 return ['interest','appointment'].map(key=>{
  const saved=templates.email.find(template=>template.relance_choice===key);
  const value=useLibraryIds&&saved?saved.id:`reminder-${key}`;
  return `<option value="${esc(value)}">${esc(saved?.nom||C.reminder_emails[key].nom)}</option>`;
 }).join('');
}
function reminderInterestHtml(starter,content,title){
 const booking='<p style="margin:28px 0;text-align:center"><a href="{{ lien_rdv_calendly }}" target="_blank" rel="noopener" style="display:inline-block;padding:15px 24px;border-radius:8px;background:#ff6b35;color:#ffffff;text-decoration:none;font-family:Arial,sans-serif;font-size:16px;font-weight:bold">Prendre un rendez-vous téléphonique</a></p>';
 const html=starter?buildFreeEmailHtml(starter,content,{HEADER_TITLE:title,HEADER_SUBTITLE:'Formation {{ formation }}'}).replace('</head>','<style>@media(max-width:680px){.email-shell{table-layout:fixed;overflow-wrap:anywhere}}</style></head>'):emailContentToHtml(content);
 return html.includes('<!-- EMAIL_CONTENT_END -->')?html.replace('<!-- EMAIL_CONTENT_END -->',()=>booking+'<!-- EMAIL_CONTENT_END -->'):html+booking;
}
function bulkMessageModal(type,options={}){
 if(!templatesLoaded)return withMessageTemplates(()=>bulkMessageModal(type,options));
 const isMail=type==='email',isReminder=Boolean(options.reminder),selection=options.selected||contacts.filter(contact=>selectedLeadIds.has(String(contact.id))),selected=[...new Map(selection.filter(contact=>isActiveLead(contact)&&!contact.archived_at).map(contact=>[String(contact.id),contact])).values()],{eligible,missing,duplicates}=bulkMessageRecipients(type,selected,isReminder);
 if(!selected.length)return toast('Sélectionnez au moins une piste',true);
 if(!eligible.length)return toast(`Aucune piste sélectionnée ne possède ${isMail?'d’adresse e-mail valide':'de numéro de téléphone'}.`,true);
 const formations=[...new Set(eligible.map(contact=>contact.formation).filter(Boolean))],formation=formations.length===1?formations[0]:'',automaticMeta=metaTemplatesForContact(eligible[0],type).filter(template=>eligible.every(contact=>metaTemplatesForContact(contact,type).includes(template))),modelPool=[...(isMail?templates.automatic_email||[]:[]),...automaticMeta,...templates[type]],list=[...new Map(modelPool.map(template=>[String(template.id),template])).values()];
 const reminderDrafts=C.reminder_emails||{},reminderInterestDraft=reminderDrafts.interest;
 const recipientOptions=eligible.map(contact=>`<option value="${esc(contact.id)}">${esc(displayName(contact))} · ${esc(contact.formation||'Formation à définir')} · ${esc(contact.mail||contact.telephone)}</option>`).join('');
 modal(isReminder?'Relancer par e-mail':isMail?'Envoyer un e-mail groupé':'Envoyer un SMS groupé',`<div class="bulk-message-summary"><span>${crmIcon(isMail?'mail':'message')}</span><div><b>${eligible.length} destinataire${eligible.length>1?'s':''}${isReminder?` · ${selected.length} relance${selected.length>1?'s':''} sélectionnée${selected.length>1?'s':''}`:''}</b><p>Chaque piste recevra un message individuel et les variables seront remplacées avec ses propres informations.</p>${missing.length?`<small>${missing.length} piste${missing.length>1?'s':''} ignorée${missing.length>1?'s':''} faute ${isMail?'d’adresse e-mail valide':'de numéro de téléphone'}.</small>`:''}${duplicates.length?`<small>${duplicates.length} adresse${duplicates.length>1?'s':''} en double : un seul e-mail par adresse.</small>`:''}</div></div><div class="field"><label for="bulkTpl">Utiliser un modèle</label><select id="bulkTpl">${isReminder?reminderEmailOptions(true):''}${messageTemplateOptions(isReminder?list.filter(t=>!t.relance_choice):list,formation,true)}</select></div>${isMail?`<div class="field"><label for="bulkSubject">Objet</label><input id="bulkSubject" value="${esc(isReminder?reminderInterestDraft.sujet:'Intégrale Academy — Votre formation')}"></div>`:''}<div class="field"><label for="bulkMsg">Message ${isMail?'(HTML accepté)':''}</label><textarea id="bulkMsg" placeholder="Votre message…">${esc(isReminder?reminderInterestDraft.contenu:'')}</textarea></div>${isReminder?`<p class="reminder-preview-help">Le prénom, la formation et le lien de rendez-vous sont personnalisés automatiquement. Le modèle proposé ajoute un bouton pour réserver un appel téléphonique. Choisissez un destinataire pour vérifier son mail. Prévisualisez le message avant de confirmer l’envoi.</p><div class="field"><label for="bulkPreviewRecipient">Destinataire à prévisualiser (${eligible.length})</label><select id="bulkPreviewRecipient">${recipientOptions}</select></div>`:''}<section class="bulk-message-preview" id="bulkMessagePreview" aria-live="polite" aria-busy="false" hidden><p id="bulkMessagePreviewLabel"></p><iframe title="Aperçu du message groupé" class="message-preview-frame" sandbox scrolling="yes"></iframe></section><div class="bulk-message-progress" id="bulkMessageProgress" hidden><div><i id="bulkMessageProgressBar"></i></div><p id="bulkMessageProgressText"></p></div>`,`<button class="btn" id="cancelBulkMessage">Annuler</button><button class="btn" id="previewBulkMessage">Prévisualiser</button><button class="btn blue" id="sendBulkMessage" ${isReminder?'disabled':''}>${isReminder?`Envoyer les ${eligible.length} e-mail${eligible.length>1?'s':''}`:`Envoyer à ${eligible.length} piste${eligible.length>1?'s':''}`}</button>`,`message-modal bulk-message-modal${isReminder?' reminder-email-modal':''}`);
 const templateSelect=document.querySelector('#bulkTpl'),messageField=document.querySelector('#bulkMsg'),subjectField=document.querySelector('#bulkSubject'),previewButton=document.querySelector('#previewBulkMessage'),previewRoot=document.querySelector('#bulkMessagePreview'),previewLabel=document.querySelector('#bulkMessagePreviewLabel'),previewFrame=previewRoot.querySelector('iframe'),sendButton=document.querySelector('#sendBulkMessage'),cancelButton=document.querySelector('#cancelBulkMessage'),progress=document.querySelector('#bulkMessageProgress'),progressBar=document.querySelector('#bulkMessageProgressBar'),progressText=document.querySelector('#bulkMessageProgressText'),recipientSelect=document.querySelector('#bulkPreviewRecipient'),closeButton=document.querySelector('.modal .close');
 let bulkPreviewRequest=0,previewedDraft='',sending=false,pending=[...eligible],sentTotal=0;
 const selectedReminder=()=>isReminder&&reminderDrafts[templateSelect.value.replace(/^reminder-/,'')];
 const messageContent=()=>selectedReminder()?reminderInterestHtml(templates.email_free_starter,messageField.value,selectedReminder().titre):messageField.value;
 const messagePayload=()=>({type,contenu:messageContent(),sujet:subjectField?.value||'',template_id:selectedReminder()?'':templateSelect.value});
 const draftKey=()=>JSON.stringify(messagePayload());
 const hideBulkPreview=()=>{bulkPreviewRequest+=1;previewedDraft='';previewRoot.hidden=true;previewRoot.setAttribute('aria-busy','false');if(isReminder)sendButton.disabled=true};
 templateSelect.onchange=()=>{const template=selectedReminder()||list.find(item=>String(item.id)===String(templateSelect.value));if(template){messageField.value=templateMessageBody(template);if(isMail)subjectField.value=template.sujet}hideBulkPreview()};
 messageField.addEventListener('input',hideBulkPreview);subjectField?.addEventListener('input',hideBulkPreview);recipientSelect?.addEventListener('change',hideBulkPreview);
 previewButton.onclick=async()=>{
  if(!messageField.value.trim())return toast('Le message ne peut pas être vide',true);
  if(isReminder&&!subjectField.value.trim())return toast('Renseignez l’objet du mail',true);
  const requestId=++bulkPreviewRequest,contact=eligible.find(item=>String(item.id)===recipientSelect?.value)||eligible[0],payload=messagePayload(),key=JSON.stringify(payload);
  previewedDraft='';if(isReminder)sendButton.disabled=true;
  previewButton.disabled=true;previewButton.textContent='Préparation…';
  previewRoot.hidden=false;previewRoot.setAttribute('aria-busy','true');
  previewLabel.textContent=`Préparation de l’aperçu pour ${displayName(contact)}…`;
  previewFrame.srcdoc='';previewRoot.scrollIntoView({block:'nearest'});
  try{
   const result=await api(`/api/crm/contacts/${contact.id}/message-preview`,{method:'POST',body:JSON.stringify(payload)});
   if(requestId!==bulkPreviewRequest)return;
   if(isMail){
    previewFrame.srcdoc=`${result.html}<style>html,body{overflow:auto!important;min-height:100%!important}</style>`;
    previewLabel.textContent=`${result.sujet||'Sans objet'} · aperçu e-mail personnalisé pour ${displayName(contact)} (${contact.mail})`;
   }else{
    previewFrame.srcdoc=smsPreviewHtml(result.contenu);
    previewLabel.textContent=`Aperçu du SMS personnalisé pour ${displayName(contact)}`;
   }
   previewedDraft=key;if(isReminder)sendButton.disabled=false;
  }catch(error){
   if(requestId!==bulkPreviewRequest)return;
   previewRoot.hidden=true;toast(error.message,true);
  }finally{
   if(requestId===bulkPreviewRequest)previewRoot.setAttribute('aria-busy','false');
   if(previewButton.isConnected){previewButton.disabled=false;previewButton.textContent='Prévisualiser'}
  }
 };
 const preventLeave=event=>{event.preventDefault();event.returnValue=''};
 cancelButton.onclick=()=>{if(!sending)closeModal()};
 closeButton.onclick=()=>{if(!sending)closeModal()};
 sendButton.onclick=async()=>{
  if(sending)return;
  if(!messageField.value.trim())return toast('Le message ne peut pas être vide',true);
  if(isReminder&&previewedDraft!==draftKey())return toast('Prévisualisez le mail avant de l’envoyer.',true);
  const payload=messagePayload(),batch=[...pending],failures=[],sent=[];
  sending=true;bulkPreviewRequest+=1;
  const controls=[sendButton,cancelButton,previewButton,templateSelect,messageField,subjectField,recipientSelect,closeButton].filter(Boolean);
  controls.forEach(control=>control.disabled=true);
  window.addEventListener('beforeunload',preventLeave);
  progress.hidden=false;progress.classList.remove('has-errors');
  try{
   for(let index=0;index<batch.length;index++){
    const contact=batch[index];
    progressText.textContent=`Envoi ${index+1} sur ${batch.length} · ${displayName(contact)}. Gardez cette fenêtre ouverte jusqu’à la fin de l’envoi.`;
    progressBar.style.width=`${Math.round(index/batch.length*100)}%`;
    try{
     const updated=await api(`/api/crm/contacts/${contact.id}/message`,{method:'POST',body:JSON.stringify(payload)});
     mergeContactInStore(contact.id,updated);sent.push(String(contact.id));
    }catch(error){failures.push({contact,error:error.message})}
   }
  }finally{
   sending=false;window.removeEventListener('beforeunload',preventLeave);
   controls.forEach(control=>control.disabled=false);
  }
  progressBar.style.width='100%';sentTotal+=sent.length;
  if(isReminder){
   const sentAddresses=new Set(batch.filter(contact=>sent.includes(String(contact.id))).map(contact=>String(contact.mail).trim().toLowerCase()));
   options.onSent?.(selected.filter(contact=>sentAddresses.has(String(contact.mail||'').trim().toLowerCase())).map(contact=>String(contact.id)));
  }else{sent.forEach(id=>selectedLeadIds.delete(id));updateLeadSelectionControls()}
  pending=failures.map(item=>item.contact);
  if(failures.length){
   progress.classList.add('has-errors');
   progressText.innerHTML=`<b>${sentTotal} envoi${sentTotal>1?'s':''} réussi${sentTotal>1?'s':''}, ${failures.length} échec${failures.length>1?'s':''}.</b><span>${failures.slice(0,5).map(item=>`${esc(displayName(item.contact))} : ${esc(item.error)}`).join('<br>')}</span>`;
   sendButton.textContent=`Réessayer les ${failures.length} échec${failures.length>1?'s':''}`;
  }else{
   closeModal();toast(`${sentTotal} ${isMail?'e-mail':'SMS'}${sentTotal>1?'s':''} envoyé${sentTotal>1?'s':''}${missing.length?` · ${missing.length} piste${missing.length>1?'s':''} sans coordonnée valide`:''}`);
  }
 };
}
function previewModal(content,allowCopy=false,emailData=null,smsData=null,onBack=null){
 // The model library can show an example while preserving variables in the copied HTML.
 const displayHtml=content?.html??content,copyHtml=content?.source??displayHtml;
 const previewContent=`${displayHtml}<style>html,body{overflow:auto!important;min-height:100%!important}</style>`,backButton=typeof onBack==='function'?'<button type="button" class="btn" id="backToMessage">← Retour au message</button>':'',copyButton=allowCopy?'<button class="btn" id="copyPreviewHtml">Copier le code HTML</button>':'',testButton=emailData?'<button class="btn blue" id="sendTestEmail">Envoyer un e-mail de test</button>':smsData?'<button class="btn blue" id="sendTestSms">Envoyer un SMS de test</button>':'';modal('Prévisualisation',`<iframe title="Prévisualisation" class="message-preview-frame" sandbox scrolling="yes"></iframe>`,`${backButton}${copyButton}${testButton}`,'preview-modal');modalRoot.querySelector('.message-preview-frame').srcdoc=previewContent;if(typeof onBack==='function')backToMessage.onclick=onBack;if(allowCopy)copyPreviewHtml.onclick=async()=>{try{await navigator.clipboard.writeText(copyHtml);copyPreviewHtml.textContent='✓ Code HTML copié';toast('Code HTML copié')}catch(_){const area=document.createElement('textarea');area.value=copyHtml;document.body.appendChild(area);area.select();document.execCommand('copy');area.remove();copyPreviewHtml.textContent='✓ Code HTML copié';toast('Code HTML copié')}};if(emailData)sendTestEmail.onclick=async()=>{const recipient=window.prompt('À quelle adresse envoyer cet e-mail de test ?',C.user_email||'');if(recipient===null)return;sendTestEmail.disabled=true;sendTestEmail.textContent='Envoi en cours…';try{await api('/api/crm/test-email',{method:'POST',body:JSON.stringify({destinataire:recipient,sujet:emailData.sujet,contenu:emailData.contenu,template_id:emailData.template_id||''})});sendTestEmail.textContent='✓ E-mail de test envoyé';toast('E-mail de test envoyé')}catch(e){toast(e.message,true);sendTestEmail.disabled=false;sendTestEmail.textContent='Envoyer un e-mail de test'}};if(smsData)sendTestSms.onclick=async()=>{const recipient=window.prompt('À quel numéro envoyer ce SMS de test ?',smsData.destinataire||'');if(recipient===null)return;sendTestSms.disabled=true;sendTestSms.textContent='Envoi en cours…';try{await api('/api/crm/test-sms',{method:'POST',body:JSON.stringify({destinataire:recipient,contenu:smsData.contenu})});sendTestSms.textContent='✓ SMS de test envoyé';toast('SMS de test envoyé')}catch(e){toast(e.message,true);sendTestSms.disabled=false;sendTestSms.textContent='Envoyer un SMS de test'}}}
const crmTemplateVariables=[['{{ prenom }}','Prénom'],['{{ nom }}','Nom'],['{{ email }}','Adresse e-mail'],['{{ telephone }}','Téléphone'],['{{ formation }}','Formation'],['{{ lieu }}','Lieu'],['{{ statut }}','Statut CRM'],['{{ dates_formation }}','Dates de formation'],['{{ prochaines_dates }}','Prochaines sessions disponibles'],['{{ date_rdv_du_jour }}','Date du RDV téléphonique du jour'],['{{ heure_rdv_du_jour }}','Heure du RDV téléphonique du jour'],['{{ date_heure_rdv_du_jour }}','Date et heure du RDV téléphonique du jour'],['{{ lien_rdv_calendly }}','Lien du RDV Calendly selon la formation']];
function templateVariablesHtml(){return `<section class="card template-variables"><div class="card-head"><div><h2>Variables disponibles</h2><small>Copiez une variable dans l’objet ou le contenu d’un e-mail ou d’un SMS. Elle sera remplacée au moment de l’envoi.</small></div></div><div class="variable-list">${crmTemplateVariables.map(([code,label])=>`<button type="button" data-copy-variable="${esc(code)}" title="Copier ${esc(code)}"><code>${esc(code)}</code><span>${esc(label)}</span></button>`).join('')}</div></section>`};
function templateAttachmentBadge(template){return template?.piece_jointe?`<a class="template-attachment-badge" href="/api/crm/templates/${encodeURIComponent(template.id)}/attachment" target="_blank" rel="noopener" title="Télécharger ${esc(template.piece_jointe.nom)}">📎 ${esc(template.piece_jointe.nom)}</a>`:''}
function templatesPage(){
 if(!templatesLoaded){
  page.innerHTML=header('COMMUNICATION','Modèles','Modèles d’e-mails et de SMS')+'<p class="empty">Chargement des modèles…</p>';
  return withMessageTemplates(templatesPage);
 }
 const bookingSms=templates.meta_booking_sms_name&&(templates.sms||[]).find(t=>t.nom===templates.meta_booking_sms_name);
 const automatic=templates.automatic_email||[],automaticMeta=(templates.automatic_meta||[]).map(t=>
  t.type==='sms'&&bookingSms?{...t,nom:bookingSms.nom,contenu:bookingSms.contenu}:t
 );
 const metaDeliveryHelp=bookingSms
  ? `Chaque nouvelle piste Meta avec un numéro de téléphone reçoit le modèle « ${esc(bookingSms.nom)} », quel que soit son score. Ce modèle est aussi envoyé après une demande d’informations sur le site.`
  : 'Chaque nouvelle piste Meta avec un numéro de téléphone reçoit le SMS de sa formation.';
 const automaticMetaSection=`<details class="card automatic-template-card" open><summary class="card-head"><div>
  <h2>Messages automatiques META</h2><small>${metaDeliveryHelp}</small></div>
  <span class="automatic-template-meta"><span class="automatic-template-count">${automaticMeta.length} messages</span><span class="automatic-template-chevron" aria-hidden="true">⌄</span></span></summary>
  <div class="template-list">${automaticMeta.map((t,i)=>`<div class="template-row"><div class="template-summary"><b>${esc(t.nom)}</b>
   <small>${t.type==='email'?esc(t.sujet):esc(t.contenu).slice(0,110)}</small><span class="automatic-template-badge">${t.type==='email'?'E-mail':'SMS'} automatique · META · ${esc(t.formation)}</span>
   ${t.type==='email'?templateAttachmentBadge(t):''}</div><div class="template-actions">
   <button class="btn" data-preview-automatic-meta="${i}" aria-label="Prévisualiser ${t.type==='email'?'l’e-mail':'le SMS'} ${esc(t.nom)}">Prévisualiser</button>
   ${t.meta_information||(t.type==='sms'&&bookingSms)?`<button class="btn" data-edit-automatic-meta="${i}" aria-label="Modifier ${t.type==='email'?'l’e-mail':'le SMS'} ${esc(t.nom)}">Modifier</button>`:''}
   </div></div>`).join('')}</div></details>`;
 const automaticSection=`<details class="card automatic-template-card"><summary class="card-head"><div><h2>E-mails automatiques du formulaire</h2><small>E-mails envoyés après une demande d’informations formation. Ils sont gérés par le formulaire et affichés ici en lecture seule.</small></div><span class="automatic-template-meta"><span class="automatic-template-count">${automatic.length} formation${automatic.length>1?'s':''}</span><span class="automatic-template-chevron" aria-hidden="true">⌄</span></span></summary><div class="template-list">${automatic.map((t,i)=>`<div class="template-row"><div class="template-summary"><b>${esc(t.nom)}</b><small>${esc(t.sujet)}</small><span class="automatic-template-badge">Envoi automatique · ${esc(t.formation)}</span></div><div class="template-actions"><button class="btn" data-preview-automatic-template="${i}" aria-label="Prévisualiser l’e-mail automatique ${esc(t.nom)}">Prévisualiser</button></div></div>`).join('')||'<div class="empty">Aucun e-mail automatique</div>'}</div></details>`;
 page.innerHTML=header('BIBLIOTHÈQUE','Modèles de messages','Consultez les e-mails automatiques et créez vos propres modèles e-mail HTML et SMS.')+automaticMetaSection+templateVariablesHtml()+`<div class="template-grid">${['email','sms'].map(type=>`<section class="card"><div class="card-head"><h2>${type==='email'?'Modèles e-mail personnalisés':'Modèles SMS'}</h2><button class="btn blue" data-add-template="${type}">＋ ${type==='email'?'Ajouter un mail':'Ajouter un SMS'}</button></div><div class="template-list">${templates[type].map((t,i)=>`<div class="template-row"><div class="template-summary"><b>${esc(t.nom)}</b><small>${type==='email'?esc(t.sujet):esc(t.contenu).slice(0,80)}</small>${type==='email'?templateAttachmentBadge(t):''}</div><div class="template-actions"><button class="btn" data-preview-template="${i}" data-preview-type="${type}" aria-label="Prévisualiser le modèle ${esc(t.nom)}">Prévisualiser</button><button class="btn" data-edit-template="${i}" data-edit-type="${type}" aria-label="Modifier le modèle ${esc(t.nom)}">Modifier</button><button class="btn danger" data-delete-template="${i}" data-delete-type="${type}" aria-label="Supprimer le modèle ${esc(t.nom)}">Supprimer</button></div></div>`).join('')||'<div class="empty">Aucun modèle</div>'}</div></section>`).join('')}</div>`+automaticSection;
 document.querySelectorAll('[data-copy-variable]').forEach(b=>b.onclick=async()=>{await navigator.clipboard.writeText(b.dataset.copyVariable);toast(`Variable ${b.dataset.copyVariable} copiée`)});
 document.querySelectorAll('[data-add-template]').forEach(b=>b.onclick=()=>b.dataset.addTemplate==='email'?emailTemplateChoiceModal():templateModal('sms'));
 document.querySelectorAll('[data-edit-template]').forEach(b=>b.onclick=()=>templateModal(b.dataset.editType,templates[b.dataset.editType][Number(b.dataset.editTemplate)]));
 document.querySelectorAll('[data-delete-template]').forEach(b=>b.onclick=()=>deleteTemplate(b.dataset.deleteType,templates[b.dataset.deleteType][Number(b.dataset.deleteTemplate)]));
 document.querySelectorAll('[data-edit-automatic-meta]').forEach(button=>button.onclick=()=>{
  const template=automaticMeta[Number(button.dataset.editAutomaticMeta)];
  templateModal(template.type,template.type==='sms'&&bookingSms?bookingSms:template);
 });
 document.querySelectorAll('[data-preview-automatic-meta]').forEach(button=>button.onclick=async()=>{
  const template=automaticMeta[Number(button.dataset.previewAutomaticMeta)];
  try{
   const preview=template.meta_information||template.type==='sms'?await api(`/api/crm/templates/${encodeURIComponent(template.id)}/meta-preview`):template;
   if(template.type==='sms')previewModal(smsPreviewHtml(preview.contenu),false,null,{contenu:preview.contenu,destinataire:''});
   else previewModal(preview.contenu,true,{sujet:preview.sujet,contenu:preview.contenu,template_id:template.id});
  }catch(error){toast(error.message,true)}
 });
 document.querySelectorAll('[data-preview-automatic-template]').forEach(button=>button.onclick=()=>{
  const model=automatic[Number(button.dataset.previewAutomaticTemplate)];
  if(!model)return;
  const sample=model.contenu.replace(/\{\{\s*lien_devis\s*\}\}/g,()=>esc(model.quote_preview_url));
  previewModal({html:sample,source:model.contenu},true);
 });
 document.querySelectorAll('[data-preview-template]').forEach(b=>b.onclick=async()=>{const type=b.dataset.previewType,t=templates[type][Number(b.dataset.previewTemplate)];if(!t)return;if(type==='sms')previewModal(smsPreviewHtml(t.contenu),false,null,{contenu:t.contenu});else {try{const {html}=await api(`/api/crm/templates/${encodeURIComponent(t.id)}/email-preview`);previewModal(html,true,{sujet:t.sujet,contenu:html,template_id:t.id})}catch(error){toast(error.message,true)}}});
 if(window.CRMWorkspace)CRMWorkspace.enhanceTemplates(workspaceContext());
}
function emailTemplateChoiceModal(){modal('Ajouter un mail',`<p class="template-choice-intro">Comment souhaitez-vous créer votre modèle d’e-mail ?</p><div class="template-choice-grid"><button type="button" class="template-choice" id="useEmailStarter"><b>Utiliser le modèle existant</b><span>Gardez la mise en page Intégrale Academy et saisissez simplement le contenu de votre e-mail.</span></button><button type="button" class="template-choice" id="pasteEmailHtml"><b>Coller un code HTML</b><span>Commencez avec un éditeur vide pour coller votre propre e-mail HTML.</span></button></div>`,'');useEmailStarter.onclick=()=>templateModal('email',null,templates.email_starter||'');pasteEmailHtml.onclick=()=>templateModal('email')}
const emailContentPattern=/<!-- EMAIL_CONTENT_START -->([\s\S]*?)<!-- EMAIL_CONTENT_END -->/;
const emailHeaderPatterns={title:/<!-- EMAIL_HEADER_TITLE_START -->([\s\S]*?)<!-- EMAIL_HEADER_TITLE_END -->/,subtitle:/<!-- EMAIL_HEADER_SUBTITLE_START -->([\s\S]*?)<!-- EMAIL_HEADER_SUBTITLE_END -->/,tagline:/<!-- EMAIL_HEADER_TAGLINE_START -->([\s\S]*?)<!-- EMAIL_HEADER_TAGLINE_END -->/};
function emailContentToHtml(content){return String(content||'').trim().split(/\n\s*\n/).filter(Boolean).map(paragraph=>`<p>${esc(paragraph).replace(/\n/g,'<br>')}</p>`).join('')}
function emailContentToText(html){const container=document.createElement('div');container.innerHTML=html;container.querySelectorAll('br').forEach(br=>br.replaceWith('\n'));container.querySelectorAll('p').forEach(p=>p.insertAdjacentText('afterend','\n\n'));return container.textContent.trim()}
function replaceEmailMarker(html,pattern,startMarker,endMarker,value){return html.replace(pattern,`${startMarker}${esc(value)}${endMarker}`)}
function templateModal(type,existing=null,starter=''){
 const mail=type==='email',editing=!!existing,initialBody=existing?.contenu||starter,usesStarter=mail&&emailContentPattern.test(initialBody),contentMatch=usesStarter?initialBody.match(emailContentPattern):null,hasEditableHeader=usesStarter&&Object.values(emailHeaderPatterns).every(pattern=>pattern.test(initialBody));
 const editorMarkup=usesStarter?`${hasEditableHeader?`<fieldset class="email-header-fields"><legend>Header du mail</legend><small class="field-help">Personnalisez les trois textes du bandeau bleu. Les variables comme {{ formation }} sont acceptées.</small><div class="field"><label for="tplHeaderTitle">Titre</label><input id="tplHeaderTitle" value="${esc(emailContentToText(initialBody.match(emailHeaderPatterns.title)[1]))}"></div><div class="field"><label for="tplHeaderSubtitle">Sous-titre</label><input id="tplHeaderSubtitle" value="${esc(emailContentToText(initialBody.match(emailHeaderPatterns.subtitle)[1]))}"></div><div class="field"><label for="tplHeaderTagline">Accroche</label><input id="tplHeaderTagline" value="${esc(emailContentToText(initialBody.match(emailHeaderPatterns.tagline)[1]))}"></div></fieldset>`:''}<div class="field email-content-field"><label for="tplContent">Contenu du mail</label><small class="field-help">Saisissez uniquement votre message : la mise en page du modèle est conservée automatiquement.</small><textarea id="tplContent" rows="8" placeholder="Rédigez ici le contenu de votre e-mail…">${esc(emailContentToText(contentMatch[1]).replace('Écrivez ici le contenu de votre e-mail.',''))}</textarea></div><details class="email-code-details"><summary>Modifier le code HTML (avancé)</summary><div class="field"><textarea id="tplBody" aria-label="Code HTML du modèle">${esc(initialBody)}</textarea></div></details>`:`<div class="field"><label>${mail?'Code HTML':'Texte du SMS'}</label>${mail?'<small class="field-help">Le code complet reste modifiable et peut être récupéré à tout moment via « Prévisualiser », puis « Copier le code HTML ».</small>':''}<textarea id="tplBody" style="min-height:320px" placeholder="${mail?'Collez ici votre code HTML…':'Bonjour…'}">${esc(initialBody)}</textarea></div>`;
 const metaProgramme=existing?.meta_information&&mail&&initialBody.includes('{{ presentation_formation_meta }}');
 const metaHint=metaProgramme?'<p class="field-help">Le texte ci-dessous personnalise l’introduction. Le CRM ajoute ensuite le programme, les tarifs et les informations correspondant au parcours demandé. Le bouton Prévisualiser affiche l’e-mail complet.</p>':existing?.meta_information?'<p class="field-help">La variable {{ invitation_rdv }} ajoute le lien de rendez-vous de la formation.</p>':'';
 const attachmentMarkup=mail?`<div class="field email-attachment-field"><label for="tplAttachment">Pièce jointe du modèle</label><input id="tplAttachment" type="file" accept=".pdf,.doc,.docx,.xls,.xlsx,.ppt,.pptx,.csv,.txt,.png,.jpg,.jpeg,.gif,.webp,.heic"><small class="field-help">Cette pièce jointe sera ajoutée automatiquement à chaque e-mail envoyé avec ce modèle. Une pièce jointe maximum, jusqu’à 20 Mo.</small><div class="email-attachment-state" id="tplAttachmentState" aria-live="polite"></div></div>`:'';
 modal(`${editing?'Modifier':'Nouveau'} modèle ${mail?'e-mail':'SMS'}`,`<div class="field"><label>Nom du modèle</label><input id="tplName" placeholder="Ex. Confirmation RDV" value="${esc(existing?.nom||'')}"></div>${mail?`<div class="field"><label>Objet</label><input id="tplSubject" value="${esc(existing?.sujet||'')}"></div>`:''}${metaHint}${editorMarkup}${attachmentMarkup}`,`<button class="btn blue" id="saveTpl">${editing?'Enregistrer les modifications':'Enregistrer le modèle'}</button>`);
 const nameField=document.querySelector('#tplName'),subjectField=document.querySelector('#tplSubject'),bodyField=document.querySelector('#tplBody'),contentField=document.querySelector('#tplContent'),saveButton=document.querySelector('#saveTpl'),attachmentInput=document.querySelector('#tplAttachment'),attachmentState=document.querySelector('#tplAttachmentState');
 let removeAttachment=false;
 const renderTemplateAttachment=()=>{
  if(!mail||!attachmentState)return;
  const file=attachmentInput.files?.[0]||null,stored=existing?.piece_jointe;
  if(file){attachmentState.innerHTML=`<span class="email-attachment-chip"><b>📎 ${esc(file.name)}</b><span>Nouveau fichier</span><button type="button" id="removeTplAttachment">Retirer</button></span>`}
  else if(stored&&!removeAttachment){attachmentState.innerHTML=`<span class="email-attachment-chip"><b>📎 ${esc(stored.nom)}</b><span>Fichier actuel</span><a href="/api/crm/templates/${encodeURIComponent(existing.id)}/attachment" target="_blank" rel="noopener">Télécharger</a><button type="button" id="removeTplAttachment">Supprimer</button></span>`}
  else if(stored){attachmentState.innerHTML='<span class="email-attachment-empty">La pièce jointe actuelle sera supprimée. <button type="button" id="restoreTplAttachment">Annuler</button></span>'}
  else{attachmentState.innerHTML='<span class="email-attachment-empty">Aucune pièce jointe.</span>'}
  document.querySelector('#removeTplAttachment')?.addEventListener('click',()=>{if(attachmentInput.files?.length){attachmentInput.value='';removeAttachment=false}else removeAttachment=true;renderTemplateAttachment()});
  document.querySelector('#restoreTplAttachment')?.addEventListener('click',()=>{removeAttachment=false;renderTemplateAttachment()});
 };
 if(attachmentInput){attachmentInput.onchange=()=>{const file=attachmentInput.files?.[0];if(file&&file.size>20*1024*1024){attachmentInput.value='';toast('La pièce jointe ne doit pas dépasser 20 Mo.',true)}else if(file)removeAttachment=false;renderTemplateAttachment()};renderTemplateAttachment()}
 if(usesStarter){
  const tplContent=contentField;
  contentField.oninput=()=>{bodyField.value=bodyField.value.replace(emailContentPattern,`<!-- EMAIL_CONTENT_START -->${emailContentToHtml(tplContent.value)}<!-- EMAIL_CONTENT_END -->`)};
  if(hasEditableHeader){
   const titleField=document.querySelector('#tplHeaderTitle'),subtitleField=document.querySelector('#tplHeaderSubtitle'),taglineField=document.querySelector('#tplHeaderTagline');
   const syncHeader=()=>{bodyField.value=replaceEmailMarker(bodyField.value,emailHeaderPatterns.title,'<!-- EMAIL_HEADER_TITLE_START -->','<!-- EMAIL_HEADER_TITLE_END -->',titleField.value);bodyField.value=replaceEmailMarker(bodyField.value,emailHeaderPatterns.subtitle,'<!-- EMAIL_HEADER_SUBTITLE_START -->','<!-- EMAIL_HEADER_SUBTITLE_END -->',subtitleField.value);bodyField.value=replaceEmailMarker(bodyField.value,emailHeaderPatterns.tagline,'<!-- EMAIL_HEADER_TAGLINE_START -->','<!-- EMAIL_HEADER_TAGLINE_END -->',taglineField.value)};
   [titleField,subtitleField,taglineField].forEach(input=>input.oninput=syncHeader)
  }
  document.querySelector('.email-code-details').ontoggle=event=>{if(event.currentTarget.open){const match=bodyField.value.match(emailContentPattern);if(match)contentField.value=emailContentToText(match[1])}}
 }
 saveButton.onclick=async()=>{
  if(!nameField.value.trim()||!bodyField.value.trim()||(usesStarter&&!contentField.value.trim()))return toast('Le nom et le contenu sont obligatoires',true);
  saveButton.disabled=true;
  try{
   const values={type,nom:nameField.value,sujet:mail?subjectField.value:'',contenu:bodyField.value};
   let options;
   if(mail){const formData=new FormData();Object.entries(values).forEach(([key,value])=>formData.append(key,value));const file=attachmentInput.files?.[0];if(file)formData.append('attachment',file,file.name);if(removeAttachment)formData.append('remove_attachment','true');options={method:editing?'PATCH':'POST',headers:{},body:formData}}
   else options={method:editing?'PATCH':'POST',body:JSON.stringify(values)};
   const template=await api(editing?`/api/crm/templates/${existing.id}`:'/api/crm/templates',options);
   if(existing?.meta_information)Object.assign(existing,template);
   else if(editing)templates[type][templates[type].findIndex(item=>item.id===existing.id)]=template;
   else templates[type].push(template);
   if(type==='sms')templatesLoaded=false;
   closeModal();templatesPage();toast(editing?'Modèle modifié':'Modèle enregistré')
  }catch(error){toast(error.message,true);saveButton.disabled=false}
 }
}
async function deleteTemplate(type,t){if(!t||!window.confirm(`Supprimer définitivement le modèle « ${t.nom} » ?`))return;try{await api(`/api/crm/templates/${t.id}`,{method:'DELETE'});templates[type]=templates[type].filter(x=>x.id!==t.id);if(type==='sms')templatesLoaded=false;templatesPage();toast('Modèle supprimé')}catch(e){toast(e.message,true)}}
async function createContact(){modal('Créer une nouvelle piste',`<div class="fields"><div class="field"><label>Prénom</label><input id="newFirst"></div><div class="field"><label>Nom</label><input id="newLast"></div><div class="field full"><label>Formation</label><select id="newTraining">${contactFormationOptions.map(x=>`<option>${x}</option>`)}</select></div></div>`,`<button class="btn blue" id="createBtn">Créer la piste</button>`);createBtn.onclick=async()=>{if(!newFirst.value&&!newLast.value)return toast('Renseignez au moins un nom',true);try{const c=await api('/api/crm/contacts',{method:'POST',body:JSON.stringify({prenom:newFirst.value,nom:newLast.value,formation:newTraining.value})});contacts.unshift(c);closeModal();showContact(c.id);toast('Nouvelle piste créée')}catch(e){toast(e.message,true)}}}
function deleteCrmDatabaseModal(){adminToolsMenuElement?.classList.remove('open');adminToolsButton?.setAttribute('aria-expanded','false');modal('Supprimer la base de données',`<div class="database-delete-warning"><b>Cette action est irréversible.</b><p>Tous les prospects, toutes les pistes et leur historique CRM seront définitivement supprimés. Les autres données du site ne seront pas affectées.</p><label for="deleteCrmConfirmation">Saisissez <strong>SUPPRIMER</strong> pour confirmer</label><input id="deleteCrmConfirmation" autocomplete="off" placeholder="SUPPRIMER"></div>`,`<button class="btn" id="cancelDatabaseDelete">Annuler</button><button class="btn danger" id="confirmDatabaseDelete" disabled>Supprimer définitivement</button>`,'database-delete-modal');const confirmation=document.querySelector('#deleteCrmConfirmation'),submit=document.querySelector('#confirmDatabaseDelete');document.querySelector('#cancelDatabaseDelete').onclick=closeModal;confirmation.oninput=()=>{submit.disabled=confirmation.value.trim()!=='SUPPRIMER'};submit.onclick=async()=>{submit.disabled=true;submit.textContent='Suppression…';try{const result=await api('/api/crm/database',{method:'DELETE'});contacts=[];crmAppointments=[];notifications=[];localStorage.removeItem('crm-recent-searches');closeModal();C.section='accueil';history.pushState({},'',`/crm`);render();updateNotificationCount();toast(`${result.deleted_count} fiche${result.deleted_count>1?'s':''} supprimée${result.deleted_count>1?'s':''}`)}catch(e){submit.disabled=false;submit.textContent='Supprimer définitivement';toast(e.message,true)}};confirmation.focus()}
let integrationTimer;function scheduleContactIntegrations(c){if(C.external_meta)return;clearTimeout(integrationTimer);integrationTimer=setTimeout(()=>{loadCalendlyAppointments(c,true);refreshFundingBadges(c)},300)}
function render(){
 if(C.external_meta){location.assign('/crm/pistes');return}
 stopActiveVoiceDictation();
 document.body.dataset.section=C.section;
 document.querySelector('#manageStatusesTop')?.toggleAttribute('hidden',C.section!=='pistes');
 window.CRMDocumentTitle.applySection(C.section,C.page_label);
 document.querySelectorAll('[data-nav]').forEach(a=>a.classList.toggle('active',a.dataset.nav===C.section));updateLeadCount();
 if(C.section==='accueil'){page.innerHTML=dashboard();bindDashboard();document.querySelector('.page-title')?.insertAdjacentHTML('afterend',dashboardExportButton);return}
 if(C.section==='fil-dossiers'){
  page.innerHTML='<div class="page-title"><h1>Fil dossiers</h1></div><section class="dossier-panel" id="dossierInbox"></section>';
  dossierFeed.open(document.getElementById('dossierInbox'));
  return;
 }
 if(C.section==='exports'){page.innerHTML=exportsPage();return}
 if(C.section==='calendrier')return calendarPage();
 if(C.section==='pistes'){page.innerHTML=listPage(C.section);bindList(C.section);bindRows();return}
 if(C.section==='relances'&&window.CRMWorkspace)return CRMWorkspace.remindersPage(workspaceContext());
 if(C.section==='demandes-rappel')return callbackRequestsPage();
 if(C.section==='notifications'&&window.CRMWorkspace)return CRMWorkspace.activityPage(workspaceContext(),'mentions');
 if(C.section==='fil-actu'&&window.CRMWorkspace)return CRMWorkspace.activityPage(workspaceContext(),'publications');
 if(C.section==='modeles'){templatesPage();return}
 if(window.CRMWorkspace){page.innerHTML=CRMWorkspace.listPage(C.section,workspaceContext());CRMWorkspace.bindList(C.section,workspaceContext());return}
 page.innerHTML=listPage(C.section);bindList(C.section);bindRows();
}
let crmWorkspaceLoaded=false, workspaceRequest=null, templatesLoaded=false, templatesRequest=null;
async function init(){
 const fiche=new URLSearchParams(location.search).get('fiche');
 if(!C.external_meta && C.section==='fil-dossiers' && !fiche){render();return}
 if(!C.external_meta && C.section==='calendrier' && !fiche){render();return}
 try{
  await ensureCrmWorkspace();
  if(fiche)await showContact(fiche);
  else if(!document.querySelector('#calendarContent'))render();
  lastCrmRefreshAt=Date.now();
 }catch(e){page.innerHTML=`<div class="empty">Impossible de charger le CRM.<br>${esc(e.message)}</div>`}
}
async function loadCrmWorkspace(){
 const snapshot=C.external_meta
  ? await api(`/api/crm/bootstrap?section=${encodeURIComponent(C.section)}`)
  : await api(`/api/crm/bootstrap?section=${encodeURIComponent(C.section)}&view=workspace`);
 contacts=snapshot.contacts||[];
 setFtPendingFolders(snapshot.ft_pending_folders??null);
 cpfPendingFolders=snapshot.cpf_pending_folders??null;
 cpfHiddenFolders=snapshot.cpf_hidden_folders||[];
 if(snapshot.templates || C.external_meta){
  templates=snapshot.templates||{email:[],sms:[]};
  templatesLoaded=true;
 }
 formationSessions=snapshot.formation_sessions||{};
 withdrawnSessionFilters=new Set((snapshot.withdrawn_session_filters||[]).map(parts=>parts.join(sessionFilterSeparator)));
 notifications=snapshot.notifications||[];
 if(!C.external_meta)showWaitingCallNotice(notifications);
 callbackRequests=snapshot.callback_requests||[];
 callbackRequestPendingCount=Math.max(0,Number(snapshot.callback_pending_count)||0);
 crmAppointments=snapshot.appointments||[];
 crmSettings=snapshot.settings||{};
 crmUpdateRevision=snapshot.revision||'';
 updateNotificationCount();updateCallbackRequestNavCount();
 crmWorkspaceLoaded=true;
}
function ensureCrmWorkspace(){
 if(crmWorkspaceLoaded)return Promise.resolve();
 if(!workspaceRequest)workspaceRequest=loadCrmWorkspace().finally(()=>{workspaceRequest=null});
 return workspaceRequest;
}
function withCrmWorkspace(action){
 if(crmWorkspaceLoaded)return action();
 const url=location.href;
 ensureCrmWorkspace().then(()=>{if(location.href===url)action()}).catch(error=>toast(error.message,true));
}
function developmentSupportModal(){
 modal('Support développement',`<form id="developmentSupportForm" class="fields" enctype="multipart/form-data"><div class="field"><label for="developmentSupportPlatform">Plateforme concernée</label><select id="developmentSupportPlatform" name="platform" required><option value="CRM">CRM</option><option value="Gestion stagiaires">GESTION STAGIAIRES</option><option value="Site internet officiel">SITE OFFICIEL</option></select></div><div class="field full"><label for="developmentSupportUrl">URL de la page concernée</label><input id="developmentSupportUrl" name="page_url" type="url" value="${esc(location.href)}" maxlength="2000" required></div><div class="field full"><label for="developmentSupportActions">Actions à mener</label><textarea id="developmentSupportActions" name="actions" rows="8" minlength="20" maxlength="6000" placeholder="Décrivez précisément toutes les modifications et le résultat attendu." required></textarea><small>La demande sera reformulée par l’IA, puis le texte original sera aussi conservé dans Notion.</small></div><div class="field full"><label for="developmentSupportAttachment">Pièce jointe (facultative)</label><input id="developmentSupportAttachment" name="attachment" type="file" accept=".png,.jpg,.jpeg,.webp,.gif,.heic,.pdf,.doc,.docx,.xls,.xlsx,.csv,.txt"><small>Image, PDF, document Word/Excel, CSV ou TXT · 20 Mo maximum. Les images seront affichées directement dans la page Notion.</small></div></form>`,`<button class="btn" id="developmentSupportCancel">Annuler</button><button class="btn blue" id="developmentSupportSubmit">ENVOYER</button>`,'development-support-modal');
 const form=document.querySelector('#developmentSupportForm'),cancel=document.querySelector('#developmentSupportCancel'),submit=document.querySelector('#developmentSupportSubmit');
 cancel.onclick=closeModal;
 submit.onclick=()=>form.requestSubmit();
 form.onsubmit=async event=>{
  event.preventDefault();
  const attachment=form.elements.attachment.files[0];
  if(attachment&&attachment.size>20*1024*1024)return toast('La pièce jointe ne doit pas dépasser 20 Mo.',true);
  submit.disabled=true;cancel.disabled=true;submit.textContent='Envoi…';
  try{
   const result=await api('/api/crm/development-support',{method:'POST',headers:{},timeout:90000,body:new FormData(form)});
   const attachmentText=result.attachment_uploaded?' La pièce jointe a également été ajoutée à la page.':'';
   modal('Demande envoyée',`<p>La demande a été reformulée et ajoutée à Notion avec le statut <strong>À traiter</strong>.${attachmentText}</p><p><a class="btn blue" href="${esc(result.url)}" target="_blank" rel="noopener noreferrer">Ouvrir dans Notion</a></p>`,`<button class="btn" id="developmentSupportDone">Fermer</button>`,'development-support-modal');
   document.querySelector('#developmentSupportDone').onclick=closeModal;
  }catch(error){
   submit.disabled=false;cancel.disabled=false;submit.textContent='ENVOYER';toast(error.message,true);
  }
 };
}
const newContactButton=document.querySelector('#newContact'),menuToggleButton=document.querySelector('#menuToggle'),sidebarCollapseButton=document.querySelector('#sidebarCollapse'),adminToolsButton=document.querySelector('#adminToolsBtn'),adminToolsMenuElement=document.querySelector('#adminToolsMenu'),developmentSupportButton=document.querySelector('#developmentSupportBtn');
async function loadBrevoSmsCredits(){const balance=document.querySelector('#brevoSmsCredits');if(!balance)return;balance.classList.remove('error');balance.removeAttribute('title');balance.textContent='Actualisation…';try{const result=await api('/api/crm/brevo/sms-credits'),smsRemaining=brevoCreditsToSms(result?.credits);if(smsRemaining===null)throw Error('Le solde SMS Brevo est invalide.');const formattedCredits=formatBrevoCredits(result.credits);balance.textContent=`${new Intl.NumberFormat('fr-FR').format(smsRemaining)} SMS restant${smsRemaining>1?'s':''}`;balance.title=`Solde Brevo : ${formattedCredits} crédit${Number(result.credits)>1?'s':''}`}catch(e){balance.textContent=e.message;balance.classList.add('error')}}
newContactButton?.addEventListener('click',()=>withCrmWorkspace(()=>window.CRMWorkspace?CRMWorkspace.createContactModal(workspaceContext()):createContact()));developmentSupportButton?.addEventListener('click',()=>{adminToolsMenuElement?.classList.remove('open');adminToolsButton?.setAttribute('aria-expanded','false');developmentSupportModal()});document.querySelector('#manageStatusesTop')?.addEventListener('click',statusesModal);document.querySelector('#deleteCrmDatabase')?.addEventListener('click',deleteCrmDatabaseModal);window.CRMSidebarState?.initialize(document);adminToolsButton?.addEventListener('click',e=>{e.stopPropagation();const opening=!adminToolsMenuElement.classList.contains('open');adminToolsMenuElement.classList.toggle('open',opening);adminToolsButton.setAttribute('aria-expanded',opening);if(opening)loadBrevoSmsCredits()});const searchBox=document.querySelector('.search');searchBox.insertAdjacentHTML('beforeend','<div class="global-results" id="globalResults"></div>');
const normalizeGlobalSearch=value=>String(value||'').normalize('NFD').replace(/[\u0300-\u036f]/g,'').toLocaleLowerCase('fr-FR').trim();
const normalizePhoneSearch=value=>{let digits=String(value||'').replace(/\D/g,''),frenchPrefix=false;if(digits.startsWith('0033')){digits=digits.slice(4);frenchPrefix=true}else if(digits.startsWith('33')){digits=digits.slice(2);frenchPrefix=true}if(frenchPrefix&&digits.length===9)digits=`0${digits}`;return digits};
const phoneSearchQuery=value=>{const raw=String(value||'').trim();if(!/^[+\d\s().\/-]+$/.test(raw))return'';const digits=normalizePhoneSearch(raw);return digits.length>=3?digits:''};
const contactSearchFields=c=>[c.prenom,c.nom,c.mail,c.telephone,c.formation,c.lieu,c.statut];
// Search only visible fields. The same contact may be edited in place by
// another user between keystrokes, so invalidate the cached text by value.
const contactSearchCache=new WeakMap();
function contactSearchEntry(c){
 const fields=contactSearchFields(c),cached=contactSearchCache.get(c);
 if(cached&&fields.every((value,i)=>value===cached.fields[i]))return cached;
 const entry={fields,text:normalizeGlobalSearch(fields.join(' ')),phone:normalizePhoneSearch(c.telephone)};
 contactSearchCache.set(c,entry);
 return entry;
}
function contactMatchesSearch(contact,query){
 const normalized=normalizeGlobalSearch(query);
 if(!normalized)return true;
 const entry=contactSearchEntry(contact);
 if(entry.text.includes(normalized))return true;
 const phoneQuery=phoneSearchQuery(query);
 return !!phoneQuery&&entry.phone.includes(phoneQuery);
}
function contactSearchRank(c,q){
 const entry=contactSearchEntry(c),phoneQuery=phoneSearchQuery(q);
 if(phoneQuery){
  if(entry.phone===phoneQuery)return 0;
  if(entry.phone.startsWith(phoneQuery))return 1;
  return entry.phone.includes(phoneQuery)?2:3;
 }
 entry.name??=displayName(c);
 entry.names??=[c.nom,c.prenom,entry.name,`${c.nom||''} ${c.prenom||''}`].map(normalizeGlobalSearch);
 if(entry.names.some(value=>value===q))return 0;
 if(entry.names.some(value=>value.startsWith(q)))return 1;
 return entry.names.some(value=>value.includes(q))?2:3;
}
function topContactMatches(q){
 // Rank each candidate once, never inside the sort comparator.
 return crmActiveContacts().filter(c=>contactMatchesSearch(c,q)).map(c=>{
  const entry=contactSearchEntry(c);
  entry.name??=displayName(c);
  return {contact:c,rank:contactSearchRank(c,q),name:entry.name};
 }).sort((a,b)=>a.rank-b.rank||a.name.localeCompare(b.name,'fr')).slice(0,5).map(row=>row.contact);
}
const prepareGlobalContactLinks=()=>document.querySelectorAll('button[data-global-id]').forEach(button=>{const link=document.createElement('a');link.dataset.globalId=button.dataset.globalId;link.href=contactSheetUrl(button.dataset.globalId);link.target='_blank';link.rel='noopener';link.innerHTML=button.innerHTML;button.replaceWith(link)});
new MutationObserver(prepareGlobalContactLinks).observe(globalResults,{childList:true});
async function refreshCrmSectionData(section){
 if(section==='calendrier'||section==='fil-dossiers')return; // These sections load their own data.
 try{
  if(section==='notifications'||section==='fil-actu'){
   const fresh=await api(`/api/crm/contacts?section=${encodeURIComponent(section)}`);
   if(C.section===section){contacts=fresh;render()}
   return;
  }
  if(section==='demandes-rappel'){
   const fresh=await api('/api/crm/callback-requests');
   if(C.section===section){callbackRequests=fresh.callback_requests||[];callbackRequestPendingCount=Math.max(0,Number(fresh.callback_pending_count)||0);updateCallbackRequestNavCount();render()}
   return;
  }
  await refreshCrmSnapshot();
 }catch(error){toast(error.message,true)}
}
function navigateCrmSection(section,url,label){
 if(!section)return false;
 if(!crmWorkspaceLoaded && section!=='calendrier'){location.assign(url);return true}
 C.section=section;
 C.page_label=label||section;
 history.pushState({crmSection:section},'',url);
 window.scrollTo({top:0,behavior:'auto'});
 render();
 refreshCrmSectionData(section);
 return true;
}
document.querySelectorAll('.sidebar a[data-nav]').forEach(link=>link.addEventListener('click',event=>{
 if(event.defaultPrevented||event.button!==0||event.metaKey||event.ctrlKey||event.shiftKey||event.altKey)return;
 event.preventDefault();
 navigateCrmSection(link.dataset.nav,link.href,link.dataset.label);
}));
globalResults.addEventListener('click',event=>{const link=event.target.closest('a[data-global-id]');if(!link)return;const contact=contacts.find(item=>String(item.id)===link.dataset.globalId);if(contact)saveRecent(contact);globalSearch.value='';globalResults.classList.remove('open')});
const searchPages=C.external_meta?[]:[['Accueil','accueil','/crm'],['Calendrier','calendrier','/crm/calendrier'],['Notifications','notifications','/crm/notifications'],['Fil dossiers','fil-dossiers','/crm/fil-dossiers'],['Fil actu','fil-actu','/crm/fil-actu'],['Pistes','pistes','/crm/pistes'],['Relances','relances','/crm/relances'],['Inscrits','inscrits','/crm/inscrits'],['Disqualifiés','disqualifies','/crm/disqualifies'],['Contacts','contacts','/crm/contacts'],['Modèles','modeles','/crm/modeles']];const recentSearches=()=>JSON.parse(localStorage.getItem('crm-recent-searches')||'[]');const saveRecent=c=>{const next=[c.id,...recentSearches().filter(id=>id!==c.id)].slice(0,5);localStorage.setItem('crm-recent-searches',JSON.stringify(next))};function renderGlobalSearch(){const q=normalizeGlobalSearch(globalSearch.value),recent=recentSearches().map(id=>contacts.find(c=>c.id===id)).filter(contact=>contact&&!contact.archived_at).slice(0,5),found=q?topContactMatches(q):recent,pageFound=q?searchPages.filter(([label])=>normalizeGlobalSearch(label).includes(q)).slice(0,5):[];globalResults.innerHTML=(found.length&&!q?'<p>5 dernières pistes consultées</p>':'')+found.map(c=>`<button data-global-id="${c.id}"><span class="avatar">${initials(c)}</span><span>${globalContactName(c)}<small>${esc(c.formation||'Dossier')} · ${esc(c.statut)} · ${esc(contactCoordinateSummary(c))}</small></span></button>`).join('')+pageFound.map(([label,section,url])=>`<button data-global-page="${section}" data-global-url="${url}"><span class="avatar page-avatar">⌁</span><span><b>${esc(label)}</b><small>Ouvrir la rubrique CRM</small></span></button>`).join('')||(q?'<p>Aucun résultat trouvé</p>':'');globalResults.classList.toggle('open',!!q||!!found.length);document.querySelectorAll('[data-global-id]').forEach(b=>b.onclick=()=>{const c=contacts.find(x=>x.id===b.dataset.globalId);if(c)saveRecent(c);globalSearch.value='';globalResults.classList.remove('open');showContact(b.dataset.globalId)});document.querySelectorAll('[data-global-page]').forEach(b=>b.onclick=()=>{globalSearch.value='';globalResults.classList.remove('open');navigateCrmSection(b.dataset.globalPage,b.dataset.globalUrl)})}globalSearch.onfocus=()=>withCrmWorkspace(renderGlobalSearch);globalSearch.oninput=globalSearch.onfocus;
document.addEventListener('click',e=>{if(!searchBox.contains(e.target))globalResults.classList.remove('open')});
globalSearch.onkeydown=async e=>{if(e.key==='Enter'){try{await ensureCrmWorkspace()}catch(error){return toast(error.message,true)}if(C.external_meta){globalResults.querySelector('[data-global-id]')?.click();return}C.section='contacts';history.pushState({},'',`/crm/contacts`);render();const x=document.querySelector('#listSearch');if(x){x.value=globalSearch.value;x.dispatchEvent(new Event('input'))}}};window.onpopstate=()=>location.reload();init();
// Synchronisation collaborative légère : une seule requête à la fois, uniquement
// lorsque l'onglet est visible. Un rechargement complet n'a lieu que si la liste
// des contacts a réellement changé.
const CRM_REFRESH_INTERVAL_MS=180000,CRM_VISIBILITY_REFRESH_MIN_MS=30000;
let crmRefreshTimer=null,crmRefreshInFlight=false,lastCrmRefreshAt=0,crmUpdateCursor='',crmUpdateRevision='';
function scheduleCrmRefresh(delay=CRM_REFRESH_INTERVAL_MS){clearTimeout(crmRefreshTimer);crmRefreshTimer=setTimeout(refreshCrmSnapshot,delay)}
function refreshPipelineQueues(){
 if(C.section!=='pistes'||new URLSearchParams(location.search).has('fiche'))return;
 const activeContacts=crmActiveContacts();
 for(const status of [CPF_PENDING_PIPELINE_STATUS,FT_PENDING_PIPELINE_STATUS,FT_REVIEW_PIPELINE_STATUS,'A relancer',MISSING_RELANCE_PIPELINE_STATUS]){
  const count=document.querySelector(`[data-status="${status}"] b`);
  if(count)count.textContent=pipelineStatusCount(activeContacts,status);
 }
 if(document.querySelector('#cpfHiddenPanel'))refreshHiddenCpfPanel();
 document.querySelector('#listSearch')?.dispatchEvent(new Event('input',{bubbles:true}));
}
function refreshDashboardToday(membershipChanged=false){
 const toolbar=document.querySelector('[data-dashboard-today-start]');
 if(toolbar&&(membershipChanged||Number(toolbar.dataset.dashboardTodayStart)!==dashboardFullRange('today').start.getTime()))render();
}
async function refreshCrmSnapshot(){
 if(C.external_meta){try{if(!document.hidden)await window.CRMExternalMeta.refresh()}finally{scheduleCrmRefresh()}return}
 if(document.hidden||crmRefreshInFlight){scheduleCrmRefresh();return}
 crmRefreshInFlight=true;
 try{
  const id=new URLSearchParams(location.search).get('fiche'),section=C.section,refreshParams=new URLSearchParams({delta:'1',view:'workspace'});
  if(section==='calendrier'&&!id){await loadCalendar();lastCrmRefreshAt=Date.now();return}
  if(!crmWorkspaceLoaded)return;
  const visibilityAtStart=section==='pistes'?cpfVisibilityRevision:null;
  if(id)refreshParams.set('contact_id',id);
  if(['pistes','demandes-rappel'].includes(C.section))refreshParams.set('section',C.section);
  if(crmUpdateCursor)refreshParams.set('cursor',crmUpdateCursor);
  if(crmUpdateRevision)refreshParams.set('revision',crmUpdateRevision);
  const suffix=`?${refreshParams}`;
  const snapshot=await api(`/api/crm/contacts/updates${suffix}`);
  if(section!==C.section||id!==new URLSearchParams(location.search).get('fiche'))return;
  if(snapshot.unchanged){refreshDashboardToday();crmUpdateRevision=snapshot.revision||'';lastCrmRefreshAt=Date.now();return}
  const updates=snapshot.contacts||[];
  const pipelineContactChanged=updates.some(update=>['cpf_status','relance_date','statut','statut_secondaire','statut_demande_financement_ft','financement_ft'].some(field=>Object.prototype.hasOwnProperty.call(update,field)&&contactInStore(update.id)?.[field]!==update[field]));
  const hasAppointments=Array.isArray(snapshot.appointments);
  if(snapshot.delta&&hasAppointments){
   const merged=new Map(crmAppointments.map(item=>[String(item.id),item]));
   (snapshot.removed_appointments||[]).forEach(id=>merged.delete(String(id)));
   snapshot.appointments.forEach(item=>merged.set(String(item.id),item));
   snapshot.appointments=[...merged.values()].sort((a,b)=>String(a.start_time||'').localeCompare(String(b.start_time||'')));
  }
  const appointmentsChanged=hasAppointments&&window.CRMAppointmentState.signature(snapshot.appointments)!==window.CRMAppointmentState.signature(crmAppointments);
  const appointmentState=window.CRMAppointmentState;
  const selectedAppointmentsChanged=id&&appointmentsChanged&&
   appointmentState.signature(appointmentState.rowsForContact(id,crmAppointments))!==appointmentState.signature(appointmentState.rowsForContact(id,snapshot.appointments));
  if(hasAppointments&&appointmentsChanged)crmAppointments=snapshot.appointments;
  const knownIds=new Set(contacts.map(contact=>String(contact.id)));
  const membershipChanged=(!snapshot.delta&&updates.length!==contacts.length)||(snapshot.removed_contacts||[]).length>0||updates.some(contact=>!knownIds.has(String(contact.id)));
  if(membershipChanged){
   const detailed=new Map(contacts.filter(contact=>!contact._summary).map(contact=>[String(contact.id),contact]));
   const fresh=await api(`/api/crm/contacts?section=${encodeURIComponent(C.section)}`);
   if(section!==C.section||id!==new URLSearchParams(location.search).get('fiche'))return;
   contacts=fresh.map(summary=>{
    const detail=detailed.get(String(summary.id));
    if(!detail)return summary;
    const merged={...summary,...detail,cpf_status:summary.cpf_status,relance_date:summary.relance_date,statut:summary.statut,statut_secondaire:summary.statut_secondaire,financement_ft:summary.financement_ft,statut_demande_financement_ft:summary.statut_demande_financement_ft,statut_demande_financement_ft_source:summary.statut_demande_financement_ft_source};
    delete merged._summary;
    return merged;
   });
  }else updates.forEach(update=>mergeContactInStore(update.id,update));
  const staleVisibility=section==='pistes'&&(cpfVisibilitySaving||cpfVisibilityRevision!==visibilityAtStart);
  const foldersChanged=!staleVisibility&&Object.hasOwn(snapshot,'cpf_pending_folders')&&
   JSON.stringify(snapshot.cpf_pending_folders)!==JSON.stringify(cpfPendingFolders);
  const hiddenChanged=!staleVisibility&&Object.hasOwn(snapshot,'cpf_hidden_folders')&&
   JSON.stringify(snapshot.cpf_hidden_folders)!==JSON.stringify(cpfHiddenFolders);
  const ftChanged=Array.isArray(snapshot.ft_pending_folders)&&JSON.stringify(snapshot.ft_pending_folders)!==JSON.stringify(ftPendingFolders);
  if(ftChanged)setFtPendingFolders(snapshot.ft_pending_folders);
  if(foldersChanged)cpfPendingFolders=snapshot.cpf_pending_folders;
  if(hiddenChanged)cpfHiddenFolders=snapshot.cpf_hidden_folders;
  if(snapshot.selected)mergeContactInStore(snapshot.selected.id,snapshot.selected);
  refreshDashboardToday(membershipChanged);
  if(Object.prototype.hasOwnProperty.call(snapshot,'callback_pending_count')){
   callbackRequestPendingCount=Math.max(0,Number(snapshot.callback_pending_count)||0);
   updateCallbackRequestNavCount();
  }
  if(Array.isArray(snapshot.callback_requests)){
   callbackRequests=snapshot.callback_requests;
   if(C.section==='demandes-rappel'&&!id)drawCallbackRequests();
  }
  updateLeadCount();
  updateVisibleAppointmentData();
  if(membershipChanged||pipelineContactChanged||foldersChanged||hiddenChanged||ftChanged)refreshPipelineQueues();
  const current=id?contactInStore(id):null;
  if(current){
   if(ftChanged){
    updateFundingBadges(current);
    const step=document.querySelector('[data-secondary-step="Financement FT en cours"]');
    if(step)step.textContent=ftPendingContacts.has(String(current.id))?FT_PENDING_PIPELINE_STATUS:FT_REVIEW_PIPELINE_STATUS;
   }
   renderContactAppointmentSummary(current);
   if(selectedAppointmentsChanged&&document.querySelector('#appointmentList'))void loadCalendlyAppointments(current);
   const feedRoot=document.querySelector('#activityFeed'),filterRoot=document.querySelector('#activityFilters'),pubRoot=document.querySelector('#publicationFeed'),refreshActivity=()=>filterRoot?.dispatchEvent(new Event('crm:refresh'));
   if(filterRoot)refreshActivity();else if(feedRoot)feedRoot.innerHTML=feed(current);
   if(pubRoot&&!filterRoot){pubRoot.innerHTML=publications(current);bindPublicationFeed(current,pubRoot,refreshActivity)}
  }
  crmUpdateCursor=staleVisibility?'':snapshot.cursor||'';
  crmUpdateRevision=staleVisibility?'':snapshot.revision||'';
  lastCrmRefreshAt=Date.now();
 }catch(_){crmUpdateCursor='';crmUpdateRevision='';/* Reprendre un instantané complet après une application partielle. */}
 finally{crmRefreshInFlight=false;scheduleCrmRefresh()}
}
document.addEventListener('visibilitychange',()=>{
  clearTimeout(availabilityTimer);
  if(!document.hidden&&C.section==='calendrier')calendarAvailability?.load();
});
document.addEventListener('visibilitychange',()=>{if(!document.hidden){const remaining=CRM_VISIBILITY_REFRESH_MIN_MS-(Date.now()-lastCrmRefreshAt);if(remaining<=0){clearTimeout(crmRefreshTimer);refreshCrmSnapshot()}else scheduleCrmRefresh(remaining)}});scheduleCrmRefresh();
if(!C.external_meta){
 window.setInterval(refreshWaitingCallNotice,20000);
 document.addEventListener('visibilitychange',()=>{if(!document.hidden)refreshWaitingCallNotice()});
}
