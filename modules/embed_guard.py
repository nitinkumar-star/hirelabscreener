"""
Embedding account guard (Dec 2026)

When the AI-search account has no balance, every call fails until somebody pays.
The background worker used to try six times per person and start again every six
hours, for every person. Now one failed "no balance" call pauses the account:

  background work    one probe every PAUSE_BACKGROUND seconds
  a user's action    one try every PAUSE_USER seconds

A successful call, or another key / base URL, ends the pause. Kept in memory: a
restart costs one probe. Keys are hashed, never stored or printed.
"""

import hashlib
import threading
import time

PAUSE_BACKGROUND = 6 * 3600
PAUSE_USER = 600

_MARKERS = ('HTTP 402', 'INSUFFICIENT ACCOUNT BALANCE', 'INSUFFICIENT BALANCE', 'INSUFFICIENT_QUOTA',
            'INSUFFICIENT_BALANCE', 'CREDITS ARE DEPLETED', 'PAYMENT REQUIRED')
_lock = threading.Lock()
_blocked = {}                 # account -> {'at': time, 'error': text}
_recovered = threading.Event()


def is_no_balance(err):
    e = str(err or '').upper()
    return any(m in e for m in _MARKERS)


def account(key, base):
    return hashlib.sha256(('%s|%s' % (key or '', base or '')).encode('utf-8')).hexdigest()[:24]


def note(acc, err):
    """Remember a failed call; only "no balance" pauses the account."""
    if is_no_balance(err):
        with _lock:
            _blocked[acc] = {'at': time.time(), 'error': str(err)[:400]}


def ok(acc):
    with _lock:
        was = _blocked.pop(acc, None)
    if was:
        _recovered.set()


def paused(acc, seconds=PAUSE_BACKGROUND):
    """The stored error while the account is paused, else ''."""
    with _lock:
        b = _blocked.get(acc)
    return b['error'] if b and time.time() - b['at'] < seconds else ''


def take_recovered():
    """True once after an account came back, so waiting jobs can start at once."""
    if _recovered.is_set():
        _recovered.clear()
        return True
    return False


def provider_name(base):
    b = str(base or '').lower()
    return 'Google' if 'googleapis' in b else 'OpenAI' if 'openai.com' in b else 'Jina' if 'jina' in b or not b else 'AI provider'


def off_message(err, base):
    """What the recruiter reads when AI search cannot be used."""
    if is_no_balance(err):
        why = '%s balance is finished' % provider_name(base)
    elif 'no embedding api key' in str(err or '').lower():
        why = 'no API key is set (Settings)'
    else:
        why = '%s did not answer' % provider_name(base)
    return 'AI search is off: %s. People are matched on function, company, skills, title, experience, CTC and city.' % why
