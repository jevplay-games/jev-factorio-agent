"""Receipt identity checks over fabricated composed integration evidence."""
import pytest

from jev_factorio import integration_evidence as report
from jev_factorio.acceptance_io import canonical
from integration_evidence_fixtures import evidence


def prepared():
    args = evidence()
    for row in args[0]:
        for boundary in ('state', 'after_state'):
            for receipt in row[boundary]['factory']['receipts'].values():
                receipt['quantity'] = 1
                receipt['detail'] = {'counter': 1, 'values': [1, False]}
    return args


def receipt(rows, index, boundary, receipt_id):
    return rows[index][boundary]['factory']['receipts'][receipt_id]


@pytest.mark.parametrize('receipt_id', ['science:0', 'science:1'])
@pytest.mark.parametrize('boundary', ['state', 'after_state'])
@pytest.mark.parametrize('change', ['quantity', 'extracting', 'nested', 'array'])
def test_typed_receipt_rewrites_are_detected(receipt_id, boundary, change):
    args = prepared()
    target = receipt(args[0], 4, boundary, receipt_id)
    if change == 'quantity':
        target['quantity'] = True
    elif change == 'extracting':
        target['extracting'] = 0
    elif change == 'nested':
        target['detail']['counter'] = 1.0
    else:
        target['detail']['values'].reverse()
    result = report.analyze_rows(*args)
    assert 'receipt_identity_rewritten' in result['issues']
    assert not result['integrity_checks_passed']


def test_absence_then_rewrite_preserves_original_identity():
    args = prepared()
    for boundary in ('state', 'after_state'):
        del args[0][3][boundary]['factory']['receipts']['science:0']
    receipt(args[0], 4, 'state', 'science:0')['detail']['counter'] = 1.0
    result = report.analyze_rows(*args)
    assert 'receipt_identity_rewritten' in result['issues']
    assert not result['integrity_checks_passed']


def test_reordered_and_unchanged_receipts_keep_deliveries():
    args = prepared()
    original = report.analyze_rows(*args)
    for row in args[0]:
        for boundary in ('state', 'after_state'):
            receipts = row[boundary]['factory']['receipts']
            for key, value in receipts.items():
                value['detail'] = dict(reversed(list(value['detail'].items())))
                receipts[key] = dict(reversed(list(value.items())))
    result = report.analyze_rows(*args)
    assert result['integrity_checks_passed'], result['issues']
    assert result['science']['delivered_by_new_owned_lab_receipts'] == original['science']['delivered_by_new_owned_lab_receipts'] == 31


def test_file_analysis_detects_typed_rewrite(tmp_path):
    rows, trial, initial, final = prepared()
    receipt(rows, 4, 'after_state', 'science:0')['extracting'] = 0
    values = [b''.join(canonical(row) for row in rows), canonical(trial),
              canonical(initial), canonical(final)]
    paths = [tmp_path / str(index) for index in range(4)]
    for path, value in zip(paths, values):
        path.write_bytes(value)
    before = [path.read_bytes() for path in paths]
    result = report.analyze(*paths)
    assert 'receipt_identity_rewritten' in result['issues']
    assert not result['integrity_checks_passed']
    assert [path.read_bytes() for path in paths] == before
