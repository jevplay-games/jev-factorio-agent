"""Offline science-stall boundaries across a restart; not native evidence."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import json

import pytest

from jev_factorio.cross_chunk_acceptance import analyze
from test_cross_chunk_acceptance import fixture, put


def stall_manifest(root, extra_second, stall_limit):
    manifest = fixture(root)
    templates = [json.loads(line) for line in (root / 'game0.jsonl').read_bytes().splitlines()]
    base = datetime(2026, 9, 29, tzinfo=timezone.utc)
    # Only rows 1 and 7 advance both measures relative to the preceding row.
    # Rows 2 and 3 change one measure each; rows 4-6 are completely idle.
    values = [(0, 0), (1, .1), (2, .1), (2, .2), (2, .2),
              (2, .2), (2, .2), (3, .3), (3, .3)]
    rows = []
    for index, (consumed, progress) in enumerate(values):
        seconds = index * 100 + (extra_second if index >= 7 else 0)
        row = deepcopy(templates[0 if index == 0 else 1])
        row['recorded_at_utc'] = (base + timedelta(seconds=seconds)).isoformat()
        row['after_state']['tick'] = seconds * 60 + 1
        factory = row['after_state']['factory']
        factory['consumed']['automation-science-pack'] = consumed
        factory['research_progress'] = progress
        if index:
            factory['receipts']['paid-lab-1']['tick'] = 6001
        rows.append(row)

    manifest['max_observation_gap_seconds'] = 101
    manifest['max_science_stall_seconds'] = stall_limit
    previous = manifest['chunks'][0]['before_sha256']
    for chunk, subset in zip(manifest['chunks'], (rows[:4], rows[4:])):
        span = b''.join((json.dumps(row, sort_keys=True) + '\n').encode() for row in subset)
        (root / chunk['gameplay']).write_bytes(span)
        chunk['start_byte'] = 0
        chunk['end_byte'] = len(span)
        chunk['span_sha256'] = hashlib.sha256(span).hexdigest()
        chunk['before_sha256'] = previous
        checkpoint = {'session_id': 'campaign', 'status': 'running', 'stalled_decisions': 0,
                      'failures': {}, 'last_tick': subset[-1]['after_state']['tick']}
        chunk['after_sha256'] = put(root, chunk['after_checkpoint'], checkpoint)
        chunk['owner_result_sha256'] = put(root, chunk['owner_result'], {
            'status': 'verified', 'identity': manifest['identity'],
            'before_sha256': chunk['before_sha256'], 'after_sha256': chunk['after_sha256'],
            'span_sha256': chunk['span_sha256']})
        previous = chunk['after_sha256']
    put(root, 'manifest.json', manifest)


@pytest.mark.parametrize('extra_second,stall_limit,observation_max', [(0, 600, 100), (1, 601, 101)])
def test_timely_observations_preserve_cross_chunk_stall_interval(
        tmp_path, extra_second, stall_limit, observation_max):
    stall_manifest(tmp_path, extra_second, stall_limit)
    report = analyze(tmp_path / 'manifest.json')
    assert report['records'] == 9
    assert report['useful_seconds_lower_bound'] == 600 + extra_second
    assert report['max_observation_gap_seconds'] == observation_max
    assert report['max_science_stall_seconds'] == 600 + extra_second
    assert report['science_consumed_delta'] == 3
    assert report['native_acceptance_proven'] is False
    assert report['deployment_authorized'] is False


def test_timely_observations_do_not_hide_stall_over_limit(tmp_path):
    stall_manifest(tmp_path, extra_second=1, stall_limit=600)
    with pytest.raises(ValueError, match='Science progress stall'):
        analyze(tmp_path / 'manifest.json')
