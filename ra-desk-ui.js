/*
 * RA tab of a job and the RA Desk page (Research Agent, Wave 3A). Company admins only.
 * Server: modules/ra_desk.py, ra_notes.py, ra_coverage.py, ra_report.py, ra_pack.py, ra_suggest.py. Look and helpers: ra-ui.js.
 *   RADesk.mountJob(el, mandate)   the RA tab
 *   RADesk.open()                  sidebar, RA Desk (#ra)
 */
(function () {
  'use strict';
  var h, when;
  var GROUPS = [['target', 'Target companies'], ['ok', 'Acceptable companies'], ['avoid', 'Companies to avoid'], ['doubtful', 'Doubtful companies']];
  var IN = { target: 'Target', ok: 'Acceptable', avoid: 'Avoid' };
  var KINDS = [['company', 'Companies'], ['title', 'Titles'], ['product', 'Products and brands'], ['city', 'Cities'], ['past_employer', 'Past employers'], ['wide', 'Wide searches']];
  var CSS = '.rd-text{white-space:pre-wrap;overflow-wrap:anywhere;line-height:1.55;margin:4px 0}.rd-f{margin-top:12px}.rd-f>b{color:#101828}'
    + '.rd-list{margin:4px 0 0;padding-left:18px;line-height:1.6;overflow-wrap:anywhere}.rd-page{flex:1;overflow:auto;padding:18px}.rd-in{max-width:1100px;margin:0 auto}'
    + '.rd-in h2{font-size:19px;margin:0;color:#101828}.ra-card label.rd-check{display:flex;gap:8px;align-items:flex-start;padding:7px 0;border-top:1px solid #f2f4f7;overflow-wrap:anywhere}'
    + '.rd-card-msg:empty{display:none}.ra-card input[type=checkbox]{width:auto;margin-top:2px}.ra-card details>summary{cursor:pointer;margin-top:10px;color:#475467}'
    + '.rd-job{color:#101828;font-weight:600;text-decoration:none}.rd-job:hover{text-decoration:underline}';

  function ready() {
    if (!window.RASearch || !RASearch.admin()) return false;
    h = RASearch.esc; when = RASearch.when; RASearch.css();
    if (!document.getElementById('rd-css')) { var s = document.createElement('style'); s.id = 'rd-css'; s.textContent = CSS; document.head.appendChild(s); }
    return true;
  }
  function err(r) { return (r && r.error) || 'Could not save. Please try again.'; }
  function card(host, title) {
    var b = document.createElement('div'); b.className = 'ra-card';
    b.innerHTML = '<div class="ra-h">' + title + '</div><div class="ra-sub">Loading&hellip;</div>';
    host.appendChild(b); return b;
  }
  function failed(box, title, r) { box.innerHTML = '<div class="ra-h">' + title + '</div><div class="ra-err">' + h((r && r.error) || 'Could not load this. Please try again.') + '</div>'; }
  function who(x) { return (x.by ? h(x.by) + (x.via === 'claude' ? ' through Claude' : x.via === 'memory' ? ', copied from Memory' : '') + ', ' : '') + h(when(x.at || x.created_at)); }

  // ── research note ─────────────────────────────────────────────────────────
  function noteHtml(b) {
    var out = '';
    function f(t, x) { if (x) out += '<div class="rd-f"><b>' + t + '</b>' + x + '</div>'; }
    function text(t) { return t ? '<div class="rd-text">' + h(t) + '</div>' : ''; }
    f('Job understanding', text(b.understanding));
    f('Answers from the admin', b.answers.map(function (a) { return '<div class="rd-text">' + h(a.question) + (a.answer ? '<br><b>' + h(a.answer) + '</b>' : '<br><span class="ra-tag warn">No answer yet</span>') + '</div>'; }).join(''));
    GROUPS.forEach(function (g) {
      var l = b.companies[g[0]];
      f(g[1] + ' (' + l.length + ')', l.length ? '<ul class="rd-list">' + l.map(function (c) {
        return '<li><b>' + h(c.name) + '</b>' + (c.proof ? ': ' + h(c.proof) : ' <span class="ra-tag warn">No proof given</span>') + '</li>'; }).join('') + '</ul>' : '');
    });
    f('Titles', text(b.titles.join(', '))); f('Keywords', text(b.keywords.join(', ')));
    f('What worked', text(b.worked)); f('What did not work', text(b.not_worked));
    return out;
  }
  function flat(s) { return String(s || '').replace(/\s*\n\s*/g, ' '); }
  function noteForm(b) {
    b = b || { answers: [], companies: { target: [], ok: [], avoid: [], doubtful: [] }, titles: [], keywords: [] };
    function area(name, label, v, hint) { return '<label>' + label + '<textarea name="' + name + '"' + (hint ? ' placeholder="' + h(hint) + '"' : '') + '>' + h(v || '') + '</textarea></label>'; }
    function pairs(l, x, y) { return l.map(function (r) { return r[x] + (r[y] ? ' | ' + flat(r[y]) : ''); }).join('\n'); }
    return '<form class="ra-form">' + area('understanding', 'Job understanding', b.understanding)
      + area('answers', 'Answers from the admin, one per line: question | answer', pairs(b.answers, 'question', 'answer'))
      + GROUPS.map(function (g) { return area(g[0], g[1] + ', one per line: name | proof', pairs(b.companies[g[0]], 'name', 'proof'), 'Demo Switchgear | makes ACB and MCCB, own website'); }).join('')
      + area('titles', 'Titles, one per line', b.titles.join('\n')) + area('keywords', 'Keywords, one per line', b.keywords.join('\n'))
      + area('worked', 'What worked', b.worked) + area('not_worked', 'What did not work', b.not_worked)
      + '<div class="ra-btns"><button class="btn btn-g" type="submit">Save draft</button><button class="btn btn-o" type="button" data-n="cancel">Cancel</button><span class="ra-err" role="alert"></span></div></form>';
  }
  function readForm(f) {
    function lines(k) { return f.elements[k].value.split('\n').map(function (x) { return x.trim(); }).filter(Boolean); }
    function pairs(k, x, y) { return lines(k).map(function (l) { var i = l.indexOf('|'), o = {}; o[x] = (i < 0 ? l : l.slice(0, i)).trim(); o[y] = i < 0 ? '' : l.slice(i + 1).trim(); return o; }); }
    var c = {}; GROUPS.forEach(function (g) { c[g[0]] = pairs(g[0], 'name', 'proof'); });
    return { understanding: f.elements.understanding.value, answers: pairs('answers', 'question', 'answer'), companies: c, titles: lines('titles'), keywords: lines('keywords'),
      worked: f.elements.worked.value, not_worked: f.elements.not_worked.value };
  }

  async function drawNote(box, mid, say, changed) {
    var d = await req('GET', '/ra/mandate/' + mid + '/note');
    if (!d || !d.ok) return failed(box, 'Research note', d);
    var a = d.approved, dr = d.draft, last = dr || a;
    box.innerHTML = '<div class="ra-top"><div><div class="ra-h">Research note</div><div class="ra-sub">'
      + (a ? 'Version ' + a.version + ' is approved (' + h(a.decided_by || '-') + ', ' + h(when(a.decided_at)) + ').' : 'No approved note yet.') + '</div></div>'
      + '<div class="ra-btns" style="margin:0">' + (a ? '<button class="btn btn-o" data-n="compare">Send companies to Job Breakdown</button>' : '')
      + '<button class="btn btn-o" data-n="edit">' + (dr ? 'Edit draft' : a ? 'Edit' : 'Write note') + '</button></div></div>'
      + '<div class="ra-res rd-card-msg" data-msg role="status">' + h(say || '') + '</div><div data-slot></div>'
      + (dr ? '<div class="ra-s"><div class="ra-line"><span class="ra-tag warn">Draft, version ' + dr.version + '</span><span class="ra-sub" style="margin:0">' + who(dr) + '</span></div>' + noteHtml(dr.note)
        + '<div class="ra-btns"><button class="btn btn-g" data-n="approve">Approve</button><button class="btn btn-o" data-n="reject">Reject</button></div></div>' : '')
      + (a ? (dr ? '<details><summary>Approved note, version ' + a.version + '</summary>' + noteHtml(a.note) + '</details>' : noteHtml(a.note)) : '')
      + (d.versions.length > 1 ? '<details><summary>All versions (' + d.versions.length + ')</summary>' + d.versions.map(function (v) {
        return '<div class="ra-a"><div>Version ' + v.version + ' <span class="ra-tag">' + h(v.status) + '</span> <span class="ra-sub">' + who(v) + '</span><div data-old="' + v.id + '"></div></div><button class="btn btn-o" data-n="old" data-id="' + v.id + '">Show</button></div>';
      }).join('') + '</details>' : '');
    var msg = box.querySelector('[data-msg]'), slot = box.querySelector('[data-slot]');
    function fail(r) { msg.className = 'ra-err'; msg.textContent = err(r); msg.scrollIntoView({ block: 'nearest' }); }
    box.onclick = async function (e) {
      var b = e.target.closest('[data-n]'); if (!b) return;
      var k = b.getAttribute('data-n'), r;
      if (k === 'cancel') slot.innerHTML = '';
      else if (k === 'edit') {
        slot.innerHTML = noteForm(last && last.note);
        var f = slot.querySelector('form'); f.elements.understanding.focus();
        f.onsubmit = async function (ev) {
          ev.preventDefault(); var s = f.querySelector('[type=submit]'); s.disabled = true;
          var x = await req('POST', '/ra/mandate/' + mid + '/note', { based_on: last ? last.version : 0, note: readForm(f) });
          if (x && x.ok) return drawNote(box, mid, 'Draft saved. It is used after you approve it.', changed);
          s.disabled = false; f.querySelector('.ra-err').textContent = err(x);
        };
      } else if (k === 'approve' || k === 'reject') {
        b.disabled = true; r = await req('POST', '/ra/notes/' + dr.id + '/' + k, {});
        if (!r || !r.ok) { b.disabled = false; return fail(r); }
        await drawNote(box, mid, k === 'approve' ? 'Approved.' + (r.added_to_coverage ? ' ' + r.added_to_coverage + ' items were added to the coverage sheet.' : '') : 'Rejected. It stays under all versions.', changed);
        if (changed) changed();
      } else if (k === 'old') {
        var o = box.querySelector('[data-old="' + b.getAttribute('data-id') + '"]');
        if (o.innerHTML) { o.innerHTML = ''; b.textContent = 'Show'; return; }
        r = await req('GET', '/ra/notes/' + b.getAttribute('data-id'));
        if (!r || !r.ok) return fail(r);
        o.innerHTML = noteHtml(r.note); b.textContent = 'Hide';
      } else if (k === 'compare') {
        r = await req('GET', '/ra/notes/' + a.id + '/breakdown');
        if (!r || !r.ok) return fail(r);
        if (!r.changes.length) { slot.innerHTML = '<div class="ra-form">The Job Breakdown already has the same companies.</div>'; return; }
        slot.innerHTML = '<form class="ra-form"><b>What changes in the Job Breakdown</b>'
          + (r.edited ? '<div class="ra-tag warn">This breakdown was edited by hand' + (r.edited_by ? ' by ' + h(r.edited_by) : '') + ', ' + h(when(r.edited_at)) + '. Only what you tick is changed.</div>' : '')
          + '<div>' + r.changes.map(function (c, i) {
            return '<label class="rd-check" style="font-size:13px"><input type="checkbox" data-i="' + i + '"' + (c.kind === 'add' ? ' checked' : '') + '><span><b>' + h(c.name) + '</b>: '
              + (c.kind === 'add' ? 'add to ' + IN[c.to] : c.kind === 'move' ? 'move from ' + IN[c.from] + ' to ' + IN[c.to] : 'remove from ' + IN[c.from] + ' (not in this list in the note)')
              + (c.proof ? '<span class="ra-sub"> ' + h(c.proof) + '</span>' : '') + '</span></label>'; }).join('') + '</div>'
          + '<div class="ra-sub">The same in both: ' + r.same + '.</div>'
          + '<div class="ra-btns"><button class="btn btn-g" type="submit">Change the Job Breakdown</button><button class="btn btn-o" type="button" data-n="cancel">Cancel</button><span class="ra-err" role="alert"></span></div></form>';
        slot.querySelector('form').onsubmit = async function (ev) {
          ev.preventDefault();
          var pick = [].slice.call(slot.querySelectorAll('[data-i]:checked')).map(function (x) { var c = r.changes[+x.getAttribute('data-i')]; return { name: c.name, to: c.to }; });
          var x = await req('POST', '/ra/notes/' + a.id + '/breakdown', { base: r.base, changes: pick });
          if (x && x.ok) return drawNote(box, mid, x.changed + ' changes saved in the Job Breakdown.', changed);
          slot.querySelector('.ra-err').textContent = err(x);
        };
      }
    };
  }

  // ── coverage sheet ────────────────────────────────────────────────────────
  // where: {mandate_id} on the RA tab, {family: name} on the desk
  async function drawCoverage(box, where, st) {
    st = st || { kind: '', open: false, offset: 0 };
    var q = where.family ? 'family=' + encodeURIComponent(where.family) : 'mandate_id=' + where.mandate_id;
    var d = await req('GET', '/ra/coverage?' + q + '&kind=' + st.kind + '&open=' + (st.open ? 1 : 0) + '&offset=' + st.offset);
    if (!d || !d.ok) return failed(box, 'Coverage', d);
    box.innerHTML = '<div class="ra-h">Coverage: ' + h(d.family) + '</div><div class="ra-sub">' + h(d.note) + '</div>'
      + '<div class="ra-line" style="margin-top:10px">' + KINDS.map(function (k) { var s = d.summary[k[0]]; return '<span class="ra-tag">' + k[1] + ': ' + s.tried + ' of ' + s.listed + ' tried</span>'; }).join('') + '</div>'
      + '<div class="ra-btns"><select data-kind aria-label="Show"><option value="">Everything</option>' + KINDS.map(function (k) { return '<option value="' + k[0] + '"' + (k[0] === st.kind ? ' selected' : '') + '>' + k[1] + '</option>'; }).join('') + '</select>'
      + '<label class="ra-line"><input type="checkbox" data-open' + (st.open ? ' checked' : '') + '> Not tried only</label></div>'
      + '<form class="ra-btns" data-add><select name="kind" aria-label="Type">' + KINDS.map(function (k) { return '<option value="' + k[0] + '"' + (k[0] === st.kind ? ' selected' : '') + '>' + k[1] + '</option>'; }).join('') + '</select>'
      + '<input name="name" style="flex:1 1 200px" aria-label="Name" placeholder="Name"><button class="btn btn-g" type="submit">Add</button></form><div class="ra-err" data-msg role="alert">' + h(st.say || '') + '</div>'
      + (d.items.map(function (i) {
        return '<div class="ra-a" data-id="' + i.id + '"><div style="flex:1 1 240px;min-width:0;overflow-wrap:anywhere"><span class="ra-tag ' + (i.tried ? 'on' : 'warn') + '">' + (i.tried ? 'Tried' : 'Not tried') + '</span> <b>' + h(i.name) + '</b>'
          + (st.kind ? '' : ' <span class="ra-sub">' + h(d.summary[i.kind].label) + '</span>') + (i.note ? '<div class="ra-sub">' + h(i.note) + '</div>' : '')
          + (i.strings.length ? '<div class="ra-sub">' + i.strings.map(function (s) { return h(s.number) + (s.run ? '' : ' (not run yet)') + (s.linked ? ' <button class="btn btn-o" style="font-size:11px;padding:1px 7px" data-unlink="' + s.id + '" aria-label="Unlink ' + h(s.number) + '">Unlink</button>' : ''); }).join(', ') + '</div>' : '') + '</div>'
          + '<div class="ra-btns" style="margin:0">' + (d.strings.length ? '<select data-link aria-label="Link a string"><option value="">Link a string</option>' + d.strings.map(function (s) { return '<option value="' + h(s.number) + '">' + h(s.number) + '</option>'; }).join('') + '</select>' : '')
          + '<button class="btn btn-o" data-hide>Remove</button></div></div>';
      }).join('') || '<div class="ra-sub" style="padding:10px 0">Nothing here yet.</div>')
      + (d.total > 50 ? '<div class="ra-btns"><button class="btn btn-o" data-pg="-50"' + (st.offset ? '' : ' disabled') + '>Previous</button><span>' + (st.offset + 1) + ' to ' + Math.min(st.offset + 50, d.total) + ' of ' + d.total + '</span><button class="btn btn-o" data-pg="50"' + (d.next_offset ? '' : ' disabled') + '>Next</button></div>' : '');
    function go(x) { return drawCoverage(box, where, Object.assign({}, st, { say: '' }, x)); }
    async function save(method, path, body) {
      var r = await req(method, path, body);
      var bad = !r || !r.ok ? err(r) : r.refused && r.refused.length ? 'Not saved: ' + r.refused[0].why + '.' : '';
      return go({ say: bad || (r.already_there && !r.linked ? 'This is on the sheet already.' : '') });
    }
    function item(el) { var id = +el.closest('[data-id]').getAttribute('data-id'); return d.items.filter(function (i) { return i.id === id; })[0]; }
    box.querySelector('[data-kind]').onchange = function () { go({ kind: this.value, offset: 0 }); };
    box.querySelector('[data-open]').onchange = function () { go({ open: this.checked, offset: 0 }); };
    box.querySelector('[data-add]').onsubmit = function (e) {
      e.preventDefault(); save('POST', '/ra/coverage', { family: d.family, items: [{ kind: this.elements.kind.value, name: this.elements.name.value }] });
    };
    box.querySelectorAll('[data-link]').forEach(function (s) { s.onchange = function () { var i = item(s); if (s.value) save('POST', '/ra/coverage', { family: d.family, items: [{ kind: i.kind, name: i.name, string: s.value }] }); }; });
    box.onclick = function (e) {
      var b = e.target.closest('button'); if (!b) return;
      if (b.hasAttribute('data-pg')) go({ offset: Math.max(0, st.offset + +b.getAttribute('data-pg')) });
      else if (b.hasAttribute('data-hide')) save('PUT', '/ra/coverage/' + item(b).id, { hidden: true });
      else if (b.hasAttribute('data-unlink')) save('PUT', '/ra/coverage/' + item(b).id, { unlink: +b.getAttribute('data-unlink') });
    };
  }

  // ── client report ─────────────────────────────────────────────────────────
  var NUM = [['people_reviewed', 'people reviewed'], ['shortlisted', 'shortlisted'], ['submitted', 'submitted'], ['searches', 'searches'], ['companies_covered', 'companies'], ['cities_covered', 'cities']];
  async function drawReport(box, mid, st) {
    var top = '<div class="ra-top"><div><div class="ra-h">Client report</div><div class="ra-sub">One page with numbers only: no search strings, rules, notes, budget or names of people. Nothing is sent to the client.</div></div>';
    if (!st) { box.innerHTML = top + '<button class="btn btn-o" data-r="go">Prepare report</button></div>'; box.onclick = function (e) { if (e.target.closest('[data-r]')) drawReport(box, mid, { from: '', to: '', hide: [] }); }; return; }
    var q = '?from=' + st.from + '&to=' + st.to + '&hide=' + encodeURIComponent(st.hide.join('|'));
    var d = await req('GET', '/ra/mandate/' + mid + '/client-report' + q), good = d && d.ok, r = good ? d.report : null;
    box.innerHTML = top + '</div><form class="ra-btns"><label class="ra-line">From <input type="date" name="from" value="' + h(good ? r.period_from : st.from) + '"></label><label class="ra-line">To <input type="date" name="to" value="' + h(good ? r.period_to : st.to) + '"></label><button class="btn btn-o" type="submit">Update</button></form>'
      + (!good ? '<div class="ra-err" role="alert">' + h((d && d.error) || 'Could not prepare the report.') + '</div>'
        : (d.for_admin.warnings.length ? '<div class="ra-form"><b>Only for you, not on the client page</b><ul class="rd-list" style="margin:0">' + d.for_admin.warnings.map(function (w) { return '<li>' + h(w) + '</li>'; }).join('') + '</ul></div>' : '')
          + '<div class="ra-line" style="margin-top:10px">' + NUM.filter(function (k) { return k[0] in r; }).map(function (k) { return '<span class="ra-tag">' + r[k[0]].toLocaleString('en-IN') + ' ' + k[1] + '</span>'; }).join('') + '</div>'
          + (d.for_admin.companies.length ? '<div class="ra-sec">Company names on the page</div><div class="ra-sub">Untick a name to leave it out.</div><div class="ra-line" style="margin-top:6px">' + d.for_admin.companies.map(function (c, i) {
            return '<label class="ra-line"><input type="checkbox" data-c="' + i + '"' + (c.shown ? ' checked' : '') + '> ' + h(c.name) + '</label>'; }).join('') + '</div>' : '')
          + '<div class="ra-btns"><a class="btn btn-g" data-page target="_blank" rel="noopener" href="/api/ra/mandate/' + mid + '/client-report/page' + h(q) + '">Open the client page</a><span class="ra-sub">Read it before you share it.</span></div>');
    box.onclick = null;
    box.querySelector('form').onsubmit = function (e) { e.preventDefault(); drawReport(box, mid, { from: this.elements.from.value, to: this.elements.to.value, hide: st.hide }); };
    // a changed date or name: the old page must not be opened by mistake
    function stale() { var l = box.querySelector('[data-page]'); if (l) l.remove(); }
    box.querySelectorAll('input[type=date]').forEach(function (x) { x.onchange = stale; });
    box.querySelectorAll('[data-c]').forEach(function (x) { x.onchange = function () {
      stale();
      var hide = d.for_admin.companies.filter(function (c, i) { return !box.querySelector('[data-c="' + i + '"]').checked; }).map(function (c) { return c.name; });
      drawReport(box, mid, { from: st.from, to: st.to, hide: hide });
    }; });
  }

  // ── people RA suggested ───────────────────────────────────────────────────
  var SAID = { open: ['Waiting for the recruiter', 'warn'], added: ['Added to the job', 'on'], not_fit: ['Not a fit', ''], removed: ['Taken back', ''] };
  async function drawSuggested(box, mid, say) {
    var d = await req('GET', '/ra/mandate/' + mid + '/suggestions');
    if (!d || !d.ok) return failed(box, 'RA suggested', d);
    box.innerHTML = '<div class="ra-h">RA suggested</div><div class="ra-sub">People in your ATS that RA would call for this job. They stand first on Matching Candidates, where the recruiter decides. ' + d.open + ' of ' + d.limit + ' waiting.</div>'
      + '<div class="ra-err" role="alert">' + h(say || '') + '</div>'
      + (d.suggestions.map(function (s) {
        return '<div class="ra-a"><div style="flex:1 1 240px;min-width:0;overflow-wrap:anywhere"><span class="ra-tag ' + SAID[s.status][1] + '">' + SAID[s.status][0] + '</span> <b>' + h(s.name) + '</b> <span class="ra-sub">' + h([s.title, s.company].filter(Boolean).join(' at ')) + '</span>'
          + '<div>' + h(s.reason) + '</div>' + (s.decided_by ? '<div class="ra-sub">' + h(s.decided_by) + ', ' + h(when(s.decided_at)) + (s.decided_reason ? ': ' + h(s.decided_reason) : '') + '</div>' : '')
          + (s.not_seen_by.length ? '<div class="ra-tag warn" style="white-space:normal">' + h(s.not_seen_by.join(', ')) + ' cannot see this person, who is on a job that is not theirs.</div>' : '') + '</div>'
          + (s.status === 'open' ? '<button class="btn btn-o" data-take="' + s.candidate_id + '">Take back</button>' : '') + '</div>'; }).join('') || '<div class="ra-sub" style="padding:10px 0">Nobody yet.</div>');
    box.querySelectorAll('[data-take]').forEach(function (b) { b.onclick = async function () {
      b.disabled = true;
      var r = await req('POST', '/ra/mandate/' + mid + '/suggestions/remove', { candidate_id: +b.getAttribute('data-take') });
      drawSuggested(box, mid, r && r.ok ? '' : err(r));
    }; });
  }

  // ── report card and Research Pack ─────────────────────────────────────────
  function lines(title, list) { return list && list.length ? '<div class="ra-sec">' + h(title) + '</div><ul class="rd-list" style="margin:0">' + list.map(function (x) { return '<li>' + h(x) + '</li>'; }).join('') + '</ul>' : ''; }
  function drawCard(box, mid) {
    var top = '<div class="ra-top"><div><div class="ra-h">RA report card</div><div class="ra-sub">How the Research Agent did on this job.</div></div>';
    box.innerHTML = top + '<button class="btn btn-o" data-r="go">Show</button></div>';
    box.querySelector('[data-r]').onclick = async function () {
      this.disabled = true;
      var d = await req('GET', '/ra/mandate/' + mid + '/report-card');
      if (!d || !d.ok) return failed(box, 'RA report card', d);
      var tag = function (n, t) { return '<span class="ra-tag">' + n + ' ' + t + '</span>'; };
      box.innerHTML = top + '</div><div class="ra-line" style="margin-top:10px">' + tag(d.new_companies.length, 'new companies') + tag(d.strings_run, 'strings run')
        + (d.strings_run ? tag(d.open_per_string, 'Open per string') + tag(d.new_per_string, 'new people per string') : '') + tag(d.shortlisted, 'shortlisted') + tag(d.selected, 'selected') + '</div>'
        + (d.suggestions.suggested ? '<div class="ra-sub" style="margin-top:8px">People suggested: ' + d.suggestions.suggested + '. Added ' + d.suggestions.added + ', not a fit ' + d.suggestions.not_fit + ', waiting ' + d.suggestions.open + ', taken back ' + d.suggestions.removed + '.</div>' : '')
        + lines('New companies you confirmed', d.new_companies.length ? [d.new_companies.join(', ')] : [])
        + (d.strings.length ? lines('Strings', d.strings.map(function (s) { return s.number + ': ' + s.people + ' people, ' + s.open + ' Open, ' + s.new + ' new, ' + s.shortlisted + ' shortlisted, ' + s.selected + ' selected'; }))
          : '<div class="ra-sub" style="margin-top:8px">No recorded search was run for this job yet.</div>')
        + lines('Your corrections', d.corrections.map(function (c) { return c.count + ' ' + c.what; })) + '<div class="ra-sub" style="margin-top:8px">' + h(d.note) + '</div>';
    };
  }
  var PACK = [['companies', 'Companies where these people work'], ['titles', 'Titles they have'], ['outcomes', 'What became of people from these companies'], ['not_on_list', 'Seen on Naukri, not on the job\'s company list'],
    ['best_strings', 'Best strings'], ['weakest_strings', 'Weakest strings']];
  function drawPack(box, mid) {
    var top = '<div class="ra-top"><div><div class="ra-h">Research Pack</div><div class="ra-sub">What RA reads before it researches this job. Made from the ATS without AI, and without names of people.</div></div>';
    box.innerHTML = top + '<button class="btn btn-o" data-r="go">Show what RA reads</button></div>';
    box.querySelector('[data-r]').onclick = async function () {
      this.disabled = true; this.textContent = 'Counting\u2026';
      var d = await req('GET', '/ra/mandate/' + mid + '/pack');
      if (!d || !d.ok) return failed(box, 'Research Pack', d);
      var cut = Object.keys(d.left_out).length;
      box.innerHTML = top + '</div><div class="ra-line" style="margin-top:10px"><span class="ra-tag">' + h(d.job.kind_of_work) + '</span>' + (d.job.products.length ? '<span class="ra-tag">' + h(d.job.products.join(', ')) + '</span>' : '')
        + '<span class="ra-tag">' + d.people.in_ats + ' in ATS</span><span class="ra-tag">' + d.people.seen_on_naukri + ' seen on Naukri</span><span class="ra-tag">' + d.job.jobs_counted + (d.job.jobs_counted === 1 ? ' job' : ' jobs') + '</span></div>'
        + lines('What is missing', d.missing) + lines('Lessons RA follows', d.lessons) + PACK.map(function (p) { return lines(p[1], d[p[0]]); }).join('')
        + Object.keys(d.untried).map(function (k) { return lines('Not tried yet: ' + k, [d.untried[k].join(', ')]); }).join('')
        + (cut ? '<div class="ra-sub" style="margin-top:8px">The longest lists are cut to keep the pack short.</div>' : '');
    };
  }

  // ── RA tab ────────────────────────────────────────────────────────────────
  async function drawTop(box, mid, editing) {
    var d = await req('GET', '/ra/mandate/' + mid + '/overview');
    if (!d || !d.ok) return failed(box, 'Next action', d);
    var n = d.next_actions[0], s = d.active_string;
    box.innerHTML = '<div class="ra-top"><div class="ra-h">Next action</div><button class="btn btn-o" data-t="edit">Update</button></div>'
      + (editing ? '<form class="ra-form"><textarea name="t" aria-label="Next action">' + h(n ? n.text : '') + '</textarea><div class="ra-btns"><button class="btn btn-g" type="submit">Save</button><button class="btn btn-o" type="button" data-t="cancel">Cancel</button><span class="ra-err" role="alert"></span></div></form>'
        : n && n.text ? '<div class="rd-text">' + h(n.text) + '</div><div class="ra-sub">' + who(n) + '</div>' : '<div class="ra-sub">Nothing noted yet.</div>')
      + '<div class="ra-line" style="margin-top:10px"><span class="ra-tag">Family: ' + h(d.family || 'not chosen') + '</span><span class="ra-tag' + (s ? ' on' : '') + '">Active string: ' + (s ? h(s.number) + ', ' + h(s.status) : 'none') + '</span></div>'
      + (d.next_actions.length > 1 ? '<details><summary>Earlier</summary>' + d.next_actions.slice(1).map(function (x) { return '<div class="rd-text">' + h(x.text) + '</div><div class="ra-sub">' + who(x) + '</div>'; }).join('') + '</details>' : '');
    box.onclick = function (e) { var b = e.target.closest('[data-t]'); if (b) drawTop(box, mid, b.getAttribute('data-t') === 'edit'); };
    var f = box.querySelector('form');
    if (f) f.onsubmit = async function (e) {
      e.preventDefault(); var r = await req('POST', '/ra/mandate/' + mid + '/next', { text: f.elements.t.value });
      if (r && r.ok) drawTop(box, mid); else f.querySelector('.ra-err').textContent = err(r);
    };
  }
  function mountJob(el, m) {
    if (!ready()) { el.innerHTML = '<div class="ra-sub" style="padding:24px">This tab is for company admins.</div>'; return; }
    el.innerHTML = '<div class="jb-wrap"></div>';
    var w = el.firstChild, cov = document.createElement('div');
    drawTop(card(w, 'Next action'), m.id);
    drawNote(card(w, 'Research note'), m.id, '', function () { cov.innerHTML = ''; drawCoverage(card(cov, 'Coverage'), { mandate_id: m.id }); });
    RASearch.mount(m.id, w);
    if (window.SACheck) SACheck.mount(m.id, w);
    if (window.SALessons) { SALessons.mount(m.id, w); SALessons.card(m.id, w); }
    if (window.RARules) RARules.mount(m.id, w);
    w.appendChild(cov); drawCoverage(card(cov, 'Coverage'), { mandate_id: m.id });
    drawSuggested(card(w, 'RA suggested'), m.id);
    drawPack(card(w, 'Research Pack'), m.id);
    drawCard(card(w, 'RA report card'), m.id);
    drawReport(card(w, 'Client report'), m.id);
  }

  // ── RA Desk ───────────────────────────────────────────────────────────────
  function jobLink(id, text) { return '<a class="rd-job" href="#mandate/' + id + '/ra" data-job="' + id + '">' + h(text) + '</a>'; }
  function waitHtml(w, i) {
    var x = w.kind === 'note' ? '<details><summary>Read the note</summary>' + noteHtml(w.note) + '</details>'
      : (w.old_text ? '<div class="ra-res">Now: <s>' + h(w.old_text) + '</s></div>' : '')
        + (w.kind === 'string' ? '<div class="ra-text" tabindex="0">' + h(w.text) + '</div>' : '<div class="ra-res" style="overflow-wrap:anywhere"><b>' + h(w.text) + '</b></div>')
        + (w.filters ? '<div class="ra-sub">Filters: ' + h(w.filters) + '</div>' : '') + (w.reason ? '<div class="ra-sub">Reason: ' + h(w.reason) + '</div>' : '');
    return '<div class="ra-s" data-w="' + i + '"><div class="ra-line"><span class="ra-tag warn">' + h(w.title) + '</span>' + (w.mandate_id ? jobLink(w.mandate_id, w.job) : '<b>' + h(w.job) + '</b>') + '</div>' + x
      + '<div class="ra-sub">' + who(w) + '</div><div class="ra-btns"><button class="btn btn-g" data-d="approve">Approve</button>'
      + '<button class="btn btn-o" data-d="reject">Reject</button><span class="ra-err" role="alert"></span></div></div>';
  }
  async function drawDesk(page, st) {
    st = st || { q: '', offset: 0 };
    var d = await req('GET', '/ra/desk?offset=' + st.offset + '&q=' + encodeURIComponent(st.q));
    if (!d || !d.ok) return failed(page, 'RA Desk', d);
    page.innerHTML = '<h2>RA Desk</h2><div class="ra-sub">Research Agent: what waits for you, all positions and the family sheets.</div>'
      + (d.memory_notes ? '<div class="ra-card" data-mem><div class="ra-top"><div><div class="ra-h">Old RA notes in Memory: ' + d.memory_notes + '</div><div class="ra-sub">They can be copied to the RA tab of their job. The originals stay in Memory.</div></div><button class="btn btn-o" data-d="memory">Show what will be copied</button></div></div>' : '')
      + '<div class="ra-card"><div class="ra-h">Waiting for your approval (' + d.waiting.length + ')</div>' + (d.waiting.map(waitHtml).join('') || '<div class="ra-sub">Nothing is waiting.</div>') + '</div><div data-sa></div>'
      + '<div class="ra-card"><div class="ra-top"><div class="ra-h">Active positions (' + d.total + ')</div><form data-q class="ra-btns" style="margin:0"><input name="q" type="search" aria-label="Find a position" placeholder="Role or client" value="' + h(st.q) + '"><button class="btn btn-o">Find</button></form></div>'
      + d.jobs.map(function (j) {
        return '<div class="ra-a"><div style="flex:1 1 300px;min-width:0;overflow-wrap:anywhere">' + jobLink(j.id, j.role + ', ' + j.client) + (j.location ? ' <span class="ra-sub">' + h(j.location) + '</span>' : '')
          + (j.next_action ? '<div class="ra-res">' + h(j.next_action.length > 220 ? j.next_action.slice(0, 220) + '\u2026' : j.next_action) + '</div>' : '') + '</div>'
          + '<div class="ra-line">' + (j.family ? '<span class="ra-tag">' + h(j.family) + '</span>' : '') + (j.note ? '<span class="ra-tag' + (j.note === 'approved' ? ' on' : ' warn') + '">Note: ' + j.note + '</span>' : '')
          + (j.active_string ? '<span class="ra-tag on">' + h(j.active_string) + ', ' + h(j.string_status) + '</span>' : '') + (j.last_work ? '' : '<span class="ra-tag">Not started</span>') + '</div></div>';
      }).join('')
      + (d.total > 20 ? '<div class="ra-btns"><button class="btn btn-o" data-d="prev"' + (st.offset ? '' : ' disabled') + '>Previous</button><button class="btn btn-o" data-d="next"' + (d.next_offset ? '' : ' disabled') + '>Next</button></div>' : '') + '</div>'
      + '<div class="ra-card"><div class="ra-h">Families</div>' + (d.families.map(function (f, i) {
        return '<div class="ra-a"><div><b>' + h(f.name) + '</b> <span class="ra-sub">' + 'Jobs: ' + f.jobs + ', active family rules: ' + f.rules + ', ' + f.tried + ' of ' + f.listed + ' coverage items tried</span></div>'
          + '<div class="ra-btns" style="margin:0"><button class="btn btn-o" data-d="rules" data-f="' + i + '">Rules</button><button class="btn btn-o" data-d="cov" data-f="' + i + '">Coverage</button></div></div>'; }).join('')
        || '<div class="ra-sub">No family yet. It is made with the first search string or in the RA tab of a job.</div>') + '</div><div data-fam></div>';
    if (window.SALessons) SALessons.desk(page.querySelector('[data-sa]'), openJob, function () { drawDesk(page, st); });
    page.querySelector('[data-q]').onsubmit = function (e) { e.preventDefault(); drawDesk(page, { q: this.elements.q.value, offset: 0 }); };
    page.onclick = async function (e) {
      var a = e.target.closest('[data-job]');
      if (a) { if (e.ctrlKey || e.metaKey || e.shiftKey) return; e.preventDefault(); return openJob(+a.getAttribute('data-job')); }
      var b = e.target.closest('[data-d]'); if (!b) return;
      var k = b.getAttribute('data-d'), r;
      if (k === 'prev' || k === 'next') return drawDesk(page, { q: st.q, offset: Math.max(0, st.offset + (k === 'next' ? 20 : -20)) });
      if (k === 'approve' || k === 'reject') {
        var row = b.closest('[data-w]'), w = d.waiting[+row.getAttribute('data-w')]; b.disabled = true;
        r = await req('POST', '/ra/' + { note: 'notes', string: 'strings', rule: 'rules' }[w.kind] + '/' + w.id + '/' + k, w.kind === 'string' && k === 'approve' ? { confirmed: true, text: w.text } : {});
        if (r && r.ok) return drawDesk(page, st);
        b.disabled = false; row.querySelector('.ra-err').textContent = err(r); return;
      }
      if (k === 'rules' || k === 'cov') {
        var f = d.families[+b.getAttribute('data-f')], slot = page.querySelector('[data-fam]'); slot.innerHTML = '';
        var c = card(slot, k === 'cov' ? 'Coverage' : 'Rules');
        if (k === 'cov') await drawCoverage(c, { family: f.name }); else await drawFamilyRules(c, f);
        c.scrollIntoView({ block: 'start' }); return;
      }
      var box = page.querySelector('[data-mem]');
      if (k === 'memory') {
        r = await req('GET', '/ra/memory-notes'); if (!r || !r.ok) return failed(box, 'Old RA notes in Memory', r);
        box.innerHTML = '<div class="ra-h">Old RA notes in Memory</div><div class="ra-sub">Copied as the next action of the job. The originals stay in Memory.</div>' + r.notes.map(function (n) {
          return '<label class="rd-check"><input type="checkbox" data-id="' + n.id + '"' + (n.can_copy ? ' checked' : ' disabled') + '><span><b>' + h(n.title) + '</b>, ' + h(n.job || n.why_not) + '<span class="rd-text" style="display:block">' + h(n.text) + '</span></span></label>'; }).join('')
          + '<div class="ra-btns"><button class="btn btn-g" data-d="copy">Copy the ticked notes</button><span class="ra-err" role="alert"></span></div>';
      } else if (k === 'copy') {
        r = await req('POST', '/ra/memory-notes/copy', { ids: [].slice.call(box.querySelectorAll('[data-id]:checked')).map(function (x) { return +x.getAttribute('data-id'); }) });
        if (r && r.ok) drawDesk(page, st); else box.querySelector('.ra-err').textContent = err(r);
      }
    };
  }
  async function drawFamilyRules(box, f) {
    var d = await req('GET', '/ra/families/' + f.id + '/rules');
    if (!d || !d.ok) return failed(box, 'Rules: ' + h(f.name), d);
    box.innerHTML = '<div class="ra-h">Rules: ' + h(d.family) + '</div><div class="ra-sub">To add or change one, open any job of this family: RA tab, Screening rules.</div>'
      + (d.rules.map(function (r) { return '<div class="ra-a"><div style="overflow-wrap:anywhere">' + (r.status === 'active' ? '' : '<span class="ra-tag">Off</span> ') + h(r.text) + '</div></div>'; }).join('') || '<div class="ra-sub" style="padding:8px 0">No family rules yet.</div>')
      + (d.jobs.length ? '<div class="ra-sub" style="margin-top:8px">Jobs: ' + d.jobs.map(function (j) { return jobLink(j.id, j.role + ', ' + j.client); }).join('; ') + '</div>' : '');
  }
  async function openJob(mid) {
    var page = document.getElementById('ra-view'); if (page) page.style.display = 'none';
    await selectMandate(mid);
    if (S.activeMandate && S.activeMandate.id === mid) await switchTab('RA');
  }
  async function open() {
    if (!ready()) { if (typeof renderContent === 'function') await renderContent(); return; }
    if (typeof closeSidebarOnMobile === 'function') closeSidebarOnMobile();
    if (typeof _hideAllViews === 'function') _hideAllViews();
    var v = document.getElementById('ra-view'); if (!v) return;
    v.style.display = 'flex';
    var sb = document.getElementById('sb-radesk'); if (sb) sb.className = 'sb-gear rs-hide active';
    if (typeof S !== 'undefined' && S) S.settingsOpen = false;
    v.innerHTML = '<div class="rd-page"><div class="rd-in"><div class="ra-sub">Loading&hellip;</div></div></div>';
    if (typeof writeHash === 'function') writeHash();
    await drawDesk(v.querySelector('.rd-in'));
  }

  window.RADesk = { mountJob: mountJob, open: open };
})();
