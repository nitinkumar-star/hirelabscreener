"""
Skills / tags saved as plain text instead of a JSON list (Dec 2026).

Run:   pytest test_skill_lists.py -q

A bulk-added candidate had key_skills = '"Sales Management | LinkedIn: https://..."'.
Talent search then hung on "Searching your database..." and the profile would
not open. The API now always returns lists, bulk add saves a list, and a
startup repair rewrites old rows.
"""
import json

from test_naukri_screen import srv, cl, CO, ADMIN, M_A  # noqa: F401  (fixtures)

BAD = json.dumps('Sales Management | LinkedIn: https://www.linkedin.com/in/x/')


def test_skills_list_shapes():
    import server
    f = server.skills_list
    assert f(['A', ' B ', '', None]) == ['A', 'B']
    assert f('["A","B"]') == ['A', 'B']
    assert f(BAD) == ['Sales Management']
    assert f('MCCB, LV; ACB') == ['MCCB', 'LV', 'ACB']
    assert f('') == [] and f(None) == [] and f('[]') == []
    assert f('["Sales, Marketing"]') == ['Sales, Marketing']    # items of a real list are kept whole


def _bad_row(srv, cid=97301):
    conn = srv.get_db()
    conn.execute("INSERT OR REPLACE INTO candidates (id, mandate_id, name, company, stage, owner_id, created_at, "
                 "updated_at, key_skills, status_tags, secondary_skills) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                 (cid, M_A, 'Vishesh Arya', 'C&S Electric Ltd', 'Screening', CO, srv.ts(), srv.ts(),
                  BAD, '"Hot"', 'Cables'))
    conn.commit(); conn.close()


def test_api_returns_lists_for_text_skills(srv):
    _bad_row(srv)
    c = cl(srv, ADMIN)
    r = c.get('/api/central-db/search?q=vishesh').get_json()
    row = [x for x in r['candidates'] if x['id'] == 97301][0]
    assert row['key_skills'] == ['Sales Management'] and row['status_tags'] == ['Hot']
    d = c.get('/api/candidates/97301').get_json()
    assert d['key_skills'] == ['Sales Management'] and d['secondary_skills'] == ['Cables']
    lst = c.get('/api/mandates/%d/candidates' % M_A).get_json()
    assert [x for x in lst if x['id'] == 97301][0]['key_skills'] == ['Sales Management']


def test_startup_repair_rewrites_rows(srv):
    _bad_row(srv, 97302)
    conn = srv.get_db()
    try:
        assert srv._fix_candidate_list_cols(conn) >= 3
        r = conn.execute('SELECT key_skills, status_tags, secondary_skills FROM candidates WHERE id=97302').fetchone()
        assert json.loads(r['key_skills']) == ['Sales Management']
        assert json.loads(r['status_tags']) == ['Hot'] and json.loads(r['secondary_skills']) == ['Cables']
        assert srv._fix_candidate_list_cols(conn) == 0          # nothing left to do on the next start
    finally:
        conn.close()


def test_bulk_add_saves_a_list(srv):
    c = cl(srv, ADMIN)
    r = c.post('/api/mandates/%d/candidates/bulk' % M_A,
               json={'candidates': [{'name': 'Bulk Person', 'company': 'X', 'key_skills': 'Sales | LinkedIn: https://x'}]})
    assert r.status_code == 200
    conn = srv.get_db()
    v = conn.execute("SELECT key_skills FROM candidates WHERE name='Bulk Person' ORDER BY id DESC").fetchone()['key_skills']
    conn.close()
    assert json.loads(v) == ['Sales']
