"""Memory Agent, Wave 2B: money after joining. Made-up people and clients only."""

import pytest

from test_ma_joining import MINE, U as JU, calls, clean, day, move, offered, one, res, start, sync  # noqa: F401
from test_ma_points import fresh, person  # noqa: F401
from test_ra_search import ADMIN, CO, FREE, J1, JO, OADMIN, OTHER, RIYA, cl, ok, srv  # noqa: F401
from test_sa_check import q

U = '/api/ma/money'


@pytest.fixture(autouse=True)
def empty(srv, clean):
    for t in ('ma_client_terms', 'ma_money_people', 'finance_client', 'finance_settings', 'finance_invoice_meta', 'invoices'):
        q(srv, 'DELETE FROM ' + t)


def joined(srv, jd='2027-01-10', name='Asha Verma', **kw):
    cid = person(srv, name, 'Placed', joining_date=jd, **kw)
    move(srv, cid, 'Joined')
    return cid


def invoice(srv, cid=0, name='', date='2027-01-10', co=CO, buyer='Demo Client', **kw):
    f = dict(owner_id=co, invoice_no='T-1', invoice_date=date, buyer_name=buyer, candidate_id=cid, candidate_name=name, amount=100000, gst_rate=18, status='sent', doc_type='tax', created_at=date, **kw)
    c = srv.get_db()
    i = c.execute('INSERT INTO invoices (%s) VALUES (%s)' % (','.join(f), ','.join('?' * len(f))), list(f.values())).lastrowid
    c.commit(); c.close()
    return i


def get(srv, v='now', uid=ADMIN):
    return ok(cl(srv, uid).get(U + '?view=' + v))


def terms(srv, **kw):
    return cl(srv).post(U + '/terms', json=dict({'client': 'Demo Client'}, **kw))


def tasks(srv, cid, rule, done=0):
    return [(r['note'], r['due_at'][:10], r['assigned_to']) for r in q(srv, 'SELECT * FROM reminders WHERE candidate_id=? AND auto_rule=? AND done=?', cid, '%s:%d' % (rule, cid), done)]


def test_joined_without_an_invoice(srv):
    srv._day = '2027-01-20'
    a = joined(srv, offered_ctc=1200000)
    joined(srv, '', 'No Date')
    person(srv, 'Late Placed', 'Placed', joining_date='2027-01-15')
    person(srv, 'Next Month', 'Placed', joining_date='2027-02-15')
    person(srv, 'Gone Away', 'Not Interested', joining_date='2026-12-01')
    d = get(srv)
    rows = {r['name']: r for r in d['invoice']}
    assert set(rows) == {'Asha Verma', 'No Date', 'Late Placed'} and d['counts']['invoice'] == 3
    x = rows['Asha Verma']
    assert x['invoice_on'] == '2027-01-10' and x['expected_fee'] == 99960 and 'terms not saved, assumed' in x['terms'] and 'check' not in x
    assert 'Did they join' in rows['Late Placed']['check'] and rows['No Date']['joining_date'] == 'not saved'
    invoice(srv, a)
    assert 'Asha Verma' not in {r['name'] for r in get(srv)['invoice']}


def test_payments_due_soon_and_overdue(srv):
    srv._day = '2027-02-10'
    invoice(srv, date='2027-01-10')                                        # 30 days assumed: 9 February
    invoice(srv, date='2027-01-15')
    invoice(srv, date='2027-02-09')
    invoice(srv, date='2027-01-01', due_date='2027-02-10')
    paid = invoice(srv, date='2026-10-01'); q(srv, "UPDATE invoices SET status='paid' WHERE id=?", paid)
    q(srv, "UPDATE invoices SET doc_type='proforma' WHERE id=?", invoice(srv, date='2026-10-01'))
    d = get(srv)
    assert [(p['due_date'], p['status'], p['overdue_days'], 'terms' in p) for p in d['payments']] == [('2027-02-09', 'overdue', 1, True), ('2027-02-10', 'due soon', 0, False), ('2027-02-14', 'due soon', 0, True)]
    assert d['overdue_amount'] == 108000 and d['counts']['overdue'] == 1
    ok(terms(srv, payment_days=60))
    assert [p['due_date'] for p in get(srv)['payments']] == ['2027-02-10']


def test_terms_of_a_client(srv):
    srv._day = '2027-01-20'
    q(srv, "INSERT INTO finance_client (company_id, client_key, client_name, tds_percent, reminder_email) VALUES (?,'demo client','Demo Client',2,'pay@example.com')", CO)
    joined(srv)
    assert get(srv)['terms_not_saved'] == ['Demo Client'] and get(srv)['general'] == {'payment_days': 30, 'guarantee_days': 90, 'invoice_after_days': 0}
    for bad in ({'payment_days': 0}, {'payment_days': 'x'}, {'guarantee_days': 400}, {'invoice_after_days': -1}, {'client': ' '}, {'payment_days': 1.5}):
        assert terms(srv, **bad).status_code == 400
    assert terms(srv, payment_days=45, via='claude').status_code == 403
    ok(terms(srv, client='Demo Client Pvt Ltd', payment_days=45, guarantee_days=60, invoice_after_days=15))
    r = q(srv, 'SELECT * FROM finance_client WHERE company_id=?', CO)
    assert len(r) == 1 and (r[0]['payment_days'], r[0]['tds_percent'], r[0]['reminder_email']) == (45, 2, 'pay@example.com')
    d = get(srv)
    assert d['terms_not_saved'] == [] and d['invoice'][0]['invoice_on'] == '2027-01-25' and 'terms' not in d['invoice'][0]
    assert get(srv, 'guarantee')['rows'][0]['guarantee_ends'] == '2027-03-11'
    ok(terms(srv, payment_days='', guarantee_days=60))
    row = next(x for x in get(srv, 'terms')['rows'] if x['client'] == 'Demo Client' or 'Demo Client' in x['client'])
    assert row['payment_days'] is None and row['guarantee_days'] == 60 and row['missing'] == ['payment days', 'invoice after joining']


def test_reading_does_not_start_the_commissions_of_finance(srv):
    get(srv); start(srv); sync(srv)
    assert not q(srv, 'SELECT 1 FROM finance_settings')


def test_guarantee(srv):
    srv._day = '2027-01-20'
    a = joined(srv)                                                        # ends 10 April
    b = joined(srv, name='Bela Shah', guarantee_days=30)                   # own days: 9 February
    assert [(r['guarantee_ends'], 'terms' in r) for r in get(srv, 'guarantee')['rows']] == [('2027-02-09', False), ('2027-04-10', True)]
    assert get(srv)['guarantee'] == []
    srv._day = '2027-01-25'
    assert [r['name'] for r in get(srv)['guarantee']] == ['Bela Shah']
    srv._day = '2027-04-11'
    assert get(srv, 'guarantee')['rows'] == []


def test_tasks_for_the_invoice(srv):
    old = joined(srv, name='Old Person')
    assert tasks(srv, old, 'ma_inv') == []
    srv._day = '2027-01-02'
    start(srv); sync(srv)
    assert tasks(srv, old, 'ma_inv') == []                                 # joined before Start: on the list, no task
    srv._day = '2027-01-10'
    a = joined(srv)
    assert tasks(srv, a, 'ma_inv') == [('Make the invoice: Asha Verma', '2027-01-10', ADMIN)]
    sync(srv)
    assert len(tasks(srv, a, 'ma_inv')) == 1
    assert not [t for t in ok(cl(srv, RIYA).get('/api/reminders'))['reminders'] if 'invoice' in t['note'].lower()]     # a team member of the job
    invoice(srv, a); sync(srv)
    assert tasks(srv, a, 'ma_inv') == [] and len(tasks(srv, a, 'ma_inv', 1)) == 1
    b = joined(srv, name='Bela Shah')
    q(srv, 'DELETE FROM reminders WHERE candidate_id=?', b); sync(srv)
    assert tasks(srv, b, 'ma_inv') == []                                   # deleted by the user: not made again
    c = joined(srv, name='Chitra Joshi')
    move(srv, c, 'Placed')
    assert tasks(srv, c, 'ma_inv') == []
    move(srv, c, 'Joined')
    assert len(tasks(srv, c, 'ma_inv')) == 1
    assert q(srv, 'SELECT COUNT(*) FROM invoices')[0][0] == 1              # never an invoice by itself


def test_no_second_invoice_task(srv):
    start(srv)
    cid = person(srv, 'Asha Verma', 'Placed', joining_date='2027-01-01')
    q(srv, "INSERT INTO reminders (candidate_id, owner_id, note, due_at, done, auto_rule) VALUES (?,?,'Raise invoice: Asha Verma','2027-01-01',0,'stage:joined')", cid, CO)
    move(srv, cid, 'Joined')
    assert tasks(srv, cid, 'ma_inv') == []


def test_no_invoice_needed(srv):
    start(srv)
    a = joined(srv, '2027-01-01')
    assert len(tasks(srv, a, 'ma_inv')) == 1
    assert cl(srv).post('%s/people/%d' % (U, a), json={'no_invoice': True, 'via': 'claude'}).status_code == 403
    ok(cl(srv).post('%s/people/%d' % (U, a), json={'no_invoice': True})); sync(srv)
    assert get(srv)['invoice'] == [] and tasks(srv, a, 'ma_inv') == []
    ok(cl(srv).post('%s/people/%d' % (U, a), json={'no_invoice': False})); sync(srv)
    assert len(get(srv)['invoice']) == len(tasks(srv, a, 'ma_inv')) == 1


def test_task_before_the_guarantee_ends(srv):
    start(srv)
    a = joined(srv, '2027-01-01')                                          # ends 1 April
    day(srv, '2027-03-16')
    assert tasks(srv, a, 'ma_guar') == []
    day(srv, '2027-03-17')
    assert tasks(srv, a, 'ma_guar') == [('Guarantee of Asha Verma ends on 1 Apr 2027', '2027-03-17', ADMIN)]
    ok(terms(srv, guarantee_days=120)); sync(srv)
    assert tasks(srv, a, 'ma_guar') == []
    day(srv, '2027-04-20')
    assert len(tasks(srv, a, 'ma_guar')) == 1


def test_calls_after_joining(srv):
    start(srv)
    a = offered(srv, '2027-01-10')
    move(srv, a, 'Joined')
    assert calls(srv, a) == []                                             # off at first
    ok(cl(srv).post(JU + '/settings', json={'after_calls': True, 'caller_id': RIYA}))
    assert calls(srv, a) == ['2027-02-09', '2027-03-11']
    x = joined(srv, '2026-10-01', 'Long Ago')
    y = joined(srv, '2026-12-05', 'Not Long Ago')                          # joined before, second call still to come
    assert calls(srv, x) == [] and calls(srv, y) == ['2027-01-04', '2027-02-03']
    q(srv, 'DELETE FROM candidates WHERE id IN (?,?)', x, y)
    day(srv, '2027-02-09')
    p = one(srv, 'today')
    assert p['joined'] and p['need'] == '' and p['next_call']['why'] == '30 days after joining'
    m = ok(cl(srv, RIYA).get(MINE))['calls'][0]
    assert m['joined'] and not {'expected_fee', 'risks', 'guarantee_ends'} & set(m)
    r = ok(res(srv, outcome='no_answer'))
    assert r['next_call'] == '2027-02-10'
    day(srv, '2027-02-10')
    k = one(srv)['next_call']['call_id']
    r = ok(res(srv, call=k, still_there='no', resigned='no'))
    assert r['risks'] == ['Does not work there any more'] and r['next_call'] == '' and calls(srv, a) == []
    assert q(srv, 'SELECT resigned FROM ma_joining_calls WHERE id=?', k)[0][0] == ''
    g = get(srv)['guarantee'][0]
    assert g['left'] and g['name'] == 'Asha Verma'
    ok(res(srv, call=k, still_there='yes'))                                # a correction plans the next call again
    assert calls(srv, a) == ['2027-03-11'] and get(srv)['guarantee'] == []
    ok(cl(srv).post(JU + '/settings', json={'after_calls': False}))
    assert calls(srv, a) == []


def test_who_may_see(srv):
    a = joined(srv, '2027-01-01')
    for uid in (RIYA, FREE):
        c = cl(srv, uid)
        assert {c.get(U).status_code, c.post(U + '/terms', json={'client': 'Demo Client'}).status_code, c.post('%s/people/%d' % (U, a), json={'no_invoice': True}).status_code} == {403}
    d = get(srv, uid=OADMIN)
    assert d['invoice'] == [] and cl(srv, OADMIN).post('%s/people/%d' % (U, a), json={'no_invoice': True}).status_code == 404
    ok(terms(srv, guarantee_days=10))
    assert all(x['guarantee_days'] is None for x in get(srv, 'terms', OADMIN)['rows'])


def test_daily_read(srv, monkeypatch):
    srv._day = '2027-03-20'
    joined(srv, '2027-01-01'); invoice(srv, date='2027-01-01')
    t = lambda: ok(cl(srv).get('/api/ma/today'))
    assert [x['what'] for x in t()['money']] == ['guarantee', 'invoice overdue', 'no invoice yet'] and t()['total']['money'] == 3
    from modules import ma_money
    monkeypatch.setattr(ma_money, '_load', lambda *a: 1 / 0)
    assert t()['money'] == []


def test_joining_calls_work_when_money_fails(srv, monkeypatch):
    from modules import ma_money
    monkeypatch.setattr(ma_money, '_ops', lambda *a: 1 / 0)
    start(srv)
    assert len(calls(srv, offered(srv))) == 6


def test_pages(srv):
    srv._day = '2027-01-20'
    for i in range(27):
        person(srv, 'Person %d' % i, 'Joined', joining_date='2027-01-05')
    d = get(srv, 'invoice')
    assert len(d['rows']) == 25 and d['total'] == 27 and len(ok(cl(srv).get(U + '?view=invoice&offset=25'))['rows']) == 2 and len(get(srv)['invoice']) == 10
