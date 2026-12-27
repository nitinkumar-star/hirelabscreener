/*
 * MA Desk (Memory Agent, Wave 1A). Company admins only. Look and helpers: ra-ui.js.
 * Server: modules/ma_points.py. Sidebar: MA Desk (#ma).
 */
(function () {
  'use strict';
  var h, when, VIEWS = [['waiting', 'Waiting'], ['todo', 'To do'], ['changed', 'What was changed'], ['closed', 'Closed'], ['limits', 'Client limits']];
  var CHANGE = { stage: 'Stage', interview: 'Interview', interview_result: 'Interview result', job_status: 'Job', joining_date: 'Joining date', client_limit: 'Client limit' };
  function tag(t, cls) { return '<span class="ra-tag' + (cls ? ' ' + cls : '') + '">' + h(t) + '</span>'; }
  function btn(k, t, main) { return '<button class="btn ' + (main ? 'btn-g' : 'btn-o') + '" data-m="' + k + '">' + t + '</button>'; }

  function point(p, view) {
    var open = view === 'waiting', b = '', pick = p.choose_from && p.choose_from.length;
    if (open) b = btn('yes', 'Yes', true) + btn('no', 'No') + btn('later', 'Later');
    else if (view === 'todo') b = btn('done', 'I did it', true);
    else if (p.can_undo) b = btn('undo', 'Undo');
    return '<div class="ra-s" data-id="' + p.id + '" style="overflow-wrap:anywhere"><div class="ra-line">'
      + (open ? '<input type="checkbox" data-pick aria-label="Select ' + h(p.number) + '" style="width:18px;height:18px">' : '')
      + '<span class="ra-num">' + h(p.number) + '</span><b>' + h(p.name || p.job || p.type) + '</b>' + tag(p.type) + (open ? '' : tag(p.undone ? 'Undone' : p.status, p.status === 'Done' ? 'on' : p.status === 'Approved' ? 'warn' : '')) + '</div>'
      + (p.name && p.job ? '<div class="ra-sub">' + h(p.job) + '</div>' : '')
      + '<div class="ra-res">' + h(p.text || 'The person was deleted.') + '</div>'
      + (p.change ? '<div class="ra-res">' + CHANGE[p.change] + ': ' + (pick ? '' : h(p.now || 'none') + ' &rarr; ') + '<b>' + h(p.new_value) + '</b>' + (p.interview ? ', ' + h([p.interview.round_name, p.interview.mode, p.interview.interviewer].filter(Boolean).join(', ')) : '')
        + (p.reason ? '<br>Reason: ' + h(p.reason) : '') + (p.client_feedback ? '<br>Client feedback: ' + h(p.client_feedback) : '') + '</div>' : '')
      + (p.warnings || []).map(function (w) { return '<div class="ra-res">' + tag('Check', 'warn') + ' ' + h(w) + '</div>'; }).join('')
      + p.proofs.map(function (q) { return '<div class="ra-sub">Proof: ' + h(q.source_name) + ', ' + h(when(q.date)) + (q.from_company ? ', ' + h(q.from_company) : '') + (q.quote ? ': &ldquo;' + h(q.quote) + '&rdquo;' : '') + '</div>'; }).join('')
      + (p.answered ? '<div class="ra-sub">' + (p.status === 'Later' ? 'Ask again on ' + h(when(p.later_date)) + '. ' : '') + 'Answered by ' + h(p.answered.by) + (p.answered.via === 'claude' ? ' through Claude' : '') + ', ' + h(when(p.answered.at)) + (p.answered.words ? ': &ldquo;' + h(p.answered.words) + '&rdquo;' : '') + '</div>' : '')
      + (p.undone ? '<div class="ra-sub">Undone by ' + h(p.undone.by) + ', ' + h(when(p.undone.at)) + '</div>' : '')
      + (open && pick ? '<div class="ra-res"><label>Which record is meant? <select data-who><option value="">Choose</option>' + p.choose_from.map(function (c) {
        return '<option value="' + c.candidate_id + '">' + h([c.name, c.job, c.stage].filter(Boolean).join(' | ')) + '</option>'; }).join('') + '</select></label></div>' : '')
      + (b ? '<div class="ra-btns">' + b + '</div>' : '') + '<div data-slot></div><div class="ra-err" data-e role="alert"></div></div>';
  }

  var EMPTY = { waiting: 'Nothing waits for you.', todo: 'Nothing to do.', changed: 'Nothing was changed yet.', closed: 'Nothing here.' };
  function tabs(now, n, last) {
    return '<h2 style="font-size:19px;margin:0;color:#101828">MA Desk</h2><div class="ra-sub">What the Memory Agent found. Nothing changes in the ATS without your yes. '
      + (last ? 'Last daily read: ' + h(when(last)) + '.' : 'No daily read yet.') + '</div>'
      + '<div class="ra-btns" role="tablist">' + VIEWS.map(function (v) { return '<button role="tab" aria-selected="' + (v[0] === now) + '" class="btn ' + (v[0] === now ? 'btn-g' : 'btn-o') + '" data-m="view" data-v="' + v[0] + '">' + v[1] + (n[v[0]] ? ' (' + n[v[0]] + ')' : '') + '</button>'; }).join('') + '</div>';
  }

  // ── Client limits ─────────────────────────────────────────────────────────
  function mark(x) { return x[0].charAt(0).toUpperCase() + x[0].slice(1) + ' ' + x[1]; }
  function compareHtml(rows) {
    if (!rows.length) return '';
    var td = 'style="padding:6px 10px 6px 0;border-top:1px solid #f2f4f7;text-align:left;vertical-align:top"';
    return '<div class="ra-sec">Effect on made-up cards</div><div class="ra-sub">Every made-up person fits the job equally well. Only the employer differs.</div><div style="overflow-x:auto"><table style="border-collapse:collapse;width:100%;font-size:13px"><tr><th ' + td + '>Card</th><th ' + td + '>Before</th><th ' + td + '>After</th></tr>'
      + rows.map(function (r) { return '<tr><td ' + td + '>' + h(r.card) + '<div class="ra-sub">' + h(r.client) + (r.why ? '. ' + h(r.why) : '') + '</div></td><td ' + td + '>' + h(mark(r.before)) + '</td><td ' + td + '>' + (r.after[0] === r.before[0] ? h(mark(r.after)) : '<b>' + h(mark(r.after)) + '</b>') + '</td></tr>'; }).join('') + '</table></div>';
  }
  async function drawLimits(page, say) {
    var got = await Promise.all([req('GET', '/ma/limits'), req('GET', '/ma/points?view=waiting')]), d = got[0], w = got[1] || {};
    if (!d || !d.ok) { page.innerHTML = '<div class="ra-err">' + h((d && d.error) || 'Could not load this. Please try again.') + '</div>'; return; }
    var by = {}; d.limits.forEach(function (l) { (by[l.client] = by[l.client] || []).push(l); });
    var checked = d.limits.some(function (l) { return l.kind !== 'text'; });
    page.innerHTML = tabs('limits', { waiting: w.waiting, todo: w.todo }, w.last_read)
      + '<div class="ra-card"><div class="ra-top"><div><div class="ra-h">The check is ' + (d.on ? 'ON' : 'OFF') + '</div><div class="ra-sub">When it is on, a person who breaks a limit is a Skip in screening and out of range in Matching Candidates, with the reason. Old screenings do not change.</div></div><div class="ra-btns" style="margin:0">'
      + (checked ? btn('compare', 'Show the effect') : '') + (d.on ? btn('off', 'Switch off') : checked ? '<button class="btn btn-g" data-m="on"' + (d.compared ? '' : ' disabled title="First show the effect"') + '>Switch on</button>' : '') + '</div></div>'
      + '<div class="ra-err" data-top role="alert">' + h(say || '') + '</div>' + (d.compared ? compareHtml(d.comparison) : checked && !d.on ? '<div class="ra-sub">First press Show the effect. Then it can be switched on.</div>' : '') + '</div>'
      + '<div class="ra-card"><div class="ra-h">Limits</div>' + (Object.keys(by).map(function (c) {
        return '<div class="ra-sec">' + h(c) + '</div>' + by[c].map(function (l) {
          return '<div class="ra-a" data-id="' + l.id + '"><div style="flex:1 1 260px;min-width:0;overflow-wrap:anywhere">' + h(l.text) + (l.kind === 'text' ? ' ' + tag('shown only, not checked') : '')
            + '<div class="ra-sub">' + (l.proof.source === 'email' ? 'E-mail of ' + h(when(l.proof.date)) + (l.proof.from_company ? ', ' + h(l.proof.from_company) : '') : 'Saved ' + h(when(l.at))) + (l.approved_by ? '. Approved by ' + h(l.approved_by) : '') + (l.proof.quote ? ': &ldquo;' + h(l.proof.quote) + '&rdquo;' : '') + '</div></div>' + btn('remove', 'Remove') + '</div>'; }).join(''); }).join('')
        || '<div class="ra-sub" style="padding:8px 0">No limits yet.</div>') + '</div>'
      + '<div class="ra-card"><form class="ra-form" style="margin:0;grid-template-columns:minmax(0,1fr)"><b>Add a limit</b><label style="min-width:0">Client<select data-c required style="width:100%;min-width:0"><option value="">Choose</option>' + d.clients.map(function (c) { return '<option>' + h(c) + '</option>'; }).join('') + '</select></label>'
      + '<label style="min-width:0">What is it?<select data-k style="width:100%;min-width:0"><option value="current">We cannot take people who work at this company now</option><option value="current_and_former">We cannot take people who work or worked at this company</option><option value="name">Another name of the client itself</option><option value="text">Other limit, in words</option></select></label>'
      + '<label style="min-width:0"><span data-vl>Company</span><input data-val style="width:100%;min-width:0" required maxlength="240"></label><label style="min-width:0">Who said it, and when? (optional)<input data-note style="width:100%;min-width:0" maxlength="200"></label><div class="ra-btns"><button class="btn btn-g" type="submit">Save the limit</button></div><div class="ra-err" data-f role="alert"></div></form></div>';
    var f = page.querySelector('form'), k = f.querySelector('[data-k]');
    k.onchange = function () { f.querySelector('[data-vl]').textContent = { name: 'The other name', text: 'The limit' }[k.value] || 'Company'; };
    f.onsubmit = async function (e) {
      e.preventDefault();
      var co = SCOPE[k.value], r = await req('POST', '/ma/limits', { client: f.querySelector('[data-c]').value, kind: co ? 'company' : k.value, scope: co ? k.value : '', value: f.querySelector('[data-val]').value, note: f.querySelector('[data-note]').value });
      if (r && r.ok) drawLimits(page); else f.querySelector('[data-f]').textContent = (r && r.error) || 'Could not save. Please try again.';
    };
    page.onclick = async function (e) {
      var b = e.target.closest('[data-m]'); if (!b) return;
      var a = b.getAttribute('data-m'), r;
      if (a === 'view') return b.getAttribute('data-v') === 'limits' ? drawLimits(page) : draw(page, { view: b.getAttribute('data-v') });
      if (a === 'remove' && !b.getAttribute('data-sure')) { b.setAttribute('data-sure', 1); b.textContent = 'Really remove?'; return; }
      b.disabled = true;
      if (a === 'remove') r = await req('POST', '/ma/limits/' + b.closest('[data-id]').getAttribute('data-id') + '/remove', {});
      else if (a === 'compare') r = await req('POST', '/ma/limits/compare', {});
      else r = await req('POST', '/ma/limits/switch', { on: a === 'on' });
      drawLimits(page, r && r.ok ? '' : (r && r.error) || 'Could not save. Please try again.');
    };
  }
  var SCOPE = { current: 1, current_and_former: 1 };

  async function draw(page, st) {
    if (st.view === 'limits') return drawLimits(page);
    var d = await req('GET', '/ma/points?view=' + st.view + '&offset=' + (st.offset || 0) + '&q=' + encodeURIComponent(st.q || ''));
    if (!d || !d.ok) { page.innerHTML = '<div class="ra-err">' + h((d && d.error) || 'Could not load this. Please try again.') + '</div>'; return; }
    if (!d.points.length && st.offset) return draw(page, Object.assign({}, st, { offset: Math.max(0, st.offset - 25) }));
    var n = { waiting: d.waiting, todo: d.todo };
    page.innerHTML = tabs(st.view, n, d.last_read)
      + '<div class="ra-card">' + (st.view === 'waiting' || st.q || d.total > 25 ? '<div class="ra-top"><div class="ra-btns" style="margin:0">' + (st.view === 'waiting' && d.points.length > 1 ? btn('yes-all', 'Yes to selected', true) + btn('no-all', 'No to selected') : '') + '</div>'
        + '<input data-q placeholder="Name or number" aria-label="Name or number" value="' + h(st.q || '') + '"></div>' : '')
      + '<div class="ra-err" data-top role="alert" style="margin-top:10px"></div>' + (d.points.map(function (p) { return point(p, st.view); }).join('') || '<div class="ra-sub" style="padding:10px 0">' + EMPTY[st.view] + '</div>')
      + (d.total > 25 ? '<div class="ra-btns"><button class="btn btn-o" data-m="prev"' + (st.offset ? '' : ' disabled') + '>Previous</button><button class="btn btn-o" data-m="next"' + (d.next_offset ? '' : ' disabled') + '>Next</button></div>' : '') + '</div>';
    var q = page.querySelector('[data-q]'); if (q) q.onchange = function () { draw(page, { view: st.view, q: q.value.trim() }); };
    page.onclick = function (e) {
      var b = e.target.closest('[data-m]'); if (!b) return;
      var k = b.getAttribute('data-m'), el = b.closest('[data-id]');
      if (k === 'view') return draw(page, { view: b.getAttribute('data-v') });
      if (k === 'prev' || k === 'next') return draw(page, Object.assign({}, st, { offset: Math.max(0, (st.offset || 0) + (k === 'next' ? 25 : -25)) }));
      act(page, st, d.points, k, el, b);
    };
  }

  function one(p, el, ans, extra) {
    var s = el.querySelector('[data-who]');
    var o = { number: p.number, name: p.name || p.job || p.type, new_value: p.new_value || '', answer: ans };
    if (s && s.value) {
      o.candidate_id = +s.value;
      if (ans === 'yes') o.name = p.choose_from.filter(function (c) { return c.candidate_id === o.candidate_id; })[0].name;
    }
    return Object.assign(o, extra || {});
  }
  function err(el, t) { el.querySelector('[data-e]').textContent = t; }

  async function act(page, st, points, k, el, b) {
    function of(x) { return points.filter(function (p) { return p.id === +x.getAttribute('data-id'); })[0]; }
    var slot = el && el.querySelector('[data-slot]'), r;
    if (k === 'close') { slot.innerHTML = ''; return; }
    if (k === 'later') {
      slot.innerHTML = '<div class="ra-form"><label>Ask again on<input type="date" data-day></label><div class="ra-btns">' + btn('later-yes', 'Save', true) + btn('close', 'Cancel') + '</div></div>'; return;
    }
    if (k === 'undo') {
      var u = of(el);
      slot.innerHTML = '<div class="ra-form"><div>Put it back to <b>' + h(u.now || 'empty') + '</b>? ' + (u.change === 'interview' ? 'The interview is shown as cancelled. If the client or the person already knows about it, tell them yourself.' : 'The history keeps both lines.') + '</div><div class="ra-btns">' + btn('undo-yes', 'Undo', true) + btn('close', 'Cancel') + '</div></div>'; return;
    }
    if (k === 'undo-yes') {
      b.disabled = true; r = await req('POST', '/ma/points/' + el.getAttribute('data-id') + '/undo', {});
      if (r && r.ok) return draw(page, st);
      slot.innerHTML = ''; err(el, (r && r.error) || 'Could not undo it.'); return;
    }
    var rows = /-all$/.test(k) ? Array.prototype.filter.call(page.querySelectorAll('[data-id]'), function (x) { return x.querySelector('[data-pick]').checked; }) : [el];
    var top = page.querySelector('[data-top]'); top.textContent = '';
    if (!rows.length) { top.textContent = 'Select at least one point.'; return; }
    if (rows.length > 10) { top.textContent = 'At most 10 points at once.'; return; }
    var ans = { yes: 'yes', 'yes-all': 'yes', no: 'no', 'no-all': 'no', 'later-yes': 'later', done: 'done' }[k], extra = {};
    if (!ans) return;
    if (ans === 'later') { var day = slot.querySelector('[data-day]').value; if (!day) { err(el, 'Choose a date.'); return; } extra.later_date = day; }
    // one by one the warnings stand above the button; several together do not accept warnings
    if (k === 'yes' && (of(el).warnings || []).length) extra.warnings_seen = true;
    b.disabled = true;
    r = await req('POST', '/ma/points/answer', { confirmed: true, items: rows.map(function (x) { return one(of(x), x, ans, extra); }) });
    if (!r || !r.ok) { b.disabled = false; top.textContent = (r && r.error) || 'Could not save. Please try again.'; return; }
    var bad = r.results.filter(function (x) { return x.error; });
    await draw(page, st);
    bad.forEach(function (x) {
      var p = Array.prototype.filter.call(page.querySelectorAll('[data-id]'), function (y) { return y.querySelector('.ra-num').textContent === x.number; })[0];
      var t = x.warnings ? 'Not changed: ' + x.warnings.join(' ') + ' Answer this point on its own.' : x.error;
      if (p) err(p, t); else page.querySelector('[data-top]').textContent += x.number + ': ' + t + ' ';
    });
  }

  async function open() {
    if (!window.RASearch) return;
    h = RASearch.esc; when = RASearch.when; RASearch.css();
    if (typeof closeSidebarOnMobile === 'function') closeSidebarOnMobile();
    if (typeof _hideAllViews === 'function') _hideAllViews();
    var v = document.getElementById('ma-view'); if (!v) return;
    v.style.display = 'flex';
    var sb = document.getElementById('sb-ma'); if (sb) sb.className = 'sb-gear rs-hide active';
    if (typeof S !== 'undefined' && S) S.settingsOpen = false;
    v.innerHTML = '<div style="flex:1;overflow:auto;padding:18px"><div style="max-width:1100px;margin:0 auto" data-in><div class="ra-sub">Loading&hellip;</div></div></div>';
    if (typeof writeHash === 'function') writeHash();
    await draw(v.querySelector('[data-in]'), { view: 'waiting' });
  }
  window.MADesk = { open: open };
})();
