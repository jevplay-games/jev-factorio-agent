"""An explicit receipt opts into native journaling; ordinary gathers do not."""
import json
import hashlib
from importlib.resources import files
from types import SimpleNamespace

import pytest

from jev_factorio.backends.native_factory import NativeFactory
from jev_factorio.backends.native_attachment import prepare_install_command
from jev_factorio.factory_contract import validate_command


SITE = {'name': 'coal', 'surface_index': 1, 'position': {'x': 1, 'y': 2}}
GATHER = {'resource': 'coal', 'quantity': 3, 'site': SITE}
JOURNALED = {**GATHER, 'receipt': 'manual-coal-1'}


def attachment():
    source = files('jev_factorio').joinpath('lua/coal_manual_journal_v1.lua').read_bytes()
    return {'modules': {'coal_manual_journal_v1': True},
            'native_installation': {'profile': False,
                'assets': {'coal_manual_journal_v1': hashlib.sha256(source).hexdigest()}}}


def factory(attachment=None, *, delta=3):
    calls = []
    position = SimpleNamespace(**SITE['position'])

    def harvest(resource, surface, target, quantity, *, receipt):
        assert target == position
        calls.append((resource, surface, quantity, receipt))
        return quantity

    backend = SimpleNamespace(_resources={'coal': position}, _native_attachment=attachment,
                              _tools={}, _fair=SimpleNamespace(harvest_bound_resource=harvest))
    factory = NativeFactory.__new__(NativeFactory)
    factory.backend = backend

    def command(source):
        calls.append(source)
        return json.dumps({'status': 'complete', 'receipt': JOURNALED['receipt'],
                           'coal_before': 2, 'coal_after': 2 + delta})

    factory.command = command
    return factory, calls


def test_ordinary_gather_binds_the_site_and_installs_nothing():
    adapter, calls = factory()
    assert adapter.execute('factory_gather', GATHER) == 'Harvested 3 coal'
    assert calls == [('coal', 1, 3, None)]


@pytest.mark.parametrize('delta', [2, 3, 4])
def test_explicit_receipt_uses_prequalified_source_and_finishes_once(delta):
    adapter, calls = factory(attachment(), delta=delta)
    if delta == 3:
        assert adapter.execute('factory_gather', JOURNALED) == 'Harvested 3 coal'
    else:
        with pytest.raises(RuntimeError, match='complete exactly'):
            adapter.execute('factory_gather', JOURNALED)
    assert calls[0] == ('coal', 1, 3, 'manual-coal-1')
    assert '.finish("manual-coal-1")' in calls[1]
    assert len(calls) == 2


def test_absent_attachment_cannot_install_during_gather():
    adapter, calls = factory()
    with pytest.raises(RuntimeError, match='qualified native attachment'):
        adapter.execute('factory_gather', JOURNALED)
    assert calls == []


def test_source_change_or_cache_drift_refuses_before_admission():
    changed = attachment()
    changed['native_installation']['assets']['coal_manual_journal_v1'] = '0' * 64
    adapter, calls = factory(changed)
    with pytest.raises(RuntimeError):
        adapter.execute('factory_gather', JOURNALED)
    assert not calls
    adapter, calls = factory(attachment())
    adapter.backend._resources['coal'].x += 1
    with pytest.raises(ValueError, match='coordinate'):
        adapter.execute('factory_gather', JOURNALED)
    assert not calls


def test_journal_installer_has_exact_source_receipt_and_cannot_reinstall_on_attach():
    source = files('jev_factorio').joinpath('lua/coal_manual_journal_v1.lua').read_text()
    wrapped = prepare_install_command(source)
    assert wrapped != source
    assert 'coal_manual_journal_v1' in wrapped
    assert hashlib.sha256(source.encode()).hexdigest() in wrapped
    with pytest.raises(RuntimeError, match='reinstallation'):
        prepare_install_command(source, {'modules': {}})


def test_attached_runtime_without_versioned_journal_rejects_before_gather():
    adapter, calls = factory({'modules': {'coal_manual_journal_v1': False}})
    with pytest.raises(RuntimeError, match='not installed'):
        adapter.execute('factory_gather', JOURNALED)
    assert calls == []


def test_journaled_gather_cannot_name_other_resource():
    adapter, calls = factory()
    adapter.backend._resources['iron-ore'] = {'x': 1, 'y': 2}
    with pytest.raises(ValueError, match='coal receipt'):
        adapter.execute('factory_gather',
                        {'resource': 'iron-ore', 'quantity': 3, 'receipt': 'manual-coal-1'})
    assert calls == []


@pytest.mark.parametrize('receipt', ['', 'a' * 129, 'contains space', 'nonascii-\u00e9'])
def test_journal_receipt_contract_rejects_unbounded_or_nonprintable_identity(receipt):
    with pytest.raises(ValueError, match='coal receipt'):
        validate_command('factory_gather',
                         {'resource': 'coal', 'quantity': 1, 'receipt': receipt})
