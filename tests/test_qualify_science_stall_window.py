"""Science stall alerts require observed demand across the measured window."""
from types import SimpleNamespace

import pytest

from jev_factorio.campaign_progress import ProgressMonitor


SCIENCE_PACK = 'automation-science-pack'


@pytest.fixture
def observe():
    now = 0
    monitor = ProgressMonitor(window_seconds=10, clock=lambda: now)

    def sample(time, *, topic='automation', progress=0.2, consumed=0,
               session='campaign', tick=None, status='running', phases=()):
        nonlocal now
        now = time
        factory = {
            'research_progress': progress,
            'produced': {'iron-plate': 5},
            'consumed': {SCIENCE_PACK: consumed},
        }
        if topic is not None:
            factory['research'] = topic
        snapshot = SimpleNamespace(
            session_id=session, tick=time if tick is None else tick,
            factory=factory, researched=[], victory=False, world_kind='mock',
        )
        return monitor.update(snapshot, None, 'factory_wait', status, phases)

    return sample


def test_research_starting_at_end_of_window_is_not_a_sustained_stall(observe):
    observe(0, topic='', progress=None)
    report = observe(10)

    assert report['window_complete']
    assert report['elapsed_seconds'] == 10
    assert not report['no_science_consumption_alert']
    assert report['no_material_progress_alert']
    assert report['consumed_delta'] == {}
    assert report['science_consumed_per_actor_minute'] == 0
    assert report['science_consumed_per_decision'] == 0
    assert report['activity'] == 'waiting'


@pytest.mark.parametrize('consumed', [0, 3])
def test_missing_middle_topic_preserves_measured_consumption(observe, consumed):
    observe(0)
    observe(5, topic=None)
    report = observe(10, consumed=consumed)

    assert report['window_complete']
    assert not report['no_science_consumption_alert']
    assert not report['research_progress_known']
    assert report['no_material_progress_alert']
    assert report['consumed_delta'] == ({SCIENCE_PACK: consumed} if consumed else {})
    assert report['science_consumed_per_actor_minute'] == consumed * 6
    assert report['science_consumed_per_decision'] == consumed / 2


@pytest.mark.parametrize('consumed', [0, 3])
def test_full_active_window_checks_consumption_at_exact_boundary(observe, consumed):
    observe(0)
    before = observe(9)
    assert not before['window_complete']
    assert not before['no_science_consumption_alert']

    report = observe(10, consumed=consumed)
    assert report['window_complete']
    assert report['elapsed_seconds'] == 10
    assert report['no_science_consumption_alert'] is (consumed == 0)
    assert report['no_research_progress_alert']
    assert report['science_consumed_per_actor_minute'] == consumed * 6


@pytest.mark.parametrize('middle', [
    {'topic': 'logistics'}, {'progress': None}, {'progress': 0.1},
])
def test_active_demand_is_independent_of_fraction_continuity(observe, middle):
    observe(0)
    observe(5, **middle)
    phases = [
        {'stage': 'observe', 'status': 'returned', 'seconds': 2},
        {'stage': 'approach', 'status': 'returned', 'seconds': 1},
    ]
    report = observe(10, status='blocked', phases=phases)

    assert report['no_science_consumption_alert']
    assert not report['research_progress_known']
    assert not report['no_research_progress_alert']
    assert report['activity'] == 'repair-required'
    assert observe(10, phases=phases)['activity'] == 'observing'


def test_science_stall_alert_recovers_when_idle_baseline_ages_out(observe):
    observe(0, topic='')
    observe(1)
    with_idle = observe(10)
    assert with_idle['window_complete']
    assert not with_idle['no_science_consumption_alert']

    covered = observe(11)
    assert covered['elapsed_seconds'] == 10
    assert covered['window_complete']
    assert covered['no_science_consumption_alert']


@pytest.mark.parametrize('reset', ['session', 'tick'])
def test_epoch_reset_requires_a_fresh_active_window(observe, reset):
    observe(0, tick=100)
    assert observe(10, tick=110)['no_science_consumption_alert']

    session = 'next-campaign' if reset == 'session' else 'campaign'
    tick = 111 if reset == 'session' else 1
    restarted = observe(11, session=session, tick=tick)
    assert restarted['counter_epoch_reset']
    assert restarted['elapsed_seconds'] == 0
    assert not restarted['window_complete']
    assert not restarted['no_science_consumption_alert']

    assert not observe(20, session=session, tick=tick + 9)['no_science_consumption_alert']
    assert observe(21, session=session, tick=tick + 10)['no_science_consumption_alert']
