(function () {
  'use strict';
  const root = document.querySelector('#accounts');
  const notice = document.querySelector('#notice');
  const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  function notify(message, error = false) { notice.textContent = message; notice.classList.toggle('error', error); notice.hidden = false; }
  async function api(method = 'GET', body) {
    const response = await fetch('/api/crm/external-accounts', {method, credentials:'same-origin', cache:'no-store', headers:{'Content-Type':'application/json','X-CSRF-Token':window.EXTERNAL_META_CONFIG.csrf}, ...(body ? {body:JSON.stringify(body)} : {})});
    if (response.status === 401 || response.redirected) { location.assign('/login'); throw new Error('Veuillez vous reconnecter.'); }
    const result = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(result.error || (response.status === 409 ? 'Un compte existe déjà pour cette adresse.' : 'L’opération a échoué. Vérifiez les informations et réessayez.'));
    return result;
  }
  async function load() {
    const accounts = await api();
    root.innerHTML = accounts.map((account, index) => {
      const profile = account.desk_only ? 'Secrétariat uniquement'
        : (account.desk_access ? 'Secrétariat et nouvelles pistes Meta' : 'Nouvelles pistes Meta uniquement');
      const deskButton = account.desk_only ? '' : `<button type="button" data-desk-access="${!account.desk_access}">${account.desk_access ? 'Retirer la prise d’appel' : 'Autoriser la prise d’appel'}</button>`;
      return `<article class="account" data-email="${esc(account.email)}">
        <div class="account-title"><div><b>${esc(account.name)}</b><small>${esc(account.email)}</small><small>${profile}</small></div>
          <span class="state ${account.enabled ? '' : 'disabled'}">${account.enabled ? 'Actif' : 'Désactivé'}</span></div>
        <div class="account-actions">${deskButton}
          <button type="button" data-enable="${!account.enabled}" class="${account.enabled ? 'danger' : ''}">${account.enabled ? 'Désactiver' : 'Réactiver'}</button>
          <form class="reset-form"><label for="reset-${index}">Nouveau mot de passe pour ${esc(account.name)}</label>
            <input id="reset-${index}" name="password" type="password" minlength="12" maxlength="256" required autocomplete="new-password" placeholder="Nouveau mot de passe">
            <button type="submit">Réinitialiser</button></form></div></article>`;
    }).join('') || '<p class="muted">Aucun accès externe pour le moment.</p>';
  }
  document.querySelector('#createAccount').addEventListener('submit', async event => {
    event.preventDefault();
    const form = event.currentTarget, button = form.querySelector('[type=submit]');
    button.disabled = true;
    const {profile, ...account} = Object.fromEntries(new FormData(form));
    try {
      await api('POST', {...account, desk_only: profile === 'desk', desk_access: profile !== 'meta'});
      form.reset();
      notify('Accès créé.');
      await load();
    }
    catch (error) { notify(error.message, true); }
    finally { button.disabled = false; }
  });
  root.addEventListener('click', async event => {
    const scope = event.target.closest('[data-desk-access]');
    if (scope) {
      scope.disabled = true;
      try {
        await api('PATCH', {email:scope.closest('[data-email]').dataset.email, desk_access:scope.dataset.deskAccess === 'true'});
        notify('Accès à la prise d’appel mis à jour. Le collaborateur doit se reconnecter.');
        await load();
      } catch (error) { scope.disabled = false; notify(error.message, true); }
      return;
    }
    const button = event.target.closest('[data-enable]');
    if (!button) return;
    button.disabled = true;
    const enabled = button.dataset.enable === 'true';
    try { await api('PATCH', {email:button.closest('[data-email]').dataset.email,enabled}); notify(enabled ? 'Accès réactivé.' : 'Accès désactivé. Les sessions de ce compte sont révoquées.'); await load(); }
    catch (error) { button.disabled = false; notify(error.message, true); }
  });
  root.addEventListener('submit', async event => {
    event.preventDefault();
    const form = event.target, button = form.querySelector('[type=submit]');
    button.disabled = true;
    try { await api('PATCH', {email:form.closest('[data-email]').dataset.email,password:form.elements.password.value}); form.reset(); notify('Mot de passe réinitialisé. Le compte doit se reconnecter.'); await load(); }
    catch (error) { button.disabled = false; notify(error.message, true); }
  });
  load().catch(error => { root.textContent = 'Chargement impossible.'; notify(error.message, true); });
})();
