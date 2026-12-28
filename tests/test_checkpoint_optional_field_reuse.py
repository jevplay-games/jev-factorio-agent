"""Optional extension transitions agree with the uncached persistence snapshot.

These detached dictionaries exercise the persistence boundary; they are not
claims that the values meet controller admission rules.
"""
import json
import os

import pytest

from jev_factorio.checkpoint_io import checkpoint_data
from jev_factorio.memory import CampaignMemory


@pytest.mark.parametrize('field', [
    'capital_investment',
    'blocked_recovery',
    'blocked_recovery_archive',
    'async_decision',
    'two_stage_decision',
    'planner_fault_recovery',
])
def test_optional_extension_transitions_and_exact_repeats(tmp_path, field):
    memory = CampaignMemory('fixture', 'rocket_launch')
    path = tmp_path / 'state.json'

    def save_and_check(value, *, changed):
        memory.save(path)
        metrics = memory._checkpoint_metrics
        expected_calls = int(changed)
        assert metrics['status'] == ('written' if changed else 'unchanged')
        assert metrics['capture_calls'] == expected_calls
        assert metrics['serialization_calls'] == expected_calls
        assert metrics['file_sync_calls'] == expected_calls
        assert metrics['directory_sync_calls'] == (expected_calls if os.name == 'posix' else 0)
        assert metrics['parent_directory_sync_calls'] == 0

        # Capture independently after each save, including the fast path.
        expected = checkpoint_data(memory)
        persisted_bytes = path.read_bytes()
        persisted = json.loads(persisted_bytes)
        assert persisted == expected
        assert persisted_bytes == json.dumps(expected, sort_keys=True, allow_nan=False).encode('utf-8')
        assert persisted['active_goal'] is None
        if value is None:
            assert field not in persisted
        else:
            assert persisted[field] == value

    def transition(value):
        save_and_check(value, changed=True)
        save_and_check(value, changed=False)

    transition(None)
    setattr(memory, field, {})
    transition({})
    setattr(memory, field, {'nested': {'items': [1, {'count': 2}]}})
    transition({'nested': {'items': [1, {'count': 2}]}})
    getattr(memory, field)['nested']['items'][1]['count'] = 3
    transition({'nested': {'items': [1, {'count': 3}]}})
    getattr(memory, field).clear()
    transition({})
    setattr(memory, field, None)
    transition(None)
