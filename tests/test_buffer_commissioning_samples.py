"""Reject commissioning histories that exceed the native sampling schedule."""

from jev_factorio.output_buffers import flow_complete, permits
from test_output_buffer_integration import need, setup


def test_large_impossible_sample_count_is_not_commissioned_or_extractable():
    state, _, row = setup(ready=True)
    row["flow"]["positive_samples"] = 1000
    row["flow"]["received"] = 1000

    assert not flow_complete(row["source"], row["layout"], state)
    assert not permits("factory_extract", {"role": row["chest_role"]}, state)


def test_positive_observations_cannot_exceed_received_items():
    state, _, row = setup(ready=True)
    row["flow"].update(positive_samples=4, received=3)

    assert not flow_complete(row["source"], row["layout"], state)
    assert not permits("factory_extract", {"role": row["chest_role"]}, state)


def test_exactly_available_sample_bound_is_accepted():
    state, _, row = setup(ready=True)
    row["flow"].update(first_tick=30, last_tick=150, positive_samples=4, received=4)

    assert flow_complete(row["source"], row["layout"], state)
    assert permits("factory_extract", {"role": row["chest_role"]}, state)


def test_one_more_than_available_intervals_is_rejected():
    state, _, row = setup(ready=True)
    row["flow"].update(first_tick=30, last_tick=150, positive_samples=5, received=5)

    assert not flow_complete(row["source"], row["layout"], state)
    assert not permits("factory_extract", {"role": row["chest_role"]}, state)


def test_earlier_latched_proof_remains_valid_on_later_observation():
    state, _, row = setup(ready=True)
    state.tick = 900
    state.factory["tick"] = 900
    state.factory["output_buffers"]["tick"] = 900
    row["flow"].update(first_tick=30, last_tick=150, positive_samples=4, received=4)

    assert flow_complete(row["source"], row["layout"], state)
    assert permits("factory_extract", {"role": row["chest_role"]}, state)


def test_invalid_proof_does_not_make_buffer_stock_ready_work():
    state, data, row = setup(ready=True)
    state.factory["entities"][row["chest_role"]]["output"] = {"iron-plate": 12}
    row["flow"].update(positive_samples=1000, received=1000)
    producer = state.factory["entities"][row["source"]]
    producer.update(input={}, output={}, crafting=False)
    state.inventory["iron-ore"] = 10

    plan = need(state, data)

    assert plan.steps[0].action == "factory_gather"
    assert plan.steps[0].parameters["resource"] == "iron-ore"
    assert not permits("factory_extract", {"role": row["chest_role"]}, state)
