"""Standalone reports do not require Linux capture publication support."""
import os

import pytest

from jev_factorio import dev_preflight, native_acceptance
from jev_factorio.acceptance_io import canonical


@pytest.mark.parametrize('module, operation, arguments, passed', [
    (native_acceptance, 'experiment', ['capture', '--useful-item', 'iron-plate'],
     'measurement_checks_passed'),
    (dev_preflight, 'probe', ['--config', 'config', '--checkpoint', 'checkpoint'],
     'ready_for_coordinated_validation'),
])
@pytest.mark.parametrize('unavailable', ['tmpfile', 'procfs'])
def test_standalone_report_is_private_and_exclusive(
        tmp_path, monkeypatch, module, operation, arguments, passed, unavailable):
    output = tmp_path / 'report.json'
    args = [*arguments, '--output', str(output)]
    report = {passed: True}
    monkeypatch.setattr(module, operation, lambda *_: report)
    if unavailable == 'tmpfile':
        monkeypatch.delattr(os, 'O_TMPFILE', raising=False)
    else:
        real_open = os.open

        def without_procfs(path, *args, **kwargs):
            if str(path) == '/proc/self/fd':
                raise FileNotFoundError(path)
            return real_open(path, *args, **kwargs)

        monkeypatch.setattr(os, 'open', without_procfs)

    with pytest.raises(SystemExit) as result:
        module.cli(args)
    assert result.value.code == 0
    assert output.read_bytes() == canonical(report)
    if os.name == 'posix':
        assert output.stat().st_mode & 0o077 == 0

    output.write_bytes(b'existing report')
    with pytest.raises(SystemExit) as result:
        module.cli(args)
    assert result.value.code == 2
    assert output.read_bytes() == b'existing report'
