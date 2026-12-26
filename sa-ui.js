/*
 * "Screening check" in the RA tab of a job (Screening Agent, Wave 1). Company admins only.
 * Server: modules/sa_check.py, sa_links.py. Look and helpers: ra-ui.js.
 *   SACheck.mount(mandateId, hostElement)
 */
(function () {
  'use strict';
  var h, when;
  var OPEN = { open: 'Open', maybe: 'Maybe', skip: 'Skip', unknown: 'No verdict' };

  function n(v) { return Number(v || 0).toLocaleString('en-IN'); }
  function err(r) { return (r && r.error) || 'Could not save. Please try again.'; }
  function tag(t, cls) { return '<span class="ra-tag' + (cls ? ' ' + cls : '') + '">' + t + '</span>'; }
  function person(x) {
    return '<b>' + h(x.name) + '</b>' + (x.title || x.company ? ', ' + h([x.title, x.company].filter(Boolean).join(' at ')) : '')
      + (x.no_current_job ? ', no current job shown (' + h(x.no_current_job) + ')' : '')
      + (x.experience ? ', ' + h(x.experience) + ' yrs' : '') + (x.city ? ', ' + h(x.city) : '');
  }
  function verdict(x) { return tag('AI: ' + OPEN[x.verdict] + (x.score == null ? '' : ' ' + x.score)); }
  function inAts(a) {
    return a ? '<div class="ra-line" style="margin-top:4px">' + tag((a.sure ? 'Already in the ATS' : 'Same name in the ATS, check') + ': ' + h([a.job, a.client, a.stage].filter(Boolean).join(', ')), 'warn') + '</div>' : '';
  }
  function row(inner, btns) { return '<div class="ra-s">' + inner + (btns ? '<div class="ra-btns">' + btns + '</div>' : '') + '</div>'; }
  function sec(t, sub) { return '<div class="ra-sec">' + t + '</div>' + (sub ? '<div class="ra-sub">' + sub + '</div>' : ''); }

  function countsHtml(s) {
    var c = s.counts, by = c.to_check_by_reason, rest = c.not_in_the_list;
    return '<div class="ra-res">' + n(c.cards) + ' cards, ' + n(c.people) + ' people' + (c.same_person_again ? ' (' + n(c.same_person_again) + ' cards were the same person again)' : '')
      + ': <b>Open ' + n(c.open) + '</b>, Maybe ' + n(c.maybe) + ', Skip ' + n(c.skip) + (c.unknown ? ', no verdict ' + n(c.unknown) : '') + '<br>'
      + 'To check: <b>' + n(c.to_check) + '</b>, checked so far: ' + n(c.checked) + '. Not in the list: Maybe ' + n(rest.maybe) + ', Skip ' + n(rest.skip) + '</div>'
      + (s.warning ? '<div class="ra-err" role="alert">' + h(s.warning) + '</div>' : '') + (s.note ? '<div class="ra-sub">' + h(s.note) + '</div>' : '')
      + '<details><summary>Why these cards are checked</summary><div class="ra-line" style="margin-top:6px">' + Object.keys(by).map(function (k) { return tag(h(k) + ': ' + n(by[k])); }).join('') + '</div></details>'
      + (c.checked ? '<div class="ra-line" style="margin-top:8px">' + tag('AI was right: ' + s.opinions.agree) + tag('Wrong Skip: ' + s.opinions.wrong_skip) + tag('Wrong Open: ' + s.opinions.wrong_open) + tag('Not sure: ' + s.opinions.unsure) + '</div>' : '');
  }
  function cvHtml(l) {
    return sec('CVs to open first', l.length ? '' : 'No list yet. Ask the Screening Agent in Claude to check this screening.') + l.map(function (x) {
      return row('<div>' + x.position + '. ' + person(x) + '</div><div class="ra-res">' + h(x.reason) + '</div><div class="ra-line">' + verdict(x)
        + (x.opened ? tag('Opened: ' + h(x.opened), 'on') : '') + '</div>' + inAts(x.in_ats),
        !x.opened ? '<button class="btn btn-o" data-sa="open" data-n="' + x.n + '">I opened this CV</button>' : x.opened === 'marked by you' ? '<button class="btn btn-o" data-sa="unopen" data-n="' + x.n + '">Undo</button>' : '');
    }).join('');
  }
  function wrongHtml(l) {
    var wait = l.filter(function (x) { return !x.decision; }), done = l.filter(function (x) { return x.decision; });
    function one(x) {
      return '<div>' + person(x) + (x.ctc ? ', ' + h(x.ctc) + ' LPA' : '') + '</div><div class="ra-res">Screening Agent: ' + h(x.reason) + '<br>AI said: ' + h(x.ai_reason || '-') + '</div><div class="ra-line">' + verdict(x) + '</div>' + inAts(x.in_ats);
    }
    return sec('Wrong Skips waiting for you (' + wait.length + ')', wait.length ? 'Yes makes the person Open, and the screening AI learns from it. The AI\'s own verdict stays visible.' : 'Nothing is waiting.')
      + (wait.length > 1 ? '<div class="ra-btns"><button class="btn btn-g" data-sa="all-yes">Yes to all ' + wait.length + '</button><button class="btn btn-o" data-sa="all-no">No to all ' + wait.length + '</button></div>' : '')
      + wait.map(function (x) { return row(one(x), '<button class="btn btn-g" data-sa="yes" data-n="' + x.n + '">Yes, Open</button><button class="btn btn-o" data-sa="no" data-n="' + x.n + '">No, Skip is right</button>'); }).join('')
      + (done.length ? '<details><summary>Decided (' + done.length + ')</summary>' + done.map(function (x) {
        return row(one(x) + '<div class="ra-line" style="margin-top:4px">' + tag(x.decision === 'yes' ? 'You said yes: Open' : 'You said no', x.decision === 'yes' ? 'on' : '') + '</div><div class="ra-sub">' + h(when(x.decided_at))
          + (x.decided_via === 'claude' ? ' through Claude ("' + h(x.decided_words) + '")' : '') + '</div>', '<button class="btn btn-o" data-sa="undo" data-n="' + x.n + '">Undo</button>');
      }).join('') + '</details>' : '');
  }
  function atsHtml(s) {
    return '<details><summary>Already in the ATS, do not pay again (' + n(s.in_ats_total) + ')</summary>' + s.in_ats.map(function (x) {
      return '<div class="ra-a"><div><b>' + h(x.name) + '</b> ' + verdict(x) + '<div class="ra-sub">' + (x.sure ? '' : 'Same name, check: ') + h([x.job, x.client, x.stage].filter(Boolean).join(', ')) + '</div></div></div>';
    }).join('') + (s.in_ats_total > s.in_ats.length ? '<div class="ra-sub">Showing the first ' + s.in_ats.length + '.</div>' : '') + '</details>';
  }
  function sourceHtml(l) {
    return l.length ? sec('Source not confirmed (' + l.length + ')', 'These CVs could not be linked to a Naukri card with certainty. Choose the right card.') + l.map(function (x) {
      return '<div class="ra-s" data-link="' + x.link_id + '"><div>' + person(x) + '</div><div class="ra-sub">CV added ' + h(when(x.added_at)) + '. Why: ' + h(x.why) + '.</div>'
        + x.cards.map(function (c) { return '<div class="ra-a"><div>Card: ' + person(c) + '<div class="ra-sub">Screened ' + h(when(c.screened_at)) + '</div></div><button class="btn btn-o" data-sa="same" data-p="' + c.person_id + '">Same person</button></div>'; }).join('')
        + '<div class="ra-btns"><button class="btn btn-o" data-sa="same" data-p="0">None of these</button></div></div>';
    }).join('') : '';
  }
  function resultHtml(l) {
    return sec('Results of the CVs, per search string', l.length ? '' : 'No CV is linked to a screened card yet.') + l.map(function (x) {
      var why = Object.keys(x.reasons).map(function (k) { return h(k) + ' ' + x.reasons[k]; });
      if (x.without_reason) why.push('no reason written ' + x.without_reason);
      return '<div class="ra-s"><div class="ra-num">' + h(x.string) + '</div><div class="ra-res">CVs added <b>' + n(x.cvs_added) + '</b>, shared with client ' + n(x.shared) + ', shortlisted ' + n(x.shortlisted) + ', selected ' + n(x.selected)
        + ', rejected ' + n(x.rejected) + (why.length ? ' (' + why.join(', ') + ')' : '') + (x.good || x.wrong ? '<br>Card versus CV: good choice ' + n(x.good) + ', wrong choice ' + n(x.wrong) : '')
        + (x.not_on_this_job_now ? '<br>' + n(x.not_on_this_job_now) + ' moved to another job, so their stage is not counted here' : '') + '</div></div>';
    }).join('');
  }
  var OLD = '<details><summary>Link candidates who were in the ATS before</summary><div class="ra-sub">Compares older candidates of all jobs with the screened cards, once, with the same strict rules. First you see the count.</div>'
    + '<div class="ra-btns"><button class="btn btn-o" data-sa="old">Show the count</button></div><div data-old></div></details>';

  async function draw(box, mid, gid, say) {
    var d = await req('GET', '/sa/mandate/' + mid + (gid ? '?analysis_id=' + gid : ''));
    var top = '<div class="ra-h">Screening check</div>';
    if (!d || !d.ok) { box.innerHTML = top + '<div class="ra-err">' + h((d && d.error) || 'Could not load this. Please try again.') + '</div>'; return; }
    var s = d.screening;
    box.innerHTML = '<div class="ra-top"><div>' + top + '<div class="ra-sub">The Screening Agent in Claude rechecks the doubtful cards. You decide.</div></div>'
      + (d.screenings.length ? '<select data-run aria-label="Screening">' + d.screenings.map(function (r) {
        return '<option value="' + r.analysis_id + '"' + (s && r.analysis_id === s.analysis_id ? ' selected' : '') + '>' + h(when(r.started_at)) + ', ' + n(r.cards) + ' cards' + (r.string ? ', ' + h(r.string) : '') + '</option>'; }).join('') + '</select>' : '') + '</div>'
      + '<div class="ra-err" data-msg role="alert">' + h(say || '') + '</div>'
      + (s ? countsHtml(s) + cvHtml(s.cv_list) + wrongHtml(s.wrong_skips) + atsHtml(s) : '<div class="ra-sub" style="padding:10px 0">No Naukri page was screened for this job yet.</div>')
      + sourceHtml(d.source_not_confirmed) + resultHtml(d.by_string) + OLD;
    var run = box.querySelector('[data-run]'), msg = box.querySelector('[data-msg]');
    if (run) run.onchange = function () { draw(box, mid, run.value); };
    box.onclick = async function (e) {
      var b = e.target.closest('[data-sa]'); if (!b) return;
      var a = b.getAttribute('data-sa'), no = +b.getAttribute('data-n'), r;
      msg.textContent = ''; b.disabled = true;
      if (a === 'open' || a === 'unopen') r = await req('POST', '/sa/screening/' + s.analysis_id + '/opened', { n: no, opened: a === 'open' });
      else if (a === 'same') r = await req('POST', '/sa/links/' + b.closest('[data-link]').getAttribute('data-link') + '/choose', { person_id: +b.getAttribute('data-p') });
      else if (a === 'old' || a === 'old-save') {
        var out = box.querySelector('[data-old]');
        r = await req(a === 'old' ? 'GET' : 'POST', '/sa/links/old', a === 'old' ? undefined : { confirmed: true });
        b.disabled = false;
        if (!r || !r.ok) out.innerHTML = '<div class="ra-err">' + h(err(r)) + '</div>';
        else if (a === 'old') out.innerHTML = '<div class="ra-res"><b>' + n(r.linked) + '</b> can be linked with certainty, <b>' + n(r.unsure) + '</b> need your choice. Nothing is saved yet.</div>'
          + (r.linked + r.unsure ? '<button class="btn btn-g" data-sa="old-save">Save these links</button>' : '');
        else draw(box, mid, s && s.analysis_id, 'Saved: ' + r.linked + ' linked, ' + r.unsure + ' to confirm on their jobs.');
        return;
      } else {
        var all = a.indexOf('all-') === 0, ans = all ? a.slice(4) : a;
        var who = s.wrong_skips.filter(function (x) { return all ? !x.decision : x.n === no; });
        if (all && !confirm((ans === 'yes' ? 'Make these ' : 'Keep Skip for these ') + who.length + ' people' + (ans === 'yes' ? ' Open' : '') + '?')) { b.disabled = false; return; }
        r = await req('POST', '/sa/screening/' + s.analysis_id + '/decide', { answer: ans, confirmed: true, items: who.slice(0, 60).map(function (x) { return { n: x.n, name: x.name }; }) });
      }
      if (r && r.ok) draw(box, mid, s && s.analysis_id); else { b.disabled = false; msg.textContent = err(r); msg.scrollIntoView({ block: 'nearest' }); }
    };
  }

  function mount(mid, host) {
    if (!window.RASearch || !RASearch.admin()) return;
    h = RASearch.esc; when = RASearch.when; RASearch.css();
    var box = document.createElement('div'); box.className = 'ra-card';
    box.innerHTML = '<div class="ra-h">Screening check</div><div class="ra-sub">Loading&hellip;</div>';
    host.appendChild(box); draw(box, mid);
  }
  window.SACheck = { mount: mount };
})();
