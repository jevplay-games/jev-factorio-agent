"""Legacy captures must reject isolated experimental treatment evidence."""
from collections import Counter
from copy import deepcopy

import pytest

from jev_factorio.acceptance_capture import capture, project_record, verify
from jev_factorio.research_log import Redactor
from test_native_acceptance import rewrite, source_files


TOP_FIELDS = (
    'solid_routes', 'solid_route_evidence', 'solid_route_fault', 'solid_science_policy',
    'solid_investment_evidence', 'solid_funding_schema', 'solid_funding',
    'coal_supply', 'coal_supply_evidence', 'coal_supply_fault', 'coal_kit_policy',
    'coal_kit_evidence', 'coal_economic_admission', 'coal_admission_evidence',
)
CONFIG_FIELDS = ('solid_routes', 'solid_science_policy', 'coal_supply',
                 'coal_kit_policy', 'coal_economic_admission')


@pytest.mark.parametrize('field', TOP_FIELDS)
@pytest.mark.parametrize('value', [None, {}, False])
def test_isolated_record_evidence_rejected_before_projection(field, value):
    row = {field: value}  # Even a partial row must hit the treatment boundary first.
    original = deepcopy(row)
    counts = Counter()
    with pytest.raises(ValueError, match='solid-route'):
        project_record(row, Redactor({}), counts)
    assert row == original
    assert not counts


@pytest.mark.parametrize('label', ['acceptance_configuration', 'campaign_treatment'])
@pytest.mark.parametrize('field', CONFIG_FIELDS)
def test_isolated_configuration_evidence_rejected(label, field):
    with pytest.raises(ValueError, match='solid-route'):
        project_record({label: {field: False}}, Redactor({}), Counter())


@pytest.mark.parametrize('label', ['state', 'after_state'])
@pytest.mark.parametrize('field', ['solid_routes', 'coal_supply'])
def test_native_envelopes_rejected_even_when_empty(label, field):
    with pytest.raises(ValueError, match='solid-route'):
        project_record({label: {'factory': {field: {}}}}, Redactor({}), Counter())


def test_manual_coal_and_supported_input_routes_are_retained():
    state = {'inventory': {'coal': 5}, 'factory': {'input_routes': {'iron': {}}}}
    row = {'state': state, 'after_state': deepcopy(state),
           'acceptance_configuration': {'furnace_input_belts': True}}
    assert project_record(row, Redactor({}), Counter())['state'] == state


@pytest.mark.parametrize('field', ['solid_funding', 'coal_admission_evidence'])
def test_capture_rejects_late_evidence_without_bundle(tmp_path, field):
    args, rows = source_files(tmp_path / 'inputs')
    rows[-1][field] = {}
    rewrite(args, rows)
    with pytest.raises(ValueError, match='solid-route'):
        capture(**args, environ={})
    assert not args['output'].exists()


def test_legacy_trial_still_captures(tmp_path):
    args, rows = source_files(tmp_path / 'inputs')
    capture(**args, environ={})
    assert len(verify(args['output'])['rows']) == len(rows)
