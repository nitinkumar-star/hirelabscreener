/*
 * Screening rules of a job on three levels (Research Agent, Wave 2). Server: modules/ra_rules.py.
 * A card in the RA tab of a job (ra-desk-ui.js), for company admins only. Uses the look and helpers of ra-ui.js.
 * RARules.mount(mandateId, hostElement)
 */
(function () {
  'use strict';
  var h, when;
  var LV = [['position', 'This job'], ['family', 'Family'], ['all', 'All positions']];
  var VIA = { extension: ' in the extension', 'candidate chat': ' in the candidate chat', claude: ' through Claude' };

  function by(r) { return 'v' + r.version + (r.changed_by ? ', ' + h(r.changed_by) : '') + (VIA[r.changed_via] || '') + ', ' + when(r.changed_at); }

  function ruleHtml(r) {
    var on = r.status === 'active';
    return '<div class="ra-a" data-rule="' + r.id + '"><div style="flex:1 1 260px;min-width:0;overflow-wrap:anywhere' + (on ? '' : ';color:#667085') + '">'
      + (on ? '' : '<span class="ra-tag">Off</span> ') + h(r.text) + '<div class="ra-sub">' + by(r) + '</div><div data-slot></div></div>'
      + '<div class="ra-btns" style="margin:0"><button class="btn btn-o" data-rr="edit">Edit</button>'
      + '<button class="btn btn-o" data-rr="' + (on ? 'off' : 'on') + '">' + (on ? 'Switch off' : 'Switch on') + '</button>'
      + '<button class="btn btn-o" data-rr="old">History</button></div></div>';
  }

  function levelHtml(d, lv, name) {
    var note = lv === 'position' ? '' : lv === 'all' ? 'Used on all jobs (' + d.jobs.all + ' active now).'
      : d.family ? 'Used on every ' + h(d.family) + ' job (' + d.jobs.family + ' active now).' : '';
    var head = '<div class="ra-line" style="margin-top:16px"><span class="ra-sec" style="margin:0">' + name + (lv === 'family' && d.family ? ': ' + h(d.family) : '') + '</span>'
      + '<span class="ra-tag' + (d.active[lv] >= d.limits[lv] ? ' warn' : '') + '">' + d.active[lv] + ' of ' + d.limits[lv] + ' active</span></div>'
      + (note ? '<div class="ra-sub">' + note + '</div>' : '');
    if (lv === 'family') {
      head += '<div class="ra-btns"><input data-fam list="rr-fams" aria-label="Family of this job" placeholder="LV Sales" value="' + h(d.family || d.suggested_family) + '">'
        + '<datalist id="rr-fams">' + d.families.map(function (f) { return '<option value="' + h(f) + '">'; }).join('') + '</datalist>'
        + '<button class="btn ' + (d.family ? 'btn-o' : 'btn-g') + '" data-rr="family">' + (d.family ? 'Change family' : 'Use this family') + '</button>'
        + (d.family ? '' : '<span class="ra-sub">' + (d.suggested_family ? 'Taken from the search string. Confirm it to use the family rules.' : 'Choose the family to use family rules.') + '</span>') + '</div>';
      if (!d.family) return head;
    }
    return head + d.rules[lv].map(ruleHtml).join('')
      + '<form class="ra-btns" data-add="' + lv + '"><input name="t" style="flex:1 1 260px" aria-label="New rule" placeholder="New rule for ' + (lv === 'position' ? 'this job' : lv === 'all' ? 'all positions' : 'this family') + '">'
      + '<button class="btn btn-g" type="submit">Add rule</button></form>';
  }

  function suggestionHtml(s) {
    var place = { position: 'this job', family: 'the family', all: 'all positions' }[s.level];
    return '<div class="ra-s" data-rule="' + s.id + '"><div class="ra-line"><span class="ra-tag warn">Suggested for ' + place + '</span></div>'
      + (s.replaces ? '<div class="ra-res">Now: <s>' + h(s.old_text) + '</s></div>' : '')
      + '<div class="ra-res" style="overflow-wrap:anywhere">' + (s.replaces ? 'New: ' : '') + '<b>' + h(s.text) + '</b></div><div class="ra-sub">Reason: ' + h(s.reason) + '</div>'
      + (s.outdated ? '<div class="ra-err">The old rule was changed after this suggestion, so it cannot be approved.</div>' : '')
      + '<div class="ra-btns">' + (s.outdated ? '' : '<button class="btn btn-g" data-rr="approve">Approve</button>') + '<button class="btn btn-o" data-rr="reject">Reject</button></div></div>';
  }

  function conflictHtml(c) {
    var nm = { position: 'this job', family: 'family', all: 'all positions' };
    return '<div class="ra-a"><div style="overflow-wrap:anywhere"><span class="ra-tag warn">Conflict</span> ' + h(c.why)
      + '<div class="ra-res">1. ' + h(c.a_text) + ' <span class="ra-sub">(' + nm[c.a_level] + ')</span><br>2. ' + h(c.b_text) + ' <span class="ra-sub">(' + nm[c.b_level] + ')</span></div>'
      + '<b>' + (c.wins ? 'Rule ' + (c.wins === c.a ? 1 : 2) + ' is used.' : 'Both are on the same level. Change one or switch it off.') + '</b></div></div>';
  }

  async function mount(mid, host) {
    if (!window.RASearch || !RASearch.admin()) return;
    h = RASearch.esc; when = RASearch.when; RASearch.css();
    var old = document.getElementById('rr-card-' + mid); if (old) old.remove();
    var box = document.createElement('div'); box.className = 'ra-card'; box.id = 'rr-card-' + mid;
    box.innerHTML = '<div class="ra-h">Screening rules</div><div class="ra-sub">Loading&hellip;</div>';
    host.appendChild(box);
    draw(box, mid);
  }

  async function draw(box, mid, say) {
    var d = await req('GET', '/ra/mandate/' + mid + '/rules');
    if (!d || !d.ok) { box.innerHTML = '<div class="ra-h">Screening rules</div><div class="ra-err">' + h((d && d.error) || 'Could not load the rules.') + '</div>'; return; }
    box.innerHTML = '<div class="ra-h">Screening rules</div><div class="ra-sub">The screening AI reads the active rules by itself. ' + h(d.order) + '</div>'
      + '<div class="ra-err" data-msg role="alert">' + h(say || '') + '</div>'
      + ((d.client_limits || []).length ? '<div class="ra-sec">Client limits' + (d.client_limits_on ? '' : ' (not checked yet: switch it on in MA Desk)') + '</div><div class="ra-sub">' + d.client_limits.map(h).join('<br>') + '</div>' : '')
      + d.suggestions.map(suggestionHtml).join('') + d.conflicts.map(conflictHtml).join('')
      + (d.conflicts_checked ? '' : '<div class="ra-btns"><button class="btn btn-o" data-rr="check">Check for conflicts</button><span class="ra-sub">The rules changed since the last check.</span></div>')
      + LV.map(function (l) { return levelHtml(d, l[0], l[1]); }).join('');
    var msg = box.querySelector('[data-msg]');
    function fail(t) { msg.textContent = t; msg.scrollIntoView({ block: 'nearest' }); }

    async function send(btn, method, path, body, check) {
      msg.textContent = ''; if (btn) btn.disabled = true;
      var r = await req(method, path, body);
      if (!r || !r.ok) { if (btn) btn.disabled = false; fail((r && r.error) || 'Could not save. Please try again.'); return false; }
      if (check) {                                          // the rule is saved; now one small AI check
        msg.textContent = 'Saved. Checking for conflicts\u2026';
        var c = await req('POST', '/ra/mandate/' + mid + '/rules/check', {});
        await draw(box, mid, c && c.ok ? '' : (c && c.error) || 'The rule is saved. The conflict check did not run.');
      } else await draw(box, mid);
      return true;
    }
    box.querySelectorAll('[data-add]').forEach(function (f) {
      f.onsubmit = function (e) {
        e.preventDefault();
        send(f.querySelector('button'), 'POST', '/ra/rules', { level: f.getAttribute('data-add'), mandate_id: mid, text: f.elements.t.value }, true);
      };
    });
    box.onclick = async function (e) {
      var btn = e.target.closest('[data-rr]'); if (!btn) return;
      var a = btn.getAttribute('data-rr'), row = btn.closest('[data-rule]'), id = row && row.getAttribute('data-rule');
      var slot = row && row.querySelector('[data-slot]');
      if (a === 'check') send(btn, 'POST', '/ra/mandate/' + mid + '/rules/check', {});
      else if (a === 'family') send(btn, 'POST', '/ra/mandate/' + mid + '/family', { family: box.querySelector('[data-fam]').value });
      else if (a === 'on' || a === 'off') send(btn, 'PUT', '/ra/rules/' + id, { status: a === 'on' ? 'active' : 'off' }, a === 'on');
      else if (a === 'approve') send(btn, 'POST', '/ra/rules/' + id + '/approve', {}, true);
      else if (a === 'reject') send(btn, 'POST', '/ra/rules/' + id + '/reject', {});
      else if (a === 'cancel') slot.innerHTML = '';
      else if (a === 'restore') send(btn, 'POST', '/ra/rules/' + id + '/restore', { version: +btn.getAttribute('data-v') }, true);
      else if (a === 'edit') {
        var r = [].concat(d.rules.position, d.rules.family, d.rules.all).filter(function (x) { return String(x.id) === id; })[0];
        slot.innerHTML = '<form class="ra-btns"><textarea aria-label="Rule" style="width:100%;min-height:60px">' + h(r.text) + '</textarea>'
          + '<button class="btn btn-g" type="submit">Save</button><button class="btn btn-o" type="button" data-rr="cancel">Cancel</button></form>';
        slot.querySelector('textarea').focus();
        slot.querySelector('form').onsubmit = function (ev) {
          ev.preventDefault();
          send(slot.querySelector('[type=submit]'), 'PUT', '/ra/rules/' + id, { text: slot.querySelector('textarea').value }, true);
        };
      } else if (a === 'old') {
        if (slot.innerHTML) { slot.innerHTML = ''; return; }
        var v = await req('GET', '/ra/rules/' + id);
        if (!v || !v.ok) return fail((v && v.error) || 'Could not load the history.');
        slot.innerHTML = v.versions.map(function (x) {
          return '<div class="ra-a"><div style="flex:1 1 220px;overflow-wrap:anywhere">' + h(x.text) + '<div class="ra-sub">v' + x.version + ', ' + h(x.event) + (x.by ? ' by ' + h(x.by) : '') + (VIA[x.via] || '') + ', ' + when(x.created_at) + '</div></div>'
            + (x.text === v.rule.text ? '' : '<button class="btn btn-o" data-rr="restore" data-v="' + x.version + '">Restore</button>') + '</div>';
        }).join('');
      }
    };
  }

  window.RARules = { mount: mount };
})();
