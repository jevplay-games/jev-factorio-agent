"""Linux process exit at real checkpoint barriers; not a power-loss simulation."""
import json
import os
import stat
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path

import pytest

from jev_factorio.checkpoint_io import checkpoint_data
from jev_factorio.memory import CampaignMemory
from jev_factorio.skills import Plan, Step
from jev_factorio.telemetry import make_attempt


SESSION = 'process-exit-fixture'
TARGET = 'rocket_launch'
EXIT_AT_BOUNDARY = 73


def initial_memory():
    plan = Plan('retained-plan', TARGET, 'Retained action',
                (Step('mine_iron', 'inventory', 'iron-ore', 1),))
    memory = CampaignMemory(SESSION, TARGET, active_goal=TARGET,
                            active_plan=json.loads(json.dumps(asdict(plan))), last_tick=1)
    memory.pending = {'started_tick': 1, 'polls': 0,
                      'action': 'mine_iron', 'dispatch': 'prepared'}
    memory.attempt = make_attempt(SESSION, TARGET, memory.active_plan, 0, memory.pending)
    return memory


def child(path, boundary):
    """Run only in a disposable interpreter, with hooks around real syscalls."""
    import jev_factorio.checkpoint_io as checkpoint

    memory = CampaignMemory.load(path, SESSION, TARGET)
    memory.pending['polls'] = 2 if boundary == 'continue' else 1
    real_fsync, real_replace = os.fsync, os.replace

    def reached(name):
        os.write(1, (name + '\n').encode())
        if boundary == name:
            os._exit(EXIT_AT_BOUNDARY)

    def sync(fd):
        is_dir = stat.S_ISDIR(os.fstat(fd).st_mode)
        real_fsync(fd)
        reached('directory_sync' if is_dir else 'file_sync')

    def replace(source, destination):
        real_replace(source, destination)
        reached('replace')

    checkpoint.os.fsync = sync
    checkpoint.os.replace = replace
    checkpoint.save_checkpoint(memory, path)
    assert memory._checkpoint_metrics['status'] == 'written'
    reached('complete')


def run_child(path, boundary):
    return subprocess.run([sys.executable, str(Path(__file__).resolve()), str(path), boundary],
                          capture_output=True, text=True, timeout=30, check=False)


@pytest.mark.skipif(sys.platform != 'linux', reason='Linux filesystem process-exit test')
@pytest.mark.parametrize(('boundary', 'events', 'expected_polls'), [
    ('file_sync', ['file_sync'], 0),
    ('replace', ['file_sync', 'replace'], 1),
    ('directory_sync', ['file_sync', 'replace', 'directory_sync'], 1),
    ('clean', ['file_sync', 'replace', 'directory_sync', 'complete'], 1),
])
def test_process_exit_preserves_installed_generation_and_allows_next_save(
        tmp_path, boundary, events, expected_polls):
    path = tmp_path / 'state.json'
    memory = initial_memory()
    memory.save(path)
    old = checkpoint_data(memory)
    new_memory = initial_memory()
    new_memory.pending['polls'] = 1
    new = checkpoint_data(new_memory)
    assert old != new
    assert checkpoint_data(CampaignMemory.load(path, SESSION, TARGET)) == old

    result = run_child(path, boundary)
    assert result.returncode == (0 if boundary == 'clean' else EXIT_AT_BOUNDARY), result.stderr
    assert result.stdout.splitlines() == events
    expected = old if expected_polls == 0 else new
    assert checkpoint_data(CampaignMemory.load(path, SESSION, TARGET)) == expected

    orphans = list(tmp_path.glob('state.json.*'))
    if boundary == 'file_sync':
        assert len(orphans) == 1
        # The abandoned temporary contains the newer valid generation but is not authority.
        assert checkpoint_data(CampaignMemory.load(orphans[0], SESSION, TARGET)) == new
    else:
        assert not orphans

    result = run_child(path, 'continue')
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ['file_sync', 'replace', 'directory_sync', 'complete']
    continued = initial_memory()
    continued.pending['polls'] = 2
    assert checkpoint_data(CampaignMemory.load(path, SESSION, TARGET)) == checkpoint_data(continued)
    assert list(tmp_path.glob('state.json.*')) == orphans


if __name__ == '__main__':
    child(Path(sys.argv[1]), sys.argv[2])
