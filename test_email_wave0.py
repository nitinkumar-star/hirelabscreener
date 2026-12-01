"""
Email Box, Wave 0 of the Gmail gap report (Dec 2026): quick UI fixes.

These are layout / keyboard fixes inside index.html. They were checked in a
real browser at 390, 600, 800 and 1280 px wide; this file guards the pieces
that made them work so a later edit does not quietly undo them.

Run:   pytest test_email_wave0.py -q
"""
import os
import re

ROOT = os.path.dirname(os.path.abspath(__file__))
HTML = open(os.path.join(ROOT, 'index.html'), encoding='utf-8').read()


def _narrow_css():
    """All CSS inside @media (max-width: 900px) blocks."""
    out = []
    for m in re.finditer(r'@media \(max-width: ?900px\)\{', HTML):
        depth, i = 1, m.end()
        while depth and i < len(HTML):
            depth += {'{': 1, '}': -1}.get(HTML[i], 0)
            i += 1
        out.append(HTML[m.end():i])
    return '\n'.join(out)


def test_f1_search_panel_is_placed_inside_the_window():
    assert 'function _ebAdvPlace()' in HTML
    body = HTML[HTML.index('function _ebAdvPlace()'):HTML.index('function ebAdvGo()')]
    assert "position='fixed'" in body and 'Math.max(pad' in body and 'vw-w-pad' in body
    adv = HTML[HTML.index('function ebAdvSearch()'):HTML.index('function _ebAdvPlace()')]
    assert '_ebAdvPlace();' in adv


def test_h2_escape_closes_menus_and_dialogs_first():
    i = HTML.index("if(e.key!=='Escape') return;")
    block = HTML[i:i + 700]
    for needle in ('.gm-menu.open', 'modal-gmkeys', 'eb2-adv', 'stopImmediatePropagation'):
        assert needle in block
    # registered in the capture phase, so it runs before the shortcut handler
    assert '},true);' in HTML[i:i + 900]


def test_d2_folders_wrap_instead_of_hiding_behind_a_scrollbar():
    css = _narrow_css()
    assert 'scrollbar-width:none' not in css.split('.gm-nav{', 1)[1].split('}', 1)[0]
    assert re.search(r'\.gm-folders\{[^}]*flex-wrap:wrap !important', css)
    assert not re.search(r'\.gm-folders\{[^}]*overflow-x:auto', css)


def test_e7_mail_leaves_room_for_the_chat_button():
    assert '.gm{padding-bottom:76px}' in HTML
    assert re.search(r'\.gm\{flex-direction:column;padding:4px 8px 76px\}', _narrow_css())
