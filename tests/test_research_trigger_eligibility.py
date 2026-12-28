"""Eligibility of display-only idle research triggers."""
import copy

import pytest

from jev_factorio import research_catalog as rc
from jev_factorio.dashboard import EventWriter, Monitor


def catalog():
    return {
        'schema': rc.SCHEMA, 'version': '2.0.77', 'mods': {},
        'technologies': {
            'rocket-silo': {'prerequisites': ['a-blocked', 'b-ready', 'disabled']},
            'a-blocked': {'prerequisites': ['missing'], 'trigger': {'type': 'craft-item'}},
            'b-ready': {'trigger': {'type': 'mine-entity'}},
            'disabled': {'enabled': False, 'trigger': {'type': 'craft-item'}},
            'ordinary': {},
        },
        'state': {'tick': 1, 'researched': [], 'current': None, 'progress': None},
    }


def summary(raw, researched=(), current=None, progress=None, **kwargs):
    return rc.Tree(rc.parse(raw)).summary(set(researched), current, progress, {}, **kwargs)


def test_missing_prerequisite_and_disabled_topic_do_not_mask_eligible_sibling():
    raw = catalog()
    result = summary(raw, researched={'missing'})
    assert result['current']['name'] == 'b-ready'
    assert result['current']['progress'] is None
    assert result['available'] == 1
    assert summary(raw, researched={'b-ready'})['current'] is None
    assert summary(raw, researched={'b-ready'})['available'] == 0


@pytest.mark.parametrize('trigger', [{'item': 'iron-plate'}, {'type': ''},
                                     {'type': 'bad type', 'item': 'iron'}, 4])
def test_malformed_trigger_metadata_is_not_a_trigger(trigger):
    raw = catalog()
    raw['technologies']['b-ready']['trigger'] = trigger
    assert summary(raw)['current'] is None


def test_trigger_type_with_trailing_newline_does_not_mask_eligible_sibling():
    raw = catalog()
    raw['technologies']['a-blocked']['prerequisites'] = []
    raw['technologies']['a-blocked']['trigger'] = {'type': 'craft-item\n', 'item': 'iron-plate'}
    parsed = rc.parse(raw)
    assert 'type' not in parsed['technologies']['a-blocked']['trigger']
    result = rc.Tree(parsed).summary(set(), None, None, {})
    assert result['current']['name'] == 'b-ready'


def test_known_prerequisite_and_deterministic_order_and_gates():
    raw = catalog()
    raw['technologies']['missing'] = {}
    raw['technologies']['rocket-silo']['prerequisites'].append('c-ready')
    raw['technologies']['c-ready'] = {'trigger': {'type': 'craft-item'}}
    assert summary(raw)['current']['name'] == 'b-ready'
    assert summary(raw, researched={'missing'})['current']['name'] == 'b-ready'
    assert summary(raw, researched={'missing', 'b-ready', 'c-ready'})['current']['name'] == 'a-blocked'
    assert summary(raw, researched={'missing', 'a-blocked', 'b-ready', 'c-ready'})['current'] is None
    assert summary(raw, allow_trigger=False)['current'] is None
    current = summary(raw, current='ordinary', progress=.4)['current']
    assert current['name'] == 'ordinary' and current['progress'] == .4


def test_monitor_polls_replacement_with_dangling_prerequisite(tmp_path):
    sidecar, events = tmp_path / rc.FILENAME, tmp_path / 'events'
    raw = catalog()
    original = copy.deepcopy(raw)
    original['technologies']['a-blocked']['prerequisites'] = []
    rc.write(sidecar, original)
    with EventWriter(events):
        pass
    monitor = Monitor(events, research=sidecar)
    monitor.poll()
    assert monitor.snapshot()['view']['research']['current']['name'] == 'a-blocked'
    rc.write(sidecar, raw)
    monitor.poll()
    research = monitor.snapshot()['view']['research']
    assert research['status'] == 'ok'
    assert research['current']['name'] == 'b-ready'
    assert research['current']['progress'] is None
    assert research['available'] == 1


def test_known_disabled_prerequisite_requires_research_evidence():
    raw = catalog()
    raw['technologies']['b-ready']['prerequisites'] = ['disabled']
    assert summary(raw)['current'] is None
    assert summary(raw, researched={'disabled'})['current']['name'] == 'b-ready'
