"""
Clean up the old Gmail copy (Dec 2026)

Until Dec 2026 the ATS copied every Gmail message and attachment to its own
disk. This page lets a company admin remove that copy, for their OWN company:

  /admin/email-cleanup                 the page
  GET  /api/admin/email-cleanup        what would go and what stays (changes nothing)
  POST /api/admin/email-cleanup/keep   {"domains": [...]}  keep mail with these domains
  POST /api/admin/email-cleanup/run    one small batch; the page calls it until it is done

Goes: mail that has nothing to do with a candidate or a client (the same rule
the sync uses, modules/mail_light.py), mail already in the ATS trash, the HTML
copy of kept mail, and every attachment file.
Stays: the text of kept mail, attachment names, drafts with their files, mail
sent from the ATS, candidate conversations (email_messages), and all CVs.
Gmail itself is never contacted.

Safety: a run needs confirm="DELETE" and the highest mail id from the preview,
so nothing that arrived after the numbers were shown is touched. A file is
deleted only when NO company's row still points to it (two workspaces can share
one file) and only inside the email attachment folder. Batches are short, so the
database is never locked for long; stopping half-way is safe, run it again.
"""

import json
import os
import re
import time

from flask import Blueprint, Response, jsonify, redirect, request, session

from modules import mail_light
from modules.shared import _core, current_user, effective_company_id, get_db, is_company_admin, log_activity, login_required

bp = Blueprint('mail_cleanup', __name__)

MB = 1024 * 1024
BATCH = 250
PENDING_DAYS = 7                 # an uploaded file not sent yet is left alone this long
_COLS = ('id, msg_id, folder, from_addr, to_addr, subject, date_str, date_ts, cc, user_id, candidate_id, is_deleted, '
         'is_draft, in_reply_to, refs')
_DOMAIN = re.compile(r'^[a-z0-9.-]+\.[a-z]{2,}$')


def _known(conn, oid):
    return mail_light.load_known(conn, oid, [_core()._company_mail_address()])


def _why_keep(r, known):
    """'' = goes; otherwise the reason it stays."""
    if r['is_draft']:
        return 'draft'
    if r['is_deleted']:
        return ''
    if r['msg_id'] and r['msg_id'] in known.ats_sent:
        return 'ats'
    if r['candidate_id']:
        return 'person'
    f = mail_light.make_facts(r['from_addr'] or '', r['to_addr'] or '', r['cc'] or '', r['subject'] or '',
                              r['in_reply_to'], r['refs'])
    return 'person' if mail_light.wanted(f, known) else ''


def _draft_files(conn, oid):
    ids = set()
    for r in conn.execute("SELECT attach_ids FROM emails WHERE owner_id=? AND is_draft=1 AND COALESCE(attach_ids,'')!=''", (oid,)):
        ids.update(_core()._eb_ids(r['attach_ids']))
    return ids


def _file_stays(a, drafts, cutoff):
    """An uploaded file that has not been sent yet and is still in use."""
    return a['email_id'] is None and (a['id'] in drafts or (a['created_at'] or '') >= cutoff)


def _cutoff():
    return mail_light.iso(time.time() - PENDING_DAYS * 86400)


def _root():
    return os.path.realpath(_core().EMAIL_ATTACH_DIR)


def _inside(path):
    p = os.path.realpath(path)
    return p if p.startswith(_root() + os.sep) else ''


def _in_use(conn):
    """Files any company's row still points to."""
    return {os.path.realpath(r['path']) for r in
            conn.execute("SELECT path FROM email_attachments WHERE COALESCE(path,'')!=''")}


def _orphans(oid, in_use):
    """Files in this company's folder that no row points to (older than a day)."""
    out, old = [], time.time() - 86400
    try:
        for e in os.scandir(os.path.join(_root(), str(int(oid)))):
            if e.is_file(follow_symlinks=False) and e.stat().st_mtime < old and os.path.realpath(e.path) not in in_use:
                out.append((e.path, e.stat().st_size))
    except OSError:
        pass
    return out


def _remove(path):
    """Bytes freed."""
    p = _inside(path)
    if not p or not os.path.isfile(p):
        return 0
    try:
        n = os.path.getsize(p)
        os.remove(p)
        return n
    except OSError as e:
        print('[mail-cleanup] could not delete a file: %s' % e)
        return 0


def report(conn, oid, uid):
    known = _known(conn, oid)
    out = {'mails': 0, 'go': 0, 'trash': 0, 'stay': 0, 'stay_drafts': 0, 'text_bytes': 0, 'upto': 0}
    domains = {}
    for r in conn.execute('SELECT ' + _COLS + ", LENGTH(COALESCE(body,'')) n_text, LENGTH(COALESCE(body_html,'')) n_html "
                          'FROM emails WHERE owner_id=? ORDER BY id', (oid,)):
        out['mails'] += 1
        out['upto'] = r['id']
        why = _why_keep(r, known)
        if why:
            out['stay'] += 1
            out['stay_drafts'] += why == 'draft'
            out['text_bytes'] += 0 if why == 'draft' else r['n_html']
            continue
        out['go'] += 1
        out['text_bytes'] += r['n_text'] + r['n_html']
        if r['is_deleted']:
            out['trash'] += 1
            continue
        if int(r['user_id'] or 0) not in (0, int(uid or 0)):
            continue                       # never show whom a colleague writes to privately
        sent = r['folder'] == 'Sent'
        for d in {mail_light._domain(a) for a in mail_light._addrs(r['to_addr'] if sent else r['from_addr'])}:
            if d not in mail_light.PUBLIC_DOMAINS and d not in {mail_light._domain(a) for a in known.own}:
                x = domains.setdefault(d, {'domain': d, 'sent': 0, 'got': 0})
                x['sent' if sent else 'got'] += 1
    drafts, cutoff, mine = _draft_files(conn, oid), _cutoff(), {}
    others = set()
    for a in conn.execute("SELECT id, owner_id, email_id, created_at, path FROM email_attachments WHERE COALESCE(path,'')!=''"):
        p = os.path.realpath(a['path'])
        if a['owner_id'] != oid or _file_stays(a, drafts, cutoff):
            others.add(p)
        else:
            mine[p] = 1
    size = shared = n = 0
    for p in mine:
        if not _inside(p) or not os.path.isfile(p):
            continue
        n += 1
        if p in others:
            shared += os.path.getsize(p)
        else:
            size += os.path.getsize(p)
    loose = _orphans(oid, set(mine) | others)
    out.update(files=n + len(loose), files_mb=round((size + sum(s for _p, s in loose)) / MB, 1),
               shared_mb=round(shared / MB, 1), text_mb=round(out.pop('text_bytes') / MB, 1),
               keep_domains=sorted(mail_light.keep_domains(conn, oid)),
               # the ones you write to come first: those are the likely clients
               domains=sorted(domains.values(), key=lambda x: (-x['sent'], -x['got'], x['domain']))[:60])
    return out


def _guard():
    if not is_company_admin():
        return jsonify({'error': 'Only a company admin can clean up emails.'}), 403
    return None


@bp.route('/api/admin/email-cleanup', methods=['GET'])
@login_required
def preview():
    """What the email clean-up would remove and keep for this company. Changes nothing."""
    no = _guard()
    if no:
        return no
    oid = effective_company_id()
    conn = get_db()
    try:
        c = conn.execute('SELECT name FROM companies WHERE id=?', (oid,)).fetchone()
        u = current_user() or {}
        return jsonify({'ok': True, 'company': c['name'] if c else '', 'owner': u.get('role') == 'admin',
                        **report(conn, oid, session.get('user_id'))})
    finally:
        conn.close()


@bp.route('/api/admin/email-cleanup/keep', methods=['POST'])
@login_required
def keep():
    """Save the domains whose mail must stay (also used by the sync from now on)."""
    no = _guard()
    if no:
        return no
    want = (request.get_json(silent=True) or {}).get('domains')
    if not isinstance(want, list):
        return jsonify({'error': 'domains must be a list'}), 400
    clean = sorted({str(d).strip().lower() for d in want if _DOMAIN.match(str(d).strip().lower())} - mail_light.PUBLIC_DOMAINS)[:300]
    conn = get_db()
    try:
        conn.execute("INSERT OR REPLACE INTO tenant_settings (company_id,key,value) VALUES (?,'mail_keep_domains',?)",
                     (effective_company_id(), json.dumps(clean)))
        conn.commit()
    finally:
        conn.close()
    return jsonify({'ok': True, 'domains': clean})


def _mail_batch(conn, oid, after, upto):
    known = _known(conn, oid)
    rows = conn.execute('SELECT ' + _COLS + ' FROM emails WHERE owner_id=? AND id>? AND id<=? ORDER BY id LIMIT ?',
                        (oid, after, upto, BATCH)).fetchall()
    go = [r['id'] for r in rows if not _why_keep(r, known)]
    gone = set(go)
    stay = [r['id'] for r in rows if r['id'] not in gone and not r['is_draft']]
    empty = []
    if stay:                               # an HTML-only mail keeps its words
        for r in conn.execute("SELECT id, body_html FROM emails WHERE COALESCE(TRIM(body),'')='' AND id IN (%s)"
                              % ','.join('?' * len(stay)), stay):
            text = (_core().html_to_text(r['body_html'] or '') or '').strip()
            empty.append(((text or '(no text in this mail)')[:20000], r['id']))
    if empty:
        conn.executemany('UPDATE emails SET body=? WHERE id=?', empty)
    if stay:
        conn.execute("UPDATE emails SET body_html='' WHERE COALESCE(body_html,'')!='' AND id IN (%s)" % ','.join('?' * len(stay)), stay)
    if go:
        marks = ','.join('?' * len(go))
        conn.execute('DELETE FROM emails WHERE owner_id=? AND id IN (%s)' % marks, [oid] + go)
        try:                               # their AI search entries
            conn.execute("DELETE FROM vec_chunks WHERE owner_id=? AND source_type='email' AND source_id IN (%s)" % marks, [oid] + go)
        except Exception:
            pass
    conn.commit()
    return {'mails': len(go), 'bytes': 0, 'files': 0, 'after': rows[-1]['id'] if rows else after, 'done': len(rows) < BATCH}


def _file_batch(conn, oid, after):
    drafts, cutoff = _draft_files(conn, oid), _cutoff()
    rows = conn.execute('SELECT a.id, a.email_id, a.created_at, a.path, e.id AS mail FROM email_attachments a '
                        'LEFT JOIN emails e ON e.id=a.email_id AND e.owner_id=a.owner_id WHERE a.owner_id=? AND a.id>? '
                        'ORDER BY a.id LIMIT ?', (oid, after, BATCH)).fetchall()
    go = [a for a in rows if not _file_stays(a, drafts, cutoff)]
    conn.executemany('DELETE FROM email_attachments WHERE id=?', [(a['id'],) for a in go if a['mail'] is None])
    conn.executemany("UPDATE email_attachments SET path='' WHERE id=?", [(a['id'],) for a in go if a['mail'] is not None and a['path']])
    conn.commit()                          # first forget the file, then delete it
    in_use, freed, n = _in_use(conn), 0, 0
    for p in {os.path.realpath(a['path']) for a in go if a['path']} - in_use:
        b = _remove(p)
        freed += b
        n += b > 0
    done = len(rows) < BATCH
    if done:                               # leftovers no row points to
        for p, _s in _orphans(oid, in_use):
            b = _remove(p)
            freed += b
            n += b > 0
    return {'mails': 0, 'bytes': freed, 'files': n, 'after': rows[-1]['id'] if rows else after, 'done': done}


@bp.route('/api/admin/email-cleanup/run', methods=['POST'])
@login_required
def run():
    """Delete one batch. {"confirm":"DELETE","step":"mails"|"files","after":0,"upto":<id from the preview>}"""
    no = _guard()
    if no:
        return no
    d = request.get_json(silent=True) or {}
    if d.get('confirm') != 'DELETE':
        return jsonify({'error': 'Not confirmed. Nothing was deleted.'}), 400
    try:
        after, upto = max(0, int(d.get('after') or 0)), int(d['upto'])
    except (KeyError, TypeError, ValueError):
        return jsonify({'error': 'Open the numbers first, then run the clean-up.'}), 400
    step, oid = d.get('step'), effective_company_id()
    if step not in ('mails', 'files'):
        return jsonify({'error': 'Unknown step'}), 400
    if step == 'mails' and after == 0:
        log_activity('email_cleanup', 'Started removing the old Gmail copy')
    conn = get_db()
    try:
        out = _mail_batch(conn, oid, after, upto) if step == 'mails' else _file_batch(conn, oid, after)
    finally:
        conn.close()
    if step == 'files' and out['done']:
        log_activity('email_cleanup', 'Finished removing the old Gmail copy')
    return jsonify({'ok': True, **out})


_PAGE = r'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Clean up old emails</title><style>
body{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:#F5F6F8;color:#101828;margin:0;padding:24px;font-size:14px;line-height:1.5}
.wrap{max-width:820px;margin:0 auto}.card{background:#fff;border:1px solid #E4E7EC;border-radius:12px;padding:18px;margin-bottom:14px}
h1{font-size:21px;margin:0 0 4px}h2{font-size:15px;margin:0 0 10px}.muted{color:#667085;font-size:13px}
table{width:100%;border-collapse:collapse}td,th{padding:7px 4px;border-top:1px solid #F2F4F7;text-align:left}th{font-size:12.5px;color:#667085;font-weight:600;border:0}
td.r,th.r{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
button{border:0;border-radius:8px;padding:10px 16px;font-weight:600;font-size:14px;cursor:pointer;background:#F2F4F7;color:#344054}
button.red{background:#B42318;color:#fff}button:disabled{opacity:.45;cursor:default}button:focus-visible,input:focus-visible{outline:2px solid #0f766e;outline-offset:2px}
label{display:flex;gap:10px;align-items:flex-start;margin:0 0 12px;cursor:pointer}input[type=checkbox]{width:17px;height:17px;margin:2px 0 0;flex:none}
.list{max-height:320px;overflow:auto}.bar{height:10px;background:#F2F4F7;border-radius:5px;overflow:hidden;margin:10px 0}.bar i{display:block;height:100%;width:0;background:#0f766e}
.err{color:#B42318}@media(max-width:600px){body{padding:14px}}
</style></head><body><div class="wrap"><h1>Clean up old emails</h1>
<div class="muted" id="sub">Removes the old copy of Gmail from the ATS. Your Gmail is not touched.</div><br>
<div id="out"><div class="card">Counting emails and files&hellip; this can take up to a minute.</div></div></div><script>
var D=null,$=function(i){return document.getElementById(i);};
function esc(s){return String(s==null?'':s).replace(/[&<>"]/g,function(c){return{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c];});}
function mb(n){return n>=1024?(n/1024).toFixed(2)+' GB':n+' MB';}
function num(n){return Number(n||0).toLocaleString('en-IN');}
async function api(m,p,b){var r=await fetch('/api/admin/email-cleanup'+p,{method:m,credentials:'include',headers:{'Content-Type':'application/json'},body:b?JSON.stringify(b):undefined});
  var d={};try{d=await r.json();}catch(e){}if(!r.ok||!d.ok)throw new Error(d.error||('The server answered '+r.status));return d;}
async function load(){
  try{D=await api('GET','');}catch(e){$('out').innerHTML='<div class="card err">'+esc(e.message)+'</div>';return;}
  $('sub').innerHTML='Workspace: <b>'+esc(D.company)+'</b>. Removes the old copy of Gmail from this workspace only. Your Gmail is not touched.';
  var row=function(a,b,c){return '<tr><td>'+a+'</td><td class="r">'+b+'</td><td class="r">'+(c||'')+'</td></tr>';};
  var h='<div class="card"><h2>What will be deleted</h2><table><tr><th></th><th class="r">Count</th><th class="r">Size</th></tr>'
    +row('Emails not linked to a candidate or client','<b>'+num(D.go)+'</b>','')
    +row('Attachment files','<b>'+num(D.files)+'</b>',mb(D.files_mb))
    +row('Email text and formatting','',mb(D.text_mb))+'</table>'
    +(D.trash?'<div class="muted">Includes '+num(D.trash)+' emails that were already in the ATS trash.</div>':'')
    +(D.shared_mb?'<div class="muted">Another '+mb(D.shared_mb)+' of files is shared with another workspace and is freed only after that one is cleaned too.</div>':'')
    +'</div><div class="card"><h2>What stays</h2><div>'+num(D.stay)+' emails with candidates and clients or sent from the ATS (text only, with attachment names)'
    +(D.stay_drafts?', including '+num(D.stay_drafts)+' drafts':'')+'. All candidate CVs and profiles stay.</div></div>';
  var keep=D.keep_domains.map(function(d){return {domain:d,kept:1};});
  if(D.domains.length||keep.length)h+='<div class="card"><h2>Is a client in this list?</h2><div class="muted" style="margin-bottom:8px">Emails with these companies will be deleted, because they are not in your client contacts. Tick a client to keep its emails, now and in future.</div>'
    +'<div class="list"><table><tr><th>Keep</th><th class="r">You wrote</th><th class="r">They wrote</th></tr>'
    +keep.concat(D.domains).map(function(x){return '<tr><td><label style="margin:0"><input type="checkbox" class="kd" value="'+esc(x.domain)+'"'+(x.kept?' checked':'')+'> <span>'+esc(x.domain)+'</span></label></td><td class="r">'+(x.kept?'kept':num(x.sent))+'</td><td class="r">'+(x.kept?'':num(x.got))+'</td></tr>';}).join('')
    +'</table></div><div style="margin-top:12px"><button id="save" onclick="saveKeep()">Save and count again</button></div></div>';
  var nothing=!D.go&&!D.files&&!D.text_mb;
  h+='<div class="card" id="act">'+(nothing?'<b>Nothing to clean up in this workspace.</b>':
    '<h2>Delete</h2><label><input type="checkbox" id="c1" onchange="arm()"><span>I have downloaded a backup from <a href="/backup">the backup page</a>. It holds the database and CVs, but not these attachment files.</span></label>'
    +'<label><input type="checkbox" id="c2" onchange="arm()"><span>I understand this cannot be undone. An email I already deleted from Gmail is gone for good.</span></label>'
    +'<button class="red" id="go" disabled onclick="go()">Delete '+num(D.go)+' emails and '+num(D.files)+' files</button>')+compact()+'</div>';
  $('out').innerHTML=h;
  document.querySelectorAll('.kd').forEach(function(x){x.onchange=function(){DIRTY=1;arm();};});DIRTY=0;
}
var DIRTY=0;
function arm(){var b=$('go');if(!b)return;b.disabled=!($('c1').checked&&$('c2').checked)||!!DIRTY;b.title=DIRTY?'Press "Save and count again" first':'';}
function compact(){return D.owner?'<div style="margin-top:16px;border-top:1px solid #F2F4F7;padding-top:14px"><button id="vac" onclick="vac()">Compact database</button> <span class="muted">Do this once, after every workspace is clean. The ATS may pause for a minute.</span></div>':'';}
async function saveKeep(){var l=[].slice.call(document.querySelectorAll('.kd:checked')).map(function(x){return x.value;});$('save').disabled=true;
  try{await api('POST','/keep',{domains:l});$('out').innerHTML='<div class="card">Counting again&hellip;</div>';load();}catch(e){alert(e.message);$('save').disabled=false;}}
async function go(){
  $('act').innerHTML='<h2>Deleting&hellip; keep this page open</h2><div class="bar"><i id="b"></i></div><div class="muted" id="st" role="status"></div>';
  document.querySelectorAll('.kd,#save').forEach(function(x){x.disabled=true;});
  var m=0,f=0,by=0,all=Math.max(1,D.go+D.files);
  try{for(var step of ['mails','files']){var after=0,done=false;while(!done){
      var r=await api('POST','/run',{confirm:'DELETE',step:step,after:after,upto:D.upto});
      m+=r.mails;f+=r.files;by+=r.bytes;after=r.after;done=r.done;
      $('b').style.width=Math.min(100,(m+f)*100/all)+'%';$('st').textContent=num(m)+' emails and '+num(f)+' files deleted, '+mb(Math.round(by/1048576))+' freed';}}
    $('act').innerHTML='<h2>Done</h2><div>'+num(m)+' emails and '+num(f)+' files deleted. '+mb(Math.round(by/1048576))+' of disk space freed.</div>'
      +'<div class="muted" style="margin-top:6px">The space of the email text is given back when the database is compacted.</div>'+compact();
  }catch(e){$('act').innerHTML='<h2 class="err">Stopped: '+esc(e.message)+'</h2><div>'+num(m)+' emails and '+num(f)+' files were deleted so far. It is safe to continue.</div><br><button onclick="load()">Count again</button>';}
}
async function vac(){if(!confirm('Compact the database now? The ATS may pause for a minute.'))return;$('vac').disabled=true;$('vac').textContent='Compacting…';
  var r=await fetch('/api/admin/storage/vacuum',{method:'POST',credentials:'include'}),d={};try{d=await r.json();}catch(e){}
  alert(r.ok?('Database: '+d.before_mb+' MB → '+d.after_mb+' MB'):(d.error||'Failed'));$('vac').disabled=false;$('vac').textContent='Compact database';}
load();
</script></body></html>'''


@bp.route('/admin/email-cleanup', methods=['GET'])
def page():
    if not current_user():
        return redirect('/login')
    if not is_company_admin():
        return Response('Only a company admin can open this page.', status=403)
    return Response(_PAGE, mimetype='text/html')
