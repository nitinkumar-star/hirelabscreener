"""
AI provider switch: DeepSeek (default) or Gemini  (server.py: ai_provider,
call_deepseek -> _call_gemini_chat, get_setting wrapper; modules/wa_agent.py)

  * auto: DeepSeek when its key is set, else Gemini when its key is set
  * the ai_provider setting and the AI_PROVIDER env var choose explicitly
  * with Gemini chosen, get_setting('deepseek_api_key') is the Gemini key
  * call_deepseek sends the same payload to Gemini's OpenAI-compatible endpoint,
    with the Gemini model and thinking off, and returns the same answer shape
  * retries: model refuses reasoning_effort; thinking used up max_tokens
  * Gemini's list-shaped errors come back as a dict
  * usage is logged as provider 'gemini' at the Gemini chat rate
  * the WhatsApp agent goes through call_deepseek too

Run:   pytest test_ai_provider.py -q
"""
import os
import sys
import tempfile

import pytest

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)


@pytest.fixture(scope='module')
def srv():
    os.environ.setdefault('DATA_DIR', tempfile.mkdtemp(prefix='aiprov_'))
    import io, contextlib
    with contextlib.redirect_stdout(io.StringIO()):
        import server
    server.app.config['TESTING'] = True
    yield server


@pytest.fixture
def clean(srv, monkeypatch):
    for v in ('AI_PROVIDER', 'DEEPSEEK_API_KEY', 'GEMINI_API_KEY', 'GEMINI_CHAT_MODEL'):
        monkeypatch.delenv(v, raising=False)
    keys = ('ai_provider', 'deepseek_api_key', 'gemini_api_key', 'gemini_chat_model')
    for k in keys:
        srv.set_setting(k, '')
    monkeypatch.setattr(srv, 'over_token_cap', lambda *a, **k: False)
    srv._GEMINI_VARIANT_OK.clear()
    yield srv
    for k in keys:
        srv.set_setting(k, '')


class _R:
    def __init__(self, status, body, text=None):
        self.status_code = status
        self._b = body
        self.text = text if text is not None else str(body)

    def json(self):
        return self._b


def _ok(content='hi', finish='stop', usage=None):
    return _R(200, {'choices': [{'message': {'role': 'assistant', 'content': content},
                                 'finish_reason': finish}],
                    'usage': usage or {'prompt_tokens': 10, 'completion_tokens': 5, 'total_tokens': 15}})


@pytest.fixture
def posts(srv, monkeypatch):
    """Fake requests.post: records each call, replies from box['replies']."""
    box = {'calls': [], 'replies': []}

    def fake(url, headers=None, json=None, timeout=None, **k):
        box['calls'].append({'url': url, 'headers': headers, 'json': dict(json or {})})
        return box['replies'].pop(0) if box['replies'] else _ok()
    monkeypatch.setattr(srv.requests, 'post', fake)
    return box


PAYLOAD = {'model': 'deepseek-chat', 'temperature': 0, 'max_tokens': 300,
           'response_format': {'type': 'json_object'},
           'messages': [{'role': 'user', 'content': 'hello'}]}


def test_auto_choice(clean):
    srv = clean
    assert srv.ai_provider() == 'deepseek'
    srv.set_setting('gemini_api_key', 'AIza-test')
    assert srv.ai_provider() == 'gemini'
    srv.set_setting('deepseek_api_key', 'sk-ds')
    assert srv.ai_provider() == 'deepseek'          # DeepSeek wins in auto
    assert srv.get_setting('deepseek_api_key') == 'sk-ds'


def test_explicit_setting_and_env(clean, monkeypatch):
    srv = clean
    srv.set_setting('deepseek_api_key', 'sk-ds')
    srv.set_setting('gemini_api_key', 'AIza-test')
    srv.set_setting('ai_provider', 'gemini')
    assert srv.ai_provider() == 'gemini'
    assert srv.get_setting('deepseek_api_key') == 'AIza-test'
    assert srv.get_setting('gemini_api_key') == 'AIza-test'
    monkeypatch.setenv('AI_PROVIDER', 'deepseek')
    assert srv.ai_provider() == 'deepseek'
    assert srv.get_setting('deepseek_api_key') == 'sk-ds'


def test_gemini_without_key_reports_no_key(clean):
    srv = clean
    srv.set_setting('deepseek_api_key', 'sk-ds')
    srv.set_setting('ai_provider', 'gemini')
    assert srv.get_setting('deepseek_api_key') == ''  # features show "add a key"


def test_deepseek_route_unchanged(clean, posts):
    srv = clean
    srv.set_setting('deepseek_api_key', 'sk-ds')
    r = srv.call_deepseek('sk-ds', PAYLOAD)
    assert posts['calls'][0]['url'] == 'https://api.deepseek.com/chat/completions'
    assert posts['calls'][0]['json']['model'] == 'deepseek-chat'
    assert r.json()['choices'][0]['message']['content'] == 'hi'


def test_gemini_route(clean, posts, monkeypatch):
    srv = clean
    srv.set_setting('gemini_api_key', 'AIza-test')
    srv.set_setting('ai_provider', 'gemini')
    logged = []
    monkeypatch.setattr(srv, 'log_api_usage', lambda *a, **k: logged.append((a, k)))
    r = srv.call_deepseek(srv.get_setting('deepseek_api_key'), PAYLOAD, endpoint='test')
    c = posts['calls'][0]
    assert c['url'] == srv.GEMINI_CHAT_URL
    assert c['headers']['Authorization'] == 'Bearer AIza-test'
    assert c['json']['model'] == 'gemini-flash-lite-latest'
    assert c['json']['reasoning_effort'] == 'none'
    assert c['json']['response_format'] == {'type': 'json_object'}
    assert c['json']['messages'] == PAYLOAD['messages']
    assert PAYLOAD['model'] == 'deepseek-chat'         # caller's payload untouched
    assert r.json()['choices'][0]['message']['content'] == 'hi'
    (a, k), = logged
    assert a == ('gemini', 'gemini-flash-lite-latest')
    assert k['input_tokens'] == 10 and k['output_tokens'] == 5 and k['endpoint'] == 'test'


def test_gemini_model_override(clean, posts, monkeypatch):
    srv = clean
    srv.set_setting('gemini_api_key', 'AIza-test')
    srv.set_setting('ai_provider', 'gemini')
    srv.set_setting('gemini_chat_model', 'gemini-flash-latest')
    srv.call_deepseek('x', PAYLOAD)
    assert posts['calls'][-1]['json']['model'] == 'gemini-flash-latest'
    monkeypatch.setenv('GEMINI_CHAT_MODEL', 'gemini-pro-latest')
    srv.call_deepseek('x', PAYLOAD)
    assert posts['calls'][-1]['json']['model'] == 'gemini-pro-latest'


def _bad():
    return _R(400, [{'error': {'code': 400, 'message': 'Request contains an invalid argument.',
                               'status': 'INVALID_ARGUMENT'}}], text='invalid argument')


def _gem(srv):
    srv.set_setting('gemini_api_key', 'AIza-test')
    srv.set_setting('ai_provider', 'gemini')


def test_generic_400_tries_low_then_remembers(clean, posts):
    srv = clean
    _gem(srv)
    posts['replies'] = [_bad(), _ok('done')]
    r = srv.call_deepseek('x', PAYLOAD)
    assert [c['json'].get('reasoning_effort') for c in posts['calls']] == ['none', 'low']
    assert posts['calls'][1]['json']['max_tokens'] == 300 + 1024   # room for thinking
    assert r.json()['choices'][0]['message']['content'] == 'done'
    srv.call_deepseek('x', PAYLOAD)                                  # next call: straight to 'low'
    assert len(posts['calls']) == 3 and posts['calls'][2]['json']['reasoning_effort'] == 'low'


def test_400_falls_back_to_default_then_plain_text(clean, posts):
    srv = clean
    _gem(srv)
    posts['replies'] = [_bad(), _bad(), _bad(), _ok('{"a": 1}')]
    r = srv.call_deepseek('x', PAYLOAD)
    calls = [c['json'] for c in posts['calls']]
    assert 'reasoning_effort' not in calls[2] and 'response_format' in calls[2]
    assert 'reasoning_effort' not in calls[3] and 'response_format' not in calls[3]
    assert r.status_code == 200


def test_all_variants_fail_returns_error(clean, posts):
    srv = clean
    _gem(srv)
    posts['replies'] = [_bad(), _bad(), _bad(), _bad()]
    r = srv.call_deepseek('x', PAYLOAD)
    assert r.status_code == 400 and len(posts['calls']) == 4
    assert r.json()['error']['status'] == 'INVALID_ARGUMENT'
    assert srv._GEMINI_VARIANT_OK == {}


def test_non_400_error_is_not_retried(clean, posts):
    srv = clean
    _gem(srv)
    posts['replies'] = [_R(403, [{'error': {'code': 403, 'message': 'set up billing'}}])]
    r = srv.call_deepseek('x', PAYLOAD)
    assert r.status_code == 403 and len(posts['calls']) == 1


def test_list_error_becomes_dict(clean, posts):
    srv = clean
    srv.set_setting('gemini_api_key', 'AIza-bad')
    srv.set_setting('ai_provider', 'gemini')
    posts['replies'] = [_R(401, [{'error': {'code': 401, 'message': 'API key not valid'}}], text='bad key')]
    r = srv.call_deepseek('x', PAYLOAD)
    assert r.status_code == 401
    assert r.json()['error']['message'] == 'API key not valid'
    assert r.json().get('choices') is None             # callers' .get() works


def test_retry_when_thinking_used_budget(clean, posts):
    srv = clean
    srv.set_setting('gemini_api_key', 'AIza-test')
    srv.set_setting('ai_provider', 'gemini')
    posts['replies'] = [_ok('', finish='length'), _ok('full answer')]
    r = srv.call_deepseek('x', PAYLOAD)
    assert posts['calls'][1]['json']['max_tokens'] == 300 * 2 + 1024
    assert r.json()['choices'][0]['message']['content'] == 'full answer'


def test_thinking_tokens_billed_as_output(clean, posts, monkeypatch):
    srv = clean
    srv.set_setting('gemini_api_key', 'AIza-test')
    srv.set_setting('ai_provider', 'gemini')
    logged = []
    monkeypatch.setattr(srv, 'log_api_usage', lambda *a, **k: logged.append(k))
    posts['replies'] = [_ok('x', usage={'prompt_tokens': 100, 'completion_tokens': 20, 'total_tokens': 220})]
    srv.call_deepseek('x', PAYLOAD)
    assert logged[0]['output_tokens'] == 120


def test_pricing(srv):
    assert srv._pricing_for('gemini', 'gemini-flash-lite-latest') == {'in': 0.30, 'out': 2.50}
    assert srv._pricing_for('gemini', 'gemini-flash-latest') == {'in': 0.75, 'out': 3.75}
    assert srv._pricing_for('gemini', 'gemini-embedding-001') == srv.API_PRICING['gemini']
    assert srv._pricing_for('deepseek', 'deepseek-chat') == srv.API_PRICING['deepseek']


def test_wa_agent_uses_provider(clean, posts):
    srv = clean
    srv.set_setting('gemini_api_key', 'AIza-test')
    srv.set_setting('ai_provider', 'gemini')
    from modules import wa_agent
    posts['replies'] = [_ok('{"intent": "interested", "confidence": 0.9, "extracted_data": {}, "summary": "yes"}')]
    out = wa_agent.classify_intent('haan interested hoon', deepseek_key=srv.get_setting('deepseek_api_key'))
    assert posts['calls'][0]['url'] == srv.GEMINI_CHAT_URL
    assert out['intent'] == 'interested'
