/* Internal exchanges between the sender and recipient of a prospect question. */
const dossierFeed = (() => {
  let activeView = null;
  let requestNumber = 0;
  let mutationNumber = 0;

  function setBadge(next) {
    const badge = document.getElementById('dossierCount');
    if (!badge) return;
    badge.textContent = String(next.pending);
    badge.hidden = !next.pending;
    badge.parentElement.setAttribute('aria-label', next.pending
      ? `Fil dossiers, ${next.pending} demande${next.pending > 1 ? 's' : ''} en attente de votre réponse`
      : 'Fil dossiers');
  }

  function composer() {
    const options = C.team.filter(person => person.email !== C.user_email)
      .map(person => `<option value="${esc(person.email)}">${esc(person.name)}</option>`).join('');
    return `<button class="btn blue dossier-message-toggle" type="button" aria-controls="dossierComposer" aria-expanded="false">Message</button>
    <form class="card dossier-compose" id="dossierComposer" data-compose hidden>
      <h2>Écrire à un collègue</h2>
      <label>Destinataire<select name="recipient" required>
        <option value="">Choisir un destinataire</option>${options}</select></label>
      <label>Question ou commentaire<textarea name="text" rows="3" maxlength="4000" required></textarea></label>
      <button class="btn blue" type="submit">Envoyer</button>
    </form>`;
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
    const text = form.elements.text.value.trim();
    if (!text) {
      form.elements.text.focus();
      toast('Rédigez votre message avant de l’envoyer.', true);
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
    try {
      const next = await api(url, {method: 'POST', body: JSON.stringify(payload)});
      ++mutationNumber;
      setBadge(next);
      form.reset();
      delete form.dataset.messageId;
      if (!replying && !form.hidden) view.setComposerOpen(false);
      if (view === activeView && view.root.isConnected) await refresh(view);
      toast(replying ? 'Réponse envoyée.' : 'Message envoyé.');
    } catch (error) {
      toast(error.message, true);
      if (error.status === 409 && replying) await refresh(view);
    } finally {
      button.disabled = false;
    }
  }

  function open(root, contactId = '') {
    if (activeView?.root === root && activeView.contactId === contactId) {
      refresh(activeView);
      return;
    }
    root.innerHTML = `${contactId ? composer() : ''}<div class="dossier-list"></div>
      <p class="dossier-notice" role="status">Chargement des échanges…</p>`;
    const view = {root, contactId, list: root.querySelector('.dossier-list'), notice: root.querySelector('.dossier-notice')};
    if (contactId) {
      const form = root.querySelector('[data-compose]');
      const toggle = root.querySelector('.dossier-message-toggle');
      view.setComposerOpen = expanded => {
        form.hidden = !expanded;
        toggle.setAttribute('aria-expanded', String(expanded));
        (expanded ? form.elements.recipient : toggle).focus();
      };
      toggle.onclick = () => view.setComposerOpen(form.hidden);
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

  return {open, poll, mutationNumber: () => mutationNumber};
})();
