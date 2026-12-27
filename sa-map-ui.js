/*
 * Naukri Talent Map (#naukri-map): people seen in Naukri screenings, by function and product. Company admins only.
 * Server: modules/sa_map.py, modules/sa_map_admin.py. Look and helpers: ra-ui.js.
 *   NaukriMap.open()
 */
(function () {
  'use strict';
  var h, KEYS = ['show', 'function', 'product', 'company', 'city', 'exp_min', 'exp_max', 'seen_since', 'q'];
  var CSS = '.nm-f{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:10px;margin-top:10px}.nm-f label{display:grid;gap:4px;font-size:12px;color:#475467;min-width:0}'
    + '.nm-f input,.nm-f select,.nm-e select{width:100%;min-width:0;box-sizing:border-box}.nm-f .wide{grid-column:1/-1}.nm-tabs{display:flex;gap:8px;flex-wrap:wrap;margin-top:12px}'
    + '.nm-two{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:14px}.nm-link{background:none;border:0;padding:3px 0;color:#0f6e56;font:inherit;cursor:pointer;text-align:left;overflow-wrap:anywhere}'
    + '.nm-link:hover{text-decoration:underline}.nm-n{display:flex;justify-content:space-between;gap:10px;font-size:13px;border-top:1px solid #f2f4f7}.nm-n span{padding:3px 0;font-variant-numeric:tabular-nums}'
    + '.nm-e{display:grid;gap:10px;margin-top:10px;padding:12px;border:1px solid #eaecf0;border-radius:10px}.nm-e label{font-size:12px;color:#475467}.nm-p{display:flex;flex-wrap:wrap;gap:4px 14px}'
    + '.nm-p label{display:flex;gap:6px;align-items:center;font-size:13px;color:#344054}.nm-t{overflow-x:auto}.nm-t table{border-collapse:collapse;font-size:12.5px;min-width:620px;width:100%}'
    + '.nm-t td,.nm-t th{text-align:left;padding:6px 8px;border-top:1px solid #f2f4f7}';

  function n(v) { return Number(v || 0).toLocaleString('en-IN'); }
  function err(r) { return (r && r.error) || 'Could not do this. Please try again.'; }
  function tag(t, cls) { return '<span class="ra-tag' + (cls ? ' ' + cls : '') + '">' + t + '</span>'; }
  function options(o, now, first) {
    return '<option value="">' + first + '</option>' + Object.keys(o).map(function (k) { return '<option value="' + k + '"' + (k === now ? ' selected' : '') + '>' + h(o[k]) + '</option>'; }).join('');
  }
  function query(st) { return KEYS.concat('offset').filter(function (k) { return st[k]; }).map(function (k) { return k + '=' + encodeURIComponent(st[k]); }).join('&'); }

  function filters(d, st) {
    function box(k, label, type, ph) { return '<label>' + label + '<input name="' + k + '" type="' + (type || 'text') + '" value="' + h(st[k]) + '"' + (ph ? ' placeholder="' + ph + '"' : '') + (type === 'number' ? ' min="0" max="60" step="0.5"' : '') + '></label>'; }
    var p = Object.assign({}, d.products, { none: 'Not shown on the card' });
    return '<form data-f class="nm-f"><label class="wide">Search<input name="q" type="search" value="' + h(st.q) + '" placeholder="business development LV Pune"></label>'
      + '<label>Function<select name="function">' + options(d.functions, st.function, 'All functions') + '</select></label><label>Product<select name="product">' + options(p, st.product, 'All products') + '</select></label>'
      + box('company', 'Company') + box('city', 'City') + box('exp_min', 'Experience from', 'number') + box('exp_max', 'Experience to', 'number') + box('seen_since', 'Seen since', 'date')
      + '<div class="ra-btns wide" style="margin:0"><button class="btn btn-g">Find</button><button class="btn btn-o" type="button" data-nm="clear">Clear</button></div></form>';
  }
  function editor(d, x) {
    return '<form class="nm-e" data-e><label>Function<select name="function">' + options(d.functions, x.tag.function, 'Choose a function') + '</select></label>'
      + '<div><div class="ra-sub">Products, up to 4. None ticked means not shown.</div><div class="nm-p">' + Object.keys(d.products).map(function (k) {
        return '<label><input type="checkbox" name="p" value="' + k + '"' + (x.tag.products.indexOf(k) >= 0 ? ' checked' : '') + '>' + h(d.products[k]) + '</label>'; }).join('') + '</div></div>'
      + '<div data-hist class="ra-sub"></div><div class="ra-btns" style="margin:0"><button class="btn btn-g">Save tag</button><button class="btn btn-o" type="button" data-nm="close">Cancel</button><span class="ra-err" role="alert"></span></div></form>';
  }
  function row(x) {
    var t = x.tag, ai = t.ai_says, by = { admin: 'set by you', ai: 'from the AI', skills: 'a guess from the key skills', ai_check: 'a guess by the AI' };
    return '<div class="ra-s" data-p="' + x.person_id + '"><div style="overflow-wrap:anywhere"><b>' + h(x.name) + '</b>' + (x.title || x.company ? ', ' + h([x.title, x.company].filter(Boolean).join(' at ')) : '')
      + (x.experience != null ? ', ' + h(x.experience) + ' yrs' : '') + (x.city ? ', ' + h(x.city) : '') + '</div>'
      + '<div class="ra-line" style="margin-top:6px">' + tag(h(t.function_name) + (by[t.function_from] ? ' (' + by[t.function_from] + ')' : ''), t.function && !t.guess ? 'on' : 'warn') + t.product_names.map(function (p) { return tag(h(p)); }).join('')
      + (x.no_current_job ? tag('No current job shown, this is the last job', 'warn') : '') + (x.maybe_seen_twice ? tag('Possibly the same person as another record', 'warn') : '')
      + (x.in_ats ? tag('In the ATS: ' + h([x.in_ats.job, x.in_ats.client, x.in_ats.stage].filter(Boolean).join(', ')), 'on') : tag('Seen on Naukri, CV not opened')) + '</div>'
      + (x.previous_company || x.key_skills ? '<div class="ra-res" style="overflow-wrap:anywhere">' + h([x.previous_company && 'Before: ' + x.previous_company, x.key_skills].filter(Boolean).join('. ')) + '</div>' : '')
      + '<div class="ra-sub">Last seen ' + h(x.last_seen) + '. Found by: ' + h(x.searches.join('; ')) + (x.more_searches ? ' and ' + x.more_searches + ' more' : '') + '</div>'
      + (ai ? '<div class="ra-res"><b>Check tag.</b> The AI says: ' + h([ai.function || 'function not clear'].concat(ai.products.length ? ai.products : ['product not shown']).join(', ')) + '</div>' : '')
      + '<div class="ra-btns">' + (t.guess ? '<button class="btn btn-g" data-nm="keep">The guess is right</button>' : '') + (ai ? (t.guess ? '' : '<button class="btn btn-g" data-nm="keep">Keep the title\u2019s tag</button>') + '<button class="btn btn-o" data-nm="ai">Use the AI\u2019s tag</button>' : '')
      + '<button class="btn btn-o" data-nm="edit">Change tag</button><button class="btn btn-o" data-nm="del">Delete this person</button><span class="ra-err" role="alert"></span></div><div data-slot></div></div>';
  }
  function counts(list, key, title) {
    return '<div><div class="ra-sec">' + title + '</div>' + (list.map(function (x) {
      return '<div class="nm-n"><button class="nm-link" data-nm="by" data-k="' + key + '" data-v="' + h(x.name) + '">' + h(x.name) + '</button><span>' + n(x.people) + '</span></div>'; }).join('') || '<div class="ra-sub">Nobody here.</div>') + '</div>';
  }
  function waiting(d) {
    return d.waiting.length ? '<div class="ra-card"><div class="ra-h">Tag changes suggested by Claude (' + d.waiting.length + ')</div>' + d.waiting.map(function (w) {
      return '<div class="ra-s"><div style="overflow-wrap:anywhere"><b>' + h(w.name) + '</b>, ' + h([w.title, w.company].filter(Boolean).join(' at ')) + '</div><div class="ra-res">Now: ' + h(w.now.join(', ')) + '<br>Suggested: <b>' + h(w['new'].join(', '))
        + '</b></div><div class="ra-sub">' + h(w.reason) + '</div><div class="ra-btns"><button class="btn btn-g" data-nm="yes" data-id="' + w.id + '">Yes, change</button><button class="btn btn-o" data-nm="no" data-id="' + w.id + '">No</button><span class="ra-err" role="alert"></span></div></div>';
    }).join('') + '</div>' : '';
  }
  function aiCard(a) {
    var c = a.last_comparison;
    function v(x) { return h(x[0] + ' ' + (x[1] == null ? '' : x[1])); }
    return '<details class="ra-card" data-ai' + (a.open ? ' open' : '') + '><summary><b>AI tags in new screenings: ' + (a.on ? 'ON' : 'OFF') + '</b></summary>'
      + '<div class="ra-sub">When ON, the screening AI also names the function and product of each card, in the same answer. It helps with titles such as "Deputy Manager". The answer gets a little longer, so each card costs slightly more.</div>'
      + (c ? '<div class="ra-res">Compared on ' + c.cards + ' made-up cards, ' + h(RASearch.when(c.at)) + '.<br>Same way twice: ' + c.same_way_again.verdicts + ' verdicts differ, biggest score change ' + c.same_way_again.biggest_score_change
        + '.<br><b>With tags: ' + c.with_tags.verdicts + ' verdicts differ, biggest score change ' + c.with_tags.biggest_score_change + '.</b><br>Right function: ' + c.functions_right + ' of ' + c.cards + ', right product: ' + c.products_right + ' of ' + c.cards + '.</div>'
        + '<details><summary>Show the cards</summary><div class="nm-t" tabindex="0"><table><tr><th>Made-up card</th><th>Now</th><th>Again</th><th>With tags</th><th>AI tag</th></tr>' + c.rows.map(function (r) {
          return '<tr><td>' + h(r.title + ' at ' + r.company) + '</td><td>' + v(r.now) + '</td><td>' + v(r.again) + '</td><td>' + (r.now[0] !== r.with_tags[0] ? '<b>' + v(r.with_tags) + '</b>' : v(r.with_tags)) + '</td><td>' + h([r['function']].concat(r.products).join(', '))
            + (r.function_right && r.product_right ? '' : ' ' + tag('not right', 'warn')) + '</td></tr>'; }).join('') + '</table></div></details>' : '<div class="ra-res">Run the comparison first: 20 made-up cards are screened as now, as now again, and with tags. No real person is used and nothing changes.</div>')
      + '<div class="ra-btns"><button class="btn ' + (c ? 'btn-o' : 'btn-g') + '" data-nm="compare">' + (c ? 'Compare again' : 'Compare on made-up cards') + '</button>'
      + (c || a.on ? '<button class="btn ' + (a.on ? 'btn-o' : 'btn-g') + '" data-nm="switch">' + (a.on ? 'Switch OFF' : 'Switch ON') + '</button>' : '') + '<span class="ra-err" role="alert"></span></div></details>';
  }

  function nearCard(d, open) {
    var L = d.nearby.list, names = function (a) { return a.map(function (k) { return d.functions[k]; }).join(', '); };
    return '<details class="ra-card" data-near' + (open ? ' open' : '') + '><summary><b>Nearby functions: ' + (d.nearby.original ? 'the original list' : 'changed by you') + '</b></summary>'
      + '<div class="ra-sub">A person enters the map when their function is the function of the job, or near it. This list is only for this map. Matching Candidates does not change.</div>'
      + Object.keys(L).map(function (j) {
        return '<div class="ra-s" data-j="' + j + '" style="padding:6px 0"><div style="display:flex;justify-content:space-between;align-items:center;gap:12px"><div style="overflow-wrap:anywhere;min-width:0"><b>' + h(d.functions[j]) + ' job:</b> ' + (h(names(L[j])) || 'nothing is near it') + '</div>'
          + '<button class="nm-link" style="flex:none;padding:6px 0" data-nm="near" aria-label="Change nearby functions of ' + h(d.functions[j]) + '">Change</button></div><div data-slot></div></div>'; }).join('')
      + (d.nearby.original ? '' : '<div class="ra-s" data-j=""><div class="ra-btns"><button class="btn btn-o" data-nm="near-effect">Back to the original list</button><span class="ra-err" role="alert"></span></div><div data-effect></div></div>') + '</details>';
  }
  function nearEditor(d, j) {
    return '<div class="nm-e"><div class="nm-p">' + Object.keys(d.functions).filter(function (k) { return k !== j; }).map(function (k) {
      return '<label><input type="checkbox" value="' + k + '"' + (d.nearby.list[j].indexOf(k) >= 0 ? ' checked' : '') + '>' + h(d.functions[k]) + '</label>'; }).join('')
      + '</div><div class="ra-btns" style="margin:0"><button class="btn btn-g" data-nm="near-effect">Show the effect</button><button class="btn btn-o" data-nm="near-close">Cancel</button><span class="ra-err" role="alert"></span></div><div data-effect role="status"></div></div>';
  }
  function people(x) { return n(x) + (x === 1 ? ' person' : ' people'); }
  function delBox(x) {
    var li = ['Name, title, company, city, skills and tags', n(x.cards) + (x.cards === 1 ? ' Naukri card' : ' Naukri cards') + ' in ' + n(x.screenings) + (x.screenings === 1 ? ' screening' : ' screenings')];
    if (x.decisions) li.push(n(x.decisions) + ' of your Open / Skip decisions: the card text and reason');
    if (x.ai_instructions) li.push('Their lines in ' + n(x.ai_instructions) + ' saved AI instructions');
    if (x.checks) li.push('The notes of ' + n(x.checks) + ' SA checks and CV list entries');
    return '<div class="nm-e" data-del><div><b>Delete ' + h(x.name) + '?</b> This cannot be undone.</div><div class="ra-sub">This goes:<ul style="margin:4px 0 0 18px;padding:0">' + li.map(function (i) { return '<li>' + i + '</li>'; }).join('') + '</ul></div>'
      + '<div class="ra-sub">This stays: the counts of your reports, without the name. Backup files made earlier keep the data until those files are deleted. Notes written by hand are not searched. If the person is seen on Naukri again, they come back as a new person.</div>'
      + (x.in_ats ? '<div class="ra-res"><b>Also in the ATS:</b> ' + h([x.in_ats.job, x.in_ats.client, x.in_ats.stage].filter(Boolean).join(', ')) + '. That candidate and the CV are <b>not</b> deleted here.</div>' : '')
      + (x.same_name_other_people ? '<div class="ra-res">' + people(x.same_name_other_people) + ' with the same name will stay. If it is the same person, delete that record too.</div>' : '')
      + (x.same_name_not_sure ? '<div class="ra-res">' + n(x.same_name_not_sure) + ' saved cards have the same name but another company. They stay, because it is not certain that it is the same person.</div>' : '')
      + '<div class="ra-btns" style="margin:0"><button class="btn btn-o" style="color:#b42318!important;border-color:#b42318!important" data-nm="del-yes">Delete for good</button><button class="btn btn-o" data-nm="close">Cancel</button><span class="ra-err" role="alert"></span></div></div>';
  }
  function unclearCard(u, open) {
    if (!u) return '';
    return '<details class="ra-card" data-unclear' + (open ? ' open' : '') + '><summary><b>AI for unclear functions: ' + people(u.people) + ' to ask</b></summary>'
      + '<div class="ra-sub">The AI reads title, company and key skills. The name is not sent. Its answers appear under Check tag, and your own tags do not change. Nobody is sent twice.</div>'
      + (u.people ? '<div class="ra-res"><b>' + people(u.people) + ', ' + n(u.calls) + (u.calls === 1 ? ' AI call' : ' AI calls') + ', about \u20b9' + n(u.cost_inr) + ' at most</b> with ' + h(u.ai) + '. This is an estimate. Nothing is sent before you press the button.</div>' : '')
      + (u.tagged || u.no_answer ? '<div class="ra-sub">So far: ' + n(u.tagged) + ' got a function, ' + n(u.no_answer) + ' stayed unclear. Spent: \u20b9' + h(u.spent_inr.toFixed(2)) + '.</div>' : '')
      + (u.people ? '<div class="ra-btns"><button class="btn btn-g" data-nm="ask">Yes, run</button><button class="btn btn-o" data-nm="stop" style="display:none">Stop</button><span class="ra-sub" data-run role="status"></span><span class="ra-err" role="alert"></span></div>' : '') + '</details>';
  }

  async function draw(page, st) {
    var d = await req('GET', '/sa/map?' + query(st));
    if (!d || !d.ok) {
      if (page.querySelector('[data-f]')) { page.querySelector('[data-top]').textContent = err(d); return; }
      page.innerHTML = '<h2>Naukri Talent Map</h2><div class="ra-err">' + h(err(d)) + '</div>'; return;
    }
    var c = d.counts, show = st.show || 'map', shut = window.innerWidth < 700;
    d.ai.open = st.aiOpen;
    page.innerHTML = '<h2>Naukri Talent Map</h2><div class="ra-sub">People seen in your Naukri screenings whose function fits the job they were screened for, or is near it, for every product.</div><div class="ra-err" data-top role="alert"></div>'
      + (d.screenings_left_to_tag ? '<div class="ra-res">Saved screenings still to be tagged: ' + n(d.screenings_left_to_tag) + '. This runs by itself, without AI. Open the page again in a few minutes.</div>' : '')
      + waiting(d)
      + '<div class="ra-card">' + filters(d, st) + '<div class="nm-tabs">' + [['map', 'In the map', c.in_map], ['check', 'Check tag', c.check_tag], ['unclear', 'Function not clear', c.not_clear]].map(function (x) {
        return '<button class="btn ' + (x[0] === show ? 'btn-g' : 'btn-o') + '" data-nm="show" data-v="' + x[0] + '" aria-pressed="' + (x[0] === show) + '">' + x[1] + ' (' + n(x[2]) + ')</button>'; }).join('') + '</div>'
      + '<div class="ra-sub">All people seen: ' + n(c.everyone) + '. Those with another function stay in the search history of their job.</div>'
      + (d.jobs_without_function.length ? '<div class="ra-sub">The function of these jobs is not clear from their title, so their people cannot enter the map: ' + h(d.jobs_without_function.join(', ')) + '.</div>' : '') + '</div>'
      + '<details class="ra-card"' + (shut ? '' : ' open') + '><summary><b>Companies and cities</b></summary><div class="nm-two">' + counts(d.by_company, 'company', 'By company') + counts(d.by_city, 'city', 'By city') + '</div></details>'
      + '<div class="ra-card" data-list><div class="ra-h">People found: ' + n(d.total) + '</div>' + (d.people.map(row).join('') || '<div class="ra-sub">Nobody matches. Remove a filter or try fewer words.</div>')
      + (d.total > d.people.length ? '<div class="ra-btns"><button class="btn btn-o" data-nm="prev"' + (d.offset ? '' : ' disabled') + '>Previous</button><button class="btn btn-o" data-nm="next"' + (d.next_offset ? '' : ' disabled') + '>Next</button><span class="ra-sub">'
        + n(d.offset + 1) + ' to ' + n(d.offset + d.people.length) + '</span></div>' : '') + '</div>' + nearCard(d, st.nearOpen) + unclearCard(d.unclear_ai, st.askOpen) + aiCard(d.ai);
    var stop = false;
    var go = function (x) { return draw(page, Object.assign({}, st, { offset: 0 }, x)); };
    page.querySelector('[data-f]').onsubmit = function (e) {
      e.preventDefault(); var f = this.elements, x = {}; KEYS.slice(1).forEach(function (k) { x[k] = f[k].value.trim(); }); go(x);
    };
    page.onsubmit = async function (e) {
      if (!e.target.matches('[data-e]')) return; e.preventDefault();
      var f = e.target;
      await save(f, f.closest('[data-p]'), { 'function': f.elements['function'].value, products: [].slice.call(f.querySelectorAll('[name=p]:checked')).map(function (i) { return i.value; }) });
    };
    async function save(box, el, body) {
      var r = await req('POST', '/sa/map/' + el.getAttribute('data-p') + '/tag', body);
      if (!r || !r.ok) { box.querySelector('.ra-err').textContent = err(r); return false; }
      await draw(page, st); return true;
    }
    page.onclick = async function (e) {
      var b = e.target.closest('[data-nm]'); if (!b) return;
      var k = b.getAttribute('data-nm'), el = b.closest('[data-p]'), x = el && d.people.filter(function (p) { return p.person_id === +el.getAttribute('data-p'); })[0], box = b.closest('.ra-btns'), r;
      if (k === 'clear') return draw(page, { show: st.show });
      if (k === 'show') return go({ show: b.getAttribute('data-v') });
      if (k === 'by') { var y = {}; y[b.getAttribute('data-k')] = b.getAttribute('data-v'); return go(y); }
      if (k === 'prev' || k === 'next') { await go({ offset: k === 'next' ? d.next_offset : Math.max(0, d.offset - 40) }); page.querySelector('[data-list]').scrollIntoView({ block: 'start' }); return; }
      if (k === 'close') { el.querySelector('[data-slot]').innerHTML = ''; return; }
      if (k === 'edit') {
        var slot = el.querySelector('[data-slot]'); slot.innerHTML = editor(d, x); slot.querySelector('select').focus();
        r = await req('GET', '/sa/map/' + x.person_id + '/history');
        if (r && r.ok && r.history.length && slot.querySelector('[data-hist]')) slot.querySelector('[data-hist]').innerHTML = r.history.map(function (i) {
          return h({ done: 'Changed', suggested: 'Suggested', rejected: 'Suggestion refused' }[i.status]) + ' by ' + h(i.by) + ', ' + h(RASearch.when(i.at)) + ': ' + h(i.old.join(', ')) + ' &rarr; ' + h(i['new'].join(', ')); }).join('<br>');
        return;
      }
      if (k === 'near') { el = b.closest('[data-j]'); el.querySelector('[data-slot]').innerHTML = nearEditor(d, el.getAttribute('data-j')); el.querySelector('input').focus(); return; }
      if (k === 'near-close') { b.closest('[data-slot]').innerHTML = ''; return; }
      if (k === 'stop') { stop = true; b.disabled = true; b.textContent = 'Stopping after this call\u2026'; return; }
      b.disabled = true;
      if (k === 'del') {
        r = await req('GET', '/sa/map/' + x.person_id + '/delete'); b.disabled = false;
        if (!r || !r.ok) { box.querySelector('.ra-err').textContent = err(r); return; }
        el.querySelector('[data-slot]').innerHTML = delBox(r); el.querySelector('[data-del] [data-nm=close]').focus(); return;
      }
      if (k === 'del-yes') {
        r = await req('POST', '/sa/map/' + x.person_id + '/delete', { name: x.name });
        if (r && r.ok) return draw(page, st);
        b.disabled = false; box.querySelector('.ra-err').textContent = err(r); return;
      }
      if (k === 'near-effect' || k === 'near-save') {
        el = b.closest('[data-j]');
        var j = el.getAttribute('data-j'), eff = el.querySelector('[data-effect]'), body = j ? { 'function': j, nearby: [].slice.call(el.querySelectorAll('input:checked')).map(function (i) { return i.value; }) } : { original: true };
        body.save = k === 'near-save';
        r = await req('POST', '/sa/map/nearby', body);
        if (r && r.ok && body.save) return draw(page, Object.assign({}, st, { nearOpen: true, offset: 0 }));
        b.disabled = false;
        if (!r || !r.ok) { el.querySelector('.ra-err').textContent = err(r); return; }
        eff.innerHTML = '<div class="ra-res"><b>' + people(r.join) + ' will join the map, ' + people(r.leave) + ' will leave it.</b> Nobody is deleted.</div><div class="ra-btns" style="margin:0"><button class="btn btn-g" data-nm="near-save">Save the list</button></div>';
        el.onchange = function () { eff.innerHTML = ''; };       // another tick needs a new look at the effect
        return;
      }
      if (k === 'ask') {
        var goal = d.unclear_ai.people, sent = 0, found = 0, run = box.querySelector('[data-run]'), sb = box.querySelector('[data-nm=stop]');
        stop = false; b.style.display = 'none'; sb.style.display = ''; r = null;
        while (!stop && sent < goal && page.isConnected && page.offsetParent) {
          run.textContent = n(sent) + ' of ' + n(goal) + ' asked, ' + n(found) + ' got a function. Keep this page open.';
          r = await req('POST', '/sa/map/unclear/ask', { yes: true });
          if (!r || !r.ok || !r.asked) break;
          sent += r.asked; found += r.tagged;
        }
        if (!page.isConnected || !page.offsetParent) return;
        await draw(page, Object.assign({}, st, { askOpen: true }));
        if (!r || !r.ok) page.querySelector('[data-top]').textContent = err(r) + ' ' + n(sent) + ' people were asked before this.';
        return;
      }
      if (k === 'keep' || k === 'ai') {
        var a = x.tag.ai_says, keyOf = function (o, v) { return Object.keys(o).filter(function (i) { return o[i] === v; })[0]; };
        r = await save(box, el, k === 'keep' ? { 'function': x.tag['function'], products: x.tag.products }
          : { 'function': keyOf(d.functions, a['function']) || x.tag['function'], products: a.products.length ? a.products.map(function (v) { return keyOf(d.products, v); }) : x.tag.products });
        if (!r) b.disabled = false; return;
      }
      var was = b.textContent;
      if (k === 'compare') b.textContent = 'Comparing, up to a minute\u2026';
      r = k === 'compare' ? await req('POST', '/sa/map/ai/compare', {}) : k === 'switch' ? await req('POST', '/sa/map/ai', { on: !d.ai.on }) : await req('POST', '/sa/map/suggestions/' + b.getAttribute('data-id') + '/' + k, {});
      if (r && r.ok) return draw(page, Object.assign({}, st, k === 'yes' || k === 'no' ? {} : { aiOpen: true }));
      b.disabled = false; b.textContent = was; box.querySelector('.ra-err').textContent = err(r);
    };
  }

  async function open() {
    if (!window.RASearch || !RASearch.admin()) { if (typeof renderContent === 'function') await renderContent(); return; }
    h = RASearch.esc; RASearch.css();
    if (!document.getElementById('nm-css')) { var s = document.createElement('style'); s.id = 'nm-css'; s.textContent = CSS; document.head.appendChild(s); }
    if (typeof closeSidebarOnMobile === 'function') closeSidebarOnMobile();
    if (typeof _hideAllViews === 'function') _hideAllViews();
    var v = document.getElementById('nmap-view'); if (!v) return;
    v.style.display = 'flex';
    var sb = document.getElementById('sb-nmap'); if (sb) sb.className = 'sb-gear rs-hide active';
    if (typeof S !== 'undefined' && S) S.settingsOpen = false;
    v.innerHTML = '<div style="flex:1;overflow:auto;padding:18px"><div style="max-width:1100px;margin:0 auto" data-in><div class="ra-sub">Loading&hellip;</div></div></div>';
    if (typeof writeHash === 'function') writeHash();
    await draw(v.querySelector('[data-in]'), {});
  }
  window.NaukriMap = { open: open };
})();
