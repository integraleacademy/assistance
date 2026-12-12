// The server renders this script once, on a signed receipt after a successful save.
// Google never runs on the page containing the applicant's form fields.
(() => {
  const node = document.getElementById('ia-receipt');
  if (!node || location.origin !== 'https://assistance-alw9.onrender.com'
      || navigator.globalPrivacyControl || navigator.doNotTrack === '1') return;
  const {id, key, value, formation} = JSON.parse(node.textContent);
  node.remove();
  const url = new URL(location.href);
  if (!/^[a-f0-9]{32}$/.test(id) || url.searchParams.get('ref') !== id
      || !['gclid', 'wbraid', 'gbraid'].includes(key) || !value) return;
  url.searchParams.delete('ref');
  // Google reads the click from the fragment, never from a query sent to the server.
  const fragment = '#' + new URLSearchParams([[key, value]]);
  history.replaceState(history.state, '', url.pathname + url.search + fragment);
  function clean() {
    if (location.hash === fragment) history.replaceState(history.state, '', url);
  }
  window.addEventListener('pagehide', clean, {once: true});
  window.setTimeout(clean, 4000);

  const destination = 'AW-630477929';
  const data = window.dataLayer = window.dataLayer || [];
  function gtag() { data.push(arguments); }
  gtag('consent', 'default', {analytics_storage: 'denied', ad_personalization: 'denied',
    ad_storage: 'granted', ad_user_data: 'granted'});
  gtag('js', new Date());
  gtag('config', destination, {send_page_view: false, page_location: url.origin + url.pathname,
    page_referrer: '', allow_enhanced_conversions: false, allow_ad_personalization_signals: false,
    cookie_expires: 0});
  function conversion(label, kind) {
    gtag('event', 'conversion', {send_to: destination + '/' + label, transaction_id: kind + '-' + id,
      allow_enhanced_conversions: false, event_callback: clean, event_timeout: 2500});
  }
  conversion('47P6CP7Mwc4bEOmo0awC', 'form');
  const tag = document.createElement('script');
  tag.async = true;
  tag.src = 'https://www.googletagmanager.com/gtag/js?id=' + destination;
  tag.onerror = clean;
  document.head.appendChild(tag);

  // Only a completed appointment in this receipt's embedded Calendly qualifies.
  if (formation === 'DESP_INIT' && document.getElementById('rendez-vous')) {
    window.addEventListener('message', function booked(event) {
      const frame = document.querySelector('#rendez-vous iframe');
      if (!frame || event.origin !== 'https://calendly.com' || event.source !== frame.contentWindow
          || event.data?.event !== 'calendly.event_scheduled') return;
      window.removeEventListener('message', booked);
      conversion('0i0bCJzj_6cbEOmo0awC', 'rdv');
    });
  }
})();
