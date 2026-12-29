let browsingCourses = formationFirst;
let fromCatalogue = formationFirst;
function newDeskCallKey() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, '0')).join('');
}
const deskCallKey = newDeskCallKey();
const notesButton = document.getElementById('openCallNotes');
const notesDialog = document.getElementById('notesDialog');
const liveNotes = document.getElementById('liveNotes');
const notesForm = document.getElementById('notesForm');
const interruption = document.getElementById('interruptedFields');
const receiptArea = document.getElementById('callReceipt');

document.getElementById('browseCourses')?.addEventListener('click', () => {
  browsingCourses = true;
  fromCatalogue = false;
  requestType = '';
  showStep(3);
  formationSearch.focus();
});

function setCpfBalance(consulted) {
  const balance = document.getElementById('cpf_montant');
  const pending = document.getElementById('cpfPending');
  cpfMontantField.hidden = !consulted;
  if (pending) {
    pending.disabled = !consulted;
    pending.required = false;
    if (!consulted) pending.checked = false;
  }
  balance.disabled = !consulted || Boolean(pending?.checked);
  balance.required = !formationFirst && !balance.disabled;
  if (balance.disabled) balance.value = '';
}
document.getElementById('cpfPending')?.addEventListener('change', () => setCpfBalance(true));

function deskJsonHeaders() {
  const headers = {'Content-Type': 'application/json'};
  if (document.body.dataset.deskCsrf) headers['X-CSRF-Token'] = document.body.dataset.deskCsrf;
  return headers;
}

function dossierGroup(parent, facts) {
  const entries = facts.filter(([, value]) => typeof value === 'string' && value.trim());
  if (!entries.length) return;
  const list = document.createElement('dl');
  list.className = 'dossier-rows';
  for (const [label, value] of entries) {
    const row = document.createElement('div');
    if (value.length > 70) row.className = 'long-fact';
    const term = document.createElement('dt'), detail = document.createElement('dd');
    term.textContent = label;
    detail.textContent = value;
    row.append(term, detail);
    list.append(row);
  }
  parent.append(list);
}

function renderDeskCnaps(facts) {
  cnapsDesk.hidden = !facts;
  if (formationFirst) {
    document.getElementById('deskCnapsStatus').textContent = facts?.status || 'Non renseigné / non concerné';
    document.getElementById('deskCnapsDetail').textContent = facts?.checked ? 'Dernier contrôle : ' + facts.checked : '';
  }
  cnapsResult.replaceChildren();
  const original = document.getElementById('cnapsOriginal');
  original.replaceChildren();
  if (!facts) return;
  const documentCount = facts.documents?.length || 0;
  document.getElementById('cnapsPreview').textContent = documentCount ? documentCount + (documentCount === 1 ? ' document' : ' documents') : '';
  dossierGroup(cnapsResult, [
    [`Demande auprès du ${securityAuthority}`, facts.request_wording], ['Dernière consultation', facts.checked],
  ]);
  if (facts.documents?.length) {
    const list = document.createElement('ul');
    list.className = 'dossier-documents';
    for (const doc of facts.documents) {
      const item = document.createElement('li');
      const name = document.createElement('strong'), wording = document.createElement('span');
      name.textContent = doc.name;
      wording.textContent = doc.wording;
      item.append(name, wording);
      list.append(item);
    }
    cnapsResult.append(list);
  }
  dossierGroup(cnapsResult, [
    ['Vérification des documents', facts.document_note], ['Documents consultés le', facts.card_checked !== facts.checked ? facts.card_checked : ''],
    ['Ce que l’appelant a déclaré', [
      facts.account === 'Créé' ? `Compte en ligne du ${securityAuthority} créé.` : (facts.account === 'Non créé' ? `Compte en ligne du ${securityAuthority} non créé.` : ''),
      facts.card === 'Oui' ? 'Dit détenir une carte professionnelle.' : (facts.card === 'Non' ? 'Dit ne pas détenir de carte professionnelle.' : ''),
    ].filter(Boolean).join(' ')],
  ]);
  dossierGroup(original, [
    [`Suivi du ${securityAuthority}`, facts.status], ['Références des documents', (facts.titles || []).join(' • ')],
  ]);
  refreshDeskCnaps.hidden = !facts.can_check;
}

function showNextCall(appointment, preview = false) {
  const card = document.getElementById('dossierNext');
  document.getElementById(preview ? 'callerAgendaSlot' : 'dossierAgendaSlot').append(card);
  card.classList.toggle('is-booked', Boolean(appointment));
  document.getElementById('nextCallLabel').textContent = appointment?.in_slot ? 'Rendez-vous téléphonique · créneau en cours' : 'Prochain rendez-vous téléphonique';
  document.getElementById('nextCallWhen').textContent = appointment?.when || 'Aucun créneau confirmé';
  const date = document.getElementById('nextCallDate');
  date.textContent = appointment ? [appointment.full_date, 'Heure de Paris'].filter(Boolean).join(' · ') : '';
  date.hidden = !appointment;
  const host = document.getElementById('nextCallHost');
  host.hidden = !appointment;
  host.querySelector('.meeting-host-name').textContent = appointment?.host_name ? 'Avec ' + appointment.host_name : 'Conseiller à préciser';
  const portrait = host.querySelector('.team-portrait');
  if (appointment?.avatar) portrait.dataset.advisor = appointment.avatar;
  else delete portrait.dataset.advisor;
}

function deskHistoryList(id, entries, empty, render) {
  const list = document.getElementById(id);
  if (!list) return;
  list.replaceChildren();
  if (!entries.length) {
    const message = document.createElement('p');
    message.className = 'desk-history-empty';
    message.textContent = empty;
    list.append(message);
    return;
  }
  for (const entry of entries) {
    const row = document.createElement('article');
    row.className = 'desk-history-item';
    render(row, entry);
    list.append(row);
  }
}
function deskHistoryText(parent, tag, value, className = '') {
  if (!value) return;
  const element = document.createElement(tag);
  element.className = className;
  element.textContent = value;
  parent.append(element);
}
function renderDeskSummary(summary) {
  if (!formationFirst) return;
  const set = (id, value) => { document.getElementById(id).textContent = value || ''; };
  set('deskRawStatus', summary.archive ? 'Archivé' : summary.statut || 'Non renseigné');
  set('deskStatusDetail', [summary.statut_secondaire, summary.statut_depuis].filter(Boolean).join(' · '));
  set('deskSession', summary.session || 'Session non renseignée');
  set('deskSessionCentre', [summary.formation, summary.centre].filter(Boolean).join(' · '));
  set('deskCnapsStatus', summary.cnaps?.status || 'Non renseigné / non concerné');
  set('deskCnapsDetail', summary.cnaps?.checked ? 'Dernier contrôle : ' + summary.cnaps.checked : '');
  const funding = summary.france_travail_funding || {};
  set('deskFundingStatus', funding.label || 'Non renseigné');
  set('deskFundingDetail', funding.detail || '');
  document.getElementById('deskFundingSummary').dataset.tone = funding.tone || 'neutral';
  const whatsapp = document.getElementById('deskWhatsapp');
  if (whatsapp && !deskWhatsappTouched) whatsapp.checked = summary.appel_whatsapp === true;
  const appointments = summary.appointment_history || [];
  const calls = summary.call_history || [];
  set('deskAppointmentsCount', String(appointments.length));
  set('deskCallHistoryCount', String(calls.length));
  set('deskInternalNotesCount', String((summary.internal_notes || []).length));
  document.getElementById('deskRebookNotice').hidden = !summary.rebook_after_missed_call;
  deskHistoryList('deskAppointmentHistory', appointments, 'Aucun rendez-vous téléphonique enregistré.', (row, item) => {
    const top = document.createElement('div'); top.className = 'desk-history-top';
    deskHistoryText(top, 'strong', item.when);
    const status = document.createElement('span'); status.className = 'desk-history-status'; status.dataset.tone = item.state; status.textContent = item.status_label; top.append(status);
    row.append(top);
    deskHistoryText(row, 'span', item.subject);
    deskHistoryText(row, 'small', item.host ? 'Avec ' + item.host : '');
  });
  const notesRow = (row, item) => {
    deskHistoryText(row, 'strong', [item.when, item.author].filter(Boolean).join(' · ') || 'Note enregistrée');
    deskHistoryText(row, 'p', item.text || 'Aucune précision partagée.', 'desk-history-note');
  };
  deskHistoryList('deskCallHistory', calls, 'Aucune précision enregistrée ou partagée.', notesRow);
  set('deskNotesScope', summary.notes_scope === 'internal' ? 'Notes et publications de la fiche CRM' : 'Uniquement les informations autorisées pour le secrétariat');
  deskHistoryList('deskInternalNotes', summary.internal_notes || [], 'Aucune note accessible.', notesRow);
}
function showDossier(summary, focus = true) {
  dossierFacts.replaceChildren();
  const exchanges = document.getElementById('dossierExchanges');
  exchanges.replaceChildren();
  document.getElementById('requestPreview').textContent = summary.statut_depuis || '';
  showNextCall(summary.next_appointment);
  for (const panel of verifiedDossier.querySelectorAll('details')) panel.open = false;
  dossierStatus.textContent = summary.stage_label || 'Situation à préciser';
  dossierStatus.dataset.tone = (summary.archive || summary.statut === 'Disqualifié') ? 'closed' : (summary.statut === 'Converti' ? 'success' : 'active');
  document.getElementById('dossierCourse').textContent = summary.course_label || 'Formation à préciser avec l’école';
  const purpose = document.getElementById('dossierPurpose');
  purpose.textContent = summary.course_purpose || '';
  purpose.hidden = !summary.course_purpose;
  if (!formationFirst) document.getElementById('dossierWording').textContent = summary.phone_wording || 'Que souhaitez-vous que je vérifie avec votre conseiller ?';
  dossierGroup(dossierFacts, [
    ['Situation mise à jour le', summary.statut_depuis],
    ['Raison de la clôture', summary.motif_disqualification], ['Reprise du suivi prévue le', summary.reactivation],
  ]);
  document.getElementById('requestPanel').hidden = !dossierFacts.childElementCount;
  dossierGroup(exchanges, [
    ['Prochaine action', summary.prochaine_action], ['Rappel en attente', summary.rappel], ['Relance prévue', summary.relance],
    ['Conseiller du dossier', summary.conseiller], ['Dernier échange', summary.dernier_echange],
    ['Centre de formation', summary.centre], ['Dates de formation', summary.session],
    ['Démarche en cours', summary.secondary_label], ['Financement évoqué', summary.financement],
  ]);
  document.getElementById('dossierEssentials').hidden = !exchanges.childElementCount;
  renderDossierMessages(summary.messages || [], summary.phone_booking_url);
  if (!formationFirst) document.getElementById('messagePanel').open = Boolean(summary.messages?.some(message => message.status !== 'processed'));
  const original = document.getElementById('dossierOriginal');
  original.replaceChildren();
  dossierGroup(original, [
    ['Formation', summary.formation], ['Statut du dossier', summary.statut], ['Étape complémentaire', summary.statut_secondaire],
  ]);
  document.getElementById('dossierReferences').hidden = !original.childElementCount && !summary.cnaps;
  cnapsFeedback.textContent = '';
  renderDeskCnaps(summary.cnaps);
  renderDeskSummary(summary);
  verifiedDossier.hidden = false;
  if (focus && currentStep === 2) {
    const heading = verifiedDossier.querySelector('h3');
    heading.tabIndex = -1;
    heading.focus({preventScroll: true});
    const top = document.getElementById('callerIdentity').hidden ? verifiedDossier : document.getElementById('callerResult');
    top.scrollIntoView?.({block: 'start'});
  }
  if (summary.cnaps?.can_check) loadDeskCnaps(false);
}

function currentDeskIdentity() {
  const form = callerForm.elements;
  return {confirmed_contact_id: existingCrmContactId, verify_identity: true, selected_by_name: selectedByName, email: form.email.value,
    telephone: form.telephone.value, prenom: form.prenom.value, nom: form.nom.value};
}

async function loadDeskCnaps(refresh) {
  const version = callerLookupVersion, identity = currentDeskIdentity();
  refreshDeskCnaps.disabled = true;
  cnapsFeedback.textContent = 'Consultation du suivi…';
  try {
    const result = await aiFetch('/api/secretariat/suivi-cnaps', {...identity, refresh});
    if (version !== callerLookupVersion || existingCrmContactId !== identity.confirmed_contact_id) return;
    if (!result.cnaps) throw new Error('Suivi indisponible');
    renderDeskCnaps(result.cnaps);
    cnapsFeedback.textContent = '';
  } catch (_) {
    if (version === callerLookupVersion) cnapsFeedback.textContent = 'Actualisation indisponible. Les informations affichées proviennent du dernier suivi enregistré. Réessayez ou transmettez la question à un conseiller.';
  } finally {
    if (version === callerLookupVersion) refreshDeskCnaps.disabled = false;
  }
}
refreshDeskCnaps.onclick = () => loadDeskCnaps(true);

function setCallbackMode(active) {
  interruption.hidden = !active;
  resumeCall.hidden = active;
  prepareCallback.hidden = active || deskBookingConfirmed() || bookingPending;
  saveInterrupted.hidden = !active;
  liveNotes.required = interruptPhone.required = active;
  notesHeading.textContent = active ? 'Enregistrer un rappel' : 'Notes d’appel';
  interruptError.hidden = true;
}
notesButton.onclick = () => {
  liveNotes.value = precision.value;
  interruptPhone.value = callerForm.elements.telephone.value;
  interruptOwner.value = callbackRecipient.value;
  interruptDue.value = callbackDue.value;
  setCallbackMode(false);
  notesDialog.showModal();
  liveNotes.focus();
};
liveNotes.addEventListener('input', () => { precision.value = liveNotes.value; });
interruptDue.oninput = () => { callbackDue.value = interruptDue.value; };
interruptOwner.onchange = () => { callbackRecipient.value = interruptOwner.value; };
interruptPhone.oninput = () => {
  if (deskBookingConfirmed() || bookingPending) return;
  callerForm.elements.telephone.value = interruptPhone.value;
  callerForm.elements.telephone.dispatchEvent(new Event('input', {bubbles: true}));
};
notesDialog.addEventListener('cancel', event => { if (saveInterrupted.disabled) event.preventDefault(); });
for (const button of [closeCallNotes, resumeCall]) button.onclick = () => notesDialog.close();
prepareCallback.onclick = () => {
  if (deskBookingConfirmed() || bookingPending) return;
  setCallbackMode(true);
  (interruptPhone.value ? liveNotes : interruptPhone).focus();
};
notesForm.addEventListener('submit', async event => {
  event.preventDefault();
  if (deskBookingConfirmed() || bookingPending) return;
  if (interruption.hidden || saveInterrupted.disabled || !notesForm.reportValidity()) return;
  if (!normalizedPhone(interruptPhone.value) || !liveNotes.value.trim()) {
    interruptError.textContent = 'Indiquez un numéro de téléphone valide et le motif du rappel.';
    interruptError.hidden = false;
    return;
  }
  saveInterrupted.disabled = closeCallNotes.disabled = true;
  const payload = callData(!calendlyEvent);
  if (browsingCourses) {
    const choice = trainingInfo.querySelector('input[name="formation_date_souhaitee"]:checked');
    payload.formation = formation.value;
    payload.formation_date_souhaitee = choice?.value || '';
    payload.formation_date_status = choice?.dataset.undecided || choice?.dataset.intake ? 'a_definir' : '';
    payload.rentree_souhaitee = choice?.dataset.intake || document.getElementById('rentreeSouhaitee').value;
  }
  Object.assign(payload, {
    type: 'autre', share_with_desk: true, telephone: interruptPhone.value.trim(), notes: liveNotes.value.trim(),
    callback_motif: requestType === 'formation' || browsingCourses ? 'formation' : (requestType === 'suivi' ? 'suivi' : 'message'),
    callback_recipient: interruptOwner.value, callback_due_at: interruptDue.value,
  });
  if (!calendlyEvent && !document.querySelector('input[name="wants_rdv"]:checked')) payload.rdv = 'Non abordé';
  try {
    await submitDeskCall(payload);
    notesDialog.close();
    document.querySelector('[data-step="8"] h2').focus();
  } catch (exception) {
    interruptError.textContent = exception.message;
    interruptError.hidden = false;
  } finally {
    saveInterrupted.disabled = closeCallNotes.disabled = false;
  }
});

async function postDeskData(path, payload) {
  const response = await fetch(path, {method: 'POST', headers: deskJsonHeaders(), body: JSON.stringify(payload)});
  const result = await response.json().catch(() => ({}));
  if (!response.ok || result.ok === false) {
    const error = new Error(result.error || 'L’enregistrement a échoué. Réessayez.');
    error.status = response.status;
    throw error;
  }
  return result;
}

// A retry after a lost response may return the receipt for an earlier submission.
const callSubmissions = new Map();
async function submitDeskCall(payload) {
  if (formationFirst) {
    if (deskSessionRequired) payload.desk_session_required = true;
    payload.submission_id = newDeskCallKey();
    callSubmissions.set(payload.submission_id, payload);
  }
  let result;
  const postCall = () => postDeskData('/api/secretariat/demandes', payload);
  try {
    result = await postCall();
  } catch (error) {
    if (!deskFeedback || ![401, 403].includes(error.status)) throw error;
    deskSessionRequired = payload.desk_session_required = true;
    const errorTarget = notesDialog.open ? interruptError : currentStep === 6 ? appointmentError : document.getElementById('error');
    errorTarget.before(callReconnect);
    callReconnect.hidden = false;
    if (!await refreshFeedbackSession()) throw new Error('Enregistrement en attente de votre reconnexion.');
    result = await postCall();
  }
  if (callReconnect) callReconnect.hidden = true;
  if (formationFirst && !result.demande?.id) throw new Error('La confirmation de l’enregistrement est indisponible. Réessayez.');
  browsingCourses = false;
  const savedPayload = callSubmissions.get(result.demande?.submission_id) || payload;
  renderReceipt(result, savedPayload);
  if (savedPayload !== payload) doneSummary.textContent += ' Le premier envoi avait déjà été enregistré. Le récapitulatif reprend les informations de cet envoi.';
  callSubmissions.clear();
  showStep(8);
  if (deskFeedback) {
    deskFeedback.dataset.requestId = result.demande.id;
    document.getElementById('savedFeedbackSlot').append(deskFeedback);
    document.getElementById('deskFeedbackHint').textContent = 'Vous pouvez aussi envoyer une précision après l’enregistrement de l’appel.';
    feedbackSend.hidden = false;
    if (feedbackField.value.trim()) void sendDeskFeedback();
  }
}

const deskFeedback = document.getElementById('deskFeedback');
const feedbackField = document.getElementById('deskFeedbackText');
const feedbackStatus = document.getElementById('deskFeedbackStatus');
const feedbackSend = document.getElementById('sendDeskFeedback');
const feedbackLogin = document.getElementById('deskFeedbackLogin');
const feedbackDialog = document.getElementById('feedbackDialog');
const newCallButton = document.getElementById('startNewDeskCall');
const callReconnect = document.getElementById('callReconnect');
let deskSessionRequired = Boolean(document.body.dataset.deskRole);
let feedbackLoginOpened = false;
let feedbackRecorded = false;
let feedbackSessionRefresh = null;

async function refreshFeedbackSession() {
  // The operator may have signed in in another tab without reloading the current call.
  if (!feedbackSessionRefresh) {
    feedbackSessionRefresh = fetch('/api/secretariat/session', {cache: 'no-store'})
      .then(async response => {
        if (response.status === 401 || response.status === 403) {
          delete document.body.dataset.deskCsrf;
          if (feedbackLogin) feedbackLogin.hidden = false;
          return false;
        }
        if (!response.ok) throw new Error('Connexion au secrétariat indisponible. Réessayez.');
        const result = await response.json();
        if (typeof result.csrf !== 'string' || !result.csrf) throw new Error('Connexion au secrétariat à vérifier.');
        deskSessionRequired = true;
        document.body.dataset.deskCsrf = result.csrf;
        if (feedbackLogin) feedbackLogin.hidden = true;
        feedbackLoginOpened = false;
        return true;
      }).finally(() => { feedbackSessionRefresh = null; });
  }
  return feedbackSessionRefresh;
}

for (const link of document.querySelectorAll('#deskFeedbackLoginLink, #callReconnectLink')) {
  link.addEventListener('click', () => { feedbackLoginOpened = true; });
}
window.addEventListener('focus', () => {
  if (feedbackLoginOpened) refreshFeedbackSession().then(connected => {
    if (connected && !feedbackRecorded && feedbackField.value.trim()) {
      feedbackStatus.textContent = deskFeedback.dataset.requestId
        ? 'Connexion établie. Vous pouvez envoyer votre signalement.' : 'Connexion établie. Votre signalement sera envoyé à la fin de l’appel.';
    }
  }).catch(() => { feedbackStatus.textContent = 'Connexion à vérifier. Votre texte est conservé.'; });
});

document.getElementById('openDeskFeedback')?.addEventListener('click', () => {
  document.getElementById('feedbackDialogSlot').append(deskFeedback);
  feedbackDialog.showModal();
  feedbackField.focus({preventScroll: true});
});
document.getElementById('closeDeskFeedback')?.addEventListener('click', () => feedbackDialog.close());
feedbackDialog?.addEventListener('close', () => {
  document.getElementById(deskFeedback.dataset.requestId ? 'savedFeedbackSlot' : 'reviewFeedbackSlot').append(deskFeedback);
});

async function sendDeskFeedback() {
  if (feedbackSend.disabled || !deskFeedback.dataset.requestId) return;
  const message = feedbackField.value.trim();
  if (!message) {
    feedbackStatus.textContent = 'Saisissez la précision à transmettre.';
    feedbackField.focus();
    return;
  }
  feedbackField.readOnly = feedbackSend.disabled = newCallButton.disabled = true;
  feedbackStatus.textContent = 'Envoi du signalement…';
  const path = '/api/secretariat/demandes/' + encodeURIComponent(deskFeedback.dataset.requestId) + '/information-manquante';
  const post = () => postDeskData(path, {call_key: deskCallKey, message});
  try {
    let result;
    if (document.body.dataset.deskCsrf) {
      try { result = await post(); }
      catch (error) { if (error.status !== 401 && error.status !== 403) throw error; }
    }
    if (!result) {
      if (!await refreshFeedbackSession()) {
        feedbackStatus.textContent = 'Brouillon conservé. Connectez-vous pour envoyer votre signalement à Clément.';
        return;
      }
      result = await post();
    }
    if (!['sent', 'unknown'].includes(result?.status)) {
      throw new Error('La messagerie n’a pas confirmé le signalement. Votre texte est conservé. Réessayez.');
    }
    feedbackRecorded = true;
    feedbackStatus.textContent = result.status === 'sent' ? 'Signalement envoyé à Clément.'
      : 'Signalement enregistré. La messagerie n’a pas confirmé sa réception.';
  } catch (error) {
    feedbackStatus.textContent = error instanceof TypeError ? 'Connexion interrompue. Réessayez l’envoi.' : error.message;
  } finally {
    newCallButton.disabled = false;
    feedbackField.readOnly = feedbackSend.disabled = feedbackRecorded;
  }
}

deskFeedback?.addEventListener('submit', event => { event.preventDefault(); void sendDeskFeedback(); });
function deskCallInProgress() {
  if (!formationFirst || currentStep === 8) return false;
  return Boolean(bookingPending || bookingUncertain || deskBookingConfirmed() || hasSelectedSession()
    || precision.value.trim() || liveNotes.value.trim() || interruptPhone.value.trim()
    || [...callerForm.querySelectorAll('input:not([type=hidden]):not([type=checkbox])')].some(input => input.value.trim())
    || qualificationForm.querySelector('input:checked'));
}
function feedbackBeforeUnload(event) {
  if (deskCallInProgress() || (!feedbackRecorded && feedbackField?.value.trim())) {
    event.preventDefault();
    event.returnValue = '';
  }
}
window.addEventListener('beforeunload', feedbackBeforeUnload);
newCallButton.addEventListener('click', () => {
  if (!feedbackRecorded && feedbackField?.value.trim() &&
      !window.confirm('Le signalement n’a pas été envoyé. Voulez-vous abandonner ce brouillon et commencer un nouvel appel ?')) return;
  window.removeEventListener('beforeunload', feedbackBeforeUnload);
  location.reload();
});

function receiptRow(label, value, status = '') {
  const row = document.createElement('div');
  row.className = 'receipt-row';
  if (status) row.dataset.status = status;
  const title = document.createElement('strong'), detail = document.createElement('span');
  title.textContent = label;
  detail.textContent = value;
  row.append(title, detail);
  receiptArea.append(row);
  return row;
}

function receiptDeadline(iso) {
  if (!iso) return '';
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return '';
  return new Intl.DateTimeFormat('fr-FR', {dateStyle: 'short', timeStyle: 'short', timeZone: 'Europe/Paris'}).format(date);
}

function renderCallOverview(container, payload, receipt) {
  container.replaceChildren();
  function section(title, rows) {
    const group = document.createElement('section');
    dossierGroup(group, rows);
    if (!group.childElementCount) return;
    const heading = document.createElement('h3');
    heading.textContent = title;
    group.prepend(heading);
    container.append(group);
  }
  section('Appelant', [
    ['Nom et prénom', payload.nom || 'Non renseignés'], ['Téléphone', payload.telephone],
    ['E-mail', payload.email || 'Non renseigné'],
    ['Mode d’appel', payload.appel_whatsapp === true ? 'WhatsApp' : ''],
  ]);
  const course = formations.find(item => item.code === payload.formation);
  const centre = course?.centres.find(item => item.code === payload.formation_centre);
  if (course) {
    section('Formation et dates', [
      ['Formation', course.label], ['Centre', centre?.label || (payload.formation_centre && course.intake_centre === payload.formation_centre ? course.location : '')],
      ['Session ou rentrée souhaitée', payload.formation_session_label || payload.rentree_souhaitee ||
        payload.formation_date_souhaitee || (payload.formation_date_status ? 'Dates à définir' : 'Non précisée')],
      ['Examen', payload.formation_date_examen?.replace(/^(\d{4})-(\d{2})-(\d{2})$/, '$3/$2/$1')],
    ]);
  }
  const answer = key => ({OUI: 'Oui', NON: 'Non', A_CONFIRMER: 'À confirmer'})[payload[key]];
  section('Financement et devis', [
    ['Compte CPF consulté', answer('cpf_consulte')], ['Solde CPF', payload.cpf_montant ? payload.cpf_montant + ' €' :
      (payload.cpf_consulte === 'OUI' ? 'À préciser' : '')],
    ['Inscription à France Travail', answer('inscrit_ft')], ['Financement France Travail souhaité', answer('france_travail')],
    ['Financement personnel en cas de refus', answer('ft_refus_ok')], ['Financement personnel du reste à charge', answer('financement_perso')],
    ['Identité Numérique La Poste créée', answer('identite_numerique')], ['Devis souhaité', answer('devis')],
  ]);
  section('Réponses réglementaires', [
    ['Carte professionnelle en cours de validité', answer('cnaps_ok')],
    ['Garde à vue ou prise d’empreintes déclarée', answer('garde_vue')], ['Titre de séjour', answer('titre_sejour')],
  ]);
  const time = [payload.rdv_date, payload.rdv_time].filter(Boolean).join(' à ');
  if (!receipt) section('Rendez-vous téléphonique', [['Rendez-vous', time || payload.rdv]]);
  else section('Compte rendu', [['Objet de l’appel et suite convenue', payload.notes]]);
}

function renderReceipt(result, payload) {
  const item = result.demande || {};
  receiptArea.replaceChildren();
  if (formationFirst) renderCallOverview(document.getElementById('savedOverview'), payload, item);
  const training = (item.type || payload.type) === 'formation';
  doneSummary.textContent = training ? (formations.find(course => course.code === payload.formation)?.label || 'Demande de formation') : 'Demande transmise à la file de rappel du CRM.';
  if (training && item.callback_requested) {
    receiptRow('Demande de rappel', 'Ajoutée aux demandes à traiter', 'sent');
  }
  if (!training || item.callback_requested) {
    if (item.callback_notice) receiptRow('À dire à l’appelant', item.callback_notice);
    receiptRow('À rappeler par', item.callback_recipient || payload.callback_recipient || 'Équipe');
    const due = receiptDeadline(item.callback_due_at);
    receiptRow('Échéance du rappel', due || 'Sans échéance convenue');
    if (!formationFirst) receiptRow('Objet', payload.notes);
  }
  const booked = item.rdv_status === 'scheduled' || /réservé via Calendly/i.test(item.rdv || payload.rdv || '');
  if (formationFirst || training || booked) {
    const time = [item.rdv_date, item.rdv_time].filter(Boolean).join(' à ');
    receiptRow('Rendez-vous', booked ? (time || 'Réservation confirmée par Calendly') : (payload.rdv === 'Non abordé' ? 'Non abordé' : 'Aucun rendez-vous réservé'), booked ? 'sent' : '');
  }
  if (formationFirst && training && !item.callback_requested) receiptRow('Rappel', 'Aucun rappel demandé');
  if (training && item.devis === 'OUI') receiptRow('Devis', item.quote_created ? 'Devis créé' : 'Demandé · à vérifier', item.quote_created ? 'sent' : 'failed');
  if (item.financement_a_confirmer?.length) receiptRow('À confirmer avec le conseiller', item.financement_a_confirmer.join(', '));
  if (!training) return;
  if (item.linked === false) receiptRow('Rapprochement CRM', 'Identité à vérifier par l’équipe', 'failed');
  for (const [channel, label] of [['email', 'E-mail'], ['sms', 'SMS']]) {
    const state = result.messages?.[channel];
    const sent = ['sent', 'already_sent'].includes(state);
    const failed = ['failed', 'recipient_missing', 'template_missing'].includes(state);
    const recipient = payload[channel === 'sms' ? 'telephone' : 'email'] || '';
    const sentLabel = state === 'already_sent' ? 'Déjà envoyé · ' : 'Envoyé · ';
    const row = receiptRow(label, sent ? sentLabel + recipient : failed ? 'Échec de l’envoi' : (state === 'sending' ? 'Envoi à vérifier' : 'Envoi non effectué'), sent ? 'sent' : 'failed');
    if (failed && item.id) addRetryForm(row, channel, label, item.id, recipient, payload);
  }
}

function addRetryForm(row, channel, label, id, recipient, payload) {
  const form = document.createElement('form');
  form.className = 'retry-form';
  const address = document.createElement('input');
  address.type = channel === 'sms' ? 'tel' : 'email';
  address.required = true;
  address.value = recipient;
  address.setAttribute('aria-label', channel === 'sms' ? 'Numéro de téléphone à utiliser' : 'Adresse e-mail à utiliser');
  const button = document.createElement('button');
  button.type = 'submit';
  button.className = 'btn secondary';
  button.textContent = channel === 'sms' ? 'Renvoyer le SMS' : 'Renvoyer l’e-mail';
  const feedback = document.createElement('small');
  feedback.setAttribute('role', 'status');
  form.append(address, button, feedback);
  row.append(form);
  form.onsubmit = async event => {
    event.preventDefault();
    if (button.disabled || !form.reportValidity()) return;
    button.disabled = address.disabled = true;
    feedback.textContent = 'Envoi en cours…';
    try {
      const result = await postDeskData('/api/secretariat/demandes/' + encodeURIComponent(id) + '/renvoyer/' + channel,
        {call_key: deskCallKey, recipient: address.value.trim()});
      payload[channel === 'sms' ? 'telephone' : 'email'] = address.value.trim();
      if (formationFirst) renderCallOverview(document.getElementById('savedOverview'), payload, result.demande);
      if (result.messages?.[channel] === 'sent') {
        row.dataset.status = 'sent';
        row.querySelector('span').textContent = 'Envoyé · ' + address.value.trim();
        form.remove();
      } else feedback.textContent = label + ' toujours en échec. Vérifiez les coordonnées ou le service d’envoi.';
    } catch (exception) {
      feedback.textContent = exception.message;
    } finally { button.disabled = address.disabled = false; }
  };
}
