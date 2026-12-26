"""
Which synced Gmail messages the ATS keeps (Dec 2026).

The Email Box (a full copy of Gmail inside the ATS) was removed: it filled the
disk with mail nobody read there. The ATS still looks at the connected mailbox,
because a reply must reach the profile and stop the follow-ups, but it now
keeps ONLY the text of mail that belongs to the recruiting work:

  * to / from / cc a candidate of this company
  * to / from / cc a client contact, or anyone at a client's own domain (also
    addresses profiles were shared with, and domains an admin chose to keep)
  * to / from somebody a campaign or a BD mail was sent to
  * a reply to a mail that was sent from the ATS
  * a bounce notice (campaigns stop mailing dead addresses)

Everything else stays in Gmail only. Attachments are never written to disk; only
their names are recorded, so the profile can say "CV.pdf - open it in Gmail".

The decision is made from the mail HEADERS, before the body is downloaded.
Headers of skipped mail are remembered in memory (never in the database), so a
two-minute sync does not ask Gmail for them again, and a person added to the
ATS later still gets their recent mail picked up.
"""

import email as emaillib
import email.utils
import json

HEADER_FIELDS = 'FROM TO CC SUBJECT IN-REPLY-TO REFERENCES'
SELFTEST_SUBJECT = 'HireLab Email Self-Test '

PUBLIC_DOMAINS = {
    'gmail.com', 'googlemail.com', 'yahoo.com', 'yahoo.co.in', 'yahoo.in', 'ymail.com', 'outlook.com', 'outlook.in',
    'hotmail.com', 'live.com', 'live.in', 'msn.com', 'rediffmail.com', 'rediff.com', 'icloud.com', 'me.com', 'aol.com',
    'proton.me', 'protonmail.com', 'zoho.com', 'zohomail.in'}

_BOUNCE_FROM = ('mailer-daemon', 'postmaster', 'mail delivery subsystem')
_BOUNCE_SUBJ = ('undelivered', 'undeliverable', 'delivery status notification', 'delivery has failed',
                'returned mail', 'mail delivery failed', 'failure notice')

INDEX_SQL = ('CREATE INDEX IF NOT EXISTS idx_emails_people ON emails'
             '(owner_id, date_ts, user_id, folder, from_addr, to_addr, cc)')

_SKIPPED = {}      # (company, box) -> {folder: {message id: facts}}


def _addrs(*values):
    return {a.strip().lower() for _n, a in email.utils.getaddresses([str(v or '') for v in values]) if '@' in a}


def _domain(addr):
    return addr.rsplit('@', 1)[-1]


class Known:
    """The addresses this company works with."""

    def __init__(self, people=(), domains=(), own=(), ats_sent=()):
        self.own = {a.lower() for a in own if a}
        self.people = {a.lower() for a in people if a} - self.own
        own_domains = {_domain(a) for a in self.own if '@' in a}
        self.domains = {d.lower() for d in domains if d} - PUBLIC_DOMAINS - own_domains
        self.ats_sent = set(ats_sent)        # Message-IDs of mail sent FROM the ATS


def load_known(conn, oid, own_addresses=()):
    """Read the address book once per sync. A missing table is simply skipped."""
    def rows(sql, args=(oid,)):
        try:
            return [r[0] for r in conn.execute(sql, args).fetchall()]
        except Exception:
            return []
    own = set(_addrs(*own_addresses))
    own |= _addrs(*rows("SELECT email FROM users WHERE company_id=? AND COALESCE(email,'')!=''"))
    own |= _addrs(*rows("SELECT smtp_email FROM user_mail_identity WHERE company_id=? AND COALESCE(smtp_email,'')!=''"))
    people = _addrs(*rows("SELECT email FROM candidates WHERE owner_id=? AND COALESCE(email,'')!=''"))
    clients = _addrs(*rows("SELECT email FROM crm_contacts WHERE company_id=? AND COALESCE(is_active,1)=1 "
                           "AND COALESCE(email,'')!=''"))
    for r in rows("SELECT to_emails||' '||cc_emails FROM client_submissions WHERE company_id=?"):
        for part in (r or '').replace('] [', ']\n[').split('\n'):
            try:
                clients |= _addrs(*json.loads(part or '[]'))
            except Exception:
                pass
    people |= clients
    people |= _addrs(*rows("SELECT DISTINCT email FROM campaign_recipients WHERE owner_id=? AND status='sent' "
                           "AND COALESCE(email,'')!=''"))
    people |= _addrs(*rows("SELECT DISTINCT to_addr FROM bd_outreach WHERE company_id=? AND COALESCE(to_addr,'')!=''"))
    # Mail sent from the ATS carries the ATS's own ISO date ('2026-12-26T10:00:00');
    # mail copied from Gmail carries an RFC date ('Sat, 26 Dec 2026 ...').
    sent = rows("SELECT msg_id FROM emails WHERE owner_id=? AND folder='Sent' AND date_str GLOB '20[0-9][0-9]-*'")
    return Known(people, {_domain(a) for a in clients} | set(keep_domains(conn, oid)), own, sent)


def keep_domains(conn, oid):
    """Domains an admin ticked "Keep" for on the clean-up page."""
    try:
        r = conn.execute("SELECT value FROM tenant_settings WHERE company_id=? AND key='mail_keep_domains'", (oid,)).fetchone()
        return [d for d in json.loads(r[0]) if isinstance(d, str)] if r else []
    except Exception:
        return []


def facts(msg):
    """The few header facts the decision needs (msg = parsed headers or a whole mail)."""
    import server as core
    sender = core._email_decode(msg.get('From') or '')
    subject = core._email_decode(msg.get('Subject') or '')
    return make_facts(sender, core._email_decode(msg.get('To') or ''), core._email_decode(msg.get('Cc') or ''), subject,
                      msg.get('In-Reply-To'), msg.get('References'))


def make_facts(sender, to, cc, subject, in_reply_to='', references=''):
    refs = ((in_reply_to or '') + ' ' + (references or '')).split()
    low_from, low_subj = sender.lower(), subject.lower()
    return {
        'addrs': tuple(_addrs(sender, to, cc)),
        'refs': tuple(dict.fromkeys(refs[:1] + refs[-10:])),
        'bounce': any(b in low_from for b in _BOUNCE_FROM) or any(b in low_subj for b in _BOUNCE_SUBJ),
        'selftest': subject.startswith(SELFTEST_SUBJECT),
    }


def wanted(f, known):
    """Should the ATS keep this mail?"""
    if f['bounce'] or f['selftest']:
        return True
    for a in f['addrs']:
        if a in known.people or _domain(a) in known.domains:
            return True
    return any(r in known.ats_sent for r in f['refs'])


def pick(M, oid, box_uid, folder, todo, num2mid, known):
    """From the message numbers not in the ATS yet, the ones worth downloading.
    One header request for mail not seen before. If Gmail does not answer, nothing
    is picked and the next cycle tries again: never fall back to copying everything."""
    memory = _SKIPPED.setdefault((int(oid or 0), int(box_uid or 0)), {}).setdefault(folder, {})
    todo = [n for n in todo if n in num2mid]
    seen, ask = {}, []
    for n in todo:
        f = memory.get(num2mid[n])
        if f is None:
            ask.append(n)
        else:
            seen[n] = f
    for i in range(0, len(ask), 300):
        chunk = ask[i:i + 300]
        typ, data = M.fetch(b','.join(chunk).decode(), '(BODY.PEEK[HEADER.FIELDS (%s)])' % HEADER_FIELDS)
        if typ != 'OK':
            continue
        for part in (data or []):
            if isinstance(part, tuple) and len(part) > 1:
                n = (part[0] or b'').split(b' ', 1)[0]
                seen[n] = facts(emaillib.message_from_bytes(part[1] or b''))
    keep, fresh = set(), {}
    for n, f in seen.items():
        if wanted(f, known):
            keep.add(n)
        else:
            fresh[num2mid[n]] = f
    # only what is still inside the sync window is remembered, so memory stays small
    _SKIPPED[(int(oid or 0), int(box_uid or 0))][folder] = fresh
    return keep


def attachment_names(msg):
    """[(filename, mime, bytes)] of the real attachments, without storing them."""
    import server as core
    out = []
    for part in msg.walk():
        if part.get_content_maintype() == 'multipart':
            continue
        name = part.get_filename()
        disp = (part.get('Content-Disposition') or '').lower()
        if not name or ('attachment' not in disp and part.get_content_maintype() in ('text', 'image')):
            continue                       # inline logos are not attachments
        raw = part.get_payload() or ''
        size = int(len(raw) * 3 / 4) if isinstance(raw, str) else 0
        out.append((core._safe_filename(core._email_decode(name)), part.get_content_type() or '', size))
    return out[:30]


def names_by_message(conn, oid, message_ids):
    """{message id: [file names]} for the conversation on a profile."""
    ids = [m for m in dict.fromkeys(message_ids) if m][:500]
    out = {}
    if not ids:
        return out
    for r in conn.execute('SELECT DISTINCT e.msg_id, a.filename FROM emails e JOIN email_attachments a ON a.email_id=e.id '
                          'AND a.owner_id=e.owner_id WHERE e.owner_id=? AND e.msg_id IN (%s) ORDER BY a.id'
                          % ','.join('?' * len(ids)), [oid] + ids):
        if r['filename'] not in out.setdefault(r['msg_id'], []):
            out[r['msg_id']].append(r['filename'])
    return out


def with_contacts(conn, oid, addresses, user_id=0, limit=100, company_box=True):
    """Kept mail exchanged with these addresses, newest first: the company mailbox
    (company_box=False leaves it out, for a recruiter) plus the caller's own
    mailbox, never a colleague's personal one."""
    addresses = [a for a in dict.fromkeys(x.strip().lower() for x in addresses if x and '@' in x)][:40]
    if not addresses:
        return []
    one = "(LOWER(from_addr)=? OR INSTR(LOWER(to_addr||','||COALESCE(cc,'')),?)>0)"
    args = [oid, 0 if company_box else int(user_id or 0), int(user_id or 0)]
    for a in addresses:
        args += [a, a]
    # Two steps: find the ids through a small covering index, then read only those
    # mails. Reading the whole table would drag every stored body through memory.
    exact, ids = set(addresses), []
    for r in conn.execute("SELECT id,from_addr,to_addr,cc FROM emails INDEXED BY idx_emails_people WHERE owner_id=? "
                          "AND COALESCE(user_id,0) IN (?,?) AND folder IN ('Inbox','Sent') AND ("
                          + ' OR '.join([one] * len(addresses)) + ") ORDER BY date_ts DESC LIMIT ?",
                          args + [int(limit) * 2]):
        if (r['from_addr'] or '').lower() in exact or _addrs(r['to_addr'], r['cc']) & exact:   # not "part of a longer one"
            ids.append(r['id'])
    ids = ids[:limit]
    if not ids:
        return []
    out = [dict(r) for r in conn.execute(
        "SELECT id,msg_id,folder,from_addr,to_addr,cc,subject,body,date_ts,created_at FROM emails WHERE id IN (%s) "
        "AND COALESCE(is_deleted,0)=0 AND COALESCE(is_draft,0)=0 ORDER BY date_ts DESC" % ','.join('?' * len(ids)), ids)]
    return out


def iso(ts_epoch):
    """Epoch -> the ATS's own local time text (IST), so lists sort together."""
    import datetime
    try:
        return (datetime.datetime.utcfromtimestamp(float(ts_epoch)) + datetime.timedelta(hours=5, minutes=30)
                ).isoformat(timespec='seconds')
    except Exception:
        return ''

