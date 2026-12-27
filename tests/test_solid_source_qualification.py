"""Source-bound reattachment keeps each installed solid closure's revision."""
import json
from copy import deepcopy

import pytest

from jev_factorio.backends import (
    native_observation_anchor_migration,
    native_observation_water_origin_migration,
    native_manual_cycle_migration,
    native_connector_observation_migration,
    native_closed_world_migration,
)
from jev_factorio.backends.native_attachment import (
    CALLBACKS_EXPR, PINNED_ASSETS, PINNED_SOURCE_COMMIT, PINNED_SOURCE_TREE,
    SOLID_ROUTES_CURRENT_SHA256, WATER_ORIGIN_OBSERVATION_PROFILE, readback, require_asset,
)
from test_native_observation_anchor_migration import installed_v2
from test_native_observation_water_origin_migration import installed_v3
from test_native_manual_cycle_migration import installed_v4
from test_native_connector_observation_migration import installed_legacy_v5
from test_native_closed_world_migration import installed_v5
from test_native_optional_profiles import ROOT, _case, _install, _legacy_profile_runtime, _ReadbackClient
from test_native_reattach import qualified


@pytest.mark.parametrize('revision', ['legacy', 'current'])
def test_direct_install_reattaches_without_replacing_solid_closures(revision):
    if revision == 'current':
        lua, output = _case(solid=True)
        digest = SOLID_ROUTES_CURRENT_SHA256
    else:
        lua, output = _case()
        lua.execute(ROOT.joinpath('solid_routes_legacy_e759.lua').read_text())
        digest = PINNED_ASSETS['solid_routes']
        lua.execute('local rt=jev_fle_runtime;local n=rt.native_installation;'
                    'local c=rt.campaign;local f=rt.fair;'
                    'n.assets.solid_routes=' + json.dumps(digest) + ';n.callbacks=' + CALLBACKS_EXPR)
    lua.execute('saved_solid=jev_fle_runtime.solid_routes; saved_observer=jev_fle_runtime.campaign.observe')
    client = _ReadbackClient(lua, output, execute_snapshot=True)
    attached = readback(client)
    assert attached['native_installation']['assets']['solid_routes'] == digest
    assert require_asset(attached, 'solid_routes')
    assert lua.eval('saved_solid==jev_fle_runtime.solid_routes and saved_observer==jev_fle_runtime.campaign.observe')
    assert len(client.commands) == 2


def test_unversioned_receipt_qualifies_only_original_solid_source(tmp_path):
    row = qualified()
    receipt = {'schema': 'jev.native-attachment.v1', 'session_id': row['session_id'],
               'actor_unit': row['actor_unit'], 'installed_source_commit': PINNED_SOURCE_COMMIT,
               'installed_source_tree': PINNED_SOURCE_TREE, 'installed_assets': dict(PINNED_ASSETS)}
    path = tmp_path / 'receipt.json'
    path.write_text(json.dumps(receipt))
    path.chmod(0o600)
    class Client:
        def send_command(self, command):
            return json.dumps(row)
    attached = readback(Client(), receipt_path=path)
    assert require_asset(attached, 'solid_routes')
    receipt['installed_assets']['solid_routes'] = SOLID_ROUTES_CURRENT_SHA256
    path.write_text(json.dumps(receipt))
    with pytest.raises(RuntimeError, match='receipt does not match'):
        readback(Client(), receipt_path=path)


def test_retained_profile_accepts_reviewed_current_source_without_reinstallation():
    lua, output = _legacy_profile_runtime(WATER_ORIGIN_OBSERVATION_PROFILE)
    _install(lua, 'solid_routes')
    lua.execute('saved_observer=jev_fle_runtime.campaign.observe')
    class Client:
        def send_command(self, command):
            output.clear()
            lua.execute(command.removeprefix('/sc '))
            return output.pop()
    attached = readback(Client())
    assert require_asset(attached, 'solid_routes')
    assert attached['native_installation']['assets']['solid_routes'] == SOLID_ROUTES_CURRENT_SHA256
    assert lua.eval('saved_observer==jev_fle_runtime.campaign.observe')


def test_unknown_digest_is_not_qualified():
    row = qualified()
    row['native_installation'] = {'profile': False, 'assets': {'solid_routes': '0' * 64}}
    with pytest.raises(RuntimeError, match='source differs'):
        require_asset(deepcopy(row), 'solid_routes')


@pytest.mark.parametrize('installed,migration', [
    (installed_v2, native_observation_anchor_migration),
    (installed_v3, native_observation_water_origin_migration),
    (installed_v4, native_manual_cycle_migration),
    (installed_legacy_v5, native_connector_observation_migration),
    (installed_v5, native_closed_world_migration),
])
@pytest.mark.parametrize('digest', [
    PINNED_ASSETS['solid_routes'], SOLID_ROUTES_CURRENT_SHA256, '0' * 64,
])
def test_profile_migration_preserves_only_reviewed_solid_sources(installed, migration, digest):
    row = installed()
    row['native_installation']['assets']['solid_routes'] = digest
    if digest == '0' * 64:
        with pytest.raises(RuntimeError, match='assets require reconciliation'):
            migration._manifest(row)
    else:
        proposed = migration._manifest(row)
        assert proposed['assets']['solid_routes'] == digest
