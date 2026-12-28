import json

import pytest

from jev_factorio.latency_report import analyze
from jev_factorio.observation import ObservationProfile, parse_snapshot


SNAPSHOT = 'JEV_SNAPSHOT|{"schema":1,"value":"ok"}'


def line(stage, value):
    return f'JEV_NATIVE_PROFILE|{stage}|{value}'


@pytest.mark.parametrize('samples', [
    ('1 ms', '1 ms'), ('1 ms', '2 ms'),
    ('1 ms', '0,4 ms'), ('0,4 ms', '1 ms'),
    ('1 ms', '999999999999999999999999 s'),
    ('999999999999999999999999 s', '1 ms'),
])
def test_repeated_stage_is_unavailable_without_losing_other_stages(samples):
    profile = ObservationProfile()
    raw = '\n'.join([line('discovery', samples[0]), line('serialize', '2 us'),
                     line('discovery', samples[1]), SNAPSHOT])
    assert parse_snapshot(raw, profile) == {'schema': 1, 'value': 'ok'}
    assert profile.summary()['native_ns'] == {'serialize': 2000}
    assert profile.summary()['native_timing_available'] is True


@pytest.mark.parametrize('envelope', [
    '', 'JEV_SNAPSHOT|[]', 'JEV_SNAPSHOT|{"schema":2}',
    'JEV_SNAPSHOT|{', SNAPSHOT + '\n' + SNAPSHOT,
])
def test_rejected_envelope_does_not_publish_or_remove_timings(envelope):
    profile = ObservationProfile()
    profile.native_ns['discovery'] = 17
    raw = '\n'.join([line('discovery', '1 ms'), line('serialize', '2 us'), envelope])
    with pytest.raises(ValueError):
        parse_snapshot(raw, profile)
    assert profile.summary()['native_ns'] == {'discovery': 17}


def test_accepted_dispute_removes_existing_stage_value():
    profile = ObservationProfile()
    profile.native_ns['discovery'] = 17
    parse_snapshot('\n'.join([line('discovery', '1 ms'),
                              line('discovery', 'bad'), SNAPSHOT]), profile)
    assert profile.summary()['native_ns'] == {}
    assert profile.summary()['native_timing_available'] is False


@pytest.mark.parametrize('value,nanos', [
    ('0 ms', 0), ('2.5 us', 2500), ('2.5 ms', 2500000), ('1.5 s', 1500000000),
])
def test_single_valid_sample(value, nanos):
    profile = ObservationProfile()
    parse_snapshot(line('discovery', value) + '\n' + SNAPSHOT, profile)
    assert profile.summary()['native_ns'] == {'discovery': nanos}
    assert profile.summary()['native_timing_available'] is True


def test_offline_report_distinguishes_disputed_and_zero(tmp_path):
    profiles = []
    for lines in ([line('discovery', '0 ms')],
                  [line('discovery', '0 ms'), line('discovery', '0 ms')],
                  [line('discovery', '0,4 ms')]):
        profile = ObservationProfile()
        parse_snapshot('\n'.join([*lines, SNAPSHOT]), profile)
        profiles.append(profile.summary())
    path = tmp_path / 'records.jsonl'
    path.write_text(json.dumps({'observation_profiles': profiles, 'phases': []}) + '\n')
    report = analyze(path)
    assert report['profiles_with_native_profiler_stages'] == 1
    assert report['profiles_without_native_profiler_stages'] == 2
    assert report['distributions']['observation_native_stage:discovery:nested'] == {
        'count': 1, 'median_ns': 0, 'p95_ns': 0, 'total_ns': 0}
    assert report['counts']['observation_native_stage:discovery:unavailable'] == 2
