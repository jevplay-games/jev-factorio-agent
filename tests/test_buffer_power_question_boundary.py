"""The wrapped buffer pickup's current purpose must reach the model request."""

from copy import deepcopy
from dataclasses import replace
import json

import pytest

from jev_factorio.jev_client import MockJevClient
from jev_factorio.judgments import DEFAULT_MAX_REQUEST_BYTES, select_plan
from jev_factorio.planning.decision_support import scheduling_context
from jev_factorio.planning.input_routes import InputRoutePlanner
from jev_factorio.planning.mining_outposts import MiningOutpostPlanner
from jev_factorio.planning.output_buffers import OutputBufferPlanner
from test_buffer_power_prerequisite import buffer_power_fixture


POWER = 'utility_power_prerequisite_start_evidence'
COMPONENT = 'buffer_component_prerequisite_start_evidence'
PATH = ['pipe', 'burner-inserter', 'iron-gear-wheel', 'iron-plate']


class RecordingClient(MockJevClient):
    def __init__(self, veto=False):
        self.calls = []
        self.veto = veto

    def evaluate(self, state, questions):
        self.calls.append((deepcopy(state), deepcopy(questions)))
        answers = super().evaluate(state, questions)
        if self.veto:
            key = next(key for key in questions if key.endswith('/useful_progress'))
            answers[key].update(choice='unsupported', confidence=.77,
                                probabilities={'useful': .23, 'unsupported': .77})
        return answers


def request(data, snapshot, plan, client):
    state = {'facts': snapshot.for_jev(),
             **scheduling_context(snapshot, data, [plan], 'rocket_launch')}
    result = select_plan(client, state, [plan])
    assert len(client.calls) == 1
    context, questions = client.calls[0]
    assert result.diagnostics['max_request_bytes'] == DEFAULT_MAX_REQUEST_BYTES == 48000
    assert len(json.dumps({'state': context, 'questions': questions},
                          ensure_ascii=False, allow_nan=False).encode('utf-8')) <= 48000
    assert list(context['candidate_plans']) == [plan.id]
    return result, context, questions


@pytest.mark.parametrize('planner', [OutputBufferPlanner, InputRoutePlanner, MiningOutpostPlanner])
def test_wrapped_pickup_reaches_model_with_current_power_and_component_purpose(planner):
    data, snapshot, plan = buffer_power_fixture(planner)
    result, context, questions = request(data, snapshot, plan, RecordingClient())
    row = context['candidate_evidence'][plan.id]
    offered_step = context['candidate_plans'][plan.id]['steps'][0]
    pickup = row['output_pickup_start_evidence']
    power = row[POWER]
    component = row[COMPONENT]
    assert plan.steps[0].action == 'factory_extract'
    assert offered_step['action'] == 'factory_extract'
    assert offered_step['parameters'] == plan.steps[0].parameters
    assert context['facts']['factory']['entities']['utility:lab']['unit_number'] == 20
    assert context['local_objective']['primary_target']['item'] == 'pipe'
    assert pickup['owned_source_role'] == 'recipe:iron-plate'
    assert pickup['owned_source_unit'] == 44
    assert pickup['ready_output_quantity_now'] == 10
    assert pickup['planned_pickup_quantity'] == 2
    assert pickup['planner_item_path'] == PATH
    assert pickup['native_pickup_and_inventory_delta_require_verification'] is True
    assert power['consumer_role'] == 'utility:lab'
    assert power['consumer_unit'] == 20
    assert power['consumer_demand']['technology'] == 'study'
    assert power['next_action_kind'] == 'utility_chain_output_pickup_start'
    assert power['connections_current']['boiler_to_engine_steam'] is False
    assert power['does_not_establish_electricity_or_research_completion'] is True
    assert component['next_part'] == 'inserter'
    assert component['component_item'] == 'burner-inserter'
    assert component['native_recipe_batches'] == {'burner-inserter': 1, 'iron-gear-wheel': 1}
    assert (component['component_input_required'], component['actor_item_now'],
            component['component_input_deficit']) == (3, 1, 2)
    assert component['component_craft_build_and_flow_require_native_verification'] is True
    for suffix in ('/useful_progress', '/benefit'):
        instruction = questions[plan.id + suffix]['instructions']
        assert POWER in instruction and COMPONENT in instruction
        assert 'Contrary current facts can make usefulness unsupported' in instruction
    assert 'does not finish the downstream target or prove pickup' in questions[plan.id + '/benefit']['instructions']
    assert result.plan_id == plan.id


@pytest.mark.parametrize('change', ['receipt', 'source_unit', 'dependency'])
def test_changed_current_facts_lose_power_qualification_at_request(change):
    data, snapshot, plan = buffer_power_fixture()
    if change == 'receipt':
        snapshot.factory['output_buffers']['sources']['recipe:iron-plate']['parts']['chest']['receipt'] = ''
    elif change == 'source_unit':
        snapshot.factory['production_sites']['sources']['recipe:iron-plate']['source_unit'] = 999
    else:
        materials = deepcopy(plan.materials)
        materials['utility_power_prerequisite']['observed_tick'] -= 1
        plan = replace(plan, materials=materials)
    _, context, questions = request(data, snapshot, plan, RecordingClient())
    assert context['candidate_evidence'][plan.id][POWER] is None
    for suffix in ('/useful_progress', '/benefit'):
        assert POWER not in questions[plan.id + suffix]['instructions']
    if change != 'dependency':
        assert context['candidate_evidence'][plan.id][COMPONENT] is None
        assert COMPONENT not in questions[plan.id + '/benefit']['instructions']


def test_model_usefulness_veto_survives_valid_witness_and_positive_benefit():
    data, snapshot, plan = buffer_power_fixture()
    result, context, questions = request(data, snapshot, plan, RecordingClient(veto=True))
    assert context['candidate_evidence'][plan.id][POWER] is not None
    assert POWER in questions[plan.id + '/useful_progress']['instructions']
    assert result.plan_id is None
    assert result.diagnostics['benefit_gate'][plan.id]['passed'] is True
    assert result.diagnostics['usefulness_gate'][plan.id]['passed'] is False
    assert result.diagnostics['candidate_rejections'][plan.id] == ['no_demonstrated_progress']
