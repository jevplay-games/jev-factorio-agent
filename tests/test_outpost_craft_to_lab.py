"""Offline craft-to-lab continuity through the composed outpost controller."""
from copy import deepcopy


from test_input_route_integration import controller
from test_outpost_science_craft_dispatch import RECIPE, install_craft_double, setup_craft
from test_science_through_low_fuel import install_transfers


LAB = 'utility:lab'


def ownership(loop):
    return deepcopy((loop.memory.input_commitments, loop.memory.output_commitments,
                     loop.memory.outpost_commitments))


def craft(loop, backend, path):
    install_craft_double(loop, backend, path / 'state.json')
    before = deepcopy(backend.state.inventory)
    result = loop.step()
    assert result['verified'], result
    assert len(backend.calls) == 1
    action, args = backend.calls[0]
    assert action == 'factory_craft' and args['recipe'] == RECIPE
    amount = args['batches']
    assert amount > 0
    assert backend.state.inventory['transport-belt'] == before['transport-belt'] - amount
    assert backend.state.inventory[RECIPE] == amount
    assert backend.state.inventory['coal'] == 0
    assert loop.memory.pending is None
    return before, amount


def resume(loop, backend, path):
    return controller(backend, path, kind=type(loop), resume=True)


def run_delivery(path, *, restart):
    path.mkdir()
    loop, backend = setup_craft(path, 0)
    binding = ownership(loop)
    assert binding[0] and binding[1] and binding[2]
    before, amount = craft(loop, backend, path)
    if restart:
        loop = resume(loop, backend, path)
    install_transfers(backend)
    result = loop.step()
    assert result['verified'], result
    assert len(backend.calls) == 2
    action, args = backend.calls[1]
    assert action == 'factory_insert'
    assert (args['role'], args['item'], args['quantity']) == (LAB, RECIPE, amount)
    assert backend.state.inventory['transport-belt'] == before['transport-belt'] - amount
    assert backend.state.inventory[RECIPE] == 0
    assert backend.state.inventory['coal'] == 0
    assert backend.state.factory['entities'][LAB]['input'][RECIPE] == amount
    receipt = backend.state.factory['receipts'][args['receipt']]
    assert (receipt['role'], receipt['unit_number'], receipt['item'], receipt['quantity'],
            receipt['extracting']) == (LAB, 900, RECIPE, amount, False)
    assert loop.memory.pending is None
    assert ownership(loop) == binding
    assert loop.memory.failures['retained-attempt'] == 2
    return loop, backend, amount


def test_craft_delivery_survives_checkpoint_and_cannot_repeat(tmp_path):
    uninterrupted, original, count = run_delivery(tmp_path / 'continuous', restart=False)
    resumed, backend, resumed_count = run_delivery(tmp_path / 'restarted', restart=True)
    assert resumed_count == count
    assert backend.state.inventory == original.state.inventory
    assert backend.state.factory['entities'][LAB]['input'] == original.state.factory['entities'][LAB]['input']
    assert ownership(resumed) == ownership(uninterrupted)
    assert [(action, {k: v for k, v in args.items() if k != 'receipt'})
            for action, args in backend.calls] == [
                (action, {k: v for k, v in args.items() if k != 'receipt'})
                for action, args in original.calls]

    binding = ownership(resumed)
    resumed = resume(resumed, backend, tmp_path / 'restarted')
    result = resumed.step()
    assert result['status'] == 'running', result
    assert not any(action == 'factory_insert' and args.get('role') == LAB
                   and args.get('item') == RECIPE for action, args in backend.calls[2:])
    assert backend.state.factory['entities'][LAB]['input'][RECIPE] == count
    assert backend.state.inventory[RECIPE] == 0
    assert backend.state.inventory['coal'] == 0
    assert ownership(resumed) == binding
    assert resumed.memory.failures['retained-attempt'] == 2


def test_disappearing_packs_cannot_dispatch_selected_insertion(tmp_path):
    loop, backend = setup_craft(tmp_path, 0)
    binding = ownership(loop)
    _, amount = craft(loop, backend, tmp_path)
    loop = resume(loop, backend, tmp_path)
    install_transfers(backend)
    observe = backend.observe
    withdrawn = []

    def observe_after_selection():
        if loop.memory is not None and loop.memory.active_plan is not None and not withdrawn:
            step = loop.memory.active_plan['steps'][loop.memory.step_index]
            assert step['action'] == 'factory_insert'
            assert (step['parameters']['role'], step['parameters']['item'],
                    step['parameters']['quantity']) == (LAB, RECIPE, amount)
            withdrawn.append(backend.state.inventory[RECIPE])
            backend.state.inventory[RECIPE] = 0
        return observe()

    backend.observe = observe_after_selection
    result = loop.step()
    assert withdrawn == [amount]
    assert not result['verified'], result
    assert len(backend.calls) == 1
    assert backend.state.factory['entities'][LAB]['input'].get(RECIPE, 0) == 0
    assert backend.state.inventory[RECIPE] == 0 and backend.state.inventory['coal'] == 0
    assert loop.memory.pending is None
    assert ownership(loop) == binding
    assert loop.memory.failures['retained-attempt'] == 2
