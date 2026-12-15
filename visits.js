/* Website visitor counter (web-visits.sql). No cookies, nothing stored on the
   device, no names: the server keeps a one-day code only. Not counted: staff
   devices (signed in to the staff portal here), "Do Not Track" / Global Privacy
   Control browsers, and bots. Counts are in Staff portal -> Website -> Visitors. */
(function(){
  try {
    if (navigator.webdriver || navigator.globalPrivacyControl || navigator.doNotTrack === '1' || window.doNotTrack === '1') return;
    if (localStorage.getItem('rlNoCount') === '1') return;          // set on staff devices
  } catch (e) {}
  var q = new URLSearchParams(location.search), ref = '';
  try { if (document.referrer) { var h = new URL(document.referrer).hostname; if (h && h !== location.hostname) ref = h; } } catch (e) {}
  var w = Math.min(screen.width || innerWidth, innerWidth || screen.width);
  var dev = /iPad|Tablet/i.test(navigator.userAgent) || (w >= 600 && w < 1024 && 'ontouchstart' in window) ? 'tablet' : w < 600 ? 'phone' : 'desktop';
  var body = JSON.stringify({ p_path: location.pathname || '/', p_ref: ref || null, p_utm: q.get('utm_source'), p_medium: q.get('utm_medium'),
    p_campaign: q.get('utm_campaign'), p_device: dev });
  // web-hit (edge function) counts the visit and finds the visitor's town once a day.
  // If it isn't deployed, or answers with an error (e.g. Verify JWT left on), the visit
  // is counted directly instead (no town). A visit is never counted twice (30-min rule).
  var BASE = 'https://njcmcaoyzujijiyfardx.supabase.co';
  function direct(){
    try {
      fetch(BASE + '/rest/v1/rpc/web_hit', { method: 'POST', keepalive: true,
        headers: { 'Content-Type': 'application/json', apikey: 'sb_publishable_KKGHpbDgmjrw0jdpxTlWKg_JzMgmCO_', Authorization: 'Bearer sb_publishable_KKGHpbDgmjrw0jdpxTlWKg_JzMgmCO_' }, body: body }).catch(function(){});
    } catch (e) {}
  }
  function send(){
    try {
      fetch(BASE + '/functions/v1/web-hit', { method: 'POST', keepalive: true, headers: { 'Content-Type': 'text/plain' }, body: body })
        .then(function(r){ if (!r.ok) direct(); }, direct);
    } catch (e) { direct(); }
  }
  // only count pages people actually look at (not prerendered/background tabs)
  if (document.visibilityState === 'prerender' || document.visibilityState === 'hidden') {
    document.addEventListener('visibilitychange', function once(){ if (document.visibilityState === 'visible') { document.removeEventListener('visibilitychange', once); send(); } });
  } else setTimeout(send, 400);
})();
