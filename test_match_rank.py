"""
Matching Candidates score — modules/match_rank.py (pure functions)

Run:   pytest test_match_rank.py -q
"""
import os
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

from modules import match_rank as mr
from modules import card_facts as cf


JOB = {'role': 'Solar Design Engineer', 'client': 'L&T', 'location': 'Pune / Bengaluru',
       'exp_min': 5, 'exp_max': 10, 'ctc_max': 15}


def spec(**kw):
    m = dict(JOB, **kw.pop('m', {}))
    return mr.job_spec(m, kw.get('breakdown'), kw.get('groups'), kw.get('excluded'), kw.get('must'))


def person(**kw):
    p = {'designation': 'Solar Design Engineer', 'company': 'Tata Power', 'experience': 7, 'ctc_current': 12,
         'location': 'Pune', 'preferred_location': '', 'key_skills': '["PVsyst", "AutoCAD"]'}
    p.update(kw)
    return p


def run(p, s, sim=0.8, mean=0.5, std=0.1, text=''):
    return mr.score(p, s, sim, mean, std, text)


def test_in_range_person_scores_high_and_is_not_out():
    r = run(person(), spec(must=['PVsyst']))
    assert not r['out_of_range']
    assert r['parts']['exp'] == 100 and r['parts']['ctc'] == 100 and r['parts']['location'] == 100
    assert r['parts']['skills'] == 100 and r['score'] >= 80


def test_experience_far_outside_is_out_of_range():
    r = run(person(experience=18), spec())
    assert r['out_of_range'] and r['score'] <= mr.OUT_CAP
    assert 'exp far above' in r['flags'] and 'Experience 18' in r['why_out'][0]
    near = run(person(experience=11), spec())                 # within 2 yrs above: a flag, not out
    assert not near['out_of_range'] and near['parts']['exp'] == 60 and 'exp high' in near['flags']


def test_over_budget_is_out_but_slightly_over_is_a_flag():
    r = run(person(ctc_current=25), spec())
    assert r['out_of_range'] and r['parts']['ctc'] == 0
    s = run(person(ctc_current=16), spec())                   # 16 <= 15 * 1.1
    assert not s['out_of_range'] and 'CTC slightly above budget' in s['flags']
    e = run(person(ctc_current=12, ctc_expected=30), spec())
    assert not e['out_of_range'] and 'expects 30 LPA' in e['flags'] and e['parts']['ctc'] == 70


def test_unknown_fields_stay_visible_but_rank_below_a_complete_profile():
    r = run(person(experience=0, ctc_current=0, location=''), spec())
    assert r['parts']['exp'] is None and r['parts']['ctc'] is None and r['parts']['location'] is None
    assert not r['out_of_range']
    full = run(person(), spec())
    assert r['score'] < full['score'] and 'check details' in r['flags']     # v3: an empty field counts low
    # a job with no limits does not judge them at all
    free = run(person(experience=30, ctc_current=90), spec(m={'exp_min': 0, 'exp_max': 0, 'ctc_max': 0, 'location': ''}))
    assert not free['out_of_range'] and free['parts']['exp'] is None and free['parts']['location'] is None


def test_city_aliases_ncr_and_relocation():
    assert run(person(location='Bangalore'), spec())['parts']['location'] == 100     # Bengaluru on the job
    ncr = spec(m={'location': 'Gurugram'})
    assert run(person(location='Noida'), ncr)['parts']['location'] == 100
    assert run(person(location='Chennai', preferred_location='Pune'), spec())['parts']['location'] == 100
    # a wide wish is not the right city: it ranks between the same state and the city itself
    for wish in ('Anywhere', 'India', 'Anywhere in South India'):
        r = run(person(location='Chennai', preferred_location=wish), spec())
        assert r['parts']['location'] == 70 and 'open to relocate' in r['flags'] and 'right location' not in r['why'], wish
    r = run(person(location='Coimbatore', preferred_location='Anywhere in South India'), spec(m={'location': 'Indore'}))
    assert r['parts']['location'] == 30 and 'relocation' in r['flags']
    assert run(person(location='Bangalore', preferred_location='India'), spec())['parts']['location'] == 100
    far = run(person(location='Chennai'), spec())
    assert far['parts']['location'] == 30 and 'relocation' in far['flags'] and not far['out_of_range']
    pan = spec(m={'location': 'Pan India'})
    assert run(person(location='Chennai'), pan)['parts']['location'] is None


def test_excluded_term_current_vs_resume():
    s = spec(groups=[['solar']], excluded=['EPC'])
    cur = run(person(designation='EPC Site Engineer'), s)
    assert cur['out_of_range'] and 'EPC' in cur['why_out'][0]
    old = run(person(), s, text='Resume: 2015-2017 worked with an EPC contractor')
    assert not old['out_of_range'] and 'mentions EPC' in old['flags']


def test_skills_use_breakdown_equivalents_and_boolean_groups():
    bd = {'core': [{'skill': 'PV plant design', 'equivalents': ['PVsyst', 'solar layout']},
                   {'skill': 'SCADA', 'equivalents': []}],
          'titles': ['Design Engineer'], 'companies': {'target': ['Tata Power'], 'avoid': ['Waaree']}}
    s = spec(breakdown=bd, groups=[['inverter', 'string sizing']])
    r = run(person(), s, text='did string sizing for 50 MW')
    assert r['skills'] == {'hit': 2, 'total': 3, 'missing': ['SCADA']} and r['parts']['skills'] == 67
    assert r['title_fit'] == 'Design Engineer' and 'target co.' in r['flags']
    bad = run(person(company='Waaree Energies'), s)
    assert bad['out_of_range'] and 'avoid list' in bad['why_out'][0]


def test_phrases_match_whole_words_only():
    h = mr.Haystack('Sr. Engineer - C++ / B2B sales; Javascript')
    assert h.has('c++') and h.has('b2b sales') and h.has('engineer')
    assert not h.has('java') and not h.has('sales engineer')


def test_role_part_is_calibrated_to_the_database():
    sims = [0.40, 0.42, 0.45, 0.47, 0.50, 0.52, 0.55, 0.60, 0.62, 0.70]
    mean, std = mr.calibrate(sims)
    assert mr.role_part(mean, mean, std) == 50
    assert mr.role_part(0.70, mean, std) > 75 > mr.role_part(0.55, mean, std)
    assert mr.role_part(0.40, mean, std) <= 30
    assert mr.role_part(0.7, 0.5, 0.0) == 50                  # one candidate only: no spread


def test_ai_blend_and_caps():
    r = run(person(), spec())
    base = r['rule_score']
    mr.apply_ai(r, {'verdict': 'open', 'score': 90, 'reason': 'fits'})
    assert r['score'] == round(0.4 * base + 0.6 * 90, 1) and r['ai']['verdict'] == 'open'
    s = run(person(), spec())
    mr.apply_ai(s, {'verdict': 'skip', 'score': 80})
    assert s['score'] <= mr.OUT_CAP
    o = run(person(ctc_current=40), spec())
    mr.apply_ai(o, {'verdict': 'open', 'score': 95})
    assert o['score'] <= mr.OUT_CAP                             # the AI cannot lift an out-of-range person
    u = run(person(), spec())
    mr.apply_ai(u, {'verdict': 'unknown', 'score': None})
    assert 'ai' not in u and u['score'] == u['rule_score']


def test_penalise_and_mark_out():
    r = run(person(), spec())
    before = r['score']
    mr.penalise(r, 5, 'was not suitable')
    assert r['score'] == round(before - 5, 1) and 'was not suitable' in r['flags']
    mr.mark_out(r, 'Rejected by L&T before')
    assert r['out_of_range'] and r['score'] <= mr.OUT_CAP and r['why_out'][-1] == 'Rejected by L&T before'


def test_card_text_feeds_the_screener_facts():
    p = person(ctc_expected=16, notice_period=30, career_summary='Leads PV design.', qualification='B.Tech')
    t = mr.card_text(p, ['Engineer at Waaree'], 'Projects: 100 MW Rewa')
    assert t.splitlines()[0] == 'Current: Solar Design Engineer at Tata Power'
    assert 'Previous: Engineer at Waaree' in t and 'expects 16 LPA' in t and 'Resume extract: Projects' in t
    f = cf.card_facts(t, {'locations': ['Pune']}, {'target': ['Tata Power'], 'avoid': ['Waaree']})
    assert f['company'] == 'target' and f['exp'] == 7 and f['ctc'] == 12
    assert mr.resume_part('Name\nKey Skills: x\nResume:\nhello world') == 'hello world'
    assert mr.resume_part('no resume') == ''
