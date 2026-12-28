"""Rolling research evidence must cover every retained observation."""
from types import SimpleNamespace

import pytest

from jev_factorio.campaign_progress import ProgressMonitor


class Samples:
    def __init__(self):
        self.time = 0
        self.monitor = ProgressMonitor(window_seconds=10, clock=lambda: self.time)
        self.state = SimpleNamespace(session_id='session', tick=0, researched=[],
                                     factory={}, victory=False, world_kind='mock')

    def add(self, time, topic='study', progress=0.2, researched=()):
        self.time = time
        self.state.tick = time
        self.state.researched = list(researched)
        self.state.factory = {'research': topic, 'research_progress': progress,
                              'produced': {'iron': time},
                              'consumed': {'automation-science-pack': time}}
        return self.monitor.update(self.state, None, 'observe', 'running')


@pytest.mark.parametrize('middle', [
    {'progress': None}, {'progress': float('nan')}, {'topic': 'other'},
    {'topic': ''}, {'progress': 0.1},
])
def test_discontinuous_window_is_unknown_and_recovers_after_samples_age_out(middle):
    samples = Samples()
    samples.add(0)
    samples.add(5, **middle)
    row = samples.add(10, progress=0.3)
    assert row['window_complete']
    assert not row['research_progress_known']
    assert not row['research_progress']
    assert not row['no_research_progress_alert']
    assert row['produced_delta'] == {'iron': 10}
    assert row['consumed_delta'] == {'automation-science-pack': 10}
    assert row['activity'] == 'waiting'
    samples.add(15, progress=0.3)
    row = samples.add(20, progress=0.3)
    assert row['research_progress_known']
    assert row['no_research_progress_alert']


def test_regression_is_unknown_even_when_end_matches_start():
    samples = Samples()
    samples.add(0, progress=0.2)
    samples.add(5, progress=0.8)
    row = samples.add(10, progress=0.2)
    assert not row['research_progress_known']
    assert not row['no_research_progress_alert']


@pytest.mark.parametrize('end,advanced', [(0.2, False), (0.4, True)])
def test_comparable_flat_and_advancing_windows(end, advanced):
    samples = Samples()
    samples.add(0)
    samples.add(5, progress=0.2 if not advanced else 0.3)
    row = samples.add(10, progress=end)
    assert row['research_progress_known']
    assert row['research_progress'] is advanced
    assert row['no_research_progress_alert'] is (not advanced)


def test_completion_is_retained_even_when_fraction_continuity_is_unknown():
    samples = Samples()
    samples.add(0)
    samples.add(5, topic='other', progress=None, researched=['completed'])
    row = samples.add(10, researched=['completed'])
    assert row['technology_progress'] and row['research_progress']
    assert not row['research_progress_known']
    assert not row['no_research_progress_alert']


def test_no_active_topic_is_not_comparable():
    samples = Samples()
    samples.add(0, topic='')
    row = samples.add(10, topic='')
    assert not row['research_progress_known']
    assert not row['no_research_progress_alert']
