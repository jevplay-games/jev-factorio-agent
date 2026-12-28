"""Offline journal readback identity and type checks against Lua projections."""
from copy import deepcopy

import pytest

from jev_factorio.backends.native_attachment import MANUAL_CYCLE_PROFILE
from jev_factorio.coal_economic_v7 import (
    _admission_journal, decode_admission_journal_readback,
    fixed_admission_journal_readback_query, fixed_first_spend_query,
)
from test_coal_native_admission_v1 import _qualified_lua, _run_first_spend, plain


@pytest.fixture(params=['paid', 'unknown'])
def readback(request):
    lua, bundle = _qualified_lua(target_ore=1500, unit_count=1500,
                                 legacy_v1_history=True)
    if request.param == 'paid':
        _run_first_spend(lua, bundle)
    else:
        lua.execute('''
            q.committed=true
            q.rows['recipe:copper-plate'].pending={phase='prepared',part='chest',
                receipt=coal_request.receipt}
            campaign.build_coal_source=function(_)
                build_calls=build_calls+1
                error('lost acknowledgement')
            end
            jev_fle_runtime.coal_supply.build=campaign.build_coal_source
        ''')
        source = fixed_first_spend_query({
            'target': 'recipe:copper-plate',
            'layout': bundle['recipe:copper-plate']['layout'],
            'part': 'chest', 'receipt': 'a' * 64,
        })
        with pytest.raises(Exception, match='lost acknowledgement'):
            lua.execute(source)
    lua.execute(fixed_admission_journal_readback_query())
    return lua, plain(lua.globals().projected)


def decode(raw):
    return decode_admission_journal_readback(
        raw, expected_epoch=deepcopy(raw['epoch']),
        expected_native_profile=MANUAL_CYCLE_PROFILE)


def test_repeated_readback_preserves_history_and_never_builds(readback):
    lua, raw = readback
    assert raw['rows'][0]['phase'] in ('paid', 'unknown')
    for _ in range(3):
        lua.execute(fixed_admission_journal_readback_query())
        repeated = plain(lua.globals().projected)
        assert repeated == raw
        decoded = decode(repeated)
        assert decoded['rows'] == raw['rows']
        assert decoded['legacy_manual_history'] == raw['legacy_manual_history']
        assert decoded['legacy_manual_history']['gathers'][0]['receipt'] == 'gather-legacy'
        assert [r['receipt'] for r in decoded['legacy_manual_history']['deliveries']] == [
            'deliver-legacy-1', 'deliver-legacy-2']
        assert lua.globals().build_calls == 1


@pytest.mark.parametrize('receipt', ['a' * 63, 'a' * 65, 'A' * 64, 'g' * 64, 1])
def test_invalid_attempt_receipt_is_rejected(readback, receipt):
    _, raw = readback
    raw['rows'][0]['receipt'] = receipt
    with pytest.raises(ValueError):
        decode(raw)


@pytest.mark.parametrize('location', ['attempt', 'proof'])
@pytest.mark.parametrize('substitute', [float, bool])
def test_equal_noninteger_actor_is_rejected(readback, location, substitute):
    _, raw = readback
    attempt = raw['rows'][0]
    target = attempt if location == 'attempt' else attempt['admission']
    # For bool, bind the epoch and both actor fields to 1, leaving only the
    # selected field as True; integer equality must not make it acceptable.
    raw['epoch']['actor_unit'] = 1
    attempt['actor_unit'] = 1
    attempt['admission']['actor_unit'] = 1
    target['actor_unit'] = substitute(1)
    with pytest.raises(ValueError):
        decode(raw)


@pytest.mark.parametrize('substitute', [float, bool])
def test_equal_noninteger_proof_tick_is_rejected(readback, substitute):
    _, raw = readback
    attempt = raw['rows'][0]
    # Keep the attempt and proof numerically equal, including for True.
    attempt['tick'] = 1
    attempt['admission']['tick'] = substitute(1)
    with pytest.raises(ValueError):
        decode(raw)


@pytest.mark.parametrize('field', ['paid', 'current_payment'])
@pytest.mark.parametrize('substitute', [True, 1.0, 2])
def test_bad_paid_quantity_is_rejected(readback, field, substitute):
    _, raw = readback
    attempt = raw['rows'][0]
    if attempt['phase'] == 'unknown':
        if field == 'paid':
            attempt['paid'] = {'role': 'coal:recipe:copper-plate:chest',
                               'unit_number': 9001, 'paid': substitute, 'tick': attempt['tick']}
        else:
            attempt[field] = {'role': 'coal:recipe:copper-plate:chest',
                              'unit_number': 9001, 'paid': substitute}
    else:
        attempt[field]['paid'] = substitute
    with pytest.raises(ValueError):
        decode(raw)


@pytest.mark.parametrize('substitute', [9001.0, True, 9002])
def test_current_unit_is_checked_independently(readback, substitute):
    _, raw = readback
    attempt = raw['rows'][0]
    if attempt['phase'] == 'unknown':
        attempt['current_payment'] = {'role': 'coal:recipe:copper-plate:chest',
                                      'unit_number': substitute, 'paid': 1}
        if substitute == 9002:
            # An unresolved current payment has no saved unit to compare.
            assert decode(raw)['rows'][0]['current_payment']['unit_number'] == 9002
            return
    else:
        attempt['current_payment']['unit_number'] = substitute
    with pytest.raises(ValueError):
        decode(raw)


@pytest.mark.parametrize('substitute', [9001.0, True, 0])
def test_saved_paid_unit_requires_positive_integer(readback, substitute):
    _, raw = readback
    attempt = raw['rows'][0]
    if attempt['phase'] == 'unknown':
        assert decode(raw)['rows'][0]['paid'] is False
        return
    attempt['paid']['unit_number'] = substitute
    with pytest.raises(ValueError):
        decode(raw)


@pytest.mark.parametrize('key,substitute', [('protocol', True), ('protocol', 1.0),
                                          ('actor_unit', True), ('actor_unit', 1.0)])
def test_journal_header_requires_integers(readback, key, substitute):
    _, raw = readback
    epoch = deepcopy(raw['epoch'])
    epoch['actor_unit'] = 1
    journal = {'status': 'observed', 'schema': 'jev.native-coal-admission-journal.v1',
               'protocol': 1, 'session_id': epoch['session_id'], 'actor_unit': 1,
               'guard_asset_sha256': raw['guard_asset_sha256'],
               'builder_asset_sha256': raw['builder_asset_sha256'],
               'native_profile': raw['native_profile'],
               'legacy_manual_history': raw['legacy_manual_history'], 'rows': []}
    journal[key] = substitute
    with pytest.raises(ValueError):
        _admission_journal(journal, epoch, MANUAL_CYCLE_PROFILE)
