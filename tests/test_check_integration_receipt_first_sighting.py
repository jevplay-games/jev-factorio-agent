"""Receipt timing at both boundaries of fabricated integration captures."""
from copy import deepcopy

import pytest

from jev_factorio import integration_evidence as report
from integration_evidence_fixtures import evidence
from test_integration_evidence import paired


def add_early_sighting(rows, receipt_id='science:1'):
    receipt = deepcopy(rows[1]['after_state']['factory']['receipts'][receipt_id])
    rows[1]['state']['factory']['receipts'][receipt_id] = receipt


def test_future_dated_sighting_disqualifies_treatment_and_pair():
    baseline, treatment = paired()
    add_early_sighting(treatment[0])
    first, second = (report.analyze_rows(*arm) for arm in (baseline, treatment))
    assert 'unbound_science_delivery' in second['issues']
    assert second['science']['delivered_by_new_owned_lab_receipts'] == 60
    assert not second['measurement_checks_passed']
    comparison = report.compare(first, second, baseline[1], treatment[1])
    assert not comparison['paired_measurement_checks_passed']
    assert 'ineligible_pair_arm' in comparison['issues']


def test_disappearance_does_not_erase_first_sighting():
    args = evidence()
    rows = args[0]
    for row in rows[1:]:
        for boundary in ('state', 'after_state'):
            receipt = row[boundary]['factory']['receipts'].get('science:1')
            if receipt is not None:
                receipt['tick'] = rows[2]['after_state']['tick']
    add_early_sighting(rows)
    del rows[1]['after_state']['factory']['receipts']['science:1']
    del rows[2]['state']['factory']['receipts']['science:1']
    result = report.analyze_rows(*args)
    assert 'unbound_science_delivery' in result['issues']
    assert result['science']['delivered_by_new_owned_lab_receipts'] == 60


def test_receipt_at_first_observation_tick_is_valid():
    args = evidence()
    rows = args[0]
    rows[1]['state'] = deepcopy(rows[1]['after_state'])
    result = report.analyze_rows(*args)
    assert result['measurement_checks_passed'], result['issues']
    assert result['science']['delivered_by_new_owned_lab_receipts'] == 62


def test_after_only_and_preexisting_stock_controls():
    result = report.analyze_rows(*evidence())
    assert result['measurement_checks_passed'], result['issues']
    assert result['science']['delivered_by_new_owned_lab_receipts'] == 62


@pytest.mark.parametrize('early', [False, True])
def test_transfer_diagnostic_receipts_respect_first_sighting(monkeypatch, early):
    args = evidence()
    rows = args[0]
    receipt = {'role': 'fixture:producer', 'unit_number': 12, 'item': 'iron-plate',
               'extracting': True, 'quantity': 2, 'tick': rows[1]['after_state']['tick']}
    for row in rows[1:]:
        for boundary in ('state', 'after_state'):
            if row is rows[1] and boundary == 'state' and not early:
                continue
            row[boundary]['factory']['receipts']['transfer'] = deepcopy(receipt)
    captured = {}
    original = report._downstream_chain_diagnostic
    def inspect(chains, rows, routes, receipts, lab_unit, integrity_valid=True):
        captured.update(receipts)
        return original(chains, rows, routes, receipts, lab_unit, integrity_valid)
    monkeypatch.setattr(report, '_downstream_chain_diagnostic', inspect)
    result = report.analyze_rows(*args)
    assert result['integrity_checks_passed'], result['issues']
    assert ('transfer' in captured) is (not early)


def test_unrelated_receipt_without_transfer_fields_is_accepted():
    args = evidence()
    for row in args[0][1:]:
        for boundary in ('state', 'after_state'):
            row[boundary]['factory']['receipts']['other'] = {'kind': 'unrelated'}
    result = report.analyze_rows(*args)
    assert result['measurement_checks_passed'], result['issues']


@pytest.mark.parametrize('early,expected', [(False, 1), (True, 0)])
def test_early_transfer_cannot_complete_downstream_sequence(monkeypatch, early, expected):
    from test_integration_chain_diagnostic import CHAIN, chain_inputs

    args = evidence()
    rows = args[0]
    _, _, templates = chain_inputs()
    additions = [
        ('extract-ingredient', 1), ('insert-ingredient', 2), ('extract-pack', 3),
    ]
    for key, start in additions:
        receipt = deepcopy(templates[key])
        receipt['tick'] = rows[start]['after_state']['tick']
        if key == 'extract-pack':
            receipt['quantity'] = 2
        for index in range(start, len(rows)):
            for boundary in ('state', 'after_state'):
                if index == start and boundary == 'state' and not (early and start == 1):
                    continue
                rows[index][boundary]['factory']['receipts'][key] = deepcopy(receipt)
    captured = {}
    original = report._downstream_chain_diagnostic
    def inspect(chains, observations, routes, receipts, lab_unit, integrity_valid=True):
        diagnostic_rows, diagnostic_routes, _ = chain_inputs()
        captured.update(original([CHAIN], diagnostic_rows, diagnostic_routes,
                                 receipts, lab_unit, True))
        return original(chains, observations, routes, receipts, lab_unit, integrity_valid)
    monkeypatch.setattr(report, '_downstream_chain_diagnostic', inspect)
    result = report.analyze_rows(*args)
    assert result['integrity_checks_passed'], result['issues']
    assert captured['correlated_sequences'] == expected
