"""Strict native page fields preserve checkpointed shared-pole payments."""
from copy import deepcopy
import json

import pytest

from jev_factorio.connector_checkpoint import capture, reconcile, route_paid_coverage, validate_binding
from jev_factorio.planning.connection_identity import connection_key
from test_connector_checkpoint import fixture


class Pages:
    def __init__(self, rows, cells):
        self.rows, self.cells = rows, cells
        self.calls = []
        self.mutate = None

    def command(self, script):
        # The only native commands allowed here are read-only detail requests.
        assert 'connector_page(' in script
        args = script.split('connector_page(', 1)[1].split(')', 1)[0]
        receipt, offset, limit = json.loads('[' + args + ']')
        self.calls.append((receipt, offset, limit))
        page = {'id': receipt, 'valid': True, 'cell_count': len(self.cells[receipt]),
                'offset': offset, 'cells': deepcopy(self.cells[receipt][offset - 1:offset - 1 + limit])}
        if self.mutate:
            self.mutate(receipt, offset, page)
        return json.dumps(page)


def shared_fixture(count):
    memory, snapshot, _ = fixture()
    params = {'source': 'utility:boiler', 'target': 'utility:engine',
              'kind': 'small-electric-pole', 'fluid': 'electricity'}
    donor_id = connection_key(params)
    donor = {**snapshot.factory['connector_ownership']['routes'].popitem()[1],
             **params, 'id': donor_id, 'cell_count': count, 'paid': count,
             'external': 0, 'owned': True}
    cells = [{'index': i, 'position': {'x': i - .5, 'y': 1.5},
              'unit_number': 100 + i, 'paid': 1, 'external': False}
             for i in range(1, count + 1)]
    shared = {**donor, 'target': 'utility:lab', 'target_unit': 15,
              'cell_count': 1, 'paid': 0, 'external': 1, 'owned': False}
    shared_id = connection_key(shared)
    shared['id'] = shared_id
    shared_cell = {**deepcopy(cells[-1]), 'index': 1, 'paid': 0, 'external': True}
    rows = {donor_id: donor, shared_id: shared}
    native = Pages(rows, {donor_id: cells, shared_id: [shared_cell]})
    memory.connector_ownership['routes'] = {
        key: capture(native, key, row) for key, row in rows.items()}
    memory.active_plan = {'steps': [{'parameters': {k: shared[k] for k in params}}]}
    snapshot.factory['connector_ownership']['routes'] = rows
    snapshot.factory['entities']['utility:lab'] = {'unit_number': 15}
    native.calls.clear()
    return memory, snapshot, native, donor_id, shared_id


@pytest.mark.parametrize('count', [1, 65])
def test_unchanged_paid_donor_and_shared_reference_reconcile(count):
    memory, snapshot, native, donor_id, shared_id = shared_fixture(count)
    before, pending = deepcopy(memory.connector_ownership), deepcopy(memory.pending)
    reconcile(memory, snapshot, native, resume=True)
    assert memory.connector_ownership == before and memory.pending == pending
    assert route_paid_coverage(before['routes'], shared_id)
    assert before['routes'][donor_id]['owned']
    donor_requests = [(donor_id, 1, min(count, 64))]
    if count > 64:
        donor_requests.append((donor_id, 65, 1))
    assert [call for call in native.calls if call[0] == donor_id] == donor_requests
    assert [call for call in native.calls if call[0] != donor_id] == [(shared_id, 1, 1)]


@pytest.mark.parametrize('field', ['shared_target_unit', 'runtime_force_index'])
def test_observed_identity_requires_exact_integer(field):
    memory, snapshot, native, _, _ = shared_fixture(65)
    before, pending = deepcopy(memory.connector_ownership), deepcopy(memory.pending)
    if field == 'shared_target_unit':
        snapshot.factory['entities']['utility:lab']['unit_number'] = 15.0
    else:
        snapshot.factory['acceptance_runtime']['force_index'] = True
    with pytest.raises(ValueError):
        reconcile(memory, snapshot, native, resume=True)
    assert memory.connector_ownership == before and memory.pending == pending


@pytest.mark.parametrize('count,offset,field,value', [
    (1, 1, 'cell_count', True), (1, 1, 'cell_count', 1.0),
    (65, 1, 'cell_count', 65.0), (1, 1, 'offset', True),
    (1, 1, 'offset', 1.0), (65, 65, 'offset', 65.0),
    (1, 1, 'index', True), (1, 1, 'index', 1.0),
    (65, 65, 'index', 65.0),
])
def test_malformed_page_numbers_retain_obligation(count, offset, field, value):
    memory, snapshot, native, donor_id, _ = shared_fixture(count)
    before, pending = deepcopy(memory.connector_ownership), deepcopy(memory.pending)
    def mutate(receipt, page_offset, page):
        if receipt == donor_id and page_offset == offset:
            if field == 'index': page['cells'][0][field] = value
            else: page[field] = value
    native.mutate = mutate
    with pytest.raises(ValueError):
        reconcile(memory, snapshot, native, resume=True)
    assert memory.connector_ownership == before and memory.pending == pending
    assert (donor_id, offset, min(64, count - offset + 1)) in native.calls


@pytest.mark.parametrize('count,offset', [(1, 1), (65, 65)])
@pytest.mark.parametrize('value', [None, 0, 1, 0.0, 1.0, 'false', [], {}])
def test_malformed_external_flags_retain_obligation(count, offset, value):
    memory, snapshot, native, donor_id, _ = shared_fixture(count)
    before, pending = deepcopy(memory.connector_ownership), deepcopy(memory.pending)
    def mutate(receipt, page_offset, page):
        if receipt == donor_id and page_offset == offset:
            page['cells'][0]['external'] = value
    native.mutate = mutate
    with pytest.raises(ValueError):
        reconcile(memory, snapshot, native, resume=True)
    assert memory.connector_ownership == before and memory.pending == pending
    assert (donor_id, offset, min(64, count - offset + 1)) in native.calls


def test_missing_external_flag_rejected():
    memory, snapshot, native, donor_id, _ = shared_fixture(1)
    before, pending = deepcopy(memory.connector_ownership), deepcopy(memory.pending)
    def mutate(receipt, offset, page):
        if receipt == donor_id: del page['cells'][0]['external']
    native.mutate = mutate
    with pytest.raises(ValueError):
        reconcile(memory, snapshot, native, resume=True)
    assert memory.connector_ownership == before and memory.pending == pending


@pytest.mark.parametrize('count,index,value', [(1, 0, True), (1, 0, 1.0), (65, 64, 65.0)])
def test_saved_cell_index_must_be_exact_integer(count, index, value):
    memory, snapshot, native, donor_id, _ = shared_fixture(count)
    memory.connector_ownership['routes'][donor_id]['cells'][index]['index'] = value
    before, pending = deepcopy(memory.connector_ownership), deepcopy(memory.pending)
    with pytest.raises(ValueError):
        validate_binding(memory.connector_ownership, snapshot.session_id)
    with pytest.raises(ValueError):
        reconcile(memory, snapshot, native, resume=True)
    assert memory.connector_ownership == before and memory.pending == pending
    assert native.calls == []


@pytest.mark.parametrize('value', [True, False, 1.0, 0.0, None, [], {}])
def test_payment_still_requires_integer_zero_or_one(value):
    memory, snapshot, native, donor_id, _ = shared_fixture(1)
    before, pending = deepcopy(memory.connector_ownership), deepcopy(memory.pending)
    def mutate(receipt, offset, page):
        if receipt == donor_id: page['cells'][0]['paid'] = value
    native.mutate = mutate
    with pytest.raises(ValueError):
        reconcile(memory, snapshot, native, resume=True)
    assert memory.connector_ownership == before and memory.pending == pending
    assert (donor_id, 1, 1) in native.calls
