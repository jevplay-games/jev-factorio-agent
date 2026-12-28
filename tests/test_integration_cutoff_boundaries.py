"""Exact time boundaries using fabricated integration evidence only."""
from datetime import datetime, timedelta
import json

import pytest

from jev_factorio import integration_evidence as report
from test_integration_evidence import evidence, files


def earlier(timestamp):
    return (datetime.fromisoformat(timestamp.replace('Z', '+00:00'))
            - timedelta(microseconds=1)).isoformat()


def assert_authority_closed(result):
    assert result['evidence_kind'] == 'fixture'
    assert result['native_acceptance'] == 'not_accepted'
    assert result['deployment_authorized'] is False


@pytest.mark.parametrize('expired', [False, True])
def test_equal_cutoffs_include_last_record_but_not_one_microsecond_after(expired):
    args = evidence()
    rows, trial, _, _ = args
    cutoff = rows[-1]['recorded_at_utc']
    if expired:
        cutoff = earlier(cutoff)
    trial.update(original_cutoff_utc=cutoff, runtime_cutoff_utc=cutoff)

    result = report.analyze_rows(*args)
    assert result['integrity_checks_passed'] is (not expired), result['issues']
    assert result['measurement_checks_passed'] is (not expired), result['issues']
    assert ('evidence_after_original_cutoff' in result['issues']) is expired
    assert 'original_cutoff_changed' not in result['issues']
    assert_authority_closed(result)


@pytest.mark.parametrize('at_first_record', [True, False])
def test_predeclaration_must_be_strictly_before_first_record(at_first_record):
    args = evidence()
    first = args[0][0]['recorded_at_utc']
    args[1]['declared_at_utc'] = first if at_first_record else earlier(first)

    result = report.analyze_rows(*args)
    assert result['integrity_checks_passed'] is (not at_first_record), result['issues']
    assert result['measurement_checks_passed'] is (not at_first_record), result['issues']
    assert ('experiment_not_predeclared' in result['issues']) is at_first_record
    assert_authority_closed(result)


def test_repeated_instant_with_different_utc_suffix_fails_even_if_later_records_increase():
    args = evidence()
    rows = args[0]
    original = rows[4]['recorded_at_utc']
    assert original.endswith('+00:00')
    rows[5]['recorded_at_utc'] = original.replace('+00:00', 'Z')
    assert datetime.fromisoformat(rows[6]['recorded_at_utc']) > datetime.fromisoformat(original)

    result = report.analyze_rows(*args)
    assert not result['integrity_checks_passed']
    assert not result['measurement_checks_passed']
    assert 'record_wall_time_not_increasing' in result['issues']
    assert_authority_closed(result)


def test_changed_runtime_cutoff_is_distinct_from_expired_capture():
    args = evidence()
    args[1]['runtime_cutoff_utc'] = args[0][-1]['recorded_at_utc']
    result = report.analyze_rows(*args)
    assert not result['integrity_checks_passed']
    assert not result['measurement_checks_passed']
    assert 'original_cutoff_changed' in result['issues']
    assert 'evidence_after_original_cutoff' not in result['issues']
    assert_authority_closed(result)


def test_expired_file_command_preserves_all_inputs(tmp_path):
    args = evidence()
    cutoff = earlier(args[0][-1]['recorded_at_utc'])
    args[1].update(original_cutoff_utc=cutoff, runtime_cutoff_utc=cutoff)
    paths = files(tmp_path / 'inputs', args)
    before = {name: path.read_bytes() for name, path in paths.items()}
    output = tmp_path / 'report.json'
    cli_args = [item for key, path in paths.items()
                for item in ('--' + key.replace('_', '-'), str(path))]
    cli_args += ['--output', str(output)]

    with pytest.raises(SystemExit) as exit_status:
        report.main(cli_args)
    assert exit_status.value.code == 2
    result = json.loads(output.read_bytes())
    assert not result['integrity_checks_passed']
    assert not result['measurement_checks_passed']
    assert 'evidence_after_original_cutoff' in result['issues']
    assert 'original_cutoff_changed' not in result['issues']
    assert_authority_closed(result)
    assert before == {name: path.read_bytes() for name, path in paths.items()}
