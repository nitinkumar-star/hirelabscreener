/*
 * Search history of a job (Research Agent, Wave 1). Server: modules/ra_search.py.
 * A card in the RA tab of a job (ra-desk-ui.js), for company admins only.
 * RASearch.mount(mandateId, hostElement)
 */
(function () {
  'use strict';

  var CSS = '.ra-card{margin-top:18px;border:1px solid var(--line,#e4e7ec);border-radius:12px;padding:14px 16px;background:#fff;font-size:13px;color:#344054}'
    + '.ra-top{display:flex;gap:10px;align-items:flex-start;justify-content:space-between;flex-wrap:wrap}'
    + '.ra-h{font-weight:700;font-size:14.5px;color:#101828}.ra-sub{font-size:12px;color:#667085;margin:3px 0 0;line-height:1.5}'
    + '.ra-s{border-top:1px solid #eaecf0;padding:12px 0}.ra-s:first-child{border-top:0}'
    + '.ra-line{display:flex;gap:8px;align-items:center;flex-wrap:wrap}.ra-num{font-weight:700;color:#101828}'
    + '.ra-tag{font-size:11.5px;padding:2px 8px;border-radius:6px;background:#f2f4f7;color:#344054}'
    + '.ra-tag.on{background:#e7f5ef;color:#0f6e56;font-weight:600}.ra-tag.warn{background:#fef4e6;color:#93500a}'
    + '.ra-text{font-family:ui-monospace,Menlo,Consolas,monospace;font-size:12px;line-height:1.5;background:#f9fafb;border-radius:8px;padding:8px 10px;margin:8px 0;white-space:pre-wrap;overflow-wrap:anywhere;max-height:120px;overflow:auto}'
    + '.ra-res{margin:6px 0;line-height:1.6}.ra-btns{display:flex;gap:8px;flex-wrap:wrap;margin-top:8px;align-items:center}'
    + '.ra-card input,.ra-card textarea,.ra-card select{font:inherit;border:1px solid var(--line,#d0d5dd);border-radius:8px;padding:7px 9px;background:#fff;box-sizing:border-box;max-width:100%}'
    + '.ra-form{border:1px solid #eaecf0;border-radius:10px;padding:12px;margin:12px 0;display:grid;gap:10px}.ra-form label{display:grid;gap:4px;font-size:12px;color:#475467}'
    + '.ra-form textarea{width:100%;min-height:90px}.ra-err{color:#b42318;font-size:12.5px}.ra-sec{font-weight:600;color:#101828;margin:14px 0 2px}'
    + '.ra-a{display:flex;gap:10px;justify-content:space-between;align-items:center;flex-wrap:wrap;border-top:1px solid #f2f4f7;padding:8px 0}';

  function h(x) {
    return String(x == null ? '' : x).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function admin() {
    var u = (typeof S !== 'undefined' && S && S.currentUser) || null;
    return !!u && (u.role === 'admin' || !!u.is_company_admin || !!S.viewingAs);
  }
  function when(s) { return String(s || '').replace('T', ' ').slice(0, 16); }
  function n(v) { return Number(v || 0).toLocaleString('en-IN'); }

  function resultLine(r) {
    if (!r || !r.cards) return '';
    return n(r.cards) + ' cards, ' + n(r.people) + ' people: <b>Open ' + n(r.open) + '</b>, Maybe ' + n(r.maybe) + ', Skip ' + n(r.skip)
      + (r.unknown ? ', no answer ' + n(r.unknown) : '')
      + '<br>New ' + n(r.new) + ', seen before ' + n(r.repeat)
      + (r.seen_on_another_job ? ' (' + n(r.seen_on_another_job) + ' only on another job)' : '')
      + ', possibly the same ' + n(r.possible);
  }

  function stringHtml(s) {
    var who = 'Created by ' + h(s.created_by || '-') + (s.created_via === 'claude' ? ' through Claude' : '') + ', ' + when(s.created_at);
    if (s.approved_at) who += '. Approved by ' + h(s.approved_by || '-') + (s.approved_via === 'claude' ? ' through Claude ("' + h(s.approved_words) + '")' : '') + ', ' + when(s.approved_at);
    if (s.searched_at) who += '. Searched ' + when(s.searched_at);
    var b = '';
    if (s.status === 'Draft') b = '<button class="btn btn-g" data-ra="approve">Approve</button><button class="btn btn-o" data-ra="edit">Edit</button><button class="btn btn-o" data-ra="reject">Reject</button>';
    else if (s.status === 'Rejected') b = '<button class="btn btn-o" data-ra="correct">Correct</button>';
    else b = '<input type="text" inputmode="numeric" data-ra-total style="width:150px" placeholder="Total on Naukri" aria-label="Total results on Naukri">'
      + '<button class="btn' + (s.status === 'Approved' ? ' btn-g' : ' btn-o') + '" data-ra="searched">' + (s.status === 'Approved' ? 'Mark as searched' : 'Searched again') + '</button>'
      + '<button class="btn btn-o" data-ra="correct">Correct</button>';
    return '<div class="ra-s" data-id="' + s.id + '"><div class="ra-line"><span class="ra-num">' + h(s.number) + '</span>'
      + '<span class="ra-tag">' + h(s.status) + '</span>' + (s.active ? '<span class="ra-tag on">Active</span>' : '')
      + (s.repeat_of ? '<span class="ra-tag warn">Same text as ' + h(s.repeat_of) + '</span>' : '')
      + (s.replaces ? '<span class="ra-tag">Corrects ' + h(s.replaces) + '</span>' : '')
      + (s.angle ? '<span>' + h(s.angle) + '</span>' : '') + '</div>'
      + '<div class="ra-text" tabindex="0">' + h(s.text) + '</div>'
      + (s.filters ? '<div class="ra-sub">Filters: ' + h(s.filters) + '</div>' : '')
      + (s.reason ? '<div class="ra-sub">Reason: ' + h(s.reason) + '</div>' : '')
      + '<div class="ra-res">' + (s.total_results != null ? n(s.total_results) + ' on Naukri. ' : '') + resultLine(s.results) + '</div>'
      + '<div class="ra-sub">' + who + '</div><div class="ra-btns">' + b + '</div></div>';
  }

  function formHtml(d, s, mode) {
    var v = s || {};
    return '<form class="ra-form"><b>' + (mode === 'edit' ? 'Edit draft ' + h(v.number) : mode === 'correct' ? 'Correct ' + h(v.number) + ' (it stays in the history)' : 'New search string') + '</b>'
      + (mode === 'edit' ? '' : '<label>Family (product + function)<input name="family" list="ra-fams" placeholder="LV Sales" value="' + h(v.family) + '"><datalist id="ra-fams">'
        + d.families.map(function (f) { return '<option value="' + h(f) + '">'; }).join('') + '</datalist></label>')
      + '<label>Search string<textarea name="text">' + h(v.text) + '</textarea></label>'
      + '<label>Naukri filters<input name="filters" value="' + h(v.filters) + '" placeholder="5 to 10 years, up to 15 LPA, Pune"></label>'
      + '<label>Angle<input name="angle" value="' + h(v.angle) + '" placeholder="Competitor companies"></label>'
      + '<label>Reason<input name="reason" value="' + h(mode === 'correct' ? '' : v.reason) + '"></label>'
      + '<div class="ra-btns"><button class="btn btn-g" type="submit">Save draft</button><button class="btn btn-o" type="button" data-ra="cancel">Cancel</button><span class="ra-err" role="alert"></span></div></form>';
  }

  function css() {
    if (document.getElementById('ra-css')) return;
    var st = document.createElement('style'); st.id = 'ra-css'; st.textContent = CSS; document.head.appendChild(st);
  }

  async function mount(mid, host) {
    if (!admin()) return;
    css();
    var old = document.getElementById('ra-card-' + mid); if (old) old.remove();
    var box = document.createElement('div'); box.className = 'ra-card'; box.id = 'ra-card-' + mid;
    box.innerHTML = '<div class="ra-h">Search history</div><div class="ra-sub">Loading&hellip;</div>';
    host.appendChild(box);
    draw(box, mid, 0);
  }

  async function draw(box, mid, offset) {
    var d = await req('GET', '/ra/mandate/' + mid + '?offset=' + offset);
    if (!d || !d.ok) { box.innerHTML = '<div class="ra-h">Search history</div><div class="ra-err">' + h((d && d.error) || 'Could not load the search history.') + '</div>'; return; }
    var act = d.strings.filter(function (s) { return s.active; })[0];
    box.innerHTML = '<div class="ra-top"><div><div class="ra-h">Search history</div><div class="ra-sub">'
      + (d.active ? 'Active string: <b>' + h(d.active) + '</b>. ' + (act && act.status === 'Approved' ? 'Mark it as searched before you paste the results page.' : 'Pages you paste now are linked to it.')
        : 'No approved string yet. Pages you paste are saved as "String not recorded".') + '</div></div>'
      + '<button class="btn btn-o" data-ra="new">New string</button></div>'
      + '<div data-ra-form></div><div class="ra-err" data-ra-msg role="alert"></div>'
      + (d.loading ? '<div class="ra-sub">Old screenings are still being loaded, so the numbers can change.</div>' : '')
      + '<div>' + (d.strings.map(stringHtml).join('') || '<div class="ra-sub" style="padding:10px 0">No search strings for this job yet.</div>') + '</div>'
      + (d.total > 10 ? '<div class="ra-btns"><button class="btn btn-o" data-ra="prev"' + (offset ? '' : ' disabled') + '>Newer</button><span>' + (offset + 1) + ' to ' + Math.min(offset + 10, d.total) + ' of ' + d.total + '</span>'
        + '<button class="btn btn-o" data-ra="next"' + (offset + 10 < d.total ? '' : ' disabled') + '>Older</button></div>' : '')
      + (d.analyses.length ? '<div class="ra-sec">Screened pages</div><div class="ra-sub">Wrong string? Pick the right one.</div>' + d.analyses.map(function (a) {
        return '<div class="ra-a"><div>' + h(when(a.started_at)) + '<div class="ra-res">' + resultLine(a.results) + '</div></div>'
          + '<select data-ra-link="' + a.analysis_id + '" aria-label="Search string of this screening"><option value="0">String not recorded</option>'
          + d.choices.map(function (c) { return '<option value="' + c.id + '"' + (c.id === a.string_id ? ' selected' : '') + '>' + h(c.number) + '</option>'; }).join('') + '</select></div>';
      }).join('') : '');

    var msg = box.querySelector('[data-ra-msg]'), slot = box.querySelector('[data-ra-form]');
    async function send(btn, method, path, body) {
      msg.textContent = ''; if (btn) btn.disabled = true;
      var r = await req(method, path, body);
      if (r && r.ok) { draw(box, mid, method === 'POST' && path === '/ra/strings' ? 0 : offset); return true; }
      if (btn) btn.disabled = false;
      return (r && r.error) || 'Could not save. Please try again.';
    }
    function openForm(s, mode) {
      slot.innerHTML = formHtml(d, s, mode);
      var f = slot.querySelector('form');
      f.querySelector('[data-ra="cancel"]').onclick = function () { slot.innerHTML = ''; };
      f.onsubmit = async function (e) {
        e.preventDefault();
        var b = { mandate_id: mid };
        ['family', 'text', 'filters', 'angle', 'reason'].forEach(function (k) { if (f.elements[k]) b[k] = f.elements[k].value; });
        if (mode === 'correct') b.replaces = s.id;
        var ok = await send(f.querySelector('[type=submit]'), mode === 'edit' ? 'PUT' : 'POST', '/ra/strings' + (mode === 'edit' ? '/' + s.id : ''), b);
        if (ok !== true) f.querySelector('.ra-err').textContent = ok;
      };
      (f.elements.family && !s ? f.elements.family : f.elements.text).focus();
    }
    box.onclick = async function (e) {
      var btn = e.target.closest('[data-ra]'); if (!btn) return;
      var a = btn.getAttribute('data-ra'), row = btn.closest('[data-id]');
      var s = row && d.strings.filter(function (x) { return String(x.id) === row.getAttribute('data-id'); })[0], r = true;
      if (a === 'new') openForm(null, 'new');
      else if (a === 'edit' || a === 'correct') openForm(s, a);
      else if (a === 'prev') draw(box, mid, Math.max(0, offset - 10));
      else if (a === 'next') draw(box, mid, offset + 10);
      else if (a === 'approve') r = await send(btn, 'POST', '/ra/strings/' + s.id + '/approve', { confirmed: true, text: s.text });
      else if (a === 'reject') r = await send(btn, 'POST', '/ra/strings/' + s.id + '/reject', {});
      else if (a === 'searched') r = await send(btn, 'POST', '/ra/strings/' + s.id + '/searched', { total_results: row.querySelector('[data-ra-total]').value });
      if (r !== true) { msg.textContent = r; msg.scrollIntoView({ block: 'nearest' }); }
    };
    box.querySelectorAll('[data-ra-link]').forEach(function (sel) {
      sel.onchange = async function () {
        var r = await send(sel, 'POST', '/ra/analyses/' + sel.getAttribute('data-ra-link') + '/link', { string_id: +sel.value });
        if (r !== true) { msg.textContent = r; msg.scrollIntoView({ block: 'nearest' }); }
      };
    });
  }

  window.RASearch = { mount: mount, css: css, esc: h, admin: admin, when: when };      // helpers: ra-rules-ui.js
})();
