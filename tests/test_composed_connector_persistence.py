"""Composed shared-connector verification across checkpoint write failures."""
from copy import deepcopy
from dataclasses import asdict
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from jev_factorio import checkpoint_io
from jev_factorio.background import BackgroundWorkLoop
from jev_factorio.buffer_controller import buffered_loop_type
from jev_factorio.input_controller import input_loop_type
from jev_factorio.outpost_controller import outpost_loop_type
from jev_factorio.planning.catalog import Catalog
from test_shared_paid_connectors import FIXTURE, Pages, retained


def composed(path, *, seed):
    """Reopen the same checkpoint without replacing the retained obligation."""
    kind = outpost_loop_type(input_loop_type(buffered_loop_type(BackgroundWorkLoop)))
    original, snapshot, _ = retained()
    if seed:
        kind.memory_type(**asdict(original)).save(path)
    catalog = Catalog.from_dict(json.loads(
        FIXTURE.with_name('native-v22-capital-power.json').read_text())['catalog'])
    calls = []

    def forbidden(*args, **kwargs):
        calls.append('mutation or provider')
        pytest.fail('Verification must not dispatch or request a new decision')

    def observe():
        calls.append('observe')
        return deepcopy(snapshot)

    backend = SimpleNamespace(craft_jobs_supported=True, output_buffers_supported=True,
        input_routes_supported=True, mining_outposts_supported=True,
        enable_factory=lambda: catalog, observe=observe, execute=forbidden)
    loop = kind(backend, SimpleNamespace(is_mock=False, decide=forbidden, query=forbidden),
                policy='jev', factory_scheduling='ready-work', checkpoint=str(path),
                resume_controller=True, tick_seconds=.01)
    backend._factory = Pages(original.connector_ownership)
    return loop, original, calls


def assert_paid_ledger(actual, original):
    assert actual == original
    def paid_units(binding):
        return [cell['unit_number'] for route in binding['routes'].values()
                for cell in route['cells'] if cell['paid']]
    units = paid_units(actual)
    assert len(units) == 35
    assert len(set(units)) == len(units)
    assert units == paid_units(original)


def assert_verified(data, original):
    assert data['pending'] is None and data['attempt'] is None
    rows = [row for row in data['attempt_outcomes'] if row['id'] == original.attempt['id']]
    assert len(rows) == 1 and rows[0]['outcome'] == 'verified'
    assert data['attempt_outcomes'][:-1] == original.attempt_outcomes
    assert not data['reservations']
    assert_paid_ledger(data['connector_ownership'], original.connector_ownership)


class AdmissionBoundary(Exception):
    pass


def stop_at_admission(loop, monkeypatch):
    def stop(*args, **kwargs):
        raise AdmissionBoundary
    monkeypatch.setattr(loop, '_refresh_goals', stop)
    with pytest.raises(AdmissionBoundary):
        loop.step()


@pytest.mark.parametrize('failure', ['before_replace', 'after_replace', None])
def test_verification_checkpoint_failure_and_recovery(tmp_path, monkeypatch, failure):
    path = tmp_path / 'controller.json'
    loop, original, calls = composed(path, seed=True)
    old_bytes = path.read_bytes()
    old_data = json.loads(old_bytes)
    assert old_data['pending'] == original.pending
    assert old_data['attempt'] == original.attempt
    assert_paid_ledger(old_data['connector_ownership'], original.connector_ownership)
    real_replace = checkpoint_io.os.replace
    writes = []
    verifications = []
    real_verify = loop._trace.verify

    def verify(*args, **kwargs):
        verifications.append(kwargs['attempt_id'])
        return real_verify(*args, **kwargs)

    monkeypatch.setattr(loop._trace, 'verify', verify)

    def replace(source, target):
        if Path(target) != path:
            return real_replace(source, target)
        candidate = json.loads(Path(source).read_bytes())
        if candidate['pending'] is None and any(
                row['id'] == original.attempt['id'] and row['outcome'] == 'verified'
                for row in candidate['attempt_outcomes']):
            writes.append(candidate)
            if failure == 'before_replace':
                raise OSError('injected before installation')
            real_replace(source, target)
            if failure == 'after_replace':
                raise OSError('injected after installation')
            return
        real_replace(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(checkpoint_io.os, 'replace', replace)
        if failure:
            with pytest.raises(OSError, match='injected'):
                loop.step()
        else:
            result = loop.step()
            assert result['verified'] and result['action'] == 'verify'
    assert verifications == [original.attempt['id']]
    assert len(writes) == 1
    assert_verified(writes[0], original)
    assert calls == ['observe']
    installed = path.read_bytes()
    if failure == 'before_replace':
        assert installed == old_bytes
        assert json.loads(installed)['pending'] == original.pending
        assert json.loads(installed)['attempt'] == original.attempt
    else:
        assert installed != old_bytes
        assert_verified(json.loads(installed), original)

    if failure:
        assert loop._persistence_failed and loop._save_poisoned and loop._buffer_save_poisoned
        before_calls = list(calls)
        with pytest.raises(RuntimeError, match='persistence failed'):
            loop.step()
        assert calls == before_calls
        assert path.read_bytes() == installed

    recovered, _, recovery_calls = composed(path, seed=False)
    assert path.read_bytes() == installed
    if failure == 'before_replace':
        recovery_verifications = []
        real_verify = recovered._trace.verify

        def verify_recovery(*args, **kwargs):
            recovery_verifications.append(kwargs['attempt_id'])
            return real_verify(*args, **kwargs)

        monkeypatch.setattr(recovered._trace, 'verify', verify_recovery)
        result = recovered.step()
        assert recovery_verifications == [original.attempt['id']]
        assert result['verified'] and result['action'] == 'verify'
        assert recovery_calls == ['observe']
        assert_verified(json.loads(path.read_bytes()), original)
    else:
        monkeypatch.setattr(recovered._trace, 'verify',
                            lambda *a, **k: pytest.fail('Attempt verified twice'))
        stop_at_admission(recovered, monkeypatch)
        assert recovery_calls == ['observe']
        assert path.read_bytes() == installed
        assert_verified(asdict(recovered.memory), original)

    # A second restore cannot credit or dispatch the retained attempt again.
    verified_bytes = path.read_bytes()
    again, _, again_calls = composed(path, seed=False)
    monkeypatch.setattr(again._trace, 'verify',
                        lambda *a, **k: pytest.fail('Attempt verified twice'))
    stop_at_admission(again, monkeypatch)
    assert again_calls == ['observe']
    assert path.read_bytes() == verified_bytes
    assert_verified(asdict(again.memory), original)
