"""On/off instrumentation overhead on identical deterministic helper work."""
from __future__ import annotations
import argparse
import json
import time
from jev_factorio.latency_report import distribution
from jev_factorio.observation import ObservationProfile


def _same_json(value, expected):
    """Compare JSON values without Python's bool/int numeric equivalence."""
    if type(value) is not type(expected):
        return False
    if isinstance(expected, dict):
        return value.keys() == expected.keys() and all(
            _same_json(value[key], item) for key, item in expected.items())
    if isinstance(expected, list):
        return len(value) == len(expected) and all(
            _same_json(actual, wanted) for actual, wanted in zip(value, expected))
    return value == expected


def _validate_profile(summary, payload_bytes):
    """Check this fixture's completed, nested accounting without timing it."""
    def number(value):
        return type(value) is int and value >= 0

    def invalid():
        raise ValueError('benchmark profiling summary disagrees with the fixed workload')

    if not isinstance(summary, dict) or summary.get('partition_complete') is not True:
        invalid()
    calls, subcalls = summary.get('calls'), summary.get('subcalls')
    if not isinstance(calls, dict) or set(calls) != {'campaign_snapshot'} or not isinstance(subcalls, dict) or set(subcalls) != {'entities'}:
        invalid()
    rpc, helper = calls['campaign_snapshot'], subcalls['entities']
    for row in (rpc, helper):
        if not isinstance(row, dict) or type(row.get('count')) is not int or row['count'] != 1 or type(row.get('failed')) is not int or row['failed'] != 0:
            invalid()
        fields = ('total_ns', 'max_ns', 'exclusive_ns', 'process_cpu_ns', 'exclusive_process_cpu_ns')
        if not all(number(row.get(field)) for field in fields):
            invalid()
        if (row['max_ns'] != row['total_ns'] or row['exclusive_ns'] > row['total_ns']
                or row['exclusive_process_cpu_ns'] > row['process_cpu_ns']):
            invalid()
    if any(type(rpc.get(key)) is not int or rpc[key] != payload_bytes
           for key in ('request_bytes', 'response_bytes')):
        invalid()
    parts = {}
    for key, total in (('wall_partition_ns', 'total_ns'),
                       ('process_cpu_partition_ns', 'process_cpu_ns')):
        partition = summary.get(key)
        if (not isinstance(partition, dict)
                or set(partition) != {'rpc', 'helpers', 'decode', 'unattributed'}
                or not all(number(value) for value in partition.values())
                or not number(summary.get(total)) or sum(partition.values()) != summary[total]):
            invalid()
        parts[key] = partition
    wall, cpu = parts['wall_partition_ns'], parts['process_cpu_partition_ns']
    if (wall['rpc'] != rpc['exclusive_ns'] or wall['helpers'] != helper['exclusive_ns']
            or not number(summary.get('decode_ns')) or wall['decode'] != summary['decode_ns']
            or cpu['rpc'] != rpc['exclusive_process_cpu_ns']
            or cpu['helpers'] != helper['exclusive_process_cpu_ns']
            or rpc['exclusive_ns'] != rpc['total_ns']
            or rpc['exclusive_process_cpu_ns'] != rpc['process_cpu_ns']
            or helper['total_ns'] != helper['exclusive_ns'] + rpc['total_ns'] + wall['decode']
            or helper['process_cpu_ns'] != (helper['exclusive_process_cpu_ns']
                                             + rpc['process_cpu_ns'] + cpu['decode'])
            or helper['total_ns'] > summary['total_ns']
            or helper['process_cpu_ns'] > summary['process_cpu_ns']):
        invalid()


def benchmark(samples=1000):
    if type(samples) is not int or not 20 <= samples <= 10000:
        raise ValueError('samples must be between 20 and 10000')
    expected = {'inventory': {'coal': 8}, 'values': list(range(128))}
    payload = json.dumps(expected)
    payload_bytes = len(payload.encode('utf-8'))
    summaries = []
    wall={False:[],True:[]};cpu={False:[],True:[]}
    for index in range(samples):
        # Alternate order to avoid assigning warmup/drift to one treatment only.
        for enabled in ((False,True) if index%2 else (True,False)):
            began,cpu_began=time.perf_counter_ns(),time.process_time_ns()
            if enabled:
                profile=ObservationProfile()
                value=profile.subcall('entities', lambda: profile.decode(
                    profile.rpc('campaign_snapshot',lambda:payload,payload_bytes)))
                summary = profile.summary()
            else:
                value=json.loads(payload)
            cpu[enabled].append(time.process_time_ns()-cpu_began)
            wall[enabled].append(time.perf_counter_ns()-began)
            if not _same_json(value, expected):
                raise ValueError('benchmark output disagrees with the fixed workload')
            if enabled:
                summaries.append(summary)
    for summary in summaries:
        _validate_profile(summary, payload_bytes)
    return {'schema':1,'evidence_kind':'deterministic_fixture_not_native_game',
            'samples_per_arm':samples,'workload':'same JSON response and parse; no live transport',
            'arms':{str(enabled).lower():{'wall':distribution(wall[enabled]),'process_cpu':distribution(cpu[enabled])}
                    for enabled in (False,True)},
            'native_speedup_inferred':False,'outputs_equal':True}


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--samples',type=int,default=1000)
    print(json.dumps(benchmark(parser.parse_args().samples),indent=2,sort_keys=True))
