/*
 * MA Desk (Memory Agent, Wave 1A). Company admins only. Look and helpers: ra-ui.js.
 * Server: modules/ma_points.py. Sidebar: MA Desk (#ma).
 */
(function () {
  'use strict';
  var h, when, VIEWS = [['waiting', 'Waiting'], ['todo', 'To do'], ['changed', 'What was changed'], ['closed', 'Closed']];
  var CHANGE = { stage: 'Stage', interview: 'Interview', interview_result: 'Interview result', job_status: 'Job', joining_date: 'Joining date' };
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
  async function draw(page, st) {
    var d = await req('GET', '/ma/points?view=' + st.view + '&offset=' + (st.offset || 0) + '&q=' + encodeURIComponent(st.q || ''));
    if (!d || !d.ok) { page.innerHTML = '<div class="ra-err">' + h((d && d.error) || 'Could not load this. Please try again.') + '</div>'; return; }
    if (!d.points.length && st.offset) return draw(page, Object.assign({}, st, { offset: Math.max(0, st.offset - 25) }));
    var n = { waiting: d.waiting, todo: d.todo };
    page.innerHTML = '<h2 style="font-size:19px;margin:0;color:#101828">MA Desk</h2><div class="ra-sub">What the Memory Agent found. Nothing changes in the ATS without your yes. '
      + (d.last_read ? 'Last daily read: ' + h(when(d.last_read)) + '.' : 'No daily read yet.') + '</div>'
      + '<div class="ra-btns" role="tablist">' + VIEWS.map(function (v) { return '<button role="tab" aria-selected="' + (v[0] === st.view) + '" class="btn ' + (v[0] === st.view ? 'btn-g' : 'btn-o') + '" data-m="view" data-v="' + v[0] + '">' + v[1] + (n[v[0]] ? ' (' + n[v[0]] + ')' : '') + '</button>'; }).join('') + '</div>'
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
