"""Fresh economic admission through the public controller step."""
from copy import deepcopy

import pytest

from test_capital_investments import Backend, make_loop, scenario, wait


class ChangingBackend(Backend):
    def __init__(self, data, state, change=None):
        super().__init__(data, state)
        self.observations = 0
        self.change = change

    def observe(self):
        self.observations += 1
        if self.observations == 2 and self.change:
            self.change(self.state)
        return super().observe()


def remove_research(state):
    state.factory['research'] = None
    state.factory['research_queue'] = []


@pytest.mark.parametrize('change,expected', [(None, 1), (remove_research, 0)])
def test_fresh_demand_controls_first_dispatch(tmp_path, change, expected):
    data, state = scenario()
    backend = ChangingBackend(data, state, change)
    loop = make_loop(backend, tmp_path / 'campaign.json', primary=lambda s: wait(data, s))
    loop.step()
    assert len(backend.calls) == expected
    if expected:
        assert backend.calls[0][0] == 'factory_craft'
    else:
        assert loop.memory.capital_investment is None
        for _ in range(2):
            loop.step()
        assert all(action != 'factory_craft' for action, _ in backend.calls)


@pytest.mark.parametrize('progress', [0.85, 0.90])
def test_reduced_workload_or_payback_rejects_selected_kit(tmp_path, progress):
    data, state = scenario()
    backend = ChangingBackend(data, state, lambda s: s.factory.update(research_progress=progress))
    loop = make_loop(backend, tmp_path / 'campaign.json', primary=lambda s: wait(data, s))
    loop.step()
    assert backend.calls == []
    assert loop.memory.capital_investment is None
    assert any(e.get('reason') == 'fresh_demand_changed' for e in loop.memory.history)


def test_unpaid_checkpoint_reload_rechecks_demand(tmp_path):
    data, state = scenario()
    backend = ChangingBackend(data, state)
    path = tmp_path / 'campaign.json'
    loop = make_loop(backend, path, primary=lambda s: wait(data, s))
    observe = loop._observe

    def stop_before_dispatch(stage='observe'):
        if stage == 'pre_dispatch_observe':
            raise RuntimeError('simulated stop')
        return observe(stage)

    loop._observe = stop_before_dispatch
    with pytest.raises(RuntimeError, match='simulated stop'):
        loop.step()
    assert loop.memory.capital_investment['unpaid'] is True
    remove_research(state)
    for _ in range(2):
        resumed = make_loop(backend, path, resume=True, primary=lambda s: wait(data, s))
        resumed.step()
    assert all(action != 'factory_craft' for action, _ in backend.calls)
    assert resumed.memory.capital_investment is None


def test_failed_selection_save_never_dispatches(tmp_path, monkeypatch):
    data, state = scenario()
    backend = ChangingBackend(data, state)
    loop = make_loop(backend, tmp_path / 'campaign.json', primary=lambda s: wait(data, s))
    monkeypatch.setattr(loop.memory, 'save', lambda path: (_ for _ in ()).throw(OSError('save failed')))
    with pytest.raises(OSError, match='save failed'):
        loop.step()
    assert backend.calls == []
    with pytest.raises(RuntimeError, match='persistence failed'):
        loop.step()
    assert backend.calls == []


def test_paid_investment_survives_research_removal(tmp_path):
    from test_capital_investments import offer
    data, state = scenario()
    backend = ChangingBackend(data, state)
    path = tmp_path / 'campaign.json'
    loop = make_loop(backend, path, primary=lambda s: wait(data, s))
    loop.step()
    intent = deepcopy(loop.memory.capital_investment)
    assert intent['unpaid'] is False
    remove_research(state)
    backend.advance()
    resumed = make_loop(backend, path, resume=True, primary=lambda s: offer(data, s))
    resumed.step()
    assert resumed.memory.capital_investment['deadline_tick'] == intent['deadline_tick']
    assert [a for a, _ in backend.calls] == ['factory_craft', 'factory_craft']


def test_immediate_native_precondition_failure_does_not_spend(tmp_path):
    data, state = scenario()
    backend = ChangingBackend(data, state, lambda s: s.inventory.update({'iron-plate': 0}))
    loop = make_loop(backend, tmp_path / 'campaign.json', primary=lambda s: wait(data, s))
    loop.step()
    assert backend.calls == []
    assert not loop.memory.pending and not loop.memory.reservations
    assert loop.memory.capital_investment is None or loop.memory.capital_investment['unpaid']


def test_catalog_drift_preserves_intent_and_prevents_dispatch(tmp_path):
    data, state = scenario()
    def drift(_):
        data.recipes['iron-gear-wheel']['energy'] *= 2
    backend = ChangingBackend(data, state, drift)
    loop = make_loop(backend, tmp_path / 'campaign.json', primary=lambda s: wait(data, s))
    loop.step()
    assert backend.calls == []
    assert loop.memory.status == 'uncertain'
    assert loop.memory.capital_investment['unpaid'] is True


def test_session_drift_cannot_dispatch(tmp_path):
    data, state = scenario()
    backend = ChangingBackend(data, state, lambda s: setattr(s, 'session_id', 'different-session'))
    loop = make_loop(backend, tmp_path / 'campaign.json', primary=lambda s: wait(data, s))
    with pytest.raises(ValueError, match='Session changed'):
        loop.step()
    assert backend.calls == []


def test_model_wait_change_has_one_selection_and_no_capital_dispatch(tmp_path):
    from jev_factorio.jev_client import MockJevClient

    data, state = scenario()
    backend = ChangingBackend(data, state)

    class ChangingModel(MockJevClient):
        def __init__(self):
            self.calls = 0

        def evaluate(self, snapshot, questions):
            self.calls += 1
            remove_research(state)
            return super().evaluate(snapshot, questions)

    model = ChangingModel()
    loop = make_loop(backend, tmp_path / 'campaign.json', primary=lambda s: wait(data, s))
    loop.policy = 'jev'
    loop.jev = model
    loop.step()
    assert model.calls == 1
    assert backend.calls == []
    assert any(e['kind'] == 'capital_committed' for e in loop.memory.history)
    assert loop.memory.capital_investment is None


def test_failed_write_ahead_save_reloads_unpaid_selection(tmp_path, monkeypatch):
    data, state = scenario()
    backend = ChangingBackend(data, state)
    path = tmp_path / 'campaign.json'
    loop = make_loop(backend, path, primary=lambda s: wait(data, s))
    save = loop.memory.save
    calls = 0

    def fail_second_save(path):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError('write-ahead failed')
        return save(path)

    monkeypatch.setattr(loop.memory, 'save', fail_second_save)
    with pytest.raises(OSError, match='write-ahead failed'):
        loop.step()
    assert backend.calls == []
    remove_research(state)
    resumed = make_loop(backend, path, resume=True, primary=lambda s: wait(data, s))
    resumed.step()
    assert backend.calls == []
    assert resumed.memory.capital_investment is None


def test_changed_binding_fails_native_admission_without_spending(tmp_path):
    data, state = scenario()
    backend = ChangingBackend(data, state, lambda s: s.factory.update(player_connected=False))
    loop = make_loop(backend, tmp_path / 'campaign.json', primary=lambda s: wait(data, s))
    loop.step()
    assert backend.calls == []
    assert loop.memory.capital_investment['unpaid'] is True
    assert not loop.memory.pending and not loop.memory.reservations


def test_cheaper_fresh_step_is_not_substituted(tmp_path):
    data, state = scenario()
    backend = ChangingBackend(data, state, lambda s: s.inventory.update({'iron-gear-wheel': 3}))
    loop = make_loop(backend, tmp_path / 'campaign.json', primary=lambda s: wait(data, s))
    loop.step()
    assert backend.calls == []
    assert loop.memory.capital_investment is None
    assert any(e.get('reason') == 'fresh_demand_changed' for e in loop.memory.history)


def test_new_native_queue_preserves_unpaid_intent(tmp_path):
    data, state = scenario()
    backend = ChangingBackend(data, state, lambda s: s.factory.update(crafting_queue=1))
    loop = make_loop(backend, tmp_path / 'campaign.json', primary=lambda s: wait(data, s))
    loop.step()
    assert backend.calls == []
    assert loop.memory.capital_investment['unpaid'] is True
    assert loop.memory.active_plan is not None
    assert not any(e['kind'] == 'capital_abandoned' for e in loop.memory.history)

@pytest.mark.parametrize('rejection', ['storage', 'maintenance', 'cancelled', 'ambiguous'])
def test_pre_entry_rejection_restores_unpaid_on_restart(tmp_path, rejection, monkeypatch):
    from threading import Event
    from jev_factorio.controller import DispatchCancelledBeforeEntry
    from jev_factorio.operational_safety import StoragePressure, MaintenanceAdmissionClosed

    data, state = scenario()
    backend = ChangingBackend(data, state)
    path = tmp_path / 'campaign.json'
    loop = make_loop(backend, path, primary=lambda s: wait(data, s))
    cancelled = Event()
    cancelled.set()
    monkeypatch.setattr(loop, '_async_execution_context', lambda: {
        'cancelled': cancelled, 'dispatch_entered': rejection == 'ambiguous'})

    def reject(*args, **kwargs):
        if rejection in {'cancelled', 'ambiguous'}:
            loop.memory.attempt['dispatch_phases']['dispatch'] = {
                'status': 'failed', 'error_code': ('cancelled_before_entry'
                                                   if rejection == 'cancelled' else 'unknown')}
            raise DispatchCancelledBeforeEntry
        raise {'storage': StoragePressure, 'maintenance': MaintenanceAdmissionClosed}[rejection]()

    monkeypatch.setattr(loop._trace, 'dispatch', reject)
    loop.step()
    assert not backend.calls
    assert loop.memory.capital_investment['unpaid'] is (rejection != 'ambiguous')
    remove_research(state)
    resumed = make_loop(backend, path, resume=True, primary=lambda s: wait(data, s))
    resumed.step()
    assert not backend.calls
    if rejection == 'ambiguous':
        assert resumed.memory.capital_investment['unpaid'] is False
        assert resumed.memory.pending
    else:
        assert resumed.memory.capital_investment is None


@pytest.mark.parametrize('change,dispatch', [('tick', True), ('quantity', False), ('source', False)])
def test_transfer_admission_tracks_action_not_clock(tmp_path, change, dispatch):
    from test_factory import machine
    data, state = scenario()
    state.inventory['iron-plate'] = 0
    state.factory['entities']['recipe:iron-plate'] = machine(
        output={'iron-plate': 10}, unit_number=73)

    def advance(s):
        s.tick += 1
        for capability in ('input_routes', 'output_buffers', 'mining_outposts'):
            if capability in s.factory:
                s.factory[capability]['tick'] = s.tick
        if change == 'quantity':
            s.factory['entities']['recipe:iron-plate']['output']['iron-plate'] = 8
        elif change == 'source':
            s.factory['entities']['recipe:iron-plate']['output']['iron-plate'] = 0

    backend = ChangingBackend(data, state, advance)
    loop = make_loop(backend, tmp_path / 'campaign.json', primary=lambda s: wait(data, s))
    loop.step()
    if dispatch:
        assert backend.calls[0][0] == 'factory_extract'
        assert backend.calls[0][1]['receipt'] == '1000:factory_extract:recipe:iron-plate:iron-plate'
    else:
        assert backend.calls == []
        assert loop.memory.capital_investment is None


def test_transfer_receipt_normalization_is_strict():
    from dataclasses import replace
    from jev_factorio.capital_controller import _same_planned_step
    from jev_factorio.planning.ready_work import ReadyWorkPlanner

    data, state = scenario()
    selected = ReadyWorkPlanner(data, state, 'rocket_launch')._transfer(
        'recipe:iron-plate', 'iron-plate', 10, extracting=True).steps[0]
    def change(**parameters):
        return replace(selected, parameters={**selected.parameters, **parameters})
    assert _same_planned_step(selected, change(receipt='1001:factory_extract:recipe:iron-plate:iron-plate'))
    assert not _same_planned_step(selected, change(quantity=9, receipt='1001:factory_extract:recipe:iron-plate:iron-plate'))
    assert not _same_planned_step(selected, change(role='other', receipt='1001:factory_extract:other:iron-plate'))
    assert not _same_planned_step(selected, change(receipt='abc:factory_extract:recipe:iron-plate:iron-plate'))
    assert not _same_planned_step(selected, change(receipt=':factory_extract:recipe:iron-plate:iron-plate'))


def test_rejection_after_payment_keeps_paid_marker(tmp_path, monkeypatch):
    from jev_factorio.operational_safety import StoragePressure
    from test_capital_investments import offer

    data, state = scenario()
    backend = ChangingBackend(data, state)
    path = tmp_path / 'campaign.json'
    loop = make_loop(backend, path, primary=lambda s: wait(data, s))
    loop.step()
    assert loop.memory.capital_investment['unpaid'] is False
    backend.advance()
    resumed = make_loop(backend, path, resume=True, primary=lambda s: offer(data, s))
    def reject(*args, **kwargs):
        raise StoragePressure()
    monkeypatch.setattr(resumed._trace, 'dispatch', reject)
    resumed.step()
    assert resumed.memory.capital_investment['unpaid'] is False
    from jev_factorio.memory import CampaignMemory
    reloaded = CampaignMemory.load(path, state.session_id, 'rocket_launch')
    assert reloaded.capital_investment['unpaid'] is False

@pytest.mark.parametrize('action,receipt,new_receipt', [
    ('factory_buffer_build', 'buffer:1000:73:chest', 'buffer:1001:73:chest'),
    ('factory_input_build', '1000:layout:73:chest', '1001:layout:73:chest'),
    ('factory_outpost_build', '1000:layout:73:chest', '1001:layout:73:chest'),
])
def test_construction_receipts_only_ignore_clock(action, receipt, new_receipt):
    from dataclasses import replace
    from jev_factorio.capital_controller import _same_planned_step
    from dataclasses import dataclass
    @dataclass
    class PlannedStep:
        action: str
        parameters: dict
    step = PlannedStep(action, {'layout': 'layout:73', 'part': 'chest', 'receipt': receipt})
    def changed(**kw):
        return replace(step, parameters={**step.parameters, **kw})
    assert _same_planned_step(step, changed(receipt=new_receipt))
    assert not _same_planned_step(step, changed(layout='other', receipt=new_receipt))
    assert not _same_planned_step(step, changed(receipt=new_receipt.replace('1001', 'bad')))
    assert not _same_planned_step(step, changed(receipt=new_receipt.replace('73', '74')))


def test_capital_buffer_planner_receipt_survives_clock_and_layout_change():
    from jev_factorio.capital_controller import _same_planned_step
    from jev_factorio.planning.mining_outposts import MiningOutpostPlanner
    from jev_factorio.planning import capital
    from test_factory import machine
    data, state = scenario()
    state.inventory.update({'iron-plate': 0, 'wooden-chest': 1})
    state.factory['entities']['recipe:iron-plate'] = machine(
        unit_number=73, fuel={'coal': 10}, input={'iron-ore': 19}, output={},
        crafting=True, products_finished=20, recipe='iron-plate')
    row = {'source': 'recipe:iron-plate', 'source_unit': 73, 'layout': 'output:73:1:0:4',
           'item': 'iron-plate', 'state': 'proposed', 'chest_role': 'output-chest:73',
           'parts': {}, 'held': 0, 'topology': False}
    state.factory['output_buffers']['sources']['recipe:iron-plate'] = row
    def selected():
        return next(p.steps[0] for p in capital.offers(MiningOutpostPlanner(data, state, 'rocket_launch'))
                    if p.steps[0].action == 'factory_buffer_build')
    first = selected()
    state.tick += 1
    for capability in ('input_routes', 'output_buffers', 'mining_outposts'):
        state.factory[capability]['tick'] = state.tick
    second = selected()
    assert first.parameters['receipt'] == 'buffer:1000:73:chest'
    assert _same_planned_step(first, second)
    row['layout'] = 'output:73:2:0:4'
    assert not _same_planned_step(first, selected())

@pytest.mark.parametrize('already_paid', [False, True])
@pytest.mark.parametrize('absent', [False, True])
def test_costed_connection_rejection_restores_only_its_own_marker(
        tmp_path, monkeypatch, already_paid, absent):
    from jev_factorio.backends.errors import ConnectionPreflightRejected
    from jev_factorio.planning import capital
    from jev_factorio.capital_controller import commit
    from test_capital_investments import offer
    from test_connection_preflight_controller import controller
    data, state = scenario()
    seed = make_loop(ChangingBackend(data, state))
    commit(seed, offer(data, state), state)
    investment = deepcopy(seed.memory.capital_investment)
    error = TimeoutError() if absent else ConnectionPreflightRejected('missing_fluid_port')
    loop, backend, plan = controller(tmp_path, error)
    investment['started_tick'] = loop.memory.last_tick
    investment['deadline_tick'] = loop.memory.last_tick + 7200
    investment['unpaid'] = not already_paid
    monkeypatch.setattr(capital, 'matches', lambda plan, investment: True)
    def attach(*args):
        loop.memory.capital_investment = investment
        return True
    monkeypatch.setattr(loop, '_investment_step_allowed', attach)
    loop.step()
    if absent:
        snapshot = backend.observe()
        snapshot.factory['force_entity_counts']['pipe'] = 0
        assert loop._verify_pending(snapshot)['action'] == 'reconcile'
    assert backend.calls == 1
    assert loop.memory.capital_investment['unpaid'] is (not already_paid)
    from jev_factorio.memory import CampaignMemory
    saved = CampaignMemory.load(loop.checkpoint, loop.memory.session_id, loop.target)
    assert saved.capital_investment['unpaid'] is (not already_paid)

@pytest.mark.parametrize('already_paid', [False, True])
def test_saved_native_transfer_proof_restores_unpaid_marker(tmp_path, monkeypatch, already_paid):
    from jev_factorio.capital_controller import commit
    from jev_factorio.planning import capital
    from jev_factorio.memory import CampaignMemory
    from test_capital_investments import offer
    from test_transfer_nonmutation478 import composed_fle_backend, ProcessCut
    from attempt_helpers import install_plan
    from jev_factorio.controller import HierarchicalLoop
    data, state = scenario()
    seed = make_loop(ChangingBackend(data, state))
    commit(seed, offer(data, state), state)
    investment = deepcopy(seed.memory.capital_investment)
    investment.update(started_tick=10, deadline_tick=7210, unpaid=not already_paid)
    backend = composed_fle_backend(action='factory_insert', capacity=0)
    backend.enable_factory = lambda: data
    install_plan(monkeypatch, backend, reserve_transfer=True)
    from jev_factorio.skills import Plan, Step
    plan = Plan('same-plan-id', 'rocket_launch', 'transfer', (Step(
        'factory_insert', 'transfer', costs={'automation-science-pack': 20},
        parameters={'role': 'utility:lab', 'item': 'automation-science-pack',
                    'quantity': 20, 'receipt': 'transfer:0'}),))
    path = tmp_path / 'checkpoint.json'
    loop = HierarchicalLoop(backend, policy='deterministic', target='rocket_launch',
                            checkpoint=str(path), tick_seconds=0)
    loop.memory = CampaignMemory('receipt-session', 'rocket_launch', active_goal='rocket_launch',
                                 last_tick=10, completed_goals={'stockpile_fuel': 0, 'bootstrap_mining': 0})
    monkeypatch.setattr(capital, 'matches', lambda plan, state: True)
    monkeypatch.setattr(loop, '_work_candidates', lambda snapshot: ([plan], ''))
    def attach(*args):
        loop.memory.capital_investment = investment
        return True
    monkeypatch.setattr(loop, '_investment_step_allowed', attach)
    monkeypatch.setattr(loop, '_settle_transfer_preflight_rejection',
                        lambda *args: (_ for _ in ()).throw(ProcessCut()))
    with pytest.raises(ProcessCut):
        loop.step()
    saved = CampaignMemory.load(path, 'receipt-session', 'rocket_launch')
    assert saved.attempt.get('cleared_capital_unpaid', False) is (not already_paid)
    resumed = HierarchicalLoop(backend, policy='deterministic', target='rocket_launch',
                               checkpoint=str(path), resume_controller=True, tick_seconds=0)
    resumed.memory = saved
    result = resumed._verify_pending(backend.observe())
    assert result['action'] == 'reconcile'
    assert resumed.memory.capital_investment['unpaid'] is (not already_paid)
    saved_again = CampaignMemory.load(path, 'receipt-session', 'rocket_launch')
    assert saved_again.capital_investment['unpaid'] is (not already_paid)
    from jev_factorio.capital_controller import fresh_unpaid_allowed
    from types import SimpleNamespace
    assert fresh_unpaid_allowed(SimpleNamespace(memory=saved_again), plan, plan.steps[0],
                                backend.observe()) is already_paid
    assert len(backend.calls) == 1


def test_buffer_capital_dispatch_keeps_selected_receipt(tmp_path):
    from jev_factorio.buffer_controller import buffered_loop_type
    from jev_factorio.controller import HierarchicalLoop
    from test_factory import machine
    data, state = scenario()
    state.inventory.update({'iron-plate': 0, 'wooden-chest': 1})
    state.factory['entities']['recipe:iron-plate'] = machine(
        unit_number=73, fuel={'coal': 10}, input={'iron-ore': 19}, output={},
        crafting=True, products_finished=20, recipe='iron-plate')
    state.factory['output_buffers']['sources']['recipe:iron-plate'] = {
        'source': 'recipe:iron-plate', 'source_unit': 73, 'layout': 'output:73:1:0:4',
        'item': 'iron-plate', 'state': 'proposed', 'chest_role': 'output-chest:73',
        'parts': {}, 'held': 0, 'topology': False}
    def advance(s):
        s.tick += 1
        for capability in ('input_routes', 'output_buffers', 'mining_outposts'):
            if capability in s.factory:
                s.factory[capability]['tick'] = s.tick
    backend = ChangingBackend(data, state, advance)
    loop = make_loop(backend, tmp_path / 'campaign.json', kind=buffered_loop_type(HierarchicalLoop),
                     primary=lambda s: wait(data, s))
    loop.step()
    assert backend.calls[0][0] == 'factory_buffer_build'
    assert backend.calls[0][1]['receipt'] == 'buffer:1000:73:chest'


def test_absent_placement_rechecks_demand_after_restart(tmp_path):
    from test_capital_investments import MACHINE
    data, state = scenario()
    state.inventory[MACHINE] = 1
    state.factory['force_entity_counts'] = {MACHINE: 0}
    backend = Backend(data, state)
    backend.lose_place_ack, backend.place_effect = True, False
    path = tmp_path / 'campaign.json'
    loop = make_loop(backend, path, primary=lambda s: wait(data, s))
    loop.step()
    assert backend.calls[0][0] == 'factory_place'
    assert state.inventory[MACHINE] == 1
    resumed = make_loop(backend, path, resume=True, primary=lambda s: wait(data, s))
    assert resumed.step()['action'] == 'reconcile'
    remove_research(state)
    restarted = make_loop(backend, path, resume=True, primary=lambda s: wait(data, s))
    restarted.step()
    assert len(backend.calls) == 1
    assert restarted.memory.capital_investment is None


def furnace_backend():
    from test_factory import machine
    data, state = scenario()
    state.world_kind = 'fle'
    state.inventory.update({'iron-plate': 0, 'iron-ore': 100})
    state.factory['entities']['recipe:iron-plate'] = machine(
        'stone-furnace', unit_number=73, fuel={'coal': 10}, recipe='iron-plate')
    return Backend(data, state)


@pytest.mark.parametrize('quantity,already_paid', [(0, False), (1, False), (0, True), (None, False)])
def test_reconciled_insert_rechecks_only_unspent_kit(tmp_path, monkeypatch, quantity, already_paid):
    from test_capital_investments import offer
    from jev_factorio import capital_controller, transfer_recovery

    backend = furnace_backend()
    data, state = backend.data, backend.state

    def interrupted(action, parameters):
        backend.calls.append((action, parameters))
        if quantity is not None:
            state.inventory['iron-ore'] -= quantity
            state.factory['receipts'][parameters['receipt']] = dict(
                parameters, quantity=quantity, extracting=False, unit_number=73, tick=state.tick)
        raise TimeoutError()

    backend.execute = interrupted
    path = tmp_path / 'campaign.json'
    loop = make_loop(backend, path, primary=lambda s: wait(data, s))
    if already_paid:
        capital_controller.commit(loop, offer(data, state), state)
        loop.memory.capital_investment['unpaid'] = False
    loop.step()
    assert backend.calls[0][0] == 'factory_insert'
    assert loop.memory.pending['dispatch'] == 'ambiguous'
    if quantity is None:
        loop.memory.transfer_recovery = {}
        monkeypatch.setattr(transfer_recovery, 'check_recovery', lambda memory, snapshot: {})
    assert loop.step()['action'] == 'reconcile'
    remove_research(state)
    resumed = make_loop(backend, path, resume=True, primary=lambda s: wait(data, s))
    resumed.step()
    if already_paid or quantity:
        assert resumed.memory.capital_investment['unpaid'] is False
        assert len(backend.calls) == 2
    else:
        assert len(backend.calls) == 1
        assert resumed.memory.capital_investment is None


@pytest.mark.parametrize('change', ['none', 'research_ended', 'low_workload', 'queued'])
def test_interrupted_approach_rechecks_first_insert_before_rpc(tmp_path, change):
    from jev_factorio.telemetry import phase

    class ProcessStop(BaseException):
        pass

    def approach(action, parameters, trace):
        with phase('approach', trace):
            pass
        # Capture the prepared checkpoint before exception handling records a failure.
        interrupted_path.write_bytes(path.read_bytes())
        raise ProcessStop()

    backend = furnace_backend()
    backend.execute_traced = approach
    interrupted_path = tmp_path / 'interrupted.json'
    path = tmp_path / 'campaign.json'
    loop = make_loop(backend, path, primary=lambda s: wait(backend.data, s))
    with pytest.raises(ProcessStop):
        loop.step()
    del backend.execute_traced
    if change == 'research_ended':
        remove_research(backend.state)
    elif change == 'low_workload':
        backend.state.factory['research_progress'] = 0.90
    elif change == 'queued':
        backend.state.factory['crafting_queue'] = 1
    resumed = make_loop(backend, interrupted_path, resume=True, primary=lambda s: wait(backend.data, s))
    resumed.step()
    if change == 'queued':
        assert backend.calls == []
        assert resumed.memory.pending['dispatch'] == 'prepared'
        backend.state.factory['crafting_queue'] = 0
        resumed.step()
    assert resumed.memory.pending is None
    if change in {'research_ended', 'low_workload'}:
        assert backend.calls == []
        assert resumed.memory.capital_investment is None
    else:
        assert [action for action, _ in backend.calls] == ['factory_insert']
        assert resumed.memory.capital_investment['unpaid'] is False
