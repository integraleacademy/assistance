const directBooking = document.getElementById('directBooking');
const hostedBooking = document.getElementById('hostedBooking');
const reminderChoice = document.getElementById('deskReminderChoice');
const smsNumber = document.getElementById('deskSmsNumber');
const chooseSmsBooking = document.getElementById('chooseSmsBooking');
let bookingMode = 'hosted';
let deskBookingWeek = 0, deskBookingCourse = '', deskBookingEvent = '';
let bookingSlotsVersion = 0, bookingPending = false, bookingUncertain = false, nativeReceipt = null;
function deskBookingConfirmed() { return Boolean(requestType === 'formation' && calendlyEvent); }
const bookingAnswersStatus = document.getElementById('bookingAnswersStatus');
const bookingRecovery = document.getElementById('bookingRecovery');
document.getElementById('retryBooking').onclick = () => renderCalendlyWidget();
const bookingAnswersPath = '/api/secretariat/calendly/reponses';
function bookingAnswersPayload(phase) {
  return {...callData(false), notes: precision.value.trim(), phase};
}
function bookingAnswerNotice(text, tone = '') {
  bookingAnswersStatus.className = ('calendly-status ' + tone).trim();
  bookingAnswersStatus.textContent = text;
  bookingAnswersStatus.hidden = false;
}
async function prepareBookingAnswers() {
  if (requestType !== 'formation') return '';
  // A signed-in desk is required to persist the answers before the iframe opens.
  // Retrying after login must keep this tab's form and its original call key.
  try {
    if (!document.body.dataset.deskCsrf && !await refreshFeedbackSession()) {
      throw Object.assign(new Error(), {status: 401});
    }
    const data = await postDeskData(bookingAnswersPath, bookingAnswersPayload('prepare'));
    if (!/^desk-[a-f0-9]{32}$/.test(data.reference || '')) throw new Error();
    return data.reference;
  } catch (error) {
    if ([401, 403].includes(error.status)) {
      delete document.body.dataset.deskCsrf;
      error.message = 'Connectez-vous au secrétariat, puis réessayez ici. Vos réponses restent dans cet onglet.';
    } else if (error.status !== 400) {
      error.message = 'Impossible de sauvegarder les réponses avant la réservation. Gardez cet onglet ouvert et réessayez.';
    }
    throw error;
  }
}
async function confirmBookingAnswers(alreadyLinked = false, inviteeUri = '') {
  bookingAnswerNotice('Sauvegarde des réponses dans le CRM…');
  try {
    if (!alreadyLinked) {
      const response = await fetch(bookingAnswersPath, {method: 'POST', headers: deskJsonHeaders(),
        keepalive: true, body: JSON.stringify({...bookingAnswersPayload('confirmed'), invitee_uri: inviteeUri})});
      if (!response.ok || !(await response.json()).linked) throw new Error();
    }
    const next = formationFirst ? 'Voir le récapitulatif' : 'Continuer vers les précisions';
    bookingAnswerNotice('Réponses sauvegardées dans le CRM. Cliquez sur « ' + next + ' », puis sur « Finaliser l’appel ».', 'is-success');
  } catch {
    bookingAnswerNotice('Rendez-vous réservé. Sauvegarde CRM à vérifier. Finalisez l’appel sans reprendre de rendez-vous.', 'is-error');
  }
}
function lockBookingChoice() {
  document.querySelectorAll('[name=wants_rdv]').forEach(input => { input.disabled = true; });
  // A confirmed Calendly booking belongs to this caller and course. Its session
  // preference and qualification answers can still be corrected before saving.
  formationChoices.forEach(button => { button.disabled = button.dataset.formationCode !== formation.value; });
  clearTimeout(callerLookupTimer);
  callerLookupVersion++;
  callerCandidates.hidden = callerMatch.hidden = callerLookupStatus.hidden = true;
  setCallerCompact(true);
  document.getElementById('editCaller').hidden = true;
  callerForm.querySelectorAll('input').forEach(input => { input.readOnly = true; });
  document.querySelectorAll('.booking-lock-note').forEach(note => { note.hidden = false; });
  calendlyInline.hidden = true;
  if (directBooking) directBooking.hidden = hostedBooking.hidden = reminderChoice.hidden = chooseSmsBooking.hidden = true;
  document.getElementById('hostedBookingIntro').hidden = true;
  updateProgress();
}
const parisTime = new Intl.DateTimeFormat('fr-FR', {timeZone: 'Europe/Paris', hour: '2-digit', minute: '2-digit'});
const parisDay = new Intl.DateTimeFormat('fr-FR', {timeZone: 'Europe/Paris', weekday: 'long', day: 'numeric', month: 'long'});

function bookingNotice(text, tone = '') {
  calendlyStatus.className = ('calendly-status ' + tone).trim();
  calendlyStatus.textContent = text;
}
function showProviderFallback(message) {
  directBooking.hidden = true;
  hostedBooking.hidden = false;
  bookingNotice(message, 'is-error');
}
function deskQuestionInputs(questions) {
  const container = document.getElementById('deskEventQuestions');
  const previous = Object.fromEntries([...container.querySelectorAll('[data-answer]')].map(input => [input.dataset.answer, input.value]));
  container.replaceChildren();
  for (const question of questions) {
    const field = document.createElement('div'), label = document.createElement('label');
    field.className = 'field';
    const input = document.createElement(question.type === 'text' ? 'textarea' : 'input');
    input.id = 'desk-booking-q' + question.position;
    label.htmlFor = input.id;
    label.textContent = question.name + (question.required ? '' : ' (facultatif)');
    input.required = question.required;
    if (question.type === 'phone_number') {
      input.type = 'tel';
      input.readOnly = true;
      input.value = normalizedPhone(callerForm.elements.telephone.value) || callerForm.elements.telephone.value;
    } else {
      input.dataset.answer = question.position;
      input.value = previous[question.position] || '';
      input.maxLength = 1500;
    }
    field.append(label, input);
    container.append(field);
  }
}
async function listDeskSlots() {
  const version = ++bookingSlotsVersion;
  const query = new URLSearchParams({formation: formation.value, week: deskBookingWeek, event_type: deskBookingEvent});
  const slot = document.getElementById('deskSlot'), confirm = document.getElementById('bookDeskSlot');
  confirm.disabled = slot.disabled = true;
  slot.replaceChildren(new Option('Choisir un horaire', ''));
  document.getElementById('previousBookingWeek').disabled = deskBookingWeek === 0;
  bookingNotice('Recherche des disponibilités Calendly…');
  try {
    const response = await fetch('/api/secretariat/calendly/creneaux?' + query, {credentials: 'same-origin'});
    const data = await response.json();
    if (version !== bookingSlotsVersion || currentStep !== 6 || directBooking.hidden) return;
    if (!response.ok || data.hosted_only) {
      showProviderFallback(data.error || 'Cet agenda utilise le formulaire Calendly. Pour conserver le rappel demandé, copiez le numéro ci-dessus dans « Envoyer un SMS à » avant de confirmer.');
      return;
    }
    const select = document.getElementById('deskBookingAgenda');
    document.getElementById('deskAgendaChoice').hidden = data.agendas.length < 2;
    select.replaceChildren(new Option('Choisir un agenda', ''), ...data.agendas.map(item => new Option(item.name, item.uri)));
    deskBookingEvent = data.event_type || '';
    select.value = deskBookingEvent;
    const dayLabel = iso => new Intl.DateTimeFormat('fr-FR', {timeZone: 'UTC', day: 'numeric', month: 'short'}).format(new Date(iso + 'T12:00:00Z'));
    document.getElementById('bookingWeekLabel').textContent = dayLabel(data.day) + ' au ' + dayLabel(data.end_day);
    deskQuestionInputs(data.questions || []);
    let previousDay = '', group;
    for (const value of data.slots || []) {
      const instant = new Date(value), day = parisDay.format(instant);
      if (day !== previousDay) {
        group = document.createElement('optgroup'); group.label = day; slot.append(group); previousDay = day;
      }
      group.append(new Option(day + ' · ' + parisTime.format(instant), value));
    }
    slot.disabled = !data.slots?.length;
    bookingNotice(!deskBookingEvent ? 'Choisissez l’agenda correspondant à l’appel.' :
      slot.disabled ? 'Aucun créneau cette semaine. Consultez la semaine suivante.' : 'Choisissez un créneau avec l’appelant.');
  } catch {
    if (version === bookingSlotsVersion && !directBooking.hidden) showProviderFallback('Les créneaux sont momentanément indisponibles.');
  }
}
function openDeskBooking() {
  if (deskBookingConfirmed() || bookingUncertain) {
    directBooking.hidden = hostedBooking.hidden = true;
    if (bookingUncertain) bookingNotice('Vérifiez dans l’agenda si le rendez-vous a été réservé.', 'is-error');
    else bookingNotice(nativeReceipt ? 'Rendez-vous réservé le ' + nativeReceipt.date + ' à ' + nativeReceipt.time + '.' : 'Rendez-vous réservé via Calendly.', 'is-success');
    return;
  }
  directBooking.hidden = false;
  hostedBooking.hidden = false;
  document.getElementById('hostedBookingIntro').hidden = true;
  calendlyInline.hidden = true;
  return listDeskSlots();
}
function prepareDeskReminder() {
  const number = callerForm.elements.telephone.value.trim();
  const signature = [formation.value, number, callerForm.elements.email.value].join('|');
  if (deskBookingCourse !== signature) {
    deskBookingCourse = signature;
    deskBookingWeek = 0;
    deskBookingEvent = '';
    directBooking.reset();
    document.getElementById('deskEventQuestions').replaceChildren();
    smsNumber.value = normalizedPhone(number) || number;
  }
  reminderChoice.hidden = bookingMode === 'hosted' || bookingUncertain;
  document.getElementById('hostedSmsHint').hidden = bookingMode !== 'hostedSms';
  smsNumber.required = bookingMode === 'sms';
}
if (directBooking) {
  chooseSmsBooking.onclick = () => {
    if (bookingPending || bookingUncertain || deskBookingConfirmed() || calendlyInline.querySelector('iframe')) return;
    const yes = document.querySelector('[name=wants_rdv][value=oui]');
    yes.checked = true;
    selectAppointmentChoice(yes, 'sms');
  };
  document.getElementById('deskSlot').onchange = event => { document.getElementById('bookDeskSlot').disabled = !event.target.value; };
  document.getElementById('deskBookingAgenda').onchange = event => {
    deskBookingEvent = event.target.value; deskBookingWeek = 0;
    document.getElementById('deskEventQuestions').replaceChildren(); listDeskSlots();
  };
  document.getElementById('previousBookingWeek').onclick = () => { if (deskBookingWeek > 0) deskBookingWeek--; listDeskSlots(); };
  document.getElementById('nextBookingWeek').onclick = () => { deskBookingWeek++; listDeskSlots(); };
  hostedBooking.onclick = () => {
    if (bookingPending || deskBookingConfirmed() || bookingUncertain) return;
    bookingMode = 'hostedSms';
    renderCalendlyWidget();
  };
  directBooking.onsubmit = async event => {
    event.preventDefault();
    if (bookingMode !== 'sms' || bookingPending || deskBookingConfirmed() || bookingUncertain || !directBooking.reportValidity()) return;
    const sms = normalizedPhone(smsNumber.value);
    if (!sms) { bookingNotice('Vérifiez le numéro du rappel SMS.', 'is-error'); return; }
    const payload = {...Object.fromEntries(new FormData(callerForm)), call_key: deskCallKey, formation: formation.value,
      desk_answers: bookingAnswersPayload('prepare'),
      event_type: deskBookingEvent, start_time: document.getElementById('deskSlot').value, sms,
      answers: Object.fromEntries([...directBooking.querySelectorAll('[data-answer]')].map(input => [input.dataset.answer, input.value]))};
    bookingPending = true;
    hostedBooking.hidden = true;
    openCallNotes.disabled = true;
    directBooking.inert = reminderChoice.inert = true;
    document.querySelectorAll('[name=wants_rdv]').forEach(input => { input.disabled = true; });
    bookingNotice('Réservation du créneau…');
    try {
      const response = await fetch('/api/secretariat/calendly/reserver', {method: 'POST', headers: deskJsonHeaders(), body: JSON.stringify(payload)});
      const data = await response.json();
      if (!response.ok || !data.appointment) {
        bookingNotice(data.error || 'La réservation n’a pas été confirmée.', 'is-error');
        if (data.reason === 'booking_unconfirmed') {
          bookingUncertain = true;
          directBooking.hidden = true;
        } else if (data.reason === 'calendly_rejected') {
          hostedBooking.hidden = false;
        }
        return;
      }
      nativeReceipt = calendlyAppointment = data.appointment;
      calendlyEvent = 'Rendez-vous réservé via Calendly';
      reviewRequest.disabled = false;
      openDeskBooking();
      lockBookingChoice();
      void confirmBookingAnswers(data.answers_linked);
    } catch {
      bookingUncertain = true;
      directBooking.hidden = true;
      bookingNotice('La réponse n’a pas été reçue. Vérifiez l’agenda avant de réserver à nouveau.', 'is-error');
    } finally {
      bookingPending = false;
      openCallNotes.disabled = false;
      directBooking.inert = reminderChoice.inert = false;
      hostedBooking.hidden = Boolean(nativeReceipt || bookingUncertain);
      document.querySelectorAll('[name=wants_rdv]').forEach(input => { input.disabled = Boolean(nativeReceipt); });
      updateProgress();
    }
  };
}
