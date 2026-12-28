"""Paired same-state checkpoint fixture; all real fsync barriers stay enabled."""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import asdict
import hashlib
import json
import math
import os
import platform
from pathlib import Path
import stat
import statistics
import tempfile
import time

from jev_factorio.memory import CampaignMemory
import jev_factorio.checkpoint_io as checkpoint


def distribution(values: list[int]) -> dict:
    ordered = sorted(values)
    return {'count': len(values), 'median_ns': statistics.median(values),
            'p95_ns': ordered[math.ceil(0.95 * len(values)) - 1]}


def _file_stamp(path: Path) -> tuple[int, ...]:
    info = path.lstat()
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def run(samples: int = 100) -> dict:
    if not 10 <= samples <= 10000:
        raise ValueError('Samples must be between 10 and 10000')
    counts = Counter()
    wall, cpu = [], []
    capture_times, encode_times, inclusive_times = [], [], []
    original_capture, original_dumps, original_sync = checkpoint.asdict, checkpoint.json.dumps, checkpoint.os.fsync
    original_replace = checkpoint.os.replace

    def replace(src, dst, **kwargs):
        nonlocal replacements, expected_stamp
        original_replace(src, dst, **kwargs)
        if os.path.abspath(os.fsdecode(dst)) == str(destination):
            replacements += 1
            expected_stamp = _file_stamp(destination)

    def capture(value):
        counts['capture_calls'] += 1
        return original_capture(value)

    def dumps(*args, **kwargs):
        counts['serialization_calls'] += 1
        return original_dumps(*args, **kwargs)

    def sync(fd):
        counts['fsync_calls'] += 1
        kind = 'directory' if stat.S_ISDIR(os.fstat(fd).st_mode) else 'file'
        counts[f'observed_{kind}_sync_calls'] += 1
        return original_sync(fd)

    memory = CampaignMemory('checkpoint-fixture', 'rocket_launch')
    memory.history = [{'kind': 'fixture', 'counter': n, 'payload': list(range(20))}
                      for n in range(100)]
    # Build the expected bytes independently of checkpoint_data and before
    # instrumentation. Optional empty extensions are omitted by the schema.
    expected = []
    for tick in range((samples + 9) // 10):
        memory.last_tick = tick
        data = asdict(memory)
        for name in ('capital_investment', 'blocked_recovery_archive', 'blocked_recovery',
                     'async_decision', 'two_stage_decision', 'planner_fault_recovery'):
            if data.get(name) is None:
                data.pop(name, None)
        expected.append(json.dumps(data, sort_keys=True, allow_nan=False).encode('utf-8'))
    checkpoint.asdict, checkpoint.json.dumps, checkpoint.os.fsync = capture, dumps, sync
    try:
        with tempfile.TemporaryDirectory(prefix='checkpoint-fixture-') as directory:
            destination = Path(directory).absolute() / 'checkpoint.json'
            checkpoint.os.replace = replace
            for index in range(samples):
                # A real authoritative change every tenth call; nine exact repeats.
                memory.last_tick = index // 10
                changed = index % 10 == 0
                expected_stamp = None if changed else _file_stamp(destination)
                replacements = 0
                before = counts.copy()
                wall_start, cpu_start = time.perf_counter_ns(), time.process_time_ns()
                memory.save(destination)
                cpu.append(time.process_time_ns() - cpu_start)
                wall.append(time.perf_counter_ns() - wall_start)
                metrics = memory._checkpoint_metrics
                payload = expected[index // 10]
                required = {
                    'status': 'written' if changed else 'unchanged',
                    'bytes': len(payload),
                    'capture_calls': int(changed),
                    'serialization_calls': int(changed),
                    'file_sync_calls': int(changed),
                    'directory_sync_calls': int(changed and os.name == 'posix'),
                    'parent_directory_sync_calls': 0,
                    'verification_read_calls': int(changed),
                    'verification_read_bytes': len(payload) if changed else 0,
                }
                if destination.read_bytes() != payload:
                    raise RuntimeError(f'Checkpoint bytes disagree at sample {index}')
                for key, value in required.items():
                    if metrics.get(key) != value:
                        raise RuntimeError(f'Checkpoint {key} disagrees at sample {index}')
                for key in ('capture_calls', 'serialization_calls'):
                    if counts[key] - before[key] != metrics[key]:
                        raise RuntimeError(f'Observed {key} disagrees at sample {index}')
                for key in ('file_sync_calls', 'directory_sync_calls'):
                    observed = f'observed_{key}'
                    if counts[observed] - before[observed] != metrics[key]:
                        raise RuntimeError(f'Observed {key} disagree at sample {index}')
                if replacements != int(changed):
                    raise RuntimeError(f'Checkpoint replacements disagree at sample {index}')
                if _file_stamp(destination) != expected_stamp:
                    raise RuntimeError(f'Checkpoint stamp changed at sample {index}')
                counts[metrics['status']] += 1
                if metrics['status'] == 'written':
                    counts['bytes_written'] += metrics['bytes']
                    capture_times.append(metrics['capture_ns'])
                    encode_times.append(metrics['json_encode_ns'])
                    inclusive_times.append(metrics['serialize_ns'])
                for key in ('file_sync_calls', 'directory_sync_calls',
                            'parent_directory_sync_calls', 'verification_read_calls',
                            'verification_read_bytes'):
                    counts[key] += metrics.get(key, 0)
            final_digest = hashlib.sha256(destination.read_bytes()).hexdigest()
    finally:
        checkpoint.os.replace = original_replace
        checkpoint.asdict, checkpoint.json.dumps, checkpoint.os.fsync = original_capture, original_dumps, original_sync
    return {'schema': 1, 'evidence_kind': 'linux_checkpoint_fixture_not_native_game',
            'python': platform.python_version(), 'samples': samples,
            'counts': dict(counts), 'wall': distribution(wall), 'process_cpu': distribution(cpu),
            'phase_wall_ns_per_written_checkpoint': {
                'capture': distribution(capture_times), 'json_encode': distribution(encode_times),
                'legacy_inclusive_capture_and_json': distribution(inclusive_times)},
            'final_checkpoint_sha256': final_digest, 'fsync_enabled': True,
            'workload': '100 history entries; changed last_tick every ten calls; isolated file'}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--samples', type=int, default=100)
    args = parser.parse_args()
    print(json.dumps(run(args.samples), indent=2, sort_keys=True, allow_nan=False))
