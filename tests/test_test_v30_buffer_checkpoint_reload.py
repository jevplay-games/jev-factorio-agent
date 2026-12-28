"""Exercise the captured V30 buffer dependency through composed checkpoints."""
from copy import deepcopy
from dataclasses import asdict
import json
from pathlib import Path

import pytest

from jev_factorio.background import BackgroundWorkLoop
from jev_factorio.buffer_controller import buffered_loop_type
from jev_factorio.input_controller import input_loop_type
from jev_factorio.outpost_controller import outpost_loop_type
from jev_factorio.planning.buffer_demand import purpose
from jev_factorio.planning.output_buffers import OutputBufferPlanner
from jev_factorio.state import GameSnapshot
from test_capital_investments import Backend
from test_registered_furnace_service import native


class NoProvider:
    def evaluate(self, *args, **kwargs):
        pytest.fail('Planning must not call the provider')


class NoMutationBackend(Backend):
    def act(self, *args, **kwargs):
        pytest.fail('Planning must not act on the backend')

    def execute(self, *args, **kwargs):
        pytest.fail('Planning must not mutate the backend')


def capture():
    saved = json.loads((Path(__file__).parent / 'fixtures/native-v30-output-buffer-cycle.json').read_text())
    assert saved['accepted_validation']['payload']['accepted'] is True
    snapshot = GameSnapshot(**saved['snapshot'])
    snapshot._atomic_inventory_verified = snapshot._coherent_observation_verified = (snapshot.session_id, snapshot.tick)
    _, catalog = native()
    assert sorted(name for name, row in catalog.technologies.items() if row['researched']) == sorted(snapshot.researched)
    return saved, snapshot, catalog


def test_v30_checkpoint_reloads_preserve_paid_buffer_and_exhausted_capital(tmp_path):
    saved, snapshot, catalog = capture()
    kind = outpost_loop_type(input_loop_type(buffered_loop_type(BackgroundWorkLoop)))
    backend = NoMutationBackend(catalog, deepcopy(snapshot))
    loop = kind(backend, NoProvider(), policy='jev', target='rocket_launch',
                factory_scheduling='ready-work', tick_seconds=0)
    loop.catalog = catalog
    loop.memory = kind.memory_type(snapshot.session_id, 'rocket_launch', last_tick=snapshot.tick,
                                   **saved['planner_memory'])
    loop.memory.failures['unrelated:retained-history'] = 3
    row = snapshot.factory['output_buffers']['sources']['recipe:iron-plate']
    paid = deepcopy(row['parts'])
    assert paid['chest']['paid'] == 1
    loop.memory.output_commitments = {'recipe:iron-plate': {
        'layout': row['layout'], 'source_unit': row['source_unit'], 'parts': deepcopy(paid)}}
    expected_memory = asdict(loop.memory)
    failures = deepcopy(loop.memory.failures)
    assert len([k for k, v in failures.items() if k.startswith('capital:') and v == 2]) == 4
    before = asdict(snapshot)
    backend_before = deepcopy(backend.state.__dict__)
    path = tmp_path / 'checkpoint.json'

    def compile_offer():
        plans, _ = loop._work_candidates(snapshot)
        offers = [p for p in plans if p.steps[0].action in {'factory_craft', 'factory_craft_job'}
                  and p.steps[0].parameters.get('recipe') == 'iron-gear-wheel']
        assert len(offers) == 1
        plan = offers[0]
        step = plan.steps[0]
        assert step.parameters['batches'] == 1
        assert step.costs == {'iron-plate': 2}
        proof = purpose(snapshot, catalog, plan)
        assert proof is not None
        assert proof['paid_parts'] == paid
        assert proof['part'] == 'inserter'
        assert proof['parent_item_path'] == ['automation-science-pack', 'iron-gear-wheel', 'iron-plate']
        assert plan.materials['local_objective']['item'] == 'burner-inserter'
        assert loop.memory.failures == failures
        assert loop.memory.capital_investment is None
        assert loop.memory.output_commitments['recipe:iron-plate']['parts'] == paid
        assert asdict(snapshot) == before and backend.state.__dict__ == backend_before
        assert backend.calls == []
        return (step.action, step.parameters['recipe'], step.parameters['batches'], step.costs, proof)

    uninterrupted = compile_offer()
    for _ in range(2):
        loop.memory.save(path)
        wire = json.loads(path.read_text())
        assert wire['failures'] == failures
        assert wire['output_commitments'] == expected_memory['output_commitments']
        assert wire['background_schema'] == 2
        assert wire['input_routes_schema'] == wire['outposts_schema'] == 1
        restored = kind.memory_type.load(path, snapshot.session_id, 'rocket_launch')
        assert restored is not loop.memory
        assert asdict(restored) == expected_memory
        loop.memory = restored
        assert compile_offer() == uninterrupted


def test_v30_real_component_cycle_still_rejected_with_separate_catalog():
    _, snapshot, catalog = capture()
    before = deepcopy(snapshot.__dict__)
    catalog.recipes['iron-gear-wheel']['ingredients'] = [
        {'type': 'item', 'name': 'burner-inserter', 'amount': 1}]
    planner = OutputBufferPlanner(catalog, snapshot, 'rocket_launch')
    planner._economic_acquiring = True
    with pytest.raises(ValueError, match='(?i)cycl'):
        planner.candidates()
    assert planner._acquiring_buffer is False
    assert snapshot.__dict__ == before
