"""
Company, place and function names — modules/match_text.py (pure functions)

Run:   pytest test_match_text.py -q
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from modules import match_text as mt
from modules import card_facts as cf


@pytest.mark.parametrize('emp,name,yes', [
    ('ABB', 'ABB India', True), ('ABB India Ltd', 'ABB', True), ('Siemens Limited', 'Siemens India', True),
    ('Schneider', 'Schneider Electric India', True), ('C & S ELECTRIC LTD', 'C&S Electric', True),
    ('C and S Electric Pvt Ltd', 'C&S Electric', True), ('Larsen & Toubro', 'L&T', True),
    ('Tata Projects', 'Tata Power', False), ('Tata', 'Tata Power', False), ('Abbott Labs', 'ABB', False),
    ('Siemens Energy', 'Siemens India', False), ('L&T Technology Services', 'L&T', False), ('', 'ABB', False),
    ('ABB', '', False), ('India Ltd', 'India Pvt Ltd', False)])
def test_same_company(emp, name, yes):
    assert mt.same_company(emp, name) is yes


@pytest.mark.parametrize('job,have,fit', [
    ('Bangalore / Bengaluru', 'Bengaluru', 100), ('Gujarat', 'Vadodara', 100), ('Madhya Pradesh / nearby MP territory', 'Bhopal', 100),
    ('Indore', 'Bhopal', 60), ('Indore', 'Remote, Chennai, Hyderabad', 30), ('Indore', 'Kochi, India', 30), ('Indore', 'India', 100),
    ('Indore', 'Anywhere in India', 100), ('Kolkata/Gurgaon', 'Noida', 100), ('Pan India', 'Pune', None), ('Mumbai, India', 'Kochi', 30),
    ('Pune', '', None), ('Indore', 'Anywhere in South India', 30), ('Chennai', 'Anywhere in South India', 100), ('Indore', 'South India', 30),
    ('Hyderabad', 'South', 100), ('Delhi', 'North India', 100), ('Noida', 'Northern region', 100), ('Pune', 'Anywhere in Maharashtra', 100),
    ('Indore', 'Anywhere in Maharashtra', 30), ('Indore', 'Anywhere', 100), ('Indore', 'Anywhere is fine', 100), ('Indore', 'Anywhere in the Gulf', None),
    ('Indore', 'South India, Indore', 100), ('Mumbai', 'North and West India', 100), ('Guwahati', 'North East India', 100), ('Guwahati', 'East India', 30),
    ('South India', 'Chennai', 100), ('South India', 'Pune', 30), ('Delhi', 'Mumbai', 30), ('Kolkata', 'West Bengal', 60)])
def test_place_fit(job, have, fit):
    assert mt.place_fit(mt.Places(have), mt.Places(job)) == fit


@pytest.mark.parametrize('title,fn', [
    ('Area Sales Manager', 'sales'), ('Territory Manager', 'sales'), ('Key Account Manager', 'sales'), ('Project Sales Engineer', 'sales'),
    ('Manager - Sales & Marketing', 'sales'), ('Business Development Manager', 'bd'), ('Marketing Manager', 'marketing'),
    ('Application Engineer', 'presales'), ('Tendering Engineer', 'presales'), ('After Sales Service Engineer', 'service'),
    ('Field Service Engineer', 'service'), ('Production Manager', 'production'), ('QA/QC Engineer', 'quality'),
    ('Purchase Manager', 'procurement'), ('Sr. Electrical Design Engineer', 'design'), ('Commissioning Engineer', 'projects'),
    ('Technical Trainer', 'training'), ('Assistant Manager', ''), ('Senior Engineer', ''), ('', '')])
def test_function_of_title(title, fn):
    assert mt.function_of_title(title) == fn


def test_card_location_uses_the_same_city_names():
    assert cf.location_fit('Asha\n8y\nBengaluru', ['Bangalore / Bengaluru']) is True
    assert cf.location_fit('Asha\n8y\nAhmedabad', ['Gujarat']) is True
    assert cf.location_fit('Anand Example\n8y\nPune', ['Gujarat']) is False      # a first name is not a city


def test_current_line_other_labels():
    assert cf.current_line('A\nCurrent CTC: 12 LPA\nCurrent: Sales Engineer at ABB') == 'Current: Sales Engineer at ABB'
    assert cf.current_line('A\nCurrent\nPrevious\nSales Engineer at ABB') == 'Sales Engineer at ABB'
