"""Capture projections retain phase retention metadata for latency analysis."""
import gzip
import json
from collections import Counter

import pytest

from jev_factorio.acceptance_capture import project_record as project_acceptance
from jev_factorio.complete_capture import project_record as project_complete
from jev_factorio.latency_report import analyze
from jev_factorio.research_log import Redactor


@pytest.fixture(params=['acceptance', 'complete'])
def projection(request):
    factory = {} if request.param == 'acceptance' else {'solid_routes': {}, 'coal_supply': {}}
    project = project_acceptance if request.param == 'acceptance' else project_complete
    def apply(row):
        counts = Counter()
        row.update(state={'factory': factory}, after_state={'factory': factory})
        result = project(row, Redactor({}), counts)
        assert 'top:phases_truncated' not in counts
        return result
    return apply


def phase_pairs():
    start = {'stage': 'entity_lookup', 'status': 'started',
             'at_utc': '2026-01-01T00:00:00+00:00', 'seconds': None, 'error_code': None}
    end = {**start, 'status': 'returned', 'seconds': 0.01}
    return [event.copy() for _ in range(32) for event in (start, end)]


def report(tmp_path, row):
    path = tmp_path / 'gameplay.jsonl.gz'
    with gzip.open(path, 'wt', encoding='utf-8') as stream:
        stream.write(json.dumps(row) + '\n')
    return analyze(path)


@pytest.mark.parametrize('flag', [True, False])
def test_projection_preserves_flag_and_report_counts(projection, tmp_path, flag):
    row = projection({'phases': phase_pairs(), 'phases_truncated': flag})
    assert row['phases_truncated'] is flag
    result = report(tmp_path, row)
    assert result['counts'].get('phase:truncated_records', 0) == int(flag)
    assert result['distributions']['phase_inclusive:entity_lookup']['count'] == 32


@pytest.mark.parametrize('flag', [True, False])
def test_projected_marked_orphan_is_rejected(projection, tmp_path, flag):
    phases = phase_pairs()
    phases[-1]['at_utc'] = '2026-01-01T00:00:01+00:00'
    row = projection({'phases': phases, 'phases_truncated': flag})
    with pytest.raises(ValueError, match='^Invalid latency record at line 1$'):
        report(tmp_path, row)


def test_projection_leaves_legacy_flag_absent(projection, tmp_path):
    phases = phase_pairs()
    phases[-1]['at_utc'] = '2026-01-01T00:00:01+00:00'
    row = projection({'phases': phases})
    assert 'phases_truncated' not in row
    assert report(tmp_path, row)['counts']['phase:legacy_unmatched_completions'] == 1


@pytest.mark.parametrize('flag', [None, 0, 1, 'true', [], {}])
def test_projection_rejects_non_boolean_flag(projection, flag):
    with pytest.raises(ValueError, match='Invalid phase retention metadata'):
        projection({'phases_truncated': flag})
