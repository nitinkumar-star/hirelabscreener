/* HireLab — Call Desk inside the main app  (modules/call_desk.py)
 *   - "Position team" card on Mandate Setup: owner / sourcers / callers / who calls new profiles
 *   - "Calls" line on the candidate profile: caller, next call, history, fix a time, change caller
 *   - the count on the Call Desk menu item
 * Everything is drawn from the server's answer, including what the user may do.
 */
(function(){
  'use strict';
  if (window.CallDesk) return;
  var CD = window.CallDesk = {};
  function esc(s){ return String(s == null ? '' : s).replace(/[&<>"']/g, function(c){ return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]; }); }
  function api(method, path, body){
    return fetch('/api' + path, {method: method, credentials: 'same-origin', headers: body ? {'Content-Type': 'application/json'} : {},
      body: body ? JSON.stringify(body) : undefined}).then(function(r){ return r.json().then(function(j){ if (!r.ok) j.ok = false; return j; }); })
      .catch(function(){ return {ok: false, error: 'Could not reach the server. Try again.'}; });
  }
  function say(ok, m){ if (typeof window.toast === 'function') window.toast(ok ? '&#10003;' : '&#9888;&#65039;', esc(m)); else if (!ok) alert(m); }
  function opts(team, sel){ return team.map(function(u){ return '<option value="' + u.id + '"' + (u.id === sel ? ' selected' : '') + '>' + esc(u.name) + '</option>'; }).join(''); }

  // ── Mandate Setup card ──────────────────────────────────────────────────
  CD.team = async function(mid){
    var box = document.getElementById('cd-team'); if (!box) return;
    draw(box, mid, await api('GET', '/mandates/' + mid + '/call-team'));
  };
  function draw(box, mid, r){
    if (!r.ok) { box.innerHTML = '<div style="font-size:12px;color:#A32D2D">' + esc(r.error || 'Could not load the team.') + '</div>'; return; }
    var nm = {}; r.team.forEach(function(u){ nm[u.id] = u.name; });
    var h = '<div style="font-size:13px;margin-bottom:10px">Owner: <b>' + esc(r.owner.name || 'nobody yet') + '</b></div>';
    var old = r.waiting ? '<label style="display:block;font-size:12.5px;margin:10px 0"><input type="checkbox" id="cd-old"> Also give the caller the ' + r.waiting + ' profile' + (r.waiting === 1 ? '' : 's') + ' already here that nobody has called</label>' : '';
    if (r.can.manage) {
      h += '<table style="width:100%;font-size:13px;border-collapse:collapse"><thead><tr style="text-align:left;color:var(--muted);font-size:12px"><th style="padding:4px 0">Team member</th><th>Sourcer</th><th>Caller</th></tr></thead><tbody>'
        + r.team.map(function(u){ return '<tr style="border-top:1px solid var(--line)"><td style="padding:6px 0">' + esc(u.name) + '</td>'
          + '<td><input type="checkbox" class="cd-s" value="' + u.id + '" aria-label="' + esc(u.name) + ' sources"' + (r.sourcer_ids.indexOf(u.id) >= 0 ? ' checked' : '') + '></td>'
          + '<td><input type="checkbox" class="cd-c" value="' + u.id + '" aria-label="' + esc(u.name) + ' calls"' + (r.caller_ids.indexOf(u.id) >= 0 ? ' checked' : '') + '></td></tr>'; }).join('') + '</tbody></table>'
        + '<div class="fg-row" style="margin-top:12px"><label for="cd-def">New profiles go to</label><select class="inp" id="cd-def"><option value="0">Pick a caller</option>' + opts(r.team, r.default_caller_id) + '</select></div>'
        + old + '<button class="btn btn-g" data-cd="team-save">Save team</button>';
    } else {
      h += '<div style="font-size:13px;line-height:1.8">Sourcers: <b>' + esc(r.sourcer_ids.map(function(i){ return nm[i]; }).join(', ') || 'none') + '</b><br>Callers: <b>' + esc(r.caller_ids.map(function(i){ return nm[i]; }).join(', ') || 'none') + '</b></div>';
      if (r.can.set_caller) h += '<div class="fg-row" style="margin-top:12px"><label for="cd-def">New profiles go to</label><select class="inp" id="cd-def"><option value="0">Pick a caller</option>' + opts(r.team, r.default_caller_id) + '</select></div>'
        + '<div style="font-size:12px;color:var(--muted);margin:-4px 0 8px">Candidates who have already been contacted stay with their caller.</div>' + old + '<button class="btn btn-g" data-cd="caller-save">Save caller</button>';
      else if (r.default_caller_name) h += '<div style="font-size:13px;margin-top:4px">New profiles go to <b>' + esc(r.default_caller_name) + '</b></div>';
    }
    box.innerHTML = h; box.setAttribute('data-mid', mid);
  }
  async function saveTeam(btn, all){
    var box = document.getElementById('cd-team'), mid = +box.getAttribute('data-mid'), def = +document.getElementById('cd-def').value, o = document.getElementById('cd-old');
    var ids = function(c){ return [].slice.call(box.querySelectorAll(c + ':checked')).map(function(x){ return +x.value; }); };
    if (!all && !def) return say(false, 'Pick a caller first.');
    btn.disabled = true;
    var r = all ? await api('PUT', '/mandates/' + mid + '/call-team', {sourcer_ids: ids('.cd-s'), caller_ids: ids('.cd-c'), default_caller_id: def, include_existing: !!(o && o.checked)})
                : await api('PUT', '/mandates/' + mid + '/call-team/caller', {caller_id: def, include_existing: !!(o && o.checked)});
    btn.disabled = false;
    if (!r.ok) return say(false, r.error || 'Could not save.');
    draw(box, mid, r);
    say(true, r.default_caller_name ? 'Saved. New profiles go to ' + r.default_caller_name + '.' : 'Saved. This position has no caller yet.');
  }

  // ── Candidate profile line ──────────────────────────────────────────────
  CD.candidate = async function(cid){
    var host = document.getElementById('status-tags-' + cid); if (!host) return;
    var r = await api('GET', '/candidates/' + cid + '/calls');
    host = document.getElementById('status-tags-' + cid); if (!host || !host.parentNode) return;
    var box = document.getElementById('cd-cand-' + cid);
    if (!r.ok || !r.position) { if (box) box.remove(); return; }
    if (!r.caller.id && !r.open && !r.history.length && !r.can.set_caller) { if (box) box.remove(); return; }
    if (!box) { box = document.createElement('div'); box.id = 'cd-cand-' + cid; box.style.cssText = 'margin-top:8px;font-size:12.5px;line-height:1.7'; host.parentNode.insertBefore(box, host.nextSibling); }
    box._cd = r;
    var lk = 'background:none;border:0;padding:0;margin-left:8px;color:#0F6E56;font:inherit;font-weight:600;cursor:pointer;text-decoration:underline';
    var h = 'Caller: <b>' + esc(r.caller.name || 'none') + '</b>' + (r.can.set_caller ? '<button style="' + lk + '" data-cd="pick" data-c="' + cid + '">' + (r.caller.id ? 'Change' : 'Pick') + '</button>' : '');
    if (r.sourcer.name) h += ' &nbsp; Sourced by: <b>' + esc(r.sourcer.name) + '</b>';
    if (r.open) h += '<br>Next call: <b' + (r.open.late ? ' style="color:#B3261E"' : '') + '>' + esc(r.open.due) + (r.open.late ? ' (late)' : '') + '</b>';
    if (r.can.schedule && r.caller.id) h += (r.open ? '' : '<br>') + '<button style="' + lk + (r.open ? '' : ';margin-left:0') + '" data-cd="time" data-c="' + cid + '">' + (r.open ? 'Change time' : 'Fix a call') + '</button>';
    if (r.can.whatsapp) h += '<button style="' + lk + '" data-cd="wa" data-c="' + cid + '">WhatsApp chat</button>';
    if (r.history.length) h += '<details style="margin-top:2px"><summary style="cursor:pointer">' + r.history.length + ' call' + (r.history.length === 1 ? '' : 's') + ' made, last: ' + esc(r.history[0].outcome_label) + '</summary>'
      + r.history.map(function(t){ return '<div><b>' + esc(t.outcome_label) + '</b>' + (t.outcome_note ? ': ' + esc(t.outcome_note) : '') + ' <span style="color:var(--muted)">' + esc(t.done) + (t.done_by ? ', ' + esc(t.done_by) : '') + '</span></div>'; }).join('')
      + r.moves.map(function(m){ return '<div style="color:var(--muted)">Caller changed' + (m.from ? ' from ' + esc(m.from) : '') + ' to ' + esc(m.to || 'nobody') + ', ' + esc(m.at) + (m.by ? ', by ' + esc(m.by) : '') + '</div>'; }).join('') + '</details>';
    box.innerHTML = h + '<div data-form></div>';
  };
  function form(cid, what){
    var box = document.getElementById('cd-cand-' + cid), r = box._cd, f = box.querySelector('[data-form]');
    if (f.getAttribute('data-form') === what) { f.innerHTML = ''; f.setAttribute('data-form', ''); return; }
    f.setAttribute('data-form', what);
    f.innerHTML = '<div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-top:6px">' + (what === 'pick'
      ? '<select class="inp" style="width:auto" aria-label="Caller"><option value="0">Pick a caller</option>' + opts(r.team, r.caller.id) + '</select>'
      : '<input class="inp" style="width:auto" type="datetime-local" aria-label="Call time"><input class="inp" style="width:220px" type="text" maxlength="500" placeholder="Note for the caller" aria-label="Note for the caller">')
      + '<button class="btn btn-g" data-cd="' + what + '-save" data-c="' + cid + '">Save</button></div>';
  }
  async function saveForm(btn, cid, what){
    var f = btn.closest('[data-form]'), i = f.querySelectorAll('select,input'), r;
    if (what === 'pick' && !+i[0].value) return say(false, 'Pick a caller first.');
    if (what === 'time' && !i[0].value) return say(false, 'Pick a date and time for the call.');
    btn.disabled = true;
    r = what === 'pick' ? await api('PUT', '/candidates/' + cid + '/caller', {caller_id: +i[0].value})
                        : await api('POST', '/candidates/' + cid + '/calls', {due_at: i[0].value, note: i[1].value});
    btn.disabled = false;
    if (!r.ok) return say(false, r.error || 'Could not save.');
    say(true, what === 'pick' ? 'Caller: ' + r.caller.name : 'Call fixed for ' + r.due);
    CD.candidate(cid); CD.count();
  }
  document.addEventListener('click', function(e){
    var b = e.target.closest && e.target.closest('[data-cd]'); if (!b) return;
    e.preventDefault();
    var a = b.getAttribute('data-cd'), c = +b.getAttribute('data-c');
    if (a === 'team-save') saveTeam(b, true);
    else if (a === 'caller-save') saveTeam(b, false);
    else if (a === 'wa') { if (window.hlOpenPage) hlOpenPage('/wa-inbox', '?cand=' + c); else location.href = '/wa-inbox?cand=' + c; }
    else if (a === 'pick' || a === 'time') form(c, a);
    else saveForm(b, c, a.replace('-save', ''));
  });

  // ── Count on the menu item ──────────────────────────────────────────────
  CD.count = async function(){
    var el = document.getElementById('sb-calldesk');
    if (!el || typeof S === 'undefined' || !S || !S.currentUser || S.currentUser.role === 'freelancer_sourcer') return;
    var r = await api('GET', '/call-desk/count'), b = document.getElementById('cd-count');
    if (!r.ok || !r.today) { if (b) b.remove(); return; }
    if (!b) { b = document.createElement('span'); b.id = 'cd-count'; el.appendChild(b); }
    b.style.cssText = 'margin-left:auto;font-size:11px;font-weight:700;padding:1px 8px;border-radius:9px;' + (r.late ? 'background:#FDECEA;color:#B3261E' : 'background:#E6F4EE;color:#0F6E56');
    b.textContent = r.today; b.title = r.today + ' calls today' + (r.late ? ', ' + r.late + ' due now' : '');
  };
  CD.waCount = async function(){
    var el = document.getElementById('sb-wainbox');
    if (!el || typeof S === 'undefined' || !S || !S.currentUser || S.currentUser.role === 'freelancer_sourcer') return;
    var r = await api('GET', '/wa-desk/count'), b = document.getElementById('wa-count');
    if (!r.ok || !r.unread) { if (b) b.remove(); return; }
    if (!b) { b = document.createElement('span'); b.id = 'wa-count'; el.appendChild(b); }
    b.style.cssText = 'margin-left:auto;font-size:11px;font-weight:700;padding:1px 8px;border-radius:9px;background:#E6F4EE;color:#0F6E56';
    b.textContent = r.unread; b.title = r.unread + ' chat' + (r.unread === 1 ? '' : 's') + ' waiting for your reply';
  };
  setTimeout(function(){ CD.count(); CD.waCount(); }, 3000);
  setInterval(function(){ if (document.visibilityState === 'visible') { CD.count(); CD.waCount(); } }, 60000);

  function hook(){
    var f = window.renderProfileDetail;
    if (typeof f !== 'function' || f.__cd) return;
    var g = function(c){ var r = f.apply(this, arguments); try { if (c && c.id) setTimeout(function(){ CD.candidate(c.id); }, 250); } catch(e){} return r; };
    for (var k in f) g[k] = f[k];
    g.__cd = true; window.renderProfileDetail = g;
  }
  // this file loads in <head>, before the app's own functions exist
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', hook); else hook();
})();
