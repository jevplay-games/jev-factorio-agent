"""Runtime observations must belong to the checkpoint's paid actor epoch."""
import json
import shutil
from copy import deepcopy

import pytest

from jev_factorio.acceptance_io import canonical
from jev_factorio.complete_capture import capture, checked_campaign_binding, verify
from test_complete_capture import test_complete_capture_v2_admission_roundtrip as seed
from test_complete_capture_identity import _rewrite_bundle
from test_complete_capture_preflight_v2 import source_files, build


@pytest.fixture(scope='module')
def prepared(tmp_path_factory):
    directory = tmp_path_factory.mktemp('runtime-epoch-seed')
    seed(directory)
    return directory


def _copy_seed(prepared, tmp_path):
    shutil.copytree(prepared, tmp_path, dirs_exist_ok=True)


def _capture(tmp_path, output):
    return capture(gameplay=tmp_path / 'gameplay.jsonl', trial_path=tmp_path / 'trial.json',
                   initial_checkpoint=tmp_path / 'initial.json',
                   final_checkpoint=tmp_path / 'final.json', save=tmp_path / 'save.zip',
                   preflight_path=tmp_path / 'preflight.json', output=output)


@pytest.mark.parametrize('entrypoint', ['capture', 'verify'])
@pytest.mark.parametrize('key', ['player_index', 'surface_index', 'force_index'])
@pytest.mark.parametrize('boundary', ['all', 'state', 'after_state'])
def test_legacy_runtime_epoch_drift_is_rejected(tmp_path, entrypoint, key, boundary, prepared):
    _copy_seed(prepared, tmp_path)
    directory = tmp_path / 'capture'
    rows = verify(directory)['rows']
    final = json.loads((directory / 'final-checkpoint.json').read_bytes())
    if boundary == 'all':
        states = [row[label] for row in rows for label in ('state', 'after_state')]
    else:
        states = [rows[1][boundary]]
    for state in states:
        state['factory']['acceptance_runtime'][key] += 1
    if entrypoint == 'capture':
        (tmp_path / 'gameplay.jsonl').write_bytes(b''.join(canonical(row) for row in rows))
        with pytest.raises(ValueError, match='actor|epoch|runtime|identity'):
            _capture(tmp_path, tmp_path / 'rejected')
        assert not (tmp_path / 'rejected').exists()
    else:
        _rewrite_bundle(directory, final, rows)
        with pytest.raises(ValueError, match='actor|epoch|runtime|identity'):
            verify(directory)


@pytest.mark.parametrize('key', ['actor_unit', 'player_index', 'surface_index', 'force_index'])
@pytest.mark.parametrize('value', [True, 1.0])
def test_runtime_identity_requires_exact_integer(tmp_path, key, value, prepared):
    _copy_seed(prepared, tmp_path)
    directory = tmp_path / 'capture'
    rows = verify(directory)['rows']
    final = json.loads((directory / 'final-checkpoint.json').read_bytes())
    for row in rows:
        for label in ('state', 'after_state'):
            row[label]['factory']['acceptance_runtime'][key] = value
    _rewrite_bundle(directory, final, rows)
    with pytest.raises(ValueError, match='actor|epoch|runtime|identity'):
        verify(directory)


def test_matching_legacy_runtime_keeps_distinct_character_unit_and_unsupported_verdict(tmp_path, prepared):
    _copy_seed(prepared, tmp_path)
    result = verify(tmp_path / 'capture')
    runtime = result['rows'][0]['state']['factory']['acceptance_runtime']
    epoch = json.loads((tmp_path / 'initial.json').read_bytes())['solid_epoch']
    assert runtime['player_index'] == epoch['actor_index']
    assert runtime['actor_unit'] != runtime['player_index']
    preflight = json.loads((tmp_path / 'capture' / 'preflight.json').read_bytes())
    assert preflight['ready_for_coordinated_validation'] is False
    assert {'solid_preflight_not_supported', 'coal_preflight_not_supported'} <= set(preflight['issues'])
    assert result['manifest']['native_acceptance'] == 'not_accepted'
    assert result['manifest']['deployment_authorized'] is False


@pytest.mark.parametrize('entrypoint', ['capture', 'verify'])
def test_v2_preflight_still_independently_binds_character_unit(tmp_path, entrypoint):
    preflight, rows = source_files(tmp_path)
    output = tmp_path / 'v2'
    build(tmp_path, output)
    rows = verify(output)['rows']
    for row in rows:
        for label in ('state', 'after_state'):
            row[label]['factory']['acceptance_runtime']['actor_unit'] += 1
    if entrypoint == 'capture':
        (tmp_path / 'gameplay.jsonl').write_bytes(b''.join(canonical(row) for row in rows))
        with pytest.raises(ValueError, match='preflight actor identity'):
            _capture(tmp_path, tmp_path / 'rejected')
        assert not (tmp_path / 'rejected').exists()
    else:
        final = json.loads((output / 'final-checkpoint.json').read_bytes())
        _rewrite_bundle(output, final, rows)
        with pytest.raises(ValueError, match='preflight actor identity'):
            verify(output)


def test_campaign_binding_checks_runtime_against_checkpoint_at_every_boundary(tmp_path, prepared):
    _copy_seed(prepared, tmp_path)
    rows = verify(tmp_path / 'capture')['rows']
    initial = json.loads((tmp_path / 'initial.json').read_bytes())
    final = json.loads((tmp_path / 'final.json').read_bytes())
    checked_campaign_binding(initial, final, rows)
    for key in ('player_index', 'surface_index', 'force_index'):
        for boundary in ('all', 'state', 'after_state'):
            changed = deepcopy(rows)
            states = ([row[label] for row in changed for label in ('state', 'after_state')]
                      if boundary == 'all' else [changed[1][boundary]])
            for state in states:
                state['factory']['acceptance_runtime'][key] += 1
            with pytest.raises(ValueError, match='actor identity'):
                checked_campaign_binding(initial, final, changed)
