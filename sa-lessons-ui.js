/*
 * Lessons and missing reasons (Screening Agent, Wave 3A). Look and helpers: ra-ui.js.
 * Server: modules/sa_lessons.py, sa_report.py, sa_reasons.py. The reason box itself: insight-capture.js.
 *   SALessons.mount(mandateId, host)   lessons of one job, RA tab (company admins)
 *   SALessons.card(mandateId, host)    SA report card of one job, RA tab (company admins)
 *   SALessons.desk(host, openJob)      what waits, on the RA Desk (company admins)
 *   MissingReasons.open()              sidebar, Missing reasons (#reasons), admins and recruiters
 */
(function () {
  'use strict';
  var h, when;
  var WHO = { RA: 'For RA', Screening: 'For the screening', SA: 'For SA' }, PLACE = { note: 'Research note', rule: 'Rule book', coverage: 'Coverage sheet' };
  function ready() { if (!window.RASearch) return false; h = RASearch.esc; when = RASearch.when; RASearch.css(); return true; }
  function err(r) { return (r && r.error) || 'Could not save. Please try again.'; }
  function tag(t, cls) { return '<span class="ra-tag' + (cls ? ' ' + cls : '') + '">' + h(t) + '</span>'; }
  function btn(k, t, main) { return '<button class="btn ' + (main ? 'btn-g' : 'btn-o') + '" data-l="' + k + '">' + t + '</button>'; }

  function lesson(l) {
    var b = l.status === 'Suggested' ? btn('approve', 'Approve', true) + btn('reject', 'Do not use')
      : l.status === 'Removed' ? '' : (l.change_waits ? btn('change', 'Show the prepared change', true) : '') + (l.status === 'Approved' ? btn('working', 'It is working') : '') + btn('remove', 'Remove');
    if (l.status === 'Approved' || l.status === 'Working') b += btn('effect', 'Did it help?');
    if (l.suggested_status) b = btn('keep', 'Keep it as it is') + b;
    if (!l.change_waits && l.level === 'client' && l.done.length && l.status !== 'Removed') b = btn('change', 'Put it on another job') + b;
    return '<div class="ra-s" data-id="' + l.id + '" style="overflow-wrap:anywhere"><div class="ra-line"><b>' + h(l.lesson) + '</b>' + tag(l.status, l.status === 'Suggested' ? 'warn' : l.status === 'Removed' ? '' : 'on')
      + tag(WHO[l['for']]) + tag(l.applies_to) + '</div><div class="ra-res"><b>' + h(l.suggestion) + '</b><br>Seen: ' + h(l.seen) + (l.names.length ? '<br>About: ' + h(l.names.join(', ')) : '') + '</div>'
      + (l.suggested_status ? '<div class="ra-res">' + tag('SA suggests: ' + l.suggested_status, 'warn') + ' ' + h(l.suggested_why) + '</div>' : '')
      + '<details><summary>Proof: ' + l.proof.length + ' people' + (l.strings.length ? ', strings ' + h(l.strings.join(', ')) : '') + '</summary>' + l.proof.map(function (p) {
        return '<div class="ra-a"><div>' + (p.gone ? 'No longer in the ATS (' + p.candidate_id + ')' : '<b>' + h(p.name) + '</b>, ' + h([p.title, p.company].filter(Boolean).join(' at '))
          + '<div class="ra-sub">' + h(p.job) + '. ' + h(p.stage) + (p.reason && p.reason !== p.stage ? '. ' + h(p.reason) : '') + '</div>') + '</div></div>'; }).join('') + '</details>'
      + l.done.map(function (d) { return '<div class="ra-sub">' + PLACE[d.place] + (d.job ? ', ' + h(d.job) : '') + ', ' + h(when(d.at)) + '</div>'; }).join('')
      + '<div class="ra-sub">' + l.log.map(function (g) { return h(g.event) + (g.by ? ' by ' + h(g.by) : '') + (g.via === 'claude' ? ' through Claude' : '') + ', ' + h(when(g.at)) + (g.note ? ': ' + h(g.note) : ''); }).join('<br>') + '</div>'
      + (b ? '<div class="ra-btns">' + b + '</div>' : '') + '<div data-slot></div><div class="ra-err" data-e role="alert"></div></div>';
  }

  function num(v, unit) { return typeof v === 'number' ? v + unit : 'not enough data'; }
  function effectHtml(e) {
    var rows = [['Strings', function (x) { return x.strings_count; }], ['People', function (x) { return x.people; }], ['Open', function (x) { return x.open + ' (' + num(x.open_percent, '%') + ')'; }],
      ['CVs added', function (x) { return x.cvs_added; }], ['Shortlisted', function (x) { return x.shortlisted; }], ['Rejected', function (x) { return x.rejected; }],
      ['Wrong Skips per 100 checked', function (x) { return num(x.wrong_skips_per_100_checked, ''); }]];
    var td = 'style="padding:5px 10px 5px 0;border-top:1px solid #f2f4f7;text-align:left;vertical-align:top"';
    return (e.enough ? '' : '<div class="ra-res"><b>Not enough data yet:</b> ' + h(e.missing.join('; ')) + '.</div>')
      + '<table style="border-collapse:collapse;width:100%;max-width:560px;font-size:13px"><tr><th ' + td + '></th><th ' + td + '>Before</th><th ' + td + '>After</th></tr>'
      + rows.map(function (r) { return '<tr><td ' + td + '>' + r[0] + '</td><td ' + td + '>' + r[1](e.before) + '</td><td ' + td + '>' + r[1](e.after) + '</td></tr>'; }).join('') + '</table>'
      + '<div class="ra-sub">Approved ' + h(when(e.approved_at)) + '. ' + h(e.note) + '</div>';
  }

  async function showChange(el, id, mid) {
    var slot = el.querySelector('[data-slot]'), c = await req('GET', '/sa/lessons/' + id + '/change' + (mid ? '?mandate_id=' + mid : ''));
    if (!c || !c.ok) { slot.innerHTML = '<div class="ra-err">' + h(err(c)) + '</div><div class="ra-btns">' + btn('skip', 'Not needed') + '</div>'; return; }
    slot.innerHTML = '<div class="ra-form"><b>' + PLACE[c.place] + '</b>'
      + (c.jobs.length ? '<label>Job<select data-job-pick>' + c.jobs.map(function (j) { return '<option value="' + j.id + '"' + (j.id === c.mandate_id ? ' selected' : '') + '>' + h(j.job) + '</option>'; }).join('') + '</select></label>' : '')
      + (c.lines.length ? '<ul style="margin:0;padding-left:18px;line-height:1.6">' + c.lines.map(function (t) { return '<li>' + h(t) + '</li>'; }).join('') + '</ul>' : '')
      + (c.can_save ? '' : '<div class="ra-sub">Nothing to change here: it is already like this.</div>')
      + (c.draft_waits ? '<div class="ra-sub">A draft of this note already waits. The new draft holds that text too, and replaces it.</div>' : '')
      + (c.place === 'coverage' ? '' : '<div class="ra-sub">It is saved as ' + (c.place === 'rule' ? 'a suggested rule' : 'a draft') + '. You approve it there.</div>')
      + '<div class="ra-btns">' + (c.can_save ? btn('put', c.place === 'coverage' ? 'Change the sheet' : c.place === 'rule' ? 'Suggest this rule' : 'Save as draft', true) : '') + btn('skip', 'Not needed') + btn('close', 'Close') + '</div></div>';
    var s = slot.querySelector('[data-job-pick]'); if (s) s.onchange = function () { showChange(el, id, s.value); };
    slot.setAttribute('data-mid', c.mandate_id);
  }

  // one click handler for every list of lessons; done(text) draws the list again
  function clicks(box, done) {
    box.addEventListener('click', async function (e) {
      var b = e.target.closest('[data-l]'), el = b && b.closest('[data-id]'); if (!el) return;
      var k = b.getAttribute('data-l'), id = el.getAttribute('data-id'), slot = el.querySelector('[data-slot]'), msg = el.querySelector('[data-e]'), r;
      msg.textContent = '';
      if (k === 'close') { slot.innerHTML = ''; return; }
      if (k === 'remove') {
        slot.innerHTML = '<div class="ra-form"><label>Why is it removed?<input data-why maxlength="240"></label><div class="ra-sub">It is no longer followed. A rule, note or sheet it changed stays as it is.</div><div class="ra-btns">'
          + btn('remove-yes', 'Remove this lesson', true) + btn('close', 'Cancel') + '</div></div>';
        slot.querySelector('[data-why]').focus(); return;
      }
      b.disabled = true;
      if (k === 'effect') {
        r = await req('GET', '/sa/lessons/' + id + '/effect'); b.disabled = false;
        slot.innerHTML = !r || !r.ok ? '<div class="ra-err">' + h((r && r.error) || 'Could not load this. Please try again.') + '</div>' : '<div class="ra-form">' + effectHtml(r) + '<div class="ra-btns">' + btn('close', 'Close') + '</div></div>'; return;
      }
      if (k === 'change') { await showChange(el, id); b.disabled = false; return; }
      if (k === 'put' || k === 'skip') r = await req('POST', '/sa/lessons/' + id + '/change', k === 'skip' ? { skip: true } : { mandate_id: +slot.getAttribute('data-mid') });
      else r = await req('POST', '/sa/lessons/' + id + '/' + (k === 'remove-yes' ? 'remove' : k), k === 'remove-yes' ? { reason: slot.querySelector('[data-why]').value } : {});
      if (!r || !r.ok) { b.disabled = false; msg.textContent = err(r); return; }
      done(r.message || (k === 'approve' ? r.lesson.lesson + ' is approved.' + (r.lesson.change_waits ? ' Its prepared change waits for you.' : '') : 'Saved.'), k === 'put');
    });
  }

  function mount(mid, host) {
    if (!ready() || !RASearch.admin()) return;
    var box = document.createElement('div'), st = 'Suggested,Approved,Working'; box.className = 'ra-card'; host.appendChild(box);
    async function draw(say) {
      var d = await req('GET', '/sa/lessons?mandate_id=' + mid + '&status=' + st);
      var top = '<div class="ra-top"><div><div class="ra-h">Lessons</div><div class="ra-sub">What results of real people showed, for this job, its client and its family. RA follows only what you approve.</div></div>'
        + '<label class="ra-sub"><input type="checkbox" data-all' + (st === 'all' ? ' checked' : '') + '> Also removed ones</label></div>';
      box.innerHTML = top + '<div class="ra-res" role="status">' + h(say || '') + '</div>' + (!d || !d.ok ? '<div class="ra-err">' + h(err(d)) + '</div>' : d.lessons.map(lesson).join('')
        || '<div class="ra-sub" style="padding:8px 0">No lessons yet. Ask the Screening Agent in Claude after people were shortlisted or rejected.</div>') + (d && d.next_offset ? '<div class="ra-sub">Showing the latest ' + d.lessons.length + ' of ' + d.total + '.</div>' : '');
      box.querySelector('[data-all]').onchange = function () { st = this.checked ? 'all' : 'Suggested,Approved,Working'; draw(); };
    }
    clicks(box, draw); box.innerHTML = '<div class="ra-h">Lessons</div><div class="ra-sub">Loading&hellip;</div>'; draw();
  }

  function card(mid, host) {
    if (!ready() || !RASearch.admin()) return;
    var box = document.createElement('div'); box.className = 'ra-card'; host.appendChild(box);
    var top = '<div class="ra-top"><div><div class="ra-h">SA report card</div><div class="ra-sub">How the Screening Agent did on this job.</div></div>';
    box.innerHTML = top + '<button class="btn btn-o" data-show>Show</button></div><div class="ra-err" role="alert"></div>';
    box.querySelector('[data-show]').onclick = async function () {
      this.disabled = true;
      var d = await req('GET', '/sa/mandate/' + mid + '/report-card');
      if (!d || !d.ok) { this.disabled = false; box.querySelector('.ra-err').textContent = (d && d.error) || 'Could not load this. Please try again.'; return; }
      var c = d.checks, v = d.cvs, l = d.lessons;
      box.innerHTML = top + '</div><div class="ra-sec">Wrong Skips</div><div class="ra-res"><b>' + num(c.wrong_skips_per_100_checked, ' per 100 checked cards') + '</b><br>' + c.checked + ' cards checked, ' + c.wrong_skips + ' wrong Skips found: '
        + c.confirmed_by_admin + ' confirmed by you, ' + c.waiting_for_admin + ' waiting. You refused ' + c.refused_by_admin + '.</div>'
        + '<div class="ra-sec">CVs that SA suggested</div><div class="ra-res"><b>Good choice: ' + num(v.good_choice_percent, '%') + '</b><br>' + v.suggested + ' suggested, ' + v.added_to_ats + ' added to the ATS: ' + v.good_choice + ' good, ' + v.wrong_choice + ' wrong, '
        + v.not_compared + ' not compared yet. Shortlisted: <b>' + v.shortlisted + '</b>.</div>'
        + '<div class="ra-sec">Lessons</div><div class="ra-line">' + tag(l.working + ' working', 'on') + tag(l.approved + ' approved') + tag(l.removed + ' removed') + '</div>'
        + d.effects.map(function (e) { return '<details><summary>' + h(e.lesson) + ': ' + h(e.suggestion) + (e.enough ? '' : ' (not enough data)') + '</summary>' + effectHtml(e) + '</details>'; }).join('')
        + '<div class="ra-sub" style="margin-top:8px">' + h(d.note) + '</div>';
    };
  }

  function desk(host, openJob, changed) {
    if (!ready() || !RASearch.admin()) return;
    var box = document.createElement('div'); box.className = 'ra-card'; host.appendChild(box);
    async function draw(say, elsewhere) {
      if (elsewhere && changed) return changed();
      var d = await req('GET', '/sa/desk');
      if (!d || !d.ok) { box.innerHTML = '<div class="ra-h">Screening Agent</div><div class="ra-err">' + h((d && d.error) || 'Could not load this. Please try again.') + '</div>'; return; }
      var skips = d.wrong_skips.reduce(function (n, x) { return n + x.count; }, 0);
      box.innerHTML = '<div class="ra-h">Screening Agent: waiting for you</div><div class="ra-res" role="status">' + h(say || '') + '</div>'
        + '<div class="ra-sec">Lessons to approve (' + d.lessons.length + ')</div>' + (d.lessons.map(lesson).join('') || '<div class="ra-sub">Nothing is waiting. Lessons in use: ' + d.in_use + '.</div>')
        + (d.advice.length ? '<div class="ra-sec">Did it help? SA suggests a new status (' + d.advice.length + ')</div>' + d.advice.map(lesson).join('') : '')
        + (d.changes.length ? '<div class="ra-sec">Approved, change not put in place yet (' + d.changes.length + ')</div>' + d.changes.map(lesson).join('') : '')
        + '<div class="ra-sec">Wrong Skips (' + skips + ')</div>' + (d.wrong_skips.map(function (x) {
          return '<div class="ra-a"><a class="rd-job" href="#mandate/' + x.mandate_id + '/ra" data-go="' + x.mandate_id + '">' + h(x.job) + '</a>' + tag(x.count + ' waiting', 'warn') + '</div>'; }).join('') || '<div class="ra-sub">Nothing is waiting.</div>')
        + '<div class="ra-sec">More</div><div class="ra-a"><div>Tag corrections on the Naukri Talent Map: <b>' + d.tags + '</b></div><button class="btn btn-o" data-page="map">Open the map</button></div>'
        + '<div class="ra-a"><div>People without a written reason, last 6 months: <b>' + d.missing_reasons + '</b></div><button class="btn btn-o" data-page="reasons">Fill the reasons</button></div>';
    }
    clicks(box, draw);
    box.addEventListener('click', function (e) {
      var a = e.target.closest('[data-go]'), p = e.target.closest('[data-page]');
      if (a && !(e.ctrlKey || e.metaKey || e.shiftKey)) { e.preventDefault(); openJob(+a.getAttribute('data-go')); }
      if (p) (p.getAttribute('data-page') === 'map' ? window.NaukriMap : window.MissingReasons).open();
    });
    box.innerHTML = '<div class="ra-h">Screening Agent</div><div class="ra-sub">Loading&hellip;</div>'; draw();
  }

  // ── Missing reasons ───────────────────────────────────────────────────────
  async function drawReasons(page, st) {
    var d = await req('GET', '/sa/missing-reasons?offset=' + (st.offset || 0) + '&mandate_id=' + (st.job || '') + (st.user == null || st.user === '' ? '' : '&recruiter=' + st.user) + (st.older ? '&older=1' : ''));
    if (!d || !d.ok) { page.innerHTML = '<div class="ra-err">' + h((d && d.error) || 'Could not load this. Please try again.') + '</div>'; return; }
    function pick(name, all, list, id, text, now) {
      return '<select data-f="' + name + '" aria-label="' + all + '"><option value="">' + all + '</option>' + list.map(function (x) { return '<option value="' + x[id] + '"' + (String(x[id]) === String(now) ? ' selected' : '') + '>' + h(x[text]) + ' (' + x.count + ')</option>'; }).join('') + '</select>';
    }
    page.innerHTML = '<h2 style="font-size:19px;margin:0;color:#101828">Missing reasons</h2><div class="ra-sub">People who were rejected, are not suitable or said no, without a written reason. Without it nobody learns from the result.</div>'
      + '<div class="ra-card"><div class="ra-top"><div class="ra-h">' + d.total + (d.total === 1 ? ' person' : ' people') + (st.older ? ' before ' : ' since ') + h(when(d.since)) + '</div><button class="btn btn-o" data-r="older">' + (st.older ? 'Show the last 6 months' : 'Show older ones') + '</button></div>'
      + '<div class="ra-btns">' + pick('job', 'All jobs', d.by_job, 'mandate_id', 'job', st.job) + pick('user', 'Everyone who moved them', d.by_recruiter, 'user_id', 'recruiter', st.user) + '</div>'
      + (d.people.map(function (p) {
        return '<div class="ra-a"><div style="flex:1 1 260px;min-width:0;overflow-wrap:anywhere"><b>' + h(p.name) + '</b>' + (p.title || p.company ? ', ' + h([p.title, p.company].filter(Boolean).join(' at ')) : '')
          + '<div class="ra-sub">' + h(p.job) + '. Moved ' + h(when(p.at)) + (p.user_id ? ' by ' + h(p.recruiter) : '') + '</div></div><div class="ra-line">' + tag(p.stage, 'warn')
          + '<button class="btn btn-g" data-r="fill" data-id="' + p.id + '">Write the reason</button></div></div>'; }).join('') || '<div class="ra-sub" style="padding:10px 0">Nobody is missing a reason here.</div>')
      + (d.total > 25 ? '<div class="ra-btns"><button class="btn btn-o" data-r="prev"' + (st.offset ? '' : ' disabled') + '>Previous</button><button class="btn btn-o" data-r="next"' + (d.next_offset ? '' : ' disabled') + '>Next</button></div>' : '') + '</div>';
    page.querySelectorAll('[data-f]').forEach(function (s) { s.onchange = function () { var x = { offset: 0 }; x[s.getAttribute('data-f')] = s.value; drawReasons(page, Object.assign({}, st, x)); }; });
    page.onclick = async function (e) {
      var b = e.target.closest('[data-r]'); if (!b) return;
      var k = b.getAttribute('data-r');
      if (k === 'older') return drawReasons(page, { older: !st.older });
      if (k === 'prev' || k === 'next') return drawReasons(page, Object.assign({}, st, { offset: Math.max(0, (st.offset || 0) + (k === 'next' ? 25 : -25)) }));
      var p = d.people.filter(function (x) { return x.id === +b.getAttribute('data-id'); })[0];
      if (window.ICap && await ICap.reasonOnly(p.id, p.stage, { name: p.name })) drawReasons(page, d.people.length === 1 && st.offset ? Object.assign({}, st, { offset: st.offset - 25 }) : st);
    };
  }
  async function openReasons() {
    if (!ready()) return;
    if (typeof closeSidebarOnMobile === 'function') closeSidebarOnMobile();
    if (typeof _hideAllViews === 'function') _hideAllViews();
    var v = document.getElementById('reasons-view'); if (!v) return;
    v.style.display = 'flex';
    var sb = document.getElementById('sb-reasons'); if (sb) sb.className = 'sb-gear active';
    if (typeof S !== 'undefined' && S) S.settingsOpen = false;
    v.innerHTML = '<div style="flex:1;overflow:auto;padding:18px"><div style="max-width:1100px;margin:0 auto" data-in><div class="ra-sub">Loading&hellip;</div></div></div>';
    if (typeof writeHash === 'function') writeHash();
    await drawReasons(v.querySelector('[data-in]'), {});
  }
  window.SALessons = { mount: mount, card: card, desk: desk };
  window.MissingReasons = { open: openReasons };
})();
