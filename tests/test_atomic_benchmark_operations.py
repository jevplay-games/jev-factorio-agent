"""The fixture independently verifies every profiled operation sample."""
import pytest

from benchmarks.benchmark_atomic_observation import benchmark
from jev_factorio.observation import ObservationProfile, ProfiledRcon


def test_healthy_counts_for_twenty_samples():
    report = benchmark(20)
    assert report['arms']['legacy_v1']['logical_operations_per_observation'] == {'rpc': 3, 'helpers': 4}
    assert report['arms']['atomic_v2']['logical_operations_per_observation'] == {'rpc': 1, 'helpers': 0}


def test_consistently_missing_helper_profile_entry_fails(monkeypatch):
    original = ObservationProfile.summary

    def omit(self):
        result = original(self)
        result['subcalls'].pop('entities', None)
        return result

    monkeypatch.setattr(ObservationProfile, 'summary', omit)
    with pytest.raises(AssertionError, match=r'legacy_v1.*sample 1'):
        benchmark(20)


def test_unprofiled_fake_request_fails(monkeypatch):
    original = ProfiledRcon.send_command

    def extra(self, command):
        self.client.send_command(command)
        return original(self, command)

    monkeypatch.setattr(ProfiledRcon, 'send_command', extra)
    with pytest.raises(AssertionError, match=r'legacy_v1.*sample 1'):
        benchmark(20)


def test_transient_profile_discrepancy_identifies_sample(monkeypatch):
    original = ObservationProfile.summary
    calls = 0

    def omit_once(self):
        nonlocal calls
        calls += 1
        result = original(self)
        if calls == 25:
            result['calls'].clear()
        return result

    monkeypatch.setattr(ObservationProfile, 'summary', omit_once)
    with pytest.raises(AssertionError, match=r'atomic_v2.*sample 5'):
        benchmark(20)


def test_extra_profiled_request_also_fails_fixture_expectations(monkeypatch):
    original = ProfiledRcon.send_command

    def extra(self, command):
        original(self, command)
        return original(self, command)

    monkeypatch.setattr(ProfiledRcon, 'send_command', extra)
    with pytest.raises(AssertionError, match=r'legacy_v1.*sample 1'):
        benchmark(20)


def test_discrepancy_rejected_with_optimized_python():
    import subprocess
    import sys

    code = '''
from benchmarks.benchmark_atomic_observation import benchmark
from jev_factorio.observation import ObservationProfile
original = ObservationProfile.summary
def omit(self):
    result = original(self)
    result['subcalls'].pop('entities', None)
    return result
ObservationProfile.summary = omit
benchmark(20)
'''
    result = subprocess.run([sys.executable, '-O', '-c', code], capture_output=True, text=True)
    assert result.returncode != 0
    assert 'operation counts differ for legacy_v1 sample 1' in result.stderr
    assert 'JEV_SNAPSHOT' not in result.stderr
