"""Delivery evidence must bind each independently observed identity."""
from copy import deepcopy
from dataclasses import replace

import pytest

from jev_factorio.planning.coal_current_evidence import verified_coal_deliveries
from test_coal_current_evidence import delivered_fixture


@pytest.mark.parametrize('changed', ['memory', 'native', 'snapshot', 'all'])
def test_session_mismatch_preserves_receipts_and_history(changed):
    native, snapshot, memory, ids = delivered_fixture()
    if changed in ('memory', 'all'):
        memory.session_id = 'different-memory'
    if changed in ('native', 'all'):
        native = replace(native, epoch=replace(native.epoch, session_id='different-native'))
    if changed in ('snapshot', 'all'):
        snapshot.session_id = 'different-snapshot'
    history = deepcopy(memory.attempt_outcomes)
    receipts = deepcopy(snapshot.factory['receipts'])
    with pytest.raises(ValueError):
        verified_coal_deliveries(native, snapshot, memory, ids)
    assert memory.attempt_outcomes == history
    assert snapshot.factory['receipts'] == receipts


@pytest.mark.parametrize('changed', ['snapshot_tick', 'native_tick', 'receipt_unit'])
def test_numeric_aliases_rejected_without_side_effects(changed):
    native, snapshot, memory, ids = delivered_fixture()
    if changed == 'snapshot_tick':
        snapshot.tick = float(snapshot.tick)
    elif changed == 'native_tick':
        native = replace(native, epoch=replace(native.epoch, tick=float(native.epoch.tick)))
    else:
        row = snapshot.factory['receipts'][ids[0]]
        row['unit_number'] = float(row['unit_number'])
    history = deepcopy(memory.attempt_outcomes)
    receipts = deepcopy(snapshot.factory['receipts'])
    with pytest.raises(ValueError):
        verified_coal_deliveries(native, snapshot, memory, ids)
    assert memory.attempt_outcomes == history
    assert snapshot.factory['receipts'] == receipts


def test_unchanged_two_consumer_deliveries_remain_diagnostic():
    native, snapshot, memory, ids = delivered_fixture()
    history = deepcopy(memory.attempt_outcomes)
    receipts = deepcopy(snapshot.factory['receipts'])
    evidence = verified_coal_deliveries(native, snapshot, memory, ids)
    assert len(ids) == 2
    assert [row['receipt'] for row in evidence['basis']['deliveries']] == ids
    assert evidence['cycle_complete'] is False
    assert evidence['mutation_authorized'] is False
    assert memory.attempt_outcomes == history
    assert snapshot.factory['receipts'] == receipts
