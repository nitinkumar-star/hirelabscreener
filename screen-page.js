/*
 * Screen Naukri Page (#screen) — the HireLab Assistant's "Search page"
 * screener as a normal ATS page. Server: modules/screen_page.py.
 *
 * Stable ids for automation (e.g. Claude in Chrome):
 *   #screen-mandate  mandate dropdown (active mandates)
 *   #screen-input    textarea for the pasted Naukri search-results page
 *   #screen-run      Screen button
 *   #screen-status   exactly "running", "done", or the error text (data-state = running|done|error|idle)
 *   #screen-results  results table; each body row has data-verdict (SHORTLIST|MAYBE|SKIP|UNKNOWN)
 *                    and data-name
 * Plain text only: no alert / confirm dialogs, no popups.
 */
(function () {
  'use strict';

  var POLL_MS = 2500;
  var LS_MANDATE = 'hl_screen_mandate';
  var st = { jobId: '', timer: 0, rows: 0 };

  function h(x) {
    return String(x == null ? '' : x).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function el(id) { return document.getElementById(id); }
  // index.html keeps its state in a top-level `let S`, which is not a window property
  function appS() { return (typeof S !== 'undefined' && S) ? S : null; }
  function num(v, unit) {
    if (v === null || v === undefined || v === '') return '';
    var n = Number(v);
    if (!isFinite(n)) return '';
    return (Math.round(n * 10) / 10) + (unit || '');
  }

  function activeMandates() {
    var all = (appS() && Array.isArray(S.mandates)) ? S.mandates : [];
    return all.filter(function (m) { return m && m.id && String(m.status || 'active').toLowerCase() === 'active'; });
  }

  function setStatus(state, text, detail) {
    var s = el('screen-status');
    if (s) {
      s.setAttribute('data-state', state);
      s.textContent = text;
      s.className = 'scr-status scr-' + state;
    }
    var p = el('screen-progress');
    if (p) p.textContent = detail || '';
  }

  function mandateOptions() {
    var list = activeMandates();
    var saved = '';
    try { saved = localStorage.getItem(LS_MANDATE) || ''; } catch (e) {}
    var cur = (appS() && S.activeMandate && S.activeMandate.id) ? String(S.activeMandate.id) : saved;
    var html = '<option value="">Pick a mandate…</option>';
    list.forEach(function (m) {
      var label = (m.role || 'Mandate') + (m.client ? ' — ' + m.client : '') + ' (#' + m.id + ')';
      html += '<option value="' + h(m.id) + '"' + (String(m.id) === cur ? ' selected' : '') + '>' + h(label) + '</option>';
    });
    return { html: html, n: list.length };
  }

  function shell() {
    var opts = mandateOptions();
    return ''
      + '<style>'
      + '#screen-view .scr-wrap{padding:20px 24px;overflow:auto;flex:1}'
      + '#screen-view h2{margin:0 0 4px;font-size:20px}'
      + '#screen-view .scr-sub{color:var(--muted,#666);font-size:12.5px;margin-bottom:14px}'
      + '#screen-view .scr-row{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-bottom:10px}'
      + '#screen-view select,#screen-view textarea{font:inherit;border:1px solid var(--line,#ddd);border-radius:8px;padding:8px 10px;background:#fff}'
      + '#screen-mandate{min-width:340px;max-width:100%}'
      + '#screen-input{width:100%;min-height:220px;box-sizing:border-box;font-size:12.5px;line-height:1.45}'
      + '#screen-run{padding:9px 22px;border:0;border-radius:8px;background:#1D9E75;color:#fff;font-weight:600;cursor:pointer}'
      + '#screen-run[disabled]{opacity:.55;cursor:default}'
      + '.scr-status{font-weight:600}.scr-error{color:#b42318}.scr-done{color:#1D9E75}.scr-running{color:#b26b00}'
      + '#screen-progress{color:var(--muted,#666);font-size:12.5px}'
      + '#screen-summary{font-size:13px;margin:10px 0 6px}'
      + '#screen-warnings{font-size:12.5px;color:#b26b00;margin-bottom:6px;white-space:pre-line}'
      + '#screen-results{width:100%;border-collapse:collapse;font-size:12.5px;background:#fff}'
      + '#screen-results th,#screen-results td{border-bottom:1px solid var(--line,#eee);padding:7px 8px;text-align:left;vertical-align:top}'
      + '#screen-results th{background:#f6f6f3;position:sticky;top:0;font-weight:600}'
      + '#screen-results td.v{font-weight:700;white-space:nowrap}'
      + 'tr[data-verdict="SHORTLIST"] td.v{color:#1D9E75}tr[data-verdict="MAYBE"] td.v{color:#b26b00}'
      + 'tr[data-verdict="SKIP"] td.v{color:#888}tr[data-verdict="UNKNOWN"] td.v{color:#b42318}'
      + '#screen-results td.r{max-width:360px}#screen-results td.nw{white-space:nowrap}'
      + '</style>'
      + '<div class="scr-wrap">'
      + '<h2>Screen Naukri Page</h2>'
      + '<div class="scr-sub">Open a Naukri Resdex search-results page, press Ctrl+A then Ctrl+C, paste it below, pick the mandate and press Screen. '
      + 'Same screening as the HireLab Assistant\'s Search page (job breakdown, your rules for the job, CTC budget, duplicate check). '
      + 'HireLab never opens Naukri itself; only the text you paste is read.</div>'
      + '<div class="scr-row"><label for="screen-mandate"><b>Mandate</b></label>'
      + '<select id="screen-mandate">' + opts.html + '</select>'
      + (opts.n ? '' : '<span style="color:#b42318;font-size:12.5px">No active mandates found.</span>')
      + '</div>'
      + '<textarea id="screen-input" placeholder="Paste the whole Naukri search results page here (Ctrl+A, Ctrl+C on the page, then Ctrl+V here)"></textarea>'
      + '<div class="scr-row" style="margin-top:10px">'
      + '<button type="button" id="screen-run">Screen</button>'
      + '<span>Status: <span id="screen-status" class="scr-status scr-idle" data-state="idle">idle</span></span>'
      + '<span id="screen-progress"></span>'
      + '</div>'
      + '<div id="screen-summary"></div>'
      + '<div id="screen-history" style="font-size:12.5px;margin-bottom:6px"></div>'
      + '<div id="screen-warnings"></div>'
      + '<table id="screen-results"><thead><tr>'
      + '<th>#</th><th>Name</th><th>Verdict</th><th>Reason</th><th>Exp</th><th>CTC</th><th>Location</th>'
      + '<th>Current company</th><th>Already in ATS</th>'
      + '</tr></thead><tbody></tbody></table>'
      + '</div>';
  }

  function atsText(a) {
    if (!a || !a.matches || !a.matches.length) return 'No';
    var parts = a.matches.map(function (m) {
      var where = m.where === 'pool' ? 'Central Database' : ((m.job || 'Mandate #' + m.mandate_id) + (m.client ? ' (' + m.client + ')' : ''));
      return where + (m.stage ? ' · ' + m.stage : '') + (m.date ? ' · ' + m.date : '');
    });
    return (a.exists ? 'Yes — ' : 'Maybe (same name) — ') + parts.join('; ');
  }

  function rowHtml(r) {
    var company = (r.current_company || '') + (r.current_title ? ' — ' + r.current_title : '');
    var ctc = num(r.ctc, ' L') + (r.expected_ctc ? ' (exp ' + num(r.expected_ctc, ' L') + ')' : '');
    return '<tr data-verdict="' + h(r.verdict) + '" data-name="' + h(r.name) + '" data-key="' + h(r.key) + '">'
      + '<td>' + h(r.n) + '</td>'
      + '<td>' + h(r.name) + '</td>'
      + '<td class="v">' + h(r.verdict) + (r.score != null ? ' <span style="font-weight:400;color:#888">' + h(r.score) + '</span>' : '') + '</td>'
      + '<td class="r">' + h(r.reason) + '</td>'
      + '<td class="nw">' + h(num(r.experience, ' y')) + '</td>'
      + '<td class="nw">' + h(ctc) + '</td>'
      + '<td>' + h(r.location) + '</td>'
      + '<td>' + h(company) + '</td>'
      + '<td>' + h(atsText(r.ats)) + '</td>'
      + '</tr>';
  }

  function render(j) {
    var body = document.querySelector('#screen-results tbody');
    if (!body) return;
    var rows = j.rows || [];
    if (rows.length < st.rows) { body.innerHTML = ''; st.rows = 0; }
    if (rows.length > st.rows) {
      body.insertAdjacentHTML('beforeend', rows.slice(st.rows).map(rowHtml).join(''));
      st.rows = rows.length;
    }
    var c = j.counts || {};
    var sum = el('screen-summary');
    if (sum) {
      sum.textContent = rows.length
        ? ('Screened ' + rows.length + (j.total ? ' of ' + j.total : '') + ' for ' + ((j.mandate && j.mandate.role) || '')
          + (j.mandate && j.mandate.client ? ' — ' + j.mandate.client : '')
          + ': SHORTLIST ' + (c.SHORTLIST || 0) + ', MAYBE ' + (c.MAYBE || 0) + ', SKIP ' + (c.SKIP || 0)
          + (c.UNKNOWN ? ', UNKNOWN ' + c.UNKNOWN : '') + '. Already in ATS: ' + (c.in_ats || 0) + '.')
        : '';
    }
    var hs = el('screen-history'), x = j.history;
    if (hs) hs.textContent = !x ? '' : (x.string ? 'Search ' + x.string : 'String not recorded'
      + (x.waiting ? ' (' + x.waiting + ' is approved but not marked as searched)' : '') + '. Link it in Job Breakdown, Search history')
      + '. New ' + x.new + ', seen before ' + x.repeat + (x.seen_on_another_job ? ' (' + x.seen_on_another_job + ' only on another job)' : '')
      + ', possibly the same ' + x.possible + '.';
    var w = el('screen-warnings');
    if (w) w.textContent = (j.warnings || []).join('\n');
  }

  function stop() {
    if (st.timer) { clearTimeout(st.timer); st.timer = 0; }
    var b = el('screen-run');
    if (b) b.disabled = false;
  }

  async function poll() {
    st.timer = 0;
    if (!st.jobId) return;
    var j = await req('GET', '/screen-page/' + st.jobId);
    if (!j || j.error && !j.status) {
      setStatus('error', (j && j.error) || 'Could not read the screening status.');
      stop();
      return;
    }
    render(j);
    if (j.status === 'running') {
      setStatus('running', 'running', j.stage === 'splitting' ? 'Reading the profiles on the page…'
        : 'Screened ' + (j.done || 0) + ' of ' + (j.total || '?') + ' profiles…');
      st.timer = setTimeout(poll, POLL_MS);
      return;
    }
    if (j.status === 'done') setStatus('done', 'done', (j.done || 0) + ' profiles in ' + (j.elapsed || 0) + ' s');
    else setStatus('error', j.error || 'Screening failed.');
    stop();
  }

  async function run() {
    var mid = (el('screen-mandate') || {}).value || '';
    var text = (el('screen-input') || {}).value || '';
    if (!mid) { setStatus('error', 'Pick a mandate first.'); return; }
    if (text.trim().length < 80) { setStatus('error', 'Paste the whole Naukri search results page first.'); return; }
    try { localStorage.setItem(LS_MANDATE, mid); } catch (e) {}
    stop();
    var body = document.querySelector('#screen-results tbody');
    if (body) body.innerHTML = '';
    st.rows = 0;
    render({ rows: [], warnings: [] });
    el('screen-run').disabled = true;
    setStatus('running', 'running', 'Starting…');
    var r = await req('POST', '/screen-page', { mandate_id: parseInt(mid, 10), page_text: text });
    if (!r || !r.ok || !r.job_id) {
      setStatus('error', (r && r.error) || 'Could not start the screening.');
      stop();
      return;
    }
    st.jobId = r.job_id;
    poll();
  }

  async function open() {
    if (typeof closeSidebarOnMobile === 'function') closeSidebarOnMobile();
    if (typeof _hideAllViews === 'function') _hideAllViews();
    var v = el('screen-view');
    if (!v) return;
    v.style.display = 'flex';
    var sb = el('sb-screen');
    if (sb) sb.className = 'sb-gear active';
    if (appS()) S.settingsOpen = false;
    if (appS() && (!Array.isArray(S.mandates) || !S.mandates.length) && typeof loadMandates === 'function') {
      try { await loadMandates(); } catch (e) {}
    }
    if (!el('screen-input')) {
      v.innerHTML = shell();
      el('screen-run').addEventListener('click', run);
    } else {
      var sel = el('screen-mandate'), keep = sel ? sel.value : '';
      if (sel) { sel.innerHTML = mandateOptions().html; if (keep) sel.value = keep; }
    }
    if (typeof writeHash === 'function') writeHash();
  }

  window.openScreenPage = open;
  window.ScreenPage = { open: open, run: run };
})();
