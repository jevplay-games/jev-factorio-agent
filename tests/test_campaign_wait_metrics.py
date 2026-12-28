"""Campaign metrics must survive lossless persistent-wait encoding."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import json

import pytest

from jev_factorio.campaign_report import analyze
from jev_factorio.wait_record_codec import Encoder, MARKER, encode_line, persistent_wait
from test_campaign_report import records


def mixed_campaign(*, reset=False):
    template = records()[0]
    start = datetime(2026, 9, 25, tzinfo=timezone.utc)
    rows = []
    for i in range(20):
        row = deepcopy(template)
        row['recorded_at_utc'] = (start + timedelta(seconds=100 * i)).isoformat()
        row['after_state']['tick'] = 6000 * i
        factory = row['after_state']['factory']
        factory['produced']['chemical-science-pack'] = 3 * i
        factory['consumed']['chemical-science-pack'] = 2 * i
        factory['research_progress'] = i / 20
        row['after_state']['researched'] = ['automation'] if i >= 18 else []
        row['phases'] = [
            {'stage': 'observe', 'status': 'returned', 'seconds': i + 1},
            {'stage': 'dispatch', 'status': 'returned', 'seconds': 2},
            {'stage': 'approach', 'status': 'returned', 'seconds': 99},
        ]
        row['unchanged_large_observation'] = {'facts': ['ore', 'belt', 'furnace'] * 400}
        if 1 <= i <= 14 or 16 <= i <= 18:
            row['status'] = 'blocked'
            row['persistent_recovery'] = {
                'phase': 'waiting_for_changed_game_evidence',
                'reason': 'candidate evidence unchanged',
                'next_observation_seconds': 8.0,
            }
        rows.append(row)
    if reset:
        rows[10]['after_state']['factory']['consumed']['chemical-science-pack'] = 0
    return rows


def captures(tmp_path, rows):
    encoder = Encoder('gameplay')
    full_lines, compact_lines, deltas = [], [], []
    for row in rows:
        full_lines.append((json.dumps(row, allow_nan=False) + '\n').encode())
        wait = persistent_wait(row, 'gameplay')
        prepared = encoder.prepare(row, wait=wait)
        assert not prepared.is_delta or wait
        line = encode_line(prepared) if prepared.is_delta else full_lines[-1]
        encoder.commit(prepared, len(line))
        compact_lines.append(line)
        deltas.append(prepared.is_delta)
    # The 13th consecutive wait must refresh its anchor after the 12-row limit.
    assert deltas[1:13] == [True] * 12
    assert not deltas[13] and deltas[14]
    assert not deltas[15] and all(deltas[16:19]) and not deltas[19]
    full = tmp_path / 'full.jsonl'
    compact = tmp_path / 'compact.jsonl'
    full.write_bytes(b''.join(full_lines))
    compact.write_bytes(b''.join(compact_lines))
    return full, compact, compact_lines


def assert_equivalent(full, compact):
    reports = [analyze(path) for path in (full, compact)]
    for path, report in zip((full, compact), reports):
        assert report['capture_sha256'] == hashlib.sha256(path.read_bytes()).hexdigest()
        assert report['deployment_authorized'] is False
        assert report['native_acceptance_proven'] is False
    assert reports[0]['capture_sha256'] != reports[1]['capture_sha256']
    assert {k: v for k, v in reports[0].items() if k != 'capture_sha256'} == {
        k: v for k, v in reports[1].items() if k != 'capture_sha256'
    }
    return reports[0]


def test_mixed_campaign_metrics_and_eligibility_match(tmp_path):
    full, compact, _ = captures(tmp_path, mixed_campaign())
    report = assert_equivalent(full, compact)
    # A blocked wait is evidence requiring repair, even when rates are measurable.
    assert not report['measurement_eligible']
    assert report['issues'] == ['repair_required']
    assert report['records'] == 20
    assert report['elapsed_seconds'] == 1900
    assert report['produced_delta'] == {'chemical-science-pack': 57}
    assert report['consumed_delta'] == {'chemical-science-pack': 38}
    assert report['science_consumed_per_actor_minute'] == pytest.approx(1.2)
    assert report['science_consumed_per_decision'] == 2
    assert report['technology_completions'] == ['automation']
    assert report['timing_seconds'] == {
        'phase:observe': {'count': 20, 'p50': 10, 'p95': 19, 'sum': 210},
        'phase:dispatch': {'count': 20, 'p50': 2, 'p95': 2, 'sum': 40},
    }


def test_intermediate_counter_reset_remains_unknown(tmp_path):
    full, compact, _ = captures(tmp_path, mixed_campaign(reset=True))
    report = assert_equivalent(full, compact)
    assert not report['measurement_eligible']
    assert 'counter_regression:consumed' in report['issues']
    assert 'repair_required' in report['issues']
    assert report['consumed_delta'] is None
    assert report['science_consumed_per_actor_minute'] is None
    assert report['science_consumed_per_decision'] is None
    assert report['produced_delta'] == {'chemical-science-pack': 57}


def test_damaged_compact_reference_cannot_produce_a_report(tmp_path):
    full, compact, lines = captures(tmp_path, mixed_campaign())
    assert not analyze(full)['measurement_eligible']
    damaged = json.loads(lines[2])
    damaged[MARKER]['anchor_sha256'] = '0' * 64
    lines[2] = (json.dumps(damaged) + '\n').encode()
    compact.write_bytes(b''.join(lines))
    with pytest.raises(ValueError, match='unreconstructable JSONL record at line 3') as error:
        analyze(compact)
    assert 'anchor' in str(error.value.__cause__)
