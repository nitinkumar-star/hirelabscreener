"""
Claude connector served by the ATS itself (modules/mcp_connector.py).

Runs the whole flow against the real Flask app: OAuth discovery, sign-in with
MCP_SECRET, PKCE token swap, then MCP calls whose tools reach the ATS in
process, signed in as the service account.

The app is started in a child process because the connector is mounted while
server.py is imported (MCP_SECRET must be set first), and other test files
import server.py without it.

Run:   pytest test_mcp_connector.py -q
"""
import json
import os
import subprocess
import sys
import tempfile
import textwrap

HERE = os.path.dirname(os.path.abspath(__file__))

SCRIPT = textwrap.dedent(r'''
    import base64, hashlib, io, contextlib, json, os, sys
    from urllib.parse import urlsplit, parse_qs
    sys.path.insert(0, %(here)r)
    with contextlib.redirect_stdout(io.StringIO()) as boot:
        import server
    assert '[connector] Claude connector mounted' in boot.getvalue(), boot.getvalue()
    CO, SVC = 982, 9802
    c = server.get_db(); now = server.ts()
    c.execute("INSERT OR REPLACE INTO companies (id, name, status, created_at) VALUES (?,?,?,?)", (CO, 'Conn Co', 'active', now))
    c.execute("INSERT OR REPLACE INTO users (id, username, password_hash, display_name, role, status, company_id, "
              "is_company_admin, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
              (SVC, 'svc_claude', server.hash_password('svc-pass-123'), 'Claude', 'user', 'approved', CO, 1, now))
    c.execute("INSERT INTO mandates (owner_id, client, role, status, created_at) VALUES (?,?,?,?,?)",
              (CO, 'Acme', 'Connector Role', 'active', now))
    c.commit(); c.close()

    out = {}
    cl = server.app.test_client()
    H = {'X-Forwarded-Proto': 'https', 'Host': 'ats.example.com'}

    # unauthenticated MCP call -> 401 pointing at the resource metadata
    r = cl.post('/connector/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'initialize'}, headers=H)
    out['unauth'] = [r.status_code, r.headers.get('WWW-Authenticate', '')]
    out['prm'] = cl.get('/.well-known/oauth-protected-resource/connector/mcp', headers=H).get_json()
    out['asm'] = cl.get('/.well-known/oauth-authorization-server/connector', headers=H).get_json()
    out['health'] = cl.get('/connector/health').get_json()

    reg = cl.post('/connector/register', json={'redirect_uris': ['https://claude.ai/api/mcp/auth_callback']})
    out['register'] = reg.status_code
    verifier = 'v' * 50
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
    q = {'client_id': reg.get_json()['client_id'], 'redirect_uri': 'https://claude.ai/api/mcp/auth_callback',
         'state': 'st1', 'code_challenge': challenge, 'code_challenge_method': 'S256', 'response_type': 'code'}
    page = cl.get('/connector/authorize', query_string=q)
    out['form'] = [page.status_code, 'action="/connector/authorize"' in page.get_data(as_text=True)]
    out['evil'] = cl.get('/connector/authorize', query_string=dict(q, redirect_uri='https://evil.example/cb')).status_code
    out['wrong'] = cl.post('/connector/authorize', data=dict(q, secret='nope')).status_code
    ok = cl.post('/connector/authorize', data=dict(q, secret=os.environ['MCP_SECRET']))
    loc = urlsplit(ok.headers['Location']); qs = parse_qs(loc.query)
    out['redirect'] = [ok.status_code, loc.netloc, qs.get('state')]
    out['bad_pkce'] = cl.post('/connector/token', data={'code': qs['code'][0], 'code_verifier': 'x'}).status_code
    tok = cl.post('/connector/token', data={'code': qs['code'][0], 'code_verifier': verifier}).get_json()
    A = dict(H, Authorization='Bearer ' + tok['access_token'])

    def rpc(method, params=None):
        r = cl.post('/connector/mcp', json={'jsonrpc': '2.0', 'id': 7, 'method': method, 'params': params or {}}, headers=A)
        return r.status_code, r.get_json()

    out['init'] = rpc('initialize')[1]['result']['serverInfo']
    out['tools'] = sorted(t['name'] for t in rpc('tools/list')[1]['result']['tools'])
    res = rpc('tools/call', {'name': 'list_mandates', 'arguments': {}})[1]['result']
    out['mandates'] = json.loads(res['content'][0]['text']) if not res.get('isError') else res
    res = rpc('tools/call', {'name': 'ats_read', 'arguments': {'path': '/api/settings'}})[1]['result']
    out['refused'] = res['content'][0]['text']
    # personal sign-in: Claude works as the sourcer, not as the service account
    c = server.get_db()
    for uid, un in ((9803, 'conn_src'), (9804, 'conn_other')):
        c.execute("INSERT OR REPLACE INTO users (id, username, password_hash, display_name, role, status, company_id, "
                  "is_company_admin, created_at) VALUES (?,?,?,?,?,?,?,0,?)",
                  (uid, un, server.hash_password('user-pass-123'), un, 'user', 'approved', CO, now))
    mine = c.execute("INSERT INTO mandates (owner_id, client, role, status, assigned_user_id, created_at) VALUES (?,?,?,?,?,?)",
                     (CO, 'Acme', 'Sourcer Role', 'active', 9803, now)).lastrowid
    c.commit(); c.close()
    import mcp_server
    mcp_server.ALLOW_WRITES = True
    out['user_form'] = 'name="username"' in page.get_data(as_text=True)
    bad = cl.post('/connector/authorize', data=dict(q, username='conn_src', password='wrong'))
    out['user_wrong'] = [bad.status_code, 'Invalid username or password' in bad.get_data(as_text=True)]
    ok = cl.post('/connector/authorize', data=dict(q, username='conn_src', password='user-pass-123'))
    code = parse_qs(urlsplit(ok.headers['Location']).query)['code'][0]
    tok = cl.post('/connector/token', data={'code': code, 'code_verifier': verifier}).get_json()
    SA, A = A, dict(H, Authorization='Bearer ' + tok['access_token'])
    res = rpc('tools/call', {'name': 'list_mandates', 'arguments': {}})[1]['result']
    out['user_sees'] = [m['role'] for m in json.loads(res['content'][0]['text'])['mandates']]
    res = rpc('tools/call', {'name': 'add_candidate', 'arguments': {'mandate_id': mine, 'name': 'Claude Cand', 'phone': '9812345678'}})[1]['result']
    cid = json.loads(res['content'][0]['text'])['ids'][0]
    # CV file: the tool gives a link, the file is posted there and lands on the profile
    def link(args):
        res = rpc('tools/call', {'name': 'cv_upload_link', 'arguments': args})[1]['result']
        return res if res.get('isError') else json.loads(res['content'][0]['text'])
    def send(url, data, name):
        r = cl.post(urlsplit(url).path, data={'cv': (io.BytesIO(data), name)}, headers=H)
        return r.status_code, r.get_json()
    lk = link({'candidate_id': cid}); url = lk['upload_url']
    out['cv_link'] = [url.startswith('https://ats.example.com/connector/cv/'), lk['candidate']]
    pg = cl.get(urlsplit(url).path, headers=H)
    out['cv_page'] = [pg.status_code, 'Upload the CV of Claude Cand' in pg.get_data(as_text=True)]
    out['cv_fake'] = send(url, b'<html>', 'a.pdf')[0]
    out['cv_sent'] = send(url, b'%%PDF-1.4 hello', 'Claude Cand CV.pdf')
    c = server.get_db()
    row = c.execute('SELECT cv_path, cv_original_name FROM candidates WHERE id=?', (cid,)).fetchone(); c.close()
    out['cv_row'] = [row[1], open(os.path.join(server.CV_DIR, row[0]), 'rb').read().decode()]
    out['cv_by'] = [r[0] for r in server.get_db().execute(
        "SELECT actor_id FROM stage_history WHERE candidate_id=? AND note LIKE 'CV uploaded%%'", (cid,))]
    out['cv_tampered'] = send(url[:-3] + 'AAA', b'%%PDF-1.4', 'a.pdf')[0]
    out['cv_other_token'] = send('/connector/cv/' + tok['access_token'], b'%%PDF-1.4', 'a.pdf')[0]
    out['cv_new'] = send(link({'mandate_id': mine})['upload_url'], b'%%PDF-1.4 x', 'Ravi_Rao.pdf')
    c = server.get_db()
    out['added_by'] = c.execute('SELECT actor_id FROM stage_history WHERE candidate_id=?', (cid,)).fetchone()[0]
    other = c.execute("SELECT id FROM mandates WHERE role='Connector Role'").fetchone()[0]
    res = rpc('tools/call', {'name': 'add_candidate', 'arguments': {'mandate_id': other, 'name': 'X'}})[1]['result']
    ocid = c.execute("INSERT INTO candidates (owner_id, mandate_id, name, created_at) VALUES (?,?,?,?)", (CO, other, 'Not Mine', now)).lastrowid
    c.commit()
    out['cv_not_mine'] = [bool(link({'candidate_id': ocid}).get('isError')), bool(link({'mandate_id': other}).get('isError'))]
    out['user_other_job'] = bool(res.get('isError'))
    c.execute('UPDATE users SET session_version=1 WHERE id=9803'); c.commit(); c.close()
    out['cv_after_new_password'] = send(url, b'%%PDF-1.4', 'a.pdf')[0]
    out['user_after_new_password'] = rpc('initialize')[0]
    A = SA
    out['service_still'] = rpc('initialize')[0]
    out['cv_service'] = send(link({'candidate_id': cid})['upload_url'], b'%%PDF-1.4 newer', 'new.pdf')[1]
    mcp_server.ALLOW_WRITES = False
    out['cv_writes_off'] = bool(link({'candidate_id': cid}).get('isError'))
    out['notif'] = cl.post('/connector/mcp', json={'jsonrpc': '2.0', 'method': 'notifications/initialized'}, headers=A).status_code
    out['get'] = cl.get('/connector/mcp', headers=A).status_code
    print('RESULT' + json.dumps(out))
''')


def test_connector_inside_the_ats():
    env = dict(os.environ,
               DATA_DIR=tempfile.mkdtemp(prefix='mcpconn_'),
               MCP_SECRET='test-connector-secret-0123456789',
               ATS_USERNAME='svc_claude', ATS_PASSWORD='svc-pass-123',
               MCP_ALLOW_WRITES='false', COOKIE_SECURE='1')
    env.pop('ATS_BASE_URL', None)
    env.pop('PUBLIC_BASE_URL', None)
    p = subprocess.run([sys.executable, '-c', SCRIPT % {'here': HERE}], env=env,
                       capture_output=True, text=True, timeout=300, cwd=HERE)
    line = [l for l in p.stdout.splitlines() if l.startswith('RESULT')]
    assert line, p.stdout[-3000:] + p.stderr[-3000:]
    out = json.loads(line[-1][len('RESULT'):])

    assert out['unauth'][0] == 401
    assert 'https://ats.example.com/.well-known/oauth-protected-resource/connector/mcp' in out['unauth'][1]
    assert out['prm'] == {'resource': 'https://ats.example.com/connector/mcp',
                          'authorization_servers': ['https://ats.example.com/connector']}
    assert out['asm']['authorization_endpoint'] == 'https://ats.example.com/connector/authorize'
    assert out['asm']['token_endpoint'] == 'https://ats.example.com/connector/token'
    assert out['health']['secret_set'] is True and out['health']['status'] == 'ok'

    assert out['register'] == 201
    assert out['form'] == [200, True]
    assert out['evil'] == 400
    assert out['wrong'] == 401
    assert out['redirect'] == [302, 'claude.ai', ['st1']]
    assert out['bad_pkce'] == 400

    assert out['init']['name'] == 'hirelab-screener'
    assert 'list_mandates' in out['tools'] and 'ats_read' in out['tools']
    assert 'send_candidate_email' not in out['tools']          # writes off
    assert any(m.get('role') == 'Connector Role' for m in out['mandates']['mandates']), out['mandates']
    assert 'error' in out['refused']                            # not in the catalog
    assert out['user_form'] and out['user_wrong'] == [401, True]
    assert out['user_sees'] == ['Sourcer Role']                 # only their own position
    assert out['added_by'] == 9803 and out['user_other_job']
    assert out['user_after_new_password'] == 401 and out['service_still'] == 200
    assert out['cv_link'] == [True, 'Claude Cand'] and out['cv_page'] == [200, True]
    assert out['cv_sent'][0] == 200 and out['cv_sent'][1]['ok'] and out['cv_sent'][1]['name'] == 'Claude Cand'
    assert out['cv_row'] == ['Claude Cand CV.pdf', '%PDF-1.4 hello'] and out['cv_by'] == [9803]
    assert out['cv_fake'] == 400
    assert out['cv_tampered'] == 403 and out['cv_other_token'] == 403 and out['cv_after_new_password'] == 403
    assert out['cv_new'][0] == 422 and out['cv_new'][1]['need'] == ['name']      # no text to read: nothing is added
    assert out['cv_not_mine'] == [True, True]
    assert out['cv_service']['ok'] and out['cv_writes_off']
    assert out['notif'] == 202
    assert out['get'] == 405


def test_not_mounted_without_secret():
    env = dict(os.environ, DATA_DIR=tempfile.mkdtemp(prefix='mcpconn_'))
    env.pop('MCP_SECRET', None)
    code = textwrap.dedent(r'''
        import io, contextlib, sys
        sys.path.insert(0, %(here)r)
        with contextlib.redirect_stdout(io.StringIO()):
            import server
        cl = server.app.test_client()
        print('RESULT', cl.post('/connector/mcp', json={}).status_code, cl.get('/connector/health').status_code)
    ''') % {'here': HERE}
    p = subprocess.run([sys.executable, '-c', code], env=env, capture_output=True, text=True, timeout=300, cwd=HERE)
    line = [l for l in p.stdout.splitlines() if l.startswith('RESULT')]
    assert line, p.stdout[-2000:] + p.stderr[-2000:]
    assert line[-1].split()[1:] == ['404', '404']
