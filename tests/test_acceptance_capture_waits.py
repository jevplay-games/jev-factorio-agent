"""Private capture of equivalent full and compact synthetic gameplay streams."""
from copy import deepcopy
import gzip

import pytest

from jev_factorio.acceptance_capture import capture, verify
from jev_factorio.acceptance_io import canonical, records, sha256
from jev_factorio.research_log import REDACTED
from jev_factorio.wait_record_codec import Encoder, MARKER, encode_line
from test_native_acceptance import source_files


SECRET = 'synthetic-sensitive-value'


def streams(tmp_path):
    args, fixture_rows = source_files(tmp_path / 'inputs')
    anchor = deepcopy(fixture_rows[0])
    # A large, identical projected field is inherited from the anchor by the wait.
    anchor['planning_diagnostics'] = {
        'ranked_plan_ids': ['plan-' + str(i) for i in range(100)] + [SECRET],
        'provider_response': 'synthetic provider body',
    }
    wait = deepcopy(anchor)
    wait.update(tick=1, recorded_at_utc='2026-09-24T00:00:01+00:00',
                status='blocked', outcome='Waiting for changed evidence')
    wait['state']['tick'] = wait['after_state']['tick'] = 1
    decision = deepcopy(fixture_rows[1])
    decision.update(action='observe', outcome='Decision after wait')
    rows = [anchor, wait, decision]
    encoder = Encoder('gameplay')
    lines = []
    for index, row in enumerate(rows):
        prepared = encoder.prepare(row, wait=index == 1)
        assert prepared.is_delta is (index == 1)
        line = encode_line(prepared)
        encoder.commit(prepared, len(line))
        lines.append(line)
    assert MARKER.encode() in lines[1] and SECRET.encode() not in lines[1]
    full = b''.join(canonical(row) for row in rows)
    compact = b''.join(lines)
    assert full != compact
    assert records(full) == records(compact) == rows
    return args, rows, full, compact, lines


def test_capture_full_and_compact_wait_streams_are_equivalent(tmp_path):
    args, rows, full, compact, _ = streams(tmp_path)
    captures = []
    for label, source in [('full', full), ('compact', compact)]:
        args['gameplay'].write_bytes(source)
        args['output'] = tmp_path / label
        manifest = capture(**args, environ={'TYPESAFE_API_KEY': SECRET})
        verified = verify(args['output'])
        assert verified['capture-manifest'] == manifest
        assert manifest['source_gameplay_sha256'] == sha256(source)
        assert manifest['records'] == len(rows) == len(verified['rows'])
        payload = gzip.decompress((args['output'] / 'gameplay.jsonl.gz').read_bytes())
        assert manifest['decompressed_sha256'] == sha256(payload)
        assert manifest['decompressed_bytes'] == len(payload)
        assert SECRET.encode() not in payload
        for row in verified['rows'][:2]:
            diagnostics = row['planning_diagnostics']
            assert diagnostics['ranked_plan_ids'][-1] == REDACTED
            assert 'provider_response' not in diagnostics
        assert manifest['projection_omissions']['redacted_strings'] == 2
        assert manifest['projection_omissions']['sensitive_key'] == 2
        assert verified['rows'][2]['outcome'] == 'Decision after wait'
        captures.append((manifest, verified['rows'], payload))
    first, second = captures
    assert first[1:] == second[1:]
    for key in ('records', 'decompressed_bytes', 'decompressed_sha256', 'projection_omissions'):
        assert first[0][key] == second[0][key]
    assert first[0]['source_gameplay_sha256'] != second[0]['source_gameplay_sha256']


@pytest.mark.parametrize('damage', ['missing_anchor', 'corrupt_anchor_hash'])
def test_unreconstructable_wait_never_completes_capture(tmp_path, damage):
    args, _, _, _, lines = streams(tmp_path)
    if damage == 'missing_anchor':
        source = b''.join(lines[1:])
    else:
        import json
        delta = json.loads(lines[1])
        delta[MARKER]['anchor_sha256'] = '0' * 64
        source = lines[0] + canonical(delta) + lines[2]
    args['gameplay'].write_bytes(source)
    with pytest.raises(ValueError, match='unreconstructable gameplay'):
        capture(**args, environ={'TYPESAFE_API_KEY': SECRET})
    assert not args['output'].exists()
