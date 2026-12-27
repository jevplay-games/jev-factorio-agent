"""Paired same-state checkpoint fixture; all real fsync barriers stay enabled."""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
import math
import platform
from pathlib import Path
import statistics
import tempfile
import time

from jev_factorio.memory import CampaignMemory
import jev_factorio.checkpoint_io as checkpoint


def distribution(values: list[int]) -> dict:
    ordered = sorted(values)
    return {'count': len(values), 'median_ns': statistics.median(values),
            'p95_ns': ordered[math.ceil(0.95 * len(values)) - 1]}


def run(samples: int = 100) -> dict:
    if not 10 <= samples <= 10000:
        raise ValueError('Samples must be between 10 and 10000')
    original_capture, original_dumps = checkpoint.asdict, checkpoint.json.dumps
    original_sync, original_compare = checkpoint.os.fsync, checkpoint._same_memory
    active = None

    def capture(value):
        active['counts']['capture_calls'] += 1
        return original_capture(value)

    def dumps(*args, **kwargs):
        active['counts']['serialization_calls'] += 1
        return original_dumps(*args, **kwargs)

    def sync(fd):
        active['counts']['fsync_calls'] += 1
        return original_sync(fd)

    def fresh_capture(memory, captured):
        # Force the slow path but leave the later exact-byte check intact.
        return False

    arms = {}
    try:
        checkpoint.asdict, checkpoint.json.dumps, checkpoint.os.fsync = capture, dumps, sync
        with tempfile.TemporaryDirectory(prefix='checkpoint-fixture-') as directory:
            for name in ('reference', 'reuse'):
                parent = Path(directory) / name
                parent.mkdir()
                memory = CampaignMemory('checkpoint-fixture', 'rocket_launch')
                memory.history = [{'kind': 'fixture', 'counter': n, 'payload': list(range(20))}
                                  for n in range(100)]
                arms[name] = {'memory': memory, 'path': parent / 'checkpoint.json',
                              'counts': Counter(), 'wall': [], 'cpu': [],
                              'capture': [], 'encode': [], 'inclusive': []}
            for index in range(samples):
                # Alternate order to reduce a systematic first-arm advantage.
                order = ('reference', 'reuse') if index % 2 == 0 else ('reuse', 'reference')
                for name in order:
                    active = arms[name]
                    memory = active['memory']
                    memory.last_tick = index // 10
                    checkpoint._same_memory = fresh_capture if name == 'reference' else original_compare
                    wall_start, cpu_start = time.perf_counter_ns(), time.process_time_ns()
                    memory.save(active['path'])
                    active['cpu'].append(time.process_time_ns() - cpu_start)
                    active['wall'].append(time.perf_counter_ns() - wall_start)
                    metrics = memory._checkpoint_metrics
                    counts = active['counts']
                    counts[metrics['status']] += 1
                    if metrics['status'] == 'written':
                        counts['bytes_written'] += metrics['bytes']
                    if metrics['capture_calls']:
                        active['capture'].append(metrics['capture_ns'])
                        active['encode'].append(metrics['json_encode_ns'])
                        active['inclusive'].append(metrics['serialize_ns'])
                    for key in ('file_sync_calls', 'directory_sync_calls',
                                'parent_directory_sync_calls', 'verification_read_calls',
                                'verification_read_bytes'):
                        counts[key] += metrics.get(key, 0)
                # Readback and comparison are outside both timed saves.
                reference_bytes = arms['reference']['path'].read_bytes()
                reuse_bytes = arms['reuse']['path'].read_bytes()
                if reference_bytes != reuse_bytes:
                    raise AssertionError(f'checkpoint bytes differ at transition {index}')
            digest = hashlib.sha256(reference_bytes).hexdigest()
    finally:
        checkpoint.asdict, checkpoint.json.dumps = original_capture, original_dumps
        checkpoint.os.fsync, checkpoint._same_memory = original_sync, original_compare

    results = {}
    for name, arm in arms.items():
        results[name] = {
            'counts': dict(arm['counts']), 'wall': distribution(arm['wall']),
            'process_cpu': distribution(arm['cpu']),
            'phase_wall_ns_per_capture': {
                'capture': distribution(arm['capture']),
                'json_encode': distribution(arm['encode']),
                'legacy_inclusive_capture_and_json': distribution(arm['inclusive'])},
            'final_checkpoint_sha256': digest,
        }
    return {'schema': 2, 'evidence_kind': 'linux_checkpoint_fixture_not_native_game',
            'python': platform.python_version(), 'samples': samples, 'arms': results,
            'all_checkpoint_bytes_equal': True, 'fsync_enabled': True,
            'workload': '100 history entries; changed last_tick every ten calls; separate files',
            'reference': 'fresh capture and encoding; identical-byte write check retained',
            'timing': 'save calls only; phase times are nested within wall time; readback excluded'}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--samples', type=int, default=100)
    args = parser.parse_args()
    print(json.dumps(run(args.samples), indent=2, sort_keys=True, allow_nan=False))
