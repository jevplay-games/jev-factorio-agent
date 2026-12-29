"""A sidecar must not turn incompatible research evidence into progress."""
import pytest

from jev_factorio import research_catalog as rc
from jev_factorio.dashboard import EventWriter, Monitor, project_state
from test_catalog_current_fallback import catalog


def example(researched):
    raw = catalog(None)
    raw['technologies']['hidden-tech'] = {'hidden': True}
    raw['state']['researched'] = researched
    return raw


@pytest.mark.parametrize('researched', [['rocket-silo', 'foreign'], ['foreign']])
def test_unknown_researched_withholds_state_and_recovers(tmp_path, researched):
    sidecar, events = tmp_path / rc.FILENAME, tmp_path / 'events'
    raw = example(researched)
    # Parser compatibility remains unchanged; the read boundary detects loss.
    assert rc.parse(raw)['state']['researched'] == [n for n in researched if n == 'rocket-silo']
    rc.write(sidecar, raw)
    parsed = rc.read(sidecar)
    assert parsed['state'] is None
    assert 'trigger' in rc.Tree(parsed).path
    with EventWriter(events):
        pass
    monitor = Monitor(events, research=sidecar)
    monitor.poll()
    view = monitor.snapshot()['view']
    assert monitor.research_status == 'ok'
    assert monitor.research_tree is not None
    assert view['research']['status'] == 'no research state'
    assert not any(row.get('state') == 'done' and row.get('key') == 'rocket-silo'
                   for row in view['milestones'])

    rc.write(sidecar, example(['ordinary', 'hidden-tech']))
    assert rc.read(sidecar)['state']['researched'] == ['ordinary', 'hidden-tech']
    monitor.poll()
    research = monitor.snapshot()['view']['research']
    assert research['status'] == 'ok'
    assert research['source'] == 'catalog'
    assert research['path_done'] == 1
    assert research['current']['name'] == 'trigger'


def test_telemetry_uses_tree_with_incompatible_sidecar_state(tmp_path):
    sidecar, events = tmp_path / rc.FILENAME, tmp_path / 'events'
    rc.write(sidecar, example(['foreign']))
    with EventWriter(events) as writer:
        writer.emit('observation', 2, state=project_state({
            'tick': 10, 'session_id': 'session', 'game_version': '2.0.77',
            'researched': ['ordinary'],
            'factory': {'research': None, 'research_progress': None},
        }))
    monitor = Monitor(events, research=sidecar)
    monitor.poll()
    research = monitor.snapshot()['view']['research']
    assert monitor.research_state is None
    assert research['status'] == 'ok'
    assert research['source'] == 'telemetry'
    assert research['path_done'] == 1
    assert research['current']['name'] == 'trigger'


@pytest.mark.parametrize('researched', [[], {}, ['hidden-tech']])
def test_known_hidden_and_empty_lua_tables_are_accepted(tmp_path, researched):
    sidecar = tmp_path / rc.FILENAME
    rc.write(sidecar, example(researched))
    state = rc.read(sidecar)['state']
    assert state['researched'] == (researched if isinstance(researched, list) else [])
