"""Raw optional-capacity wires fail closed without losing the primary snapshot."""
import json

import pytest

from jev_factorio.backends import native_actor_capacity as actor
from jev_factorio.backends import native_input_capacity as receiver
from jev_factorio.planning.decision_support import _receiver_capacity_start_evidence
from test_atomic_observation import setup
from test_native_actor_capacity import payload as actor_payload, primary
from test_native_input_capacity import catalog, payload as receiver_payload, sample


def wire(marker, payload):
    return marker + json.dumps(payload, separators=(',', ':'), sort_keys=True)


def duplicate(text, member, replacement=None):
    assert member in text
    return text.replace(member, (replacement or member) + ',' + member, 1)


def actor_bad_wires():
    line = wire(actor.MARKER, actor_payload())
    return [duplicate(line, '"schema":1'),
            duplicate(line, '"stone":100', '"stone":999'),
            duplicate(line, '"wood":100', '"\\u0077ood":0'),
            line.replace('"complete":true', '"complete":' + '[' * 1100 + '0' + ']' * 1100)]


def receiver_bad_wires(payload=None):
    line = wire(receiver.MARKER, payload or receiver_payload())
    count = payload['actor_inventory']['coal'] if payload else 2
    return [duplicate(line, '"schema":1'),
            duplicate(line, f'"coal":{count}', f'"coal":{count + 1}'),
            duplicate(line, '"unit_number":2547', '"unit_number":999'),
            duplicate(line, '"insertable_count":48', '"insertable_count":0'),
            duplicate(line, '"name":"stone-furnace"', '"\\u006eame":"other"'),
            line.replace('"complete":true', '"complete":' + '[' * 20000 + '0' + ']' * 20000)]


@pytest.mark.parametrize('bad', actor_bad_wires())
def test_actor_wire_rejects_duplicates_and_recursion(bad):
    with pytest.raises(ValueError):
        actor.decode(bad, actor_payload(), primary())


@pytest.mark.parametrize('bad', receiver_bad_wires())
def test_receiver_wire_rejects_duplicates_and_recursion(bad):
    with pytest.raises(ValueError):
        receiver.decode(bad, sample(), catalog())


@pytest.mark.parametrize('coal', [0, 100])
def test_valid_and_missing_sidecars_still_work(coal):
    ap = actor_payload()
    capacity = primary()
    capacity['items']['coal'] = coal
    result = actor.decode(wire(actor.MARKER, ap), ap, capacity)
    assert result['items'] == ap['items'] | {'coal': coal}
    assert receiver.decode(wire(receiver.MARKER, receiver_payload()), sample(), catalog())['receivers']['recipe:iron-plate']['items']['coal'] == 48
    assert actor.decode('', ap, capacity) is None
    assert receiver.decode('', sample(), catalog()) is None


def test_atomic_bad_wire_discards_capacity_and_next_observation_recovers(monkeypatch):
    backend, native, snapshot, calls = setup(monkeypatch, craft=True)
    snapshot['inventory_capacity'] = primary()
    native.catalog.machines = {'stone-furnace': {'burner': True}}
    snapshot['factory']['entities'] = {'recipe:iron-plate': {
        'name': 'stone-furnace', 'unit_number': 2547,
        'position': {'x': 1, 'y': 2}, 'fuel': {'coal': 2}}}
    snapshot['factory']['production_sites'] = {
        'protocol': 1, 'session_id': 'atomic-fixture', 'tick': 10,
        'sources': {'recipe:iron-plate': {
            'state': 'owned', 'reason': 'owned legacy furnace',
            'anchor': 'cell-site:legacy-iron-furnace',
            'position': {'x': 1, 'y': 2}, 'belt_count': 1,
            'bill': {'stone-furnace': 1, 'burner-mining-drill': 1,
                     'burner-inserter': 2, 'wooden-chest': 1,
                     'transport-belt': 1}, 'source_unit': 2547}}}
    rp = receiver_payload()
    rp.update(tick=10, session_id='atomic-fixture', actor_unit=17, force_index=2,
              actor_inventory={'coal': 8}, item_count=1)
    row = rp['receivers']['recipe:iron-plate']
    row['force_index'] = 2
    row['items'] = {'coal': {'inventory': 'fuel', 'actor_count': 8,
                             'insertable_count': 48, 'method': 'get_insertable_count'}}
    ap = actor_payload()
    merged_items = ap['items'] | snapshot['inventory_capacity']['items']
    valid_actor = wire(actor.MARKER, ap)
    valid_receiver = wire(receiver.MARKER, rp)
    client = backend._instance.rcon_client
    original = client.send_command
    sidecars = [valid_actor, valid_receiver]
    client.send_command = lambda command: original(command) + '\n' + '\n'.join(sidecars)

    def observe(expected_actor, expected_receiver):
        before = len(calls)
        state = backend.observe()
        assert len(calls) == before + 1
        assert calls[-1].count('observation_snapshot_v2(') == 1
        assert state.inventory == {'coal': 8}
        assert state.factory['inventory_insertable'] == expected_actor
        evidence = _receiver_capacity_start_evidence(state, native.catalog, 'recipe:iron-plate', 'coal', 3, 2547)
        assert (evidence is not None) == expected_receiver
        return state

    observe(merged_items, True)
    for bad in actor_bad_wires():
        sidecars[:] = [bad, valid_receiver]
        observe({'coal': 100}, True)
    for bad in receiver_bad_wires(rp):
        sidecars[:] = [valid_actor, bad]
        observe(merged_items, False)
    sidecars[:] = [valid_actor, valid_receiver]
    observe(merged_items, True)


@pytest.mark.parametrize('module', [actor, receiver])
def test_parser_recursion_is_a_validation_error(monkeypatch, module):
    # Actor's smaller wire budget prevents this interpreter from reaching its
    # parser recursion limit; simulate that parser failure at the same boundary.
    if module is actor:
        def recurse(*args, **kwargs):
            raise RecursionError('parser nesting')
        monkeypatch.setattr(module.json, 'loads', recurse)
    with pytest.raises(ValueError) as error:
        if module is actor:
            actor.decode(wire(actor.MARKER, actor_payload()), actor_payload(), primary())
        else:
            receiver.decode(receiver_bad_wires()[-1], sample(), catalog())
    assert isinstance(error.value.__cause__, RecursionError)
