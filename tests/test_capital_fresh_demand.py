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
