"""The CLI must reject ambiguous input before producing a readiness report."""
from datetime import datetime, timedelta, timezone
import json

import pytest

from jev_factorio.native_acceptance_preflight import MAX_MANIFEST, main
from test_native_acceptance_preflight import manifest
from test_native_acceptance_window_v2 import isolated


ERROR = 'Cannot preflight an incomplete or invalid acceptance manifest.\n'
PRIVATE = 'private-value-sentinel'


def timed():
    data = manifest()
    cutoff = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    data['original_cutoff_utc'] = data['runtime_cutoff_utc'] = cutoff
    return data


def run_cli(path, capsys):
    try:
        main([str(path)])
        status = 0
    except SystemExit as error:
        status = error.code
    output = capsys.readouterr()
    return status, output.out, output.err


@pytest.mark.parametrize('factory', [timed, isolated])
def test_valid_windows_and_blockers_remain_read_only(factory, tmp_path, capsys):
    data = factory()
    path = tmp_path / 'manifest.json'
    raw = json.dumps(data).encode()
    path.write_bytes(raw)
    status, out, err = run_cli(path, capsys)
    report = json.loads(out)
    assert status == 0 and not err and report['ready_for_operator_review']
    assert all(report[key] is False for key in ('campaign_started', 'cutoff_changed',
               'deployment_authorized', 'native_acceptance_proven', 'causal_speed_claim_eligible'))
    if data['schema'] == 2:
        assert report['remaining_original_window_seconds'] is None
        assert report['window_policy']['authority_verified'] is False
    assert path.read_bytes() == raw

    data['implementation']['101']['independent_review_verified'] = False
    path.write_text(json.dumps(data))
    status, out, err = run_cli(path, capsys)
    assert status == 2 and not err
    assert 'implementation_not_ready:101' in json.loads(out)['blockers']


@pytest.mark.parametrize('factory,old,new', [
    (timed, '"schema": 1', '"schema": 2, "schema": 1'),
    (isolated, '"schema": 2', '"schema": 1, "schema": 2'),
    (timed, '"original_cutoff_utc":', '"original_cutoff_utc": "private-value-sentinel", "original_cutoff_utc":'),
    (timed, '"runtime_cutoff_utc":', '"runtime_cutoff_utc": "private-value-sentinel", "runtime_cutoff_utc":'),
    (isolated, '"original_cutoff_utc": null', '"original_cutoff_utc": "2026-09-26T21:00:00Z", "original_cutoff_utc": null'),
    (isolated, '"runtime_cutoff_utc": null', '"runtime_cutoff_utc": "2026-09-26T21:00:00Z", "runtime_cutoff_utc": null'),
    (timed, '"independent_review_verified": true', '"independent_review_verified": false, "independent_review_verified": true'),
    (isolated, '"independent_review_verified": true', '"independent_review_verified": false, "independent_review_verified": true'),
    (timed, '"98": {', '"98": {}, "98": {'),
    (isolated, '"98": {', '"98": {}, "98": {'),
    (isolated, '"mode": "until_complete"', '"mode": "private-value-sentinel", "mode": "until_complete"'),
    (isolated, '"scope": "isolated"', '"scope": "production", "scope": "isolated"'),
    (isolated, '"window_policy": {', '"window_policy": {}, "window_policy": {'),
])
def test_duplicate_keys_are_rejected_before_assessment(factory, old, new, tmp_path, capsys):
    raw = json.dumps(factory())
    assert old in raw
    raw = raw.replace(old, new, 1)
    path = tmp_path / 'manifest.json'
    path.write_text(raw)
    status, out, err = run_cli(path, capsys)
    assert (status, out, err) == (2, '', ERROR)
    assert path.read_text() == raw


@pytest.mark.parametrize('bad', [
    'NaN', 'Infinity', '-Infinity', '1e9999', '-1e9999',
    '{"private-value-sentinel":', '"private-value-sentinel" trailing',
    '[' * 100 + '0' + ']' * 100,
    '[' * 2000 + '0' + ']' * 2000,
])
@pytest.mark.parametrize('factory', [timed, isolated])
def test_invalid_json_is_redacted_even_in_unused_fields(factory, bad, tmp_path, capsys):
    raw = json.dumps(factory())[:-1] + ', "private-value-sentinel": ' + bad + '}'
    path = tmp_path / 'manifest.json'
    path.write_text(raw)
    assert run_cli(path, capsys) == (2, '', ERROR)
    assert path.read_text() == raw


def test_invalid_utf8_missing_file_and_size_budget(tmp_path, capsys):
    path = tmp_path / 'manifest.json'
    assert run_cli(path, capsys) == (2, '', ERROR)
    path.write_bytes(b'\xffprivate-value-sentinel')
    assert run_cli(path, capsys) == (2, '', ERROR)
    raw = json.dumps(isolated()).encode()
    path.write_bytes(raw + b' ' * (MAX_MANIFEST - len(raw)))
    status, out, err = run_cli(path, capsys)
    assert status == 0 and not err and json.loads(out)['ready_for_operator_review']
    path.write_bytes(raw + b' ' * (MAX_MANIFEST + 1 - len(raw)))
    assert run_cli(path, capsys) == (2, '', ERROR)
