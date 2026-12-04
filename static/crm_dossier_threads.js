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
      ? `Fil dossiers, ${next.pending} demande${next.pending > 1 ? 's' : ''} en attente de votre réponse`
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

  function threadCard(row, onContact) {
    const isRecipient = row.recipient_email === C.user_email;
    const status = row.reply ? 'Répondu' : isRecipient ? 'À vous de répondre' : 'En attente de réponse';
    const title = onContact ? '' : `<a class="dossier-contact" href="${esc(contactSheetUrl(row.contact_id, 'contacts'))}">${esc(row.contact_name)}</a>`;
    const reply = row.reply ? `<div class="dossier-answer"><strong>${esc(row.recipient_name)}</strong>
      <time>${esc(fmt(row.reply.date))}</time><p>${esc(row.reply.text)}</p></div>` : '';
    const replyForm = !row.reply && isRecipient ? `<form data-reply-to="${esc(row.id)}" data-contact="${esc(row.contact_id)}">
      <label>Votre réponse<textarea name="text" rows="2" maxlength="4000" required></textarea></label>
      <button class="btn blue" type="submit">Répondre</button></form>` : '';
    const card = document.createElement('article');
    card.className = 'card dossier-thread';
    card.dataset.id = row.id;
    card.innerHTML = `<div class="dossier-heading">${title}<span class="dossier-status ${!row.reply && isRecipient ? 'pending' : ''}">${status}</span></div>
      <div class="dossier-byline"><strong>${esc(row.author_name)}</strong> à ${esc(row.recipient_name)} · <time>${esc(fmt(row.date))}</time></div>
      <p>${esc(row.text)}</p>${reply}${replyForm}`;
    return card;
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
        if (!card || card.dataset.signature !== signature) {
          const updated = threadCard(row, !!view.contactId);
          updated.dataset.signature = signature;
          if (card) card.replaceWith(updated);
          card = updated;
        }
        if (list.children[index] !== card) list.insertBefore(card, list.children[index] || null);
      });
      remaining.forEach(card => card.remove());
      view.notice.textContent = result.threads.length ? '' : 'Aucun échange pour le moment.';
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
    const payload = {text};
    if (replying) {
      url += `/${encodeURIComponent(form.dataset.replyTo)}/reponse`;
    } else {
      form.dataset.messageId ||= crypto.randomUUID();
      payload.id = form.dataset.messageId;
      payload.recipient_email = form.elements.recipient.value;
    }
    button.disabled = true;
    if (dialog) {
      form.elements.recipient.disabled = true;
      form.elements.text.readOnly = true;
      button.textContent = 'Envoi…';
    }
    try {
      const next = await api(url, {method: 'POST', body: JSON.stringify(payload)});
      ++mutationNumber;
      setBadge(next);
      form.reset();
      delete form.dataset.messageId;
      if (dialog?.open) dialog.close();
      if (view === activeView && view.root.isConnected) await refresh(view);
      toast(replying ? 'Réponse envoyée.' : 'Message envoyé.');
    } catch (error) {
      if (dialog?.open) errorBox.textContent = error.message;
      else toast(error.message, true);
      if (error.status === 409 && replying) await refresh(view);
    } finally {
      button.disabled = false;
      if (dialog) {
        form.elements.recipient.disabled = false;
        form.elements.text.readOnly = false;
        button.textContent = 'Envoyer';
      }
    }
  }

  function open(root, contactId = '', contactName = '') {
    if (activeView?.root === root && activeView.contactId === contactId) {
      refresh(activeView);
      return;
    }
    root.innerHTML = `${contactId ? composer(contactName) : ''}<div class="dossier-list"></div>
      <p class="dossier-notice" role="status">Chargement des échanges…</p>`;
    const view = {root, contactId, list: root.querySelector('.dossier-list'), notice: root.querySelector('.dossier-notice')};
    if (contactId) {
      const dialog = root.querySelector('dialog');
      const toggle = root.querySelector('.dossier-message-toggle');
      toggle.onclick = () => dialog.showModal();
      dialog.querySelector('.dossier-compose-close').onclick = () => dialog.close();
      dialog.onclick = event => { if (event.target === dialog) dialog.close(); };
      dialog.onclose = () => { if (toggle.isConnected && !dialog.open) toggle.focus({preventScroll: true}); };
    }
    activeView = view;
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
