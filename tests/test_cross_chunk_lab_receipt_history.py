"""Offline receipt accounting across a checkpoint, not native qualification."""
from copy import deepcopy

import pytest

from jev_factorio.cross_chunk_acceptance import analyze
from test_cross_chunk_acceptance import fixture, rewrite_rows


HISTORICAL = {
    'role': 'utility:lab', 'item': 'automation-science-pack',
    'extracting': False, 'quantity': 7, 'tick': 1, 'unit_number': 77,
}
NEW = {
    'role': 'utility:lab', 'item': 'automation-science-pack',
    'extracting': False, 'quantity': 3, 'tick': 108001, 'unit_number': 77,
}


def prepare_history(root, *, new=False, disappear=False, changed=False, new_tick=None):
    manifest = fixture(root)

    def update_chunk(index):
        def update(rows):
            for offset, row in enumerate(rows):
                position = offset if index == 0 else offset + 3
                receipts = {'historical': deepcopy(HISTORICAL)}
                if disappear and position == 2:
                    receipts.clear()
                if changed and position == 3:
                    receipts['historical']['quantity'] += 1
                if new and position >= 3:
                    receipts['new'] = deepcopy(NEW)
                    if new_tick is not None:
                        receipts['new']['tick'] = new_tick
                row['after_state']['factory']['receipts'] = receipts
        rewrite_rows(root, manifest, index, update)

    update_chunk(0)
    update_chunk(1)
    return root / 'manifest.json'


def assert_science_progress(report):
    assert report['records'] == 5
    assert report['science_consumed_delta'] == 4
    assert report['useful_seconds_lower_bound'] == 1800
    assert 'science_consumption_or_research_progress_missing' not in report['issues']


def test_baseline_receipt_is_not_a_new_delivery(tmp_path):
    report = analyze(prepare_history(tmp_path))
    assert_science_progress(report)
    assert report['lab_delivered_by_new_receipts'] == 0
    assert 'new_paid_lab_delivery_missing' in report['issues']


@pytest.mark.parametrize('disappear', [False, True])
def test_only_new_receipt_counts_across_checkpoint_and_repeated_rows(tmp_path, disappear):
    report = analyze(prepare_history(tmp_path, new=True, disappear=disappear))
    assert_science_progress(report)
    assert report['lab_delivered_by_new_receipts'] == 3
    assert 'new_paid_lab_delivery_missing' not in report['issues']


def test_changed_historical_receipt_is_rejected_even_after_disappearance(tmp_path):
    path = prepare_history(tmp_path, new=True, disappear=True, changed=True)
    with pytest.raises(ValueError, match='Native receipt identity rewritten'):
        analyze(path)


@pytest.mark.parametrize('tick', [72001, 108002], ids=['previous-tick', 'future-tick'])
def test_first_sighting_outside_observation_interval_is_rejected(tmp_path, tick):
    path = prepare_history(tmp_path, new=True, new_tick=tick)
    with pytest.raises(ValueError, match='Unbound lab delivery receipt'):
        analyze(path)
