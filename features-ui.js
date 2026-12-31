/* Settings -> Features: install / uninstall parts of the ATS (modules/features.py).
   apply() hides the menu items; it runs at the start (applyWorkspace) and after a change. */
(function(){
  'use strict';
  // In-app screens (the others are pages of their own, stopped by the server when off for the company)
  var OPENERS = {crm: [window, 'openCrm'], invoicing: [window, 'openInvoicing'], email: [window, 'openEmailBox'], screen: [window, 'openScreenPage'],
                 memory: ['MemUI', 'open'], radesk: ['RADesk', 'open'], ma: ['MADesk', 'open'], reasons: ['MissingReasons', 'open'], nmap: ['NaukriMap', 'open']};
  var data = null, busy = '';

  function companyOff(key){
    // Joining calls of a recruiter open in the same screen as MA Desk: never stop those.
    if (key === 'ma' && document.body.classList.contains('rs-scoped')) return false;
    return ((S.ws && S.ws.company_off_features) || []).indexOf('sb-' + key) >= 0;
  }
  function guard(){
    Object.keys(OPENERS).forEach(function(key){
      var o = typeof OPENERS[key][0] === 'string' ? window[OPENERS[key][0]] : OPENERS[key][0], fn = OPENERS[key][1];
      if (!o || typeof o[fn] !== 'function' || o[fn].__ft) return;
      var orig = o[fn];
      o[fn] = function(){
        if (companyOff(key)) { toast('ℹ️', 'This feature is off for your company.'); goHome(); return; }
        return orig.apply(this, arguments);
      };
      o[fn].__ft = true;
    });
  }
  function apply(){
    var hide = ((S.ws && S.ws.hidden_features) || []).filter(function(x){ return /^sb-[a-z]+$/.test(x); });
    var el = document.getElementById('ft-style');
    if (!el) { el = document.createElement('style'); el.id = 'ft-style'; document.head.appendChild(el); }
    el.textContent = hide.map(function(x){ return '#sidebar #' + x + '{display:none !important}'; }).join('')
      + (hide.indexOf('sb-teamchat') >= 0 ? '#hl-chat-dock{display:none !important}' : '')
      + (hide.indexOf('sb-schedule') >= 0 ? '#mob-nav [data-mn="schedule"]{display:none !important}' : '');   // phone: bottom bar
    try { guard(); if (S.ws && S.ws.ok && window._marketNav) _marketNav(); } catch (e) {}     // Market Intel shows at once, not after the first job
  }

  function icon(key){ var s = document.querySelector('#sb-' + key + ' svg'); return s ? s.innerHTML : ''; }
  function card(f){
    var b = busy === f.key, st = !f.company_on ? 'Off for the company' : f.installed ? 'Installed' : 'Not installed';
    var mine = !f.company_on ? '' : '<button type="button" class="btn ' + (f.installed ? 'btn-o' : 'btn-g') + '" data-ft="' + f.key + '" data-to="' + (f.installed ? 0 : 1) + '"' + (b ? ' disabled' : '')
      + ' aria-label="' + (f.installed ? 'Uninstall ' : 'Install ') + esc(f.name) + '">' + (f.installed ? 'Uninstall' : 'Install') + '</button>';
    var all = !data.is_admin ? '' : '<button type="button" class="ft-all" data-ftc="' + f.key + '" data-to="' + (f.company_on ? 0 : 1) + '"' + (b ? ' disabled' : '') + '>'
      + (f.company_on ? 'Turn off for everyone' : 'Turn on for everyone') + '</button>';
    return '<div class="ft-card' + (f.company_on && f.installed ? '' : ' off') + '" id="ft-' + f.key + '"><div class="ft-top"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + icon(f.key) + '</svg>'
      + '<b>' + esc(f.name) + '</b><span class="ft-st">' + st + '</span></div><p>' + esc(f.about) + (!f.company_on && !data.is_admin ? ' Ask your admin to turn it on.' : '') + '</p><div class="ft-act">' + mine + all + '</div></div>';
  }
  function draw(){
    var box = document.getElementById('ft-box'); if (!box) return;
    if (!data) { box.innerHTML = '<div class="loading" style="padding:12px"><div class="spinner"></div>Loading&hellip;</div>'; return; }
    if (data.error) { box.innerHTML = '<p>' + esc(data.error) + '</p><button type="button" class="btn btn-o" onclick="HLFeatures.load()">Try again</button>'; return; }
    var groups = [];
    data.features.forEach(function(f){ if (groups.indexOf(f.group) < 0) groups.push(f.group); });
    box.innerHTML = groups.map(function(g){
      return '<h3 class="ft-g">' + esc(g) + '</h3><div class="ft-grid">' + data.features.filter(function(f){ return f.group === g; }).map(card).join('') + '</div>';
    }).join('');
  }
  function call(url, body){
    return fetch(url, {method: body ? 'POST' : 'GET', credentials: 'same-origin', headers: body ? {'Content-Type': 'application/json'} : {}, body: body ? JSON.stringify(body) : undefined})
      .then(function(r){ return r.json(); }).catch(function(){ return {error: 'No connection. Please try again.'}; });
  }
  function load(){
    draw();
    return call('/api/features').then(function(r){ data = r && r.features ? r : {error: (r && (r.error || r.message)) || 'Could not load the features.'}; draw(); });
  }
  function change(key, url, body, done){
    if (busy) return;
    busy = key; draw();
    call(url, body).then(function(r){
      busy = '';
      if (!r || !r.ok) { toast('⚠️', (r && r.error) || 'Not saved.'); return load(); }
      S.ws.hidden_features = r.hidden_features; S.ws.company_off_features = r.company_off_features;
      apply(); toast('✅', done);
      return load().then(function(){ var c = document.querySelector('#ft-' + key + ' button'); if (c) c.focus(); });
    });
  }
  document.addEventListener('click', function(e){
    var b = e.target && e.target.closest ? e.target.closest('#ft-box [data-ft],#ft-box [data-ftc]') : null; if (!b || !data) return;
    var key = b.getAttribute('data-ft') || b.getAttribute('data-ftc'), to = b.getAttribute('data-to') === '1';
    var f = data.features.filter(function(x){ return x.key === key; })[0]; if (!f) return;
    if (b.hasAttribute('data-ft')) return change(key, '/api/features/' + key, {installed: to}, f.name + (to ? ' installed' : ' uninstalled'));
    if (!to && !confirm('Turn off ' + f.name + ' for everyone in your company?\n\nNo data is deleted. You can turn it on again here.')) return;
    change(key, '/api/features/' + key + '/company', {on: to}, f.name + (to ? ' is on for everyone' : ' is off for everyone'));
  });
  window.addEventListener('load', function(){ try { guard(); } catch (e) {} });

  var css = document.createElement('style');
  css.textContent = '.ft-g{font-size:13px;font-weight:700;margin:20px 0 8px;color:var(--ink)}.ft-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(250px,1fr));gap:12px}'
    + '.ft-card{border:1px solid var(--line);border-radius:12px;padding:14px;background:#fff;display:flex;flex-direction:column;gap:8px}.ft-card.off{background:#f8fafc}'
    + '.ft-top{display:flex;align-items:center;gap:9px;font-size:14px}.ft-top b{flex:1;min-width:0}.ft-top svg{width:18px;height:18px;color:#0f766e;flex-shrink:0}.ft-card.off .ft-top svg{color:#64748b}'
    + '.ft-st{font-size:11px;font-weight:600;color:#0f766e;white-space:nowrap}.ft-card.off .ft-st{color:#64748b}.ft-card p{margin:0;font-size:12.5px;line-height:1.5;color:#475569;flex:1}'
    + '.ft-act{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap}.ft-all{border:0;background:none;color:#475569;font:inherit;font-size:12px;text-decoration:underline;cursor:pointer;padding:6px 0}';
  document.head.appendChild(css);
  window.HLFeatures = {apply: apply, load: load, draw: draw};
})();
