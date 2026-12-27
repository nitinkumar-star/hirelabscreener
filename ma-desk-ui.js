/*
 * MA Desk (Memory Agent). Company admins only; a team member who makes joining calls sees only their calls here. Look and helpers: ra-ui.js.
 * Server: modules/ma_points.py, ma_limits.py, ma_joining.py, ma_money.py, ma_client_report.py, ma_missing.py. Sidebar: MA Desk (#ma).
 */
(function () {
  'use strict';
  var h, when, VIEWS = [['waiting', 'Waiting'], ['todo', 'To do'], ['changed', 'What was changed'], ['closed', 'Closed'], ['joining', 'Joining'], ['money', 'Money'], ['clients', 'Clients'], ['limits', 'Client limits'], ['missing', 'Missing data'], ['card', 'MA report']];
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
      if (a === 'view') return draw(page, { view: b.getAttribute('data-v') });
      if (a === 'remove' && !b.getAttribute('data-sure')) { b.setAttribute('data-sure', 1); b.textContent = 'Really remove?'; return; }
      b.disabled = true;
      if (a === 'remove') r = await req('POST', '/ma/limits/' + b.closest('[data-id]').getAttribute('data-id') + '/remove', {});
      else if (a === 'compare') r = await req('POST', '/ma/limits/compare', {});
      else r = await req('POST', '/ma/limits/switch', { on: a === 'on' });
      drawLimits(page, r && r.ok ? '' : (r && r.error) || 'Could not save. Please try again.');
    };
  }
  var SCOPE = { current: 1, current_and_former: 1 };

  // ── Joining calls ─────────────────────────────────────────────────────────
  function day(v) { var m = /^(\d{4})-(\d\d)-(\d\d)/.exec(v || ''); return m ? +m[3] + ' ' + 'Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split(' ')[m[2] - 1] + ' ' + m[1] : ''; }
  var FULL = 'style="width:100%;min-width:0"', LATE = { late: 1, 'result missing': 1, 'due today': 1 };
  function fld(t, inner) { return '<label style="min-width:0">' + t + inner + '</label>'; }
  function opts(list, now) { return list.map(function (o) { return '<option value="' + o[0] + '"' + (String(o[0]) === String(now == null ? '' : now) ? ' selected' : '') + '>' + h(o[1]) + '</option>'; }).join(''); }
  function sel(k, list, now) { return '<select data-k="' + k + '" ' + FULL + '>' + opts(list, now) + '</select>'; }
  function team(d, first) { return [[0, first]].concat(d.callers.map(function (u) { return [u.id, u.name]; })); }
  function resultForm(c, after) {
    var yn = [['', 'Not asked'], ['yes', 'Yes'], ['no', 'No']];
    return '<form class="ra-form" data-call="' + c.call_id + '" style="grid-template-columns:minmax(0,1fr)"><b>Call of ' + h(day(c.date)) + '</b>'
      + fld('Did you speak?', sel('outcome', [['spoke', 'Spoke'], ['no_answer', 'No answer']], c.outcome))
      + '<div data-spoke style="display:grid;gap:10px;min-width:0">' + (after ? fld('Do they still work there?', sel('still_there', yn, c.still_there)) : fld('Resignation given?', sel('resigned', yn, c.resigned)) + fld('Is the joining date still right?', sel('date_ok', yn, c.date_ok))
      + '<div data-new style="display:none">' + fld('New joining date, if they said one', '<input type="date" data-k="new_date" ' + FULL + '>') + '</div>'
      + fld('Another offer?', sel('other_offer', [['', 'Not asked'], ['none', 'No'], ['counter', 'Counter offer from the present employer'], ['other', 'Offer from another company']], c.other_offer))) + '</div>'
      + fld('Short note', '<input data-k="note" maxlength="300" value="' + h(c.note || '') + '" ' + FULL + '>')
      + '<div class="ra-btns"><button class="btn btn-g" type="submit">Save the result</button>' + btn('close', 'Cancel') + '</div><div class="ra-err" data-f role="alert"></div></form>';
  }
  function wire(slot, url, done) {
    var f = slot.querySelector('form'), g = function (k) { return f.querySelector('[data-k=' + k + ']'); };
    f.onchange = function () {
      f.querySelector('[data-spoke]').style.display = g('outcome').value === 'spoke' ? 'grid' : 'none';
      if (g('date_ok')) f.querySelector('[data-new]').style.display = g('date_ok').value === 'no' ? '' : 'none';
    };
    f.onchange();
    f.onsubmit = async function (e) {
      e.preventDefault();
      var b = f.querySelector('[type=submit]'), o = {}; b.disabled = true;
      ['outcome', 'resigned', 'date_ok', 'new_date', 'other_offer', 'still_there', 'note'].forEach(function (k) { if (g(k)) o[k] = g(k).value; });
      var r = await req('POST', url + f.getAttribute('data-call') + '/result', o);
      if (r && r.ok) return done(r);
      b.disabled = false; f.querySelector('[data-f]').textContent = (r && r.error) || 'Could not save. Please try again.';
    };
    f.scrollIntoView({ block: 'nearest' });
  }
  function said(c) {
    return [c.result, { yes: 'resignation given', no: 'resignation not given' }[c.resigned], { yes: 'date is right', no: 'date is not right' }[c.date_ok], c.said_date && 'says ' + day(c.said_date),
      { none: 'no other offer', counter: 'counter offer', other: 'another offer' }[c.other_offer], { yes: 'still works there', no: 'does not work there any more' }[c.still_there], c.note].filter(Boolean).join(', ');
  }
  function joiner(p) {
    var n = p.next_call, done = p.calls.filter(function (c) { return c.status === 'done'; }).reverse(), next = p.calls.filter(function (c) { return c.status !== 'done' && c.status !== 'missed'; }), missed = p.calls.length - done.length - next.length;
    return '<div class="ra-s" data-id="' + p.id + '" style="overflow-wrap:anywhere"><div class="ra-line"><b>' + h(p.name) + '</b>' + p.risks.map(function (r) { return tag(r, 'warn'); }).join('') + '</div>'
      + '<div class="ra-sub">' + h(p.job) + (p.caller ? '. Calls by ' + h(p.caller) : '') + (p.phone ? '. <a href="tel:' + h(p.phone.replace(/[^\d+]/g, '')) + '">' + h(p.phone) + '</a>' : '') + '</div>'
      + '<div class="ra-res">' + (p.joined ? 'Joined on ' : 'Offer ' + h(day(p.offer_date)) + ' &rarr; joining ') + (p.joining_date ? '<b>' + h(day(p.joining_date)) + '</b>' : tag('No joining date', 'warn')) + '</div>'
      + (p.need === 'did they join' ? '<div class="ra-res">' + tag('Check', 'warn') + ' Did they join? Answer it under Waiting.</div>' : '')
      + (next.length ? '<div class="ra-res">Calls: ' + next.map(function (c) { return '<span title="' + h(c.why) + '">' + h(day(c.date)) + '</span>' + (LATE[c.status] ? ' ' + tag(c.status, 'warn') : ''); }).join(', ') + '</div>' : '')
      + done.map(function (c) { return '<div class="ra-sub">' + h(day(c.done_at)) + ': ' + h(said(c)) + ' <button class="btn btn-o" style="padding:2px 8px;font-size:12px" data-m="fix" data-c="' + c.call_id + '">Correct</button></div>'; }).join('') + (missed ? '<div class="ra-sub">Calls missed: ' + missed + '</div>' : '')
      + '<div class="ra-btns">' + (n ? btn('result', 'Save a call result', !!LATE[n.status]) : '') + (p.joined ? '' : btn('edit', p.joining_date ? 'Change dates or caller' : 'Set the joining date', !p.joining_date)) + '</div><div data-slot></div></div>';
  }
  async function drawJoining(page, st, say) {
    var got = await Promise.all([req('GET', '/ma/joining?view=' + st.show + '&offset=' + (st.offset || 0)), req('GET', '/ma/points?view=waiting')]), d = got[0], w = got[1] || {};
    if (!d || !d.ok) { page.innerHTML = '<div class="ra-err">' + h((d && d.error) || 'Could not load this. Please try again.') + '</div>'; return; }
    var top = tabs('joining', { waiting: w.waiting, todo: w.todo }, w.last_read), who = '<label class="ra-sub" style="display:inline-flex;gap:8px;align-items:center;flex-wrap:wrap">Who makes the calls? <select data-caller>' + opts(team(d, d.on ? 'The admin who started it' : 'I do'), d.caller_id) + '</select></label>';
    if (!d.on) page.innerHTML = top + '<div class="ra-card"><div class="ra-h">Joining calls are OFF</div><div class="ra-sub">After Start, everybody who accepted an offer gets calls until the joining day: every 14 days, 7 and 3 days before, and on the day. The calls also show in Tasks. No stage changes without your yes.</div>'
        + '<div class="ra-sec">Calls start for ' + d.preview_total + (d.preview_total === 1 ? ' person' : ' people') + '</div>' + d.preview.map(function (p) { return '<div class="ra-a"><div style="flex:1 1 260px;min-width:0"><b>' + h(p.name) + '</b><div class="ra-sub">' + h(p.job) + '. Offer ' + h(day(p.offer_date)) + ', joining ' + h(p.joining_date ? day(p.joining_date) : 'not saved') + '</div><div class="ra-sub">Calls: ' + p.calls.map(function (c) { return h(day(c)); }).join(', ') + '</div></div></div>'; }).join('')
        + (d.left_out ? '<div class="ra-sub" style="padding-top:8px">' + d.left_out + ' earlier offers without a coming joining date are left out. To include a person, save the joining date first.</div>' : '')
        + '<div style="margin-top:12px">' + who + '</div><div class="ra-btns">' + btn('start', 'Start the calls', true) + '</div><div class="ra-err" data-top role="alert">' + h(say || '') + '</div></div>';
    else page.innerHTML = top + '<div class="ra-card"><div class="ra-top"><div class="ra-btns" style="margin:0">' + [['all', 'All'], ['today', 'Due now'], ['risks', 'Risks']].map(function (v) { return '<button class="btn ' + (v[0] === st.show ? 'btn-g' : 'btn-o') + '" data-m="show" data-v="' + v[0] + '">' + v[1] + ' (' + d.counts[v[0]] + ')</button>'; }).join('') + '</div><div>' + who + '</div></div>'
        + '<div class="ra-err" data-top role="alert">' + h(say || '') + '</div>' + (d.people.map(joiner).join('') || '<div class="ra-sub" style="padding:10px 0">Nobody here. A person appears when the stage is Placed (offer accepted).</div>')
        + (d.total > 25 ? '<div class="ra-btns"><button class="btn btn-o" data-m="prev"' + (st.offset ? '' : ' disabled') + '>Previous</button><button class="btn btn-o" data-m="next"' + (d.next_offset ? '' : ' disabled') + '>Next</button></div>' : '')
        + '<div class="ra-btns" style="margin-top:14px">' + btn('after', d.after_calls ? 'Stop the calls after joining' : 'Also call 30 and 60 days after joining') + btn('stop', 'Switch off') + '</div></div>';
    async function set(o) { var r = await req('POST', '/ma/joining/settings', o); drawJoining(page, st, r && r.ok ? '' : (r && r.error) || 'Could not save. Please try again.'); }
    page.querySelector('[data-caller]').onchange = function () { if (d.on) set({ caller_id: +this.value }); };
    page.onclick = async function (e) {
      var b = e.target.closest('[data-m]'); if (!b) return;
      var a = b.getAttribute('data-m'), el = b.closest('[data-id]'), slot = el && el.querySelector('[data-slot]'), p = el && d.people.filter(function (x) { return x.id === +el.getAttribute('data-id'); })[0];
      if (a === 'view') return draw(page, { view: b.getAttribute('data-v') });
      if (a === 'show') return drawJoining(page, { show: b.getAttribute('data-v') });
      if (a === 'prev' || a === 'next') return drawJoining(page, { show: st.show, offset: Math.max(0, (st.offset || 0) + (a === 'next' ? 25 : -25)) });
      if (a === 'start') { b.disabled = true; return set({ on: true, caller_id: +page.querySelector('[data-caller]').value }); }
      if (a === 'after') { b.disabled = true; return set({ after_calls: !d.after_calls }); }
      if (a === 'stop') { if (b.getAttribute('data-sure')) { b.disabled = true; return set({ on: false }); } b.setAttribute('data-sure', 1); b.textContent = 'Really stop all planned calls?'; return; }
      if (a === 'close') { slot.innerHTML = ''; return; }
      if (a === 'result' || a === 'fix') {
        slot.innerHTML = resultForm(a === 'fix' ? p.calls.filter(function (c) { return c.call_id === +b.getAttribute('data-c'); })[0] : p.next_call, p.joined);
        return wire(slot, '/ma/joining/calls/', function () { drawJoining(page, st); });
      }
      if (a === 'edit') {
        slot.innerHTML = '<form class="ra-form" style="grid-template-columns:minmax(0,1fr)">' + fld('Offer accepted on', '<input type="date" data-k="offer_date" required value="' + h(p.offer_date) + '" ' + FULL + '>') + fld('Joining date', '<input type="date" data-k="joining_date" value="' + h(p.joining_date) + '" ' + FULL + '>')
          + fld('Who calls this person?', sel('caller_id', team(d, 'As for everybody'), p.caller_id)) + '<div class="ra-sub">Calls that were made stay. The coming calls are planned again.</div><div class="ra-btns"><button class="btn btn-g" type="submit">Save</button>' + btn('close', 'Cancel') + '</div><div class="ra-err" data-f role="alert"></div></form>';
        var f = slot.querySelector('form');
        f.onsubmit = async function (ev) {
          ev.preventDefault();
          var v = function (k) { return f.querySelector('[data-k=' + k + ']').value; };
          var r = await req('POST', '/ma/joining/' + p.id, { offer_date: v('offer_date'), joining_date: v('joining_date'), caller_id: +v('caller_id') });
          if (r && r.ok) drawJoining(page, st); else f.querySelector('[data-f]').textContent = (r && r.error) || 'Could not save. Please try again.';
        };
      }
    };
  }

  // ── Money after joining ───────────────────────────────────────────────────
  function rupees(n) { return '\u20b9' + Math.round(n || 0).toLocaleString('en-IN'); }
  function assumed(x) { return x.terms ? '<div class="ra-sub">' + tag('Assumed') + ' ' + h(x.terms.charAt(0).toUpperCase() + x.terms.slice(1)) + '. <button class="btn btn-o" style="padding:2px 8px;font-size:12px" data-m="terms" data-c="' + h(x.client) + '">Save terms</button></div>' : ''; }
  var MONEY = {
    invoice: function (x) {
      return '<div class="ra-line"><b>' + h(x.name) + '</b>' + (x.check ? tag('Check the stage', 'warn') : '') + '</div><div class="ra-sub">' + h(x.job) + '</div><div class="ra-res">Joining date ' + (x.joining_date === 'not saved' ? tag('Not saved', 'warn') : h(day(x.joining_date)) + '. Make the invoice on <b>' + h(day(x.invoice_on)) + '</b>')
        + (x.expected_fee ? '. Expected fee ' + rupees(x.expected_fee) : '') + '</div>' + (x.check ? '<div class="ra-res">' + h(x.check) + '</div>' : '') + assumed(x) + '<div class="ra-btns"><button class="btn btn-o" data-m="noinv" data-c="' + x.candidate_id + '">No invoice needed</button></div>';
    },
    payments: function (x) {
      return '<div class="ra-line"><b>' + h(x.client) + '</b>' + tag(x.overdue_days ? 'Overdue by ' + x.overdue_days + (x.overdue_days === 1 ? ' day' : ' days') : 'Due soon', 'warn') + '</div><div class="ra-res">Invoice ' + h(x.invoice) + ', ' + rupees(x.amount) + ' after TDS, due ' + h(day(x.due_date))
        + (x.last_reminder ? '. Last reminder ' + h(day(x.last_reminder)) : '') + '</div>' + assumed(x);
    },
    guarantee: function (x) {
      return '<div class="ra-line"><b>' + h(x.name) + '</b>' + (x.left ? tag('Has left', 'warn') : x.days_left <= 15 ? tag(x.days_left ? 'Ends in ' + x.days_left + (x.days_left === 1 ? ' day' : ' days') : 'Ends today', 'warn') : '') + '</div><div class="ra-sub">' + h(x.job) + '</div><div class="ra-res">Joined ' + h(day(x.joining_date)) + '. Guarantee ends <b>' + h(day(x.guarantee_ends)) + '</b></div>'
        + (x.left ? '<div class="ra-res">' + h(x.left) + '</div>' : '') + assumed(x);
    },
    terms: function (x) {
      var v = function (n, t) { return n == null ? 'not saved' : n + t; };
      return '<div class="ra-line"><b>' + h(x.client) + '</b>' + (x.needed && x.missing.length ? tag('Terms not saved', 'warn') : '') + '</div><div class="ra-res">Payment: ' + v(x.payment_days, ' days') + '. Guarantee: ' + v(x.guarantee_days, ' days') + '. Invoice: '
        + (x.invoice_after_days === 0 ? 'on the joining day' : v(x.invoice_after_days, ' days after joining')) + '</div><div class="ra-btns"><button class="btn btn-o" data-m="terms" data-c="' + h(x.client) + '">Change terms</button></div>';
    }
  };
  var EMPTY = { invoice: 'Everybody who joined has an invoice.', payments: 'No invoice is overdue or due within 7 days.', guarantee: 'Nobody is inside a guarantee period.', terms: 'No clients yet.' };
  async function drawMoney(page, st, say, off) {
    var got = await Promise.all([req('GET', '/ma/money?view=' + st.show + '&offset=' + (st.offset || 0)), req('GET', '/ma/points?view=waiting')]), d = got[0], w = got[1] || {};
    if (!d || !d.ok) { page.innerHTML = '<div class="ra-err">' + h((d && d.error) || 'Could not load this. Please try again.') + '</div>'; return; }
    var c = d.counts, menu = [['invoice', 'To invoice', c.invoice], ['payments', 'Payments', c.overdue + c.due_soon], ['guarantee', 'Guarantee', c.guarantee], ['terms', 'Client terms', c.terms]];
    page.innerHTML = tabs('money', { waiting: w.waiting, todo: w.todo }, w.last_read) + '<div class="ra-card"><div class="ra-btns" style="margin:0">' + menu.map(function (v) { return '<button class="btn ' + (v[0] === st.show ? 'btn-g' : 'btn-o') + '" data-m="show" data-v="' + v[0] + '">' + v[1] + (v[2] ? ' (' + v[2] + ')' : '') + '</button>'; }).join('') + '</div>'
      + '<div class="ra-sub" style="padding:10px 0">' + (c.overdue ? c.overdue + (c.overdue === 1 ? ' invoice is' : ' invoices are') + ' overdue, ' + rupees(d.overdue_amount) + ' in all. ' : '') + 'The ATS never makes or sends an invoice by itself. <a href="#invoicing" data-m="inv">Open Invoicing</a>'
      + (d.tasks_on ? '' : '<br>Tasks for the invoice and the guarantee start together with the joining calls (tab Joining, Start).') + '</div><div class="ra-err" data-top role="alert">' + h(say || '') + '</div>' + (off ? '<div class="ra-sub" role="status">Taken off the list. <button class="btn btn-o" style="padding:2px 8px;font-size:12px" data-m="undoinv" data-c="' + off + '">Undo</button></div>' : '')
      + (d.rows.map(function (x) { return '<div class="ra-s" style="overflow-wrap:anywhere">' + MONEY[st.show](x) + '<div data-slot></div></div>'; }).join('') || '<div class="ra-sub">' + EMPTY[st.show] + '</div>')
      + (d.total > 25 ? '<div class="ra-btns"><button class="btn btn-o" data-m="prev"' + (st.offset ? '' : ' disabled') + '>Previous</button><button class="btn btn-o" data-m="next"' + (d.next_offset ? '' : ' disabled') + '>Next</button></div>' : '') + '</div>';
    page.onclick = async function (e) {
      var b = e.target.closest('[data-m]'); if (!b) return;
      var a = b.getAttribute('data-m'), box = b.closest('.ra-s'), slot = box && box.querySelector('[data-slot]'), r;
      if (a === 'view') return draw(page, { view: b.getAttribute('data-v') });
      if (a === 'show') return drawMoney(page, { show: b.getAttribute('data-v') });
      if (a === 'prev' || a === 'next') return drawMoney(page, { show: st.show, offset: Math.max(0, (st.offset || 0) + (a === 'next' ? 25 : -25)) });
      if (a === 'inv') { e.preventDefault(); if (typeof openInvoicing === 'function') openInvoicing(); return; }
      if (a === 'close') { slot.innerHTML = ''; return; }
      if (a === 'noinv') {
        if (!b.getAttribute('data-sure')) { b.setAttribute('data-sure', 1); b.textContent = 'Really take this person off the list?'; return; }
        b.disabled = true; r = await req('POST', '/ma/money/people/' + b.getAttribute('data-c'), { no_invoice: true });
        return drawMoney(page, st, r && r.ok ? '' : (r && r.error) || 'Could not save. Please try again.', r && r.ok ? b.getAttribute('data-c') : 0);
      }
      if (a === 'undoinv') { b.disabled = true; r = await req('POST', '/ma/money/people/' + b.getAttribute('data-c'), { no_invoice: false }); return drawMoney(page, st, r && r.ok ? '' : (r && r.error) || 'Could not save. Please try again.'); }
      if (a === 'terms') {
        var name = b.getAttribute('data-c'), x = d.saved_terms[name] || {}, g = d.general;
        var num = function (k, t, low, high) { return fld(t, '<input type="number" inputmode="numeric" min="' + low + '" max="' + high + '" data-k="' + k + '" value="' + (x[k] == null ? '' : x[k]) + '" placeholder="Not saved, general setting: ' + g[k] + '" ' + FULL + '>'); };
        slot.innerHTML = '<form class="ra-form" style="grid-template-columns:minmax(0,1fr)"><b>Terms of ' + h(name) + '</b>' + num('payment_days', 'Client pays within (days after the invoice)', 1, 180) + num('guarantee_days', 'Guarantee (days after joining)', 1, 365) + num('invoice_after_days', 'Make the invoice (days after joining, 0 = on the joining day)', 0, 180)
          + '<div class="ra-sub">Payment days are the same as in Finance. A due date written on an invoice always counts first.</div><div class="ra-btns"><button class="btn btn-g" type="submit">Save terms</button>' + btn('close', 'Cancel') + '</div><div class="ra-err" data-f role="alert"></div></form>';
        var f = slot.querySelector('form');
        f.onsubmit = async function (ev) {
          ev.preventDefault();
          var o = { client: name }; f.querySelectorAll('[data-k]').forEach(function (i) { o[i.getAttribute('data-k')] = i.value; });
          var s = await req('POST', '/ma/money/terms', o);
          if (s && s.ok) drawMoney(page, st); else f.querySelector('[data-f]').textContent = (s && s.error) || 'Could not save. Please try again.';
        };
      }
    };
  }

  // ── Clients: report card and call note ────────────────────────────────────
  function fact(n, t, sub) { return '<div style="flex:1 1 130px;min-width:0;border:1px solid #EAECF0;border-radius:10px;padding:10px 12px"><div style="font-size:20px;font-weight:700;color:#101828;overflow-wrap:anywhere">' + n + '</div><div class="ra-sub">' + t + (sub ? '<br>' + sub : '') + '</div></div>'; }
  function facts(a) { return '<div style="display:flex;flex-wrap:wrap;gap:10px;margin-top:8px">' + a.join('') + '</div>'; }
  function avg(x) { return typeof x.average === 'number' ? x.average + (x.average === 1 ? ' day' : ' days') : '<span style="font-size:14px">Not enough data</span>'; }
  function cases(x, one) { return x.cases + ' ' + one + (x.cases === 1 ? '' : 's'); }
  function rows(title, list, total, f, none) {
    return '<div class="ra-sec">' + title + (total ? ' (' + total + ')' : '') + '</div>' + (list.map(function (x) { return '<div class="ra-res" style="overflow-wrap:anywhere">' + f(x) + '</div>'; }).join('') || '<div class="ra-sub">' + none + '</div>')
      + (total > list.length ? '<div class="ra-sub">And ' + (total - list.length) + ' more.</div>' : '');
  }
  function monthList(now) {
    var out = [], y = +now.slice(0, 4), m = +now.slice(5);
    for (var i = 0; i < 24; i++) { out.push([y + '-' + ('0' + m).slice(-2), 'Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split(' ')[m - 1] + ' ' + y + (i ? '' : ', so far')]); if (!--m) { m = 12; y--; } }
    return out;
  }
  function reportCard(d) {
    var p = d.people, m = d.money, w = d.waiting_now;
    return '<div class="ra-h">' + h(d.client) + '</div><div class="ra-sub">' + h(day(d.from)) + ' to ' + h(day(d.to)) + (d.so_far ? ', so far' : '') + '. ' + d.jobs + (d.jobs === 1 ? ' job, ' : ' jobs, ') + d.open_jobs + ' open. Only for you, not for the client.</div>'
      + '<div class="ra-sec">CVs</div>' + facts([fact(p.shared, 'CVs shared'), fact(avg(d.feedback_days), 'Average until feedback', cases(d.feedback_days, 'answer')), fact(w.cvs, 'Waiting for feedback today', w.oldest_days == null ? '' : 'oldest ' + w.oldest_days + (w.oldest_days === 1 ? ' day' : ' days'))])
      + '<div class="ra-sec">Results</div>' + facts([fact(p.shortlisted, 'Shortlisted'), fact(p.rejected, 'Rejected by the client'), fact(p.selected, 'Selected', 'offered, placed or joined'), fact(p.offers_accepted, 'Offers accepted'), fact(p.joined, 'Joined'), fact(p.dropped_after_offer, 'Dropped out after the offer')].concat(p.left_after_joining ? [fact(p.left_after_joining, 'Left after joining')] : []))
      + (p.rejected ? rows('Main reasons for rejection', d.reject_reasons, 0, function (r) { return h(r.reason) + ': <b>' + r.people + '</b>'; }, 'No reason was written.') + (d.few_rejections ? '<div class="ra-sub">Fewer than 5 rejections: not enough data for a pattern.</div>' : '') : '')
      + '<div class="ra-sec">Money</div>' + facts([fact(rupees(m.billed), 'Billed, without GST', m.invoices + (m.invoices === 1 ? ' invoice' : ' invoices')), fact(rupees(m.received), 'Received'), fact(avg(m.payment_days), 'Average until payment', 'all paid invoices so far: ' + m.payment_days.cases)])
      + rows('Good to know', d.notes, 0, h, '');
  }
  function callNote(d) {
    var t = d.total;
    return '<div class="ra-h">Call with ' + h(d.client) + '</div><div class="ra-sub">' + h(day(d.as_of)) + '. Only for you, not for the client.</div>'
      + '<div class="ra-sec">Ask</div>' + (d.questions.length ? '<ol style="margin:4px 0 0;padding-left:20px">' + d.questions.map(function (q) { return '<li class="ra-res" style="overflow-wrap:anywhere">' + h(q) + '</li>'; }).join('') + '</ol>' : '<div class="ra-sub">Nothing is open.</div>')
      + rows('Open jobs', d.jobs, t.jobs, function (j) { return '<b>' + h(j.role) + '</b>' + (j.location ? ', ' + h(j.location) : '') + (j.days_without_movement != null ? '. Last movement ' + j.days_without_movement + (j.days_without_movement === 1 ? ' day' : ' days') + ' ago' : '') + (j.contact ? '. Contact: ' + h(j.contact) : '. ' + tag('No contact on the job')); }, 'No open jobs.')
      + rows('CVs waiting for feedback', d.waiting, t.waiting, function (w) { return '<b>' + h(w.name) + '</b>, ' + h(w.job) + ', shared ' + h(day(w.shared)) + ' (' + w.days_waiting + (w.days_waiting === 1 ? ' day' : ' days') + ')'; }, 'None.')
      + rows('Interviews without a result', d.interviews_without_result, t.interviews_without_result, function (i) { return '<b>' + h(i.name) + '</b>, ' + h(i.job) + (i.round ? ', ' + h(i.round) : '') + ', ' + h(day(i.at)); }, 'None.')
      + rows('What we have to do or promised', d.open_tasks, t.open_tasks, function (x) { return h(x.what) + (x.due ? ', due ' + h(day(x.due)) : '') + ' ' + (x.late ? tag('late', 'warn') : '') + (x.from === 'CRM' ? tag('CRM') : ''); }, 'No open tasks or follow-ups.')
      + (d.written_notes.length ? rows('Notes of the team', d.written_notes, 0, function (x) { return h(x.what) + ' <span class="ra-sub">' + h(day(x.date)) + '</span>'; }, '') : '')
      + rows('Client limits: whom the client does not take', d.limits, 0, h, 'No limits saved.');
  }
  async function drawClients(page, st) {
    var got = await Promise.all([req('GET', '/ma/client-report'), req('GET', '/ma/points?view=waiting')]), d = got[0], w = got[1] || {};
    if (!d || !d.ok) { page.innerHTML = '<div class="ra-err">' + h((d && d.error) || 'Could not load this. Please try again.') + '</div>'; return; }
    var months = monthList(d.month);
    page.innerHTML = tabs('clients', { waiting: w.waiting, todo: w.todo }, w.last_read) + '<div class="ra-card">' + (d.clients.length ? '<form class="ra-form" style="grid-template-columns:repeat(auto-fit,minmax(180px,1fr));margin-top:0">'
      + fld('Client', '<select data-k="client" ' + FULL + '>' + opts([['', 'Choose a client']].concat(d.clients.map(function (c) { return [c, c]; })), '') + '</select>') + fld('Month of the report', '<select data-k="month" ' + FULL + '>' + opts(months, d.month) + '</select>')
      + '<div class="ra-btns" style="grid-column:1/-1">' + btn('report', 'Report card', true) + btn('note', 'Note before a call') + '</div></form>' : '<div class="ra-sub">No clients yet.</div>') + '<div class="ra-err" data-top role="alert"></div><div data-out aria-live="polite"></div></div>';
    var f = page.querySelector('form'), run = 0; if (f) f.onsubmit = function (e) { e.preventDefault(); };
    page.onclick = async function (e) {
      var b = e.target.closest('[data-m]'); if (!b) return;
      var a = b.getAttribute('data-m');
      if (a === 'view') return draw(page, { view: b.getAttribute('data-v') });
      if (a !== 'report' && a !== 'note') return;
      var c = f.querySelector('[data-k=client]').value, err = page.querySelector('[data-top]'), out = page.querySelector('[data-out]'), mine = ++run;
      err.textContent = c ? '' : 'Choose a client first.'; if (!c) return;
      out.innerHTML = '<div class="ra-sub">Loading…</div>';
      var r = await req('GET', a === 'report' ? '/ma/client-report?client=' + encodeURIComponent(c) + '&month=' + f.querySelector('[data-k=month]').value : '/ma/call-note?client=' + encodeURIComponent(c));
      if (mine !== run) return;
      if (!r || !r.ok) { out.innerHTML = ''; err.textContent = (r && r.error) || 'Could not load this. Please try again.'; return; }
      out.innerHTML = '<div style="margin-top:14px">' + (a === 'report' ? reportCard(r) : callNote(r)) + '</div>';
    };
  }

  // ── Missing data ──────────────────────────────────────────────────────────
  var MISS = {
    joining: ['No joining date', 'Everyone at Offer has a joining date.', 'People at Offer without a joining date. Open the profile, or use the tab Joining, and set it.'],
    contacts: ['No client contact', 'Every active job has a client contact.', 'Active jobs without a client contact. Open the job and choose the contact.'],
    interviews: ['No interview result', 'Every past interview has a result.', 'Interviews that are over and have no result. Open the profile and write the result.'],
    reasons: ['No reason written', 'Every rejection of the last 6 months has a reason.', 'Rejected, not suitable or not interested in the last 6 months, without a written reason.']
  };
  function missRow(k, x) {
    var to = '#mandate/' + x.mandate_id + (x.candidate_id ? '/profiles/' + x.candidate_id : '/setup');
    return '<div class="ra-s" style="overflow-wrap:anywhere"><div class="ra-line"><b>' + h(x.name || x.job) + '</b></div>'
      + (x.name ? '<div class="ra-sub">' + h(x.job) + '</div>' : '') + (x.why ? '<div class="ra-res">' + h(x.why.charAt(0).toUpperCase() + x.why.slice(1)) + '.</div>' : '')
      + (k === 'interviews' ? '<div class="ra-res">' + (x.round ? h(x.round) + ', ' : '') + h(day(x.at)) + '</div>' : x.stage ? '<div class="ra-res">' + h(x.stage) + ' since ' + h(day(x.since)) + '</div>' : '')
      + (x.mandate_id ? '<div class="ra-btns"><a class="btn btn-o" target="_blank" rel="noopener" href="' + to + '">' + (x.candidate_id ? 'Open profile' : 'Open job') + '</a></div>' : '') + '</div>';
  }
  async function drawMissing(page, st) {
    var got = await Promise.all([req('GET', '/ma/missing?view=' + st.show + '&offset=' + (st.offset || 0)), req('GET', '/ma/points?view=waiting')]), d = got[0], w = got[1] || {}, m = MISS[st.show];
    if (!d || !d.ok) { page.innerHTML = '<div class="ra-err">' + h((d && d.error) || 'Could not load this. Please try again.') + '</div>'; return; }
    page.innerHTML = tabs('missing', { waiting: w.waiting, todo: w.todo }, w.last_read) + '<div class="ra-card"><div class="ra-btns" style="margin:0">' + Object.keys(MISS).map(function (k) {
      return '<button class="btn ' + (k === st.show ? 'btn-g' : 'btn-o') + '" aria-pressed="' + (k === st.show) + '" data-m="show" data-v="' + k + '">' + MISS[k][0] + ' (' + d.counts[k] + ')</button>';
    }).join('') + '</div><div class="ra-sub" style="padding:10px 0">' + (d.total ? m[2] + (st.show === 'reasons' ? ' <a href="#reasons">Write them on the page Missing reasons</a>.' : '') : m[1]) + '</div>' + d.rows.map(function (x) { return missRow(st.show, x); }).join('')
      + (d.total > 25 ? '<div class="ra-btns"><button class="btn btn-o" data-m="prev"' + (st.offset ? '' : ' disabled') + '>Previous</button><button class="btn btn-o" data-m="next"' + (d.next_offset ? '' : ' disabled') + '>Next</button></div>' : '') + '</div>';
    page.onclick = function (e) {
      var b = e.target.closest('[data-m]'); if (!b) return;
      var a = b.getAttribute('data-m');
      if (a === 'view') return draw(page, { view: b.getAttribute('data-v') });
      if (a === 'show') return drawMissing(page, { show: b.getAttribute('data-v') });
      if (a === 'prev' || a === 'next') return drawMissing(page, { show: st.show, offset: Math.max(0, (st.offset || 0) + (a === 'next' ? 25 : -25)) });
    };
  }

  // ── Report card of the agent ──────────────────────────────────────────────
  async function drawCard(page, month) {
    var got = await Promise.all([req('GET', '/ma/report-card' + (month ? '?month=' + month : '')), req('GET', '/ma/client-report'), req('GET', '/ma/points?view=waiting')]), d = got[0], now = got[1], w = got[2] || {};
    if (!d || !d.ok || !now || !now.ok) { page.innerHTML = '<div class="ra-err">' + h((d && d.error) || 'Could not load this. Please try again.') + '</div>'; return; }
    var t = d.total, pc = function (x) { return typeof x.yes_percent === 'number' ? x.yes_percent + '%' : 'not enough data'; };
    page.innerHTML = tabs('card', { waiting: w.waiting, todo: w.todo }, w.last_read) + '<div class="ra-card"><form class="ra-form" style="grid-template-columns:repeat(auto-fit,minmax(180px,1fr));margin-top:0">' + fld('Month of the report', '<select data-k="month" ' + FULL + '>' + opts(monthList(now.month), month || now.month) + '</select>') + '</form>'
      + '<div class="ra-sub" style="margin-top:12px">' + h(day(d.from)) + ' to ' + h(day(d.to)) + (d.so_far ? ', so far' : '') + '. The agent read the ATS and the e-mails on ' + d.days_read + (d.days_read === 1 ? ' day' : ' days') + '.</div>'
      + facts([fact(t.raised, 'Points raised'), fact(t.yes, 'You said yes', d.yes_still_to_do ? d.yes_still_to_do + ' still to do' : ''), fact(t.no, 'You said no'), fact(t.undone, 'Changes undone'), fact(t.waiting + t.later, 'No answer yet', t.later ? t.later + ' for later' : ''), fact(t.out_of_date, 'Out of date', 'changed before your answer')])
      + (t.raised ? '<div class="ra-res" style="margin-top:10px">Yes, of all answers: <b>' + pc(t) + '</b></div>' : '')
      + rows('By type', d.by_type, 0, function (x) { return '<b>' + h(x.type) + '</b>: ' + x.raised + ' raised, ' + x.yes + ' yes, ' + x.no + ' no' + (x.undone ? ', ' + x.undone + ' undone' : ''); }, 'No points in this month.')
      + (d.undone.length ? rows('Undone', d.undone, t.undone, function (x) { return '<b>' + h(x.number) + '</b> ' + h(x.text) + ' <span class="ra-sub">' + h(day(x.undone_on)) + '</span>'; }, '') : '')
      + rows('Good to know', d.notes, 0, h, '') + '</div>';
    var f = page.querySelector('form'); f.onsubmit = function (e) { e.preventDefault(); };
    f.querySelector('select').onchange = function () { drawCard(page, this.value); };
    page.onclick = function (e) { var b = e.target.closest('[data-m=view]'); if (b) draw(page, { view: b.getAttribute('data-v') }); };
  }

  // a team member: only the calls assigned to them
  async function drawMine(page, offset, say) {
    var d = await req('GET', '/joining-calls?offset=' + (offset || 0));
    page.innerHTML = '<h2 style="font-size:19px;margin:0;color:#101828">Joining calls</h2><div class="ra-sub">People who accepted an offer. Ask about the resignation, the joining date and other offers.</div><div class="ra-card">'
      + (!d || !d.ok ? '<div class="ra-err">' + h((d && d.error) || 'Could not load this. Please try again.') + '</div>'
        : '<div class="ra-sub" role="status">' + h(say || '') + '</div>' + (d.calls.map(function (c) {
          return '<div class="ra-s" data-id="' + c.call_id + '" style="overflow-wrap:anywhere"><div class="ra-line"><b>' + h(c.name) + '</b>' + (LATE[c.status] ? tag(c.status, 'warn') : '') + '</div><div class="ra-sub">' + h(c.job) + (c.phone ? '. <a href="tel:' + h(c.phone.replace(/[^\d+]/g, '')) + '">' + h(c.phone) + '</a>' : '') + '</div>'
            + '<div class="ra-res">Call on ' + h(day(c.date)) + ' (' + h(c.why.toLowerCase()) + '). ' + (c.joined ? 'Joined on ' : 'Joining ') + (c.joining_date ? h(day(c.joining_date)) : 'date not saved') + '</div><div class="ra-btns">' + btn('result', 'Save the result', !!LATE[c.status]) + '</div><div data-slot></div></div>'; }).join('') || '<div class="ra-sub" style="padding:10px 0">No joining calls for you.</div>')
        + (d.total > 25 ? '<div class="ra-btns">' + (offset ? btn('prev', 'Previous') : '') + (d.next_offset ? btn('next', 'Next') : '') + '</div>' : '')) + '</div>';
    page.onclick = function (e) {
      var b = e.target.closest('[data-m]'); if (!b) return;
      var a = b.getAttribute('data-m'), el = b.closest('[data-id]'), slot = el && el.querySelector('[data-slot]');
      if (a === 'prev' || a === 'next') return drawMine(page, Math.max(0, (offset || 0) + (a === 'next' ? 25 : -25)));
      if (a === 'close') { slot.innerHTML = ''; return; }
      var c0 = d.calls.filter(function (c) { return c.call_id === +el.getAttribute('data-id'); })[0];
      slot.innerHTML = resultForm(c0, c0.joined);
      wire(slot, '/joining-calls/', function (r) { drawMine(page, offset, 'Saved.' + (r.note ? ' ' + r.note : '')); });
    };
  }
  function isAdmin() { var u = typeof S !== 'undefined' && S && S.currentUser; return !!(u && (u.is_company_admin || u.role === 'admin')); }
  // the sidebar entry of a team member shows only when they have such calls
  (function wait(n) {
    var u = typeof S !== 'undefined' && S && S.currentUser;
    if (!u) { if (n < 40) setTimeout(function () { wait(n + 1); }, 500); return; }
    if (isAdmin() || u.role === 'freelancer_sourcer') return;
    req('GET', '/joining-calls').then(function (d) { var a = document.getElementById('sb-joining'); if (a && d && d.ok && d.total) a.style.display = ''; }).catch(function () {});
  })(0);

  async function draw(page, st) {
    if (st.view === 'limits') return drawLimits(page);
    if (st.view === 'clients') return drawClients(page, {});
    if (st.view === 'missing') return drawMissing(page, { show: 'joining' });
    if (st.view === 'card') return drawCard(page, '');
    if (st.view === 'money') return drawMoney(page, { show: 'invoice' });
    if (st.view === 'joining') return drawJoining(page, { show: 'all' });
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
    var admin = isAdmin(), sb = document.getElementById(admin ? 'sb-ma' : 'sb-joining'); if (sb) sb.className = admin ? 'sb-gear rs-hide active' : 'sb-gear active';
    if (typeof S !== 'undefined' && S) S.settingsOpen = false;
    v.innerHTML = '<div style="flex:1;overflow:auto;padding:18px"><div style="max-width:1100px;margin:0 auto" data-in><div class="ra-sub">Loading&hellip;</div></div></div>';
    if (typeof writeHash === 'function') writeHash();
    if (!admin) return drawMine(v.querySelector('[data-in]'));
    await draw(v.querySelector('[data-in]'), { view: 'waiting' });
  }
  window.MADesk = { open: open };
})();
