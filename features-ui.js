/* Settings -> Features: install / uninstall parts of the ATS (modules/features.py).
   apply() hides the menu items; it runs at the start (applyWorkspace) and after a change.
   Also the menu's own "Edit menu": a hidden item moves into "More" and still works there. */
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
    try { menu(); } catch (e) {}
    try { guard(); if (S.ws && S.ws.ok && window._marketNav) _marketNav(); } catch (e) {}     // Market Intel shows at once, not after the first job
  }

  // ── Edit menu: hide / show ──────────────────────────────────────────────
  var CORE = ['sb-jobs', 'sb-tasks', 'sb-central'], order = null, editing = false, open = false, watch = null;
  var EYE = '<path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>';
  function $(id){ return document.getElementById(id); }
  function svg(inner){ return '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + inner + '</svg>'; }
  function more(){ return (S.ws && S.ws.more_items) || []; }
  function canHide(id){ return CORE.indexOf(id) >= 0 || Object.prototype.hasOwnProperty.call(KEYS, id); }
  var KEYS = {};
  'calldesk wainbox email teamchat schedule screen radesk nmap talentpool reengage hotlist crm invoicing talentmap marketintel newsletter orgmap memory ma reasons teamactivity learning academy'
    .split(' ').forEach(function(k){ KEYS['sb-' + k] = 1; });
  function shown(a){ return getComputedStyle(a).display !== 'none'; }      // false for uninstalled / not allowed items
  function title(a){ var t = a.querySelector('.sb-nav-title'); return t ? t.textContent.trim() : ''; }

  function menu(){
    var nav = document.querySelector('#sidebar .sb-nav-list');
    if (!nav || !S.ws || !S.ws.ok || (S.currentUser && S.currentUser.role === 'freelancer_sourcer')) return;
    if (!order) {
      order = Array.prototype.slice.call(nav.querySelectorAll('a.sb-gear'));
      var b = document.createElement('button'); b.type = 'button'; b.id = 'mm-btn'; b.className = 'mm-row'; b.setAttribute('aria-controls', 'mm-list');
      var l = document.createElement('div'); l.id = 'mm-list';
      nav.appendChild(b); nav.appendChild(l);
      b.addEventListener('click', function(){ if (editing) return; open = !open; paint(); if (open) l.scrollIntoView({block: 'nearest'}); });
      var e = document.createElement('button'); e.type = 'button'; e.id = 'mm-edit'; e.className = 'mm-row';
      nav.parentNode.insertBefore(e, nav.nextSibling);
      e.addEventListener('click', function(){ editing = !editing; paint(); });
      nav.addEventListener('click', toggle, true);       // before the item's own click
      watch = new MutationObserver(function(){ count(); });
      watch.observe(l, {subtree: true, childList: true, characterData: true, attributes: true, attributeFilter: ['style', 'class']});
    }
    var hid = more(), btn = $('mm-btn'), list = $('mm-list');
    order.forEach(function(a){ if (hid.indexOf(a.id) >= 0) list.appendChild(a); else nav.insertBefore(a, btn); });
    paint();
  }
  function paint(){
    var side = $('sidebar'); if (!order || !side) return;
    side.classList.toggle('mm-editing', editing);
    var l = $('mm-list'), b = $('mm-btn'), isOpen = open || editing;
    l.style.display = isOpen ? '' : 'none';
    b.setAttribute('aria-expanded', isOpen ? 'true' : 'false');
    var e = $('mm-edit');
    e.innerHTML = svg(editing ? '<path d="M5 12l5 5 9-10"/>' : '<path d="M4 20h4L19 9l-4-4L4 16z"/>') + '<span>' + (editing ? 'Done' : 'Edit menu') + '</span>';
    e.setAttribute('aria-pressed', editing ? 'true' : 'false');
    order.forEach(function(a){
      var eye = a.querySelector('.mm-eye');
      if (editing && canHide(a.id)) {
        var inMore = a.parentNode === l;
        if (!eye) { eye = document.createElement('span'); eye.className = 'mm-eye'; a.appendChild(eye); }
        eye.innerHTML = svg(EYE + (inMore ? '<path d="M4 4l16 16"/>' : ''));
        a.setAttribute('aria-label', (inMore ? 'Show ' : 'Hide ') + title(a)); a.title = inMore ? 'Show in the menu' : 'Hide: move into More';
      } else if (eye) { eye.remove(); a.removeAttribute('aria-label'); a.removeAttribute('title'); }
      a.classList.toggle('mm-fixed', editing && !canHide(a.id));
    });
    count();
  }
  function count(){
    var l = $('mm-list'), b = $('mm-btn'); if (!l || !b) return;
    var items = Array.prototype.filter.call(l.children, shown), n = 0;
    items.forEach(function(a){
      a.querySelectorAll('.sb-nav-badge,#cd-count,#wa-count').forEach(function(x){ if (x.style.display !== 'none') n += parseInt(x.textContent, 10) || 0; });
    });
    var isOpen = b.getAttribute('aria-expanded') === 'true';
    var html = svg(isOpen ? '<path d="M6 9l6 6 6-6"/>' : '<path d="M9 6l6 6-6 6"/>') + '<span>More (' + items.length + ')</span>'
      + (n && !isOpen ? '<span class="mm-new" title="' + n + ' waiting in the hidden items">' + (n > 99 ? '99+' : n) + '</span>' : '');
    if (b.innerHTML !== html && b._h !== html) { b._h = html; b.innerHTML = html; }
    b.style.display = items.length ? '' : 'none';
    b.classList.toggle('cur', !isOpen && !!l.querySelector('.sb-gear.active'));
  }
  var saving = Promise.resolve();
  function toggle(e){
    if (!editing) return;
    var a = e.target && e.target.closest ? e.target.closest('a.sb-gear') : null; if (!a) return;
    e.preventDefault(); e.stopPropagation();
    if (!canHide(a.id)) return;
    var id = a.id, hide = more().indexOf(id) < 0;
    function set(on){ S.ws.more_items = more().filter(function(x){ return x !== id; }).concat(on ? [id] : []); menu(); a.focus({preventScroll: true}); }
    set(hide);
    saving = saving.then(function(){ return call('/api/features/menu', {item: id, hidden: hide}); }).then(function(r){
      if (!r || !r.ok) { set(!hide); toast('⚠️', (r && r.error) || 'Not saved.'); }
    });
  }
  document.addEventListener('keydown', function(e){ if (e.key === 'Escape' && editing) { editing = false; paint(); } });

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
  css.textContent += '#sidebar .mm-row{display:flex;align-items:center;gap:10px;width:100%;padding:8px 10px;border:0;background:none;border-radius:8px;font:inherit;font-size:13px;font-weight:500;color:#475569;cursor:pointer;text-align:left;flex-shrink:0}'
    + '#sidebar .mm-row:hover{background:#f1f5f9}#sidebar .mm-row svg{width:17px;height:17px;flex-shrink:0}#sidebar .mm-row.cur{background:#ecfdf5;color:#0f766e}'
    + '#mm-list{display:flex;flex-direction:column;gap:1px}#sidebar #mm-edit{font-size:12px;padding:6px 10px;color:#64748b}'
    + '.mm-new{margin-left:auto;font-size:11px;font-weight:700;padding:1px 8px;border-radius:9px;background:#FDECEA;color:#B3261E}'
    + '#sidebar.mm-editing .sb-nav-list .sb-nav-badge,#sidebar.mm-editing .sb-nav-list .sb-nav-count,#sidebar.mm-editing #cd-count,#sidebar.mm-editing #wa-count{display:none !important}'
    + '.mm-eye{margin-left:auto;display:flex;color:#0f766e}.mm-eye svg{width:17px;height:17px}#mm-list .mm-eye{color:#64748b}.sb-gear.mm-fixed{opacity:.45}#sidebar.mm-editing #mm-edit{background:#0f766e;color:#fff;font-weight:600}';
  document.head.appendChild(css);
  window.HLFeatures = {apply: apply, load: load, draw: draw};
})();
