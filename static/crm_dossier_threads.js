/* Internal exchanges between the sender and recipient of a prospect question. */
const dossierFeed = (() => {
  let activeView = null;
  let requestNumber = 0;
  let mutationNumber = 0;

  let counts = window.CRM_CONFIG.dossier_counts || {};

  function contactCount(id) {
    return Number(counts[id]) || 0;
  }

  function setBadge(next) {
    if (next.by_contact) {
      counts = next.by_contact;
      const tabBadge = document.getElementById('dossierTabCount');
      if (tabBadge) tabBadge.textContent = contactCount(tabBadge.dataset.contact);
    }
    const badge = document.getElementById('dossierCount');
    if (!badge) return;
    badge.textContent = String(next.pending);
    badge.hidden = !next.pending;
    badge.parentElement.setAttribute('aria-label', next.pending
      ? `Fil dossiers, ${next.pending} message${next.pending > 1 ? 's' : ''} non lu${next.pending > 1 ? 's' : ''}`
      : 'Fil dossiers');
  }

  function composer(contactName) {
    const options = C.team.filter(person => person.email !== C.user_email)
      .map(person => `<option value="${esc(person.email)}">${esc(person.name)}</option>`).join('');
    return `<button class="btn blue dossier-message-toggle" type="button" aria-haspopup="dialog" aria-controls="dossierComposer">Message</button>
    <dialog class="dossier-dialog" id="dossierComposer" aria-labelledby="dossierComposerTitle" aria-describedby="dossierComposerContact">
      <form class="dossier-compose">
        <div class="dossier-compose-head">
          <span class="dossier-compose-icon">${crmIcon('message')}</span>
          <div><h2 id="dossierComposerTitle">Écrire à un collègue</h2>
            <p id="dossierComposerContact">${esc(contactName ? 'Dossier de ' + contactName : 'Fiche prospect')}</p></div>
          <button type="button" class="dossier-compose-close" aria-label="Fermer">×</button>
        </div>
        <div class="dossier-compose-fields">
          <label for="dossierRecipient">Destinataire</label>
          <select id="dossierRecipient" name="recipient" required autofocus>
            <option value="">Choisir un destinataire</option>${options}</select>
          <label for="dossierMessage">Question ou commentaire</label>
          <textarea id="dossierMessage" name="text" rows="4" maxlength="4000" required></textarea>
          <p class="dossier-compose-error" role="alert"></p>
        </div>
        <div class="dossier-compose-foot"><button class="btn blue" type="submit">Envoyer</button></div>
      </form>
    </dialog>`;
  }

  function threadContent(row, onContact) {
    const title = onContact ? '' : `<a class="dossier-contact" href="${esc(contactSheetUrl(row.contact_id, 'contacts'))}">${esc(row.contact_name)}</a>`;
    const status = row.unread ? `<span class="dossier-status pending">${row.unread === 1 ? '1 message non lu' : row.unread + ' messages non lus'}</span>` : '';
    const messages = row.messages.map((msg, index) => {
      const own = msg.author_email === C.user_email;
      const fromAuthor = msg.author_email === row.author_email;
      const sender = fromAuthor ? row.author_name : row.recipient_name;
      const recipient = fromAuthor ? row.recipient_name : row.author_name;
      const receipt = msg.seen ? `<span class="dossier-receipt">Vu par ${esc(recipient)}</span>` : '';
      const like = own
        ? (msg.liked ? `<span class="dossier-receipt">♥ ${esc(recipient)} aime ce message</span>` : '')
        : `<button type="button" class="dossier-like" data-like="${esc(msg.id)}" aria-pressed="${msg.liked}"><span aria-hidden="true">${msg.liked ? '♥' : '♡'}</span> J’aime</button>`;
      return `<div class="${index ? 'dossier-answer' : 'dossier-original'}">
        <div class="dossier-byline"><strong>${esc(sender)}</strong>${index ? '' : ' à ' + esc(recipient)} · <time>${esc(fmt(msg.date))}</time></div>
        <p>${esc(msg.text)}</p><div class="dossier-feedback">${like}${receipt}</div></div>`;
    }).join('');
    const seen = row.unread ? `<button type="button" class="btn dossier-seen" data-seen="${row.messages.length}">Marquer comme vu</button>` : '';
    return `<div class="dossier-heading">${title}${status}</div>${messages}${seen}`;
  }

  function threadCard(row) {
    const card = document.createElement('article');
    card.className = 'card dossier-thread';
    card.dataset.id = row.id;
    card.dataset.contact = row.contact_id;
    card.innerHTML = `<div class="dossier-content"></div>
      <details class="dossier-respond"><summary class="btn">Répondre</summary>
      <form data-reply-to="${esc(row.id)}" data-contact="${esc(row.contact_id)}">
        <label>Votre réponse<textarea name="text" rows="2" maxlength="4000" required></textarea></label>
        <button class="btn blue" type="submit">Envoyer la réponse</button>
      </form></details>`;
    return card;
  }

  async function applyAction(event, view) {
    const button = event.target.closest('button[data-seen], button[data-like]');
    if (!button || button.disabled) return;
    const card = button.closest('.dossier-thread');
    const seen = button.hasAttribute('data-seen');
    const payload = seen ? {through: Number(button.dataset.seen)}
      : {message_id: button.dataset.like, liked: button.getAttribute('aria-pressed') !== 'true'};
    const url = `/api/crm/contacts/${encodeURIComponent(card.dataset.contact)}/fil-dossiers/${encodeURIComponent(card.dataset.id)}/${seen ? 'vu' : 'jaime'}`;
    button.disabled = true;
    try {
      const next = await api(url, {method: 'POST', body: JSON.stringify(payload)});
      ++mutationNumber;
      setBadge(next);
      if (view === activeView && view.root.isConnected) await refresh(view);
    } catch (error) {
      toast(error.message, true);
    } finally {
      button.disabled = false;
    }
  }

  const filters = {
    unread: {label: 'Non lus', empty: 'Aucun échange non lu.'},
    seen: {label: 'Vus', empty: 'Aucun échange vu pour le moment.'},
    all: {label: 'Tous', empty: 'Aucun échange pour le moment.'},
  };

  function threadFilter(row) {
    if (row.unread) return 'unread';
    // A sent-only thread enters Vus once the colleague acknowledges the latest message.
    const received = row.messages.some(message => message.author_email !== C.user_email);
    return received || row.messages[row.messages.length - 1].seen ? 'seen' : 'sent';
  }

  function applyFilter(view) {
    const totals = {unread: 0, seen: 0, all: view.list.childElementCount};
    for (const card of view.list.children) {
      const bucket = card.dataset.filter;
      if (bucket in totals) totals[bucket]++;
      card.hidden = view.filter !== 'all' && view.filter !== bucket;
    }
    for (const button of view.filters.querySelectorAll('button')) {
      const key = button.dataset.filter;
      button.setAttribute('aria-pressed', String(key === view.filter));
      if (view.revision) button.querySelector('span').textContent = totals[key];
    }
    view.empty.textContent = view.revision && !totals[view.filter] ? filters[view.filter].empty : '';
  }

  async function refresh(view) {
    const current = ++requestNumber;
    try {
      const suffix = view.contactId ? `?contact_id=${encodeURIComponent(view.contactId)}` : '';
      const result = await api('/api/crm/fil-dossiers' + suffix);
      if (current !== requestNumber || !view.root.isConnected) return;
      setBadge(result.state);
      view.revision = result.state.revision;
      const list = view.list;
      const remaining = new Map(Array.from(list.children, card => [card.dataset.id, card]));
      result.threads.forEach((row, index) => {
        let card = remaining.get(row.id);
        remaining.delete(row.id);
        const signature = JSON.stringify(row);
        if (!card) card = threadCard(row);
        if (card.dataset.signature !== signature) {
          card.dataset.filter = threadFilter(row);
          card.querySelector('.dossier-content').innerHTML = threadContent(row, !!view.contactId);
          const form = card.querySelector('[data-reply-to]');
          if (!form.elements.text.value.trim()) form.dataset.through = row.messages.length;
          card.dataset.signature = signature;
        }
        if (list.children[index] !== card) list.insertBefore(card, list.children[index] || null);
      });
      remaining.forEach(card => card.remove());
      view.notice.textContent = '';
      applyFilter(view);
    } catch (error) {
      if (current !== requestNumber || !view.root.isConnected) return;
      view.notice.textContent = error.message + ' ';
      const retry = document.createElement('button');
      retry.type = 'button';
      retry.className = 'btn';
      retry.textContent = 'Réessayer';
      retry.onclick = () => refresh(view);
      view.notice.append(retry);
    }
  }

  async function submit(event, view) {
    event.preventDefault();
    const form = event.target;
    const button = form.querySelector('button[type="submit"]');
    if (button.disabled) return;
    const dialog = form.closest('dialog');
    const errorBox = dialog?.querySelector('[role="alert"]');
    if (errorBox) errorBox.textContent = '';
    const text = form.elements.text.value.trim();
    if (!text) {
      form.elements.text.focus();
      if (errorBox) errorBox.textContent = 'Rédigez votre message avant de l’envoyer.';
      else toast('Rédigez votre message avant de l’envoyer.', true);
      return;
    }
    const replying = !!form.dataset.replyTo;
    const contactId = replying ? form.dataset.contact : view.contactId;
    let url = `/api/crm/contacts/${encodeURIComponent(contactId)}/fil-dossiers`;
    form.dataset.messageId ||= crypto.randomUUID();
    const payload = {text, id: form.dataset.messageId};
    if (replying) {
      url += `/${encodeURIComponent(form.dataset.replyTo)}/reponse`;
      payload.through = Number(form.dataset.through);
    } else {
      payload.recipient_email = form.elements.recipient.value;
    }
    button.disabled = true;
    form.elements.text.readOnly = true;
    if (dialog) {
      form.elements.recipient.disabled = true;
      button.textContent = 'Envoi…';
    }
    try {
      const next = await api(url, {method: 'POST', body: JSON.stringify(payload)});
      ++mutationNumber;
      setBadge(next);
      form.reset();
      delete form.dataset.messageId;
      if (dialog?.open) dialog.close();
      if (replying) form.closest('details').open = false;
      if (view === activeView && view.root.isConnected) await refresh(view);
      toast(replying ? 'Réponse envoyée.' : 'Message envoyé.');
    } catch (error) {
      if (dialog?.open) errorBox.textContent = error.message;
      else toast(error.message, true);
      if (error.status === 409 && replying) await refresh(view);
    } finally {
      button.disabled = false;
      form.elements.text.readOnly = false;
      if (dialog) {
        form.elements.recipient.disabled = false;
        button.textContent = 'Envoyer';
      }
    }
  }

  function open(root, contactId = '', contactName = '') {
    if (activeView?.root === root && activeView.contactId === contactId) {
      refresh(activeView);
      return;
    }
    const filter = contactId ? 'all' : 'unread';
    const buttons = Object.entries(filters).map(([key, {label}]) =>
      `<button type="button" data-filter="${key}" aria-pressed="${key === filter}">${label}<span aria-hidden="true"></span></button>`
    ).join('');
    root.innerHTML = `${contactId ? composer(contactName) : ''}
      <div class="dossier-filters" role="group" aria-label="Filtrer les échanges">${buttons}</div>
      <div class="dossier-list"></div><p class="dossier-notice dossier-empty" role="status"></p>
      <p class="dossier-notice dossier-load" role="status">Chargement des échanges…</p>`;
    const view = {root, contactId, filter, filters: root.querySelector('.dossier-filters'),
      list: root.querySelector('.dossier-list'), empty: root.querySelector('.dossier-empty'),
      notice: root.querySelector('.dossier-load')};
    view.filters.onclick = event => {
      const button = event.target.closest('button[data-filter]');
      if (!button) return;
      view.filter = button.dataset.filter;
      applyFilter(view);
    };
    if (contactId) {
      const dialog = root.querySelector('dialog');
      const toggle = root.querySelector('.dossier-message-toggle');
      toggle.onclick = () => dialog.showModal();
      dialog.querySelector('.dossier-compose-close').onclick = () => dialog.close();
      dialog.onclick = event => { if (event.target === dialog) dialog.close(); };
      dialog.onclose = () => { if (toggle.isConnected && !dialog.open) toggle.focus({preventScroll: true}); };
    }
    activeView = view;
    view.list.onclick = event => applyAction(event, view);
    root.onsubmit = event => submit(event, view);
    refresh(view);
  }

  function poll(next, startedAt) {
    if (!next || startedAt !== mutationNumber) return;
    setBadge(next);
    if (activeView?.root.isConnected && !activeView.root.closest('[hidden]') && activeView.revision !== next.revision)
      refresh(activeView);
  }

  return {open, poll, contactCount, mutationNumber: () => mutationNumber};
})();
