"""Reject malformed projected cycle and census evidence at the decoder boundary."""
import pytest

from jev_factorio.coal_economic_observation import NativeEconomicsUnavailable
from test_coal_economic_v6 import CYCLE_ROWS, checked, projected


def test_intact_cycle_keeps_order_and_is_diagnostic():
    raw, bundle = projected(CYCLE_ROWS)
    result = checked(raw, bundle)
    cycle, = result.cycles
    assert (cycle.receipt, cycle.gather_receipt) == ('cycle', 'gather')
    assert (cycle.gathered_coal, cycle.delivered_coal, cycle.gather_mining_ticks) == (3, 3, 4)
    assert [(d.receipt, d.role, d.coal) for d in cycle.deliveries] == [
        ('first', 'furnace', 1), ('second', 'utility:boiler', 2)]
    assert result.native_payback_proven is False
    assert result.mutation_authorized is False


@pytest.mark.parametrize('field,value', [
    ('receipt', 'gather'),
    ('receipt', 'first'),
    ('gather_receipt', 'first'),
    ('gathered_coal', 3.0),
    ('delivered_coal', 3.0),
    ('gather_mining_ticks', 4.0),
    ('gathered_coal', 201),
    ('delivered_coal', 0),
    ('gather_mining_ticks', 0),
])
def test_cycle_rejects_aliased_receipts_and_invalid_counts(field, value):
    raw, bundle = projected(CYCLE_ROWS)
    raw['cycle_v2']['rows'][0][field] = value
    with pytest.raises(NativeEconomicsUnavailable):
        checked(raw, bundle)


@pytest.mark.parametrize('field,value', [
    ('actor_unit', 'float'),
    ('ground_items', False), ('ground_items', 0.0),
    ('trees', False), ('trees', 0.0),
    ('crafting_queue', False), ('crafting_queue', 0.0),
])
def test_census_requires_exact_integer_actor_and_zero_counts(field, value):
    raw, bundle = projected(CYCLE_ROWS)
    census = raw['material_census']
    census[field] = float(census[field]) if value == 'float' else value
    with pytest.raises(NativeEconomicsUnavailable):
        checked(raw, bundle)
