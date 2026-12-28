"""Versionless milestones must not inherit explicit version provenance."""
import pytest

from jev_factorio import research_catalog as rc
from jev_factorio.dashboard import EventWriter, Monitor, project_state
from test_research_catalog import DATA_20, raw_catalog


@pytest.fixture
def setup_monitor(tmp_path):
    events, sidecar = tmp_path / 'events', tmp_path / rc.FILENAME
    rc.write(sidecar, raw_catalog(DATA_20))
    with EventWriter(events) as writer:
        monitor = Monitor(events, research=sidecar)

        def observe(tick, researched=None, version=None):
            state = {'tick': tick}
            if researched is not None:
                state['researched'] = researched
            if version is not None:
                state['game_version'] = version
            writer.emit('observation', 2, state=project_state(state))
            monitor.poll()
            return monitor.snapshot()['view']

        yield monitor, observe


def milestone(view, key):
    return next(row for row in view['milestones'] if row['key'] == key)


def test_mixed_history_keeps_unknown_additions_out_of_matched_history(setup_monitor):
    monitor, observe = setup_monitor
    red, green = 'automation-science-pack', 'logistic-science-pack'
    view = observe(10, [red], '2.0.77')
    assert (view['research']['source'], view['research']['version_identity']) == ('telemetry', 'matched')
    assert (milestone(view, red)['state'], milestone(view, red)['tick']) == ('done', None)
    view = observe(20, [red, green])
    assert (view['research']['source'], view['research']['version_identity']) == ('telemetry', 'unknown')
    assert (milestone(view, green)['state'], milestone(view, green)['tick']) == ('done', 20)
    view = observe(30, version='2.0.77')
    assert (view['research']['source'], view['research']['version_identity']) == ('telemetry-history', 'unknown')
    assert (milestone(view, green)['state'], milestone(view, green)['tick']) == ('done', 20)
    view = observe(40, [red], '2.0.77')
    assert (view['research']['source'], view['research']['version_identity']) == ('telemetry', 'matched')
    assert milestone(view, green)['state'] != 'done'
    assert green not in monitor.research_seen
    view = observe(50, [red, green], '2.0.77')
    assert (milestone(view, green)['state'], milestone(view, green)['tick']) == ('done', 50)
    view = observe(60)
    assert (view['research']['source'], view['research']['version_identity']) == ('telemetry-history', 'matched')
    assert (milestone(view, green)['state'], milestone(view, green)['tick']) == ('done', 50)


def test_matched_observation_reobserves_legacy_addition_at_new_tick(setup_monitor):
    _, observe = setup_monitor
    red, green = 'automation-science-pack', 'logistic-science-pack'
    observe(10, [red], '2.0.77')
    observe(20, [red, green])
    view = observe(30, [red, green], '2.0.77')
    assert view['research']['version_identity'] == 'matched'
    assert (milestone(view, green)['state'], milestone(view, green)['tick']) == ('done', 30)


def test_first_versioned_observation_replaces_versionless_history(setup_monitor):
    monitor, observe = setup_monitor
    red, green = 'automation-science-pack', 'logistic-science-pack'
    observe(10, [red, green])
    view = observe(20, [red], '2.0.77')
    assert view['research']['version_identity'] == 'matched'
    assert (milestone(view, red)['state'], milestone(view, red)['tick']) == ('done', 20)
    assert green not in monitor.research_seen
    view = observe(30)
    assert (view['research']['source'], view['research']['version_identity']) == ('telemetry-history', 'matched')
    assert milestone(view, red)['tick'] == 20


def test_known_mismatch_survives_legacy_and_incomplete_observations(setup_monitor):
    _, observe = setup_monitor
    red, green = 'automation-science-pack', 'logistic-science-pack'
    for view in (observe(10, [red], '1.1.110'), observe(20, [red, green]), observe(30)):
        assert view['research'] == {'status': 'version mismatch', 'version': '2.0.77',
                                    'observed_version': '1.1.110'}
    view = observe(40, [red, green], '2.0.77')
    assert view['research']['version_identity'] == 'matched'
    assert milestone(view, green)['tick'] is None


def test_pure_legacy_history_remains_visible_with_unknown_provenance(setup_monitor):
    _, observe = setup_monitor
    red, green = 'automation-science-pack', 'logistic-science-pack'
    observe(10, [red])
    view = observe(20, [red, green])
    assert (view['research']['source'], view['research']['version_identity']) == ('telemetry', 'unknown')
    assert (milestone(view, green)['state'], milestone(view, green)['tick']) == ('done', 20)
    view = observe(30)
    assert (view['research']['source'], view['research']['version_identity']) == ('telemetry-history', 'unknown')
    assert (milestone(view, red)['state'], milestone(view, red)['tick']) == ('done', None)
    assert (milestone(view, green)['state'], milestone(view, green)['tick']) == ('done', 20)
